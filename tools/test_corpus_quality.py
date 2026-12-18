#!/usr/bin/env python3
"""语料结构体检：所有 `backend/data/campus_docs/*.md` 的**可读性**守卫。

跑法：python tools/test_corpus_quality.py

## 为什么需要它

`test_rag_docs.py` 管的是「语料有没有内容、能不能追溯回官网」；
这个脚本管的是「内容对人/对模型是不是可读的」。两类问题都不会报错：

  · 官网表格抓下来被压成一列单词（「5F / 教育文学书库 / H 语言、文字」），
    检索命中后模型拿到的是一串没有行列关系的碎片，答「5 楼有什么书」只能靠猜；
  · 一篇 88% 的行都是无标点短行 —— 人眼扫过去像乱码，模型也一样；
  · 同一篇正文出现在两个文件名下 —— 检索时占掉两个 top_k 名额，出处还写两遍；
  · 头部元信息缺「一句话」—— 短查询（「几点开门」）没有可锚定的主题词。

这些都**不报异常**，只让答案悄悄变差，所以只能靠断言钉住。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

from services import rag_docs as R      # noqa: E402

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


def section(name: str) -> None:
    print(f"\n{name}")


DOCS = R.load_docs()
GENERATED = {"食堂与档口一览"}
print(f"语料 {len(DOCS)} 篇（{R.DOCS_DIR}）")

# ===========================================================================
section("① 头部元信息：能追溯、有一句话")
no_h1, multi_h1 = [], []
for d in DOCS:
    h1 = [l for l in d["text"].splitlines() if re.match(r"^#\s+\S", l)]
    if not h1:
        no_h1.append(d["name"])
    elif len(h1) > 1:
        multi_h1.append(d["name"])
check("每篇都有且只有一个一级标题", not no_h1 and not multi_h1,
      "缺：" + "、".join(no_h1) if no_h1 else "多：" + "、".join(multi_h1))

no_src = [d["name"] for d in DOCS if "来源：" not in d["text"][:400]]
check("每篇都写明了来源", not no_src, "、".join(no_src))

no_url = [d["name"] for d in DOCS
          if d["name"] not in GENERATED
          and not re.search(r"https?://[^\s]*ygu\.edu\.cn", d["text"][:700])]
check("非生成型语料都能回到学校官网核对", not no_url, "、".join(no_url))

no_sum = [d["name"] for d in DOCS if not R.doc_summary(d["text"])]
check("每篇都有「一句话」（检索的锚点，也是回答的结论）", not no_sum, "、".join(no_sum))

long_sum = [(d["name"], len(R.doc_summary(d["text"]))) for d in DOCS
            if len(R.doc_summary(d["text"])) > 70]
check("「一句话」不超过 70 字（再长就不是一句话了）", not long_sum,
      "；".join(f"{n}({k})" for n, k in long_sum))

# --- 「常问」：学生开口的样子，检索就靠它把短问句拉回对的篇目 ---
QS = [(d["name"], R.doc_questions(d["text"])) for d in DOCS]
few = [(n, len(q)) for n, q in QS if len(q) < 3]
check("每篇至少 3 条「常问」问法", not few, "；".join(f"{n}({k})" for n, k in few))

bad_len = [(n, q) for n, qs in QS for q in qs if not (4 <= len(q) <= 24)]
check("问法都是 4~24 字的短问句（太长像公文，太短没有信息）", not bad_len,
      "；".join(f"{n}·{q}({len(q)})" for n, q in bad_len))

with_qm = [(n, q) for n, qs in QS for q in qs if "？" in q or "?" in q]
check("问法不写问号（问号会跟着进向量，还容易被念进语音）", not with_qm,
      "；".join(f"{n}·{q}" for n, q in with_qm))

same_as_sum = [(n, q) for n, qs in QS for q in qs if q in R.doc_summary(
    next(d["text"] for d in DOCS if d["name"] == n))]
check("问法不是「一句话」的复制（复制了等于没加锚点）", not same_as_sum,
      "；".join(f"{n}·{q}" for n, q in same_as_sum))

dup_in_doc = []
for n, qs in QS:
    if len(set(qs)) != len(qs):
        dup_in_doc.append(n)
check("同一篇里不重复列同一条问法", not dup_in_doc, "、".join(dup_in_doc))

# ===========================================================================
section("② 结构：不许把表格压成一列字")
bad_flat = []
for d in DOCS:
    lines = [l.strip() for l in d["text"].splitlines() if l.strip()]
    run = best = 0
    for ln in lines:
        # 「短 + 无标点」是单元格的典型形态；正文句子通常带标点。
        # 以 `|` 开头的行是**真的 markdown 表格**，不是被压平的数据 ——
        #   评分细则里「| 记过 | −5 |」这种两列窄表连着九行，按字符长度判会误伤。
        #   被压平的长这样：一行一个词、没有竖线，那种才该拦。
        if ln.startswith("|"):
            run = 0
            continue
        if len(ln) <= 18 and not re.search(r"[。！？；：，,]", ln):
            run += 1
            best = max(best, run)
        else:
            run = 0
    if best >= 9:
        bad_flat.append(f"{d['name']}(连续 {best} 行)")
check("没有被压平的表格（连续短行 < 9 行）", not bad_flat, "、".join(bad_flat))

# 表格本身要能读：同一张表里每行的列数一致
bad_table = []
for d in DOCS:
    block, width = [], None
    for ln in d["text"].splitlines() + [""]:
        if ln.strip().startswith("|"):
            block.append(ln)
            continue
        if block:
            cols = {row.count("|") for row in block if not re.match(r"^\|[\s:|-]+\|$", row.strip())}
            if len(cols) > 1:
                bad_table.append(f"{d['name']}({sorted(cols)})")
            block, width = [], None
check("markdown 表格的列数一致", not bad_table, "、".join(bad_table))

empty_sec = []
for d in DOCS:
    lines = d["text"].splitlines()
    for i, ln in enumerate(lines):
        if not re.match(r"^#{2,3}\s+", ln):
            continue
        level = len(ln) - len(ln.lstrip("#"))
        body, deeper = [], False
        for nxt in lines[i + 1:]:
            m = re.match(r"^(#{1,3})\s+", nxt)
            if m:
                # 紧跟一个更深的标题是合法的（「二、第一学期」→「### 关键日期」）
                deeper = len(m.group(1)) > level
                break
            body.append(nxt.strip())
        if not any(body) and not deeper:
            empty_sec.append(f"{d['name']}·{ln.strip('# ')}")
check("没有空小节（标题下面必须有正文或更深的小标题）", not empty_sec, "、".join(empty_sec))

# 标题层级：出现了 ### 就必须先有 ##
bad_level = []
for d in DOCS:
    seen_h2 = False
    for ln in d["text"].splitlines():
        if re.match(r"^##\s+", ln):
            seen_h2 = True
        elif re.match(r"^###\s+", ln) and not seen_h2:
            bad_level.append(d["name"])
            break
check("标题层级不跳级（### 之前要有 ##）", not bad_level, "、".join(bad_level))

# ===========================================================================
section("③ 去重：同文的两篇必须自己说明")
bodies = {}
for d in DOCS:
    body = "\n".join(l for l in d["text"].splitlines()
                     if not l.startswith((">", "#"))).strip()
    bodies.setdefault(body, []).append(d["name"])
dups = [names for names in bodies.values() if len(names) > 1]
undeclared = []
for names in dups:
    for n in names[1:]:
        doc = next(d for d in DOCS if d["name"] == n)
        if "同文" not in doc["text"][:500]:
            undeclared.append(n)
check("正文完全相同的篇目已在头部注明「同文」", not undeclared, "、".join(undeclared))
if dups:
    print("  [INFO] 同文篇目：" + "；".join(" = ".join(x) for x in dups))

# ===========================================================================
section("④ 规模与覆盖")
check("语料不少于 30 篇", len(DOCS) >= 30, f"{len(DOCS)} 篇")
chunks = R.build_chunks()
check("切块数在合理区间（每篇 2~6 块）",
      2 * len(DOCS) <= len(chunks) <= 6 * len(DOCS), f"{len(chunks)} 块 / {len(DOCS)} 篇")
avg = sum(len(c["text"]) for c in chunks) / max(1, len(chunks))
check("平均块长在 120~400 字之间（太短没信息，太长被截断）", 120 <= avg <= 400, f"{avg:.0f} 字")

# 表格块必须**自带表头**：20 行的周次表一定要切成 2~3 块，
# 续块如果只剩「| 第 8 周 | | …」，模型只能猜哪列是周次。
bad_tbl_chunk = []
for c in chunks:
    lines = c["text"].lstrip().splitlines()
    if not lines or not lines[0].startswith("|"):
        continue
    if len(lines) < 2 or not re.match(r"^\|[\s:|-]+\|$", lines[1].strip()):
        bad_tbl_chunk.append(f"{c['source']}·{c['section']}（首行 {lines[0][:16]}）")
check("表格块都以「列名行 + 分隔行」开头（续块补了表头）",
      not bad_tbl_chunk, "、".join(bad_tbl_chunk))

print()
print("=" * 60)
print(f"结论: {_passed} 通过 / {_failed} 失败")
print("=" * 60)
sys.exit(1 if _failed else 0)
