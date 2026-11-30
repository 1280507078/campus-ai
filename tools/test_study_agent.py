#!/usr/bin/env python3
"""学业规划 Agent（function calling）的契约与行为测试。

跑法：python tools/test_study_agent.py

## 为什么要单独测这一块

Agent 和普通接口不一样：它**会自己决定调哪个工具、传什么参数**。这意味着
"接口返回 200"根本不能说明它对 —— 模型可能拿错参数、拿错日期、甚至调用一个
不存在的工具，然后一本正经地输出一份看起来很正常、其实完全错的计划。
此处开发过程中就真的遇到了这个（见下面「锚点日期」那条），所以这里逐个钉死。

## 测试里的两个注意点，写的时候必须绕开

1. **必须用临时数据库。** 这个测试要 `init_db()` 才能读 `time_slots`，
   而默认路径是 `backend/campus_ai.db` —— 那个文件一旦出现在项目目录里，
   下次部署就会把它**原样推上线上覆盖真实数据**（这种情况今天已经出现过一次）。
   所以文件顶部先把 `DATABASE_URL` 指到 `%TEMP%` 下的临时文件。

2. **不许调真模型。** 这里全部是工具层的确定性断言：给定输入，输出必须可预期。
   要不要联网（天气）也做了跳过处理，CI / 断网机器上照样能跑完。
"""
from __future__ import annotations

import asyncio
import datetime as dt
import inspect
import os
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"

# 先改数据库指向，再 import 任何 backend 模块 —— config 在导入时就会实例化 settings
_TMP_DB = Path(tempfile.gettempdir()) / "campus_ai_agent_test.db"
if _TMP_DB.exists():
    _TMP_DB.unlink()
os.environ["DATABASE_URL"] = "sqlite:///" + _TMP_DB.as_posix()

# 向量库必须断掉：本文件用**临时 SQLite**，但 `.env` 里的
#    QDRANT_URL 指向**真实云实例**。临时库里 user_id 从 1 开始，
#    走一次「注销账号」就会按 id 去清真实向量库 —— 清掉的是**别的真人的情绪记忆**。
#    空 URL 会让 services.qdrant.is_configured() 直接返回 False，全程 no-op。
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""


sys.path.insert(0, str(BACKEND))

from database import get_session_factory, init_db          # noqa: E402
from services import study_agent as A                       # noqa: E402

_passed = 0
_failed = 0


def check(title: str, cond: bool, detail: str = "") -> None:
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  [PASS] {title}" + (f"  {detail}" if detail else ""))
    else:
        _failed += 1
        print(f"  [FAIL] {title}  {detail}")


# ---------------------------------------------------------------------------
# 搭一个受控环境
# ---------------------------------------------------------------------------
init_db()
db = get_session_factory()()

D1, D2 = "2026-10-15", "2026-10-16"
COURSES = [
    # 两条**紧挨着**的课（09:45 结束 + 09:45 开始）—— 专门用来验证占用段会合并
    {"date": D1, "type": "course", "start": "08:10", "end": "09:45",
     "name": "数据结构", "location": "博文楼-301"},
    {"date": D1, "type": "course", "start": "09:45", "end": "11:00",
     "name": "高等数学", "location": "知行楼A203"},
    {"date": D2, "type": "activity", "start": "19:20", "end": "20:05",
     "name": "社团例会", "location": ""},
]
CTX = {"db": db, "user": None, "courses": COURSES, "window": (D1, D2)}
run = lambda name, args: asyncio.run(A._run_tool(name, args, CTX))   # noqa: E731


print("\n--- ① 工具定义（模型就是靠这些说明决定用不用的）---")
names = [t["function"]["name"] for t in A.TOOLS]
# 5 个「查数据」+ 1 个「查学校文档」+ 2 个「待办」（build d 加的）。这个数字是**故意钉死的**：
# 多出来的必须是真工具（有数据源、能被派发），不能为了"看起来工具多"凑数。
check("工具数量 = 8（5 个查数据 + 1 个查文档 + 2 个待办）", len(A.TOOLS) == 8, str(names))
QUERY_TOOLS = {"get_timetable", "get_class_schedule", "find_free_slots",
               "get_building_info", "get_weather", "search_campus_docs"}
TODO_TOOLS = {"create_todo", "list_todos"}
check("★ 查数据的 5 个工具都还在（少一个 Agent 就开始编）",
      QUERY_TOOLS <= set(names), str(sorted(QUERY_TOOLS - set(names))))
check("★ 待办 2 个工具都在（「帮我记一下」靠它，没有就只能嘴上答应）",
      TODO_TOOLS <= set(names), str(sorted(TODO_TOOLS - set(names))))
check("工具名唯一（重名会让派发错乱）", len(names) == len(set(names)))
check("每个工具都有非空 description", all((t["function"].get("description") or "").strip()
                                        for t in A.TOOLS))
check("每个工具都是 type=function 且带 parameters",
      all(t.get("type") == "function" and t["function"].get("parameters") for t in A.TOOLS))
check("★ TOOLS 里的名字全都能被派发（不会落到「未知工具」）",
      all(n in A._SYNC_TOOLS or n in A._ASYNC_TOOLS for n in names),
      str([n for n in names if n not in A._SYNC_TOOLS and n not in A._ASYNC_TOOLS]) or "全部可派发")
unknown_res, _ = run("no_such_tool", {})
check("★ 未知工具返回错误而不是抛异常（Agent 循环不能因为工具名错了就崩）",
      "error" in unknown_res, str(unknown_res))


print("\n--- ② ★ 锚点日期（本轮修掉的真实事故）---")
# 事故经过：不给出"今天是几号"时，模型把今天猜成 ，
# 于是查了 2023 年的课表、拿到 0 门课，最后交出一份和真实课表毫无关系的计划，
# 而且从输出上完全看不出来错在哪。下面这几条把这个锚点钉死。
msg = A.build_user_message(dt.date(2026, 10, 14), 3, "期末冲 90 分", "我是一名大二学生。")
check("★ 提示词里必须写明「今天」的绝对日期", "2026-10-14" in msg, msg.replace("\n", " | ")[:90])
check("★ 并且写明计划的起止区间（含截止日）", "2026-10-16" in msg, "截止日 2026-10-16")
check("★ 明确禁止模型自己推测日期", "不要自己推测今天是几号" in msg)
check("★ 天数上限被夹到 30（传 999 也不能炸）",
      "这 30 天" in A.build_user_message(dt.date(2026, 10, 14), 999, "g"))
check("★ 天数下限被夹到 1（传 0 / 负数也不能出「这 0 天」）",
      "这 1 天" in A.build_user_message(dt.date(2026, 10, 14), 0, "g"))

# **逐天把「日期（周X）」列出来，让模型照抄而不是自己算星期**。
#   模型拿到「今天的日期是 （周四）」之后，仍会把 10-15 写成「（周六）」、
#   10-16 写成「（周日）」—— 整串星期跟着错。
#   计划里每天都顶着星期，错一天就是全篇错，而它自己完全意识不到。
#   给一份"抄"的清单，就不依赖它的日期算术。
check("★ 逐天给出「日期（周X）」清单（2026-10-14 是周三）",
      "2026-10-14（周三）" in msg, msg.replace("\n", " | ")[:160])
check("★ 清单里每一天都带星期（10-15 周四 / 10-16 周五）",
      "2026-10-15（周四）" in msg and "2026-10-16（周五）" in msg)
check("★ 并且明说「星期照抄、不要自己推算」", "不要自己推算" in msg)
check("★ 天数变了清单也跟着变（1 天的清单里不该出现第二天）",
      "2026-10-15（周四）" not in A.build_user_message(dt.date(2026, 10, 14), 1, "g"))

# ---- 多轮对话----
ctx_msg = A.build_user_message(dt.date(2026, 10, 14), 3, "改成两周", "", 
                               "这是连续对话。用户还说过：「期末数据结构冲 90 分」。")
check("★ context 会被拼进用户消息（「改成两周」这种短追问要靠它才读得懂）",
      "连续对话" in ctx_msg and "期末数据结构" in ctx_msg)
check("★ context 为空时不会留下多余空行",
      "\n\n" not in A.build_user_message(dt.date(2026, 10, 14), 3, "g"))


print("\n--- ② b ★ 意图分流：问个事就别排计划（2026-10-17）---")
# 起因（真事故）：学业规划页加了「快捷命令」胶囊之后，点「这周哪天空」得到的回答是
#   「……接下来，我将根据这些空闲时段为您制定学习计划。请稍等片刻。」
# 然后就没有然后了 —— 页面上不会再有第二轮。
# 根因不在 system prompt，而在用户消息：那里**无条件**写着「请为我制定学习计划」，
# 模型当然会说要制定计划。所以在 build_user_message 里按意图分岔。
PLAN_CASES = [
    ("这周哪几天有空档？", False),
    ("明天上课要带伞吗？", False),
    ("平远楼在哪上课？南区还是北区？", False),
    ("我记的待办还有哪些？", False),
    ("帮我记一下：周四要交作业。", False),
    ("帮我排 3 天的复习计划，安排在空档里。", True),
    # 这句里有"计划"两个字，但诉求是把已经排好的东西落地，不是再排一遍。
    #   没这条守卫的话，模型会把已有计划原样复述、待办一条都不建。
    ("把刚才那份计划里的任务记成待办，最多 5 条。", False),
    ("把这份计划记下来", False),
    # 这句若判 False（"没说要排 → 先答/先问"）就不对：
    #   用户已经在陈述目标，回一句"加油"等于没听懂。
    #   现在「有具体对象 + 动作/意愿」就排。见 intent_of 的 ③。
    ("期末数据结构冲 90 分，顺便把六级过了", True),
    ("我想补一补高数", True),

    # ---- 「让伴学识别的更智能」新增 ----
    # 起因：用 27 句大学生真会说的话体检时**判错 12 句**，全是同一类 ——
    # 说了具体目标、但没说"排/计划/安排"这几个字，于是被判成"只是在聊天"。
    # 用户把话说全了却没被听懂，比多问一句更伤人。
    ("明天考高数，帮我突击一下", True),          # 「突击」
    ("每天学两小时英语，坚持两周", True),        # 对象(英语) + 动作(学)
    ("晚上想练练英语听力", True),                # 对象(英语/听力) + 动作(练)
    ("这几天想把英语四级补一下", True),          # 对象(英语/四级) + 意愿(想)
    ("我想在周末把大物作业写完", True),          # 对象(大物/作业) + 动作(写)
    ("下周要背 300 个单词，帮我拆一下", True),    # 「背」「拆一下」
    ("周三周四晚上都没课，想刷点题", True),      # 对象(题) + 动作(刷)
    ("这周想把计算机组成的实验报告赶出来", True), # 对象(计算机/报告) + 动作(赶)
    # 「高数太差了，怎么学才能过」判 **explain**（求方法），不排计划 ——
    #   问的是"怎么学"却收到时间表，就是判错。
    #   这类句子用例不带"怎么学"的说法，保留"对象 + 动作"的本来意图。
    ("高数太差了，想补一补", True),              # 对象 + 动作（补一补）
    # 反向：问事实的仍然不能判成"要计划"（这类判错的代价是一整轮白问）
    ("高数考试难吗", False),
    ("我明天几点上课", False),
    ("第二教学楼怎么走", False),
    ("这周还有几节课", False),
    ("我下周有哪些课？", False),
    ("图书馆几点关门", False),
    # 顺序守卫：「这周哪几天有空，帮我排一下」里有"哪"，但用户实际要排。
    #   动词必须优先于疑问词，否则会被判成查空档。
    ("这周哪几天有空，帮我排一下", True),
]
for goal, want in PLAN_CASES:
    check(f"「{goal}」-> {'要计划' if want else '只答问题'}",
          A.needs_plan(goal) is want, f"实际 {A.needs_plan(goal)}")

