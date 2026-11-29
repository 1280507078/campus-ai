# -*- coding: utf-8 -*-
"""计划批量评测的守卫：既守成绩，也守「评分器不是摆设」。

两类断言：
  ① **评测器自检**：造一份明显超量的计划，`plan_constraints` 必须报出来；
     造一份 3 天计划，天数统计必须是 3 —— 否则 30/30 可能只是判据没生效。
  ② **成绩**：30 组用例全过；带每日上限的用例，最大超量为 0 分钟。

第 ① 类比第 ② 类重要：一个永远返回「通过」的评分器也能让成绩单很好看。
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(HERE))

import eval_plan as E  # noqa: E402
from services import plan_constraints  # noqa: E402

passed = failed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        failed += 1
        print(f"  [FAIL] {name}" + (f"  {detail}" if detail else ""))


print("[1] 评测器自检")
BAD = ("· 第 1 天（2026-11-30 周一）\n"
       "    - 09:00-11:00 高数\n"
       "    - 14:00-16:00 高数\n")
_issues = plan_constraints.check(
    BAD, plan_constraints.Constraints(max_days=7, daily_cap_min=120), base=E.BASE)
check("超量计划必须被报出来", any("超过每天" in x for x in _issues), str(_issues))
check("天数统计认标题不认正文", len(E._days(BAD)) == 1, str(len(E._days(BAD))))

ADVICE = ("· 第 1 天（2026-11-30 周一）\n"
          "    - 09:00-10:00 高数\n"
          "【执行建议】\n"
          "3. 每周留半天机动、留一晚完全休息。\n")
check("执行建议里的「机动」不算占位任务",
      not plan_constraints.check(
          E._study_part(ADVICE),
          plan_constraints.Constraints(max_days=7, forbid_placeholder=True),
          base=E.BASE))

FACT = ("· 第 1 天（2026-11-30 周一）\n"
        "    - 已有安排：08:00-09:40 高等数学\n"
        "    - 10:00-11:00 高数\n")
_clean = E._study_part(FACT)
check("课表事实行被剥掉（不计入每日总量）", "已有安排" not in _clean)
_slots = E._window_slots(_clean)
check("剥掉事实后只剩一段 60 分钟", _slots == [(600, 660)], str(_slots))

print("[2] 成绩")
r = E.run()
check("30 组用例", r["total"] == 30, str(r["total"]))
check("全部通过", r["passed"] == r["total"], f"{r['passed']}/{r['total']}")
check("最大超量为 0 分钟", r["max_overrun"] == 0, f"{r['max_overrun']}")
_under = [row["name"] for row in r["rows"]
          if row["cap"] and max(row["day_mins"] or [0]) > row["cap"]]
check("没有一组超过每日上限", not _under, "；".join(_under[:3]))
_empty = [row["name"] for row in r["rows"]
          if row["n_days"] and max(row["day_mins"] or [0]) == 0]
check("没有出现「有标题、无任务」的空天", not _empty, "；".join(_empty[:3]))
check("起点固定，不随运行日期变", r["base"] == "2026-11-30", r["base"])

print(f"\n结论：{passed} 通过，{failed} 失败")
sys.exit(0 if failed == 0 else 1)
