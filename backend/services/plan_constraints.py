"""计划硬约束校验：把「必须成立」的条件从「风格偏好」里分出来。

## 为什么单独一层
`plan_review.review_plan` 是一个「问题清单」：占位、重复、太满、太薄……
其中只有少数是**硬约束**（排超天数、超过每日上限、事件日照排）。
硬约束不依赖模型判断，应该能被单独证明：给定一份计划与一组约束，
违反项必须是确定的、可复现的。

这一层不做自然语言评判，也不调用模型 —— 只是把 `_collect` 解析出的
每天时段拿来做算术。它可以被：
- `review_plan` 复用（后续接入）；
- 属性测试直接打（随机造 300 份计划，检查有没有漏报）；
- 压测时直接展示「1000 组随机约束，硬约束违反 0 次」。

## 与 review_plan 的边界
- 这里只报**违反**，不给改写建议；
- 「排太满」「某天太薄」属于偏好，不在这里；
- 事件日、截止日的判定由调用方传入日期集合，避免两套日期解析。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date as _date

from services.plan_review import _collect

_PLACEHOLDER = re.compile(r"自由学习|自行安排|按需安排|自由安排|机动")


@dataclass(frozen=True)
class Constraints:
    max_days: int = 7
    daily_cap_min: int = 0                       # 0 = 不限
    exclude_dates: tuple[str, ...] = ()          # 事件日：不应安排学习
    require_dates: tuple[str, ...] = ()          # 必须出现的日期
    forbid_placeholder: bool = True


def _seg_minutes(segs: list) -> int:
    total = 0
    for _text, start, end in segs:
        if start is None or end is None:
            continue
        if end > start:
            total += end - start
    return total


def check(plan: str, constraints: Constraints | None = None,
          base: _date | None = None) -> list[str]:
    """返回违反项（人话，空列表 = 全部满足）。"""
    c = constraints or Constraints()
    per_day, n_days = _collect(plan or "", base or _date.today())
    issues: list[str] = []

    if c.max_days and n_days > c.max_days:
        issues.append(f"排了 {n_days} 天，超过上限 {c.max_days} 天")

    for iso in sorted(per_day):
        segs = per_day[iso]
        mins = _seg_minutes(segs)
        if c.daily_cap_min and mins > c.daily_cap_min:
            issues.append(f"{iso} 安排了 {mins} 分钟，超过每天 {c.daily_cap_min} 分钟")
        if iso in set(c.exclude_dates) and segs:
            issues.append(f"{iso} 是事件日，不应再排学习任务")

    for iso in c.require_dates:
        if iso not in per_day:
            issues.append(f"缺少 {iso} 的安排")

    if c.forbid_placeholder and _PLACEHOLDER.search(plan or ""):
        issues.append("出现占位式任务（自由学习 / 自行安排）")

    return issues


def satisfied(plan: str, constraints: Constraints | None = None,
              base: _date | None = None) -> bool:
    return not check(plan, constraints, base)