# 多轮追问：「改成两周」「再细一点」里没有"排/计划"，但它显然在改已有计划
check("★ 多轮短追问「改成两周」仍然当要计划（否则用户改天数会被当成闲聊）",
      A.needs_plan("改成两周", has_history=True) is True)
check("★ 多轮短追问「再细一点」同上", A.needs_plan("再细一点", has_history=True) is True)
# 用户改计划更常说「只要工作日」「挪到下午」，这些词不认时会漏
for _g in ("只要工作日", "把晚上的挪到下午", "去掉周末", "提前一小时"):
    check(f"★ 多轮改计划「{_g}」也要当要计划", A.needs_plan(_g, has_history=True) is True,
          f"实际 {A.needs_plan(_g, has_history=True)}")
check("★ 但多轮里换话题问天气，不硬套成计划",
      A.needs_plan("那明天带伞吗", has_history=True) is False)

# ---------------------------------------------------------------------------
# ① b 第二轮「更智能」：否定 / 评价 / 紧迫 / 简称 / 求助 / 主次
# ---------------------------------------------------------------------------
# 起因：32 句体检（gtest/probe_intent2.py）里**判错 13 句**。
# 共同点是"识不要只看'要什么'，不看'不要什么'"：
#   · 「别再给我排计划了」里有"排"和"计划" → 照样排一份（用户在喊停）
#   · 「你排的这个计划合理吗」里有"排" → 重排一份（用户只想要一句评价）
#   · 「还有三天就考四级了」→ 判闲聊，回一句"加油"（最伤人的一种错）
print("\n--- ① b ★ 第二轮：否定 / 评价 / 紧迫 / 简称 / 求助 / 主次 ---")

# 1) 叫停：句子里有"排/计划"，但诉求正相反
for _g in ("别再给我排计划了", "我不需要计划，先别排",
           "计划先不用了，我就问问明天有没有课"):
    check(f"★ 叫停「{_g}」不许再排一份", A.intent_of(_g) == "ask",
          f"实际 {A.intent_of(_g)}")
# 反向：约束里也有否定，但那是"别排某几天/某段"，不是叫停 —— 仍要排
for _g in ("周末不要给我安排", "上午有课，别排上午", "晚上不要排到十一点以后"):
    check(f"★ 约束「{_g}」不能当成叫停（仍要排）", A.intent_of(_g) == "plan",
          f"实际 {A.intent_of(_g)}")
check("★ 但「这个计划不太行，重排一下」是真要重排",
      A.intent_of("这个计划不太行，重排一下") == "plan")

# 2) 评价已经排出来的计划 —— 问一句，不是重排
check("★「你排的这个计划合理吗」只是问评价", A.intent_of("你排的这个计划合理吗") == "ask",
      f"实际 {A.intent_of('你排的这个计划合理吗')}")

# 3) 紧迫度：只说"还剩几天 / 快考了"，一个动作词都没有
for _g in ("还有三天就考四级了，怎么办", "离期末只剩两周"):
    check(f"★ 紧迫「{_g}」要排（原来判闲聊，只回一句加油）",
          A.intent_of(_g) == "plan", f"实际 {A.intent_of(_g)}")
check("★ 但紧迫句里的天数要用上：「还有三天就考四级了」-> 3 天",
      A.parse_duration_days("还有三天就考四级了，怎么办") == 3)

# 日期不是时长：「11月10日」里的「11月」会被读成 11 个月
#    （→ 30 天），「5日」被读成 5 天 —— 一句带日期的目标会被排成一个月。
check("★ 「从11月10日开始…」不是 30 天",
      A.parse_duration_days("从11月10日开始复习高数，排三天") == 3,
      str(A.parse_duration_days("从11月10日开始复习高数，排三天")))
check("★ 「1月5日有什么课」不是 5 天",
      A.parse_duration_days("1月5日有什么课") is None,
      str(A.parse_duration_days("1月5日有什么课")))
check("  「3个月」仍是 30 天（带「个」才是时长）",
      A.parse_duration_days("3个月计划") == 30, str(A.parse_duration_days("3个月计划")))
check("  「3月」只是月份，不当 3 个月",
      A.parse_duration_days("3月有什么安排") is None,
      str(A.parse_duration_days("3月有什么安排")))
check("★ 反向：「还有三天就放假了」不是学习紧迫，别硬排",
      A.intent_of("还有三天就放假了") == "ask",
      f"实际 {A.intent_of('还有三天就放假了')}")

# 3.85) 「每天 + 时长」是排计划（实测：「每天学习两小时」
#   被 `_ASK_PAT` 当成"能学多久"→ 页面回「这句我没看懂要做什么」）。
check("★「每天学习两小时」要排，不是问句",
      A.intent_of("每天学习两小时") == "plan",
      f"实际 {A.intent_of('每天学习两小时')}")
check("★ 但「每天两小时够吗」是真在问，别硬排",
      A.intent_of("每天两小时够吗") == "ask",
      f"实际 {A.intent_of('每天两小时够吗')}")
check("  光说「两小时」也不算要排", A.intent_of("两小时") == "ask",
      f"实际 {A.intent_of('两小时')}")

# 3.9) ：求方法 / 求讲解 = explain，不许排时间表
for _g in ("高数怎么复习", "我记不住单词怎么办", "线代怎么学才能过", "这个题我不会",
           "TOEFL 口语怎么练", "高数太差了，怎么学才能过"):
    check(f"★ 求方法「{_g}」-> explain", A.intent_of(_g) == "explain",
          f"实际 {A.intent_of(_g)}")

# 3.95) 「过六级」这类说法：一个 `_STUDY_ACTIONS` 都不带时，全被判成"没看懂"

for _g in ("过六级", "考六级", "考个四级", "两周过六级", "把六级过了",
           "这两周把六级过了", "这次六级一定要过", "我想过六级"):
    check(f"★ 考试目标「{_g}」得认出来", A.intent_of(_g) == "plan",
          f"实际 {A.intent_of(_g)}")
    check(f"  并且不算「没看懂」{_g}", A.is_unclear(_g) is False)
check("★「四级怎么过」问的是方法，不是排表",
      A.intent_of("四级怎么过") == "explain", f"实际 {A.intent_of('四级怎么过')}")
# 反向：报结果 / 说失败，不许变成一份七天计划
for _g in ("我六级过了", "上次六级没过", "六级又没过"):
    check(f"★ 报结果「{_g}」不该排计划", A.intent_of(_g) != "plan",
          f"实际 {A.intent_of(_g)}")
# 「考」只有在紧跟考试对象时才算动作 —— 否则「考试安排」也会变成排计划
check("★「考试时间」不会因为一个「考」字被判成学习目标",
      A._has_study_target("考试时间") is False)


for _g in ("计网太难了，帮我理一下", "概统要考了，想刷点题", "高代作业写不完了",
           "微积分完全不会", "CET-4 想冲 500 分", "TOEFL 想冲 100 分"):
    check(f"★ 简称「{_g}」得认得出来", A.intent_of(_g) == "plan",
          f"实际 {A.intent_of(_g)}")

# 5) 求助 / 主次：没有动作词，但意思很明确
for _g in ("微积分完全不会", "高数多留点时间，其他随意", "重点放高数，英语少排点"):
    check(f"★ 求助/主次「{_g}」要排", A.intent_of(_g) == "plan",
          f"实际 {A.intent_of(_g)}")
check("★ 反向：纯情绪不排计划（该走情绪陪伴）",
      A.intent_of("我最近好累，什么都不想学") == "ask")

# 6) 问事实补漏：「是哪门」不在疑问表里时，"作业 + 要"会被当成要排计划
for _g in ("明天要交的作业是哪门", "高数老师叫什么", "四级和六级哪个难"):
    check(f"★ 问事实「{_g}」不该排计划", A.intent_of(_g) == "ask",
          f"实际 {A.intent_of(_g)}")

# 7) 约束解析：用户只给了"不要什么"，这些必须原样传下去
check("★「每天别超过两小时」-> 上限 2 小时",
      A.parse_constraints("每天别超过两小时").get("cap_hours") == 2.0,
      str(A.parse_constraints("每天别超过两小时")))
check("★「两小时以内」也认", A.parse_constraints("两小时以内").get("cap_hours") == 2.0)
check("★「周末不要给我安排」-> 周六 + 周日两天都不排",
      A.parse_constraints("周末不要给我安排").get("avoid_days") == ["周六", "周日"],
      str(A.parse_constraints("周末不要给我安排")))
check("★「上午有课，别排上午」-> 不排上午",
      A.parse_constraints("上午有课，别排上午").get("avoid_parts") == ["上午"])
# 12 小时制问题：「十一点」是夜里 23 点，不是上午 11 点（原样输出会让模型以为 11:00 收工）
check("★「晚上不要排到十一点以后」-> 23:00（不是 11:00）",
      A.parse_constraints("晚上不要排到十一点以后").get("latest") == "23:00",
      str(A.parse_constraints("晚上不要排到十一点以后")))
check("★「十点前收工」-> 22:00",
      A.parse_constraints("十点前收工").get("latest") == "22:00")
check("★「23点以后不要排」保持 23:00（已是 24 小时制）",
      A.parse_constraints("23点以后不要排").get("latest") == "23:00")
check("★ 没有约束时返回空字典（不能凭空加限制）",
      A.parse_constraints("帮我排两周") == {}, str(A.parse_constraints("帮我排两周")))
check("★ 多条约束一次全认",
      A.parse_constraints("周末别排，每天最多三小时，晚上十点前收工")
      == {"cap_hours": 3.0, "latest": "22:00", "avoid_days": ["周六", "周日"]},
      str(A.parse_constraints("周末别排，每天最多三小时，晚上十点前收工")))

# 8) 约束必须**写进用户消息** —— 认出来但没传下去等于没认
_cmsg = A.build_user_message(dt.date(2026, 10, 18), 7,
                             "帮我排下周，周末别排，每天最多三小时，晚上十点前收工")
check("★ 用户消息里明写「每天最多 3 小时」", "每天**最多 3 小时**" in _cmsg,
      _cmsg.replace("\n", " | ")[-260:])
check("★ 用户消息里明写不排周六、周日", "周六" in _cmsg and "周日" in _cmsg)
check("★ 用户消息里明写最晚 22:00", "22:00" in _cmsg)
check("★ 没给约束时不许出现这段空话",
      "用户还给了这些限制" not in A.build_user_message(dt.date(2026, 10, 18), 7, "帮我排两周"))

