#!/usr/bin/env python3
"""语料词典（口语 -> 文档用词）的守卫测试。

跑法：python tools/test_docs_lexicon.py

## 为什么要测

这张表同时喂两个地方：**检索前的查询扩展**与**向量为空时的文件名兜底**。
它坏了不会报错，只会让某类问句悄悄答不上来：

  · 表里写了一个文件名里没有的词 -> 兜底永远定位不到，扩展也把语义带偏；
  · 同一个口语词挂在两个主题下 -> 扩展补哪个看顺序，结果时好时坏；
  · 扩展把「这学期」也算成校历 -> 问课表的人被拉到校历上。

所以这里钉的是**表与语料、表与自身的一致性**，不测模型、不连网。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

from services import docs_lexicon as L          # noqa: E402
from services import rag_docs as R              # noqa: E402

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
TITLES = [d["name"] for d in DOCS]

# ===========================================================================
section("① 表里的词必须真的出现在文件名里（否则兜底永远定位不到）")
missing = [core for core, _ in L.TOPICS if not any(core in t for t in TITLES)]
check("每个主题词都能在某篇文件名里找到", not missing, "、".join(missing) or f"{len(L.TOPICS)} 个主题")

check("别名表与主题表同源（键集合一致）",
      set(L.ALIAS) == {core for core, _ in L.TOPICS})
check("ALIAS 的每个键都指向同一组口语说法",
      all(L.ALIAS[core] == words for core, words in L.TOPICS))

# FACT_WORDS 是「口语 -> 正文里的原词」，判据与 TOPICS 不同：
#   它的词**不该**出现在文件名里（出现了就说明该进 TOPICS），但**必须**在正文里
#   —— 扩一个语料里没有的词，检索只会更差。
section("①.b 事实词表：词必须在正文里，且不该是主题词")
_corpus_text = ""
for _p in sorted((BACKEND / "data" / "campus_docs").glob("*.md")):
    _corpus_text += _p.read_text(encoding="utf-8", errors="ignore")
_fact_missing = [w for _, w in L.FACT_WORDS if w not in _corpus_text]
check("每个事实词都能在语料正文里找到", not _fact_missing,
      "、".join(_fact_missing) or f"{len(L.FACT_WORDS)} 条")
_fact_as_topic = [w for _, w in L.FACT_WORDS if any(w in t for t in TITLES)]
check("事实词不该同时是文件名主题（那样应该进 TOPICS）", not _fact_as_topic,
      "、".join(_fact_as_topic) or "OK")
_exp = {w: L.expand_query(words[0]) for words, w in L.FACT_WORDS}
check("口语说法真的能把事实词补进检索句",
      all(w in got for w, got in _exp.items()),
      str(_exp))

# ===========================================================================
section("② 一个口语词只能指向一个主题（指两个 = 命中看运气）")
seen: dict[str, str] = {}
conflict = []
for core, words in L.TOPICS:
    for w in words:
        if w in seen and seen[w] != core:
            conflict.append(f"{w}: {seen[w]} / {core}")
        seen[w] = core
check("没有口语词同时挂在两个主题下", not conflict, "；".join(conflict))

# ===========================================================================
section("③ 查询扩展：该补的补上，不该补的不动")
CASES = [
    # (原句, 必须补上的词, 不许出现的词)
    ("饭卡没钱了怎么充", "一卡通", ""),
    ("什么时候放寒假", "校历", ""),
    ("补考怎么申请", "缓考", ""),
    ("知网怎么用", "数字资源", ""),
    ("宿舍灯坏了找谁", "报修", ""),
    ("图书馆几点开门", "开放时间", ""),
    # 素质测评：口语说「综测」，文档写「素质测评」；问「加多少分」时
    #   不能被「四级」带去做四六级报名 —— 分值写在评分细则里。
    ("综测怎么算", "素质测评", ""),
    ("四级过了加多少分", "加分", "四六级"),
]
for q, want, deny in CASES:
    got = L.expand_query(q)
    ok = want in got and (not deny or deny not in got)
    check(f"「{q}」补上「{want}」", ok, got)

# 已经在问文档词了，就不再补一遍（补了等于把权重压到这个词上）
same = L.expand_query("一卡通怎么充值")
check("原句已有文档词时不重复补", same.count("一卡通") == 1, same)

# 扩展只用于检索：它不该改写出大量别的主题
for q in ("帮我排个复习计划", "今天天气怎么样", "这学期有哪几门课", "明天有几节课"):
    check(f"与语料无关的问句不扩展「{q}」", L.expand_query(q) == q, L.expand_query(q))

check("扩展最多补 2 个词",
      len(L.expand_query("饭卡丢了想借书还想问补考").split()) <= 3,
      L.expand_query("饭卡丢了想借书还想问补考"))

check("空串不抛异常", L.expand_query("") == "" and L.expand_query(None) == "")

# ===========================================================================
section("④ 与兜底检索同一口径")
from services.docs_fallback import local_doc_hits      # noqa: E402

for q, want_doc in (("饭卡怎么充钱", "一卡通"), ("什么时候放寒假", "校历"),
                    ("补考怎么报名", "缓考"), ("知网怎么进", "数字资源"),
                    ("当班委加几分", "素质测评"), ("志愿服务时长怎么加分", "素质测评")):
    hits = local_doc_hits(q)
    src = hits[0]["source"] if hits else ""
    check(f"兜底「{q}」定位到《{want_doc}》", want_doc in src, src or "没命中")

# 兜底给整篇原文时，必须先把「一句话」摆出来 —— 否则模型只能自己归纳
hits = local_doc_hits("什么时候放寒假")
check("兜底文本带「一句话」结论", bool(hits) and hits[0]["text"].startswith("一句话："),
      (hits[0]["text"][:20] if hits else "没命中"))
check("兜底文本不含维护者元信息（> 来源：…）",
      bool(hits) and "> 来源" not in hits[0]["text"])

# ===========================================================================
section("⑤ 切块带上下文头，但正文保持干净")
chunks = R.build_chunks()
check("每块都有 embed_text", all(c.get("embed_text") for c in chunks), f"{len(chunks)} 块")
check("上下文头以《文档名》开头",
      all(c["embed_text"].startswith("《") for c in chunks))
bad_head = [c for c in chunks if c["source"] not in c["embed_text"]]
check("上下文头里带文档名（短查询靠它命中）", not bad_head, f"{len(bad_head)} 块缺")
check("text 里不混入上下文头（给用户看的要是正文）",
      all("embed_text" in c and c["text"] != c["embed_text"] for c in chunks))

SUMMED = [(d["name"], R.doc_summary(d["text"])) for d in DOCS if R.doc_summary(d["text"])]
check("每篇语料都有「一句话」", len(SUMMED) == len(DOCS),
      f"{len(SUMMED)}/{len(DOCS)} 篇")
lost_sum = [n for n, s in SUMMED
            if not any(s in c["embed_text"] for c in chunks if c["source"] == n)]
check("「一句话」都拼进了该篇的向量文本", not lost_sum, "、".join(lost_sum))

# 「常问」是短查询唯一的锚点：它要是没进向量，等于这一行白写
lost_q = [n for n, qs in ((d["name"], R.doc_questions(d["text"])) for d in DOCS)
          if qs and not any(all(q in c["embed_text"] for q in qs)
                            for c in chunks if c["source"] == n)]
check("「常问」问法都拼进了该篇的向量文本", not lost_q, "、".join(lost_q))

leak_q = [c["source"] for c in chunks if "常问：" in c["text"]]
check("「常问」不进正文（「查看依据」里不该是一串问句）", not leak_q,
      "、".join(sorted(set(leak_q))))

no_q = [d["name"] for d in DOCS if not R.doc_questions(d["text"])]
check("每篇语料都有「常问」", not no_q, "、".join(no_q))

print()
print("=" * 60)
print(f"结论: {_passed} 通过 / {_failed} 失败")
print("=" * 60)
sys.exit(1 if _failed else 0)
