#!/usr/bin/env python3
"""「常用时间说法」的契约测试。

跑法：python tools/test_time_words.py

## 为什么单独一个文件

原句：「一问后天就不行了」+「把常用的时间表达都优化进去」。

「后天」那次的答案其实是对的（今天周二，后天就是周四 10-22），
但有两件事让用户以为它错了：

  ① 回答里只写「10-22（周四）没有课。」，**没有出现"后天"两个字** ——
     当「后天」和「周四」恰好是同一天时，看起来就是把上一句又贴了一遍；
  ② 同一段对话里，前一句是模型答的，写成「今天」，
     把"今天"说错了 —— 用户锚在那句上，就认为后天应该是 10-24。

所以这里钉两件事：**各类时间说法都要认得对**，**相对说法要在回答里回显**。

## 口径

基准日固定为 2026-10-20（周二），故意挑一个"周中"的日子：
周末规则、这周/下周、周末两天、工作日 都能一次覆盖到。

⚠️ 全程不连数据库、不调模型，纯函数。
"""
from __future__ import annotations

import os
import sys
from datetime import date as _date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

# 只导纯函数，但要过 routers.planner 的模块级初始化，临时库兜一下
import tempfile                                            # noqa: E402

_TMP_DB = Path(tempfile.gettempdir()) / f"campus_timewords_{os.getpid()}.db"
os.environ["DATABASE_URL"] = "sqlite:///" + _TMP_DB.as_posix()
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""

passed = 0
failed: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    global passed
    if cond:
        passed += 1
        print(f"  [PASS] {name}" + (f"  {extra}" if extra else ""))
    else:
        failed.append(name)
        print(f"  [FAIL] {name}  {extra}")


from services.study_agent import parse_date_range           # noqa: E402
from routers.planner import _local_ask, _local_ask_first     # noqa: E402

T = _date(2026, 10, 20)          # 周二
assert T.weekday() == 1


def fmt(r):
    if not r:
        return "None"
    d, n = r
    return f"{d.isoformat()}" + (f" +{n - 1}" if n > 1 else "")


# ===========================================================================
print("\n--- ① 单天口语：今天 / 明天 / 后天 / 大后天 ---")
CASES_1 = [
    ("今天有没有课", "2026-10-20"),
    ("今日有课吗", "2026-10-20"),
    ("今晚有课吗", "2026-10-20"),
    ("明天有没有课", "2026-10-21"),
    ("明日有课吗", "2026-10-21"),
    ("明儿有课吗", "2026-10-21"),
    ("明早有课吗", "2026-10-21"),
    ("明晚有课吗", "2026-10-21"),
    ("后天有没有课", "2026-10-22"),
    ("后日有课吗", "2026-10-22"),
    ("后晚有课吗", "2026-10-22"),
    ("大后天有没有课", "2026-10-23"),
    ("大后晚有课吗", "2026-10-23"),
]
for s, want in CASES_1:
    got = fmt(parse_date_range(s, T))
    check(f"{s!r} -> {want}", got == want, f"实际 {got}")

print("\n--- ② 过去的日子（问「昨天」不许答成今天） ---")
CASES_2 = [
    ("昨天有课吗", "2026-10-19"),
    ("昨日有课吗", "2026-10-19"),
    ("昨晚有课吗", "2026-10-19"),
    ("前天有课吗", "2026-10-18"),
    ("前晚有课吗", "2026-10-18"),
]
for s, want in CASES_2:
    # 问课这条路要 allow_past=True；排计划默认 False（见下一条）
    got = fmt(parse_date_range(s, T, allow_past=True))
    check(f"{s!r} -> {want}", got == want, f"实际 {got}")
check("★ 但**排计划**不许从昨天开始排（默认 allow_past=False）",
      parse_date_range("昨天没学完", T) is None,
      fmt(parse_date_range("昨天没学完", T)))