# 9) 最难的一处：「周末别排」被当成「排周末」
#    「帮我排下周的计划，周末别排」若解析成 (10-24, 2) ——
#    窗口变成"只排周六周日"，用户消息里写「只排这 2 天」，模型只好排了周末。
_D18 = dt.date(2026, 10, 18)
_G_LIM = "帮我排下周的计划，周末别排，每天最多两小时，晚上十点前收工"
check("★★「下周…周末别排」要认成下周 7 天，不能认成周末两天",
      A.parse_date_range(_G_LIM, _D18) == (dt.date(2026, 10, 19), 7),
      str(A.parse_date_range(_G_LIM, _D18)))
check("★ 但「这周末帮我排」照旧 = 周六起两天（没否定就别乱改）",
      A.parse_date_range("这周末帮我排", _D18) == (dt.date(2026, 10, 24), 2),
      str(A.parse_date_range("这周末帮我排", _D18)))
check("★「周末不要给我安排」不该被当成日期",
      A.parse_date_range("周末不要给我安排", _D18) is None,
      str(A.parse_date_range("周末不要给我安排", _D18)))
check("★「上午有课，别排上午」也不该被当成日期",
      A.parse_date_range("上午有课，别排上午", _D18) is None)
_LMSG = A.build_user_message(dt.date(2026, 10, 18), 7, _G_LIM, "", "",
                             want_plan=True, start=dt.date(2026, 10, 19))
check("★★ 日期清单里**不能出现**周六周日（出现了模型就会照着排）",
      "10-24" not in _LMSG.split("本次要覆盖的日期")[1].split("先用工具")[0]
      and "10-25" not in _LMSG.split("本次要覆盖的日期")[1].split("先用工具")[0],
      _LMSG.split("本次要覆盖的日期")[-1][:120])
check("★ 明确写出那两天不许出现", "不要排" in _LMSG and "2026-10-24" in _LMSG)
check("★「这 N 天」的 N 跟清单条数一致（不能一个说 7 一个给 5）",
      "这 5 天" in _LMSG, _LMSG.split("\n")[2][:80])
check("★ 有上限时，不再要求「每天 3-4 条」（那是 4 小时，直接超出上限）",
      "不超过 2 小时" in _LMSG and "每天最多 3-4 条" not in _LMSG)

# 10) 每日上限的**确定性兜底**：模型算不清加法，就由后端压
#     三次提示词写法都失败（2h → 排出 100+120=220 分钟），见 enforce_daily_cap 注释。
_RAW = ("**2026-10-19（周一）**\n"
        "- 08:00-09:40：复习高等数学\n"
        "- 09:40-11:40：预习大学英语\n"
        "\n**2026-10-20（周二）**\n"
        "- 09:40-11:40：复习大学英语\n"
        "- 12:00-14:00 午休\n")
_capped = A.enforce_daily_cap(_RAW, 2)
check("★★ 超预算的段被删掉，不再出现 09:40-11:40 那段（100+120 超 120 分钟）",
      "09:40-11:40：预习大学英语" not in _capped, _capped.replace("\n", " | "))
check("★ 保留的那段原样不动（不改内容、不重排）",
      "08:00-09:40：复习高等数学" in _capped)
check("★ 正好 120 分钟的那天不动（09:40-11:40 保留）", "09:40-11:40：复习大学英语" in _capped)
check("★ 午休不算学习时长，不会被删也不会占预算", "12:00-14:00 午休" in _capped)
check("★ 没写日期时原样返回（宁可不动，也不要误改）",
      A.enforce_daily_cap("- 08:00-10:00 复习", 2) == "- 08:00-10:00 复习")
check("★ 没超预算时一个字符都不改",
      A.enforce_daily_cap(_RAW, 6) == _RAW)

# 11) 「别排周末」也由后端删：模型偶发自己把周末补回来（同一句话两次，一次排一次不排）
_WK = ("**2026-10-23（周五）**\n- 08:00-09:40：复习高数\n"
       "**2026-10-24（周六）**\n- 08:00-09:40：复习英语\n"
       "**2026-10-26（周一）**\n- 08:00-09:40：复习数据结构\n")
_wk_out = A.strip_avoided_days(_WK, ["周六", "周日"])
check("★★ 说了周末别排，计划里的周六整段被删掉",
      "2026-10-24" not in _wk_out and "复习英语" not in _wk_out,
      _wk_out.replace("\n", " | "))
check("★ 周五、周一原样保留", "2026-10-23" in _wk_out and "2026-10-26" in _wk_out)
check("★ 没说要避开的日子时不改一个字",
      A.strip_avoided_days(_WK, []) == _WK)
check("★ 只避开周日时，周六照样留（别一删删两天）",
      "2026-10-24" in A.strip_avoided_days(_WK, ["周日"]))

# 12) 另一种排版：日期和时段**挤在同一行**（模型就这么写）
#     「- （周日）：10:00-12:00 英语，14:00-16:00 高数」
#     看到行首不是时间就当成"日期标题行"整行跳过时，四小时一天照旧漏过去。
_ONE = ("2026年10月18日至2026年10月31日的学习计划如下：\n\n"
        "- 2026-10-18（周日）：10:00-12:00 学习英语（第1章），14:00-16:00 学习英语（第2章）\n"
        "- 2026-10-19（周一）：10:00-12:00 学习英语（第3章），14:00-16:00 学习英语（第4章）\n")
_one_out = A.enforce_daily_cap(_ONE, 2.5)
check("★★ 一行里两段（4 小时）也要压到 2.5 小时以内",
      _one_out.count("14:00-16:00") == 0, _one_out.replace("\n", " | ")[-160:])
check("★ 删第二段时连它前面的逗号一起删（不能留下「英语（第1章），」）",
      "，" not in _one_out.split("- 2026-10-18（周日）：")[1].split("\n")[0],
      _one_out.split("\n")[2])
check("★ 两周的标题行原样保留", "2026年10月18日至2026年10月31日" in _one_out)

# 13) 兜底计划里「专注时段（2 小时，英语或专业课复习）」这种**括号里带逗号**的行：
#     按逗号切开会把"英语或专业课复习）"剩在下一行，就是这么坏掉的。
_LOCAL = ("· 第 1 天（2026-10-18 周日）\n"
          "    - 上午 08:00-10:30：攻难点 / 写作业（最难的事放在最前面）\n"
          "    - 下午 14:00-17:00：刷题 / 实验 / 项目实践\n"
          "    - 晚间 19:30-21:30：专注时段（2 小时，英语或专业课复习）\n")
_loc_out = A.enforce_daily_cap(_LOCAL, 2.5)
check("★★ 括号里的逗号不算分句符（不能剩下「英语或专业课复习）」孤零零一行）",
      "英语或专业课复习" not in _loc_out, _loc_out.replace("\n", " | "))
check("★ 只留下 150 分钟那一段，其余整段删掉", "08:00-10:30" in _loc_out
      and "14:00-17:00" not in _loc_out and "19:30-21:30" not in _loc_out)
check("★ 括号内的逗号在没超预算时照旧保留",
      A.enforce_daily_cap(_LOCAL, 12) == _LOCAL)

# 14) 兜底计划的天数也要跟 AI 版一致（否则「坚持两周」一超时就只剩 7 天）
_router_src = (BACKEND / "routers" / "planner.py").read_text(encoding="utf-8")
check("★★ 兜底计划的天数用了 parse_duration_days（AI 超时也照排两周）",
      "dur = parse_duration_days(goal" in _router_src
      and "dur if dur else" in _router_src)

# 15) 天数多的时候每天只写一段：14 天 × 2~3 段会被预算截断，
#     最后只剩一行「学习第X章内容」，甚至只排了 1 天。
_m14 = A.build_user_message(dt.date(2026, 10, 18), 14, "每天学两小时英语，坚持两周")
_m7 = A.build_user_message(dt.date(2026, 10, 18), 7, "复习高数")
check("★ 14 天：要求每天只写 1 段（否则说不完、被截断）",
      "每天只写 1 段" in _m14 and "每天最多 3-4 条" not in _m14)
check("★ 7 天：照旧最多 3-4 条（别把正常情况也砍成一段）",
      "每天最多 3-4 条" in _m7)

# 16) 「两周」只回了一行就收尾 —— 必须判成"不够格"，降级到本地框架
#     真实返回：「至 10-31 的学习计划如下：- 10:00-12:00 英语学习」
#     标题写着两周，正文只有一句话，用户完全看不出这是残缺的。
_THIN = ("2026-10-18（周日）至2026-10-31（周六）的学习计划如下：\n"
         "- 08:00-10:00 英语学习：学习英语语法章节\n"
         "- 12:00-14:00 午休\n"
         "- 18:00-20:00 自由活动\n")
check("★★ 两周却只写了一条（午休/自由活动不算）→ 判不够格",
      A.plan_covers_days(_THIN, 14) is False)
check("★ 同一份东西当成「排 1 天」是够的（别把短计划一棍子打死）",
      A.plan_covers_days(_THIN, 1) is True)
_GOOD = "".join(f"- 2026-10-{18 + i}（周{i}）：10:00-12:00 学英语（第{i + 1}章）\n"
                for i in range(7))
check("★ 真排满 7 天的成果要认（别误杀）",
      A.plan_covers_days(_GOOD, 7) is True and A.plan_covers_days(_GOOD, 14) is True)
check("★ 空串判不够格", A.plan_covers_days("", 7) is False)

# 17) 只写「10-19」这种日期的排版也要认；但不能把 "08:00-09:40" 里的 "00-09" 当一天
_MMDD = ("第 1 天（10-19 周一）\n- 08:00-10:00 英语\n- 14:00-16:00 高数\n"
         "第 2 天（10-20 周二）\n- 09:40-12:00 数据结构\n")
_mmdd_out = A.enforce_daily_cap(_MMDD, 2)
check("★★「10-19」也算日期边界（否则上限整段失效）",
      "14:00-16:00 高数" not in _mmdd_out, _mmdd_out.replace("\n", " | "))
check("★ 但「08:00-09:40」不能被当成一天（否则每天都被清零，等于没压）",
      "09:40-11:40 数据结构" in _mmdd_out or "09:40-12:00 数据结构" not in _mmdd_out,
      _mmdd_out.replace("\n", " | "))
check("★ 单日超时的第二段被截到正好 120 分钟", "09:40-11:40 数据结构" in _mmdd_out)










# 用户消息本身也要跟着变 —— 这才是根因所在
msg_q = A.build_user_message(dt.date(2026, 10, 14), 7, "这周哪几天有空档？", want_plan=False)
check("★ 非计划轮：用户消息里**不许**再出现「制定学习计划」",
      "制定学习计划" not in msg_q, msg_q.replace("\n", " | ")[:120])
check("非计划轮：明确写清「这一轮不要排计划」", "不要排学习计划" in msg_q)
check("非计划轮：仍然给日期锚点（空档也要按日期查）", "2026-10-14" in msg_q)
check("计划轮：仍然照旧要一份计划",
      "制定学习计划" in A.build_user_message(dt.date(2026, 10, 14), 3, "帮我排 3 天"))

