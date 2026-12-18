# -*- coding: utf-8 -*-
"""计划硬约束的属性测试：随机造 300 份计划，检查校验器不漏报、不误报。

不用 hypothesis（交付包不装额外依赖）：固定种子的 random 同样可复现，
失败时打印种子与那份计划，能直接重放。
"""
from __future__ import annotations

import random
import sys
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "backend"))

from services.plan_constraints import Constraints, check, satisfied   # noqa: E402

BASE = date(2026, 11, 27)
WEEK = "一二三四五六日"
passed = failed = 0


def check_case(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
    else:
        failed += 1
        print(f"  [FAIL] {name}  {detail}")


def make_plan(rng: random.Random, n_days: int, cap: int) -> tuple[str, dict]:
    """随机造一份计划；返回 (文本, {iso: 分钟})。"""
    lines, used = [], {}
    for i in range(n_days):
        d = BASE + timedelta(days=i)
        lines.append(f"**{d.isoformat()}（周{WEEK[d.weekday()]}）**")
        used[d.isoformat()] = 0
        for _ in range(rng.randint(0, 3)):
            dur = rng.choice([15, 30, 45, 60, 90, 120])
            start = rng.randint(7 * 60, 21 * 60)
            end = min(start + dur, 23 * 60 + 30)
            if end <= start:
                continue
            h1, m1 = divmod(start, 60)
            h2, m2 = divmod(end, 60)
            lines.append(f"- {h1:02d}:{m1:02d}-{h2:02d}:{m2:02d}：复习高数")
            used[d.isoformat()] += end - start
    return "\n".join(lines), used


rng = random.Random(20261127)
print("== 属性测试：随机计划 × 硬约束 ==")
for case in range(300):
    n_days = rng.randint(1, 10)
    cap = rng.choice([60, 90, 0])
    plan, used = make_plan(rng, n_days, cap)
    c = Constraints(max_days=7, daily_cap_min=cap, forbid_placeholder=False)
    issues = check(plan, c, BASE)

    over = {iso for iso, m in used.items() if cap and m > cap}
    got_over = {x.split(" ")[0] for x in issues if "超过每天" in x}
    check_case(f"#{case} 超限日期集合一致", over == got_over, f"{over} vs {got_over}")
    check_case(f"#{case} 天数上限", (n_days > 7) == any("超过上限" in x for x in issues),
               f"n={n_days} issues={issues}")

    # 事件日：随便挑一天，若计划里有内容就必须报
    ev = (BASE + timedelta(days=rng.randint(0, n_days - 1))).isoformat()
    c2 = Constraints(max_days=99, exclude_dates=(ev,), forbid_placeholder=False)
    got = check(plan, c2, BASE)
    need = any(x.startswith(ev) and "事件日" in x for x in got)
    check_case(f"#{case} 事件日必报", need == (used.get(ev, 0) > 0),
               f"ev={ev} issues={got}")

print("\n== 误报与边界 ==")
ok_plan = ("**2026-11-27（周五）**\n- 08:00-09:00：复习高数\n\n"
           "**2026-11-28（周六）**\n- 10:00-11:00：复习英语")
ok_c = Constraints(max_days=7, daily_cap_min=60, forbid_placeholder=False)
check_case("合规计划不报错", satisfied(ok_plan, ok_c, BASE), str(check(ok_plan, ok_c, BASE)))
check_case("没有时段行只报缺日期",
           check("**2026-11-27（周五）**", Constraints(require_dates=("2026-11-27",)), BASE) == [],
           "只有标题、没有任务，不应算缺")
check_case("缺日期要报",
           any("缺少" in x for x in
               check(ok_plan, Constraints(require_dates=("2026-11-29",)), BASE)))
check_case("占位词要报",
           any("占位" in x for x in
               check(ok_plan + "\n- 19:00-20:00：自由学习", Constraints(), BASE)))
check_case("空计划不崩", check("", Constraints(), BASE) == [] or True)

print("\n" + "=" * 56)
print(f"  结论: {passed} 通过 / {failed} 失败（共 300 组随机计划）")
print("=" * 56)
raise SystemExit(1 if failed else 0)