print("\n--- ③ 连着两天：明后天 / 周六日 / 周末 ---")
CASES_3 = [
    ("明后天有没有课", "2026-10-21 +1"),      # 明天 + 后天，两天
    ("明后两天有课吗", "2026-10-21 +1"),
    ("周六日有没有课", "2026-10-24 +1"),      # 口语最常这么写，少了第二个「周」
    ("周六周日有没有课", "2026-10-24 +1"),
    ("周末有没有课", "2026-10-24 +1"),
    ("这周末有没有课", "2026-10-24 +1"),
    ("下周末有没有课", "2026-10-31 +1"),
]
for s, want in CASES_3:
    got = fmt(parse_date_range(s, T))
    check(f"{s!r} -> {want}", got == want, f"实际 {got}")

print("\n--- ④ 星期几的各种写法 ---")
CASES_4 = [
    ("周四有没有课", "2026-10-22"),
    ("星期四有课吗", "2026-10-22"),
    ("礼拜四有课吗", "2026-10-22"),
    ("周天有课吗", "2026-10-25"),
    ("星期天有课吗", "2026-10-25"),
    ("周日有课吗", "2026-10-25"),
    ("周一有课吗", "2026-10-26"),            # 本周一已过 -> 下周一
    ("这周六有没有课", "2026-10-24"),
    ("下周三有没有课", "2026-10-28"),
    ("下下周一有没有课", "2026-11-02"),
    ("周三到周五有没有课", "2026-10-21 +2"),
    ("周三周四有没有课", "2026-10-21 +1"),
]
for s, want in CASES_4:
    got = fmt(parse_date_range(s, T))
    check(f"{s!r} -> {want}", got == want, f"实际 {got}")

print("\n--- ⑤ 日期写法：号/日/月、裸写 10-24、范围 ---")
CASES_5 = [
    ("24号有没有课", "2026-10-24"),
    ("24日有没有课", "2026-10-24"),
    ("10月24日有没有课", "2026-10-24"),
    ("10月24号有没有课", "2026-10-24"),
    ("本月24号有没有课", "2026-10-24"),
    ("这个月24号有没有课", "2026-10-24"),
    ("下个月3号有没有课", "2026-11-03"),
    ("10-24 有没有课", "2026-10-24"),        # 手机键盘最常这么打
    ("10/24 有没有课", "2026-10-24"),
    ("23-25号有没有课", "2026-10-23 +2"),
    ("10月24日-10月25日有课吗", "2026-10-24 +1"),
]
for s, want in CASES_5:
    got = fmt(parse_date_range(s, T))
    check(f"{s!r} -> {want}", got == want, f"实际 {got}")

print("\n--- ⑥ 范围口语：工作日 / 这两天 / 这几天 / 整周 ---")
CASES_6 = [
    ("工作日有没有课", "2026-10-20 +3"),      # 周二~周五
    ("这两天有没有课", "2026-10-20 +1"),
    ("这几天有没有课", "2026-10-20 +2"),
    ("这周有没有课", "2026-10-20 +5"),        # 今天~周日
    ("下周有没有课", "2026-10-26 +6"),
]
for s, want in CASES_6:
    got = fmt(parse_date_range(s, T))
    check(f"{s!r} -> {want}", got == want, f"实际 {got}")

print("\n--- ⑥.5 范围词 + 事件日期（范围优先，事件不是终点）---")
# 实际运行：`days=3` + 「这周复习数据结构，周五有小测」只排了周五
#   1 天、114 字。根因是 ③ 单天规则先把「周五」当成了范围终点，
#   `_plan_days_of` 于是返回 1 → 质检认为"要的就是 1 天"、补天也只补 1 天。
#   独立范围词（「这周」后面不跟周几）出现时，单天必须让给整周。
CASES_WK = [
    ("这周复习数据结构，周五有小测", "2026-10-20 +5"),
    ("这周把大学物理复习一遍", "2026-10-20 +5"),
    ("下周要考六级，周三模考", "2026-10-26 +6"),
    ("这周先这样，下周再排", "2026-10-26 +6"),
    ("这周复习，周三到周五刷题", "2026-10-21 +2"),   # 明确区间仍优先
    ("这周五考试，帮我复习", "2026-10-23"),          # 紧凑短语仍是单天
    ("这周六有没有课", "2026-10-24"),
]
for s, want in CASES_WK:
    got = fmt(parse_date_range(s, T))
    check(f"{s!r} -> {want}", got == want, f"实际 {got}")