# ---------------------------------------------------------------------------
# ② c 日期与时长：输入里说的时间要真的认出来
# ---------------------------------------------------------------------------
# 起因：「这周哪几天有空档」只答得出「就今天」；「周三周四」只排周三；
#       「坚持两周」永远只排 7 天。都是「说了、系统没接住」。
print("\n--- ② c ★ 日期与时长（2026-10-18）---")
_T = dt.date(2026, 10, 18)          # 周日
check("★「这周」= 今天~本周日，不含已经过去的日子（周日问就只剩今天）",
      A.parse_date_range("这周哪几天有空档？", _T) == (dt.date(2026, 10, 18), 1),
      str(A.parse_date_range("这周哪几天有空档？", _T)))
check("★ 周三问「这周」-> 周三到周日 5 天（不是整周 7 天，否则模型会答过去的周一、周二）",
      A.parse_date_range("这周哪几天有空档？", dt.date(2026, 10, 14))
      == (dt.date(2026, 10, 14), 5),
      str(A.parse_date_range("这周哪几天有空档？", dt.date(2026, 10, 14))))
check("★ 起点万一落在昨天（_fix 留了一天容差），排计划时要夹回今天",
      A._clamp_window(dt.date(2026, 10, 17), 2, _T, True) == (dt.date(2026, 10, 18), 1))
check("★ 问空档时不夹（用户要看哪天就得给哪天）",
      A._clamp_window(dt.date(2026, 10, 17), 2, _T, False) == (dt.date(2026, 10, 17), 2))
check("★「周三周四」认两天（原来只认周三）",
      A.parse_date_range("周三周四晚上都没课，想刷点题", _T) == (dt.date(2026, 10, 21), 2),
      str(A.parse_date_range("周三周四晚上都没课，想刷点题", _T)))
check("★「周三到周五」认三天（区间，别被单天规则吃掉）",
      A.parse_date_range("周三到周五帮我排", _T) == (dt.date(2026, 10, 21), 3),
      str(A.parse_date_range("周三到周五帮我排", _T)))
check("★「周三和周六」不相邻就不假装连续，只取第一天",
      A.parse_date_range("周三和周六复习", _T)[1] == 1)
for goal, want in [("每天学两小时英语，坚持两周", 14), ("帮我排一个月", 30),
                   ("这三天想冲刺一下", 3)]:
    check(f"只说时长「{goal}」-> {want} 天",
          A.parse_duration_days(goal) == want, str(A.parse_duration_days(goal)))
# 反向：「下周 / 这周」里的"周"、"每天"里的"天"、"300 个单词"的"个"都不是时长
#   —— 认错的话「下周复习高数」会被排成 7 天、排到下周以外去。
for goal in ("下周复习高数", "这周冲刺", "每天学两小时英语", "下周要背 300 个单词", "明天考试"):
    check(f"★「{goal}」不该被当成时长", A.parse_duration_days(goal) is None,
          str(A.parse_duration_days(goal)))

# ---------------------------------------------------------------------------
# ② d 每日学习量
# ---------------------------------------------------------------------------
# 「每天学两小时英语」只判出"想学习"时，两小时这个**量**完全没传下去
# 模型排 40 分钟也算"照做了"。用户给了量就得按量来。
print("\n--- ② d ★ 每日学习量（2026-10-18）---")
for goal, want in [("每天学两小时英语", 2.0), ("每晚一个半小时", 1.5),
                   ("每天 3 小时", 3.0), ("每天半小时", 0.5)]:
    check(f"每日量「{goal}」-> {want:g} 小时",
          A.parse_daily_hours(goal) == want, str(A.parse_daily_hours(goal)))
for goal in ("帮我排 3 天的复习计划", "下周复习高数", "每天学英语"):
    check(f"★「{goal}」没给每日量，不要瞎约束", A.parse_daily_hours(goal) is None,
          str(A.parse_daily_hours(goal)))
_hmsg = A.build_user_message(dt.date(2026, 10, 18), 7, "每天学两小时英语，坚持两周")
check("★ 每日量要写进用户消息（否则模型全凭感觉排）", "每天约 2 小时" in _hmsg,
      _hmsg.replace("\n", " | ")[:220])
check("★ 没给量时不许凭空加这条约束",
      "每天约" not in A.build_user_message(dt.date(2026, 10, 18), 7, "帮我排 3 天的复习计划"))
check("★ 默认参数是「要计划」（老调用方不传也不会静默变成不排）",
      A.build_user_message(dt.date(2026, 10, 14), 3, "g").find("制定学习计划") > 0)

# ---- 「说了等于没说」的目标：先问一句，别硬排 ----
# 「帮我排个计划」里没有任何可执行对象，硬排出来的一定是通用模板
# （上午专业课、下午英语），看着像计划，和这个学生无关。
VAGUE_CASES = [
    ("帮我排个计划", True),
    ("帮我排 3 天的计划", True),                    # 只有天数，也不知道学什么
    ("帮我排 10 天的计划", True),                   # 两位数：只摘「天」会剩 "10"，漏判
    ("帮我排两周", True),                           # 中文时长
    ("排一下", True),
    # 「制定 / 方案 / 学习」也是空壳词 —— 说了"学习方案"但没说学什么，
    #   硬排出来还是通用模板，先问一句更合适。
    ("帮我制定个学习方案", True),
    ("帮我排高数的计划", False),
    ("帮我排 3 天：期末数据结构冲 90 分", False),
    ("期末数据结构冲 90 分，顺便把六级过了", False),
    ("帮我排天气最好的那几天练跑步", False),          # 「天」在词里，不能被当成时长摘掉
]
for goal, want in VAGUE_CASES:
    check(f"「{goal}」-> {'先问一句' if want else '直接排'}",
          A.looks_vague(goal) is want, f"实际 {A.looks_vague(goal)}")

msg_v = A.build_user_message(dt.date(2026, 10, 14), 7, "帮我排个计划", vague=True)
check("★ 空目标轮：用户消息里**不许**再出现「制定学习计划」（那是它硬排的根源）",
      "制定学习计划" not in msg_v, msg_v.replace("\n", " | ")[:120])
check("空目标轮：明确要求「问清楚」且问完就停", "问清楚" in msg_v and "不要排计划" in msg_v)
check("空目标轮：仍然给日期锚点（万一它顺带提到日期也不会编）", "2026-10-14" in msg_v)

# 「记成待办」这一轮要在用户消息里**点名工具**：模型会去 list_todos 查一遍，
# 然后回「目前没有待办」—— 用户要的是把计划**建**出来，不是查。
msg_t = A.build_user_message(dt.date(2026, 10, 14), 2,
                             "把刚才那份计划里的任务记成待办，最多 5 条。",
                             want_plan=False, want_todo=True)
check("★ 「记成待办」轮：用户消息点名 create_todo", "create_todo" in msg_t)
check("★ 并且明确禁止用 list_todos 去查（模型两次都往这儿跑）", "不要" in msg_t and "list_todos" in msg_t)
check("★ 还给了条数上限（不然会把整份计划拆成二十条）", "最多 5 条" in msg_t)
check("普通的问事轮不该出现 create_todo",
      "create_todo" not in A.build_user_message(dt.date(2026, 10, 14), 7, "明天带伞吗？", want_plan=False))


print("\n--- ② c ★ 工具调用被当成答案吐出来（2026-10-17）---")
# 模型把「查 7 天」拆成一天一次调 find_free_slots，4 轮被耗光，
# 最后一轮强制 tool_choice="none" 时，它把工具调用原样吐了出来：
#     find_free_slots
#     {"date": ""}
# 这种内容贴到界面上等于没答，必须识别成"不可用"，让调用方降级成本地计划。
check("★ 识别出「工具名 + JSON」的垃圾输出",
      A.looks_like_tool_dump('find_free_slots\n{"date": "2026-10-20"}') is True)
check("★ 也认「只有工具名」这种",
      A.looks_like_tool_dump("get_weather") is True)
check("正常回答不会被误判（哪怕它提到工具名）",
      A.looks_like_tool_dump("我先查了你的时间表，周五 9:40 之后有空。") is False)
check("正常计划不会被误判（长文本一律放过）",
      A.looks_like_tool_dump("**第 1 天**\n- 19:00-20:30 数据结构") is False)
check("空串不算垃圾输出（空串走另一条分支）",
      A.looks_like_tool_dump("") is False)

SRC = open(A.__file__, encoding="utf-8").read()
check("★ 同名同参数的工具调用会复用结果（别让重复查询吃掉轮次）",
      "dedup_key" in SRC and "与前面重复的查询" in SRC)
check("★ 系统提示里写死了「一次能查 30 天，绝不许一天调一次」",
      "一次能查 30 天" in SRC and "绝不许一天调一次" in SRC)


print("\n--- ③ 工具：节次作息（读 time_slots 表）---")
slots, summary = run("get_class_schedule", {})
check("能读到 18 个节次（与 seed.py 的 DEFAULT_TIME_SLOTS 一致）",
      slots.get("count") == 18, summary)
cls = [s for s in slots["slots"] if s["period_type"] == "class"]
split = [s for s in cls if "start_north" in s and "start_south" in s]
check("只有第三、四节分南北区（2026-2027 作息表：其余节次两区一致）",
      [s["order_no"] for s in split] == [5, 6],
      str([(s["order_no"], s.get("start_north"), s.get("end_north")) for s in split]))
check("北区第三节 10:20-11:05（官方作息表，不是旧的 09:55）",
      any(s["order_no"] == 5 and s.get("start_north") == "10:20"
          and s.get("end_north") == "11:05" for s in split))

# 后端种子与前端 TIME_SLOTS 各有一份作息，改一处漏一处就会「课表格子和 API 说法不同」。
# 之前这两份都还是标着 TODO 的示例值（北区比南区早 5~10 分钟）。
_seed_src = (BACKEND / "seed.py").read_text(encoding="utf-8")
_campus_src = (BACKEND.parent / "frontend" / "js" / "campus.js").read_text(encoding="utf-8")
check("北区第三节 10:20-11:05 在 seed.py 与 campus.js 一致",
      '"10:20", "11:05"' in _seed_src and 'start_north: "10:20", end_north: "11:05"' in _campus_src)
check("旧的示例值（北区 08:00/08:45）已清掉",
      '"08:00", "08:45"' not in _seed_src and 'start_north: "08:00"' not in _campus_src)
hours = [s for s in slots["slots"] if s["period_type"] == "hour"]
check("整点节次不带分区时间（不制造「同一时间两个说法」）",
      hours and all("start_north" not in s for s in hours),
      str(hours[0]) if hours else "")


print("\n--- ④ 工具：空闲时段（算出来的，不是模型猜的）---")
free, summary = run("find_free_slots", {"date": D1, "days": 2})
check("能算出两天", len(free.get("days", [])) == 2, summary)
day1 = free["days"][0]
# 08:10-09:45 与 09:45-11:00 必须**合并成一段** 08:10-11:00，
# 不能出现 "09:45-09:45" 这种零长度空档 —— 那说明合并判据写错了。
check("★ 紧挨着的两条课被合并成一段占用（不产生零长度空档）",
      len(day1["busy"]) == 1, str(day1["busy"]))
