"""计划批量评测：30 组约束 × 5 套课表，跑**兜底计划**这条真实代码路径。

## 评什么
模型那条路不可离线复现（同一句两次结果不同），但兜底路径是纯函数：
`_local_plan` 拿到课表与约束，必须排出满足硬约束的计划。
这条路径正是「模型超时 / 没配 Key」时用户真正看到的东西，
它的合格率需要批量证据，单点断言不够。

## 怎么评分
把「已有安排：」这类**课表事实行**先剥掉（它不是学习任务，不该计入每日总量），
再交给 `services/plan_constraints.check` —— 与线上同一套判据，不另写一份。
评测自己再加三条：天数是否等于要求、科目是否出现、固定时段是否越界。

## 口径
- 起点固定为 （周一，第 13 周），不依赖运行当天；
- 课表用 `date`（星期锚点）+ `weeks`（周次）表达，与线上同构；
- 事件日用例会调用 `_drop_event_day`，与 `_plan_impl` 的处理顺序一致。

用法：
    python tools/eval_plan.py # 打印每类通过率
    python tools/eval_plan.py --check # 全部用例必须通过
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from routers import planner  # noqa: E402
from services import plan_constraints  # noqa: E402
from services.study_agent import parse_daily_window  # noqa: E402

BASE = date(2026, 11, 30)          # 周一，第 13 周
REPORTS = ROOT / "reports"


def _c(weekday: str, start: str, end: str, name: str, weeks: str = "") -> dict:
    """一条课。`date` 是星期锚点，`weeks` 为空表示每周都上。"""
    return {"date": weekday, "start": start, "end": end, "name": name, "weeks": weeks}


TABLES = {
    "empty": [],
    "normal": [
        _c("2026-09-07", "08:00", "09:40", "高等数学"),
        _c("2026-09-08", "10:00", "11:40", "大学英语"),
        _c("2026-09-09", "14:00", "15:40", "数据结构"),
        _c("2026-09-10", "08:00", "09:40", "高等数学"),
        _c("2026-09-11", "10:00", "11:40", "大学英语"),
    ],
    "heavy": [
        _c("2026-09-07", "08:00", "11:40", "专业课"),
        _c("2026-09-07", "14:00", "17:40", "实验课"),
        _c("2026-09-08", "08:00", "11:40", "专业课"),
        _c("2026-09-08", "14:00", "17:40", "实验课"),
        _c("2026-09-09", "08:00", "11:40", "专业课"),
        _c("2026-09-09", "14:00", "17:40", "实验课"),
        _c("2026-09-10", "08:00", "11:40", "专业课"),
        _c("2026-09-10", "14:00", "17:40", "实验课"),
        _c("2026-09-11", "08:00", "11:40", "专业课"),
        _c("2026-09-11", "14:00", "17:40", "实验课"),
    ],
    "weekend": [
        _c("2026-09-12", "09:00", "11:40", "形势与政策"),
        _c("2026-09-13", "14:00", "16:40", "体育"),
    ],
    "biweekly": [
        # 第 13 周：周一的课已经结课，周三的课还在上
        _c("2026-09-07", "08:00", "09:40", "高等数学", "1-8周"),
        _c("2026-09-09", "14:00", "15:40", "数据结构", "9-16周"),
    ],
}

# (说明, 目标, 天数, 课表, 每日上限分钟, 期望出现的科目, 事件日)
CASES = [
    ("常规周·7 天", "这周复习高数", 7, "normal", 0, ["高数"], ""),
    ("常规周·每天一小时", "这周复习高数，每天一小时", 7, "normal", 60, ["高数"], ""),
    ("常规周·每天两小时", "这周复习高数，每天两小时", 7, "normal", 120, ["高数"], ""),
    ("常规周·每天半小时", "每天复习高数半小时", 7, "normal", 30, ["高数"], ""),
    ("常规周·每天 90 分钟", "每天复习高数 90 分钟", 7, "normal", 90, ["高数"], ""),
    ("两科轮换", "接下来五天复习数据结构和英语", 5, "normal", 0,
     ["数据结构", "英语"], ""),
    ("两科轮换·带上限", "五天复习数据结构和英语，每天一个半小时", 5, "normal", 90,
     ["数据结构", "英语"], ""),
    ("空课表·3 天", "三天复习高数", 3, "empty", 0, ["高数"], ""),
    ("空课表·7 天", "这周复习高数", 7, "empty", 0, ["高数"], ""),
    ("空课表·每天一小时", "这周背单词，每天一小时", 7, "empty", 60, ["单词"], ""),
    ("满课·7 天", "这周复习高数", 7, "heavy", 0, ["高数"], ""),
    ("满课·每天一小时", "这周复习高数，每天一小时", 7, "heavy", 60, ["高数"], ""),
    ("满课·5 天", "五天复习高数", 5, "heavy", 0, ["高数"], ""),
    ("周末有课", "这周复习高数", 7, "weekend", 0, ["高数"], ""),
    ("周末有课·每天两小时", "这周复习高数，每天两小时", 7, "weekend", 120, ["高数"], ""),
    ("隔周课·周一已结课", "这周复习数据结构", 7, "biweekly", 0, ["数据结构"], ""),
    ("隔周课·每天一小时", "这周复习数据结构，每天一小时", 7, "biweekly", 60,
     ["数据结构"], ""),
    ("固定时段·晚七到九", "每天晚上七点到九点背单词", 7, "normal", 120, ["单词"], ""),
    ("固定时段·早七到八", "每天早上七点到八点背单词", 7, "normal", 60, ["单词"], ""),
    ("固定时段·晚八到十", "每天晚上八点到十点复习高数", 7, "normal", 120, ["高数"], ""),
    ("事件日·12/5 考试", "12月5号考试，复习高数", 6, "normal", 0, ["高数"], "2026-12-05"),
    ("事件日·满课", "12月5号考试，复习高数", 6, "heavy", 0, ["高数"], "2026-12-05"),
    ("截止型·下周五交报告", "下周五之前交实验报告", 5, "normal", 0, ["实验报告"], ""),
    ("六级·7 天", "这周准备六级", 7, "normal", 0, ["六级"], ""),
    ("考研数学·7 天", "这周复习考研数学", 7, "heavy", 0, ["考研数学"], ""),
    ("三天·每天一小时", "三天复习高数，每天一小时", 3, "normal", 60, ["高数"], ""),
    ("五天·每天两小时", "五天复习英语，每天两小时", 5, "normal", 120, ["英语"], ""),
    ("空课表·固定时段", "每天晚上七点到九点复习高数", 7, "empty", 120, ["高数"], ""),
    ("满课·固定时段", "每天晚上九点到十点背单词", 7, "heavy", 60, ["单词"], ""),
    ("隔周课·每天两小时", "这周复习数据结构，每天两小时", 7, "biweekly", 120,
     ["数据结构"], ""),
]

_DAY = re.compile(r"第\s*(\d+)\s*天（(\d{4}-\d{2}-\d{2})")
_SLOT = re.compile(r"(\d{1,2}):(\d{2})\s*[-~至]\s*(\d{1,2}):(\d{2})")

# 目标里的简称与课表里的全称都要认：「高数」和「高等数学」是同一门。
ALIASES = {
    "高数": ("高数", "高等数学"),
    "数据结构": ("数据结构",),
    "英语": ("英语",),
    "六级": ("六级",),
    "考研数学": ("考研数学",),
    "实验报告": ("实验报告",),
    "单词": ("单词",),
}


def _study_part(plan: str) -> str:
    """只留「逐日安排」：去掉目标行、说明行、课表事实与执行建议。

    为什么不能整份丢给 `plan_constraints`：目标行里可能写着「12月5号考试」，
    `_collect` 会把这句话里的日期当成一天（凭空多一天）；执行建议里的
    「留半天机动」又会被占位词规则命中。两处都不是计划的错，是口径没对齐。
    """
    text = plan.split("【执行建议】")[0]
    keep = []
    for ln in text.splitlines():
        if ln.startswith("【") or "已有安排" in ln:
            continue
        keep.append(ln)
    return "\n".join(keep)


def _days(plan: str) -> list:
    """[(iso, [(起, 止)])]，只认 `第 N 天（YYYY-MM-DD` 这种标题。"""
    out, cur = [], None
    for ln in plan.splitlines():
        m = _DAY.search(ln)
        if m:
            cur = m.group(2)
            out.append((cur, []))
            ln = ln[m.end():]
        if cur is None:
            continue
        s = _SLOT.search(ln)
        if s and "已有安排" not in ln:
            out[-1][1].append((int(s.group(1)) * 60 + int(s.group(2)),
                               int(s.group(3)) * 60 + int(s.group(4))))
    return out


def _window_slots(plan: str) -> list:
    """所有逐日时段（不含课表事实），用来检查固定时段有没有越界。"""
    return [seg for _, segs in _days(plan) for seg in segs]


def run() -> dict:
    rows = []
    for name, goal, days, table, cap, subjects, event in CASES:
        courses = TABLES[table]
        dw = parse_daily_window(goal)
        win = (dw["lo"], dw["hi"]) if dw else None
        plan = planner._local_plan(courses, goal, days, start=BASE,
                                   window=win, daily_min=cap or None)
        if event:
            plan = planner._drop_event_day(plan, goal, BASE, today=BASE)

        study = _study_part(plan)
        rows_day = _days(study)
        n_days = len(rows_day)
        # 事件日那天的块会被删掉，所以期望天数是「要求天数 - 1」
        expect_days = days - 1 if event else days
        issues = plan_constraints.check(
            study,
            plan_constraints.Constraints(max_days=expect_days, daily_cap_min=cap),
            base=BASE,
        )

        extra = []
        if n_days != expect_days:
            extra.append(f"排了 {n_days} 天，要求 {expect_days} 天")
        for s in subjects:
            if not any(a in plan for a in ALIASES.get(s, (s,))):
                extra.append(f"没出现「{s}」")
        if win:
            lo, hi = win
            bad = [(a, b) for a, b in _window_slots(plan) if a < lo or b > hi]
            if bad:
                extra.append(f"{len(bad)} 段越出固定时段")
        if event and any(d == event for d, _ in rows_day):
            extra.append(f"事件日 {event} 仍安排了任务")

        mins = [sum(b - a for a, b in segs) for _, segs in rows_day]
        rows.append({
            "name": name, "goal": goal, "days": days, "table": table,
            "cap": cap, "issues": issues + extra, "ok": not (issues or extra),
            "n_days": n_days, "plan_len": len(plan), "day_mins": mins,
        })
    n = len(rows)
    ok = sum(1 for r in rows if r["ok"])
    capped = [r for r in rows if r["cap"]]
    overrun = max([max(r["day_mins"] or [0]) - r["cap"] for r in capped] or [0])
    return {"base": BASE.isoformat(), "total": n, "passed": ok,
            "rate": round(ok / n, 3), "cap_cases": len(capped),
            "max_overrun": overrun, "rows": rows}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="有失败即退出 1")
    args = ap.parse_args()

    r = run()
    print("== 兜底计划批量评测 ==")
    print(f"  起点 {r['base']} · 用例 {r['total']} · 通过 {r['passed']}"
          f"（{r['rate'] * 100:.1f}%）")
    print(f"  带每日上限的 {r['cap_cases']} 组，最大超量 {r['max_overrun']} 分钟")
    by_table: dict = {}
    for row in r["rows"]:
        b = by_table.setdefault(row["table"], [0, 0])
        b[0] += 1
        b[1] += 1 if row["ok"] else 0
    for t, (n, k) in by_table.items():
        print(f"  {t:9s} {k}/{n}")

    bad = [x for x in r["rows"] if not x["ok"]]
    if bad:
        print("\n  失败用例：")
        for x in bad:
            print(f"    - {x['name']}：{'；'.join(x['issues'])}")

    REPORTS.mkdir(exist_ok=True)
    from datetime import datetime
    out = REPORTS / f"plan_eval_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n报告：{out}")

    if args.check and bad:
        print(f"✗ {len(bad)} 组未通过")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