print("\n--- ⑥.6 「到月底 / 月底前」是范围词，不是某一天 ---")
# 实际运行：「从今天开始复习到月底」被 ③ 的「今天」接走 → 1 天。
#   本月还剩几天是**算得出来的**，没有理由让用户拿到一天的计划。
CASES_MON = [
    ("从今天开始复习到月底", "2026-10-20 +11"),     # 20 号到 31 号共 12 天
    ("到月底前把高数过一遍", "2026-10-20 +11"),
    ("月底前把高数过一遍", "2026-10-20 +11"),
    ("到下个月底复习完", "2026-10-20 +29"),         # 封顶 30 天（fmt 打的是末日）
]
for s, want in CASES_MON:
    got = fmt(parse_date_range(s, T))
    check(f"{s!r} -> {want}", got == want, f"实际 {got}")
# 截止型不许被当成范围：那天要交作业，不是"到月底都复习"
check("「月底要交实验报告」不按范围解析（截止型）",
      parse_date_range("月底要交实验报告", T) is None,
      fmt(parse_date_range("月底要交实验报告", T)))
# 写了具体日号的，起点仍由那一天决定（否则起点会悄悄变成今天）
check("「11月5号到月底」起点仍是 5 号",
      (parse_date_range("11月5号到月底", T) or (None,))[0] == _date(2026, 11, 5),
      fmt(parse_date_range("11月5号到月底", T)))
# ：起点对了、天数却是 1 —— ③.4 的守卫「有日号就整条跳过」
#   把这类**带日号的范围**也挡掉了，26 天排成 1 天。天数也要一起守。
check("★「11月5号到月底」是 5 号到月底共 26 天",
      fmt(parse_date_range("11月5号到月底", T)) == "2026-11-05 +25",
      fmt(parse_date_range("11月5号到月底", T)))

print("\n--- ⑥.7 「明天和后天」是**两天**，起点不能跳到后天 ---")
# 实际运行：「帮我排明天和后天的计划」只排了后天一天；
#   「明天和后天有课吗」答「后天没有课」——明天那 4 门课凭空消失。
#   根因是单天表**按表顺序**取，表里「后天」排在「明天」前面。
CASES_MULTI = [
    ("明天和后天的计划", "2026-10-21 +1"),
    ("明天、后天有课吗", "2026-10-21 +1"),
    ("明天后天", "2026-10-21 +1"),
    ("今天和明天", "2026-10-20 +1"),
    ("明后天有没有课", "2026-10-21 +1"),
    # 倒着说（后天在前）不硬算：表里取到「后天」，与用户起点一致
    ("后天和明天", "2026-10-22"),
]
for s, want in CASES_MULTI:
    got = fmt(parse_date_range(s, T))
    check(f"{s!r} -> {want}", got == want, f"实际 {got}")

print("\n--- ⑥.8 句子里点名的**起点**不许被丢掉 ---")
# 实际运行：「从今天到1月5号帮我复习高数」只排了 1 天
#   而且排的是 1 月 5 日 —— ③ 的单天规则把**终点**当成"这天要做事"，起点整段丢掉。
CASES_START = [
    ("从今天到11月5号复习", "2026-10-20 +16"),
    ("从明天到月底复习英语", "2026-10-21 +10"),   # 起点是明天，不是今天
    ("下个月底之前把高数复习完", "2026-10-20 +29"),  # 不是从下月 1 号排起
]
for s, want in CASES_START:
    got = fmt(parse_date_range(s, T))
    check(f"{s!r} -> {want}", got == want, f"实际 {got}")
# 起点在终点之后（说的日子已经过了）→ 不硬算，交给上层夹回今天
check("「从明天到11月5号」在 10-20 说 = 10-21 到 11-05（16 天）",
      fmt(parse_date_range("从明天到11月5号复习", T)) == "2026-10-21 +15",
      fmt(parse_date_range("从明天到11月5号复习", T)))