starts = [f["start"] for f in day1["free"]]
# 空档下限 MIN_USABLE_MIN=25 分钟：08:00-08:10 这种 10 分钟的
#   **课前缝隙不上报**（课间 5 分钟写不进任何任务，报给模型只会被拿去塞「预习」）。
#   所以第一段空闲是 11:00。
check("★ 空档边界正确：从 11:00 开始（10 分钟缝隙按下限丢弃）",
      starts and starts[0] == "11:00", str(starts))
# 长空档必须在工具层就切开：整段 11 小时交给模型，它会写成
#   「11:00-22:00 自由学习」，等于没排。切完每段都不超过 2 小时。
check("★ 长空档被切成每段 ≤120 分钟（不把 11 小时整块丢给模型）",
      all(f["minutes"] <= 120 for f in day1["free"]),
      str([f["minutes"] for f in day1["free"]]))
check("★ 一天最多给 4 段（上午/下午/晚上各一段，其余按时长补）",
      len(day1["free"]) <= 4 and [f["seq"] for f in day1["free"]]
      == list(range(1, len(day1["free"]) + 1)),
      str([(f["seq"], f["start"]) for f in day1["free"]]))
check("★ 总空档仍是真实差值（挑段不影响 free_total_minutes）",
      day1["free_total_minutes"] == 660, str(day1["free_total_minutes"]))
# 但**后端自己调**的那条路（`free_slots`，待办「建议时段」用）不截断：
#   它要挑"最早能放下的那一段"，按 4 段截断会把 13:00 的空档藏起来、
#   直接建议 18:00。
_alls = A.free_slots(COURSES, D1, 1)["days"][0]["free"]
check("★ free_slots 给全部空档（11:00-22:00 切成 6 段，不按 4 段截）",
      len(_alls) == 6 and [f["start"] for f in _alls][:2] == ["11:00", "13:00"],
      str([f["start"] for f in _alls]))
check("★ 跨午饭的段带 meal 标记（免得排出「12:00-14:00 复习」）",
      day1["free"][0].get("meal") is True, str(day1["free"][0]))
check("★ 结果里带上 min_slot_minutes，让模型知道多短的缝不该排",
      free.get("min_slot_minutes") == 25, str(free.get("min_slot_minutes")))
# 第 2 天只有一条**活动**（19:20-20:05 = 45 分钟），没有课。
# 空档应当是整天 08:00-22:00（840 分钟）**减去**这 45 分钟 = 795。
# 注意「活动」也要算占用：社团例会同样是抽不出人的时间，
#    只算 type=course 会让计划把人排在开会的时候。
check("★ 活动也会占用时间（不只是 course）：840 - 45 = 795 分钟",
      free["days"][1]["free_total_minutes"] == 795 and len(free["days"][1]["busy"]) == 1,
      f"{free['days'][1]['free_total_minutes']} 分钟 / busy={free['days'][1]['busy']}")

print("\n--- ⑤ ★ 防幻觉兜底：越界日期必须被夹回计划窗口 ---")
# 模型自己编日期时（编过 2023 年），如果不夹回去，它会拿另一个年份的空档
# 去排"未来三天"的计划 —— 输出看着完全正常，错得悄无声息。
out_of_range, _ = run("find_free_slots", {"date": "2023-04-15", "days": 3})
check("★ 早于窗口的日期被夹回窗口起点，并在结果里说明",
      out_of_range["days"][0]["date"] == D1 and "note" in out_of_range,
      str(out_of_range["days"][0]["date"]) + " / " + str(out_of_range.get("note", ""))[:40])
late, _ = run("find_free_slots", {"date": "2099-01-01", "days": 1})
check("★ 晚于窗口的日期同样被夹回", late["days"][0]["date"] == D1, late["days"][0]["date"])

# 天数也要夹：
#   问句：「这周哪几天有空档」，那天是周日，范围只剩一天；
#   模型却自己传了 days=7，于是答出「本周有空档的是 10-19、10-23、10-24」——
#   三天全是下周。问什么就答什么，不要替用户扩范围。
CTX_ONE = dict(CTX, window=(D1, D1))
one, _ = asyncio.run(A._run_tool("find_free_slots", {"date": D1, "days": 7}, CTX_ONE))
check("★ 窗口只有 1 天时，模型传 days=7 也只返回 1 天（别替用户扩到下周）",
      len(one["days"]) == 1 and "略去" in one.get("note", ""),
      f"{len(one['days'])} 天 / {one.get('note', '')}")
check("★ 窗口内的天数保持原样（不能把正常的多天查询一起夹掉）",
      len(free["days"]) == 2, str(len(free["days"])))

tt_all, _ = run("get_timetable", {})
check("课表工具默认返回全部（3 条）", tt_all["count"] == 3, str(tt_all["count"]))
tt_one, _ = run("get_timetable", {"date_from": D2, "date_to": D2})
check("按日期过滤生效（只剩第 2 天那条）", tt_one["count"] == 1, str(tt_one["count"]))

# 只在「区间内一条都没命中」时按「星期 + 周次」兜底；
#    只要区间里有一条 date 落在里面的单日记录，锚点在学期初的长期课就全被漏掉 ——
#    答得还很确定。这里两条都必须返回。
CTX_PART = dict(CTX, courses=[
    {"date": D1, "type": "activity", "start": "19:20", "end": "20:05",
     "name": "仅在当天", "weeks": "6周"},
    {"date": "2026-09-17", "type": "course", "start": "08:10", "end": "08:55",
     "name": "每周四", "weeks": "1-20周"},          # 锚点在第 2 周，第 6 周照样上
])
_part, _ = asyncio.run(A._run_tool("get_timetable",
                                   {"date_from": D1, "date_to": D1}, CTX_PART))
_part_names = [c["name"] for c in _part["courses"]]
check("★★ 区间里已有一条单日记录时，长期课也不能漏（按星期+周次筛全）",
      "仅在当天" in _part_names and "每周四" in _part_names, str(_part_names))
tt_bad, _ = run("get_timetable", {"date_from": "2023-04-15", "date_to": "2023-04-17"})
check("★ 与计划窗口毫无交集的区间会被改按窗口返回，并附说明",
      tt_bad["count"] > 0 and "note" in tt_bad,
      f"count={tt_bad['count']} note={str(tt_bad.get('note'))[:50]}")


print("\n--- ⑥ 工具：地点识别（注意 uncertain 不能被当成教学楼）---")
# 场馆（田径场/游泳馆…）与虚拟地点**必须分开**：两者都不是教学楼，
#   但场馆在地图上有独立点位，答「可能是线上课」就是答非所问。
cases = [
    ("知行楼A203", "知行楼", "北区", False, False),
    ("博文楼-301", "博文楼", "南区", False, False),
    ("线上", None, None, True, False),
    ("腾讯会议", None, None, True, False),
    ("田径场", None, None, False, True),
    ("游泳馆", None, None, False, True),
    ("游泳池", None, None, False, True),   # 口语叫法也算场馆
    ("东区宿舍", None, None, False, False),      # 非教学楼，但也**不是**虚拟地点
]
for text, want_b, want_r, want_v, want_venue in cases:
    res, s = run("get_building_info", {"text": text})
    ok = (res.get("building") == want_b and res.get("virtual") is want_v
          and bool(res.get("venue")) is want_venue
          and (res.get("region_label") == want_r if want_r else res.get("region") is None))
    check(f"「{text}」-> building={want_b} region={want_r} "
          f"virtual={want_v} venue={want_venue}", ok, s)

check("★ 对不上任何楼的文本不会被当成教学楼（_norm_building 的兜底会原样返回 + uncertain）",
      run("get_building_info", {"text": "东区宿舍"})[0].get("building") is None)


print("\n--- ⑦ ★ 课程是「每周重复」的（后端唯一口径）---")
# 库里一条 date=（周二）+ weeks="6-8周"，意思是**那几周的每个周二**都上。
# `date` 只说明「属于星期几」，不是「只在那一天」。
# 这里写 `c["date"] != d` 时，录课那一周之外每天都算"全天空闲"
# 模型就把自习排进了上课时段（排出过「14:50-15:35 预习计算机组成原理」）。
_CRS = {"date": "2026-09-08", "weeks": "6-8周", "start": "14:50", "end": "15:35",
        "name": "计算机组成原理"}
for _d, _want, _why in [
    (dt.date(2026, 10, 13), True, "第 6 周周二：在 weeks 里"),
    (dt.date(2026, 10, 20), True, "第 7 周周二：在 weeks 里"),
    (dt.date(2026, 10, 27), True, "第 8 周周二：在 weeks 里"),
    (dt.date(2026, 11, 3), False, "第 9 周周二：不在 weeks 里"),
    (dt.date(2026, 10, 12), False, "同周周一：星期不对"),
]:
    check(f"★ _course_on_date({_d}) -> {_want}（{_why}）",
          A._course_on_date(_CRS, _d) is _want, str(A._course_on_date(_CRS, _d)))
check("空 weeks = 每周都上（兜底不能把课藏起来）",
      A._course_on_date({"date": "2026-09-08", "weeks": ""}, dt.date(2026, 11, 3)) is True)
check("认不出的 weeks 也当每周都上（宁可不隐藏）",
      A._course_on_date({"date": "2026-09-08", "weeks": "每周"}, dt.date(2026, 11, 3)) is True)

# 单周 / 双周：前端 parseWeeks 早就认，后端当成「每周都上」时——
#    课表页只在单周画这门课，AI 算空档时双周也把那格算成占用，两边说法不一致。
check("★★ 「单周」= 1,3,5…19（与课表页同一套规则）",
      A._parse_weeks("单周") == set(range(1, 21, 2)), str(sorted(A._parse_weeks("单周") or [])))
check("★★ 「双周」= 2,4,6…20",
      A._parse_weeks("双周") == set(range(2, 21, 2)), str(sorted(A._parse_weeks("双周") or [])))
check("「1-16周单周」按显式周次算（有数字就不走周期性判断，同前端守卫）",
      A._parse_weeks("1-16周单周") == set(range(1, 17)),
      str(sorted(A._parse_weeks("1-16周单周") or [])))
_ODD = {"date": "2026-09-08", "weeks": "单周", "start": "16:00", "end": "17:40", "name": "体育"}
check("单周课：第 7 周周二（10-20）要上", A._course_on_date(_ODD, dt.date(2026, 10, 20)) is True)
check("单周课：第 6 周周二（10-13）不上", A._course_on_date(_ODD, dt.date(2026, 10, 13)) is False)

# 学期外：`_course_on_date` 对学期外一律返回 True（"保守当成要上"）时
#    于是问「有什么课」会照搬周一的课表答「有 2 门」—— 寒假里打开首页
#    也是「今天有 3 节课」。课表只覆盖 1~20 周，学期外没有"第几周"这回事。
check("★★ 学期外不再把每周重复的课搬过去（2027-03-01 周一 → 不上）",
      A._course_on_date({"date": "2026-09-07", "weeks": ""}, dt.date(2027, 3, 1)) is False)
check("★ 但明确录在学期外那一天的记录还算（活动 / 待办放进时间表）",
      A._course_on_date({"date": "2027-03-01", "weeks": ""}, dt.date(2027, 3, 1)) is True)


