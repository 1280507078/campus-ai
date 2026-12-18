# -*- coding: utf-8 -*-
"""多轮约束状态的守卫测试（不调模型）。

「太满了，改成一小时」这类句子没有科目，必须显式带上「科目沿用上一轮」，
否则模型会从零重排。这里验规则本身 + 接入点，不验模型输出。
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "backend"))

from services.dialog_state import constraint_note, _minutes   # noqa: E402

passed = failed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        failed += 1
        print(f"  [FAIL] {name}" + (f"  {detail}" if detail else ""))


print("== 1. 时长解析 ==")
check("一小时 → 60", _minutes("改成一小时") == 60, str(_minutes("改成一小时")))
check("四十分钟 → 40", _minutes("太满了，减到四十分钟") == 40, str(_minutes("太满了，减到四十分钟")))
check("两小时 → 120", _minutes("延长到两小时") == 120, str(_minutes("延长到两小时")))
check("两小时四十分钟 = 160（复合时长相加）", _minutes("两小时四十分钟") == 160,
      str(_minutes("两小时四十分钟")))

print("\n== 2. 触发条件 ==")
n1 = constraint_note("太满了，改成一小时", ["这周末复习高数"])
check("改时长：带上 60 分钟", "60 分钟" in n1, n1[:60])
check("改时长：要求沿用上一轮原话", "高数" in n1 and "沿用" in n1)
check("改时长：明确不许换科目", "不要换科目" in n1 and "不要从零重排" in n1)

n2 = constraint_note("改成下周", ["这周末复习高数"])
check("改日期：带上「下周」", "下周" in n2 and "高数" in n2, n2[:50])

check("无上一轮不触发", constraint_note("太满了", []) == "")
check("本轮自己点了科目不触发",
      constraint_note("改成一小时，复习英语", ["这周末复习高数"]) == "")
check("长句不抢话",
      constraint_note("这周末复习高数，每天一小时，周六下午留出来打球，周日晚上复盘",
                      ["复习高数"]) == "")
check("没有变更词不触发", constraint_note("这周末复习高数", ["复习英语"]) == "")
check("只有变更词、认不出改什么 → 不猜",
      constraint_note("改一下吧", ["复习高数"]) == "")

print("\n== 3. 接入点 ==")
planner_py = (ROOT / "backend" / "routers" / "planner.py").read_text(encoding="utf-8")
check("planner 调用了 constraint_note", "constraint_note(goal, prev)" in planner_py)
check("约束写进 ctx_line", "_ds_note" in planner_py and "ctx_line" in planner_py)

print("\n" + "=" * 56)
print(f"  结论: {passed} 通过 / {failed} 失败")
print("=" * 56)
raise SystemExit(1 if failed else 0)
