"""页内助手（小Y）的手册速查：只回片段与出处，**不调模型**。

为什么不复用 `/planner/chat`：
    那条路要过一遍大模型，回答慢、会改写原文，也不适合一个挂在每页右下角的小面板。
    学生问「四六级怎么报名」时，要的是手册里那两行字和它出自哪一篇 ——
    检索能直接给，就没必要再让模型转述一遍。

口径与「学业规划」的手册问答一致：同一个 `qdrant.search_docs`
    （查询扩展 + 字面锚点门槛 + 融合重排），因此两边不会出现
    「这边查得到、那边查不到」。

查不到就返回空，不兜底编造。调用方（`frontend/js/y-chat.js`）
    据此决定是照原文答一句，还是把人送到手册问答页。
"""
from __future__ import annotations

import re

from services import qdrant as qd

# 一段话最多给这么多字：面板气泡放得下三行，再多就要滚动，
#   而速查的定位是「先给一句准的」，全文去手册问答页看。
MAX_SNIPPET = 300

_MD = re.compile(r"\*\*|__|`")
_SPACE = re.compile(r"[ \t\u3000]+")


def _snippet(text: str) -> str:
    """把检索块压成一段可读的短句。

    · 去掉 markdown 强调符与行首列表符（原文是给模型看的，不是给人看的）；
    · 表格行整行丢掉 —— 表格切一半比不给更糟；
    · 换行折成空格，连续空白压成一个。
    """
    # (文本, 是否单列表格行)：单列表格多半是「所需材料」这种清单，
    #   两行之间用顿号连成一句，念出来才是「个人 e 卡通、一寸证件照 1 张」。
    pieces = []
    lines = [l.strip() for l in (text or "").splitlines()]
    for idx, s in enumerate(lines):
        if not s:
            continue
        single = False
        # 表格行改写成可读文本：图书馆开放时间这类篇目，正文就是一张表，
        #   整片丢掉只剩「法定节假日全馆闭馆」一句，等于没答。
        if s.startswith("|"):
            if set(s) <= set("-|: "):
                continue
            raw_cells = [c.strip() for c in s.strip("|").split("|")]
            cells = [c for c in raw_cells
                     if c and c not in ("—", "-", "－", "/", "／")]
            # 表头（「楼层 / 区域 开放时间 服务内容 备注」）朗读时是噪音：
            #   全是短词、没有数字，就跳过。数据行几乎都带时间或数字。
            #   例外是**三列以上的宽表**：评分细则那种「项目 | 国家级 | 省级 | 院级」，
            #   表头是后面那串数字唯一的列名。丢掉之后就是「演出，5，3，2，1」，
            #   谁也看不出 5 是国家级还是院级 —— 这种表头得留着。
            header = bool(cells) and all(len(c) <= 10 for c in cells) and not any(
                ch.isdigit() for ch in "".join(cells))
            if header:
                nxt = next((x for x in lines[idx + 1:] if x), "")
                if len(cells) < 3 or not nxt.startswith("|"):
                    continue
            # 宽表的空单元格要留「—」占位：删掉会让后面的数字串到上一列的列名上
            #   （「文明班级、文明宿舍，3，1」读起来像国家级 3 分、省级 1 分）。
            if not header and len(raw_cells) >= 3:
                cells = [c or "—" for c in raw_cells]
            # 多个单元格用逗号：念出来是「一楼总服务台，周一至周日 8:00-22:00」，
            #   比空格更像人话，也比顿号更像一句陈述。
            single = len(cells) == 1
            s = cells[0] if single else "，".join(cells)
        # 无序列表也是清单：连着两条用顿号连成一句，「个人 e 卡通、一寸证件照 1 张」
        #   念出来比空格分隔更像话。
        if re.match(r"^[-*·]\s+", s):
            single = True
            s = re.sub(r"^[-*·]\s+", "", s)
        if s:
            pieces.append((s, single))
    out = ""
    for i, (s, single) in enumerate(pieces):
        if i == 0:
            out = s
        elif single and pieces[i - 1][1]:
            out += "、" + s
        else:
            out += " " + s
    out = _SPACE.sub(" ", _MD.sub("", out)).strip()
    # 篇头常带一句维护者批注（「官网原文此处是流程图，图片未收录」）：
    #   念出来像在解释系统，不像在回答。整句在开头又很短，就摘掉。
    m = re.match(r"^（[^）]{0,60}）\s*", out)
    if m:
        out = out[m.end():]
    if len(out) > MAX_SNIPPET:
        cut = out[:MAX_SNIPPET]
        # 尽量断在句号上，避免一句话被截断
        for mark in ("。", "；", "！", "？"):
            i = cut.rfind(mark)
            if i >= MAX_SNIPPET * 0.5:
                cut = cut[: i + 1]
                break
        out = cut
    return out


# 「图书馆还开着吗」这类问句，检索器会把「还 / 开着 / 吗」也算进语义，
#   真正的主体「图书馆」反而被稀释，整句查不到；把口语壳剥掉只留主体就能命中。
#   只在第一次真的空手时才退这一步 —— 能查到时不动，避免把精确问法改差。
_ASK_SHELL = re.compile(r"还|开着|开了|关着|关了|营业|休息|吗|呢|呀|啊|吧|没有|是不是")


def _plain(q: str) -> str:
    s = _ASK_SHELL.sub("", q)
    return re.sub(r"\s+", "", s).strip()


async def lookup(query: str, limit: int = 3) -> dict:
    """按问句查手册，返回 `{count, hits:[{source,section,text,score}]}`。

    任何检索异常都收敛成空结果 —— 面板不能因为一次网络抖动就报错。
    """
    q = (query or "").strip()
    if not q:
        return {"count": 0, "hits": []}
    try:
        hits = await qd.search_docs(q, top_k=max(3, limit))
    except Exception:                     # noqa: BLE001 —— 检索失败等于没查到
        hits = []
    if not hits:
        plain = _plain(q)
        if len(plain) >= 2 and plain != q:
            try:
                hits = await qd.search_docs(plain, top_k=max(3, limit))
            except Exception:             # noqa: BLE001 —— 同上
                hits = []

    out = []
    for h in (hits or [])[:limit]:
        text = _snippet(h.get("text") or "")
        if not text:
            continue
        out.append({
            "source": (h.get("source") or "").strip(),
            "section": (h.get("section") or "").strip(),
            "text": text,
            "score": round(float(h.get("score") or 0.0), 4),
        })
    return {"count": len(out), "hits": out}