print("\n--- ⑧ ★ 点名日期：绝对 + 中文相对（2026-10-18）---")
_T = dt.date(2026, 10, 18)          # 周日
for _g, _want in [
    ("帮我安排 20-21 号这两天晚上 18-22 点学习", (dt.date(2026, 10, 20), 2)),
    ("10月20日-10月21日", (dt.date(2026, 10, 20), 2)),
    ("就 20 号", (dt.date(2026, 10, 20), 1)),
    # 相对日期：这句话里唯一的数字是**时间**（18-22点），一个日期数字都没有。
    #   就是这句，Agent 排成了 10-18（今天）+ 10-19。
    ("帮我安排下周晚上20-22点的空闲时间学习高等数学",
     (dt.date(2026, 10, 19), 7)),
    ("下周三", (dt.date(2026, 10, 21), 1)),
    ("周末", (dt.date(2026, 10, 24), 2)),
    ("明天", (dt.date(2026, 10, 19), 1)),
    # 绝对优先：同时写了「下周三」和「10月23日」，听用户写死的那个
    ("下周三 10月23日", (dt.date(2026, 10, 23), 1)),
]:
    check(f"「{_g[:16]}…」-> {_want}", A.parse_date_range(_g, _T) == _want,
          str(A.parse_date_range(_g, _T)))
check("没点名日期时返回 None（继续按「今天起 N 天」）",
      A.parse_date_range("这周想补一下高数", _T) is None
      or A.parse_date_range("帮我排个学习计划", _T) is None)
check("「18-22点」是时间不是日期（不能被当成 18 号到 22 号）",
      A.parse_date_range("晚上18-22点学高数", _T) is None,
      str(A.parse_date_range("晚上18-22点学高数", _T)))

_msg_s = A.build_user_message(_T, 2, "排 20-21 号", start=dt.date(2026, 10, 20))
check("★ 点名日期时，用户消息里必须明说「不要从今天开始排」",
      "只排 2026-10-20 到 2026-10-21" in _msg_s and "不要从今天" in _msg_s,
      _msg_s[:120])
check("「今天几号」仍说实话（锚点不能被起点顶掉）",
      "今天的日期是 2026-10-18" in _msg_s, _msg_s[:80])


print("\n--- ⑨ ★ 时间配方：算术由后端算，模型只抄（2026-10-18）---")
_RECIPE = ("帮我安排下周晚上18-22点学习，每次学习完中间休息10分钟，"
           "先学习大学英语60分钟，再学习高等数学30分钟，剩余时间练习WPS技能")
_rc = A.parse_time_recipe(_RECIPE)
check("能认出时间窗 18:00-22:00",
      _rc and _rc["start"] == "18:00" and _rc["end"] == "22:00",
      str(_rc and (_rc["start"], _rc["end"])))
check("★ 时刻表逐段算对（含「高数后那段休息」，WPS 从 19:50 起）",
      _rc and [(b["start"], b["end"]) for b in _rc["blocks"]]
      == [("18:00", "19:00"), ("19:00", "19:10"), ("19:10", "19:40"),
          ("19:40", "19:50"), ("19:50", "22:00")],
      str(_rc and [(b["start"], b["end"]) for b in _rc["blocks"]]))
check("★ 每一段首尾相接，中间不能有缝（19:00-19:10 那次消失就是原 bug）",
      _rc and all(_rc["blocks"][i]["end"] == _rc["blocks"][i + 1]["start"]
                  for i in range(len(_rc["blocks"]) - 1)))
check("★ 最后一段一直排到窗口结束（用户说到 22 点就不能停在 21:00）",
      _rc and _rc["blocks"][-1]["end"] == "22:00")
check("两块内容分别是「大学英语」「高等数学」",
      _rc and "大学英语" in _rc["blocks"][0]["what"]
      and "高等数学" in _rc["blocks"][2]["what"],
      str([b["what"] for b in _rc["blocks"]]))
check("剩余时间被标成「（剩余时间）」", _rc and "剩余时间" in _rc["blocks"][-1]["what"])

_rc2 = A.parse_time_recipe(
    "下周 19:00-22:00，先做数学45分钟，休息10分钟，再背单词30分钟，剩下时间看专业课")
# 注意 20:25-20:35 那段休息：输入里说的是「每次学完休息 10 分钟」，
#    所以「背单词」和「剩余时间」之间**也要休**（和主案例里 WPS 从 19:50 起同理）。
check("换一组配方也能算对（含背单词后的 10 分钟休息）",
      _rc2 and [(b["start"], b["end"]) for b in _rc2["blocks"]]
      == [("19:00", "19:45"), ("19:45", "19:55"), ("19:55", "20:25"),
          ("20:25", "20:35"), ("20:35", "22:00")],
      str(_rc2 and [(b["start"], b["end"]) for b in _rc2["blocks"]]))
check("没有时间窗的普通请求不触发配方（正常流程不受影响）",
      A.parse_time_recipe("帮我排下周的学习计划") is None)

_msg_r = A.build_user_message(_T, 7, _RECIPE, start=dt.date(2026, 10, 19))
check("★ 配方表进了用户消息，并明确要求「时间一个字都不要改」",
      "时间配方" in _msg_r and "19:50 - 22:00" in _msg_r
      and "一个字都不要改" in _msg_r, _msg_r[240:340])
check("★ 配方与 ④(拆成1~2小时) ⑥(留半天机动) 冲突时，明确说这两条不适用",
      "都不适用" in _msg_r or "不适用" in _msg_r)
check("系统提示词里有「不许写自由学习/机动/自行安排」的硬规则",
      "自由学习" in A.SYSTEM_PROMPT and "不许" in A.SYSTEM_PROMPT)


print("\n--- ⑩ 中文口语时段 / 多轮反馈 / 否定意愿 ---")

# 为什么要测这一节：一类判据管"要不要排"，另一类管"排得对不对"。
#   用户不会为了用这个功能改说阿拉伯数字 —— 说的是「八点到十点」「背半小时单词」。
#   这两样一个都识别不出时，配方整体失效，于是又回到"模型心算 → 七天七种时刻"。

# ---- 10.1 中文时段/时长归一化 ----
for _raw, _want in [
    ("晚上八点到十点学英语", "晚上8:00-10:00学英语"),
    ("七点半到九点半", "7:30-9:30"),
    ("先背半小时单词", "先背30分钟单词"),
    ("每天学一个半小时英语", "每天学90分钟英语"),
    ("听四十分钟真题", "听40分钟真题"),
    ("再快一点", "再快一点"),          # 单独一个"一点"不是钟点，不能被改写
]:
    check(f"「{_raw}」->「{_want}」", A._norm_cn_time(_raw) == _want,
          A._norm_cn_time(_raw))

# ---- 10.2 中文配方：窗口 + 分段 + 剩余时间 ----
_rc3 = A.parse_time_recipe("晚上八点到十点学英语，先背半小时单词再做题")
check("★ 中文窗口「晚上八点到十点」= 20:00-22:00（晚上要说数，不能排到早上）",
      _rc3 and (_rc3["start"], _rc3["end"]) == ("20:00", "22:00"),
      str(_rc3 and (_rc3["start"], _rc3["end"])))
check("★ 宾语在时长后面的「背半小时单词」也要认出任务名",
      _rc3 and _rc3["blocks"][0]["what"] == "学习单词",
      str(_rc3 and _rc3["blocks"][0]["what"]))
check("★ 「再做题」没给时长 → 当成剩余时间排到窗口末（不是空着 90 分钟）",
      _rc3 and _rc3["filler"] == "做题" and _rc3["blocks"][-1]["end"] == "22:00",
      str(_rc3 and (_rc3["filler"], _rc3["blocks"][-1]["end"])))

_rc4 = A.parse_time_recipe(
    "晚上七点半到九点半，先做四十分钟数学，再练半小时听力，中间休息十分钟")
check("★ 「再练半小时听力」不能被丢掉（原来会在句首切开 → 只剩数学一段）",
      _rc4 and len(_rc4["blocks"]) == 3,
      str(_rc4 and [(b["start"], b["end"], b["what"]) for b in _rc4["blocks"]]))
check("★ 任务名不能被剥成残字（「练听力」不能变「力」）",
      _rc4 and _rc4["blocks"][-1]["what"] == "学习听力",
      str(_rc4 and _rc4["blocks"][-1]["what"]))
check("★ 休息十分钟也认（中文数字）", _rc4 and _rc4["rest"] == 10)
check("★ 每段首尾相接，窗口内不留缝",
      _rc4 and all(_rc4["blocks"][i]["end"] == _rc4["blocks"][i + 1]["start"]
                   for i in range(len(_rc4["blocks"]) - 1)))

_rc5 = A.parse_time_recipe("中午十二点半到一点半看专业课，做三十分钟笔记，剩下时间背单词")
check("★ 「十二点半到一点半」跨中午 = 12:30-13:30（按字面算区间不成立，原来整条丢）",
      _rc5 and (_rc5["start"], _rc5["end"]) == ("12:30", "13:30"),
      str(_rc5 and (_rc5["start"], _rc5["end"])))

_rc6 = A.parse_time_recipe("下午一点到三点练听力，先听四十分钟真题，再背二十分钟单词")
check("★ 「下午一点到三点」= 13:00-15:00（下午语境 +12）",
      _rc6 and (_rc6["start"], _rc6["end"]) == ("13:00", "15:00"),
      str(_rc6 and (_rc6["start"], _rc6["end"])))
check("两段任务都认出（40 + 20 分钟）",
      _rc6 and len([b for b in _rc6["blocks"] if b["kind"] == "study"]) == 2,
      str(_rc6 and [b["what"] for b in _rc6["blocks"]]))

_rc7 = A.parse_time_recipe("早上八点到十点，先学英语60分钟，再学数学30分钟")
check("★ 没有「晚上/下午」就不加 12 小时（早上八点仍是 08:00）",
      _rc7 and _rc7["start"] == "08:00", str(_rc7 and _rc7["start"]))
_rc8 = A.parse_time_recipe(
    "晚上18-22点，先学英语60分钟，再学数学30分钟，剩余时间练WPS")
check("★ 已经是 18 点的不能再 +12（晚上 30 点这种错不能出现）",
      _rc8 and _rc8["start"] == "18:00", str(_rc8 and _rc8["start"]))
check("★ 任务名不许出现「学习学英语」这种叠字",
      _rc8 and not any("学习学" in b["what"] for b in _rc8["blocks"]),
      str(_rc8 and [b["what"] for b in _rc8["blocks"]]))

# ---- 10.3 日期：后晚 / 这周先这样下周再排 ----
for _g, _want in [("后晚七点到九点练听力", (dt.date(2026, 10, 20), 1)),
                  ("大后晚七点到九点练听力", (dt.date(2026, 10, 21), 1)),
                  ("明晚八点到十点刷高数题", (dt.date(2026, 10, 19), 1))]:
    check(f"「{_g[:8]}…」-> {_want}", A.parse_date_range(_g, _T) == _want,
          str(A.parse_date_range(_g, _T)))
check("★ 「这周先这样吧，下周再排」要排**下周**（整周 7 天），不是今天这 1 天",
      A.parse_date_range("这周先这样吧，下周再排", _T) == (dt.date(2026, 10, 19), 7),
      str(A.parse_date_range("这周先这样吧，下周再排", _T)))

