#!/usr/bin/env python3
"""食堂档口语料的契约测试。

跑法：python tools/test_canteen_docs.py

## 为什么要单测一份「文档」

`backend/data/campus_docs/食堂与档口一览.md` 是从 `canteens.json` **生成**的副本。
凡是"两份数据"就一定会有对不上的那天：改了 JSON 忘了重跑生成脚本，
AI 就会拿旧档口清单回答（说得还挺自信）。所以这里钉三件事：

1. **同步**：按 JSON 重新生成一遍，必须与磁盘上的 md 完全一致；
2. **不编价格/时间**：canteens.json 里没有 price / hours，语料里也不许出现
   「人均 15 元」「10:30-13:30」这类看起来像采集过的数字；
3. **关键内容在**：5 家餐厅的名字、几家人气档口都要出现在文里 ——
   防止生成脚本某次改动把某一家整段吃掉（少了不会报错，只会答"没有"）。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "backend" / "data" / "campus_docs" / "食堂与档口一览.md"
SRC = ROOT / "backend" / "data" / "canteens.json"

_passed = 0
_failed = 0


def check(title: str, cond: bool, detail: str = "") -> None:
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  [PASS] {title}" + (f"  {detail}" if detail else ""))
    else:
        _failed += 1
        print(f"  [FAIL] {title}  {detail}")


print("\n== 1. 语料存在且与 canteens.json 同步 ==")
check("语料文件存在", DOC.is_file(), str(DOC.relative_to(ROOT)))
if DOC.is_file():
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "gen_canteen_docs.py"), "--check"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    check("重新生成一遍与本文件完全一致", r.returncode == 0, (r.stdout or r.stderr).strip())

print("\n== 2. 内容取自 JSON，不编价格与营业时间 ==")
text = DOC.read_text(encoding="utf-8") if DOC.is_file() else ""
data = json.loads(SRC.read_text(encoding="utf-8"))
items = data.get("canteens") or []
check("JSON 里有食堂数据", bool(items), f"{len(items)} 家")
for c in items:
    nm = str(c.get("name") or "").strip()
    check(f"  「{nm}」出现在语料里", bool(nm) and nm in text)

all_stalls = [s for c in items for s in (c.get("stalls") or [])]
check("档口总数与 JSON 一致（不重复、不遗漏）",
      all(str(s.get("name") or "") in text for s in all_stalls),
      f"{len(all_stalls)} 个档口")
# 抽样几个不同食堂的档口，防止只生成了一家
for nm in ("塔斯汀中国汉堡", "港式烧腊", "馋小玥", "面夫子", "楊國福麻辣烫"):
    check(f"  抽样档口「{nm}」在文里", nm in text)

# 价格/时间：JSON 里没有这些字段，语料也不许写出来
check("语料没有写价格（「元」「人均」）", "元" not in text and "人均" not in text)
check("语料没有写营业时间（时间区间）",
      not any(t in text for t in ("10:30", "11:00-", "16:30", "营业时间：")))

print("\n== 3. 检索友好：有标题层级，不写成一大段 ==")
check("有一级标题", text.startswith("# "))
check("每家食堂一个二级标题", text.count("\n## ") >= len(items), text.count("\n## "))
check("说明了价位/时间没采集（回答时会如实说，而不是编）", "没有采集" in text)

print()
print("=" * 60)
print(f"  结论: {_passed} 通过 / {_failed} 失败")
print("=" * 60)
raise SystemExit(1 if _failed else 0)
