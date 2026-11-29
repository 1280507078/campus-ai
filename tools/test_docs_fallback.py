#!/usr/bin/env python3
"""文档「文件名兜底」的契约测试（纯函数，不联网、不碰 Qdrant）。

跑法：python tools/test_docs_fallback.py

## 为什么钉这一块

问「校历在哪看」→ 向量检索 0 命中 → 系统回
「学校公开的手册里没有写这一条」，而语料里明摆着一篇《阳光学院2026-2027学年校历》。
同一个「校历」换成「什么时候放寒假」却能命中（0.439）。

这类错最伤信任：学生问的是**手册里明明有的东西**，系统却说没有。
所以加了一层按文件名的字面兜底，并且必须钉住它的**边界**：
  · 该命中的要命中（校历 / 一卡通 / 图书馆）；
  · 不该命中的不能瞎命中（天气、没有对应文档的事）——
    兜底一旦乱给材料，上层 `_missing_actions` 再拦也会多烧一次模型。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
os.environ.setdefault("QDRANT_URL", "")
os.environ.setdefault("QDRANT_API_KEY", "")
sys.path.insert(0, str(BACKEND))

from services.docs_fallback import local_doc_hits          # noqa: E402

_passed = 0
_failed = 0


def check(title: str, cond: bool, detail: str = "") -> None:
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  [PASS] {title}")
    else:
        _failed += 1
        print(f"  [FAIL] {title}" + (f"  -> {detail}" if detail else ""))


def hit(q: str) -> str:
    r = local_doc_hits(q)
    return r[0]["source"] if r else ""


print("--- ① 该命中的（学生用的是文件名里的词）---")
for q, want in [
    ("校历在哪看", "校历"),
    ("什么时候放寒假", "校历"),
    ("这学期什么时候开学", "校历"),
    ("一卡通怎么充值", "一卡通"),
    ("图书馆几点开门", "图书馆"),
    ("图书馆能借几本书", "图书馆"),
    ("怎么申请缓考", "缓考"),
    ("辅修怎么报名", "辅修"),
    # 学生证补办在语料里没有时，这条是「不该命中」的反向用例；
    # 补了《学生证补办流程》之后它应该命中了。
    ("补办学生证要什么材料", "学生证"),
]:
    got = hit(q)
    check(f"「{q}」-> 含「{want}」", want in got, got or "（没命中）")

print("\n--- ② 不该命中的（乱给材料比说不知道更糟）---")
for q in ("今天天气怎么样", "明天要带伞吗", "帮我排这周的学习计划",
          "我想请三天假"):
    got = hit(q)
    check(f"「{q}」-> 不命中", got == "", got)

print("\n--- ③ 结构与边界 ---")
r = local_doc_hits("校历在哪看")
check("返回条数 ≤ 1（兜底只给一篇）", len(r) <= 1, str(len(r)))
if r:
    o = r[0]
    check("字段与 search_docs 同构", set(o) >= {"text", "source", "section", "score"}, str(list(o)))
    check("score 固定 0.0（不是向量分，别拿去比大小）", o["score"] == 0.0, repr(o["score"]))
    check("正文被截断（不把整篇塞进上下文）", len(o["text"]) <= 1800, str(len(o["text"])))
    check("正文里真的有校历内容", "校历" in o["text"] or "学期" in o["text"], o["text"][:60])
check("空字符串不命中", local_doc_hits("") == [], str(local_doc_hits("")))
check("纯标点不命中", local_doc_hits("？？？") == [], str(local_doc_hits("？？？")))

print("\n--- ④ 通用词不能当锚点（否则 29 篇会互相串）---")
# 「办理」「流程」「指南」这些几乎每个文件名里都有
for q in ("办理要注意什么", "这个流程要多久", "有指南吗"):
    got = hit(q)
    check(f"「{q}」-> 不因为通用词命中", got == "", got)

print("\n--- ⑤ 「常问」锚点：文件名兜不住的那一批 ---")
# 这几条验证都错过：
#   「微专业怎么报名」→ 命中《辅修报名流程》（四篇都有「报名」）
#   「图书馆研讨间怎么预约」→ 命中《图书馆开放时间》（只认出了「图书馆」）
# 语料头部的「常问」是照着学生口吻写的，比文件名里的公文词贴得多。
ANCHOR = [
    ("微专业怎么报名", "新教务系统"),
    ("图书馆研讨间怎么预约", "空间使用"),
    ("借还机怎么用", "自助借还"),
    ("开水房在哪", "答疑"),
    ("图书馆场地怎么借", "场地借用"),
]
for q, want in ANCHOR:
    got = hit(q)
    check(f"「{q}」-> 按常问命中《{want}》", want in got, got or "没命中")

# 三条反向边界：壳子 / 半截词 / 到处都有的场地名
check("剥掉「什么时候」这层壳（辅修不问成校历）",
      "辅修" in hit("辅修什么时候报名"), hit("辅修什么时候报名"))
check("不从词中间劈开（复学问不到休学去）",
      "复学" in hit("复学要什么证明"), hit("复学要什么证明"))
check("「图书馆」这种到处都有的词不当锚点",
      "开放时间" in hit("图书馆几点开门"), hit("图书馆几点开门"))

# 学生嘴里的「挂科」在手册正文里写作「重修」：光在词表里扩同义词不够，
#   得真能命中那一篇 —— 体检时这句被答成"手册里没有写这一条"，
#   而重修流程就在库里。
check("「挂科了怎么办」能命中《新教务系统-重修申请》",
      "重修" in hit("挂科了怎么办"), hit("挂科了怎么办"))

# 语料自己写的问法，兜底必须都接得住 —— 一条都接不住就说明锚点写歪了，
# 或者词表/判据留了洞（「书怎么借」会落空：剥掉"怎么"只剩「书借」）。
from services import rag_docs as R                     # noqa: E402
_lost = [q for d in R.load_docs() for q in R.doc_questions(d["text"])
         if not local_doc_hits(q)]
_total = sum(len(R.doc_questions(d["text"])) for d in R.load_docs())
check("★ 每条「常问」都能被兜底接住（一条都不能落空）",
      not _lost, f"{len(_lost)}/{_total} 条落空：" + "、".join(_lost[:4]))

print("\n" + "=" * 56)
print(f"结论: {_passed} 通过 / {_failed} 失败")
sys.exit(1 if _failed else 0)