# ---- 10.4 多轮反馈 / 收尾 / 否定意愿 ----
for _g in ("太满了", "有点多", "这个太紧了", "能不能松一点", "能不能少一点"):
    check(f"★ 有上下文时「{_g}」= 要重排（不能只回一句「你想怎么调」）",
          A.intent_of(_g, has_history=True) == "plan",
          A.intent_of(_g, has_history=True))
for _g in ("够了", "可以，就这样", "算了不学了"):
    check(f"有上下文时「{_g}」= 收尾，不再排一版",
          A.intent_of(_g, has_history=True) == "ask",
          A.intent_of(_g, has_history=True))
for _g in ("下周呢", "那周五呢"):
    check(f"★ 有上下文时「{_g}」= 换窗口重排（一个动词都没有）",
          A.intent_of(_g, has_history=True) == "plan",
          A.intent_of(_g, has_history=True))
for _g in ("这个计划太满了", "有点多"):
    check(f"没有上下文时「{_g}」先问一句（没有上一版可改）",
          A.intent_of(_g, has_history=False) == "ask",
          A.intent_of(_g, has_history=False))
for _g in ("我今天不想学英语", "不想复习高数了", "懒得背单词"):
    check(f"★ 「{_g}」= 否定意愿，不是要排（旧实现按「对象+动作」判成 plan）",
          A.intent_of(_g, has_history=False) == "ask",
          A.intent_of(_g, has_history=False))
check("★ 但「不想复习高数了，帮我排个英语的」仍要排（局部否定 ≠ 放弃）",
      A.intent_of("不想复习高数了，帮我排个英语的") == "plan",
      A.intent_of("不想复习高数了，帮我排个英语的"))
for _g, _want in [("周末不要给我安排", "plan"),      # 约束，不是叫停
                  ("上午有课，别排上午", "plan"),    # 约束
                  ("别再给我排计划了", "ask"),      # 叫停
                  ("高数考试难吗", "ask"),
                  ("明天要带伞吗", "ask")]:
    check(f"回归：「{_g}」-> {_want}", A.intent_of(_g) == _want, A.intent_of(_g))

# ---- 10.5 反馈方向 + 用户消息里的减量尺子 ----
for _g, _h, _want in [("太满了", True, "less"),
                      ("能不能松一点", True, "less"),
                      ("太少了吧", True, "more"),
                      ("有点少，加点", True, "more"),
                      ("太满了", False, ""),
                      ("够了", True, "")]:
    check(f"feedback_kind({_g!r}, hist={_h}) -> {_want!r}",
          A.feedback_kind(_g, _h) == _want, A.feedback_kind(_g, _h))

_msg_less = A.build_user_message(_T, 7, "太满了", has_history=True)
check("★ 「太满」时给出**可直接照抄的数字**（正好 2 段 / 每段 40 分钟 / 留 1 小时空档）",
      "正好 2 段" in _msg_less and "每段 40 分钟" in _msg_less
      and "1 小时完全不排" in _msg_less, _msg_less[120:300])
check("★ 并且明确「不要只剩 1 段」（实测它会砍到只剩一件事）",
      "不要只剩 1 段" in _msg_less)
check("没有上下文时不该出现减量指令（否则第一版就被平白压小）",
      "正好 2 段" not in A.build_user_message(_T, 7, "太满了", has_history=False))

# 「够了」是收尾，不是又一个问题。不点明时模型会回一屏「10-18 全天空闲 840 分钟」。
_msg_close = A.build_user_message(_T, 7, "够了", has_history=True, want_plan=False)
check("★ 「够了」时明确要求「不要再查空档、不要再给新安排」",
      "不要再查空档" in _msg_close and "一句话" in _msg_close, _msg_close[-260:])
check("没有上下文时「够了」不触发收尾指引（可能只是随口一句）",
      "不要再查空档" not in A.build_user_message(_T, 7, "够了", has_history=False,
                                                  want_plan=False))

# 「太满」要减多少，得先知道上一版有多满 —— 否则只会 120 分钟变 110 分钟。
_PREV_PLAN = """【下周计划】
2026-10-19（周一）：
- 20:00-21:30 学习英语
- 21:40-22:00 学习数学
2026-10-20（周二）：
- 20:00-21:00 学习英语"""
check("plan_daily_max 取出单日最长时长（90+20=110 分钟，不是两天相加）",
      A.plan_daily_max(_PREV_PLAN) == 110, str(A.plan_daily_max(_PREV_PLAN)))
check("「休息」不计入学习时长",
      A.plan_daily_max("2026-10-19（周一）：\n- 20:00-21:00 学习英语\n- 21:00-21:10 休息") == 60,
      str(A.plan_daily_max("2026-10-19（周一）：\n- 20:00-21:00 学习英语\n- 21:00-21:10 休息")))
check("算不出来时返回 0（不能返回一个假的基准）",
      A.plan_daily_max("随便一段没有日期和时段的文字") == 0)
check("★ 压到「上一版的 7 成」时真的变短（110 -> 90 分钟内）",
      A.plan_daily_max(A.enforce_daily_cap(_PREV_PLAN, 1.5)) <= 90,
      str(A.plan_daily_max(A.enforce_daily_cap(_PREV_PLAN, 1.5))))

# 「太满了」本身不带日期，但改的是上一版那份 —— 不沿用原窗口的话，
#   上一版排"下周"、这一版会悄悄变回"今天起 7 天"。
_src_run = inspect.getsource(A.run_study_agent)
check("★ 反馈句要沿用上一版窗口（prev_goal 分支不能被删）",
      "prev_goal" in _src_run and "feedback_kind(goal, bool(context))" in _src_run)
# 计划接口拆成「同步 / 流式」两条路由 + 一份 `_plan_impl`：
#   传 prev_goal 的那段在实现里，不在薄壳里了。这里同时钉住两件事：
#     ① 两条路由共用同一份实现（否则流式版会慢慢和同步版行为不一致）；
#     ② 实现里确实把上一条 user 原文传下去了（形参 + 取最后一条两个要素）。
_pl = __import__("routers.planner", fromlist=["x"])
_src_impl = inspect.getsource(_pl._plan_impl)
check("★ 同步/流式两条路由共用同一份实现（不许各写一遍）",
      "_plan_impl(" in inspect.getsource(_pl.generate_plan)
      and "_plan_impl(" in inspect.getsource(_pl.generate_plan_stream))
check("routers 把上一条 user 文本传下去了（prev_goal=…）",
      "prev_goal=" in _src_impl and "prev[-1]" in _src_impl)

# 模型常把日期写成「**周一：**」（省略年月日）。这种行一个日期都匹配不到时
#    于是"每日上限压不住 / 周末删不掉 / 太满了算不出基准"三件事同时失效，还看不出来。
_PLAN_WD = """下周安排
**周一：**
- 20:00-21:00 学习英语
- 21:10-22:00 学习数学
**周二：**
- 20:00-21:30 学习英语"""
check("★ 「周一：」这种省略写法也认作日期行", bool(A._PLAN_DAY.search("**周一：**")))
check("★ 但正文里的「周一至周五」不算日期行（否则当天预算被重置，反而压不住）",
      not A._PLAN_DAY.search("周一至周五 08:00-18:00 上课"),
      str(A._PLAN_DAY.search("周一至周五 08:00-18:00 上课")))
check("plan_daily_max 能算「周一：」写法的单日时长（60+50=110）",
      A.plan_daily_max(_PLAN_WD) == 110, str(A.plan_daily_max(_PLAN_WD)))
check("★ 「周一：」写法下每日上限也压得住（110 -> 60 分钟）",
      A.plan_daily_max(A.enforce_daily_cap(_PLAN_WD, 1.0)) == 60,
      str(A.plan_daily_max(A.enforce_daily_cap(_PLAN_WD, 1.0))))
_stripped = A.strip_avoided_days(_PLAN_WD, ["周一"])
check("★ 「周一：」写法下「别排周一」也删得掉（原来照样排）",
      "周一" not in _stripped and "周二" in _stripped, _stripped[:80])

# 压量删段之后会剩一条孤零零的「21:40-21:50 休息」（前面没内容可休息）
#    用户会以为漏排了。真模型输出里就出现过这种行。
_PLAN_REST = """2026-10-19（周一）：
- 20:00-21:00 学习英语
- 21:00-21:10 休息
- 21:10-21:50 学习数学
- 21:50-22:00 休息"""
_capped = A.enforce_daily_cap(_PLAN_REST, 1.5)
check("★ 压量后不留下孤零零的「休息」（数学删了，两条休息也一起清掉）",
      "21:50" not in _capped and "21:00-21:10" not in _capped,
      _capped.replace("\n", " | "))
check("但「学习段后面还有内容」时的休息要保留（21:00-21:10 前面有英语）",
      A._drop_tail_rest("- 20:00-21:00 学习英语，21:00-21:10 休息，21:10-21:40 学习数学")
      == "- 20:00-21:00 学习英语，21:00-21:10 休息，21:10-21:40 学习数学")
check("整行只有休息时不动（「12:00-13:00 午休」是用户自己的安排）",
      A._drop_tail_rest("- 12:00-13:00 午休") == "- 12:00-13:00 午休")
check("★ 午休不能被当成课间休息删掉（它在最后一个学习段之后也一样）",
      "午休" in A._drop_tail_rest_blocks(
          "2026-10-19（周一）：\n- 20:00-21:00 学习英语\n- 12:00-14:00 午休"))

print("\n--- ⑪ ★★ 单点时段：「今晚八点能干什么」不是一份七天计划 ---")
# 真跑会遇到的：问「我今晚八点能干什么」，后端没认这个时间窗，find_free_slots
# 照旧从 08:00 报空档，模型交回一份「08:00-10:05 限时自测数学、10:50-13:50
# 限时自测英语」的全天计划 —— 问的是晚上八点，答的是早上八点。

_short = A._split_long_slot({"start": "11:00", "end": "22:00", "minutes": 660})
check("★ 长空档被切成多段（每段 ≤ SLOT_MAX_MIN）",
      len(_short) == 6 and all(s["minutes"] <= A.SLOT_MAX_MIN for s in _short),
      str([s["minutes"] for s in _short]))
check("★ 切完总时长不变（不是把时间弄丢）",
      sum(s["minutes"] for s in _short) == 660, str(sum(s["minutes"] for s in _short)))
_tail = A._split_long_slot({"start": "20:00", "end": "22:10", "minutes": 130})
check("★ 末段不足 25 分钟时并进前一段（不产生 20 分钟的碎段）",
      len(_tail) == 1 and _tail[0]["minutes"] == 130, str(_tail))

_allsix = [{"start": h, "minutes": 60} for h in
           ("09:00", "11:00", "13:00", "15:00", "19:00", "21:00")]
_picked = A._pick_day_slots(_allsix)
check("★ 一天最多 4 段，且上午/下午/晚上都有（不是连着挑最长的那几段）",
      len(_picked) == 4
      and any(p["start"] < "12:00" for p in _picked)
      and any("12:00" <= p["start"] < "18:00" for p in _picked)
      and any(p["start"] >= "18:00" for p in _picked),
      str([p["start"] for p in _picked]))

