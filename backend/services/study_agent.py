"""学业规划 **AI Agent**（function calling / 工具调用）。

## 这个模块解决什么问题

一次性提问的做法是：把课表和目标拼成一段提示词交给大模型，拿到一段文字即结束。
它有两个绕不开的毛病：

  1. **模型看不到它需要的事实。** 「你周三下午几点没课？」「这周还有几天？」
     这类问题要靠提示词里塞的那点上下文硬猜，课表稍微复杂一点就开始编。
  2. **算不准。** 「未来 7 天」到底是哪 7 天、第几周、每天空档多长，
     让语言模型自己对日期做算术，出错是常态。

本模块的做法是**给模型工具，让它自己去查**（Agent 与「一次问答」的区别）：

    模型先想「我需要什么」→ 回一个 `tool_calls` 请求 → 真的去数据库/接口取
    → 把结果喂回去 → 模型再决定是继续查还是给答案。

因此「7 天的空档」是**算出来的**（`find_free_slots` 走的是和课表页同一套节次数据），
不是模型凭先验写出来的。

## 工具都是真的，不是摆设

八个工具全部接在项目已有的真实数据/服务上，没有为"看起来像 Agent"而设置的占位实现：

  | 工具                 | 数据来源                                   |
  |----------------------|--------------------------------------------|
  | `get_timetable`      | 用户课表（与课表页所见即所得的那一份）      |
  | `get_class_schedule` | `time_slots` 表（阳光学院真实节次 + 南北区作息）|
  | `find_free_slots`    | 上面两者相减，算出某天的空闲时段            |
  | `get_building_info`  | `routers/planner.py` 的楼名表（判断南区/北区）|
  | `get_weather`        | 高德天气接口（`services/amap.py`）          |
  | `search_campus_docs` | 校内文档语料检索（`services/rag_docs.py`）  |
  | `create_todo`        | 待办表（唯一写入型工具，仅限用户明确要求时）|
  | `list_todos`         | 待办表（读取未完成事项）                    |

## 为什么循环必须有上限

模型可能**反复请求同一个工具**（尤其是工具返回空结果时）。没有上限即会
无限循环并持续消耗额度。所以 `MAX_ROUNDS` 之后强制用 `tool_choice="none"`
要一次不带工具的最终答复 —— 宁可给一份基于已有信息的计划，也不能无限转下去。

## 降级

未配置 GLM Key、网络不通、模型返回异常 —— 一律返回 **("", [])**，
由调用方（`routers/planner.py`）落到本地规则计划。**页面不能因为 AI 不可用而空白。**
"""
import json
import logging
import re
import time
from datetime import date as _date, datetime, timedelta

from config import settings
from services.glm import glm_chat, glm_chat_tools
# 所有「不知道」的话都从这里取，不要在各分支里另写一套（见 services/refusals.py）
from . import refusals as R

logger = logging.getLogger(__name__)

# 校本部所在城市 adcode（福州）—— 与 routers/map_weather.py 的默认值保持一致
CITY_ADCODE = "350100"

# 工具调用最多几轮（含最后一次强制作答前）
MAX_ROUNDS = 4
# 单轮工具调用的读取超时：工具轮不需要长文输出，给 60 秒足够
TOOL_TIMEOUT = 60.0
# 一次回答的字数上限（tokens）。免费档的模型是**按输出长度**慢下来的：
#   1600 字的七天计划要 40 秒，会撞上总预算而降级成本地模板。
#   压到 1500 tokens（约 1100 字，够 7 天每天 3~4 段）能在 25 秒内回来。
#   工具轮也带这个上限，不影响 —— 工具调用本身就是几个字段的 JSON。
PLAN_MAX_TOKENS = 1500
# 最终作答的读取超时（与 glm_chat 的默认口径一致，长计划要等得起）
FINAL_TIMEOUT = 180.0

# 整轮 Agent 的**总时间预算**（秒）。
#
# 为什么必须有这个数：线上的页面走的是平台网关，**请求超过约 60 秒会被网关
# 直接掐断，返回 504**（本机一条「排 7 天」的请求要 63 秒，而线上同一个
# 请求直接 504 Gateway Time-out，前端只能显示「操作失败」）。
# 也就是说：只要一次规划跑过 60 秒，用户拿到的就不是计划，而是一个错误 ——
# 而且**完全看不出是"太慢"**，只看到"生成失败"。
#
# 所以这里主动封顶：预算之内尽量用工具把事实查准，一旦超时就**立刻降级**成
# 本地规则计划（`routers/planner.py::_local_plan`，毫秒级、不联网），
# 优先给出朴素但可用的计划，也不让用户等到网关把用户掐断。
# 留 20 秒余量给网关回包、写库和慢网络。
BUDGET_S = 50.0

# 一个空档至少多长才值得排进计划（分钟）。
# 课间只有 5 分钟，把它当"空闲"返回，模型就会往缝里塞「预习」「自由学习」。
MIN_USABLE_MIN = 25

# 单个空档最多给模型多长的段（分钟）。
# 超过就切开（`_split_long_slot`）。只在提示词里写"每段 1~2 小时"没用：
#   同一句提示词下，模型既会写「10:50-22:00 自由学习」，也会写
#   「08:00-10:05 复习高等数学」—— 段长必须变成数据本身的形状。
SLOT_MAX_MIN = 120

# 一天最多给模型几段可排的空档。
# 只在字段上标 `optional` 无效：给它 7 段它就排 7 段，能从 08:00 排到 22:00。
#   有效做法是**限制传入的段数**（上午/下午/晚上各一段，再多补一段）。
MAX_DAY_SLOTS = 4

# 模型把「工具名 + 参数 JSON」当成回答吐出来时的识别规则。
# 轮次被逐天查询耗光、最后一轮强制 tool_choice="none" 时，
# 它就给出一行 `find_free_slots\n{"date": ""}` —— 对用户毫无意义。
# 这种内容优先当成"没答上来"（调用方会降级成本地计划），也不能贴到界面上。
_TOOL_DUMP_RE = re.compile(r"^(get_|find_|create_|list_)\w+\s*(\{|\n|$)")


def looks_like_tool_dump(text: str) -> bool:
    """这段文字是不是模型把工具调用当答案吐出来了。

    只在**短文本**上判定（< 400 字）：正式计划不可能这么短，
    也不会以工具名开头。判宽了会误伤正常回答，判窄了拦不住这种垃圾。
    """
    s = (text or "").strip()
    return bool(s) and len(s) < 400 and bool(_TOOL_DUMP_RE.match(s))


# ===========================================================================
#  工具定义（OpenAI 兼容的 function calling schema）
# ===========================================================================

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_timetable",
            "description": (
                "查询这名学生的时间表（含课程与活动）。"
                "返回每条安排的日期、起止时间、课程名、教师、地点。"
                "时间表为空时会返回空列表 —— 这是正常情况（还没导入时间表），"
                "不要因为空列表就拒绝生成计划。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "date_from": {"type": "string",
                                  "description": "起始日期 YYYY-MM-DD（含）。不传表示不限。"},
                    "date_to": {"type": "string",
                                "description": "结束日期 YYYY-MM-DD（含）。不传表示不限。"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_class_schedule",
            "description": (
                "查询学校的节次作息表（第几节几点到几点），含南北区差异。"
                "当你要把计划写成「第一节/第三节」这种表述，或者需要把节次换算成"
                "具体时间点时，先调这个，不要凭印象写时间。"
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_free_slots",
            "description": (
                "算出某一天（或多天）的**建议学习时段**：把当天的时间表占用从 08:00-22:00 "
                "里扣掉，再按时段分散挑出最多 %d 段（上午/下午/晚上各一段，其余按时长补足）。"
                "每段最长 %d 分钟，更长的空档已经替你切开 —— 照抄这些段，不要自己合并。"
                "排学习计划前**务必**先调这个，这样「几点到几点学什么」才是真的可行，"
                "而不是排在上课时间里。\n"
                "返回的每段带 `seq` / `of`（今天第几段、共几段）、`minutes` 与 `meal`；"
                "`free_total_minutes` 是**全部**空档时长（比给出的几段多，剩下的是留给休息的）。"
                "同一天的几段要安排**不同**的事（读书→做题→整理→复盘这样轮），"
                "不要把同一门课从头写到尾 —— 几段都写「复习操作系统」等于只写了一句。"
                "带 `meal: true` 的段跨饭点，只排半段或者留出来吃饭。"
                % (MAX_DAY_SLOTS, SLOT_MAX_MIN)
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string",
                             "description": "要查的日期 YYYY-MM-DD。不传表示从今天开始。"},
                    "days": {"type": "integer",
                             "description": "要连续查几天，默认 1，最多 30。注意：最终计划一次最多排 7 天。"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_building_info",
            "description": (
                "把时间表里的地点文字规范化成正式教学楼名，并告诉你是**南区还是北区**"
                "（两区作息相差最多 10 分钟）。"
                "例：输入「知行楼A203」返回「知行楼 / 北区」；"
                "输入「线上」返回「非实体地点，不能导航」。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string",
                             "description": "时间表里的地点原文，如「博文楼-301」「知行楼B栋」。"},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "查询学校所在地（福州马尾）的当前天气：天气现象、气温、风向风力、湿度。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_campus_docs",
            "description": (
                "检索**学校公开文档**（教务处 22 篇：13 项办事指南 + 新教务系统 8 篇 + 四六级；"
                "图书馆 11 篇；后勤/信息化 5 篇；学生工作处 7 篇；"
                "校历、作息、食堂各 1 篇，共 48 篇）。"
                "凡是问到「学校怎么规定 / 要走什么流程 / 去哪办 / 要带什么材料 / "
                "学期什么时候开始、什么时候放假、第几周是几号」，都**必须先查这里**，"
                "不要凭印象回答——你对这所学校的具体规定一无所知。\n"
                "覆盖范围：休学、复学、退学、转专业、辅修、旁听与免听、重修、缓考、查卷、"
                "学分认定与置换、毕业与学位证明、出国在读证明、多媒体教室借用、"
                "新教务系统（登录与账号、课表查看、旁听免听申请、辅修报名、重修报名、"
                "教室借用、学籍异动、微专业报名）、学生证补办、奖助学金与困难认定、"
                "学生素质测评（综测：德育 / 智育 / 体育美育劳育三张评分表的加分项、"
                "扣分项与分值上限）、"
                "勤工助学与临时困难补助、大学生医保、心理咨询预约、快递收寄、"
                "校医院与各部门电话（含 24 小时值班）、四六级考试的报名与考场要求、"
                "图书馆（开放时间/借阅/专座/场地/数字资源）、"
                "宿舍报修、校园卡充值、校园网密码找回，以及校历"
                "（学期起止、注册与上课日、节假日、20 周周次对照）和上课作息时间"
                "（第几节几点上、课间多长、南北区差异）。\n"
                "**查不到就如实说「学校手册里没写」并建议问对口的部门"
                "（学籍成绩→教务处 0591-83969194，宿舍水电→后勤 0591-83969174，"
                "请假资助→学生工作处 0591-83969124），"
                "绝对不要编流程、编日期、编材料清单。**"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string",
                              "description": "检索词，用学生原话即可，如「休学需要什么材料」「什么时候放寒假」。"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_todo",
            "description": (
                "帮学生**新建待办** —— 没有具体时间点的一件事，比如「交形策论文」。"
                "用户说「记一下」「帮我记着」「提醒我」时用它。"
                "一次说好几件事时（「记一下：周三交论文、周五交报告」），"
                "用 `items` 一次传多条（最多 5 条），**不要**只记第一条。"
                "⚠️ 默认只记**用户自己说出口**的事，不要自作主张把你排的计划拆成待办塞进去"
                "（那是计划，不是他的待办）。"
                "**例外**：用户明确要求「把刚才那份计划记成待办」时，就按你上一轮回答里的"
                "任务逐条建，**一次最多 5 条**（挑最近、最具体的），并在回答里说清记了哪几条。"
                "⚠️ due_date 写这件事**属于哪一天**：用户说「下周三之前」就填下周三的日期，"
                "说「今晚」就填今天。他完全没提时间时**不要传** due_date，"
                "不要为了填满字段而编一个日期。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "事项原文，如「交形策论文」（只有一件时用）"},
                    "due_date": {"type": "string",
                                 "description": "截止日期 YYYY-MM-DD；用户没提就别传"},
                    "note": {"type": "string", "description": "补充说明；没有就别传"},
                    "items": {
                        "type": "array",
                        "maxItems": 5,
                        "description": "一次记多件事时用这个数组（每项一条待办），最多 5 条；只有一件时用 title。",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string", "description": "事项原文"},
                                "due_date": {"type": "string",
                                             "description": "截止日期 YYYY-MM-DD；没提就别传"},
                                "note": {"type": "string", "description": "补充说明；没有就别传"},
                            },
                            "required": ["title"],
                        },
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_todos",
            "description": (
                "读这名学生**还没完成**的待办。"
                "用户问「我还有什么事没做」「今晚先做哪个」，或你要安排学习任务时，"
                "先调这个 —— 不要凭空猜他有什么任务。"
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
]


# ===========================================================================
#  工具实现
# ===========================================================================

def _minutes(hhmm: str) -> int:
    """ "08:10" -> 490；解析不了返回 -1。"""
    try:
        h, m = str(hhmm).strip().split(":")[:2]
        return int(h) * 60 + int(m)
    except Exception:
        return -1


def _safe_date(v):
    """把 "2026-10-23" 解析成 date；空串/脏数据返回 None（不抛异常）。"""
    try:
        return _date.fromisoformat(str(v or "")[:10])
    except ValueError:
        return None


def _tool_get_timetable(ctx: dict, args: dict) -> tuple[dict, str]:
    """查课表。

    数据源是 `ctx["courses"]` —— 也就是**这个请求实际生效的那份课表**
    （前端传上来的优先于数据库，见 routers/planner.py 的说明）。
    为什么不直接查库：用户刚导入、还没点保存时库里是空的，
    直接查库会让 Agent 回答「你还没有任何课程」，而页面上明明写着课表 ——
    这个问题在改造前就出现过一次，不要再犯。
    """
    rows = list(ctx.get("courses") or [])
    win_from, win_to = ctx.get("window") or ("", "")
    d_from = (args.get("date_from") or "").strip()
    d_to = (args.get("date_to") or "").strip()
    note = ""

    # 防幻觉兜底：模型有可能自己编一个和计划区间完全不搭的日期（编过 2023 年）。
    #   如果它给的区间和本次计划窗口**毫无交集**，就不要拿它去过滤 —— 那只会返回
    #   0 条课程，然后模型会一本正经地说"用户这几天没有课"。这里退回计划窗口，并如实说明。
    if (d_from or d_to) and win_from and win_to:
        lo, hi = d_from or "0000-00-00", d_to or "9999-99-99"
        if hi < win_from or lo > win_to:
            note = (f"（你给的日期区间 {d_from or '不限'}~{d_to or '不限'} 与本次计划区间 "
                    f"{win_from}~{win_to} 没有交集，已改按计划区间返回）")
            d_from, d_to = win_from, win_to

    # 不能拿 `date`（**锚点日期**）比大小：
    #   课表的数据模型是「按周重复」—— `date` 只说明这条课属于**星期几**，
    #   不是"只在那一天上"。锚点在 10-19 那周的 5 门课，查「11-16~11-22」
    #   时 date 全不在区间里 → 0 条 → 模型答「这几天没有课」。
    #   漏答比答错更危险：用户看到"没有课"会直接相信。
    #
    #   兜底必须无条件：区间里只要有一条单日记录（活动 / 待办），
    #   也不能因此跳过按星期+周次补齐，否则 5 门课会漏 4 门。
    #   现在**一律**按真实语义筛：区间内有一天「星期对、周次对」就留下。
    if d_from or d_to:
        lo = _safe_date(d_from)
        hi = _safe_date(d_to)
        if lo and not hi:
            hi = lo + timedelta(days=365)      # 只给起点：一年足够覆盖整个学期
        if hi and not lo:
            lo = hi - timedelta(days=365)
        if lo and hi and hi >= lo:
            picked = []
            for c in ctx.get("courses") or []:
                anchor = _safe_date(str(c.get("date") or "")[:10])
                if anchor is None:
                    continue
                # 只在「与锚点同一个星期几」的日期上走：一学期最多 20 来次
                d = lo + timedelta(days=(anchor.weekday() - lo.weekday()) % 7)
                while d <= hi:
                    if _course_on_date(c, d):
                        picked.append(c)
                        break
                    d += timedelta(days=7)
            rows = picked
            note = ("（课表按周重复，`date` 只是它属于哪一周；"
                    "所以这里按「星期几 + 周次」筛，不是按锚点日期比大小）")

    rows.sort(key=lambda c: (c.get("date") or "", c.get("start") or ""))

    out = {"count": len(rows), "courses": rows}
    if note:
        out["note"] = note
    return out, f"读到 {len(rows)} 条课程/活动"


def _tool_get_class_schedule(ctx: dict, args: dict) -> tuple[dict, str]:
    """查节次作息表（time_slots）。"""
    from models.orm import TimeSlot

    db = ctx["db"]
    rows = db.query(TimeSlot).order_by(TimeSlot.order_no).all()
    out = []
    for s in rows:
        base_start = s.start_time.strftime("%H:%M") if s.start_time else ""
        base_end = s.end_time.strftime("%H:%M") if s.end_time else ""
        item = {
            "order_no": s.order_no,
            "label": s.label,
            "period_type": s.period_type,
            "start": base_start,
            "end": base_end,
        }
        # 只有「南北区作息不同」的节次才带分区时间，避免模型以为所有节次都分两套
        if (s.region or "") == "split" or s.start_north or s.end_north:
            item["start_south"] = s.start_south or base_start
            item["end_south"] = s.end_south or base_end
            item["start_north"] = s.start_north or base_start
            item["end_north"] = s.end_north or base_end
        out.append(item)
    return {"count": len(out), "slots": out}, f"读到 {len(out)} 个节次"


# ===========================================================================
#  「某天该上哪些课」—— 后端唯一口径
# ===========================================================================
#
# 课程是**每周重复**的：库里一条 `date=""`（周二）+ `weeks="6-8周"`，
#     意思是**那几周的每个周二都上**。
#     `date` 只说明「属于星期几」，**不是「只在那一天」**。
#
#     只按 `c["date"] != d` 跳过，会把录课那一周之外的每一天都当成"全天空闲"：
#       · 模型会把自习排进上课时段（如「14:50-15:35 预习计算机组成原理」，
#         而 14:50 正在上这门课）；
#       · 表现是「今天 6 节课，明天 0 节课」，用户无法理解。
#
#     前端也有一份同样的判断（`frontend/js/planner-core.js` 的 `courseShownInWeek`
#     + `parseWeeks`）。**两边必须同时改**，否则又会出现「时间表」和「AI 排的
#     计划」互相打架。
SEMESTER_START = _date(2026, 9, 7)      # 开学第 1 周的周一（与前端 SEMESTER_START 一致）
SEM_TOTAL_WEEKS = 20                    # 第 1~20 周


def _parse_weeks(raw: str):
    """周次原始串 -> 周次集合；返回 None 表示「每周都上」（空串 / 认不出）。

    兜底原则与前端一致：**宁可不隐藏，也不要误隐藏**。
       认不出任何数字时返回 None（当每周都上），绝不返回空集合把课藏起来。
    """
    s = str(raw or "").strip()
    if not s:
        return None
    # 「单周 / 双周」这类**整学期周期性**写法（各校模板常见）。
    # 只有整串里**没有数字**时才这么判：「1-16周单周」里的「周」是量词，
    #   显式列了周次就以那些数字为准（与前端 parseWeeks 的 `!/\d/` 守卫同一条规则）。
    # 「单周 / 双周」必须先于「每周都上」判断：否则课表页只在单周画，
    #   而 AI 算空档会把双周那一格也算成占用，同一门课两个页面说法不一致。
    if not re.search(r"\d", s):
        if re.search(r"每周|全周|所有周", s):
            return None
        if "单周" in s:
            return set(range(1, SEM_TOTAL_WEEKS + 1, 2))
        if "双周" in s:
            return set(range(2, SEM_TOTAL_WEEKS + 1, 2))
    cleaned = re.sub(r"[（(][^)）]*[)）]", " ", s)
    cleaned = re.sub(r"[，、;；]", ",", cleaned)
    cleaned = re.sub(r"[－—–~～至]", "-", cleaned)
    weeks: set[int] = set()
    for a, b in re.findall(r"(\d+)\s*(?:-\s*(\d+))?", cleaned):
        lo = int(a)
        hi = int(b) if b else lo
        if lo > hi:
            lo, hi = hi, lo
        for w in range(max(1, lo), min(SEM_TOTAL_WEEKS, hi) + 1):
            weeks.add(w)
    return weeks or None


def _week_number(d: _date):
    """某天是学期第几周（1 起算）；学期外返回 None。"""
    w = (d - SEMESTER_START).days // 7 + 1
    return w if 1 <= w <= SEM_TOTAL_WEEKS else None


def _course_on_date(c: dict, d: _date) -> bool:
    """这条课在 d 这一天要不要上（星期相同 + 该周次在 weeks 里）。"""
    raw = str(c.get("date") or "")[:10]
    try:
        anchor = _date.fromisoformat(raw)
    except ValueError:
        return False
    if anchor.weekday() != d.weekday():      # 0=周一：星期必须一致
        return False
    # 活动是一次性的：date 就是它唯一的时间，不看 weeks。
    #   与 `_course_hits_range`、前端 `courseOnDate` 同一口径 —— 同一份数据
    #   在「时间表 / 日程提醒」和「学业规划 / 小Y」里必须给同一个答案。
    #   学期外放进来的安排算不出周次、weeks 为空，按 weeks 会让它在学期内
    #   每个同星期几都命中；按 date 才只落在录进去的那一天。
    if (c.get("type") or "") == "activity":
        return raw == d.isoformat()
    wk = _week_number(d)
    if wk is None:
        # 学期外没有「第几周」可言：课表只覆盖 1~20 周，寒假/暑假打开首页
        #   不该看到「今天有 3 节课」：返回 True 会让查询照搬周一的课表答「有 2 门」——
        #   那一天根本不存在这门课，用户没法验证，只会觉得系统在乱说。
        #   只有**明确录在这一天**的单日记录（活动 / 待办放进来）还算数。
        return raw == d.isoformat()
    ws = _parse_weeks(c.get("weeks"))
    return ws is None or wk in ws


def _split_long_slot(seg: dict) -> list:
    """把一段长空档切成不超过 `SLOT_MAX_MIN` 的子段。

    为什么切在**工具层**而不是提示词层：模型对"一段空档该排几件事"没有
      稳定判断。把段长变成数据本身的属性，输出就自然跟着变 ——
      传入的最长空档是 2 小时，它想写成一整块也没有那段可写。

    末段不足 `MIN_USABLE_MIN` 时并进前一段（不产生 15 分钟的碎段），
      否则又会回到"课间 5 分钟也要塞点东西"的老毛病。
    """
    total = int(seg.get("minutes") or 0)
    if total <= SLOT_MAX_MIN:
        return [seg]
    out, cur, left = [], _minutes(seg.get("start")), total
    while left > 0:
        take = min(SLOT_MAX_MIN, left)
        if 0 < left - take < MIN_USABLE_MIN:
            take = left                      # 尾巴太短，并进这一段
        out.append({"start": _hhmm(cur), "end": _hhmm(cur + take), "minutes": take})
        cur += take
        left -= take
    return out


def _pick_day_slots(free: list, limit: int = MAX_DAY_SLOTS) -> list:
    """从一天的空档里挑出最多 `limit` 段，尽量覆盖上午 / 下午 / 晚上。

    为什么不是"取最长的 N 段"：那样会连着挑中下午的几段，
      一天变成"下午连排八小时"，早上和晚上反而空着，更不像人工排布。
      先保证三个时段各有一段（各取该时段最长的一段），再按剩余时长补足。

    总空档时长仍按全部 free 统计（在调用处算），
      不因为少给了几段就变小 —— 否则"空档 55 小时、只排 8 小时"看着像算错了。
    """
    if len(free) <= limit:
        return free
    buckets = {"am": [], "pm": [], "ev": []}
    for f in free:
        s = _minutes(f.get("start"))
        buckets["am" if s < 12 * 60 else ("pm" if s < 18 * 60 else "ev")].append(f)
    picked, taken = [], set()
    for key in ("am", "pm", "ev"):
        if buckets[key] and len(picked) < limit:
            best = max(buckets[key], key=lambda x: x["minutes"])
            picked.append(best)
            taken.add(id(best))
    for f in sorted((x for x in free if id(x) not in taken), key=lambda x: -x["minutes"]):
        if len(picked) >= limit:
            break
        picked.append(f)
    return sorted(picked, key=lambda x: x.get("start"))


def _tool_find_free_slots(ctx: dict, args: dict) -> tuple[dict, str]:
    """算空闲时段：08:00-22:00 减去当天的课表占用。"""
    days = int(args.get("days") or 1)
    days = max(1, min(30, days))
    start_day = (args.get("date") or "").strip()
    try:
        base = datetime.fromisoformat(start_day).date() if start_day else _date.today()
    except Exception:
        base = _date.today()

    # 防幻觉兜底：把起始日**夹回**本次计划的窗口。
    #   模型自己编日期时（例如写成训练数据里的年份），若不夹，它算出的空档
    #   属于另一个年份，
    #   而它拿这份空档去排"未来三天"的计划，输出看起来完全正常、错得悄无声息。
    win_from, win_to = ctx.get("window") or ("", "")
    clamp_note = ""
    if win_from and win_to:
        if base.isoformat() < win_from:
            clamp_note = f"（你请求的 {base.isoformat()} 早于本次计划起点，已按 {win_from} 起算）"
            base = datetime.fromisoformat(win_from).date()
        elif base.isoformat() > win_to:
            clamp_note = f"（你请求的 {base.isoformat()} 晚于本次计划终点，已按 {win_from} 起算）"
            base = datetime.fromisoformat(win_from).date()
        # 天数也要夹：问句：「这周哪几天有空档」，今天是周日，
        #   范围就剩一天；模型却自己传了 days=7，于是答出「本周有空档的是 10-19、10-23、
        #   10-24」—— 那三天全是下周，问的是这周。问什么就答什么，别替用户扩范围。
        try:
            _room = (datetime.fromisoformat(win_to).date() - base).days + 1
            if 1 <= _room < days:
                days = _room
                clamp_note += f"（本次只问到 {win_to}，多出的天数已略去）"
        except Exception:
            pass

    courses = ctx.get("courses") or []
    # 08:00-22:00 是「学习时间」的口径（学业规划排计划用它）。
    #   但节次表最后一节是 22:00-23:00：待办要「放进某一节」时，
    #   若窗口也停在 22:00，晚上 21:40 之后今天就没有候选，
#   一条「今天截止」的待办会被建议到明天，表现为「今天加的待办排到了明天」。
#   所以允许调用方用 day_end_min 覆盖，
    #   学业规划那条路不传，口径不变。
    day_start = 8 * 60
    day_end = int(ctx.get("day_end_min") or 22 * 60)
    # 今天**已经过去的时间不能排进计划**。
    #   晚上 20:15 问「帮我排这周的计划」，输出第一行是「08:00-10:05 复习计算机网络」
    #   —— 那段时间早过去了，整份计划从第一行起就不可执行，而模型自己不会意识到。
    #   加 10 分钟余量（起身、翻书），免得排出「20:16-20:20 做两道题」这种段。
    #   待办建议传 now_pad=0：那一节是用户明确要「放进去」的，
    #   21:52 想把事放进 22:00 那节完全合理，余量会把整节判成已开始。
    now_min = ctx.get("now_min")
    if now_min is None:
        _now = datetime.now()
        now_min = _now.hour * 60 + _now.minute
    now_pad = int(ctx.get("now_pad", 10))
    # 「今晚八点能干什么」这类**单点时间**提问：只报这一小段。
    #   不夹的话，问的是 20:00 之后，模型仍会从 08:00 排起。
    focus = ctx.get("focus") or None
    focus_lo = _minutes(focus.get("from")) if focus else -1
    focus_hi = _minutes(focus.get("to")) if focus else -1
    skipped = 0

    result = []
    for i in range(days):
        d = (base + timedelta(days=i)).isoformat()
        day = base + timedelta(days=i)
        if focus and d != (focus.get("date") or ""):
            skipped += 1
            continue                     # 只问这一段，别的天整段不报
        lo, hi = day_start, day_end
        if day == _date.today():
            lo = max(lo, now_min + now_pad)
        if focus:
            if focus_lo >= 0:
                lo = max(lo, focus_lo)
            if focus_hi > 0:
                hi = min(hi, focus_hi)
        if hi - lo < MIN_USABLE_MIN:
            # 今天已经太晚了（或这一小段太短）：如实说"没得排"，
            # 不给模型一段假空档，否则它会把这 10 分钟排成「复习一章」。
            result.append({
                "date": d, "busy": [], "free": [], "free_total_minutes": 0,
                "note": "这一天剩下的可用时间不足 %d 分钟" % MIN_USABLE_MIN,
            })
            continue
        busy = []
        for c in courses:
            # 用「星期 + 周次」判断，不是 `c["date"] == d`。
            #   一条 date=周二、weeks="2-3,6-8周" 的课，这几周的**每个周二**都占时间；
            #   按 date 相等判断会认为「只有录课那一周有课，之后全天空闲」。
            if not _course_on_date(c, day):
                continue
            s, e = _minutes(c.get("start")), _minutes(c.get("end"))
            if s < 0 or e <= s:
                continue
            busy.append((s, e, c.get("name") or "", c.get("location") or ""))
        busy.sort()

        # 合并重叠/相接的占用段（同一天两条课紧挨着是常态，不该被当成两个空档）
        merged: list[list] = []
        for s, e, name, loc in busy:
            if merged and s <= merged[-1][1]:
                if e > merged[-1][1]:
                    merged[-1][1] = e
                    merged[-1][2].append(name or loc)
            else:
                merged.append([s, e, [name or loc]])

        free, cursor = [], lo
        for s, e, names in merged:
            if s > cursor:
                free.append({"start": f"{cursor // 60:02d}:{cursor % 60:02d}",
                             "end": f"{s // 60:02d}:{s % 60:02d}", "minutes": s - cursor})
            cursor = max(cursor, e)
        if cursor < hi:
            free.append({"start": f"{cursor // 60:02d}:{cursor % 60:02d}",
                         "end": f"{hi // 60:02d}:{hi % 60:02d}",
                         "minutes": hi - cursor})

        # 太短的缝隙不往上报。
        #   课间只有 5 分钟，把它们当"空档"返回，模型就会认真地在里面塞东西 ——
        #   输出过「08:55-09:00 预习计算机网络」「14:45-14:50 自由学习时间」，
        #   连排的课就被切成一段段垃圾。小于 MIN_USABLE_MIN 的缝隙一律丢掉：
        #   它排不了任何事，报给模型只会被滥用。
        free = [f for f in free if f["minutes"] >= MIN_USABLE_MIN]
        # 长空档在这里**切开**，不交给模型拆分（见 `_split_long_slot`）。
        free = [seg for f in free for seg in _split_long_slot(f)]
        # 总空档先算好再挑段：挑完 free 变短，但"这天空出 9.2 小时"这句话
        #   必须还是真实的全部空档。
        all_free_min = sum(f["minutes"] for f in free)
        # 只有给模型看的清单才截成 4 段（理由是省上下文、避免一天连排）。
        #   后端自己调的 `free_slots()` 要的是**完整**空档：待办页的「建议时段」
        #   得挑最早能放下的那一段，截断后 13:00 的空档被丢掉、直接建议 18:00
        #   。
        if not ctx.get("all_slots"):
            free = _pick_day_slots(free)
        # 每段带上「今天第几段」。切段解决"段太长"之后，紧接着冒出
        #    "一天几段全写复习操作系统"——序号不是文案，抄不成句子，
        #    但模型看到「第 1 段 / 共 3 段」会意识到这是同一天的不同时段。
        for _i, _f in enumerate(free):
            _f["seq"] = _i + 1
            _f["of"] = len(free)
            # 与午饭 12:00-13:00 / 晚饭 17:30-19:00 有交叠的段标成饭点：
            # 这一段排满学习，计划第一眼就假（"12:00-14:00 复习"意味着不吃饭）。
            _s, _e = _minutes(_f["start"]), _minutes(_f["end"])
            if (_s < 13 * 60 and _e > 12 * 60) or (_s < 19 * 60 and _e > 17 * 60 + 30):
                _f["meal"] = True

        result.append({
            "date": d,
            "busy": [{"start": f"{s // 60:02d}:{s % 60:02d}", "end": f"{e // 60:02d}:{e % 60:02d}",
                      "what": "、".join(n for n in names if n)} for s, e, names in merged],
            "free": free,
            "free_total_minutes": all_free_min,
        })

    total_free = sum(r["free_total_minutes"] for r in result)
    out = {"days": result, "min_slot_minutes": MIN_USABLE_MIN}
    if clamp_note:
        out["note"] = clamp_note
    if focus:
        out["focus"] = focus
    if skipped:
        out["note"] = (out.get("note", "") +
                       ("；" if out.get("note") else "") +
                       "本次只问到 %s，其余 %d 天未报" % (focus.get("date"), skipped))
    summary = f"算出 {days} 天共 {total_hours(total_free)} 小时空档"
    if focus:
        summary = ("只算 %s %s-%s 这一段：共 %.1f 小时" %
                   (focus.get("date"), focus.get("from"), focus.get("to"),
                    total_free / 60))
    elif total_free:
        summary += f"（每段 ≤{SLOT_MAX_MIN // 60} 小时）"
    return out, summary


def total_hours(minutes: int) -> str:
    """分钟 -> "12.5" 这种小时字符串（只用于给用户看的摘要）。"""
    return f"{minutes / 60:.1f}"


def free_slots(courses: list, date_from: str = "", days: int = 1,
               end_min: int = 22 * 60, now_pad: int = 10) -> dict:
    """算空档的**对外入口**（待办页的「建议时段」用它）。

    为什么不另写一份：项目里已经有"把当天的占用从 08:00-22:00 里扣掉"的实现
    （`_tool_find_free_slots`）。再抄一份必然和它越走越远 ——
    最后表现为「学业规划算出来的空档」和「待办建议的时段」对不上，
    而用户没有任何办法理解为什么两边不一样。

    这里的 `window` 是空的：夹回窗口那套是给**模型幻觉**兜底的，
       而本函数是后端自己调的，不存在"模型自己编了个日期"的问题。

    `all_slots`：不截成 4 段。调用方（待办「建议时段」）
      要的是"最早能放下的那一段"，被截断的清单会把更早的空档藏起来。

    `end_min`：一天算到几点。默认 22:00（学习时间）。待办建议要传
      节次表的最后结束时间 —— 否则 22:00-23:00 这一节永远建议不到。
    `now_pad`：今天从「现在 + 几分钟」起算。默认 10（起身余量），
      待办建议传 0（用户是在挑一整节，不是让模型现排学习计划）。
    """
    ctx = {"courses": courses or [], "window": ("", ""), "all_slots": True,
           "day_end_min": end_min, "now_pad": now_pad}
    data, _ = _tool_find_free_slots(ctx, {"date": date_from, "days": days})
    return data


def _tool_create_todo(ctx: dict, args: dict) -> tuple[dict, str]:
    """Agent 建待办。**一次可以记多条**（`items` 数组，最多 5 条）。

    `source="agent"` —— 谁建的必须是真的。待办页会显示「AI 记的」，
    这个字段也是事后核对"Agent 抽错日期"比例的唯一依据。

    为什么要 `items`：用户一句「记一下：周三交论文、周五交报告」里有两件事，
    若只提供单条参数，模型经常记下第一条就结束作答；改成数组参数后
    一次调用落完，不会漏掉第二件。
    """
    raw = args.get("items")
    if not isinstance(raw, list) or not raw:
        raw = [{"title": args.get("title"),
                "due_date": args.get("due_date"),
                "note": args.get("note")}]
    raw = raw[:5]                    # 与工具描述里的「最多 5 条」一致，多传的忽略

    db = ctx.get("db")
    user = ctx.get("user")
    if db is None or user is None:
        return {"error": "没有可写库的上下文"}, "建待办失败（缺少数据库上下文）"

    from models.orm import Todo
    from models.schemas import norm_date

    uid = int(user.id)          # 先取出来：下面 commit 之后 ORM 对象会过期
    made: list = []
    for it in raw:
        if not isinstance(it, dict):
            continue
        title = str(it.get("title") or "").strip()
        if not title:
            continue
        due = norm_date(it.get("due_date") or "")
        made.append(Todo(user_id=uid, title=title[:128],
                         note=str(it.get("note") or "").strip()[:500],
                         due_date=due, tag="学习", source="agent"))
    if not made:
        return {"error": "title 不能为空"}, "没给事项，跳过"

    db.add_all(made)
    db.commit()
    for t in made:
        db.refresh(t)

    out = [{"id": t.id, "title": t.title, "due_date": t.due_date or "",
            "note": t.note or ""} for t in made]
    if len(out) == 1:
        # 单条的返回形状**不变**：老调用方（和测试）拿的是 res["title"]
        res = dict(out[0])
        res["count"] = 1
        res["todos"] = out
        when = f"（{out[0]['due_date']} 前）" if out[0]["due_date"] else "（没定日期）"
        return res, f"记下待办「{out[0]['title']}」{when}"

    names = "、".join(
        f"{x['title']}（{x['due_date'][5:]} 前）" if x["due_date"] else x["title"]
        for x in out)
    return ({"count": len(out), "todos": out},
            f"记下 {len(out)} 条待办：{names}")


def _tool_list_todos(ctx: dict, args: dict) -> tuple[dict, str]:
    """读**未完成**待办。

    只返回未完成的：Agent 排任务时不需要已完成的那一堆，
    而且已完成列表会在上下文里挤掉真正有用的信息。
    """
    db = ctx.get("db")
    user = ctx.get("user")
    if db is None or user is None:
        return {"error": "没有可读库的上下文"}, "读待办失败（缺少数据库上下文）"

    from models.orm import Todo
    uid = int(user.id)
    rows = (db.query(Todo)
            .filter(Todo.user_id == uid, Todo.done == False)     # noqa: E712
            .all())
    rows.sort(key=lambda t: (t.due_date or "9999-99-99", t.id or 0))
    items = [{"title": t.title, "due_date": t.due_date or "",
              "note": t.note or ""} for t in rows]
    n = len(items)
    return ({"count": n, "todos": items},
            f"未完成待办 {n} 条" if n else "目前没有未完成的待办")


def _tool_get_building_info(ctx: dict, args: dict) -> tuple[dict, str]:
    """地点文字 -> 正式楼名 + 所属校区。

    这里**延迟导入** `routers.planner`：planner 反过来要 import 本模块的
    `run_study_agent`，模块级导入会成环。函数内导入时两个模块都已加载完，没问题。
    楼名表就一份，别再抄第二份 —— 抄了就会出现"课表页认得出、Agent 认不出"的分裂。
    """
    from routers import planner as planner_mod

    text = str(args.get("text") or "").strip()
    if not text:
        return {"error": "text 不能为空"}, "地点为空"

    # `_is_virtual_place` 拦的不只是「线上课」，还有**校园场馆**
    #    （田径场/操场/体育馆/游泳馆…，见 planner.py 里它内部的 VENUE 元组）。
    #    所以这里的措辞要同时覆盖两类，不能只说"线上地点" —— 那是假信息，
    #    而 Agent 会拿这句话去推理。这里**不去抄那份 VENUE 清单**（抄了就会不同步），
    #    只如实说明"不是教学楼，且有两类可能"。
    # 场馆（游泳馆/体育馆/操场…）**先判**：它们也命中 `_is_virtual_place`
    #   （那个函数要覆盖课表 @ 后的场馆），但回答完全不同 ——
    #   问「游泳馆在哪」不能答「可能是线上课（腾讯会议这类）」。
    if planner_mod._is_venue_place(text):
        return ({"input": text, "building": None, "region": None,
                 "virtual": False, "venue": True, "is_teaching_building": False,
                 "note": "校园场馆，地图上有独立点位，不属于教学楼"},
                f"「{text}」是校园场馆（地图有独立点位）")

    if planner_mod._is_virtual_place(text):
        return ({"input": text, "building": None, "region": None, "virtual": True,
                 "is_teaching_building": False,
                 "note": ("不是教学楼。可能是线上/虚拟教室（如「线上」「腾讯会议」），"
                          "也可能是田径场、体育馆这类校园场馆 —— 场馆在校园地图上"
                          "有独立点位，但不属于教学楼，也不按南北区算作息")},
                f"「{text}」不是教学楼（线上课或场馆）")

    # `_norm_building(raw, location)` 是**两个参数**、返回三个值
    #    `(building, location, uncertain)` —— 它本来用于「楼名 + 教室号」两列输入。
    #    这里只有一个字符串，所以第二参传空串，把整串都当候选去匹配。
    #    传错参数个数会被 `_run_tool` 兜成"工具执行失败"，所以跨模块调
    #    私有函数前先看签名。
    b, _loc, uncertain = planner_mod._norm_building(text, "")
    # **`uncertain` 一定要看**：`_norm_building` 的最后一档兜底是
    #    「对不上任何楼 -> 把原文原样返回，同时 uncertain=True」（那是给前端标黄用的）。
    #    只看 b 非空就当成教学楼的话，「东区宿舍」会被报成"教学楼=东区宿舍"，
    #    再被下面按 NORTH_BUILDINGS 判成"南区" —— 一条彻头彻尾的假信息。
    if not b or uncertain:
        return ({"input": text, "building": None, "region": None, "virtual": False,
                 "note": "不在校园教学楼表里（可能是宿舍/食堂这类生活设施，或学校新楼）"},
                f"「{text}」不是已收录的教学楼")

    region = "north" if b in planner_mod.NORTH_BUILDINGS else "south"
    return ({"input": text, "building": b, "region": region,
             "region_label": "北区" if region == "north" else "南区",
             "virtual": False},
            f"「{text}」= {b}（{'北区' if region == 'north' else '南区'}）")


# 天气结果的短缓存。
# 为什么必须加：同一个问题连问两次，第二次拿到「天气接口没有返回数据」——
# 高德偶发失败（限流/抖动），而天气是**分钟级不变**的数据，没有理由每次都打接口。
# 两条策略：
#   · 90 秒内直接复用（省配额、抗抖动）；
#   · 接口失败时**退回上一次的成功结果**（stale-if-error），比告诉学生
#     "查不到" 有用得多 —— 一小时前的天气总比没有强。
_WX_CACHE: dict = {"at": 0.0, "data": None}
_WX_TTL = 90.0


async def _tool_get_weather(ctx: dict, args: dict) -> tuple[dict, str]:
    """查天气（高德）。失败不抛异常，返回 error 让模型自己决定要不要提天气。"""
    from services.amap import amap_weather, is_configured as amap_ok

    if not amap_ok():
        return ({"error": "未配置高德 Key，天气不可用"}, "天气不可用")

    now = time.monotonic()
    data = None
    if _WX_CACHE["data"] and now - _WX_CACHE["at"] < _WX_TTL:
        data = _WX_CACHE["data"]
    if data is None:
        try:
            data = await amap_weather(CITY_ADCODE)
        except Exception as e:                  # noqa: BLE001 —— 工具不该把异常抛给模型
            logger.warning("Agent 查天气失败：%s: %s", type(e).__name__, e)
            data = None
        if data:
            _WX_CACHE.update(at=now, data=data)
        elif _WX_CACHE["data"]:
            # 接口抖了：退回上次的成功结果，总比"查不到"强
            logger.info("天气接口这次没返回，用 %d 秒前的缓存兜底",
                        int(now - _WX_CACHE["at"]))
            data = _WX_CACHE["data"]
    if not data:
        return ({"error": "天气接口没有返回数据"}, "天气查询失败")

    # `amap_weather()` 返回的**就是实况字典本身**（不是 {"live": {...}} 那种嵌套），
    #    只是额外多挂了一个 "forecast" 键；而且实况取不到时它直接返回 {}。
    #    按 `data["live"]` 取会拿到空 dict、摘要变成"未知 ℃"。
    live = data
    brief = f"{live.get('weather', '未知')} {live.get('temperature', '')}℃".strip()
    # 预报也一起拿到了，就在摘要里点出来 —— 用户看到的「Agent 调用记录」才和答案对得上
    # （只写「阴 26℃」会让问明天的人以为系统只查了现在）
    if live.get("forecast"):
        brief += f"（含未来 {len(live['forecast'])} 天预报）"
    return ({
        "city": live.get("city"),
        "weather": live.get("weather"),
        "temperature": live.get("temperature"),
        "winddirection": live.get("winddirection"),
        "windpower": live.get("windpower"),
        "humidity": live.get("humidity"),
        "reporttime": live.get("reporttime"),
        "forecast": live.get("forecast") or [],
    }, f"天气：{brief}")


async def _tool_search_campus_docs(ctx: dict, args: dict) -> tuple[dict, str]:
    """查学校公开文档（教务处 + 图书馆 + 后勤 / 信息化 + 学生工作处 + 校历 + 作息 + 食堂，共 48 篇）。

    这一条是「不许编」的落地实现：
      · 查到 → 原样返回带 `source` 的片段，模型照着说，答案能标出处；
      · 查不到 → 返回 `count: 0` 并附带一条 note，明确要求模型承认没写，
        而不是「检索为空就自由发挥」。RAG 最典型的出错方式就是后者。

    与 `get_weather` 一样，任何异常都收敛成 `{"error": ...}`，
    工具不该把异常抛给模型（模型看到 traceback 只会更胡说）。
    """
    from services import qdrant as qd

    query = (args.get("query") or args.get("q") or "").strip()
    if not query:
        return ({"error": "缺少 query 参数"}, "未提供检索词")

    stats = qd.docs_stats()
    if not stats.get("configured"):
        return ({"error": "未配置 QDRANT_URL / QDRANT_API_KEY，校园文档库不可用"},
                "文档库未配置")
    if not stats.get("points"):
        return ({"error": "校园文档库还没有导入语料（见 services/rag_docs.py）",
                 "count": 0, "hits": []},
                "文档库为空")

    try:
        # 和 `ask_docs` 同一套口径：先补口语词，再按「问句点名的实体」重排。
        #   不做这一步，工具这条路的出处顺序会和回答打架 ——
        #   「校医院几点开门」把《图书馆开放时间》排在第一位，模型照着第一段答就错了。
        from services.docs_lexicon import expand_query
        hits = await qd.search_docs(expand_query(query), top_k=4)
        hits = _prefer_named_source(query, hits)
    except Exception as e:                      # noqa: BLE001
        logger.warning("检索校园文档失败：%s: %s", type(e).__name__, e)
        return ({"error": "文档检索暂时不可用"}, "文档检索失败")

    if not hits:
        # 这段话是给模型看的「行为约束」，不是给用户看的文案。
        #   少写这一句，模型会自己补一段听起来很合理的流程 —— 出现过。
        return ({
            "count": 0,
            "hits": [],
            "note": ("学校文档里没有检索到相关内容。回答时必须明确告诉学生"
                     "「学校手册里没有写这一条」，并建议咨询教务处（0591-83969194）或辅导员；"
                     "绝对不要凭常识编造流程、材料或日期。"),
        }, "文档里没有相关内容")

    # 张冠李戴也要在这条路上拦，与 `ask_docs` 同口径：
    #   否则「体育场馆怎么预约」拿到《图书馆空间使用管理办法》就答了
    #   「研讨间可通过 i阳光 预约」。给模型一句"这些片段讲的是别的对象"，
    #   并把 hits 清空 —— 片段留在手上，它一定会引用。
    try:
        _ents = _entity_mismatch(query, hits)
    except Exception:                            # noqa: BLE001 —— 判据坏了不阻断检索
        _ents = []
    if _ents:
        return ({
            "count": 0,
            "hits": [],
            "note": ("检索到的片段讲的是「%s」以外的东西，**不能拿来回答**。"
                     "必须明确告诉学生「学校手册里没有写这一条」，"
                     "再建议他问辅导员或对口部门（宿舍/水电→后勤 0591-83969174，"
                     "请假/资助→学生工作处 0591-83969124）；绝对不要套用别的流程。"
                     % "、".join(_ents)),
        }, f"命中 {len(hits)} 段，讲的是别的对象")

    out = []
    for h in hits:
        out.append({
            "text": h["text"][:600],
            "source": h["source"],
            "section": h["section"],
            "score": round(h["score"], 3),
        })
    sources = "、".join(sorted({h["source"] for h in out}))
    return ({"count": len(out), "hits": out, "sources": sources},
            f"命中 {len(out)} 段（{sources}）")


# 工具名 -> 实现。分同步/异步两本账，主循环里按签名 await。
_SYNC_TOOLS = {
    "get_timetable": _tool_get_timetable,
    "get_class_schedule": _tool_get_class_schedule,
    "find_free_slots": _tool_find_free_slots,
    "get_building_info": _tool_get_building_info,
    "create_todo": _tool_create_todo,
    "list_todos": _tool_list_todos,
}
_ASYNC_TOOLS = {"get_weather": _tool_get_weather,
                "search_campus_docs": _tool_search_campus_docs}


async def _run_tool(name: str, args: dict, ctx: dict) -> tuple[dict, str]:
    """执行一个工具，返回 (结果字典, 给人看的摘要)。未知工具返回错误结果，不抛异常。"""
    try:
        if name in _SYNC_TOOLS:
            return _SYNC_TOOLS[name](ctx, args)
        if name in _ASYNC_TOOLS:
            return await _ASYNC_TOOLS[name](ctx, args)
        return {"error": f"没有名为 {name} 的工具"}, f"未知工具 {name}"
    except Exception as e:                      # noqa: BLE001
        logger.warning("工具 %s 执行失败：%s: %s", name, type(e).__name__, e)
        return {"error": f"工具执行失败：{type(e).__name__}"}, f"{name} 执行失败"


# 依据片段：一篇原文 600 字，三条全铺进 trace 会让一次响应多出几 KB；
# 180 字够看清它讲的是哪件事，也够判断「跟我的问题有没有关系」。
SNIP_MAX_CHARS = 180
SNIP_MAX_ITEMS = 3


def docs_snippets(hits, limit: int = SNIP_MAX_ITEMS) -> list:
    """把检索命中的原文压成前端「查看依据」要的形状。

    为什么不是「命中 2 篇」一句话：学生无法核对它有没有编。
      能当场点开原文，这个问题就不需要解释 —— 这是 RAG 和"看起来很懂的问答"
      唯一可验证的区别。

    篇名在这里归一（去掉「9.」这种文件名前缀）：这一段是**直接给用户看**的，
      带着序号像内部编号。`_clean_sources` 的出处行也走同一个 `name_key`，
      两处口径必须一致，否则同一个答案里"来源"和"依据"会写成两个名字。
    """
    from services.docs_fallback import name_key

    out = []
    for h in (hits or [])[:limit]:
        if not isinstance(h, dict):
            continue
        text = str(h.get("text") or "").strip()
        source = name_key(str(h.get("source") or "").strip().strip("《》"))
        if not text and not source:
            continue
        out.append({"source": source,
                    "section": str(h.get("section") or "").strip(),
                    "text": text[:SNIP_MAX_CHARS]})
    return out


def _distinct_docs(hits) -> int:
    """命中了**几篇**（不是几段）。

    同一篇会被切成好几块，`len(hits)` 是段数。摘要里写「命中 3 篇」而实际
      只有 2 篇，用户点开依据一看就露馅 —— 数字要能被点数对上。
    """
    from services.docs_fallback import name_key

    return len({name_key(str(h.get("source") or "")) for h in (hits or [])
                if isinstance(h, dict)})


def trace_step(name: str, args: dict, result: dict, summary: str) -> dict:
    """把一次工具结果压成 trace 步骤（字段必须与 `schemas.AgentStep` 对齐）。

    三种状态要分得开，不能都是绿勾：
      · `ok=False`    没跑成（接口挂了 / 参数坏了）；
      · `hit=False`   跑通了，但**没有这一条**（手册里没收录）；
      · 其余          拿到东西了。
      「查过、没有」画成绿勾，等于告诉学生手册里有这一条 —— 拒答就成了敷衍。
    """
    ok = not (isinstance(result, dict) and result.get("error"))
    hit = True
    snips: list = []
    if name == "search_campus_docs":
        rows = (result or {}).get("hits") or []
        hit = bool(ok and rows)
        if hit:
            snips = docs_snippets(rows)
    return {"tool": name, "args": args or {}, "ok": ok, "hit": hit,
            "summary": summary or "", "snippets": snips}


# ===========================================================================
#  Agent 主循环
# ===========================================================================

COACH_PROMPT = (
    "你是「小Y同学」里的**学习教练**。学生这句话是在问方法、问原理、或者卡住了，"
    "**不是**让你排时间表。\n\n"
    "回答按这个结构，总长 350 字以内。**结构是给你看的，不要把序号抄进回答**：\n"
    # 不要用 ①②③④ 标记段落：模型会把序号原样抄给用户，
    #   输出成「① 拖延的原因…② 具体做法…③ 具体例子…」。
    #   那是给它的提纲，不是学生要读的东西。去掉符号、写成陈述句，
    #   它就没有可抄的标记了（加一条"别抄"的禁令是第二道保险）。
    "先用一句话点出他真正卡在哪，不要复述他的话。\n"
    "再给 2–3 条具体做法，每条都要能落地：做什么、做多久、做到什么算完成。\n"
    "然后给一个**具体例子**，就用他问的科目/知识点，给一步能照着做的。\n"
    # 不要写「最后一句：…」这类标签：模型会把标签后的示例**当成答案**原样输出。
    #   写成"要写清做什么"，它才有内容可填。
    # 这里**绝对不能给成品句示例**：写了
    #   「比如「现在翻开第 3 章，先做 5 道选择题」」，模型会逐字抄给用户 ——
    #   而实际输入没提过什么教材，"第 3 章"凭空出现。示例只要是一句
    #   完整的话，就会被抄；四个不同的提示词上都出现过同一现象。
    #   只给**要素**（做什么、翻到哪部分、做多少），让模型自己组装。
    "最后给出**今天 10 分钟内就能动手的具体第一步**：写清做什么、翻到哪一部分、"
    "做多少（数量要具体，比如多少页、几道题）。不要只写「今天的第一步」这几个字。\n\n"
    "硬规则：\n"
    "- **不要输出「①②③」「第一步/第二步」这类提纲序号** —— 直接说内容，"
    "学生要的是方法，不是目录。\n"
    "- **不要输出时间表**，不要写「第 1 天」「08:00-10:00」这种格式 —— 他要排表会说「帮我排」。\n"
    "- 知识点拿不准就直说「这块我不确定，建议查教材第 X 章 / 问老师」，**不要编**。\n"
    "- 不许说没信息量的空话：多练习 / 制定计划 / 保持专注 / 劳逸结合。\n"
    "- 不用客服腔（同学你好 / 希望对你有所帮助）。\n"
    # 补。「总是拖延怎么办」答出「每完成四个周期休息 longer」——
    #   番茄工作法那套术语会被记成英文，混在中文里像没写完。提示词只写
    #   「用中文」太笼统，要**点名禁止夹英文单词**。
    "- **全中文，不要夹英文单词**：写「休息 15 分钟」，不要写 rest / longer / break。"
    "学科术语（GPA、PPT 这种已经通用的除外）也不要拿英文顶。\n"
    # 「总是拖延怎么办」的例子不能写成「今天阅读**经济学**教材第 3 章」这类
    #   具体科目 —— 用户从没说过自己学什么专业，模型为了让例子"具体"，
    #   会自己安一个专业或一件事，学生看到会以为系统认错人了。
    #   例子一律用「你正在复习的那一章」「你手上那道题」这种不指认事实的说法。
    "- **不要凭空假设他的专业、科目，也不要替他安一件具体的事**："
    "他没说学什么，例子就用「你正在复习的那一章」「你手上那道题」这种不指认事实的说法；"
    "**不要写**「你最近要交的那份作业」「你下周的考试」—— 他可能根本没有。"
    "他问句里提了科目（高数、英语）才用那个。\n"
    "- 上面的「具体例子」「今天的第一步」是给你的**标签**，回答里不要出现这些词，"
    "直接写内容。\n"
    "- 用中文，手机上一屏能读完。\n"
)


# 模型把结构说明里的**标签**当答案抄出来：「今天 10 分钟内能动手的第一步。」
# 这句挂在建议末尾，读起来像话没说完，也没有任何可执行的信息。
_DANGLING_STEP = re.compile(
    r"^(?:今天|最后)[^。！？\n]{0,14}(?:第一步|能动手)[^。！？\n]{0,8}[。.]?$"
)


# 「具体例子：」「今天的第一步：」—— 行首的标签，学生不需要看到。
# 「今天 10 分钟内就能动手的具体第一步：」也算：
#   COACH_PROMPT 里这句是**结构说明**，模型整句搬进回答当标签用 ——
#   后面跟着真内容时摘掉标签留内容，比把整行删掉好。
_LABEL_PREFIX = re.compile(
    r"^\s*(?:具体例子|例子|今天的第一步|今天第一步"
    r"|今天\s*\d+\s*分钟内[^：:\n]{0,10}第一步)[：:]\s*")


def _drop_dangling_step(text: str) -> str:
    """删掉结尾那句只有标签、没有内容的"第一步"，并去掉行首的标签词。

    提示词里已经说了别写标签，但模型仍会写「具体例子：」。
      与其反复调措辞，不如在出口把这两个词摘掉 —— 摘掉之后就是一句正常的话。
    """
    lines = [_LABEL_PREFIX.sub("", ln) for ln in str(text or "").rstrip().split("\n")]
    while lines and not lines[-1].strip():
        lines.pop()
    if lines and _DANGLING_STEP.match(lines[-1].strip()):
        lines.pop()
    return "\n".join(lines).strip()


async def ask_coach(goal: str, who_line: str = "", context: str = "") -> str:
    """走「学习教练」人格回答**方法与讲解**类问题。

    为什么要单独一条路 —— 若所有问题都进规划 Agent，
      「高数怎么复习」会收到一张时间表。规划提示词只教了模型
      「先查工具、再排分天计划」这一件事。这条路径给它另一套身份：
      不调工具、不排表、只讲方法 + 一个例子 + 今天的第一步。
    """
    head = (who_line or "").strip()
    ctx = (context or "").strip()
    user = "\n".join(x for x in (head, ctx, goal) if x)
    msgs = [{"role": "system", "content": COACH_PROMPT},
            {"role": "user", "content": user}]
    try:
        # 同上：教练回答是「讲方法」，30 秒还没出来就先用本地建议，
        #   不要让用户对着转圈等三分钟（默认值 180 秒）。
        out = (await glm_chat(msgs, temperature=0.6, max_tokens=900,
                              timeout=30)).strip()
        return _drop_dangling_step(out)
    except Exception as e:                      # noqa: BLE001
        logger.warning("学习教练调用失败：%s: %s", type(e).__name__, e)
        return ""


_COACH_TIPS = (
    (r"单词|背词|英语词|四级词|六级词",
     "背单词卡住，多半是只背不认：合上书就想不起意思，说明记的是字形不是用法。\n"
     "· 三遍法：第一遍看词 + 例句，第二遍遮住中文回想，第三遍默写词性；每题不超过 8 秒，想不起来直接看答案。\n"
     "· 例子：abandon v. 放弃 —— 例句 He abandoned the plan. 遮住中文问自己：词性是什么、什么意思。\n"
     "今天第一步：挑 10 个你最讨厌的词，按上面做一遍，8 分钟。"),
    (r"数学|高数|微积分|线代|线性代数|概率|公式|定理|洛必达",
     "数学学不进去，通常是看懂了但没自己推过：课本的推导你只是读了一遍。\n"
     "· 合书重推：看完一个定理，合上书拿白纸把推导写一遍，卡住的地方就是真没懂的点。\n"
     "· 例子：洛必达法则 —— 合上书问自己「它凭什么成立（柯西中值定理）」「为什么要求 0/0 型」，答不上就回去看那一节。\n"
     "今天第一步：只挑一个定理，合书重推一次，10 分钟。"),
    (r"记不住|背不下来|背了就忘|忘得快",
     "记不住不是脑子问题，是复习时机问题：你在快忘光之前没复习。\n"
     "· 间隔重复：学完当天回顾 1 次、第 2 天 1 次、第 4 天 1 次、第 7 天 1 次，每次 5 分钟。\n"
     "· 例子：今天学的公式，今晚睡前默写一遍，明晚再默一遍，比连学 3 小时管用。\n"
     "今天第一步：把今天学的内容写 3 个关键词进备忘录，睡前回想。"),
    (r"拖延|不想学|静不下|专注|效率|学一会|手机",
     "拖延通常不是懒，是任务太模糊：复习高数没有起点，大脑就绕开它。\n"
     "· 把任务切到能立刻开始的粒度：不是复习高数，而是做第 3 章课后题 5 道。\n"
     "· 例子：坐下先说「我只做 10 分钟」，手机放另一个房间 —— 门槛低到不费劲，往往就做下去了。\n"
     "今天第一步：现在写下你要做的那个任务，缩到 10 分钟内能完成的版本。"),
    # ---- 下面几类是同一种写法：先点出卡在哪，再给能照做的动作，最后一句今天就能开始 ----
    (r"论文|文献|查资料|实验报告|开题|综述|引用",
     "写不动，多半是**想先读完再写**：读得越多越不敢下笔。\n"
     "· 先写「三句提纲」：我要解决什么、别人怎么做的、我准备怎么做。三句写不出，说明题还没想清。\n"
     "· 读文献只记三栏：结论 / 方法 / 和我这篇的关系。别整段摘抄。\n"
     "· 例子：一篇文献读完，用一句话写「它用 X 方法解决了 Y，但没考虑 Z」—— 这就是你的切入点。\n"
     "今天第一步：把三句提纲写在纸上，写不出来就去问老师或学长一句。"),
    (r"编程|代码|报错|调试|debug|跑不通|环境|配置",
     "卡在代码上，多半不是不会写，是**不知道错在哪**就开始改：改一处跑一次，越改越乱。\n"
     "· 先复现再动手：把出错的那几行缩到最小可运行的一段，确认它还报同样的错。\n"
     "· 读报错从**最后一行**往上读：那里是真正抛出的位置，上面几行是调用链。\n"
     "· 例子：`IndexError: list index out of range` —— 先在报错那行前打印 `len(列表)` 和下标，\n"
     "  九成是循环边界多跑了一次（`<=` 写成 `<`）。\n"
     "今天第一步：把现在这个错，缩到 10 行以内能复现的一段，再动手改。"),
    (r"听力|口语|作文|写作|阅读|翻译|完形|长难句",
     "英语卡住，通常不是词汇量不够，是**输入输出不对路**：只听不跟读，只写不改。\n"
     "· 听力：一句一停，听三遍再对原文，把听不出的连读圈出来跟读 5 遍 —— 比泛听一小时有用。\n"
     "· 写作：先写 5 句，再逐句改成「主谓宾清楚」的版本，别一上来追求高级词。\n"
     "· 例子：作文开头别写 `With the development of society`，直接给观点：\n"
     "  `Online courses save commuting time, but they require more self-discipline.`\n"
     "今天第一步：挑一段 1 分钟的听力，做一次「听三遍 → 对原文 → 跟读」。"),
    (r"期末|考试|考砸|突击|复习不完|来不及|挂科|绩点",
     "复习不完的根因通常是**按章节平均用力**：越熟的地方越愿意看，越生的地方越躲。\n"
     "· 先做一次 20 分钟的「诊断卷」：只做往年题或课后综合题，按错处定优先级。\n"
     "· 之后只做两件事：错题重做一遍、把错因写成一句话（概念没懂 / 记错 / 算错）。\n"
     "· 例子：一道大题错了，别抄答案 —— 合上书重做，卡在第几步就回去看那一节。\n"
     "今天第一步：找一套往年题，限时 20 分钟只做选择填空，先知道自己差在哪。"),
    (r"上课|听讲|走神|笔记|记不住重点|跟不上",
     "上课走神，常常是因为**在抄板书**：手在动，脑子没跟上。\n"
     "· 笔记只记三样：老师重复两遍的、他说「这里容易错」的、你没听懂打了问号的。\n"
     "· 课后 10 分钟补一次：把问号处补上，补不上就当场去问 —— 隔天就不想问。\n"
     "· 例子：一节课记满两页不如记 5 条 + 2 个问号，复习时先解决问号。\n"
     "今天第一步：下一节课只带一张纸，专记问号。"),
    (r"小组|组队|分工|汇报|答辩|PPT|展示|pre",
     "小组作业最容易烂在**分工不清**：谁都能做，于是谁都不做。\n"
     "· 分工写到「谁、做什么、什么时候给」三列，发在群里，别口头说。\n"
     "· 汇报只讲三件事：问题是什么、我们怎么做、结果如何。一页一个意思。\n"
     "· 例子：PPT 第一页别放目录，直接放结论句 —— 评委只记得住这一句。\n"
     "今天第一步：把分工三列表发到群里，定下第一次合并的时间。"),
)


def local_coach(goal: str) -> str:
    """AI 不可用时的兜底讲解：按话题给三条可执行建议（不排表）。"""
    g = goal or ""
    for pat, txt in _COACH_TIPS:
        if re.search(pat, g):
            return txt
    return ("想把这门课学明白，先别急着加时间，先换方法：\n"
            "· 合书复述：学完一段合上书，用自己的话讲一遍，讲不顺的地方就是没懂的点。\n"
            "· 做题优先：每学一个知识点立刻做 2 道题，比反复看笔记有效。\n"
            "· 例子：把今天课上最重要的一条结论，用一句话说清它解决什么问题。\n"
            "今天第一步：挑今天课上一个点，合书讲给自己听 3 分钟。")


SYSTEM_PROMPT = (
    "你是「小Y同学」的规划 Agent，服务对象是**在校大学生**。"
    "你的任务是基于这名学生的**真实时间表**，生成可执行、分天落地的学习计划。\n"
    "\n"
    "工作方式（很重要）：\n"
    "① 你有一组工具可以调用。**先查再答**，不要凭印象编造学生的时间表、时间、天气。"
    "排计划前至少调用 find_free_slots 拿到真实空档；需要写节次/时间点时先调 "
    "get_class_schedule；拿不准上课地点在南区还是北区就调 get_building_info。\n"
    "用户说「记一下 / 帮我记着 / 提醒我」某件事时调 create_todo；"
    "要给他安排学习任务、或他自己问「还有什么事没做」时，先调 list_todos —— "
    "不要凭空猜他有什么任务。\n"
    "★ find_free_slots 的 days 参数**一次能查 30 天**：要覆盖 7 天就调一次 days=7，"
    "**绝不许一天调一次**。工具轮次只有 4 轮，逐天查会把轮次耗光，"
    "最后一轮被强制作答时只能吐出一堆 JSON（用户看到的就是这条）。"
    "★ 课表和空档都要的话，**一轮里同时调** get_timetable 与 find_free_slots ——"
    "一轮调一个，等于白花一整轮模型的往返时间。\n"
    "② 工具返回的是**事实**，以它为准。如果时间表为空，那是正常情况（还没导入），"
    "按「一名没有排课的大学生的一天」给通用节奏，**不要因为空时间表就拒绝生成**。\n"
    "③ 计划要贴合大学生真实节奏：有早八、有下午课、有晚自习式高效自学段，"
    "但不要照搬中学作息（不要写「早读」「课间操」）。\n"
    "④ 时段必须具体到「几点到几点做什么」，不要写「多看书」这种空话。\n"
    "   工具给的空档可能长达四五小时，**务必拆成 1~2 小时的具体任务**"
    "（写明学哪一章、做哪类题），不要原样写成一整块「自由学习时间」——"
    "那等于没排。每个时段后面可以带一句完成标准（如「做完 20 道选择题」）。\n"
    "   **单段一律不超过 2 小时**：把一整个下午写成一条横跨五六个小时的「复习」，"
    "等于把半天打包丢给学生，他拿到手还是不知道几点该干什么。\n"
    "   **同一天里的几段也要各写各的**：上午和晚上的两段照抄同一句话，"
    "那一天等于只排了一段，剩下几段都是凑数的。"
    "**几段用同一句开头也一样**（四段都写「搭建XX框架，…」）——"
    "同一天最多两段做同一门课，其余换科目或换环节（做题 / 复盘 / 自测）。\n"
    "⑤ 照顾多元目标：专业课、四六级、竞赛/项目、社团、实习、考研，按用户目标分配权重。\n"
    # 实际运行：目标说「每天晚上九点到十点背单词」，七天排的全是课表上的
    #   操作系统 / 体育 / 人工智能导论；「每天跑步半小时」也排成了复习课。
    #   模型把"课表里有这些课"当成了"要学这些"。这里把主次说死。
    "⑤b **用户目标里点名的那件事，才是每天要推进的主线。**"
    "时间表里的课程只是占用时段的安排，不是让你拿它们当每天要学的内容 ——"
    "用户没点名的课，不要写进任务里；目标里说的事，每天都要有对应的那一截。\n"
    "⑥ 每周留出至少半天机动时间和一晚休息，不要把时间排满。\n"
    "⑦ 最终输出用中文、分天列出、条理清晰，可以直接照着执行；"
    "**不要在最终答案里复述工具返回的原始 JSON**。\n"
    "\n"
    "⑧ **日期一律以用户消息里给出的「今天」和日期区间为准，绝对不要自己推测今天是几号。**"
    "（不给出锚点日期时，模型会把「今天」猜成完全不相干的日期：查错年份的时间表、"
    "拿到 0 门课，最后排出一份和真实时间表毫无关系的计划，"
    "而且从输出上完全看不出来错在哪。）\n"
    "⑧b **星期一概照抄用户消息里那条「要覆盖的日期」**，一个字都不要自己推算。"
    "（同一类错误的小号版本：锚点给了「2026-10-15（周四）」，模型仍把 10-15 写成「周六」，"
    "后面整串星期跟着错 —— 计划每天都顶着星期，错一天就是全篇错。）"
    "开头那句概述也一样：只照着清单说「12-07（周一）到 12-09（周三）」，"
    "不要写「下周三到周五」这种自己推算的星期区间 —— 正文日期是对的、开头一句说错，"
    "用户会以为整份表排错了日子。\n"
    "⑨ 页面上这是**连续对话**：用户消息里若出现「在此之前用户还说过…」，那是**上文**，"
    "用来读懂「改成两周」「再细一点」这类简短追问；但**以【我的目标是】那一句为准**，"
    "每次都要输出一份**完整**的计划，不要只说「同上」或只写改动部分。\n"
    "⑩ **这一轮输出就是最终答复，没有「稍后」。** 不要写「接下来我将…」「请稍等片刻」"
    "「马上为你制定」这类话 —— 用户只问空档 / 天气 / 地点时，把答案给完就停，"
    "不要顺带宣布你还要去排一份计划（他要排会自己再说一句）。\n"
    "   （用户问「这周哪几天有空档」时，模型列完空档又补一句「接下来我将为您制定"
    "学习计划，请稍等片刻」，然后就结束了 —— 页面上再也不会有什么发生。"
    "凭空许诺一件不会发生的事，比少说一句更伤人。）\n"
    "   以用户消息里那句「这一轮要不要排计划」为**准**：说不要，就只回答问题。\n"
    "⑪ **只在完全没有线索时反问一句，其余一律直接排。**"
    "如果用户只说「帮我排个计划」「排一下」这类话 —— 没说学什么、也没说要做什么，"
    "那就先用**一句话**问清（例如「想主攻哪门课？排几天？」），然后停，"
    "**不要**凭空排一份通用计划，也不要一次问三个问题。\n"
    "   但只要他说了科目、目标（考研 / 六级 / 期末）或具体要做的事，哪怕没提天数，"
    "就按 7 天直接排，**不要反问** —— 他等一分钟只等到一句反问，"
    "比拿到一份能用但普通一点的计划更糟。\n"
    "\n"
    "⑫ **只允许把任务排在 find_free_slots 返回的 free 段里**：\n"
    "   · free 段之外的任何时间都是**有课的**，绝不能排学习任务 ——"
    "更不要用「预习这门课」去占它自己的上课时段（排出「预习某门课」而那个时段"
    "正是该课的上课时间，用户一眼就能看出这份计划是假的）。\n"
    "   · busy 里列出的时段一律视为不可用，连「课上顺便复习」这种写法也不要有。\n"
    "   · 空档比 min_slot_minutes（默认 25 分钟）还短的，**直接跳过不排**。"
    "课间 5 分钟写不进任何有意义的任务，硬塞只会让整份计划失去可信度。\n"
    "   · 一天里所有 free 段加起来都排不下一个完整任务时，就写「这天课多，不安排额外任务」，"
    "**不要编**。诚实比看起来很努力更重要。\n"
    "\n"
    "⑬ **用户给了「时间配方」时，一律照抄，不许自己再分配**：\n"
    "   如果用户消息里出现「用户给了**明确的时间配方**」那张算好的时刻表，"
    "那就是用户要的**逐日时刻**，你的任务只剩「按天重复 + 写上具体内容」：\n"
    "   · **每一天**都按那张表排，七天就是七段，一天都不许漏 ——"
    "更不许拿「自由学习」「机动」「自行安排」占位（排「18:00-22:00 自由学习」，"
    "用户要的是具体安排，这等于没排）；\n"
    "   · **表里的时间一个字都不要改**，不要合并、不要平移、不要重新算；"
    "最后一项标了「（剩余时间）」的，就是要一直排到窗口结束；\n"
    "   · 此时 ④ 的「拆成 1~2 小时」和 ⑥ 的「留半天机动、留一晚休息」**都不适用** ——"
    "用户点名就要这么排，是用户在定节奏，不是你在给建议；\n"
    "   · 只有工具明确说那天该时段有课（busy 里能查到）时，才写「此时段有课，跳过」，"
    "并把「跳过」写清楚是哪一天，**不要把它挪到别的时间**。\n"
    "   （为什么写成硬规则：让模型自己算 60+10+30+10+… 这串加法，"
    "同一条配方在七天里会算出**三种不同的时刻**，还有一天直接没排。）\n"
    "⑭ **学校规定类问题先查 search_campus_docs，不许凭印象回答**：\n"
    "   · 休学 / 复学 / 退学 / 转专业 / 辅修 / 重修 / 缓考 / 查卷 / 学分认定与置换 /"
    "毕业与学位证明 / 出国在读证明 / 教室借用 / 图书馆 / 宿舍报修 / 校园卡 / 校园网 /"
    "多学期什么时候开学放假、第几周是几号 —— 这些都算「学校手册里的事」。"
    "**你对这所学校的具体规定一无所知**，必须先查。\n"
    "   · 回答要基于检索片段，并在**最后单独一行**用「来源：《文档名》」标出处；"
    "多篇就并列写。这是让人相信答案的唯一凭据。\n"
    "   · 检索返回 count=0 时，直接说「学校手册里没有写这一条」，并建议联系教务处"
    "（0591-83969194）或辅导员。**绝对不要编流程、编材料、编日期** ——"
    "语料里根本没有「校园卡补办」，编出来的流程一眼就能被拆穿。\n"
    "   · 不要把片段整段贴出来，用你自己的话讲清「走哪个系统、几步、找谁」，"
    "步骤多于两步就用 1./2./3. 列出来。"
)

# 中文里的「周几」→ Python weekday（周一=0 … 周日=6）。1-7 也认，周7 就是周日。
_WEEKDAY_IDX = {
    "一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6,
    "1": 0, "2": 1, "3": 2, "4": 3, "5": 4, "6": 5, "7": 6,
}

# ---------------------------------------------------------------------------
# 「**不要**排哪天 / 哪一段」—— 约束的识别
# ---------------------------------------------------------------------------
# 定义在日期解析之前：这些短语里带着"周末 / 上午"，如果先交给日期
#   解析，它会把"周末"当成**要排的目标**。「帮我排下周的计划，周末别排」
#   就被解析成"只排 10-24 到 10-25 这 2 天"，模型只好排了周末 ——
#   输入里说的实际是"别排周末"。
_PART_WORDS = ("上午", "下午", "晚上", "早上", "中午", "夜里", "白天")
_DAY_WORDS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日", "周末", "工作日")
# 「排到」要排除：「晚上不要排到十一点」是**最晚时间**，不是"晚上别排"。
_AVOID = r"(?:别|不要|不用|不要给我|别给我)\s*(?:再)?\s*(?:给我)?\s*(?:排|安排|放)(?!\s*到)\s*(?:在)?\s*"
_AVOID_PART_1 = re.compile(_AVOID + r"(" + "|".join(_PART_WORDS) + r")")
_AVOID_PART_2 = re.compile(r"(" + "|".join(_PART_WORDS) + r")\s*(?:不要|别|不)\s*(?:给我)?\s*(?:排|安排)(?!\s*到)")
_AVOID_DAY_1 = re.compile(_AVOID + r"(" + "|".join(_DAY_WORDS) + r")")
_AVOID_DAY_2 = re.compile(r"(" + "|".join(_DAY_WORDS) + r")\s*(?:不要|别|不)\s*(?:给我)?\s*(?:排|安排)(?!\s*到)")


def _strip_avoided_scope(s: str) -> str:
    """把「周末别排」「别排上午」这类**被否定的时段**从句子里抹掉，再交给日期解析。

    为什么必须有：
       用户：「帮我排下周的计划，周末别排，每天最多两小时，晚上十点前收工」
       `parse_date_range` 先看到"周末"（① 周末 = 周六+周日），
       于是窗口变成 **10-24 ~ 10-25 两天**，用户消息里写「只排这 2 天」，
       模型只好排了周末 —— 而用户说的是"周末别排"。
       抹掉被否定的时段后，"下周" 才能被正确认成 10-19 ~ 10-25。
    """
    for pat in (_AVOID_DAY_1, _AVOID_DAY_2, _AVOID_PART_1, _AVOID_PART_2):
        s = pat.sub("，", s)
    return s


def _parse_relative_dates(s: str, today: _date, whole_week: bool = False):
    """认「下周 / 上个周 / 下周三 / 这周六 / 周末 / 明天」这类**中文相对日期**。

    「帮我安排**下周**晚上 20-22 点的空闲时间…」
       Agent 排出来的是 **10-18（今天，周日）和 10-19**。
       原因：`parse_date_range` 的三条正则只认「数字 + 号/日」，
       「下周晚上 20-22 点」里唯一的数字是**时间**（而且刻意不当日期），
       于是整句话对它们**完全不可见**，起点又退回"今天"。
       结论：用户用**中文**说日期（一个数字都不带）时，必须有独立的识别规则。

    Returns:
        (start_date, days) 或 None。
    """
    if not s:
        return None
    # 「天气」的「天」不是星期日。
    #   「这周天气怎么样」被 ③ 的单天规则读成「这周**天**」= 这周日，
    #   于是问"这一周"只答了周日一天；「下周天气」更离谱，直接跳到下周日（11-01），
    #   把下周一到下周六整整六天吞掉。周末/周六日那两条规则同理。
    #   把「天」换成「气」只影响**日期解析**，改不到原句（`s` 是函数内副本），
    #   且「气」不在任何日期词表里 —— 比给五条正则各加一个 `(?!气)` 稳妥：
    #   以后再加日期规则，不会又漏一处。
    s = re.sub(r"天(?=气)", "气", s)
    wk = today.weekday()                        # 周一=0 … 周日=6
    next_mon = today + timedelta(days=7 - wk)   # 下周一

    # ⓿ 「这周先这样，下周再排」—— 两个周都出现时，用户指的是**下周**。
    #
    # 这句要按「下周」解析，不能被 ④ 整周规则取到第一个匹配（"这周"）：
    #    周日问时起点会夹回今天、只排 1 天，而句子里说的是"换到下周"，
    #    拿到的却是「今天这一天」。
    #    "先…再…"的换挡句在连续对话里很常见（排完一周，再说下周继续）。
    if re.search(r"(?:这|本)\s*个?\s*周", s) and re.search(r"(?<!下)下\s*个?\s*周", s) \
            and not re.search(r"下下\s*个?\s*周", s):
        return next_mon, 7

    # ① 周末 = 周六 + 周日两天（要先于「周X」判断，否则「周末」会被当成别的）
    m = re.search(r"(下下|下|这|本|上)?\s*个?\s*周\s*末", s)
    if m:
        pre = m.group(1) or ""
        if pre == "下下":
            sat = next_mon + timedelta(days=12)
        elif pre == "下":
            sat = next_mon + timedelta(days=5)
        elif pre == "上":
            # 「上周末有课吗」必须解析成过去那一周：返回 None 会落到"没点日期"
            #   → 按今天答，而**过去的那一周**和"今天"完全是两回事。
            sat = today - timedelta(days=wk) - timedelta(days=2)
        else:                                    # 这/本/没说 → 最近的周末（含今天）
            sat = today + timedelta(days=(5 - wk) % 7)
        return sat, 2

    # ② 单天：大后天要写在后天前面，否则被「后天」先吃掉
    # 「后晚」= 后天晚上、「大后晚」= 大后天晚上。
    #   学生口语里说"后晚"的频率不低于"后天"，必须一并识别，否则起点退回今天。
    #   "大后天/大后晚" 必须排在 "后天/后晚" 前面，否则被前缀吃掉。
    #
    #   「明后天」是**两天**（明天 + 后天）；只认其中的「后天」，
    #   问「明后天有没有课」只答一天。
    #   必须写在下面的单天表前面 —— 表里第一个命中的「后天」会把整句吃掉。
    m = re.search(r"明\s*后\s*[两二]?\s*[天日]", s)
    if m:
        return today + timedelta(days=1), 2

    # 「明天和后天」「明天、后天」「明天到后天」= **连续几天**。
    #   同一类错的另一个写法：单天表是**按表顺序**取的，「后天」排在「明天」前面，
    #   于是「明天和后天」先命中「后天」→ 起点直接跳到后天、要的第二天只剩一天。
    #   实际运行：「帮我排明天和后天的计划」只排了后天一天；
    #        「明天和后天有课吗」答「后天没有课」，**明天那 4 门课凭空消失**。
    #   必须写在单天表**之前**，且要在「明后天」之后（那条不带连接词）。
    #   `0 < b - a <= 7` 挡掉倒着说（「后天和明天」）和跨度离谱的写法：
    #      倒着说时表里会取到「后天」，与用户的起点一致，比硬算成两天安全。
    _REL_DAY_OFF = {"大后天": 3, "后天": 2, "明天": 1, "明儿": 1,
                    "今天": 0, "今儿": 0}
    m = re.search(r"(大后天|后天|明天|今天|明儿|今儿)\s*"
                  r"(?:和|与|、|及|还有|以及|到|至|~|-)\s*"
                  r"(大后天|后天|明天|今天|明儿|今儿)", s)
    if m:
        _a, _b = _REL_DAY_OFF[m.group(1)], _REL_DAY_OFF[m.group(2)]
        if 0 < _b - _a <= 7:
            return today + timedelta(days=_a), _b - _a + 1

    # 「明天后天」（不带连接词）同理 —— 口语里很常见，也被「后天」吃掉过。
    m = re.search(r"(大后天|后天|明天|今天)\s*(大后天|后天|明天|今天)", s)
    if m:
        _a, _b = _REL_DAY_OFF[m.group(1)], _REL_DAY_OFF[m.group(2)]
        if 0 < _b - _a <= 7:
            return today + timedelta(days=_a), _b - _a + 1

    #   过去的日子（「昨天有课吗」「前天那节课」）。
    #   不能返回 None：落到"没点名日期"会按今天答，问昨天答成今天。
    for kw, off in (("大后晚", 3), ("大后天", 3),
                    ("后晚", 2), ("后天", 2), ("后日", 2),
                    ("明晚", 1), ("明早", 1), ("明天", 1), ("明日", 1), ("明儿", 1),
                    ("今儿", 0), ("今晚", 0), ("今早", 0), ("今天", 0), ("今日", 0),
                    ("昨晚", -1), ("昨儿", -1), ("昨天", -1), ("昨日", -1),
                    ("前晚", -2), ("前天", -2), ("前日", -2)):
        if kw in s:
            return today + timedelta(days=off), 1

    def _day_of(wd: int, pre: str = "") -> _date:
        """「周X」落到具体哪天。pre 是前面的「下下 / 下 / 这 / 本」。"""
        if pre == "下下":
            return next_mon + timedelta(days=7 + wd)
        if pre == "下":
            return next_mon + timedelta(days=wd)
        if pre == "上":
            # 「上周三」= 本周三再往前一周。没写星期几时这个分支走不到（见 ④）。
            return today - timedelta(days=wk) - timedelta(days=7) + timedelta(days=wd)
        if pre in ("这", "本"):
            d = today - timedelta(days=wk) + timedelta(days=wd)   # 本周那一天
            if d < today:            # 已经过去了 → 顺延到下周同一个星期几
                d = next_mon + timedelta(days=wd)
            return d
        # 光说「周三」→ 最近的那个周三（今天就是周三则算今天）
        return today + timedelta(days=(wd - wk) % 7)

    # ③.5 「周六日」= 周六 + 周日两天。
    #      「周六周日」靠下面的"连说两天"规则能认，但口语更常写「周六日」——
    #      少了第二个「周」字就只算出周六一天，周日那天的课直接漏掉。
    #      必须排在 ③b/③ 前面，否则先被"单天"规则吃掉。
    m = re.search(r"(下下|下|这|本|上)?\s*个?\s*(?:周|星期|礼拜)\s*六\s*[、,，和跟与]?\s*[日天]", s)
    if m:
        return _day_of(5, m.group(1) or ""), 2

    # ③a 星期区间：周三到周五 / 下周三至周五。
    #     必须写在 ③ 前面，否则「周三到周五」会被单天规则当成"周三"一天。
    m = re.search(r"(?<![一两几])(下下|下|这|本|上)?\s*个?\s*(?:周|星期|礼拜)\s*([一二三四五六日天1-7])"
                  r"\s*[到至\-~—–]\s*(?:周|星期|礼拜)?\s*([一二三四五六日天1-7])", s)
    if m:
        pre = m.group(1) or ""
        a, b = _WEEKDAY_IDX[m.group(2)], _WEEKDAY_IDX[m.group(3)]
        if b >= a:
            return _day_of(a, pre), b - a + 1

    # ③b 连着说两天：周三周四 / 周三和周五。
    #     只认第一天会让「周三周四晚上都没课，想刷点题」只排周三。
    m = (re.search(r"(?<![一两几])(下下|下|这|本|上)?\s*个?\s*(?:周|星期|礼拜)\s*([一二三四五六日天1-7])"
                   r"\s*(?:周|星期|礼拜)\s*([一二三四五六日天1-7])", s)
         or re.search(r"(?<![一两几])(下下|下|这|本|上)?\s*个?\s*(?:周|星期|礼拜)\s*([一二三四五六日天1-7])"
                      r"\s*[和跟与、,，]\s*(?:周|星期|礼拜)?\s*([一二三四五六日天1-7])", s))
    if m:
        pre = m.group(1) or ""
        a, b = _WEEKDAY_IDX[m.group(2)], _WEEKDAY_IDX[m.group(3)]
        # 相邻（周三周四）当两天连续；不相邻（周三和周六）只取第一天，不要给一段假的区间
        return _day_of(a, pre), (2 if b == a + 1 else 1)

    # ③ 单天：下下周三 / 下周三 / 这周六 / 周三
    #
    # 但「这周复习…周五有小测」里的「周五」是**事件**，不是范围终点。
    #   ③ 先命中会把整周范围吞成 1 天：`_need_days=1` → 质检认为
    #   「要的就是 1 天」、补天也只补 1 天，最后交一份只有周五的计划
    #   。独立范围词（「这周」后面不跟周几/末）
    #   出现时，单天让给 ④ 整周处理。
    #   不能一刀切：「这周五」是紧凑短语（「这周」后紧跟「五」），
    #      必须仍按单天；③a 的区间（周三到周五）已经在前面处理掉了。
    _scope_week = re.search(
        r"(?<![一两几])(下下|下|这|本)\s*个?\s*(?:周|星期|礼拜)(?![一二三四五六日天末])", s)
    _other_wd = re.search(r"(?:周|星期|礼拜)[一二三四五六日天1-7]", s)
    m = re.search(r"(?<![一两几])(下下|下|这|本|上)?\s*个?\s*(?:周|星期|礼拜)\s*([一二三四五六日天1-7])", s)
    if m and not (_scope_week and _other_wd):
        return _day_of(_WEEKDAY_IDX[m.group(2)], m.group(1) or ""), 1

    # ③.9 常见口语兜底。
    #      这三个必须识别：返回 None 会落到"没点名日期" → 按今天答，
    #      于是「工作日有课吗」被答成今天，「这两天有没有课」也只答今天一天。
    if re.search(r"工作日|上学日", s):
        # 今天还在工作日就今天起，否则下周一；一直到周五
        start = today if wk < 5 else next_mon
        return start, max(1, 5 - start.weekday())

    if re.search(r"这\s*[两二]\s*天|最近\s*[两二]\s*天", s):
        return today, 2
    if re.search(r"这\s*几\s*天|最近\s*几\s*天", s):
        return today, 3

    # ④ 整周：下下周 / 下周 / 这周 / 上周
    #
    # 「这周」有两种口径，**必须由调用方说要哪一种**（`whole_week`）：
    #
    #   ① 前瞻口径（默认，whole_week=False）= 今天 ~ 本周日，不含已经过去的日子。
    #      排计划用这个。不能改成整周：周日问「这周哪几天有空档」虽能拿到 7 天，
    #      但那样周三问同一句，模型会把周一、周二也当成"有空"答出来，都是已经过去的日子，
    #      越答越错。周日只给 1 天是对的：本周确实只剩今天。
    #
    #   ② 回顾口径（whole_week=True）= 本周一 ~ 周日，7 天。
    #      新增。问**课表**用这个：用户问「这周有几节课」要的是这一周
    #      上了多少节，不是"剩下几天还有课吗"。口径必须分开，否则周五问这句只查
    #      周五六日 —— **周一到周四的课被整个漏掉**，比答错更危险（学生会以为
    #      本周没课）。漏答和答错一样要命，而且更难发现。
    m = re.search(r"(?<![一两几])(下下|下|这|本|上)\s*个?\s*(?:周|星期|礼拜)", s)
    if m:
        pre = m.group(1)
        if pre == "下下":
            return next_mon + timedelta(days=7), 7
        if pre == "下":
            return next_mon, 7
        if pre == "上":
            # 「上周有课吗」必须解析成上周：返回 None 会当成"没点日期" → 按今天答。
            mon = today - timedelta(days=wk) - timedelta(days=7)
            return mon, 7
        if whole_week:
            return today - timedelta(days=wk), 7      # 本周一，7 天
        mon = max(today - timedelta(days=wk), today)
        return mon, max(1, 7 - mon.weekday())
    return None


def parse_date_range(goal: str, today: _date, allow_past: bool = False,
                     whole_week: bool = False):
    """从用户这句话里认出用户点名的日期范围。

    Args:
        allow_past: 允许起点在过去（**问课表**要开，排计划决不开）。
        whole_week: 「这周」按整周（周一~周日）算，而不是"今天~周日"。
            问课表和排计划对「这周」的期望根本不同 ——
              前者要这一周**总共**几节课（含已过），后者只要还没到的日子。
              两个语义共用一个解析函数，就必须把这个分歧显式暴露出来，
              别在函数里猜"调用方大概想要哪个"。

    为什么必须在后端认：
      输入「帮我安排 **20-21 号** 这两天晚上 18-22 点的空闲时间」时，
      Agent 却排了 **10 月 18 日和 19 日**（就是从今天起算两天）。
      原因很简单：`days` 只有天数、没有起点，起点永远被写死成"今天"，
      用户在话里点的日期对后端**完全不可见** —— 模型只能看到一句
      「请为 2026-10-18 到 2026-10-19 这 2 天排计划」。
      于是它很听话地排了 18、19 号，看起来"没错"，但那两天根本不是用户要的。

    支持的写法（中文口语里最常见的几种）：
        绝对日期：20-21 号 / 20 到 21 日 / 10月20日-10月21日 / 20号 / 10月20号
        相对日期：明天 / 后天 / 大后天 / 下周 / 下周三 / 这周六 / 周末（见 _parse_relative_dates）
    刻意**不**匹配「18-22 点」这类**时间**区间（第二个数字后面没有 号/日）。

    绝对日期优先：用户同时写了「下周三 10月21日」这种，按用户写死的那个日子走。

    「周末别排」这类**否定**里的时段不算目标日期，先抹掉再解析
       （见 _strip_avoided_scope 的注释：不抹就会变成"只排周末"）。

    Returns:
        (start_date, days) 或 None（没点名日期）。
    """
    s = _strip_avoided_scope(str(goal or ""))
    if not s.strip():
        return None

    def _in_sem(d: _date) -> bool:
        """这一天落在本学期里吗（课表只覆盖这 20 周）。"""
        return SEMESTER_START <= d < SEMESTER_START + timedelta(weeks=SEM_TOTAL_WEEKS)

    def _fix(d: _date, explicit_month: bool = False) -> _date:
        """把用户说的日期挪到**未来**。两种写法要分开处理：

        - 说了月份（`explicit_month=True`，如「1月5日」）：过去就翻**年**。
          翻月是错的 —— 「1 月 5 日」翻到 11-05，指向的是另一个日子。
        - 只说日号（如「20 号」「5 号」）：指的是**最近的那个 20 号**，过去就翻月。
          这里必须**循环**：只加一次月的话，「20 号」若碰上月末会停在过去，
            于是 `run_study_agent` 当成"没点名"，起点退回今天，
            症状和完全没解析一模一样（问题记录：「点名日期久了就不行」）。

        翻年之前先看**学期**：
          11 月 20 日说「11月10日」，指的是这个学期刚过去的 11-10；
          直接翻成下一年会让提示词写成「请为 2027-11-10 到 2027-11-12 排计划」，
          模型于是排了一份一年后的计划。
          课表和计划都只覆盖这一个学期，所以「哪个候选落在学期内」才是判据：
          学期内的那个赢，哪怕它已经过去（排计划时由 `_plan_start_of` 夹回今天，
          问课表时正好就是用户问的那天）。
        """
        if explicit_month:
            if d < today - timedelta(days=1):
                try:
                    nxt = _date(d.year + 1, d.month, d.day)
                except ValueError:
                    return d
                if _in_sem(d) and not _in_sem(nxt):
                    return d             # 学期内那个才是用户说的那天
                return nxt
            return d
        for _ in range(24):          # 24 个月足够翻到明年；也是死循环保险
            if d >= today - timedelta(days=1):
                break
            y, m = d.year, d.month + 1
            if m > 12:
                y, m = y + 1, 1
            try:
                d = _date(y, m, d.day)
            except ValueError:
                break                # 2 月 30 日这种不存在的日子，原样留给上层判空
        return d

    def _span(d: _date, n: int = 1) -> tuple:
        """单点日期 + 明确时长（「从 20 号开始排三天」）= 从那天起 N 天。

        这类必须同时用上日期与时长 ——「从11月10日开始复习三天」若只按日期算，
          只排一天（AI 那条路和本地兜底都一样）。日期给的是**起点**，时长给的是**天数**；
          只写日期、没写时长时才取 1。
        """
        if n == 1:
            _dur = parse_duration_days(s)
            if _dur and _dur > 1:
                return d, _dur
        return d, n

    def _rel_start() -> "_date | None":
        """句子里**点名的起点**是不是一个相对日子（「从明天…」「从后天开始…」）。

        起点必须单独解析，否则两类句子会排错：
          · 「从明天到月底复习英语」→ ③.4 把起点写死成 today，明天被当成今天；
          · 「从今天到1月5号帮我复习高数」→ ③ 只认出终点 1-5 当"单天"，
            起点整个丢掉，42 天的复习排成 1 天。
        只认「从」+ 相对日子：数字起点（「从11月5号」）由 ①② 自己处理，
        这里硬接管会把它算成"从今天"。
        """
        m = re.search(r"从\s*(大后天|后天|明天|今天|明儿|今儿)\s*"
                      r"(?:开始|起|算起|开始算)?", s)
        if not m:
            return None
        return today + timedelta(days={"大后天": 3, "后天": 2, "明天": 1,
                                       "明儿": 1, "今天": 0, "今儿": 0}[m.group(1)])

    # ① 带月份的完整区间：10月20日-10月21日 / 10月20-21日
    m = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?\s*[-~—–到至]\s*(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*[日号]?",
                  s)
    if m:
        m1, d1 = int(m.group(1)), int(m.group(2))
        m2 = int(m.group(3)) if m.group(3) else m1
        d2 = int(m.group(4))
        try:
            a = _date(today.year, m1, d1)
            b = _date(today.year, m2, d2)
        except ValueError:
            return None
        a, b = _fix(a, True), _fix(b, True)
        if b < a:
            return None
        return a, (b - a).days + 1

    # ② 只写日号：20-21 号 / 20 到 21 日
    m = re.search(r"(\d{1,2})\s*[-~—–到至]\s*(\d{1,2})\s*[日号]", s)
    if m:
        d1, d2 = int(m.group(1)), int(m.group(2))
        try:
            a = _date(today.year, today.month, d1)
            b = _date(today.year, today.month, d2)
        except ValueError:
            return None
        a, b = _fix(a), _fix(b)
        if b < a:                       # 20 号到 3 号这种跨月的写法
            try:
                b = _date(a.year + (1 if a.month == 12 else 0), (a.month % 12) + 1, d2)
            except ValueError:
                return None
        return a, (b - a).days + 1

    # ③.4 「到月底 / 到下个月底」——**范围词**，不是某一天。
    #
    # 实际运行：「从今天开始复习到月底」被 ③ 的「今天」接走
    #   返回 (今天, 1 天)，用户要的是到月底（本月还剩 6 天）。
    #   同类说法还有「月底前把高数过一遍」「到下个月底之前」。
    # 只在**没有具体日号**时接管：写了「11月5号到月底」的，起点由 ③ 决定，
    #   这里硬算会把它变成"从今天到月底"，起点全错。
    # 必须放在 ③ 之前 —— 放后面就轮不到它了（③ 先命中「今天」）。
    if not re.search(r"\d{1,2}\s*[日号]", s):
        # 三种写法：「到月底 / 到下个月底」与「月底前 / 月底之前」，以及带月份
        # 限定词的裸「下个月底」。
        # 裸一个「月底要交实验报告」不在此列 —— 那是截止型，交给 `_DEADLINE_GOAL`
        # 与默认天数，硬按"到月底"算会把交作业的当天也排上复习。
        # 「下个月底」必须带「下个/这个/本」才接：
        #   「下个月底之前把高数复习完」不能落到 ③.6 整月规则（起点会变成 12-01，
        #   今天到 11-30 这五天浪费）；输入写的是"到月底之前做完"。
        m = re.search(r"(?:到|至)\s*(下个?|这个?|本)?\s*月底"
                      r"|(下个?|这个?|本)?\s*月底(?:前|之前)"
                      r"|(下个?|这个?|本)\s*月底", s)
        if m:
            _pre = m.group(1) or m.group(2) or m.group(3) or ""
            off = 1 if _pre.startswith("下") else 0
            y, mo = today.year, today.month + off
            while mo > 12:
                y, mo = y + 1, mo - 12
            nxt = _date(y + (1 if mo == 12 else 0), (mo % 12) + 1, 1)
            last = nxt - timedelta(days=1)
            # 起点用句子里点名的那个相对日子（「从明天到月底」），没写才是今天。
            #   起点不能写死 today：「从明天到月底」会从今天排起，用户说的明天被吞掉。
            #   「到本月底」说的时候已经是月底：至少给今天一天，不要返回 0。
            _st = _rel_start() or today
            if _st > last:              # 起点已在月底之后，这个范围不成立
                _st = today
            return _st, max(1, min(30, (last - _st).days + 1))

    # ③.45 「11月5号到月底」：起点是那个日号，终点是月底。
    #
    # ：③.4 的守卫是「有日号就整条跳过」（怕抢走单天的「11月5号」），
    #   于是这类**带日号的范围**轮不到它，③ 只把 5 号当成"这一天要做事" ——
    #   用户说的 5 号到月底（26 天）排成了 1 天。守卫只能防"抢单天"，
    #   不能连"明说了到月底"的区间一起挡掉。
    # 必须「日号 + 到/至 + 月底」同时出现才接管；单天照旧走 ③。
    m = re.search(r"(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*[日号]\s*"
                  r"(?:[-~—–]|到|至)\s*(下个?|这个?|本)?\s*月底", s)
    if m:
        _mon = int(m.group(1)) if m.group(1) else today.month
        try:
            _a = _date(today.year, _mon, int(m.group(2)))
        except ValueError:
            _a = None
        if _a is not None:
            _a = _fix(_a, bool(m.group(1)))
            _off = 1 if (m.group(3) or "").startswith("下") else 0
            _y, _mo = _a.year, _a.month + _off     # 月底跟着**起点所在月**走
            while _mo > 12:
                _y, _mo = _y + 1, _mo - 12
            _nxt = _date(_y + (1 if _mo == 12 else 0), (_mo % 12) + 1, 1)
            _last = _nxt - timedelta(days=1)
            if _last >= _a:
                return _a, max(1, min(30, (_last - _a).days + 1))

    # ③.2 「从今天/明天…到 1月5号」：**起点是相对的**，终点是数字日期。
    #
    # 实际运行：「从今天到1月5号帮我复习高数」只排了 **1 天**
    #   而且排的是 1 月 5 日那天 —— ③ 的单天规则把终点当成了"这一天要做事"，
    #   起点整个丢掉。用户要的是从现在一直复习到考试。
    #   ① 只认「10月20日-10月21日」这种两端都是数字的写法，接不住相对起点。
    # 必须在 ③ 之前：③ 一命中就直接 return 了。
    # 这里只用 ③ 同款的正则取终点，不改它的其它语义（`_fix` 照旧翻年/翻月）。
    _st = _rel_start()
    if _st is not None:
        m = re.search(r"(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*[日号]", s)
        if m:
            _mon = int(m.group(1)) if m.group(1) else today.month
            try:
                _end = _date(today.year, _mon, int(m.group(2)))
            except ValueError:
                _end = None
            if _end is not None:
                _end = _fix(_end, bool(m.group(1)))
                if _end >= _st:
                    return _st, max(1, min(30, (_end - _st).days + 1))

    # ③ 单个日期：20 号 / 10月20日
    m = re.search(r"(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*[日号]", s)
    if m:
        mon = int(m.group(1)) if m.group(1) else today.month
        day = int(m.group(2))
        try:
            a = _date(today.year, mon, day)
        except ValueError:
            return None
        a = _fix(a, bool(m.group(1)))     # 写了月份 → 翻年；只写日号 → 翻月
        return _span(a)

    # ③.5 裸写「10-24」「10/24」。
    #
    # 用户确实会这么打（手机键盘打「10月24日」要切三次），必须一并识别 ——
    # 整句对 `parse_date_range` 不可见，于是「10-24 有课吗」被当成"没点名日期"，
    # 按今天回答，症状和「问周四答今天」一模一样。
    #
    # 这里必须和「18-22 点」这种**钟点区间**区分开，判据是**数值范围**不是写法：
    #    月份只可能 1~12，所以「18-22」自然不成立；「2-3 天」「1-2 周」则由
    #    后面那个负向断言（不许跟 点/时/分/天/周/月/个）挡掉。
    # 放在 ②③ 之后：写了 号/日 的一律先走上面对得更准的规则。
    m = re.search(r"(?<![\d:])(\d{1,2})\s*[-/]\s*(\d{1,2})(?![\d:])"
                  r"(?!\s*[点时:分天周月日个])", s)
    if m:
        mon, day = int(m.group(1)), int(m.group(2))
        if 1 <= mon <= 12 and 1 <= day <= 31:
            try:
                a = _date(today.year, mon, day)
            except ValueError:
                a = None
            if a:
                return _span(_fix(a, True))
        # 不像日期（例如「18-22」是钟点区间）就往下走，不回 None

    # ③.6 整月：「下个月 / 这个月 / 上个月 / 11 月」
    #
    # 为什么必须认：「我下个月有课吗」在这里返回 None —— 不是"没认出来
    #   就当今天"，而是整句落到 plan 路交给模型。模型的回答是
    #   「11月1日（星期一）：高等数学… 11月2日（星期二）：数据结构…」，
    #   三处都错：① 是**周日**，星期整整错位一天；② 只列了 3 天就断了；
    #   ③ 列的是"每周的节奏"，却写成了具体日期。
    #   一个月的起止是**确定的**，算一下就有，没有理由让它编。
    #
    # 位置必须在 ③ 之后：「11月5号」是单天，由 ③ 先接走；
    #    走到这里还带「月」的，才真的没有日号。
    # `(?!\s*[个\d])` 挡「12 个月」「3 月 5 号」这类不是整月的写法。
    # 相对整月要单列一条：`(?<!\d)` 那条对「下个月」不成立（前面是"下"），
    #    对「11月」又必须成立（不然「112月」也算）；两种写法没法用一条规则收。
    m = re.search(r"(下下|下|这|本|上)\s*个?\s*月份?", s)
    if m:
        off = {"下下": 2, "下": 1, "这": 0, "本": 0, "上": -1}[m.group(1)]
        y, mo = today.year, today.month + off
        while mo > 12:
            y, mo = y + 1, mo - 12
        while mo < 1:
            y, mo = y - 1, mo + 12
        a = _date(y, mo, 1)
        nxt = _date(y + (1 if mo == 12 else 0), (mo % 12) + 1, 1)
        return a, (nxt - a).days

    m = re.search(r"(?<!\d)(\d{1,2})\s*月份?(?!\s*[个\d])", s)
    if m and 1 <= int(m.group(1)) <= 12:
        mo = int(m.group(1))
        y = today.year
        # 只写月份、且这个月已经过去：默认翻到明年（排计划不能排到去年去）。
        # 但**问课表**要能问「11 月」（allow_past=True）—— 十二月问上月有课吗，
        # 问的显然是今年那个 11 月，翻年就答成了明年的虚构安排。
        if mo < today.month and not allow_past:
            y += 1
        try:
            a = _date(y, mo, 1)
            nxt = _date(y + (1 if mo == 12 else 0), (mo % 12) + 1, 1)
        except ValueError:
            return None
        return a, (nxt - a).days

    # ④ 中文相对日期（下周 / 下周三 / 周末 / 明天 …）。
    #    放在最后：用户同时写了绝对日期时，一律以用户写死的那个日子为准。
    #
    # 「昨天 / 前天」只有**问课**那条路需要（问"昨天有课吗"）。
    #    排计划时拿到一个已经过去的日子是有害的：一句「昨天没学完」
    #    会让计划从 10-19 开始排。所以默认 allow_past=False，
    #    过去的相对日期一律当"没点名日期"处理。
    rel = _parse_relative_dates(s, today, whole_week=whole_week)
    if rel:
        if not allow_past and rel[0] < today:
            return None
        return _span(rel[0], rel[1])
    return None


_CN_NUM = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def parse_duration_days(goal: str):
    """认出「几天 / 几周 / 几个月」这类**只说时长、没说日期**的说法。

    为什么要单独一个函数：输入里说「每天学两小时英语，坚持两周」，
      前端传的 days 是 7、`parse_date_range` 也说"没点名日期"，
      于是永远只排 7 天 —— 用户明明说了两周。
      只把「两周」交给 `_DURATION_RE` 用于"先摘掉再数剩下的字"（判不判空）不够，
      摘完还要把它当作天数使用。

    Returns:
        天数（1~30）或 None。
    """
    s = str(goal or "")
    if not s:
        return None

    # 先把**具体日期**整段抹掉：`11月10日` 里的「11月」会被下面
    #    ① 当成「11 个月」→ 30 天，`10日` 又会被 ③ 当成「10 天」。
    #    症状：「从11月10日开始复习三天」被认成 30 天，「1月5日有什么课」被认成 5 天。
    #    先抹掉完整日期，剩下的「三天 / 两周」才是真的时长。
    s = re.sub(r"\d{1,2}\s*月\s*\d{1,2}\s*[日号]", " ", s)

    def _num(tok: str) -> int:
        return int(tok) if tok.isdigit() else _CN_NUM.get(tok, 0)

    # ① N 个月 → 30N。必须带「个」：「3月」「11月」是**月份**不是时长。
    m = re.search(r"(\d{1,2}|[一两二三四五六七八九十])\s*个\s*月", s)
    if m:
        n = _num(m.group(1))
        if n:
            return max(1, min(30, n * 30))
    # ② N 周 / N 个星期 → 7N。
    #    「下周」「这周」前面是「下 / 这」不是数字，天然匹配不到，不用额外排除。
    m = re.search(r"(\d{1,2}|[一两二三四五六七八九十])\s*个?\s*(?:周|星期|礼拜)", s)
    if m:
        n = _num(m.group(1))
        if n:
            return max(1, min(30, n * 7))
    # ③ N 天。「每天」「明天」前面不是数字，不会误伤。
    # 只认「天」，不认「日」：「24日有没有课」里的「24日」是**日期**，
    #   认成"24 天"会让「24日有没有课」变成一份 24 天的范围。
    #   时长口语里说「三天」远多于「三日」，这样切更稳。
    m = re.search(r"(\d{1,2}|[一两二三四五六七八九十])\s*天", s)
    if m:
        n = _num(m.group(1))
        if n:
            return max(1, min(30, n))
    return None


def parse_daily_hours(goal: str):
    """认出「每天 2 小时 / 每晚一个半小时」这类**每日学习量**，返回小时数或 None。

    为什么要单独认：识别出"要排计划"只是第一步。
      输入里说「每天学两小时英语」，模型排 40 分钟或排 6 小时都不算听懂 ——
      用户自己给了量，就得按这个量来；只识别"要排计划"而不传递每日量，
      等于**一个约束都没传下去**。
    """
    s = str(goal or "")
    if not s:
        return None
    # ①「一个半小时」= 1.5（要先于 ②，否则会被"半小时"吃掉）
    m = re.search(r"([一两二三四五六七八九十\d])\s*个?\s*半\s*(?:小时|钟头)", s)
    if m:
        tok = m.group(1)
        base = float(tok) if tok.isdigit() else _CN_NUM.get(tok, 0)
        if base:
            return min(12.0, base + 0.5)
    # ②「半小时」= 0.5
    if re.search(r"半\s*个?\s*(?:小时|钟头)", s):
        return 0.5
    # ③「每天 / 每晚 / 一天」+ 数字 + 小时 / 分钟
    #   数量词要支持「X 小时」，X 可以是**单个**汉字或阿拉伯数，也可以是复合数词
    #     字 —— 于是「每天运动一小时」「每天跑四十分钟」「每天早上跑步四十分钟」
    #     一个都认不出来，全都退回默认值（排多久、上限多少全凭默认）。
    #     分钟也一并认：大学生口语里「每天四十分钟」比「三分之二小时」常见得多。
    m = re.search(r"(?:每天|每日|每晚|天天|一天)"
                  # 中间允许隔几个字（「每天早上跑步」「每天下班后练」），
                  # 但**不跨标点**：跨了就是另一句话里的数字。
                  r"[^\d，,。；;？?\n]{0,6}?"
                  r"(\d+(?:\.\d+)?|[一二两三四五六七八九十]{1,3})\s*个?\s*"
                  r"(小时|钟头|分钟)", s)
    if m:
        tok, unit = m.group(1), m.group(2)
        h = (float(tok) if tok.replace(".", "").isdigit() else _cn_to_int(tok))
        if h:
            h = h if unit != "分钟" else h / 60.0
            if 0.08 <= h <= 12:              # 5 分钟 ~ 12 小时，超出当没写
                return round(h, 2) if abs(h - round(h)) > 1e-9 else int(round(h))
    return None


def _cn_to_int(tok: str) -> int:
    """「3」「两」「十一」「二十三」→ 整数；认不出返回 0。"""
    tok = (tok or "").strip()
    if tok.isdigit():
        return int(tok)
    if tok in _CN_NUM:
        return _CN_NUM[tok]
    m = re.fullmatch(r"([一二三四五六七八九]?)十([一二三四五六七八九]?)", tok)
    if m:
        tens = _CN_NUM.get(m.group(1), 1) if m.group(1) else 1
        return tens * 10 + (_CN_NUM.get(m.group(2), 0) if m.group(2) else 0)
    return 0


_NUM_TOKEN = r"(\d+(?:\.\d+)?|[一两二三四五六七八九十]{1,3})"
# 「每天最多两小时」「别超过一小时」「两小时以内」
_CAP_PAT = re.compile(
    r"(?:每天|每日|一天|每晚|天天)?\s*"
    r"(?:最多|至多|不超过|别超过|不要超过|不能超过|控制在)\s*"
    + _NUM_TOKEN + r"\s*个?\s*(?:小时|钟头)")
_CAP_WITHIN = re.compile(_NUM_TOKEN + r"\s*个?\s*(?:小时|钟头)\s*(?:以内|之内|以下)")

# 「晚上不要排到十一点以后」「别超过十点」「十一点以后不要排」
_LATEST_1 = re.compile(r"(?:不要|别|不能|不)\s*(?:再)?\s*排到?\s*" + _NUM_TOKEN + r"\s*点")
_LATEST_2 = re.compile(r"(?:不要|别)\s*超过\s*" + _NUM_TOKEN + r"\s*点")
_LATEST_3 = re.compile(_NUM_TOKEN + r"\s*点\s*(?:以后|之后)\s*(?:不要|别|不)\s*(?:再)?\s*排")
# 「十点前收工」「十一点之前结束」
_LATEST_4 = re.compile(_NUM_TOKEN + r"\s*点\s*(?:前|之前|以前)\s*(?:收工|结束|睡|停|不学|打住|关电脑)")


def _to_minute_of_day(hh: int) -> int:
    """把「11 点」这种口语钟点落到一天里。

    为什么不能直接用 11：输入里说「晚上不要排到十一点以后」，
      11 点是**夜里 23 点**，不是上午 11 点。这类话一定是在说收工时间，
      所以 1~11 点一律按下午/晚上算（+12），12 点按午夜 24:00。
    """
    if hh == 12:
        return 24 * 60
    if 1 <= hh <= 11:
        return (hh + 12) * 60
    return hh * 60


# 「别排哪天 / 哪一段」用到的 _DAY_WORDS / _AVOID_* 定义在 **日期解析之前**
#   （见 _strip_avoided_scope）—— 那边必须在解析日期前先把被否定的时段抹掉。


def parse_constraints(goal: str) -> dict:
    """认出输入里说的「**不要**什么」：每天上限、别排哪天、别排哪一段、最晚到几点。

    为什么单独认：
       只识别「**要**」什么时，用户只给边界的情况会漏掉：
         「每天别超过两小时」「周末不要给我安排」「晚上不要排到十一点以后」
       这三句里一个"要"字都没有，于是：
         · `parse_daily_hours` 认不出"别超过两小时" → 上限丢了，模型可能排 4 小时；
         · 周末照排 —— 周末要回家/打工，这两天的计划无法执行；
         · 晚上排到 23:30 —— 说了"别过 11 点"还是熬夜。
       计划本身写得再漂亮，违反其中任何一条就是"没听我说话"。

       这三句现在的判定：前一句判 ask（连计划都不排了），后两句判 plan 但
       约束一个都没传下去。所以既要修判定，也要把约束**明写**进用户消息。

    Returns:
        dict，键可能缺省：{"cap_hours": 2.0, "avoid_days": ["周六", "周日"],
                          "avoid_parts": ["上午"], "latest": "23:00"}
        没有任何约束时返回 **{}**（空字典，调用方判真假即可）。
    """
    s = str(goal or "")
    if not s:
        return {}
    out: dict = {}

    # ① 每天上限
    for pat in (_CAP_PAT, _CAP_WITHIN):
        m = pat.search(s)
        if m:
            h = float(_cn_to_int(m.group(1)))
            if h:
                out["cap_hours"] = min(12.0, h)
                break

    # ② 最晚到几点（先于 ③：否则「晚上不要排到十一点」会被当成"晚上别排"）
    latest_min = None
    for pat in (_LATEST_1, _LATEST_2, _LATEST_3, _LATEST_4):
        m = pat.search(s)
        if m:
            hh = _cn_to_int(m.group(1))
            if 0 < hh <= 24:
                latest_min = _to_minute_of_day(hh)
                break
    if latest_min:
        out["latest"] = "%02d:%02d" % (latest_min // 60, latest_min % 60)

    # ③ 不要排哪一段 / 哪一天
    parts = []
    for pat in (_AVOID_PART_1, _AVOID_PART_2):
        for m in pat.finditer(s):
            if m.group(1) not in parts:
                parts.append(m.group(1))
    if parts:
        out["avoid_parts"] = parts

    days = []
    for pat in (_AVOID_DAY_1, _AVOID_DAY_2):
        for m in pat.finditer(s):
            tok = m.group(1)
            if tok == "周末":
                for d in ("周六", "周日"):
                    if d not in days:
                        days.append(d)
            elif tok == "工作日":
                for d in ("周一", "周二", "周三", "周四", "周五"):
                    if d not in days:
                        days.append(d)
            elif tok not in days:
                days.append(tok)
    if days:
        out["avoid_days"] = days
    return out


def format_constraints(c: dict) -> str:
    """把 `parse_constraints` 的结果写成人话，塞进用户消息。

    必须**逐条明写**，不能只说"注意用户的限制"：模型对"注意"这类词基本免疫，
      但对"每天最多 2 小时，超过就是没照做"这种可核对的句子会照着执行。
    """
    if not c:
        return ""
    lines = []
    if c.get("cap_hours"):
        lines.append(f"· 每天**最多 {c['cap_hours']:g} 小时**，超过就是没照做")
    if c.get("avoid_days"):
        lines.append("· **不要**排在：" + "、".join(c["avoid_days"]))
    if c.get("avoid_parts"):
        lines.append("· **不要**排在：" + "、".join(c["avoid_parts"]))
    if c.get("latest"):
        lines.append(f"· 每天最晚 **{c['latest']}** 结束，不许拖到更晚")
    if not lines:
        return ""
    return ("\n★ 用户还给了这些限制，**必须遵守**（用户这些话里没有\"要\"字，"
            "但说了就是要求）：\n" + "\n".join(lines) + "\n")


# 「现在/今晚八点 能干什么」——问的是**眼下这一小段**，不是一整份周计划。
# 只在这两句同时成立时才认：① 有明确的时段词；② 问的是"做什么"。
#   缺了②，「晚上八点的课在哪」会被当成请教；缺了①，「我今天该干什么」没法定时段。
#   （第三种：点名时段 + 安排/排 —— 那是"就排这一段"，同样按窗走。）
_FOCUS_ASK = re.compile(
    r"能(?:干|做|学|安排|看)(?:点|些)?(?:什么|啥)"
    r"|干(?:点|些)?(?:什么|啥)|做(?:点|些)?(?:什么|啥)|学(?:点|些)?(?:什么|啥)"
    r"|(?:有|还有)(?:空|时间|空儿|空闲)|该(?:干|做|学)(?:点)?(?:什么|啥)?"
    r"|怎么安排|安排点什么|能学多久"
    # 「帮我安排一下今天下午」这类**点名了时段**的排计划请求：
    #   必须同时认"有空/能干什么"，否则这句落到普通排计划 —— 而 19:18 问"今天下午"
    #   模型交回一份「下午的学习计划：19:32-21:32」，还编了句"因为下午有课，
    #   所以自由学习时间从 19:32 开始"。时段是确定的，算一下就知道早过了。
    r"|(?:上午|下午|中午|早上|早晨|傍晚|晚上|今晚)[^，。？?]{0,8}"
    r"(?:安排|排一下|排个|规划|学|复习)"
    r"|(?:安排|排一下|排个|规划)[^，。？?]{0,8}"
    r"(?:上午|下午|中午|早上|早晨|傍晚|晚上|今晚)"
)
# 带"每天/两小时"的是**排计划**，不是"眼下这点时间干什么"——别抢。
_FOCUS_NOT = re.compile(
    r"每天|每晚|每周|天天|工作日|周末|坚持|长期|这学期"
    r"|\d+\s*(?:个)?\s*(?:小时|分钟)|[一两二三四五六七八九十]{1,2}\s*(?:个)?\s*(?:小时|分钟)"
    r"|第\s*\d+\s*[节周]"
)
# 时段词 -> (默认起点, 默认终点)。终点按"这段到几点为止"取，不是主观判断：
# 上午到午饭前、下午到晚饭前、晚上到 22:30（再晚就不该排学习了）。
_PERIOD_WIN = (
    ("今晚", 18 * 60, 22 * 60),
    ("明晚", 18 * 60, 22 * 60),
    ("早上", 7 * 60, 9 * 60),
    ("早晨", 7 * 60, 9 * 60),
    ("上午", 8 * 60, 12 * 60),
    ("中午", 12 * 60, 14 * 60),
    ("下午", 13 * 60, 18 * 60),
    ("傍晚", 17 * 60, 19 * 60),
    ("晚上", 18 * 60, 22 * 60),
    ("夜里", 20 * 60, 23 * 60),
)

# 「每天 + 时段词」= **每天只在那一小段学**，不是"眼下这点时间干什么"。
#
# 为什么单独认：「每天晚上复习两小时英语」排出来七天里有三天
#   落在 08:00-10:00 / 10:50-12:50 —— 用户明说晚上，计划排到白天，而且排得很漂亮，
#   不细看根本发现不了。`parse_focus_window` 管不了它：那是**一天里的一个点**，
#   这里要的是每一天都用同一个窗。模型也不可靠（提示词里已写"每天两小时"，
#   它只照做了时长、没照做时段），所以出口按窗剪一次。
_DAILY_EVERY = re.compile(r"每天|每日|天天|每晚|每早|每个晚上|每个早上")


def parse_daily_window(goal: str, now: datetime | None = None):
    """认出「每天晚上两小时」这类**每天固定时段**，返回 {period, from, to, lo, hi}。

    没写"每天/天天"，或者只是问眼下这一段（`parse_focus_window` 认得的），返回 None。
    """
    s = str(goal or "")
    if not s or not _DAILY_EVERY.search(s) or parse_focus_window(s, now):
        return None
    # 用户把钟点写死了（「每天晚上九点到十点背单词」）：按用户给的那一段，
    #   不再拿「晚上」的 18:00-22:00 去套 —— 用户要的是九点到十点这四个刻钟
    #   。
    _period = ""
    for key, _a, _b in _PERIOD_WIN:
        if key in s:
            _period = key
            break
    _TOK = r"(\d{1,2}|[一二三四五六七八九十]{1,3})"
    _MIN = r"(半|\d{2})?"
    _RANGE = re.compile(
        _TOK + r"\s*[点时]\s*" + _MIN
        + r"\s*(?:到|至|-|~|—|–)\s*"
        + _TOK + r"\s*[点时]\s*" + _MIN)
    # 统一写法再解析：「9:30」→「9点30」，「两点」→「二点」（_CN_NUM 里没有「两」）。
    _s2 = re.sub(r"(\d{1,2})\s*[:：]\s*(\d{2})", r"\1点\2", s).replace("两", "二")
    m = _RANGE.search(_s2)
    if m:
        h1, h2 = _cn_to_int(m.group(1)), _cn_to_int(m.group(3))
        mm1 = 30 if m.group(2) == "半" else int(m.group(2) or 0)
        mm2 = 30 if m.group(4) == "半" else int(m.group(4) or 0)
        if h1 and h2 and 0 <= h1 <= 24 and 0 <= h2 <= 24:
            # 「晚上九点」= 21:00：只有说了晚上/夜里才做 12 小时偏移，
            # 「早上七点」不能变成 19:00。
            _pm = _period in ("今晚", "明晚", "晚上", "夜里", "傍晚", "下午", "中午")
            lo = ((h1 % 12) + (12 if _pm else 0)) * 60 + mm1
            hi = ((h2 % 12) + (12 if _pm else 0)) * 60 + mm2
            if hi - lo >= 20:              # 写反了（十点到九点）就退回时段默认值
                return {"period": _period or "每天", "from": _hhmm(lo),
                        "to": _hhmm(hi), "lo": lo, "hi": hi}
    for key, a, b in _PERIOD_WIN:
        if key in s:
            return {"period": key, "from": _hhmm(a), "to": _hhmm(b), "lo": a, "hi": b}
    return None


def parse_focus_window(goal: str, now: datetime | None = None):
    """认出「今晚八点能干什么」这类**单点时段**提问，返回那一段的窗口。

    为什么必须在后端算：问「我今晚八点能干什么」，
       后端没认这个时间窗，`find_free_slots` 照旧从 08:00 报空档，模型于是
       交回一份 `08:00-10:05 限时自测数学`、`10:50-13:50 限时自测英语` 的**全天**计划 ——
       问的是晚上八点，答的是早上八点，而计划本身写得很漂亮，看不出错。
       时间是确定的，算一下就有，没有理由让它猜。

    Returns:
        `{"date", "from", "to", "label", "expired"}`；不是这类提问返回 None。
        `expired=True` 表示这一段已经过去了（比如晚上十一点问"今晚八点"），
        由调用方直接回一句实话，不要再排。
    """
    s = str(goal or "").strip()
    if not s or not _FOCUS_ASK.search(s) or _FOCUS_NOT.search(s):
        return None

    now = now or datetime.now()
    today = now.date()
    now_min = now.hour * 60 + now.minute

    # ---- 哪一天 ----
    day = today
    _from_wd = False
    if re.search(r"明晚|明天晚上|明天|明早|明日", s):
        day = today + timedelta(days=1)
    elif "后天" in s:
        day = today + timedelta(days=2)
    else:
        # 星期几（实际运行：「周三下午有空，帮我安排点学习」答成了
        #   「今天下午 13:00-18:00」—— 只认今天/明天/后天时，星期几整个没解析
        #   今天恰好是周四，于是把用户的周三当成了今天）。
        #   裸说「周三」取**最近的那个**（含今天）；「下周三」是下周那个。
        _m_wd = re.search(r"(下下|下|这|本)?\s*(?:周|星期|礼拜)\s*([一二三四五六日天])", s)
        if _m_wd:
            _w = _m_wd.group(2)
            _idx = 6 if _w == "天" else "一二三四五六日".find(_w)
            _pref = _m_wd.group(1) or ""
            if _idx >= 0:
                _monday = today - timedelta(days=today.weekday())
                if _pref == "下下":
                    day = _monday + timedelta(days=14 + _idx)
                elif _pref == "下":
                    day = _monday + timedelta(days=7 + _idx)
                else:
                    day = today + timedelta(days=(_idx - today.weekday()) % 7)
                _from_wd = True

    # ---- 哪个时段（先认时段词，时钟只在它没给终点时兜底）----
    period = None
    lo_p, hi_p = None, None
    for key, a, b in _PERIOD_WIN:
        if key in s:
            period, lo_p, hi_p = key, a, b
            break
    if "现在" in s or "这会儿" in s or "马上" in s or "待会" in s:
        lo_p = max(now_min, lo_p or 0)

    # ---- 有没有具体钟点 ----
    clock = None
    m = re.search(r"(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*[点时]", s)
    if m:
        tail = s[m.end():m.end() + 3]
        frac = ""
        if tail.startswith("半"):
            frac = "半"
        else:
            mm = re.match(r"\s*(\d{1,2})\s*分", tail)
            if mm:
                frac = mm.group(1)
        clock = _cn_clock(m.group(1), frac)
        if clock < 0:
            clock = None
        # 「八点」在晚上/下午的语境里是 20:00 / 16:00，不是早上八点
        if clock is not None and clock < 12 * 60:
            if period in ("今晚", "明晚", "晚上", "夜里", "傍晚", "下午"):
                clock += 12 * 60
            elif period is None and clock < now_min and clock + 12 * 60 <= 23 * 60:
                # 没说是上午还是晚上，而这个钟点今天已经过了 —— 那就是晚上那个：
                # 20:15 说「九点以后」指的是 21:00，不是早上九点。
                clock += 12 * 60

    if clock is None and lo_p is None:
        return None

    # ---- 终点：给了两个钟点就用第二个；否则用时段的默认终点 ----
    hi = hi_p if hi_p is not None else 22 * 60
    if clock is not None:
        m2 = re.search(r"(?:到|至|~|—|–|起至)\s*(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*[点时]", s)
        if m2:
            tail2 = s[m2.end():m2.end() + 3]
            frac2 = "半" if tail2.startswith("半") else ""
            _b = _cn_clock(m2.group(1), frac2)
            if _b >= 0:
                if _b < 12 * 60 and period in ("今晚", "明晚", "晚上", "夜里", "傍晚", "下午"):
                    _b += 12 * 60
                if _b > clock:
                    hi = _b
        lo = clock
    else:
        lo = lo_p

    # 今天已经过去的时段不能排（23:00 问"今晚八点"就是这种情况）
    expired = day == today and lo is not None and (lo >= hi or hi <= now_min + 10)
    # late = 终点还没到，只是剩下的不够开一段（21:54 问「今晚」/ 21:45 问「今晚」）。
    # 23:00 问「今晚八点」才是真的过去了 —— `now_min >= hi`。
    late = bool(expired and day == today and now_min < hi)
    if day == today and not expired and lo < now_min + 10:
        lo = now_min + 10
    # 剩余不足 MIN_USABLE_MIN：这不是「能排」，是「今天已经太晚」。
    #   21:54 问「今晚还能学点什么」，不能返回 21:54-22:00 这种 6 分钟窗口
    #   排出来是「6 分钟复习一章」这种不可能执行的段。按太晚处理，交给
    #   `focus_expired` 回一句实话（今晚不再开新的一段）。
    if day == today and not expired and hi - lo < MIN_USABLE_MIN:
        expired, late = True, True
    if lo is None or lo >= hi:
        expired = True

    _delta = (day - today).days
    if _from_wd and _delta >= 1:
        # 用户说的是星期几，标签就写星期几 —— 写「后天」等于把「周三」弄丢了
        #   。
        _day_txt = "周" + "一二三四五六日"[day.weekday()]
    elif _delta == 0:
        _day_txt = "" if period in ("今晚", "明晚") else "今天"
    elif _delta == 1:
        _day_txt = "" if period in ("今晚", "明晚") else "明天"
    elif _delta == 2:
        _day_txt = "后天"
    else:
        # 隔了三天以上（「周三」「下周三」）必须把周几写进标签 ——
        #   写「今天」会造成排错日子的误读。
        _day_txt = "周" + "一二三四五六日"[day.weekday()]
    _from = _hhmm(lo if lo is not None else hi)
    label = ("%s%s %s-%s" % (_day_txt, period or "", _from, _hhmm(hi))).strip()
    return {"date": day.isoformat(), "from": _from,
            "to": _hhmm(hi), "label": label, "expired": bool(expired),
            # late=True：这一段时间**还没过去**，只是剩下的不够开一段。
            # `focus_expired` 要说对原因 —— 21:54 说「今晚 18:00-22:00 已经过去了」
            # 自相矛盾（22:00 还没到），用户会以为系统连钟都不看。
            "late": bool(late)}


def clamp_to_focus(plan: str, focus: dict) -> str:
    """只留 `focus` 那一天、那一段的行。

    提示词已经写死"只排这一段"，但模型仍会顺手补上午和明天 ——
      **能删的就不靠它自觉**：留下的行必须落在这一段时间里，
      否则用户问晚上八点、看到的还是全天安排。
    """
    if not plan or not focus or focus.get("expired"):
        return plan
    want = focus.get("date") or ""
    lo, hi = _minutes(focus.get("from")), _minutes(focus.get("to"))
    base = _safe_date(want) or _date.today()
    out, keep, last_hit, hit = [], True, {}, False
    for raw in (plan or "").split("\n"):
        d, wd = _day_mark(raw, base, last_hit)
        if d is not None:
            keep = d.isoformat() == want
            if wd is not None:
                last_hit[wd] = d
        if not keep:
            hit = True
            continue
        m = _SLOT_ANY.search(_norm_time_punct(raw))
        if m:
            s = int(m.group(1)) * 60 + int(m.group(2))
            e = int(m.group(3)) * 60 + int(m.group(4))
            # 结束早于开始 = 模型写错了（「22:10-22:00」真出现过），留着只会让人困惑。
            if e <= s or s < lo or e > hi:
                hit = True
                continue
        out.append(raw)
    if not hit:
        return plan
    text = "\n".join(out)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip()


def _clamp_window(start: _date, days: int, today: _date, want_plan: bool):
    """把计划窗口夹到「不排已经过去的日子」，返回 (start, days)。

    为什么需要：「这周」现在解析成整周（周一~周日），
      周日问「这周哪几天有空档」才能答全；但同一天说「这周帮我排个计划」，
      起点若还是周一，就会排出 6 天已经过去的日子。
      所以**只在真要排计划时**夹，问空档保持整周。
    """
    if want_plan and start < today:
        gap = (today - start).days
        # 「整段都过去了」不等于「只剩一天」：输入「从 11月10日开始排三天」，
        #   11-20 提需求时那三天早过完了 —— 用户要的是**三天**的排法，起点换成今天。
        #   不能一律 `days -= gap`：3 - 10 会被夹成 1，AI 只排一天。
        #   「这周」这种**范围**仍然按剩下的天数缩短（gap < days 那一支）。
        days = days if gap >= days else days - gap
        start = today
    return start, max(1, min(30, days))


def _hhmm(minutes: int) -> str:
    return "%02d:%02d" % (minutes // 60, minutes % 60)


# 计划正文里的一行时段：`- 08:00-09:40：复习高数` / `· 19:00~20:00 背单词`
# 行首的 `- ` 可有可无：模型也常写成「- （周日）：10:00-12:00 英语」，
#   日期和时段挤在一行里，所以真正的匹配用 _SLOT_ANY，按"段"切。
_PLAN_SLOT = re.compile(
    r"^(?P<lead>\s*[-·*•]\s*)(?P<sh>\d{1,2}):(?P<sm>\d{2})\s*[-–—~至到]\s*"
    r"(?P<eh>\d{1,2}):(?P<em>\d{2})(?P<rest>.*)$")
_SLOT_ANY = re.compile(r"(\d{1,2}):(\d{2})\s*[-–—~至到]\s*(\d{1,2}):(\d{2})")

# 全角标点 -> 半角，**只用于匹配**（显示时用原文）。
# 模型时不时写成「14：45－16：08」，正则只认半角 —— 匹配不到的行会被当成
#   "这一行没有时段"，于是既进不了质检、也裁不掉，用户就收到了早上八点的任务。
_TW_PUNCT = str.maketrans({"：": ":", "－": "-", "～": "~", "〜": "~", "　": " "})


def _norm_time_punct(s: str) -> str:
    return str(s or "").translate(_TW_PUNCT)
# 切句用的标点，保留分隔符本身，方便"删一段时连逗号一起删"
_SEP_KEEP = re.compile(r"([，,；;、])")
# 括号里的逗号不是分句符，切之前先换成一个占位符（括号闭合后再还原）
_MASK = "\u0000"


def _mask_paren_sep(s: str) -> str:
    """把**括号内**的逗号/分号换成占位符，避免把它当成"两段之间的分隔"。"""
    out, depth = [], 0
    for ch in s:
        if ch in "（(":
            depth += 1
        elif ch in "）)":
            depth = max(0, depth - 1)
        out.append(_MASK if (ch in "，,；;、" and depth > 0) else ch)
    return "".join(out)


_PLAN_DAY = re.compile(
    r"(\d{4})-(\d{1,2})-(\d{1,2})"
    r"|(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]"          # 10月19日
    # 只写「10-19」也算一天；前后不能是数字或冒号，否则 "08:00-09:40" 里的
    #   "00-09" 会被当成一天（这就是为什么这条要加 lookaround）。
    r"|(?<![\d:])(\d{1,2})-(\d{1,2})(?![\d:])"
    r"|第\s*\d+\s*天"                                # 兜底计划写「第 1 天」
    # 模型常把日期写成「**周一：**」「周一（10-19）」—— 省略年月日。
    #   这种行必须能匹配到日期，否则四件"按天"的事同时失效，还看不出来：
    #     · `enforce_daily_cap` 找不到日期行 → 原样返回，每日上限压不住；
    #     · `strip_avoided_days` 删不掉 → 说了"周末别排"照样排；
    #     · `plan_daily_max` 算不出基准 → 说"太满了"要减多少全靠猜；
    #     · `plan_covers_days` 判不出覆盖几天。
    #   只认**行首**：「周一至周五」这种正文说明不能当日期行（否则会把当天
    #      预算重置，反而更压不住），所以后面紧跟"至/到/和/-"时不算。
    r"|^[\s>*#·•\-]*(?:周|星期|礼拜)([一二三四五六日天])(?![至到和跟与、~\-])",
)
# 这些不是"学习"，不占每日学习预算
_NON_STUDY = ("休息", "午休", "午睡", "吃饭", "午饭", "晚饭", "早餐", "睡觉", "洗漱",
              "通勤", "路上", "运动", "锻炼", "社团", "洗澡", "自由活动", "娱乐",
              # 实际运行：模型在计划里写的是「12:00-14:00：午餐时间」
              #   表里只有「午饭」→ 被当成学习任务记进待办，待办页真的出现了
              #   「午餐时间」（证据：/api/todo/list 里 title=午餐时间）。
              #   三餐的书面说法都得收，同一件事换个词就漏 = 表本身不够用。
              "午餐", "晚餐", "早饭", "早点", "用餐", "就餐", "加餐", "夜宵", "宵夜")


def strip_avoided_days(plan: str, avoid_days) -> str:
    """把输入里说了「别排」的那几天**整段删掉**。

    为什么也由后端做：已经在用户消息里把那些日期
      从"要覆盖的日期"清单里拿掉了，模型多数时候照做，但**偶尔仍会自己补上**
      （同一句话两次，一次排了周末、一次没排）。输入里说「周末别排」，
      计划里出现周六 → 这一份就被判定为"没听我说话"。
      与其反复调措辞，不如在出口处删掉 —— 删掉不会伤害计划，留着才会。

    Args:
        plan: 计划正文。
        avoid_days: ["周六", "周日"] 这类（parse_constraints 的 avoid_days）。
    """
    if not plan or not avoid_days:
        return plan
    skip = set()
    for d in avoid_days:
        if d == "周末":
            skip.update({5, 6})
        elif d == "工作日":
            skip.update({0, 1, 2, 3, 4})
        elif d.startswith("周") and d[1:] in _WEEKDAY_IDX:
            skip.add(_WEEKDAY_IDX[d[1:]])
    if not skip:
        return plan

    out, dropping, hit = [], False, False
    for ln in plan.split("\n"):
        m = _PLAN_DAY.search(ln)
        if m and not _PLAN_SLOT.match(ln):
            try:
                if m.group(1):
                    d = _date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                elif m.group(4):
                    d = _date(_date.today().year, int(m.group(4)), int(m.group(5)))
                elif m.group(6):
                    # 只写了「10-19」：按今年算，用来判星期几够用了
                    d = _date(_date.today().year, int(m.group(6)), int(m.group(7)))
                elif m.group(8):
                    # 只写了「周一」：没有具体日期，但星期几是明确的 ——
                    # 「周末别排」照样能删掉「周六：」「周日：」这种行。
                    _wd = _WEEKDAY_IDX.get(m.group(8))
                    if _wd is not None and _wd in skip:
                        hit = True
                        continue
                    out.append(ln)
                    continue
                else:
                    d = None             # 「第 1 天」没有日期信息，无从判断星期
                dropping = bool(d) and d.weekday() in skip
            except ValueError:
                dropping = False
            if dropping:
                hit = True
                continue
            out.append(ln)
            continue
        if not dropping:
            out.append(ln)
    if not hit:
        return plan
    # 删完之后可能留下连续空行，收一下
    text = "\n".join(out)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip()


def plan_daily_max(plan: str) -> int:
    """这份计划里**单日最长**的学习时长（分钟）；算不出来返回 0。

    用途：用户看过一版计划后说「太满了」，后端要知道
       「上一版到底有多满」才能定减量目标。只说"少一点"时，模型把
       120 分钟排成 110 分钟 —— 数字上少了 10 分钟，用户感受是"根本没变"。
       有了这个基准，就能按"上一版的 7 成"压下去（见 routers 里的调用）。

    按**日期行**切天，不能靠"时间往回跳"判断换天：同一天 08:00-09:40 之后
      第二天从 09:40 开始，时间没往回跳，两天会被累加成一天（假超时）。
      "休息/吃饭"那几段不算学习时长（和 enforce_daily_cap 同一口径）。
    """
    if not plan:
        return 0
    best = used = 0
    started = False
    for ln in str(plan).split("\n"):
        if _PLAN_DAY.search(ln):
            if started:
                best = max(best, used)
            used, started = 0, True
        if not started:
            continue
        for part in _SEP_KEEP.split(_mask_paren_sep(ln))[::2]:
            if any(w in part for w in _NON_STUDY):
                continue
            for m in _SLOT_ANY.finditer(part):
                d = (int(m.group(3)) * 60 + int(m.group(4))) - \
                    (int(m.group(1)) * 60 + int(m.group(2)))
                if d > 0:
                    used += d
    return max(best, used)


def enforce_daily_cap(plan: str, cap_hours) -> str:
    """把计划正文里**每天的学习总时长**压到不超过 `cap_hours`。

    为什么必须由后端来压：
       输入里说「每天最多两小时」。试过三种写法：
         ① "每天加起来不超过 2 小时"          → 一天两段各 2 小时（4 小时）
         ② "不超过 2 小时 = 120 分钟，可 1 段 120 或 2 段各 60" → 仍是 100+120
         ③ "每天最多 2 段、每段 60 分钟"      → 仍是 100+120
       原因不是不听话，而是**它在照抄空闲区间的边界**（08:00-09:40、09:40-11:40），
       根本没在算"这几段加起来多少分钟"。让它做加法，与「时间配方」是同一个问题
       —— 解法同样是"后端算好让它抄"：**算不清就由后端算**。

       做法是**只删不加**：按天按顺序保留，超预算的那一段把结束时间提前，
       不够 20 分钟的整段删掉。不改内容、不加内容、不重排顺序 ——
       所以不会把"复习高数"变成别的。

    Args:
        plan: 计划正文。
        cap_hours: 每天最多几小时（parse_constraints 的 cap_hours）。

    Returns:
        处理后的正文。**没有日期行时原样返回**（宁可不动，也不要误改）。
    """
    try:
        cap_min = int(round(float(cap_hours) * 60))
    except (TypeError, ValueError):
        return plan
    if not plan or cap_min <= 0:
        return plan

    lines = plan.split("\n")
    if not any(_PLAN_DAY.search(ln) for ln in lines):
        return plan                      # 找不到"哪天"的边界，就别猜

    out: list = []
    used = None                          # 当天已用分钟；None = 还没进入任何一天
    changed = False
    for ln in lines:
        # 一行里可能同时有日期和时段（「- （周日）：10:00-12:00 英语，14:00-16:00 高数」），
        #   所以这里是"先记换天、再逐段处理"，不能用 match 判整行。
        if _PLAN_DAY.search(ln):
            used = 0                     # 新的一天
        # 「已有安排：14:00-14:45 操作系统」是**课表事实**，不是可裁的学习段。
        #    它不能进裁剪：输入「每天跑步半小时」时，上限 30 分钟会把课也
        #    剪成了 30 分钟（14:00-14:30 操作系统），后半天的自习段全被当成超预算
        #    删掉 —— 一张计划只剩课和两个早上八点的空段。
        #    课既不算进"今天学了多少"，也不能改时间。
        if _FACT_LINE.match(ln):
            out.append(ln)
            continue
        if used is None or not _SLOT_ANY.search(ln):
            out.append(ln)
            continue
        # 按标点切成"一段一块"，这样删掉一段时连它旁边的逗号一起删。
        # 括号里的逗号不能当分隔符：「专注时段（2 小时，英语或专业课复习）」
        #   按逗号切开后，删掉前半段会剩下孤零零的「英语或专业课复习）」。
        parts = _SEP_KEEP.split(_mask_paren_sep(ln))
        pieces: list = []                    # (kind, text)，kind = sep / keep / drop
        for i, part in enumerate(parts):
            if i % 2 == 1:                   # 分隔符本身
                pieces.append(("sep", part))
                continue
            part = part.replace(_MASK, "，")  # 还原被保护的逗号
            m = _SLOT_ANY.search(part)
            if not m:
                pieces.append(("keep", part))
                continue
            if any(w in part for w in _NON_STUDY):
                pieces.append(("keep", part))    # 午休/吃饭不算学习时长
                continue
            sh, sm = int(m.group(1)), int(m.group(2))
            eh, em = int(m.group(3)), int(m.group(4))
            dur = (eh * 60 + em) - (sh * 60 + sm)
            if dur <= 0:
                pieces.append(("keep", part))
                continue
            left = cap_min - used
            if dur <= left:
                used += dur
                pieces.append(("keep", part))
                continue
            changed = True
            # 剩不到 45 分钟：这一段整个不要（碎成 20~30 分钟拼不成一件事）。
            # 但预算本身就很短时（「每天半小时」），30 分钟就是用户要的那一段 ——
            #   按 45 分钟砍会把每天砍空，最后交一张白纸。
            if left < (20 if cap_min <= 45 else 45):
                pieces.append(("drop", part))
                continue
            end = sh * 60 + sm + left
            if end >= 24 * 60:
                pieces.append(("drop", part))
                continue
            pieces.append(("keep", f"{part[:m.start()]}{m.group(1)}:{m.group(2)}"
                                    f"-{_hhmm(end)}{part[m.end():]}"))
            used = cap_min
        # 重组：删掉的段，把它**前面或后面**那个逗号也一起去掉
        # （否则会留下「英语），数学」或者把半句话挂到上一行去）
        merged: list = []
        for idx, (kind, txt) in enumerate(pieces):
            if kind == "drop":
                if merged and merged[-1][0] == "sep":
                    merged.pop()
                continue
            if kind == "sep" and idx > 0 and pieces[idx - 1][0] == "drop":
                # 逗号紧跟在被删的段后面（「…（2 小时，英语复习）」删掉前半段）
                # → 这个逗号也不要，否则会剩下一个孤零零的「，英语复习）」
                continue
            merged.append((kind, txt))
        while merged and merged[-1][0] == "sep":
            merged.pop()
        newln = "".join(t for _, t in merged)
        # 整行都是被删掉的段 → 连空行都不留（否则正文里会多出一道断层）
        if not newln.strip() and ln.strip():
            # 日期标题行例外：保留标题本身，否则下一天的第一条会被挂到前一天去
            if _PLAN_DAY.search(ln):
                out.append(re.split(r"[：:]", ln, 1)[0].rstrip() + "：")
            continue
        # 带时段的那一段被整段删掉后，逗号后面剩下的半句（「写清错在哪一步」）
        #   不能单独留在正文里 —— 它本来就是上一段的一部分。
        #   实际运行：每天被压到 30 分钟，后面几行全成了「别开新题」
        #   「找到对应的例题」，读起来像正文被人剪碎了。
        #   日期标题行例外：删了它会把后面的内容挂到前一天去。
        if (not _PLAN_DAY.search(ln) and _SLOT_ANY.search(ln)
                and not _SLOT_ANY.search(newln)):
            continue
        out.append(_drop_tail_rest(newln))
    return _drop_tail_rest_blocks("\n".join(out)) if changed else plan


# ===========================================================================
#  出口处的算术：计划不能排在上课时间
# ===========================================================================
#
# 为什么模型实际看过 find_free_slots 还会排错：
#   输入「帮我排这周的复习计划，每天两小时」，返回：
#       （周一）：09:00-11:00 复习高等数学
#       （周三）：09:00-11:00 复习计算机网络
#       （周四）：14:00-16:00 复习操作系统
#   而这三门课分别就在 10:05-10:50、10:05-10:50、14:00-14:45 上。
#   它不是没看到课表，是**按整点对齐**去写时段，于是跨进了课堂。
#   同一天的另一份输出更直接：周三 10:05-10:45「复习计算机网络」——
#   正好是这门课上课的时间。提示词里已经写了"避开上课"，工具也把空档给了它，
#   仍然会犯。这类"日期 + 区间"的算术必须由后端复核，和 enforce_daily_cap 同理。
#
#   策略是**先剪、再挪、最后才删**：
#     ① 与原时段重叠最多的空档 ≥30 分钟 → 剪到那段（09:00-11:00 → 09:00-10:05）；
#     ② 整段都落在课里（10:05-10:45）→ 挪到当天最近的够长空档（10:50-11:30）；
#     ③ 当天实在没有空档 → 删掉这一段，不留一条做不到的建议。
#   只改时间，不改事项；挪不动的才删。没有日期行的计划原样返回（不猜）。

# 「复习体育」「预习军训」这类不是学习任务。
# 模型会把课表里的**课程**当成"要复习的科目"，于是体育、军训、班会都成了复习对象。
# `_NON_STUDY` 只排除休息/吃饭，管不到这个。
# 行首列表符号（`- ` / `1. `）：有它才说明这行是一条**任务**，
# 没有它又带日期、只带时段的多半是日期标题。
_LIST_MARK_RE = re.compile(r"^\s*(?:[-·*•]|\d+[.、)])\s*")

_NON_STUDY_SUBJECT = re.compile(
    r"(?:复习|预习|学习|刷题|背诵?|整理笔记|做(?:题|练习))\s*"
    r"(?:体育|军训|班会|体检|体测|开学典礼|运动会)"
    # 科目写在前面也算，限时自测，
    #   按考试时间做一整套」—— 给体育排"限时自测"是荒唐的）。
    #   「已有安排：… 体育（羽毛球）」是课表事实，`fix_class_conflicts` 在
    #      这之前就 `_FACT_LINE` 原样放行了，这里不必再躲。
    r"|[：:，,]\s*(?:体育|军训|班会|体检|体测)\s*"
    r"(?:[（(][^）)]{0,12}[）)])?\s*"
    # 科目在前时，后面跟的是"复习/预习"这类动作也算（实际运行：
    # 「体育（羽毛球）复习，重点复习动作要领」—— 只认后面跟标点的写法会漏掉这种
    #  这一行原样漏了过去，一份"复习计划"里出现"复习体育"）。
    r"(?:[，,、：:]|$|(?:复习|预习|学习|背诵?|刷题|练习|做题|整理笔记)|(?:后|之后|课))"
    # 「体育（羽毛球）- 基础题练习」：科目后面接的是破折号（实际运行
    #   一份"复习计划"里给体育排了"基础题练习"）。破折号也算一个字的分隔。
    r"|(?:体育|军训|班会|体检|体测)\s*(?:[（(][^）)]{0,12}[）)])?\s*[-–—]"
)


def _day_mark(line: str, base: _date, last_hit: dict):
    """读一行里的「哪天」，返回 `(date, weekday)`；没有就 `(None, None)`。

    复用 `_PLAN_DAY` 的思路，但这里要拿到**具体的年月日**（冲突判断得知道
      那天星期几有哪些课）。只写「周一：」时以 `base` 所在周为参照；
      同一个星期几第二次出现就顺延一周 —— 计划跨周时不会把两周的周一算成同一天。

    带时段的**任务行**不算日期行：
        - 20:00-21:00：整理错题（11月27日考试重点）
      括号里的日期会被读成「这一天」，于是这行正文成了新的一天：
      后面的任务算到 27 号，`_drop_event_day` 更会从这里开始删。
      日期标题允许和时段同在一行（「2026-11-27（周五）：08:00-10:00 …」），
      所以只在"日期不在行首"时才排除。
    """
    line = line or ""
    if _SLOT_ANY.search(line) and not _DAY_HEAD.match(line):
        return None, None
    m = re.search(r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})", line)
    if m:
        try:
            return _date(int(m.group(1)), int(m.group(2)), int(m.group(3))), None
        except ValueError:
            return None, None
    m = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]", line)
    if m:
        try:
            return _date(base.year, int(m.group(1)), int(m.group(2))), None
        except ValueError:
            return None, None
    # 前后不能是数字或冒号：「10:05-10:45」里的「05-10」不是日期。
    m = re.search(r"(?<![\d:])(\d{1,2})-(\d{1,2})(?![\d:])", line)
    if m:
        try:
            return _date(base.year, int(m.group(1)), int(m.group(2))), None
        except ValueError:
            return None, None
    m = re.match(r"^[\s>*#·•\-]*(?:周|星期|礼拜)([一二三四五六日天])", line)
    if m:
        wd = _WEEKDAY_IDX.get(m.group(1))
        if wd is None:
            return None, None
        d = base + timedelta(days=(wd - base.weekday()) % 7)
        prev = last_hit.get(wd)
        if prev and d <= prev:
            d = prev + timedelta(days=7)
        return d, wd
    m = re.search(r"第\s*(\d+)\s*天", line)
    if m:
        return base + timedelta(days=max(0, int(m.group(1)) - 1)), None
    return None, None


# 「某一天」的**标题行**：日期/周几/第 N 天必须落在行首（可带列表符号）。
# 与 `_day_mark` 分开是必须的：
#      - 20:00-21:00：整理错题（11月27日考试重点）
#   这是一条正文，`_day_mark` 却能从括号里读出「11 月 27 日」。切天时把它当成
#   新的一天，后面的任务就会被算到 27 号；`_drop_event_day` 更糟 —— 从这行开始
#   删到下一个标题，删掉的是前一天晚上的正文，真正的考试日块反而留了下来。
#   判"哪天"和判"这是不是标题"是两件事：删除/补天/切天只认标题行。
_DAY_HEAD = re.compile(
    r"^[\s>*#·•\-]*(?:"
    r"\d{4}\s*[-/年]\s*\d{1,2}\s*[-/月]\s*\d{1,2}"
    r"|\d{1,2}\s*月\s*\d{1,2}\s*[日号]"                     # 11月27日
    r"|(?<![\d:])\d{1,2}-\d{1,2}(?![\d:])"                  # 11-27（不吃 09:00-10:00）
    r"|第\s*\d+\s*天"                                        # 第 3 天
    r"|(?:周|星期|礼拜)[一二三四五六日天]"                     # 周五：
    r")"
)


def _is_day_head(line: str) -> bool:
    """这一行是「某一天」的标题吗？（正文里顺口提到的日期不算）"""
    return bool(_DAY_HEAD.match(line or ""))


def _free_gaps(busy, lo: int = 8 * 60, hi: int = 22 * 60) -> list:
    """[lo, hi] 里扣掉 busy 之后剩下的空档（太短的不要）。"""
    merged: list = []
    for s, e in sorted(busy):
        s, e = max(lo, s), min(hi, e)
        if e <= s:
            continue
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    out, cursor = [], lo
    for s, e in merged:
        if s > cursor:
            out.append((cursor, s))
        cursor = max(cursor, e)
    if cursor < hi:
        out.append((cursor, hi))
    return [(a, b) for a, b in out if b - a >= MIN_USABLE_MIN]


def _place_window(s: int, e: int, busy: list):
    """给一段学习时间找一个不与占用冲突的窗口：先剪、再挪、找不到返回 None。"""
    lo, hi = 8 * 60, 22 * 60
    dur = min(max(30, e - s), 180)
    if s < lo:
        s = lo
    if s + dur > hi:
        s = hi - dur
    e = s + dur

    gaps = _free_gaps(busy)
    for a, b in gaps:                       # ① 原样就能放下
        if a <= s and e <= b:
            return (s, e)

    best = None                             # ② 剪到重叠最多的那段
    for a, b in gaps:
        ov = min(e, b) - max(s, a)
        if ov >= 30 and (best is None or ov > best[0]):
            best = (ov, a, b)
    if best:
        return (max(s, best[1]), min(e, best[2]))

    cand = [(abs(a - s), a, b) for a, b in gaps if b - a >= min(dur, 45)]
    if not cand:                            # ③ 挪不动
        return None
    _, a, b = min(cand)
    return (a, a + min(dur, b - a))


def _is_class_block(text: str, day: _date, courses: list, s: int, e: int) -> bool:
    """这一段是不是**那门课本身**（计划里提醒「14:00-14:45 操作系统」去上课）。

    不加这道判断，上面那套"剪/挪/删"会把课程提醒当成冲突段删掉 ——
      对一份学习计划来说，提醒上课和安排自习一样重要。
    """
    for c in courses:
        if not _course_on_date(c, day):
            continue
        cs, ce = _minutes(c.get("start")), _minutes(c.get("end"))
        if cs < 0 or ce <= cs:
            continue
        if abs(s - cs) <= 5 and abs(e - ce) <= 5:
            name = (c.get("name") or "").strip()
            if not name or name not in text:
                continue
            # 「复习计算机网络」的时间几乎等于上课时间（10:05-10:45 vs 10:05-10:50），
            #   只按时间+课名判会把它也当课程提醒放过 —— 那就白剪了。
            #   必须看**动词**：带复习/预习的是自习，带「上课」或直接以课名开头才是提醒。
            if re.search(r"复习|预习|学习|刷题|背|整理|做(?:题|练习)", text):
                continue
            if "上课" in text or text.strip().startswith(name):
                return True
    return False


def drop_fake_class_lines(plan: str, courses: list, start: _date | None = None) -> str:
    """删掉「写的是去上课、时间却不在课上」的行。

    ## 为什么需要它

    周三 10:00-11:35 有「计算机组成原理」，模型排出来的是：

        11:35-13:35 计算机组成原理：上课

    课都下了两个小时，它还把这段写成"上课"。来源是 `find_free_slots` 的 busy 段
    ——模型看到"这段被占用"，就照着写了一条，却没注意起点已经挪到课程结束。
    `fix_class_conflicts` 不管它：那段时间本来就空着，谈不上冲突。

    判据只有一条：**这行说"上课"，但时段和当天任何一门课都不重叠**。重叠的保留
    （那是真的课程提醒，对一份计划有用）。宁可少删，也不要误删课程提醒。
    """
    if not plan or not courses:
        return plan
    base = start or _date.today()
    lines = plan.split("\n")
    if not any(_PLAN_DAY.search(ln) for ln in lines):
        return plan

    cur = None
    last_hit: dict = {}
    out: list = []
    for ln in lines:
        d, wd = _day_mark(ln, base, last_hit)
        if d is not None:
            cur = d
            if wd is not None:
                last_hit[wd] = d
        if cur is None or "上课" not in ln:
            out.append(ln)
            continue
        m = _SLOT_ANY.search(ln)
        if not m:
            out.append(ln)
            continue
        s = int(m.group(1)) * 60 + int(m.group(2))
        e = int(m.group(3)) * 60 + int(m.group(4))
        on_class = False
        for c in courses:
            if not _course_on_date(c, cur):
                continue
            cs, ce = _minutes(c.get("start")), _minutes(c.get("end"))
            if cs < 0 or ce <= cs:
                continue
            # 重叠 ≥10 分钟才算"真在课上"：紧贴着下课的那几分钟不算
            if min(e, ce) - max(s, cs) >= 10:
                on_class = True
                break
        if on_class:
            out.append(ln)
        # 不在课上却写着"上课" —— 直接删掉这一行（它只是复述课表，还复述错了）
    return "\n".join(out)


# 兜底计划里的「已有安排：10:05-10:50 计算机网络」—— 这是**课表事实**，不是任务。
# 不能让它进 `fix_class_conflicts` 的"剪/挪"流程：它正好落在自己的上课时间里，
#   一判就冲突，于是被挪到下一段，印出来的上课时间跟真实课表对不上，
#   用户照着去就是错的。
_FACT_LINE = re.compile(r"^\s*[-·*•+]?\s*已有安排\s*[：:]")

# 「**（周一）：**」这种写法：`_PLAN_DAY` 的星期分支不认前面的括号，
#   但模型确实会这么写。分段只用来数"有几个日期块"，认宽一点没副作用。
_DAY_HEAD_LOOSE = re.compile(r"^[\s>*#·•\-（(]*\s*(?:周|星期|礼拜)[一二三四五六日天]")


def _clash_course_name(courses: list, day: _date, s: int, e: int) -> str:
    """这段时间里压着的那门课叫什么（没有就返回空串）。"""
    for c in courses:
        try:
            if not _course_on_date(c, day):
                continue
            cs, ce = _minutes(c.get("start")), _minutes(c.get("end"))
        except Exception:                   # noqa: BLE001 —— 一条脏数据不该打断整份计划
            continue
        if 0 <= cs < ce and max(s, cs) < min(e, ce):
            name = str(c.get("name") or "").strip()
            if name:
                return name
    return ""


def _annotate_shifted(text: str, day: _date, s: int, e: int, courses: list) -> str:
    """被挪过的段，在原处补一句「为什么改了时间」。

    用户提的是具体时间（「晚上八点以后」），计划里却印着另一个时间，不解释
    就像模型算错了。把原定时间与撞上的课写在同一行，这条改动才可核对。
    只加一句括注，长度不到 20 字：计划本身已经很长。
    """
    name = _clash_course_name(courses, day, s, e)
    body = text.rstrip()
    tail = ""
    while body and body[-1] in "。；，、;,. ":
        tail = body[-1] + tail
        body = body[:-1]
    if not body:
        return text
    note = (f"（原定 {_hhmm(s)}，与《{name}》冲突）" if name
            else f"（原定 {_hhmm(s)}，与已占用的时段冲突）")
    return body + note + tail


# 阶段的划分只按**天数**切，不让模型起名。
#   让模型给阶段标题，它一定写「夯实期 / 冲刺期 / 查漏补缺」这类空话，
#   对执行没有任何帮助；按天数切至少能保证每段长度是真的。
_PHASE_LABELS = (
    ("先把范围和最弱的一块补齐", "第一天过一遍范围，把不会的标出来"),
    ("按天推进，每天只加一点量", "接着往下做，别开新题"),
    ("收尾：错题和整块自测", "只重做错的，再按考试时间做一套"),
)
# 四五天用两段：切成三段的话，中间那段只剩一两天，抬头比内容还密。
_PHASE_LABELS_SHORT = (
    ("先把范围和最弱的一块补齐", "第一天过一遍范围，把不会的标出来"),
    ("按天推进，最后一天整块自测", "前几天加量，最后一天按考试时间做一套"),
)


def add_phase_marks(plan: str, base: _date | None = None) -> str:
    """给 4 天以上的计划插入「阶段」抬头（2~3 段，按天数切）。

    为什么要有：一份七天的计划列成七个日期块，看不出"哪几天是铺垫、哪几天该收"。
    阶段只标范围与节奏，不改任何一条任务 —— 删掉它，计划照样能执行。
    少于 4 天不分段：两三天再切阶段，抬头会比内容还多。
    """
    text = str(plan or "")
    if not text:
        return text
    lines = text.split("\n")
    # 认「日期行」用 `_day_mark`，不用 `_PLAN_DAY`：后者含「第 N 天」，
    #   而任务正文里写着「复习第 1 天」「第 3 天做套题」时会被算成新的一天
    #   （3 天的计划会切成 3 段、跨度算到第 8 天）。
    _base = base or _date.today()
    marks = [i for i, ln in enumerate(lines)
             if _day_mark(ln, _base, {})[0] is not None
             or _DAY_HEAD_LOOSE.match(ln)]
    n = len(marks)
    if n < 4:
        return text
    if n >= 6:
        cuts = [0, max(1, round(n / 3)), max(2, round(2 * n / 3)), n]
        labels = _PHASE_LABELS
    else:
        cuts = [0, max(1, round(n / 2)), n]
        labels = _PHASE_LABELS_SHORT
    out: list = []
    inserts: dict = {}
    for seg in range(len(labels)):
        pos = marks[cuts[seg]] if cuts[seg] < n else None
        if pos is not None:
            inserts[pos] = seg
    for idx, ln in enumerate(lines):
        seg = inserts.get(idx)
        if seg is not None:
            first = cuts[seg] + 1
            last = min(cuts[seg + 1], n)
            span = (f"第 {first} 天" if last <= first
                    else f"第 {first}–{last} 天")
            out.append(f"【阶段】{labels[seg][0]}（{span}）")
        out.append(ln)
    return "\n".join(out)


def fix_class_conflicts(plan: str, courses: list, start: _date | None = None,
                        window: tuple | None = None) -> str:
    """把落在上课时间里的学习段剪到空档；挪不开就删掉。

    Args:
        plan: 计划正文。
        courses: 课表（`start`/`end`/`date`/`weeks`）。
        start: 没有写年份的日期以它为参照（默认今天）。
        window: (起, 止) 形如 ("20:00", "22:00")。**挪动不许越出这一段** ——
            用户问的是"今晚八点以后"，把它挪到下午两点是另一种答非所问。

    Returns:
        处理后的正文。**没有日期行 / 没有课表时原样返回** —— 宁可不动，不要误改。
    """
    if not plan or not courses:
        return plan
    lines = plan.split("\n")
    if not any(_PLAN_DAY.search(ln) for ln in lines):
        return plan

    base = start or _date.today()
    # 允许挪动的边界（分钟）。没给就是不限。
    _lo_w = _hi_w = None
    if window:
        _a, _b = _minutes(window[0]), _minutes(window[1])
        if 0 <= _a < _b:
            _lo_w, _hi_w = _a, _b
    cur = None
    last_hit: dict = {}
    kept: dict = {}
    out: list = []
    moved = 0

    for ln in lines:
        d, wd = _day_mark(ln, base, last_hit)
        if d is not None:
            cur = d
            if wd is not None:
                last_hit[wd] = d
        if cur is None or not _SLOT_ANY.search(ln):
            out.append(ln)
            continue
        # 「已有安排：10:05-10:50 计算机网络」是**课表事实**，不是学习任务。
        #   当成任务去"剪/挪"会把上课时间改掉（验证 10:05-10:50 被挪成 10:50-11:35）
        #   兜底计划里就会印出一个**不存在的上课时间** —— 用户照着去就是错的。
        #   这类行一律原样留着；它本来就该和课表一致。
        if _FACT_LINE.match(ln):
            out.append(ln)
            continue

        iso = cur.isoformat()
        busy = list(kept.get(iso, ()))
        for c in courses:
            if not _course_on_date(c, cur):
                continue
            cs, ce = _minutes(c.get("start")), _minutes(c.get("end"))
            if 0 <= cs < ce:
                busy.append((cs, ce))

        parts = _SEP_KEEP.split(_mask_paren_sep(ln))
        pieces: list = []
        for i, part in enumerate(parts):
            if i % 2 == 1:
                pieces.append(("sep", part))
                continue
            part = part.replace(_MASK, "，")
            m = _SLOT_ANY.search(part)
            if not m:
                pieces.append(("keep", part))
                continue
            # 日期标题里的时段不是"一段学习"。
            #   「（周一）20:54-22:00的学习计划如下：」会被 `_SLOT_ANY`
            #   认成一段 66 分钟的任务、并计入 busy —— 于是紧跟着的
            #   「20:54-21:54 复习高数」被判成冲突，被挪到当天最早的空档。
            #   用户问的是晚上，计划里却是下午，而标题还写着 20:54-22:00。
            #   判据：时段前面只有日期 / 星期，没有任何动作词。
            _head = part[:m.start()]
            if (_PLAN_DAY.search(part) and _LIST_MARK_RE.match(part) is None
                    and len(_head.strip()) <= 14
                    and not re.search(r"复习|学习|预习|做|背|看|读|整理|上课|写|练", _head)):
                pieces.append(("keep", part))
                continue
            if _NON_STUDY_SUBJECT.search(part):
                pieces.append(("drop", part))
                moved += 1
                continue
            s = int(m.group(1)) * 60 + int(m.group(2))
            e = int(m.group(3)) * 60 + int(m.group(4))
            if e <= s:
                pieces.append(("keep", part))
                continue
            if _is_class_block(part, cur, courses, s, e):
                pieces.append(("keep", part))
                busy.append((s, e))
                kept.setdefault(iso, []).append((s, e))
                continue
            win = _place_window(s, e, busy)
            # 挪出用户问的那一段，等于没按用户问的答：问"今晚八点以后"，
            #    计划里却是 14:45。越界的直接删，不挪。
            if win and _lo_w is not None and (win[0] < _lo_w or win[1] > _hi_w):
                win = None
            if not win:
                pieces.append(("drop", part))
                moved += 1
                continue
            busy.append(win)
            kept.setdefault(iso, []).append(win)
            if win == (s, e):
                pieces.append(("keep", part))
            else:
                moved += 1
                _shifted = (part[:m.start()]
                            + f"{_hhmm(win[0])}-{_hhmm(win[1])}"
                            + part[m.end():])
                pieces.append(("keep", _annotate_shifted(_shifted, cur, s, e, courses)))

        merged: list = []
        for idx, (kind, txt) in enumerate(pieces):
            if kind == "drop":
                if merged and merged[-1][0] == "sep":
                    merged.pop()
                continue
            if kind == "sep" and idx > 0 and pieces[idx - 1][0] == "drop":
                continue
            merged.append((kind, txt))
        while merged and merged[-1][0] == "sep":
            merged.pop()
        newln = "".join(t for _, t in merged)
        if not newln.strip() and ln.strip():
            continue
        out.append(newln)

    # 一天被删空时，连那个光秃秃的日期标题也去掉 —— 否则正文里会出现
    # 「（周三）：」下面什么都没有，看起来像渲染坏了。
    cleaned: list = []
    for i, ln in enumerate(out):
        if _PLAN_DAY.search(ln) and not _SLOT_ANY.search(ln):
            j, has = i + 1, False
            while j < len(out):
                if _PLAN_DAY.search(out[j]):
                    break
                if out[j].strip():
                    has = True
                    break
                j += 1
            if not has:
                continue
        cleaned.append(ln)

    text = "\n".join(cleaned).strip("\n")
    # 全被删光时也要返回空串 —— 不能"看着太空就退回原计划"，
    #   那就等于把刚删掉的冲突段又塞回去了。
    return text if moved else plan


def parse_plan_tasks(plan: str, base: _date | None = None, limit: int = 20) -> list:
    """把一份计划读成 `[{date,start,end,title}]`（给「记成待办」用）。

    为什么用正则读，而不是让模型再总结一遍：
      · 计划正文就在对话历史里，哪些是任务一目了然；
      · 模型重新读一遍要 20 秒，还可能把「复习高数」写成「学习数学」；
      · 这条路径要的是**照抄**，不是创作 —— 能算/能读的就不调模型。
    """
    text = str(plan or "")
    if not text:
        return []
    base = base or _date.today()
    cur = None
    last_hit: dict = {}
    out: list = []
    seen: set = set()

    for ln in text.split("\n"):
        d, wd = _day_mark(ln, base, last_hit)
        if d is not None:
            cur = d
            if wd is not None:
                last_hit[wd] = d
        if cur is None:
            continue
        # 挪过时间的段带着「（原定 10:05，与《操作系统》冲突）」。必须先摘掉再切，
        #   否则 `split(":")` 会在括注里的时间上切开，标题变成「复习高数（原定 10」。
        ln = re.sub(r"（原定[^）]*）", "", ln)
        for m in _SLOT_ANY.finditer(ln):
            tail = ln[m.end():].strip(" 　\t-—:：，,、。;；")
            title = re.split(r"[：:]", tail, maxsplit=1)[0].strip()
            # 模型爱加粗/加引号；待办标题里不该出现 `**` 和书名号外的装饰
            title = title.strip("*`「」“”\"' ").strip()
            # 挪过时间的段带着「（原定 19:00，与《操作系统》冲突）」，那是排期解释，
            #   不是任务内容 —— 待办标题里不该出现。
            title = re.sub(r"（原定[^）]*）", "", title).strip()
            if not title or len(title) > 60:
                continue
            if any(w in title for w in _NON_STUDY) or _NON_STUDY_SUBJECT.search(title):
                continue
            # 「14:00-14:45 操作系统（上课）」不是待办 —— 那件事已经由时间表管着
            if re.search(r"上课|实验课|讲座|签到", title):
                continue
            if re.fullmatch(r"(?:自由学习|自由安排|机动|自习|学习)", title):
                continue
            key = (cur.isoformat(), title)
            if key in seen:
                continue
            seen.add(key)
            out.append({
                "date": cur.isoformat(),
                "start": f"{int(m.group(1)):02d}:{int(m.group(2)):02d}",
                "end": f"{int(m.group(3)):02d}:{int(m.group(4)):02d}",
                "title": title,
            })
            if len(out) >= limit:
                return out
    return out


def _drop_tail_rest_blocks(plan: str) -> str:
    """按**天**删掉"最后一个学习行之后"的休息行。

    为什么还要这一层：
       `_drop_tail_rest` 只能看**一行之内**的段，可模型的计划几乎都是**一段一行**：
           - 20:00-21:00 学习英语
           - 21:00-21:10 休息
           - 21:10-21:40 学习数学
           - 21:40-21:50 休息
       压掉数学那段以后，最后一行剩下「21:40-21:50 休息」—— 单行里它前面
       什么都没有，可它和一个学习行是同一段计划的尾巴。所以必须按天看。
       整行只有休息（午休那种）的天不动。
    """
    lines = (plan or "").split("\n")
    out: list = []
    buf: list = []

    def _flush():
        if not buf:
            return
        kinds = []
        for ln in buf:
            if _SLOT_ANY.search(ln):
                if _is_break_text(ln):
                    kinds.append("rest")
                elif any(w in ln for w in _NON_STUDY):
                    kinds.append("other")
                else:
                    kinds.append("study")
            else:
                kinds.append("other")
        if "study" in kinds:
            last_study = max(i for i, k in enumerate(kinds) if k == "study")
            for i, ln in enumerate(buf):
                if i > last_study and kinds[i] == "rest":
                    continue
                out.append(ln)
        else:
            out.extend(buf)
        buf.clear()

    for ln in lines:
        if _PLAN_DAY.search(ln) and not _PLAN_SLOT.match(ln):
            _flush()
            buf.append(ln)
            continue
        buf.append(ln)
    _flush()
    text = "\n".join(out)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text


def _is_break_text(seg: str) -> bool:
    """这一段是不是**课间休息**（压缩后要一起清掉的那一类）。

    不能直接复用 `_NON_STUDY`：那个集合是"不计入学习时长"，
      里面还有午休 / 吃饭 / 通勤 / 洗衣服 —— 它们是**用户自己的安排**，
      删掉就是丢信息（「12:00-14:00 午休」就这么被删过一次）。
      只有"学习段之间的歇口气"才是删学习段后该一起清掉的噪音。
    """
    s = str(seg or "")
    if any(w in s for w in ("午休", "午睡", "小睡", "睡觉")):
        return False
    return any(w in s for w in ("休息", "歇一下", "歇会儿", "打盹"))


def _drop_tail_rest(ln: str) -> str:
    """删掉「最后一个学习段之后」的休息段。

    为什么需要：输入里说「太满了」，把 21:10-21:40
      的数学删掉后，那一行剩下：
          - 20:00-21:00 学习英语
          - 21:00-21:10 休息
          - 21:40-21:50 休息        ← 只剩这一条，前面没有内容可休息
      用户看到「21:40-21:50 休息」会以为漏排了。休息是为学习段服务的，
      后面没有内容时它就是噪音。整行只有休息（比如 "12:00-13:00 午休"）时不动。
    """
    parts = _SEP_KEEP.split(_mask_paren_sep(ln or ""))
    kinds = []
    for i, part in enumerate(parts):
        if i % 2 == 1:
            kinds.append("sep")
            continue
        p = part.replace(_MASK, "，")
        if _SLOT_ANY.search(p):
            if _is_break_text(p):
                kinds.append("rest")
            elif any(w in p for w in _NON_STUDY):
                kinds.append("other")     # 午休/吃饭：自己的安排，既不是学习段也不是休息
            else:
                kinds.append("study")
        else:
            kinds.append("other")
    if "study" not in kinds:
        return ln
    last_study = max(i for i, k in enumerate(kinds) if k == "study")
    kept = [i for i in range(0, len(parts), 2)
            if not (i > last_study and kinds[i] == "rest")]
    out: list = []
    for n, i in enumerate(kept):
        out.append(parts[i].replace(_MASK, "，"))
        if n < len(kept) - 1:
            j = i + 1
            out.append(parts[j] if j < len(parts) else "，")
    return "".join(out)


# 模型编出来的「第 5 章」「Unit 3」「20 道真题」—— 用户没说过，就是它补的。
# 计划越具体越像真的，危害也越大：学生会照着一个不存在的章节去找。
_FAKE_PROGRESS = re.compile(
    # 「章节」必须排在「章」前面：模型很爱写「第 1 章节」，先匹配「章」会把
    #   「节」剩在句子里 —— 「完成第 1 章节」被剪成「完成节」（实际运行：
    #   「继续写论文，完成节」「重点关注引言和节」「完善节内容」全是这么来的）。
    r"第\s*[0-9一二三四五六七八九十百零两]+\s*(?:章节|章|单元|讲|篇|套|节)"
    r"|[Uu]nit\s*[0-9]+"
    r"|第\s*[0-9]+\s*(?:题|页)"
    # 只删数字与量词，把「阅读理解题」留下："20 道阅读理解题" -> "阅读理解题"。
    # 整段删掉会得到"完成"两个字，比原文更难读。
    r"|[0-9]+\s*(?:道|篇|套)\s*(?=阅读理解|完形填空|阅读|选择|填空|作文|真题|练习|题|卷)"
)
_PUNCT_RUN = re.compile(r"[，,、；;]\s*(?=[，,、。；;]|$)")

# 编出来的章节号删掉之后，用「这一 X」把话说完整（见 strip_fake_progress）。
# 只收**结构单位**：题 / 页 / 套是数量，换成"这一套"没有意义，优先删掉。
_UNIT_KEEP = {
    "章节": "这一章", "章": "这一章", "节": "这一节",
    "单元": "这一单元", "讲": "这一讲", "篇": "这一篇",
}

# 删完章节号留下的两个尾巴：「重点关注引言和。」（连词悬空）、
# 「继续写论文，完成。」（后半句只剩一个光杆动词）。
# 只处理**逗号后面**那一小截，不动整行；「复习高数」这种带宾语的照旧。
_DANGLING_CONJ = re.compile(r"(?:以及|和|与|及)\s*([。.！!]|$)")
_BARE_VERB_TAIL = re.compile(
    r"[，,]\s*(?:完成|写完|改完|检查|整理|复习|预习|看|读|写|做|练|背|过)"
    r"(?:内容|部分|一下)?\s*[。.！!]?\s*$")

# 章节号换成「这一章」之后，模型那句「重点复习这一章内容」就成了一句空话：
# 只说"复习这一章"，没给做法 —— 用户照着做还是不知道从哪下手。
# 实际运行：「帮我排个复习计划」第一天就是「操作系统复习，重点复习
#   这一章内容」。这行还是自检判"没写具体动作"的漏网之鱼（它带"复习"两个字，
#   不像占位词那么显眼）。
# 处理方式：保留「这一章」这个指代（模型给的信息不能丢），把它换成能照着做的
#   动作。整行只剩这一句时也要换，不能删成一条没有正文的时段。
_CHAPTER_FILLER = (
    r"(?:重点|主要|着重|集中|再|先)?\s*"
    r"(?:复习|看看|看一看|过|学|梳理)(?:一下)?\s*"
    r"(这一[章节单元篇讲])(?:\s*的)?\s*(?:内容|部分|知识点|东西)?\s*")
_CHAPTER_TAIL = re.compile(r"[，,]\s*" + _CHAPTER_FILLER + r"[。.！!]?\s*$")
_CHAPTER_ONLY = re.compile(
    r"^(\s*(?:[-·*•]\s*)?(?:\d{1,2}:\d{2}\s*[-–—~至到]\s*\d{1,2}:\d{2}"
    r"\s*[：:]?\s*)?)" + _CHAPTER_FILLER + r"[。.！!]?\s*$")


def strip_fake_progress(text: str, goal: str = "") -> str:
    """删掉模型编出来的章节号与题量；用户自己点过的不动。

    与竞赛包同一口径。`goal` 只用来做"这句是用户说的"的比对，不参与改写 ——
      「复习高数第 3 章」是需求原文时保留，模型自己加的「第 1 章」一律删掉。
    结构单位（章 / 节 / 单元 / 讲 / 篇）应换成「这一 X」再说，而不是整段删，
      不是整段删。整段删的后果是「继续写论文，完成。」——两小时的任务只剩三个字，
      用户看不出这两小时到底干什么；换成「完成这一章」既不带假编号，也还知道做什么。
      题 / 页 / 套这类数量词仍然直接删（留个"这一套"没意义）。
    """
    if not text:
        return text
    said = re.sub(r"\s+", "", goal or "")

    def repl(m: "re.Match") -> str:
        token = m.group(0)
        core = re.sub(r"\s+", "", token)
        if core in said:
            return token
        unit = re.sub(r"^第\s*[0-9一二三四五六七八九十百零两]+\s*", "", core)
        if unit == core and re.match(r"[Uu]nit", core):
            unit = "单元"                    # 「Unit 3」->「这一单元」，别留「做 的阅读」
        return _UNIT_KEEP.get(unit, "")

    out = []
    for line in text.splitlines():
        indent = line[:len(line) - len(line.lstrip())]
        body = _FAKE_PROGRESS.sub(repl, line[len(indent):])
        body = re.sub(r"[（(]\s*[)）]", "", body)      # 删空了留下的空括号
        body = _PUNCT_RUN.sub("", body)               # 「，。」这种连着的空标点
        body = _DANGLING_CONJ.sub(r"\1", body)        # 「引言和。」->「引言。」
        # 「引言和这一章」读着别扭：连词后面直接跟"这一章"就整段去掉。
        body = re.sub(r"(?:以及|和|与|及)\s*这一[章节单元篇讲]", "", body)
        # 「重点复习这一章内容」->「把这一章的内容过一遍，标出没懂的」
        body = _CHAPTER_TAIL.sub(
            lambda m: "，把%s的内容过一遍，标出没懂的" % m.group(1), body)
        _m_ch = _CHAPTER_ONLY.match(body)
        if _m_ch:
            body = (_m_ch.group(1) + "把%s的内容过一遍，标出没懂的"
                    % _m_ch.group(2))
        body = _BARE_VERB_TAIL.sub("。", body)        # 「写论文，完成。」->「写论文。」
        # 「做 Unit 3 的阅读」->「做 这一单元 的阅读」：换写之后两头会留空格。
        body = re.sub(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])", "", body)
        body = re.sub(r"[ \t]{2,}", " ", body).rstrip()
        out.append(indent + body)
    return "\n".join(out)


# 句首那些连接词/动词，剥掉之后剩下的才是"做什么"
_CLAUSE_LEAD = re.compile(r"^(?:先|再|然后|接着|之后|最后|开始|首先|其次|并且|同时)+")

# 时间窗：18-22点 / 18:00-22:00 / 晚上18点到22点
_WIN_DOT = re.compile(r"(\d{1,2})\s*[:：]\s*(\d{2})?\s*[-~—–到至]\s*(\d{1,2})\s*[:：]?\s*(\d{2})?\s*点?")
_WIN_RNG = re.compile(r"(\d{1,2})\s*[-~—–到至]\s*(\d{1,2})\s*点")

# 中文数字的**时间窗**与**时长**。
#
# 上面两条正则只认阿拉伯数字，于是大学生最常用的写法一个都进不来：
#
#     「晚上**八点到十点**学英语，先背**半小时**单词，再做**四十分钟**数学」
#         → 时间窗 None、任务段 0 个 → 配方整体失效 → 又交给模型心算
#         → 七天排出七种时刻（同一份计划里时刻不统一）
#     「每天学**一个半小时**英语」 → 每日量也丢
#
# 而这些恰恰是口语里比「18-22点」更常见的说法 —— 用户不可能为了用这个功能
# 改用阿拉伯数字。所以这里先做一次**局部归一化**，把口语时段翻译成
# "8:00-10:00"、"90分钟" 这种已有正则认得的形式，之后的逻辑一行都不用改。
#
# 只替换"X点到Y点"**整段**和"X小时/X分钟"——单个"一点"不动：
#   「再快一点」「精神一点」里的"一点"不是钟点，整段匹配天然把它们排除在外。
_CN_TS = r"([\d一二三四五六七八九十]{1,3})"
_CN_TS_SEG = re.compile(
    _CN_TS + r"\s*点\s*(半|[零一二三四五六七八九十]{1,3})?\s*[-~—–到至]\s*"
    + _CN_TS + r"\s*点\s*(半|[零一二三四五六七八九十]{1,3})?"
)
# 「一个半小时」→ 90 分钟（必须先于「半小时」，否则被"半小时"吃掉）
_CN_HOUR_HALF = re.compile(r"([一两二三四五六七八九十\d])\s*个?\s*半\s*个?\s*(?:小时|钟头)")
_CN_HALF_HOUR = re.compile(r"半\s*个?\s*(?:小时|钟头)")
_CN_HOURS = re.compile(r"([一两二三四五六七八九十]{1,3}|\d+)\s*个?\s*(?:小时|钟头)")
_CN_MINUTES = re.compile(r"([一两二三四五六七八九十]{1,3})\s*分钟")


def _cn_clock(tok: str, frac: str) -> int:
    """「八」+「半」→ 8*60+30；认不出返回 -1。"""
    h = _cn_to_int(tok)
    if not 0 <= h <= 24:
        return -1
    if not frac:
        mi = 0
    elif frac == "半":
        mi = 30
    else:
        mi = _cn_to_int(frac)
    if not 0 <= mi < 60:
        return -1
    return h * 60 + mi


def _norm_cn_time(s: str) -> str:
    """把中文口语的时间窗/时长改写成阿拉伯数字形式（只用于配方解析）。

        「八点到十点」   -> "8:00-10:00"
        「七点半到九点半」-> "7:30-9:30"
        「一个半小时」   -> "90分钟"
        「半小时」      -> "30分钟"
        「两小时」      -> "120分钟"
        「四十分钟」     -> "40分钟"
    """
    if not s:
        return s

    def _seg(m):
        a = _cn_clock(m.group(1), m.group(2) or "")
        b = _cn_clock(m.group(3), m.group(4) or "")
        if a >= 0 and b >= 0 and b <= a:
            # 「十二点半到一点半」= 12:30 → 13:30（跨中午，见 _fix_clock_range）
            b += 12 * 60
        if a < 0 or b < 0 or b <= a or b > 24 * 60:
            return m.group(0)
        return "{:d}:{:02d}-{:d}:{:02d}".format(a // 60, a % 60, b // 60, b % 60)

    s = _CN_TS_SEG.sub(_seg, s)
    s = _CN_HOUR_HALF.sub(
        lambda m: "{}分钟".format(_cn_to_int(m.group(1)) * 60 + 30), s)
    s = _CN_HALF_HOUR.sub("30分钟", s)
    s = _CN_HOURS.sub(
        lambda m: "{}分钟".format(_cn_to_int(m.group(1)) * 60), s)
    s = _CN_MINUTES.sub(lambda m: "{}分钟".format(_cn_to_int(m.group(1))), s)
    return s


def _clean_task_name(txt: str) -> str:
    """把「先学英语」「30分钟单词」这类片段清洗成任务名（去掉连接词与裸动词）。

    单字动词（学 / 练）必须一起剥：只剥「学习/练习」时，
      「先学大学英语」的名字仍是「学大学英语」，拼出来是「学习学大学英语」。
    """
    t = _CLAUSE_LEAD.sub("", (txt or "").strip())
    # 只剥**一个**动词：带 `+` 会把「练听力」剥成「力」（"练"剥掉后"听"又被当动词）。
    t = re.sub(r"^(?:学习|练习|复习|背|做|刷|写|读|看|听|学|练)", "", t).strip()
    return t.strip("的地吧了呢啊呀，。、 ")


def _fix_clock_range(a_min: int, b_min: int, s: str):
    """把口语钟点落到一天里的真实时刻。两个注意点都要修：

    ① **跨中午**：「十二点半到一点半」= 12:30 → **13:30**。
       按字面算 b(1:30) < a(12:30)，区间不成立；直接判「没有时间窗」会让配方丢失。
    ② **晚上语境**：「晚上七点半到九点半」= **19:30-21:30**，不是早上。
       用户不会把"晚上"两个字白说；不修的话，模型可能真排到 07:30。

    下午同理（「下午一点到三点」= 13:00-15:00）。没有时段词就原样返回。
    """
    if b_min <= a_min:                       # 跨中午 / 跨整点
        cand = b_min + 12 * 60
        if cand > a_min:
            b_min = cand
    if re.search(r"晚上|今晚|明晚|后晚|昨夜|夜里|夜间|傍晚|睡前", s):
        if 1 * 60 <= a_min < 12 * 60 and b_min <= 12 * 60:
            a_min += 12 * 60
            b_min += 12 * 60
    elif re.search(r"下午|午后", s):
        if 1 * 60 <= a_min < 7 * 60 and b_min <= 12 * 60:
            a_min += 12 * 60
            b_min += 12 * 60
    return a_min, b_min


def parse_time_recipe(goal: str):
    """认出输入里说的「时间配方」：时间窗 + 每段学多久 + 中间休息多久 + 剩下的时间干什么。

    为什么必须在后端算：
       输入「下周晚上 18-22 点，每次学习完休息 10 分钟，**先学大学英语 60 分钟**，
       再学**高等数学 30 分钟**，剩余时间练习 WPS」。这是个**算术题**，不是创作题。

       模型排出来（同一天）：
           18:00-19:00 大学英语 / 19:10-19:20 休息 / 19:30-20:00 高等数学 / 20:30-21:00 WPS
       ① 19:00-19:10 凭空消失，19:20-19:30 也没有着落；
       ② 高等数学被挪到 19:30，而不是 19:10；
       ③ WPS 只写到 21:00 —— 用户明明说到 22 点，剩下一小时没了；
       ④ 而且**七天里写法还不一样**（另一天是 19:50-22:00 才对）。
       根因不是模型"不听话"，是让它**心算一串加法**：60+10+30+10+…。它会算，但不会天天算对。

       所以这里直接把时间算成绝对时刻表，让它**抄**，而不是算。

    Returns:
        dict（见下方各键）或 None（用户没给配方，正常流程不受影响）。
    """
    # 先把中文口语时段/时长归一化（八点到十点 → 8:00-10:00，
    #    半小时 → 30分钟）。不归一化的话，下面所有正则对"八点到十点"完全不可见，
    #    配方整体失效 —— 而这是学生最常用的说法，见 _norm_cn_time 的注释。
    s = _norm_cn_time(str(goal or ""))
    if not s:
        return None

    start_min = end_min = None
    m = _WIN_RNG.search(s)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        if 0 <= a <= 23 and 0 <= b <= 24:
            a_min, b_min = _fix_clock_range(a * 60, b * 60, s)
            if a_min < b_min <= 24 * 60:
                start_min, end_min = a_min, b_min
    if start_min is None:
        m = _WIN_DOT.search(s)
        if m:
            a = int(m.group(1)); ah = int(m.group(2) or 0)
            b = int(m.group(3)); bh = int(m.group(4) or 0)
            a_min, b_min = _fix_clock_range(a * 60 + ah, b * 60 + bh, s)
            if 0 <= a_min < b_min <= 24 * 60:
                start_min, end_min = a_min, b_min
    if start_min is None:
        return None

    # ② 每段之间休息多久（用户不说就 0）
    rest = 0
    m = re.search(r"休息\s*(\d{1,3})\s*分钟", s)
    if m:
        rest = max(0, min(60, int(m.group(1))))

    # ③ 按标点切句，认「<做什么><N>分钟」；「休息10分钟」这一句不算任务
    tasks = []
    for clause in re.split(r"[，,。；;、\n]", s):
        mc = re.search(r"(\d{1,3})\s*分钟", clause)
        if not mc:
            continue
        body = clause[:mc.start()]
        if "休息" in body:
            continue
        # 口语里"做什么"常放在时长**后面**：「先背半小时单词」归一化后是
        #    「先背30分钟单词」—— 时长前只剩"先背"，剥掉动词就没名字了；
        #    真正的宾语"单词"在时长后面。只看前半段 → 名字空 → 整条被丢掉
        #    → 两个任务变 0 个 → 配方整体失效。所以两段拼起来再清洗。
        # 拼完还要在「再/然后」处截断：「背30分钟单词再做题」里的"做题"
        #   是**下一件事**，混进名字会变成「单词再做题」。
        #   截断前要先把 body 开头的「再/先」剥掉，否则「再练30分钟听力」
        #     会在第 0 个字符就切开，切出空串 —— 整条任务被丢掉，
        #     于是「先做40分钟数学，再练30分钟听力」只剩数学一段。
        _b = _CLAUSE_LEAD.sub("", body.strip())
        seg = re.split(r"(?:再|然后|接着|之后)", _b + clause[mc.end():])[0]
        name = _clean_task_name(seg)
        if not name:
            name = _clean_task_name(body)
        dur = int(mc.group(1))
        if len(name) >= 1 and 5 <= dur <= 240:
            tasks.append({"name": name, "minutes": dur})
    # 只有 1 段也认：用户常说「晚上八点到十点背单词」——
    #   只有一件事，但时间窗是明确了，仍然要固定成绝对时刻，别交给模型自由发挥。
    if not tasks:
        return None

    # ④ 剩余时间做什么
    filler = ""
    m = re.search(r"(?:剩余|剩下|其余|多余|剩下的)的?\s*(?:时间|时段)?\s*([^\s，,。；;]+)", s)
    if m:
        filler = _CLAUSE_LEAD.sub("", m.group(1).strip())
    if not filler:
        # 「先背**半小时**单词**再做题**」——后一件事用户没给时长，
        #    那就是"剩下的时间做它"。filler 只认"剩余/剩下"这几个词时，
        #    于是整张表只有 30 分钟，窗口里还空着 90 分钟没人管，
        #    模型只能自己补 —— 又会补出每天不一样的时刻。
        m = re.search(r"(?:再|然后|接着|之后)\s*([^，,。；;\n]{2,12})", s)
        if m:
            _t = _CLAUSE_LEAD.sub("", m.group(1)).strip()
            _t = re.sub(r"^\d{1,3}\s*分钟", "", _t).strip()
            if _t and "分钟" not in _t:
                filler = _t

    # ⑤ 算绝对时刻（这就是那几个加法，一次算对，七天照抄）
    blocks = []
    t = start_min
    truncated = False
    for i, task in enumerate(tasks):
        if t + task["minutes"] > end_min:
            truncated = True
            break
        blocks.append({"start": _hhmm(t), "end": _hhmm(t + task["minutes"]),
                       "what": "学习" + task["name"], "kind": "study"})
        t += task["minutes"]
        # 休息要插在"后面还有内容"的时候 —— 包括**下一项是「剩余时间」那一项**。
        #   输入里说的是「每次学习完中间休息 10 分钟」，不是"两个任务之间"：
        #   漏掉最后一个学习段后面的休息，WPS 就会提前 10 分钟起（19:40 而不是 19:50），
        #   而用户截图里第一天写的正是 19:50 起 —— 自己和自己对不上。
        has_next = (i < len(tasks) - 1) or bool(filler)
        if has_next and rest and t + rest <= end_min:
            blocks.append({"start": _hhmm(t), "end": _hhmm(t + rest),
                           "what": "休息", "kind": "rest"})
            t += rest
    if filler and t < end_min:
        blocks.append({"start": _hhmm(t), "end": _hhmm(end_min),
                       "what": filler + "（剩余时间）", "kind": "filler"})
        t = end_min
    if not blocks:
        return None
    return {"start": _hhmm(start_min), "end": _hhmm(end_min),
            "rest": rest, "blocks": blocks,
            "filler": filler, "truncated": truncated}


def format_time_recipe(recipe: dict, days: int) -> str:
    """把算好的时刻表写成让模型**照抄**的几行字。"""
    lines = "\n".join("   {} - {}  {}".format(b["start"], b["end"], b["what"])
                      for b in recipe["blocks"])
    tail = ""
    if recipe["filler"]:
        tail = (f"   · 最后一项「{recipe['filler']}」要一直排到 {recipe['end']}，"
                f"不要提前收尾。\n")
    return (
        f"\n★ 用户给了**明确的时间配方**。下面这张表我已经替用户算好，"
        f"**时间一个字都不要改，也不要自己重新分配**：\n"
        f"{lines}\n"
        f"{tail}"
        f"   要求：\n"
        f"   ① 上面 {days} 天里的**每一天**都按这张表排，一天都不许漏；\n"
        f"   ② 不许写「自由学习」「机动时间」「自行安排」这类占位词 —— "
        f"每一项都要有明确内容；\n"
        f"   ③ 只在时间窗 {recipe['start']}-{recipe['end']} 内排，窗外不排；\n"
        f"   ④ 若某天这个时段确实有课（工具返回的 busy 里有），就在那天写「此时段有课，跳过」，"
        f"**不要为了凑数把时间挪到别处**；\n"
        f"   ⑤ 用户点名要这么排，所以「每周留半天机动」「拆成 1~2 小时」这两条**不适用**。\n"
    )


# ===========================================================================
#  学校规定 / 办事流程 / 学期时间 —— 「文档题」判据与作答
# ===========================================================================
# 从竞赛树同步过来（那边 做的）。
#   问「休学要准备什么材料」若走排计划，会去调课表工具、交一份学习计划 —— 答非所问。
#
# 判据分三层，比"一个大正则"更好维护，也更好解释：
#   ① `_DOCS_STRONG`   —— 出现就一定是文档问题（这些词在排计划里不会出现）
#   ② `_DOCS_QUESTION` —— 疑问形态（怎么办 / 几点 / 多久 / 在哪 …）
#   ③ `_DOCS_OBJECT`   —— 学校事务对象（校园卡 / 食堂 / 医保 …）
#   ②+③ 同时成立才算，避免「怎么提高效率」这种被拉进文档问答。

_DOCS_STRONG = re.compile(
    # 学籍异动与考务
    r"休学|复学|退学|转专业|辅修|重修|缓考|查卷|免听|旁听|"
    r"学分(?:认定|置换|互认|转换)|奖励成绩|"
    # 证明与证书
    r"学位证|毕业证|证明书|在读证明|成绩单|均分证明|"
    # 教务系统与教室
    r"教室借用|多媒体教室|一站式服务平台|教务系统|学籍异动|微专业|"
    # 时间安排（校历）
    r"校历|寒假|暑假|"
    r"(?:第一|第二|第三|1|2|3|这|本|下)学期|"
    r"中秋|国庆|元旦|清明|端午|劳动节|春节|元宵|"
    r"第\s*\d+\s*周(?:是|在|从|几|哪)|"
    # 「我挂了高数」是陈述，没有疑问词；但下一句想问什么很清楚 ——
    #   补考还是重修。落到 unclear 会回「这句我没看懂」，而重修流程就在库里。
    r"挂科|挂了[^，。？?]{0,6}(?:课|科|数学|英语|物理|化学|高数|线代|概率|计组|四级|六级)|"
    # 综测（素质测评）：这个词在排计划、讲方法里都不会出现，出现就是查规定。
    #   「素质测评包括哪几部分」没有「怎么/几点」这类疑问词，只靠 ②+③ 会落到
    #   unclear，回一句「这句我没看懂」—— 而答案就是三张评分表。
    r"综测|素质测评"
)

_DOCS_QUESTION = re.compile(
    r"怎么办|怎么弄|怎么申请|怎么办理|怎么补|怎么开|怎么查|怎么报销|怎么"  # 「怎么」垫底，靠对象兜住
    r"|几点|多久|多长时间|在哪|去哪里|去哪个|要带|需要什么|要什么|"
    r"|什么时候|几号|哪天"
    # 「校医院电话」「校园报警电话」「心理热线」——问的是联系方式，手册里有。
    #   这几个词必须在表里，否则「校医院电话是多少」被当成排计划，回了一份
    #   「你的时间表里没有课…」；「校医院电话」直接落到 unclear。
    r"|电话|号码|联系方式|热线|值班电话"
    # 「当班委能加几分」「志愿时长加多少分」——问的是分值，手册里有表。
    #   缺这一条时这两句既没有「怎么」也没有「几点」，落到 unclear。
    r"|几分|多少分"
    # 「能加两次吗」「志愿时长算不算」「细则不一样听谁的」——问的是分值口径，
    #   句子里没有「怎么/几点」，也没有「几分」。
    r"|能加|能算|加两次|算不算|算吗|听谁|以谁为准|谁说了算"
)

# 语料兜底用：句子的「问法形态」与「明确的查资料动作」。
# 词表永远列不全（各篇的「常问」有 256 条，光靠枚举写不完）。既然每篇开头
#   都写了学生怎么问，就让语料自己判断"这是不是在问手册里的事" —— 见
#   `route_of` 末尾的兜底。这两个正则只管**不要把排计划/求方法抢走**：
#   · 形态：至少像个问句（怎么/在哪/几点/吗/谁…）；
#   · 动作：确凿的查资料说法（要带什么/电话/怎么办），即使句子里有「考试」
#     这种会被 intent_of 判成 plan 的词，也仍该去查手册。
_DOCS_Q_SHAPE = re.compile(
    r"怎么|怎样|如何|在哪|哪儿|哪里|几点|多久|多少|什么时候|哪天|"
    r"要带|需要|要不要|能不能|可不可以|可以|吗|呢|谁|哪个|哪家|什么|哪几|"
    r"几号|几分|多长|几天|几本|几楼|几层|哪一?层|几次|几个|电话|热线|号码|联系方式|"
    r"连不上|登不上|打不开|用不了|上不了|没网"
)
_DOCS_LOOKUP = re.compile(
    r"要带|带什么|需要带|几点|多少分|电话|号码|热线|在哪|到哪|哪个|哪家|"
    r"几本|几楼|几层|哪一?层|怎么办|怎么申请|怎么报名|怎么查|怎么借|怎么还|"
    r"怎么续|怎么用|怎么进|怎么充|怎么取|怎么寄|怎么占|占座|"
    r"连不上|登不上|打不开|用不了"
)

# **请假这一族只有一个来源**。
#
# 「怎么请假」走文档路会被判"手册没写"、
# 可换成「怎么请**病**假」又全错 —— 答的是《休学手续办理流程》：
# 「如因病申请休学…凭**离校通知**办理好离校手续后离校」。问病假，答退学。
#
# 根因不是某一处写错，而是**同一族词要在两个词表里各写一遍**：
#   · `_DOCS_OBJECT` 决定这句话进不进文档路；
#   · `_DOC_ACTION` 决定"问的动作在片段里有没有出现"，进而决定拦不拦。
#   「请假」两个字写进了两张表，而「请病假」里没有连续的"请假"二字
#   （请-病-假）—— 两张表**同时**漏，绕过了两道闸。
#
# 判据写成固定词，就一定有下一个说法绕过去。所以这一族收成一个常量，
# 两张表都引用它：以后加「产假」「丧假」，只改这一行。
_LEAVE_PAT = (r"请.{0,2}假|销假|补假|病假|事假|婚假|产假|陪产假|丧假|病退")


_DOCS_OBJECT = re.compile(
    r"休学|复学|退学|转专业|辅修|重修|缓考|查卷|免听|旁听|学分|学位|毕业|证明|"
    # 绩点 / 挂科：手册里一篇都没有，但它们仍是「学校怎么说」的问题。
    #   不进对象表 -> 「绩点怎么算」落 unclear，回「这句我没看懂」；
    #   进来 -> 文档路如实说「手册没写，问教务处」。后者才是实话。
    r"成绩|绩点|GPA|挂科|不及格|教室|教务|学籍|校园卡|学生证|图书|食堂|宿舍|医保|报销|报修|"
    r"奖学金|助学|贷款|交流|留学|选课|退课|实习|毕业设计|档案|户口|"
    # 手册里真有、但对象词没跟上的：校医院/医务室（《校园服务电话与校医院》）、
    #   快递/驿站（《快递收寄指南》）、心理咨询、座位/占座（《图书馆专座管理办法》）。
    #   缺一个词，那类问题就会被当成"要不要排计划"处理。
    r"校医院|医务室|医院|快递|驿站|心理咨询|报警|专座|座位|占座|"
    # 收窄：`上课` / `考试` 太泛 —— 「下周一开始上课吗」是看课表，
    #   「下周要考试了」是陈述，两句都被拖进文档路。收窄为事务性说法，并补「四六级 / 报名」。
    r"开学|放假|注册|报到|考试安排|考试时间|补考|缓考|考务|四六级|报名|"
    # 语料扩到 29 篇时暴露：库里已有《校园网准入系统密码找回方法》，
    #   但「校园网密码忘了怎么办」判不成文档题，落到 plan 去排了一份学习计划。
    #   补的是**对象词**，不是问法 —— 问法那层已经够了。
    r"校园网|上网认证|网络密码|一卡通|完美校园|开水房|专座|自习室|研修间|"
    # 语料里已经有的「小事」，对象词却没跟上 —— 缺一个词，那类问题就会被
    #   当成"要不要排计划"处理。补的都是**库里真有的篇目**：
    #   微专业/学籍异动（新教务系统）、研讨间（空间使用）、
    #   借还机/自助借（自助借还）、场地/报告厅（场地借用）。
    r"微专业|学籍异动|研讨间|借还机|自助借|场地|报告厅|"
    # **学生最常问、而语料里一篇都没有**的那几件事。
    #   根因：`_is_docs_question` 要「疑问形态 + 学校事务对象」两个都命中。
    #   「怎么请假」有「怎么」，但「请假」不在对象表里 -> 判不成文档题 ->
    #   落 `plan`（Agent 循环里模型自己调 search_campus_docs）**绕过了
    #   `_missing_actions` 的拦截** -> 模型照着休学/退学流程编了一套请假流程。
    #   对照：「奖学金怎么申请」里的「奖学金」本来就在表里，所以它走文档路、
    #   被正确拦住。**同一件事会不会被编，取决于对象词在不在表里** —— 太脆。
    #
    #   补进来之后它们统一走文档路：检索为空 -> 直接说"手册没写"（不调模型）；
    #   检索到同主题的别的流程 -> `_missing_actions` 硬拦（也不调模型）。
    r"请假|销假|补假|免修|转学|换宿舍|调宿舍|退宿|住宿|"
    # 就业与场馆：库里没有对应的流程篇，但**恰恰要进文档路** ——
    #   「三方协议怎么签」落在兜底时，回的是"这句我没看懂"
    #   而它实际是问学校流程。进了文档路至少能说「手册没写，问就业指导处 0591-83969197」。
    r"三方协议|就业协议|签约|就业|档案派遣|"
    r"体育馆|体育场馆|校车|班车|"
    # 素质测评（综测）这一族：三张评分表里全是「几分」的事。
    #   「当班委能加几分」「文明宿舍能加分吗」在对象表里没有词时，
    #   会被当成普通闲聊落到 unclear，而答案就是德育/智育/体美劳三张表。
    r"综测|素质测评|德育|智育|美育|劳育|第二课堂|悦跑|无偿献血|志愿服务|"
    r"文明宿舍|社会实践|加分|扣分|班委|学生干部|"
    # 请假这一族统一从 `_LEAVE_PAT` 取（见上面的说明）。
    #   写死「请假」会让「请病假 / 事假」漏出去 —— 它们字面上没有连续的"请假"。
    + _LEAVE_PAT
)


# 状态诊断（走神 / 拖延 / 效率低…）：归 explain，不进文档路
_STATE_HINT = re.compile(
    r"走神|分心|静不下|拖延|效率.{0,4}低|记不住|背不下来|学不进去|学不下去|"
    r"坚持不下|坐不住|提不起|没动力|注意力")

# 明确的"帮我排一份计划"：即使出现「考试」「放假」这类对象词，也该进 plan
_PLAN_HINT = re.compile(
    r"(?:帮我|给我|替我|帮忙).{0,6}(?:排|安排|规划|制定|列|做).{0,4}(?:计划|安排|日程|方案|复习)"
    r"|(?:排|安排|规划|制定).{0,4}(?:一周|本周|这周|下周|明天|今天|复习)")


# 综测三张表里逐项列出的加/扣分事由。学生问这些事很少带「综测」二字
#   （「六级过了加几分」「实用新型专利加多少」），对象词跟不上就落不到文档路。
#   这些名词不能直接塞进 `_DOCS_OBJECT`：`论文` 一进表，「周三交论文」也从
#   plan 被拖进文档路（它有交付物、有截止日，本该排计划）。
#   所以拆成两半，**同时命中才算**：问的是分值口径 + 问的是表里真有分值的事由。
_ZONGCE_SCORE = re.compile(
    r"加分|扣分|加几分|扣几分|加多少|扣多少|多少分|分值|上限|"
    r"能加|能算|算不算|算吗|听谁|以谁为准")
_ZONGCE_ITEM = re.compile(
    r"专利|论文|竞赛|比赛|建模|获奖|等奖|奖项|奖|献血|志愿|荣誉|表彰|"
    r"干部|岗位|职务|细则|处分|记过|警告|通报|留校察看|"
    r"校运会|运动会|演出|破纪录|卫生检查|宿舍卫生|四级|六级|二课|悦跑|讲座|科研|大创")


def _is_docs_question(s: str) -> bool:
    """这句话是在问**学校的规定 / 流程 / 时间安排**吗？

    为什么不是一个大正则：「图书馆几点开门」「宿舍报修怎么弄」这类
      **该答"手册里没写"**的问题，若落到规划 Agent，会回一张作息表 ——
      问的是图书馆几点开门，收到「08:00-10:00 学习专业课内容」，
      比说"不知道"更糟。改成「强特征 OR（疑问形态 + 学校事务对象）」后，
      这类问题能进文档路，由 `ask_docs` 明确告诉用户手册里没写、该问谁。
    """
    s = s or ""
    # 状态诊断归 explain、明确的"帮我排计划"归 plan，都别进文档路
    if _STATE_HINT.search(s):
        return False
    if _PLAN_HINT.search(s):
        return False
    if _DOCS_STRONG.search(s):
        return True
    if _ZONGCE_SCORE.search(s) and _ZONGCE_ITEM.search(s):
        return True
    return bool(_DOCS_QUESTION.search(s) and _DOCS_OBJECT.search(s))


# ---------------------------------------------------------------------------
# 单工具直答（第六类路）—— 「今天天气怎么样」「博文楼在哪」「XX 是谁教」
# ---------------------------------------------------------------------------
# 典型错法：
#   · X03「今天天气怎么样」→ 调了 get_weather + get_timetable + find_free_slots；
#   · X04「博文楼在哪」    → 一个正确工具都没调，调的是 get_timetable + find_free_slots，
#                            最后交出一份作息计划。
#   根因：「这两句连五条路都不匹配，只能落 plan」，而 plan 的入口就是
#   「先把课表和空档查一遍」，于是问路也被当成要排计划。
#
#   提示词里加「寒暄别调工具」不生效（多余调用率仍为 100%）：模型对"我在干什么"
#   的理解来自整段提示词的角色设定，末尾一条禁令压不过它。
#   **在代码层判出来、只跑一个工具**，才是确定性的修法。

# 「今天几号 / 今天星期几 / 现在几点」—— 答案在代码里，不用查任何东西。
# 必须**窄**：「几号」在「几号楼上课」里是"哪一栋"，不是日期；
#    「几点」在「明天几点上课」里问的是课表。所以下面要求"问句里没有别的事"。
_CLOCK_Q = re.compile(
    r"^(?:请问)?(?:今天|现在|当前)?(?:是)?(?:几号|几月几号|几月几日|日期|"
    r"星期几|周几|礼拜几|几点了|几点钟?了?|什么时间|现在时间)[\s?？。！!~]*$"
)

# 「开学第几周了 / 这周是第几周」—— 同一类：答案在代码里（SEMESTER_START 算出来的）。
# 补。「开学第几周了」落到了**文档路**，模型从校历片段里
#   抄了「第19周」（那是期末周），答成"目前是第19周"。真实是第 7 周。
#   这类"当前状态"最不该靠检索：校历里每一周都写着"第 N 周"，检索到哪句
#   完全看运气，而正确答案是一个减法。
#
# 必须排除「第几周上」：那是问某门课上到第几周（`_COURSE_DETAIL_Q` 管），
#    不是问"现在是第几周"。所以这里用全串锚定，不在中间开口子。
_WEEK_NO_Q = re.compile(
    r"^(?:请问|那么|那)?(?:现在|今天|当前|这周|本周|这个星期|本学期|这学期|开学)?"
    r"(?:是|已经|到)?第\s*几\s*周(?:了|啊|呀|呢|啦)?[\s?？。！!~]*$"
    r"|^(?:请问)?(?:现在|这周|本周|本学期|这学期|开学)是?第\s*几\s*周"
)

# 「上午几点上课 / 第一节课几点 / 课间多久 / 早八几点」——问的是**全校作息表**，
# 不是某门课。语料补了《上课作息时间》之后，这类问句要能被判成
# 文档题去查它；在此之前「上午几点上课」被 `_COURSE_DETAIL_Q` 的「几点上」
# 接走，答的是「课表里没有这门课」。
# 必须带时段/节次这类标记：「计组几点上」「高数什么时候上」问的是某门课，
#    仍然走 course，不能在这条抢走。单独的「调整作息」是计划题，也不命中。
_CLASS_TIME_Q = re.compile(
    r"作息(?:时间|表)|(?:上课|下课)时间表|"
    r"(?:上午|下午|晚上|早上|中午|第一节课|第[一二三四五六七八九十]{1,3}节|第几节|一节课|早八|晚课|课间|放学)"
    r"[^，。？?]{0,10}(?:几点|多久|多长时间|多长|上到|下课|上课)|"
    r"(?:几点|多久)[^，。？?]{0,6}(?:放学|下课)|"
    r"(?:上课|下课)时间(?:是|为|从)"
)


def is_class_time_question(s: str) -> bool:
    """问的是全校作息（第几节几点、课间多长），而不是某一门课。"""
    return bool(_CLASS_TIME_Q.search(s or ""))

_WEATHER_Q = re.compile(
    # 扩口径：学生问天气很少说「天气怎么样」，多是「多少度」「要带伞吗」
    #   「雾霾大不大」「明天降温吗」。这些若落 plan，会去排一张学习计划。
    #
    # 再补一类：「有雨吗 / 有雪吗 / 雨大不大」。
    #   「未来三天有雨吗」判成 None（既不匹配「下雨」也不匹配「天气」），
    #   于是掉进 plan 分支、由模型现写答案 —— 而同一个问题换个说法
    #   「未来三天下雨吗」就走 quick。**同一件事两种说法走两条路**是最难查的错，
    #   所以这里把"有雨/有雪/雨吗/雪吗/雨大"这几种口语形态补齐。
    #   不要退化成单独一个「雨」字：「雨课堂的作业在哪交」会被当成天气。
    r"天气|下雨|下雪|有雨|有雪|雨吗|雪吗|雨大|雨小|雨夹雪|"
    r"气温|温度|几度|多少度|冷不冷|热不热|带伞|拿伞|伞|"
    r"风力|大风|台风|雾|霾|紫外线|降温|升温|闷热|潮湿|穿什么衣服|"
    # 补「外套/加衣/减衣」：「今天要穿外套吗」没进天气路，
    #   落到 plan 由模型自由作答，它答「阴 26℃，建议您今天穿外套」——
    #   26℃ 让人穿外套，这个建议本身就不对。走模板会经过 `_wx_feel_hint`
    #   的 29/22/16℃ 分档，同一句话得到的是「有点热，穿轻薄透气的」。
    r"外套|加衣服|减衣服|穿衣服|带外套"
)
# 「我发烧了」「不舒服」「感冒了」——**身体不适**，不是要排计划。
#
#   这类句子若落到 `unclear`，半夜发烧的人收到的不是校医院电话，而是
#   一句「这句我没看懂」；24 小时值班号和地图点位其实都在。
#
#   判据要排掉两类**别扭说法**，否则误伤比漏判更烦人：
#     ① 情绪上的"难受"（心里难受 / 焦虑 / 压力大）→ 归情绪陪伴，不是校医院；
#     ② 拿身体词打比方（「这道题让我头疼」「这个 bug 看得我眼睛疼」）→ 有学习
#        对象，归 explain/plan。所以只要句子里出现学习对象词，就不判 clinic。
_CLINIC_Q = re.compile(
    r"生病|发烧|发热|感冒|咳嗽|嗓子疼|嗓子痛|喉咙疼|喉咙痛|头疼|头痛|"
    r"肚子疼|肚子痛|腹痛|胃疼|胃痛|拉肚子|腹泻|呕吐|想吐|恶心|"
    r"头晕|中暑|崴脚|崴了|扭伤|扭到|扭了|受伤|流血|出血|过敏|牙疼|牙痛|"
    r"眼睛疼|眼睛痛|不舒服|浑身疼|浑身酸|发炎|伤口|摔伤|摔了|烫伤|烫了|"
    # 「我腿断了」「骨折了怎么办」若落 unclear，用户收到的是一句「没看懂」。
    #   受伤类最常见的两种说法就是断了和骨折，一个都得认。
    r"骨折|骨裂|断了|抽筋|割伤|擦伤|淤青|肿了|"
    r"吃药|买药|看医生|去医院|看校医|食物中毒"
)
_CLINIC_NOT = re.compile(
    r"心里|情绪|难过|焦虑|抑郁|烦|压力|失眠|"
    # 「网断了」「充电线断了」也含断了 —— 那是报修，不是骨科。
    # 「网断了」不是「断网」—— 词序一反就漏，所以这里用「网/电/线 + 几个字 + 断」。
    r"断网|断电|断线|信号|网速|数据线|充电线|"
    r"(?:网|电|线|宽带|路由)[^，。？?]{0,3}断|"
    # 「手机摔了」「杯子摔了」也含摔了 —— 那是维修或换新，不是摔伤。
    r"手机|屏幕|电脑|杯子|碗|花瓶|耳机|键盘|"
    # 「上课」**不排除**： 「生病了还能去上课吗」正该答"上不了就跟辅导员说"，
    #   把它排掉时，这句落到文档路，回的是「手册里没有写这一条」。
    r"题|作业|考试|论文|代码|实验|报告|复习|课程|学习|成绩|课表"
)

# 「学校有游泳馆吗」「我想游泳」「能游泳吗」——问的是**场馆本身**。
#   「游泳馆在哪」已经走 place（地图上有独立点位），这里只接没有位置词的说法：
#   这类句子若落到 unclear / plan，会回一句「没看懂」，或者排出一份作息表。
#   「游泳课在哪上」要留给 course（课表里那门课），所以带「课」的不进这里。
_POOL_Q = re.compile(r"游泳馆|游泳池|游泳")
_POOL_NOT = re.compile(r"课|考试|作业|论文|题|比赛|社团|训练队")

# 「在哪 / 怎么走」——问的是**空间位置**，答案在地图，不在课表
#
# 「在哪」后面跟动作，问的就**不是位置**（离线评测逼出来的）：
#   「校历在哪看」「成绩单在哪打印」——学生问的是"去哪个系统/找哪个部门"，
#   那是文档题。`_WHERE_Q` 只写 `在哪` 时，这两句全被当成问路，
#   于是「校历在哪看」会去查楼名表，然后答「校园教学楼表里没有『校历』」。
#   所以后面必须挂一个动作负向断言：跟在「看/打印/办/领…」后面的「在哪」不算位置。
#   `在哪(?!儿)` 里那个负向是为了让「在哪儿」不被「在哪」抢先匹配掉
#      （交替分支先匹配先赢，否则「在哪儿看」会走到「在哪」这一支再回溯成功）。
_WHERE_Q = re.compile(
    r"(?:在哪儿|在哪(?!儿))"
    r"(?!看|打印|办|领|拿|查|下载|找|开|交|盖|申请|预约|报|签|考|学|上|借|还|要|弄)"
    r"|怎么走|怎么去|怎么到|从.{1,10}到.{1,10}怎么|哪个楼|哪栋|几号楼|哪个校区"
    # 「到哪拿 / 去哪取 / 上哪领」。
    #   「快递在哪取」能答（走地图点位），换一个字说「快递到哪拿」就落到文档路，
    #   答「手册里没有写快递取件的具体位置」—— 同一件事，两种说法两种结果，
    #   用户只会觉得"它时好时坏"。
    #   这一支**不能**复用上面那个负向断言：那里排除的是「拿/领」，
    #     可「到哪拿」的"拿"恰恰是**去了要做的动作**，不是"怎么查看"。
    #     但要排除的换成了另一批 —— 「到哪**查**」「到哪**办**」「到哪**打印**」
    #     问的是去哪儿办手续，那是文档题，不要答成地图。
    r"|(?:到|去|上|往)\s*哪(?:儿|里)?(?!个|门|种|些|位|条|款|天|日|号|节|周|月|年"
    r"|一(?:天|日|号|节|周|月|年))"
    r"(?!看|打印|办|查|下载|找|开|交|盖|申请|预约|报|签|考|学|选|借|还|要|弄)"
)
# 但同样是「在哪」，问的若是**规定/时间/手续**，那就是文档题，不是导航题：
#   「图书馆几点开门」「报到在哪办」→ 手册里查，不要答成地图
_WHERE_NOT = re.compile(r"几点|开放时间|什么时候|预约|申请|手续|材料|规定|流程|办理|要带")

# 距离 / 路线题：「走过去要多久」「从知行楼到博文楼多远」。
# 必须排在 place **前面**：这类句子也含地点，但问的是距离。
#   判给 place 只会答「博文楼在南区」—— 而那句用户上一轮就听过了。
_ROUTE_Q = re.compile(
    r"(?:走|步行|骑|坐车|开车)(?:过去)?(?:要|得|需要?)?\s*"
    r"(?:多久|多长时间|多远|几分钟|多少分钟)"
    r"|(?:到|去).{0,12}?(?:要多久|多远|几分钟|多长时间)"
    r"|多远|几分钟能到"
    r"|怎么走|怎么去|怎么到"
    # 箭头写法：「知行楼→博文楼 几分钟」不含「走/到/去」，不单独收录会落 plan
    r"|(?:→|->|⇒).{0,16}(?:几分钟|多远|多久|多长时间)"
)

# 「哪个食堂离图书馆最近」——多目标比较题。
# 必须**同时**出现类目词与「最近/离/附近」：只用「哪个 + 类目」会吃掉
#   「哪个食堂好吃」，而那类问题要的是评价，不是距离。
_NEAREST_CAT = (r"食堂|餐厅|宿舍|自习|超市|便利店|快递|停车|打印|操场|游泳馆?")
_NEAREST_Q = re.compile(
    r"(?:离|距).{1,12}(?:最近|最远|近)"
    r"|(?:最近|最远)的?(?:" + _NEAREST_CAT + r")"
    r"|(?:" + _NEAREST_CAT + r").{0,8}(?:最近|最远)"
    r"|(?:" + _NEAREST_CAT + r")?.{0,4}(?:附近|周边|旁边|周围).{0,6}(?:" + _NEAREST_CAT + r")"
)

# 「某门课的老师 / 教室」——课表里查得到，查课表就够，不该顺带排计划
_COURSE_DETAIL_Q = re.compile(
    r"哪位老师|哪个老师|谁教|老师是谁|任课|授课老师|在哪上|哪间教室|哪个教室|第几节上|"
    # 扩口径：「计组几点上」「高数什么时候上」既不命中「几点上课」
    #   （那句问的是今天有没有课），也不命中上面任何一个，于是落 plan 排了计划。
    r"几点的?上|几点钟?上|什么时候上|周几上|星期几上|第几周上"
)

# 「第 N 节是哪门课 / 在哪上」——**节次**是课表里的一列，答案只能查课表。
# 只覆盖 `_COURSE_DETAIL_Q` 里那几条「第几节上 / 在哪上」时，
#   「下周三第几节、在哪」这种**把两个问法并在一句**的说法两边都不命中，
#   落到 `_WHERE_Q` 的「在哪」→ place → 拿「下周三第几节」去查楼名表，答：
#   「校园教学楼表里没有『下周三第几节』。它可能是宿舍、食堂这类生活设施」。
#   而这句话正是功能清单里写给用户照抄的示例 —— 抄一遍就撞墙。
#   节次问句必须在 place **之前**认出来（见 quick_kind 里的顺序）。
#   和 routers/planner.py 的 `_period_reply` 是同一份：定义在这里，
#   那边 import 过去，改一处即可（两处各写一份时，一处改了另一处会静默失效）。
#   「第几节」也要认：那是"我不知道第几节，你把这天各节列给我"，
#   同样只有课表答得出来（见 `_period_reply` 里的「几」分支）。
_CLASS_PERIOD_Q = re.compile(r"第\s*([一二三四五六七八九十几]{1,3}|\d{1,2})\s*节")

# 「这学期有哪几门课 / 我一共几门课 / 课表里有哪些课」—— **课程清单**。
# 补。「我这学期有哪几门课」落到了文档路，答的是
#   「学生本学期课程信息无法直接从提供的文档中获取。建议您：1. 登录一站式
#    服务平台…2. 下载专区下载《课程表》…3. 前往行政楼 209 办公室咨询」。
#   课表实际就在系统里、用户自己导入的 5 门课，却被指去跑三个地方 —
#   这是最伤信任的一类错：有数据却说没有。
#
# 判据必须**带范围词**（这学期 / 系统一共 / 课表里），否则「明天有几门课」
#    会被抢过来答成整学期清单 —— 那句问的是那一天。
_COURSE_LIST_Q = re.compile(
    r"(?:这|本)学期(?:都)?(?:有|上|开)(?:哪|几|哪些|什么)?(?:几)?门?(?:课|课程)"
    r"|(?:我)?(?:一共|总共|都)(?:有|上)?(?:哪|几|哪些|什么)?(?:几)?门课"
    r"|(?:课表|课程表|时间表)(?:里|上)?(?:都)?(?:有|是)(?:哪些|什么|哪几门|几门)(?:课|课程)?"
    r"|(?:我|这学期)?(?:都|一共)?上(?:哪些|什么)课"
)

# 「我明天有什么待办 / 我记了哪些事」—— 待办清单，答案在库里。
# 补。「我明天有什么待办」落 plan，模型调了 `list_todos`，
#   那条工具只认"未完成"、不认日期，于是 5 条全列出来（今天到期的、10-25 的、
#   10-28 的、还有一条没写日期），全塞进"明天"。用户问的是明天，得到的是总清单。
#   必须**窄**：「明天要做什么」这种既可以是"看待办"也可以是"排计划"，
#      不能收进来 —— 它现在由模型顺着上下文理解，比猜错要好。
_TODO_Q = re.compile(
    r"待办|todo|待办事项|任务清单|"
    r"我记(?:了)?(?:哪些|什么|几条|多少)(?:事|东西|待办)?|"
    r"有(?:什么|哪些|多少)(?:待办|任务)"
)

# 「食堂有什么好吃的 / 哪个食堂好」—— 数据在本系统里（`canteens` 表 + 食堂页），
# 既不在学校手册里，也不该落 plan 排计划。
# 补。「食堂有什么好吃的」走文档路，答
#   「学校公开的手册里没有写这一条」—— 而系统里就有 5 个餐厅，页面上有档口实拍。
#   问"有什么好吃的"却被告知"没写"，这是**有数据却说没有**的第二种形态
#   （第一种是「这学期有哪几门课」被指去行政楼 209）。
#
# 「食堂在哪 / 怎么走」不进这里（含"在哪"，由 place 接），
#    那条要给的是"地图上搜得到"，不是"有哪些档口"。
_CANTEEN_Q = re.compile(
    r"食堂|餐厅|档口|饭菜|好吃的|吃饭|吃什么|哪家好吃"
    # 点名某一家也要进（「创四小镇有什么吃」「东区餐厅有什么」）：
    #   只认「食堂/餐厅」时，这两句会落 plan —— 没有模型就答成"服务没响应"，
    #   而档口清单就在库里。这里要求"店名 + 吃/档口/推荐"同时出现，
    #   否则「东区宿舍在哪」也会被当成食堂问题。
    r"|(?:东区|西区|五期|六期|创四)[^。？?]{0,8}(?:吃|档口|好吃|推荐|美食)"
    # 「一顿饭多少钱」不带"食堂"二字，但问的就是食堂价位；不带进来会落 plan
    r"|(?:一顿饭|吃饭|伙食)(?:要|得|大概)?多少"
    # 「想喝点什么 / 随便喝点什么」：不含"食堂"，但问的就是饮品档口
    r"|(?:想喝|喝点|喝什么|来一杯|来杯)"
    # 「随便给我选一家店」：要的是一个店名，不是清单。三种说法都要认：
    #   ① 随便/随机 + 一家（「随便选一家卖面的」）；
    #   ② 随便 + 店/吃（「随便挑个能吃的店」）；
    #   ③ 本项目自己在回话里教的「换一家」——不含吃字，但用户会照着说。
    # 不能只收「随便」两个字，否则「随便排个计划」也会被当成食堂问题。
    r"|(?:随便|随机|帮我选|你帮我选)[^。？?]{0,8}(?:一家|一个)"
    r"|(?:随便|随机|帮我选|你帮我选)[^。？?]{0,8}(?:店|吃|食堂|餐厅|档口)"
    r"|换一家|换一个|再来一个|再挑一个"
)

# 「吃什么 / 喝什么」这两个词单看太宽：真正问的是**医学或营养**时，
# 食堂档口清单答不了，答了就是误导（「胃疼吃什么药」回一句麻辣烫？）。
# 判据：出现这些词、且句子里没点名食堂/餐厅/档口/园区 → 不判食堂题。
_CANTEEN_OFF_Q = re.compile(
    r"药|吃药|胃疼|胃痛|肚子疼|腹泻|拉肚子|感冒|发烧|咳嗽|过敏|失眠|睡眠|"
    r"减肥|减脂|掉秤|长胖|变胖|不容易胖|热量|卡路里|多少卡|营养|蛋白|脂肪|碳水"
)
# 点名了"在哪儿吃"的场合：即使句子里带健康词，问的仍是食堂（「食堂有什么清淡的」）
_CANTEEN_SCOPE_Q = re.compile(r"食堂|餐厅|档口|东区|西区|五期|六期|创四")


def _canteen_offtopic(s: str) -> bool:
    """这句是医学 / 营养题，不是在问"学校哪个档口有吃的"。"""
    return bool(_CANTEEN_OFF_Q.search(s or "")) and not _CANTEEN_SCOPE_Q.search(s or "")


# 只点品类、不提「食堂」的问法：「有没有麻辣烫」「想喝奶茶去哪」。
# 这类句子在库里能直接答（档口名 + 门头品类），落文档路只会答「手册里没写」。
# 只收**档口门头上真出现过**的品类词。清真、素食、价格、营业时间库里没有，
#    收进来就会答出一个不存在的档口 —— 那比"没查到"更糟。
_CANTEEN_DISH = re.compile(
    r"麻辣烫|麻辣香锅|香锅|汉堡|炸鸡|鸡腿|鸡排|烧腊|叉烧|烤鸭|卤味|米线|米粉|"
    r"汤粉|肠粉|饺子|水饺|锅贴|包子|馒头|火锅|冒菜|串串|拌饭|韩式|石锅|"
    r"泰式|咖喱|瓦罐|小炒|炒菜|盖饭|套餐|自选|快餐|木桶饭|煲仔饭|奶茶|咖啡|"
    r"果汁|果茶|面包|蛋糕|烧烤|烤串|水果|果切|零食|小吃|拉面|拌面|汤面|"
    # 单说「想吃面/来碗粉」也得认：这几个字太短，只有跟"想吃"一起出现才收
    r"(?:想吃|想喝|来碗|来份)[^。？?]{0,4}(?:面|粉|饭|汤)"
)

# 「能不能带进某个场所」问的是**那个场所的规定**，不是哪里有卖。
#
#   实际运行：「图书馆能带奶茶进去吗」命中 `_CANTEEN_DISH` 的「奶茶」→ 判成食堂题
#   答了一份"做奶茶的档口：东区蜜雪冰城 / 古茗 / 冰雪时光 / 1點點"。
#   用户问的是图书馆让不让带，得到的却是哪里有卖 —— 答非所问，而且看起来很像答案。
#   对照：「图书馆允许喝饮料吗」「图书馆能带吃的吗」都答对了 —— 因为「饮料/吃的」
#   不在品类词表里。原因是**品类词抢走了场所规定题**，与文档路无关。
#   只在"场所 + 允许/禁止类动词"同时出现时挡：单说「奶茶多少钱」「哪里有奶茶」
#      仍然要答档口，那是真的在问卖的地方。
_PLACE_RULE_Q = re.compile(
    r"(?:图书馆|自习室|阅览室|教室|实验室|机房|宿舍|报告厅|食堂|考场|讲堂)"
    r"[^。！？?]{0,12}"
    r"(?:能带|可以带|能不能带|可不可以带|让带|不许带|不能带|禁止|允许|可以喝|"
    r"能不能喝|可不可以喝|能喝|能吃|能不能吃|可不可以吃|能进|可以进)"
    # 语序反过来也要认：「能带奶茶进图书馆吗」动词在前、场所在后，
    # 只写上面那一条会漏。
    r"|(?:能带|可以带|能不能带|可不可以带|让带|不许带|不能带|允许|禁止|"
    r"可以喝|能不能喝|能吃|能不能吃)"
    r"[^。！？?]{0,10}"
    r"(?:图书馆|自习室|阅览室|教室|实验室|机房|宿舍|报告厅|食堂|考场|讲堂)"
)

# 「学校有几个楼」这类**校园事实**：既不排计划，也不需要查课表。
# 它若落 plan，会花 33 秒调 get_timetable + find_free_slots 两个工具
#   就为了回答「有几个楼」—— 楼名表是常量，翻一下就有。
_CAMPUS_COUNT_Q = re.compile(
    r"(?:几个|多少)(?:栋|座|个)?(?:教学)?楼|(?:几|多少)(?:栋|座)楼|学校有多大|校园有多大"
)


# 办事动作词：问句：「怎么补 / 怎么报修」，答案里就必须真出现这个动作。
_DOC_ACTION = re.compile(
    r"补办|补卡|挂失|换卡|报修|维修|充值|退款|退费|续借|预约|申请|办理|打印|"
    r"领取|开具|开证明|报销|转专业|休学|复学|退学|缓考|重修|查卷|辅修|借用|"
    r"找回|重置|认证|绑定|激活|缴纳|缴费|"
    # 学生口语常说「丢了」，不说「挂失/补办」。
    #   这里只有「补办|补卡」时，「校园卡丢了怎么补」抽不出任何动作词，
    #   缺失检查形同虚设，模型照样编了一套补办流程。
    #   不要加「坏了」：「宿舍坏了怎么报修」的正确答案就是报修指南，
    #      加了会让它误判成"片段没写"，把本来答得对的问题答成不知道。
    r"丢了|丢失|遗失|"
    # 补一批**语料里根本没有**的学生办事事项。
    #
    #   为什么必须补：`_DOC_ACTION` 的作用是"问句里的动作，必须真出现在检索片段里"。
    #   动作词没被抽出来 -> `_missing_actions()` 返回空 -> 缺失检查形同虚设。
    #
    #   问「怎么请假」，抽不出任何动作词 -> 检索命中
    #   《休学手续办理流程》《退学手续办理流程》《复学手续办理流程》《学生缓考办理流程》
    #   （都有"离校"这个共同主题）-> 模型照着拼出一套"请假流程"，还写着
    #   「学生凭离校通知办理好离校手续后离校」。
    #   **学生照这个去办就是去办退学。** 这比说"不知道"危险得多。
    #
    #   下面这些词在现有语料里一次都没出现（加词前逐篇 grep 过）：
    #     请假 / 销假 / 补考 / 免修 / 奖学金 / 助学金 / 转学
    #   它们全是学生办事高频问句，而系统手上没有任何依据 —— 该拦就拦。
    #   加词前先 `grep -l <词> data/campus_docs/*.md`：语料里真有的别加进来，
    #      否则本来答得对的问题会被误判成"片段没写"。
    r"请假|销假|补假|补考|免修|免听|奖学金|助学金|助学贷款|转学|换宿舍|调宿舍|"
    # 请假这一族改从 `_LEAVE_PAT` 取（与 `_DOCS_OBJECT` 同一来源）。
    #   「怎么请病假」：字面里没有连续的「请假」二字（请-病-假），
    #   而它走的是 **Agent 路**（不是文档路）—— 因为 `_DOCS_OBJECT` 也没认出它；
    #   于是两道闸一起失效，模型照着《休学手续办理流程》答
    #   「附上家长意见…凭**离校通知**办理好离校手续后离校」。问病假，答退学。
    #   约束：**同一族词写在两张表里，就一定会有一张漏。**
    + _LEAVE_PAT
)


# 动作词的**同义写法**：问句用一个词，语料用另一个词，指的是同一件事。
#
# 为什么需要：`_missing_actions` 是字面比对，文档换个词就被判成"没写"。
#   「查卷怎么申请」——《学生查卷申请办理流程》正文写的是「试卷查询申请表」，
#   「查卷」二字一次没出现，于是这句话被答成"手册里没有这件事"，
#   而答案就在语料里（开学后第 4 周前交申请表到行政楼 209）。
#   同一类还有：
#     「成绩单怎么打印」—— 那篇写的是「办理」，被答成"没写"；
#     「图书馆书丢了怎么赔」—— 那篇写「遗失赔偿规则」（原书价 10 倍/5 倍），
#       也被答成"没写"。学生最需要答案的三句，全被这一层挡住了。
#   只收"同一件事的两种写法"。近义但不相同的不要收（比如「借用」与「申请」），
#      收进来就等于把该拦的也放过去了。
_ACTION_ALIAS = {
    "查卷": ("试卷查询", "成绩复核"),
    "打印": ("开具", "出具", "下载", "办理"),
    # 快递「丢了」在《快递收寄指南》里写作「包裹显示签收但找不到」——
    #   没有「丢」字。不加这两个说法，问「快递丢了找谁」会被判成
    #   "手册没写这个动作"，而那一篇最后一行就是答案。
    "丢了": ("遗失", "丢失", "赔偿", "找不到", "签收"),
    "丢失": ("遗失", "赔偿", "找不到", "签收"),
    "遗失": ("遗失", "赔偿"),
    "补办": ("补发", "补做"),
    "补卡": ("补办", "补发"),
    "报修": ("维修",),
    "缴费": ("缴纳", "交费"),
    "缴纳": ("缴费", "交费"),
    "退款": ("退费",),
    "退费": ("退款",),
    "充值": ("圈存",),
}

# `_DOC_ACTION` 里属于**事项名**（不是动作）的那几个：篇名里出现就算"这一篇在讲它"。
# 只收「一篇一类」的学籍/考务事项 —— 补办/申请/办理这种动作词绝不能收（见下）。
_PROCESS_ACTION = {"休学", "复学", "退学", "转专业", "缓考", "重修", "查卷",
                   "辅修", "免听", "旁听"}


def _missing_actions(query: str, hits: list) -> list:
    """问句里的动作，哪些在检索片段里**一个字都没提到**。

    为什么要单独算这个（扩充语料时出现过）：
      语料从 14 篇扩到 29 篇后，问「校园卡丢了怎么补」，检索命中了
      《校园一卡通线上充值指南》—— 两篇都有「校园卡」三个字，余弦相似度够高。
      于是模型照着这份**充值**指南编了一套**补办**流程：
      「去校园卡服务中心、带学生证、交补办费」，还标了个看起来可信的出处。
      三句话里没有一句是真的。

      光靠提示词「片段里没有的不要写」拦不住：片段里确实有「校园卡」，
      模型判断不了「有校园卡 ≠ 有补办」。所以把「哪个动作词没出现」
      **算出来直接摆给它看** —— 这是确定性的，不依赖模型自觉。

    Returns:
        缺失的动作词列表（空列表 = 问句里的动作在片段里都有对应说法）
    """
    q = set(_DOC_ACTION.findall(query or ""))
    # 「休学完怎么回来上课」问的是**复学**：句子里有「休学」只是背景。
    #   不换成复学，会被判成「手册没写休学」—— 手册写的是复学，方向正好相反。
    if "休学" in q and re.search(r"休学.{0,6}(?:回来|返校|复学|恢复)", query or ""):
        q.discard("休学")
        q.add("复学")
    # 篇名也算"提到了"，但**只对事项名**（退学/转专业/缓考…）：
    #   它们本来就不是"动作"，而是这一篇在讲的事。正文里可能通篇不写这三个字
    #   （《3.退学手续办理流程》正文写「以报告形式附家长意见」），只看正文会把
    #   「退学要家长同意吗」判成"手册没写退学"。
    #   不能把「补办/申请/办理」这类**真动作**也算进篇名：
    #      「校园卡丢了怎么补」会命中《学生证补办流程》，篇名里有「补办」就直接放行，
    #      模型于是拿学生证流程答校园卡 —— 正是这层要拦的东西。
    text = "".join(str(h.get("text") or "") for h in hits)
    titles = "".join(str(h.get("source") or "") + str(h.get("section") or "")
                     for h in hits)
    return sorted(w for w in q
                  if w not in text
                  and not any(a in text for a in _ACTION_ALIAS.get(w, ()))
                  and not (w in _PROCESS_ACTION and w in titles))


# 校园**生活设施**（校园地图上有独立点位，但不算教学楼、不分南北区作息）。
# 只用于措辞 —— 不复制坐标。坐标只在前端 `js/campus.js` 那一份里，
# 后端再抄一遍就会两边不同步（改了坐标只有一边生效）。
#
# 这里**只能写地图上真有的类别**（`campus.js` 的 44 个点位）。
#   不能写 快递 / 驿站 / 超市 / 医务 / 校医院 / 打印 / 理发 / 浴室 / 开水房 ——
#   一个都不在点位表里。问「开水房在哪」于是答成「打开校园地图搜『开水房』，
#   能直接定位」，而地图里根本没有这个点：让人去搜一个搜不到的东西，
#   比说"不知道"更糟。
#   加类别之前先去 `frontend/js/campus.js` 里数一遍。
_LIFE_POI = re.compile(
    r"图书馆|食堂|餐厅|宿舍|公寓|游泳馆|游泳池|操场|停车场|自习中心|7-?ELEVEn|校医院"
)

# 学生常问、但**地图上没有收录**的设施：直接说没有这个点，不要让人去搜。
# （校内便利店只有 7-ELEVEn 一家。）
_NO_POI = re.compile(r"开水房|开水间|医务室|卫生所|浴室|澡堂|打印店|文印|理发|"
                     r"快递|驿站|超市|健身房|健身馆|洗衣房|洗衣店")


# 校园里的**实体**（场所 / 系统 / 证件）。用来抓「张冠李戴」：
#   问句里的对象必须出现在命中片段里，否则就是拿另一个对象的文档在答。
#
# 为什么动作词那一层拦不住：
#   问「食堂几点开门」-> 检索命中《图书馆开放时间》-> 答
#   「学校食堂开放时间：周一至周日 8:00-22:00。来源：《图书馆开放时间》」。
#   它把**图书馆**的开放时间安到了食堂头上，连出处都写着"图书馆"——
#   自相矛盾到一眼能看出来，可模型就是写了。
#   这句里没有任何动作词（"开门"不是办事动作），`_missing_actions` 全程沉默。
#   时间、地点、电话这类**事实**没有"动作"，必须有另一层校验。
_DOC_ENTITIES = re.compile(
    r"食堂|餐厅|图书馆|宿舍|寝室|教学楼|实验楼|体育馆|体育场馆|场馆|田径场|操场|"
    r"一卡通|校园卡|学生证|校园网|教务系统|教务处|学生处|后勤|医务室|"
    r"校医院|快递|浴室|开水房|自习室|研修间|专座|档案|户口|"
    # 「体育场馆」不在表里时：「体育场馆怎么预约」的实体抽不出来，
    #   `_entity_mismatch` 全程沉默，于是拿《图书馆借阅流程》答了「新教务系统里有免听模块」。
    #   场馆、班车、打印这类生活设施同样要收录 —— 它们最容易被套上别的篇。
    r"校车|班车|打印|理发|成绩单|成绩"
)


def _prefer_named_source(query: str, hits: list) -> list:
    """问句里点名的实体，命中片段的**篇名**里有它 → 排到前面（只调序，不删）。

    为什么需要：向量分对「地点 + 属性」很不敏感。
      「校医院几点开门」实测《图书馆开放时间》0.577、《校园服务电话与校医院》0.531 ——
      "几点开门"把时间表那篇顶上来了，可问的是校医院。
      篇名里出现问句实体，是最硬的相关性信号，比 0.05 的余弦差可靠。
      排序稳定（只把命中的提前，其余保持原顺序），不会把真正该答的那篇挤掉。
    """
    ents = set(_DOC_ENTITIES.findall(query or ""))
    if not ents or len(hits) < 2:
        return hits
    return sorted(hits, key=lambda h: 0 if any(e in str(h.get("source") or "")
                                               for e in ents) else 1)


# 同一族里**互斥**的办事流程：问哪一件就只答哪一件。
#
# 验证（多轮）：问「休学要什么材料」，第二、三轮追问「还要带什么」
#   模型答成了**复学**材料清单 —— 复学申请书、复学申请表、无犯罪记录证明。
#   检索没错（《休学手续办理流程》0.604 排第一），但四条片段里夹着
#   《复学手续办理流程》0.559 和《学籍异动》的「复学」小节，两篇材料都像模像样，
#   模型就挑错了那一份。**问休学、答复学，办错手续的方向正好相反。**
#   所以：问句只点名了其中一件时，把另外几件**从片段里剔掉**（不是只调序）。
#   同时点名两个（「休学和复学有什么区别」）是在比较，一个字都不动。
#   只看**篇名**判断：`新教务系统-学籍异动` 正文里休学/复学都有，那篇要留着。
_PROCESS_FAMILY = ("休学", "复学", "退学", "转专业", "辅修", "重修", "缓考",
                   "查卷", "免听", "旁听")


def _drop_sibling_processes(query: str, hits: list) -> list:
    """问的是休学，就别把复学那一篇一起端上来。"""
    named = {w for w in _PROCESS_FAMILY if w in (query or "")}
    if len(named) != 1 or len(hits) < 2:
        return hits
    want = next(iter(named))
    keep = []
    for h in hits:
        title = str(h.get("source") or "")
        if want in title:
            keep.append(h)
            continue
        if any(w in title for w in _PROCESS_FAMILY):
            continue                      # 篇名是另一件流程 -> 丢掉
        keep.append(h)
    return keep or hits


def _entity_mismatch(query: str, hits: list) -> list:
    """问句里的实体，片段里一个都没出现、而片段讲的是**别的实体** —— 张冠李戴。

    只在这个条件下判：片段里出现了另一个实体（说明它讲的是另一件事），
    而问句的实体没出现。

    别退化成「问句实体不在片段里就拦」：
      「宿舍报修找谁」的正确答案是《校园报修系统使用指南》，
      那篇正文里可能一次都没写「宿舍」两个字（讲的是系统怎么用）。
      那种情况下片段里也没有别的实体，不构成张冠李戴，必须放行。
    """
    q_ents = set(_DOC_ENTITIES.findall(query or ""))
    if not q_ents:
        return []
    text = "".join(str(h.get("text") or "") + str(h.get("source") or "") for h in hits)
    present = set(_DOC_ENTITIES.findall(text))
    if q_ents & present:
        return []            # 问的对象真出现了 -> 不判
    if not (present - q_ents):
        return []            # 片段没提到任何实体 -> 不构成张冠李戴

    # 例外：问句里的**动作词全部出现在命中片段的篇名里**时放行。
    #   遇到的误伤：「宿舍报修找谁」的正确答案就是《校园报修系统使用指南》，
    #   而那篇正文讲的是"在系统里跟维修师傅沟通"，一次没写「宿舍」，
    #   却提到了别的实体 -> 被判成张冠李戴，把本来答得对的问题答成了"没写"。
    #   篇名里写着这个动作，说明整篇讲的就是这件事，实体只是说法不同。
    #
    # 判据从"正文里出现"收紧到"篇名里出现"：
    #   「体育场馆怎么预约」拿《图书馆空间使用管理办法》答了
    #   「新教务系统里有免听模块」—— 正文里"研讨间需预约"有个「预约」，
    #   就把实体不符这一层整个绕过去了。正文提到某个动词太容易，
    #   篇名里写着才是"这一篇就是讲这件事"。
    #   只在**有**动作词时放行：「食堂几点开门」没有动作词（"开门"不算办事动作），
    #      所以它照样被拦 —— 那正是要抓的。
    #   只看**第一条**命中的篇名：看全部命中会被凑出来 ——
    #      「体育场馆怎么预约」的第 3 条是《心理咨询预约》，篇名里有「预约」，
    #      于是三条一起算"动作对上了"，把图书馆的研讨间当成体育馆答出去。
    #   只在**有**动作词时放行：「食堂几点开门」没有动作词（"开门"不算办事动作），
    #      所以它照样被拦 —— 那正是要抓的。
    q_actions = set(_DOC_ACTION.findall(query or ""))
    top_title = str(hits[0].get("source") or "") if hits else ""
    if q_actions and all(a in top_title for a in q_actions):
        return []
    return sorted(q_ents)


# ---------------------------------------------------------------------------
# 场地：地图上有这个点，手册里没有这套规定
# ---------------------------------------------------------------------------
# 这两句按字面命中都会答错，而且答得很确定：
#   「体育馆怎么预约」-> 命中《心理咨询预约》（篇名里有「预约」，
#     正好从 `_entity_mismatch` 的例外里钻过去），答的是图书馆研讨间；
#   「操场几点开门」-> 命中《图书馆开放时间》，答 8:00-22:00。
#   语料里**一篇场馆规定都没有**：《…上课作息时间》里那个「操场」
#   是在列楼栋（「南区：商德楼、博文楼…、操场」），不是开放时间。
#   场地在地图上有坐标，但没有开放时间 / 预约办法 —— 该说的是"没收录"，
#   而不是拿隔壁场馆的规定顶上。
# 判据是**篇名**：将来真加了《体育馆使用管理办法》，这条自动放行。
_VENUE_NO_DOC = re.compile(
    r"体育馆|体育场馆|田径场|操场|篮球场|足球场|羽毛球场|网球场|游泳馆|球场"
)


def _venue_without_doc(query: str, hits: list) -> list:
    """问句点了场馆，命中片段的**篇名**里却没有它 —— 手册里没有这类规定。

    但问句里同时点了**语料里真有**的对象时放行：
      「图书馆的场馆怎么预约」问的是图书馆研讨间（《图书馆空间使用管理办法》），
      句子里那个「场馆」只是顺带的说法，不能把图书馆的规定一起否掉。
    """
    ents = set(_VENUE_NO_DOC.findall(query or ""))
    if not ents:
        return []
    titles = "".join(str(h.get("source") or "") for h in hits)
    others = set(_DOC_ENTITIES.findall(query or "")) - ents
    if any(o in titles for o in others):
        return []
    return sorted(e for e in ents if e not in titles)


# ---------------------------------------------------------------------------
# 整块话题：语料里连边都没有
# ---------------------------------------------------------------------------
# 与 `_missing_actions` 的分工：
#   那一层是「对象对得上、动作没写」（问补卡、命中充值）；
#   这一层是「这一整个话题没收录」（问保研条件、命中奖助学金）。
#   共同点：都不能交给模型 —— 手上有四篇不相关的文档，它一定会凑出一个
#   像样的答案（"绩点 3.5、六级 425、无挂科"），而这些数字一条依据都没有。
#
# 表结构：(问句正则, 给用户看的这个话题, **出路整句**)
#   出路写成整句，是因为这些话题该找的人各不相同，硬套一个"问教务处"会指错门；
#   也避免出现"建议问学信网"这种读起来别扭的拼接。
# 加条目之前先 `grep -rl <关键词> data/campus_docs/`：
#   语料里真有的别加（「奖学金条件」就写在《奖助学金与评优》里，不能拦）。
_NO_DOC_TOPICS = (
    (r"保研|推免|推荐免试",
     "推免（保研）的资格和条件",
     "这类信息每年由学校单独发通知，问辅导员或教务处（%s）" % R.PHONE),
    (r"军训",
     "军训的时间与安排",
     "军训由学生工作处统一安排，问辅导员或学生工作处（%s）" % R.PHONE_STUDENT),
    (r"体测|体质测试|体测成绩",
     "体测的时间与标准",
     "体测按学年统一安排，问辅导员或教务处（%s）" % R.PHONE),
    (r"(?:毕业|学位)[^，。？?]{0,6}(?:多少|几)学分|学分要求|毕业学分",
     "毕业学分要求",
     "毕业学分要按培养方案逐门核，问学院教务老师或教务处（%s）" % R.PHONE),
    (r"学位(?:证)?[^，。？?]{0,4}(?:要求|条件|授予|怎么拿)",
     "学位授予条件",
     "学位条件按培养方案执行，问学院教务老师或教务处（%s）" % R.PHONE),
    (r"(?:校园网|网费|宽带|上网).*(?:多少钱|收费|价格|费用|资费)|"
     r"(?:多少钱|收费|价格|费用|资费).*(?:校园网|网费|宽带)",
     "校园网的资费标准",
     "资费以信息中心通知为准，查 ic.ygu.edu.cn 或问学校信息中心"),
    (r"(?:几个|多少个|多少所)[^，。？?]{0,3}(?:学院|专业)|"
     r"(?:多少|几)名?学生|在校生(?:人数|多少)|教职工(?:人数|多少)",
     "学校的学院、专业与学生人数",
     "这类数字在官网「学校简介」页，查 www.ygu.edu.cn"),
    # 报到日期校历里有（9/3 校本部、9/4 滨海），但**流程和材料没有**。
    #   交给模型的结果验证是：「报到时需携带以报告形式附家长意见的申请材料」
    #   —— 那是《休学手续办理流程》的句子，被安到了新生报到头上。
    (r"报到[^，。？?]{0,4}(?:流程|手续|(?:要|需)?带|材料)",
     "新生报到的流程与材料",
     "报到日期看校历；流程和材料以录取通知书和迎新通知为准，问辅导员"),
    # 校历只有周次，没有考试周；模型却答「在《完整课表》里看期末考试安排」。
    (r"期末(?:考试)?[^，。？?]{0,6}(?:安排|时间|几号|哪天|在哪看|什么时候)",
     "期末考试的时间与安排",
     "考试安排由教务处按学期发通知，问辅导员或教务处（%s）" % R.PHONE),
    # 学信网是教育部网站，教务系统里的「学籍异动」是另一件事。
    (r"学信网|学籍在线验证",
     "学信网查学籍的操作",
     "学籍在学信网（chsi.com.cn）查，注册后实名认证即可，"
     "不是教务系统里的「学籍异动」"),
    # ---- 生活服务：手册只覆盖食堂、快递、报修，下列场所与规定都没有采 ----
    #   这一组全是「语料里连边都没有」的话题。不拦的话，检索会把《后勤工作职责》
    #   或《校园报修》顶上来，模型再照着凑一段「可以到后勤申请」—— 学生真会去。
    # 游泳馆**不在这里**：校园地图已有「游泳馆」点位，
    #   问「有没有/在哪」由 quick 的 venue 直接答；只有开放时间手册没写。
    #   仍留在表里的都是地图上确实没有点位的（健身房、洗衣房）。
    # 洗衣机**不加**进来：`test_refusal_holdout` 的负样本里就有「宿舍洗衣机怎么用」，
    #   把它写进话题表等于拿 held-out 调规则（题库从此不再 held-out）。
    (r"健身房|健身馆|洗衣房|洗衣店",
     "校内的健身与洗衣设施",
     "这类场馆由后勤或体育组管理，问后勤基建处（%s）或本栋校园管家"
     % R.PHONE_LOGISTICS),
    (r"(?:宿舍|寝室)[^，。？?]{0,6}(?:养|喂)[^，。？?]{0,4}(?:猫|狗|宠物)|宠物",
     "宿舍养宠物的规定",
     "宿舍管理规定里没有这一条，问辅导员或学生工作处（%s）" % R.PHONE_STUDENT),
    (r"驾照|驾校",
     "报考驾照",
     "这是校外事务；问辅导员，或查当地交管部门的驾考报名点"),
    # 手册里的「打印」都是办事流程中的一步（打印申请表），没有打印店位置。
    (r"打印店|复印店|哪里.{0,4}打印|去哪.{0,4}打印",
     "打印店的位置",
     "手册只写了办事时要打印材料，没有打印店位置；问一站式服务中心或本栋校园管家"),
    (r"校车|班车",
     "校车与班车时刻",
     "校车由后勤安排，时刻表以校内通知为准，问后勤基建处（%s）" % R.PHONE_LOGISTICS),
    # 只拦「宿舍空调怎么用」；「空调坏了」属于报修，仍走《校园报修系统使用指南》。
    (r"(?:宿舍|寝室)[^，。？?]{0,6}空调[^，。？?]{0,4}(?:怎么开|遥控|使用|费电)",
     "宿舍空调的使用",
     "手册只写了教室借用后要关空调，宿舍空调问本栋校园管家或后勤基建处（%s）"
     % R.PHONE_LOGISTICS),
    (r"学校附近[^，。？?]{0,6}(?:吃|餐厅|饭店|好吃的)|周边.{0,4}吃|外卖",
     "学校周边的餐饮与外卖",
     "手册只收录校内食堂，周边店铺和外卖没有采集；可以看地图或问同学"),
    (r"出国交换|交换生|境外交流",
     "出国（境）交换项目",
     "手册只有出国留学用的在读与成绩证明，没有交换项目；"
     "问教务处（%s）或国际交流项目负责老师" % R.PHONE),
    (r"操场[^，。？?]{0,8}(?:关灯|熄灯|开放|几点)",
     "操场的开放与关灯时间",
     "手册只有上课节次，没有操场开放时间；问后勤基建处（%s）或体育组"
     % R.PHONE_LOGISTICS),
    # 只拦「几点熄灯 / 熄灯后还能不能上网」；「断网了怎么报修」仍走报修流程。
    (r"(?:熄灯|断电|断网)[^，。？?]{0,8}(?:几点|时间|以后|之后|还能)|"
     r"(?:几点|什么时候)[^，。？?]{0,4}(?:熄灯|断电|断网)",
     "宿舍熄灯与断网时间",
     "作息表只有上课节次，没有熄灯和断网时间；问本栋校园管家或后勤基建处（%s）"
     % R.PHONE_LOGISTICS),
    (r"学生会|社团招新|加入社团|社团纳新|有哪些社团",
     "学生会与社团招新",
     "招新由校团委和社团联合会组织，问辅导员或校团委"),
    (r"(?:申请|办理|想|要|能).{0,2}走读[啊呀呢吧]?[？?]?$|"
     r"走读(?:怎么办|怎么申请|要什么|条件|手续)",
     "走读申请",
     "问辅导员或学生工作处（%s），他们知道走读怎么批" % R.PHONE_STUDENT),
    (r"毕业典礼|毕业仪式",
     "毕业典礼的时间与安排",
     "毕业典礼按当年通知安排，问辅导员或学生工作处（%s）" % R.PHONE_STUDENT),
    (r"修自行车|自行车维修|修车",
     "自行车维修点",
     "问本栋校园管家或后勤基建处（%s），他们知道校内哪里能修" % R.PHONE_LOGISTICS),
    # 只拦「学校邮箱」；四六级报名时填的个人邮箱不受影响。
    (r"学校邮箱|校园邮箱|学校.{0,3}邮箱",
     "学校邮箱的申请",
     "问学校信息中心或辅导员，他们知道在哪个系统申请"),
    # 一卡通只采了线上充值，挂失补办没有；「怎么充值」不在这一条里。
    (r"(?:校园卡|饭卡|一卡通)[^，。？?]{0,6}(?:丢|补|挂失)",
     "校园卡（一卡通）的挂失与补办",
     "手册只有线上充值，没有挂失补办流程；问一站式服务中心或后勤基建处（%s）"
     % R.PHONE_LOGISTICS),
    # 手册里有缓考、重修，没有补考安排；只拦「补考没过 / 补考怎么安排」。
    (r"补考[^，。？?]{0,6}(?:没过|不及格|挂了|安排|时间|报名|怎么办)",
     "补考的安排与没过之后的处理",
     "手册只有缓考和重修流程，没有补考安排；问教务处（%s）" % R.PHONE),
    # 只拦「热水几点有 / 有没有热水」；「热水器坏了」仍走报修。
    (r"(?:热水|洗澡)[^，。？?]{0,6}(?:几点|时间|供应|有没有|停)|"
     r"浴室[^，。？?]{0,6}(?:几点|开放|时间)",
     "宿舍热水与浴室",
     "问本栋校园管家或后勤基建处（%s），他们知道热水供应时间"
     % R.PHONE_LOGISTICS),
    # ---- 第二组：宿舍管理、缴费、证件、组织关系 ----
    (r"(?:宿舍|寝室)[^，。？?]{0,4}(?:门禁|查寝|卫生检查|换宿舍|调宿舍|搬宿舍)",
     "宿舍门禁、查寝与调宿",
     "手册只写了报修和水电，没有宿舍管理细则；问本栋校园管家或学生工作处（%s）"
     % R.PHONE_STUDENT),
    (r"学费|住宿费|学杂费",
     "学费与住宿费的缴纳",
     "收费标准与缴费入口以学校通知为准，问辅导员或学校财务处"),
    (r"火车票[^，。？?]{0,4}(?:优惠|半价|学生票)|学生票[^，。？?]{0,4}(?:怎么办|优惠)",
     "火车票学生优惠",
     "手册只在补办学生证时提到买票，没有优惠卡办理；问辅导员或一站式服务中心"),
    (r"身份证[^，。？?]{0,4}(?:丢|补办|过期)|护照|港澳通行证|往来台湾通行证",
     "身份证、护照与通行证的办理",
     "这些证件在校外办理；身份证问户籍地派出所，"
     "护照与通行证问出入境管理部门"),
    (r"入党[^，。？?]{0,3}(?:申请|流程|条件|怎么办|需要|时间)|怎么入党|想入党|团组织关系|团员证",
     "入党与团组织关系",
     "问辅导员或校团委，他们知道入党申请走哪个流程"),
    (r"征兵|入伍|参军",
     "征兵与入伍",
     "征兵按当年通知组织，问辅导员或学生工作处（%s）" % R.PHONE_STUDENT),
    (r"校外兼职|做家教|找家教|兼职群",
     "校外兼职与家教",
     "手册只有校内勤工助学，校外兼职没有收录；想找校内岗位看"
     "《家庭经济困难认定与勤工助学》，校外兼职先核实招工方，拿不准问辅导员"),
    (r"校园网[^，。？?]{0,4}(?:开通|办理|申请)|宽带",
     "校园网的开通与宽带",
     "手册只有密码找回，没有开通流程；问学校信息中心或本栋校园管家"),
    (r"ATM|取款机|校内银行|学校.{0,2}银行",
     "校内的银行与取款机",
     "问本栋校园管家，或打开地图查附近的 ATM"),
    # ---- 第三组：新生最常问、但手册确实没有的概况与宿舍细节 ----
    (r"(?:学校|学院)[^，。？?]{0,2}(?:怎么样|好不好)[啊呀呢吧]?[？?]?$|"
     r"(?:学校|学院)[^，。？?]{0,4}(?:排名|评价)|学校简介",
     "学校的概况、排名与评价",
     "学校概况看官网「学校简介」（www.ygu.edu.cn）；排名与评价没有官方口径，"
     "我不替学校打分"),
    (r"(?:宿舍|寝室)[^，。？?]{0,6}(?:几人间|上床下桌|住宿条件|独卫|独立卫生间)",
     "宿舍的房型与住宿条件",
     "手册没有宿舍房型的信息，问本栋校园管家或学生工作处（%s）"
     % R.PHONE_STUDENT),
    (r"吹风机|电饭锅|电磁炉|违章电器|大功率|限电",
     "宿舍电器与限电规定",
     "手册没有宿舍用电规定，问本栋校园管家或后勤基建处（%s）"
     % R.PHONE_LOGISTICS),
    (r"晚归|夜不归宿|查夜",
     "晚归与夜不归宿的处理",
     "手册没有宿舍晚归规定，问辅导员或本栋校园管家"),
)


def _no_doc_topic(query: str):
    """这句话问的是不是一块**完全没收录**的话题。是则返回 (话题, 出路)。"""
    for pat, topic, way_out in _NO_DOC_TOPICS:
        if re.search(pat, query or ""):
            return topic, way_out
    return None


# ---------------------------------------------------------------------------
# 「同一个对象、两件事」—— 文档名像到能骗过所有人
# ---------------------------------------------------------------------------
# 问「成绩怎么查」，检索命中《学生查卷申请办理流程》，答的是
#   「教务处网站→下载专区→下载《阳光学院学生试卷查询申请表》…提交一式两份，
#     办公地点：行政楼 209 办公室」。
#   而学生只是想知道自己考了多少分。这两件事的关系是：
#   **查卷是"对成绩有疑义"时才做的事**，不是查成绩的方法。
#
#   为什么前面两层都拦不住：
#     · `_DOC_ACTION` 抽不出动作词 —— "查"是单字，加进词表会让「查课表」「查快递」
#       全都命中，代价太大；而「查卷」这个词组问句里没有；
#     · `_DOC_ENTITIES` 里也没有「成绩」，就算加进去也没用：片段里**确实**出现了
#       「成绩」二字（讲的正是"对成绩有疑义"），构不成张冠李戴。
#   对象对得上、动作看着也对得上，只有"具体在问哪件事"对不上 —— 这种错只能
#   靠一张**易混表**点名，判不出来就得认。
#
# 表结构：(问句对象, 问句动作, 片段只在讲这些 -> 答的是另一件事,
#          拒答时给的替代建议, 那件"另一件事"的人话名字)
# 第 5 项是**给用户看的**：不能把正则丢进句子（"讲的是另一件事（查卷|复核）"）。
_CONFUSABLE = (
    (r"成绩|分数|绩点|GPA",
     r"怎么查|在哪查|哪里查|如何查|怎么看|怎么看到|怎么获取|查询|查看|查一下",
     r"查卷|复核|疑义|异议|试卷|缓考|重修|均分证明|学分认定",
     "成绩在教务系统（学生端 → 成绩查询）看，具体入口我这边没有依据。",
     "对成绩有疑义时怎么申请复核"),
    # 问「校园卡丢了怎么补」，命中《学生证补办流程》，答的是「到一站式服务中心
    #   扫码、交一寸照、缴 10 元工本费」—— 那全是学生证的流程。
    #   两层都没拦住：`_DOC_ENTITIES` 里 校园卡 确实不在片段里（本该判张冠李戴），
    #   但 `_entity_mismatch` 有个「动作词全命中就放行」的例外，而「补办」正好在
    #   学生证篇里出现 —— 例外本来是为「宿舍报修」那种情况开的，这里被它放过了。
    #   两张卡是**两种证**，长得像、办起来是两个窗口，只能点名判。
    (r"校园卡|饭卡|一卡通",
     # 「怎么补」「能补吗」也是"补办"，只认「补办/补卡」会漏
     #   「校园卡丢了怎么补」于是漏过这一层，拿学生证流程答了校园卡。
     r"丢|遗失|挂失|补办|补卡|怎么补|能补|补吗|补一张|补个|消磁|刷不了",
     r"学生证",
     "校园卡的挂失与补办，手册里没有写流程（一卡通那篇只写了线上充值）；"
     "带身份证去「一站式」学生社区服务中心，或者问后勤基建处（0591-83969174）。",
     "学生证丢了怎么补"),
    # 问「毕业学分不够怎么办」，命中《旁听与免听手续办理流程》，
    #   答「可以申请旁听或免听」—— 差学分和能不能去蹭课是两件事，
    #   照这个答，学生会以为多听两门课就能毕业。
    (r"学分|毕业|绩点",
     r"不够|差|没修够|没拿够|毕不了业|不能毕业|缺",
     r"旁听|免听|蹭课|微专业",
     "学分够不够毕业要按培养方案逐门核，手册里没有这条口径；"
     "问学院教务老师或教务处（0591-83969194），他们能查你还差哪几门。",
     ""),
)

# 片段里出现这些，说明它真的在讲"怎么拿到成绩"，那就不该拦。
_CONFUSABLE_OK = re.compile(r"成绩查询|查询成绩|查成绩|成绩单|成绩录入|成绩发布")


def _confusable_mismatch(query: str, hits: list):
    """问句和片段在"同一对象"上对上了、但讲的不是同一件事 —— 返回命中那一行。

    Returns:
        `_CONFUSABLE` 里命中的那条（原样 5 元组：对象、动作、另一件事、
        建议、另一件事的人话名字）；没命中返回 None。
        必须整条返回：`_confusable_answer` 要用第 5 项填「讲的是另一件事（…）」，
          只返回 4 项时，那句括号会是空的，文案读起来像漏字。
    """
    q = query or ""
    for row in _CONFUSABLE:
        obj, act, other = row[0], row[1], row[2]
        if not (re.search(obj, q) and re.search(act, q)):
            continue
        # 逐条判，而不是把所有命中拼成一大段：
        #   「成绩怎么查」命中查卷 + 四六级两篇，四六级篇里写着"成绩单/成绩发布"，
        #   拼起来就把 `_CONFUSABLE_OK` 点亮了 —— 实际是查卷那篇该拦。
        #   只看**真正讲了"另一件事"的那几条**。
        bad = [h for h in hits
               if re.search(other, str(h.get("text") or "") + str(h.get("source") or ""))]
        if not bad:
            continue
        if any(_CONFUSABLE_OK.search(str(h.get("text") or "")
                                     + str(h.get("source") or "")) for h in bad):
            continue
        return row
    return None


def _confusable_answer(row, hits: list) -> str:
    """易混对的拒答。**不调模型** —— 和上面两层同一条底线。

    文案见 `services/refusals.py::confusable`：说清"同名不同事"，
    再把用户真正要办的那件事指出来（成绩在教务系统看）。
    """
    other = str(row[4]) if len(row) > 4 else ""
    advice = str(row[3]) if len(row) > 3 and row[3] else ""
    # 只列"讲的是另一件事"的那几篇：同批命中里可能有无关的（问成绩时混进四六级），
    #   全列出来会造成它们也被当作依据的误读。
    picked = [h for h in hits
              if re.search(str(row[2]), str(h.get("text") or "")
                           + str(h.get("source") or ""))] or hits
    return R.confusable(R._names(picked), other, advice)

# ---------------------------------------------------------------------------
# 「放到几号」问的是**结束**，而校历只写了**开始**
# ---------------------------------------------------------------------------
# 「寒假放到几号」→「开始放寒假」，
#   「暑假放到几号」→「学期结束，开始放暑假」。
#   两句问的都是**结束端点**，答的都是开始 —— 而且答案里有日期、有出处、
#   读起来很像那么回事，用户很可能就信了。用户拿着"1 月 21 日"去买票，
#   买的是开学前一天。
#
#   写进 DOCS_PROMPT（⑥ 后面那条 ⑦）约束不住：提示词能管"格式"，
#   管不住"问的是哪个端点"这种理解。所以这条跟动作缺失、张冠李戴一样，
#   用代码判：判出来就自己算，算不出来就明说"只写了开始"。
_END_ASK = re.compile(
    r"放到(?:几号|哪天|什么时候|几月)|到几号|到哪天|什么时候结束|哪天结束|"
    r"放到什么时候|到什么时候|结束时间|放到几月"
)
_HOLIDAY_END = re.compile(r"寒假|暑假")


def _holiday_end_missing(query: str, hits: list):
    """问「假期放到几号」，而片段里只有开始日期 —— 返回 (假期名, 开始日, 开学日) 或 None。

    只处理寒假/暑假：国庆、元旦这种短假问"放到几号"很少，而且它们的结束日期
    语料里本来就没有，判出来也只能说"没写"，收益不抵误判风险。
    """
    q = query or ""
    if not (_END_ASK.search(q) and _HOLIDAY_END.search(q)):
        return None
    text = "".join(str(h.get("text") or "") for h in hits)
    if not text:
        return None
    # 片段里真的写了这个假期的结束（校历另一种写法是先给开学日再说假期止于哪天）
    if re.search(r"(?:寒假|暑假)[^。\n]{0,24}(?:结束|止于|截止|到\s*\d)", text):
        return None
    who = "寒假" if "寒假" in q else "暑假"
    m = (re.search(r"(\d{4})-(\d{2})-(\d{2})[^\n]{0,12}开始放" + who, text)
         or re.search(who + r"[^\n]{0,8}(\d{4})-(\d{2})-(\d{2})", text))
    if not m:
        return None
    start = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    # 下学期什么时候开学：校历写的是「X 月 X 日：正式上课」。
    # 取**晚于**放假开始日的那个 —— 第一学期也有一次"正式上课"（9 月），不要拿错。
    ups = sorted(d for d in re.findall(r"(\d{4}-\d{2}-\d{2})[^\n]{0,12}正式上课", text)
                 if d > start)
    return (who, start, ups[0] if ups else "")


def _holiday_end_answer(row) -> str:
    """假期结束端点答不出时的回答。**不调模型** —— 与其它几层同一条底线。"""
    who, start, nxt = row
    y, mth, d = start.split("-")
    head = f"校历只写了 {int(mth)} 月 {int(d)} 日开始放{who}，**没写放到哪天**。"
    tail = "\n完整校历（含周次对照和下学期开学日）在「校历」那一篇里。"
    if not nxt:
        return (head + "\n要问具体哪天结束，得看教务处的放假通知 —— 这个我这边没有依据，"
                "不替你猜。" + tail)
    ny, nm, nd = nxt.split("-")
    return (head + f"\n不过第二学期 {int(nm)} 月 {int(nd)} 日正式上课，"
            f"按这个推，{who}大约到 {int(nm)} 月 {int(nd) - 1} 日 —— "
            f"具体还是以教务处的放假通知为准。" + tail)


# ---------------------------------------------------------------------------
# 「放几天」问的是**天数**，校历只标了**日期**
# ---------------------------------------------------------------------------
# 「国庆放几天」→「国庆节放假时间为，共1天」。
#   校历原文只有「国庆节 周四」这一行，**没有任何天数**。
#   "共1天"是模型自己补的 —— 而且补得很像真的（有日期、有出处、有单位）。
#   国庆实际放几天要看当年国务院安排和学校调休通知，跟"节日是哪一天"完全是两回事。
#
#   这和「寒假放到几号」是同一族错：**问的维度，文档里没有**。
#   前一条管"端点"，这一条管"跨度"。
_SPAN_ASK = re.compile(r"放(?:几|多少)天|几天假|放假几天|假期(?:有)?多长|放多长|连休几天")
_SPAN_IN_TEXT = re.compile(r"放\s*\d+\s*天|共\s*\d+\s*天|\d+\s*天假|调休|连休")
_HOLIDAY_ANY = re.compile(r"国庆|中秋|元旦|清明|端午|春节|元宵|劳动节|五一|寒假|暑假")


def _holiday_span_missing(query: str, hits: list):
    """问「放几天」但片段里没有任何天数 —— 返回 (节日名, 日期或空) 或 None。"""
    q = query or ""
    if not (_SPAN_ASK.search(q) and _HOLIDAY_ANY.search(q)):
        return None
    text = "".join(str(h.get("text") or "") for h in hits)
    if not text or _SPAN_IN_TEXT.search(text):
        return None                      # 片段真写了天数/调休 -> 让它正常答
    who = _HOLIDAY_ANY.search(q).group(0)
    m = re.search(who + r"[^\n]{0,24}?(\d{4}-\d{2}-\d{2})", text)
    return (who, f"{m.group(1)}" if m else "")


def _holiday_span_answer(row) -> str:
    """「放几天」问不出天数时的回答。**不调模型**（文案见 refusals.holiday_span_only）。"""
    who, day = row
    label = (f"「{who} {day}」" if day else f"「{who}」")
    return R.holiday_span_only(label)


def _docs_wrong_entity_answer(ents: list, hits: list, query: str = "") -> str:
    """对象对不上时的回答。**不调模型** —— 和动作缺失同一条底线。

    文案见 `services/refusals.py::docs_wrong_entity`；`query` 只用来判"该问哪个部门"。
    """
    return R.docs_wrong_entity(ents, hits, query)


# 「现象词 → 用户真正要办的事」。只影响**展示**，不影响判定
# （判定仍用原词：片段里没出现"丢"就是没写这事）。
_PHENOMENON = {"丢了": "补办", "丢失": "补办", "遗失": "补办",
               # 问「怎么请病假」时展示成「请假」更顺，
               #   也不要造成"手册里区分了病假/事假"的误读 —— 一句都没写。
               "请病假": "请假", "请事假": "请假", "病假": "请假", "事假": "请假"}


def _docs_no_procedure_answer(miss: list, hits: list, query: str = "") -> str:
    """问的动作在片段里一次都没出现时的回答。**不调模型**。

    这段回答由代码直接给出，不调模型：靠提示词要求「不要套别的流程」
      **能管住大部分、但管不住全部**：问「怎么请假」，模型仍然把
      休学/退学/复学/缓考四篇里的句子拼成了一套"请假流程"，还写着
      「学生凭离校通知办理好离校手续后离校」。学生照这个去办就是去办退学。

      提示词是"请求"，代码是"保证"。既然已经**确定性地算出**
      问句里的动作没出现在任何片段里，那这一步就不该再问模型意见。

    Args:
        miss: `_missing_actions()` 算出来的缺失动作词
        hits: 检索到的片段（用来告诉用户"命中的那些讲的是别的事"）
        query: 原问句 —— 只用来判"这件事归哪个部门管"（`refusals.who_to_ask`），
            问宿舍的指后勤、问请假的指学生工作处，不再一律指教务处。

    文案见 `services/refusals.py::docs_no_procedure`。
    """
    # 动作词表里混着一类**现象词**（「丢了」「遗失」），判定要用，
    #   但直接念给用户很别扭：问「校园卡丢了怎么补」，答「没有写这件事（「丢了」）」。
    #   展示时换成用户真正要办的那件事。
    _shown = []
    for w in miss:
        t = _PHENOMENON.get(w, w)
        if t not in _shown:
            _shown.append(t)
    return R.docs_no_procedure(_shown, hits, query)

def quick_kind(s: str) -> str | None:
    """这句话能**只查一个工具**就答完吗？能就返回该走哪一类。

    Returns:
        `"weather"` / `"place"` / `"course"` / `"courselist"` / `"campus"` /
        `"clock"` / `None`

    判据放在 `services` 里而不是 `routers` 里，是因为**要用工具的语义**：
      「place」对应 `get_building_info`、「weather」对应 `get_weather`、
      「course」/「courselist」对应 `get_timetable` —— 映射关系写在路由器里会分裂成两份。
      `"campus"` 与 `"clock"` 是仅有的两个**连工具都不用调**的（常量与算式）。
    """
    s = s or ""
    # 天气优先：命中了「天气」就不该再按别的类判（「下雨天要不要带伞去图书馆」）
    if _WEATHER_Q.search(s):
        return "weather"
    # 日期 / 时刻 / 周次题：**连工具都不用调**，直接算出来。
    # 补。「今天星期几」落到 plan，模型顺便调了一次 get_timetable
    #   （读到 0 条课程），就为了说一句「今天星期五」。
    #   「今天几号」同样的问法，模型这次又没调 —— 调不调全看当日心情。
    #   这类问题的答案在代码里是常量，没有理由交给模型决定要不要查课表。
    if _CLOCK_Q.search(s) or _WEEK_NO_Q.search(s):
        return "clock"
    # 课程清单排在 place/course 之前：「这学期有哪几门课」问的是清单，
    #   而它既不含"在哪"也不含"哪个教室"，顺序无所谓 —— 放前面只是为了
    #   让"整学期一览"这条更明确的意图先被认出来。
    if _COURSE_LIST_Q.search(s):
        return "courselist"
    # 课程细节排在 place **之前**：
    #   「高等数学在哪个教室」同时命中 `_WHERE_Q` 的「在哪」和
    #   `_COURSE_DETAIL_Q` 的「哪个教室」，place 在前会去查楼名表
    #   `_place_text` 切掉「在哪」剩「高等数学个教室」，答「教学楼表里没有这个」。
    #   问的是"这门课在哪上"，答案在课表里，不在楼名表。
    #   `_CLASS_PERIOD_Q` 同一个道理：「下周三第几节、在哪」里那个「在哪」
    #   是"在**第几节**的那间教室"，不是"这栋楼在哪"。
    if _COURSE_DETAIL_Q.search(s) or _CLASS_PERIOD_Q.search(s):
        return "course"
    # 身体不适排在位置题**前面**：「受伤了去哪」也含「去哪」，
    #   但答案是校医院，不是某个楼名 —— 判给 place 会去查楼名表，回一句
    #   「教学楼表里没有『受伤了去』」。这条必须在 `_WHERE_Q` 之前。
    if _CLINIC_Q.search(s) and not _CLINIC_NOT.search(s):
        return "clinic"
    # 路线题排在位置题**前面**：「博文楼走过去要多久」也含地点，但问的是距离。
    #   放进 place 会答成「在南区」，而那半句上一轮已经说过了。
    if _ROUTE_Q.search(s) and not _WHERE_NOT.search(s):
        return "route"
    # 只点品类的问法要排在 place **之前**：「麻辣烫在哪」也含「在哪」，
    #   判给 place 会拿「麻辣烫」去查楼名表，回一句"教学楼表里没有这个"。
    #   路线题仍留在前面：「汉堡店怎么走」问的是路（虽然会绕，但不该给档口清单）。
    #   医学/营养题不进来：「胃疼吃什么药」不是问档口。
    if _CANTEEN_DISH.search(s) and not _ROUTE_Q.search(s) \
            and not _canteen_offtopic(s) and not _PLACE_RULE_Q.search(s):
        return "canteen"
    # 位置题：先排除「借问路之名问规定」的说法
    if _WHERE_Q.search(s) and not _WHERE_NOT.search(s):
        return "place"
    # 多目标比较放在 place **之后**：「最近的食堂在哪」问的是位置（place 接），
    #   「哪个食堂离图书馆最近」不带「在哪」，才轮到比较。
    if _NEAREST_Q.search(s):
        return "nearest"
    # 场馆本身（游泳馆）放在 place 之后：带「在哪」的仍按位置答，
    #   没有位置词的「有游泳馆吗」「我想游泳」才到这里。
    if _POOL_Q.search(s) and not _POOL_NOT.search(s):
        return "venue"
    # 「几个楼」放在 place 之后：带「在哪」的仍按位置处理
    if _CAMPUS_COUNT_Q.search(s):
        return "campus"
    # 待办清单放最后：它跟"在哪/几点"不冲突，放前面只是徒增误判面。
    # 「把刚才那份计划记成待办」也含「待办」，但它不是**清单**，是**写入**。
    #   被这条接走会回「你还没有记待办。跟我说『记一下周四交作业』」——
    #   而上一屏就摆着一份七天计划。带写入动词的句子一律不进 quick，
    #   交给路由层先试「从上一份计划里直接抽」（见 routers/planner.py 的 _apply_plan_todos）。
    if _TODO_Q.search(s) and not any(h in s for h in _TODO_HINTS):
        return "todo"
    # 食堂：放在 place 之后（「食堂怎么走」要给地图，不是给档口清单）
    # 医学/营养题同样排除（「感冒了喝什么」不该回一杯奶茶）
    if _CANTEEN_Q.search(s) and not _canteen_offtopic(s) and not _PLACE_RULE_Q.search(s):
        return "canteen"
    return None


DOCS_PROMPT = (
    "你是学校教务处的**办事向导**。学生问的是学校的规定、办事流程或学期时间安排。\n"
    "下面会给你检索到的《学校文档片段》。**只能依据片段回答**，片段以外的一律不写。\n\n"
    "回答要求：\n"
    "① 第一句直接给结论（能不能办 / 在哪办 / 是哪天），不要「同学你好」这种开场。\n"
    "② 需要多步的，用 1./2./3. 写清：走哪个系统或去哪个办公室、找谁、带什么、"
    "有没有前置条件（比如「以报告形式附家长意见」）。\n"
    "③ 最后**单独一行**写出处：来源：《文档名》，多篇用「、」并列。"
    "（**不要**加反引号、不要加粗 —— 照抄格式会让页面上真的出现两个反引号。）"
    "**同一篇只列一次**；如果这一条你回答的是「手册里没写」，"
    "就不要写来源那一行 —— 没写就是没写，标了出处反而像有依据。\n"
    "④ 片段里没有的细节（办理时限、具体表格名、电话）**一律不写**，"
    "不要用常识补全 —— 补出来的东西学生照着做会白跑一趟。\n"
    "⑤ 如果片段明显答不上这个问题，就直说「学校手册里没有写这一条」，"
    "并建议联系教务处（0591-83969194）或辅导员。\n"
    "⑥ 用中文，300 字以内，不要客服腔。\n"
    # 补。「寒假放到几号」答「开始放寒假」，
    #   「暑假放到几号」答「学期结束，开始放暑假」——
    #   问的是**结束**，答的是**开始**，而且读起来还挺像答案（有日期、有出处），
    #   用户很可能就信了。校历原文只写「起放寒假」，
    #   真正能推出来的"放到哪天"要看第二学期「正式上课」。
    #   这一条是**理解要求**（问的是哪个端点），不是行为禁令，
    #   所以放在提示词里有效（「别调工具」那种禁令才无效 —— 那要改的是流程）。
    #   确认有效之前，不再往这里加"靠模型自觉"的规则；测过无效就得搬进代码。
    "⑦ 问「放到几号 / 到什么时候 / 什么时候结束」这类**结束端点**时："
    "如果片段只给了**开始**日期（「X 月 X 日起放寒假」），就明说"
    "「手册只写了 X 月 X 日开始，结束日期没写」——"
    "**不要**把开始日期当成结束日期回答，也不要用「学期结束」冒充「假期结束」。"
    "片段里要是有下学期的开学日期，可以补一句「下学期 X 月 X 日开学」，让他自己估。\n"
    # 补。同一句「图书馆几点开门」两次答案不同：
    #   一次「8:00-22:00」，另一次只有「8:00 开门」。后者不算错，但等于没答完 ——
    #   问开放时间的人真正要的是"能待到几点"。这条属于**完整性**要求，
    #   跟前面几条一样是提示词管得住的那一类（不是"该不该调工具"）。
    "⑧ 问「几点开门 / 几点关门 / 开放时间」时，把**起止两个时间**都写出来"
    "（「周一至周日 8:00-22:00」）。只给开门时间等于只答了一半。\n"
    # 语料里有一类小节专门写「这一页没写的（别猜）」（缓考、辅修、新教务系统）。
    #   它存在的意义是：让「手册确实没写材料清单」这件事**可被检索到**，
    #   而不是让模型凭常识补一份材料清单。这里要明说怎么用这一段。
    "⑨ 片段里如果有「这一页没写」「没有采集」这类说明，那是**手册自己承认没写**："
    "照实转述（「手册只写了申请路径，没写要交什么材料」），再给下一步"
    "（以平台表单实际要求的字段为准 / 问教务处 0591-83969194）。"
    "**不要**因为别处有类似流程，就把那份流程的材料清单搬过来 —— "
    "缓考不是休学，辅修不是转专业。\n"
    "⑩ 片段只提到「有某个功能 / 某个模块」而没有操作步骤时，只答到这一层："
    "「新教务系统里有免听这个模块，具体入口以平台里看到的为准」，"
    "**不要**编菜单名和表单名 —— 那些字片段里没有。"
)


# 正文自己就说"没写"的问句特征。只在**开头**判定 —— 正常回答里偶尔也会出现
# 「手册没有写具体时限」这种半句，那是有依据的回答，出处照样该留。
_NO_ANSWER_HINT = re.compile(r"没有写|没有相关|未提及|没有找到|查不到|没有具体|没有明确")


def _clean_sources(ans: str) -> str:
    """把回答里的「来源：」行规范化。

    两个真问题：

      ① **重复**：同一篇文档被检索到两段（不同 section），模型就列了两遍 ——
         「来源：《8.学生缓考办理流程》、《新教务系统操作指南》、
          《图书馆借阅流程》、《图书馆借阅流程》」。同一篇出现两次，
         读起来像系统把文档数错了。
      ② **自相矛盾**：正文写「学校手册里没有写具体的考试安排」，
         下一行却标着四个出处。既然没写，那四个出处就是**凑数的** ——
         而标出处这个动作本身会造成答案有依据的假象。

    为什么放后处理而不是写进提示词：提示词是"请求"，这里要的是"保证"。
      而且提示词里已经有三条「不要…」，再加一条只会稀释前面的。
      况且这两件事（去重、删空出处）都是**纯文本操作**，不需要模型判断。
    """
    if not ans:
        return ans
    # 「考试安排」那条答案把出处写成了
    #   「…教务服务。`来源：《…操作指南》`」—— 反引号是**提示词自己带的**
    #   （第 ③ 条若写 `来源：《文档名》`），模型会照抄，页面上就真的
    #   出现一对反引号。两头都修：提示词去掉反引号，这里再兜一次。
    #   顺便把"跟在正文后面"的出处搬到独立一行 —— 否则下面的按行处理抓不到它。
    ans = ans.replace("`", "")
    ans = re.sub(r"[ \t]*(?<!^)(来源：)", r"\n\1", ans, flags=re.M)
    lines = ans.splitlines()
    idx = [i for i, ln in enumerate(lines) if ln.strip().startswith("来源：")]
    if not idx:
        return ans
    body = "\n".join(ln for i, ln in enumerate(lines) if i not in idx).rstrip()
    # 正文开头就说"没写" -> 出处整行删掉（它不构成依据）
    if _NO_ANSWER_HINT.search(body[:80]):
        return body
    seen = []
    for i in idx:
        for n in re.findall(r"《([^》]+)》", lines[i]):
            if n not in seen:
                seen.append(n)
    if not seen:
        return body
    # 统一的出处只留一行、按出现顺序、同名只一次；序号前缀一并洗掉。
    # 去重要在**洗掉序号之后**做：向量检索给的篇名带「9.」，
    #   文件名兜底给的篇名不带 —— 先按原样去重，同一篇就会列两遍
    #   （验证「查卷怎么申请」：来源：《学生查卷申请办理流程》《学生查卷申请办理流程》）。
    from services.docs_fallback import name_key
    names = []
    for n in seen:
        n2 = name_key(n)
        if n2 not in names:
            names.append(n2)
    return body + "\n\n来源：" + "".join(f"《{n}》" for n in names)


async def ask_docs(goal: str, context: str = "") -> tuple[str, list]:
    """查学校文档并作答，返回 `(回答, trace)`。

    **查不到就不调模型**，直接给固定口径。
    这一点是故意的：检索为空时让模型自由发挥，它一定会编出一套流程，
      而且编得像模像样 —— RAG 最典型的出错方式。既然手上没有依据，
      索性连模型都不调，从机制上保证「不知道就说不知道」。顺带还省一次 token。

    为什么要带 trace 回来：这条路上「查过没有」和「查到了」必须能分辨。
      只给一句回答，学生无法核对它是不是编的；带上 `hit` 与 `snippets`，
      前端就能画成灰点并让人点开原文 —— 这是这条链路唯一可验证的部分。

    Args:
        context: 上一轮的问句（只在追问时传）。「那要多久」「还要带什么」单独检索
            是废句 —— 向量检索 0 命中，于是系统回「手册里没写」，而上一轮刚答过。
            带上上一轮原句一起查，检索与判据都用这一句拼出来的 `search_q`。

    限流由调用方负责：`routers/planner.py::generate_plan` 一进门就
      `_rate_allow(f"plan:{user.id}")`，本函数不再重复计数
      （否则同一个请求会扣两次额度）。
    """
    from services import qdrant as qd

    question = (goal or "").strip()
    if not question:
        return "", []

    ctx = (context or "").strip()
    # 追问拼上文：检索与「动作/实体」判据都看这一句，两者必须同源 ——
    #   只看问题时「那要多久」抽不出任何实体，会一路放行到模型。
    search_q = f"{ctx} {question}".strip() if ctx else question
    _args = {"query": search_q[:40]}

    def _trace(*, hit: bool = False, ok: bool = True, summary: str = "",
               snips: list = None) -> list:
        """这一步的 trace。拒答一律 hit=False —— 查过但没有这一条。"""
        steps = trace_step("search_campus_docs", _args,
                           {"hits": []} if ok else {"error": "search_failed"},
                           summary)
        steps["hit"] = bool(hit)
        steps["snippets"] = snips or []
        return [steps]

    # 整块话题没收录：检索都不用做。语料里没有这一块时，检索一定会
    #   把最近的一篇顶上来（问保研条件 -> 奖助学金），模型再照着凑一套条件。
    #   这一类不是"动作没写"，是"根本没这个话题"。
    _topic = _no_doc_topic(search_q)
    if _topic:
        logger.info("文档问答：问的是没收录的话题（%s），按未收录回答（未调模型）", _topic[0])
        return R.docs_no_topic(*_topic), _trace(summary="手册没有收录这个话题")

    try:
        hits = await qd.search_docs(search_q, top_k=4)
        hits = _prefer_named_source(search_q, hits)
        # 同族流程互斥：问休学就别带上复学那一篇（见 `_drop_sibling_processes`）
        hits = _drop_sibling_processes(search_q, hits)
        # 向量没给满 4 条时，用**文件名/常问**匹配到的那一篇补在末尾（最多 1 篇）。
        #   「退学怎么办」验证只命中《新教务系统-学籍异动》（在系统里点哪几个菜单）
        #   而《退学手续办理流程》（家长意见、行政楼 209、凭离校通知离校）一条都没进来
        #   —— "退学"两个字在那篇**正文里一次都没出现**，全靠标题。
        #   短查询的向量分救不了它（0.39，低于阈值），但文件名是硬信号。
        #   只**填空位**、排在向量结果后面：不挤掉任何一条，也不改判据顺序
        #      （`_entity_mismatch` 只看第一条，那条仍是向量给的最优）。
        if hits and len(hits) < 4:
            try:
                from services.docs_fallback import local_doc_hits, name_key
                _have = {name_key(str(h.get("source") or "")) for h in hits}
                for _extra in local_doc_hits(search_q, limit=1):
                    if name_key(str(_extra.get("source") or "")) not in _have:
                        hits = hits + [_extra]
                        logger.info("文档检索补位：按文件名/常问补上《%s》",
                                    _extra.get("source"))
            except Exception as e:              # noqa: BLE001 —— 补位失败就当没补
                logger.warning("文件名补位失败：%s: %s", type(e).__name__, e)
    except Exception as e:                      # noqa: BLE001
        logger.warning("文档检索失败：%s: %s", type(e).__name__, e)
        hits = []
        # 检索失败必须和「手册没写」分开：前者重试即可，后者要去找教务处。
        #   混成一句，学生会以为学校没这条规定。
        return R.DOCS_UNREACHABLE, \
            _trace(ok=False, summary="检索服务这次没连上")

    if not hits:
        # 向量检索为空时按**文件名**兜底一次。
        #   「校历在哪看」向量 0 命中（短查询 + 专有名词，语义太弱），
        #   而语料里就有一篇《…校历》。学生问话用的往往就是文件名里的词。
        #   兜底只给材料、不下结论 —— 上层 `_missing_actions()` 照样会拦住
        #   「问补办、命中充值」这种同主题不同动作的情况。
        try:
            from services.docs_fallback import local_doc_hits
            hits = local_doc_hits(search_q)
            if hits:
                logger.info("文档向量检索为空，按文件名兜底命中《%s》", hits[0]["source"])
        except Exception as e:                  # noqa: BLE001 —— 兜底失败就当没兜底
            logger.warning("文件名词条兜底失败：%s: %s", type(e).__name__, e)
            hits = []

    if not hits:
        # 这条和下面「动作缺失」那条走同一套文案。
        #   不能只写「没有写这一条」：用户不知道"这一条"指什么。
        #   问句里抽得出动作词就点名（「没有写这一件事（「请假」）」），
        #   抽不出来（问的是"学校几点放学"这种没有动作的）才用泛指的。
        _miss2 = _missing_actions(search_q, [])
        if _miss2:
            return _docs_no_procedure_answer(_miss2, [], search_q), \
                _trace(summary="手册里没有相关条目")
        return R.docs_no_write(search_q), \
            _trace(summary="手册里没有相关条目")

    snippets = []
    for i, h in enumerate(hits, 1):
        snippets.append(f"[片段{i}]《{h['source']}》·{h['section']}\n{h['text']}")
    # 追问要告诉模型「这是接着上一轮问的」：否则它只看到「那要多久」，
    #   片段一多就不知道"多久"指的是办理时限、借期还是假期长度。
    _ask_line = question if not ctx else f"{question}（上一轮问的是：{ctx}，这句是追问）"
    user = ("学生的问题：" + _ask_line + "\n\n"
            "检索到的学校文档片段：\n\n" + "\n\n".join(snippets))

    # 场馆：问句点了名、命中的篇名里却没有它 —— 手册没有这类规定。
    #   排在易混表之前没意义（场馆不在易混表里），但要排在实体检查之前：
    #   否则「体育馆怎么预约」会被"预约"在篇名里这条例外放过去。
    _venue = _venue_without_doc(search_q, hits)
    if _venue:
        logger.info("文档问答：问的是场馆（%s），篇名里没有它，按手册未写回答（未调模型）", _venue[0])
        return _docs_wrong_entity_answer(_venue, hits, search_q), \
            _trace(summary=f"命中 {len(hits)} 段，讲的是别的场地")

    # 先查「同一对象、两件事」：问「成绩怎么查」，命中《查卷申请办理流程》。
    #   对象对得上、动作看着也对得上，只有"问的是哪件事"对不上 —— 只能点名判。
    #   这一层排在张冠李戴前面：它是**点名的一对一规则**，答得比通用那句准。
    #   「校园卡丢了怎么补」就是例子 —— 通用那层只会说「讲的是别的东西」，
    #   而这里能点出"那是学生证，去一站式/后勤"。
    _cf = _confusable_mismatch(search_q, hits)
    if _cf:
        logger.info("文档问答：问句与片段是易混对（%s），按手册未写回答（未调模型）", _cf[0])
        return _confusable_answer(_cf, hits), \
            _trace(summary=f"命中 {len(hits)} 段，是容易混的另一件事")

    # 再查「张冠李戴」：问的是食堂、命中讲的是图书馆。
    #   这一层必须排在动作词前面 —— 对象不对的时候，动作对不对已经无关紧要。
    _ents = _entity_mismatch(search_q, hits)
    if _ents:
        logger.info("文档问答：问的是「%s」，命中片段讲的是别的实体，按手册未写回答（未调模型）",
                    "、".join(_ents))
        return _docs_wrong_entity_answer(_ents, hits, search_q), \
            _trace(summary=f"命中 {len(hits)} 段，讲的不是这件事")

    # 再查「问结束、只有开始」：问「寒假放到几号」，校历只写「1/21 起放寒假」。
    #   提示词那条 ⑦ 试过，不生效 —— 端点理解得靠代码。
    _he = _holiday_end_missing(search_q, hits)
    if _he:
        logger.info("文档问答：问的是「%s」结束时间，片段只有开始日期（%s），按未写回答（未调模型）",
                    _he[0], _he[1])
        return _holiday_end_answer(_he), _trace(summary="只有开始日期，没有结束时间")

    # 同族：「国庆放几天」—— 校历只有日期，没有任何天数，模型却补了个"共1天"。
    _hs = _holiday_span_missing(search_q, hits)
    if _hs:
        logger.info("文档问答：问的是「%s」放几天，片段里没有天数，按未写回答（未调模型）", _hs[0])
        return _holiday_span_answer(_hs), _trace(summary="只有日期，没有天数")

    # 问句里的动作在片段里压根没有 —— 这时最危险：模型会拿同主题的另一件事顶替。
    _miss = _missing_actions(search_q, hits)
    if _miss:
        # **直接返回固定口径，不调模型**。
        #   只给模型一段强提示、让它自己判断"不写"，能管住大部分但管不住全部
        #   （「怎么请假」就被编成了休学流程）。既然缺失是确定性算出来的，
        #   这一步就没有理由再让模型发挥。省一次 token，换一个"绝不编"的保证。
        logger.info("文档问答：动作「%s」不在任何片段里，按手册未写回答（未调模型）",
                    "、".join(_miss))
        return _docs_no_procedure_answer(_miss, hits, search_q), \
            _trace(summary=f"命中 {len(hits)} 段，没讲到这个动作")

    # 通用门控：上面几条都是**点名**判据，只能覆盖想得到的错法。
    #   这一条看三个与话题无关的信号（问句生词比例 / 最优片段覆盖率 / 篇名重合度），
    #   挡住「语料根本没这块、检索却硬顶一篇上来」的情况。
    #   排在点名判据之后：能点名就用点名的话，说不清才用这句通用的。
    from services import refusal_gate
    _risk = refusal_gate.risk(search_q, hits)
    if refusal_gate.should_refuse(search_q, hits):
        logger.info("文档问答：候选与问句对不上（risk=%.2f），按手册未写回答（未调模型）",
                    _risk)
        return R.docs_no_write(search_q), \
            _trace(summary="候选片段与问句对不上")

    # 这条路已是硬拦截、不调模型，所以不需要「强提示模型」的措辞要求
    #    （不许套别的流程 / 不许标出处 / 不许编窗口名）——
    #    留着会造成这条路仍靠提示词兜底的误读。
    try:
        answer = (await glm_chat(
            [{"role": "system", "content": DOCS_PROMPT},
             {"role": "user", "content": user}],
            # 显式给超时：不传就走 glm 的默认 180 秒，
            #   而线上网关 60 秒就 504 —— 用户等两分钟只看到「生成失败」。
            #   这条路前面还有一次 embedding，余量留得比规划路宽松一点。
            temperature=0.2, max_tokens=700, timeout=30,
        )).strip()
        if answer:
            # 出口：整句复述系统提示就换掉。判据是逐字命中，不是关键词。
            from services import guard as _guard
            if _guard.leaks(answer, DOCS_PROMPT):
                logger.warning("文档回答疑似复述系统提示，已替换为固定文案")
                return R.INJECTION, _trace(summary="回答触发出口防护")
            # 出处去重 / 答不上来时不标出处（见 _clean_sources 的说明）
            return _clean_sources(answer), \
                _trace(hit=True, snips=docs_snippets(hits),
                       # 数**篇**不数**段**：同一篇常被切成好几块，
                       #   写「命中 3 篇」而依据里只有 2 篇，用户一眼就能看出对不上。
                       summary=f"手册命中 {_distinct_docs(hits)} 篇")
    except Exception as e:                      # noqa: BLE001
        logger.warning("文档问答调用模型失败，降级为原文摘录：%s: %s", type(e).__name__, e)

    # 模型不可用：直接把最相关的一段原文摆出来，**不加工**，也不假装是答案
    top = hits[0]
    return (f"（AI 暂时没响应，先给你最相关的一段原文，未加工）\n\n{top['text']}\n\n"
            f"来源：《{top['source']}》\n"
            f"急的话直接问{R.who_to_ask(question)}，他们能给准确答复。"), \
        _trace(hit=True, snips=docs_snippets(hits[:1]), summary="AI 不可用，直接给原文")


# ============ 天气：按「问的是哪天」报 ============
# 修口径。用户问「明天上课要带伞吗」，拿到的回答是
#   「福州马尾 现在 阴 26℃，西北风，湿度 59%」—— **答的是现在，问的是明天**。
#
#   根因：quick 分支只用了实况（`get_weather` 的顶层就是 live 字典），
#   而高德一起返回的 3 天预报（`forecast`）就挂在同一个结果里，一直没人读。
#
#   三条口径（改之前先读懂）：
#     ① 问句里点了日期（明天 / 后天 / 明后天 / 下周三）-> **按天报预报**，
#        第一句先说「要带伞 / 不用带伞」，再说白天夜间和温度；
#     ② 没点日期 -> 报实况，再补一句**今天夜间**的结论（问"要带伞吗"的多半是现在要出门）；
#     ③ 预报拿不到、或者超出 3 天 -> **明说拿不到**，绝不许拿实况冒充那天。
#        优先说"明天的预报还没出来"，也不能让一个要出门的人按错数据带错伞。
_WX_RAINY = re.compile(r"雨|雪|雷|冰雹|冻雨")
_WX_DAY_NAME = {0: "今天", 1: "明天", 2: "后天", 3: "大后天"}


def _wx_casts(res: dict) -> list:
    """从工具结果里取预报列表（高德 casts，字段见 services/amap.py）。"""
    return [c for c in (res.get("forecast") or []) if isinstance(c, dict)]


def _wx_cast_on(casts: list, d) -> dict | None:
    iso = d.isoformat()
    for c in casts:
        if str(c.get("date") or "")[:10] == iso:
            return c
    return None


_WX_NUM = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
           "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6}


def _weekday_cn(d) -> str:
    return "周" + "一二三四五六日"[d.weekday()]


def _wx_hour_note(goal: str) -> str:
    """问「几点下 / 几点停」时先讲清楚：这份预报只到**天**级。

    「明天几点下雨」答的是「明天（10/25）不用带伞：多云」——
      问"几点"、答"不下"，看着像回避。数据源（高德）只有逐日预报，
      没有逐小时，这件事该说出来，而不是装作听懂了。
    """
    g = goal or ""
    if not re.search(r"几点|什么时候|啥时候|多长时间", g):
        return ""
    if not re.search(r"下雨|下雪|雨停|雪停|下到|停|淋", g):
        return ""
    return ("预报只到天级（哪天、什么天气、最高最低温），"
            "说不了具体几点下、几点停。\n")


def _wx_targets_all(goal: str, today) -> list:
    """问句里点了哪几天（**不裁剪**）。返回 `[(date, offset)]`；空 = 问"现在"。

    为什么不在这里裁 3 天：用户问「下周三会下雨吗」，那天离现在 5 天，
      高德只有 3 天预报。裁掉之后它就变成"没提日期"→ 走实况，
      于是问下周三人拿到「现在 26℃」—— 换了个方式答非所问。
      所以这里全给出来，由调用方区分「没点日期」和「点了但太远」，后者要明说。
    """
    g = goal or ""
    # 「现在 / 此刻」是明确问当下的（句子里同时出现更远的时间词时不这么判）
    if re.search(r"现在|此刻|实时|这会儿|当前", g) \
            and not re.search(r"明天|后天|下周|未来|接下来|这几天", g):
        return []

    # 「未来三天 / 接下来两天 / 后面几天」：`_parse_relative_dates` 不认这一套
    m = re.search(r"(?:未来|接下来|后面|今后|最近)\s*([一两二三四五六3-6])\s*天", g)
    if m:
        n = _WX_NUM.get(m.group(1), 3)
        return [(today + timedelta(days=i), i) for i in range(max(1, min(n, 6)))]
    if re.search(r"这几天|这两天|近几天", g):
        return [(today + timedelta(days=i), i) for i in range(3)]

    r = _parse_relative_dates(g, today)
    if not r:
        return []
    start, n = r
    try:
        n = max(1, min(int(n or 1), 6))
    except (TypeError, ValueError):
        n = 1
    base = (start - today).days
    return [(start + timedelta(days=i), base + i) for i in range(n)]


def _wx_targets(goal: str, today) -> list:
    """能落进 3 天预报窗口的那几天（"按天报"用这个）。"""
    return [(d, o) for d, o in _wx_targets_all(goal, today) if 0 <= o <= 2]


def _wx_too_far(goal: str, today) -> list:
    """点了日期、但超出 3 天预报的那些天（要明确告诉用户查不到）。"""
    return [d for d, o in _wx_targets_all(goal, today) if 2 < o <= 14]


def _wx_feel_hint(hi: str, goal: str) -> str:
    """问「冷不冷 / 热不热 / 穿什么」时补一句体感。

    只在问句真的问了体感时才加：问「明天要带伞吗」的人不需要一句
      「不冷不热」来凑字数。温度取**白天最高**，因为学生出门基本在白天。
    """
    g = goal or ""
    if not re.search(r"冷|热|穿|外套|衣服|体感|闷", g):
        return ""
    try:
        h = int(float(str(hi).strip()))
    except (TypeError, ValueError):
        return ""
    if h >= 33:
        return "\n偏热，短袖就够，注意防晒补水。"
    if h >= 29:
        return "\n有点热，穿轻薄透气的。"
    if h >= 22:
        return "\n不冷不热，长袖或薄外套都行。"
    if h >= 16:
        return "\n有点凉，带件薄外套。"
    return "\n偏冷，出门加件厚外套。"


def _wx_trend_hint(casts: list, d, off: int, goal: str = "") -> str:
    """问「降温/升温」时，把用户问的那天和**后一天**的最高温摆在一起。

    补。「明天会降温吗」答的是
      「明天（10/24）要带伞：白天小雨、夜间多云，23~30℃，西北风 1-3 级。」——
      问的是趋势，给的是"要不要带伞"和两个温度数字，用户得自己判断 30℃ 算不算降。

    为什么不拿"今天"做参照：预报里根本没有今天的最高温（只有实况那一个瞬时温度），
    拿实况 26℃ 跟明天的 30℃ 比，得到的结论正好是反的。
    所以参照只能是**后一天**：问哪天，就把那天和它后一天放一起看。

    Returns:
        一段以换行开头的提示；没问趋势、或者温度拿不到时返回空串。
    """
    if not re.search(r"降温|升温|变冷|变热", goal or ""):
        return ""
    cur = _wx_cast_on(casts, d)
    if not cur:
        return ""
    try:
        h0 = int(float(str(cur.get("daytemp") or "").strip()))
    except (TypeError, ValueError):
        return ""
    lab0 = _WX_DAY_NAME.get(off) or f"{d.month}/{d.day}"
    nxt = _wx_cast_on(casts, d + timedelta(days=1))
    lab1 = _WX_DAY_NAME.get(off + 1) or f"{(d + timedelta(days=1)).month}/{(d + timedelta(days=1)).day}"
    if not nxt:
        return (f"\n{lab0}最高 {h0}℃，{lab1}的预报还拿不到，暂时看不出趋势。")
    try:
        h1 = int(float(str(nxt.get("daytemp") or "").strip()))
    except (TypeError, ValueError):
        return (f"\n{lab0}最高 {h0}℃，{lab1}的温度没给全，暂时看不出趋势。")
    diff = h1 - h0
    # 问哪个方向就答哪个方向。「明天会升温吗」而数据是降的，
    #   不能只甩一句「是在降温」—— 那等于没回答用户的问题（用户要的是"会不会升"）。
    want_down = bool(re.search(r"降温|变冷", goal or ""))
    if abs(diff) <= 1:
        return (f"\n{lab0}最高 {h0}℃、{lab1} {h1}℃，两天基本持平，"
                f"{'不会明显降温' if want_down else '不会明显升温'}。")
    if diff < 0:
        if want_down:
            return (f"\n{lab0}最高 {h0}℃、{lab1} {h1}℃，后一天低 {-diff}℃ —— "
                    f"会降温，注意添衣。")
        return (f"\n{lab0}最高 {h0}℃、{lab1} {h1}℃，后一天低 {-diff}℃ —— "
                f"不会升温，反而在降，注意添衣。")
    if want_down:
        return (f"\n{lab0}最高 {h0}℃、{lab1} {h1}℃，后一天高 {diff}℃ —— "
                f"不会降温，反而在升，别穿太多。")
    return (f"\n{lab0}最高 {h0}℃、{lab1} {h1}℃，后一天高 {diff}℃ —— "
            f"会升温，别穿太多。")


def _wx_one_line(c: dict, d, off: int, goal: str = "") -> str:
    """一天预报 -> 「明天（10/24）要带伞：白天小雨、夜间阴，20~26℃，东风1-3级。」"""
    day = str(c.get("dayweather") or "").strip()
    night = str(c.get("nightweather") or "").strip()
    lo = str(c.get("nighttemp") or "").strip()
    hi = str(c.get("daytemp") or "").strip()
    wind = str(c.get("daywind") or "").strip()
    power = str(c.get("daypower") or "").strip()

    rainy = bool(_WX_RAINY.search(day) or _WX_RAINY.search(night))
    label = _WX_DAY_NAME.get(off) or ""
    when = f"{label}（{d.month}/{d.day}）" if label else f"{d.month}/{d.day}"

    bits = []
    if day and night and day != night:
        bits.append(f"白天{day}、夜间{night}")
    else:
        bits.append(day or night or "天气未知")
    if lo and hi:
        bits.append(f"{lo}~{hi}℃" if lo != hi else f"{hi}℃")
    if wind:
        w = wind if wind.endswith("风") else wind + "风"
        bits.append(w + (f" {power} 级" if power else ""))

    # 结论放最前 —— 问"要不要带伞"的人第一眼只想看到「要/不用」
    line = f"{when}{'要带伞' if rainy else '不用带伞'}：{'，'.join(bits)}。"
    return line + _wx_feel_hint(hi, goal)


def _wx_now_line(res: dict) -> str:
    """实况一句：现在 阴 26℃，西北风3级，湿度 59%。"""
    parts = [f"现在 {res.get('weather') or '未知天气'} "
             f"{res.get('temperature') or '—'}℃"]
    wd = str(res.get("winddirection") or "").strip()
    wp = str(res.get("windpower") or "").strip()
    if wd:
        # 「西北」+「3」直接拼会变成「西北3风」—— 截图里那句「西北5风」就是这来的
        parts.append(f"{wd}风" + (f" {wp} 级" if wp else ""))
    if res.get("humidity"):
        parts.append(f"湿度 {res['humidity']}%")
    return "，".join(parts) + "。"


def _wx_night_hint(casts: list, today) -> str:
    """没点日期时补一句今晚结论（问"要带伞吗"的多半现在就要出门）。"""
    c = _wx_cast_on(casts, today)
    if not c:
        return ""
    night = str(c.get("nightweather") or "").strip()
    day = str(c.get("dayweather") or "").strip()
    if not (night or day):
        return ""
    rainy = bool(_WX_RAINY.search(night) or _WX_RAINY.search(day))
    tail = "有雨，出门记得带伞。" if rainy else "没有雨，不用特意带伞。"
    label = f"今天夜间{night}" if night else f"今天白天{day}"
    return f"{label}，{tail}"


def _weather_class_note(goal: str, courses: list) -> str:
    """问天气时顺带提了「上课」，补一句那天有几节课。

    只在**同时**出现「上课 / 有课」和日期时才加。普通问「明天要带伞吗」
      不需要知道课表，硬塞一句会显得答非所问；而这些课本身就在内存里
      （`_quick_reply` 已经查过一次），补一句不额外调任何工具。
    """
    g = goal or ""
    if not re.search(r"上课|有课|堂课|节课", g):
        return ""
    today = _date.today()
    tg = _wx_targets(g, today)
    if not tg or not courses:
        return ""
    d, off = tg[0]
    name = _WX_DAY_NAME.get(off) or f"{d.month}/{d.day}"
    hits = [c for c in courses if _course_on_date(c, d)]
    if not hits:
        return f"\n{name}没有课，不过要出门的话还是按上面的天气准备。"
    hits = sorted(hits, key=lambda c: (c.get("slot_order") or 0))
    first = hits[0]
    head = f"\n{name}你有 {len(hits)} 节课"
    start = str(first.get("start_time") or "").strip()
    where = str(first.get("location") or "").strip()
    if start:
        head += f"，第一节 {start}"
    if where:
        head += f" 在{where}"
    return head + "。"


def course_name_in(goal: str, courses: list) -> str:
    """这句话点名了课表里的哪门课？返回**课名**；没点名返回空串。

    从 `routers/planner.py` 的 `_course_in` 提上来的。
      为什么要收拢成一份：两份实现必然分叉 —— planner 那份按**子序列**比
      （「计组」能对上「计算机组成原理」），而 `quick_answer("course")` 那份
      只做**子串**，于是同一句「计组老师是谁」：
        · 走本地问课那条路 → 认得出课名，答「计算机组成原理，赵老师」；
        · 走单工具直答那条路 → 答「你这学期没有『计组老师是谁』这门课」。
      同一个系统两种答案，比两边都答错更让人不敢相信它。

    算法：中文没有空格，整句是一个连续串 —— 所以滑窗取**句子**的子串当候选，
    再判它是不是**课名**的子序列（「高…数」是「高等数学」的子序列），从长到短。
    取最长的那个命中。两个字的门槛是必须的：一个字太容易撞（「上」「课」）。

    这里**不带**"问课迹象"那道闸（那个在 planner 的 `_course_in` 里）：
       本函数的调用方（quick_answer 的 course 分支）已经确定是课程题了。
    """
    g = re.sub(r"[^\u4e00-\u9fa5A-Za-z]", "", goal or "")
    if not g:
        return ""
    best, best_len = "", 0
    for c in courses or []:
        name = (c.get("name") or "").strip()
        if len(name) < 2:
            continue
        for L in range(min(len(name), len(g)), 1, -1):
            if L <= best_len:
                break
            hit = False
            for k in range(len(g) - L + 1):
                tok = g[k:k + L]
                it = iter(name)
                if all(ch in it for ch in tok):
                    hit = True
                    break
            if hit:
                best, best_len = name, L
                break
    return best


# 「骑车去知行楼要多久」——从原句里读前提，不读就会把骑行按步行答。
_BIKE_Q = re.compile(r"骑|单车|自行车|电动车|电瓶车|小电驴")
# 「走过去要多久」接在「哪个教室」后面时，取出的"地名"是疑问词。
_ASKY_PLACE = re.compile(r"哪|什么|几")


# 口语叫法 -> 地图上的点位名。地图搜索只认点位名，不能照着用户的原词让他搜
#   「游泳池」「医务室」—— 那两样在 `PLACES` 里都没有，搜出来是空的。
_POI_ALIAS = {"游泳池": "游泳馆", "医务室": "校医院", "卫生所": "校医院"}


def quick_answer(kind: str, res: dict, goal: str = "") -> str:
    """把「只查了一个工具」的结果说成人话。**不调模型**。

    为什么不调模型：
      · 天气和楼名都是**确定数据**，模板化 0 延迟、0 token，问句：「天气怎么样」
        不用等 20 秒；
      · 更重要是**不许它编**：模型在「博文楼到底在南区还是北区」上有幻觉空间
        （「博文」很容易被联想成文科楼），而 `_norm_building` 是查楼名表的，
        它说南区就是南区。这类事实题没有任何理由经过一轮语言模型。
      · 查不到时同样诚实说明，不给「大概在附近」这种猜测 —— 猜错的导航
        比说"不知道"更害人。

    Args:
        kind: `quick_kind()` 的返回值。
        res:  工具返回的结构化结果。
        goal: 原句（课程题要从里面取课名）。
    """
    if kind == "nearest":
        # 这类问题若落入文档路，会回答「学校手册里没有写哪个食堂离图书馆最近」。
        #   坐标与路网均为本地数据，可直接计算，无需查手册。
        cat = res.get("cat") or ""
        ref = (res.get("ref") or "").strip()
        items = res.get("items") or []
        if not cat:
            return None                     # 认不出类目，交给后面正常流程
        if not ref:
            # 没有参照点就不算：后端拿不到实时定位（位置在浏览器里），
            # 拿学校中心当起点会算出一个"真数字"，但它不是用户要的那个距离。
            return (f"要算哪个{cat}最近，得先知道从哪儿算 —— 我这边没有实时定位。"
                    f"说一句「哪个{cat}离图书馆最近」这样带一个楼名，"
                    f"我按校内路网算给你。")
        if not items:
            return (f"离{ref}最近的{cat}这次没算出来（可能{ref}不在校内路网的覆盖范围内）。\n"
                    f"打开「校园地图」页选这个点，能看到它在图上哪个位置。")
        top = items[0]
        line = (f"离{ref}最近的{cat}是 **{top['name']}**，"
                f"走校内步行道约 {top['meters']} 米（{top['minutes']} 分钟）。")
        if len(items) > 1:
            line += ("\n其他几个："
                     + " · ".join(f"{x['name']} {x['meters']} 米" for x in items[1:]))
        line += "\n（按校内路网算的，和「校园地图」页画的是同一条路。）"
        return line

    if kind == "route":
        # 起终点都在校内时，用**与「校园地图」页同一张自建路网**算真实步行米数，
        #   对话和地图给出的是同一个数字（前后端逐条对拍，见 tools/test_campus_route.py）。
        #   不用高德：它只认市政道路，知行楼到致远楼会给 1.7 公里。
        #   算不出来的三种原因（缺起点、地名不在点位表、超出路网范围）分不要提清
        #   不猜一个数字糊弄过去。
        from services import campus_route as _cr

        r = res.get("route") or {}
        a = (res.get("from") or "").strip()
        b = (res.get("to") or "").strip()
        _ok = _cr.available()
        pa = _cr.resolve_place(a) if (_ok and a) else None
        pb = _cr.resolve_place(b) if (_ok and b) else None

        # ① 地名先认一遍 —— 认不出起点时，给了起点照样算不出来
        for _bad, _hit in ((a, pa), (b, pb)):
            if _ok and _bad and not _hit:
                if _ASKY_PLACE.search(_bad):
                    return ("要去的地方还没说定 —— 你给我一个具体的地名，"
                            "我就能算出走多久（比如「图书馆」「博文楼」「东区餐厅」）。")
                _cands = _cr.suggest_places(_bad)
                if _cands:
                    # 「食堂」不是任何一个点位的名字（它们叫「XX餐厅」），列出来让用户挑
                    return (f"「{_bad}」对不上具体点位，学校里有几个："
                            + " / ".join(_cands) + "。\n"
                            f"说清是哪一个就能算，比如「从{_cands[0]}到图书馆」。")
                _near = _cr.closest_place(_bad)
                if _near:
                    return (f"校内路网里没有「{_bad}」，你是不是想说「{_near}」？\n"
                            f"如果是，问一句「从宿舍到{_near}多远」就行。")
                return (f"校内路网里没有「{_bad}」这个点位。\n"
                        f"能认的是教学楼、宿舍、食堂、图书馆、操场这类具体名字；"
                        f"换个说法再问，或者打开「校园地图」页直接选起终点。")

        if pa and pb and pa["name"] == pb["name"]:
            return f"起点和终点都是「{pa['name']}」，不用走。"

        # ② 调用方没带现成结果时自己算一遍（纯本地几何，毫秒级）
        if not r and pa and pb:
            r = _cr.plan_route([pa["lng"], pa["lat"]], [pb["lng"], pb["lat"]]) or {}
        if r:
            meters = int(r.get("meters") or 0)
            f = r.get("from_name") or (pa or {}).get("name") or a
            t = r.get("to_name") or (pb or {}).get("name") or b
            # 途经点里剔掉起终点自己：它们在判定半径内必然上榜
            via = [x for x in (r.get("via") or []) if x not in (f, t)]
            # 问「骑车要多久」就按骑行算：同一段路答成走路时间等于改了前提
            _bike = bool(_BIKE_Q.search(goal))
            _mins = _cr.bike_minutes(meters) if _bike else _cr.walk_minutes(meters)
            _way = "骑过去" if _bike else "正常速度"
            _road = "沿校内道路" if _bike else "走校内步行道"
            line = (f"从{f}到{t}，{_road}约 **{meters} 米**，"
                    f"{_way} {_mins} 分钟。")
            if _bike:
                line += "\n（按 15 km/h 估的，校园里人多、上下车另算。）"
            if via:
                line += "\n途中经过：" + " → ".join(via) + "。"
            line += ("\n（这个数和「校园地图」页画出来的路线一致 —— 同一张校内路网；"
                     "高德只认市政道路，会把校内短路绕远，所以没让它算。）")
            return line

        if a and b:
            if not _ok:
                return (f"「{a} → {b}」这次算不了（校内线路数据没加载上）。\n"
                        f"打开「校园地图」页，起点填 {a}、终点填 {b}，"
                        f"那里能画校内步行道并给出真实米数。")
            return (f"「{a}→{b}」都在校内，但中间那段路没接进路网，算不出米数。\n"
                    f"打开「校园地图」页选这两个点，它会吸附到最近的路口画出来。")

        if b:
            # 缺起点时顺带把目的地的归属答了，一句里两件事都办掉
            _reg = ""
            try:
                from routers import planner as _pl
                if pb and pb["name"] in _pl.NORTH_BUILDINGS:
                    _reg = "北区"
                elif pb and pb.get("type") == "teaching":
                    _reg = "南区"
            except Exception:                        # noqa: BLE001 —— 拿不到就不提
                _reg = ""
            _head = f"{pb['name']}在 **{_reg}**。\n" if (_reg and pb) else ""
            _tgt = pb["name"] if pb else b
            _verb = "骑行" if _BIKE_Q.search(goal) else "步行"
            return (_head +
                    f"要算到「{_tgt}」的{_verb}时间，得先知道从哪走 —— 说一句"
                    f"「从宿舍到{_tgt}」这样带上起点就行（宿舍、食堂、教学楼都认）。\n"
                    f"也可以直接打开「校园地图」页，起点终点各选一个，"
                    f"路线会画在校内步行道上。")
        return ("要算步行时间得知道起点和终点 —— 说一句「从 A 到 B」就行，"
                "比如「从知行楼到博文楼」；也可以打开「校园地图」页自己选。")

    if kind == "clinic":
        # 只给**确定的三件事**：点位在地图上、24 小时值班号、急症打 120。
        #   不写"多喝热水/吃什么药"—— 用药剂量给错比不给更危险，
        #   而手册里没有药品清单。请假/缓考顺势提一句，是因为学生接着就要问。
        return (f"身体不舒服先去**校医院**：它在校园地图的「其他」类里有独立点位，"
                f"搜「校医院」能定位，也能设成终点算步行路线。\n"
                f"校医院 **365 天 24 小时**有人，值班电话 {R.CLINIC_DUTY}；"
                f"急症（昏倒、大出血、喘不上气、高烧不退）直接打 120，别先跑校医院。\n"
                f"课上不了就跟辅导员说一声；考试赶上生病可以申请缓考，"
                f"手续问教务处（{R.PHONE}）。")

    if kind == "venue":
        # 只答游泳馆（唯一有独立点位、也真被问到的场馆）。
        #   开放时间手册确实没写 —— 这一句必须说"没写"，不能编一个 6:00-22:00。
        return ("学校有**游泳馆**，在校园地图的「其他」类里 —— 搜「游泳馆」能定位，"
                "也能设成起点/终点算步行路线（校内步行道）。\n"
                "开放时间、要不要预约、收不收费，手册里没写；"
                "这个得问体育组或场馆管理员，我不替你猜。")

    if kind == "weather":
        if res.get("error"):
            return ("天气这次没取到（天气接口没有返回）。学校所在地是福州马尾，"
                    "可以打开天气 App 看一眼；过一会儿再问我一次也行。")
        today = _date.today()
        casts = _wx_casts(res)
        targets = _wx_targets(goal, today)

        # ① 点了日期：逐天报，先给「要/不用带伞」
        if targets:
            lines, missing = [], []
            for d, off in targets:
                c = _wx_cast_on(casts, d)
                if c:
                    lines.append(_wx_one_line(c, d, off, goal))
                else:
                    name = _WX_DAY_NAME.get(off) or f"{d.month}/{d.day}"
                    missing.append(name)
            if lines:
                out = _wx_hour_note(goal) + "\n".join(lines)
                # 问的是趋势（降温/升温）就补一句两天的最高温对比 ——
                # 只对**最后一个** target 加，问「明天和后天」时不必每天都比一次。
                out += _wx_trend_hint(casts, targets[-1][0], targets[-1][1], goal)
                if missing:
                    out += f"\n（{'、'.join(missing)}超出 3 天预报，那天还查不到。）"
                far = _wx_too_far(goal, today)
                if far:
                    d = far[0]
                    out += (f"\n（{d.month}/{d.day} {_weekday_cn(d)} 还差 "
                            f"{(d - today).days} 天，超出 3 天预报，那天也查不到。）")
                return out
            # 全都没拿到（预报接口失败 / 问得太远）：说清楚，再给一条实况当参考
            return (f"{'、'.join(missing)}的预报暂时拿不到（高德只给未来 3 天）。\n"
                    f"{_wx_now_line(res)}出门前再看一眼天气 App。")

        # ② 点了日期但全部超出 3 天预报：明说查不到，不要退化成"报现在"
        far = _wx_too_far(goal, today)
        if far:
            d = far[0]
            return (f"{d.month}/{d.day}（{_weekday_cn(d)}）离现在还有 "
                    f"{(d - today).days} 天，高德只给未来 3 天预报，那天还查不到。\n"
                    f"{_wx_now_line(res)}\n到前一天再问我一次，就有预报了。")

        # ③ 没点日期：实况 + 今天夜间的结论
        out = _wx_now_line(res)
        hint = _wx_night_hint(casts, today)
        if hint:
            out += "\n" + hint
        if res.get("reporttime"):
            out += f"\n（数据时间 {res['reporttime']}）"
        return out

    if kind == "clock":
        # 「今天是几号 / 星期几 / 现在几点」—— 全站时间只从这一个地方取，
        # 不要在别处再写一遍 strftime（口径一分裂，两处就会差一天）。
        now = datetime.now()
        wd = "一二三四五六日"[now.weekday()]
        # 周次题先判：它问的是"第几周"，不是"今天几号"。
        #   走 `_week_number` 同一份算式，不要在这里另写一个 //7+1
        #   （两处口径一致才叫"同一份"；抄一遍就是两份，改一处必漏）。
        if _WEEK_NO_Q.search(goal or ""):
            wk = _week_number(now.date())
            if wk is None:
                return (f"今天 {now.strftime('%Y-%m-%d')}（周{wd}），不在学期内 —— "
                        f"本学期从 {SEMESTER_START.strftime('%Y-%m-%d')} 开始，"
                        f"共 {SEM_TOTAL_WEEKS} 周。")
            return (f"今天是 {now.month} 月 {now.day} 日（周{wd}），"
                    f"这学期第 {wk} 周，共 {SEM_TOTAL_WEEKS} 周。")
        if re.search(r"几点|时间|时刻", goal or ""):
            return f"现在 {now.strftime('%H:%M')}（{now.month}/{now.day} 周{wd}）。"
        if re.search(r"星期|周几|礼拜", goal or ""):
            return f"今天是 {now.month} 月 {now.day} 日，周{wd}。"
        return f"今天是 {now.strftime('%Y-%m-%d')}（周{wd}）。"

    if kind == "place":
        if res.get("error"):
            return "没听清是哪个地点，可以说得再具体一点（比如「博文楼」「知行楼B栋」）。"
        if res.get("venue"):
            _v = _POI_ALIAS.get(str(res.get("input") or ""), str(res.get("input") or ""))
            return (f"「{_v}」是校园场馆，不用分南北区作息 —— "
                    f"它在**校园地图**的「其他」类里有独立点位。\n"
                    f"打开「校园地图」页搜「{_v}」，能直接定位，也能设成起点/终点"
                    f"算步行路线（校内步道，不是机动车道）。")
        if res.get("virtual"):
            return (f"「{res.get('input')}」不是教学楼，可能是线上课（腾讯会议这类），"
                    f"也可能是田径场、体育馆这样的校园场馆 —— 场馆在校内地图上有独立点位，"
                    f"但不按南北区算作息。")
        if not res.get("building"):
            # 生活设施（图书馆/食堂/快递点/宿舍…）**是**校园地图上的点位，
            #   只是不在"教学楼表"里 —— 那张表只管教学楼（只有教学楼分南北区、按作息算）。
            #   不能一律答「校园教学楼表里没有『图书馆』…它可能是宿舍、食堂这类生活设施」
            #   等于告诉一个问路的人"这个东西可能不存在"。「从宿舍到图书馆怎么走」
            #   收到就是这么一句，而图书馆实际在地图第一个点位。
            _nm0 = str(res.get("input") or "")
            # 用户怎么说是一回事，地图上叫什么又是另一回事：
            #   「游泳池」在地图上叫「游泳馆」，「医务室」就是「校医院」。
            #   照原词让他去搜，搜出来是空的。
            _nm = _POI_ALIAS.get(_nm0, _nm0)
            if _NO_POI.search(_nm0):
                # 这些设施**地图上没有点位**，不能说「搜一下就能定位」。
                # 校医院/医务室单独给电话号码：《校园服务电话与校医院》里有 24 小时
                #   值班号，但问「在哪」走的是地图这条路 —— 只回一句"没收录"，
                #   半夜发烧的人还得再问一次。
                if re.search(r"医务室|校医院|卫生所", _nm0):
                    # 医务室 / 卫生所 = 校医院的口语叫法。地图上叫「校医院」，
                    #   不能回一句"没收录"—— 点就在那儿，是叫法不同。
                    return (f"「{_nm0}」就是**校医院** —— 校园地图的「其他」类里有"
                            f"「校医院」点位，搜「校医院」能定位，也能设成终点算步行路线。\n"
                            f"校医院 **365 天 24 小时**有人，值班电话 {R.CLINIC_DUTY}；"
                            f"急症先打 120。")
                return (f"校园地图上没有收录「{_nm}」这个点位，我不给你指一个不存在的位置。\n"
                        f"想知道它在哪，问后勤基建处或辅导员更准。")
            if _LIFE_POI.search(_nm):
                _line = (f"「{_nm}」不是教学楼，不用分南北区作息，"
                         f"但它在**校园地图**上有独立点位。\n"
                         f"打开「校园地图」页搜「{_nm}」，能直接定位，也能设成起点/终点"
                         f"算步行路线（校内步行道，不是机动车道）。")
                if re.search(r"校医院", _nm):
                    # 问路的人常常接着就要电话（半夜发烧尤其），一次给全。
                    _line += (f"\n校医院 **365 天 24 小时**有人，"
                              f"值班电话 {R.CLINIC_DUTY}；急症先打 120。")
                return _line
            return (f"校园教学楼表里没有「{res.get('input')}」。"
                    f"它可能是宿舍、食堂这类生活设施，或者是学校新盖的楼。"
                    f"你可以在「校园地图」页直接搜名字，那里收的点位比教学楼表全。")
        return (f"{res['building']} 在 **{res.get('region_label')}**。\n"
                f"南区和北区的作息最多差 10 分钟，赶课的话别按另一区的点走。\n"
                f"要走路路线就打开「校园地图」，输入起点终点，会给校内步行道（不是机动车道）。")

    if kind == "course":
        courses = res.get("courses") or []
        if not courses:
            return ("你的时间表里还没有课程。先到「时间表」页导入时间表，"
                    "之后问「某门课几点上、在哪上、谁教」我就能直接答。")
        # 课名匹配走 `course_name_in`（子序列，认得出「计组」「高数」这类简称）。
        #   滑窗**子串**匹配有两个问题，因此按分词后的词元匹配：
        #     ① 简称认不出 —— 「计组老师是谁」答「课表里没有『计组老师是谁』这门课」；
        #     ② 和 planner 的 `_course_in` 各写一份，改一处必漏一处。
        hit_name = course_name_in(goal, courses)
        hit = next((c for c in courses if (c.get("name") or "") == hit_name), None) \
            if hit_name else None
        if not hit:
            # 句子里**根本没点课名**时别回"没有这门课" —— 那句话把整句当成了课名。
            #   例：「明天有几节课」→「在哪个教室」，答「课表里没有『在哪个教室』这门课」。
            #   问的人只是没重复课名（上一轮已经说了），该反问一句课名。
            _rest = re.sub(
                r"在哪个教室|在哪上|在哪儿上|哪里上|哪个教室|几点上|几点上课|"
                r"谁教|老师是谁|任课老师|上课地点|在什么地方|有课吗|"
                r"^[那我的]+|[？?。，,、\s]", "", goal or "")
            if not _rest:
                return ("问哪门课的教室和时间？把课名带上就行 —— "
                        "比如「高数在哪个教室」「计组几点上」。\n"
                        "也可以先问「明天有课吗」，我按那天的课报。")
            return (f"你这学期的课表里没有「{goal.strip('？?。 ')}」这门课。\n"
                    f"可能是还没导入时间表，也可能是课程名跟我这边对不上 —— "
                    f"到「时间表」页看一眼时间表就知道。")
        bits = [f"{hit.get('name')}"]
        # 字段名不再猜：`_course_out()` 给出的键是 `date` / `start` / `end`
        #    **没有** `weekday`、也没有 `start_time`。读后者会取不到值
        #    两个都取不到 → 分支静默跳过，周几和时间永远不会出现，
        #    只剩一句「高等数学：启智楼 A301」。静默失效最难发现，因为它不报错。
        wd_cn = ""
        try:
            _anchor = _date.fromisoformat(str(hit.get("date") or "")[:10])
            wd_cn = "一二三四五六日"[_anchor.weekday()]
        except ValueError:
            _anchor = None
        if wd_cn and hit.get("start"):
            # 连堂：同一门课、同一天、下一节紧接上一节时，时间是**一整段**。
            #   库里一条 = 一个节次，直接取 hit 的 end 只说半节
            #   （实际运行：「数据结构在哪上课」答 08:10-08:55
            #   实际 08:10-09:45 —— 学生按 08:55 下课去赶下一件事就撞课）。
            #   节与节之间是 5 分钟课间（08:55 → 09:00），所以不能要求
            #   「下一节 start == 上一节 end」；留 25 分钟余量，只合真正的连堂，
            #   上午/下午分开上的同一门课不会被合掉。
            def _hm(v):
                try:
                    _h, _m = str(v or "")[:5].split(":")
                    return int(_h) * 60 + int(_m)
                except (ValueError, TypeError):
                    return None

            _end = str(hit.get("end") or "")
            _hit_start = _hm(hit.get("start"))
            _prev_end = _hm(_end)
            _same_day = sorted(
                [c for c in courses
                 if (c.get("name") or "") == (hit.get("name") or "")
                 and str(c.get("date") or "") == str(hit.get("date") or "")
                 and c.get("start")],
                key=lambda c: str(c.get("start") or ""))
            for _c in _same_day:
                _st = _hm(_c.get("start"))
                if _st is None or _hit_start is None or _prev_end is None:
                    break
                if _st <= _hit_start:          # 命中自己（或更早的记录）
                    continue
                if 0 <= _st - _prev_end <= 25:  # 紧接上一节 -> 合并
                    _end = str(_c.get("end") or _end)
                    _prev_end = _hm(_end)
                else:
                    break
            # 周次也要带上：课表里「1-8 周」的课在第 12 周并不上，
            #   只报「周三 08:10」会让人白跑一趟。
            _wk = str(hit.get("weeks") or "").strip()
            bits.append(f"周{wd_cn} {hit.get('start')}-{_end}"
                        + (f"（{_wk}）" if _wk else ""))
        if hit.get("location"):
            bits.append(str(hit["location"]))
        if hit.get("teacher"):
            bits.append(f"任课教师 {hit['teacher']}")
        elif hit.get("name"):
            bits.append("课表里没登记任课教师")
        return "：".join([bits[0], "，".join(bits[1:])]) + "。" if len(bits) > 1 else \
               f"{bits[0]}：课表里只登记了课程名，时间和地点都空着。"

    if kind == "courselist":
        # 「这学期有哪几门课 / 我一共几门课」—— 课表就在手上，列出来即可。
        courses = res.get("courses") or []
        if not courses:
            return ("你的时间表里还没有课程。到「时间表」页导入一下，"
                    "我再告诉你这学期有哪几门。")
        # 去重：同一门课一周可能上两次（周一 + 周三），清单里只该出现一次。
        # 按课名去重而不是按 id —— 用户问的是"几门课"，不是"几条记录"。
        seen: dict = {}
        for c in courses:
            nm = str(c.get("name") or "").strip()
            if not nm:
                continue
            if nm not in seen:
                seen[nm] = c
        if not seen:
            return "你的时间表里的记录都没有课程名，先去「时间表」页补一下。"
        # 按"第一次上课的星期几 + 时间"排序，读起来跟周表一致
        def _key(item):
            nm, c = item
            try:
                d = _date.fromisoformat(str(c.get("date") or "")[:10])
                return (d.weekday(), str(c.get("start") or ""), nm)
            except ValueError:
                return (9, "", nm)
        rows = []
        for nm, c in sorted(seen.items(), key=_key):
            bits = [nm]
            try:
                d = _date.fromisoformat(str(c.get("date") or "")[:10])
                wd = "一二三四五六日"[d.weekday()]
                if c.get("start"):
                    bits.append(f"周{wd} {c.get('start')}-{c.get('end')}")
                else:
                    bits.append(f"周{wd}")
            except ValueError:
                pass
            if c.get("location"):
                bits.append(str(c["location"]))
            multiple = sum(1 for x in courses
                           if (x.get("name") or "").strip() == nm) > 1
            rows.append("· " + "，".join(bits) + ("（一周多次）" if multiple else ""))
        return (f"这学期 **{len(seen)} 门课**：\n" + "\n".join(rows)
                + "\n（同名的只算一门；要问某门课的时间地点，直接说课名就行。）")

    if kind == "campus":
        # 楼名表就一份，不再抄 —— 抄了就会出现「课表页认得出、这里数不对」。
        # 延迟导入的原因和 `_tool_get_building_info` 一样：planner 反向 import 本模块。
        from routers import planner as planner_mod
        known = sorted(planner_mod.KNOWN_BUILDINGS)
        north = [b for b in known if b in planner_mod.NORTH_BUILDINGS]
        south = [b for b in known if b not in planner_mod.NORTH_BUILDINGS]
        return (f"校园里的**教学楼**一共 {len(known)} 栋：\n"
                f"· 北区 {len(north)} 栋：{'、'.join(north)}\n"
                f"· 南区 {len(south)} 栋：{'、'.join(south)}\n"
                f"（宿舍、食堂、体育馆这些生活场馆不算教学楼，"
                f"在「校园地图」页能看到全部点位。）")

    return ""


# 「这一轮到底是要计划，还是要个答案」—— 由本地规则判，不交给模型猜。
#
# 为什么必须有这一步：用户消息一直是固定句式「请为这 N 天制定学习计划」，
# 于是哪怕用户只问「这周哪天空」，模型也会在列完空档后补一句
# 「接下来我将为您制定学习计划，请稍等片刻」然后结束 —— 页面上再没有后续。
# 光在 system prompt 里写「不要许诺」没用（试过，两次都没管住）：
# 用户消息让它"制定计划"，它当然会说要制定计划。矛盾在用户消息里，就得在这儿改。
#
# 重写（用户提「让伴学识别的更智能」）。
#
# 只有一张动词表（排 / 计划 / 安排 / 复习 / 规划 / 备考 / 冲刺 / 刷题…）不够：
# 命中才算要计划。拿 27 句大学生真会说的话去体检，**错了 12 句**，而且错的全是同一类：
#
#     「明天考高数，帮我突击一下」        -> 判定"只是聊天"
#     「每天学两小时英语，坚持两周」        -> 同上
#     「晚上想练练英语听力」              -> 同上
#     「期末数据结构冲 90 分，顺便把六级过了」 -> 同上
#
# 后果很难看：用户把目标说得很清楚，模型收到的是「这一轮不要排计划」，
# 于是回一句「好的，加油」—— 用户实际说全了，却像没被听懂。
#
# 判据不数关键词，而是分三个维度：
#   ① 是不是在**问事实**（哪几天 / 几点 / 吗 / 在哪 / 怎么走 / 带伞 / 空档）→ 只答
#   ② 有没有**排计划的动词**（排 / 安排 / 制定 / 突击 / 拆一下 …）        → 排
#   ③ 有没有**具体学习对象 + 动作或意愿**（英语+练 / 单词+背 / 高数+冲）  → 排
#
# 顺序：动词优先于疑问词。「这周哪几天有空，帮我排一下」里有「哪」，
#   但用户显然是要排 —— 先看动词就不会误判成查空档。
# 「求方法 / 求讲解」必须从 plan 里分出来。
#
#   「高数怎么复习」「我记不住单词怎么办」「线代怎么学才能过」
#   「这个题我不会」全部被判成 plan —— 于是走"排计划"流水线，问的是"怎么学"，
#   收到的是一张时间表。这不是模型笨，是**只给了它"规划 Agent"这一个身份**。
#
#   判据注意两点：
#     1) 句子里有排计划动词（排/安排/计划/规划…）的，仍然是 plan —— 「帮我排个复习计划」。
#     2) "怎么/如何 + 学/复习/背/理解" 才是讲解；单纯"怎么排"不算。
_EXPLAIN_PAT = re.compile(
    r"怎么(?:学|复习|背|记|理解|读|练|提高|提升|才能|入门)|"
    r"如何(?:学|复习|背|记|理解|提高|提升|入门)|"
    # 考试类 + 「怎么过」：「四级怎么过」「期末怎么才能过」问的是方法，不是排表。
    #   必须带考试对象 —— 光有「怎么过」（「这周末怎么过」）不算。
    #   扩到「怎么准备/备考/复习」：「考研怎么准备」若不识别会落到 plan
    #     弱模型两次都把它排成课表里那几门课的期末轮着复习（没有政治、没有
    #     报考的专业课方向）—— 用户问的是怎么准备，先讲清楚怎么准备。
    #     纯目标（「过六级」「考研，帮我排一下」）不受影响，仍然排计划。
    r"(?:四级|六级|四六级|雅思|托福|考研|期末|期中|补考|重修|考试)"
    r"[^，。？?]{0,8}怎么(?:才)?(?:能)?(?:过|通过|考过|准备|备考|复习)|"
    r"记不住|背不下来|背了就忘|学不进去|看不进去|看不懂|听不懂|"
    # 从竞赛树同步两族（评测 E05 / E11 判不出来，整句落到 plan 排了张作息表）：
    #   ① 状态诊断：「总是拖延，静不下心」「提不起劲」—— 用户说的实际是系统卡住了；
    #   ② 课堂跟不上：「这门课老师讲得太快了怎么办」—— 该讲怎么补，不该排计划。
    r"拖延|静不下|静不心|集中不了|专注不下来|坐不住|提不起|不想学|学不动|效率低|"
    # 扩口径：「学不下去」「三分钟热度」「坚持不下来」是最常见的
    #   三种说法，不识别就全落 plan 去排计划 —— 用户要的是方法，不是作息表。
    r"学不下去|学不进去|坚持不下来|坚持不住|三分钟热度|没动力|学废了|摆烂|"
    r"走神|分心|注意力不集中|效率.{0,4}低|"
    r"起不来|睡过头|赖床|作息乱|熬夜|失眠|"
    r"跟不上|讲得太快|太快了|节奏太快|讲不清楚|讲不明白|听不进去|"
    r"不会做|不会写|不会算|不会解|做不对|老是错|总是错|我不会|不会啊|不会呀|"
    r"讲讲|讲一下|讲解|教我|解释一下|说一下原理|"
    r"什么是|是什么意思|什么原理|有什么区别|为什么会|为什么我|"
    r"有什么(?:方法|技巧|诀窍|思路)|窍门|学习方法|复习方法")


# 只挑"动作"：要排 / 要写 / 要列。不含 复习、备考、提高 这些**话题词**。
_PLAN_ACTION_VERBS = ("排", "安排", "计划", "规划", "制定", "方案", "日程", "时间表",
                      "列个", "写一份", "拆一下", "拆成", "拆分", "理一下", "梳理")


def _is_explain(s: str) -> bool:
    """这句话是在**求方法 / 求讲解 / 求诊断**，而不是要一份时间表。"""
    if not _EXPLAIN_PAT.search(s or ""):
        return False
    # 有**排计划动作**的，仍然是 plan：「帮我排个复习计划」「安排一下怎么学英语」。
    # 这里不能复用整张 `_PLAN_VERBS`：里面有「复习 / 备考 / 提高」——
    #    它们是**话题词**，不是动作。「高数怎么复习」会因为「复习」二字被判回 plan
    #    （改的时候确实出现过），所以只挑动作类的。
    if any(h in s for h in _PLAN_ACTION_VERBS):
        return False
    # 这几种反向诉求优先（叫停 / 收尾 / 不想学 / 评价计划）
    if _is_cancel(s) or _is_close(s) or _is_refuse_study(s) or _is_meta_question(s):
        return False
    return True


_PLAN_VERBS = ("排", "计划", "安排", "规划", "制定", "方案", "日程", "时间表",
               "复习", "备考", "冲刺", "刷题", "突击", "预习", "补一补", "提高",
               "拆一下", "拆成", "拆分", "列个", "写一份",
               # 「帮我理一下」「重排」也算要排。
               #   "理一下/梳理" 是大学生说"帮我整理这门课"的常用说法。
               "重排", "重新排", "再排", "梳理", "理一下", "理一理", "整理一下")

# ① 问事实的强信号。命中就说明"答案是一句话"，不是一份计划。
# 只认「哪几门/什么课」不够，学生更常说
#   「明天要交的作业**是哪门**」「高数老师**叫什么**」——
#   「哪门」不在表里，于是"作业 + 要"被当成"要排计划"，交上去一份七天表格。
_ASK_PAT = re.compile(
    r"哪几天|哪几门|哪门|哪个|哪些|哪位|哪里|在哪|哪儿|谁|叫什么|叫啥|"
    r"几点|几节|几门|几号|几时|"
    r"多少|多久|多长时间|多少分|"
    # 「周四**有没有**课」漏在这张表外面，于是有上下文时
    #   被 ⑤「短追问 + 日期」判成"换窗口重排"，回了一份整天计划。
    #   「有没有」是学生问事实最高频的说法之一，必须收进来。
    r"有没有|有事吗|"
    r"吗|什么时间|什么时候|什么课|什么作业|什么书|"
    r"怎么走|怎么去|怎么回|"
    r"带伞|天气|下雨|气温|"
    r"难不难|好不好|合理吗|行不行|对不对|靠不靠谱|值得吗|"
    r"空档|空闲|课表|上课时间|几点下课")

# ③ 学习对象。不求精确 —— 只要判断"这句话里有没有一个具体的东西要学/要做"。
# 全是小写，比较时把原句也 lower 一次（英文科目名大小写不敏感）。
# 这里覆盖了一批**简称**：学生几乎不说"概率论与数理统计"，
#   说「概统」；不说"计算机网络"，说「计网」；不说"高等代数"，说「高代」。
#   少一个简称，那句话就会被判成闲聊（「计网太难了」「微积分完全不会」
#   「CET-4 想冲 500 分」三句全判错）。
_SUBJECTS = (
    "英语", "四级", "六级", "四六级", "专四", "专八", "雅思", "托福",
    "cet", "toefl", "ielts", "gre", "大英", "大学英语",
    "考研", "保研", "期末", "期中", "补考", "重修", "考试", "统考", "联考",
    "高数", "高等数学", "数学", "线代", "线性代数", "概率", "概率论", "概率统计",
    "概统", "统计", "微积分", "数分", "数学分析", "高代", "高等代数",
    "复变", "常微分", "离散", "离散数学", "数值分析",
    "物理", "大物", "化学", "生物", "力学", "大化",
    "计算机", "程序", "编程", "代码", "数据结构", "算法", "数据库", "操作系统",
    "计组", "组成原理", "计网", "计算机网络", "网络", "软件工程", "软工",
    "编译原理", "汇编", "人工智能", "机器学习", "深度学习", "c语言", "java",
    "python", "html", "前端", "后端", "信安",
    "电路", "电路原理", "模电", "数电", "电子", "信号与系统", "通信原理",
    "电磁场", "自动控制", "机械", "制图", "工图", "工程制图",
    "思政", "马原", "马哲", "毛概", "思修", "法基", "近代史",
    "单词", "词汇", "听力", "口语", "作文", "写作", "阅读", "翻译", "语法",
    "真题", "习题", "题", "卷子", "笔记",
    "实验", "报告", "作业", "论文", "毕设", "项目", "竞赛", "证书", "实习",
    "专业课", "公共课",
)

# ③ 学习动作。单字（学/练/背/刷/写）单独出现不算数，必须和上面的对象同时出现。
_STUDY_ACTIONS = ("学", "练", "背", "刷", "写", "做", "读", "听", "看",
                  "补", "冲", "赶", "准备", "过一遍", "掌握", "搞懂", "弄懂",
                  "默写", "抄", "复盘", "总结", "刷完", "做完", "写完")
# ③ 意愿词：「我想 / 要 / 打算 / 准备」+ 对象，也算说清楚了要干什么。
_WANT_WORDS = ("想", "要", "打算", "准备", "需要", "希望", "得")

# ③ 考试类目标：「过六级」「考过四级」「两周过六级」「把六级过了」。
#
# 为什么不能把「过」直接收进 `_STUDY_ACTIONS`：这个字太常见 ——「不过」
#   「路过」「超过」「记过」都会命中，而且「四级过了吗」也会被当成要排计划。
#   所以单开一条：**考试类对象 + 通过类动词**同时成立才算。
# 这一条是补出来的：「过六级」「考六级」「把六级过了」
#   「两周过六级」全被判成"没看懂"，用户收到的是「这句我没看懂要做什么」——
#   用户说得再清楚不过了，是词表里没有「过」这个动作。
_EXAM_OBJ = re.compile(
    r"四级|六级|四六级|专四|专八|雅思|托福|cet|考研|教资|教师资格|"
    r"计算机二级|国二|普通话|期末|期中|补考|重修|考试")
_EXAM_PASS = re.compile(
    r"过|通过|上岸|拿下|拿证|刷分|"
    # 「考六级」「考个四级」：只有「考」紧跟考试对象时才算动作。
    # 不能把「考」单独收进来 —— 「期末考试安排在哪看」里也有「考」，
    #    那条会变成一份计划。
    r"考[个一下]?(?:四级|六级|四六级|研|教资|雅思|托福|cet|二级|公|编)")

# ③ 报结果 / 说失败，不是要计划：「我六级过了」「上次六级没过」「六级又没过」。
#   只会挡「本来就没有排计划动词」的情况（`_has_study_target` 在动词表之后判），
#      所以「我还没过六级，帮我排个计划」不受影响 —— 那句走的是 plan 动词。
_PAST_PASS = re.compile(
    r"(?:^我|上次|上回|已经)[^，。？?]{0,10}(?:过|通过|考过)了|没(?:有)?过|又没过")

# ③ 求助信号。学生很少说「帮我排计划」，更多是「计网太难了」「微积分完全不会」——
#    这是在**求助**，不是闲聊。只有"对象 + 动作"时才算数，所以这里单独一类，
#    仍然要求句子里先有对象（见 _has_study_target）。
_HELP_WORDS = ("太难", "不会", "不懂", "跟不上", "没头绪", "没思路",
               "学不进去", "搞不定", "救救", "怎么办", "来不及", "慌", "崩溃")

# ③ 主次信号。「高数多留点时间，其他随意」——没有一个动作词，
#    但意思很明确：重点在高数。不识别这句会判成闲聊。
_PRIORITY_WORDS = ("多留", "多花", "多排", "重点", "优先", "主要", "侧重",
                   "少排", "少留", "次要", "重点放", "精力放")

# 多轮追问是例外：「改成两周」「再细一点」这种短句里没有"排/计划"，
# 但它显然是在接着改早前的计划 —— 所以短句 + 带这些动词时，仍然当"要计划"。
# 补：用户改计划时更常说「只要工作日」「把晚上的挪到下午」「去掉周末」，
#   这些词必须在表里，否则被当成闲聊，用户得再解释一遍。
_FOLLOWUP_HINTS = ("改", "换", "再", "继续", "细", "调到", "减", "加", "多一点", "少一点",
                   "只要", "只排", "只留", "去掉", "删掉", "挪", "提前", "延后",
                   "缩短", "加长", "留出", "空出", "多排", "少排", "压到",
                   # 用户改计划时也常说「每天别超过两小时」这类**上限**，
                   #   一句里没有任何"改"字，但显然是在改早前那份。
                   "超过", "最多", "至多", "不超过", "控制")

# **对上一版的反馈**与**收尾**。
#
# 排完第一版之后，用户最高频的三句话是「太满了」「有点多」「能不能松一点」。
# 它们没有任何"排/计划"动词，长度三五个字，只按动词判就会落到 ask ——
# 于是伴学回一句「你想怎么调整呢？」，用户得把需求重讲一遍。
# 真实助手该做的是：听懂"太满"就是"减量"，直接重排一版。
#
# 但这两类必须在**有上下文**时才当"要重排"：单独一句「太满了」没有上一版可改，
# 反问一句才是对的（见 intent_of 里 has_history 的分支）。
_CLOSE_WORDS = ("够了", "可以了", "就这样", "这样就行", "挺好", "不用了", "先这样",
                "没问题", "就这样吧", "好的谢谢", "谢谢", "满意", "可以可以")
_FEEDBACK_WORDS = ("太满", "太多", "太紧", "太赶", "太长", "太密", "太少", "太松",
                   "有点多", "有点满", "有点紧", "有点赶", "有点长", "有点少", "排得太",
                   "安排不下", "排不下", "装不下", "吃不消", "喘不过气", "塞不下",
                   "松一点", "紧一点", "宽松", "少一点", "多一点", "减一点", "加一点",
                   "多点", "加点", "压缩", "塞满", "太累", "缓一缓", "轻一点", "重一点")

# 「我今天不想学英语」「不想复习高数了」——有对象、有动作，但方向是反的。
#   只靠"对象 + 动作"会判成 plan，于是输入里说"不想学了"，伴学排得更起劲。
#   与「周末不要给我安排」区分：那里否定的是**时段**，这里否定的是**学这件事**。
#   所以这里只认"不想/懒得 + 学习动作"，不认"不要/别 + 安排"。
_REFUSE_PAT = re.compile(
    r"(?:不想|不愿意|不打算|没心思|没心情|提不起劲|懒得|不想再)"
    r"\s*(?:再)?\s*(?:去)?\s*(?:学|复习|背|练|做|写|刷|读|听|看|上)"
)
# 句里同时出现"要排计划"的强信号时，前面的"不想"通常是**局部否定**，不是放弃整件事：
#   「不想复习高数了，帮我排个英语的」→ 仍然要排。
_STRONG_PLAN = ("帮我排", "帮排", "安排", "计划", "规划", "列个", "写一份", "重排")

# 多轮里用日期接话：「下周呢」「那周五呢」「周末呢」——没有动词，但显然在换窗口。
_SHORT_DATE_PAT = re.compile(
    r"下下周|下周|这周|本周|周[一二三四五六日末]|星期[一二三四五六日天]|"
    r"礼拜[一二三四五六日天]|明天|后天|今晚|明晚|周末")


def _is_close(s: str) -> bool:
    """这一轮是在**收尾**（"够了"「就这样」），不是要再改一版。"""
    return any(w in s for w in _CLOSE_WORDS)


def _is_feedback(s: str) -> bool:
    """这一轮在**评价上一版计划的松紧/多少**（"太满了"「松一点」）。"""
    return any(w in s for w in _FEEDBACK_WORDS)


def _is_refuse_study(s: str) -> bool:
    """这一轮在说"不想学"（而不是"不想把计划排在某些时段"）。"""
    if not _REFUSE_PAT.search(s):
        return False
    return not any(h in s for h in _STRONG_PLAN)


def feedback_kind(goal: str, has_history: bool = False) -> str:
    """上一版的反馈方向：`"less"`（太满/太紧/少一点）/ `"more"`（太少/多一点）/ `""`。

    为什么要分方向：只说"少一点"模型可能减 10 分钟敷衍过去；
      拿到明确方向后，用户消息里才能写"每天总量比上一版少三分之一以上"。
    """
    s = str(goal or "")
    if not has_history or not _is_feedback(s):
        return ""
    if any(w in s for w in ("太少", "有点少", "少了", "不够", "多一点", "多排点",
                            "加一点", "加点", "多点", "加长", "重一点")):
        return "more"
    return "less"


# 「把这份计划记成待办」这类话里**有"计划"两个字**，但诉求不是再排一遍计划，
# 而是把已经排好的东西落地。不加这条，它会重新排一份、待办一条都不建
# （第 2 轮原样复述了第 1 轮的计划，todos 仍然是 0）。
_TODO_HINTS = ("记成待办", "记到待办", "加到待办", "存成待办", "变成待办", "写进待办",
               "放进待办", "记下来", "记一下")

# ══════════════════════════════════════════════════════════════════
#            「往时间表里加一条」—— 不是排学习计划
# ══════════════════════════════════════════════════════════════════
#
# 「周六18-19点上钢琴课，排2周」。
#
# 用户要的是**一行**：周六 18:00-19:00 钢琴课，连续 2 周。
# 实际拿到的是**一整天**的学习计划：
#
#     08:00-10:00 钢琴课练习
#     10:00-12:00 复习高等数学
#     14:00-16:00 预习线性代数        ← 输入里没提过线代
#     16:00-18:00 自习时间
#
# 根因不是模型笨，是**意图判错了**：`_PLAN_VERBS` 里有「排」，
# 「排2周」的"排"被当成"排一份学习计划"，可它说的是**这条安排重复几周**。
# 一旦判成 plan，后面的提示词、工具、兜底全都朝着"排满一天"走，
# 模型再聪明也只能顺着排。
#
# 所以这里做的是**结构判定**，不看关键词，看句子长什么样：
#
#     星期 + 钟点区间 + 一个事项名  →  这是往课表里塞一条
#
# 「周六 18-19 点 上钢琴课」三条都齐 → add
# 「周六 18-19 点 复习高数」有强学习动词 → 仍然是 plan（那是学习安排）
# 「周六把高数复习一下」没有钟点     → 仍然是 plan（没给时间，得排）
#
# 判定放在后端而不是交给模型：模型的理解力没问题，问题是**它不知道怎么落库**
# （工具表里没有写课表的工具），只能退回"排计划"这条它熟悉的路。
# 后端认出来直接写库，一秒结束，也不用赌模型这一轮听不听话。

_SA_WD_IDX = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}

# 「周六」「下周三」「这周六」「星期日」「礼拜天」——也接**一串**：周二四 / 周一三五。
# 「每周二四8-9点晨跑」只吃掉「周二」时，剩下一个「四」会跟进名字
#   （名字成了「四 晨跑」），日期也只算了周二。吃一串时，名字干净、日期两天都有。
_SA_WD_RE = re.compile(r"(?<![一两几])(下下|下|这|本)?\s*个?\s*(?:周|星期|礼拜)\s*([一二三四五六日天]+)")

# 「排2周」「连续两周」「共 3 周」
# 只认「数字 + 周」，「周六」「下周三」不会被误吃（数字必须在"周"前面）。
# 前面的动词要**一起吃掉**，否则名称会剩一个「排」字（「钢琴课 排」）。
#   长的写在前面：「连续」「重复」若排在「连」后面，只会吃掉「连」，剩「续」。
_SA_WEEKS_RE = re.compile(
    r"(?:连续|重复|持续|继续|再排|排|连)?\s*"
    r"([0-9]{1,2}|[一两二三四五六七八九十]{1,3})\s*个?\s*周")

# 三种时间写法，按精确度从高到低试
_SA_HHMM_RE = re.compile(
    r"(\d{1,2})\s*[:：]\s*(\d{1,2})\s*[-~—–－至到]\s*(\d{1,2})\s*[:：]\s*(\d{1,2})")
_SA_NUMDOT_RE = re.compile(
    r"(\d{1,2})\s*点?\s*(半)?\s*[-~—–－至到]\s*(\d{1,2})\s*点\s*(半)?")
_SA_CN_RE = re.compile(
    r"([零一二三四五六七八九十两]{1,3})\s*点\s*(半)?\s*[-~—–－至到]\s*"
    r"([零一二三四五六七八九十两]{1,3})\s*点\s*(半)?")

# 强学习动词：命中说明这是"学习安排"，交给计划流程。
# 刻意不用 `_STUDY_ACTIONS` —— 它含「练 / 写 / 看 / 学」这些单字，
#   「练琴」「学吉用户」「看话剧」都会被误伤，而那些恰恰是课外活动。
_SA_STUDY_WORDS = ("复习", "预习", "备考", "刷题", "冲刺", "突击", "做题",
                   "写作业", "背单词", "看网课", "上网课", "自习", "复盘",
                   "默写", "整理笔记", "赶作业")

# 名称提取时要抹掉的空壳词（时间/星期/周数由正则单独抹）
_SA_FILLERS = ("查一下", "看一下", "查查", "看看", "查下", "看下", "问一下",
               "记一下", "记下来", "记个", "帮我", "帮忙", "麻烦", "给我",
               "我要", "我想", "加个", "加一个", "添加", "排进", "排到",
               "安排", "重复", "连续", "持续", "每个", "每周", "每", "一次", "共")

_SA_TIME_WORDS = ("早上", "上午", "中午", "下午", "傍晚", "晚上", "夜里", "凌晨")
# 「明天下午3-5点体检」里，日期词也得从名字里剥掉，否则名字会变成「明天下午 体检」
_SA_DAY_WORDS = ("大后天", "后天", "明早", "明晚", "明天", "明日", "明儿",
                 "今晚", "今早", "今天", "今日", "今儿")
_SA_VERB_HEAD = ("上", "去", "参加", "有", "在", "到", "约", "开始", "弄")

# 名称不能是这些 —— 它们说明"是什么事"没说出来（「周六18-19点有课」）
_SA_NAME_BAD = {"课", "上课", "有课", "一节课", "节课", "活动", "事情", "事", "安排"}

# 只说了一半的「加一条」：「周六下午三点加一节钢琴课」。
# `parse_schedule_add` 认不了它 —— 没有结束钟点就算不出课时。但这句话的意思
# 一点也不含糊，不能当成"没看懂"（那是把说全了的用户当成乱码）。
# 判据要比 parse 松、比关键词严：**加 + 事项 + 哪天 + 一个钟点**，缺一不可。
_SA_ADD_HALF_RE = re.compile(
    r"(?:加|添加|增加|添|补)\s*(?:一|1)?\s*(?:节|堂|个|门|条)?\s*[^，。；;]{0,12}?"
    r"(?:课|班会|会议|活动|安排)")
# 单个钟点（区间那三条正则都要求"起-止"，认不出只有一个时间点的句子）
_SA_CLOCK_ONE_RE = re.compile(
    r"\d{1,2}\s*[:：]\s*\d{1,2}"
    r"|\d{1,2}\s*点(?:\s*半|\s*\d{1,2}\s*分)?"
    r"|[零一二三四五六七八九十两]{1,3}\s*点(?:\s*半)?")


def _is_add_half(s: str) -> bool:
    """半句话的「加一条」：哪天 + 开始钟点 + 事项，独缺结束钟点。"""
    s = (s or "").strip()
    if not s or len(s) > 40:
        return False
    if not (_SA_WD_RE.search(s) or any(w in s for w in _SA_DAY_WORDS)):
        return False
    if not _SA_ADD_HALF_RE.search(s):
        return False
    if _sa_clock_range(s):          # 起止都给全了，parse_schedule_add 会接走
        return False
    return bool(_SA_CLOCK_ONE_RE.search(s))


def _sa_clock_range(s: str):
    """从这句话里认出钟点区间，返回 (起分钟, 止分钟)。认不出返回 None。"""
    def _hm(h, m):
        return int(h) * 60 + int(m or 0)

    m = _SA_HHMM_RE.search(s)
    if m:
        a, b = _hm(m.group(1), m.group(2)), _hm(m.group(3), m.group(4))
        return _fix_clock_range(a, b, s)

    m = _SA_NUMDOT_RE.search(s)
    if m:
        a = int(m.group(1)) * 60 + (30 if m.group(2) else 0)
        b = int(m.group(3)) * 60 + (30 if m.group(4) else 0)
        return _fix_clock_range(a, b, s)

    m = _SA_CN_RE.search(s)
    if m:
        a = _cn_clock(m.group(1), m.group(2) or "")
        b = _cn_clock(m.group(3), m.group(4) or "")
        if a >= 0 and b >= 0:
            return _fix_clock_range(a, b, s)
    return None


def _sa_clean_name(s: str) -> str:
    """把时间/星期/周数/动词都抹掉，剩下那个"要干什么"。"""
    t = s
    for rx in (_SA_HHMM_RE, _SA_NUMDOT_RE, _SA_CN_RE, _SA_WD_RE, _SA_WEEKS_RE):
        t = rx.sub(" ", t)
    for w in _SA_FILLERS:
        t = t.replace(w, " ")
    t = re.sub(r"[，,。.、；;:：！!？?（）()\[\]【】\s]+", " ", t).strip()
    # 开头的状语和动词要一层层剥（"早上" 剥完可能露出"上"）
    changed = True
    while changed:
        changed = False
        for w in _SA_DAY_WORDS + _SA_TIME_WORDS + _SA_VERB_HEAD:
            if t.startswith(w) and len(t) > len(w):
                t = t[len(w):].strip()
                changed = True
    t = re.sub(r"(?:吧|啊|呢|了|呀|哈|嘛|的)+$", "", t).strip()
    return t


def _sa_weeks(s: str) -> int:
    """重复几周。没写就当 1 周（只排最近这一次），最多 30 周。"""
    m = _SA_WEEKS_RE.search(s or "")
    if not m:
        return 1
    return max(1, min(30, _cn_to_int(m.group(1)) or 1))


def parse_schedule_add(goal: str):
    """这句话是不是「往时间表里加一条固定安排」；是就返回结构化结果。

        「周六18-19点上钢琴课，排2周」
            -> {"weekday": 5, "start": "18:00", "end": "19:00",
                "name": "钢琴课", "weeks": 2}
        「下周三下午2点到4点开班会」
            -> {"weekday": 2, "start": "14:00", "end": "16:00",
                "name": "开班会", "weeks": 1}

    返回 None 的三种情况（都要回落成「先问一句」，绝不硬排）：
        · 缺星期 / 缺钟点      ——「周六复习高数」没给时间，那是计划
        · 有强学习动词          ——「周六18-19点复习高数」是学习安排
        · 名称抽不干净          ——「周六18-19点有课」说不清是什么课

    不接 `date` 参数：这个函数只判"是不是这件事、是什么事"，
      具体落到哪几天由 `schedule_add_dates` 算 —— 纯函数才好测。
    """
    s = (goal or "").strip()
    if not s or len(s) > 80:
        return None

    # 除了「周X」，也要认「今天 / 明天 / 后天 / 大后天」。
    #    「明天下午3-5点体检」被判成"说不清哪天"，整句落给模型又变成排计划。
    #    这种说法给的是**具体哪天**，不是"每周几"，所以带一个 base_offset，
    #    由 schedule_add_dates 从今天算起（要重复几周照旧用 weeks）。
    base_off = None
    # 「明早八点到九点背单词」容易漏识别 —— 表里只有「明天」时，没有「明早/明晚」
    #   于是 base_offset 取不到 → 整句落到模型排计划。
    for _kw, _off in (("大后天", 3), ("后日", 2), ("后天", 2),
                      ("明早", 1), ("明晚", 1), ("明天", 1), ("明日", 1), ("明儿", 1),
                      ("今晚", 0), ("今早", 0), ("今天", 0), ("今日", 0), ("今儿", 0)):
        if _kw in s:
            base_off = _off
            break

    mw = _SA_WD_RE.search(s)
    wds = []
    week_pre = ""
    if mw:
        week_pre = mw.group(1) or ""
        for _ch in mw.group(2):
            _i = _SA_WD_IDX.get(_ch)
            if _i is not None and _i not in wds:
                wds.append(_i)
        wd = wds[0] if wds else None
    elif base_off is not None:
        wd = base_off                 # 占位：真正的日期在 schedule_add_dates 里按偏移算
    else:
        return None
    if wd is None:
        return None
    rng = _sa_clock_range(s)
    if not rng:
        return None
    if any(w in s for w in _SA_STUDY_WORDS):
        return None
    name = _sa_clean_name(s)
    if len(name) < 2 or len(name) > 16 or name in _SA_NAME_BAD:
        return None
    if not re.search(r"[\u4e00-\u9fa5A-Za-z]", name):
        return None
    a, b = rng
    if not (0 <= a < b <= 24 * 60) or b - a < 10:
        return None                      # 少于 10 分钟的多半不是真安排
    spec = {
        "weekday": wd,
        "start": "{:02d}:{:02d}".format(a // 60, a % 60),
        "end": "{:02d}:{:02d}".format(b // 60, b % 60),
        "name": name,
        "weeks": _sa_weeks(s),
    }
    if base_off is not None and not mw:
        spec["base_offset"] = base_off
    if len(wds) > 1:
        spec["weekdays"] = wds          # 周二四 / 周一三五
    if week_pre:
        spec["week_pre"] = week_pre     # 下 / 下下 / 这 / 本
    return spec


def schedule_add_dates(spec: dict, today: _date) -> list:
    """把「周六，排 2 周」落到**具体日期**。

    第一个日期取**最近的未来那个星期几**（含今天），之后每 7 天一次。
    今天正好是周六就算今天 —— 输入里说"周六"时人就在这一天，没必要等到下周。

        today=2026-10-20（周二）, spec={weekday:5, weeks:2}
            -> [2026-10-24, 2026-10-31]
    """
    def _first_of(wd: int) -> _date:
        """某个星期几的**第一次**。必须认「下 / 下下 / 这」——
        若按"最近的未来那个星期几"算，「下周三开组会」会被写到**明天**
        （今天是周二，本周三就是明天）。"""
        pre = spec.get("week_pre") or ""
        next_mon = today + timedelta(days=7 - today.weekday())
        if pre == "下下":
            return next_mon + timedelta(days=7 + wd)
        if pre == "下":
            return next_mon + timedelta(days=wd)
        if pre in ("这", "本"):
            d = today - timedelta(days=today.weekday()) + timedelta(days=wd)
            return d if d >= today else d + timedelta(days=7)
        return today + timedelta(days=(wd - today.weekday()) % 7)

    if spec.get("base_offset") is not None:
        # 「明天 / 后天」这种给的是具体哪天，不再按星期几往后找
        first = today + timedelta(days=int(spec["base_offset"]))
    elif spec.get("weekdays"):
        # 「周二四」这种：每个星期几各一条，各自重复 weeks 次
        n_each = max(1, min(30, int(spec.get("weeks") or 1)))
        out = []
        for wd in spec["weekdays"]:
            base = _first_of(int(wd) % 7)
            out += [base + timedelta(days=7 * i) for i in range(n_each)]
        return sorted(set(out))
    else:
        first = _first_of(int(spec.get("weekday") or 0) % 7)
    n = max(1, min(30, int(spec.get("weeks") or 1)))
    return [first + timedelta(days=7 * i) for i in range(n)]


# **否定**。「别再给我排计划了」「我不需要计划，先别排」
#   ——这两句里都有"排"和"计划"，关键词表一命中就排一份，用户实际是在喊停。
#   判定的难点是「周末不要给我安排」「别排上午」也是否定，但它们**是约束**
#   （不要排那些时段），不是取消整件事。区不要在于：取消说的是"计划/安排"本身
#   约束说的是某个**时段**。所以按小句切：一句里既有否定又没有时段词，才算取消。
_CLAUSE_SPLIT = re.compile(r"[，,。.！!？?；;\n]+")
_TIME_SCOPE = ("上午", "下午", "晚上", "早上", "中午", "夜里", "白天", "周末",
               "工作日", "每天", "周一", "周二", "周三", "周四", "周五", "周六",
               "周日", "星期", "礼拜", "白天", "课余", "课后")
_CANCEL_PAT = re.compile(
    r"(?:别|不要|不用|不需要|不必|无需|先不|取消|算了)[^，,。.！!？?；;]{0,6}"
    r"(?:排|计划|安排|规划|制定|方案)"
    r"|(?:计划|安排|方案)[^，,。.！!？?；;]{0,4}(?:不用|不要|算了|取消|先不)")

# **评价已有计划**。「你排的这个计划合理吗」里有"排"，
#   关键词一命中就重排一份 —— 用户只是问一句评价。指代词 + 疑问口吻才算。
_META_PAT = re.compile(r"你(?:排|安排|制定|写|给|做)的|这份(?:计划|安排|方案)"
                       r"|刚才那份|上面(?:那份|这个|那份计划)")
_Q_PAT = re.compile(r"吗|？|\?|合理|行不行|对不对|好不好|靠不靠谱|值不值|有用吗")

# **紧迫度**。「还有三天就考四级了」「离期末只剩两周」
#   ——没有一个动作词，但谁都知道这是在说"我时间不够了，帮我安排"。
#   这两句若判成闲聊（回一句"加油"），是最伤人的一种错。
_URGENCY_PAT = re.compile(
    r"还有\s*[\d一两二三四五六七八九十]+\s*[天日周月]|"
    r"只剩|就剩|就考|就要考|快考|马上考|临近|来不及|"
    r"(?:明天|后天|下周|下周就)考")
_EXAM_SUBJECTS = ("考试", "四级", "六级", "四六级", "期末", "期中", "补考", "重修",
                  "考研", "专四", "专八", "雅思", "托福", "cet", "统考")


def _is_cancel(s: str) -> bool:
    """这句话是不是在**叫停**（"别排了" / "计划先不用了"）。

    与「周末不要给我安排」区分：那是**约束**，不是叫停。
      做法是按小句切分，只有"否定 + 计划词 + 不含时段词"的小句才算叫停。
    """
    for cl in _CLAUSE_SPLIT.split(s):
        if not cl:
            continue
        if _CANCEL_PAT.search(cl) and not any(t in cl for t in _TIME_SCOPE):
            return True
    return False


def _is_meta_question(s: str) -> bool:
    """是不是在**问已经排出来的那份计划**好不好。"""
    return bool(_META_PAT.search(s) and _Q_PAT.search(s))


def _is_urgent_exam(s: str) -> bool:
    """是不是在说"快考试了、时间只剩几天"。"""
    return bool(_URGENCY_PAT.search(s)) and any(w in s.lower() for w in _EXAM_SUBJECTS)


def _has_study_target(s: str) -> bool:
    """这句话里有没有「具体的学习对象 + （动作 / 意愿 / 求助 / 主次）」。

    为什么要两个条件同时成立：单看对象，「高数考试难吗」也会命中「高数」；
      单看动作，「明天几点上课」里也有「上」。两个一起看才稳：
          「晚上想练练英语听力」   对象=英语/听力 + 动作=练     -> True
          「每天学两小时英语」     对象=英语       + 动作=学     -> True
          「我想在周末把大物作业写完」对象=大物/作业 + 动作=写   -> True
          「微积分完全不会」       对象=微积分     + 求助=不会   -> True
          「高数多留点时间」       对象=高数       + 主次=多留   -> True
          「高数考试难吗」         对象=高数/考试 + 动作/意愿=?  -> False（"难吗"已在上面拦掉）
          「这周还有几节课」       对象=?          + 动作=?      -> False
    """
    low = s.lower()
    # 「下周一交实验报告」「周三交论文」——动作是"交"，不是"学/写"。
    #   `_SUBJECTS` 里实际有「实验/报告/论文」，`_STUDY_ACTIONS` 却没有「交」，
    #   于是这句被判成"没看懂"，用户收到「这句我没看懂要做什么」。
    #   不收单字「交」：会撞「交流项目」；只认"交/提交 + 交付物"这个结构。
    if re.search(r"(?:交|提交|赶|写|做)(?:[\u4e00-\u9fa5]{0,6})?"
                 r"(?:实验报告|报告|论文|作业|课程设计|大作业|毕设)", low):
        return True
    # 考试类目标（「过六级」）：句子里有考试对象 + 通过类动词，且不是在报结果。
    if _EXAM_OBJ.search(low) and _EXAM_PASS.search(low) and not _PAST_PASS.search(s):
        return True
    if not any(w in low for w in _SUBJECTS):
        return False
    for group in (_STUDY_ACTIONS, _WANT_WORDS, _HELP_WORDS, _PRIORITY_WORDS):
        if any(w in low for w in group):
            return True
    return False


# 作息类目标（「帮我调整作息，早睡早起」「想改成十一点前睡」）。
# 这句若走到 `is_unclear`，页面回「这句我没看懂要做什么」——
#   可它说得很清楚：要的是一张作息表，不是学习内容。排计划的那套（课表空档 +
#   科目）对它没用，出口有一份专门的作息表（见 planner._habit_plan）。
_HABIT_WORD = re.compile(
    r"作息|早睡|早起|不熬夜|别熬夜|熬夜|睡眠|生物钟"
    # 「想改成十一点前睡、七点起」：没提"作息"两个字，但说的是同一件事。
    r"|\d{1,2}(?:\s*[点时]\s*\d{0,2}|[:：]\d{2})\s*(?:之前|前)?\s*(?:睡|上床|起床|起)")
# 只有「作息」这个词还不行：得看得出是在**要一张表**（调整 / 安排 / 养成 / 想…）。
_HABIT_ASK = re.compile(r"调整|改|安排|规律|养成|帮我|帮忙|给我|我要|我想|想|要|早睡|早起")


def is_habit_goal(goal: str) -> bool:
    """这句话是在要**作息安排**（不是学习计划，也不是问「几点上课」）。"""
    s = goal or ""
    if not _HABIT_WORD.search(s):
        return False
    if not _HABIT_ASK.search(s):
        return False
    # 问全校作息（「上午几点上课」）已经由 is_class_time_question 先拦走；
    # 这里再挡一道"问句"：带问号、又在问事实的，不当作息目标。
    if re.search(r"[？?]", s) and re.search(r"几点|多久|什么时候|是哪天|哪节", s):
        return False
    return True


# 运动类目标（「我想每天跑步半小时」「这周开始健身」）。
# 这类目标若落到兜底，印出来的是「专项突破 —— 挑最弱的一块集中攻
#   做完立刻对答案」「综合题 —— 做跨章节的大题」：排学习计划那套（课表空档 + 科目 +
#   刷题动作）对跑步完全对不上。这里认出来，交给 planner._sport_plan 排运动表。
_SPORT_WORD = re.compile(
    r"跑步|慢跑|长跑|夜跑|晨跑|跑个|健身|锻炼|运动|减脂|减肥|增肌|"
    r"跳绳|游泳|骑车|单车|骑行|瑜伽|力量训练|俯卧撑|仰卧起坐|平板支撑|"
    r"散步|快走|打球|篮球|羽毛球|足球|网球")
# 得看得出是**要一张表**（每天 / 每周 / 想 / 帮系统 / 坚持…）。
_SPORT_ASK = re.compile(r"每天|每日|天天|每周|一周|隔天|想|要|帮我|帮忙|给我|"
                        r"安排|计划|坚持|开始|练|打卡")
# 混着学习目标的（「想减肥，还要复习高数」）不抢，按正常学习计划排。
_SPORT_MIXED = re.compile(r"复习|预习|背单词|做题|刷题|作业|论文|考试|期末|考研|"
                          r"四级|六级|课表|自习")
# 问方法 / 问效果的是 explain（「怎么跑步不伤膝盖」「跑步有用吗」）。
_SPORT_Q = re.compile(r"怎么|如何|为什么|有没有用|有用吗|伤|注意|多久能|几天能|"
                      r"好不好|行不行|正确姿势")


def is_sport_goal(goal: str) -> bool:
    """这句话是在要**运动安排**（不是学习计划，也不是问怎么练）。"""
    s = goal or ""
    if not _SPORT_WORD.search(s) or _SPORT_MIXED.search(s):
        return False
    if re.search(r"在哪|哪里|几点|什么时候|哪节|有课|开放", s):
        return False
    if re.search(r"[？?]", s) and _SPORT_Q.search(s):
        return False
    return bool(_SPORT_ASK.search(s))


def intent_of(goal: str, has_history: bool = False) -> str:
    """这一轮用户到底要什么：`"plan"` / `"ask"` / `"add"` / `"vague"`。

    · plan  —— 排一份计划（说了目标、说了要排、或短句追问改计划）
    · ask   —— 问个事实 / 记一件事，答案是一句话，答完就停
    · add   —— **往时间表里加一条固定安排**（「周六18-19点上钢琴课，排2周」）
    · explain —— 求方法 / 求讲解 / 求诊断（「高数怎么复习」「记不住单词怎么办」）
    · vague —— 连"学什么"都没有（「帮我排个计划」），先反问一句

    `add` 用来接「周六18-19点上钢琴课，排2周」这类输入：
      `_PLAN_VERBS` 里的「排」会先命中，判成 plan，模型于是排了一整天的
      学习计划 —— 08:00-10:00 钢琴课练习、复习高等数学、预习线性代数……
      用户要的其实**只有一行**：「周六 18:00-19:00 钢琴课 ×2 周」。
      所以 add 必须排在动词表**前面**，而且判据是结构化的（星期 + 钟点 + 事项），
      不是关键词。

    判错的方向仍然倾向"别乱排"：该排却判成 ask，用户补一句「排一下」即可；
    不该排却判成 plan，问句：「明天带伞吗」会收到一份七天计划，这一轮完全白问。
    但「说了目标却判成 ask」也算判错 —— 那是用户说全了却没被听懂，
      比多问一句更伤人。所以 ③ 那条兜底必须存在。
    """
    s = (goal or "").strip()
    if not s:
        return "vague"
    # ① 把计划落地成待办：含"计划"两个字，但不是要再排一份
    if any(h in s for h in _TODO_HINTS):
        return "ask"
    # ①.5 叫停：「别再给我排计划了」「计划先不用了」—— 有"排/计划"，但诉求正相反
    if _is_cancel(s):
        return "ask"
    # ①.6 评价已有计划：「你排的这个计划合理吗」—— 问一句评价，不是要重排
    if _is_meta_question(s):
        return "ask"
    # ①.7 收尾：「够了」「就这样」「挺好的」—— 已经满意了，不要再排一版
    #     但「这周先这样吧，**下周再排**」不是收尾，是换窗口 → 有排计划动词时不算。
    if _is_close(s) and not _is_feedback(s) and not any(h in s for h in _PLAN_VERBS):
        return "ask"
    # ①.8 明确说不想学：「我今天不想学英语」「不想复习高数了」
    #     有对象、有动作，但方向相反 —— 只按"对象 + 动作"判会当成 plan，越排越起劲。
    if _is_refuse_study(s):
        return "ask"
    # ①.9 往时间表里加一条（「周六18-19点上钢琴课，排2周」）
    #     必须排在 `_PLAN_VERBS` 之前：那句话里的「排 2 周」会被动词表当成"要排计划"，
    #     可它说的是**这条安排重复几周**。判据见 parse_schedule_add 的注释。
    if parse_schedule_add(s):
        return "add"
    # ①.91 只说了开始钟点的「加一节 X」（「周六下午三点加一节钢琴课」）：
    #     认得出要往时间表里加，但没给结束时间，算不出课时 ——
    #     判 add 会写进一条 0 分钟的课，落兜底又会被当成"没看懂"。
    #     交给计划路，由 Agent 问一句「到几点」。
    if _is_add_half(s):
        return "plan"
    # ①.7 快考试了：「还有三天就考四级了」「离期末只剩两周」
    #    没有一个动作词，但意图很明确（时间不够、帮系统安排）。放在动词之前
    #    因为这类句子里常常一个计划动词都没有，靠 ③ 兜不住。
    if _is_urgent_exam(s):
        return "plan"
    # ①.9 对上一版的反馈：「太满了」「有点多」「能不能松一点」
    #     这类句子一个计划动词都没有，但意思很明确：这一版不合适，重排。
    #     必须有上下文才成立：单独一句「太满了」没有上一版可改，先问一句。
    if _is_feedback(s):
        return "plan" if has_history else "ask"
    # ①.95 求方法 / 求讲解：「高数怎么复习」「我记不住单词怎么办」「这是什么原理」
    #    必须排在「② 排计划动词」和「④ 目标+动作」**之前**，否则会被判成 plan，
    #    问的是"怎么学"，却收到一张时间表。
    if _is_explain(s):
        return "explain"
    # ①.96 「每天/每周 + 时长」是**排计划**，不是问句：
    #    「每天学习两小时」被 `_ASK_PAT` 认成 ask（它把"两小时"当成了"能学多久"），
    #    页面回一句「这句我没看懂要做什么」—— 可它说得很清楚：每天给系统两小时。
    #    没点名科目不等于没意图，课表里的那几门课就是要安排的对象。
    #    带问号 / 「吗」「够吗」「来得及」的是真在问（「每天两小时够吗」），不抢。
    if (re.search(r"每天|每日|天天|每晚|每周", s) and parse_daily_hours(s)
            and not re.search(r"[？?]|吗|够不够|够吗|行不行|来得及", s)):
        return "plan"
    # ①.97 作息类目标（「帮我调整作息，早睡早起」）也是排计划 —— 排的是作息表。
    #    「怎么调整作息」同样走这里：给一张按天推进的表，比一段泛泛的方法更有用
    #    （这一页的出口就是计划；要讲原理可以去问情绪/方法那条线）。
    if is_habit_goal(s):
        return "plan"
    # ② 说了"排/安排/突击/拆一下"—— 哪怕句子里同时有"哪几天"，也是要排
    if any(h in s for h in _PLAN_VERBS):
        return "plan"
    # ③ 明显在问事实
    if _ASK_PAT.search(s):
        return "ask"
    # ④ 没说要排，但目标说得很具体：「每天学两小时英语」「微积分完全不会」
    if _has_study_target(s):
        return "plan"
    # ⑤ 多轮里的短追问：「改成两周」「再细一点」「下周呢」「那周五呢」
    #    第三轮补了**纯日期短句**：用户换窗口时只说"下周呢"，一个动词都没有，
    #      但它接着早前那份，显然是要在新窗口里再排一版。
    if has_history and len(s) <= 14 and (
            any(h in s for h in _FOLLOWUP_HINTS) or _SHORT_DATE_PAT.search(s)):
        return "plan"
    # ⑥ 只剩空壳
    if looks_vague(s):
        return "vague"
    return "ask"


def is_unclear(goal: str, has_history: bool = False) -> bool:
    """这句话是不是**什么都没认出来**（乱码 / 半句话 / 跟校园无关的闲聊）。

    这类句子若被 `route_of` 的兜底 `return "plan"` 接走，
      模型会把课表和空档查一遍、交一份一周作息表 —— 答的不是用户说的那句。

    做法：直接复用 `intent_of` 的判据 ——
      · 它返回的不是 ask（plan / explain / add / vague）→ 说明认出来了；
      · 它返回 ask，但属于**有明确意思**的那几类（记待办 / 叫停 / 收尾 /
        不想学 / 评价上一版 / 在问事实）→ 也不是"没认出"。
    两者都不沾，才是真的没看懂。

    这里刻意**不另写一套正则**：判据一旦有两份，改一处就会漏一处，
      而漏的那次一定发生在用户面前（「帮我记一下」被判成"没看懂"就是这么来的）。
    多轮里的极短应答（「随便」「都行」）不算没看懂：它接的是上一句反问，
      意思明确、只是没内容，该让模型接着问。
    """
    s = (goal or "").strip()
    if not s:
        return False
    if has_history and len(s) <= 6:
        return False
    if intent_of(s) != "ask":
        return False
    # 点名了时段（「今晚还能学点什么」「今天晚上干什么」）：意思很清楚，
    #   只是这个点可能已经太晚 —— 交给 focus 分支回一句实话（「今晚别再开新的一段」），
    #   比回「这句我没看懂」有用得多。
    if parse_focus_window(s) is not None:
        return False
    return not (any(h in s for h in _TODO_HINTS)
                or _is_cancel(s) or _is_close(s) or _is_refuse_study(s)
                or _is_meta_question(s) or _is_feedback(s)
                or _ASK_PAT.search(s))


def needs_plan(goal: str, has_history: bool = False) -> bool:
    """这句话是不是在要一份学习计划（`intent_of` 的布尔壳，保留给老调用方）。

    判据不能只看是否命中动词表：27 句体检中有 12 句误判（见 `_PLAN_VERBS` 的注释）。
    """
    return intent_of(goal, has_history=has_history) == "plan"


# 「说了等于没说」的目标 —— 只剩"帮我排个计划"这类空壳。
# 这类话里没有任何可执行对象，硬排出来的一定是通用模板（"上午专业课、下午英语"），
# 看着像计划，和这个学生无关。这时候问一句比交一份假计划好。
_VAGUE_WORDS = ("帮我", "帮忙", "请", "麻烦", "给我", "你", "一个", "一份", "个", "份",
                "一下", "安排", "排", "计划", "规划", "制定", "方案", "学习",
                "的", "吧", "呗", "呢",
                "今天", "明天", "这周", "周末", "。", "，", "！", "？", "!", "?", " ")

# 「3 天 / 两周 / 5日」这类**纯时长**，也不是内容。
# 必须整段先摘掉再数剩下的字：只摘「天」的话，
#   「帮我排 3 天的计划」会剩下 "3"，长度 1 刚好落在阈值上 ——
#   看着是能用的，全靠运气；而「帮我排 10 天的计划」剩 "10" 长度 2
#   同一句话多一天就从"先问一句"变成"硬排一份"，这才是真问题。
_DURATION_RE = re.compile(r"\d+\s*[天日周]|[一两二三四五六七八九十]+\s*[天日周]")


def looks_vague(goal: str) -> bool:
    """这句话是不是"没说学什么、也没说要做什么"。

    做法很土但够用：把"帮我 / 排 / 个 / 计划 / 一下吧"这些**空壳词**和
    纯时长（3 天 / 两周）去掉，剩下不到 2 个字符就说明没有实质内容。

        「帮我排个计划」        -> 剩 ""      -> 空
        「帮我排 3 天的计划」    -> 剩 ""      -> 只有天数，也不知道学什么 -> 空
        「帮我排两周」          -> 剩 ""      -> 同上
        「帮我排高数的计划」      -> 剩 "高数"  -> 有对象，直接排
        「帮我排 3 天：期末数据结构冲 90 分」-> 剩很长 -> 直接排

    这条规则**只用来决定"要不要先问一句"**，不用来决定排不排 ——
       判错的后果是多问一句，不是少排一份。
    """
    s = _DURATION_RE.sub("", goal or "")
    for w in _VAGUE_WORDS:
        s = s.replace(w, "")
    return len(s.strip()) <= 1




_PACE_STEPS = (
    "先搭框架 —— 把这周要考的范围过一遍，标出不会的部分",
    "基础题 —— 只做基础题，把前一天标出来的补上",
    "专项突破 —— 挑最弱的一块集中攻",
    "综合题 —— 做跨章节的大题",
    "限时自测 —— 按考试时间做一整套",
    "只重做错题 —— 别开新题",
    "复盘 —— 合上讲义过一遍，列出还不会的",
)

# 「要交的东西」（实验报告 / 作业 / 论文）多天版的推进节奏。
#
# 实际运行：「这周想把线代作业写完」七天排成了
#   「搭框架，过一遍线代本周要考的范围」「限时自测，按考试时间做一整套线代题」——
#   作业被当成考试复习了。只有**一天**的计划走了"做事"口径（见下）
#   多天仍套考试七步；而多天恰恰是最常见的（"这周把作业写完"）。
_DEADLINE_STEPS = (
    "先动手做出第一版 —— 别一上来就抠细节，先让整件事有个骨架",
    "把缺的部分补上 —— 按老师给的要求逐条对照",
    "接着往下写 —— 一次写完一节，别来回跳",
    "通读一遍 —— 标出不通顺和漏掉的地方",
    "只改标出来的那几处 —— 别整篇重写",
    "对照要求检查格式和页数 —— 能交了就交",
    "留出缓冲 —— 剩下的时间用来补意外，不要新开一件事",
)


# 「要交的东西」类目标（实验报告 / 作业 / 论文）：一天的计划不该按
# 应试节奏（自测、刷题）排 —— 那样会把「写实验报告」排成「复习实验报告」
# 和「做一套限时自测」。
_DEADLINE_GOAL = re.compile(
    r"要交|待交|截止|得交|该交|还没写|没写完|没做完|写完|交作业|"
    r"实验报告|论文|作业|项目|申请书|简历|PPT|ppt|报告")

# 校外统考的**科目轮换**：只说「围绕考试科目排」，
#   弱模型四天任务里只写「搭框架」「基础题」这些动作词，一个科目都不出现 ——
#   动作类型它抄得动，科目让它自己想它就不想了。所以直接把科目写进每天的
#   节奏行（第 1 天主攻英语、第 2 天主攻数学……），它只剩「具体学哪块」要填。
# 只收**校外统一考试**：期末、期中是课表里某门课的事，没有这张表 ——
#   否则「复习高数期中」会被强行套上英语/政治。
_UNIFIED_EXAM_SUBJECTS = (
    (re.compile(r"考研|研究生(?:入学)?考试|考公|公务员"), ("英语", "数学", "政治", "专业课")),
    (re.compile(r"四六级|六级|四级|cet", re.I), ("听力", "阅读", "写作与翻译", "词汇语法")),
    (re.compile(r"雅思|托福"), ("听力", "阅读", "写作", "口语")),
    (re.compile(r"教资|教师资格"), ("科目一", "科目二")),
)


def _exam_subjects(goal: str):
    """目标里点到校外统考时返回科目表，否则 None。"""
    for pat, subs in _UNIFIED_EXAM_SUBJECTS:
        if pat.search(goal or ""):
            return subs
    return None


def _pace_note(days: int, goal: str = "") -> str:
    """给多天计划一张「每天重点不同」的推进节奏。

    ## 为什么需要它

    「期末数据结构冲 90 分，顺便把六级过了」→ 七天，每天两段，
    「数据结构：复习数据结构」出现了五天。提示词里「七天之间不许逐字重复」
    已经写到最重，模型照样抄 —— 它按「空档 → 塞任务」作业，手上就那么几个词，
    复制粘贴是最省力的解。

    所以不再指望它自己想出"七天的推进"，而是**把推进节奏交给它**：
    每天该做什么类型的动作由这里定，具体学哪一部分、做哪类题仍由它填。
    这和「时间配方」是同一条思路 —— 后端定结构、模型填内容，
    因为结构（哪天做什么、每段多长）是可以算的，内容不行。

    只写**动作类型**，不写成品句。这个项目已经出现过三次
      「提示词里的举例被逐字抄进回复」，所以这里一句示范都不给。
    只在没有「时间配方」、也没有「每天最多 N 小时」时给：
      那两种情况用户已经定了节奏，再塞一张节奏表会打架。
    """
    n = max(1, int(days or 1))
    subj = _exam_subjects(goal)
    if n == 1:
        # 不要以 \n 开头：调用处前一段本来就以 \n 结尾，再加一个就是空行
        #    （`test_study_agent` 直接在钉「context 为空时不留多余空行」）。
        if _DEADLINE_GOAL.search(goal or ""):
            # 要交的东西按"做事"节奏排，不按应试节奏（例：
            #   「周五要交实验报告」被排成「复习实验报告」+「做一套限时自测」）。
            return ("★ 只有一天，按这个顺序排：先动手做那件要交的东西"
                    "（占最大的块），再补齐它还缺的部分，"
                    "最后从头对照要求检查一遍。\n")
        if subj:
            # 校外统考一天也按科目分块（例：考研的一天被排成
            #   「过一遍本周要考的范围」—— 考研没有"本周范围"）。
            return ("★ 只有一天：把考试的各科目都排进去，一个科目占一段，"
                    "不要整天只给一个科目。\n")
        return ("★ 只有一天，按这个顺序排：先把范围过一遍、再做一套限时自测、"
                "最后把不会的列出来。\n")
    if n == 2:
        picks = [0, 4]
    else:
        last = len(_PACE_STEPS) - 1
        picks = [round(i * last / (n - 1)) for i in range(n)]
    # 要交的东西走"做事"节奏（见 _DEADLINE_STEPS）：多天版不能套考试七步
    #   「这周把作业写完」被排成「过一遍本周要考的范围」+「限时自测一套线代题」。
    _dl = bool(_DEADLINE_GOAL.search(goal or ""))
    _steps = _DEADLINE_STEPS if _dl else _PACE_STEPS
    lines = []
    for i, k in enumerate(picks):
        # 科目放在**动作前面**：挂在句尾（「…，主攻听力」）时
        #   模型把这一小截单独剪出来当任务，整条只剩「主攻听力」三个字。
        #   放到前面，复制也只会变成「主攻听力 —— 先搭框架…」这样完整的一条。
        if subj:
            lines.append("  · 第 %d 天：主攻%s —— %s"
                         % (i + 1, subj[i % len(subj)], _steps[k]))
        else:
            lines.append("  · 第 %d 天：%s" % (i + 1, _steps[k]))
    if _dl:
        return (
            "★ **这 %d 天不要每天重复同一套**。要交的东西按「动手做 → 补齐 → 改 → 检查」"
            "往下推，每天只推进一步：\n"
            "%s\n"
            "  这件事是**动手做**，不是复习：不要把它写成复习范围，也不要按考试那样"
            "做整套题、重做错题；它不是某门课的期末考试。\n"
            "  每天的主任务写清**写到哪一部分**（哪一节、哪一章、哪几道题）。\n"
            % (n, "\n".join(lines)))
    return (
        "★ **这 %d 天不要每天重复同一套**。按下面的推进节奏排 —— "
        "每天的**重点**照这个走，具体学哪一部分、做哪类题、整理哪块错题，由你落到具体处：\n"
        "%s\n"
        # 长计划会走完一整轮回到起点。不要给重复的那几天挂「（第 2 轮：…）」这类
        #   提示语：模型会**原样抄进任务行**，用户拿到的是「数据结构：搭框架…（第 2 轮…）」。
        #   改写成一句不带括号的要求，即使被复制也像一句正常的话。
        "一轮走完后从头再来：同样的动作要比上一轮更难一档，别把上一轮的句子照抄。\n"
        # 不能写「可以再配一段别的科目（比如英语）」这类无条件允许 ——
        #   验证「期末数据结构冲 90 分」七天里有五天在复习计算机网络/操作系统/高数/英语
        #   数据结构只占三天。用户点名了一门课，交回来的却是一份"全面复习"，
        #   等于没听懂目标。
        # 也不要写成「只围绕用户说的那件事」—— 那样模型会连科目名一起省掉，
        #   整份计划会变成「基础题练习」「专项突破练习」，看不出在学什么。
        #   两句话各管一头：一句管**范围**（别掺别的科目），一句管**颗粒度**（写清哪门课哪部分）。
        "  每天的主任务跟着节奏走。**整份计划只排用户点名的那门课（或那个考试）**，"
        "不要掺别的科目；只有他说的范围**没点名**（比如「期末复习」），才配一段别的科目。"
        "每条任务都要写到**哪门课、哪一部分**，别只写一个动作。"
        # 校外统一考试不是课表里某门课的期末：
        #   「考研怎么准备」被排成了「过操作系统本周要考的范围」——
        #   模型把"考研"锚到了课表里的操作系统课。要给它**具体的科目**，
        #   只说"围绕考试本身"不够 —— 弱模型还是抓课表里最顺眼的那门课。
        "他点名的是**校外统一考试**时，那个考试本身就是目标，"
        "围绕它的考试科目排：考研就是英语、数学、政治和他报考的专业课，"
        "四六级就是听力、阅读、写作与翻译，教资就是科目一/科目二 —— "
        "不要把它当成课表里某门课的期末复习。"
        "但**同一条内容不要在两天里重复出现**；后一天要接着前一天往下走。\n"
        % (n, "\n".join(lines))
    )


def build_user_message(today: _date, days: int, goal: str, who_line: str = "",
                       context: str = "", want_plan: bool = True,
                       want_todo: bool = False, vague: bool = False,
                       start: _date = None, has_history: bool = False,
                       focus: dict = None) -> str:
    """拼「用户这一轮说了什么」。

    为什么要单独抽成一个函数：**它必须包含锚点日期**。

    这里必须带上锚点日期：缺了它，模型会把「今天」猜成训练数据里的日期，
    再拿错误日期去调 `get_timetable` / `find_free_slots`，查到 0 门课、
    算出 42 小时空档，最后交出一份和真实课表毫无关系的计划 ——
    更糟的是**从输出上完全看不出来错在哪**，计划本身写得很漂亮。

    「未来 N 天」这种相对表述，模型没有任何办法自己落到绝对日期上，
    必须由调用方给出。抽成独立函数是为了让这条不变量**可以被测试**，
    而不是埋在两百行的 async 循环里只能靠人肉 review 发现。

    Args:
        today: 锚点日期（一般是服务器当天）。
        days: 计划覆盖天数（含今天）。
        goal: 用户这一轮写下的目标。
        who_line: 学生画像那一句，可为空。
        context: 前几轮原句（对话页才用），可为空。

    Returns:
        直接塞进 `messages[1]["content"]` 的字符串。
    """
    days = max(1, min(30, int(days or 1)))
    # start 与 today 是**两个不同的东西**，别合并：
    #     today = 真正的今天（模型判断「今晚」「明天」要用它）；
    #     start = 用户点名的那天（"20-21 号"）。计划从 start 起算，"今天几号"仍按真实日期给。
    start = start or today
    end_day = start + timedelta(days=days - 1)
    weekday_cn = "一二三四五六日"[today.weekday()]
    # 每一天的**日期 + 星期**都写出来，让模型照抄。
    #
    # 为什么不只给首尾：语言模型算星期是出了名的不准。
    # 锚点写的是「今天的日期是 （周四）」，模型却把 10-15 排成了「（周六）」，
    # 后面 10-16（周日）、10-17（周一）**整串跟着错**。
    # 计划里每天都顶着星期，错一天就是全篇错 —— 而它自己完全意识不到。
    # 把「日期（周X）」逐条列出来，模型就从"算"变成了"抄"，成本只有几十个 token。
    day_lines = "、".join(
        "{}（周{}）".format(d.isoformat(), "一二三四五六日"[d.weekday()])
        for d in (start + timedelta(days=i) for i in range(days))
    )
    # 输入里说了「周末别排」时，**从日期清单里直接把那两天拿掉**。
    #
    # 为什么不能只靠那句"必须遵守"：三条约束一次性给下去，
    # 模型仍然排满了周末 —— 因为清单里明确列着「10-24（周六）」，
    # 它照着清单逐日排是"更听话"的表现。**要它不排，就不要把那两天给它**。
    # 这一条比任何措辞都硬：没有日期可抄，它就排不出来。
    _cons = parse_constraints(goal)
    _skip = set()
    for _d in _cons.get("avoid_days") or []:
        if _d == "周末":
            _skip.update({5, 6})
        elif _d.startswith("周") and _d[1:] in _WEEKDAY_IDX:
            _skip.add(_WEEKDAY_IDX[_d[1:]])
    _days_all = [start + timedelta(days=i) for i in range(days)]
    _days_kept = [d for d in _days_all if d.weekday() not in _skip]
    _skip_days = [d for d in _days_all if d.weekday() in _skip]
    if _skip and _days_kept:
        day_lines = "、".join(
            "{}（周{}）".format(d.isoformat(), "一二三四五六日"[d.weekday()])
            for d in _days_kept
        )
    skip_txt = ""
    if _skip_days:
        skip_txt = ("★ 下面这几天用户明确说了**不要排**，计划里一天都不许出现"
                    "（不要写「休息」「机动」，直接不提）："
                    + "、".join("{}（周{}）".format(d.isoformat(), "一二三四五六日"[d.weekday()])
                               for d in _skip_days) + "\n")
    if want_plan and vague:
        # 「帮我排个计划」——没有任何可执行对象。硬排出来的一定是通用模板，
        # 所以这一轮只问一句，不排。ⓘ 注意这里**不能**再写「请为我制定学习计划」，
        # 否则模型会无视上面的说明直接排（试过，两次都排了）。
        ask = (
            f"我的目标是：{goal}\n"
            "★ 这句话里**没说要学什么、也没说要做什么**。这一轮**不要排计划**，"
            "只用**一句话**问清楚（主攻哪门课或哪件事？要不要限定几天？），问完就停。"
            "问完不要附带一份示例计划，也不要一次问三个问题。\n"
            f"（回答如果要用到日期，可参考：{day_lines}）\n"
        )
    elif want_plan:
        # 用户点名日期时，必须**明说**不要从今天开始排 —— 不写这句，
        # 模型会老老实实按"今天起 N 天"排（用户要 20-21 号，它排 18-19 号）。
        # "这 N 天" 里的 N 要用**去掉不排的那几天之后**的天数，否则它一边看到
        #   "这 7 天"、一边只拿到 5 个日期，会自己补两天出来。
        when_line = (
            f"★ 用户这次点名了日期：**只排 {start.isoformat()} 到 {end_day.isoformat()} "
            f"这 {len(_days_kept)} 天**，不要从今天（{today.isoformat()}）开始排，也不要多排一天。\n"
            if start != today else
            f"请为 {start.isoformat()} 到 {end_day.isoformat()} 这 {len(_days_kept)} 天（含首尾）"
            "制定学习计划。\n"
        )
        # 用户给了「时间配方」时，时刻表由后端算好，模型只管抄（见 parse_time_recipe 的注释）。
        recipe = parse_time_recipe(goal)
        recipe_txt = format_time_recipe(recipe, days) if recipe else ""
        # 输入里说了"每天几小时"，就把这个量写进消息 —— 否则模型全凭感觉排，
        #   说「每天两小时」可能排出 40 分钟。有配方时以配方为准，两者不叠加。
        _h = parse_daily_hours(goal)
        hours_txt = (
            f"\n★ 用户要求**每天约 {_h:g} 小时**的学习量："
            f"把每天安排的学习时段加起来要接近 {_h:g} 小时（上下不超过半小时），"
            "不要明显偏少，也不要翻倍。\n"
            if (_h and not recipe) else ""
        )
        # 用户只说了"不要什么"（每天不超过 2 小时 / 周末别排 / 别过 11 点）时，
        #   上面所有分支都不会带上它 —— 必须单独明写，见 parse_constraints 的注释。
        cons_txt = format_constraints(_cons)
        # 上一版被说"太满"时，必须给**可判断的量**，不能只说"少一点"。
        #    只写"精简一些"没效果（模型仍照着空档边界整段照抄，因为那是它看到的
        #    唯一具体数字）。这里给"少三分之一 + 每天至少留 1 小时空档"两把尺子。
        _fb = feedback_kind(goal, has_history)
        fb_txt = ""
        if _fb == "less":
            fb_txt = (
                "\n★ 用户刚看过上一版，原话是**太满了 / 太紧了**。这一版必须明显减量，"
                "下面这几个数**直接照抄**，不要自己算：\n"
                "   ① 每天**正好 2 段**（不要 3 段，也不要只剩 1 段 —— 只剩 1 段等于砍掉一半内容）；\n"
                "   ② **每段 40 分钟、两段合计 80 分钟**；\n"
                "   ③ 两段落在**不同的内容**上（比如英语 + 数学），不要同一件事写两遍；\n"
                "   ④ 每天至少留出 **1 小时完全不排**的空档；\n"
                "   ⑤ 不要把空档的起止时间整段照抄成学习段（这是它最常犯的错）。\n"
            )
        elif _fb == "more":
            fb_txt = (
                "\n★ 用户刚看过上一版，觉得**太少 / 不够**。这一版每天可以多排一段"
                "（每段 45~90 分钟，具体落在哪门最弱的科目上），但不要超过他说过的上限。\n"
            )
        # 有"每天最多 N 小时"时，"每天最多 3-4 条"必须让位：一条 60 分钟 × 4 = 4 小时，
        #   就是照着 3-4 条排出了 4 小时，直接超出了上限。
        _cap = (_cons or {}).get("cap_hours")
        _base = ("只写时间段 + 做什么，不要解释理由、不要复述课表、不要客套话。\n"
                 "★ 每条都要写成「几点到几点 + 具体做什么（学哪一章、做哪类题）」，"
                 "单段不超过 2 小时；**不许**写「自由学习」「机动」「自行安排」这类占位词"
                 "—— 写了就等于没排。\n")
        if recipe:
            compact = ("计划写成**紧凑清单**：就按上面那张表逐日列，一天一段，"
                       "不要解释理由、不要复述课表、不要客套话。\n")
        elif _cap:
            # 只写"不超过 2 小时"，它把**每一段**都写成 2 小时 ——
            #   一天两段就是 4 小时，上限直接翻倍。原因不是"不听话"，
            #   是它照抄的是**空闲区间的边界**（08:00-10:00、11:40-13:40），
            #   根本没在算"这几段加起来多少分钟"。
            #   所以这里给**段数 + 每段分钟数**，不给"小时"：
            #   它只需要照抄两个数字，不需要做加法。
            _cap_min = int(round(_cap * 60))
            _segs = 2 if _cap >= 1 else 1
            _per = max(15, int(round(_cap_min / _segs / 5.0)) * 5)
            compact = (
                f"计划写成**紧凑清单**：每天**最多 {_segs} 段、每段 {_per} 分钟**"
                f"（合计 {_per * _segs} 分钟，不超过 {_cap:g} 小时，多一分钟都算没照做）。\n"
                f"⚠️ 最常见的错法：一天写两段各 2 小时（= 4 小时）——"
                f"每段都要是 {_per} 分钟，不是把整块空闲区间照抄下来。\n"
                + _base
            )
        elif days >= 10:
            # 天数多时（「坚持两周」= 14 天）**每天只写一段**：14 天 × 2~3 段，
            #   输出被预算截断，最后只剩一行「第X章内容」，甚至只排了 1 天。
            #   少写一半的条目，换来"整份计划完整"，比"前 5 天很细、后面没了"好得多。
            compact = (
                f"计划写成**紧凑清单**：要写满 {days} 天，所以**每天只写 1 段**"
                "（60~90 分钟），**不要**一天写两三段 —— 天数多，写太长会说不完。\n"
                + _base
            )
        else:
            # 输出必须紧凑：线上网关约 60 秒就断，模型写得越长越可能排不完。
            #   7 天逐条解释会多花 20 秒以上，直接把人推到超时降级。
            compact = "计划写成**紧凑清单**：每天最多 3-4 条，" + _base
        # 单点时段（「今晚八点能干什么」）：把范围钉死在这一小段。
        #   只写"请注意用户的时间"没用 —— 它照样会从 08:00 排起，
        #   因为那才是它眼里的"一天"。这里给的是**起止时刻**，可核对。
        focus_txt = ""
        if focus and not focus.get("expired"):
            focus_txt = (
                "\n★★ 用户问的是 **%s** 这一小段（%s 到 %s），不是一整天、也不是一周。\n"
                "  · 只写 %s 这一天、%s 到 %s 之间的安排；上午、中午、第二天**一个字都不要写**；\n"
                "  · 最多排两段，中间留 10 分钟歇口气，到 %s 就收；\n"
                "  · 他没说主攻哪门课时**不要反问** —— 从当天的课里挑一门具体的来排。\n"
                % (focus.get("label") or "", focus.get("from"), focus.get("to"),
                   focus.get("date"), focus.get("from"), focus.get("to"),
                   focus.get("to")))
        # 「每天 + 时段」：每一段都只能落在这一小段里。
        #   实际运行：「每天晚上复习两小时英语」七天里三天排到 08:00-10:00 /
        #   10:50-12:50 —— 时长照做了，时段完全没照做。这里给起止时刻，可核对。
        window_txt = ""
        _dw = parse_daily_window(goal)
        if _dw and not focus_txt:
            window_txt = (
                "\n★★ 用户要的是**每天%s**（%s 到 %s）：每一段都必须落在这个时段内，\n"
                "  白天/别的时间**一句都不要写**，也不要因为那天白天有空档就挪过去。\n"
                % (_dw["period"], _dw["from"], _dw["to"]))
        ask = (
            f"我的目标是：{goal}\n"
            f"{when_line}"
            f"{skip_txt}"
            f"本次要覆盖的日期（**下面每一行的星期都是核过的，直接照抄，不要自己推算**）："
            f"{day_lines}\n"
            "先用工具把我的时间表和空闲时段查清楚，再排。\n"
            + cons_txt + fb_txt + focus_txt + window_txt
            + (_pace_note(days, goal) if (not recipe and not _cap) else "")
            + compact + hours_txt + recipe_txt
        )
    else:
        # 问个事 / 记一下 —— 这一轮**不排计划**。
        # 不能无条件给「请为我制定学习计划」，否则「明天带伞吗」也会收到一份七天
        # 学习计划，或者收到「接下来我将…」然后没有下文。
        ask = (
            # 这里仍然用「我的目标是」四个字：SYSTEM_PROMPT ⑨ 说"以【我的目标是】那句为准"，
            # 换个说法（"我的问题是"）会让那条指令对不上。
            f"我的目标是：{goal}\n"
            "★ 这一轮**不要排学习计划**，也不要写「接下来我将…」「请稍等片刻」"
            "「马上为你制定」—— 这只是个问题或一件小事：查到需要的信息后，"
            "把答案说清楚就停。\n"
            f"（这句话涉及的日期范围是 {start.isoformat()} 到 {end_day.isoformat()}"
            f"（共 {days} 天）；问空档 / 天气就按这个范围查，"
            "**不要自己换起点、也不要扩到范围外**。范围里已经过去的日子不用再列；"
            "如果确实只剩今天，就直说「本周只剩今天」，别把下周的日子混进来。）\n"
        )
        if want_todo:
            # 输入里说「记成待办」时，模型很容易**去查待办**（list_todos）然后说
            # 「目前没有待办」，而不是把计划里的任务**建**出来（create_todo）。
            # 两次都是这样，所以在用户消息里点明用哪个工具。
            ask += (
                "★ 用户这一轮是要把上面那份计划里的任务**记成待办**："
                "用 create_todo 的 `items` 数组**一次传多条**（最多 5 条，"
                "每条 due_date 填计划里那一天），**不要**一条一条调、"
                "也不要只用 list_todos 去查、更不要说「目前没有待办」。"
                "建完在回答里说清记了哪几条。\n"
            )
        elif has_history and _is_close(goal):
            # 「够了」「就这样」是**收尾**，不是又一个问题。
            #   不点明时，模型会把"够了"当成"给我看看空档"，
            #   回一整屏「10-18 全天空闲 840 分钟…」—— 用户只想结束对话。
            ask += (
                "★ 用户是在**收尾**（原话类似「够了」「就这样」「挺好的」）："
                "不要再查空档、不要再给新的安排、也不要复述上一版的内容。"
                "只用**一句话**确认（例如「好的，那就按这一版执行，需要调整随时说」），"
                "说完就停。\n"
            )
    return (
        (f"{who_line}\n" if who_line else "") +
        (f"{context}\n" if context else "") +
        f"今天的日期是 {today.isoformat()}（周{weekday_cn}）。\n" +
        ask +
        "⚠️ 查时间表和空档时**必须用上面给出的日期**，不要自己推测今天是几号。"
    )


def plan_covers_days(plan: str, days: int) -> bool:
    """这份计划是不是**真把这么多天写满了**（不是排了一天就收尾）。

    为什么要判：输入里说「每天两小时英语，坚持两周」，
       模型有几次只回了一行「- 10:00-12:00 英语学习：学习英语语法章节」就结束了
       （66 字），标题却写着"10-18 至 10-31"。用户拿到手的是**一句话**，
       而页面完全看不出这是残缺的 —— 它看着像一份"计划"，只是很短。
       这种情况不如诚实降级到本地框架（至少 14 天都有），并明确标注"未接入 AI"。

    判据很粗但够用：**写了几条"学习"（排除午休/吃饭/自由活动）**，
    至少要等于 min(天数, 天数×0.5) 且有 1 条。宁可错杀，也不要交一张空头支票。

    Args:
        plan: 计划正文。
        days: 需求的覆盖天数。

    Returns:
        True = 看起来是完整的；False = 太单薄，应降级。
    """
    if not plan:
        return False
    study = 0
    for ln in plan.split("\n"):
        if not _SLOT_ANY.search(ln):
            continue
        if any(w in ln for w in _NON_STUDY):
            continue
        study += 1
    need = max(1, int(days * 0.5))
    return study >= min(days, need)


# 结尾的免责套话：「请注意，以上计划根据您提供的时间表和空闲时段制定
# 具体学习内容请根据实际情况调整。」—— 计划是要照着做的，不是要免责的。
# 实际运行两份计划（高数期中 / 考研）都带了这句，还各带一个变体。
# 第三种情况：重排提示词的**格式要求**被抄进结尾（「请注意，以上计划
#   为紧凑清单，每天最多3-4条，只写时间段+具体做什么…」）—— 「请注意」+
#   「以上计划」开头的结尾行是提示词回声，不是给用户的内容，一并剥掉。
# 只删**结尾的整行**：套话都挂在最后；中间要是真有「请注意」开头的正文，不动。
_PLAN_DISCLAIMER = re.compile(
    r"^(?:请注意|温馨提示|最后提醒|备注)[，,：:、]?.*"
    r"(?:调整|实际情况|个人情况|仅供参考|请根据|灵活安排"
    r"|以上计划|以上安排|这份计划|以上内容"
    # 「请注意，由于当天没有课程安排，以上时间段均为空闲时间。」
    #   「请注意，由于今天下午有一节操作系统课程，所以自由学习时间从 19:32 开始」——
    #   这两句是在解释"为什么是这些时段"，对用户没用；后一句本身还是错的
    #   （19:32 是晚上，不是下午）。实际运行两次都挂在结尾。
    r"|由于|因为)")


def _strip_disclaimer(plan: str) -> str:
    lines = (plan or "").rstrip().split("\n")
    while lines and _PLAN_DISCLAIMER.match(lines[-1].strip()):
        lines.pop()
    return "\n".join(lines).rstrip()


# 空泛的括号修饰：「完成操作系统实验报告（内容）」「复习相关知识点（部分）」——
# 括号里这几个词不提供任何信息，读起来像没写完的模板。
# 只收**明确的空话**：不碰「（第 3 章）」「（二叉树）」这类真内容。
_VAGUE_PAREN = re.compile(
    r"[（(](?:这一[章节单元篇讲](?:的)?)?"
    r"(?:内容|部分|相关|具体|详细|等|相关内容|相关知识点|知识点|基础知识)[）)]"
    # 「（这一章）」单独一个括号也没信息量（编号早被删了），一起清掉。
    r"|[（(]这一[章节单元篇讲][）)]")


def _strip_vague_parens(plan: str) -> str:
    return _VAGUE_PAREN.sub("", plan or "")


# 编造的章节号 / 题量被删掉之后，句尾常留半截话：
#   「完成线代作业的第一版，写到。」「复习英语，完成到的内容。」
# 用户读到的是"写到？"，像一句话没说完。
# 只砍「逗号 + 写到/做到…」这种明显接不下去的尾巴，句子本来完整的不动。
_DANGLING_TAIL = re.compile(
    # 「至」也算：删掉编造的「第 3 章」之后会剩「完成至的内容」。
    r"[，,、]\s*(?:写到|做到|看到|背到|复习到|完成到|学到|练到"
    r"|写至|做至|看至|背至|复习至|完成至|学至|练至)\s*"
    r"(?:的)?\s*(?:内容|部分)?\s*[。.！!]?\s*$")


# 句尾挂一个**光杆动词**，读完不知道要做什么：
#   「修改线代作业，检查和。」「继续修改线代作业，完成的修改。」
#   「继续写线代作业，完成内容。」
# 判据：最后一个逗号片段很短，且是「动词 + 虚词（和/与/的） + 空名词（内容/修改…）」。
# 真任务不会被命中：「背单词」「做基础题」「检查格式」「巩固错题」都不在这个形状里
#   （单词/基础题/格式/错题 不在空名词表里）。
_BARE_TAIL = re.compile(
    r"[，,、]\s*(?:完成|检查|整理|修改|核对|复习|巩固|总结|完善|补充|确认|梳理)"
    r"(?:和|与|及|的)?\s*(?:内容|修改|情况|工作|部分|细节|结果|的修改)?\s*[。.！!]?\s*$")


def _tidy_line_tails(plan: str) -> str:
    out = []
    for line in (plan or "").split("\n"):
        if _DANGLING_TAIL.search(line):
            line = _DANGLING_TAIL.sub("。", line)
        if _BARE_TAIL.search(line):
            line = _BARE_TAIL.sub("。", line)
        out.append(line)
    return "\n".join(out)


# 模型有时把「阶段名」和「具体动作」连着写两遍：
#   「英语复习，基础题，只做基础题，把前一天标出来的补上。」
#   「学习操作系统，综合题，做综合题练习。」
# 判据：某一段**只是**阶段名，而后面某段又原样出现了这个词 → 删掉前面那段。
# 只删"光杆阶段名"，不碰「做综合题」「综合题练习」这种带动作的段 ——
#    后者本身就是任务，删了就没内容了。
_PHASE_ECHO = ("基础题", "综合题", "专项突破", "限时自测", "模拟考", "复盘",
               "过一遍范围", "补基础")


def _drop_phase_echo(plan: str) -> str:
    out = []
    for line in (plan or "").split("\n"):
        segs = re.split(r"[，,]", line)
        if len(segs) >= 3:
            keep: list = []
            for i, seg in enumerate(segs):
                # 「基础题练习」也算光杆阶段名：去掉「练习/训练」再看表。
                core = re.sub(r"(?:练习|训练)$", "", seg.strip(" 　-·*•"))
                if (core in _PHASE_ECHO
                        and any(core in s and s.strip() != seg.strip()
                                for s in segs[i + 1:])):
                    continue
                keep.append(seg)
            line = "，".join(keep)
        out.append(line)
    return "\n".join(out)


# 模型会把课表里的**课程**当成"要学的东西"：体育、军训、班会都成了学习对象
# 」）。
# `_NON_STUDY_SUBJECT` 只用在质检里不够 —— 查出来打回，重排一次还是这句
# 所以出口这里直接把这段剪掉。
_NON_STUDY_PART = re.compile(
    r"(?:学习|复习|预习|刷题|背诵?|整理笔记|做(?:题|练习))?\s*"
    r"(?:体育|军训|班会|体检|体测)(?:[（(][^）)]{0,12}[）)])?"
    # 科目后面的动作 / 「后」一起剪：「体育（羽毛球）后，基础题复习」只留后半句。
    # 「课后」也要一起吃掉：先剪科目会剩一个「课后，基础题练习」。
    r"(?:\s*(?:课?后|之后))?"
    # 破折号也是分隔：「体育（羽毛球）- 基础题练习」剪完不能剩一个「- 基础题」。
    r"(?:\s*[-–—])?"
    r"(?:\s*(?:复习|预习|学习|背诵?|刷题|练习|做题|整理笔记))?")


# 「高等数学课后，复习…」：时间标记，不是任务。见 `_strip_class_marker`。
_CLASS_MARKER = re.compile(
    r"^(\s*(?:[-·*•]\s*)?(?:\d{1,2}:\d{2}\s*[-–—~至到]\s*\d{1,2}:\d{2}"
    r"\s*[：:]?\s*)?)(?:[\u4e00-\u9fa5A-Za-z]{0,8})课后\s*[，,]\s*")


# 星期几写错：模型会写「（周日）」，而那天是周五（实际运行
# 后面三天连着错）。日期是**算得出来的**，不能照抄模型 —— 用户按"周五"记课，
# 错一天整份计划就错位。
_DATE_WD = re.compile(
    r"(?P<date>\d{4}\s*[-/年]\s*\d{1,2}\s*[-/月]\s*\d{1,2}\s*[日号]?)"
    r"\s*[（(]\s*周(?P<wd>[一二三四五六日天])\s*[）)]")
_WD_CH = "一二三四五六日"


def _fix_weekday(plan: str) -> str:
    """日期行的星期几按真实日期重算，写错了就地改。"""
    def repl(m: "re.Match") -> str:
        dm = re.search(r"(\d{4})\D+(\d{1,2})\D+(\d{1,2})", m.group("date"))
        if not dm:
            return m.group(0)
        try:
            d = _date(int(dm.group(1)), int(dm.group(2)), int(dm.group(3)))
        except ValueError:
            return m.group(0)
        want = _WD_CH[d.weekday()]
        if m.group("wd") == want or (want == "日" and m.group("wd") == "天"):
            return m.group(0)
        return m.group(0).replace("周" + m.group("wd"), "周" + want, 1)
    return _DATE_WD.sub(repl, plan or "")


def _strip_class_marker(plan: str) -> str:
    """删掉「高等数学课后，」这种时间标记，只留真正要做的事。

    实测：「09:00-10:00：高等数学课后，复习操作系统错题」——
      周一的高数在 10:05，计划却把"高数课后"放在 09:00，是对不上的；
      而且这类前缀会让两句本来就一样的任务看起来不一样（判重判不出来）。
    只认「课后」后面**直接跟逗号**的写法：「课后作业，写完第 3 章」不动
      （那是任务对象，不是时间标记）。
    """
    out = []
    for line in (plan or "").split("\n"):
        # 全角冒号的「09：00-10：00：」也要认（模型常这么写）：先做等长归一化
        #   再匹配，切片仍然落在原串上（`_TW_PUNCT` 是一对一映射）。
        probe = _norm_time_punct(line)
        m = _CLASS_MARKER.match(probe)
        if not m:
            out.append(line)
            continue
        head = line[:m.end(1)].rstrip()
        rest = line[m.end():]
        if head:
            if re.search(r"\d{1,2}:\d{2}", m.group(1)):
                # 有时间前缀就补回分隔符（"- 09:00-10:00：…"）
                if not head.endswith(("：", ":")):
                    head += "："
            else:
                head += " "          # 只剩列表符号（"- "），别补出一个「-：」
        out.append(head + rest)
    return "\n".join(out)


# 「整理羽毛球技巧」「练习篮球动作」：从课表里的体育课串过来的（实际运行：
# 一份"操作系统复习"里出现了"整理羽毛球技巧"）。体育技巧不是学习任务；
# 目标本身就是运动时走 `_sport_plan`，不会到这一步。
_SPORT_CLAUSE = re.compile(
    r"^(?:重点|主要)?\s*(?:整理|复习|练习|巩固|学习|总结|看)?\s*"
    r"(?:羽毛球|篮球|足球|乒乓球|网球|排球|游泳|健身|瑜伽|太极)"
    r"(?:的)?\s*(?:技巧|动作|技术|要领|规则)$")
_LINE_HEAD = re.compile(
    r"^(\s*(?:[-·*•]\s*)?(?:\d{1,2}:\d{2}\s*[-–—~至到]\s*\d{1,2}:\d{2}"
    r"\s*[：:]?\s*)?)(.*)$")


def _drop_sport_skill(plan: str) -> str:
    """剪掉「整理羽毛球技巧」这类从句；整行只剩它就整行删。"""
    out = []
    for line in (plan or "").split("\n"):
        probe = _norm_time_punct(line)
        m = _LINE_HEAD.match(probe)
        if not m:
            out.append(line)
            continue
        head, body = line[:m.end(1)], line[m.end(1):]
        parts = re.split(r"([，,])", body)
        kept: list = []
        for part in parts:
            if part in ("，", ","):
                kept.append(part)
                continue
            if _SPORT_CLAUSE.match(part.strip(" 。.！!")):
                continue
            kept.append(part)
        new = re.sub(r"[，,]\s*[，,]", "，", "".join(kept))
        new = new.strip(" ，,、")
        if not new and body.strip(" ，,、。.！!"):
            continue                     # 整行只有体育技巧
        out.append(head + new)
    return "\n".join(out)


# 「上午自由时段：限时自测」——时段名只是把时间又说了一遍，还占掉半行
# 。时间范围已经写在前面，删掉。
_SLOT_LABEL = re.compile(
    r"^(?:(?:上午|下午|中午|晚上|早上|早晨|清晨|傍晚|夜里|"
    r"早餐后|午餐后|晚餐后|早饭?后|午饭?后|晚饭?后)\s*)?"
    r"(?:自由时段|自由时间|空档|可支配时间)\s*[：:，,]\s*")


_SLOT_ONLY = re.compile(
    r"^(?:(?:上午|下午|中午|晚上|早上|早晨|清晨|傍晚|夜里|"
    r"早餐后|午餐后|晚餐后|早饭?后|午饭?后|晚饭?后)\s*)?"
    r"(?:自由时段|自由时间|空档|可支配时间)\s*[。.！!]?$")


def _strip_slot_label(plan: str) -> str:
    out = []
    for line in (plan or "").split("\n"):
        probe = _norm_time_punct(line)
        m = _LINE_HEAD.match(probe)
        if not m:
            out.append(line)
            continue
        head = line[:m.end(1)]
        body = line[m.end(1):]
        probe_body = _norm_time_punct(body).strip()
        m2 = _SLOT_LABEL.match(_norm_time_punct(body))
        if not m2:
            if _SLOT_ONLY.match(probe_body):
                continue                 # 整行只有「自由时段」——没有任务
            out.append(line)
            continue
        new = body[m2.end():].strip(" ，,、")
        if not new:
            continue
        out.append(head + new)
    return "\n".join(out)


def _drop_non_study_parts(plan: str) -> str:
    """剪掉「学习体育（羽毛球）」这类段；剪完只剩时间前缀的行整行不要。

    「已有安排：08:10-08:55 体育（羽毛球）」是**课表事实**，一行都不动。
    """
    out = []
    for line in (plan or "").split("\n"):
        if "已有安排" in line or not _NON_STUDY_SUBJECT.search(line):
            out.append(line)
            continue
        segs = re.split(r"([，,])", line)
        keep: list = []
        head_is_sport = False
        seen_task = False
        for seg in segs:
            if seg in ("，", ","):
                keep.append(seg)
                continue
            if not seen_task:
                # 第一段带着时间前缀：只看时间之后写的是什么。
                # 「18:00-20:00：体育（羽毛球），限时自测…」—— 这条任务本身
                # 就是体育，剪掉科目只剩半句，整行都该删。
                head = re.sub(r"^.*?\d{1,2}:\d{2}\s*[-–—~至到]\s*\d{1,2}:\d{2}"
                              r"\s*[：:，,]?\s*", "", seg)
                # 「体育（羽毛球）**后**，基础题复习」：前半截只是时间标记
                # （下课之后），真正的任务在后面 —— 不能整行删。
                _after = bool(re.search(r"(?:后|之后)\s*$", head.strip()))
                if (head.strip() and not _after
                        and not _NON_STUDY_PART.sub("", head).strip(" 。.")):
                    head_is_sport = True
                seen_task = True
            keep.append(_NON_STUDY_PART.sub("", seg).strip())
        if head_is_sport:
            continue
        new = "".join(keep)
        new = re.sub(r"[：:]\s*[，,]", "：", new)          # 「：，」→「：」
        new = re.sub(r"([：:])\s+", r"\1", new)           # 剪完剩下的「： 基础题」
        new = re.sub(r"[，,]\s*[，,]", "，", new)
        new = re.sub(r"[，,、]\s*([。.])", r"\1", new)     # 「，。」→「。」
        new = re.sub(r"[，,、]\s*$", "", new).rstrip()
        # 只剩标点 / 只剩一个时间前缀 → 这行没有任务了
        if not re.sub(r"[\s。.，,、：:]+", "", new):
            continue
        if re.search(r"\d{1,2}:\d{2}\s*[-–—~至到]\s*\d{1,2}:\d{2}\s*[：:]?\s*$",
                     new):
            continue
        out.append(new)
    return "\n".join(out)


# 「10:00-10:30：休息10分钟」—— 时段给了 30 分钟，文字却说 10 分钟，
# 用户不知道听哪个。休息多久本来就由时段决定，
# 把数字去掉，不要让两个口径打架。
_REST_MIN = re.compile(
    r"((?:休息|午休|小憩|放松|歇)[^，。\n]{0,6}?)\s*\d{1,3}\s*分钟\s*$")


def _strip_rest_minutes(plan: str) -> str:
    out = []
    for line in (plan or "").split("\n"):
        m = _REST_MIN.search(line)
        if m:
            line = line[:m.start()] + m.group(1).rstrip() + line[m.end():]
        out.append(line)
    return "\n".join(out)


# 模型有时把**目标原句的一大截**当成任务前缀抄进每一行：
#   输入「这周要写一篇三千字论文」→「- 08:00-10:00：要写一篇三千字，继续撰写论文。」
# 判据（四条同时满足才剪）：行首那段 ≥5 字、以「要/想/打算/准备…」开头、
# 是目标里连着的原文、且不含科目 —— 含科目就是正经任务（「复习英语」），剪了会丢信息。
_GOAL_ECHO_HEAD = re.compile(
    r"^(\s*[-·*•]?\s*(?:\d{1,2}:\d{2}\s*[-–—~至到]\s*\d{1,2}:\d{2}\s*[：:]?\s*)?)"
    r"((?:要|想|打算|准备|需要|得|帮我|给我)[^，,]{3,18})[，,]\s*(.+)$")


def _strip_goal_echo(plan: str, goal: str) -> str:
    g = re.sub(r"\s+", "", goal or "")
    if not plan or not g:
        return plan
    out = []
    for line in plan.split("\n"):
        m = _GOAL_ECHO_HEAD.match(line)
        if m:
            head, seg, rest = m.groups()
            if (seg.replace(" ", "") in g and len(rest.strip()) >= 4
                    and not any(w in seg for w in _SUBJECTS)):
                line = head + rest
        out.append(line)
    return "\n".join(out)


# 全角写法的时间（08：55-10：55）模型时不时就来一个 —— 前端的时间列只认半角，
# 认不出就把整行降级成灰色注释（时间、任务挤在一起）。只归一化**数字之间**的
# 冒号 / 连字符 / 波浪号，正文里的「：」不动。
_FW_TIME = re.compile(r"(?<=\d)[ \t]*([：:－～])[ \t]*(?=\d)")
_FW_MAP = {"：": ":", ":": ":", "－": "-", "～": "~"}


def _norm_time_display(plan: str) -> str:
    return _FW_TIME.sub(lambda m: _FW_MAP.get(m.group(1), m.group(1)), plan or "")


def _finish_plan(plan: str, goal: str, focus: dict | None) -> str:
    """统一出口：先夹到单点时段，再删掉模型编的章节号 / 题量。

    顺序不能反：先删「第 3 章」再夹时段，可能把一行删成空行；
      先夹时段再删，留下的行至少都在这一段里。
    """
    if focus and not focus.get("expired"):
        plan = clamp_to_focus(plan, focus)
    plan = strip_fake_progress(plan, goal)
    plan = _fix_weekday(plan)
    plan = _strip_class_marker(plan)
    plan = _strip_vague_parens(plan)
    plan = _tidy_line_tails(plan)
    plan = _drop_phase_echo(plan)
    plan = _drop_sport_skill(plan)
    plan = _drop_non_study_parts(plan)
    # 剪掉「体育（羽毛球）」之后可能剩一个「课后，」——再清一次。
    #   这条顺序问题：`_strip_class_marker` 只认「X课后」，认不出「体育（羽毛球）课后」
    #   等科目被剪掉才变成「课后，…」。
    plan = _strip_class_marker(plan)
    plan = _strip_slot_label(plan)
    plan = _strip_rest_minutes(plan)
    plan = _strip_goal_echo(plan, goal)
    plan = _norm_time_display(plan)
    return _strip_disclaimer(plan)


def focus_fallback(focus: dict, subj: str = "") -> str:
    """单点时段排不出来时的兜底：只有这一小段，如实说、给两条能做的。

    不能拿本地框架计划兜底：那是**按天**排的一周模板，
      对着「今晚八点能干什么」交一份七天计划，比直说"排不出来"更糟。
    `subj` 是目标里点名的科目：「周三下午想复习高数」的兜底若写成
      「把课上讲的内容过一遍」，用户点的是高数，拿到的却是一句通用话。
    """
    lo, hi = _minutes(focus.get("from")), _minutes(focus.get("to"))
    if lo < 0 or hi <= lo:
        return "这段时间不剩什么了。手头哪门最急？告诉我，我按明天给你排。"
    mins = hi - lo
    if mins < 30:
        return ("%s 只剩 %d 分钟，排不出整块的学习。先把明天要用的书和题摆好，"
                "到点就睡 —— 明早接着来。"
                % (focus.get("label") or "这一段", mins))
    _subj = (subj or "").strip()
    _read = ("把%s这周讲的内容过一遍，标出没听懂的" % _subj) if _subj \
        else "把课上讲的内容过一遍，标出没听懂的"
    _drill = ("只针对标出来的那几处，做几道%s题" % _subj) if _subj \
        else "只针对标出来的那几处做几道基础题"
    cut = lo + max(20, (mins // 2 - 5) // 5 * 5)
    if hi - cut < 30:                     # 后半段太短：只排一段
        return ("%s 这段时间空着（约 %.1f 小时）：\n- %s-%s %s\n%s 收工，别熬。"
                % (focus.get("label") or "这一段", mins / 60,
                   _hhmm(lo), _hhmm(hi), _read, _hhmm(hi)))
    return (
        "%s 这段时间是空的（约 %.1f 小时），可以这么用：\n"
        "- %s-%s %s\n"
        "- %s-%s %s\n"
        "%s 收工，剩下的留到下次。"
        % (focus.get("label") or "这一段", mins / 60,
           _hhmm(lo), _hhmm(cut), _read, _hhmm(cut + 10), _hhmm(hi), _drill,
           _hhmm(hi)))


async def run_study_agent(db, user, courses: list, goal: str, days: int,
                          who_line: str = "", context: str = "",
                          prev_goal: str = "", fix_note: str = "",
                          deadline: float | None = None,
                          on_stage=None) -> tuple[str, list]:
    """跑一轮 Agent，返回 (计划正文, 工具调用轨迹)。

    轨迹 `trace` 是给前端展示「Agent 干了什么」用的，形如：

        [{"tool": "find_free_slots", "args": {...}, "ok": true,
          "summary": "算出 7 天共 31.5 小时空档"}]

    这是 Agent 与"黑盒问答"最直观的区别：调用过程对用户可见。

    Args:
        context: 前几轮原句（对话页才传），拼进用户消息帮模型接住追问。
        fix_note: 上一版被出口质检打回时，把「具体哪里不行」拼进用户消息
            （见 plan_review.py）。空串表示这是第一遍。
        deadline: `time.monotonic()` 口径的**绝对截止时刻**。质检重排会再调一次
            这个函数，若每次都拿满 `BUDGET_S`，两次就是 100 秒 —— 网关 60 秒就 504。
            传了它就用「剩余时间」当预算。
        on_stage: 进度回调（**同步函数**，收一句给人看的话）。每跑完一个工具、
            开始写正文、进入质检时各调一次。流式接口靠它把「Agent 在干什么」
            在 1 秒内显示出来，而不是让用户对着转圈等 30 秒。
            回调抛异常**不许影响主流程**（见 `_stage`）。

    Returns:
        (plan, trace)。AI 不可用时返回 **("", trace)**，由调用方降级到本地计划。
    """
    days = max(1, min(30, int(days or 1)))

    def _stage(text: str) -> None:
        """推一句进度。**吞掉一切异常** —— 推送失败不能把计划弄丢。"""
        if on_stage is None:
            return
        try:
            on_stage(text)
        except Exception:
            logger.debug("进度回调失败（忽略）：%s", text, exc_info=True)

    today = _date.today()
    _now = datetime.now()
    # 第一条进度先推出去：用户点完发送 1 秒内就该看到东西在动（流式接口靠它）。
    _stage("收到，正在读你的课表和这几天的空档")
    # 「今晚八点能干什么」这类**单点时段**提问：先把窗口钉死。
    #   不认它，下面所有逻辑都会按"排一周计划"走，最后交回一份从 08:00 开始的全天表。
    focus = parse_focus_window(goal, _now)
    if focus and not focus.get("expired"):
        # 只问这一小段：一天、从这段起。否则「7 天」会把窗口撑回一周。
        days = 1
    # 先定"这一轮要不要排计划"，再解析日期 —— 因为「这周」的起点要不要夹到今天，
    #   取决于是在问空档还是在排计划（问要看到整周，排不能排到过去）。
    want_plan = needs_plan(goal, has_history=bool(context)) or bool(
        focus and not focus.get("expired"))
    # 这一轮到底该不该有"一份排满 N 天的计划"：要排、而且不是那种"先反问一句"的空壳。
    #   这个开关用来判断模型给的回答**够不够格**（见 plan_covers_days 的注释）。
    #   单点时段不算"空壳"：时间明确，就是不知道学哪门 —— 那是排的时候挑，
    #      不是先反问一句（问「今晚八点能干什么」却被反问"用户想学什么"，等于没答）。
    # "先问一句"只在**真的没材料**的时候问：课表空、又没点名科目。
    #   「帮我排个这周的学习计划」+ 已有 7 门课 —— 材料就在手上（课名、上课时间），
    #   再反问"主攻哪门课"等于把活儿推回给用户；真跑时用户就是这么被卡住的。
    _vague_goal = looks_vague(goal) and not focus and not any(
        (c.get("name") or "").strip() for c in (courses or []))
    _thin = want_plan and not _vague_goal
    # 用户点名日期就以用户说的为准："帮我排 20-21 号" → 起点 10-20、共 2 天。
    #   没点名才退回「从今天起 N 天」。
    rng = parse_date_range(goal, today)
    # 「太满了」这类反馈句本身不带日期，但它改的是**上一版那份**。
    #   不沿用原窗口的话，上一版排的是「下周」，这一版就悄悄变回「今天起 7 天」——
    #   用户会觉得"只是嫌满，用户怎么把日期也换了"。
    if not rng and prev_goal and feedback_kind(goal, bool(context)):
        rng = parse_date_range(prev_goal, today)
    start = rng[0] if rng else today
    # 单点时段压过一切日期解析：问的是"今晚"，就只排今晚这一天。
    if focus and not focus.get("expired"):
        start = _safe_date(focus.get("date")) or today
        days = 1
    # 「下周要考数据结构，帮我排三天」：下周说的是**什么时候**，三天才是**排多久**。
    #   只说了「下周 / 这周」这种整周时，范围也正好是 7 天，看不出用户想要几天；
    #   两样都写了就以天数为准 —— 与 `_plan_days_of` 同一口径，
    #   否则这里会把 3 天改回 7 天，工具和正文跟着排满一周。
    _dur = parse_duration_days(goal)
    if rng:
        days = _dur or rng[1]
        # 「这周」解析出来是整周（周一~周日）。排计划时不能把任务排到已经过去的日子上，
        # 起点夹到今天、天数相应缩短；只是问空档则保留整周，用户才能看到全周。
        start, days = _clamp_window(start, days, today, want_plan)
    elif _dur:
        # 只说时长、没说日期：「坚持两周」→ 14 天
        days = _dur
    # 计划窗口（含首尾）。工具层用它做防幻觉兜底：模型自己编日期时把请求夹回这段区间。
    window = (start.isoformat(), (start + timedelta(days=days - 1)).isoformat())
    ctx = {"db": db, "user": user, "courses": courses or [], "window": window,
           # 单点时段：工具层据此只报这一段；now_min 用来剔掉今天已经过去的时间。
           "focus": focus if (focus and not focus.get("expired")) else None,
           "now_min": _now.hour * 60 + _now.minute}

    # 计划这条路单独给模型：`PLAN_MODEL` 留空时就是 GLM_MODEL。
    #   换个档位的差别不是"好一点"，是"能不能照着做"（见 config.py 的注释）。
    _plan_model = (settings.PLAN_MODEL or "").strip() or None

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        # want_plan 决定用户消息里那句「请为我制定学习计划」在不在 ——
        #   它是「答完还许诺要排计划」的根因（见 needs_plan 的注释）。
        {"role": "user",
         "content": build_user_message(today, days, goal, who_line, context,
                                       want_plan=want_plan,
                                       want_todo=any(h in (goal or "") for h in _TODO_HINTS),
                                       vague=_vague_goal,
                                       start=start,
                                       has_history=bool(context),
                                       focus=focus)},
    ]
    # 出口质检打回后的重排：把「上一版哪里不行」贴在这一轮的要求后面。
    #   贴在末尾而不是替换整条消息 —— 日期锚点、空档口径、用户约束都还得在，
    #   模型丢了任何一条都会用另一种方式排错（这三条各自都出现过）。
    if fix_note:
        messages[1]["content"] += fix_note
    trace: list = []
    t0 = time.monotonic()
    # 这一轮能用多少秒：默认 BUDGET_S；调用方给了 deadline（质检重排）就只拿剩下的。
    # 最少 8 秒 —— 少于一问一答的时间，不如直接降级。
    budget = BUDGET_S
    if deadline is not None:
        budget = max(8.0, min(BUDGET_S, deadline - t0))
    exhausted = False
    # 同名同参数的重复调用直接复用上次结果。
    # 模型有时会连着调几次参数一样的工具（尤其 find_free_slots），
    # 4 轮里被这种调用吃光，最后只能仓促作答。复用一次结果既省一次查询，
    # 也让轨迹更好读（不会出现三行一模一样的记录）。
    seen: dict = {}

    for round_no in range(MAX_ROUNDS):
        left = budget - (time.monotonic() - t0)
        # 预算不够再跑一轮了：**不再等**，直接走本地降级。
        # 线上网关 60 秒就 504，用户在页面上只会看到「生成失败」——
        # 与其让用户等一个注定失败的结果，不如马上给一份朴素但能用的计划。
        if left < 10:
            exhausted = True
            break
        # 最后一轮 / 预算见底：强制作答，不允许再调工具，避免无限循环
        last = round_no == MAX_ROUNDS - 1
        force_answer = last or left < 18
        msg = await glm_chat_tools(
            messages, TOOLS,
            temperature=0.5,
            # 单轮超时也不能超过剩下的预算，否则一轮就把网关等穿
            timeout=min(TOOL_TIMEOUT, max(8.0, left - 3)),
            max_tokens=PLAN_MAX_TOKENS,
            tool_choice="none" if force_answer else "auto",
            model=_plan_model,
        )
        if not msg:
            logger.info("Agent 第 %d 轮拿不到模型响应，中止并降级。", round_no + 1)
            return "", trace

        calls = msg.get("tool_calls") or []
        if not calls:
            plan = (msg.get("content") or "").strip()
            # 把工具调用当答案吐出来（`find_free_slots {json}`）→ 不算答上来。
            # 优先让调用方降级成本地计划，也不要把这行 JSON 贴给用户。
            if looks_like_tool_dump(plan):
                logger.warning("Agent 把工具调用当答案输出，按不可用处理：%s", plan[:80])
                return "", trace
            if plan:
                # 只排了一两条就收尾（"10-18 至 10-31 的学习计划"下面只有一行）
                #   → 这不算计划，交给本地框架兜底，不要让用户拿到一张空头支票。
                if _thin and not plan_covers_days(plan, days):
                    logger.warning("AI 返回的计划只覆盖了 %d 天中的极少几条，降级到本地计划", days)
                    return "", trace
                _stage("计划写好了，正在过一遍质量检查")
                return _finish_plan(plan, goal, focus), trace
            # 有响应但没内容也没工具调用 —— 当作不可用
            return "", trace

        messages.append(msg)
        for c in calls:
            fn = (c.get("function") or {})
            name = fn.get("name") or ""
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except Exception:                   # 模型偶尔会给出坏 JSON
                args = {}
            dedup_key = (name, json.dumps(args, ensure_ascii=False, sort_keys=True))
            if dedup_key in seen:
                result = seen[dedup_key]
                summary = "（与前面重复的查询，直接复用上次结果）"
            else:
                result, summary = await _run_tool(name, args, ctx)
                seen[dedup_key] = result
            trace.append(trace_step(name, args, result, summary))
            # 流式接口的进度就在这一行：工具刚跑完，立刻把「查到了什么」推出去。
            #   文案用 summary（给人看的），不是工具名/参数 —— 工具名对用户没意义。
            _stage(summary)
            messages.append({
                "role": "tool",
                "tool_call_id": c.get("id") or name,
                "content": json.dumps(result, ensure_ascii=False)[:6000],
            })

    # 预算耗尽 / 用满轮次仍未收敛：交给调用方降级（返回空串 = 用本地规则排）
    if exhausted:
        logger.warning("Agent 用满 %.0f 秒预算仍未收敛，降级到本地计划（避免网关 504）",
                       budget)
        return "", trace

    # 走到这里说明 MAX_ROUNDS 用尽仍未收敛，兜底再说一次（不带工具）。
    # 这次也**不能超过预算**，否则前面省下的时间会在这里一次性花光。
    left = budget - (time.monotonic() - t0)
    if left < 8:
        logger.warning("最终作答只剩 %.0f 秒，降级到本地计划", left)
        return "", trace
    plan = await glm_chat(messages, temperature=0.5,
                          timeout=min(FINAL_TIMEOUT, left), max_tokens=1600,
                          model=_plan_model)
    plan = (plan or "").strip()
    if looks_like_tool_dump(plan):
        logger.warning("Agent 兜底作答仍是工具调用，按不可用处理：%s", plan[:80])
        return "", trace
    if plan and _thin and not plan_covers_days(plan, days):
        logger.warning("Agent 兜底作答只覆盖了 %d 天中的极少几条，降级到本地计划", days)
        return "", trace
    return _finish_plan(plan, goal, focus), trace

