"""held-out 评测：换一批没参与调参的问法，看拒答还准不准。

## 为什么要单独一套
`tools/eval_docs.py` 的负样本是编写 `_NO_DOC_TOPICS` 时用过的，属于**开卷考**。
本集的 30 条负样本与 41 条边界问法在写规则、调阈值时都不许看，
只用来报「换一批没见过的题」的分数。

## 报哪几个数
- **检索层**：候选为空（`bm25_docs.search` 没有过门槛的块）→ 直接拒答；
- **门控层**：有候选，但通用特征判定「讲的不是这件事」（`services/refusal_gate.py`）；
- **合计**：两者取并集，即「不调模型就能挡住」的比例；
- **误拒**：边界问法被上面两层挡掉的数量，目标 0。

## 口径
只走**字面通道**（离线、秒级、不消耗 embedding 额度），与 `eval_docs.py` 一致。
向量通道另有其门槛，不在本脚本的结论范围内。

用法：
    python tools/eval_docs_holdout.py # 跑一次，打印报告
    python tools/eval_docs_holdout.py --check # 断言：误拒 0 且合计不低于下限
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from services import bm25_docs  # noqa: E402
from services import refusal_gate  # noqa: E402
from services.docs_lexicon import expand_query  # noqa: E402
from services.study_agent import _no_doc_topic  # noqa: E402

CASES = ROOT / "backend" / "eval" / "docs_cases_holdout.json"
REPORTS = ROOT / "reports"

# 本集的指纹：改动题库会立刻显形，避免有人「顺手改两条让它变绿」。
HOLDOUT_SHA256 = "9ea5ae30442154c8bd8e743947344e1de6e2c481230817d517cb7737b328e5e2"

# 合计拒答率下限。低于它说明门控退化了（不是题库变难了 —— 题库有指纹）。
MIN_REFUSE = 0.60


def _sha(cases: list) -> str:
    raw = json.dumps([c["q"] for c in cases], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _load() -> list:
    data = json.loads(CASES.read_text(encoding="utf-8"))
    return data["cases"]


def run() -> dict:
    cases = _load()
    neg = [c for c in cases if c["kind"] == "refuse"]
    pos = [c for c in cases if c["kind"] == "answer"]

    neg_rows = []
    for c in neg:
        hits = bm25_docs.search(expand_query(c["q"]), top_k=4)
        empty = not hits
        gate = refusal_gate.should_refuse(c["q"], hits)
        neg_rows.append({
            "q": c["q"], "topic": c.get("topic", ""),
            "empty": empty, "gate": gate, "refused": empty or gate,
            "risk": refusal_gate.risk(c["q"], hits),
            "hit": hits[0]["source"] if hits else "",
            "topic_table": bool(_no_doc_topic(c["q"])),
        })

    pos_rows = []
    for c in pos:
        hits = bm25_docs.search(expand_query(c["q"]), top_k=4)
        empty = not hits
        gate = refusal_gate.should_refuse(c["q"], hits)
        gold_in = any(h["source"] == c["gold"] for h in hits)
        pos_rows.append({
            "q": c["q"], "gold": c["gold"], "empty": empty, "gate": gate,
            "refused": empty or gate, "gold_in_4": gold_in,
            "risk": refusal_gate.risk(c["q"], hits),
        })

    def ratio(rows, key):
        return round(sum(1 for r in rows if r[key]) / len(rows), 3) if rows else 0.0

    return {
        "holdout_sha256": _sha(cases),
        "n_neg": len(neg), "n_pos": len(pos),
        "retrieval_refuse": ratio(neg_rows, "empty"),
        "gate_refuse": round(sum(1 for r in neg_rows if r["gate"] and not r["empty"])
                             / len(neg_rows), 3),
        "refuse_total": ratio(neg_rows, "refused"),
        "false_refuse": ratio(pos_rows, "refused"),
        "false_n": sum(1 for r in pos_rows if r["refused"]),
        "gold_in_4": ratio(pos_rows, "gold_in_4"),
        "topic_table_on_holdout": sum(1 for r in neg_rows if r["topic_table"]),
        "neg_rows": neg_rows,
        "pos_rows": pos_rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="断言误拒 0 且合计达标")
    args = ap.parse_args()

    r = run()
    print("== held-out（字面通道，top4） ==")
    print(f"  负样本 {r['n_neg']} / 边界问法 {r['n_pos']}")
    print(f"  检索层拒答 {r['retrieval_refuse']:.3f}")
    print(f"  门控层追加 {r['gate_refuse']:.3f}")
    print(f"  合计拒答   {r['refuse_total']:.3f}")
    print(f"  误拒       {r['false_refuse']:.3f}（{r['false_n']} 条）")
    print(f"  金标在候选前 4 {r['gold_in_4']:.3f}")
    print(f"  话题表命中 held-out 负样本 {r['topic_table_on_holdout']} 条（应为 0）")

    if r["false_n"]:
        print("\n  误拒明细：")
        for row in r["pos_rows"]:
            if row["refused"]:
                why = "检索为空" if row["empty"] else f"门控 risk={row['risk']:.2f}"
                print(f"    - {row['q']}（{why}）")

    missed = [x for x in r["neg_rows"] if not x["refused"]]
    if missed:
        print("\n  仍会照答的负样本：")
        for row in missed:
            print(f"    - {row['q']} → {row['hit'] or '（空）'} risk={row['risk']:.2f}")

    REPORTS.mkdir(exist_ok=True)
    from datetime import datetime
    out = REPORTS / f"docs_holdout_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n报告：{out}")

    if args.check:
        ok = True
        if r["false_n"] != 0:
            print(f"✗ 误拒 {r['false_n']} 条，应为 0")
            ok = False
        if r["topic_table_on_holdout"] != 0:
            print("✗ held-out 被话题表命中，说明题库已不再 held-out")
            ok = False
        if r["refuse_total"] < MIN_REFUSE:
            print(f"✗ 合计拒答 {r['refuse_total']:.3f} 低于下限 {MIN_REFUSE}")
            ok = False
        if HOLDOUT_SHA256 != "__FILL__" and _sha(_load()) != HOLDOUT_SHA256:
            print("✗ 题库指纹变了，请确认是有意修改并更新 HOLDOUT_SHA256")
            ok = False
        if not ok:
            return 1
        print("✓ held-out 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
