"""这一轮「找 bug」抓到的六个问题，逐条钉成守卫。

每个用例都写清**错的时候是什么样**，因为下次有人改这里时，
光看断言不看原因，很容易"顺手修回去"。

跑法：python tools/test_bug_hunt.py
"""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(
    os.path.expandvars(r"%TEMP%"), "bug_hunt.db"))

from routers.planner import (                      # noqa: E402
    _no_intent, _route_points, _tidy_place, route_of, _INTENT_WORDS)
from services.study_agent import (                 # noqa: E402
    _parse_relative_dates, parse_date_range, parse_schedule_add)

_pass = _fail = 0


def check(name, ok, detail=""):
    global _pass, _fail
    if ok:
        _pass += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        _fail += 1
        print(f"  [FAIL] {name}  {detail}")


print("== 1. 短句乱敲不该排计划 ==")
# 错的时候：「来天位」三个不相干的字，落 plan 排了一份「周三的学习计划」，
# 3 次工具调用、10 秒。判据是**正向**的（有没有一个能表达意图的词），
# 因为它要回答"这句话像不像一个问题"，逆向列噪声永远列不全。
REAL_SHORT = ["今天有课吗", "图书馆在哪", "博文楼怎么走", "高数", "作业", "退学怎么办",
              "校园卡丢了", "我心情不好", "好累", "帮我排计划", "复习", "明天", "周三",
              "你是谁", "谢谢", "你好", "骑车要多久", "请假", "快递在哪", "我饿了",
              "福州天气", "下雨吗", "几点了", "食堂好吃吗"]
for q in REAL_SHORT:
    check(f"真问题不拦「{q}」", not _no_intent(q))
NOISE = ["来天位", "方话", "可说作小者", "上和名此年", "心常子因", "的话", "就是说"]
for q in NOISE:
    check(f"噪声要拦「{q}」", _no_intent(q))

# 判据表本身的两条硬约束
check("★ 词表没有空的选项（`||` 会匹配一切）", "||" not in _INTENT_WORDS.pattern)
check("词表不以 | 结尾", not _INTENT_WORDS.pattern.endswith("|"))
# 长度闸：长句一律放行 —— 拦错真问题比漏拦噪声严重得多
check("超过 8 字一律放行", not _no_intent("这句话虽然乱七八糟但是足够长不会被拦下来"))

print("\n== 2. 天气类不能被上面那道闸误伤 ==")
# 错的时候：「福州天气」被判成 quick（认得出是天气），却在这里被拦成
# 「这句我没看出要问什么」。所以调用点必须带 `_route == "plan"` 前置条件。
for q in ["福州天气", "马尾天气", "明天会下雨吗", "今天要带伞吗"]:
    check(f"「{q}」路由能认出（不会走到那道闸）", route_of(q) != "plan",
          f"route={route_of(q)}")

print("\n== 3. 「去」也是路线介词 ==")
# 错的时候：「知行楼去博文楼要多久」只认「到」，整串被当一个地名，
# 于是答「博文楼在南区，得先知道从哪走」—— 起点明明写在句子里。
for q, exp in [("知行楼去博文楼要多久", ("知行楼", "博文楼")),
               ("从知行楼去博文楼多远", ("知行楼", "博文楼")),
               ("从宿舍去食堂怎么走", ("宿舍", "食堂")),
               ("骑车从知行楼去博文楼", ("知行楼", "博文楼")),
               ("知行楼走到博文楼多远", ("知行楼", "博文楼"))]:
    check(f"「{q}」取到起终点", _route_points(q) == exp, str(_route_points(q)))
# 不能因此把「走过去」当成起点
check("「走过去要多久」仍无起点", _route_points("走过去要多久") == ("", ""),
      str(_route_points("走过去要多久")))
check("「到食堂要多久」的「到」要剥掉", _route_points("到食堂要多久") == ("", "食堂"))
check("「骑车从知行楼」前缀循环剥净", _tidy_place("骑车从知行楼") == "知行楼",
      _tidy_place("骑车从知行楼"))

print("\n== 4. 周日问「周末」= 这个周末，不是下周末 ==")
# 错的时候：周日（wk=6）`(5-6) % 7 = 6`，一路加到**下周六**。
# 周日下午问「这周末有课吗」，答的是下个周末的课表。
SUN = dt.date(2026, 10, 18)
SAT = dt.date(2026, 10, 17)
WED = dt.date(2026, 10, 14)
check("周日问课：周末 = 周六起两天（含今天）",
      _parse_relative_dates("周末", SUN) == (SAT, 2),
      str(_parse_relative_dates("周末", SUN)))
check("周日排计划：钳到今天、只剩 1 天",
      parse_date_range("周末", SUN) == (SUN, 1), str(parse_date_range("周末", SUN)))
check("周六问周末 = 今天起两天",
      _parse_relative_dates("周末", SAT) == (SAT, 2))
