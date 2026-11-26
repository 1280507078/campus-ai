#!/usr/bin/env python3
"""「往时间表里加一条」与「问事实别排计划」的契约测试。

跑法：python tools/test_schedule_add.py

## 这个文件在钉什么

**1. 「周六18-19点上钢琴课，排2周」不是"排一份两周的学习计划"。**

   拿到的是**一整天**：钢琴课练习 / 复习高等数学 / 预习线性代数 / 自习，
   而他要的只有一行。根因是 `_PLAN_VERBS` 里的「排」把这句话抢走了 ——
   「排 2 周」说的是**这条安排重复几周**，不是"排两周的计划"。
   所以这里同时钉两件事：`intent_of` 必须判 add，**而且 add 要排在动词表前面**。

**2. 判据必须是结构化的，不能只看关键词。**

   「周六 + 钟点区间 + 一件事」三条齐了才算加课；
   一旦有强学习动词（复习/刷题/备考…），它仍然是学习计划，不能抢。

**3. 写进去的记录必须"看得见"。**

   前端是按 `slot_order === 节次.order_no` 逐格渲染的。
   写 `slot_order=0` 页面上一条都看不到，而且**不报错** ——
   所以这里断言落库的 slot_order 是真实存在的节次。

**4. 问事实不能用计划来回答。**

   「周四有没有课」在 AI 超时后曾经收到一份「未来 1 天安排」，
   还顶着「大学生没有排课的一天」的通用作息。课表就在手上，算一下就有答案。

⚠️ 全程用 %TEMP% 下的临时库，不碰 backend/campus_ai.db。
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import date as _date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"

_TMP_DB = Path(tempfile.gettempdir()) / f"campus_schedadd_{os.getpid()}.db"
if _TMP_DB.exists():
    _TMP_DB.unlink()
os.environ["DATABASE_URL"] = "sqlite:///" + _TMP_DB.as_posix()
# 向量库必须断掉：临时库里 user_id 从 1 开始，连真实云实例会读到别人的隐私
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""

sys.path.insert(0, str(BACKEND))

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


from services.study_agent import (                       # noqa: E402
    parse_schedule_add, schedule_add_dates, intent_of, needs_plan,
    _week_number, COACH_PROMPT, local_coach, _is_explain,
)


# ===========================================================================
print("\n--- ① 解析真值：什么句子算「加一条安排」---")
if True:
    r = parse_schedule_add("周六18-19点上钢琴课，排2周")
    check("★ 周六18-19点上钢琴课，排2周 -> 认出来了", bool(r), str(r))
    check("  星期 = 周六（5）", r and r["weekday"] == 5, str(r and r["weekday"]))
    check("  时间 = 18:00-19:00", r and (r["start"], r["end"]) == ("18:00", "19:00"),
          str(r and (r["start"], r["end"])))
    check("★ 名称 = 钢琴课（不是「上钢琴课」「钢琴课 排」）",
          r and r["name"] == "钢琴课", str(r and r["name"]))
    check("★ 周数 = 2（「排2周」说的是重复几周，不是排两周计划）",
          r and r["weeks"] == 2, str(r and r["weeks"]))

    r = parse_schedule_add("下周三下午2点到4点开班会")
    check("下午 2 点到 4 点要落成 14:00-16:00（不修就是凌晨 2 点）",
          r and (r["start"], r["end"]) == ("14:00", "16:00"),
          str(r and (r["start"], r["end"])))
    check("  名称 = 开班会", r and r["name"] == "开班会", str(r and r["name"]))
    check("  没说周数就按 1 周", r and r["weeks"] == 1)

    r = parse_schedule_add("周六18:30-19:30上钢琴课")
    check("18:30-19:30 的写法也认", r and (r["start"], r["end"]) == ("18:30", "19:30"),
          str(r and (r["start"], r["end"])))

    r = parse_schedule_add("每周六18-19点练琴")
    check("「练琴」不能被当成学习动词排除（_STUDY_ACTIONS 里有「练」字）",
          r and r["name"] == "练琴", str(r and r["name"]))

    # 两个真 bug
    #   ① 「每周二四」只吃掉了「周二」，剩下的「四」混进了名字（成了「四 晨跑」）；
    #   ② 「下周三」落到了**明天**（today 是周二，本周三就是明天）—— 「下」被扔了。
    r = parse_schedule_add("每周二四8-9点晨跑")
    check("★「周二四」一次两天：weekdays=[1,3]，名字干净（不带那个「四」）",
          r and r.get("weekdays") == [1, 3] and r["name"] == "晨跑",
          str(r))
    check("  落到 10-20（周二）和 10-22（周四）",
          r and schedule_add_dates(r, _date(2026, 10, 20)) == [_date(2026, 10, 20), _date(2026, 10, 22)],
          str(r and schedule_add_dates(r, _date(2026, 10, 20))))

    r = parse_schedule_add("下周三下午3-5点开组会")
    check("★「下周三」= 10-28，不是明天（10-21）",
          r and schedule_add_dates(r, _date(2026, 10, 20)) == [_date(2026, 10, 28)],
          str(r and schedule_add_dates(r, _date(2026, 10, 20))))
    r = parse_schedule_add("这周五18-19点开会")
    check("★「这周五」落在本周五 10-23",
          r and schedule_add_dates(r, _date(2026, 10, 20)) == [_date(2026, 10, 23)],
          str(r and schedule_add_dates(r, _date(2026, 10, 20))))

    r = parse_schedule_add("周六18-19点上排球课")
    check("★「排球课」的「排」不能吃掉（名称是 3 个字，不是「球课」）",
          r and r["name"] == "排球课", str(r and r["name"]))

    r = parse_schedule_add("周六18-19点上钢琴课 连续三周")
    check("「连续三周」-> 3 周", r and r["weeks"] == 3, str(r and r["weeks"]))


print("\n--- ② 反例：这些仍然是学习计划 / 该先问一句 ---")
if True:
    check("★「周六18-19点复习高数」有强学习动词 -> 不算加课",
          parse_schedule_add("周六18-19点复习高数") is None)
    check("「周六18-19点刷题」同上",
          parse_schedule_add("周六18-19点刷题") is None)
    check("「周六复习高数」没有钟点 -> 不算加课（那得排）",
          parse_schedule_add("周六复习高数") is None)
    check("★「周六18-19点有课」说不清是什么课 -> 不算加课（该问一句）",
          parse_schedule_add("周六18-19点有课") is None)
    check("「帮我排两周的高数复习」-> 不算加课",
          parse_schedule_add("帮我排两周的高数复习") is None)
    check("「周四有没有课」-> 不算加课",
          parse_schedule_add("周四有没有课") is None)
    check("空字符串不会崩", parse_schedule_add("") is None)


print("\n--- ③ 意图：add 必须排在动词表前面 ---")
if True:
    check("★「周六18-19点上钢琴课，排2周」-> add（不是 plan）",
          intent_of("周六18-19点上钢琴课，排2周") == "add",
          intent_of("周六18-19点上钢琴课，排2周"))
    check("★ 而且 needs_plan 必须是 False（否则调用方还会排计划）",
          needs_plan("周六18-19点上钢琴课，排2周") is False)
    check("「周四有没有课」-> ask（不是 plan）",
          intent_of("周四有没有课") == "ask", intent_of("周四有没有课"))
    check("★ 有上下文时也必须是 ask（⑤「短追问 + 日期」会抢，实测就栽在这）",
          intent_of("周四有没有课", has_history=True) == "ask",
          intent_of("周四有没有课", has_history=True))
    check("★ 有上下文时「明天有没有空」也是 ask",
          intent_of("明天有没有空", has_history=True) == "ask",
          intent_of("明天有没有空", has_history=True))
    check("「明天的课是什么」-> ask",
          intent_of("明天的课是什么") == "ask", intent_of("明天的课是什么"))
    check("「周六18-19点复习高数」仍然是 plan（学习安排不能被抢走）",
          intent_of("周六18-19点复习高数") == "plan")
    check("「别再给我排计划了」仍然是 ask（叫停优先于 add）",
          intent_of("别再给我排计划了") == "ask")
    check("「今天不想上钢琴课」不是 add（否定意愿优先）",
          intent_of("今天不想上钢琴课") != "add",
          intent_of("今天不想上钢琴课"))


print("\n--- ④ 日期落地：最近的未来那个星期几 ---")
if True:
    tue = _date(2026, 10, 20)          # 周二
    days = schedule_add_dates({"weekday": 5, "weeks": 2}, tue)
    check("周二说「周六排2周」-> 10-24、10-31",
          [d.isoformat() for d in days] == ["2026-10-24", "2026-10-31"],
          str([d.isoformat() for d in days]))
    check("  两条都是周六", all(d.weekday() == 5 for d in days))

    sat = _date(2026, 10, 24)          # 周六当天
    days = schedule_add_dates({"weekday": 5, "weeks": 1}, sat)
    check("★ 今天正好是周六 -> 就从今天开始（不必等下周）",
          [d.isoformat() for d in days] == ["2026-10-24"],
          str([d.isoformat() for d in days]))

    days = schedule_add_dates({"weekday": 5, "weeks": 99}, tue)
    check("周数上限 30（防止一句「排一百周」写出上千条）", len(days) == 30,
          str(len(days)))

    check("10-24 是第 7 周（学期从 2026-09-07 起算）", _week_number(_date(2026, 10, 24)) == 7,
          str(_week_number(_date(2026, 10, 24))))


# ===========================================================================
print("\n--- ⑤ 接口：真写进时间表，而且看得见 ---")
from fastapi.testclient import TestClient                # noqa: E402
from main import app                                     # noqa: E402
import random                                            # noqa: E402

# 必须显式建表：TestClient 不用 `with` 就不跑 lifespan，
#   startup 里的 init_db 不会执行，第一次查询就 "no such table: users"。
from database import init_db                             # noqa: E402

init_db()
client = TestClient(app)


def mkuser() -> dict:
    u = "sa%d" % random.randint(10000000, 99999999)
    client.post("/api/auth/register", json={"username": u, "password": "test123456"})
    d = client.post("/api/auth/login",
                    json={"username": u, "password": "test123456"}).json()
    tk = d["access_token"]
    return {"X-Campus-Token": tk, "Authorization": "Bearer " + tk}


h = mkuser()
r = client.post("/api/planner/plan",
                json={"goal": "周六18-19点上钢琴课，排2周", "days": 7},
                headers=h)
check("接口 200（add 走本地分支，不需要模型）", r.status_code == 200, str(r.status_code))
body = r.json() if r.status_code == 200 else {}
plan = body.get("plan") or ""
check("★ 回答里写明「已写进时间表」", "已写进时间表" in plan, plan[:80])
check("★ 回答里有「钢琴课」和 18:00–19:00",
      "钢琴课" in plan and "18:00" in plan and "19:00" in plan)
check("★ 没有莫名其妙冒出别的科目（线代 / 高等数学 / 自习）",
      not any(w in plan for w in ("线性代数", "高等数学", "自习时间", "复习")),
      plan[:120])
check("★ 没有输出一整天的时间表（08:00-10:00 这种）", "08:00-10:00" not in plan)

tr = body.get("trace") or []
check("调用记录里有 add_schedule（用户能看见它真的写了）",
      any(t.get("tool") == "add_schedule" for t in tr), str(tr)[:120])

tl = client.get("/api/planner/timetable", headers=h).json().get("courses") or []
mine = [c for c in tl if c.get("name") == "钢琴课"]
check("★ 时间表里真的多了一条「钢琴课」", len(mine) == 1, str(len(mine)))
if mine:
    c = mine[0]
    check("  时间是 18:00-19:00", (c.get("start"), c.get("end")) == ("18:00", "19:00"),
          str((c.get("start"), c.get("end"))))
    check("  ★ 只写**一条**，用 weeks 表达「哪几周上」"
          "（逐日期写会变成 N 条，之后改一次其它几条不跟着变）",
          bool(str(c.get("weeks") or "").strip()), str(c.get("weeks")))
    check("  ★ slot_order 是真实存在的节次（0 不在任何格子里，写了等于没写）",
          isinstance(c.get("slot_order"), int) and c["slot_order"] >= 1,
          str(c.get("slot_order")))

print("\n--- ⑥ 同一句再说一次：不许写出第二条 ---")
if True:
    r2 = client.post("/api/planner/plan",
                     json={"goal": "周六18-19点上钢琴课，排2周", "days": 7},
                     headers=h)
    p2 = (r2.json() or {}).get("plan") or ""
    check("第二次会说明「这一格已经有」而不是重复写",
          "已经有" in p2, p2[:80])
    tl2 = client.get("/api/planner/timetable", headers=h).json().get("courses") or []
    check("库里仍然只有一条钢琴课",
          len([c for c in tl2 if c.get("name") == "钢琴课"]) == 1)


print("\n--- ⑥.5 前端带课表上来时，问事实不许 500 ---")
# 真遇到：`PlanRequest.courses` 里每条是 pydantic 的 PlanCourse，
#   系统在 planner.py 里加了 `"weeks": c.weeks or ""`，却忘了给 PlanCourse 声明 weeks
#   字段 → AttributeError → 全局兜底 500（"服务器开小差了"）。
#   为什么单测没抓到：**不传 courses 就永远走不到那一行**，而前端每次都会传。
#   浏览器 e2e 里第 3 步就是这么 500 的（请求到了、页面却没有回答）。
if True:
    h2 = mkuser()
    # 日期与周次**不能写死**：这条原先写的是 / weeks "7-8"
    #    过了那一周，「问周六能不能看到这门课」就必然失败 —— 而功能一直是对的
    #    （那天确实不在 7-8 周里）。这里按"下一个周六 + 它所在的周次"现算。
    # 今天正好是周六时**不能再 +7**：课会落到下周六，而「问周六」被解释成
    #    今天，必然答「没有课」。
    #    取「今天或之后最近的周六」。
    from datetime import date as _d, timedelta as _td          # noqa: E402
    _t0 = _d.today()
    _sat = _t0 + _td(days=(5 - _t0.weekday()) % 7)
    body_courses = [{"date": _sat.isoformat(), "type": "course", "start": "18:00",
                     "end": "19:00", "name": "钢琴课", "location": "",
                     "weeks": str(_week_number(_sat) or "")}]
    # 第二轮模型在线时它答的是「今天（10月20日，周二）没有安排课程」，
    #   而问的是周四 —— 所以本地优先必须答**问的那一天**。
    # 日期**不能写死**：这条原先写的是 "10-22"（写测试那天算出的「下一个周四」）
    #    过了那天就必然失败 —— 而功能一直是对的，回答里是新的那个周四。
    # 星期几也不能写死「周四」：**今天正好是周四**时，「周四」就是今天，
    #    答今天才是对的，这条断言会把对的判成错的。
    #    所以挑一个既不是今天、也不是周六（那天有钢琴课）的日子问。
    _names = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    _today = _d.today()
    _idx = next(i for i in range(7) if i != _today.weekday() and i != 5)
    _next = _today + _td(days=((_idx - _today.weekday()) % 7) or 7)
    _thu_keys = {f"{_next.month}-{_next.day}", f"{_next.month}-{_next.day:02d}"}

    r3 = client.post("/api/planner/plan",
                     json={"goal": f"{_names[_idx]}有没有课", "days": 7,
                           "courses": body_courses}, headers=h2)
    check("★ 带 courses（含 weeks）时接口仍然 200", r3.status_code == 200,
          str(r3.status_code))
    p3 = (r3.json() or {}).get("plan") or "" if r3.status_code == 200 else ""
    check("★ 带课表时也直接答「没有课」，不排计划",
          "没有课" in p3, p3[:80])
    check(f"★ 答的是被问的那一天（{_names[_idx]} {sorted(_thu_keys)[0]}），不是「今天」",
          any(k in p3 for k in _thu_keys) and "今天" not in p3, p3[:80])

    # 反过来：这条钢琴课在周六，问周六就该看得见 —— 证明 weeks 真的透传进去了
    r4 = client.post("/api/planner/plan",
                     json={"goal": "周六有没有课", "days": 7,
                           "courses": body_courses}, headers=h2)
    p4 = (r4.json() or {}).get("plan") or "" if r4.status_code == 200 else ""
    check("  同一份课表问周六 -> 能看到「钢琴课」",
          "钢琴课" in p4, p4[:80])


print("\n--- ⑦ 问事实：本地直接答，不排计划 ---")
from routers.planner import _local_answer                # noqa: E402

today = _date(2026, 10, 20)

empty = _local_answer([], "周四有没有课", today)
check("★ 空课表问「周四有没有课」-> 直接说没有课",
      "没有课" in empty and "10-22" in empty, empty[:80])
check("★ 不许出现「未来 1 天安排」「大学生没有排课的一天」这类模板",
      "未来 1 天" not in empty and "没有排课的一天" not in empty)
check("★ 也不许冒出计划条目（上午段/下午段）",
      "上午段" not in empty and "下午段" not in empty)

courses = [{"date": "2026-09-10", "type": "course", "start": "08:10", "end": "08:55",
            "name": "高等数学", "location": "博文楼-301", "weeks": ""},
           {"date": "2026-09-10", "type": "course", "start": "14:00", "end": "14:45",
            "name": "大学英语", "location": "商德楼-205", "weeks": ""}]
# 是周四；问的 10-22 也是周四 —— `_course_on_date` 判的是**星期**，
# 不是日期相等，所以这里两边都必须是周四，否则构造出来的课"看不上"。
ans = _local_answer(courses, "周四有没有课", today)
check("有课时要列出具体几门、几点、在哪",
      "高等数学" in ans and "08:10" in ans and "博文楼" in ans, ans[:120])

check("★「明天带伞吗」不能拿课表去答（那不是问课表）",
      "AI 服务没有响应" in _local_answer(courses, "明天带伞吗", today),
      _local_answer(courses, "明天带伞吗", today)[:60])

print("\n--- ⑦.5 本地优先的边界：只接管「哪天有没有课」 ---")
from routers.planner import _local_ask_first              # noqa: E402

check("「周四有没有课」-> 本地接管（不问模型）",
      _local_ask_first(courses, "周四有没有课", today) is not None)
check("「明天有课吗」-> 本地接管",
      _local_ask_first(courses, "明天有课吗", today) is not None)
# 改口：「这周哪天空」原先**不**本地接管，理由是"逐天列课只算半个答案"。
#    现在本地会**归纳**成一句（没课的有：周三、周六、周日），所以接管是对的 ——
#    前提是回答里必须有那种归纳句，不能只是把每天列一遍（下面断言它）。
_free = _local_ask_first(courses, "这周哪天空", today)
check("★「这周哪天空」-> 本地接管，而且给的是**归纳**（哪几天没课）",
      _free is not None and "没课的有" in _free[0], (_free[0][:40] if _free else ""))
check("★「明天带伞吗」-> 不本地接管（跟课表无关）",
      _local_ask_first(courses, "明天带伞吗", today) is None)
check("★「我有课吗」-> 不本地接管（没点名日期，别猜）",
      _local_ask_first(courses, "我有课吗", today) is None)

# 竞赛包「本周五有课吗」答得对，换成「查询本周五的课程」
#    就变成排了一整天学习计划。原因是口径只认「有没有课 / 课表」，
#    「查询…课程」一个都不匹配 → 落到模型 → 模型按"排计划"办。
# 只放**点了日期**的问法：「有哪些课」这种系统都有什么课没有日期
#    本地那份是按天算的，答不了 —— 交给模型，别硬答。
for s_ask in ("查询本周五的课程", "查一下周四的课表", "看看我明天有什么课",
              "周五有几节课", "看看周六的课"):
    check(f"★「{s_ask}」-> 本地接管（换一种问法也要认）",
          _local_ask_first(courses, s_ask, today) is not None)
for s_plan in ("帮我排一下课程", "排一下周五的课", "安排一下这周的课程"):
    check(f"★「{s_plan}」-> **不**本地接管（那是要排，不是要查）",
          _local_ask_first(courses, s_plan, today) is None)


print("\n--- ⑦.9 细节问题要回**一个数**，不是把整天课表列一遍 ---")
# 「今天课上到几点」「第一节几点」「在哪上」原先一律返回整天列表。
#    用户要的是一个数/一个地方，列一遍等于让用户自己找。
_DET = [
    {"name": "高数", "date": "2026-09-10", "start": "08:10", "end": "08:55",
     "location": "博文楼-301", "weeks": ""},
    {"name": "计网", "date": "2026-09-10", "start": "14:00", "end": "15:40",
     "location": "商德楼-513", "weeks": ""},
]
_T = _date(2026, 10, 20)


def _ans(q):
    got = _local_ask_first(_DET, q, _T)
    return got[0] if got else ""


check("★「周四课上到几点」-> 直接给最后一节和下课时间",
      "最后一节" in _ans("周四课上到几点") and "15:40" in _ans("周四课上到几点"),
      _ans("周四课上到几点"))
check("★「周四第一节几点」-> 直接给第一节和开始时间",
      "第一节" in _ans("周四第一节几点") and "08:10" in _ans("周四第一节几点"),
      _ans("周四第一节几点"))
check("★「周四在哪上课」-> 直接给教室",
      "博文楼-301" in _ans("周四在哪上课") and "商德楼-513" in _ans("周四在哪上课"),
      _ans("周四在哪上课"))
check("  但「周四有课吗」仍然要列整天的课（问的不是细节）",
      "有 2 门" in _ans("周四有课吗"), _ans("周四有课吗"))

# 分词陷阱：「查一下周四」里的「一下周」会被读成「下周」
check("★「查一下周四的课表」= 本周四 10-22（不是下周四 10-29）",
      "10-22" in _ans("查一下周四的课表"), _ans("查一下周四的课表"))
check("  「查一下下周三」仍然是 10-28（真的说了下）",
      "10-28" in _ans("查一下下周三有没有课"), _ans("查一下下周三有没有课"))

print("\n--- ⑦.95 按**课名**问（含简称）也要本地答 ---")
# 「高数在哪上」原先交给模型。课表里叫「高等数学」，输入里说「高数」——
#    所以要用**子序列**认简称；而且句子里必须带问课迹象，否则「大学有几个楼」
#    会因为「大学」二字误命中「大学英语」。
_C2 = [
    {"name": "高等数学", "date": "2026-09-10", "start": "08:10", "end": "08:55",
     "location": "博文楼-301", "weeks": ""},
    {"name": "计算机网络", "date": "2026-09-11", "start": "10:05", "end": "10:50",
     "location": "商德楼-513", "weeks": ""},
    {"name": "大学英语", "date": "2026-09-08", "start": "10:05", "end": "10:50",
     "location": "博文楼-201", "weeks": ""},
]


def _a2(q):
    got = _local_ask_first(_C2, q, _T)
    return got[0] if got else ""


check("★「高数在哪上」-> 认出简称「高等数学」，给时间和教室",
      "高等数学" in _a2("高数在哪上") and "博文楼-301" in _a2("高数在哪上"),
      _a2("高数在哪上"))
check("★「计网在哪上课」-> 认出「计算机网络」",
      "计算机网络" in _a2("计网在哪上课") and "商德楼-513" in _a2("计网在哪上课"),
      _a2("计网在哪上课"))
check("★「大学有几个楼」-> **不**误命中「大学英语」（没有问课迹象）",
      _local_ask_first(_C2, "大学有几个楼", _T) is None)
check("  「生物化学在哪上」课表里没有 -> 交给模型（别硬答成别的课）",
      _local_ask_first(_C2, "生物化学在哪上", _T) is None)

print("\n--- ⑦.98 课名 + 具体日期；带历史的反馈/收尾 ---")
check("★「周四高数在哪上」-> 只看**周四那天**的高数",
      "高等数学" in _a2("周四高数在哪上") and "10-22" in _a2("周四高数在哪上"),
      _a2("周四高数在哪上"))
check("★「明天有高数吗」-> 直接答明天有没有这门课",
      "没有「高等数学」" in _a2("明天有高数吗"), _a2("明天有高数吗"))
check("★「下周三计网几点上」-> 只在下周三那天找，没有就说没有",
      "没有「计算机网络」" in _a2("下周三计网几点上"), _a2("下周三计网几点上"))

# 多轮上下文：「太满了 / 太多了」是**反馈**，要带历史才判 plan（减量重排）；
# 「差不多了」是收尾，不该再排一份计划。
check("★ 带历史：「这周太满了，少排点」判 plan（要减量重排）",
      intent_of("这周太满了，少排点", True) == "plan", intent_of("这周太满了，少排点", True))
check("★ 不带历史：同一句别硬排（没有可减的）",
      intent_of("这周太满了，少排点", False) != "plan")
check("★ 带历史：「太多了」也判 plan", intent_of("太多了", True) == "plan")
check("★ 收尾「差不多了」「够了」不许再排计划（让模型收场）",
      intent_of("差不多了", True) != "plan" and intent_of("够了", True) != "plan")

print("\n--- ⑦.99 求方法/求讲解 -> 学习教练，不许排时间表 ---")
# 改之前这几句全被判成 plan，问的是"怎么学"，收到一张时间表。
for _q in ("高数怎么复习", "我记不住单词怎么办", "线代怎么学才能过", "这个题我不会",
           "什么是洛必达法则", "教我一下矩阵的秩", "这个公式看不懂"):
    check(f"★「{_q}」-> explain", intent_of(_q, False) == "explain", intent_of(_q, False))
# 说了"排"的仍然是 plan —— 不要把排计划抢成讲解
for _q in ("帮我排个复习计划", "安排一下怎么学英语", "复习高数", "帮我排 7 天"):
    check(f"「{_q}」-> 仍是 plan", intent_of(_q, False) == "plan", intent_of(_q, False))
check("★ 教练提示词明确禁止排表", "不要输出时间表" in COACH_PROMPT)
check("★ 兜底讲解不空、且给的是方法不是时间表",
      "今天第一步" in local_coach("高数怎么复习")
      and "08:00" not in local_coach("高数怎么复习"))
check("  _is_explain 不会把「明天有课吗」当成讲解", not _is_explain("明天有课吗"))

print("\n--- ⑧ 静态守卫：分支顺序不能反 ---")
if True:
    src = (BACKEND / "routers" / "planner.py").read_text(encoding="utf-8")
    i_add = src.find('intent_of(goal, bool(ctx_line)) == "add"')
    i_agent = src.find("plan, trace = await run_study_agent(")
    check("★ add 分支必须在调模型**之前**（否则模型已经排完一天了）",
          0 <= i_add < i_agent, f"add@{i_add} agent@{i_agent}")

    i_fail = src.find("if not plan:")
    # 从兜底段**往后**找：`intent_of(...) == "ask"` 现在有两处，
    #   第一处是本地优先（在调模型之前），用它比会得出"顺序反了"的假警报。
    i_ask = src.find('intent_of(goal, bool(ctx_line)) == "ask"', i_fail)
    check("★ AI 不可用的兜底里，ask 必须排在「无条件排计划」之前",
          0 <= i_fail < i_ask, f"not plan@{i_fail} ask@{i_ask}")

    i_first = src.find("_local_ask_first(courses, goal, ddate.today())")
    check("★ 本地优先答必须排在调模型之前（AI 在线时也不许它自由发挥）",
          0 <= i_first < i_agent, f"local_first@{i_first} agent@{i_agent}")

    sa = (BACKEND / "services" / "study_agent.py").read_text(encoding="utf-8")
    i_sa = sa.find("if parse_schedule_add(s):")
    i_verb = sa.find("if any(h in s for h in _PLAN_VERBS):")
    check("★ intent_of 里 add 判定必须排在 _PLAN_VERBS 之前",
          0 <= i_sa < i_verb, f"add@{i_sa} verbs@{i_verb}")


print("\n" + "=" * 60)
print(f"  结论: {passed} 通过 / {len(failed)} 失败")
if failed:
    for f in failed:
        print("   - " + f)
print("=" * 60)
sys.exit(1 if failed else 0)
