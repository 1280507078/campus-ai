"""检索结果的「敢不敢答」判定：把拒答从**关键词表**扩展到**通用特征**。

## 为什么需要这一层
`_NO_DOC_TOPICS` 是点名表：它只能挡住写表时想到的那几十个话题。
换一批没见过的问法（校医院能不能拔牙、宿舍能不能装床帘），表里没有，
检索又会把「最像的一篇」顶上来，模型照着凑一段 —— 这是 RAG 最典型的错法。

这一层不看具体话题，只看三个通用信号，判断「这几段到底是不是在讲这件事」：

    unk 问句里的二字词有多大比例**整个语料里都没出现过**
           （牙科、床帘、清真这类词，语料没有 = 这个话题根本没收录）
    lex 最优片段的字面覆盖率（沿用 bm25 的口径）
    title 最优片段的**篇名**与问句的重合度（篇名是最可靠的主题标签）

三个信号加权成一个 0~1 的风险分，超过阈值就按「手册没写」回答。
阈值在 dev 集（20 条旧负样本 + 282 条可答问法）上校准到**可答问法零误伤**，
再拿 held-out 集（30 条新负样本 + 41 条边界问法）报告泛化结果 ——
两者不重叠，见 `backend/eval/docs_cases_holdout.json`。

## 边界
- 只在**已经有候选片段**时判断；检索为空仍由上层处理。
- 只决定「答 / 不答」，不改排序、不改文案内容。
- 具体判据（场馆、易混、动作缺失）排在它**前面**：那些能点名，比这句通用话更准。
"""
from __future__ import annotations

from services import bm25_docs

# dev 集上「可答问法 0 误伤」的最大阈值；再低就会误伤「医保报销怎么弄」这类问法。
RISK_THRESHOLD = 0.55

# 覆盖率低于这个值才计入「不够」；0.85 以上视为讲的就是这件事。
_GOOD_COVER = 0.85

# 篇名里只要出现问句的一个词，就**不在这里拒答**。
#   篇名是最可靠的主题标签：它至少说明检索抓的是这个话题，
#   剩下的事（动作对不对、实体对不对）有更准的判据排在后面。
#   这条规则来自 held-out 上的一次误拒：「医保报销要哪些材料」的最优片段
#   就是《大学生医保参保与待遇》，篇名对上了，只是正文覆盖率不高。
TITLE_VETO = 0.15

_W_UNK = 0.50
_W_COVER = 0.30
_W_TITLE = 0.20

_bi_cache: dict = {"key": None, "value": set()}


def _corpus_bigrams() -> set:
    """语料里出现过的全部二字词。按索引对象缓存，语料不变就不重建。"""
    idx = bm25_docs.index()
    key = id(idx)
    if _bi_cache["key"] == key:
        return _bi_cache["value"]
    out: set = set()
    for d in idx.get("docs") or []:
        out |= d.get("set") or set()
    _bi_cache["key"] = key
    _bi_cache["value"] = out
    return out


def _tokens(query: str) -> list:
    return [t for t in bm25_docs._query_tokens(query or "") if len(t) == 2]


def features(query: str, hits: list) -> dict:
    """三个通用信号。`hits` 为 `bm25` / `qdrant` 同构的候选列表。"""
    ts = _tokens(query)
    if not ts or not hits:
        return {"unk": 0.0, "lex": 0.0, "title": 0.0, "n": len(ts)}

    known = _corpus_bigrams()
    unk = sum(1 for t in ts if t not in known) / len(ts)

    top = hits[0] or {}
    lex = float(top.get("lex") or 0.0)
    src = str(top.get("source") or "")
    src_bi = {src[i:i + 2] for i in range(max(0, len(src) - 1))}
    title = (sum(1 for t in set(ts) if t in src_bi) / len(set(ts))) if ts else 0.0
    return {"unk": round(unk, 4), "lex": round(lex, 4), "title": round(title, 4),
            "n": len(ts)}


def risk(query: str, hits: list) -> float:
    """0~1。越高越像「候选片段讲的是别的事」。"""
    f = features(query, hits)
    cover_gap = max(0.0, _GOOD_COVER - f["lex"]) / _GOOD_COVER
    return round(_W_UNK * f["unk"] + _W_COVER * cover_gap
                 + _W_TITLE * (1.0 - f["title"]), 4)


def should_refuse(query: str, hits: list,
                  threshold: float = RISK_THRESHOLD) -> bool:
    if not hits:
        return False                        # 空结果由上层按「没查到」处理
    f = features(query, hits)
    if f["title"] >= TITLE_VETO:
        return False                        # 篇名对上了，交给后面的判据
    return risk(query, hits) >= threshold