check("周三问周末 = 本周六",
      _parse_relative_dates("周末", WED) == (dt.date(2026, 10, 17), 2))
check("周日问下周末 = 下周六（这个没变）",
      _parse_relative_dates("下周末", SUN) == (dt.date(2026, 10, 24), 2))
check("「昨天」排计划仍拒绝（不能从昨天开始排）",
      parse_date_range("昨天", SUN) is None)
check("「昨天」问课可以（要答昨天有没有课）",
      parse_date_range("昨天", SUN, allow_past=True) == (SAT, 1))

print("\n== 5. 提问不是指令：不能往时间表里写「有空吗」 ==")
# 错的时候：「我明天下午三点到五点有空吗」被写成一条名为
# **「我明天下午 有空吗」15:00–17:00** 的课。这是数据污染 ——
# 之后每次排计划都会绕开这个时间段，用户还得自己去删。
SHOULD_BLOCK = ["我明天下午三点到五点有空吗", "明天下午三点到五点有空吗？",
                "周三晚上七点到九点有没有课", "明天下午3-5点有时间吗",
                "这周三下午两点到四点是不是有活动", "明天下午三点到五点能排吗"]
for q in SHOULD_BLOCK:
    r = parse_schedule_add(q)
    check(f"不写「{q}」", r is None, repr(r["name"]) if r else "")
SHOULD_WRITE = {"周六18-19点上钢琴课，排2周": "钢琴课",
                "下周三下午2点到4点开班会": "开班会",
                "明天下午3-5点体检": "体检",
                "周日14:00-16:00 社团活动": "社团活动"}
for q, name in SHOULD_WRITE.items():
    r = parse_schedule_add(q)
    check(f"照写「{q}」", bool(r) and r["name"] == name,
          (r["name"] if r else "None"))

print("\n== 6. 「下午三点到五点有空吗」按具体钟点算空档 ==")
# 错的时候：只认「上午/下午/晚上」四个大类，这句话落 plan 排了一份
# 08:00-12:00 复习高数的作息表 —— 问"我那个时段空不空"，花 11 秒。
from routers.planner import _ask_span, _local_ask_first      # noqa: E402

for q, exp in [("明天下午三点到五点有空吗", (900, 1020)),
               ("上午9-11点有课吗", (540, 660)),
               ("9-11点", (540, 660)),
               ("晚上七点到九点", (1140, 1260))]:
    sp = _ask_span(q)
    check(f"认出「{q}」", bool(sp) and (sp[0], sp[1]) == exp, str(sp and sp[:2]))
for q in ["20-21号", "10-24", "第3-4节", "3点到5点", "5点到3点"]:
    check(f"不认「{q}」", _ask_span(q) is None, str(_ask_span(q)))

_T = dt.date(2026, 11, 12)
_CO = [{"date": "2026-11-13", "weeks": "10", "start": "14:00", "end": "16:00",
        "name": "计算机网络", "type": "course"}]
_r1 = _local_ask_first(_CO, "明天下午三点到五点有空吗", _T)
check("★ 与课上时间重叠 -> 说有课", bool(_r1) and "计算机网络" in _r1[0],
      (_r1[0].splitlines()[-1] if _r1 else "None"))
_r2 = _local_ask_first(_CO, "明天下午四点到六点有空吗", _T)
check("课 16:00 就结束 -> 16-18 点算空", bool(_r2) and "没有课" in _r2[0],
      (_r2[0].splitlines()[-1] if _r2 else "None"))
_r3 = _local_ask_first(_CO, "明天上午9-11点有空吗", _T)
check("上午问不影响下午的课", bool(_r3) and "没有课" in _r3[0],
      (_r3[0].splitlines()[-1] if _r3 else "None"))

print("\n== 7. 距离对称（放在路网测试里跑全量，这里只抽两条）==")
try:
    from services import campus_route as CR
    for a, b in (("致远楼", "平远楼"), ("致远楼", "北门停车场")):
        pa, pb = CR.resolve_place(a), CR.resolve_place(b)
        ra = CR.plan_route([pa["lng"], pa["lat"]], [pb["lng"], pb["lat"]])
        rb = CR.plan_route([pb["lng"], pb["lat"]], [pa["lng"], pa["lat"]])
        check(f"{a}<->{b} 两个方向同米数", ra and rb and ra["meters"] == rb["meters"],
              f"{ra and ra['meters']} / {rb and rb['meters']}")
        check(f"{a}<->{b} 途经逆序", ra and rb and ra["via"] == list(reversed(rb["via"])))
except Exception as e:                             # noqa: BLE001
    check("路网可用", False, repr(e))

print("\n" + "=" * 62)
print(f"  结论: {_pass} 通过 / {_fail} 失败")
print("=" * 62)
sys.exit(1 if _fail else 0)
