# -*- coding: utf-8 -*-
"""
文档检索评测指标：Recall / MRR / 拒答准确率。  

评测方法：  
python tools/eval_docs.py  # 基线（字面通道原序）  
python tools/eval_docs.py --rerank  # 融合重排（默认权重）  
python tools/eval_docs.py --grid  # dev 搜索权重 → test 评分  
python tools/eval_docs.py --raw  # 关闭口语扩展（消融对照）  

口径说明：  
- 仅评测**字面通道**（`bm25_docs.search`）：离线、秒级、不消耗 embedding 资源，适合单次修改后快速验证。向量通道排序由 `services/qdrant.py` 的混合分计算。  
- 默认流程先通过 `docs_lexicon.expand_query`，与线上 `search_docs` 的字面补位路径一致；`--raw` 为原句直查，用于评估「口语扩展」的分数贡献。  
- answer 指标：top_k=5 中 gold 篇名首次出现的位置 → R@1 / R@3 / MRR@5。常问与改写用例**独立统计**，避免篇头引用导致分数虚高。  
- refuse 指标分两层统计：  
  ① `retrieval_refusal`：字面检索无结果；  
  ② `answer_refusal`：完整问答链路拒绝（命中 `_NO_DOC_TOPICS` 或检索为空）。  
  前者反映通道能力，后者反映用户实际体验。  
- 分数仅基于实际执行的用例，未执行的用例标记为「未测」，不填 0。  

输出文件：reports/docs_eval_<时间戳>.json
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "backend"))

from services import bm25_docs          # noqa: E402
from services import rerank_docs        # noqa: E402
from services.docs_lexicon import expand_query  # noqa: E402

CASES = ROOT / "backend" / "eval" / "docs_cases.json"
REPORTS = ROOT / "reports"
TOP_K = 5


def _load() -> list:
    data = json.loads(CASES.read_text(encoding="utf-8"))
    return data["cases"]


def _metrics(rows: list) -> dict:
    ans = [r for r in rows if r["kind"] == "answer"]
    ref = [r for r in rows if r["kind"] == "refuse"]
    r1 = sum(1 for r in ans if r["hit_rank"] == 1)
    r3 = sum(1 for r in ans if 0 < r["hit_rank"] <= 3)
    mrr = sum((1.0 / r["hit_rank"]) for r in ans if r["hit_rank"] > 0)
    ok_ref = sum(1 for r in ref if r["refused"])
    return {
        "answer_n": len(ans),
        "refuse_n": len(ref),
        "recall1": round(r1 / len(ans), 3) if ans else 0.0,
        "recall3": round(r3 / len(ans), 3) if ans else 0.0,
        "mrr5": round(mrr / len(ans), 3) if ans else 0.0,
        "refuse_acc": round(ok_ref / len(ref), 3) if ref else 0.0,
    }


def _group(rows: list, source: str) -> dict | None:
    sub = [r for r in rows if r["source"] == source]
    return _metrics(sub) if sub else None


def _topic_refused(query: str) -> bool | None:
    """问答链路会不会直接拒（整块话题未收录）。导入失败返回 None（未测）。"""
    try:
        from services.study_agent import _no_doc_topic
    except Exception:                       # noqa: BLE001
        return None
    return bool(_no_doc_topic(query))


def run(cases: list, use_rerank: bool = False, weights: dict | None = None,
        split: str | None = None, expand: bool = True) -> tuple[dict, list]:
    rows = []
    for c in cases:
        if split and c["split"] != split:
            continue
        q = expand_query(c["q"]) if expand else c["q"]
        hits = bm25_docs.search(q, top_k=TOP_K)
        if use_rerank:
            hits = rerank_docs.rank(c["q"], hits, weights)
        hit_rank = 0
        if c["kind"] == "answer":
            for i, h in enumerate(hits, 1):
                if h.get("source") == c["gold"]:
                    hit_rank = i
                    break
        rows.append({
            "q": c["q"], "kind": c["kind"], "gold": c.get("gold"),
            "source": c.get("source") or "question",
            "hit_rank": hit_rank,
            "empty": not hits,
            "refused": not hits,
            "hit": bool(hit_rank),
            "top": [h.get("source") for h in hits[:3]],
        })
    return _metrics(rows), rows


def _answer_refusal(rows: list) -> dict:
    ref = [r for r in rows if r["kind"] == "refuse"]
    if not ref:
        return {"n": 0, "ok": 0, "acc": None, "miss": []}
    ok, miss = 0, []
    for r in ref:
        t = _topic_refused(r["q"])
        good = r["empty"] or bool(t)
        if good:
            ok += 1
        else:
            miss.append(r["q"])
    return {"n": len(ref), "ok": ok, "acc": round(ok / len(ref), 3), "miss": miss}


def _grid(cases: list) -> tuple[dict, dict]:
    """dev 上粗搜权重；返回 (最佳权重, dev 指标)。"""
    best = (None, None, -1.0)
    grid = itertools.product(
        (0.24, 0.34, 0.44),      # lex
        (0.14, 0.24, 0.34),      # bm25
        (0.16, 0.26, 0.36),      # title
    )
    for lex, bm, title in grid:
        w = {**rerank_docs.DEFAULT_WEIGHTS, "lex": lex, "bm25": bm, "title": title}
        m, _ = run(cases, True, w, split="dev")
        # 重排只改顺序、不改门槛：拒答率对它不敏感，按「首位命中」为主打分，
        #   R@3 作为并列时的次键。
        score = m["recall1"] * 0.7 + m["recall3"] * 0.3
        if score > best[2]:
            best = (w, m, score)
    return best[0], best[1]


def _show(title: str, m: dict) -> None:
    print(f"  {title:<10} R@1 {m['recall1']:.3f}  R@3 {m['recall3']:.3f}  "
          f"MRR {m['mrr5']:.3f}  （n={m['answer_n']}）")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rerank", action="store_true", help="用融合重排")
    ap.add_argument("--grid", action="store_true", help="dev 搜权重，test 报分")
    ap.add_argument("--raw", action="store_true", help="不做口语扩展（消融）")
    args = ap.parse_args()
    expand = not args.raw

    cases = _load()
    base, rows = run(cases, expand=expand)
    ref = _answer_refusal(rows)
    print("== 基线（字面通道，top5，%s） ==" % ("含口语扩展" if expand else "原句"))
    print(f"  可答 {base['answer_n']} / 拒答 {base['refuse_n']}")
    _show("全部", base)
    qm, pm = _group(rows, "question"), _group(rows, "paraphrase")
    if qm:
        _show("常问", qm)
    if pm:
        _show("改写", pm)
    print(f"  检索层拒答 {base['refuse_acc']:.3f}"
          f"（{round(base['refuse_acc'] * base['refuse_n'])}/{base['refuse_n']} 条返回空）")
    if ref["acc"] is not None:
        print(f"  答案层拒答 {ref['acc']:.3f}（{ref['ok']}/{ref['n']} 条会被拦住或检索为空）")
        if ref["miss"]:
            print("  仍会答错的负样本：" + "、".join(ref["miss"]))

    result = {"baseline": base, "cases": len(cases),
              "expand": expand,
              "by_source": {"question": qm, "paraphrase": pm},
              "answer_refusal": ref}
    if args.rerank or args.grid:
        if args.grid:
            w, dev = _grid(cases)
            print("\n== dev 搜权重 ==")
            print("  " + json.dumps(w, ensure_ascii=False))
            _show("dev 重排", dev)
        else:
            w = rerank_docs.DEFAULT_WEIGHTS
        test_m, test_rows = run(cases, True, w, split="test", expand=expand)
        base_test, _ = run(cases, split="test", expand=expand)
        print("\n== test（重排 vs 基线） ==")
        _show("基线", base_test)
        _show("重排", test_m)
        worst = [r for r in test_rows if r["kind"] == "answer" and r["hit_rank"] != 1][:8]
        if worst:
            print("  仍未排第一的样例：")
            for r in worst:
                print(f"    - {r['q']} → {r['top']}")
        result.update({"weights": w, "rerank_test": test_m, "baseline_test": base_test})

    REPORTS.mkdir(exist_ok=True)
    out = REPORTS / f"docs_eval_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n报告：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