_NOW = dt.datetime(2026, 11, 16, 20, 15)
_f = A.parse_focus_window("我今晚八点能干什么", _NOW)
check("★ 认出「今晚八点」：今天 20:00 之后，不是从早上八点",
      _f and _f["date"] == "2026-11-16" and _f["from"] == "20:25" and _f["to"] == "22:00",
      str(_f))
check("★ 「现在能干什么」从此刻起算", (A.parse_focus_window("现在能干什么", _NOW) or {})
      .get("from") == "20:25", str(A.parse_focus_window("现在能干什么", _NOW)))
check("★ 「明天下午」落到明天、下午的区间",
      (A.parse_focus_window("明天下午有时间吗", _NOW) or {}).get("date") == "2026-11-17"
      and (A.parse_focus_window("明天下午有时间吗", _NOW) or {}).get("from") == "13:00",
      str(A.parse_focus_window("明天下午有时间吗", _NOW)))
check("★ 已经过去的时段（上午八点 / 下午三点）判成 expired，不再硬排",
      A.parse_focus_window("上午八点能干什么", _NOW)["expired"] is True
      and A.parse_focus_window("下午三点有空吗", _NOW)["expired"] is True)

# 实测（21:54）：「今晚还能学点什么」——
#   整段还没过去，但只剩 6 分钟。返回 21:54-22:00 的窗口时
#   排出来是"6 分钟复习一章"；更糟的是路由判成「没看懂」。
_NOW_LATE = dt.datetime(2026, 11, 16, 21, 54)
_f_late = A.parse_focus_window("今晚还能学点什么", _NOW_LATE)
check("★★ 只剩几分钟时判 late（不是「能排一段」，也不会排出 6 分钟的段）",
      _f_late and _f_late["expired"] is True and _f_late.get("late") is True,
      str(_f_late))
check("★ 点名了时段就不算「没看懂」（要回时段的实话，不是 UNRECOGNIZED）",
      A.is_unclear("今晚还能学点什么") is False)
check("  白天问「今晚」不算太晚",
      (A.parse_focus_window("今晚还能学点什么",
                            dt.datetime(2026, 11, 16, 19, 0)) or {}).get("expired") is False)
from services import refusals as _R                                # noqa: E402
_late_txt = _R.focus_expired("21:54", "今晚 18:00-22:00", late=True)
check("★ late 的文案说「不够再开一段」，不说「已经过去了」（22:00 还没到）",
      "不够再开一段" in _late_txt and "已经过去" not in _late_txt, _late_txt[:60])
check("★ 「每天晚上学两小时英语」是排计划，不能被当成单点时段抢走",
      A.parse_focus_window("每天晚上学两小时英语", _NOW) is None)
check("★ 「帮我排个这周的学习计划」也不抢",
      A.parse_focus_window("帮我排个这周的学习计划", _NOW) is None)
check("★ 「九点以后」在晚上八点问，指的是 21:00（不是早上九点）",
      (A.parse_focus_window("九点以后能干什么", _NOW) or {}).get("from") == "21:00",
      str(A.parse_focus_window("九点以后能干什么", _NOW)))
# 星期几（实测：「周三下午有空，帮我安排点学习」答成了
#   「今天下午 13:00-18:00」—— 只认今天/明天/后天时，星期几整个没解析）。
#   _NOW 是周一 11-16，所以「周三」= 11-18，「下周三」= 11-25。
_f_wd = A.parse_focus_window("周三下午有空，帮我安排点学习", _NOW)
check("★ 「周三下午」落到最近的那个周三，不是今天",
      _f_wd and _f_wd["date"] == "2026-11-18" and "周三" in _f_wd["label"],
      str(_f_wd))
check("★ 「下周三下午」是下周那个（11-25）",
      (A.parse_focus_window("下周三下午有空吗", _NOW) or {}).get("date") == "2026-11-25",
      str(A.parse_focus_window("下周三下午有空吗", _NOW)))
# 点名时段 + 安排：「帮我安排一下今天下午」落到普通排计划时
#   20:15 问，模型交回「下午的学习计划：19:32-21:32」——时段早过了，还排到晚上。
_f_arg = A.parse_focus_window("帮我安排一下今天下午", _NOW)
check("★ 「安排一下今天下午」按单点时段走，且认出已经过去",
      _f_arg and _f_arg["date"] == "2026-11-16" and _f_arg["from"] == "13:00"
      and _f_arg["expired"] is True, str(_f_arg))

# 「每天 + 时段」= 每天固定那一段（实测：「每天晚上复习两小时英语」
#   七天里三天排到 08:00-10:00 / 10:50-12:50 —— 时长照做了，时段没照做）。
_dw_eve = A.parse_daily_window("每天晚上复习两小时英语", _NOW)
check("★ 「每天晚上两小时」认成每天 18:00-22:00 的窗",
      _dw_eve and _dw_eve["from"] == "18:00" and _dw_eve["to"] == "22:00", str(_dw_eve))
check("★ 「每天下午排一下」是下午的窗（13:00-18:00）",
      (A.parse_daily_window("每天下午帮我排一下", _NOW) or {}).get("from") == "13:00",
      str(A.parse_daily_window("每天下午帮我排一下", _NOW)))
check("★ 没写「每天」的不算每天窗（只排今天下午）",
      A.parse_daily_window("今天下午有空吗", _NOW) is None)
check("★ 「这周末想把卷子做完」既不是单点、也不是每天窗",
      A.parse_focus_window("这周末想把卷子做完", _NOW) is None
      and A.parse_daily_window("这周末想把卷子做完", _NOW) is None)
check("★ 单点时段不会被当成每天窗（「今晚八点能干什么」）",
      A.parse_daily_window("今晚八点能干什么", _NOW) is None)

_plan_day = ("2026-11-16（周一）：\n- 08:00-10:05 复习高数\n- 20:30-21:30 背单词\n"
             "2026-11-17（周二）：\n- 20:00-21:00 做题")
_clamped = A.clamp_to_focus(_plan_day, {"date": "2026-11-16", "from": "20:25",
                                        "to": "22:00"})
check("★ 裁剪只留这一天、这一段（上午那条和第二天整段都删掉）",
      "背单词" in _clamped and "复习高数" not in _clamped and "周二" not in _clamped,
      _clamped.replace("\n", " | "))

# 模型时不时写全角：「14：45－16：08」。正则只认半角，匹配不到的行会被当成
#   "这一行没有时段" 而原样留下 —— 单点时段就白夹了。
_plan_fw = "2026-11-16（周一）：\n- 14：45－16：08：复习高数\n- 20:30-21:30 背单词"
_fw = A.clamp_to_focus(_plan_fw, {"date": "2026-11-16", "from": "20:25", "to": "22:00"})
check("★ 全角冒号/破折号也认得出来（不认就等于没夹）",
      "背单词" in _fw and "复习高数" not in _fw, _fw.replace("\n", " | "))
# 结束早于开始：模型写错过「22:10-22:00」—— 这种行留着只会让人困惑。
_plan_rev = "- 20:30-21:30 背单词\n- 22:10-22:00 列出不会的题目"
_rev = A.clamp_to_focus(_plan_rev, {"date": "2026-11-16", "from": "20:25", "to": "22:00"})
check("★ 结束早于开始的整行删掉", "22:10" not in _rev and "背单词" in _rev, _rev)

_fb = A.focus_fallback({"label": "今晚 20:25-22:30", "from": "20:25", "to": "22:00"})
check("★ 兜底只说这一小段，不再冒出一份七天计划",
      "20:25" in _fb and "周二" not in _fb and _fb.count("- ") == 2, _fb[:80])
# 「周三下午想复习高数」：兜底若写「把课上讲的内容过一遍」，一个「高数」都没有。
_fb_subj = A.focus_fallback(
    {"label": "周三下午 13:00-18:00", "from": "13:00", "to": "18:00"}, "高数")
check("★ 兜底带上目标里点名的科目（不再是一句通用话）",
      "高数" in _fb_subj and _fb_subj.count("- ") == 2, _fb_subj[:90])

_fmsg = A.build_user_message(dt.date(2026, 11, 16), 1, "我今晚八点能干什么",
                             focus={"date": "2026-11-16", "from": "20:25",
                                    "to": "22:00", "label": "今晚 20:25-22:30"})
check("★ 用户消息里写死这一段的起止时刻（模型照抄，不用自己算）",
      "20:25 到 22:00" in _fmsg, _fmsg[-200:].replace("\n", " | "))
check("★ 并且明说「上午、中午、第二天一个字都不要写」", "一个字都不要写" in _fmsg)

print("\n--- ⑪.5 ★★ 没看懂：认不出来就说认不出来，不许掉进排计划 ---")
# route_of 兜底若是 `return "plan"`，乱码也会被排成一周作息表。
check("★ 乱码判「没看懂」", A.is_unclear("阿巴阿巴") and A.is_unclear("asdfghjkl"))
check("★ 半句话（有「帮我」没对象）也判「没看懂」", A.is_unclear("帮我把这个东西弄一下"))
check("★ 记待办不算没看懂（「帮我记一下」不该被拒）",
      not A.is_unclear("帮我记一下：周四要交作业"))
check("★ 问事实不算没看懂", not A.is_unclear("明天有课吗"))
check("★ 「帮我排个计划」不是没看懂（要给反问，不是拒答）",
      not A.is_unclear("帮我排个计划"))
check("★ 叫停不算没看懂（「别排了」收到「我没看懂」最糟）",
      not A.is_unclear("别再给我排计划了"))
check("★ 多轮里的短应答不算没看懂（「随便」接的是上一句反问）",
      not A.is_unclear("随便", True) and A.is_unclear("随便", False))

print("\n--- ⑫ ★★ 今天已经过去的时间不进入空档 ---")
# 晚上 20:15 问「帮我排这周计划」，第一行若是 08:00-10:05 —— 那段时间早过去了。
_ctx_now = {"db": db, "user": None, "courses": [], "window": ("", ""),
            "now_min": 20 * 60}
_today_free, _ = asyncio.run(A._run_tool(
    "find_free_slots", {"date": dt.date.today().isoformat(), "days": 1}, _ctx_now))
_f0 = (_today_free["days"][0]["free"] or [{}])[0]
check("★ 今天的空档从「现在 + 10 分钟」起算，不从 08:00 起",
      _f0.get("start", "") >= "20:00", str(_f0))
_ctx_focus = dict(_ctx_now, focus={"date": dt.date.today().isoformat(),
                                   "from": "20:00", "to": "22:00"})
_ffree, _fsum = asyncio.run(A._run_tool(
    "find_free_slots", {"date": dt.date.today().isoformat(), "days": 7}, _ctx_focus))
check("★ 单点时段下只报那一天（其余 6 天不报）",
      len(_ffree["days"]) == 1, str([d["date"] for d in _ffree["days"]]))
check("★ 起始不早于用户说的 20:00，终点不晚于 22:30",
      _ffree["days"][0]["free"][0]["start"] >= "20:00"
      and _ffree["days"][0]["free"][-1]["end"] <= "22:00",
      str(_ffree["days"][0]["free"]))
check("★ 摘要里说明了只算这一段", "只算" in _fsum, _fsum)

db.close()

print("\n" + "=" * 60)
print(f"  结论: {_passed} 通过 / {_failed} 失败")
print("=" * 60 + "\n")
sys.exit(1 if _failed else 0)
