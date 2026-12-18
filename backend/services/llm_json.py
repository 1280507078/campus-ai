"""
实现从大模型输出中解析 JSON 的工具（planner 路由与 vision 服务共用）。

该工具独立封装以避免循环依赖：routers/planner.py 需要调用 services/vision.py 进行图像识别，
而 vision.py 又需要本工具进行 JSON 解析。通过将共用函数独立封装，
两个模块仅依赖该工具，形成树状依赖结构。

功能：
- 仅进行纯字符串处理，不涉及数据库或配置操作，可在任意位置使用。
"""
import json
import re


def _strip_trailing_commas(t: str) -> str:
    """
实现 JSON 字符串尾随逗号去除功能：`[1, 2, ]` / `{"a": 1, }`。

该功能用于处理模型输出中的常见错误，例如 GLM 视觉模型在输出二维数组时可能多加尾随逗号，
导致 `json.loads` 抛出 JSONDecodeError。由于上层系统可能将解析失败误判为模型识别错误，
从而丢失正确内容，因此需要去除尾随逗号。

处理方法：
- 遍历字符串，检测逗号是否位于字符串边界或非字符串内部，仅去除符合条件的逗号。
- 避免触碰字符串内部的逗号（例如课名中的逗号），因此先进行字符扫描，仅在确认逗号位于边界时进行处理。
"""
    if not t:
        return t
    out = []
    in_str = False
    esc = False
    n = len(t)
    i = 0
    while i < n:
        ch = t[i]
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            # 往后看第一个非空白字符
            j = i + 1
            while j < n and t[j] in " \t\r\n":
                j += 1
            if j < n and t[j] in "]}":
                # 尾随逗号：丢掉这个逗号（后面的空白照留）
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def extract_json(text: str) -> tuple[dict, bool]:
    """
从模型输出中提取 JSON 对象。

    模型输出可能包含 JSON 对象，外层包裹 ```json ... ``` 或前置提示文本。执行多次尝试以提取 JSON 对象。

    **长输出可能被 max_tokens 截断**，导致 JSON 对象不完整。返回 truncated 标志，指示是否发生截断。上层逻辑根据此标志决定是否报错或保留部分结果。

    Returns:
        (obj, truncated)
"""
    if not text:
        return {}, False
    t = text.strip()

    # 去掉 Markdown 代码块围栏（截断时可能只有开围栏没有闭围栏，也一并处理）
    fence = re.search(r"```(?:json)?\s*(.+?)\s*```", t, re.S)
    if fence:
        t = fence.group(1).strip()
    else:
        t = re.sub(r"^```(?:json)?\s*", "", t).strip()
        t = re.sub(r"\s*```$", "", t).strip()

    # 先修尾随逗号再 parse。
    # 模型给二维数组时经常写成 [..., ]，严格 JSON 解析会直接失败，
    # 而内容是**完全正确**的 —— 不修的话就会把好结果当成「没识别出来」。
    cand = [_strip_trailing_commas(t)]
    i, j = t.find("{"), t.rfind("}")
    if i >= 0 and j > i:
        cand.append(_strip_trailing_commas(t[i:j + 1]))
    # 也试一下取数组本体（模型有时只给一个裸数组）
    ai, aj = t.find("["), t.rfind("]")
    if ai >= 0 and aj > ai:
        cand.append(_strip_trailing_commas(t[ai:aj + 1]))

    for c in cand:
        try:
            obj = json.loads(c)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj, False
        if isinstance(obj, list):          # 模型有时直接给数组，包一层
            return {"grid": obj}, False

    # 到这里说明 JSON 不完整 —— 大概率被输出上限截断了
    truncated = t.count("{") > t.count("}") or t.count("[") > t.count("]")
    return {}, truncated


def salvage_headers(text: str) -> list:
    """
从原文中提取 col_headers 数组。

    作为 JSON 对象提取的兜底方案，从原文中提取 col_headers 数组。
"""
    m = re.search(r'"col_headers"\s*:\s*\[([^\]]*)\]', text, re.S)
    if not m:
        return []
    return [str(x).strip().strip('"')
            for x in re.findall(r'"([^"]*)"', m.group(1)) if x.strip()]


def salvage_objects(text: str, require_key: str = "name") -> list:
    """从被截断的 JSON 文本里，把已经写完整的对象逐个抠出来。

    截断只发生在最后一两条上，前面那些**是完好的**，直接丢掉太可惜。
    这里用「按最外层大括号配对」扫描，能救回多少算多少。
    """
    i = text.find("[")
    if i < 0:
        return []

    out, depth, start, in_str, esc = [], 0, -1, False, False
    for k in range(i, len(text)):
        ch = text[k]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = k
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start >= 0:
                try:
                    obj = json.loads(text[start:k + 1])
                    if isinstance(obj, dict) and require_key in obj:
                        out.append(obj)
                except json.JSONDecodeError:
                    pass
                start = -1
    return out


def weekday_from_header(text: str) -> int:
    """把表头文字（"周一"/"星期一"/"周二 (3/4)"）解析成 1..7；解析不出返回 0。"""
    if not text:
        return 0
    WD = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7}
    m = re.search(r"周\s*([一二三四五六日天])|星期\s*([一二三四五六日天])", str(text))
    if m:
        return WD.get(m.group(1) or m.group(2), 0)
    return 0
