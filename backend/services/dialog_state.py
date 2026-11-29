"""多轮约束状态：把「只改一个条件」的短句补成显式约束。

## 解决什么
「这周末复习高数」→「太满了，改成一小时」。
第二句没有科目，模型容易从零重排：科目换成英语、日期从周末变成今天。
`ctx_line` 里虽然有上一轮原文，但那只是一段背景，模型仍可能忽略。

这里做一件很窄的事：识别「本轮只是在改约束」，把**改了什么**与
**哪些必须沿用**写成一条硬约束，拼进上下文。不改 goal、不改日期解析，
所以不会影响已有的路由与天数计算。

## 边界
- 本轮自己点了科目（「改成一小时，复习英语」）→ 不插手；
- 没有上一轮 → 不插手；
- 认不出改的是时长还是日期 → 不插手（宁可交给模型，也不猜）。
"""
from __future__ import annotations

import re

# 只在「短句 + 明确变更词」时触发；长句往往本身信息完整，不需要补。
_CHANGE = re.compile(
    r"改成|改到|改一下|调整成|换成|缩到|减到|延长到|推迟到|推到|挪到|提前到|"
    r"太满|太紧|太长|太多了|松一点|少一点|简单点|短一点")
_WEEK = re.compile(r"下周[一二三四五六日天]?|这周|本周|周末|下周|周[一二三四五六日天]")
_DUR = re.compile(r"([一二两三四五六七八九十\d]+)\s*(?:个)?\s*(小时|钟头|分钟)")
# 明确提到科目 / 学习对象：说明这一轮自己带了主题，不需要沿用上一轮
_SUBJECT_HINT = re.compile(
    r"复习|预习|学习|背|刷题|做题|写|练|看|读|高数|数学|英语|物理|化学|"
    r"计算机|编程|论文|实验|四级|六级|考研|政治|专业课")

_CN = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
       "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _num(s: str) -> int:
    s = (s or "").strip()
    if s.isdigit():
        return int(s)
    if s in _CN:
        return _CN[s]
    if s.startswith("十") and len(s) == 2:          # 十一 ~ 十九
        return 10 + _CN.get(s[1], 0)
    if len(s) == 2 and s[0] == "二":                # 二十 ~ 二十九（简写）
        return 20 + _CN.get(s[1], 0)
    if len(s) == 2 and s[1] == "十":                # 二十 / 三十
        return _CN.get(s[0], 2) * 10
    return 0


def _minutes(goal: str) -> int:
    """从短句里取「每天多少分钟」。

    支持复合写法「两小时四十分钟」；但**只在第二个单位是分钟时相加** ——
    「每天一小时，周六两小时」是两个独立约束，不能加成 180。
    """
    ms = list(_DUR.finditer(goal or ""))
    if not ms:
        return 0
    first = ms[0]
    n = _num(first.group(1))
    if not n:
        return 0
    total = n * 60 if first.group(2) in ("小时", "钟头") else n
    if len(ms) > 1 and first.group(2) in ("小时", "钟头") and ms[1].group(2) == "分钟":
        total += _num(ms[1].group(1))
    return total


def constraint_note(goal: str, prev: list | None) -> str:
    """返回一条「本轮只改约束」的说明；不适用时返回空串。

    `prev` 是最近几条**用户原文**（旧的在前）。
    """
    goal = (goal or "").strip()
    prev = [p for p in (prev or []) if p]
    if not prev or not goal:
        return ""
    if len(goal) > 24:                      # 长句自己说得清，不抢话
        return ""
    if not _CHANGE.search(goal):
        return ""
    if _SUBJECT_HINT.search(goal):          # 本轮点了科目，不算「只改约束」
        return ""

    bits = []
    mins = _minutes(goal)
    if mins:
        bits.append(f"每天最多 {mins} 分钟")
    wk = _WEEK.search(goal)
    if wk:
        bits.append(f"日期改到「{wk.group(0)}」")
    if not bits:
        return ""

    last = prev[-1][:60].replace("\n", " ")
    return ("【本轮只改约束】用户这次只调整了：" + "、".join(bits)
            + f"。科目与其余要求必须沿用上一轮原话「{last}」，"
              "不要换科目、不要从零重排；只改上面这一项，其他天的结构保持。")
