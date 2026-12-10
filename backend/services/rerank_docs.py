"""文档块重排：可解释的特征融合（不引入 cross-encoder 模型）。

## 为什么不直接上 bge-reranker
交付包要「解压即用」，一个 300MB~1GB 的本地模型会明显拖慢体积与首次启动；
而本项目 48 篇、几百块的语料规模，**字面特征已经足够**区分「这篇讲这件事」
和「只是碰巧有同一个词」。真正缺的不是模型容量，是**评测与权重**。

## 特征（全部可解释，出问题能逐项打印）
- `lex` 问句二字组被这一块覆盖的比例
- `bm25` BM25 分（归一到 0~1，12 分封顶）
- `title` 问句与**文件名**的重合度：文件名是语料里最可靠的主题标签
- `section` 问句与小节名的重合度
- `head` 问句与块首 120 字的重合度：结论通常写在段首
- `len` 长度惩罚：60~400 字最合适，过短缺信息、过长稀释主题
- `rank` 原始次序先验：给 BM25 原序一个随名次线性衰减的小分。没有它时，
            融合分只差 0.01 也会把第 1 名踢到第 3 名之后，R@3 反而下降；
            有它之后 test 集 R@1 0.863→0.881、R@3 0.982 不降（dev 同理）。

权重由 `tools/eval_docs.py --grid` 在 dev 集上搜出，再用 test 集报告，
避免「在同一批数据上调参又报分」。`rank` 取 0.03：dev 在 0.02~0.035
这一段是平的，取中值，不去挑 test 上最高的那个点。
"""
from __future__ import annotations

import re

_PUNCT = re.compile(
    r"[\s，。！？、；：：「」『』（）()《》〈〉“”\"'·—…,.!?;:/\\|\[\]{}#*_+=~`]+")


def _grams(s: str) -> set[str]:
    s = _PUNCT.sub("", (s or "").lower())
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _cov(query: str, text: str) -> float:
    qg = _grams(query)
    if not qg:
        return 0.0
    return len(qg & _grams(text)) / len(qg)


DEFAULT_WEIGHTS = {
    "lex": 0.34,
    "bm25": 0.14,
    "title": 0.26,
    "section": 0.10,
    "head": 0.06,
    "len": 0.10,
    "rank": 0.03,
}


def rank(query: str, hits: list, weights: dict | None = None) -> list:
    """按融合分重排候选块；空输入原样返回。

    输出在原 dict 上多三个字段：`rr`（融合分）、`r_title`、`r_head`（便于排查）。
    """
    if not hits:
        return []
    w = {**DEFAULT_WEIGHTS, **(weights or {})}
    out = []
    n = len(hits)
    for i, h in enumerate(hits):
        text = h.get("text") or ""
        src = h.get("source") or ""
        sec = h.get("section") or ""
        lex = max(float(h.get("lex") or 0.0), _cov(query, text))
        bm = min(1.0, float(h.get("bm25") or 0.0) / 12.0)
        title = _cov(query, src)
        section = _cov(query, sec)
        head = _cov(query, text[:120])
        n_text = len(text)
        len_pen = 0.0 if 60 <= n_text <= 400 else min(1.0, abs(n_text - 230) / 600.0)
        prior = w["rank"] * (1 - i / max(1, n - 1))
        score = (w["lex"] * lex + w["bm25"] * bm
                 + w["title"] * title + w["section"] * section
                 + w["head"] * head + prior - w["len"] * len_pen)
        item = dict(h)
        item["rr"] = round(score, 4)
        item["r_title"] = round(title, 3)
        item["r_head"] = round(head, 3)
        out.append(item)
    out.sort(key=lambda x: (x["rr"], float(x.get("lex") or 0.0)), reverse=True)
    return out
