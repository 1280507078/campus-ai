# -*- coding: utf-8 -*-
"""held-out 拒答守卫：换一批没参与调参的题，分数还站得住吗。

守的是四件事：
  ① **题库没被污染**：30 条负样本一条都不在话题表里（`_no_doc_topic` 全为 None），
     题库指纹与 `eval_docs_holdout.py` 里写死的一致；
  ② **边界问法可答**：41 条的金标都在检索前 4，说明它们测的是门控，不是检索缺口；
  ③ **成绩**：误拒 0，合计拒答不低于 0.60；
  ④ **接线**：门控只依赖通用特征（不 import 话题表），且排在点名判据之后。

为什么要有第 ① 条：held-out 一旦被拿去调规则，它就不再是 held-out，
分数会虚高，而这个脚本正是用来防这件事的。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(HERE))

from eval_docs_holdout import HOLDOUT_SHA256, _sha, run  # noqa: E402
from services.study_agent import _no_doc_topic  # noqa: E402

passed = failed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        failed += 1
        print(f"  [FAIL] {name}" + (f"  {detail}" if detail else ""))


CASES = json.loads((ROOT / "backend" / "eval" / "docs_cases_holdout.json")
                   .read_text(encoding="utf-8"))["cases"]
NEG = [c for c in CASES if c["kind"] == "refuse"]
POS = [c for c in CASES if c["kind"] == "answer"]

print("[1] 题库结构与 held-out 性质")
check("30 条负样本", len(NEG) == 30, str(len(NEG)))
check("41 条边界问法", len(POS) == 41, str(len(POS)))
check("每条负样本都写了话题名", all(c.get("topic") for c in NEG))
check("每条边界问法都有金标篇名", all(c.get("gold") for c in POS))
_led = [c["q"] for c in NEG if _no_doc_topic(c["q"])]
check("负样本全部不在话题表里（未被污染）", not _led, "；".join(_led[:3]))
check("题库指纹与脚本一致", _sha(CASES) == HOLDOUT_SHA256,
      _sha(CASES)[:12])

print("[2] 跑一遍，看泛化成绩")
r = run()
check("边界问法金标都在候选前 4（测的是门控，不是检索缺口）",
      r["gold_in_4"] == 1.0, f"{r['gold_in_4']:.3f}")
check("误拒为 0", r["false_n"] == 0,
      "；".join(x["q"] for x in r["pos_rows"] if x["refused"])[:80])
check("合计拒答不低于 0.60", r["refuse_total"] >= 0.60,
      f"{r['refuse_total']:.3f}")
check("门控确实贡献了增量（不是全靠检索为空）",
      r["gate_refuse"] > 0.20, f"{r['gate_refuse']:.3f}")

print("[3] 接线与边界")
SRC = (ROOT / "backend" / "services" / "refusal_gate.py").read_text(encoding="utf-8")
check("门控不依赖话题表（只吃通用特征）",
      "study_agent" not in SRC and "refusals" not in SRC)
AGENT = (ROOT / "backend" / "services" / "study_agent.py").read_text(encoding="utf-8")
check("ask_docs 里接了门控", "refusal_gate.should_refuse" in AGENT)
_pos_gate = AGENT.find("refusal_gate.should_refuse")
_pos_miss = AGENT.find("if _miss:")
check("门控排在「动作缺失」之后（能点名就先点名）",
      0 < _pos_miss < _pos_gate)
check("阈值与篇名否决都写成了常量",
      "RISK_THRESHOLD = 0.55" in SRC and "TITLE_VETO = 0.15" in SRC)

print(f"\n结论：{passed} 通过，{failed} 失败")
sys.exit(0 if failed == 0 else 1)