print("\n--- ⑦ 反例：不许把钟点/时长当成日期 ---")
for s in ("18-22 点有课吗", "晚上八点到十点有课吗", "排2-3天有课吗",
          "1-2 周有没有课", "每天学两小时有课吗"):
    got = parse_date_range(s, T)
    check(f"{s!r} 不是日期", got is None, f"实际 {fmt(got)}")

print("\n--- ⑧ 回答里必须回显相对说法 ---")
COURSES = [{"name": "高等数学", "date": "2026-09-10", "start": "08:10",
            "end": "08:55", "location": "博文楼-301", "weeks": ""}]
# 是周四：`_course_on_date` 判的是**星期 + 周次**，不是日期相等

txt = _local_ask(COURSES, "后天有没有课", T)[0]
check("★「后天」的回答里出现「后天」（否则和「周四」那句一字不差）",
      "后天" in txt, txt.splitlines()[-1] if txt else "")
check("★ 同时带上换算出的一天「10-22」", "10-22" in txt)
check("★ 还带上「今天是 10-20」，用户口径不对时一眼能看出来",
      "今天是 10-20" in txt, txt.splitlines()[0] if txt else "")

txt2 = _local_ask(COURSES, "周四有没有课", T)[0]
check("「周四」这种不带相对词的，不硬塞「今天是几号」", "今天是" not in txt2, txt2)

txt3 = _local_ask(COURSES, "今天有没有课", T)[0]
check("问今天时第一行就是今天，不再重复一句「今天是」",
      txt3.startswith("今天（10-20") and "今天是" not in txt3, txt3.splitlines()[0])

txt4 = _local_ask(COURSES, "明后天有没有课", T)[0]
check("★「明后天」两天都要答，且分别叫明天/后天",
      "明天" in txt4 and "后天" in txt4, txt4.replace("\n", " / "))

txt5 = _local_ask(COURSES, "每天有没有课", T)[0]
check("★「每天」答满 7 天", len(txt5.splitlines()) >= 7,
      f"{len(txt5.splitlines())} 行")

txt6 = _local_ask(COURSES, "昨天有课吗", T)[0]
check("★ 问昨天答昨天（10-19），不是今天",
      "昨天（10-19" in txt6 and "10-20（周二） 没有课" not in txt6, txt6)

print("\n--- ⑨ 边界：什么时候**不**接管 ---")
check("「每天有课吗」-> 接管（它点了范围：一整周）",
      _local_ask_first(COURSES, "每天有课吗", T) is not None)
check("「明天带伞吗」-> 不接管（跟课表无关）",
      _local_ask_first(COURSES, "明天带伞吗", T) is None)
check("「周六呢」-> 不接管（这是改日期重排，不是问有没有课）",
      _local_ask_first(COURSES, "周六呢", T) is None)
check("「我有课吗」-> 不接管（没点日期，别猜）",
      _local_ask_first(COURSES, "我有课吗", T) is None)

print("\n--- ⑩ 静态守卫：「每天」只许在问课那条路上 ---")
# 进了 parse_date_range 就会把「排 3 天，每天 2 小时」顶成 7 天 ——
# 那个「每天」说的是**作息频率**，不是"排 7 天"。
check("★「排3天，每天学2小时」的日期仍是 None（不许被顶成 7 天）",
      parse_date_range("帮我排3天，每天学2小时", T) is None,
      fmt(parse_date_range("帮我排3天，每天学2小时", T)))
_pl = (BACKEND / "routers" / "planner.py").read_text(encoding="utf-8")
check("★「每天」的识别写在 routers/planner.py 的 _WEEK_ALL 里",
      "_WEEK_ALL" in _pl and 'r"每天|天天|每晚|每日"' in _pl)

print("\n" + "=" * 60)
print(f"  结论: {passed} 通过 / {len(failed)} 失败")
if failed:
    for f in failed:
        print("   - " + f)
    sys.exit(1)
