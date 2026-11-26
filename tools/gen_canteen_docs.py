#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""从 backend/data/canteens.json 生成「食堂与档口一览」语料。

为什么要有这份语料：
    档口清单在 `canteens.json`（食堂页的数据源），而 AI 的检索语料是
    `backend/data/campus_docs/*.md`。两边不通时，学生问「东区餐厅有什么档口」，
    模型只能检索到手手册里那句话 ——「学校手册里没有写」，而系统里明明有 63 个档口。

为什么是「生成」而不是手写：
    档口会增删、名字会改。手写一份文档，改一次 JSON 就得记得改一次 md，
    迟早对不上。这里以 JSON 为唯一源，md 是派生物；
    `tools/test_canteen_docs.py` 会重新生成一遍与它比对，不一致直接失败。

⚠️ 价位与营业时间**不采集**（见 canteens.json 的 `_stall_fields`），
   所以语料里也不写 —— 编一个价格/时间是会被学生当场发现的那种错。

用法：
    python tools/gen_canteen_docs.py            # 重新生成
    python tools/gen_canteen_docs.py --check    # 只比对，不写（测试用）
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "backend" / "data" / "canteens.json"
OUT = ROOT / "backend" / "data" / "campus_docs" / "食堂与档口一览.md"

HEAD = """# 食堂与档口一览

> 来源：本系统「食堂」页的档口数据（backend/data/canteens.json）
> 这份资料由 `tools/gen_canteen_docs.py` 生成，不是官网抓取 —— 引用时不要编官网原文链接。
> 一句话：{n} 个食堂（{names}）的档口清单，按楼层排列；价位和营业时间没有采集。
> 常问：食堂有什么好吃的 / 哪个食堂有麻辣烫 / 食堂在几楼 / 有几个食堂 / 哪家食堂档口多 / 想吃面去哪家 / 食堂几点开门 / 食堂营业到几点 / 食堂几点开饭

学校共有 {n} 个吃饭的地方：{names}。下面是每一家的档口清单（按楼层排列），
与本系统「食堂」页同源（`backend/data/canteens.json`）。

> **价位和营业时间没有采集**，所以这份资料里也不写。想知道价格就看档口标价，
> 想知道开没开就现场看一眼 —— 不要凭印象说「大概十块」「应该开了」。

"""

TAIL = """
## 营业时间与价位

**这两项没有采集，这里给不出数字。** 「食堂几点开门」「几点关门」「晚上还有没有饭」
「一顿大概多少钱」这类问题，以食堂门口的公示牌和档口标价为准 —— 别按印象猜一个时间
或价格，猜错了人是要白跑一趟的。想知道现在开没开，用「校园地图」页看，或者到门口看一眼。

## 怎么用这份资料

- 问「XX 餐厅有什么档口」→ 按楼层报出上面的名字与品类。
- 问「有没有 XX 吃」→ 按品类找：包子 / 面食 / 麻辣烫 / 烧腊 / 清真（兰州拉面）/ 饮品 …
- 问「哪个食堂有什么」→ 各大餐厅档口数量差别很大（东区 7 层最多），按上面列。
- 问价格、问营业时间 → 这份资料没有，如实说没采集，别编。
- 要过去吃 → 「校园地图」页搜餐厅名就能算步行路线。
"""


def build() -> str:
    data = json.loads(SRC.read_text(encoding="utf-8"))
    items = data.get("canteens") or []
    if not items:
        raise SystemExit("canteens.json 里没有 canteens 数组，解析失败")

    # 按 order 排；order 相同按名字，保证生成结果稳定（否则指纹每次都变）
    items = sorted(items, key=lambda c: (c.get("order") or 0, str(c.get("name") or "")))
    names = [str(c.get("name") or c.get("short") or "").strip() for c in items]
    out = [HEAD.format(n=len(items), names="、".join(names))]

    for c in items:
        cname = str(c.get("name") or c.get("short") or "").strip()
        floors = int(c.get("floors") or 1)
        head = f"## {cname}"
        if floors > 1:
            head += f"（{floors} 层）"
        out.append(head + "\n")

        stalls = sorted(c.get("stalls") or [],
                        key=lambda s: (int(s.get("floor") or 1), int(s.get("order") or 0),
                                       str(s.get("name") or "")))
        if not stalls:
            out.append("（这一家的档口还没录入。）\n")
            continue

        # 单层食堂不用报楼层，免得每行都写「1 楼」
        by_floor: dict = {}
        for s in stalls:
            by_floor.setdefault(int(s.get("floor") or 1), []).append(s)
        multi = len(by_floor) > 1 or floors > 1
        for fl in sorted(by_floor):
            group = by_floor[fl]
            label = f"- **{fl} 楼**：" if multi else "- "
            parts = []
            for s in group:
                nm = str(s.get("name") or "").strip()
                sig = str(s.get("signature") or "").strip()
                parts.append(f"{nm}（{sig}）" if sig else nm)
            out.append(label + "、".join(parts) + "\n")
        out.append("\n")

    out.append(TAIL)
    return "".join(out)


def main() -> int:
    text = build()
    if "--check" in sys.argv:
        cur = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        if cur != text:
            print("[ FAIL ] 语料与 canteens.json 不一致，跑 python tools/gen_canteen_docs.py 重新生成")
            return 1
        print("[ OK ] 语料与 canteens.json 一致")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    n = text.count("- ") - 1  # 粗算：每层一条；仅用于打印
    print(f"[ OK ] 写入 {OUT.relative_to(ROOT)}：{len(text)} 字，{n} 行楼层清单")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
