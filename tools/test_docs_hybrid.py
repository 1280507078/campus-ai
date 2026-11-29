"""字面检索（BM25）与检索降级的契约。

这张表守两件事：

1. **字面通道本身**：真语料上问得出来、噪音问不出来。
   「图书馆几点开门」这类短问句是向量检索最不稳的一类 —— 它一旦也答不上，
   学生看到的就是「手册里没写」，而手册里写着。

2. **两条通道的接线**：向量不可用时必须落到字面通道（`mode="lexical"`），
   向量可用时字面结果**只填空位、不插队**（排序是逐条实测调出来的）。

全程不连 Qdrant、不调模型：Qdrant 客户端与 `glm_embed` 都由本文件替换。
   真连的话，本机 `.env` 里有真库、embedding 也可能欠费，结果不可复现。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

from services import bm25_docs, rag_docs           # noqa: E402
from services import qdrant as Q                   # noqa: E402

_fail = 0
_ok = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global _fail, _ok
    if cond:
        _ok += 1
        print(f"  ✓ {name}")
    else:
        _fail += 1
        print(f"  ✗ {name}" + (f"   [{extra}]" if extra else ""))


def _run(coro):
    return asyncio.run(coro)


def main() -> int:
    chunks = rag_docs.build_chunks()
    print(f"\n--- ① 索引覆盖：{len(chunks)} 块 ---")
    idx = bm25_docs.index()
    check("索引块数与语料切块数一致", len(idx["docs"]) == len(chunks),
          f"{len(idx['docs'])} vs {len(chunks)}")
    check("倒排表非空", len(idx["idf"]) > 500, str(len(idx["idf"])))
    check("平均文档长度大于 0", idx["avgdl"] > 0, str(idx["avgdl"]))

    print("\n--- ② 真问题要问得出来（top1 是哪一篇）---")
    # 这五条覆盖三种命中路径：常问（几点开门）、文件名（校历）、专有名词（一卡通）
    cases = {
        "图书馆几点开门": "图书馆开放时间",
        "寒假放到几号": "阳光学院2026-2027学年校历",
        "一卡通怎么充值": "校园一卡通线上充值指南",
        "补办学生证": "学生证补办流程",
        "医保怎么报销": "大学生医保参保与待遇",
    }
    for q, want in cases.items():
        hits = bm25_docs.search(q, top_k=4)
        got = hits[0]["source"] if hits else ""
        check(f"「{q}」→《{want}》", got == want, got or "无命中")

    print("\n--- ② b 排序要落在**正文写着答案**的那一块 ---")
    # 实测：问「寒假放到几号」，三块校历的篇头都带
    #   「1/21 起放寒假」（篇头附在每一块上），纯 BM25 只能按长度决胜，
    #   于是《节假日》（元旦 ）排第一，模型答成
    #   「寒假从 开始」—— 差 20 天，还带着出处。
    #   判据不是"命中哪篇"，而是"第一块的正文里有没有这句话"。
    _h = bm25_docs.search("寒假放到几号", top_k=2)
    check("★ 第一块正文里写着「寒假」",
          bool(_h) and "寒假" in _h[0]["text"],
          (_h[0]["text"][:60].replace("\n", " ") if _h else "无命中"))
    check("★ 第一块不是《节假日》那张表（元旦 ≠ 寒假）",
          bool(_h) and "元旦" not in _h[0]["text"],
          (_h[0]["text"][:40].replace("\n", " ") if _h else ""))
    # 同一篇文档里换一节，答案也不能串
    _h2 = bm25_docs.search("图书馆几点开门", top_k=3)
    check("★ 图书馆类问题 top3 里有《图书馆开放时间》",
          any("图书馆开放时间" in x["source"] for x in _h2),
          str([x["source"] for x in _h2]))

    print("\n--- ③ 噪音不许硬凑 ---")
    for q in ("asdfgh", "量子计算机的制冷方案", "zzzz"):
        check(f"「{q}」返回空", bm25_docs.search(q, top_k=4) == [],
              str(bm25_docs.search(q, top_k=4))[:80])

    print("\n--- ④ 结果结构与同篇去重 ---")
    hits = bm25_docs.search("图书馆几点开门", top_k=4)
    check("字段与 search_docs 同构",
          bool(hits) and {"text", "source", "section", "bm25", "lex"} <= set(hits[0]),
          str(list(hits[0]) if hits else []))
    _srcs: dict = {}
    for h in hits:
        _srcs[h["source"]] = _srcs.get(h["source"], 0) + 1
    check("同一篇最多 2 块（防止 4 个位置被一篇占满）",
          all(v <= 2 for v in _srcs.values()), str(_srcs))
    check("按 bm25 降序", all(hits[i]["bm25"] >= hits[i + 1]["bm25"]
                              for i in range(len(hits) - 1)),
          str([h["bm25"] for h in hits]))

    print("\n--- ⑤ 索引可重建（语料重新导入后）---")
    first = id(bm25_docs.index())
    bm25_docs.reset()
    second = id(bm25_docs.index())
    check("reset 之后重建出的是新对象", first != second)
    check("重建后仍能命中", bool(bm25_docs.search("校历在哪看", top_k=2)))

    # ---- 接线：向量通道可用 / 不可用 ----
    import services.glm as glm_mod

    class _Pt:
        def __init__(self, text, score):
            self.payload = {"text": text, "source": "假文档", "section": "假小节"}
            self.score = score

    class _Resp:
        def __init__(self, pts):
            self.points = pts

    class _Client:
        def __init__(self, pts):
            self._pts = pts
            self.calls = 0               # 走没走网络，用计数来判断

        def query_points(self, **_kw):
            self.calls += 1
            return _Resp(self._pts)

    _orig = (Q.get_qdrant, Q._ensure_collection, Q.is_configured, glm_mod.glm_embed)

    async def _no_vec(_texts, **_kw):
        return []

    try:
        Q.is_configured = lambda: True
        Q._ensure_collection = lambda dim, name: True

        print("\n--- ⑥ 向量不可用 → 落字面通道 ---")
        Q.get_qdrant = lambda: _Client([])
        glm_mod.glm_embed = _no_vec
        _deg = _run(Q.search_docs("图书馆几点开门", top_k=4, dim=8))
        check("不返回空数组（这正是降级的意义）", bool(_deg), str(len(_deg)))
        check("mode 标成 lexical", bool(_deg) and _deg[0].get("mode") == "lexical",
              str(_deg[0].get("mode")) if _deg else "")
        check("cos 为 0（没有走过向量）", bool(_deg) and _deg[0].get("cos") == 0.0,
              str(_deg[0].get("cos")) if _deg else "")
        check("命中的是图书馆那篇",
              bool(_deg) and "图书馆" in (_deg[0].get("source") or ""),
              (_deg[0].get("source") if _deg else ""))
        check("噪音问句在降级态也不硬凑",
              _run(Q.search_docs("量子计算机的制冷方案", top_k=4, dim=8)) == [])

        print("\n--- ⑦ 向量可用 → 字面只填空位、不插队 ---")
        async def _has_vec(texts, **_kw):
            return [[0.1] * 8 for _ in texts]

        glm_mod.glm_embed = _has_vec
        # 向量只给 1 条，剩下 3 个位置应由字面通道补上
        Q.get_qdrant = lambda: _Client([_Pt("寒假自 2027 年 1 月 21 日起。", 0.61)])
        _mix = _run(Q.search_docs("寒假放到几号", top_k=4, dim=8))
        # 字面通道同一篇最多给 2 块，所以 1（向量）+ 2（同篇两块）= 3 条是正常的
        check("空位被补上了（≥2 条）", len(_mix) >= 2, str(len(_mix)))
        check("★ 第一条仍是向量给的（字面不插队）",
              bool(_mix) and _mix[0].get("mode") == "vector",
              str(_mix[0].get("mode")) if _mix else "")
        check("补位条目标成 hybrid",
              any(h.get("mode") == "hybrid" for h in _mix),
              str([h.get("mode") for h in _mix]))
        check("补位不重复正文",
              len({h["text"] for h in _mix}) == len(_mix))

        print("\n--- ⑧ 同一句话问第二遍不再走网络（检索结果缓存）---")
        # 单次 query_points 实测 413ms（本项目的 Qdrant 在澳洲），同一句话
        #   重复问时这 400ms 就白等在 AI 首字前面。缓存只认「问句 + top_k +
        #   门槛 + 维度」，语料/模型一变就由 reset 清掉。
        Q.reset_docs_cache()
        _cc = _Client([_Pt("图书馆开放时间：7:00-22:00。", 0.62)])
        Q.get_qdrant = lambda: _cc
        glm_mod.glm_embed = _has_vec
        _r1 = _run(Q.search_docs("图书馆几点开门", top_k=4, dim=8))
        _r2 = _run(Q.search_docs("图书馆几点开门", top_k=4, dim=8))
        check("第一次走网络", _cc.calls == 1, str(_cc.calls))
        check("第二次命中缓存，没有多发请求", _cc.calls == 1, str(_cc.calls))
        check("两次结果一致", _r1 == _r2)
        _r2[0]["text"] = "被下游改过"
        _r3 = _run(Q.search_docs("图书馆几点开门", top_k=4, dim=8))
        check("返回的是副本（下游改动不回流）", _r3[0]["text"] != "被下游改过")
        _run(Q.search_docs("图书馆几点开门", top_k=3, dim=8))
        check("top_k 不同不共用缓存", _cc.calls == 2, str(_cc.calls))

        _miss0 = Q.docs_cache_stats()["miss"]
        glm_mod.glm_embed = _no_vec
        _run(Q.search_docs("宿舍报修找谁", top_k=4, dim=8))
        _run(Q.search_docs("宿舍报修找谁", top_k=4, dim=8))
        check("★ 降级结果不进缓存（否则一次 429 会粘十分钟）",
              Q.docs_cache_stats()["miss"] - _miss0 >= 2,
              str(Q.docs_cache_stats()["miss"] - _miss0))
        Q.reset_docs_cache()
        check("reset 后缓存为空", Q.docs_cache_stats()["size"] == 0)

        print("\n--- ⑨ 未配置向量库仍返回 []（老契约不变）---")
        Q.is_configured = lambda: False
        check("未配置 → []", _run(Q.search_docs("休学需要什么材料")) == [])
    finally:
        Q.get_qdrant, Q._ensure_collection, Q.is_configured, glm_mod.glm_embed = _orig

    print(f"\n结论：{_ok} 通过，{_fail} 失败")
    return 1 if _fail else 0


if __name__ == "__main__":
    sys.exit(main())
