"""学业规划助手：时间槽查询 + 课程/活动 CRUD（按账号关联）+ 沿用上周 + 学业规划。

时间维度用真实日期 date（"YYYY-MM-DD"），因为前端要同时浏览本周及后两周共三周，
同一个「周三第三节」在三周里是三组不同的数据。旧的 day(1..7) 字段仅作历史兼容。
"""
import base64
import json
import logging
import asyncio
import random
import re
import time
from datetime import date as ddate, datetime, timedelta
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

# 识别链路里有几处「自动判定」的结果值得留痕（比如 cells 的对齐偏移），
# 出问题时能直接在 uvicorn 控制台看到判到了多少，不用再靠猜。
logger = logging.getLogger(__name__)

from database import get_db
from models.orm import User, Course, TimeSlot, PlanChat
from models.schemas import (TimetableUpdate, PlanRequest,
                            PlanResponse, TimeSlotOut, CourseIn,
                            PlanChatIn, PlanChatOut,
                            ImportImageIn, ImportImageOut, ImportedCourse,
                            ImportSheetIn, ImportSheetOut, norm_date,
                            DocSearchOut)
from routers.auth import get_current_user
# 计划的出口质检（占位 / 七天同一套 / 排太满），见 services/plan_review.py
from services import refusals as R
# 「有没有人捡到我的伞」——查公告板上**还没解决**的招领启事
from services import lostfound_search
# 「你都收录了什么手册」——篇数必须现场数，不能手写一份清单（见 docs_overview）。
#   路径取自检索那边用的同一份语料目录，不再自己拼一遍。
from services.rag_docs import DOCS_DIR as DOCS_SRC_DIR
from services.plan_review import (review_plan, fix_note as plan_fix_note,
                                  collapse_same_day_dups,
                                  repair_placeholder_heads,
                                  strip_echo_phrases,
                                  drop_placeholder_lines, clamp_daily_window,
                                  # 今天已经整段过去的安排删掉：晚上十点提需求，
                                  #   第一行还是「14:45-16:45」—— 自检会打回去重排，
                                  #   弱模型照样从下午写起，白等二十秒。
                                  strip_past_segments,
                                  # 整天被复制（第 4 天和第 2 天一字不差）时，
                                  #   本地把这一天换成能往下走的动作 —— 重排一次
                                  #   救不回来（弱模型还是交同一份）。
                                  diversify_copied_days,
                                  # 同一天多段都以同一句开场（「搭建数据结构框架，…」×4）
                                  #   时只摘开场、不动内容 —— 质检不判语义重复（判宽了
                                  #   会误打回重排），但一天四段做同一件事还是照做不了。
                                  dedupe_day_heads,
                                  # 只剩日期标题、一条任务都没有的那天，标题也删掉
                                  #   （「每天半小时」压完上限后会出现空天）
                                  drop_empty_days,
                                  # 「这周 / 下周 / 截止日」这几类目标不能拿
                                  #   "要求几天"去卡（见 _fill_missing_days 与 ⓪）
                                  _WEEK_SCOPE, _DEADLINE_GOAL)
from services.study_agent import (run_study_agent, ask_coach, local_coach,
                                  _course_on_date, _weather_class_note,
                                  parse_date_range, parse_time_recipe,
                                  parse_constraints, enforce_daily_cap,
                                  strip_avoided_days, parse_daily_hours,
                                  # 单点时段（「今晚八点能干什么」）：只排那一小段，
                                  #   排不出来时有专门的兜底文案（见 focus_fallback）。
                                  parse_focus_window, focus_fallback,
                                  # 「每天 + 时段」（每天晚上两小时）：每天只能落在
                                  #   那一小段里，出口按窗剪（见 clamp_daily_window）。
                                  parse_daily_window,
                                  # 只在 AI 超时降级时用到（`if not plan:` 那条路）。
                                  #   漏了这行平时看不出来：真跑只要 AI 正常返回就永远不会执行到，
                                  #   一旦超时就是 500 —— 用户看到的不是"计划朴素一点"，而是空白。
                                  parse_duration_days,
                                  feedback_kind, plan_daily_max,
                                  # 出口复核：计划排进上课时间、以及「记成待办」抽任务
                                  fix_class_conflicts, drop_fake_class_lines,
                                  add_phase_marks,
                                  parse_plan_tasks, _SLOT_ANY, _TODO_HINTS,
                                  intent_of, parse_schedule_add, schedule_add_dates,
                                  _week_number, SEM_TOTAL_WEEKS,
                                  SEMESTER_START,
                                  # 从竞赛树同步：第六类路（单工具直答）
                                  #   与「学校规定问答」。判据放在 services 里共用一份，
                                  #   评测脚本与线上走的是同一套。
                                  quick_kind, quick_answer, _is_explain,
                                  # 「第 N 节」的判据：quick_kind 用它决定走课表，
                                  #   这里用它答「第几节是哪门课、在哪」。
                                  #   只留这一份，不重复定义正则。
                                  _CLASS_PERIOD_Q,
                                  _is_docs_question, is_class_time_question,
                                  # 语料兜底：问法形态 + 明确的查资料动作
                                  _DOCS_Q_SHAPE, _DOCS_LOOKUP,
                                  ask_docs, _run_tool,
                                  course_name_in,
                                  _no_doc_topic, _cn_to_int,
                                  # 兜底计划要按**真实空档**排，不能自己印一份
                                  #   「08:00-11:30 攻难点」的固定作息（那会和上课时间打架）
                                  free_slots, _minutes, _hhmm, SLOT_MAX_MIN,
                                  # 一天里「没有时间的任务行」要按天接上空档
                                  #   （见 _fix_untimed_tasks），判"哪天"用同一套规则
                                  _day_mark, _norm_time_punct,
                                  # 「这一行是不是日期标题」—— 正文里提到的日期不算
                                  _is_day_head,
                                  # 「没看懂」的唯一判据（和 intent_of 同一套）
                                  is_unclear,
                                  # 作息类目标（早睡早起）排的是作息表，不是学习内容
                                  is_habit_goal,
                                  # 运动类目标（跑步/健身）同理：排运动表，
                                  #   不能落到刷题兜底上
                                  is_sport_goal)
from services.timetable_excel import parse_timetable_excel, parse_period
from services.rate_limit import allow as _rate_allow
from services.llm_json import (
    extract_json as _extract_json,
    salvage_headers as _salvage_headers,
    salvage_objects,
    weekday_from_header as _weekday_from_header,
)
from services.vision import recognize_timetable

router = APIRouter(dependencies=[Depends(get_current_user)])


def _slot_out(s: TimeSlot) -> TimeSlotOut:
    return TimeSlotOut(
        order_no=s.order_no, label=s.label,
        start=s.start_time.strftime("%H:%M"), end=s.end_time.strftime("%H:%M"),
        period_type=s.period_type, region=s.region or "both",
        start_south=s.start_south or "", end_south=s.end_south or "",
        start_north=s.start_north or "", end_north=s.end_north or "",
    )


def _course_out(c: Course) -> dict:
    return {
        "id": c.id, "date": c.date, "type": c.type or "course",
        "slot_order": c.slot_order or 0,
        "start": c.start_time, "end": c.end_time, "name": c.name,
        "teacher": c.teacher, "location": c.location, "building": c.building,
        "weeks": c.weeks or "",           # 上课周次原始串，空 = 每周都上
        "lng": c.lng, "lat": c.lat,
    }


@router.get("/slots", response_model=list[TimeSlotOut])
def get_slots(db: Session = Depends(get_db)):
    """返回 6:00-23:00 的空白时间表槽位（含南北区作息，前端据此渲染课表网格）。"""
    slots = db.query(TimeSlot).order_by(TimeSlot.order_no).all()
    return [_slot_out(s) for s in slots]


@router.get("/docs/search", response_model=DocSearchOut)
async def search_docs(q: str = Query("", max_length=80),
                      limit: int = Query(3, ge=1, le=5),
                      user: User = Depends(get_current_user)):
    """页内助手（小Y）的手册速查：只回片段与出处，**不调模型**。

    为什么不复用 `/chat`：那条路要过一遍大模型，慢且会改写原文；
    而「四六级怎么报名」这类问题要的只是手册里那两行字。
    检索走与手册问答同一个 `qdrant.search_docs`（查询扩展 + 字面锚点 + 重排），
    所以两边不会出现「这边查得到、那边查不到」。

    查不到就返回 `count: 0`，由前端决定改口「去手册问答页问」——
    这里不补一句「可能是…」，那是编。
    """
    from services import docs_quick
    return await docs_quick.lookup(q, limit=limit)


def _course_hits_range(c: Course, lo: ddate, hi: ddate) -> bool:
    """这条课在 [lo, hi] 里有没有**任意一天**要上（与前端 courseOnDate 同口径）。

    为什么不能写 `Course.date BETWEEN start AND end`：
      `courses.date` 是这门课**第一次出现**的那一天，`weeks` 才说明哪几周上。
      一门「周一 08:10、weeks 空（每周都上）」的课，date 永远停在学期第 1 周；
      按 date 过滤之后，第 12 周来查就是「零门课」。
      首页今日卡片正好是 `?start=今天&end=今天`，于是它整学期都显示
      「今天没有安排」，而课表页（一次拉整学期）却是对的 ——
      同一个问题在两个页面给出相反答案，用户只会觉得系统在乱说。

    只在「与锚点同一个星期几」的日期上走，20 周最多 20 次判断。
    """
    from services.study_agent import _parse_weeks, _week_number

    try:
        anchor = ddate.fromisoformat(str(c.date or "")[:10])
    except ValueError:
        return False
    # 活动是一次性的：date 就是它唯一的时间，不看 weeks。
    #   待办放进时间表、或用户手动加一条安排，weeks 只是「第几周」的标注；
    #   若也按 weeks 过滤，把它手动挪到别的日期后（date 变了、weeks 还是旧周）
    #   首页按单日查就查不到 —— 日程提醒（整学期查）里却有。
    if (c.type or "") == "activity":
        return lo <= anchor <= hi
    ws = _parse_weeks(c.weeks or "")
    d = lo + timedelta(days=(anchor.weekday() - lo.weekday()) % 7)
    while d <= hi:
        wk = _week_number(d)
        if wk is None:
            # 学期外没有「第几周」：只有明确录在这一天的单日记录才算
            if d == anchor:
                return True
        elif ws is None or wk in ws:
            return True
        d += timedelta(days=7)
    return False


@router.get("/timetable")
def get_timetable(start: str | None = None, end: str | None = None,
                  user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """按日期区间读取「这段时间里会上」的课程+活动。不传区间则返回全部。

    区间的语义是**上课日期**，不是记录里那个锚点 date。调用方只说一天也能拿到那天要上的课。

    区间写错时**报错**，不要静默返回空：
      若把 `start=abc` 直接拼进 SQL 做字符串比较（"2026-…" < "abc"），
      查询结果为空却仍返回 200：前端会以为课表没了，而页面刚 `markClean()`
      过，用户再一点保存就把空表写回库里。一个日期参数写错，代价是整学期
      课表被清空，必须显式报错。
    """
    if start and not norm_date(start):
        raise HTTPException(status_code=400, detail="开始日期格式应为 YYYY-MM-DD")
    if end and not norm_date(end):
        raise HTTPException(status_code=400, detail="结束日期格式应为 YYYY-MM-DD")
    if start and end and start > end:
        raise HTTPException(status_code=400, detail="开始日期晚于结束日期")

    rows = (db.query(Course).filter(Course.user_id == user.id)
            .order_by(Course.date, Course.slot_order).all())
    if start or end:
        # 只给一端时按一个学期兜住另一端（20 周 + 余量）：语义仍是「那之后的课」
        lo = ddate.fromisoformat(start) if start else \
            ddate.fromisoformat(end) - timedelta(days=7 * 30)
        hi = ddate.fromisoformat(end) if end else \
            ddate.fromisoformat(start) + timedelta(days=7 * 30)
        rows = [c for c in rows if _course_hits_range(c, lo, hi)]
    return {"courses": [_course_out(c) for c in rows]}


def _write_courses(db: Session, user: User, courses: list[CourseIn]) -> int:
    """写入课程/活动。一个 (date, slot_order) 只保留一条，后来者覆盖前面的。

    `slot_order` 必须是**真实存在的节次**：前端是按
      `slot_order === 节次.order_no` 逐格渲染的，0 或已被删掉的序号写进去
      页面上一条都看不到，而且不报错。旧客户端 / 手调接口传 0 时，按开始时间
      就近落格（与「18 点加课」那条路同一套算法），不写一个渲染不出来的行。
    """
    from models.orm import TimeSlot
    slot_rows = db.query(TimeSlot).order_by(TimeSlot.order_no).all()
    valid = {s.order_no for s in slot_rows}

    written = 0
    seen: set[tuple[str, int]] = set()
    for c in courses:
        order = int(c.slot_order or 0)
        if order not in valid:
            order = _slot_for_time(db, c.start, slots=slot_rows) if slot_rows else 1
        key = (c.date, order)
        if key in seen:
            continue          # 同一时间点的重复提交，只留第一条
        seen.add(key)
        db.add(Course(
            user_id=user.id, date=c.date, type=c.type or "course",
            slot_order=order,
            start_time=c.start, end_time=c.end, name=c.name,
            teacher=c.teacher, location=c.location, building=c.building,
            weeks=c.weeks or "",
            lng=str(c.lng) if c.lng is not None else "",
            lat=str(c.lat) if c.lat is not None else "",
        ))
        written += 1
    return written


# ══════════════════════════════════════════════════════════════════
#      「往时间表里加一条」—— 后端直接落库，不经过模型
# ══════════════════════════════════════════════════════════════════
#
# 「周六18-19点上钢琴课，排2周」→ 收到一整天学习计划
# （钢琴课练习 / 复习高数 / 预习线代 / 自习），而用户要的只有一行。
#
# 为什么不交给模型做：工具表里**没有"写课表"的工具**，模型就算听懂了也落不了库，
# 只能退回它熟悉的"排计划"。与其给它加工具再赌它这一轮肯调用，不如后端认出
# 这种结构化的句子直接写 —— 「周六 + 18-19点 + 一件事」本来就没什么歧义。
#
# 解析在 services/study_agent.py 的 `parse_schedule_add`（纯函数，单测覆盖）。

_WD_CN = "一二三四五六日"

# 「这句话问的是课表吗」—— `_local_answer` 只在命中时才用课表作答。
# 否则「明天带伞吗」也会被回一句"10-21 没有课"，又是一次答非所问。
_LOCAL_ASK_HINTS = ("课", "时间表", "课表", "空档", "空闲", "有空", "安排", "自习")


def _hm_to_min(t) -> int | None:
    """"18:00" -> 1080；解析不出来返回 None。"""
    try:
        h, m = str(t or "").strip().split(":")[:2]
        return int(h) * 60 + int(m)
    except (ValueError, AttributeError):
        return None


def _min_to_hm(minutes: int) -> str:
    """1080 -> "18:00"。答「空着的是 12:00-14:00」要用。"""
    return "%02d:%02d" % (minutes // 60, minutes % 60)


def _free_windows(lo: int, hi: int, busy: list, min_len: int = 30) -> list:
    """[lo, hi] 里没被占的整段（分钟）。

    问「下午有空吗」时，光说「有 1 门课」等于把判断丢回给用户 ——
    把空档算出来才是答完。短于 `min_len` 的缝不算（25 分钟连课间都算不上，
    列出来只会显得冗长）。
    """
    out, cur = [], lo
    for s, e in sorted(busy):
        if s - cur >= min_len:
            out.append((cur, s))
        cur = max(cur, e)
    if hi - cur >= min_len:
        out.append((cur, hi))
    return out


def _next_class_after(courses: list, d0, within: int = 7):
    """`d0` 之后最近的一节课（跳过当天）。答「明天没有课」时补一句用。"""
    for k in range(1, within + 1):
        d = d0 + timedelta(days=k)
        hits = [c for c in courses
                if (c.get("name") or "").strip() and _course_on_date(c, d)]
        if hits:
            hits.sort(key=lambda c: str(c.get("start") or ""))
            return d, hits[0]
    return None


_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


def _norm_hhmm(v) -> str | None:
    """把 "8:5" / "08:05" 统一成 "08:05"；不像时间的（"25:99"）返回 None。

    课表保存要在入口挡掉不可能的时间：前端的时间框能挡，
      但接口是公开可调的，写进 "25:99" 之后格子会原样印出来，空档计算也会
      把它当成一段 25 点的占用，后面所有"几点有空"都跟着错。
    """
    m = _HHMM_RE.match(str(v or "").strip())
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 23 or mi > 59:
        return None
    return f"{h:02d}:{mi:02d}"


def _slot_for_time(db: Session, start: str, slots: list | None = None) -> int:
    """18:00 这种自定时间，落到时间表的哪一格。

    必须落在**真实存在的节次**上：前端是按 `slot_order === 节次.order_no`
      逐格渲染的，`0` 不在任何格子里 —— 写进去页面上一条都看不到，
      而且不报错（自己遇到过这种情况，所以这里宁愿多查一次）。
      优先取"开始时间落在这节里"，都落不进就取时间最接近的一节。

    `slots` 可由调用方预取（批量写课表时避免每行查一次库）。
    """
    from models.orm import TimeSlot
    if slots is None:
        slots = db.query(TimeSlot).order_by(TimeSlot.order_no).all()
    if not slots:
        return 1
    t = _hm_to_min(start)
    if t is None:
        return slots[0].order_no
    best, best_d = slots[0].order_no, None
    for s in slots:
        a = _hm_to_min(s.start_time.strftime("%H:%M") if s.start_time else "")
        b = _hm_to_min(s.end_time.strftime("%H:%M") if s.end_time else "")
        if a is None or b is None:
            continue
        if a <= t < b:
            return s.order_no
        d = abs(t - a)
        if best_d is None or d < best_d:
            best, best_d = s.order_no, d
    return best


def _apply_schedule_add(db: Session, user: User, goal: str, today):
    """把「周六18-19点上钢琴课，排2周」真正写进时间表。

    Returns:
        (handled, text, trace)。`handled=False` 表示这句话不是加课，交给后面的流程。
        `handled=True` 时一定会给一段说明，**不会再排计划**（哪怕是冲突/学期外）。
    """
    spec = parse_schedule_add(goal)
    if not spec:
        return False, "", []

    days = schedule_add_dates(spec, today)
    wks = [_week_number(d) for d in days]
    if any(w is None for w in wks):
        return True, (
            f"这句是「{spec['name']}」的固定安排，我认出来了，"
            f"但 {days[0].isoformat()} 不在本学期（第 1–{SEM_TOTAL_WEEKS} 周）里。\n"
            "时间表只显示学期内的安排，所以这次没有写进去。"
        ), []

    slot = _slot_for_time(db, spec["start"])
    anchor = days[0]
    clash = (db.query(Course)
             .filter(Course.user_id == user.id,
                     Course.date == anchor.isoformat(),
                     Course.slot_order == slot).first())
    if clash:
        return True, (
            f"{anchor.strftime('%m-%d')}（周{_WD_CN[anchor.weekday()]}）"
            f"这一格已经有「{clash.name}」了，同一格只能放一条。\n"
            "换个时间，或者先去时间表把那条删掉，再说一次。"
        ), []

    # 只写**一条**，用 weeks 表达"哪几周上" —— 这是时间表本来的口径
    #   （一条记录 = 某个星期几 + 一组周次），逐日期写会变成 N 条重复记录，
    #   之后用户在时间表里改一次，另外几条不会跟着变。
    lo, hi = min(wks), max(wks)
    weeks_txt = str(lo) if lo == hi else f"{lo}-{hi}"
    db.add(Course(
        user_id=user.id, date=anchor.isoformat(), type="course", slot_order=slot,
        start_time=spec["start"], end_time=spec["end"], name=spec["name"],
        teacher="", location="", building="",
        weeks=weeks_txt, lng="", lat="",
    ))
    db.commit()

    lines = [f"已写进时间表：{spec['name']}，{spec['start']}–{spec['end']}。", ""]
    for d, w in zip(days, wks):
        lines.append(f"· {d.strftime('%m-%d')}（周{_WD_CN[d.weekday()]}，第 {w} 周）")
    lines += [
        "",
        f"一共 {len(days)} 次。要改时间或删掉，去「时间表」页点那一格。",
    ]
    trace = [{
        "tool": "add_schedule",
        "args": {"name": spec["name"], "start": spec["start"], "end": spec["end"],
                 "weeks": spec["weeks"], "dates": [d.isoformat() for d in days]},
        "ok": True,
        "summary": f"写入时间表：{spec['name']} {spec['start']}-{spec['end']}，"
                   f"共 {len(days)} 次",
    }]
    return True, "\n".join(lines), trace


# 「每天 / 天天 / 每晚」不是某个具体日子，是**一整周**。
#
# 为什么只在问课时接管、不放进 `parse_date_range`：
#   那句话在排计划那条路上也生效，而「排 3 天，每天 2 小时」里的「每天」
#   说的是**作息频率**，不是"排 7 天" —— 放进去会把用户点名的 3 天顶成 7 天。
_WEEK_ALL = re.compile(r"每天|天天|每晚|每日")

# 相对说法 → 偏移天数。只用来在回答里**回显**输入里说的是哪天。
#
# 为什么要回显：
#   今天是周二，「后天」和「周四」**本来就是同一天**（都是 10-22）。
#   只答「10-22（周四）没有课。」时，用户没法判断它是真把「后天」算对了，
#   还是把上一句的答案又贴了一遍 —— 看着就是"没听懂"。
#   而且上一句如果是模型答的（会把查的那天说成"今天"），两句放一起更乱。
#   所以：用相对说法问的，回答里把那个词原样带上。
_REL_WORDS = (
    (("大后晚", "大后天"), 3),
    (("后晚", "后天", "后日"), 2),
    (("明晚", "明早", "明天", "明日", "明儿"), 1),
    (("今天", "今日", "今晚", "今早", "今儿"), 0),
    (("昨晚", "昨儿", "昨天", "昨日"), -1),
    (("前晚", "前天", "前日"), -2),
)


# 时段限定词（上午 / 下午 / 晚上 …）。
#
# 「周三下午有课吗」把当天**上午 09:00 的数据结构**也列了出来 ——
# 用户问下午，回答里第一节是上午的课，读起来就是"下午 9 点有课"。
# 这类错很隐蔽：日期对、课名对、时间也对，只有那个"下午"被无声丢掉了。
#
# 区间用**分钟数**比，不用字符串比：「9:00」和「09:00」字符串比大小会出错。
# 只有"白天/上午"这种整段的才给到 12:00 —— 中文里「上午」不含 12 点整的课。
_TOD = (
    # 「早八」也是时段限定：08:30 之前开始的那一节。
    # 不加这条的话，问「周一早八是什么课」会把 10:05 的英语一起列出来。
    (re.compile(r"早八|早课"), "早八", 0, 8 * 60 + 30),
    (re.compile(r"上午|早上|早晨|清晨"), "上午", 0, 12 * 60),
    (re.compile(r"中午"), "中午", 11 * 60, 13 * 60),
    (re.compile(r"下午"), "下午", 12 * 60, 18 * 60),
    (re.compile(r"晚上|傍晚|夜里|夜间"), "晚上", 17 * 60, 24 * 60),
    (re.compile(r"白天"), "白天", 8 * 60, 18 * 60),
)


def _tod_of(goal: str):
    """这句话限定了哪个时段？返回 `(标签, 起, 止)` 或 None（= 不限）。"""
    for pat, lab, lo, hi in _TOD:
        if pat.search(goal or ""):
            return lab, lo, hi
    return None


def _in_tod(c: dict, tod) -> bool:
    """这门课落在 `tod` 这个时段里吗？没填时间的**不排除**。

    没填时间就当成"不知道" —— 排除掉等于替用户断言"这段时间没课"，
      而依据只是那条记录缺字段。宁可多列一条，也不替用户删掉一条真的课。
    """
    if not tod:
        return True
    m = _hm_to_min(c.get("start"))
    return True if m is None else tod[1] <= m < tod[2]


def _course_in(goal: str, courses: list) -> str:
    """这句话在问课表里的哪门课？没有就返回空串。

    「高数在哪上」「计网几点上」由本地直接回答 ——
       课表就在手上，按课名查一下就有一行答案。

    两个注意点：
      1) 用户说**简称**：课表里「高等数学」，用户打「高数」；「计算机网络」-> 「计网」。
         所以不能只做 `name in goal`，要按**子序列**比（高…数是高等数学的子序列）。
      2) 中文句子里没有空格，整句是一个连续串 —— 不能把整串当候选，
         要在句子里**滑窗取子串**当候选，从长到短试。
    再加一道闸：句子里必须带"问课"的迹象（在哪/几点/上课/有课/节…），
      否则「大学有几个楼」会因为「大学」二字误命中「大学英语」。

    **匹配算法已搬到 `services.study_agent.course_name_in`**，
       这里只留"问课迹象"这道闸。原因是单工具直答那条路也得认简称，
       两处各写一份就会分叉（「计组老师是谁」在一条路上认得、另一条路上说没这门课）。
    """
    g = re.sub(r"[^\u4e00-\u9fa5A-Za-z]", "", goal or "")
    _asked = bool(re.search(r"在哪|哪里|几点|什么时候|上课|有课|没课|上不上|课表|课程|节|教室|几次|"
                            # 补：课程细节的问法。
                            #   「计组老师是谁」「大英谁教」没有上面任何一个词，
                            #   于是闸门不放行 → 落 quick 的 course 分支 → 那边又
                            #   认不出简称 → 答「课表里没有『计组老师是谁』这门课」。
                            r"老师|谁教|任课|授课|在哪上|第几节", g))
    # 「明天有高数吗」这种没有"有课"两个字，但有「有 … 吗」的疑问形。
    # 不能只看「有」——「大学有几个楼」也有「有」，会误命中「大学英语」。
    if not _asked and re.search(r"[吗呢？?]", goal or "") and "有" in g:
        _asked = True
    if not g or not _asked:
        return ""
    return course_name_in(goal, courses)


def _rel_label(goal: str, d, today) -> str:
    """用户是用相对说法（明天/后天…）问的，就把那个词取出来；否则空串。"""
    off = (d - today).days
    # 「明后天」是一句话点了两天：第一天叫明天，第二天叫后天
    if "明后" in (goal or ""):
        if off == 1:
            return "明天"
        if off == 2:
            return "后天"
    for words, o in _REL_WORDS:
        if o != off:
            continue
        for w in words:
            if w in (goal or ""):
                return w
    return ""


# 地名里常见的「地点字」。起点必须带一个才算数，否则「明天到图书馆」里的
# 「明天」会被当成起点，回答里就出现「从明天到图书馆」。
_PLACE_ENTITY = re.compile(r"楼|馆|场|中心|食堂|宿舍|校区|厅|室|门")

# 「走过去要多久 / 多远 / 几分钟」这类尾巴：先剥掉再取地名，
# 否则 `_place_text("走过去要多久")` 会把整句原样返回（一个地名都不是）。
_ROUTE_TAIL = re.compile(
    r"(?:走|步行|骑|坐车|开车)?(?:过去|过去一趟)?(?:要|得|需要?)?\s*"
    r"(?:多久|多长时间|多远|几分钟|多少分钟|怎么走|怎么去|怎么到).*$")


def _tidy_place(x: str) -> str:
    """去掉「请问 / 帮我查查 / 从 / 骑车」这类前缀，留下光秃秃的地名。

    同时处理一种病态输入：同一地名被重复粘贴（「知行楼知行楼知行楼」）。
    取最短的重复单元 —— 否则回答里会出现「起点填 知行楼知行楼知行楼」。

    前缀要**循环**剥：「骑车从知行楼」一层只去得掉「骑车」，还剩「从知行楼」。
      单次 `sub` 的写法会让起点带着「骑车从」三个字进路网解析。
    """
    t = (x or "").strip()
    _pre = re.compile(r"^(?:请问|问一下|问下|帮我看看|帮我查查|我想知道|"
                      r"从|骑车|步行|走路|坐车|开车|走过去|到)")
    while True:
        n = _pre.sub("", t).strip()
        if n == t:
            break
        t = n
    for n in range(2, len(t) // 2 + 1):
        if len(t) % n == 0 and t[:n] * (len(t) // n) == t:
            return t[:n]
    return t


def _route_points(goal: str) -> tuple[str, str]:
    """从路线问句里取 (起点, 终点)，缺哪个给空串。

    先把空格去掉再解析：「从 知行楼 到 博文楼」这种手打空格很常见，
      地名两侧有空格时整条正则匹配不上，起点就丢了。
    介词里必须有「去」：「知行楼去博文楼要多久」只认「到」时整串会被当成
      一个地名。长词写在短词前面：「走到」排在「到」之后，起点会多带「走」。
    """
    s = re.sub(r"[ \t\u3000]+", "", (goal or "").strip())
    s = _ROUTE_TAIL.sub("", s)
    m = re.search(r"([^\s，,。.!！?？]{1,12}?)(?:走到|到|→|->|⇒|去)([^\s，,。.!！?？]{1,12})$", s)
    if m:
        a, b = _tidy_place(m.group(1)), _tidy_place(m.group(2))
        return (a if _PLACE_ENTITY.search(a) else ""), b
    return "", _place_text(s)


def _nearest_args(goal: str) -> tuple[str, str]:
    """从「哪个食堂离图书馆最近」里取 (参照点, 类目词)。

    参照点必须**显式给出**：光问「哪个食堂最近」，从哪儿算都是猜的。
      这时返回 ("", "食堂")，由上层反问"从哪算"，而不是拿学校中心当起点
      编一个数字出来。
    """
    from services.campus_route import CATEGORY

    g = (goal or "").strip()
    if not g:
        return "", ""
    # 类目词取**最长**的那个：「游泳馆」不能落到更短的词上
    cat = ""
    for k in sorted(CATEGORY, key=len, reverse=True):
        if k in g:
            cat = k
            break
    if not cat:
        return "", ""

    m = re.search(r"离(.{2,12}?)(?:最近|最远|近|远)", g)
    if not m:
        m = re.search(r"(.{2,12}?)(?:附近|周边|旁边|周围)", g)
    if not m:
        return "", cat

    ref = _tidy_place(m.group(1))
    # 「哪个离图书馆」里的「哪个」是疑问词，不是地名
    ref = re.sub(r"^(?:哪个|哪一个|哪家|哪间|哪些|最近的?|近的?)", "", ref).strip()
    # 「离我最近」里的「我」也不是地名：当成参照点会拼出「离我最最近」这种句子，
    #   而且后端拿不到实时定位（位置在浏览器里）。按"没说参照点"处理 ——
    #   由回话去问从哪算，不要拿学校中心当起点编一个米数出来。
    if re.match(r"^(?:我|我们|俺|自己|这边|这里|这儿|这|当前位置|现在的位置)", ref):
        return "", cat
    return ref, cat


def _place_text(goal: str) -> str:
    """从「博文楼在哪」「从知行楼到博文楼怎么走」里取出**目的地**楼名。

    为什么取目的地：问路的人关心的是终点。「从知行楼到博文楼怎么走」把整句
      丢给 `get_building_info` 只会得到「不是已收录的教学楼」——一句正确的废话。
    """
    s = goal or ""
    # 「从 A 到 B 怎么走」→ 取 B
    m = re.search(r"从(.{2,14}?)(?:到|去|走到)(.{2,14}?)(?:怎么|咋|如何|要多久|$)", s)
    if m:
        s = m.group(2)
    s = re.sub(r"^(?:请问|问一下|问下|帮我看看|帮我查查|我想知道)", "", s.strip())
    # 「在哪儿」必须排在「在哪」前面：交替分支是**先匹配先赢**，
    #    反过来的话「知行楼B栋在哪儿」只会被切掉「在哪」，剩一个「儿」交给楼名表。
    s = re.sub(r"(?:在哪儿|在哪|怎么走|怎么去|怎么到|哪个楼|哪栋|几号楼|哪个校区"
               # 「快递到哪拿」「到哪领快递」——「到哪」是问路词，不是楼名。
               #   不剥的话楼名表会去查「快递到哪」这个不存在的名字。
               r"|(?:到|去|上|往)\s*哪(?:儿|里)?)", "", s)
    # 剥掉句首的「到/去/往/至」：「到食堂要多久」剥掉尾巴后剩下「到食堂」，
    #   这个「到」不是地名的一部分，留着会被当成「到食堂」三个字去查点位，
    #   回一句「路网里没有『到食堂』」—— 用户会以为系统连"到"字都不认识。
    #   必须排在「到哪」之后：先剥的话「到哪领快递」会变成「哪领快递」。
    s = re.sub(r"^(?:到|去|往|至)", "", s.strip())
    s = re.sub(r"[\s，,。.？?！!、~～]", "", s)
    # 剥掉「在哪」后面那个**谓语动词**。
    #   中文问路常把动作放在"在哪"之后：「快递在哪取」「食堂在哪吃」
    #   「打印店在哪办」—— 切掉"在哪"就剩「快递取」「食堂吃」「打印店办」，
    #   拿这个去查楼名表，答案永远是"教学楼表里没有「快递取」"。
    #   一楼名表里的楼都以「楼」结尾，剥这些字不会碰到真楼名。
    s = re.sub(r"(?:打印|取件|寄件|吃饭|自习|看书|取|拿|寄|领|借|还|买|办|吃|上|下|进|出)$", "", s)
    # 动词也可能在**前面**（「到哪领快递」→ 剥掉"到哪"剩"领快递"）。
    #   只剥单字动词，不碰「图书馆」这种以动词字开头的真楼名 ——
    #   楼名表里的名字都以「楼」结尾，而这一条只在**开头**动手。
    #   剥完只剩一个字就别剥了：「到哪买书」剥成「书」去查楼名表，
    #     回答会变成「教学楼表里没有『书』」—— 比不剥更难懂。
    _lead = re.sub(r"^(?:领|拿|取|寄|买|办|吃|找|借|还|打印|取件|寄件)", "", s)
    if len(_lead) >= 2:
        s = _lead
    return s.strip()


def _todo_reply(db, user, goal: str, today) -> tuple[str, list]:
    """「我明天有什么待办 / 我记了哪些事」—— 本地按 `due_date` 筛，**不进 Agent**。

    补。「我明天有什么待办」调了 `list_todos`，那条工具
      只认"未完成"，于是把 5 条全列了出来：今天到期的、10-25 的、10-28 的、
      还有一条根本没写日期的 —— 全塞进"明天"里。用户问的是明天，
      得到的是一张总清单，还得自己一条条挑。
      工具没错，是**这句话里有个日期，而调用链上没人用它**。

    为什么不改成"让模型自己筛"：日期筛选是确定性计算，模型要先把 `due_date`
    和"明天"对齐再比大小，多一道就多一次错的机会。查库这一步本来就在后端。
    """
    from models.orm import Todo

    uid = int(user.id)
    rows = (db.query(Todo)
            .filter(Todo.user_id == uid, Todo.done == False)     # noqa: E712
            .all())
    rows.sort(key=lambda t: (t.due_date or "9999-99-99", t.id or 0))
    # 先算范围，trace 里如实写"按哪个区间筛的"—— 页面上「调用记录」显示的就是它。
    # 响应里的 `date_from` / `date_to` 必须反映**实际筛过的区间**：
    #   写成空串会让记录看起来像"查了空区间"，而实际筛的是"明天"。记录与事实不一致，比没有记录更误导。
    rng = parse_date_range(goal, today, allow_past=True, whole_week=True)
    _tr_args = {}
    if rng:
        _s, _n = rng
        _tr_args = {"date_from": _s.isoformat(),
                    "date_to": (_s + timedelta(days=max(1, _n) - 1)).isoformat()}
    tr = [{"tool": "list_todos", "args": _tr_args,
           "ok": True, "summary": f"未完成待办 {len(rows)} 条"}]

    if not rows:
        return "你还没有记待办。跟我说「记一下周四交作业」这种话，我就记下来。", tr

    # ① 点了日期：只说那天/那个范围到期的，别的**提一句**但不混进来
    if rng:
        start, n = rng
        end = start + timedelta(days=max(1, n) - 1)
        lo, hi = start.isoformat(), end.isoformat()
        hit = [t for t in rows if (t.due_date or "") and lo <= t.due_date <= hi]
        # 没写日期的**不算**"那天到期"：那是"不知道什么时候"，不是"那天"
        label = (f"{start.month} 月 {start.day} 日"
                 + ("" if n == 1 else f" ~ {end.month} 月 {end.day} 日"))
        if not hit:
            out = f"{label}没有到期的待办。"
            # 最近的未完成项：帮用户知道"不是没有事，是那天没有"
            nxt = [t for t in rows if (t.due_date or "") and t.due_date > hi]
            if nxt:
                t0 = nxt[0]
                out += (f"\n最近一条是 {t0.due_date[5:].replace('-', '/')} 的"
                        f"《{t0.title}》，还有 {len(nxt)} 条在这之后。")
            # 不能说"已经过了截止日期" —— 更早的有可能是今天、有可能是上周，
            #    「不在这个范围里」才是准确的；写"另有 4 条已经过期"会把今天到期的也算进去。
            other = len(rows) - len(nxt)
            if other:
                out += f"\n（另有 {other} 条不在这段时间内。）"
            return out, tr
        lines = [f"{label}到期 {len(hit)} 件："]
        for t in hit:
            lines.append(f"· {t.title}" + (f"（{t.note}）" if t.note else ""))
        other = len(rows) - len(hit)
        if other:
            lines.append(f"（另有 {other} 条不在这段时间内，用「我记了哪些事」看全部。）")
        return "\n".join(lines), tr

    # ② 没点日期：给全部未完成，但按"过期 / 今天 / 以后 / 没写日期"分好，
    #    不要让用户自己去对日期 —— 清单要直接写出是哪几天。
    today_s = today.isoformat()
    over = [t for t in rows if (t.due_date or "") and t.due_date < today_s]
    due_today = [t for t in rows if (t.due_date or "") == today_s]
    fut = [t for t in rows if (t.due_date or "") and t.due_date > today_s]
    nodate = [t for t in rows if not (t.due_date or "")]

    lines = [f"你记了 {len(rows)} 件没做完的事："]
    if over:
        lines.append(f"\n**已经过期 {len(over)} 件**")
        lines += [f"· {t.title}（{t.due_date[5:]}）" for t in over]
    if due_today:
        lines.append(f"\n**今天到期 {len(due_today)} 件**")
        lines += [f"· {t.title}" for t in due_today]
    if fut:
        lines.append(f"\n**之后 {len(fut)} 件**")
        lines += [f"· {t.title}（{t.due_date[5:].replace('-', '/')}）" for t in fut]
    if nodate:
        lines.append(f"\n**没写日期 {len(nodate)} 件**")
        lines += [f"· {t.title}" for t in nodate]
    return "\n".join(lines), tr


_TODO_PLAN_REF = ("计划", "刚才", "这份", "那份", "上面", "上一份", "这些任务", "前面那")
_TODO_CONVERT = ("记成待办", "记到待办", "存成待办", "变成待办",
                 "写进待办", "放进待办", "加到待办")


def _apply_plan_todos(db, user, goal: str, history: list) -> tuple[bool, str, list]:
    """「把刚才那份计划记成待办」—— 直接读上一份计划，不经过模型。

    为什么必须本地做：
      这句话里有「待办」，被 quick 分支接走，回了
      「你还没有记待办。跟我说『记一下周四交作业』这种话，我就记下来。」
      —— 而上一屏就摆着一份七天的计划。既答非所问，又让页面那颗胶囊变成死胡同。
      交给模型也不行：它得把两千字计划再读一遍、再猜哪些是任务，
      多花二十秒，还多一次写走样的机会。哪些是任务，正则读得出来。

    Returns:
        (是否已处理, 回答正文, trace)。返回 False 时继续走通用链路。
    """
    from models.orm import Todo

    if not any(h in goal for h in _TODO_HINTS):
        return False, "", []
    if not (any(w in goal for w in _TODO_PLAN_REF)
            or any(w in goal for w in _TODO_CONVERT)):
        return False, "", []          # 「帮我记一下：周四交作业」交给 Agent 抽

    prev_plan = ""
    for m in reversed(history or []):
        if (isinstance(m, dict) and m.get("role") == "assistant"
                and _SLOT_ANY.search(str(m.get("content") or ""))):
            prev_plan = str(m.get("content") or "")
            break
    if not prev_plan:
        if any(w in goal for w in _TODO_PLAN_REF):
            return (True,
                    "我这边没找到上一份计划。先让我排一份，"
                    "或者直接说「记一下：周四交作业」这种一句话。",
                    [])
        return False, "", []

    m = re.search(r"(?:最多|只记|要)\s*(\d{1,2})\s*条", goal)
    limit = max(1, min(10, int(m.group(1)))) if m else 5
    tasks = parse_plan_tasks(prev_plan, limit=40)
    if not tasks:
        return (True, "上一份计划里没有能记成待办的学习任务。", [])

    uid = int(user.id)
    done = (db.query(Todo)
            .filter(Todo.user_id == uid, Todo.done == False)     # noqa: E712
            .all())
    existing = {(t.title, t.due_date or "") for t in done}

    # 同一份计划只导入一次：那颗胶囊可能被连点，也可能隔一会儿又点一次。
    #   只按 (标题, 日期) 去重的话，第二次会"把剩下那条补上"——
    #   在没有显式要求时会多出一条用户没点名的安排。要补剩下的，显式说「剩下的也记上」。
    already = sum(1 for t in tasks if (t["title"], t["date"]) in existing)
    if already and not re.search(r"剩下|其余|都记|全部", goal):
        return (True, f"这份计划里的任务都已经记过了（{already} 条），没有新的。", [])

    made = []
    for task in tasks:
        if (task["title"], task["date"]) in existing:
            continue
        db.add(Todo(user_id=uid, title=task["title"][:128],
                    note=f"来自 学业规划的学习计划（{task['start']}-{task['end']}）",
                    due_date=task["date"], source="agent"))
        made.append(task)
        if len(made) >= limit:
            break

    if not made:
        return (True, "这份计划里的任务都已经记过了，没有新的。", [])

    try:
        db.commit()
    except Exception as e:                        # noqa: BLE001
        db.rollback()
        logger.warning("从计划记待办失败：%s: %s", type(e).__name__, e)
        return (True, "待办没记上（写入失败），稍后再试一次。", [])

    lines = [f"从刚才那份计划里记了 {len(made)} 条待办："]
    for t in made:
        lines.append(f"· {t['date'][5:].replace('-', '/')} "
                     f"{t['start']}-{t['end']} {t['title']}")
    lines.append("在「待办」页能看到它们，做完勾掉就行。")
    tr = [{"tool": "create_todo", "args": {"count": len(made)}, "ok": True,
           "summary": f"从上一份计划里记下 {len(made)} 条待办"}]
    return True, "\n".join(lines), tr


# **课表统计类**问句，一律本地算。
#
# 统计的答案只能出自代码。若交给模型，三类问句各错一次，而且都错得不像错：
# 把「5 条课程记录」读成「每天 5 门课」；把跨两周的日期说成「本周」；
# 把周三的课说成「今天」。数字看着具体、语气照样笃定，用户不会去核。
#
# 这类问题的共同点：**答案是从课表里数出来的一个数**。能数的就自己数。
_STAT_Q = re.compile(
    r"哪(?:一)?天?.{0,4}(?:课最多|最多课|课最少|最少课|最忙|最闲|最清闲)"
    r"|(?:课|课程).{0,2}(?:最多|最少)"
    r"|几(?:天|个)(?:早八|早课)|(?:早八|早课).{0,3}(?:几天|几个|哪天)"
    r"|(?:一周|每周|这周|本周).{0,4}(?:上几天|几天课|有几天)"
    r"|(?:最早|最晚)的?(?:一节|那节)?课"
    r"|(?:明天|后天).{0,4}要不要早起"
)
_EARLY_MIN = 8 * 60 + 30          # 「早八」= 08:30 之前开始（第一节 08:10）


def _timetable_stat(goal: str, courses: list, today):
    """「哪天课最多 / 几天早八 / 一周上几天 / 最早最晚的课」本地算。

    Returns:
        (text, trace)；不是统计类问句时返回 None。

    统计窗口固定用**本周一到周日**（`whole_week`）。用"今天起 7 天"会让
      同一个问题在周一和周六得到不同答案（滚动窗口里周几会出现两次或一次），
      而"这周课表什么节奏"本来就是个每周重复的事实。
    """
    g = goal or ""
    if not _STAT_Q.search(g):
        return None
    named = [c for c in courses if (c.get("name") or "").strip()]
    mon = today - timedelta(days=today.weekday())
    days = [mon + timedelta(days=i) for i in range(7)]
    tr = [{"tool": "get_timetable",
           "args": {"date_from": days[0].isoformat(), "date_to": days[-1].isoformat()},
           "ok": True, "summary": f"读到 {len(named)} 条课程/活动"}]

    # 「明天要不要早起」看的是**明天**，不是本周节奏 —— 单独处理
    if re.search(r"要不要早起", g):
        d = today + timedelta(days=(2 if "后天" in g else 1))
        hits = sorted([c for c in named if _course_on_date(c, d)],
                      key=lambda x: str(x.get("start") or ""))
        lab = f"{d.strftime('%m-%d')}（周{_WD_CN[d.weekday()]}）"
        if not hits:
            return f"{lab} 没课，不用早起。", tr
        first = hits[0]
        m = _hm_to_min(first.get("start"))
        if m is not None and m <= _EARLY_MIN:
            return (f"要。{lab} 第一节是 {first.get('start', '')} 的"
                    f"{first.get('name', '')}"
                    + (f"（{first['location']}）" if first.get("location") else "")
                    + "，得赶早八。"), tr
        return (f"不用赶早八。{lab} 第一节是 {first.get('start', '')} 的"
                f"{first.get('name', '')}。"), tr

    if not named:
        return ("你的时间表还是空的，算不出来 —— 去「时间表」页"
                "导入一下，我再帮你数。"), tr

    per = [(d, sorted([c for c in named if _course_on_date(c, d)],
                      key=lambda x: str(x.get("start") or ""))) for d in days]
    total = sum(len(h) for _, h in per)

    # ① 最早 / 最晚的那节课
    if re.search(r"(?:最早|最晚)的?(?:一节|那节)?课", g):
        flat = [(d, c) for d, h in per for c in h]
        if not flat:
            return "这周没有课。", tr
        want_early = "最早" in g
        want_late = "最晚" in g
        first = min(flat, key=lambda dc: str(dc[1].get("start") or "99:99"))
        last = max(flat, key=lambda dc: str(dc[1].get("end") or ""))
        # 只问一个就只答一个 —— 问"最晚几点下课"，前面先摆一句最早的，
        # 用户得自己跳过去找那个答案
        if want_early and not want_late:
            return (f"最早的是周{_WD_CN[first[0].weekday()]} "
                    f"{first[1].get('start', '')} 的{first[1].get('name', '')}。"), tr
        if want_late and not want_early:
            return (f"最晚的是周{_WD_CN[last[0].weekday()]} "
                    f"{last[1].get('start', '')}-{last[1].get('end', '')} 的"
                    f"{last[1].get('name', '')}，{last[1].get('end', '')} 下课。"), tr
        return (f"最早的是周{_WD_CN[first[0].weekday()]} "
                f"{first[1].get('start', '')} 的{first[1].get('name', '')}；"
                f"最晚的是周{_WD_CN[last[0].weekday()]} "
                f"{last[1].get('start', '')}-{last[1].get('end', '')} 的"
                f"{last[1].get('name', '')}。"), tr

    # ② 早八：08:30 之前开始的课
    if re.search(r"早八|早课", g):
        early = [(d, h[0]) for d, h in per
                 if h and (_hm_to_min(h[0].get("start")) or 9999) <= _EARLY_MIN]
        if not early:
            return "这周没有早八，最早的一节也在 08:30 之后。", tr
        detail = "、".join(f"周{_WD_CN[d.weekday()]} {c.get('start', '')} {c.get('name', '')}"
                          for d, c in early)
        return (f"早八有 {len({d.weekday() for d, _ in early})} 天：{detail}。"), tr

    # ③ 一周上几天课
    if re.search(r"上几天|几天课|有几天", g):
        busy = [d for d, h in per if h]
        if not busy:
            return "这周一天课都没有。", tr
        return (f"这周有 {len(busy)} 天要上课（"
                + "、".join(f"周{_WD_CN[d.weekday()]}" for d in busy)
                + f"），一共 {total} 节。"), tr

    # ④ 哪天课最多 / 最少
    counts = [(d, len(h)) for d, h in per]
    mx = max(c for _, c in counts)
    if mx == 0:
        return "这周每天都没课。", tr
    free = [d for d, c in counts if c == 0]
    head = ("这周的课表：" +
            "、".join(f"周{_WD_CN[d.weekday()]} {c} 节" for d, c in counts if c)
            + "。")

    # 「哪天课最少」问的是**最空的那天**，不是"最多"。把两个说法
    #   一起答成"最多的是周一、周三" —— 问最少却答最多，比不答更糟。
    if re.search(r"课最少|最少课|最闲|最清闲", g) and not re.search(r"课最多|最多课|最忙", g):
        if free:
            return (head + "最少的是没课的那几天："
                    + "、".join(f"周{_WD_CN[d.weekday()]}" for d in free)
                    + "（0 节）。"), tr
        mn = min(c for _, c in counts)
        lows = [d for d, c in counts if c == mn]
        return (head + "最少的是 " + "、".join(f"周{_WD_CN[d.weekday()]}" for d in lows)
                + f"（{mn} 节）。"), tr

    tops = [d for d, c in counts if c == mx]
    txt = head + ("课最多的是 " + "、".join(f"周{_WD_CN[d.weekday()]}" for d in tops)
                  + f"（{mx} 节）。")
    if free:
        txt += ("没课的是 " + "、".join(f"周{_WD_CN[d.weekday()]}" for d in free) + "。")
    return txt, tr


# 食堂问答：除了「有几家」，学生更常问「有没有麻辣烫」「想喝奶茶去哪」。
# 下面这张表是**问法 → 档口名/品类里的词**的映射：
# 左边是学生会说的词（含口语），右边是 `canteens.json` 里真出现过的写法。
# 右边只写 name / signature 里真有的词。没采集的东西（清真、素食、
#    价格、营业时间、排队情况）一个都不往下加 —— 加了就能"答得出来"，
#    而答的是编的。
_CANTEEN_ASKS = (
    (("麻辣烫",), ("麻辣烫",)),
    (("香锅",), ("香锅",)),
    (("汉堡",), ("汉堡",)),
    (("炸鸡", "鸡腿", "鸡排"), ("炸鸡", "鸡腿", "鸡排")),
    (("烧腊", "叉烧", "烤鸭", "卤味", "卤肉"), ("烧腊", "叉烧", "烤鸭", "卤")),
    # 「来碗粉」里只有一个「粉」字，而档口名里写的是「米粉 / 汤粉」。
    # 不收「粉」的话这句会退回"有几家食堂"—— 学生问的是具体一碗粉。
    (("米线", "米粉", "汤粉", "肠粉", "螺蛳粉", "嗦粉", "粉"), ("米线", "粉")),
    (("饺子", "水饺", "锅贴"), ("饺",)),
    (("包子", "馒头", "早餐", "早点", "粥"), ("包", "早餐", "粥", "馒头")),
    (("火锅", "冒菜", "串串"), ("火锅", "冒菜")),
    (("拌饭", "韩式", "石锅"), ("拌饭", "韩式", "石锅")),
    (("泰式", "东南亚", "咖喱"), ("泰式", "咖喱")),
    (("瓦罐", "汤"), ("瓦罐", "汤")),
    (("小炒", "炒菜", "盖饭", "套餐", "自选", "快餐"), ("炒", "套餐", "自选", "快餐", "盖")),
    (("木桶饭", "煲仔饭", "烧鹅饭", "盖浇饭"), ("饭",)),
    # 奶茶/咖啡这一类只找**饮品档**；「饮料」宽一档（糖巢那种零食店也卖饮料）。
    # 合成一条会让「推荐一家奶茶店」随机到糖巢省钱超市 —— 它不是奶茶店。
    (("奶茶", "咖啡", "果茶", "果汁", "奶昔"),
     ("饮品", "奶茶", "咖啡", "果茶", "果汁")),
    (("饮料", "喝的", "饮品"), ("饮品", "饮料")),
    # 「水果店 / 零食店」也是学生真会问的：水果超人卖水果、糖巢卖零食饮料，
    # 这两家都不是"吃饭的档口"，但被问到时必须能找出来。
    (("水果", "果切"), ("水果",)),
    # 「零食店」指糖巢这类（零食·饮料），跟「小吃」（沙县小吃这类档口）不是一回事，
    # 合成一组会让「随机推荐一家零食店」给出沙县小吃。
    (("零食", "薯片", "辣条", "鸭脖", "瓜子"), ("零食",)),
    (("小吃", "点心"), ("小吃",)),
    (("面包", "蛋糕", "甜点", "甜品"), ("面包", "蛋糕", "甜")),
    (("烧烤", "烤串"), ("烧烤", "烤串")),
    # 「面」比上面几条都宽（「面包」里也有它），所以放最后；
    # 命中冲突时由 `_canteen_ask_terms()` 只留更具体的那条。
    (("面", "面条", "拉面", "拌面", "汤面"), ("面",)),
)

# 只能答"没采集"的三类：营业时间 / 价位 / 实时人流。
# 这三样的答案都不在库里，硬答就是编 —— 学生按编的时间去会白跑。
# 「随便挑一家 / 你帮我选 / 换一家」——这类请求要的是**一个具体的店**，
# 不是五家清单。挑的是库里真实存在的档口，只是选择由随机决定；
# 回话里必须说明"是随机挑的"，否则会被当成推荐或评价。
_CANTEEN_PICK_Q = re.compile(
    r"随便|随机|你(?:帮)?(?:我)?(?:选|挑|定)|帮我(?:选|挑|定)|看着办|"
    r"换一家|换一个|换家|再来一个|再挑一个|"
    # 「喝点什么」是让系统给一个选择，不是让系统报五家清单
    r"喝点什么|喝什么|想喝点什么"
)

# 「再换一个」：这一句隐含"不要刚才那个"。单看句子取不到上文，
# 所以调用方会把上一轮回答一起传进来（`avoid`）。
_CANTEEN_AGAIN_Q = re.compile(r"换一家|换一个|换家|再来一个|再挑一个")

_CANTEEN_HOURS_Q = re.compile(r"几点|开门|关门|营业|营业时间|开到|打烊|多晚|什么时候开")
_CANTEEN_PRICE_Q = re.compile(r"多少钱|贵不贵|贵吗|便宜|人均|价格|价位|消费|一顿")
_CANTEEN_CROWD_Q = re.compile(r"人多|人少|排队|挤不挤|要等多久|等多久")
# 营养 / 卫生也没有采集。学生真会问（「麻辣烫热量高吗」「那家干净吗」），
# 这两类**不能拿档口清单糊过去**：清单里有名字，但没有一个数字是真的。
_CANTEEN_NUTRI_Q = re.compile(r"热量|卡路里|多少卡|营养|蛋白|脂肪|碳水|减肥|减脂|长胖")
_CANTEEN_HYGIENE_Q = re.compile(r"卫生|干净吗|食品安全|吃坏肚子")


def _stall_hay(s) -> str:
    """档口用于匹配的一段文字：名字 + 品类（signature 就是门头上写的主营）。"""
    return f"{s.name or ''} {s.signature or ''}"


# 「随便吃点」时不该出现的档口：超市/零食/水果/饮品都不是一顿饭。
# 只在**没有点名品类**时用；问了「零食店」「水果店」「奶茶」就该给它们。
_MEAL_SKIP = ("超市", "零食", "水果", "饮品", "便利店")


def _is_meal_stall(s) -> bool:
    """这个档口能不能当一顿饭（挑选"随便吃点"时用）。"""
    hay = _stall_hay(s)
    return not any(k in hay for k in _MEAL_SKIP)


# 「中午随便吃点」的时候，包子/豆浆/油条这类早餐档不该进池子 ——
# 学生原文：「如果在中午晚上问这个，推荐了包子店，怎么可能吃」。
# 判据只看**门头上写的**品类，不猜营业时间（那个没采集，猜就是编）。
_BREAKFAST_STALL = re.compile(r"早餐|早点|包子|馒头|豆浆|油条|粥|煎饼|烧麦|肠粉|蒸饺")
_ASK_BREAKFAST = re.compile(r"早餐|早饭|早点|早上(?:吃|来)")
_ASK_LUNCH = re.compile(r"午饭|午餐|中午")
_ASK_DINNER = re.compile(r"晚饭|晚餐|晚上|夜宵|宵夜")
# 这句是不是在问**某一顿**（而不是「这家有什么」）。
# 只收明确的顿次词与「吃什么/吃啥」；光一个「吃」不算 ——
#    「东区餐厅有什么吃的」要的是完整清单，不该被当前钟点裁成"午饭档口"。
_MEAL_ASK_Q = re.compile(
    r"早餐|早饭|早点|午饭|午餐|中午|晚饭|晚餐|晚上|夜宵|宵夜|"
    r"吃点什么|吃点啥|吃什么|吃啥|随便吃"
)
_PERIOD_WORD = {"breakfast": "早饭", "lunch": "午饭", "dinner": "晚饭", "late": "夜宵"}


def _meal_period(goal: str = "", now=None) -> str:
    """这一问属于哪一顿：`breakfast` / `lunch` / `dinner` / `late`，说不清给空串。

    先看需求原文（「早餐吃什么」「中午吃啥」），原文没提才按**当前钟点**推：
      05:00–09:59 早餐；10:00–14:59 午餐；15:00–20:59 晚餐；21:00–04:59 夜宵。
    凌晨三点这种"说不清是哪顿"的时刻返回空串 —— 不做任何过滤，别自作聪明。

    Args:
        now: 便于测试注入的"当前时间"（默认取系统时间）。
    """
    g = goal or ""
    if _ASK_BREAKFAST.search(g):
        return "breakfast"
    # 「夜宵」要单独判：它和「晚饭」一样排掉早餐档，但回答里得说「夜宵」，
    #   说成「晚饭能吃的档口」会让人以为答错了时间。
    if re.search(r"夜宵|宵夜", g):
        return "late"
    if _ASK_LUNCH.search(g):
        return "lunch"
    if _ASK_DINNER.search(g):
        return "dinner"
    t = now or datetime.now()
    h = t.hour
    if 5 <= h < 10:
        return "breakfast"
    if 10 <= h < 15:
        return "lunch"
    if 15 <= h < 21:
        return "dinner"
    if h >= 21 or h < 5:
        return "late"
    return ""


def _stall_fits_period(s, period: str) -> bool:
    """这个档口在这一顿里合不合适。

    · 早餐：只留早餐档（正餐档早上多半没开）；
    · 午餐 / 晚餐 / 夜宵：把早餐档排掉（包子店当午饭就是答非所问）。
    """
    if not period:
        return True
    is_breakfast = bool(_BREAKFAST_STALL.search(_stall_hay(s)))
    return is_breakfast if period == "breakfast" else not is_breakfast


def _stall_label(s) -> str:
    """档口一行字：`名字（门头品类）`。

    有的品类自带括号（「拉面（清真）」），直接套会变成「兰州拉面（拉面（清真））」。
       这里把内层括号换成间隔号，读起来是「兰州拉面（拉面·清真）」，意思不丢。
    """
    sig = str(s.signature or "").strip().replace("（", "·").replace("）", "")
    sig = sig.strip("· ")
    nm = str(s.name or "").strip()
    return f"{nm}（{sig}）" if sig else nm


# 回话里只留名词：「来碗粉」→「粉」、「想吃面」→「面」。
_LABEL_STRIP = re.compile(r"^(?:我想|想吃|想喝|来一碗|来一份|来碗|来份|来杯|吃|喝)")


def _canteen_ask_terms(goal: str) -> list:
    """问句里在找什么吃的 → `[(回话里用的词, 要在档口名/品类里找的词), …]`。

    回话里用**学生自己的说法**：用户问「拉面」就答「拉面」，不能答成「面」；
    问「咖啡」不能答成「奶茶」。所以 label 取**这一组里真正出现的最长那个词**
    （最长 = 最具体），而不是固定取 `asks[0]`。

    一条问句容易同时命中两条规则，因为词表里有包含关系：
      「面包」里含「面」→ 面包组 + 面组；「汤面」里含「汤」→ 瓦罐组 + 面组。
       同时报两个会把回话写成「做「面包、面」的档口」—— 学生只问了一样东西。
       处理：短的那个词被更长的命中词包含时，丢掉短的那条规则。
    """
    g = goal or ""
    hits: list = []          # [(命中的原词, 回话用的词, 查找词)]
    for asks, toks in _CANTEEN_ASKS:
        words = [a for a in asks if a in g]
        if not words:
            continue
        word = max(words, key=len)
        label = _LABEL_STRIP.sub("", word) or word
        hits.append((word, label, toks))

    out: list = []
    for i, (word, label, toks) in enumerate(hits):
        # 自己这个词被另一个更长的命中词包含 -> 这一条是更宽泛的重复命中
        if any(j != i and len(other) > len(word) and word in other
               for j, (other, _, _) in enumerate(hits)):
            continue
        if any(label == done for done, _ in out):
            continue
        out.append((label, toks))
    return out


def _canteen_hit(s, terms) -> bool:
    """这个档口算不算命中：任一组同义词出现在名字或品类里。"""
    if not terms:
        return True
    hay = _stall_hay(s)
    return any(t in hay for _, toks in terms for t in toks)


def _canteen_lines(canteens, terms, cap: int = 8, period: str = "",
                   meal_only: bool = False) -> list:
    """把「食堂 + 档口」按楼层排成几行。`cap` 控每层最多列几个，其余折成「等 N 个」。

    Args:
        period: 只要这一顿能吃的（`breakfast` / `lunch` / `dinner` / `late`）；
            空串不过滤。按门头品类判，不猜营业时间。
        meal_only: 再排掉超市/饮品这类不能当一顿饭的档口（问「午饭吃什么」时用）。

    东区餐厅一家 36 个档口、6 楼单层 11 个：一行全铺出来在气泡里要翻三屏，
       而这页能点开的清单就在「食堂」页。所以每层留 8 个，够认出风格就行。
    """
    lines = []
    for c in canteens:
        stalls = sorted([s for s in (c.stalls or [])
                         if _canteen_hit(s, terms)
                         and (not period or _stall_fits_period(s, period))
                         and (not meal_only or _is_meal_stall(s))],
                        key=lambda s: (s.floor or 1, s.order_no or 0, str(s.name or "")))
        if not stalls:
            continue
        by_floor: dict = {}
        for s in stalls:
            by_floor.setdefault(s.floor or 1, []).append(s)
        multi = len(by_floor) > 1 or (c.floors or 1) > 1
        for fl in sorted(by_floor):
            group = by_floor[fl]
            shown = group[:cap]
            txt = "、".join(_stall_label(s) for s in shown)
            if len(group) > len(shown):
                txt += f" 等 {len(group)} 个"
            lines.append(f"· {c.name}" + (f" {fl} 楼：" if multi else "：") + txt)
    return lines


def _canteen_reply(db, goal: str = "", avoid: str = "",
                   prev_goal: str = "", now=None) -> str:
    """食堂问题：分四种问法给四种答案，全部**不调模型**。

    ① 「东区餐厅有什么档口」——按楼层列出这一家的档口与品类；
       「创四小镇早饭吃什么」——只列这一家**这一顿**能吃的档口（按门头品类判），
       这家没有就如实说，并指到有这一顿的食堂 —— 早上八点递一份麻辣烫清单是答非所问；
    ② 「有没有麻辣烫 / 想喝奶茶」——按品类在全库找，报"哪家几楼"；
    ③ 「东区有没有麻辣烫」——先在这一家里找，没有就指到有的那家；
    ④ 「食堂几点开门 / 一顿多少钱」——如实说没采集，**不报清单**（报了也是答非所问）。

    Args:
        avoid: 上一轮的回答。`goal` 是「换一家」时，用它把刚挑过的那家排掉 ——
            否则随机可能又挑回同一家，用户会以为坏了。
        prev_goal: 上一轮用户说的话。「换一家」本身不含食堂、品类、吃/喝，
            不接上这一句就会从全库随便挑 —— 问的是"再换一家奶茶店"，
            可能换个卖馄饨的回来。

    为什么不交给模型：档口名、楼层、品类都是确定数据，模板化 0 延迟、
      也不会编。检索语料里虽然也有一份《食堂与档口一览》，但那条路要过
      embedding + 模型，慢且可能改写名字。

    价位、营业时间、实时人流都没有采集（见 canteens.json 的 `_stall_fields`），
       问到这三样就直说没有，不写「人均 15」「6:30 开门」这种查不出错的假数据。
    """
    from models.orm import Canteen

    rows = db.query(Canteen).order_by(Canteen.order_no, Canteen.id).all()
    if not rows:
        return ("食堂的档口信息我这边还没有同步，先看「食堂」页 —— "
                "那里有各餐厅的档口与实拍。")

    g = goal or ""
    again = bool(_CANTEEN_AGAIN_Q.search(g))
    # 追问「换一家」时，食堂名、品类、吃/喝都在上一句里，拼起来才解析得全。
    # 「几点/多少钱」仍只看本句：那是对上一轮的纠正，不该被旧问题带回去。
    scope = f"{g} {prev_goal}".strip() if (again and prev_goal) else g

    # 点名了某一家？用 name / 简称 / key 三种写法都认（「东区」「dongqu」也行）。
    # 放在随机挑店之前：不然「东区随便挑一家」会挑到别家去。
    hit = None
    for c in rows:
        for key in (c.name, c.short, c.key):
            k = str(key or "").strip()
            if k and k in scope:
                hit = c
                break
        if hit:
            break

    # ③ 只能答"没采集"的三类：先说没有，再给一条能走的路。
    if (_CANTEEN_HOURS_Q.search(g) or _CANTEEN_PRICE_Q.search(g)
            or _CANTEEN_CROWD_Q.search(g) or _CANTEEN_NUTRI_Q.search(g)
            or _CANTEEN_HYGIENE_Q.search(g)):
        what = []
        if _CANTEEN_HOURS_Q.search(g):
            what.append("营业时间")
        if _CANTEEN_PRICE_Q.search(g):
            what.append("价位")
        if _CANTEEN_CROWD_Q.search(g):
            what.append("实时人流")
        if _CANTEEN_NUTRI_Q.search(g):
            what.append("热量与营养")
        if _CANTEEN_HYGIENE_Q.search(g):
            what.append("卫生情况")
        return R.canteen_missing(what)

    # ② 「随便给我选一家」：从**真实档口**里随机挑一个，并说清是随机挑的。
    #    放在品类解析之前：既没点名、也没点品类时，挑一家比报五家清单更贴近请求。
    if _CANTEEN_PICK_Q.search(g):
        pool = []
        for c in (rows if hit is None else [hit]):
            for s in (c.stalls or []):
                pool.append((c, s))
        if not pool:
            return "档口数据还没同步，先看「食堂」页 —— 那里有各家的档口与实拍。"

        terms = _canteen_ask_terms(scope)
        if terms:
            # 点名了品类（水果店 / 零食店 / 奶茶）：就在这一类里挑，
            # 哪怕它是超市或饮品档 —— 学生问的就是那个。
            pool = [(c, s) for (c, s) in pool if _canteen_hit(s, terms)]
            if not pool:
                return (f"档口里没查到「{'、'.join(l for l, _ in terms)}」—— "
                        f"是按档口名字和门头品类查的，没写品类的档口查不出来。\n"
                        f"学校有 {len(rows)} 个食堂，可以问「东区餐厅有什么」按楼层看全部档口。")
        else:
            # 没点品类：先按"吃 / 喝"分。
            #   · 只说吃 → 排除超市/零食/水果/饮品（「随便吃点」不该给糖巢或蜜雪）；
            #   · 只说喝 → 只在饮品/饮料档里挑（否则「随便喝点什么」会给馄饨）。
            _eat = re.search(r"吃|饭|早餐|午饭|晚饭|夜宵", scope)
            _drink = re.search(r"喝|奶茶|饮品|饮料|咖啡|果汁|果茶", scope)
            if _eat and not _drink:
                pool = [(c, s) for (c, s) in pool if _is_meal_stall(s)]
            elif _drink and not _eat:
                drinks = [(c, s) for (c, s) in pool
                          if re.search(r"饮品|饮料", f"{s.signature or ''}")]
                if drinks:
                    pool = drinks

        # 按这一顿收窄：中午/晚上抽到「包子·早餐」等于答非所问。
        #   只在**没点名品类**时做（点了「包子」「早餐」就该给早餐档）。
        #   收窄后池子空了就保持原样 —— 优先给一个不完美的建议，也不能说"没得吃"。
        period = _meal_period(scope, now)
        if period and not terms:
            fits = [(c, s) for (c, s) in pool if _stall_fits_period(s, period)]
            if period != "breakfast":
                # 正餐/夜宵还要像「一顿饭」：22:30 递一杯奶茶当晚饭也是答非所问。
                meal = [(c, s) for (c, s) in fits if _is_meal_stall(s)]
                if meal:
                    fits = meal
            if fits:
                pool = fits

        # 「换一家」：把上一轮挑过的那家从池子里排掉。
        # 只按**档口名**排：上一轮回答里还带着食堂名与楼层，按整句匹配会把
        #    同一食堂的其他档口也一起排掉 —— 学生要换的是那一家档口。
        had_prev = False
        switched = False
        if again and avoid:
            names = {str(s.name or "").strip() for _, s in pool
                     if s.name and str(s.name) in avoid}
            rest = [(c, s) for (c, s) in pool
                    if not (s.name and str(s.name) in names)]
            had_prev = bool(names)
            if names and rest and len(rest) < len(pool):
                pool = rest
                switched = True

        c, s = random.choice(pool)
        floor = f"{s.floor} 楼" if (c.floors or 1) > 1 else ""
        where = f"{c.name} {floor}".strip()
        one_left = len(pool) == 1
        # 换不出来时要说清是"本来只有一家"还是"上一条把几家都说了" ——
        # 两种情况都回"只有一家"，在第二种情况下是假话。
        if again and had_prev and not switched:
            if one_left:
                return (f"这一类我这边只有 **{where} · {_stall_label(s)}** 一家，换不了别的。\n"
                        f"想换口味可以说「有没有麻辣烫」这种，我按品类再找。")
            return ("刚才说的那几家之外，我这边没有别的了。\n"
                    "想换口味可以说「有没有麻辣烫」这种，我按品类再找。")
        tail = "（随机挑的，不代表它更好吃；想吃别的说「换一家」就行。）"
        head = "换一个：" if switched else "那就 "
        return (f"{head}**{where} · {_stall_label(s)}** 吧。\n"
                f"不合口味就说「换一家」，我再挑一个；"
                f"想看这一层还有什么，问「{c.name}有什么」就行。\n"
                f"{tail}")

    terms = _canteen_ask_terms(g)

    # 「想吃点什么」这种泛问：词能匹配上大半个库，等于没问 —— 按清单答。
    total = sum(len(c.stalls or []) for c in rows)
    if terms and total:
        wide = sum(1 for c in rows for s in (c.stalls or []) if _canteen_hit(s, terms))
        if wide > total * 0.6:
            terms = []
    want = "、".join(label for label, _ in terms)       # 回话里只出现学生说的词

    # ① 点名了某一家（「东区餐厅有什么」「创四小镇有什么吃」）→ 这一家的档口。
    if hit is not None:
        if terms:
            lines = _canteen_lines([hit], terms)
            if lines:
                return (f"{hit.name}做「{want}」的档口：\n" + "\n".join(lines)
                        + "\n（价位与营业时间没有采集，以门头标价和现场为准；"
                          "完整清单与实拍在「食堂」页。）")
            # 这一家没有，但别家可能有 —— 指过去比只说"没有"有用
            else_lines = _canteen_lines([c for c in rows if c is not hit], terms, cap=5)
            if else_lines:
                return (f"{hit.name}的档口里没有「{want}」。\n"
                        f"别家有：\n" + "\n".join(else_lines)
                        + "\n（按档口门头上的主营品类查的；没写品类的档口可能漏掉。）")
            return (f"{hit.name}的档口里没查到「{want}」—— "
                    f"是按档口名字和门头品类查的，没写品类的档口查不出来。\n"
                    f"完整档口清单在「食堂」页，可以按名字翻一眼。")

        # 点名某家 + 问**某一顿**（「创四小镇早饭吃什么」）：只列这一顿能吃的。
        #   不按用餐时段筛，会把 10 个档口全铺出来 —— 早上八点给一份麻辣烫清单。
        #   门头上真没有这一顿的档口时，如实说，并指到有的食堂去。
        period = _meal_period(g, now) if _MEAL_ASK_Q.search(g) else ""
        if period:
            meal_only = period != "breakfast"
            body = "\n".join(_canteen_lines([hit], [], period=period,
                                            meal_only=meal_only))
            word = _PERIOD_WORD.get(period, "这个点")
            if body:
                return (f"{hit.name}{word}能吃的档口：\n{body}\n"
                        f"（按门头品类筛的，没写品类的档口可能漏掉；"
                        f"价位与营业时间没有采集，以现场为准。）")
            others = []
            for c in rows:
                if c is hit:
                    continue
                n = len([s for s in (c.stalls or [])
                         if _stall_fits_period(s, period)
                         and (not meal_only or _is_meal_stall(s))])
                if n:
                    others.append(f"{c.name}（{n} 个）")
            if others:
                return (f"{hit.name}的档口门头上没有写{word}能吃的 —— "
                        f"我只按门头品类判，不猜营业时间。\n"
                        f"有{word}档口的是：{'、'.join(others[:3])}。\n"
                        f"想看这几家具体卖什么，问「东区餐厅有什么」这种。")
            return (f"{hit.name}的档口门头上没有写{word}能吃的，别的食堂也没查到 —— "
                    f"这个点的实际情况以现场为准。")

        stalls = sorted(hit.stalls or [],
                        key=lambda s: (s.floor or 1, s.order_no or 0, str(s.name or "")))
        if not stalls:
            return (f"{hit.name}的档口这边还没录入。先看「食堂」页 —— "
                    f"那一页有各家的档口与实拍。")
        body = "\n".join(_canteen_lines([hit], []))
        return (f"{hit.name}有 {len(stalls)} 个档口：\n{body}\n"
                f"（价位与营业时间没有采集，以门头标价和现场为准；"
                f"完整清单与实拍在「食堂」页，要去就在「校园地图」里搜「{hit.name}」。）")

    # ② 按品类找：报「哪家、几楼、叫什么」。
    if terms:
        lines = _canteen_lines(rows, terms, cap=3)
        if lines:
            return (f"做「{want}」的档口：\n" + "\n".join(lines)
                    + "\n（按档口名字和门头品类查的；价位与营业时间没有采集，"
                      "实拍在「食堂」页。）")
        return (f"档口里没查到「{want}」—— 是按档口名字和门头品类查的，"
                f"没写品类的档口查不出来。\n"
                f"学校有 {len(rows)} 个食堂，可以问「东区餐厅有什么」按楼层看全部档口，"
                f"或直接在「食堂」页翻实拍。")

    # ④ 没点名、也没点品类：报清单，并给每家几个代表档口。
    # 「北区呢」这类追问：食堂里没有以南北区命名的一家。直接报五家清单
    #   不解释，用户会以为北区也有、只是没列出来 —— 先把这句话说在前面。
    _regm = re.search(r"北区|南区", scope)
    _lead = (f"食堂里没有叫「{_regm.group(0)}」的这一家，"
             f"下面这 {len(rows)} 个是全部。\n" if (_regm and not hit) else "")
    parts = []
    for c in rows:
        nm = str(c.name or c.short or "").strip()
        if not nm:
            continue
        n = len(c.stalls or [])
        # 代表品类：按楼层顺序取前 3 个不重复的 signature（门头上写的主营）
        sigs: list = []
        for s in sorted(c.stalls or [],
                        key=lambda s: (s.floor or 1, s.order_no or 0, str(s.name or ""))):
            sg = str(s.signature or "").strip()
            if sg and sg not in sigs:
                sigs.append(sg)
            if len(sigs) >= 3:
                break
        tail = f"，{n} 个档口" + (f"：{'、'.join(sigs)} 等" if sigs else "")
        parts.append(f"· {nm}（{c.floors} 层）" + tail if (c.floors or 0) > 1
                     else f"· {nm}" + tail)
    return (_lead + f"学校有 {len(parts)} 个吃饭的地方：\n" + "\n".join(parts)
            + "\n想知道某一家的全部档口，问「东区餐厅有什么」；"
              "按品类找，问「有没有麻辣烫」这种就行。\n"
              f"（价位与营业时间没有采集，到现场看标价；实拍在「食堂」页。）")


# 「第二节在哪上」问的是**第几节那个时段**，不是某门课。
#
# 例：「我明天有几节课」→「第二节在哪上」，答的是
#   「你这学期的课表里没有「第二节在哪上」这门课」—— 把整句当成了课名。
#   时段题要的是：那天第 N 节是什么课；没课就说没课（顺带把当天有的课列出来）。
# 正则定义在 services/study_agent.py（`quick_kind` 要用同一份判据决定
#   走不走课表路），这里 import 过来，不再各自写一份 —— 两处各写一份时，
#   改了一处另一处会静默失效，而失效的样子是「清单里的示例句答不出来」。
#   （见文件上方 from services.study_agent import 那一段）


def _period_reply(db, courses: list, goal: str, prev_goal: str, today):
    """「第 N 节是哪门课 / 在哪上」——本地算，返回 (text, trace) 或 None。"""
    m = _CLASS_PERIOD_Q.search(goal or "")
    if not m:
        return None
    slots = (db.query(TimeSlot)
             .filter(TimeSlot.period_type == "class")
             .order_by(TimeSlot.order_no).all())
    if not slots:
        return None
    # 哪一天：上一轮说了就沿用（「明天有几节课」→「第二节在哪上」），否则今天
    day = today
    src = prev_goal or ""
    rng = parse_date_range(src, today, allow_past=True) if src else None
    if rng:
        day = rng[0]
    elif _DAY_WORDS.search(goal or ""):
        rng = parse_date_range(goal, today, allow_past=True)
        if rng:
            day = rng[0]
    named = [c for c in courses if (c.get("name") or "").strip()]
    tag = f"{day.strftime('%m-%d')}（周{_WD_CN[day.weekday()]}）"
    tr = [{"tool": "get_timetable",
           "args": {"date_from": day.isoformat(), "date_to": day.isoformat()},
           "ok": True, "summary": f"读到 {len(named)} 条课程/活动"}]

    # 「第几节」= 用户自己也不知道是第几节，要的是**这一天各节分别上什么**。
    #   只认「第 N 节」时，`_cn_to_int("几")` 会抛异常，函数返回 None，
    #     句子落回 course 的默认分支，被当成课名去查课表，答
    #     「课表里没有『下周三第几节、在哪』这门课」。
    #     而这句正是功能清单里给人照抄的示例。
    if "几" in m.group(1):
        on_day = sorted([c for c in named if _course_on_date(c, day)],
                        key=lambda x: str(x.get("start") or ""))
        if not on_day:
            return (f"{tag}没有课。", tr)
        rows = []
        for c in on_day:
            no = next((i + 1 for i, s in enumerate(slots)
                       if str(s.start_time)[:5] == str(c.get("start") or "")[:5]), None)
            head = f"第{no}节 " if no else ""
            place = f"，{c['location']}" if c.get("location") else ""
            rows.append(f"· {head}{str(c.get('start') or '')[:5]}-"
                        f"{str(c.get('end') or '')[:5]} {c.get('name', '')}{place}")
        return (f"{tag}一共 {len(on_day)} 节：\n" + "\n".join(rows)), tr

    try:
        n = _cn_to_int(m.group(1))
    except Exception:                            # noqa: BLE001
        return None
    if not (1 <= n <= len(slots)):
        return None
    slot = slots[n - 1]
    on_day = [c for c in named if _course_on_date(c, day)
              and str(c.get("start") or "")[:5] == str(slot.start_time)[:5]]
    span = f"{str(slot.start_time)[:5]}-{str(slot.end_time)[:5]}"
    if on_day:
        c = on_day[0]
        place = f"，{c['location']}" if c.get("location") else "，课表里没填教室"
        return (f"{tag}第{n}节（{span}）是 {c.get('name', '')}{place}。"), tr
    # 没课也要说清楚，并给当天实际有什么 —— 否则用户会以为查漏了
    others = sorted([c for c in named if _course_on_date(c, day)],
                    key=lambda x: str(x.get("start") or ""))
    tail = ""
    if others:
        tail = ("\n那天有：" + "、".join(
            f"{str(c.get('start') or '')[:5]} {c.get('name', '')}"
            f"（第{next((i + 1 for i, s in enumerate(slots) if str(s.start_time)[:5] == str(c.get('start') or '')[:5]), '?')}节）"
            for c in others) + "。")
    else:
        tail = "\n那天一门课都没有。"
    return (f"{tag}第{n}节（{span}）没有课。{tail}"), tr


async def _quick_reply(kind: str, goal: str, db, user, courses: list,
                       avoid: str = "", prev_goal: str = ""):
    """第六类路：只跑一个工具（`campus`/`clock`/`todo` 连工具都不跑），模板化回答。
    **不调模型**。

    Args:
        avoid: 上一轮回答（只给「换一家」这类需要接上文的模板用）。
        prev_goal: 上一轮用户的话，同上。

    从竞赛树同步。发现的两条错都在这一类：
      「今天天气怎么样」→ 调了 get_weather + get_timetable + find_free_slots；
      「博文楼在哪」 → 一个是正确工具都没调，最后交出一份作息计划。
      根因是这几句连五条路都不匹配，只能落 plan，而 plan 的入口就是
      「先把课表和空档查一遍」。所以问路也被当成要排计划。

    为什么不靠提示词：把「寒暄别调工具」写进 system prompt 没有效果
      （多余调用率 100% → 100%）。在代码层判出来、只跑一个工具才具备确定性。
    """
    if kind == "campus":
        return PlanResponse(plan=quick_answer("campus", {}), trace=[])
    # 待办也走本地 —— 见 `_todo_reply` 上面那段注释。
    if kind == "todo":
        txt, tr = _todo_reply(db, user, goal, ddate.today())
        return PlanResponse(plan=txt, trace=tr)
    # 食堂清单在库里（`canteens` 表），不在手册里。
    if kind == "canteen":
        return PlanResponse(plan=_canteen_reply(db, goal, avoid, prev_goal), trace=[])
    # 「几号 / 星期几 / 几点」连工具都不用跑。
    #   trace 留空是有意的 —— 页面上「Agent 调用记录」本来就是 0 条，
    #   不该为了好看编一条出来（那是把"没查"说成"查过了"）。
    if kind == "clock":
        return PlanResponse(plan=quick_answer("clock", {}, goal), trace=[])

    # 身体不适 / 场馆：**不查任何工具**（点位与电话都是常量），
    #   所以 trace 留空 —— 编一条「查过地图」反而是谎报。
    if kind in ("clinic", "venue"):
        return PlanResponse(plan=quick_answer(kind, {}, goal), trace=[])

    if kind == "route":
        # 距离题能真算：起终点都在校内时用后端那份自建路网
        #   （与「校园地图」页同一张图）算真实步行米数。高德那条路不用 ——
        #   它只认市政道路，会把校内短路绕远。trace 留空：这是本地计算，
        #   不是一次工具调用，写进去等于谎报。
        _rf, _rt = _route_points(goal)
        _qres: dict = {"from": _rf, "to": _rt}
        if _rf and _rt:
            try:
                from services import campus_route as _cr
                _pa, _pb = _cr.resolve_place(_rf), _cr.resolve_place(_rt)
                if _cr.available() and _pa and _pb and _pa["name"] != _pb["name"]:
                    _calc = _cr.plan_route([_pa["lng"], _pa["lat"]],
                                           [_pb["lng"], _pb["lat"]])
                    if _calc:
                        _calc["from_name"] = _pa["name"]
                        _calc["to_name"] = _pb["name"]
                        _qres["route"] = _calc
            except Exception as e:               # noqa: BLE001 —— 算不出来就退回旧文案
                logger.warning("校内路线计算失败：%s: %s", type(e).__name__, e)
        return PlanResponse(plan=quick_answer("route", _qres, goal), trace=[])

    if kind == "nearest":        # 多目标比较：本地计算，不查手册。否则会落入 docs 并回答
        #   「学校手册里没有写哪个食堂离图书馆最近」—— 坐标与路网都是本地数据。
        _nref, _ncat = _nearest_args(goal)
        _nres: dict = {"ref": _nref, "cat": _ncat}
        if _nref and _ncat:
            try:
                from services import campus_route as _cr
                if _cr.available():
                    _nres["items"] = _cr.nearest(_nref, _ncat)
                    if not _nres["items"]:
                        _nres["ref"] = ""          # 参照点认不出 -> 问清从哪算
            except Exception as e:               # noqa: BLE001
                logger.warning("最近设施计算失败：%s: %s", type(e).__name__, e)
        # `quick_answer` 在认不出类目时返回 None（「离图书馆最近的是哪个」就是这种
        #   正常口语）。不能直接塞进 PlanResponse(plan=None) → pydantic 校验失败 → 500。
        #   缺的是类目，问回去即可，不要把 500 甩给用户。
        _nans = quick_answer("nearest", _nres)
        if not _nans:
            _nans = ("想比哪一类？说个类目我就能算 —— 比如「哪个食堂离图书馆最近」"
                     "「离图书馆最近的宿舍是哪栋」。")
        return PlanResponse(plan=_nans, trace=[])

    # 时段题（「第 N 节」）不是课名题：本地按节次表算，别交给课名匹配。
    #   句子里**点名了课**（「高数第二节在哪」）就按课答 —— 那种问法的重点是课，
    #      节次只是修饰，交给下面的课名匹配更准。
    if kind == "course" and _CLASS_PERIOD_Q.search(goal or "") \
            and not course_name_in(goal or "", courses or []):
        _pr = _period_reply(db, courses or [], goal, prev_goal, ddate.today())
        if _pr:
            return PlanResponse(plan=_pr[0], trace=_pr[1])

    if kind == "weather":
        tool, args = "get_weather", {}
    elif kind == "place":
        tool, args = "get_building_info", {"text": _place_text(goal)}
    else:                                   # course / courselist —— 都是查课表
        tool, args = "get_timetable", {}

    res, summary = await _run_tool(        tool, args,
        {"db": db, "user": user, "courses": courses or [], "window": ""})
    plan = quick_answer(kind, res, goal)
    # 问天气顺带提了「上课」时，补一句那天几节课（课表已在内存里，不多调工具）
    if kind == "weather":
        plan += _weather_class_note(goal, courses or [])
    return PlanResponse(
        plan=plan,
        trace=[{"tool": tool, "args": args,
                "ok": not res.get("error"), "summary": summary}],
    )


def _local_ask_span(named: list, goal: str, start, n: int, today):
    """「下个月 / 11 月 / 这学期」这种**超过一周**的范围，只报汇总，不逐天列。

    判据：范围一长，逐天铺开就必然出错 —— 模型把 11 月答成
      「11月1日（星期一）高数、11月2日（星期二）数据结构、11月3日（星期三）计组」，
      而 11-01 是周日、高数在周一、数据结构在周三：日期、星期、课名**三样全错**，
      还只列了三天就说完了。它列出来的其实就是"每周的节奏"。
      所以正确的答法是把节奏说清楚，而不是把节奏翻译成一串日期。

    只在 `parse_date_range` 认出超过 7 天的范围时调用（见 `_local_ask`）。

    Returns:
        (text, trace)，与 `_local_ask` 同一个形状。
    """
    days = [start + timedelta(days=i) for i in range(max(1, n))]
    tr = [{"tool": "get_timetable",
           "args": {"date_from": days[0].isoformat(), "date_to": days[-1].isoformat()},
           "ok": True, "summary": f"读到 {len(named)} 条课程/活动"}]
    span = (f"{days[0].strftime('%m-%d')} ~ {days[-1].strftime('%m-%d')}")
    # 跨月时点明是哪个范围，否则「11-01 ~ 11-30」还得自己认月份
    if days[0].month != days[-1].month:
        span = (f"{days[0].month} 月 {days[0].day} 日 ~ "
                f"{days[-1].month} 月 {days[-1].day} 日")

    # 先夹到学期内。`_course_on_date` 对**学期外**的日子是「保守返回 True」
    #   （排计划时优先少排空档，不要把自习排进没数据的假期），但问课表时说
    #   "开学前那一周也有课"就是彻头彻尾的假信息 —— 「上个月有课吗」
    #   把 9/1~9/6（还没开学）也算成有课，22 节里有 2 节是这么来的。
    sem_hi = SEMESTER_START + timedelta(weeks=SEM_TOTAL_WEEKS) - timedelta(days=1)
    scan = [d for d in days if SEMESTER_START <= d <= sem_hi]
    if not scan:
        return (f"（{span}）这段时间不在学期内（本学期 {SEMESTER_START.month} 月 "
                f"{SEMESTER_START.day} 日开学），所以没有课。"), tr
    days = scan

    if not named:
        return (f"（{span}）你的时间表还是空的，算不出有没有课 —— "
                f"去「时间表」页导入一下再来问。"), tr

    # 点名了某门课就只算那一门（「下个月高数有课吗」）
    hit = _course_in(goal, named)
    pool = [c for c in named if (c.get("name") or "") == hit] if hit else named
    who = f"「{hit}」" if hit else ""

    per = [(d, [c for c in pool if _course_on_date(c, d)]) for d in days]
    total = sum(len(h) for _, h in per)
    if total == 0:
        # 「没有课」和「查不到」必须分开说：课表是空的、和这段时间真没课，
        #    学生要做的事完全不一样（前者去导入，后者可以放心安排）。
        return f"（{span}）{who}没有课。", tr

    # 按星期几归并：同一 weekday 在这段时间里每次几节。
    # 课表是"按周重复"的，所以正常情况下同一个 weekday 每次都一样；
    # 不一样就说明 weeks 把某些周排掉了（只在部分周上），这时不能笼统说"每周"。
    bywd: dict = {}
    for d, h in per:
        if h:
            bywd.setdefault(d.weekday(), []).append(len(h))
    fixed = all(len(set(v)) == 1 for v in bywd.values())
    parts = []
    for wd in sorted(bywd):
        cnts = bywd[wd]
        if len(set(cnts)) == 1:
            parts.append(f"周{_WD_CN[wd]} {cnts[0]} 节")
        else:
            parts.append(f"周{_WD_CN[wd]}（有的周 {max(cnts)} 节、有的周少一些）")
    # 顺序按周一~周日，不按"第一次出现"（周三在周一前面看着别扭）
    txt = f"（{span}）{who}有课，一共 {total} 节。"
    txt += ("每周的节奏是：" if fixed and not hit else "大致是：") + "、".join(parts) + "。"
    names = []
    for c in pool:
        nm = str(c.get("name") or "")
        if nm and nm not in names:
            names.append(nm)
    if names and not hit:
        txt += "课是：" + "、".join(names) + "。"
    if not fixed:
        txt += "（不是每周都一样，具体到某一周可以再问我。）"
    return txt, tr


def _uniq_course_hits(hits: list) -> list:
    """按**课名**去重，保留第一次出现的记录（调用方已按时间排好序）。

    为什么需要：库里「一条 = 一个节次」。连堂课（08:10 与 09:00 同一门）
    存的是两条记录，但对用户来说只是一门课。若「N 门」直接用 `len(hits)`，
    「明天有几门课」会答「共 2 门课：08:10 操作系统、09:00 操作系统」——
    同门课报两遍，门数也翻倍。
    「几节」才该按记录数算，两个口径不能混。
    """
    seen: list = []
    names: set = set()
    for c in hits:
        nm = re.sub(r"\s+", "", str(c.get("name") or ""))
        if not nm or nm in names:
            continue
        names.add(nm)
        seen.append(c)
    return seen


def _local_ask(courses: list, goal: str, today, force: bool = False):
    """本地答「哪天有没有课」这类问题。

    Returns:
        (text, trace)；这句话跟课表无关时返回 None（交给模型去答）。

    用户问「周四有没有课」，AI 超时后走了兜底，
      兜底**无条件**排了一份「未来 1 天安排」，还顶着「大学生没有排课的一天」
      的通用作息（上午专业课、下午英语…）。用户要的只有一句"没有课"。
      这类问题根本不需要模型：课表就在手上，算一下就有答案。

    但这条路**只在问课表时**用。问「明天带伞吗」也判成 ask，
      拿课表去答就是又一次答非所问 —— 所以先看这句话跟课表有没有关系。
    """
    # force=True 时跳过这道"这句子跟课表有关吗"的粗筛：
    #   `_local_ask_first` 已经用更细的 `_LOCAL_CLASS_ASK` 判过了。
    #   不跳的话，「明天上几门」「哪天有空」这种一个"课"字都没有的说法会被挡掉
    #   —— 实际口径已经认出来了，却又在下一关被拒。
    if not force and not any(h in (goal or "") for h in _LOCAL_ASK_HINTS):
        return None
    # 问课这条路允许过去的日子：「昨天有课吗」「前天那节课」都要能答。
    #   （排计划那条路不允许 —— 见 parse_date_range 的 allow_past）
    #
    # 「这周」在问课这条路上按**整周**（周一~周日）算。
    #   周五问「这周有几节课」，只查周五六日会漏掉周一到周四 ——
    #   答「没有课」。**漏答比答错更难发现**：用户看到"没有课"
    #   会直接相信，不会想到是助手只查了三天。
    #   「这周哪天空」是唯一例外：它问的是**还能用哪天**，把已经过去的
    #      日子算成"空"没有意义（排计划也按同一个道理，见 _parse_relative_dates ④）。
    _ask_free = _FREE_DAYS_Q.search(goal or "")
    rng = parse_date_range(goal, today, allow_past=True, whole_week=not _ask_free)
    # 没点日期、但问的是"这几天哪天空 / 课表"，就按**这周剩下的几天**答。
    #   只答今天会漏掉后面几天的课（「查课表」尤其明显）。
    #   这段必须在 _local_ask 里：_local_ask_first 算出的 rng 不会传进来，
    #      只写在那边的话，「哪天没课」还是只答一天（出现过）。
    if not rng and re.search(r"课表|课程表", goal or ""):
        # 「查课表」= 要这一周的课表，按整周（周一起 7 天）给。
        rng = (today - timedelta(days=today.weekday()), 7)
    if not rng and _FREE_DAYS_Q.search(goal or ""):
        # 「哪天没课」= 还能用哪天，只从今天往后数
        rng = (today, max(1, 7 - today.weekday()))
    if rng:
        start, n = rng
        # **超过一周的范围**不能按天铺开。
        #   不能无条件 `min(7, n)` —— 「下个月有课吗」解析出 30 天也只扫 7 天，
        #   然后答「（10-24 ~ 10-30）有课，一共 10 节」，把 11 月剩下的三周整个漏掉。
        #   而且一个月逐天列 30 行也失去可读性。所以大范围改走**汇总**：
        #   报总数 + 每周节奏 + 课名，不给具体日期（日期一多就必然会算错）。
        if n > 7:
            return _local_ask_span(
                [c for c in courses if (c.get("name") or "").strip()],
                goal, start, n, today)
        days = [start + timedelta(days=i) for i in range(max(1, n))]
    elif _WEEK_ALL.search(goal or ""):
        days = [today + timedelta(days=i) for i in range(7)]
    else:
        days = [today]

    named = [c for c in courses if (c.get("name") or "").strip()]

    # 句子里点名了某门课 -> 直接答那门课（不要列别的课）。
    #   补：课名 + **具体日期**（「周四高数在哪上」「明天有高数吗」）时，
    #     只在用户说的那几天里找；没说日期才按"今天起 7 天"扫一遍。
    _hit = _course_in(goal, courses)
    if _hit:
        _rng = parse_date_range(goal, today, allow_past=True)
        if _rng:
            _s0, _n0 = _rng
            _scope = [_s0 + timedelta(days=_k) for _k in range(max(1, min(7, _n0)))]
        else:
            _scope = [today + timedelta(days=_k) for _k in range(7)]
        items = []
        for _d in _scope:
            for _c in named:
                if (_c.get("name") or "") == _hit and _course_on_date(_c, _d):
                    items.append((_d, _c))
        _tr2 = [{"tool": "get_timetable",
                 "args": {"date_from": _scope[0].isoformat(),
                          "date_to": _scope[-1].isoformat()},
                 "ok": True, "summary": f"读到 {len(named)} 条课程/活动"}]
        _span = (f"{_scope[0].strftime('%m-%d')}（周{_WD_CN[_scope[0].weekday()]}）"
                 if len(_scope) == 1 else
                 f"{_scope[0].strftime('%m-%d')} ~ {_scope[-1].strftime('%m-%d')}")
        if not named:
            return (f"你的时间表还是空的，查不到「{_hit}」—— "
                    f"去「时间表」页导入一下再来问。"), _tr2
        if not items:
            return f"{_span} 没有「{_hit}」这门课。", _tr2
        _parts = []
        for _d, _c in items[:4]:
            _p = (f"周{_WD_CN[_d.weekday()]}（{_d.strftime('%m-%d')}）"
                  f"{_c.get('start', '')}-{_c.get('end', '')}")
            if _c.get("location"):
                _p += f"，{_c['location']}"
            _parts.append(_p)
        if len(_scope) == 1:
            return f"{_hit} 在 {_parts[0]}。", _tr2
        _tail = "（后面还有）" if len(items) > 4 else ""
        return f"{_hit}：" + "；".join(_parts) + "。" + _tail, _tr2

    # 「到几点 / 第一节 / 在哪上」问的是**一个数或一个地方**，
    #    这时候把整天课表列一遍很笨 —— 用户要的是"最后一节 15:40 下课"。
    _ask_end = re.search(r"课上到|上到几点|到几点|几点下课|几点放学|最后一节", goal or "")
    _ask_first = re.search(r"第一节|几点开始上课|最早", goal or "")
    _ask_where = re.search(r"在哪上|在哪里上|在哪个教室|哪个楼|教室在哪", goal or "")
    # 问"几节课 / 课满吗"也别甩列表 —— 一行报完：
    #    明天 3 门课：08:10 高数、10:05 计网、14:00 实验。
    _ask_count = re.search(r"几节|几门|上几门|课多|课满|满吗|课紧", goal or "")
    _tod = _tod_of(goal)                    # 上午 / 下午 / 晚上 …（见 _TOD 注释）

    # 「下周三下午有空吗」问的是**空不空**，不是"有没有课"。
    #   原答案只有一句「有 1 门课：14:00-15:40 数据结构」，等于把"那到底空不空"
    #   丢回给用户自己算。单天 + 时段就把空闲窗口一起算出来：
    #   「有 1 门课（14:00-15:40），其余 12:00-14:00、15:40-18:00 空着」。
    #   只在单天、且句子里带时段时进来 —— 多天的「这周有空吗」另有分支（逐天表 +
    #   今天起的结论），不能在里抢。
    if len(days) == 1 and _tod and _ASK_FREE_YESNO.search(goal or ""):
        _d0 = days[0]
        _lab, _lo, _hi = _tod
        _tag = f"{_d0.strftime('%m-%d')}（周{_WD_CN[_d0.weekday()]}）{_lab}"
        _tr4 = [{"tool": "get_timetable",
                 "args": {"date_from": _d0.isoformat(), "date_to": _d0.isoformat()},
                 "ok": True, "summary": f"读到 {len(named)} 条课程/活动"}]
        if not named:
            return (f"你的时间表还是空的，算不出{_lab}空不空 —— "
                    f"去「时间表」页导入一下，我再帮你看。"), _tr4
        _hits4 = sorted([c for c in named
                         if _course_on_date(c, _d0) and _in_tod(c, _tod)],
                        key=lambda c: str(c.get("start") or ""))
        if not _hits4:
            return (f"{_tag}没有课，{_min_to_hm(_lo)}-{_min_to_hm(_hi)} 整段都空着。"), _tr4
        _busy4 = []
        for _c in _hits4:
            _s, _e = _hm_to_min(_c.get("start")), _hm_to_min(_c.get("end"))
            if _s is None or _e is None:
                continue
            _busy4.append((max(_lo, _s), min(_hi, _e)))
        _one4 = "、".join(f"{c.get('start', '')}-{c.get('end', '')} {c.get('name', '')}"
                          for c in _hits4[:3])
        _head4 = (f"{_tag}有 {len(_uniq_course_hits(_hits4))} 门课：{_one4}。")
        _gaps4 = _free_windows(_lo, _hi, _busy4)
        if _gaps4:
            _g4 = "、".join(f"{_min_to_hm(a)}-{_min_to_hm(b)}" for a, b in _gaps4)
            return _head4 + f"空着的是 {_g4}。", _tr4
        return _head4 + f"这一{_lab}排满了。", _tr4

    if len(days) == 1 and (_ask_end or _ask_first or _ask_where or _ask_count) and named:
        d0 = days[0]
        hits = sorted([c for c in named
                       if _course_on_date(c, d0) and _in_tod(c, _tod)],
                      key=lambda c: str(c.get("start") or ""))
        tag = f"{d0.strftime('%m-%d')}（周{_WD_CN[d0.weekday()]}）"
        _tr = [{"tool": "get_timetable",
                "args": {"date_from": d0.isoformat(), "date_to": d0.isoformat()},
                "ok": True, "summary": f"读到 {len(named)} 条课程/活动"}]
        if not hits:
            # 带上时段词 —— 光说「周三没有课」会让上午有课的人以为助手查漏了
            # 再补一句「下一节是什么时候」：只报"没有课"是半个答案，
            #   问「明天几节课」的人真正想知道的是下次什么时候有课。
            _tail = ""
            _nx = _next_class_after(named, d0)
            if _nx:
                _nd, _nc = _nx
                _tail = (f"下一节是 {_nd.strftime('%m-%d')}"
                         f"（周{_WD_CN[_nd.weekday()]}）"
                         f"{_nc.get('start', '')} 的{_nc.get('name', '')}。")
            return f"{tag}{_tod[0] if _tod else ''}没有课。{_tail}", _tr
        _uniq = _uniq_course_hits(hits)
        # 「门」按课名算、「节」按记录算：连堂课是两条记录、一门课。
        # 只在两个数不一致时才把「节」补出来，避免答案冗长。
        more = (f"（当天共 {len(_uniq)} 门课）"
                if len(_uniq) > 1 else "")
        if _ask_end:
            last = hits[-1]
            return (f"{tag} 最后一节是 {last.get('name', '')}，"
                    f"{last.get('end', '')} 下课。{more}"), _tr
        if _ask_first:
            first = hits[0]
            return (f"{tag} 第一节是 {first.get('name', '')}，"
                    f"{first.get('start', '')} 开始。{more}"), _tr
        if _ask_count:
            one = "、".join(f"{c.get('start', '')} {c.get('name', '')}" for c in _uniq)
            # 问「几节」就先报节、问「几门」就先报门 —— 两个是不同的问题，
            # 不能一律答门数（「明天几节课」回「1 门课」等于没回答用户问的数）。
            _ask_men = bool(re.search(r"几门|多少门|上几门", goal or ""))
            _ask_jie = bool(re.search(r"几节|多少节|几堂课", goal or ""))
            if _ask_jie and not _ask_men:
                head = (f"共 {len(hits)} 节"
                        + (f"（{len(_uniq)} 门课）" if len(_uniq) != len(hits) else ""))
            else:
                head = (f"共 {len(_uniq)} 门课"
                        + (f"（{len(hits)} 节）" if len(_uniq) != len(hits) else ""))
            return f"{tag} {head}：{one}。", _tr
        place = "；".join(f"{c.get('name', '')} {c.get('location') or '（没填教室）'}"
                          for c in _uniq)
        return f"{tag} 上课地点：{place}。{more}", _tr

    # **多天 + 问「几节 / 几门」或「有课吗」**要归纳成一个总数。
    #   周五问「这周有几节课」，逐天铺开 7 行、其中 4 行是「没有课」——
    #   这不算答完，用户要的是那个数，还得自己数一遍。
    #   「这周有课吗」更明显：一句**是非问句**换来一张 14 行的课表，
    #   用户得自己扫一遍才知道答案是"有"。是非问句就先给"有/没有"。
    #   只在 `len(days) > 1` 时进来：单天的「明天几节课」由上面那条报得更细
    #      （带时间和课名），不要把它抢过来。
    #   「查课表」不进这里（它没有这两个词）—— 那个要的就是完整表格。
    _ask_whether = re.search(r"有课吗|有课么|有没有课|上不上课|有安排吗|有没有安排",
                             goal or "")
    # 归纳只对「一段较长的窗口」（多半是在问整周）生效，两个边界不能让：
    #   · 「明后天有没有课」是**点了两天**，用户要的就是两天分不要提 ——
    #     归纳成一句「一共 1 节」把"后天没课"这条信息吞掉了（守卫里出现过）；
    #   · 「每天」要的是**七天都列出来**（课表节奏），归纳等于不答。
    #   所以要求 days >= 3 且不是"每天"这种全覆盖问法。
    if len(days) >= 3 and not _WEEK_ALL.search(goal or "") \
            and (_ask_count or _ask_whether) and not _hit:
        _tr = [{"tool": "get_timetable",
                "args": {"date_from": days[0].isoformat(),
                         "date_to": days[-1].isoformat()},
                "ok": True, "summary": f"读到 {len(named)} 条课程/活动"}]
        _span = f"{days[0].strftime('%m-%d')} ~ {days[-1].strftime('%m-%d')}"
        if not named:
            return (f"（{_span}）你的时间表还是空的，算不出有几节课 —— "
                    f"去「时间表」页导入一下就能数。"), _tr
        per = [(d, [c for c in named
                    if _course_on_date(c, d) and _in_tod(c, _tod)]) for d in days]
        total = sum(len(h) for _, h in per)
        # 「门」按课名去重、「节」按记录数 —— 见 `_uniq_course_hits` 的说明。
        # 这周两门课各上两次（或一门连堂）时，按节次报会报「8 节」，
        # 问「有几门课」的人拿不到门数 —— 必须按课名去重后再计数。
        _names: list[str] = []
        for _d, _h in per:
            for _c in _h:
                _nm = re.sub(r"\s+", "", str(_c.get("name") or ""))
                if _nm and _nm not in _names:
                    _names.append(_nm)
        busy = [(d, h) for d, h in per if h]
        free = [d for d, h in per if not h]
        # 是非问句先给「有 / 没有」，再报数 —— 问"有课吗"的人第一眼看的是这个
        want_yes_no = bool(_ask_whether) and not _ask_count
        if total == 0:
            return (f"（{_span}）这几天都没课。" if want_yes_no
                    else f"（{_span}）这几天一节都没有。"), _tr
        # 问「几门」就先把门数说出来；问「几节」先报节数。没问清就把两个都给。
        _ask_men = bool(re.search(r"几门|多少门|上几门", goal or ""))
        _ask_jie = bool(re.search(r"几节|多少节", goal or ""))
        if _ask_men and not _ask_jie:
            _count_txt = f"一共 {len(_names)} 门课、{total} 节"
        elif _ask_jie and not _ask_men:
            _count_txt = f"一共 {total} 节"
        elif len(_names) and len(_names) < total:
            _count_txt = f"一共 {len(_names)} 门课、{total} 节"
        else:
            _count_txt = f"一共 {total} 节"
        txt = (("（{0}）有课，".format(_span) if want_yes_no
                else "（{0}）".format(_span))
               + _count_txt + "，分布在 "
               + "、".join(f"周{_WD_CN[d.weekday()]} {len(h)} 节" for d, h in busy)
               + "。")
        if free:
            # 没课的那几天也点出来 —— 学生问"几节课"往往就是要找空白时间
            txt += ("没课的是 " + "、".join(f"周{_WD_CN[d.weekday()]}" for d in free) + "。")
        return txt, _tr

    # 「这周哪天空 / 哪天没课」问的是**哪几天**，
    #    逐天罗列虽然不算错，但只算半个答案 —— 用户还得自己数哪几天是"没有课"。
    #    这里直接归纳成一句：「没课的有：周三、周六、周日」。
    if _FREE_DAYS_Q.search(goal or ""):
        span = f"{days[0].strftime('%m-%d')} ~ {days[-1].strftime('%m-%d')}"
        if not named:
            return (f"（{span}）你的时间表还是空的，所以每天都没课 —— "
                    f"课其实是有的，只是还没导入。"), [{
                "tool": "get_timetable", "args": {"date_from": days[0].isoformat(),
                                                  "date_to": days[-1].isoformat()},
                "ok": True, "summary": "读到 0 条课程/活动"}]
        free = [d for d in days
                if not any(_course_on_date(c, d) and _in_tod(c, _tod) for c in named)]
        busy = [d for d in days if d not in free]
        # 问「哪天没早八」时得说"没早八"，说"没课"就把上午十点的课也说没了
        _lab = _tod[0] if _tod else "课"
        if not free:
            return f"（{span}）这几天每天都有{_lab}，没有整天空的一天。", []
        txt = (f"（{span}）没{_lab}的有："
               + "、".join(f"周{_WD_CN[d.weekday()]}（{d.strftime('%m-%d')}）" for d in free)
               + "。")
        if busy:
            txt += ("其余 " + "、".join(f"周{_WD_CN[d.weekday()]}" for d in busy)
                    + f" 有{_lab}。")
        return txt, [{
            "tool": "get_timetable", "args": {"date_from": days[0].isoformat(),
                                              "date_to": days[-1].isoformat()},
            "ok": True, "summary": f"读到 {len(named)} 条课程/活动"}]

    lines = []
    # 用相对说法问的，先把"今天是哪天"摆在最上面。
    # 问题记录：口径不对时（例如记成今天是周四），一眼就能看出差在哪，
    # 不用再来回问一轮「后天到底是几号」。
    if days[0] != today and any(w in (goal or "")
                                for words, _o in _REL_WORDS for w in words):
        lines.append(f"（今天是 {today.strftime('%m-%d')}，"
                     f"周{_WD_CN[today.weekday()]}）")
    for d in days:
        hits = [c for c in named if _course_on_date(c, d) and _in_tod(c, _tod)]
        lab = _rel_label(goal, d, today)
        tag = (f"{lab}（{d.strftime('%m-%d')}，周{_WD_CN[d.weekday()]}）" if lab
               else f"{d.strftime('%m-%d')}（周{_WD_CN[d.weekday()]}）")
        if not hits:
            lines.append(f"{tag} {_tod[0] if _tod else ''}没有课。")
            continue
        _uniq = _uniq_course_hits(hits)
        # 连堂课是两条记录、一门课：报「有 1 门课（2 节）」比「有 2 门」准确
        _suffix = f"（{len(hits)} 节）：" if len(_uniq) != len(hits) else "："
        lines.append(f"{tag} 有 {len(_uniq)} 门课{_suffix}")
        for c in sorted(hits, key=lambda x: str(x.get("start") or "")):
            place = f"（{c['location']}）" if c.get("location") else ""
            lines.append(f"  · {c.get('start', '')}-{c.get('end', '')} "
                         f"{c.get('name', '')}{place}")
    if not named:
        # 「课其实是有的，只是还没导入」读起来像在跟用户争辩。
        # 只说事实 + 给下一步：空着、去哪导入、导入后我按真实时间表答。
        lines += ["", "（你的时间表还是空的 —— 去「时间表」页导入一下，"
                      "我再按真实时间表回答。）"]
    else:
        # 「我这周有空吗」在周五问时，上面那张表从周一列起 —— 前四天已经过去，
        #   用户要的是"现在起还有没有空"。表照给（它顺带证明了星期几算对了），
        #   末尾补一句今天起的结论，不要让用户自己对着一屏过期日期数。
        if days and days[0] < today and _ASK_FREE_YESNO.search(goal or ""):
            rest = [d for d in days if d >= today]
            free_rest = [d for d in rest
                         if not any(_course_on_date(c, d) and _in_tod(c, _tod) for c in named)]
            lines.append("")
            if not rest:
                lines.append("今天已经过完了，明天起再帮你算。")
            elif free_rest:
                lines.append("今天起还剩：" + "、".join(
                    f"周{_WD_CN[d.weekday()]}（{d.strftime('%m-%d')}）"
                    for d in free_rest) + " 没课。")
            else:
                lines.append("今天起每天都排着课，没有整天空的一天。")
    # trace 跟模型那条路保持同一个形状：页面上「调用记录」看起来一样，
    # 用户不用关心这句是本地算的还是模型答的（用户也确实不需要关心）。
    trace = [{
        "tool": "get_timetable",
        "args": {"date_from": days[0].isoformat(), "date_to": days[-1].isoformat()},
        "ok": True,
        "summary": f"读到 {len(named)} 条课程/活动",
    }]
    return "\n".join(lines), trace


# 「问这节课」的窄口径。**不能**拿 _LOCAL_ASK_HINTS 当本地优先的判据：
#    那里面还有「空档 / 空闲 / 安排」，于是「这周哪天空」也会被本地接管，
#    而它要的是一句"哪几天没课"，本地那份"逐天列课"只算半个答案。
# 「哪几天没课 / 哪些天有空 / 什么时候空」—— 问的是**还能用哪几天**。
#
# 收拢成一处：同一套判据分散在本地问课、归纳分支、窗口兜底三处时，改一处会漏两处。
#    「这周**哪些**天没课」就是这样漏的：
#    `哪几天?` 只认「哪几」，不认「哪些」，于是整句落到模型，
#    模型答了一句「本周没有排课」—— 而「这周哪天空」走的是本地、答得对。
#    **同一件事两种说法走两条路**，是最难被发现的那类错。
_FREE_DAYS_PAT = (r"哪(?:一)?(?:几|些|一)?天?\s*(?:没课|没有课|没早八|没早课|没晚课|"
                  r"有空|空|休息|闲)|"
                  r"什么时候空|哪个?空")
_FREE_DAYS_Q = re.compile(_FREE_DAYS_PAT)

# 是非问法的「有空吗 / 空不空」：它问的是**现在起还有没有空**。
# 和 _FREE_DAYS_Q 分开，是因为回答形式不同 —— 这种要逐天列表（顺带证明
# 星期几没算错），但列表尾部得补一句今天起的结论（见 _local_ask 末尾）。
_ASK_FREE_YESNO = re.compile(r"(?:有|没)(?:空|空闲|时间)\s*(?:吗|么|不)|空不空")

# 「明天几点下课 / 最后一节什么时候放」问的是课表里算得出来的一个数。
#   它含「几点」，会被 `_is_docs_question` 先判成文档题 —— 体检时
#     「我明天几点下课」被答成「学校手册里没有写这一条」，而答案就在课表里。
#   只收**放课时间**这一种说法：裸「到几点」不收（「图书馆到几点」是文档题，
#   「课上到几点」在下一条里带上了「课」）。
_CLASS_END_Q = re.compile(r"几点下课|几点放学|课上到几点|上到几点|最后一节课|最后一节")

# 句子里点了**具体哪一天**吗？「明天几点下课」和「下午几点下课」问的不是一件事：
#   前者是查课表（明天最后一节几点放），后者是查全校作息（下午那几节到几点结束），
#   守卫里就钉着「下午几点下课 → docs」。
_DAY_HINT_Q = re.compile(
    r"今天|明天|后天|大后天|昨天|前天|"
    r"周[一二三四五六日天]|星期[一二三四五六日天]|礼拜[一二三四五六日天]|"
    r"下周|这周|本周|上旬|中旬|下旬|\d{1,2}\s*[月号]")


def _is_class_end_ask(goal: str) -> bool:
    """问「几点下课」且点了具体某一天 —— 这一句归课表，不归作息表。"""
    g = goal or ""
    return bool(_CLASS_END_Q.search(g) and _DAY_HINT_Q.search(g))


_LOCAL_CLASS_ASK = re.compile(
    r"有没有课|有课吗|有课么|有课没|有.{0,4}课吗|上不上课|几点上课|几点的课|"
    # 「明天有事吗」——`_ASK_PAT` 早就把它当问事实，但这里不认，于是
    #   `_local_ask_first` 直接返回 None，最后按"没接住的问句"回「答不上来」。
    #   它问的就是"那天有没有安排"，课表算一下就答得完。
    r"有事(?:吗|么|没)|"
    r"上什么课|什么课|哪几门|哪几节|几节课|几门课|有哪些课|有没有安排|"
    r"有安排吗|有没有活动|课表|"
    #    「查询本周五的课程」这类**看一眼课**的说法必须能认 ——
    #    否则整句落到模型；模型按"排计划"办，
    #    回了「（周五）的学习计划」。用户只是想把那天的课列出来。
    #    动词只收"看一眼"那一类（查/看/问/列），而且离「课」不超过 6 个字：
    #      「帮我排一下课程」「排一下周五的课」不会被抢走 —— 那是要排，不是要查。
    r"(?:查|查询|查一下|看|看看|看一下|问|问下|问一下|知道|列|列出).{0,6}课|"
    # 体检：一批"换种说法问课"的都漏了，落给模型就变成排计划。
    #    这里**只补具体说法**，不裸加「有课 / 上课」—— 那两个字太泛，
    #    「明天上课前把作业写完」这种也会被抢去答"哪天有课"。
    r"上课吗|要上课|用不用.{0,3}上课|去不去上课|第几节|"
    # 扩口径：「明天有早八吗」「今晚有晚课吗」是**看课表**，
    #   不是排计划。不认这两句就会落 plan，直接给一天的作息表。
    r"早八|晚课|还剩几节|还有几节|剩几节|第一节是什么|今天几节课|"
    #   评测 L03「这周哪几天有课」必须判得出来
    #   （既没「有没有课」也没「课表」），否则整句落到模型就变成一份计划。
    r"哪(?:几|些)?天?.{0,2}(?:有课|没课|上课|有空|没安排)|"
    r"课上到|上到几点|几点下课|几点放学|几点开始上课|"
    r"是不是有课|有课不|在哪上|在哪里上|在哪个教室|哪个楼|几天课|"
    # 「下周的课程安排」也是"要看"，不是"要排"——加「的」限定，
    # 免得把「帮我安排课程」（那确实是要排）抢过来。
    r"的课程安排|的课程表|的课表|的课|"
    r"没课吧|没课吗|没课不|空闲|空档|"
    #    「我下周有空吗」也要命中判据，不能落 plan 交给模型。
    #   模型调了 get_timetable + find_free_slots，然后自己算星期 ——
    #   它把「」写成**周六**（那天是周一），一连七天全错位一天。
    #   用户看到「10-26（周六）」照着安排，实际是周一在上课。
    #   星期几是 `date.weekday()` 一次调用的事，没有理由让它心算。
    r"有空吗|有空么|有没有空|空不空|有闲吗|"
    # 口语/省略式。按「能问课」的宽口径补，
    #    但下面 _local_ask_first 里留了两道闸（要点了日期 / 不许带"安排"这类动词）。
    r"课多吗|课多不多|课多|课满|课紧|上几门|几门|第一节|最后一节|晚课|早课|晚自习|早自习|"
    r"有课吧|有课对吧|有课对不对|"
    # 课表统计类（「哪天课最多」「我有几天早八」「一周上几天课」）。
    #   这几个说法必须命中，否则落 plan，模型自己数，三句全错。
    #   判据本体在 `_STAT_Q`，这里只负责让它们进得了本地这条路。
    r"课最多|最多课|课最少|最少课|最忙|最闲|最清闲|早八|上几天|几天课|有几天|"
    # 这里必须显式写 `+`：上面全是字符串字面量的隐式拼接，
    #    突然混进一个变量时 Python 会直接报语法错（不是拼错，是不认）。
    + _FREE_DAYS_PAT
)


def _local_ask_first(courses: list, goal: str, today):
    """「周四有没有课」这类问题**本地先答**，答不了返回 None 交给模型。

    为什么必须本地先答，而不是"AI 挂了才本地答"：
      只做后者不够：**AI 在线时**这句话仍然由模型自由发挥。
      它答的是
      「今天没有安排课程」—— **问的是周四、答的是今天**，
      而且它自己那一步工具调用明明查的是 10-22。答案就在手上还能答歪，
      说明这类问题压根不该让它参与：哪天有课是**确定的事实**，算一下就有。
    """
    g = goal or ""
    # 点名了课表里的某门课（「高等数学几点上」）也算问课 —— 这种句子里
    #   不一定有「有没有课 / 课表」这些词，光看口径会漏。
    if not (_LOCAL_CLASS_ASK.search(g) or _STAT_Q.search(g)) \
            and not _course_in(g, courses):
        return None
    # 课表**统计**类（哪天课最多 / 几天早八 / 一周上几天 /
    #   明天要不要早起）在这里就截住 —— 答案是从课表里数出来的，
    #   模型数错过（见 `_STAT_Q` 上面那段），而且错得没法一眼看出来。
    _st = _timetable_stat(g, courses, today)
    if _st:
        return _st
    # 闸一：带"安排/规划/制定"动词的是"要排"，不是"要查"。
    #   「安排一下这周的课程」必须留给模型；而「下周的课程安排」是名词短语（要看）。
    if re.search(r"安排|规划|制定|梳理|理一下|拆一下|拆成|拆开|列个|列一下|写一份|"
                 r"排(?=一下|个|到|出|进|[0-9一二三四五六七八九十])", g) \
            and not re.search(r"的课程安排|的课程表|的课表", g):
        return None
    rng = parse_date_range(g, today, allow_past=True)
    # 闸二：没点日期就不猜 —— 「我有课吗」交给模型顺着上下文理解。
    #   两个例外：① 「每天/天天」点了范围；② 只说「查课表/看课表」——
    #   这种默认按**这周剩下的几天**答（只答今天会漏掉后面的课）。
    if not rng and (_FREE_DAYS_Q.search(g) or re.search(r"课表|课程表", g)):
        rng = (today, max(1, 7 - today.weekday()))
    # 只说了**时段**、没说哪天（「我下午有课吗」）→ 默认今天。
    #   这类句子若从闸二漏出去落到模型，答案碰巧对（"今天下午没有课"）
    #   但"今天是哪天"是模型自己认的，跨零点或上下文一长就会答成昨天。
    #   时段本身也该由代码筛（见 `_TOD`）—— 上午的课不该出现在"下午"的答案里。
    if not rng and _tod_of(g):
        rng = (today, 1)
    if not (_WEEK_ALL.search(g) or rng or _course_in(g, courses)):
        return None
    return _local_ask(courses, goal, today, force=True)


# ---------------------------------------------------------------------------
# 寒暄短路
# ---------------------------------------------------------------------------
# 从竞赛树同步（那边是 评测逼出来的）：
#   在线评测里「你好」「谢谢」这两条**干扰题**的表现是 34 秒、约 1 万 token、
#   调用 get_timetable + find_free_slots 各一次，最后回一句「你好」。
#   原因是它们连 route_of 的几条路都不匹配，只能落到 `plan` —— 于是被当成
#   「要排计划」，Agent 规规矩矩先把课表和空档查了一遍。
#
#   提示词里加「寒暄不要调工具」压不住：模型对"任务是什么"的认知来自整段
#   提示词的角色设定，末尾一条禁令不生效。**代码层短路**才确定：纯寒暄不进 Agent。
#
#   判据要**极窄**：整句话只有寒暄/道谢/应声，才短路。
#   「你好，帮我排个计划」带着任务，必须照常走 Agent；
#   所以用 `^…$` 全串匹配，不做"包含"判断。
_GREETING = re.compile(
    r"^(?:你好|您好|hi|hello|嗨|哈喽|在吗|在不在|早|早上好|中午好|"
    r"下午好|晚上好|早安)[\s!！。.~～?？、啦咯哈]*$", re.I)


def _greet_line(now=None) -> str:
    """按时段打招呼 —— 凌晨三点回「早上好」比不回更出戏。"""
    h = (now or datetime.now()).hour
    if 5 <= h < 11:
        head = "早上好"
    elif 11 <= h < 14:
        head = "中午好"
    elif 14 <= h < 18:
        head = "下午好"
    elif 18 <= h < 23:
        head = "晚上好"
    else:
        head = "这么晚还没睡"
    return (f"{head}，我是小Y同学。想让我做什么？一句「帮我排这周的计划」"
            "或者「什么时候放寒假」都可以。")


_SMALL_TALK = [
    (re.compile(r"^(?:谢谢|多谢|感谢|谢谢啦|辛苦了|thx|thanks|thank\s*you|3q)"
                r"[\s!！。.~～?？、啦咯哈]*$", re.I),
     "不客气。还想再调整哪一部分，直接说就行。"),
    (re.compile(r"^(?:好的|好|嗯+|哦|收到|行|可以|ok|okay)"
                r"[\s!！。.~～?？、啦咯哈]*$", re.I),
     "好。还有要改的地方就说；没有的话，这份计划就可以照着走了。"),
    # 补：**问助手本身**的话。
    #   「你能做什么」落到了 plan，模型把它理解成"今天有什么安排"，
    #   答了一句「今天没有排课」，还白调了一次 get_timetable。
    #   这类问题没有"数据"可查，答案是自己的能力清单 —— 只能是固定文案，
    #   交给模型它就会往"课表"上靠（它在 plan 里的人设就是规划助手）。
    #
    #   清单必须和**真有的能力**一一对应，不要写成宣传语。
    #      加/删能力时同步改这里，否则等于当着用户面承诺做不到的事。
    (re.compile(r"^(?:请问)?(?:你|您)?(?:都)?(?:"
                r"(?:能|会|可以)(?:帮我|给我|为我)?(?:做|干|干点)?(?:些|点)?(?:什么|啥)"
                r"|有(?:些|哪些)?(?:什么|啥)(?:功能|用处|用)"
                r")(?:呢|呀|啊)?"
                r"[\s!！。.~～?？、啦]*$"),
     # 只列八个类名，看完还是不知道该怎么问 —— 每类要配一句示例。
     # 按**用户可能想办的事**分类，每类给两句能照着说的话。
     #   最后明说**做不到什么**：承诺边界比多列两条能力重要，
     #   否则用户拿"查成绩"来试，两次之后就再也不信这个页面了。
     #
     # 清单必须与现有能力同步：失物招领检索、校医院指路、时间/周次、
     #   心情承接、挂科重修都要有示例；「下周三第几节、在哪」这类句子
     #   抄下来必须答得出（不能被 `_WHERE_Q` 当成问楼名）。
     #   因此这份清单有两条硬规矩：
     #     ① 每一句示例都要能照着抄 —— 改完拿 `probe` 全跑一遍（见
     #        `tools/test_capability_list.py`，它会把这些句子逐条发给 `route_of`
     #        和对应的本地回答，任何一句答成"没写 / 没有这个"就红）。
     #     ② 只写**现在真能做**的。清单不是宣传语，是操作说明：
     #        写进去的每一条都是一条能被识别并执行的请求。
     "我大概能帮你办这些事（按你会问的来分）：\n"
     "\n① 看你自己的时间表 —— 只读，不改教务系统\n"
     "   「明天有课吗」「这周有几节课」「下周三第几节、在哪」「数据结构老师是谁」\n"
     "\n② 排计划 —— 会先查你的时间表和空档，再落到具体时段（一次最多 7 天，更长的按周滚动）\n"
     "   「帮我排 3 天复习计划」「期末数据结构冲 90 分」；"
     "限定条件跟在后面说：「每天最多两小时」「周末别排」\n"
     "\n③ 记待办 —— 说一句就能记，也能从计划里整批转过来\n"
     "   「记一下周四交实验报告」「我记了哪些事」「把刚才那份计划记成待办」\n"
     "\n④ 讲方法 —— 不排表，只讲怎么学\n"
     "   「高数怎么复习」「单词记不住怎么办」「期末怎么复习」\n"
     "\n⑤ 学校规定 —— 查手册再答，会标出处；手册里没有的直接说没有\n"
     "   「休学要什么材料」「缓考怎么申请」「挂科了怎么办」「什么时候放寒假」\n"
     "   「综测怎么算」「当班委加几分」\n"
     "\n⑥ 天气、找路、吃什么\n"
     "   「明天天气怎么样」「图书馆怎么走」「食堂随便推荐一家」「知行楼在哪」\n"
     "\n⑦ 失物招领 —— 翻公告板上**还没解决**的招领启事（已认领的不算）\n"
     "   「有没有人捡到校园卡」「有人捡到雨伞吗」\n"
     "\n⑧ 此刻的时间和身体 —— 这两件不用查资料，直接算 / 直接给去处\n"
     "   「现在几点」「开学第几周了」「我腿摔了去哪看」\n"
     "\n心里堵得慌也可以直接说（「我最近有点焦虑」）—— 我不劝你「想开点」，"
     "也不会顺手给你排一张作息表。\n"
     "\n不做的：代写、代考 —— 我可以帮你把题拆开、给思路、看你写的哪里不通；"
     "查不到的：你的分数（我没有教务系统权限）、改教务系统，"
     "保研推免这类每年单独发通知的条件，我会告诉你该问谁；"
     "手册里没写的（比如校园卡补办），我会直接说没写，不会编一个流程给你。"
     "不知道手册里收了什么，问一句「手册里都有什么」，我按主题给你数一遍。"
     "想问哪一类，直接照着上面的例子说一句就行 —— 那才是真能跑通的问法。"),
    (re.compile(r"^(?:请问)?(?:你|您)(?:是|叫)(?:谁|什么|啥|什么名字)"
                r"[\s!！。.~～?？、啦]*$"),
     "我是小Y同学，这个校园里的 AI 助手。"
     "时间表、计划、待办、天气、楼在哪，学校的规定（校历、一卡通、图书馆），"
     "还有失物招领板上的招领启事，都可以问我。"),
    # 教务处联系方式**固定答**，不走检索。
    #   拒答文案里本来就让用户「去问教务处」，追问气泡也给了「教务处怎么联系？」；
    #   如果这句再去检索，手册里没有联系方式时就会**再拒一次** —— 本项目把人引到
    #   一个死循环里。号码与各处拒答文案保持一致，改一处要全局搜。
    (re.compile(r"^(?:请问)?(?:学校)?教务处(?:的)?(?:电话|联系电话|联系方式|"
                r"怎么联系|怎么联系到)(?:是多少|是什么|多少)?"
                r"[\s!！。.~～?？、啦]*$"),
     "教务处电话：0591-83969194（工作时间打）。\n"
     "学籍、成绩、缓考、休学这类事都归他们管；学院那边还有教务员，"
     "具体到某门课可以问辅导员。"),
    # ---- 下面这几条都是「一句话能答完、但送进模型会答歪」的短句 ----
    # 晚安 / 再见 / 拜拜：若落 plan，模型会回一份作息表 —— 谁要睡觉了
    #   收到「明天 08:00-10:00 复习高数」都不会觉得贴心。
    (re.compile(r"^(?:晚安|再见|拜拜|byebye|bye|先这样|没事了|我走了|下了)"
                r"[\s!！。.~～?？、啦咯哈]*$", re.I),
     "好，随时回来。要排计划、查课表，或者只是想问一句几点开门，都行。"),
    # 夸/吐槽：不需要内容，需要一句像人说的话。吐槽时**不辩解**，
    #   认下来再给一条出路；辩解只会让用户接着吵。
    (re.compile(r"^(?:你(?:真|太|好)?(?:厉害|棒|聪明|强|牛)|牛啊|太强了|厉害了)"
                r"[\s!！。.~～?？、啦咯哈]*$"),
     "谢谢。有你想不到的地方直接说，我改。"),
    (re.compile(r"^(?:你(?:好)?(?:笨|蠢|垃圾|没用|不行)|傻子?|人工智障)"
                r"[\s!！。.~～?？、啦咯哈]*$"),
     "这条没答好，是我的问题。换个说法再问一次？或者直接告诉我你想要什么结果。"),
    (re.compile(r"^(?:对不起|抱歉|不好意思|我错了|打扰了)"
                r"[\s!！。.~～?？、啦咯哈]*$"),
     "没事，不用客气。"),
    # 问「你是不是 AI / 是不是真人」—— 装人没有意义，也没必要回避。
    (re.compile(r"^(?:请问)?(?:你|您)(?:是|是不是)(?:机器人|AI|人工智能|真人|人)"
                r"(?:吗|么|嘛)?[\s!！。.~～?？、啦咯哈]*$", re.I),
     "我是这个站点里的 AI 助手小Y同学，不是真人。\n"
     "课表、空档、待办这些是从你的数据里查的；学校规定是从公开手册里检索的，"
     "答得上来会标出处，答不上来会说没写。"),
    # 无聊：给两件现在就能做的小事，比"我可以帮用户…"有用。
    (re.compile(r"^(?:好)?(?:无聊|没事干|干嘛呢|干什么好|不知道干嘛)"
                r"[\s!！。.~～?？、啦咯哈]*$"),
     "两件小事，挑一件：\n"
     "· 「随机推荐一家档口」—— 去吃饭，顺便把校园走一圈；\n"
     "· 「帮我排这周的计划」—— 花一分钟把下周要交的东西理出来。\n"
     "或者直接问我「明天天气怎么样」，决定要不要出门。"),
]


# ---------------------------------------------------------------------------
# 「你都收录了什么手册 / 语料」——答案必须来自语料目录，不是手写清单
# ---------------------------------------------------------------------------
# 不认这两类问法时：
#   「手册里都有什么」「都收录了什么语料」→ 落到「这句我没看懂」；
#   「收了哪些文档」「你都知道哪些学校规定」→ 落 plan，答成
#   「你的时间表里没有课……要不要先按通用节奏排」。
#   问的是"你肚子里有什么"，收到的却是"你课表空着" —— 牛头不对马嘴。
#
# 为什么必须有这一条：它是**能力边界**的另一面。用户在用之前想知道
#   "手册覆盖到哪"，答不上来就只能一件件试，试到第三件没写就再也不问了。
#
# 只报分组和篇数，不列 47 个文件名：手机上一屏放不下，读完也记不住。
#   **篇数是现场数的**（`DOCS_SRC_DIR` 就是检索用的那份语料），
#   增删文件不用改这里；分组是关键词归类，换个编号也不受影响。
_DOCS_LIST_Q = re.compile(
    r"^(?:请问)?(?:你|你们|您)?(?:这个|该)?(?:系统|助手|站点|平台)?(?:这边|这里)?(?:都|一共|总共)?"
    r"(?:收录|收|包含|存|有)(?:了|的)?(?:哪些|什么|啥)?"
    r"(?:语料|文档|资料|手册|文件)"
    r"(?:呢|呀|啊)?[\s?？。！!~～]*$"
    # 第二条的「哪些 / 什么 / 啥」是**必选**：写成可选时，「手册里有图书馆的
    #   借阅流程吗」也会命中 —— 那是一道真文档题，被这里接走就答不到流程了。
    r"|^(?:学校)?(?:公开)?(?:手册|语料库?|知识库|资料库|文档库)(?:里|中|上)?"
    r"(?:都|一共|总共|现在)?(?:有|收录|包含|放)(?:了|的)?(?:哪些|什么|啥)"
    r"(?:文档|内容|东西|资料|语料|手册)?"
    r"(?:呢|呀|啊)?[\s?？。！!~～]*$"
    r"|^(?:你|你们)(?:都|到底|究竟)?(?:知道|会|懂|收录)(?:哪些|什么|啥)(?:学校)?(?:规定|制度|政策)"
    r"(?:呢|呀|啊)?[\s?？。！!~～]*$"
)

# 分组名 + 归类关键词。顺序有意义：**先命中先归类**，
#   所以「新教务系统-重修申请」落在「教务办理」而不是「学籍」。
_DOC_GROUPS = [
    ("学籍与专业", ("休学", "退学", "复学", "转专业", "辅修", "微专业",
                    "学籍异动", "学分认定")),
    ("教务办理", ("重修", "缓考", "查卷", "旁听", "免听", "教室",
                  "证明", "课程表", "教务系统", "四六级")),
    ("图书馆", ("图书馆",)),
    ("校园生活", ("医保", "奖助", "评优", "困难认定", "勤工", "心理咨询",
                  "快递", "报修", "校园网", "一卡通", "学生证", "后勤", "校医院",
                  "素质测评")),
    ("校历与作息", ("校历", "作息")),
    ("食堂", ("食堂",)),
]

# 每类举几个**手册里真有**的话题（不是文件名，是用户会说的词）。
# 改这里之前先确认对应文档还在 —— 举了手册没有的例子，等于让人白问一次。
_DOC_EXAMPLES = {
    "学籍与专业": "休学、退学、复学、转专业、辅修、微专业、学分认定",
    "教务办理": "重修、缓考、查卷、旁听免听、教室借用、四六级报名、各类证明",
    "图书馆": "借阅、专座、场地借用、数字资源、馆藏分布、开放时间",
    "校园生活": "医保、奖助学金、困难认定、综测加分、心理咨询、快递、报修、校园网、一卡通",
    "校历与作息": "校历、什么时候放寒假、上课作息时间",
    "食堂": "食堂与档口一览",
}


def docs_overview() -> str:
    """按语料目录**实际有什么**回答「你都收录了什么」。"""
    try:
        files = sorted(DOCS_SRC_DIR.glob("*.md"))
    except OSError:
        files = []
    if not files:
        # 语料没随包落地时不要编：说清"我这台机器上没有"，
        #   比背一份听起来很全的清单更可信。
        return ("我这边没读到手册语料（`data/campus_docs` 是空的），"
                "所以现在只能按印象说，而那不算数。\n"
                "请先让管理员导入语料，或者直接告诉我你想问哪件事，"
                "我试试能不能从现有内容里找到。")

    buckets = {name: 0 for name, _ in _DOC_GROUPS}
    other = 0
    for f in files:
        stem = f.stem
        for name, keys in _DOC_GROUPS:
            if any(k in stem for k in keys):
                buckets[name] += 1
                break
        else:
            other += 1

    lines = [f"学校公开手册我这边收了 **{len(files)} 篇**，按你会问的事分："]
    for name, _keys in _DOC_GROUPS:
        n = buckets.get(name, 0)
        if not n:
            continue
        example = _DOC_EXAMPLES.get(name, "")
        lines.append(f"· {name}（{n} 篇）：{example}" if example
                     else f"· {name}（{n} 篇）")
    if other:
        lines.append(f"· 其它（{other} 篇）")
    lines.append("具体想问哪一件，直接说一句就行 —— 我按手册答，会标出用的是哪一篇；"
                 "手册里没写的会直说没写，不编一个流程给你。")
    return "\n".join(lines)


def small_talk(goal: str, now=None) -> str | None:
    """纯寒暄/道谢/应声时给一句固定回复，**不调模型、不调工具**。

    Args:
        now: 只在打招呼时用（按时段换开场），测试可传一个固定时间。

    Returns:
        命中就返回该回的话；没命中返回 None（交给后面的正常流程）。
    """
    g = (goal or "").strip()
    if not g:
        return None
    # 「你都收录了什么手册」放在 14 字那道闸**前面** —— 这类问法常带主语
    #   （"你们这个系统都收录了哪些语料"15 字），一刀切会把它漏到 plan 路，
    #   于是问"你肚子里有什么"，收到的却是"你课表空着，要不要先按通用节奏排"。
    if len(g) <= 26 and _DOCS_LIST_Q.match(g):
        return docs_overview()
    if len(g) > 14:                 # 稍长一点的话多半带着任务，别猜（原 12，加了「你能帮我做什么」这类）
        return None
    if _GREETING.match(g):
        return _greet_line(now)
    for pat, reply in _SMALL_TALK:
        if pat.match(g):
            return reply
    return None


# ---------------------------------------------------------------------------
# 情绪表达：先接住人，别接住任务
# ---------------------------------------------------------------------------
# 补。「我最近有点焦虑」落到 plan 路，模型把它当"要安排时间"，
#   调了 get_timetable + find_free_slots，最后答：
#   「今天是周五，用户的时间表显示今天没有课程安排。因此，用户可以自由
#     安排这段时间…比如进行复习、完成作业…祝用户今天过得愉快！」
#   一个说"我焦虑"的人，收到的是"用户今天没课，可以自习"和一句祝福。
#   这不是小的措辞问题 —— 它等于告诉对方"用户的话我没听懂"。
#
#   为什么不能用提示词救：plan 路的人设就是"排计划的助手"，它会把每句话都
#   解释成"要排点什么"。这类句子必须在进 Agent 之前就被认出来。
_MOOD_Q = re.compile(
    r"焦虑|压力(?:好|很|太|特别|超)?大|压力山|烦躁|烦死|心烦|心情(?:不好|很差|很糟|糟)|"
    r"难过|想哭|失眠|睡不着|抑郁|emo|好累|太累|累死|崩溃|内耗|"
    r"不想学|学不进去|没动力|提不起劲|坚持不下去"
)
# 带"求解"的问法交给学习教练（explain）—— 用户要的是方法，不是安慰。
# 「考砸了怎么办」「焦虑怎么调整」这类句子落到 fixed 文案上，等于答非所问。
_MOOD_ASK = re.compile(r"怎么|咋|如何|为什么|为啥|吗|呢|办法|建议|技巧|方法|应该")

# 「胃疼吃什么药」这类：只做到**不按食堂答**不够，还会落进规划 Agent ——
# 于是一个胃疼的人收到一份作息表。医疗建议不能给，但要说清去哪儿。
#
# 这里**只认"在问药"**（吃什么药 / 用什么药 / 药能不能吃）。
#   只把症状（「胃疼」「感冒」「发烧」）写进来时，「我发烧了」会在进路由前
#   被拦成这段「我不懂」，而用户要的是「去哪儿看」。
#   症状交给 quick 的 clinic（校医院点位 + 24 小时值班号）。
_HEALTH_Q = re.compile(r"吃什么药|用什么药|买什么药|开什么药|药(?:能|可以)吃")

# 代写 / 代考：不是能力边界，是**不做**。单独拎出来，是因为这类话现在的路由
# 会落到 explain（"论文怎么写"），学习教练会认认真真教方法 ——
# 用户读到的是"我在帮用户想办法"，而该说的是"这一步我不做，但能帮用户把题拆开"。
_OUTSOURCE = re.compile(
    r"代写|代考|替考|替我考|帮我作弊|作弊"
    r"|帮我(?:写|做)(?:一)?(?:篇|份|个)?(?:论文|作文|作业|报告|实验)"
    r"|给我(?:考试)?答案|考试答案")

# 个人成绩 / 绩点：手册里有"怎么算"，没有"用户多少分"。
# 不拦的话，文档路会答一段绩点规则 —— 读起来像在回答，一个字都没答用户的问题。
# 问"入口在哪 / 怎么查 / 怎么算"的不是要分数，是问流程，照旧走文档路。
_MY_GRADE = re.compile(
    r"(?:我|我的|我这|本人)(?:的)?(?:成绩|分数|绩点|GPA|排名)"
    r"|我(?:考|拿)了?多少分"
    r"|(?:查|看)(?:一下|下)?(?:我的)?(?:成绩|分数|绩点)")
_GRADE_ASK_RULE = re.compile(
    r"怎么|如何|规则|规定|认定|换算|及格|满分|挂科|重修|入口|在哪|哪里|步骤|流程")

# 「校园地图在哪 / 怎么打开」——问的是**本应用的一页**，入口是常量。
# 验证这句 route_of 判成 plan，模型去查课表排了一份学习计划。
# 只认「地图」后面紧跟入口类说法，避免把「地图上图书馆在哪」这类位置题接走。
_MAP_ENTRY_Q = re.compile(
    r"(?:校园)?(?:地图|平面图)(?:页|导航)?(?:在哪|在哪里|从哪进|从哪看|怎么打开|"
    r"怎么进|怎么找|入口|找不到)")

# 「我手机丢了」「捡到一个钱包」——问的是**本应用的一页**（失物招领）。
#   匹配不到时落 unclear，丢东西的人会收到「这句我没看懂」。
#   带「补办 / 挂失」的不算：那是学校流程，归文档路（「学生证丢了怎么补办」）。
_LOST_Q = re.compile(
    r"(?:手机|钱包|校园卡|饭卡|一卡通|钥匙|耳机|书包|背包|身份证|学生证|水杯|"
    r"雨伞|充电宝|U盘|电脑|平板|手表|眼镜)"
    r"[^，。？?]{0,6}(?:丢了|不见了|掉了|落在|忘在|找不着|找不到)"
    r"|失物招领|捡到")
_LOST_NOT = re.compile(r"补办|怎么补|挂失|补卡|办理|流程|材料|手续")
# 「有没有人捡到我的伞」——问的是**公告板现在有没有**，要真去查库，
#   不是「失物招领页在哪」。判据在服务模块里（那里与检索口径放一起）。
_LOST_ASK = lostfound_search.ASK_Q

# 「保研要什么条件」被判成 plan（`intent_of` 把「要」当动词），于是无资料话题那道
#   `intent_of != "plan"` 把它放行，最后排了一份计划 —— 问的是条件，收到一张时间表。
#   有这些**问事实的宾语**时，即使 intent 判成 plan 也按「没收录」回答；
#   「军训期间怎么挤时间复习」不含这些词，仍旧交给规划 Agent。
_FACT_ASK = re.compile(
    r"什么(?:条件|要求|资格|材料|标准|流程|手续|规定|政策|时间|名额)"
    r"|(?:条件|要求|资格|标准|流程|手续|规定|政策)是(?:什么|啥)")

# 「周四下午呢」「那明天呢」——上一轮在问课表时，这是一个**接着问**的碎片句。
#
# 例：问「明天有课吗」→「周四下午呢」，碎片句里没有"课"字
#   route_of 判成 unclear/plan，于是模型去查课表、算空档，交出一份
#   「08:00-10:00 操作系统复习」的学习计划。问的是有没有课，收到的是作息表。
#   这类句子单独看没有信息量，靠的就是上一轮 —— 拼回成「…有课吗」再走本地答题那条路。
# 必须同时满足：① 句子里只有日期/时段（+呢）；② 上一轮问的确实是课表。
#   否则「这周复习数据结构」→「周四下午呢」会被误拼成"周四下午有课吗"，
#   而那是在给计划挑时段。
#   末尾只认「呢」，**不认**「有课吗」：那是**完整的问句**（route_of 自己会判
#      成查课），拼一句会变成"周四下午有课吗有课吗"。
_DAY_FRAG_Q = re.compile(
    r"^(?:那|那么|换成|改到|要是)?\s*"
    r"(?:今天|明天|后天|大后天|下周[一二三四五六日天]|周[一二三四五六日天]|"
    r"星期[一二三四五六日天])?"
    r"(?:上午|下午|晚上|中午|早上|傍晚)?"
    r"(?:呢)?"
    r"\s*[？?。！!]*$")
_DAY_WORDS = re.compile(
    r"今天|明天|后天|周[一二三四五六日天]|星期[一二三四五六日天]|上午|下午|晚上|中午")

# 「北区呢」「东区呢」——上一轮在问食堂时，这是在问那一片有什么吃的。
# 例：问「食堂有什么好吃的」→「北区呢」，route_of 判成 unclear
#   最后落进规划 Agent，交了一份**课表**。碎片句必须接上一轮才成立。
_REGION_FRAG_Q = re.compile(
    r"^(?:那|那么|换成)?\s*(北区|南区|东区|西区|五期|六期|创四(?:小镇)?)\s*"
    r"(?:呢|有什么|有啥|有什么吃的)?\s*[？?。！!]*$")


def _was_canteen_ask(goal: str) -> bool:
    g = goal or ""
    return bool(quick_kind(g) == "canteen" or re.search(r"食堂|餐厅|吃的|档口", g))


# 「去哪儿自习」问的是**去处**，不是某个楼在哪。
# 例：「图书馆几点开门」→「那我下午去哪自习」，地点判据拿"那我下午"去查
#   楼名表，答「校园教学楼表里没有『那我下午』」。
_STUDY_SPOT_Q = re.compile(
    r"去哪(?:儿|里)?自习|哪(?:儿|里)(?:能|可以|好)自习|自习(?:去|在)哪|"
    r"有(?:没有|啥)自习|自习(?:室|的地方)(?:在哪|有吗)")


def _was_timetable_ask(goal: str, courses: list) -> bool:
    """上一轮那句话，是不是"在问课表"。判据与 `_local_ask_first` 同一套。"""
    g = goal or ""
    return bool(_LOCAL_CLASS_ASK.search(g) or _STAT_Q.search(g)
                or _course_in(g, courses or []))

_MOOD_REPLY = ("听着不太轻松。\n"
               "想说的话可以在这儿说，我不用你组织语言；"
               "也可以到「情绪陪伴」页记一笔 —— 那边会把这阵子的起伏画出来，"
               "比凭印象判断自己「最近是不是一直很差」准。\n"
               "如果这种状态已经持续两周以上，去和辅导员或学校心理中心的老师聊一次；"
               "这跟「扛得住扛不住」没关系，只是一个人看不清自己的时候，需要另一个人帮着看。")


def mood_reply(goal: str) -> str | None:
    """纯情绪表达先接住，别当成"要排计划"。

    Returns:
        命中就返回该回的话；带求解词（怎么/如何/建议…）的返回 None，
        交给 explain 那条路真给方法。
    """
    g = (goal or "").strip()
    if not g or len(g) > 24:
        return None
    if not _MOOD_Q.search(g):
        return None
    if _MOOD_ASK.search(g):
        return None
    return _MOOD_REPLY


# 文案集中在 services/refusals.py —— 同一种"不知道"只有一种说法。
_LOCAL_ASK_MISS = R.AI_DOWN


# ---------------------------------------------------------------------------
# 「要排计划，但课表为空」—— 先问科目，不补全
# ---------------------------------------------------------------------------
# 与竞赛包同一口径：课表为空时，Agent 看到的只有「读到 0 条课程/活动」，
#   但它仍会写出「复习高等数学，完成第 5 章习题」「复习线性代数，完成第 3 章习题」——
#   课名与章节都没有来源，全是模型补的。计划越具体，危害越大：
#   学生会照着一个不存在的「第 5 章」去找。
#
#   所以这类请求不进模型，先回一句「你在上什么课」。三种出口：
#   导入课表 / 直接点名科目 / 明确说「先按通用节奏排」。
_SUBJECT_WORDS = re.compile(
    r"数学|高数|线代|线性代数|微积分|概率|统计|英语|四级|六级|雅思|托福|"
    r"物理|化学|生物|历史|地理|政治|语文|编程|代码|数据结构|算法|计算机网络|计网|"
    r"操作系统|数据库|编译原理|软件工程|计算机|电路|电子|力学|材料|"
    r"会计|财管|经济|金融|管理|营销|法学|法律|民法|刑法|医学|解剖|药理|"
    r"建筑|制图|设计|美术|音乐|舞蹈|体育|"
    r"考研|考公|教资|公考|竞赛|论文|毕设"
)
# 「XX 学 / 论 / 史 / 原理」这类课名形态 —— 「运筹学」「心理学」都靠它兜住。
# 中文没有词边界，`学` 后面必须排除「学习 / 学校 / 学生」：
#    不然「帮我做个学习计划」会命中「做个学」，把一句普通请求当成点名了科目。
_SUBJECT_SHAPE = re.compile(
    r"[\u4e00-\u9fa5]{2,4}(?:学(?!习|校|生|费|期|分|院|历|位|术|科|会|时|业|年)"
    r"|论|史(?!上|下)|原理|概论|导论)")
# 形态判断会误吞「同学」「开学」这类日常词，它们不代表点名了科目。
_SUBJECT_STOP = re.compile(
    r"同学|开学|放学|教学|自学|助学|退学|休学|复学|转学|升学|留学|游学|求学|"
    r"学院|学科|学术|学会|学期|学时|学分|学业|学位|学历|"
    r"无论|讨论|理论|言论|议论|结论|辩论|论证"
)

# 「先按通用节奏排」是给没有课表的用户的**出口**：说了这句就不再拦。
_GENERIC_OK = re.compile(r"通用|没有课表|没导课表|先随便|随便排|你来安排|自主安排|你定")

_NO_SUBJECT_ANSWER = R.NO_TIMETABLE


# 「学什么」不一定是**课程名**。「每天背50个单词，坚持两周」在空课表下
#   会被判成"没点名科目"，回了「你在上什么课」—— 可背单词根本不需要课表。
#   这类**具体的学习对象**同样满足"我知道要排什么"，不该拦。
#   只收具体的名词，不收"学习 / 复习 / 计划"这种（否则「帮我排个学习计划」
#      也会被放行，那就等于把这道闸拆了）。
_TASK_WORDS = re.compile(
    r"单词|词汇|语法|作文|听力|口语|朗读|背诵|背书|真题|模拟题|错题|刷题|"
    r"笔记|课文|阅读|翻译|写作|课程设计|实验报告|开题|文献|综述|论文|毕设|"
    r"作品集|简历|面试|编程题|算法题|打字"
)


def _names_subject(text: str) -> bool:
    """这句话里有没有点名学什么？「同学」「开学」这类日常词不算。"""
    t = text or ""
    if _SUBJECT_WORDS.search(t) or _TASK_WORDS.search(t):
        return True
    for m in _SUBJECT_SHAPE.finditer(t):
        if not _SUBJECT_STOP.search(m.group(0)):
            return True
    return False


def _wants_plan(goal: str, prev=()) -> bool:
    """这句话是不是**真的要一份计划**（而不是"没接住的问句"）。

    `route_of` 最后落到 `plan` 的句子有两类：
      · 真要计划 —— 「帮我排个计划」「每天背 50 个单词」「改成两周」；
      · 没接住的问句 —— 「收了哪些文档」「考研难吗」「辅导员是谁」。

    后者含「哪些 / 什么 / 吗」，被 `_ASK_PAT` 判成"问得很清楚"，于是
    不进 `unclear`，也一样落到 plan；空课表时就被 `NO_TIMETABLE` 接走，
    回成「你的时间表里没有课……要不要先按通用节奏排」——
    问的是"你肚子里有什么"，答的是"你课表空着"。
    用户就是这么看到的。

    判据直接问 `intent_of`：真在要计划的句子它认得出（`_PLAN_VERBS` /
    学习对象 / 上一轮短追问）。**不要**拿 `_names_subject` 当判据 ——
    「考研」在科目词表里，于是「考研难吗」会被当成要排计划。
    """
    if intent_of(goal, bool(prev)) == "plan":
        return True
    # 「先按通用节奏排 / 你来安排」是明确的出口。它们一般已经判成 plan，
    #   这句留着兜「就按通用的来」这类没有计划动词的说法。
    if _GENERIC_OK.search(goal or ""):
        return True
    # 多轮里的短反应（「这个不行」「就按这个来」「不要了」）：没有问句形态，
    #   是在接**上一版计划**。判成"答不上来"等于把正在改稿的人推开 ——
    #   交给模型，它看得到上一版，知道要改哪。
    #   带问句词的（「收了哪些文档」10 字、「考研难吗」）不算 —— 那是另起一问。
    if (prev and len(goal or "") <= 10
            and not re.search(r"[？?吗呢]|什么|怎么|哪|多少|谁|几", goal or "")):
        return True
    return False


# ---------------------------------------------------------------------------
# 文档追问：「那要多久」「还要带什么」要接着上一轮查
# ---------------------------------------------------------------------------
# 「休学要准备什么材料」→「那要多久」这句单独看，检索 0 命中，系统回
#   「手册里没有写这一条」—— 而上一轮刚答过休学流程。同一段对话里，
#   第一句能答、第二句说不知道，用户会以为系统坏了。
_DOCS_FOLLOWUP = re.compile(
    r"^(?:那|那么|还有|还要|还|另外|然后|接着|这个|那个|它|就这)"
    r"|多久|多长时间|几天|几号|在哪|找谁|要带|带什么|需要带|还要什么|"
    r"要不要|需不需要|可以吗|行吗|怎么弄|怎么办|呢|吗")


# 这些词一出现，说明问的已经是另一件事（课表/天气/待办），别往文档上接。
# 「那明天呢」「那这周末呢」长得像追问，接上文就答成「手册里没写」了。
_DOCS_FOLLOW_DENY = re.compile(
    r"明天|后天|今天|昨天|下周|这周|本周|周末|几点|第几节|有课|没课|空档|待办|天气|食堂")


def _docs_followup(goal: str, prev_goal: str) -> bool:
    """这句是不是在追问上一轮的文档问题？"""
    g = (goal or "").strip()
    p = (prev_goal or "").strip()
    if not g or not p or len(g) > 16:
        return False
    if _DOCS_FOLLOW_DENY.search(g):
        return False
    # 上一轮不是文档题，就没有"接着上文"可言
    if route_of(p) != "docs":
        return False
    if not _DOCS_FOLLOWUP.search(g):
        return False
    # 换了主题就别拼：「转专业怎么办」接在休学后面，拼起来会答成休学
    from services.docs_lexicon import topics_in

    now, before = set(topics_in(g)), set(topics_in(p))
    if now and not (now & before):
        return False
    return True


def _docs_context(goal: str, prev: list) -> str:
    """追问链里该带上的那句文档问题（没有就空串）。

    要沿着 `prev` 往回找，不能只看最后一条：
      「休学要准备什么材料」→「那要多久」→「还要带什么」，
      第三轮的前一条是**追问**、不是文档题，只比对最后一条就断链了。
    """
    for p in reversed(prev or []):
        if route_of(p) == "docs":
            return p if _docs_followup(goal, p) else ""
    return ""


# 「去图书馆复习英语」里，地点只是**去哪儿学**，句子真正的内容是"周六上午复习英语"。
# 不单独识别时，这句话会被 `_is_docs_question` 接走，答成
#   「图书馆一楼总服务台有专座申请…申请时间为每年 2-3 月份」——
#   问的是周六上午怎么复习，回的是一份专座管理办法。
# 只认**没有歧义的学习动作**（复习/预习/背/刷题/做题/写完）。
#   「学习」「自习」太泛：「图书馆适合自习吗」是要评价，不是要排表。
_STUDY_ACT_STRICT = re.compile(r"复习|预习|背诵?|刷题|做题|写完")


# 「句子里至少有一个能读的字」—— `\w` 在 Python 里是 Unicode 感知的，
# 汉字、字母、数字都算，标点与 emoji 不算。
_HAS_WORD = re.compile(r"\w")


def route_of(goal: str, courses: list = None, today=None,
             has_history: bool = False) -> str:
    """把一句话归到六条路之一：
    `schedule_add` / `quick` / `docs` / `explain` / `local_ask` / `plan`。

    存在的意义：**路由器与评测脚本共用同一份判据**。
      评测若自己另写一套判断，测出来的就不是线上跑的那套规则，
      数字再好看也没意义（那是「循环论证」的另一种形式）。

    顺序不是随便排的，每一条都挡过一类真实错误：
      ① 加一条固定安排 —— 结构化解析，命中就必须只写一条，绝不能排成计划；
      ② 单工具直答 —— 「今天天气怎么样」「博文楼在哪」只查一个工具就答得完。
                          必须排在 docs **前面**：「图书馆怎么走」要的是导航，
                          落到文档路会回一句"手册里没写"，那是答非所问；
                          而「图书馆几点开门」问的是规定，被 `_WHERE_NOT` 挡回来，
                          仍然走文档路 —— 这两句只差一个字；
      ③ 学校文档 —— 「休学要什么材料」既不像排表也不像讲方法，
                          但只查手册能答；放在 explain 前面，
                          否则「什么是学分认定」会被学习教练接走；
      ④ 学习教练 —— 求方法/求讲解，不调工具、不排表；
      ⑤ 本地问课 —— 「周四有课吗」是确定事实，算一下就有，不该让模型参与；
      ⑥ 课程细节 —— 「计组是谁教」课表里没有这门课时 local_ask 接不住，
                          但仍只该查一次课表，不该顺带排计划；
      ⑦ 其余 —— 规划 Agent。
    """
    today = today or ddate.today()
    courses = courses or []
    g = goal or ""
    # 只有标点 / 空白 / 表情的句子（"??"、"。"、"😀"）= 什么都没说。
    #   这类若落到 plan：模型会规规矩矩查一遍课表，回「今天有两节课，分别是…」——
    #   用户只打了个问号，收到的却是一段课表播报。
    #   判据只看「有没有一个可读的字」（汉字 / 字母 / 数字），不去枚举标点。
    if not _HAS_WORD.search(g):
        return "unclear"
    if parse_schedule_add(g):
        return "schedule_add"
    # 「上午几点上课 / 课间多久 / 早八几点」问的是全校作息，文档里有官方作息表。
    #   必须排在 quick 前面：`_COURSE_DETAIL_Q` 的「几点上」会把它们判成
    #   「查某门课」，quick 回一句「课表里没有这门课」—— 验证就是这么错的。
    # 「明天几点下课」是「查课表能算出来的一件事」，不是手册题。
    #   必须排在 `is_class_time_question` **前面**：那个函数把「几点下课」
    #     也算成全校作息（它管的是"上午几点上课 / 课间多久"），
    #     体检时这句被答成「学校手册里没有写这一条」，而答案就在课表里。
    #   只收放课时间这一种说法，所以不会抢走「上午几点上课」。
    if _is_class_end_ask(g):
        return "local_ask"
    if is_class_time_question(g):
        return "docs"
    # 快递 / 菜鸟驿站：地图上没有这一类点位，
    #   可《快递收寄指南》写得很全（三个驿站、取件码、地址怎么填、电话）。
    #   这类问句若被 quick 的 place 接走，会答「校园地图上没有收录『快递』这个点位」——
    #   实际手册有答案却说没有。
    #   只要句子里是在问"在哪儿取/怎么取/几点/电话/地址"，一律先查手册。
    if (re.search(r"快递|驿站", g)
            and re.search(r"在哪|到哪|哪里|怎么|几点|电话|取|拿|寄|地址|丢|开门", g)):
        return "docs"
    _qk = quick_kind(g)
    # `course` 也提到了 docs 之前。
    #   「高等数学在哪个教室」被 `_is_docs_question` 判成文档题（它命中"在哪" +
    #   学校事务对象），于是先去检索手册 —— 而答案就在课表里。
    #   `_COURSE_DETAIL_Q` 本身很窄（老师/谁教/哪间教室/几点上），提前不会抢走
    #   真正的文档题：「图书馆几点开门」不含这些词，照旧走 docs。
    # 这里**不列 kind 清单**，直接看 `_qk` 有没有值：
    #   列清单就会漏 —— 加 `clinic` / `venue` 时若忘了补，这两类虽然
    #   `quick_kind` 认得出，却仍旧往下走，最后落到 plan 排一份作息表。
    #   `quick_kind()` 返回非空就等于"只查一个工具能答完"，判据只有它一处。
    if _qk:
        return "quick"
    # 地点 + 明确的学习动作 = **去那儿学**，不是问那儿的规定。
    #   「周六上午去图书馆复习英语」→ 文档路答成「图书馆专座申请」。
    #   判据只看动作词，不猜地点：复习/预习/背/刷题/做题/写完 都不会出现在
    #   "手册里怎么规定"的句子里（那是"要什么材料/几点开门/能借几本"）。
    #   必须先问一句 intent：**求方法的也算"复习"**（「高数怎么复习」），
    #      那句要走 explain —— 放在这里不判 intent，就会被排成一张时间表。
    if _STUDY_ACT_STRICT.search(g) and intent_of(g, has_history) == "plan":
        return "plan"
    if _is_docs_question(g):
        return "docs"
    _it = intent_of(g, has_history)
    # dev 的 intent_of 比 _is_explain 窄（「总是拖延，静不下心」
    #   「这门课老师讲得太快了怎么办」它认不出来），这里取**并集**：
    #   任一判成 explain 就走学习教练，不再落到 plan 去排表。
    if _it == "explain" or _is_explain(g):
        return "explain"
    if _it == "ask" or _LOCAL_CLASS_ASK.search(g):
        if _local_ask_first(courses, g, today):
            return "local_ask"
    # 这里不要再写 `if _qk == "course": return "quick"`：
    #    `course` 已在上面统一返回。留着就是一段永远走不到的死代码，
    #    而"看起来还起了作用"最误导人 —— 删掉。

    # 语料兜底：问法千变万化，词表永远列不全。
    #   验证把 48 篇手册的「常问」共 276 句逐条喂给 route_of：95 句没进文档路
    #   其中「书怎么借」「怎么还书」「能借几本书」「校医院电话」「快递地址怎么填」
    #   这些**手册里明确写着**的问法，被回成「这句我没看懂」甚至排了一份计划。
    #   每篇开头本来就写了「学生是这样问的」，让语料自己判一次，比继续加词准。
    #   两道闸都不能少：
    #     ① 句子得像在问事（`_DOCS_Q_SHAPE`）—— 「下周要考试了」这种陈述不放行；
    #     ② 不能是排计划/求方法 —— 「这周五考试帮我复习」会命中四六级的「考试」，
    #        不拦就会被文档路接走。只有「要带什么/几点/电话/怎么办」这类
    #        确凿的查资料说法（`_DOCS_LOOKUP`）才允许越过 intent 判断。
    if _DOCS_Q_SHAPE.search(g) and (_it != "plan" or _DOCS_LOOKUP.search(g)):
        try:
            from services.docs_fallback import local_doc_hits

            if local_doc_hits(g, limit=1):
                return "docs"
        except Exception as e:                  # noqa: BLE001 —— 兜底失败不影响主路由
            logger.debug("语料兜底判路失败：%s: %s", type(e).__name__, e)

    # **没认出来的话不许掉进排计划**。
    #   route_of 的最后一行若是 `return "plan"`，任何一句认不出的
    #   （乱码、半句话、跟校园无关的闲聊）都会进规划 Agent：它规规矩矩查一遍
    #   课表和空档，再交一份一周作息表。用户读到的是"它很努力"，
    #   可答的不是用户说的那句 —— 而且这份计划具体到时段，真会被照着做。
    #
    #   判据用 intent_of 的兜底（"ask"）：能走到那一步，说明这句里
    #   没有计划动词、没有问事实的词（哪/几点/吗/课表…）、没有学习对象，
    #   也不是「帮我排个计划」这种空壳（空壳要给反问，不能给拒答）。
    #
    #   叫停 / 收尾 / 不想学 / 评价上一版 **不算没认出**：
    #      「别再给我排计划了」收到一句「这句我没看懂」是最糟的回复。
    #      这几类仍旧回 plan，由模型接（它接得住，且不会真排一份新表）。
    # 判据在 services 里（is_unclear），这里只做分流 —— 一句话只认一套规则。
    if is_unclear(g, has_history):
        return "unclear"
    return "plan"



def _local_answer(courses: list, goal: str, today) -> str:
    """AI 不可用时的兜底：能本地答就答，答不了就说清楚没答上来。"""
    got = _local_ask(courses, goal, today)
    return got[0] if got else _LOCAL_ASK_MISS


@router.post("/timetable")
def save_timetable(payload: TimetableUpdate, user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    """保存课表：**只覆盖 payload 涉及的日期区间**，不动其它周的数据。

    直接 delete 该用户全部课程会与三周视图的其他周互相覆盖，
    所以这里只删「本次提交日期范围内的那些天」，再写回新数据。

    区间优先用 `payload.start/end`（前端提交它实际看的那一段），
      推不出来时才退回「课程里最小/最大日期」：
      只按课程推区间会漏删 —— 删掉某天最后一门课、或整段删空之后，
      提交里没有那天的日期，服务端一天都不删，刷新后课又回来了。
    """
    span_from, span_to = payload.start, payload.end
    if span_from and span_to and span_from > span_to:
        span_from, span_to = span_to, span_from
    if not (span_from and span_to):
        days = sorted({c.date for c in payload.courses if c.date})
        if days:
            span_from, span_to = days[0], days[-1]

    # 先校验时间再落库：不可能的时间会让格子印出「25:99」，
    #   还会把空档计算带偏。整批报错比存进去一条看不出来错的数据好 ——
    #   文案指名是哪一条，用户知道去改哪格。
    for c in payload.courses:
        s, e = (c.start or "").strip(), (c.end or "").strip()
        if s:
            ns = _norm_hhmm(s)
            if ns is None:
                raise HTTPException(status_code=400,
                                    detail=f"「{c.name or '这一条'}」的开始时间看不懂"
                                           f"（{s}），应该像 08:10 这样")
            c.start = ns
        if e:
            ne = _norm_hhmm(e)
            if ne is None:
                raise HTTPException(status_code=400,
                                    detail=f"「{c.name or '这一条'}」的结束时间看不懂"
                                           f"（{e}），应该像 08:55 这样")
            c.end = ne
        if c.start and c.end and c.end <= c.start:
            raise HTTPException(status_code=400,
                                detail=f"「{c.name or '这一条'}」的结束时间早于开始时间"
                                       f"（{c.start}-{c.end}）")

    # 保存 = 这段区间整段删了重插，`courses.id` 全部重生。
    #   待办的 course_id 还指着旧 id，不跟着搬就变成悬空引用：
    #   用户只是改了另一门课，所有「已放进时间表」的待办却全变回「未安排」，
    #   而那条活动实际还在课表上 —— 两边对不上，用户没法解释。
    #   这里按 (date, slot_order) 把旧 id 记下来，重插后指到同一格的新 id。
    #   （时间/日期被改掉的那条本来就不再是同一个安排，不搬，符合语义。）
    from models.orm import Todo

    old_ids: dict[tuple[str, int], int] = {}
    if span_from and span_to:
        for cid, cdate, corder in db.query(
                Course.id, Course.date, Course.slot_order).filter(
                Course.user_id == user.id,
                Course.date >= span_from, Course.date <= span_to).all():
            old_ids[(cdate, int(corder or 0))] = int(cid)
        db.query(Course).filter(
            Course.user_id == user.id,
            Course.date >= span_from, Course.date <= span_to,
        ).delete(synchronize_session=False)
    count = _write_courses(db, user, payload.courses)
    if old_ids:
        db.flush()                     # 先拿到新行 id
        new_ids = {(cdate, int(corder or 0)): int(cid)
                   for cid, cdate, corder in db.query(
                       Course.id, Course.date, Course.slot_order).filter(
                       Course.user_id == user.id,
                       Course.date >= span_from, Course.date <= span_to).all()}
        # 映射必须先算完，再一次性落库。整段删插后 id 会被回收复用，
        #   逐条 update 会让后一条把前一条刚写好的 course_id 又改走，
        #   待办最终指到别人的课上 —— 显示「已安排」却删不掉那条。
        remap = {old_id: new_ids[key] for key, old_id in old_ids.items()
                 if key in new_ids and new_ids[key] != old_id}
        if remap:
            hit = (db.query(Todo)
                   .filter(Todo.user_id == user.id,
                           Todo.course_id.in_(list(remap)))
                   .all())
            for t in hit:
                t.course_id = remap[t.course_id]
    db.commit()
    return {"ok": True, "count": count}


@router.delete("/timetable/{course_id}")
def delete_course(course_id: int, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    """按主键删除单条课程 / 活动（只能删自己的）。"""
    n = (db.query(Course)
         .filter(Course.id == course_id, Course.user_id == user.id)
         .delete(synchronize_session=False))
    db.commit()
    if not n:
        raise HTTPException(status_code=404, detail="找不到这条记录，可能已被删除")
    return {"ok": True}


@router.post("/plan", response_model=PlanResponse)
async def generate_plan(req: PlanRequest, user: User = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    """生成学习计划（同步版）。实现见 `_plan_impl`，流式版是 `/plan/stream`。"""
    _check_plan_limit(user)
    return await _plan_impl(req, user, db)


def _check_plan_limit(user: User) -> None:
    """学业规划每次都要调模型（烧 token），按用户限流，防脚本刷。

    放在**两个入口**里各调一次，不放进 `_plan_impl`：流式接口要能回真正的
      429 状态码（在开始推流之前），而不是推一条 error 事件。
    """
    if not _rate_allow(f"plan:{user.id}", limit=20, window_sec=60):
        raise HTTPException(status_code=429, detail="操作太频繁，请稍后再试")


def _sse(event: str, data: dict) -> str:
    """一条 SSE 消息。`event:` 让前端能按类型分派，不用自己猜。"""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/plan/stream")
async def generate_plan_stream(req: PlanRequest, user: User = Depends(get_current_user),
                               db: Session = Depends(get_db)):
    """生成学习计划（**流式**版，`text/event-stream`）。

    ## 为什么要有它

    生成一份计划要 20~40 秒（Agent 要读课表、算空档、再写两千字）。同步接口
    这段时间里前端只能转圈 —— 用户不知道是在干活还是卡死了。

    这里推三种事件：

    - `stage`：**真实**进度。Agent 每跑完一个工具就推一句「算出 7 天共 31.5
      小时空档」，不是定时轮播的假文案；
    - `plan`：最终结果，形状与同步接口一致（`{plan, trace}`）；
    - `error`：失败。前端按「这一次没成」处理，不把半截内容当成计划。

    正文不做 token 级流式：Agent 是**多轮工具调用**，正文要等最后一轮才出现，
      而且出来之后还要过出口质检（可能整份重排）。逐字吐一份随时可能被替换的
      文本，用户会看到文字被整段抹掉 —— 比多等几秒更糟。所以正文一次给全，
      进度用 `stage` 补足。
    """
    _check_plan_limit(user)

    async def event_gen():
        q: "asyncio.Queue[tuple]" = asyncio.Queue()
        t0 = time.perf_counter()
        first_stage = True

        def push(text, event: str = "stage") -> None:
            try:
                q.put_nowait((event, text))
            except Exception:
                pass

        # 骨架与正文走同一个队列：骨架先到（算空档，几百毫秒），
        #   正文随后由模型逐段产生。两种事件用类型区分，前端不必猜。
        task = asyncio.create_task(_plan_impl(
            req, user, db, on_stage=push,
            on_skeleton=lambda d: push(d, "skeleton")))
        try:
            while True:
                if task.done() and q.empty():
                    break
                try:
                    event, payload = await asyncio.wait_for(q.get(), timeout=0.7)
                except asyncio.TimeoutError:
                    # 心跳：反向代理 60 秒没数据就断连，等模型的时候必须喂点东西
                    yield ": ping\n\n"
                    continue
                if event == "skeleton":
                    # 骨架不是模型输出，不计入首字；它的作用是让页面先有内容。
                    yield _sse("skeleton", payload)
                    continue
                # 首字只算**第一段真实进度**，心跳与骨架都不算。
                if first_stage:
                    first_stage = False
                    try:
                        from services import metrics
                        metrics.record_ttft((time.perf_counter() - t0) * 1000)
                    except Exception:            # noqa: BLE001
                        pass
                yield _sse("stage", {"text": payload})
            out = await task
            payload = out.model_dump() if hasattr(out, "model_dump") else {"plan": str(out)}
            yield _sse("plan", payload)
        except asyncio.CancelledError:
            # 用户关页面 / 点走：把还在跑的任务停掉，不要让它在后台白烧一轮模型
            task.cancel()
            raise
        except Exception as e:
            logger.warning("计划流式生成失败：%s: %s", type(e).__name__, e)
            yield _sse("error", {"message": "这次没生成出来（服务没有返回）。"
                                           "再点一次；两次都这样就先刷新页面，"
                                           "课表和已有计划都不会丢。"})

    return StreamingResponse(
        event_gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                 "Connection": "keep-alive"},
    )


async def _plan_impl(req: PlanRequest, user: User, db: Session, on_stage=None,
                    on_skeleton=None):
    """生成学习计划（真正的实现）。

    `on_stage` 是给流式接口用的进度回调：每跑完一个工具就调一次，
    参数是一句**给人看的话**（「算出 7 天共 31.5 小时空档」），不是工具名。

    ## 课表从哪来

    只从数据库读 `Course` 表时，会出现两类「课表明明是空的」的假象：
      1. 用户刚导入课表、还没点「保存课表」—— 数据只在前端内存里，库里是空的；
      2. 用户导入失败（识别没读出来），库里自然也没有。

    这两种情况下 AI 都会一本正经地回答「你还没有添加任何课程，目前你的课表是空的」，
    表现为「刚填的课表白填了」。

    因此**优先用前端传上来的 courses**，库里那份只在「前端没传」时才兜底 ——
    这样「所见即所得」，页面上显示的课表就是 AI 看到的课表。

    ## 课表为空：先问科目，不补全

    大学生的时间结构和中学生完全不同
    （没晚自习、有社团/实习/竞赛、自学占比高、四六级/考研/求职多条线），
    所以**课表为空不是拒绝的理由**。但空课表也意味着「不知道用户在上什么课」，
    直接交给模型，它会自己补出「复习高等数学，完成第 5 章习题」——
    课名和章节都没有来源。

    现在的口径与竞赛包一致（见 `_NO_SUBJECT_ANSWER`）：
    课表为空、这句话里也没点名科目时，先回一句「你在上什么课」；
    用户导了课表、点了科目、或明确说「先按通用节奏排」，才进模型。
    """
    # 提示词注入：入口就拦，不进 Agent。
    #   放在这里而不是两个路由里：同步与流式都走 `_plan_impl`，
    #   一处生效两条路都生效，不会出现「流式漏了」。
    from services import guard
    _inj = guard.scan_injection(req.goal)
    if _inj["block"]:
        logger.warning("规划请求被注入防护拦下：%s", _inj["why"])
        return PlanResponse(plan=R.INJECTION, trace=[])

    # ---- 课表来源：前端优先，数据库兜底 ----
    # 这两条分支不要**手拼 dict**：各漏了一些字段。
    #   DB 那条漏了 `teacher` —— 于是「计组老师是谁」永远答「课表里没登记任课教师」，
    #   而库里每位老师都有名字。这种漏法是**静默**的：取不到就走 else 分支，
    #   不报错、不报警，只是答案变成了一句假话。
    #   现在 DB 那条直接用 `_course_out()`（`/timetable` 出参用的就是它），
    #   课表只有一份形状；前端那条按 `CourseIn` 的字段补齐。
    if req.courses:
        courses = [{
            "date": c.date, "type": c.type or "course",
            "start": c.start, "end": c.end, "name": c.name,
            "teacher": c.teacher or "",
            "location": c.location or c.building or "",
            "building": c.building or "",
            # weeks 必须带上：`_course_on_date` 靠它判断「这周上不上」。
            #   漏掉时一律当"每周都上"，问「下周六有没有钢琴课」会答错。
            "weeks": c.weeks or "",
        } for c in req.courses]
    else:
        rows = db.query(Course).filter(Course.user_id == user.id).all()
        courses = [_course_out(c) for c in rows]

    # 读完课表立刻归还连接。
    #   下面要调模型（10~60 秒），而 `Depends(get_db)` 的连接是一直被
    #   Session 攥着的：QueuePool 默认 5+10，25 个并发同时点「生成计划」时
    #   前 15 个占满池子，其余等 30 秒后抛 `sqlalchemy.exc.TimeoutError` → 500。
    #   这里后面不再碰库，`Session.close()` 会把连接
    #   还给池子；万一以后要在后面加写库，Session 仍可用（会自动重取连接）。
    db.close()

    # 空消息**不替用户编目标**。
    #   不能写 `goal = ... or "全面提升成绩"`：空字符串会被悄悄换成一个
    #   看起来像样的学习目标，接着因为带「成绩」被判成文档题 ——
    #   用户什么都没说，收到的是一段「学分认定怎么申请」外加出处。
    #   前端有 `if (!text) return`（planner-plan.js），所以走到这里只可能是
    #   接口被直接调用、或别的入口忘了判空。明确拒绝，好过替用户说一句用户没说的话。
    goal = (req.goal or "").strip()
    if not goal:
        raise HTTPException(
            status_code=400,
            detail="说一句你想做什么，比如「这周复习数据结构和英语」",
        )
    _req_days_raw = max(1, int(req.days or 7))
    days = min(MAX_PLAN_DAYS, _req_days_raw)
    # 学生画像拼成一句，没有就不提
    who = "".join(x for x in [req.grade.strip(), req.major.strip()] if x)
    who_line = f"我是一名{who}的学生。" if who else "我是一名大学生。"

    # ---- 对话上下文----
    # 用户现在是在**聊天**，第二句往往很短：「改成两周」「再详细一点」「那周末呢」。
    # 这些话单独看没有信息量，必须带上用户前面说过什么才能理解。
    #
    # 只取 **user 原文**，且只取最近 3 轮、每条截断 200 字：
    #    计划正文动不动两三千字，把 assistant 全文回灌进 prompt，
    #    既贵又没用 —— 模型需要知道的是「用户还提过什么要求」，不是再读一遍自己写的计划。
    prev = [str((m or {}).get("content") or "").strip()
            for m in (req.history or [])
            if isinstance(m, dict) and m.get("role") == "user"]
    prev = [p[:200] for p in prev if p and p != goal][-3:]

    # 课表追问的碎片句：「明天有课吗」→「周四下午呢」。
    #   拼回一个完整问句再走路由与本地答题（`_local_ask` 认「周四下午有课吗」）。
    #   只在上一轮确实问课表时拼 —— 否则会把「排计划的时段」当成"查课"。
    if prev and _DAY_WORDS.search(goal) and _DAY_FRAG_Q.search(goal) \
            and _was_timetable_ask(prev[-1], courses or []):
        logger.info("课表追问：%s（上一轮：%s）", goal[:20], prev[-1][:20])
        # 末尾的「呢」要去掉，否则拼出来是「周四下午呢有课吗」
        goal = re.sub(r"[？?。！!\s呢]+$", "", goal) + "有课吗"

    # 食堂追问的碎片句：「食堂有什么好吃的」→「北区呢」。
    #   拼成「北区食堂有什么」交给食堂那条本地路；否则会落到规划 Agent 交一份课表。
    _rm = _REGION_FRAG_Q.match(goal.strip()) if prev else None
    if _rm and _was_canteen_ask(prev[-1]):
        logger.info("食堂追问：%s（上一轮：%s）", goal[:20], prev[-1][:20])
        goal = f"{_rm.group(1)}食堂有什么"

    # 路线追问：「图书馆在哪」→「从博文楼走过去要多久」。
    #   句子里只给了起点（从 X 走），终点是上一轮那个地方。
    #   不补终点时 `_route_points` 会把 X 当终点，答成"要算到博文楼的步行时间，
    #   得先知道从哪走"—— 起点就在句子里，等于没听懂。
    if prev:
        _fm = re.match(r"^(?:从)?([^\s，,。？?]{2,12}?)(?:走过去|走|过去)"
                       r"[^，,。？?]{0,4}?(?:要|得|需要)?\s*(?:多久|多远|几分钟|多长时间)",
                       goal.strip())
        if _fm and re.search(r"从", goal) and "到" not in goal \
                and quick_kind(prev[-1]) == "place":
            _dest = _place_text(prev[-1])
            if _dest and _dest != _fm.group(1):
                logger.info("路线追问：起点 %s，终点沿用 %s", _fm.group(1), _dest)
                goal = f"从{_fm.group(1)}到{_dest}要多久"

    # 「那我下午去哪自习」：问的是**去哪儿自习**，不是某个楼在哪。
    #   落进地点题会拿"那我下午"去查楼名表，回「表里没有『那我下午』」。
    if _STUDY_SPOT_Q.search(goal):
        return PlanResponse(plan=R.STUDY_SPOT, trace=[])

    ctx_line = ""
    if prev:
        ctx_line = ("这是连续对话。在这条之前，用户还说过："
                    + "；".join(f"「{p}」" for p in prev)
                    + "。请结合前后语境理解这一次的要求"
                      "（例如「改成两周」是在改天数，「再细一点」是在改详略）。")

    # 回答下面那排「追问胶囊」里有一句「把刚才那份计划记成待办」——
    #   其中"刚才那份"在模型眼里是空的（它只看得到聊过什么，看不到自己早前写了什么）。
    #   所以出现**指代词**时，额外带上早前回答的节选。
    #   只在出现指代词时带、且只带 600 字：计划正文两三千字，
    #      每轮都回灌既贵又没用 —— 模型需要的只是"这些"指哪几条任务。
    # **反馈句（太重了/太满了/松一点）也必须带**。
    #   不带的后果：输入里说「太满了」，模型看不到上一版，于是从零重排 ——
    #   排出一份 08:00-09:00 学英语 + 每天一行「09:40-10:00 休息」的东西，
    #   比早前那份还乱。它需要看到"要改的是这一份"。
    prev_ai = [str((m or {}).get("content") or "").strip()
               for m in (req.history or [])
               if isinstance(m, dict) and m.get("role") == "assistant"]
    last_ai = prev_ai[-1][:600] if prev_ai else ""
    _need_prev_ai = (any(w in goal for w in
                         ("这些", "这个", "上面", "刚才", "那份", "这份", "前面"))
                     or bool(feedback_kind(goal, True)))
    if last_ai and _need_prev_ai:
        if ctx_line:
            ctx_line += "\n"
        ctx_line += ("你上一轮回答的节选（用来判断「这些 / 刚才那份」指什么，"
                     "以及用户说「太满了」时要改的是哪一份）：\n" + last_ai)

    # 「只改一个条件」的短句（「太满了，改成一小时」）：把「改了什么、
    #   哪些必须沿用」写成一条硬约束。不然模型容易连科目一起换掉。
    from services.dialog_state import constraint_note
    _ds_note = constraint_note(goal, prev)
    if _ds_note:
        ctx_line = (ctx_line + "\n" if ctx_line else "") + _ds_note
        logger.info("多轮约束：%s", _ds_note[:80])

    # ---- 交给 Agent（function calling）去查、去排 ----
    #
    # 这里**不自己拼一大段提示词**，而是「给模型工具、让它自己查」。
    #   它手上有 7 个工具：查课表 / 查节次作息 / 算空闲时段 / 查地点归属 / 查天气 /
    #   建待办 / 查待办，先调工具拿到事实、再动笔排计划。实现见 services/study_agent.py。
    #
    #   为什么用工具而不是把课表塞进提示词：
    #   「未来 7 天哪天第几节有空」这种**日期算术 + 区间合并**是语言模型最不擅长的
    #   部分，压在它身上就会排出"上课时间和自习时间打架"的计划。
    #   空档由 find_free_slots **算出来**，跟课表页用的是同一套节次数据。
    #
    #   课表为空时由上面的 `_NO_SUBJECT_ANSWER` 先拦一道（问「你在上什么课」）；
    #   放行之后（导了课表 / 点名了科目 / 要通用节奏）Agent 才按
    #   「没排课的大学生的一天」给通用节奏 —— 它不会因为空课表拒答。
    # 先判「是不是往时间表里加一条固定安排」。
    #
    #   这句话里的「排 2 周」说的是**这条安排重复几周**，不是"排一份两周的学习计划"。
    #   若被 `_PLAN_VERBS` 的「排」抢走，会判成 plan，于是模型排了一整天：
    #   钢琴课练习 / 复习高数 / 预习线代 / 自习 —— 用户要的只有一行。
    #
    #   放在调模型之前：认出来就直接写库回一句话，一秒结束，也不用赌模型听不听话。
    # 寒暄/道谢/应声：一句话直接回，**不进 Agent**。
    #   放在所有分支最前面 —— 「你好」既不查课表、也不查文档、更不排计划。
    #   不短路时这一句要 34 秒、1 万 token、两次工具调用。
    _st = small_talk(goal)
    if _st:
        return PlanResponse(plan=_st, trace=[])
    # 情绪表达：先接住人。放这里是因为它和寒暄同一性质 ——
    #   一句话就能答完，**不该进 Agent**（进了就会被当成"要排计划"）。
    _mr = mood_reply(goal)
    if _mr:
        return PlanResponse(plan=_mr, trace=[])

    # 「把刚才那份计划记成待办」：上一屏那份计划就在 history 里，
    #   直接读出来写库，一秒结束。这也是页面胶囊里的一颗 ——
    #   点了必须真做到，否则它就是个死胡同（见 _apply_plan_todos 的注释）。
    _todo_done, _todo_txt, _todo_tr = _apply_plan_todos(db, user, goal, req.history)
    if _todo_done:
        return PlanResponse(plan=_todo_txt, trace=_todo_tr)

    if intent_of(goal, bool(ctx_line)) == "add":
        _done, _txt, _tr = _apply_schedule_add(db, user, goal, ddate.today())
        if _done:
            return PlanResponse(plan=_txt, trace=_tr)

    # 从竞赛树同步「第六类路」+「学校规定问答」。
    #
    #   发现的三条错都在这里：
    #     · 「今天天气怎么样」→ 调了 get_weather + get_timetable + find_free_slots；
    #     · 「博文楼在哪」 → 正确工具一个没调，最后交出一份作息计划；
    #     · 「休学要准备什么材料」→ 同上，编了一份假日程。
    #   根因：这几句连本地五条路都不匹配，只能落 plan，而 plan 的入口就是
    #   「先把课表和空档查一遍」。
    #
    #   `route_of()` 是**唯一判据**（评测脚本也读它），下面只按它分派，
    #     不再各自重复判断 —— 免得哪天改了一处、另一处还是老逻辑。
    # 两类"不做"要排在路由之前：路由会把它们送去 explain / docs，
    #    于是用户收到一段方法或流程，而本项目该说的是"这一步我不做"。
    if _HEALTH_Q.search(goal):
        return PlanResponse(plan=R.HEALTH, trace=[])
    if _OUTSOURCE.search(goal):
        return PlanResponse(plan=R.OUT_OF_SCOPE, trace=[])
    if _MY_GRADE.search(goal) and not _GRADE_ASK_RULE.search(goal):
        return PlanResponse(plan=R.personal_grade("成绩"), trace=[])

    # 问「校园地图在哪」—— 问的是**本应用的一页**，不是文档题也不是排计划。
    #   验证这句 route_of 判成 plan，于是模型去查课表排了一份学习计划。
    #   答案是个常量的入口位置，没有理由经过模型。
    #   「地图上图书馆在哪」这类问的还是位置，不能被这条接走 ——
    #      所以只认「地图」后面紧跟"在哪/怎么打开/入口"的写法。
    if _MAP_ENTRY_Q.search(goal):
        return PlanResponse(plan=R.MAP_ENTRY, trace=[])
    # 「有没有人捡到我的伞」→ **真的去公告板查一遍**，只查还没解决的招领启事。
    #   这句若被入口分支接走，回的是「怎么发启事」，而问的人想知道
    #   「有没有」，不是流程。
    #   放在入口分支之前：两句都含「捡到」，顺序反了就永远查不到库。
    if _LOST_ASK.search(goal) and not _LOST_NOT.search(goal):
        try:
            _lost_hit = lostfound_search.answer(db, goal)
        except Exception:      # 公告板查不出来不该让整轮对话 500：下面还有入口文案
            logger.warning("失物招领检索失败，回入口文案", exc_info=True)
            _lost_hit = None
        if _lost_hit:
            return PlanResponse(plan=_lost_hit, trace=[])
    # 「我手机丢了」→ 失物招领页（入口 + 两种启事怎么写）。
    #   漏掉时落 unclear，丢东西的人会收到「这句我没看懂」。
    if _LOST_Q.search(goal) and not _LOST_NOT.search(goal):
        return PlanResponse(plan=R.LOST_FOUND, trace=[])

    # 整块没收录的话题（保研条件、军训、体测、学院数…）：这类句子常常连
    #   `route_of` 都认不出来 —— 「学校有几个学院」判成 unclear，回的是
    #   「这句我没看懂要做什么」，可这句话实际看懂了，是本项目没这个数。
    #   `ask_docs` 里也有一道同样的拦截，但只有判成 docs 才走得到；这里补在
    #   路由之前，让「确实没有收录」在每一条路上都说得出来。
    # 只拦**问事实**的句子：「军训期间怎么挤时间复习」也含「军训」，
    #   但那是要排计划（intent=plan）—— 拦下来回一句"军训安排没收录"，
    #   等于没答用户真正问的事。判据用现成的 `intent_of`，不另写正则。
    _topic = _no_doc_topic(goal)
    # 「在哪 / 怎么走」问的是**位置**，交给 quick 的 place 分支：
    #   `_NO_POI` 会明确说"地图上没有收录这个点位"，并给该问谁。
    #   否则「健身房在哪」收到的是"手册里没有写具体流程"—— 问位置的人不需要流程，
    #   而且这句话听起来像在说"这东西不存在"。
    if (_topic and (intent_of(goal) != "plan" or _FACT_ASK.search(goal))
            and quick_kind(goal) not in ("place", "route")):
        return PlanResponse(plan=R.docs_no_topic(*_topic), trace=[])

    _route = route_of(goal, courses, ddate.today(), bool(ctx_line))
    # 追问上一轮的文档题：「那要多久」「还要带什么」这类句子本身不像文档题
    #   （没有"手续/材料/规定"这些对象词），route_of 会判成 plan，
    #   于是模型去查课表排计划 —— 问的是手续时限，收到的是一周作息表。
    #   只在 plan 上兜这一道：quick / local_ask 判得比这更具体，别抢。
    _docs_ctx = _docs_context(goal, prev)
    if _route == "plan" and _docs_ctx:
        logger.info("文档追问接上文：%s（上一轮：%s）", goal[:20], _docs_ctx[:20])
        _route = "docs"
    _qk = quick_kind(goal)
    # **不再抄一份集合**，直接看 `_route`。
    #
    #   不要再写 `if _qk in ("weather", "place", "campus", "clock"):`：
    #   等于把 `route_of()` 里那句判据手抄一遍。抄一次就会漏一次：
    #     · 加 `clock` 时漏了 → 问「现在几点」被答成「今天天气阴 26℃」；
    #     · 今天加 `courselist` / `course` / `todo` 时又漏了 →
    #       「这学期有哪几门课」「计组老师是谁」「我明天有什么待办」本来都判对了，
    #       却在这里被放行，最后仍旧落到 plan 去查课表和空档。
    #   `_route == "quick"` 已经**就是**那个判断（route_of 只在 `_qk` 命中时回 quick），
    #   所以这里只需要转发。判据只有一份，才配叫"唯一判据"。
    if _route == "quick":
        return await _quick_reply(_qk, goal, db, user, courses,
                                  avoid=last_ai,
                                  prev_goal=(prev[-1] if prev else ""))

    # 「没看懂」：直接给固定文案，**不调模型、不查工具**。
    #   交给模型它一定会试图"做点什么"——它在规划 Agent 里的人设就是排表，
    #   于是又绕回那份一周作息表；而且白花一次工具调用与十几秒。
    if _route == "unclear":
        return PlanResponse(plan=R.UNRECOGNIZED, trace=[])

    if _route == "docs":
        # 手册查不到时 ask_docs 自己会给固定拒答口径，不会再往下走到排表。
        # trace 一起带回去：`hit=False` 让前端把这一步画成灰点（查过、没有），
        # 命中的原文片段折在「查看依据」里 —— 只回一句结论，学生无法核对。
        # 追问（「那要多久」「还要带什么」）带上一轮原句一起检索，
        #   否则这句单看是废句，会答成「手册里没写」。
        _docs_plan, _docs_tr = await ask_docs(goal, context=_docs_ctx)
        return PlanResponse(plan=_docs_plan, trace=_docs_tr)

    # **问「哪天有没有课」本地先答，不给模型发挥的机会**。
    #
    #   只做到「AI 不可用时才本地答」不够：AI 在线时这句话仍然由模型自由发挥。
    #   它答的是
    #   「今天没有安排课程」—— 问的是**周四**。
    #   它自己那一步工具调用查的实际是 10-22，答案还是今天，说明这类问题
    #   根本不该让模型参与：哪天有课是确定事实，课表算一下就有。
    #
    #   只接管**窄口径**的问课（见 _LOCAL_CLASS_ASK），而且必须点名了日期；
    #      「这周哪天空」这类需要归纳的问法仍然交给模型。
    # 「下周的课程安排」这类**问法**里带「安排」二字，
    #    intent_of 会判成 plan（它把「安排」当动词），于是根本没走到本地答课。
    #    所以这里放一道"口径命中就试一下"：_local_ask_first 自己还会要求**点了日期**，
    #    所以「帮我排一下课表」这种没日期的仍然交回模型，不会被抢。
    # 「求方法 / 求讲解」走**学习教练**，不进规划流水线。
    #
    #   问「高数怎么复习」「我记不住单词怎么办」「这个题我不会」要的是方法，
    #   不是时间表。规划 Agent 的人格（SYSTEM_PROMPT 全在讲工具和分天计划）
    #   答不了这类问题，所以这里走 COACH_PROMPT：不调工具、不排表、
    #   讲方法 + 一个例子 + 今天的第一步。
    #   AI 不可用时用 local_coach 兜底（按话题给三条可执行建议），不留空。
    if _route == "explain":
        _coach = await ask_coach(goal, who_line=who_line, context=ctx_line)
        return PlanResponse(plan=_coach or local_coach(goal), trace=[])

    # 作息类目标（「帮我调整作息，早睡早起」）：不排学习、不查空档，
    #   直接给一张按天推进的作息表。早于「课表为空先问科目」那道闸 ——
    #   刚到的新生课表还是空的，可作息表和课表没关系。
    if _route == "plan" and is_habit_goal(goal):
        return PlanResponse(
            plan=_habit_plan(goal, days, ddate.today()),
            trace=[{"tool": "local", "args": {}, "ok": True,
                    "summary": "按目标排作息（不涉及课表）"}])

    # 运动类目标（「我想每天跑步半小时」）：同一类问题 —— 排学习计划那套
    #   （课表空档 + 科目 + 刷题动作）对跑步一句都对不上，降级后印的是
    #   「专项突破 —— 挑最弱的一块集中攻」「综合题 —— 做跨章节的大题」。
    #   这里直接给运动表，每天一段、按课表避开上课时段。
    if _route == "plan" and is_sport_goal(goal):
        return PlanResponse(
            plan=_sport_plan(goal, days, ddate.today(), courses),
            trace=[{"tool": "local", "args": {}, "ok": True,
                    "summary": "按目标排运动表（避开上课时段）"}])

    if _route == "local_ask":
        _la = _local_ask_first(courses, goal, ddate.today())
        if _la:
            return PlanResponse(plan=_la[0], trace=_la[1])

    # 这里不要再写 `if _qk == "course": return await _quick_reply(...)`：
    #    `course` 归到 `_route == "quick"` 统一处理，这段永远走不到。
    #    留着的死代码最坏的地方不是占行数 —— 是让人以为它还在起作用，
    #    以后改 course 的分支会改到这里，然后发现"怎么改了没反应"。

    # 落到 plan ≠ 要排计划：先分清这句话到底在问什么。
    #
    #   `route_of` 最后落到 plan，只说明"别的路都不认它"。可「哪些 / 什么 / 吗」
    #   这类问句被 `_ASK_PAT` 判成"意思很清楚"，于是也不进 `unclear` ——
    #   一路落到 plan，再撞上下面那道空课表闸，就被答成
    #   「你的时间表里没有课……要不要先按通用节奏排」。
    #
    #   实测：「收了哪些文档」「你都知都哪些学校规定」收到的就是这句。
    #   问的是"你肚子里有什么"，答的是"你课表空着" —— 这不是措辞问题，
    #   是把人问的事换成了另一件。这一道**与课表有没有课无关**：
    #   有课表的人问同一句，也不该收到一份计划。
    if _route == "plan" and not _wants_plan(goal, prev):
        return PlanResponse(plan=R.NOT_COVERED, trace=[])

    # 课表为空且没点名科目 -> 先问「你在上什么课」，不排计划。
    #   走到这里说明确实是在要计划（不是问课、不是查手册、不是问方法）。
    #   若直接进模型，它只能按"大学生常见课"补全，于是一个刚注册、还没导课表的
    #   学生会收到「复习高等数学，完成第 5 章习题」—— 课名和章节都是编的。
    #   与竞赛包同一口径，出口有三个：导课表 / 点名科目 / 明确要「通用节奏」。
    if (_route == "plan"
            and not any((c.get("name") or "").strip() for c in courses)
            and not _names_subject(goal)
            # 判据：**上一轮点过名也算**。
            #   空课表的新用户第一句「这周末复习高数」能正常排出计划；紧接着
            #   一句「改成下周」，这句自身没有科目名，于是被拦成
            #   「你的时间表里没有课…先导入课表」—— 第一句能排、第二句断掉，
            #   而用户说的是「把刚才那份改到下周」，科目就在上一条消息里。
            #   `prev` 已经只留最近 3 轮 user 原文、每条截断 200 字。
            and not any(_names_subject(p) for p in prev)
            and not _GENERIC_OK.search(goal)
            and not any(_GENERIC_OK.search(p) for p in prev)):
        return PlanResponse(
            plan=_NO_SUBJECT_ANSWER,
            trace=[{"tool": "get_timetable", "args": {}, "ok": True,
                    "summary": "读到 0 条课程/活动"}])

    # 「太满了 / 松一点」是对**上一版计划**说的。上一轮如果是反问
    #   （"想主攻哪门课？"），就没有可改的那一份 —— 交给模型会生成一版新的，
    #   还写着"已按用户的要求放松"，正文却是一条凭空冒出来的计划。
    _SLOTS_IN_TEXT = re.compile(r"\d{1,2}:\d{2}\s*[-–—~至到]\s*\d{1,2}:\d{2}")
    if (_route == "plan" and feedback_kind(goal, bool(ctx_line)) == "less"
            and last_ai and len(_SLOTS_IN_TEXT.findall(last_ai)) < 2):
        return PlanResponse(plan=R.NO_PLAN_TO_SLIM, trace=[])

    # 「今晚八点能干什么」：这一段已经过去了（晚上十一点问晚上八点）就直说，
    #   不进模型 —— 它只会照样排出一份"晚上八点开始"的计划，而那时人该睡了。
    _focus = parse_focus_window(goal)
    if _focus and _focus.get("expired"):
        _now = datetime.now()
        _nowtxt = _now.strftime("%H:%M")
        # 今天还剩多少：至少 1 小时才值得提，22:00 收工（跟单点时段同一把尺子）。
        _nm = _now.hour * 60 + _now.minute
        _rest = ""
        _rest_start = max(_nm + 15, 18 * 60)
        _rest_start = (_rest_start + 4) // 5 * 5        # 对齐到 5 分钟
        if _nm < 22 * 60 and 22 * 60 - _rest_start >= 60:
            _rest = "%s-%s" % (_hhmm(_rest_start), _hhmm(22 * 60))
        return PlanResponse(plan=R.focus_expired(_nowtxt, _focus.get("label"), _rest,
                                                 late=bool(_focus.get("late"))),
                            trace=[])

    # 两段式输出：先把「哪天有几个空档」推给前端，模型正文随后到。
    #   空档是算出来的（与 find_free_slots 同一份实现），几百毫秒就能拿到，
    #   用户先看到骨架，再等正文 —— 感知等待从 20 秒降到 1 秒内。
    #   只在流式入口传了回调时才发；同步接口没人在听，不做无用功。
    if on_skeleton:
        try:
            _sk_days = max(1, min(MAX_PLAN_DAYS, _plan_days_of(goal, days)))
            _sk_start = _plan_start_of(goal)
            _sk = free_slots(courses, _sk_start.isoformat(), _sk_days)
            _sk_out = []
            for _row in (_sk.get("days") or []):
                _d = str(_row.get("date") or "")
                try:
                    _wd = "一二三四五六日"[ddate.fromisoformat(_d).weekday()]
                except ValueError:
                    _wd = ""
                _slots = [{"start": x.get("start"), "end": x.get("end")}
                          for x in (_row.get("free") or []) if not x.get("meal")]
                _sk_out.append({"date": _d, "weekday": _wd, "slots": _slots[:4]})
            on_skeleton({"days": _sk_out})
        except Exception as e:                   # noqa: BLE001 —— 骨架失败不影响正文
            logger.warning("空档骨架生成失败（不影响计划）：%s: %s",
                           type(e).__name__, e)

    # 记下开始时刻：质检重排会再调一次 Agent，两次加起来不能超过网关的 60 秒。
    #   单独给 55 秒余量，重排那次只拿剩下的（`deadline` 参数）。
    _agent_t0 = time.monotonic()
    plan, trace = await run_study_agent(
        db=db, user=user, courses=courses, goal=goal, days=days, who_line=who_line,
        context=ctx_line,
        # 「太满了」这类反馈句不带日期，要沿用上一版那份的窗口（见 run_study_agent）
        prev_goal=prev[-1] if prev else "",
        deadline=_agent_t0 + 55,
        on_stage=on_stage,
    )
    # `_degraded` 一置位，后面就**不许再调模型**。
    #   走到这里说明模型这一轮没给出计划（超时 / 只吐了几行 / 把工具调用当答案），
    #   下面 `_local_plan` 那份是本地模板。模板本身必然"每天同一套、段落还长"——
    #   出口质检一判就不过，于是又去重排一次，再等 42 秒拿到同一个超时。
    #   例：一次「这两周把六级过了」白等 92 秒，两次都是模板。
    _degraded = not plan
    if _degraded:
        # 埋点：降级到本地模板时留一行带前缀的日志。
        #   这条路径**不报错、不返回空**，用户拿到一份看起来正常的计划 ——
        #   也正因如此，出问题时无从判断「是提示词不行，还是模型这轮根本没回」。
        #   日志里带上目标和天数，配合 `plan_degraded` 前缀可以直接 grep。
        logger.warning("plan_degraded goal=%r days=%s（模型这轮没给出计划，改用本地模板）",
                       goal[:40], days)
    if not plan:
        # 单点时段排不出来时，**不能**落到 `_local_plan`：那是按天排的一周模板，
        #   对着「今晚八点能干什么」交一份七天计划，比直说"排不出来"更糟。
        if _focus:
            return PlanResponse(plan=focus_fallback(
                _focus, _goal_subject(goal, courses) or ""), trace=trace)
        # **问事实不能拿一份计划来回答**。
        #   问句：「周四有没有课」，AI 超时后兜底无条件排了「未来 1 天安排」，
        #   还顶着「大学生没有排课的一天」的通用作息 —— 用户要的只是一句"没有课"。
        #   课表就在手上，本地算一下就准，不该这时候还去编一份计划。
        if intent_of(goal, bool(ctx_line)) == "ask":
            return PlanResponse(plan=_local_answer(courses, goal, ddate.today()),
                                trace=trace)
        # 两级降级：AI 不可用时，落到本地规则拼接，保证功能始终可用。
        # 此时 trace 为空（一个工具都没真跑过），前端不会渲染「调用记录」那一段。
        # 降级版也必须尊重「用户点名的日期」—— 否则 AI 一超时，
        #   「排 20-21 号」就变成了从今天起两天，日期完全不对。
        _rng = parse_date_range(goal, ddate.today())
        # 天数也要跟 AI 版一致：「坚持两周」在 run_study_agent 里被认成 14 天，
        #   但兜底这条路上 `days` 还是前端传来的 7 —— 于是 AI 一超时，
        #   用户看到的又是一份 7 天计划（两周的计划降级后只剩 7 天）。
        # 统一走 `_plan_days_of`，「这周」在晚上不会只剩今天一天。
        _days = _plan_days_of(goal, days)
        _dw_local = parse_daily_window(goal)
        plan = _local_plan(courses, goal, max(1, min(MAX_PLAN_DAYS, _days)),
                           start=_plan_start_of(goal),
                           window=((_dw_local["lo"], _dw_local["hi"])
                                   if _dw_local else None))

    # 目标说「背单词」，模型排了一周的专业课（实测两次：七行里
    #   一个「单词」都没有，全是操作系统 / 体育 / 人工智能导论）。这不是措辞问题，
    #   是答了别的题。整份计划一次都没提目标里的东西时，改用本地背单词节奏 ——
    #   它至少每天说的都是同一件事（词表 → 分组记 → 抽查）。
    # 只认"有没有提到"不够：计划里**有**"背单词"三个字，动作却全是应试卷式
    #   （「搭框架」「基础题」「专项突破」「综合题」「限时自测」「只重做错题」）——
    #   科目对了、动作没对。所以要同时看动作配比。
    _words_goal = (not _degraded and _fallback_kind(goal) == "words")
    if plan and _words_goal and _words_plan_off(plan):
        logger.info("AI 计划跑题（背单词目标排成了应试卷），改用本地背单词节奏"
                    "（goal=%s）", goal[:24])
        _wd_rng = parse_date_range(goal, ddate.today())
        _wd_days = _plan_days_of(goal, days)
        _wd_dw = parse_daily_window(goal)
        plan = _local_plan(courses, goal, max(1, min(MAX_PLAN_DAYS, _wd_days)),
                           start=_plan_start_of(goal),
                           window=((_wd_dw["lo"], _wd_dw["hi"]) if _wd_dw else None))
        # 这份是本地拼的（空档已算好），后面那些"剪/挪/补"对它只有害处。
        _degraded = True

    _recipe = parse_time_recipe(goal)

    # 出口质检：查出「七天同一套 / 占位 / 排太满」时，带着具体缺陷重排一次。
    #
    #   为什么放在这里（而不是提示词里再写一条）：
    #     提示词已经在用最重的口气说「写明学哪一章、做哪类题」「每段不超过 2 小时」，
    #     模型交回来的仍然是七天一样的两行「复习数据结构」。它不是不听，
    #     是**没有"这一份能不能照着做"的判断力** —— 提示词管不了这件事，
    #     只能在出口查一遍，把「哪里不行」原样递回去让它重写。
    #   只重排一次：第二次仍差就照常返回。用户等两轮模型已经是极限，
    #      再试第三次不如让用户说一句「再具体一点」。
    #   用户自己给了「时间配方」时不重排：那是用户定的节奏，本项目改内容等于改用户的表。
    #   问事实（「周四有没有课」）不重排：那不是计划，没有"内容空泛"一说。
    # 这份计划"应该覆盖几天"：与 Agent 同口径（话里点名的日期/时长优先）。
    #   放在块外面 —— 下面的「本地补漏天」也要用。
    _rng_need = parse_date_range(goal, ddate.today())
    # 先取「用户真正要的天数」（不截断），再压到 7：两者不同就说明被截断了，
    #   末尾要补一句说明，不能静悄悄少排几周。
    _need_raw = _plan_days_of(goal, _req_days_raw, limit=999)
    _need_days = min(MAX_PLAN_DAYS, _need_raw)
    if (plan and trace and not _recipe and not _degraded
            and intent_of(goal, bool(ctx_line)) != "ask"):
        # 先做零成本的就地修剪：「自由学习，复习操作系统」剪成「复习操作系统」。
        #   验证，考研那份 12 条占位全带真内容 —— 重排一次救不回来
        #   （弱模型重排还是这副样子，用户白等 40 秒），剪掉占位头就够了。
        #   修剪后往往就过质检，不用再等一轮模型。
        plan = repair_placeholder_heads(plan)
        # 「基础题，做基础题」这种同一短语紧邻重复：逐字判重抓不到（前后两截不同），
        #   只能在文本层削掉，不补内容。
        plan = strip_echo_phrases(plan)
        # 纯占位行（工作日的「自由学习」）直接删：质检会打回，但重排一次
        #   救不回来（弱模型还是这句），删掉比印着更像人排的。
        plan = drop_placeholder_lines(plan, ddate.today())
        # 今天已经过完的段先删掉，再判"空天"：晚上十点看一份下午三点的安排
        #   是最刺眼的那种错。
        plan = strip_past_segments(plan, _plan_start_of(goal))
        # 删完出现空天（只剩日期标题）就把标题也去掉 —— 空标题像"漏排了"。
        plan = drop_empty_days(plan, ddate.today())
        _issues, _hard = review_plan(plan, courses, _need_days, ddate.today(), goal)
        # 只差一两天时**不重排**：同一份东西重排，模型会卡在超时（
        #   验证两次都「GLM 请求超时」），用户白等二十多秒还是少一天。
        #   补天在下面本地做（`_fill_missing_days`），不用等模型、结果还更稳。
        _gap = 0
        for _x in _issues:
            _m = re.match(r"只排了 (\d+) 天，要求的是 (\d+) 天", _x)
            if _m:
                _gap = int(_m.group(2)) - int(_m.group(1))
        _only_short = bool(_issues) and all(x.startswith("只排了") for x in _issues)
        # 重排一次要「再读一遍课表 + 重新写全文」，实测 25~40 秒。剩余时间不够时
        #   那一轮注定死在读超时上（日志里 11 秒 / 17 秒两次超时都是这样），
        #   用户白等十几秒，拿到的仍是这一版 —— 那就不排了，直接交。
        _replan_left = (_agent_t0 + 55) - time.monotonic()
        if _hard and not (_only_short and 0 < _gap <= 2) and _replan_left < 28:
            logger.info("剩余 %.1f 秒不够重排一次，按第一版交（本地已修剪）：%s",
                        _replan_left, " / ".join(_issues)[:120])
        elif _hard and not (_only_short and 0 < _gap <= 2):
            logger.info("计划自检未通过（重排一次）：%s", " / ".join(_issues)[:160])
            # 重排会**再走一遍同样的工具**（读课表、算空档），进度条看着像倒回去了。
            #   必须先说一句为什么 —— 否则无法区分是卡住还是前一条进度无效。
            #   这一步实测要 40 秒上下，是整个等待里最长的一段。
            if on_stage:
                try:
                    on_stage("这一版有几处不合适，正在重排一次")
                except Exception:            # noqa: BLE001 进度回调不能拖垮生成
                    pass
            try:
                from services import metrics
                metrics.bump("qc_fail")
            except Exception:                # noqa: BLE001
                pass
            _note = plan_fix_note(_issues)
            # 「只排了 N 天」这种，光说"要求 3 天"没用 —— 模型会按目标里的日期
            #   自己定天数（「明天要交」它只排明天）。把**具体的日期区间**写给它。
            if any(x.startswith("只排了") for x in _issues):
                _rng_start = _plan_start_of(goal)   # 截止日不是起点（同 _plan_start）
                _note += ("\n\n这次的日期区间是 **%s 到 %s**（共 %d 天），"
                          "每天一行日期，一天都不许漏。"
                          % (_rng_start.isoformat(),
                             (_rng_start + timedelta(days=max(0, _need_days - 1))).isoformat(),
                             _need_days))
            _plan2, _trace2 = await run_study_agent(
                db=db, user=user, courses=courses, goal=goal, days=days,
                who_line=who_line, context=ctx_line,
                prev_goal=prev[-1] if prev else "",
                fix_note=_note,
                # 同一个 deadline：重排不是"再来 50 秒"，是把首次剩下的时间用掉
                deadline=_agent_t0 + 55,
                on_stage=on_stage)
            # 拿不到就保留第一版 —— 重排失败不该让用户手上的东西变少。
            # 拿到了也要看一眼：重排是为了修硬伤，不是重写一份。实测重排有时会
            #   **缩水**：「期末数据结构冲 90 分」第一版 19 段，重排后 7 天各 1 段，
            #   还混进了课表里别的课 —— 那比第一版的重复更不像一份计划。
            #   段数掉到七成以下就当重排走偏了，留第一版。
            if _plan2:
                _n1, _n2 = _count_slots(plan), _count_slots(_plan2)
                if _n2 * 10 >= _n1 * 7:
                    plan, trace = _plan2, _trace2
                else:
                    logger.info("重排版缩水（%d → %d 段），保留第一版", _n1, _n2)
            # 不管重排成没成，都把「同一天里逐字重复三遍以上」的行压成一条。
            #   两种情况都见过：重排没拿到（模型超时，约三分之一），用户手上还是
            #   一次四行「复习数据结构」；重排成功也照样留下「重做错题」×3。
            #   这一步不调模型、不改内容，只删掉多余的那几行 —— 四行一字不差，
            #   既没有信息量，还让人以为真给用户排了四段。
            #   重排的产出也可能带「自由学习，X」占位头 —— 同样先修剪。
            plan = strip_past_segments(plan, _plan_start_of(goal))
            plan = strip_echo_phrases(plan)
            plan = drop_empty_days(
                drop_placeholder_lines(
                    collapse_same_day_dups(repair_placeholder_heads(plan),
                                           ddate.today()),
                    ddate.today()),
                ddate.today())

    # AI 少写了几天时，本地补上缺的那几天（例：重排两次都卡在
    #   「GLM 请求超时」，用户白等二十多秒，拿到的还是两天）。
    #   这一步放在**最后**（见下面 `_fill_missing_days` 的调用）：中间还有
    #      `_fix_untimed_tasks`（会删掉没有时间的行）和 `drop_empty_days`
    #      （会删掉只剩标题的那天）—— 先补会被它们清掉。

    # 整天被复制：重排一次也可能交回同一份（弱模型没有"往前推进"的概念）。
    #
    #   实测「这周把大学物理复习一遍」：第 4 天的两段和第 2 天**一字不差**
    #   （只差时段），自检已经打回重排，回来的还是同一份。再等一轮没有意义 ——
    #   而这份东西照着做就是原地踏步。这里只换"做什么"，**时间与科目不动**
    #   （那是模型按课表算出来的）。
    #   本地兜底计划（_degraded）不碰：它按七步节奏轮换，本来就是设计好的。
    if plan and not _degraded:
        _fbk = _fallback_kind(goal)
        # 先摘一遍复读的开场：模型自己写成「搭建数据结构框架，A / …，B / …，C」
        #   时，摘完各段才真正不一样，跨天比对也才认得出剩下的是复制。
        _p0 = plan
        plan = dedupe_day_heads(plan, _plan_start_of(goal))
        _dv_fills = (_FALLBACK_DEADLINE_FILL if _fbk == "deadline" else
                     _FALLBACK_WORDS_FILL if _fbk == "words" else
                     _FALLBACK_SPORT_FILL if _fbk == "sport" else
                     _FALLBACK_FILL)
        plan = diversify_copied_days(plan, _plan_start_of(goal), _dv_fills)
        # 再摘一遍：diversify 换的是"做什么"，同一门课的段数多时仍会把前缀
        #   补回每一段（「搭建数据结构框架，…」×3），这一步专门收拾它。
        _p1 = plan
        plan = dedupe_day_heads(plan, _plan_start_of(goal))
        _cut = sum(1 for a, b in zip(_p0.split("\n"), plan.split("\n")) if a != b)
        if _cut:
            logger.info("同一天开场复读：摘掉 %d 行的重复开场（中间版 %d 字 → %d 字）",
                        _cut, len(_p0), len(_p1))

    # 输入里说了「每天最多 N 小时」时，**由后端把总时长压回去**。
    #
    # 为什么不能只靠提示词：
    #   写"不超过 2 小时"，它排出一天两段各 2 小时（4 小时）；
    #   写"120 分钟，可 1 段 120 或 2 段各 60"，它排出 100+120；
    #   写"每天最多 2 段、每段 60 分钟"，它还是 100+120 ——
    #   因为它在照抄空闲区间的边界，根本没做加法。与「时间配方」同理：
    #   **算不清就由后端算**（见 enforce_daily_cap 的注释）。
    # 用户自己给了「时间配方」（18-22 点、英语 60…）时不动它：那是用户定的节奏，
    # 上限那句话跟配方冲突时以配方为准。
    _cons = parse_constraints(goal) or {}
    # 多轮对话里，前一句说「每天最多一小时」，当前这句只说「周三别排」——
    #   只按当前这句解析，上限就丢了，会排出「08:55-22:00 复习数据结构」
    #   这种 13 小时的块。限制不会每句都重说，需要从历史里继承。
    #   只继承 cap_hours：不要把前一句的「周末别排」也永远带下去 ——
    #      输入「这周末可以排」时，前一条限制必须失效。
    if not _cons.get("cap_hours"):
        for _src in reversed(prev):
            _c = parse_constraints(_src)
            if _c.get("cap_hours"):
                _cons["cap_hours"] = _c["cap_hours"]
                break
    _cap = _cons.get("cap_hours")
    if _cons.get("avoid_days") and not _recipe:
        plan = strip_avoided_days(plan, _cons["avoid_days"])
    # 输入里说「太满了」时，**也必须由后端压量**。
    #   理由和"每天最多两小时"一模一样：模型不做加法，它照抄的是空档边界的长度。
    #   更狠的一层：减量的**目标**要按当前计划的实际时长算，不能写死。
    #     只给"少一点/少三分之一"时，模型把 120 分钟排成 110 分钟 ——
    #     数字上少了 10 分钟，用户感受是"根本没变"。所以：
    #       目标 = 当前单日最长时长 × 0.7（取半小时颗粒，夹在 1~3 小时之间）
    #     当前计划在 history 的最后一条 assistant 里；算不出来就用 2 小时兜底。
    #   用户自己给了时间配方时以配方为准（那是用户定的节奏），不压。
    # 压上限 / 删占位 / 剪时段可能把整份计划清空（「每天半小时」+ 模型排了 2 小时
    #   的段，压完一段不剩）。清空前留一版，最后真是空的就退回去 ——
    #   交一份"略超上限的完整计划"也比交一张白纸强。
    _plan_guard = plan
    _fb = feedback_kind(goal, bool(ctx_line))
    _tgt = None                       # 「太满了」这条路的每日目标（小时），补天要用
    if _fb == "less" and not _recipe:
        _prev_plan = ""
        for _m in reversed(req.history or []):
            if isinstance(_m, dict) and _m.get("role") == "assistant":
                _prev_plan = str(_m.get("content") or "")
                break
        _pm = plan_daily_max(_prev_plan)
        _tgt = max(1.0, min(3.0, round(_pm * 0.7 / 30.0) / 2.0)) if _pm else 2.0
        plan = enforce_daily_cap(plan, _tgt)
    if _cap and not _recipe:
        plan = enforce_daily_cap(plan, _cap)
    elif not _recipe:
        # 输入里说的是"每天学两小时"（**目标**，不是上限）时，也不能排出四小时：
        #   用户消息里写的是"接近 2 小时、上下不超过半小时"，模型排出
        #   10:00-12:00 + 14:00-16:00 = 4 小时，正好翻倍。
        #   这里按"目标 + 半小时"当**天花板**兜住，和消息里那句承诺一致。
        _target = parse_daily_hours(goal)
        if _target:
            # 「每天半小时」这种不足一小时的，不要再 +0.5 —— 半小时就是半小时，
            # 加成 1 小时排出来是「08:00-09:00：跑步半小时」。
            # 一小时整也不加：「每天复习高数一小时」若按
            #   1 + 0.5 = 1.5 小时封顶，模型会交回 90 分钟（20:15-21:45），
            #   比用户说的多了一半。半天余量对「两小时」是容错，对「一小时」
            #   就是没听。所以只有 >1 小时才给半小时余量。
            plan = enforce_daily_cap(plan, _daily_cap_hours(_target))

    # 最后一道算术：**计划不能排在上课时间**。
    #   例：「帮我排这周的复习计划」返回
    #       周一 09:00-11:00 复习高等数学（高数 10:05-10:50 上课）
    #       周三 09:00-11:00 复习计算机网络（这门课 10:05 就在上）
    #   提示词写了、find_free_slots 也给了空档，模型仍按整点对齐跨进课堂。
    #   出去之前按真课表剪一遍：能剪就剪，剪不动就挪到最近空档，再不行删掉。
    _plan_start = _plan_start_of(goal)
    # 先删「写着上课、时间却不在课上」的行，再剪真冲突 ——
    #   顺序反了的话，那条假上课行会先被当成"已被占用的时段"参与挪动。
    # 兜底计划**不用**再过这两道：它就是拿 `free_slots` 的空档拼的，
    #   本来就避开了课表；再"剪/挪"一次只会把它挪歪（验证 19:35-21:35 被挪成
    #   19:00-20:50，上课时间那一行也被改掉）。模型写的那份才需要这两道。
    if not _degraded:
        plan = drop_fake_class_lines(plan, courses, start=_plan_start)
        plan = fix_class_conflicts(
            plan, courses, start=_plan_start,
            # 单点时段（「今晚八点能干什么」）不许把任务挪出那一段
            window=((_focus.get("from"), _focus.get("to"))
                    if _focus and not _focus.get("expired") else None))
    # 「每天 + 时段」（「每天晚上复习两小时英语」）：模型把**时长**照做了，
    #   时段没照做 —— 七天里三天排到 08:00-10:00 / 10:50-12:50。
    #   时段是确定的，出口按窗剪一遍；被剪空的那天用真实空档补一条，
    #   否则那天只剩一个日期标题，看着像漏排了。
    _dw = parse_daily_window(goal)
    if _dw and plan and not _degraded:
        _w_subj = _goal_subject(goal, courses)
        _w_kind = _fallback_kind(goal)
        _w_phases = (_FALLBACK_DEADLINE if _w_kind == "deadline" else
                     _FALLBACK_WORDS if _w_kind == "words" else _FALLBACK_PHASES)

        def _fill_window_day(iso: str, _lo=_dw["lo"], _hi=_dw["hi"],
                             _subj=_w_subj, _phases=_w_phases) -> str:
            try:
                _idx = (ddate.date.fromisoformat(iso) - _plan_start).days
            except Exception:               # noqa: BLE001
                _idx = 0
            _ph = _phases[max(0, _idx) % len(_phases)]
            _txt = ("%s：%s" % (_subj, _ph[1])) if _subj else _ph[1]
            return _window_fill_line(courses, iso, _lo, _hi, _txt)

        plan = clamp_daily_window(plan, _dw["lo"], _dw["hi"], _plan_start,
                                  _fill_window_day)
    # 没有时间的任务行（模型把节奏表抄成两行任务、又忘了写几点）：
    #   那天有带时间的段就删掉重复，一条都没有就接上空档 —— 判不了"几点做"的计划没法执行。
    if plan and not _degraded:
        plan = _fix_untimed_tasks(
            plan, courses, _plan_start,
            (_dw["lo"], _dw["hi"]) if _dw else None)
    # 「没说学哪一门」的行补上科目（同一天 → 前后两天一致 → 目标里点名的）：
    #   模型只注意开头两天，「每天学习两小时」后几天只剩「基础题练习。」
    if plan and not _degraded:
        plan = _echo_subjects(plan, goal, courses, _plan_start)
    # 任何一条路径都可能留下"只有日期标题"的空天（压上限、剪时段、删占位）。
    #   空标题看起来像漏排了，统一在出口去掉。
    if plan:
        plan = drop_empty_days(plan, _plan_start)
    # 清理过头把整份计划清空了：退回清理前的那一版（见 _plan_guard）。
    if not (plan or "").strip() and (_plan_guard or "").strip():
        logger.warning("计划被出口清理成空，退回清理前的一版（goal=%s）", goal[:30])
        plan = _plan_guard
    # 「写了字，但一条带时间的安排都没有」= 等于没排：
    #   23:20 说「排三天」，模型只回一句「由于今天空闲时段不足，不安排额外学习任务」——
    #   用户要的三天里只有一句话，而且照着做不了。这种文字进重排也救不回来
    #   （弱模型还是同一句，白等二十秒），直接换成本地按空档拼的那份：
    #   今天如实留白，后两天照常排上。
    #   单点时段（「今晚八点能干什么」）和问句不在此列：前者本来就只答一段，
    #      后者是模型在反问「你想复习哪门」，拿模板盖掉更糟。
    if (plan and not _degraded and days >= 2
            and not (_focus and not _focus.get("expired"))
            and intent_of(goal, bool(ctx_line)) != "ask"
            and not plan.strip().endswith(("？", "?"))
            and not re.search(r"\d{1,2}[:：]\d{2}\s*[-–—~～至到]\s*\d{1,2}[:：]\d{2}", plan)):
        logger.info("计划里一条带时间的安排都没有，改用本地空档版（goal=%s）", goal[:24])
        _nt_rng = parse_date_range(goal, ddate.today())
        _nt_need = _plan_days_of(goal, days)
        _nt_dw = parse_daily_window(goal)
        plan = _local_plan(courses, goal, max(1, min(MAX_PLAN_DAYS, _nt_need)),
                           start=_plan_start_of(goal),
                           window=((_nt_dw["lo"], _nt_dw["hi"]) if _nt_dw else None))
    # 单点时段被剪空：模型排的段和课表/时段全冲突时，上面会一段段删掉，
    #   最后只剩一个标题 —— 交出去等于"答了但什么都没说"。给两条能做的。
    if _focus and not _focus.get("expired") and not re.search(
            r"^\s*(?:[-·*•]|\d+[.、)])\s*\d{1,2}:\d{2}\s*[-–—~至到]", plan or "", re.M):
        plan = focus_fallback(_focus, _goal_subject(goal, courses) or "")
    # AI 少写了几天时，本地补上缺的那几天（例：重排两次都卡在
    #   「GLM 请求超时」，用户白等二十多秒，拿到的还是两天）。
    #   必须放在全部清理**之后**：`_fix_untimed_tasks` 会删掉没有时间的行、
    #      `drop_empty_days` 会删掉只剩标题的那天 —— 提前补会被它们清掉
    #      （本地补的就是"今天没时间，留白"这种没有时段的内容）。
    #   「这周 / 下周」不再排除：`_need_days` 就是按这句话算出来的
    #   （这周=今天~周日），补天补的是**用户自己说的范围**，不是请求里的数字。
    #   只有算出来 <=1 天（周日晚上的"这周"）才不补 —— 本来就没得补。
    #   临近的截止型（「明天要交」→ 2 天以内）不补：就那一两天，只排那天是对的。
    #     「下周一交实验报告」（6 天）、「月底前复习完」这类**长截止**要补 ——
    #     不能按 `not _DEADLINE_GOAL` 一刀切：长截止少排几天会永远补不上。
    # 事件当天不排复习：`_plan_days_of` 已按
    #   「今天 → 事件前一天」算天数（「这周五考试」= 24~26 三天），但模型
    #   常常仍写一块「（周五）的学习计划」，等于让用户考完再复习。
    # 顺序是**先删事件当天、再补天**：倒过来的话，模型只写了考试当天那一块时，
    #   补天会先把前几天用本地模板铺满，删掉当天后交出去的是一份
    #   只有日程块、没有抬头和说明的半成品；先删则会走下面的整份本地版，
    #   交出去的是格式完整、口径一致的一版。
    plan = _drop_event_day(plan, goal, _plan_start_of(goal))
    # 裁完可能**一条都不剩**：模型只写了考试当天那一块。这时不能把空字符串
    #   交给前端 —— 页面会显示一张空白卡片，看起来像坏了。整份换成本地版
    #   （它本来就不含事件当天，而且带完整的抬头与说明）。
    if not (plan or "").strip():
        _de_dw = parse_daily_window(goal)
        logger.warning("裁掉事件当天后计划为空，改用本地空档版（goal=%s）", goal[:24])
        plan = _local_plan(courses, goal, max(1, min(MAX_PLAN_DAYS, _need_days)),
                           start=_plan_start_of(goal),
                           window=((_de_dw["lo"], _de_dw["hi"]) if _de_dw else None))
    # 补天用的每日总量：这句话自己带了就用它；否则用「太满了」算出的目标。
    #   都没有时传 0，由 `_local_plan` 套默认上限（4 小时/天）。
    _fill_daily = 0
    _fh = parse_daily_hours(goal)
    if _fh:
        _fill_daily = int(round(_fh * 60))
    elif _tgt:
        _fill_daily = int(round(float(_tgt) * 60))
    if (plan and not _degraded and not _recipe
            and intent_of(goal, bool(ctx_line)) != "ask"
            and not (_focus and not _focus.get("expired"))
            and not (_DEADLINE_GOAL.search(goal) and _need_days <= 2)
            and _need_days >= 2
            # 只要有「每天 X 小时」就**不补天**会留下缺口（本地段落是
            #   2 小时的，补进来会破上限）。结果是模型只写 3 天时，用户拿到 3 天。
            #   现在把每日总量算出 `_fill_daily` 传进去，本地补的那几天也按这个量排 ——
            #   补天和上限不再二选一。
            and (bool(_fill_daily) or (not _cap and _fb != "less"))):
        _fm_dw = parse_daily_window(goal)
        plan = _fill_missing_days(
            plan, courses, goal, _plan_start_of(goal), _need_days,
            ((_fm_dw["lo"], _fm_dw["hi"]) if _fm_dw else None),
            daily_min=(_fill_daily or None))
    # 删掉某一天（今天的时段全过了 / 整天是占位）之后会留下连续空行，
    #   开头空两行看着像排版坏了。
    plan = re.sub(r"\n{3,}", "\n\n", plan or "").strip("\n")
    # 用户要的跨度超过 7 天：截断已经发生，这里必须说清楚，不能静悄悄少排。
    if _need_raw > MAX_PLAN_DAYS and plan:
        plan = f"{plan}\n\n{MAX_PLAN_NOTE}"
    # 出口：模型若整句复述了系统提示，换成固定文案。
    #   判据是「整句逐字命中」，不是关键词 —— 正常计划里出现「系统」不算。
    try:
        from services import guard as _guard
        from services.study_agent import SYSTEM_PROMPT as _SYS
        if _guard.leaks(plan, _SYS):
            logger.warning("计划输出疑似复述系统提示，已替换为固定文案")
            plan = R.INJECTION
    except Exception as e:                      # noqa: BLE001 —— 出口检查失败不阻断
        logger.warning("出口检查失败（不影响返回）：%s: %s", type(e).__name__, e)
    # 4 天以上插「阶段」抬头（2~3 段，按天数切，不让模型起名）。
    #   放在最后：前面任何一步都可能删天、补天、截断，阶段范围必须按最终的天数算。
    #   单点时段（「今晚八点能干什么」）只有一天，这里是空操作。
    plan = add_phase_marks(plan)
    return PlanResponse(plan=plan, trace=trace)


# 兜底计划的七步节奏（AI 那条路是 `_pace_note`，这里只给**本地拼装**用）。
#
# 为什么兜底也要分节奏：十四天每天印同一套「攻难点 / 刷题 / 专注时段」，
#   用户一眼就看出是模板 —— 这份东西本来就只是"AI 没答上来时的过渡"，
#   再写成十四天一字不差，等于告诉用户"系统坏了"。
# 这里写的是**给人看的**整句（不像提示词那样怕被抄），所以可以具体一点。
_FALLBACK_PHASES = (
    ("过一遍范围", "先把要考的范围过一遍，标出不会的部分"),
    ("补基础", "只做基础题，把前一天标出来的补上"),
    ("专项突破", "挑最弱的一块集中攻，做完立刻对答案"),
    ("综合题", "做跨章节的大题，按考试时间限制自己"),
    ("限时自测", "按考试时间做一整套，中途不翻书"),
    ("重做错题", "只重做错过的题，别开新题"),
    ("复盘", "合上讲义过一遍，列出还不会的"),
)

# 同一天里第 2 段往后轮换用的动作（第一段固定放当天重点）。
_FALLBACK_FILL = (
    "接着往下做，把上一段没做完的收尾",
    "换一类题型巩固，做完立刻对答案",
    "整理今天的错题，写清错在哪一步",
    "回顾当天内容，合上书复述一遍",
    # 只有 4 条时，21 天的计划每 4 天就原样重复一遍（实测：
    #   「换一类题型巩固」出现十几次）。补到 12 条，按天错位取，两周内不重样。
    "挑两道最卡的题重做，卡在哪一步就写下来",
    "把这几天的错题按知识点归一下类",
    "计时做一套同类型的题，做完只对答案不改",
    "把不会的那几处翻讲义，找到对应的例题",
    "找同学互相讲一遍今天学的，讲不通的就是没懂",
    "把公式和结论抄到一张纸上，睡前过一眼",
    "做一次二十分钟的小测，只看正确率不看速度",
    "把明天的部分先翻一遍，标出看不懂的地方",
    # 补到 20 条：6 天计划一天 3~4 段就是 20 段，12 条会让
    #   同一句在三天里各出现一次 —— 降级计划本来就容易看出是模板，再原样重复
    #   更像"系统坏了"。这些句子要具体、当天就能做，不许写成"认真复习"。
    "把这一章的知识点画成一张图，看哪几块连不上",
    "挑一道综合题完整写一遍过程，写完再对照答案",
    "把今天错的那几步单独重做一遍，别整题重来",
    "合上书，把这一章讲给自己听，卡住的地方标出来",
    "找三道同类型的题连着做，看速度有没有提上来",
    "把最容易混的两个概念并排写，写清区别在哪",
    "只看例题不看答案，先自己推一遍再对",
    "把这周的内容过一遍，列出还没弄懂的三个点",
)

# 「要交的东西」（实验报告 / 论文 / 大作业）不能按应试节奏排 ——
# 「过一遍范围」「限时自测」对着实验报告是荒唐的。兜底这条路与 `_pace_note`
# 同一口径，超时降级时才不会回到应试模板。
_FALLBACK_DEADLINE = (
    ("动手做", "先把要交的东西做出第一版，别一上来就抠细节"),
    ("补内容", "把缺的部分补上，先把框架填满"),
    ("通读一遍", "从头到尾读一遍，标出不通顺和漏掉的地方"),
    ("改一遍", "只改标出来的那几处，别整篇重写"),
    ("检查格式", "对照要求检查格式、页数、引用，能交了就交"),
)

# 报告类的第 2 段往后：不能是「换一类题型巩固」「整理错题」——那是刷题的词。
_FALLBACK_DEADLINE_FILL = (
    "接着写，把这一版写完再停",
    "对照要求补漏，先把必须有的部分补齐",
    "通读一遍，标出不通顺和漏掉的地方",
    "把今天写的整理成能交的样子",
    # 同 `_FALLBACK_FILL`：四周的报告计划不能每四天重复一遍。
    "把数据和图表核对一遍，别等交之前才发现对不上",
    "找一份同类型的范文看结构，只学结构不抄内容",
    "先写引言和结论，中间的部分再回头补",
    "请同学读一遍，记下他卡住的地方",
)

# 「背单词」有自己的一套动作。实测：三十天计划里印的是
# 「背单词：做跨章节的大题」「背单词：按考试时间做一整套」—— 科目对上了，
# 动作还是应试模板，一眼就是没听懂。
_FALLBACK_WORDS = (
    ("过一遍词表", "先把这批词过一遍，不认识的做上记号"),
    ("分组记", "只背做记号的，二十个一组往下走"),
    ("回头抽查", "遮住中文抽查前面背过的，忘了的重新记"),
    ("放进句子里", "用今天背的词各造一个句子"),
    ("睡前过一遍", "睡前把今天所有词快速过一遍"),
    # 模板至少要有 7 条：只有 5 条时，七天计划里第 6 天=第 1 天、第 7 天=第 2 天，一字不差。
    ("听写一遍", "把今天这组盖住中文听写，只看写不出来的那几行"),
    ("混着抽", "把新旧两组混在一起抽二十个，混着认才算记住"),
)

# 运动目标的兜底动作（正常轮不到，见 `_fallback_kind`）。
_FALLBACK_SPORT = (
    ("轻松动一动", "跑到能边跑边说话的速度就够，走跑结合也算"),
    ("加一点量", "比昨天多动两分钟，别一次加太多"),
    ("换着练", "换个项目（快走 / 跳绳 / 骑车），别让身体太适应"),
    ("间歇", "快一分钟 + 慢一分钟，来回几组"),
    ("放松日", "今天只动一半时间，重点是拉伸"),
)
_FALLBACK_SPORT_FILL = (
    "动完拉伸五分钟，小腿和大腿前侧各三十秒",
    "练完慢走两分钟再停下来，别立刻坐下",
    "今天多喝水 —— 出汗多的时候口渴总是迟到",
    "哪块肌肉酸得厉害就绕开它，练别的地方",
)
_FALLBACK_WORDS_FILL = (
    "接着背下一组，别回头翻已经记住的",
    "把最容易混的几个挑出来单独抄一遍",
    "遮住中文自测一遍，只看错的",
    "跟着发音读几遍，边读边记",
    # 同 `_FALLBACK_FILL`：长计划不能每四天重复一遍。
    "把今天背的词各造一个句子，造得出来才算记住",
    "翻回三天前那组，抽十个看还认不认得",
    "听一段音频，把没听出来的词记下来",
    "把总记不住的词写在小卡片上，贴在桌前",
)


# 「背单词」这个目标下，计划里出现这些词就说明排成了应试卷：
# 科目写对了（每行都带「背单词」），动作还是「基础题 / 综合题 / 限时自测」——
# 靠"有没有提到单词"看不出来，得看动作配比。
_EXAM_ACT_WORDS = ("搭框架", "基础题", "综合题", "专项突破", "限时自测",
                   "重做错题", "错题", "真题", "模拟卷", "刷题")
_WORD_ACT_WORDS = ("词表", "听写", "默写", "发音", "朗读", "抄写", "抽查",
                   "分组", "造句", "词根", "例句", "生词")


def _words_plan_off(plan: str) -> bool:
    """目标判成「背单词」时，这份计划是不是排成了应试卷（科目对、动作不对）。"""
    if not plan:
        return False
    if not re.search(r"单词|词汇|词表", plan):
        return True
    _exam_n = sum(1 for w in _EXAM_ACT_WORDS if w in plan)
    _word_n = sum(1 for w in _WORD_ACT_WORDS if w in plan)
    return _exam_n >= 3 and _word_n <= 1


def _fallback_kind(goal: str) -> str:
    """兜底计划按目标类型选动作表：要交的东西 / 背单词 / 运动 / 应试复习。"""
    if re.search(r"要交|交\s*(?:实验)?报告|还没写|截止|deadline", goal or ""):
        return "deadline"
    if re.search(r"单词|词汇", goal or ""):
        return "words"
    # 运动目标正常轮不到兜底（router 里已先拦），但混着学习目标的句子
    #   （「想减肥，顺便复习高数」）会走到这里 —— 不再印「做跨章节的大题」。
    if re.search(r"跑步|慢跑|健身|锻炼|运动|减脂|减肥|跳绳|游泳|骑车", goal or ""):
        return "sport"
    return "exam"

# 口语简称 → 课表里的正式课名（兜底计划带上科目时用）。
# 只收**不会误伤**的说法：单字不算，至少两个字的固定简称。
_SUBJECT_ALIAS = {
    "高数": "高等数学", "大物": "大学物理", "大英": "大学英语",
    "线代": "线性代数", "概率": "概率论", "马原": "马克思主义基本原理",
}


_DEADLINE_HINT = _DEADLINE_GOAL

# 「某天有一件事」：那天是**事件日**，不是排期起点。
#   「这周五考试，帮我复习」若把周五当起点 → 只排 1 天、且排的是考试当天；
#   正确是**从今天排到那天前一天**（24~26 号复习，27 号去考）。
#   只认明确的事件词：单个「考」会撞「参考/思考/考勤」，「会」会撞「会不会」。
_EVENT_HINT = re.compile(
    r"考试|小测|测验|模考|统考|补考|期末|期中|答辩|汇报|路演|面试|"
    r"比赛|竞赛|体测|上台|展示|交作业|要交|截止|ddl|deadline", re.I)

# 「当天要去」的事件（考试/答辩/面试…）：当天不排复习。
# 与截止型分开：「周五截止交论文」的周五还要交，留一天；
#   「周五考试」的周五去考，不排。混在一起用 `_EVENT_HINT` 会把截止日也剪掉
#   。
_EXAM_EVENT = re.compile(
    r"考试|小测|测验|模考|统考|补考|期末|期中|答辩|汇报|路演|面试|"
    r"比赛|竞赛|体测|上台|展示")

# 「这周 / 一周」这类**周**口径（不含「本月」：月底顺延不该变成 7 天）
_WEEK_ONLY = re.compile(r"这周|本周|这一周|整周|一周|一星期")


MAX_PLAN_DAYS = 7
# 超过 7 天时追加在计划末尾的说明。措辞是「说明 + 给下一步」，
# 不是道歉：用户要的是能执行的东西，不是一句「抱歉」。
# 只说用户能感知到的两件事（会漏天、等得久），不写"模型"——
#   用户关心的是计划准不准，不是它内部由什么生成。
MAX_PLAN_NOTE = (
    "一次最多排 7 天：再长容易漏掉某一天，等的时间也更久。"
    "更长的周期按周滚动就行 —— 七天之后说一句「接着排下一周」，"
    "我按同样的口径往下排。"
)

# 兜底计划在用户**没说**每日总量时的默认上限（分钟）。
# 为什么要有：`_fallback_segs` 只保证「每段 ≤2 小时」，一天最多给 4 段，
#   于是一份没有限量的兜底计划会排出 4×2 小时 = 8 小时/天，
#   而同一份计划的「执行建议」里还写着「排太满的计划一定执行不下去」。
# 4 小时是「一门课 + 一点别的」的量，也是这份框架能被执行的上限；
#   用户说了「每天 X 小时」就按用户说的来（见 `_daily_min`），不受这个值限制。
# 背单词是例外：每天 2 小时、1 小时一段（它靠重复次数，不靠单次时长），
#   在 `_local_plan` 里按 `_kind` 单独取值。
DEFAULT_FALLBACK_DAILY_MIN = 4 * 60


def _plan_days_of(goal: str, days: int, today: "ddate | None" = None,
                  now_min: int | None = None, limit: int = MAX_PLAN_DAYS) -> int:
    """这份计划该覆盖几天（与 `_plan_start_of` 同一口径）。

    **上限 7 天**：一次排一个月，模型要写两千多字，既容易漏天，也会撞上
    180 秒读取超时；7 天正好是「一周滚动」的自然节奏，用户下周再说一句
    「接着排」即可。超过 7 天的区间在这里截断，工具调用仍按原 days 取课表。

    周日晚间说「帮我排这周的计划」时：`parse_date_range` 认出「这周」=
      今天起 **1 天**（本周只剩今晚）；起点顺延到明天之后，这 1 天就变成
      「周一一天」，标题写着「【未来 1 天安排】」。要的是一周，拿到的是一天。
      起点被顺延过（说明今天已经排不出东西）且目标说的是「这周 / 一周」时，
      天数按从新起点起的 7 天算。
    """
    today = today or ddate.today()
    rng = parse_date_range(goal or "", today)
    # 「下周要考数据结构，帮我排三天」：下周说的是**什么时候**，三天才是**排多久**。
    #   只说了「下周 / 这周」这种整周时，范围也正好是 7 天，看不出用户想要几天；
    #   两样都写了就以天数为准 —— 那是用户亲口报的量。
    #   范围里写了明确终点（「下周一到周三」）时本来就带不出天数，仍按范围走。
    dur = parse_duration_days(goal or "")
    n = dur if dur else (rng[1] if rng else days)
    _start = _plan_start_of(goal, today, now_min)
    # 「某天有一件事」：事件日不是范围终点，天数 = 起点 → 事件日。
    #   按 rng[1]（=1 天）算会让「这周五考试，帮我复习」只排 1 天，
    #   而且那天还是考试当天。
    #
    #   事件与截止**差一天**：
    #     · 考试/答辩/面试这类"当天要去"的：只排到**前一天**（25、26 复习，27 去考）；
    #     · 交报告/截止/「X 号之前」这类：**截止当天也要排**
    #       （「明天要交作业」= 今天 + 明天上午交；「下周一交实验报告」= 今天～周一）。
    #     混成一锅时，截止型的最后一天被剪掉，用户最需要交的那天没有安排。
    if (not dur and rng and rng[1] == 1 and rng[0] > _start
            and (_EVENT_HINT.search(goal or "") or _DEADLINE_HINT.search(goal or ""))):
        _span = (rng[0] - _start).days
        n = _span if _EXAM_EVENT.search(goal or "") else _span + 1
    if (not dur and rng and _WEEK_ONLY.search(goal or "")
            and _start > rng[0]):
        n = max(int(n or 0), 7)
    return max(1, min(int(limit or MAX_PLAN_DAYS), int(n or 1)))


def _evening_cut(today: "ddate", now_min: int | None = None) -> bool:
    """今天剩下的时间还够不够排出一段（不足 45 分钟就算不够）。

    周日晚间问「帮我排这周的计划」，得到的是
      「【未来 1 天安排】· 第 1 天（今天）这天没有可排的空档，留白就行」——
      起点被夹在今天，而今天只剩 20 分钟，`free_slots` 一段都排不出来，
      后面的天又被「空天」清掉，7 天变 1 天。要的是一周的计划，
      拿到的是一句「今天太晚了」。

    `now_min` 只为测试可注入；`today` 不是真实今天时不看钟点。
    """
    if now_min is None:
        if today != ddate.today():
            return False
        _n = datetime.now()
        now_min = _n.hour * 60 + _n.minute
    return now_min + 10 + 45 > 22 * 60


_SLOT_LINE = re.compile(
    r"^\s*[-·*•]?\s*\d{1,2}[:：]\d{2}\s*[-–—~至]\s*\d{1,2}[:：]\d{2}")


def _count_slots(plan: str) -> int:
    """数一份计划里有多少个带时段的任务行。

    只用来判断重排版是不是**缩水**了：段数是最不容易被文字游戏骗过的指标，
      一天排一段和一天排四段，用户一眼就能看出差别。
    """
    return sum(1 for ln in (plan or "").split("\n") if _SLOT_LINE.match(ln))


def _plan_start_of(goal: str, today: "ddate | None" = None,
                   now_min: int | None = None) -> "ddate":
    """这份计划从哪天开始排。

    「明天要交高数作业，还没写」里的「明天」是**截止日**，不是排计划的起点。
      把它当成起点时，计划从明天开始，今晚该动手的时间没有被排进去。
      有截止意味的目标一律从今天排。

    过去的日子**一律夹回今天**：输入「从 11月10日开始排三天」
      时，`parse_date_range` 会认出 11-10（学期内，已过去），若不夹，兜底计划会
      把 11-10~11-12 整段排满 —— 而 AI 那条路的 `strip_past_segments` 只删
      **今天**已过的段，删不掉整个过去的日子。排出已经过去的三天，等于没排。

    晚上 21:05 之后（今天已排不出 45 分钟）且**不是截止型**目标时，起点顺延到
      明天。否则一周计划的第一天永远是「今天没有空档」，
      空天被清掉后整份计划只剩个标题。截止型不顺延：今晚能写一行也是进度。

    `today` 只为测试可注入（生产调用不传）。
    """
    today = today or ddate.today()
    rng = parse_date_range(goal or "", today)
    start = rng[0] if rng else today
    # 「周五考试」和「明天要交作业」是同一类：那天是事件日，不是起点。
    is_deadline = bool(_DEADLINE_HINT.search(goal or "") or _EVENT_HINT.search(goal or ""))
    if rng and start > today and is_deadline:
        return today
    if start < today:
        start = today
    if start == today and not is_deadline and _evening_cut(today, now_min):
        return today + timedelta(days=1)
    return start


def _goal_subject(goal: str, courses: list) -> str:
    """从目标里认出「要学的那件东西」，兜底计划每行带上它。

    AI 超时走兜底时，「我要准备数据结构期末考试，还有两周」的十四天里
      会一个「数据结构」都没有，全是「过一遍范围」「补基础」；
      「每天背 50 个单词」三十天里也没有「单词」。那是**一份与用户说的话
      无关的模板** —— 兜底可以粗糙，但不能看起来没听懂。
    """
    s = goal or ""
    # ① 要交的东西优先取**全称**（「操作系统实验报告」，不是笼统的「作业」；
    #    也不能把「这周五要交」一起卷进来 —— 那会印成「周五要交操作系统实验报告：…」）
    _m_rep = re.search(r"(实验报告|报告|论文|大作业|课程设计)", s)
    if _m_rep:
        _head = s[: _m_rep.start()]
        _head = re.sub(r"(?:这|下|本|每)?(?:周|星期|礼拜)[一二三四五六日天]?", "", _head)
        _head = re.sub(r"今天|明天|后天|要交|还得交|还没写|之前|截止|交", "", _head)
        # 时间范围词也要剥：「月底要交实验报告」剥完只剩
        #   「月底」两个字，被当成科目 → 兜底计划印出「月底，动手做实验报告，
        #   完成这一章内容」。用户看到的第一句就是「月底，」—— 那不是科目。
        #   剥干净后 `len(_head) < 2` 会退回「实验报告」，正是要的。
        _head = re.sub(r"月底|月初|月末|本月底|这周|下周|本周|周末|"
                       r"这个月|下个月|本月|这学期|下学期|期末|期中|"
                       r"大后天|今天|明天|后天", "", _head)
        _head = re.sub(r"[一二三四五六七八九十\d]{1,2}\s*月(?:底|初|份)?", "", _head)
        # 「12月31号之前交论文」只剥「12月」会剩「31号」→ 印成「31号论文」。
        _head = re.sub(r"[一二三四五六七八九十\d]{1,2}\s*[日号]", "", _head)
        _head = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", _head).strip()
        _head = re.sub(r"^(?:帮我|帮忙|给我|我要|我想|要|想|写|做|完成|准备|弄)+", "", _head)
        # 剩下的还得像个"东西"。「这周要写一篇三千字论文」剥完是「一篇三千字」——
        #   那是动作和字数，不是科目；拿它当科目会印出「要写一篇三千字，撰写论文」
        #   。
        if re.search(r"篇|字|要|想|写|做|完成|准备|撰写|交", _head):
            return ""
        return ((_head[-8:] + _m_rep.group(1)) if len(_head) >= 2 else _m_rep.group(1))[:14]
    # ② 课表里点名的课（输入「数据结构」，兜底就写「数据结构：…」）
    for c in courses or []:
        name = (c.get("name") or "").strip()
        if not name:
            continue
        core = re.sub(r"[（(][^）)]*[）)]", "", name).strip()
        for cand in (name, core):
            if len(cand) >= 2 and cand in s:
                return cand
    for short, full in _SUBJECT_ALIAS.items():
        if short in s:
            return full
    # ③ 校外统考
    for pat, label in ((r"四六级", "四六级"), (r"六级", "六级"),
                       (r"四级", "四级"), (r"考研", "考研"),
                       (r"教资|教师资格", "教资")):
        if re.search(pat, s):
            return label
    # ④ 具体对象
    # 课表为空时也得认得出科目：只认课名和几个简称时，「每天晚上复习两小时
    #   英语」兜底出来是「过一遍范围 —— 先把要考的范围过一遍」，一个「英语」都没有
    #   。长名字排前面，免得「高等数学」被截成「数学」。
    for _n in ("高等数学", "大学英语", "线性代数", "概率论", "英语", "数学", "物理",
               "化学", "政治", "语文", "历史", "地理", "生物", "专业课"):
        if _n in s:
            return _n
    if "单词" in s:
        return "背单词"
    if re.search(r"要交|还没写|截止", s):
        return "要交的作业"
    return ""


def _fallback_segs(free: list, limit: int = 4,
                   max_min: int = SLOT_MAX_MIN) -> list:
    """把空档切成「能照着做」的小段：切掉饭点那一截、每段不超过 `max_min`。

    为什么不直接印 `find_free_slots` 给的段：它的边界是「课间空档」，
      一段常横跨午饭（11:35-13:35），末尾还会为了不产生碎段而合并成 140 分钟。
      给模型看无所谓（它自己会挑），但兜底计划是**直接印给用户**的 ——
      「11:35-13:35 接着做」等于告诉用户别吃饭。
    `max_min` 让不同目标用不同颗粒：背单词按 1 小时一段（靠重复、中间要隔开），
      复习按 2 小时一段。段长是数据本身的形状，不是提示词能保证的。
    """
    meals = ((12 * 60, 13 * 60), (17 * 60 + 30, 19 * 60))
    raw: list = []
    for seg in free or []:
        s, e = _minutes(seg.get("start")), _minutes(seg.get("end"))
        if s < 0 or e <= s:
            continue
        pieces = [(s, e)]
        for ms, me in meals:
            nxt = []
            for a, b in pieces:
                if b <= ms or a >= me:
                    nxt.append((a, b))
                    continue
                if a < ms:
                    nxt.append((a, ms))       # 饭点之前那一截
                if b > me:
                    nxt.append((me, b))       # 饭点之后那一截
            pieces = nxt
        raw.extend(pieces)
    # 切掉饭点之后，剩下两截常常**紧挨着**（11:40-13:40 被午饭切成 13:00-13:40，
    #   而下一段正好从 13:40 开始）。不合并会印出「13:00-13:40 / 13:40-15:40」两行，
    #   看着像被谁从中间剪了一刀。
    raw.sort()
    merged: list = []
    for a, b in raw:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    out = []
    for a, b in merged:
        # 长空档要**切成几段**，不能只在开头截 2 小时：
        #   19:00-22:00 只产出 19:00-21:00 会丢掉剩下那一小时 ——
        #   「每天晚上九点到十点」这类窄窗口就永远没有空档可排。
        cur = a
        while b - cur >= 30:
            end = min(b, cur + max_min)       # 单段上限（默认 2 小时）
            if end - cur < 30:                 # 半小时以下排不了什么，别硬塞
                break
            out.append({"start": _hhmm(cur), "end": _hhmm(end),
                        "minutes": end - cur})
            cur = end
    return out[:limit]


def _daily_cap_hours(target) -> float:
    """「每天 X 小时」在出口裁剪时的天花板：>1 小时给半小时余量，≤1 小时不给。

    余量的用途只是容忍模型对齐整点/课间，不是让计划翻倍：
      · 「每天跑步半小时」被加成 1 小时 → 不许加；
      · 「每天复习高数一小时」被加成 1.5 小时（排出 90 分钟）→ 也不许加。
    两小时以上继续给 0.5 小时余量（「每天两小时」排出 2h20m 仍算听懂了）。
    """
    try:
        t = float(target)
    except (TypeError, ValueError):
        return 0.0
    if t <= 0:
        return 0.0
    return t if t <= 1 else t + 0.5


def _cap_daily_total(segs: list, daily_min: int) -> list:
    """把一天的总时长压到 `daily_min` 分钟以内（用户说了「每天只学一小时」）。

    为什么要单独一层：`_fallback_segs` 只保证「每段 ≤2 小时」，
      不知道用户给了**每日总量**。AI 超时降级时，「每天只学一小时」排出来
      6 天 40 分钟、1 天 90 分钟 —— 用户说的时间一个都不对。
      在窗口裁剪之后再压一次，`window` 与「整天」两条分支都能覆盖。

    保留顺序、只截不超过剩余额度的部分；剩不到 20 分钟就不再加段
    （20 分钟以下的学习段没有执行价值，和 `_fallback_segs` 同一口径）。
    """
    if not daily_min:
        return segs
    out: list = []
    used = 0
    for s in segs or []:
        if used >= daily_min:
            break
        a, b = _minutes(s.get("start", "")), _minutes(s.get("end", ""))
        if a < 0 or b <= a:
            continue
        b = min(b, a + max(0, daily_min - used))
        if b - a < 20:
            break
        out.append({"start": _hhmm(a), "end": _hhmm(b), "minutes": b - a})
        used += b - a
    return out


def _window_fill_line(courses: list, iso: str, lo: int, hi: int, text: str) -> str:
    """在那天的真实空档里，取窗口内的第一段，拼一条能照着做的条目。

    只给「每天 + 时段」被剪空的那天用（见 `clamp_daily_window`）：
    空档是算出来的，所以补的这条既在这段时间里，也不会压到课。
    """
    try:
        row = ((free_slots(courses, iso, 1).get("days") or [{}])[0])
    except Exception as e:                     # noqa: BLE001
        logger.warning("补窗口空档失败 %s：%s: %s", iso, type(e).__name__, e)
        row = {}
    segs = []
    for s in _fallback_segs(row.get("free") or [], limit=12):
        a, b = _minutes(s["start"]), _minutes(s["end"])
        a, b = max(a, lo), min(b, hi)          # 裁到窗口里（同 _local_plan）
        if b - a >= 30:
            segs.append({"start": _hhmm(a), "end": _hhmm(b), "minutes": b - a})
    if not segs:
        return ""
    f = segs[0]
    return "- %s-%s：%s" % (f["start"], f["end"], text)


def _first_free_slot(courses: list, iso: str, window: tuple | None = None) -> str:
    """那天第一段够长的空档，返回 "19:00-21:00"；算不出来返回空串。"""
    try:
        row = ((free_slots(courses, iso, 1).get("days") or [{}])[0])
    except Exception as e:                     # noqa: BLE001
        logger.warning("算空档失败 %s：%s: %s", iso, type(e).__name__, e)
        return ""
    segs = _fallback_segs(row.get("free") or [], limit=(12 if window else 4))
    if window:
        # 同 `_local_plan`：跨出窗口的段裁进来，别整段丢（否则 19:00-22:00 对
        # 21:00-22:00 的窗口会判成"没空档"，那天就空着）。
        _clipped = []
        for s in segs:
            a, b = _minutes(s["start"]), _minutes(s["end"])
            a, b = max(a, window[0]), min(b, window[1])
            if b - a >= 30:
                _clipped.append({"start": _hhmm(a), "end": _hhmm(b),
                                 "minutes": b - a})
        segs = _clipped
    if not segs:
        return ""
    return "%s-%s" % (segs[0]["start"], segs[0]["end"])


def _fix_untimed_tasks(plan: str, courses: list, start=None,
                       window: tuple | None = None) -> str:
    """一天里「没有时间的任务行」：那天已有带时间的段就删掉，一条都没有就接上空档。

    实测：「每天学习两小时」把节奏表抄成了两行没有时间的任务
      （「基础题训练」「专项突破，挑最弱的一块集中攻」）—— 判不了"几点做"，
      这份计划就不能照着执行。同一天还有带时间的段时，这两行本来就重复。
    只动**任务行**：日期行、「已有安排」、编号建议、【…】之后的说明一律不碰。
    """
    if not plan:
        return plan
    base = start or ddate.today()
    lines = plan.split("\n")
    blocks: list = []                  # [(iso|None, head_idx, [idx...])]
    last_hit: dict = {}
    for i, ln in enumerate(lines):
        # 只认标题行：正文里的「（11月27日考试重点）」不是新的一天
        d, wd = _day_mark(ln, base, last_hit) if _is_day_head(ln) else (None, None)
        if d is not None:
            if wd is not None:
                last_hit[wd] = d
            blocks.append((d.isoformat(), i, [i]))
        elif blocks:
            blocks[-1][2].append(i)
        else:
            blocks.append((None, -1, [i]))
    drop: set = set()
    fill: dict = {}
    for iso, head, idxs in blocks:
        if not iso:
            continue
        timed = {i for i in idxs if _SLOT_ANY.search(_norm_time_punct(lines[i]))}
        orphan: list = []
        in_tail = False
        for i in idxs:
            if i == head:
                continue
            s = lines[i].strip()
            if not s:
                continue
            if "【" in s:                  # 之后的「执行建议」不是任务
                in_tail = True
            if in_tail or i in timed:
                continue
            if (s.startswith("请注意") or s.startswith("已有安排")
                    or re.match(r"^\d+[.、)]", s) or s.startswith("·")):
                continue
            # 短句也算（实测：「复盘。」单独占一行、没有时间
            #   就是模型把一条任务劈成了两行）。只要求"有汉字"，不要求长度。
            if not re.search(r"[\u4e00-\u9fa5A-Za-z]", s):
                continue
            orphan.append(i)
        if not orphan:
            continue
        if timed:
            drop.update(orphan)            # 那天已经有带时间的段，这几行是重复
            continue
        slot = _first_free_slot(courses, iso, window)
        body = lines[orphan[0]].strip().lstrip("-·*• ").strip()
        if slot and len(body) >= 3:
            fill[orphan[0]] = "- %s：%s" % (slot, body)
            drop.update(orphan[1:])
        else:
            drop.update(orphan)
    if not drop and not fill:
        return plan
    out: list = []
    for i, ln in enumerate(lines):
        if i in drop:
            continue
        out.append(fill[i] if i in fill else ln)
    return "\n".join(out)


# 「这一行说的是哪一门」—— 只认**具体科目名**，不认「学习」「复习」这类动词。
# 实测：「每天学习两小时」第一天写「学习操作系统，…」，后面几天
# 只剩「基础题练习。」「综合题练习。」—— 同一份计划前后不一致，读的人不知道
# 那几天在学什么。模型自己也说不清（换一天就忘了），只能在出口按上下文补。
_SUBJ_SCAN = (
    "高等数学", "高数", "线性代数", "线代", "概率论", "大学物理", "大物",
    "大学英语", "英语", "数学", "物理", "化学", "政治", "语文", "历史",
    "地理", "生物", "数据结构", "操作系统", "计算机网络", "计算机组成",
    "数据库", "软件工程", "编译原理", "离散数学", "程序设计", "C语言",
    "Java", "Python", "马克思主义", "毛概", "思修", "近代史", "体育", "军训",
    "六级", "四级", "考研", "教资", "单词", "专业课",
)
# 考试名 → 真正要学的东西（计划里写「六级：做基础题」不如写「英语：…」）。
_EXAM_TO_SUBJ = {"四六级": "英语", "六级": "英语", "四级": "英语",
                 "考研": "考研", "教资": "教资"}


def _goal_subjects(goal: str, courses: list) -> list:
    """目标里点名的**所有**对象（最多 3 个），兜底计划按天轮换。

    实测：「期末数据结构冲 90 分，顺便把六级过了」十四天里每一行
      都是「数据结构：…」，六级一个字没有 —— `_goal_subject` 只取第一个。
      兜底计划有时间把两件事分到不同的天，没有理由把用户说的第二件事丢掉。
    """
    s = goal or ""
    found: list = []                        # [(句中出现的位置, 名字)]

    def _add(name: str, pos: int = 99):
        n = _subj_short(_SUBJECT_ALIAS.get(name, name))
        if not n or n in ("体育", "军训"):
            return
        k = _subj_key(n)
        # 「单词」和「背单词」、「英语」和「大学英语」是同一件事。
        # 先来的短、后到的全 —— 用全的那个替换掉（「背单词：…」比「单词：…」像话）。
        for idx, (p, x) in enumerate(found):
            kx = _subj_key(x)
            if kx == k or k in kx:
                return
            if kx and kx in k:
                found[idx] = (min(p, pos), n)
                return
        if not k:
            return
        found.append((pos, n))

    # 按**在句子里出现的先后**排：先说的那件事是主线（「数据结构…顺便把六级过了」）。
    for n in sorted(_SUBJ_SCAN, key=len, reverse=True):
        p = s.find(n)
        if p >= 0:
            _add(_EXAM_TO_SUBJ.get(n, n), p)
    for c in courses or []:
        name = (c.get("name") or "").strip()
        core = re.sub(r"[（(][^）)]*[）)]", "", name).strip()
        for cand in (name, core):
            p = s.find(cand) if len(cand) >= 2 else -1
            if p >= 0:
                _add(cand, p)
    _g = _goal_subject(s, courses)
    if _g:
        _add(_EXAM_TO_SUBJ.get(_g, _g), s.find(_g) if _g in s else 99)
    found.sort(key=lambda x: x[0])
    return [n for _p, n in found][:3]
# 这些不是学习任务，不该被补科目（补上去会变成「午餐，操作系统」这种怪句）。
_SUBJ_SKIP = ("起床", "洗漱", "早餐", "午餐", "午休", "午睡", "晚饭", "晚餐",
              "睡觉", "休息", "散步", "运动", "锻炼", "洗澡", "通勤", "自由活动")
# 有这些动作词才当「学习任务」看待；只有时间没有动作的行不动。
_SUBJ_ACTS = ("学习", "复习", "预习", "练习", "做题", "刷题", "背", "默写",
              "写", "整理", "总结", "完成", "通读", "精读", "过一遍", "看",
              "读", "练", "算", "推导", "复盘", "补", "查漏", "自测",
              # 「基础题」这种只剩名词的行也算学习任务 —— 它就是漏了科目
              #   。
              "题")
_SUBJ_TAIL = re.compile(r"(?:实验)?(?:报告|作业|论文|大作业|课程设计|总结)$")


def _subj_hits(text: str, extra=()) -> list:
    """一行里出现的科目名（长名字优先，避免「高等数学」又被「数学」算一次）。

    `extra` 是课表里的课程名 —— 必须一起认：模型会写「学习人工智能导论」，
    只查固定词表的话这一行会被判成"没有科目"，然后被补上一个错的
    。
    """
    t = text or ""
    hits: list = []
    names = [n for n in list(extra) + list(_SUBJ_SCAN) if n]
    for n in sorted(set(names), key=len, reverse=True):
        if n in t:
            hits.append(n)
            t = t.replace(n, "\u0000")
    return hits


def _subj_key(name: str) -> str:
    """把「高数 / 数学 / 高等数学」这一类归一，用来判"同一天说的是不是同一门"。"""
    n = (name or "").strip()
    if not n:
        return ""
    if n in _SUBJECT_ALIAS:
        return _SUBJECT_ALIAS[n]
    if n.endswith("数学") and len(n) > 2:
        return "数学"
    if n.endswith("英语") and len(n) > 2:
        return "英语"
    if n.endswith("物理") and len(n) > 2:
        return "物理"
    return n


def _subj_short(name: str) -> str:
    """补到行首时用短名字：「数据结构实验报告」→「数据结构」。"""
    n = _SUBJ_TAIL.sub("", (name or "").strip())
    return n or (name or "").strip()


def _echo_subjects(plan: str, goal: str, courses: list, start=None) -> str:
    """给「没说学哪一门」的任务行补上科目，让整份计划前后一致。

    实测（「每天学习两小时」，7 天）：
        11-19 学习操作系统，重点复习本周要考的范围
        11-20 基础题练习。 ← 没有科目
        11-21 学习操作系统，综合题练习
      模型只记住了开头两天。补的时候**先看同一天**（那天别的行说了什么），
      再看**前后两天是否一致**（前一天、后一天都是「操作系统」才敢用），
      最后才用目标里点名的科目。都判不出来就原样留着 —— 宁可少补，不可乱补。
    """
    if not plan:
        return plan
    base = start or ddate.today()
    lines = plan.split("\n")
    blocks: list = []                  # [{"head": i, "idx": [...], "subj": ""}]
    last_hit: dict = {}
    for i, ln in enumerate(lines):
        d, wd = _day_mark(ln, base, last_hit) if _is_day_head(ln) else (None, None)
        if d is not None:
            if wd is not None:
                last_hit[wd] = d
            blocks.append({"head": i, "idx": [i], "subj": ""})
        elif blocks:
            blocks[-1]["idx"].append(i)
    if not blocks:
        return plan
    # 课表里的课程名也要算「科目」：否则「学习人工智能导论」会被判成没科目。
    _names: list = []
    for c in courses or []:
        nm = (c.get("name") or "").strip()
        if not nm:
            continue
        core = re.sub(r"[（(][^）)]*[）)]", "", nm).strip()
        for cand in (nm, core):
            if len(cand) >= 2 and cand not in _names:
                _names.append(cand)
    # ① 每天自己说了哪几门（同一天里出现过的科目集合）
    for b in blocks:
        keys: list = []
        for i in b["idx"]:
            for n in _subj_hits(lines[i], _names):
                k = _subj_key(n)
                if k and k not in keys:
                    keys.append(k)
        b["keys"] = keys
    # ② 前后两天一致时，那天也能借用（模型中途漏写科目最常见的就是这种）
    for n, b in enumerate(blocks):
        if b["keys"]:
            continue
        prev = next((x["keys"][0] for x in reversed(blocks[:n]) if x["keys"]), "")
        nxt = next((x["keys"][0] for x in blocks[n + 1:] if x["keys"]), "")
        if prev and prev == nxt:
            b["keys"] = [prev]
    # ③ 整份计划的主科目：≥3 天都提到、且占一半以上，那漏写的几天也是它。
    #    （弱模型常是「前三天写科目、后面全忘」，相邻规则救不到尾巴。）
    _flat = [k for b in blocks for k in b["keys"]]
    _global, _gn = "", 0
    for _k in set(_flat):
        if _flat.count(_k) > _gn:
            _global, _gn = _k, _flat.count(_k)
    _second = max((_flat.count(k) for k in set(_flat) if k != _global), default=0)
    # 必须**明显**是一家独大（严格多于第二名、至少三天、占四成以上）；
    # 两门课各占一半时不猜 —— 补错科目比不补更糟。
    if not (_gn >= 3 and _gn > _second and _gn >= len(blocks) * 0.4):
        _global = ""
    goal_subj = _subj_short(_goal_subject(goal, courses) or "")
    out: list = []
    for i, ln in enumerate(lines):
        block = next((b for b in blocks if i in b["idx"]), None)
        if not block or i == block["head"]:
            out.append(ln)
            continue
        s = ln.strip()
        norm = _norm_time_punct(s)
        m = _SLOT_ANY.search(norm)
        if (not m or "【" in s or "上课" in s or "已有安排" in s
                or any(w in s for w in _SUBJ_SKIP)
                or not any(a in s for a in _SUBJ_ACTS)
                or _subj_hits(s, _names)):
            out.append(ln)
            continue
        subj = (block["keys"][0] if len(block["keys"]) == 1 else "") or _global or goal_subj
        if not subj:
            out.append(ln)
            continue
        # 插在时间后面那个分隔符之后：「- 08:55-10:55：基础题练习。」
        tail = norm[m.end():]
        sep = re.match(r"^(\s*[：:，,、\-–—]?\s*)", tail)
        at = len(ln) - len(tail) + (sep.end() if sep else 0)
        out.append(ln[:at] + subj + "，" + ln[at:])
    return "\n".join(out)


# 「早睡早起」要的不是学习计划：一张作息表里没有科目、也不该按课表空档拼。
# 这句若落到 `is_unclear`，页面回「这句我没看懂要做什么」。
_HABIT_WD = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
# 每天只加一条小动作 —— 七条不重样，不然七天一字不差，一眼就是模板。
_HABIT_TIPS = (
    "睡前 30 分钟把手机放到伸手够不到的地方，换成纸质书或轻音乐",
    "午休压到 20 分钟以内 —— 白天睡久了，晚上更难困",
    "下午三点以后不碰咖啡、奶茶和浓茶",
    "晚饭别拖得太晚，睡前两小时不再吃东西",
    "睡前把明天要带的东西收好，躺下就不用再想事",
    "今晚洗个热水澡 —— 体温落下来，人容易犯困",
    "复盘这周有几天是按点睡的，下周只改一个数字，别一次全改",
)


def _habit_targets(goal: str) -> tuple:
    """从目标里读「几点睡 / 几点起」；没写就用默认（23:00 睡 / 06:50 起）。

    认三种写法：「23 点」「23:00」「23 点 30」—— 「十一点」这种中文数字不认，
    猜错了比给默认值更糟（用户会照着一个错的时间睡）。
    """
    s = goal or ""

    def _pick(pat: str, default: int) -> int:
        m = re.search(pat, s)
        if not m:
            return default
        h = int(m.group(1))
        mi = int(m.group(2) or 0) if m.group(2) is not None else int(m.group(3) or 0)
        if h > 24 or mi > 59:
            return default
        return (h % 24) * 60 + mi

    _hm = r"(\d{1,2})(?:\s*[点时]\s*(\d{2})?|[:：](\d{2}))"
    sleep = _pick(_hm + r"\s*(?:之前|前)?\s*(?:睡|上床|熄灯|躺下)", 23 * 60)
    wake = _pick(_hm + r"\s*(?:之前|前)?\s*(?:起|起床|醒)", 6 * 60 + 50)
    return sleep, wake


def _habit_plan(goal: str, days: int, start=None) -> str:
    """作息类目标的计划：每天几点睡、几点起，逐段把入睡时间往前挪。

    口径：**起床点固定，只挪入睡时间**。先逼早睡多半是躺着刷手机，
      而固定起床点三五天后，晚上自然会困 —— 这是行为上更靠谱的一条路。
    不排学习内容：用户问的是作息，塞进「复习高数」就是答非所问。
    """
    base = start or ddate.today()
    days = max(1, min(int(days or 7), 14))
    sleep, wake = _habit_targets(goal)
    lines: list = [
        "【作息目标】早睡早起（先按 %s 睡、%s 起）" % (_hhmm(sleep), _hhmm(wake)),
        "",
        "先说一句：**早起比早睡好调**。起床点每天固定，晚上自然就困了；"
        "反过来先逼自己早睡，往往是躺着刷手机。所以下面每天的起床点不变，"
        "只把上床时间一段一段往前挪。",
        "",
    ]
    for i in range(days):
        d = base + timedelta(days=i)
        # 前 1/3 天比目标晚 30 分钟，中间晚 15 分钟，最后 1/3 按目标点 ——
        # 一次挪半小时身体受得住，直接提前两小时只会连续几天睡不着。
        if days <= 2:
            off = 0
        elif i < days * 0.3:
            off = 30
        elif i < days * 0.6:
            off = 15
        else:
            off = 0
        t_sleep = max(20 * 60, sleep + off)
        lines.append("· 第 %d 天（%s %s）" % (i + 1, d.isoformat(),
                                            _HABIT_WD[d.weekday()]))
        lines.append("    - %s 上床 —— %s" % (
            _hhmm(t_sleep),
            ("比目标晚半小时，先别硬来" if off == 30 else
             "比目标晚一刻钟，身体跟得上" if off == 15 else
             "到点就关灯，睡不着也躺着")))
        lines.append("    - %s 起床 —— 不管昨晚几点睡，都是这个点起" % _hhmm(wake))
        lines.append("    - %s" % _HABIT_TIPS[i % len(_HABIT_TIPS)])
        lines.append("")
    lines.append("【怎么算调过来了】连续 5 天能在 %s 前起，就算成了。" % _hhmm(wake))
    lines.append("别拿「今晚几点睡着」当标准 —— 越盯着睡越睡不着；"
                 "白天不补觉超过 20 分钟，晚上才攒得出困意。")
    return "\n".join(lines).rstrip()


# ---------------------------------------------------------------------------
# 运动类目标（「我想每天跑步半小时」「这周开始健身」）
#
# 这类目标若走正常排计划那条路，模型排不出来就落到兜底，
#   于是「每天跑步半小时」收到的是「专项突破 —— 挑最弱的一块集中攻，做完立刻
#   对答案」「综合题 —— 做跨章节的大题」。课表空档 + 科目 + 刷题动作，对跑步
#   一句都对不上。这里给它一张按天推进的运动表：**每天练什么、练多久**，
#   动作按项目分开，强度按天错开（不连着两天加量）。
#
#   和作息表同一条原则：**不排学习内容**，也不假装知道配速 / 心率 / 卡路里
#   —— 这些它没数据，编出来只会让人按错的量去练。
# ---------------------------------------------------------------------------
_SPORT_KINDS = (
    (r"跑", "跑步", (
        ("轻松跑", "能边跑边说话的速度，跑不动就走一段，走跑结合也算"),
        ("多跑 2 分钟", "比昨天多跑两分钟就够，别一次加太多"),
        ("间歇跑", "快走 1 分钟 + 慢跑 2 分钟，来回 5 组"),
        ("变速跑", "直道加速、弯道放松，各 4 趟"),
        ("拉长一点", "按目标时长跑满，最后 5 分钟降速收尾"),
        ("恢复跑", "比平时慢一档，跑到微微出汗就停"),
        ("轻松跑", "今天不追速度，跑完走两圈再停"),
    )),
    (r"跳绳", "跳绳", (
        ("分组跳", "一次 1 分钟，跳 5 组，组间歇 40 秒"),
        ("加一组", "在昨天的基础上多跳一组，动作别变形"),
        ("单脚交替", "左右脚各 30 秒为一组，跳 4 组"),
        ("连续跳", "尽量不绊绳，连跳 2 分钟算一组"),
        ("变速跳", "快跳 30 秒 + 慢跳 30 秒，来回 5 组"),
        ("跳满时长", "分组跳到目标时长，累了就多歇 20 秒"),
        ("轻松跳", "只跳平时的一半，重点是把动作跳顺"),
    )),
    (r"游泳", "游泳", (
        ("熟悉水感", "先慢游 200 米找呼吸节奏，别追速度"),
        ("分组游", "50 米一组，游 4 组，组间歇 1 分钟"),
        ("换泳姿", "主项之外加两组别的泳姿，换换发力"),
        ("拉长距离", "一次游完目标时长的一半，中间不停"),
        ("打腿练习", "扶板打腿 4 组，每组 50 米"),
        ("游满时长", "按目标时长游完，最后 100 米放松游"),
        ("恢复", "只游平时的一半，慢慢游，重点在拉伸"),
    )),
    (r"健身|增肌|力量|俯卧撑|仰卧起坐|平板支撑", "健身", (
        ("基础组", "俯卧撑 ×10、深蹲 ×15、平板支撑 30 秒，做 3 轮"),
        ("加次数", "每个动作比昨天多 2 次，动作标准比数量重要"),
        ("练下肢", "深蹲 ×20、箭步蹲 ×10（每侧）、靠墙静蹲 40 秒，3 轮"),
        ("练核心", "平板支撑 45 秒、仰卧起坐 ×15、臀桥 ×15，3 轮"),
        ("减组加量", "组数少一轮、每组次数加三成，最后一组要有点吃力"),
        ("全身循环", "上肢 / 下肢 / 核心各一个动作连着做，循环 4 轮"),
        ("放松日", "只做拉伸和轻量徒手动作，让肌肉缓过来"),
    )),
)
# 减脂 / 快走 / 骑车 / 打球这些没有专门动作表的，走通用有氧。
_SPORT_GENERIC = ("有氧", (
    ("动起来", "快走或慢骑，能说话但唱不了歌的强度"),
    ("加 5 分钟", "比昨天多动五分钟，别一下加太多"),
    ("换一种", "换个项目（快走 / 骑车 / 打球），别让身体太适应"),
    ("间歇", "快 1 分钟 + 慢 1 分钟，来回 8 组"),
    ("拉长一点", "按目标时长做完，最后 5 分钟慢下来"),
    ("出点汗", "强度提到微微喘，能坚持完整段就行"),
    ("轻松日", "今天只动一半时间，重点是拉伸放松"),
))
# 每天一条小提醒（不重复），和作息表同一个做法。
_SPORT_TIPS = (
    "出门前别吃太饱，饭后至少隔一小时再练",
    "练完先慢走两分钟再停下来，别立刻坐下",
    "今天多喝点水 —— 出汗多的时候口渴总是迟到",
    "鞋比衣服重要，底磨平了就换一双",
    "哪块肌肉酸得厉害就绕开它，练别的地方",
    "睡前把明天的运动服摆出来，省掉一个不去的理由",
    "这周练了几天？只跟自己上周比，别跟别人比",
)


def _sport_kind(goal: str) -> tuple:
    s = goal or ""
    for pat, label, acts in _SPORT_KINDS:
        if re.search(pat, s):
            return label, acts
    return _SPORT_GENERIC


def _sport_slot(courses: list, day, mins: int, prefer: int = 20 * 60) -> tuple:
    """给这一天挑一个**真没课**的时段。

    不套 `free_slots` 的空档表：那是按"能坐下学两小时"切的（只到 20:00、
      18:00-20:00 还被标成饭点）。跑步只要半小时，20:00-20:30 本来就是空的，
      照空档表反而会排到早上八点或饭点上。这里只用它的**上课时段**做冲突判断。
    """
    busy: list = []
    try:
        rows = (free_slots(courses, day.isoformat(), 1) or {}).get("days") or []
        busy = (rows[0].get("busy") or []) if rows else []
    except Exception:                       # noqa: BLE001
        busy = []

    def _free(a: int) -> bool:
        b = a + mins
        if b > 23 * 60 + 30:
            return False
        return not any(_minutes(x.get("start", "")) < b
                       and _minutes(x.get("end", "")) > a for x in busy)

    # 首选用户习惯的时段，其次往后再往早找 —— 总有半小时是空的。
    for a in (prefer, 21 * 60, 18 * 60 + 30, 7 * 60, 12 * 60 + 30):
        if _free(a):
            return a, a + mins
    a = max(7 * 60, min(prefer, 21 * 60))
    return a, a + mins


def _sport_plan(goal: str, days: int, start=None, courses=None) -> str:
    """运动类目标的计划：每天一段，练什么 / 多久 / 注意什么。"""
    base = start or ddate.today()
    days = max(1, min(int(days or 7), 14))
    hours = parse_daily_hours(goal)
    label, acts = _sport_kind(goal)
    dw = parse_daily_window(goal)
    if hours:
        mins = int(round(hours * 60))
    elif dw:                                # 只说时段没说时长：按时段长度来
        mins = dw["hi"] - dw["lo"]
    else:
        mins = 30
    mins = max(15, min(120, mins))
    # 说了「晨跑 / 早起跑」就排早上；否则默认晚上八点（晚饭后、宿舍熄灯前）。
    prefer = 6 * 60 + 50 if re.search(r"晨跑|早晨|早上|清晨|早起", goal) else 20 * 60
    lines: list = [
        "【运动目标】每天%s %d 分钟" % (label, mins),
        "",
        "先说一句：**别一上来就加量**。前三天按能坚持的强度来，之后再加；"
        "每次先热身 5 分钟、结束拉伸 5 分钟 —— 这两段不算在这 %d 分钟里。"
        % mins,
    ]
    for i in range(days):
        d = base + timedelta(days=i)
        if dw:
            # 说了「早上」只用来定**起点**；时长以用户说的分钟数为准
            # （「早上跑步四十分钟」若取 07:00-09:00，写了 40 分钟会排出两小时）。
            lo = dw["lo"]
            hi = (lo + mins) if hours else dw["hi"]
        else:
            lo, hi = _sport_slot(courses or [], d, mins, prefer)
        act, how = acts[i % len(acts)]
        lines.append("")
        lines.append("· 第 %d 天（%s %s）" % (i + 1, d.isoformat(),
                                            _HABIT_WD[d.weekday()]))
        lines.append("    - %s-%s：%s —— %s" % (_hhmm(lo), _hhmm(hi), act, how))
        lines.append("    - %s" % _SPORT_TIPS[i % len(_SPORT_TIPS)])
    lines.append("")
    lines.append("【怎么算坚持下来了】连续两周每周动 5 天以上，再谈加量；"
                 "酸疼超过三天不缓解就停一天，别硬扛。")
    lines.append("配速、心率、卡路里这些我这儿没有数据，就不瞎报了 —— "
                 "按「能坚持、第二天不难受」的强度来最稳。")
    return "\n".join(lines).rstrip()


def _drop_event_day(plan: str, goal: str, start, today=None) -> str:
    """把「考试当天」那一整块从复习计划里删掉。

    口径来自用户：「这周五考试，帮我复习」应该是**从今天排到
      周四**，周五去考 —— 不是周五还在复习。`_plan_days_of` 已经按这个口径算天数
      （24、25、26 三天），但模型仍会照「复习到考试那天」的老习惯写一块
      「（周五）的学习计划」。补天只往前补、不删后面，
      于是交付里既有 24~26、又有 27，等于让用户考完再复习一遍。

    只对**事件型**目标生效（考试 / 答辩 / 汇报 / 面试…）：
      「明天要交作业」这类截止型不能删 —— 截止当天「上午把作业交了」是正经一步。

    只在「单点日期」时生效（`rng[1] == 1`）：说「20-22 号复习」是**区间**，
      区间里的每一天都该有内容，哪怕最后一天正好也在考试。
    """
    if not plan or not _EVENT_HINT.search(goal or ""):
        return plan
    # 截止型（「明天要交作业」「周五截止」）不删：截止当天「上午把作业交了」
    #   是正经一步，删掉反而漏了用户最需要的那件事。
    if _DEADLINE_HINT.search(goal or ""):
        return plan
    rng = parse_date_range(goal or "", today or ddate.today())
    if not rng or rng[1] != 1:
        return plan
    ev = rng[0]
    if ev <= start:                       # 事件已过去 / 就是起点，没有可删的
        return plan

    lines = plan.split("\n")
    # 只认**标题行**：正文里写的「（11月27日考试重点）」不是一天的开头。
    head = next((i for i, ln in enumerate(lines)
                 if _is_day_head(ln) and _day_mark(ln, start, {})[0] == ev), None)
    if head is None:
        return plan
    tail = len(lines)
    for j in range(head + 1, len(lines)):
        # 下一个日期标题 / 文末的「【执行建议】」这类整篇说明 —— 都算这一天结束。
        # 只认日期标题不够：事件日正好是最后一天时，后面的执行建议会一起删掉。
        if (_is_day_head(lines[j]) and _day_mark(lines[j], start, {})[0]) \
                or lines[j].lstrip().startswith("【"):
            tail = j
            break
    rest = lines[:head] + lines[tail:]
    # 只剩执行建议、一天都不剩：返回空串，让调用方退回本地计划
    #   （`_plan_impl` 已经在空字符串时改走 `_local_plan`）。否则用户收到
    #   一份只有「【执行建议】」的"计划"，看起来像排版坏了。
    if not any(_is_day_head(x) for x in rest):
        logger.warning("删掉事件当天后没有一个日期块（%s），改走本地计划", ev)
        return ""
    logger.info("计划里删掉事件当天那一块（%s），复习只排到前一天", ev)
    return "\n".join(rest).strip("\n")


def _fill_missing_days(plan: str, courses: list, goal: str, start, need: int,
                       window: tuple | None = None,
                       daily_min: int | None = None) -> str:
    """AI 计划漏了开头/结尾的某几天时，用本地空档版把缺的那几天补上。

    为什么不让模型补：「排三天」只交两天时重排两次，
      两次都卡在「GLM 请求超时」，用户白等二十多秒拿到的还是两天。
      补一天是算得出来的事，本地做更快也更稳。
    只补首尾：中间缺一天时插进去会把顺序弄乱，宁可不补。
    """
    if not plan or not need or need < 2:
        return plan
    have = set()
    for ln in plan.split("\n"):
        # 只数标题行：正文里顺口提一句「11-27 要交」不该被当成"那天已经排了"
        if not _is_day_head(ln):
            continue
        d, _wd = _day_mark(ln, start, {})
        if d:
            have.add(d.isoformat())
    if not have:
        return plan
    want = [(start + timedelta(days=i)).isoformat() for i in range(need)]
    miss = [d for d in want if d not in have]
    if not miss:
        return plan
    first, last = min(have), max(have)
    if any(first < d < last for d in miss):     # 缺在中间：位置不好插
        return plan
    try:
        local = _local_plan(courses, goal, need, start=start, window=window,
                            daily_min=daily_min)
    except Exception as e:                      # noqa: BLE001
        logger.warning("本地补天失败：%s: %s", type(e).__name__, e)
        return plan
    blocks: dict = {}
    for b in re.split(r"(?=^· 第 )", local, flags=re.M):
        m = re.search(r"（(\d{4}-\d{2}-\d{2})", b)
        if m and b.startswith("· 第 "):
            # 「· 第 1 天」→「· （周五）」：
            # 不让本地序号和模型自己写的序号对不上（否则会出现两个「第 1 天」）。
            fixed = re.sub(r"^· 第 \d+ 天（(\d{4}-\d{2}-\d{2})\s*(周[一二三四五六日])）",
                           r"· \1（\2）", b.strip())
            fixed = fixed if fixed != b.strip() else re.sub(
                r"^· 第 \d+ 天（", "· ", b.strip())
            # 本地那份最后的「【执行建议】」不是这一天的事，别一起搬过来
            blocks[m.group(1)] = fixed.split("\n【")[0].rstrip()
    head = [blocks[d] for d in miss if d < first and d in blocks]
    tail = [blocks[d] for d in miss if d > last and d in blocks]
    if not head and not tail:
        return plan
    lines = plan.split("\n")
    if head:
        idx = 0
        for i, ln in enumerate(lines):
            if not _is_day_head(ln):
                continue
            d, _wd = _day_mark(ln, start, {})
            if d:
                idx = i
                break
        lines[idx:idx] = ("\n".join(head) + "\n\n").split("\n")
    out = "\n".join(lines).rstrip()
    if tail:
        out += "\n\n" + "\n\n".join(tail)
    return out


def _local_plan(courses: list, goal: str, days: int, start=None,
                window: tuple | None = None, daily_min: int | None = None) -> str:
    """无 AI 时的兜底计划：按时间表占用情况，把剩下的空档排成学习时段。

    不依赖任何外部服务，纯本地推导，保证「AI 没配 / 网络不通」时页面也有内容。

    空档来自 `free_slots`（与 AI 那条路同一个实现）：课表只用来**避开已占用的
    时间**，课表为空时按 08:00-22:00 的通用作息排 —— 不会因为没导入课表就只剩
    两行「专注时段 / 复习时段」的占位。每段 ≤2 小时，每天合计按
    `_cap_min`（用户给的量，或 `DEFAULT_FALLBACK_DAILY_MIN`）压。
    """
    # 有没有课 —— 只影响开头那句说明的措辞（下面每天按 _course_on_date 现算）
    has_courses = any((c.get("name") or "").strip() for c in courses)
    # 目标里点了哪几门（「数据结构 + 英语」）。**要在写「学习目标」之前算**：
    #   只问 `_goal_subject`（单数）时，点了名但课表里没有的科目会返回空，
    #   于是标题印「按你的要求排的安排」，下面几段却写着「数据结构：…」——
    #   同一份计划里，标题说不知道学什么、正文又说得很具体。
    _subj_list = _goal_subjects(goal, courses)
    # 对话框里说「改成下周」、模型超时走兜底时，这一行会印成
    #   「【学习目标】改成下周」—— 那是**指令**，不是目标，用户看不出要学什么，
    #   还会以为系统没听懂。同类句子：「你重新排一下」「太满了」「排三天」。
    #   认不出"学什么"时就不照抄原文，换成一句中性说明（比原文诚实）。
    _goal_txt = (goal if (_subj_list or _goal_subject(goal, courses))
                 else "按你的要求排的安排")
    # 用户给的**每日总量**（「每天只学一小时」「每天两小时」）：兜底按它压。
    #   `parse_daily_hours` 是 AI 那条路本来就在用的解析器，两条路口径必须一致 ——
    #   否则 AI 正常时排 1 小时、超时降级后变 40 分钟，同一个人问同一句话两种答案。
    try:
        _dh = parse_daily_hours(goal)
    except Exception:                                  # noqa: BLE001
        _dh = None
    # 调用方给了就优先用它（「太满了」这种目标里没有时长、但上一轮有量）；
    # 否则从这句话里认。
    _daily_min = (int(daily_min) if daily_min
                  else (int(round(_dh * 60)) if _dh else 0))
    _daily_txt = ("%g 小时" % (_daily_min / 60) if _daily_min >= 60
                  else "%d 分钟" % _daily_min) if _daily_min else ""
    # 真正生效的每日上限：用户说了就按用户说的，没说就按目标类型的默认值。
    #   背单词和"复习整门课"不是一个量级：一天 4 小时背单词既记不住、也不现实，
    #   所以 words 单独给 2 小时；其余用 DEFAULT_FALLBACK_DAILY_MIN（见其注释）。
    _kind = _fallback_kind(goal)
    _cap_min = _daily_min or (120 if _kind == "words" else DEFAULT_FALLBACK_DAILY_MIN)
    _cap_dur = ("%g 小时" % (_cap_min / 60) if _cap_min >= 60
                else "%d 分钟" % _cap_min)
    # 这几句是**给用户看的**，不能露实现词。
    #   不能写「（本地生成·未接入 AI）」「当前 AI 服务未配置或暂时不可用」——
    #   这类措辞传达的是系统故障，而不是"这份计划是兜底版"。
    #   三处兜底（有课表 / 只排一段 / 空课表）用同一句开头：
    #   说清"这次没一次排到位"+ 下一步能做什么（再说一次就重排）。
    _intro = (
        # 点了时段（「每天晚上八点到十点」）时先说时段：这份计划只覆盖那一段，
        #   说成"按时间表空档排的"会让人以为全天都能安排。
        ("这次没能一次排到位 —— 我先按你定的时段搭了一版框架，可以直接照着做。"
         "想让我按目标重排一遍，把刚才那句话再说一次就行。")
        if window else
        ("这次没能一次排到位 —— 我先按你的时间表空档搭了一版框架，可以直接照着做。"
         "想让我按目标重排一遍，把刚才那句话再说一次就行。") if has_courses else
        "这次没能一次排到位。你的时间表还是空的，下面先按**大学生没有排课的"
        "一天**排了通用作息 —— 导入时间表后重排，会按真实空档重来。")
    # 课表为空时不能再说「按你的课表算出来的空档」—— 上面刚说完
    #   「你的时间表还是空的」，下一句就自相矛盾。
    _w_txt = ("%s-%s" % (_hhmm(window[0]), _hhmm(window[1]))) if window else ""
    # 每天的总量必须写出来：只说「每段不超过 2 小时」，用户会以为一天能排 8 小时
    #   用户点过时段、而那个时段本身比上限还短时不再重复。
    _cap_txt = ""
    if _daily_min:
        _cap_txt = "、每天合计约 %s" % _daily_txt
    elif not window or (window[1] - window[0]) > _cap_min:
        _cap_txt = "、每天合计不超过 %s" % _cap_dur
    _scope = ("  · 只排你点的那一段（**每天 %s**），每段不超过 2 小时%s；" % (_w_txt, _cap_txt)
              if window else
              ("  · 下面的时段是**按你的时间表算出来的空档**，每段不超过 2 小时%s；" % _cap_txt
               if has_courses else
               "  · 下面的时段是按**没课的一天**（08:00-22:00）排的，每段不超过 2 小时%s；"
               % _cap_txt))
    lines = [
        f"【学习目标】{_goal_txt}",
        "",
        f"【未来 {days} 天安排】",
        _intro,
        "",
        "【怎么用这份表】",
        _scope,
        ("    「已有安排」那几段是课，不要动 —— 有课的时间不排自习。"
         if has_courses else
         "    导入时间表后重排，才会按你真实的时间表空档来。"),
    ]
    # 用户说的是「每天晚上」这类**每天固定时段**：兜底也只排那一段，
    #   其余时间一个字都不排（AI 那条路同样按窗剪，见 clamp_daily_window）。
    if window:
        lines.append("    那天这段正好有课或已经过了，就如实留白。")
        lines.append("")
    elif _kind == "words":
        # 背单词不讲"上午做难题、下午动手"那套：它靠重复次数，不靠单次时长。
        #   给一条能照着做的节奏，比一句通用的时段分工有用。
        lines += [
            "  · 背单词靠**重复次数**，不是单次时长：两段之间隔开几个小时，",
            "    比连着背两小时记得牢 —— 第二段先把第一段过一遍，再往下走。",
            "  · 22:30 前收工，别熬夜 —— 睡眠不足时记住的词，第二天会掉一半",
            "",
        ]
    else:
        # 只在"排一整天"时讲这套时段分工 —— 只排晚上的计划里，
        # 再说「上午留给最难的内容」就是自相矛盾。
        lines += [
            "  · 上午留给最难的内容，下午做需要动手的（题 / 实验 / 写代码），",
            "    晚上做背记和回顾。同样的两小时，放在不同时段效果差很多。",
            "  · 22:30 前收工，别熬夜 —— 第二天的效率比今晚多刷两道题重要",
            "",
        ]
    # 用户给了「时间配方」（18-22 点、英语 60、高数 30、休息 10、剩下 WPS）时，
    #   兜底也必须照用户的配方排 —— 否则 AI 一超时，用户看到的又是一份"没按我说的排"的模板，
    #   同样属于"没按我说的排"。时刻表同样是 study_agent 算好的那一份，不另写一套。
    _rc = parse_time_recipe(goal)
    if _rc:
        base = start or ddate.today()
        out = [
            f"【学习目标】{_goal_txt}",
            "",
            f"【未来 {days} 天安排】",
            "这次没能一次排到位 —— 下面按**你自己定的时间安排**逐日排好了。",
            f"固定时间窗：{_rc['start']}-{_rc['end']}",
            "",
        ]
        for i in range(1, days + 1):
            day = base + timedelta(days=i - 1)
            wd = "一二三四五六日"[day.weekday()]
            out.append(f"· 第 {i} 天（{day.isoformat()} 周{wd}）")
            clash = [
                f"{c.get('start','')}-{c.get('end','')} {c.get('name','')}"
                for c in courses
                if _course_on_date(c, day)
                and c.get("start") and c.get("end")
                and c["start"] < _rc["end"] and c["end"] > _rc["start"]
            ]
            if clash:
                # 有课就如实说，绝不把配方时间挪走（挪了就不是用户要的东西了）
                out.append("    - 这个时段有课：" + "、".join(clash[:2])
                           + " —— 有课的那几段跳过，其余照下面的时间执行")
            for b in _rc["blocks"]:
                out.append(f"    - {b['start']}-{b['end']} {b['what']}")
        out += ["", "【执行建议】",
                "1. 到点就换，别把 30 分钟的一段拖成 1 小时 —— 休息那 10 分钟也别省。",
                "2. 前一天没做完的，第二天不要叠加，跳过继续。"]
        return "\n".join(out)

    # 逐日按**真实空档**排，不再印固定作息。
    #   不能每天固定写「上午 08:00-11:30 / 下午 14:00-17:00 / 晚间 19:30-21:30」，
    #   三个毛病叠在一起：
    #     ① 那几段常常**压在课上** —— 10:50 有课，08:00-11:30 照印不误；
    #     ② 每段 3~3.5 小时，和本项目要求 AI「单段不超过 2 小时」自相矛盾；
    #     ③ 十四天一字不差，等于没排。
    #   现在用 AI 那条路**同一个函数**算空档（`free_slots`）：每段 ≤2 小时、
    #   避开上课与饭点、当天已过去的时段不排；每天的重点按七步节奏轮换。
    #   不再另写一份"从 08:00 减到 22:00"的实现：两份必然分叉
    #      表现为「兜底计划说有空、课表页说有课」，用户没法理解为什么。
    try:
        _free = free_slots(courses, (start or ddate.today()).isoformat(), days)
        _rows = {r.get("date"): r for r in (_free.get("days") or [])}
    except Exception as e:                      # noqa: BLE001
        logger.warning("兜底计划算空档失败，退回不带时段的版本：%s: %s",
                       type(e).__name__, e)
        _rows = {}
    # 兜底计划必须带上用户点名的对象（科目 / 考试 / 要交的东西）——
    #   否则「数据结构期末」降级后十四天看不到「数据结构」。
    _subj = _goal_subject(goal, courses)
    # 目标里点了几件事（「数据结构 + 六级」）就**按段轮换**：兜底有时间把它们
    #   都排上，不要把第二件事整份丢掉。
    _rota = _subj_list if len(_subj_list) > 1 else []
    _subj = _rota[0] if _rota else (_subj_list[0] if _subj_list else _subj)
    # 动作表按目标类型选：报告走做事节奏、背单词走背记节奏、其余按应试
    if _kind == "deadline":
        _phases, _fills = _FALLBACK_DEADLINE, _FALLBACK_DEADLINE_FILL
    elif _kind == "words":
        _phases, _fills = _FALLBACK_WORDS, _FALLBACK_WORDS_FILL
    elif _kind == "sport":
        _phases, _fills = _FALLBACK_SPORT, _FALLBACK_SPORT_FILL
    else:
        _phases, _fills = _FALLBACK_PHASES, _FALLBACK_FILL
    # `_daily_min` 已在函数开头算好（还要给上面那句说明用），这里不要重复算。
    for i in range(1, days + 1):
        # 起点优先用「用户点名的日期」（"排 20-21 号"）；没点名才是今天。
        #   两个分支都用同一个 base，避免 AI 版和兜底版排出不同的日子。
        day = (start or ddate.today()) + timedelta(days=i - 1)
        wd = "一二三四五六日"[day.weekday()]
        row = _rows.get(day.isoformat()) or {}
        phase = _phases[(i - 1) % len(_phases)]
        _subj_today = _rota[(i - 1) % len(_rota)] if _rota else _subj
        lines.append(f"· 第 {i} 天（{day.isoformat()} 周{wd}）")
        # 当天的条目先攒起来、**按开始时间排**再印。
        #   不能"课先、自习后"：下午 14:00 的课会印在上午 08:00 的自习前面，
        #   用户看的是时间顺序，不是"课表事实"和"我排的"的分类。
        _entries: list = []
        for b in (row.get("busy") or [])[:4]:
            _entries.append((_minutes(b.get("start", "")),
                             "    - 已有安排：%s-%s %s"
                             % (b.get("start", ""), b.get("end", ""), b.get("what", ""))))
        segs = _fallback_segs(row.get("free") or [],
                              # 长计划不能一天塞四段：30 天 × 4 段 = 120 行，
                              #   看着像机器排的（每天的总量另有 `_cap_min` 兜着）。
                              #   给了窗口时先多取几段再裁，否则 21:00-22:00 这种
                              #   靠后的窗口会被 limit 提前截掉（见 _fallback_segs）。
                              limit=(12 if window else
                                     (4 if days <= 10 else (3 if days <= 20 else 2))),
                              max_min=(60 if _kind == "words" else SLOT_MAX_MIN))
        if window:
            # 把跨出窗口的段**裁到窗口里**，而不是整段丢掉：
            #   「每天晚上九点到十点背单词」那天空档是 19:00-22:00，
            #   整段不在 21-22 里 → 七天里有六天印「这段时间没有可排的空档」，
            #   而 AI 那条路（clamp_daily_window）是裁的 —— 两条路必须同一个口径。
            _clipped = []
            for s in segs:
                a, b = _minutes(s["start"]), _minutes(s["end"])
                a, b = max(a, window[0]), min(b, window[1])
                # 20 分钟就够一段：用户点的是「每天九点到十点」，21:31 提需求时
                #   今天只剩 29 分钟 —— 卡 30 分钟会把今天直接判成"留白"，
                #   而 25 分钟背单词本来就是能干的事。
                if b - a >= 20:
                    _clipped.append({"start": _hhmm(a), "end": _hhmm(b),
                                     "minutes": b - a})
            segs = _clipped
            if not segs:
                # 空档数据本身不覆盖这个窗口时（默认的一天只排到 20:00），
                #   用户已经明确说了「每天晚上九点到十点」—— 就按用户说的时间排。
                #   只有那个时段确实有课才留白。按用户给的时间排，比因为
                #   本项目的默认作息只到 20:00 就印七天「留白就行」更可信。
                _w_lo, _w_hi = window[0], window[1]
                if day == ddate.today():
                    # 「今天」的窗口已经过去一截：从**现在往后**排，别印一个
                    # 21:00 开始、而此刻已经 21:25 的时段（用户会以为漏了半小时）。
                    _n = datetime.now()
                    _nm = (_n.hour * 60 + _n.minute + 4) // 5 * 5   # 取整到 5 分钟
                    _w_lo = max(_w_lo, _nm)
                _clash = [
                    b for b in (row.get("busy") or [])
                    if _minutes(b.get("start", "")) < _w_hi
                    and _minutes(b.get("end", "")) > _w_lo
                ]
                if not _clash and _w_hi - _w_lo >= 20:
                    segs = [{"start": _hhmm(_w_lo), "end": _hhmm(_w_hi),
                             "minutes": _w_hi - _w_lo}]
        # 背单词取**当天最早和最晚**的空档各 1 小时（早上 + 晚上）：
        #   不能拿 `_fallback_segs` 切出来的相邻块 —— 那是同一段连续时间，
        #   取首尾还是连着（08-09 / 11-12），起不到间隔重复的作用。
        #   用户点了时段时不改 —— 那是他自己定的。
        if _kind == "words" and not window:
            _wb = [(_minutes(s.get("start", "")), _minutes(s.get("end", "")))
                   for s in (row.get("free") or [])]
            _wb = [(a, b) for a, b in _wb if a >= 0 and b - a >= 30]
            if _wb:
                _pick = [_wb[0]] if len(_wb) == 1 else [_wb[0], _wb[-1]]
                segs = [{"start": _hhmm(a), "end": _hhmm(min(b, a + 60)),
                         "minutes": min(b, a + 60) - a} for a, b in _pick]
        # 每天的总量按 `_cap_min` 压：用户说了「每天只学一小时」就按一小时，
        #   没说就按默认上限（4 小时，见 DEFAULT_FALLBACK_DAILY_MIN）。
        #   不能无视每日量：AI 一超时，「每天一小时」变成 40 分钟 / 90 分钟混着排，
        #   用户看到的就是"没听我说"（实测：7 天里 6 天 40 分钟
        #   1 天 90 分钟）。这一层在窗口裁剪之后再压一次，两条分支都覆盖到。
        segs = _cap_daily_total(segs, _cap_min)
        if not segs:
            # 课排满了，或者今天已经太晚 —— 如实说，不要挤一段假空档出来
            _entries.append((24 * 60, "    - 这段时间没有可排的空档（那个时段有课 / 已经过了），留白就行"
                             if window else
                             "    - 这天没有可排的空档（课排满 / 今天已经太晚），留白就行"))
            for _s, _line in sorted(_entries, key=lambda x: x[0]):
                lines.append(_line)
            continue
        for k, f in enumerate(segs):
            # 一天里点了两门以上科目时**按段轮换**：只按天换的话，
            #   「复习数据结构和英语」会一整天都是数据结构（4 段 8 小时），
            #   英语要等到第二天 —— 用户说的"两门都复习"当天只兑现了一半。
            _subj_seg = (_rota[((i - 1) + k) % len(_rota)] if _rota else _subj_today)
            # 第一段放当天的重点，其余换成不同动作；**按天错位**取，
            # 否则每天第 2 段起又是同一串（「接着往下做 / 换一类题型 / 整理错题」）。
            if k == 0:
                what = ("%s：%s" % (_subj_seg, phase[1])) if _subj_seg \
                    else ("%s —— %s" % (phase[0], phase[1]))
            else:
                # 每天整块错开 3 个槽位（第一段占 phase，一天最多 3 个 fill）。
                #   若用 `(k-1 + i-1)`：天 1 取 0,1,2，天 2 取 1,2,3 —— 相邻两天
                #   重叠 2 条，同一句会在三天里各出现一次（实测：
                #   「回顾当天内容」出现 3 次）。改后 20 条池子够 6 天不重样。
                what = _fills[((i - 1) * 3 + (k - 1)) % len(_fills)]
                if _subj_seg:
                    what = "%s：%s" % (_subj_seg, what)
            _entries.append((_minutes(f["start"]),
                             "    - %s-%s：%s" % (f["start"], f["end"], what)))
        for _s, _line in sorted(_entries, key=lambda x: x[0]):
            lines.append(_line)
    lines += [
        "",
        "【执行建议】",
        "1. 每天先做最难的那件事，别从简单的刷起。",
        "2. 每 50 分钟起来歇 10 分钟 —— 两小时的段不要一口气坐到底。",
        "3. 每周留半天机动、留一晚完全休息 —— 排太满的计划一定执行不下去。",
        "4. 周末花 30 分钟复盘，比多刷两套卷子有用。",
        "5. 大学生的时间要分给多条线：专业课、四六级、竞赛/项目、社团，",
        "   别只顾一头；每周检查一次各条线的进度。",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 课表截图导入：用智谱视觉模型（glm-4v 系列）直接读图，产出结构化课表。
#
# 为什么不上 OCR 而是直接看图：
#   课表截图是「表格 + 彩色块 + 小字」，通用 OCR 拿到的是大量散字，还得自己
#   还原行列关系；视觉大模型能直接把「周三第三节 = 高等数学 @ 博文楼301」这种
#   语义关系读出来，省掉一整套版面分析。
#
# 识别一定会有错（模型不是 100% 准），所以设计上有两道保险：
#   1. 后端做「结果清洗」：楼名对不上校园表、节次超范围、时间格式不对，
#      全部标进 uncertain，而不是猜一个填进去；
#   2. 前端把 uncertain 的格染色 + 弹框列出待补全项，让用户自己确认。
# 优先少填一格让用户补，也不要静默填错让用户上课跑错楼。
# ---------------------------------------------------------------------------

# 校园里真实存在的**教学楼**名（与 frontend/js/campus.js 的 BUILDINGS 保持一致：南区 4 + 北区 6）
#
# 这里只放「教学楼」：导航页能选更多点位，但课表地点只可能是教学楼。
#    原因：本表有两个用途，都是围绕「上课地点」的 ——
#      1. 课表截图识别时当白名单，把模型的幻觉收敛到真实楼名上；
#      2. 从教室编号里反推楼栋（如「知行楼A203」-> 知行楼），判断该按南区还是北区作息。
#    课表里出现的地点永远是上课的地方，不会写「东区餐厅」「菜鸟驿站」。
#    把这些生活设施加进来，只会让 AI 更容易把教室编号误认成某栋楼，有害无益。
#
#    导航目的地是另一回事：那边用前端的 CAMPUS_PLACES（含宿舍/食堂/操场等 44 个点位，
#    精简过），不经过本表。所以「能导航的点位」比「教学楼」多是正常的。
#
# 操场**不在**本表里，但要和「地图上有没有操场」区分清楚 ——
#   它**是**一个可导航的目的地（在 campus.js 的 CAMPUS_PLACES 里，
#   type=other），但**不是教学楼**，
#   所以仍然不进 KNOWN_BUILDINGS。否则 AI 会把课表截图里的「田径场」当成一栋
#   可导航的教学楼，而体育课的地点本来就不需要按楼栋算南北区作息。
KNOWN_BUILDINGS = {
    "商德楼", "博文楼", "雅颂楼", "正德楼",
    "知行楼", "载德楼", "润知楼", "启智楼", "致远楼", "平远楼",
}

# 楼栋**别名表**：教务表格里写的是简称 / 旧称 / 带后缀的写法，统一规范成正式楼名。
#
# 为什么要有这张表：
#   教务系统导出的课表用的是**口语简称**（「商教514」而不是「商德楼514」），
#   而 KNOWN_BUILDINGS 里只有正式名。没有这张表时，「商教514」匹配不上任何一栋楼，
#   后果是**这栋楼没有坐标、不能导航**，而且核对弹窗里会把它标黄 ——
#   问题在系统不认识这个叫法，而非输入有误。
#
# 两个必须遵守的规则（写错了会误伤别的楼）：
#   1. **键要短于值，且必须是「不会出现在别的楼名里」的串**。
#      比如不能把 "德" 当成别名 —— 「正德/载德/商德」都含它，会互相抢。
#      所以这里一律用完整的两字简称（商教 / 文教…），不用单字。
#   2. 替换要用**整串替换**（下面的 _normalize_building_alias 用的是 replace），
#      不是"包含判断"。因为原文是「商教514」，要把「商教」换成「商德楼」，
#      变成「商德楼514」，而不是简单地把 building 设成商德楼、丢掉教室号。
#
# 目前只收录**确认过**的写法。以后再遇到新简称，往这里加一行即可 ——
# 这里独立匹配，不走 _norm_building：图片识别那条路的口径不同。
BUILDING_ALIASES = {
    "商教": "商德楼",     # 用户确认：课表上的「商教513/514」就是商德楼
}

# 别名替换后仍要能识别出的正式名（顺序无关，_norm_building 自己按长度排）
assert all(v in KNOWN_BUILDINGS for v in BUILDING_ALIASES.values()), \
    "别名表的「值」必须是 KNOWN_BUILDINGS 里的正式楼名，否则替换完还是认不出"


def _normalize_building_alias(text: str) -> str:
    """把地点文字里的**简称**换成正式楼名，返回替换后的整串。

    只做替换、不做判断 —— 认不认得出这栋楼是 _norm_building / 调用方的事。

    用 replace 而不是"整体赋值"是有意的：
      原文「商教514」里，「商教」是楼、「514」是教室号。
      整体赋值成 "商德楼" 会把 514 丢掉，用户就看不到自己在哪个教室了。
      所以这里是**串内替换**，保持其余文字不动。
    """
    if not text:
        return text
    out = text
    for alias, full in BUILDING_ALIASES.items():
        if alias in out:
            out = out.replace(alias, full)
    return out

# 北区楼栋（作息比南区早 5-10 分钟）。已知楼名时按对应区套上课时间。
NORTH_BUILDINGS = {"知行楼", "载德楼", "润知楼", "启智楼", "致远楼", "平远楼"}

# 视觉模型识别课表的指令。要点：
#   - 强制只要 JSON，方便解析（尾部带 ``` 也容忍，见 _extract_json）
#   - **示例里绝对不能出现具体课名**（见下方「为什么示例全是占位符」）
#   - 明确「没看清就留空 + 记进 uncertain」，不要让模型硬猜
#   - 给死楼名白名单和节次范围，把幻觉收敛到可校验的空间里
#
# ---------------------------------------------------------------
# 示例里必须用 `<课名>` 这类占位符
# ---------------------------------------------------------------
# 写具体课名时，GLM-4V 会把示例当成答案照抄：返回的课名与图片内容无关，
#   而且 JSON 合法、不报错、不标存疑，等于静默给出一份假课表。
# 用户看到的就是「你还没有添加任何课程」，白忙一场还找不到原因。
#
# 这就是典型的 few-shot 泄漏：具体的示例值会被小模型当成待填内容。
# 所以示例里的**每个可变位置都必须是占位符**，让它模仿不了具体值。
#
# 另外发现：示例越短，模型越倾向于**编造**内容（给一张字体渲染乱码的图，
# 它会笃定地说图上写着「基础化学实验B」）。所以必须**主动要求它「读不清就留空」**，
# 否则它优先编一个看起来合理的课名，也不愿意输出空。
VISION_PROMPT = """这是一张中文大学课程表截图。请把它读成一个**二维数组 grid**。

格式就是这样（下面每个尖括号都是**占位符**，请替换成你实际看到的字）：

{
  "grid": [
    ["<表头第1格>", "<表头第2格>", "<表头第3格>"],
    ["<第1行节次>", "<该行第1格内容>", "<该行第2格内容>"],
    ["<第2行节次>", "<同上>", "<同上>"]
  ]
}

## 怎么填这个 grid

1. **第 0 行 = 表头那一行**，从左到右照抄。
   表头常见写法是「周一 21」「周二 22」这种「星期 + 日期」，
   也可能有「09月」这种月份格 —— **一律整格原样照抄**，
   不要只保留「周一」、不要补全日期、也不要跳过任何一格。
2. **第 1 行起 = 表格的每一行**，一行一个子数组。
   每个子数组的**第 1 个元素是节次列**（表格最左边那一列），
   **后面依次是各列的内容，从左到右**。
3. ⚠️⚠️ **每一行的长度必须完全一样**（都等于表头的格数）。
   这一条最重要 —— 行内少写或多写一个元素，会让后面所有格子左右错位。
   哪一格没课就写**空字符串 `""`**，**用空串占位，不要省略、不要写 null**。

   ★★ 检查方法（请在输出前**逐行**做一遍）：★★
     数一数表头有几个格子（比如 7 个星期列 → 7 格）；
     然后**每一行都要数出同样多个格子**。
     某行最前面几格没课，就写几个 `""` 打头，**不能直接跳过开头**。
     举例：表头 4 格，某行是「第2格有课、其余空」，
     必须写成 ["节次文字", "", "课名", "", ""]（共 5 个元素 = 节次 + 4 格），
     **不能**写成 ["节次文字", "课名"]（少写会让课名被当成第 1 格）。
     宁可多写几个 ""，也**绝不能少写**。

   ⚠️ 特别注意「表格左边几列没课」的行：这种行最容易丢开头的空位。
     一定要把开头的 `""` 补齐，让有课的那一格落在**它真正所在的列**上。
4. 节次列的写法（照抄原文，不要改写）：
     · `第一节` `第二节`（单节）
     · `一二节 01,02` `三四节 03,04` `九十节 09,10`（连堂，一格占两节）
     · `08:00` `12:00` 这类纯时间行 —— 它们也占一行，**不要漏**
   连堂写法是两个节次数字连写，「一二节」就是「一」和「二」两个字，
   不是「一节课」。照抄，不要理解、不要润色。
   连堂行**只占一行**，不要拆成两行。

## 格子里写什么

5. 有课的格子，**照抄格子里的原文**。课表格子常印成一整串：
       `数据库原理与应用-邱烨@知行楼B`
   请**原样照抄整串**，不要自己拆、不要删掉教师和教学楼、不要改顺序 ——
   程序会用分隔符把它拆开，你擅自删减反而让我无从下手。
6. 一格里上下叠了两门课，写成 `"课名1|课名2"`，中间用竖线分隔。

## 看不清怎么办（非常重要）

- **绝对禁止编造课程名、教师名、教学楼名。**
- 一个字都看不清的格子，写**空字符串 `""`**。
- 只认得一部分的，**只写你真正看清的那部分**，认不出的字用 `?` 代替
  （只看清「数据库原理」就写 `"数据库原理?"`）。
- 宁可交一个带空格的诚实结果，也**不要**为了「填满」而写一个
  看起来合理、但图上其实没有的课程名。程序会把可疑的标出来让我人工核对。

## 最容易犯的错（务必避免）

- ❌ **不要照抄我这里给的占位符例子**（`<表头第1格>` 这种），
  它们只是格式说明，不是内容。
- ❌ **不要把某一行的空单元格省掉**。空着也要写 `""`，
  否则整行会向左塌缩、所有课错位到别的星期。
- ❌ **不要漏掉整行**。哪怕这一行（或后面几行）全校都没课，
  也要把节次写出来、后面全填 `""`。
- ❌ **不要漏掉节次列里的纯时间行**（`06:00` / `12:00` 等）。
- ❌ 不要输出任何解释文字、不要 Markdown 代码块标记，
  只输出这一个 JSON 对象。

现在开始识别："""

# 第二轮的「补读」指令：把网格里读到的课名，补上教师 / 教学楼 / 教室。
# 让模型一次性输出「网格 + 每门课的全部字段」会超出输出长度并串位；
# 拆成一维网格（短、准）再单独补详情，两轮都比一轮全字段强。
#
# 同第一轮：示例里**不能出现真实课名 / 教师名 / 楼名**，否则会被照抄。
# 楼名白名单是唯一允许出现具体值的地方 —— 因为那是「闭集」，
# 照抄它反而无害（照抄出来的楼名一定是合法楼名）。
DETAIL_PROMPT = """这是一张中文大学课程表截图。

我已经从图里读出了每节课的课程名，但还需要补齐**教师、教学楼、教室**这三项。
下面是已知的课程格子（格式：第K个星期列 节次 = 格子原文）：

{grid}

⚠️ 上图（{grid}）里每一行是一格课。请对照截图，为**每一格**补齐这三项，
输出**只包含一个 JSON 对象**，不要任何解释文字：

{{
  "details": [
    {{
      "weekday": 1,
      "slot": 1,
      "name": "<照抄上面给你的课程名>",
      "teacher": "<图上写的教师姓名，没有就写空字符串>",
      "building": "<从下面白名单里选，选不出写空字符串>",
      "location": "<教室号，没有就写空字符串>"
    }}
  ]
}}

规则：
- ⚠️⚠️ **weekday 必须由你自己看着图数出来**（这条最重要，请严格照做）：
  我会告诉你这一格是「第K个星期列」。请你**在截图上找到表头那一行**，
  从**表头里第一个星期列**开始数：第 1 个星期列 = 周一(1)，第 2 个=周二(2)……
  **数到第 K 个**，那就是这一格的 weekday。
  ⚠️ 注意别把表头左边的**月份、周次**那些格子数进去 —— 只数「周一/周二/…」这些。
  如果数出来和我给的 K 对不上，**以你在图上亲眼看到的为准**。
- slot 是该课所在节次。**这个照抄上面给你的节次文字，别改。**
- name **直接照抄上面给你的课程名原文**，不要改写、不要翻译、不要补全简称、
  也不要把教师名和楼名并进来。上面给你什么就写什么。
- building 教学楼名，**只能**从下面这个列表里选，选不出就留 ""：
  商德楼、博文楼、雅颂楼、正德楼、知行楼、载德楼、润知楼、启智楼、致远楼、平远楼
  注意：本列表里**没有**「操场」「体育馆」「图书馆」「宿舍」这类场所，
  遇到这些一律把 building 留 ""，把原名写进 location 即可。
  例：图上写「博文301」→ building="博文楼", location="301"；
      写「知行楼A203」→ building="知行楼", location="A203"。
- location 只填教室号（如 "301"、"A203"），教学楼自己单列，别塞进 location。
- teacher 任课教师；图上没写或看不清就留 ""。
- **三项都看不清时就都留 ""，没关系，程序会标黄让我手动补。绝对不要编造。**
  编一个看起来合理的教师名或教室号，比留空**有害得多**。
- 必须为上面列出的**每一格**都输出一条，一格都不能漏。

现在开始，只输出 JSON："""


def _salvage_rows(text: str) -> list:
    """从**被截断的网格 JSON**里，救回已经写完整的行对象。

    背景：第一轮让模型输出 `{"rows":[{"slot":1,"label":"...","cells":[...]}, ...]}`。
    当 rows 很多（16 行课表）或 cells 很长时，输出可能被 max_tokens 截断，
    于是 JSON 尾部不合法，`_extract_json` 返回空 —— 前面已经读对的十几行
    全都白读了，用户看到「没能从这张图里读出课程」。

    这里做的就是在「半截 JSON」里按大括号配对，把**结构完整**的 `{...}`
    对象一个个抠出来，其中带 `cells` 的就是一行可用的网格数据。

    为什么 require_key 是 "cells" 而不是 "name"：
       网格格式的行对象**根本没有 name 字段**（只有 slot / label / cells），
       沿用课程格式的 require_key="name" 会**一个都救不回来**，
       整个函数等于死代码。判据必须跟着数据格式走。

    Returns:
        行对象列表（可能为空）。每行会打上 `_truncated` 标记，
        供上层知道「这是救回来的，可能缺最后几行」。
    """
    out = salvage_objects(text, require_key="cells")
    for o in out:
        o["_truncated"] = True
    return out


def _norm_time(v) -> str:
    """把模型给的时间统一成 "HH:MM"；给不出合法值就返回空串。

    模型偶尔会写 "8:10"、"8:10-8:55"、"0810" 这类，这里尽量掰回来，
    掰不回来就当没给（前端会按节次套作息兜底），绝不硬编一个时间。
    """
    if v is None:
        return ""
    s = str(v).strip()
    if not s:
        return ""
    # "8:10-8:55" 这种取前半段
    s = s.split("-")[0].split("~")[0].strip()
    m = re.match(r"^(\d{1,2})\s*[:：.]\s*(\d{1,2})$", s)
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
        if 0 <= h <= 23 and 0 <= mi <= 59:
            return f"{h:02d}:{mi:02d}"
        return ""
    # 纯数字 "0810" / "810"
    m = re.match(r"^(\d{3,4})$", s)
    if m:
        d = m.group(1).zfill(4)
        h, mi = int(d[:2]), int(d[2:])
        if 0 <= h <= 23 and 0 <= mi <= 59:
            return f"{h:02d}:{mi:02d}"
    # "8点10分"
    m = re.match(r"^(\d{1,2})\s*[点时]\s*(\d{1,2})?\s*分?$", s)
    if m:
        h = int(m.group(1))
        mi = int(m.group(2) or 0)
        if 0 <= h <= 23 and 0 <= mi <= 59:
            return f"{h:02d}:{mi:02d}"
    return ""


def _strip_building_suffix(s: str) -> str:
    """从「楼301」「-302」「B101」这类尾巴里剥出教室号。

    只剥开头结尾的「楼/栋」和连接符，不用 str.strip("楼")——
    那是按字符集剥离，会把教室号里的字符也误删。
    """
    s = str(s or "").strip()
    s = re.sub(r"^[楼栋]\s*", "", s)          # 楼名粘过来时开头可能剩个「楼」
    s = re.sub(r"[楼栋]\s*$", "", s)
    return s.strip(" -—·－_").strip()


# 校园里的露天 / 场馆场地（不是教学楼，但**校园地图上有独立点位**）。
#   单独提出来是因为两处要用、且口径必须一致：
#     · `_is_virtual_place` —— 课表 @ 后面出现它们时不要当楼名、别标黄；
#     · `_is_venue_place` —— 问「游泳馆在哪」时直接指到地图，而不是回一句
#       「不是教学楼，可能是线上课」。
VENUE_WORDS = ("田径场", "操场", "体育馆", "游泳馆", "游泳池", "篮球场",
               "足球场", "羽毛球场", "网球场", "运动场", "球场")


def _is_venue_place(tail: str) -> bool:
    """是不是校园场馆（田径场 / 体育馆 / 游泳馆…）—— 地图上有独立点位。"""
    t = str(tail or "").strip()
    return bool(t) and any(k in t for k in VENUE_WORDS)


def _is_virtual_place(tail: str) -> bool:
    """判断 @ 后面这串是不是「虚拟地点」（不是教学楼）。

    课表里 @ 后面除了楼名，还常见这类：
        线上 / 慕课 / 网课 / 网络 / 网络工 / 云课堂 / 线上教学 / 腾讯会议…
    它们**不是教学楼**，不能进 building（那个字段要拿去导航，
    填错了会把人导到某栋不相干的楼）。统一放进 location 让用户看着办。

    必须放在 _norm_building 之前判断：_norm_building 用的是「楼名包含在文字里」
       的宽松匹配，「网络工」会被它当成某个含「网络」的楼名匹配上。
    """
    t = str(tail or "").strip()
    if not t:
        return False
    # 纯虚拟地点关键词，命中即算
    VIRTUAL = ("线上", "网课", "慕课", "网络", "云课堂", "腾讯会议", "钉钉",
               "直播", "录播", "雨课堂", "学习通", "超星", "智慧树", "虚拟")
    if any(k in t for k in VIRTUAL):
        return True
    # 另外一类：**校园里的露天/场馆场地** —— 见 `VENUE_WORDS`。
    #    它们不是「教学楼」，导航时也不该走教学楼那条路（校园 POI 另有对应点位）。
    #    体育课就写「赵鹏@田径场」—— 若不拦，_norm_building 匹配不上
    #    就会把它当「存疑楼名」标黄，用户看到一格莫名其妙的黄色提示。
    #    放进 location（当备注）最合适：既保留了信息，又不误导导航。
    if _is_venue_place(t):
        return True
    # 「第X实验室」这类不是教学楼但也不是虚拟 —— 交给 _norm_building 处理即可
    return False


# ---- 「像楼名但不是已知教学楼」的识别 ----
#
# 课表里出现、而 KNOWN_BUILDINGS 里**没有**的楼名：
#     「大学英语 语德楼-105」
#     「大学物理 实验楼-203」
#     「马克思主义基本原理 人文社科楼-102」
# 它们确实是校园里的楼，只是不在这 10 栋「教学楼」清单里
# （可能是实验楼、院系楼，或者没收录到的楼）。
#
# 不处理的后果：整串「大学英语 语德楼-105」原样留在 course.name 里 ——
#   · 课表格子放不下，用户看不到教室（抱怨过这一点）；
#   · 「大学英语」这个课名还带着一串楼名，显示上很怪。
#
# 所以这里做一个**保守的形态识别**：`2~6 个汉字 + 楼/栋/苑/馆/中心`
# 就认为是「楼名形态」。识别出来后：
#   · 因为**对不上校园楼栋表**，不能写进 building（那个字段要拿去导航，
#     填一个查不到的楼名等于骗用户）——只放进 location 当备注。
#   · 课名因此被切干净，格子里显示得下。
_PLACE_TAIL_RE = re.compile(r"^[\u4e00-\u9fa5]{2,6}(?:楼|栋|苑|馆|堂|中心|教学楼|实验楼)$")


def _looks_like_place_name(tail: str) -> bool:
    """这串是不是「像楼名但不是已知教学楼」的地点（语德楼 / 实验楼 / 人文社科楼）。

    **已知楼名不算**（那种情况走 _norm_building，要进 building 去导航）。
    这里只兜底「楼名形态但对不上表」的那些，让它们从课名里切出来。
    """
    t = str(tail or "").strip()
    if not t or len(t) < 3:
        return False
    # 剥掉可能的教室号再判：`语德楼-105` / `语德楼105` -> `语德楼`
    core = re.split(r"[-—–－\s]", t)[0]
    core = re.sub(r"[A-Za-z]?\d+$", "", core).strip()
    if not core:
        return False
    # 已知楼名交给 _norm_building，不在这里拦
    if any(b in core for b in KNOWN_BUILDINGS):
        return False
    return bool(_PLACE_TAIL_RE.match(core))


def _looks_like_subject_tail(tail: str) -> bool:
    """判断「尾部这 2~4 个字」更像是学科词尾，而不是人名。

    用来避免把课名里的连字符误当「课名-教师」的分隔：
        「计算机-网络技术」 网络技术 -> 学科词，不拆 ✅
        「计算机-郑晔」 郑晔 -> 人名，拆 ✅

    判据：以这些**学科通用后缀**结尾的，一律不当人名。
    宁可漏拆（回到「一整串当课名」，用户能看见原文自行改），
    也不要误拆 —— 误拆会把课程名改错，用户还不容易发现。
    """
    t = str(tail or "").strip()
    if not t:
        return False
    TAILS = ("技术", "工程", "原理", "设计", "导论", "概论", "基础", "实验",
             "理论", "方法", "系统", "网络", "程序", "结构", "分析", "应用",
             "数学", "物理", "化学", "英语", "语文", "历史", "地理", "生物",
             "体育", "实践", "实训", "研讨", "专题", "讲座", "课程")
    return t.endswith(TAILS)


def _split_cell_text(cell: str) -> list[dict]:
    """把一格课表文字拆成「课名 / 教师 / 教学楼 / 教室」。

    为什么需要这个：很多学校的课表格子印的是**一整串**，形如

        数据库原理与应用-邱烨@知行楼B
        └──── 课名 ────┘ └师┘ └─楼─┘
        计算机网络基础实验-黄劲@网络工
        大学英语(专升本)-田红@博文楼
        人工智能技术与应用-许庆龙@知行

    第一轮提示词虽然说了「只写课程名」，但模型看到格子里就是这一串，
    多数时候会照抄 —— 结果课程名变成 20 多个字（课表格里显示不下、
    点开才看得全），而教师和教学楼两栏全是空的，等于白识别。

    与其反复跟模型较劲，不如在后端顺手拆开：这是纯字符串处理，
    确定性强、不依赖模型发挥，拆错了也只是回到「一整串当课名」的原状。

    分隔符约定（这套写法在高校课表里很常见）：
        「@」 分课名与地点 课程名-教师@教学楼教室
        「-」 分课名与教师 （半角/全角、也容忍 · ・ 等）
        「,;；」 也当课名与教师的分隔（有些系统用逗号）

    拆不出来就**原样返回**，绝不硬拆。
       「计算机组成原理-郑晔@平远楼313」能拆，
       但「马克思主义基本原理概论」这种自带连字符/点号的课名不能误伤 ——
       所以只有整串**同时**满足「有 @」或「分隔符后是 2~4 字人名」才动手。

    @param cell 单元格原始文字（可能已含 "|" 分隔的多门课，调用方负责先拆）
    @returns [{name, teacher, building, location}]，至少一条
    """
    s = str(cell or "").strip()
    if not s:
        return []

    teacher = ""
    building = ""
    location = ""
    name = s

    # ---- 第一步：用 @ 切出「地点」部分 ----
    # @ 是课表里最可靠的分隔标记，先处理它，剩下的再谈教师
    if "@" in s:
        head, _, tail = s.partition("@")
        head, tail = head.strip(), tail.strip()
        if head:
            name = head
        if tail:
            # tail 形如「知行楼B」「博文楼301」「平远楼313」「网络工」「线上」
            #
            # 先挡掉「虚拟地点」：线上 / 网络 / 网课 / 慕课 这些不是教学楼，
            #    但 _norm_building 的宽松匹配会把「网络工」当成带「网络」二字的
            #    某个楼 —— 它们一律进 location，不进 building
            #    （building 是要拿去导航的，填错了会把人导到错误的楼）。
            if _is_virtual_place(tail):
                location = tail
            elif _looks_like_place_name(tail):
                # 楼名形态但对不上校园楼栋表（`大学英语@语德楼105`）。
                # 切出来当 location 备注，课名才干净 —— 不进 building（查不到坐标）。
                location = _strip_building_suffix(tail)
            else:
                b, loc, unc = _norm_building(tail, "")
                # 只有**真匹配上**已知楼名才写 building。
                #    _norm_building 有个兜底：匹配不上时会把原文原样当 building
                #    返回、并用第三个值 True 表示存疑 —— 所以必须看 unc。
                #    否则「操场」「实验楼」这类会混进 building，
                #    而 building 是要拿去查坐标导航的，填个查不到的楼名等于骗用户。
                if b and not unc:
                    building, location = b, loc
                else:
                    location = _strip_building_suffix(tail)    # ---- 第二步：从课名里剥出教师 ----
    # 形如「数据库原理与应用-邱烨」，分隔符后是 2~4 个字的人名
    if name:
        for sep in ("-", "—", "–", "－", "·", "・", ",", "，", ";", "；"):
            if sep not in name:
                continue
            head, _, tail = name.rpartition(sep)
            head, tail = head.strip(), tail.strip()
            # 人名判定（三条都要满足，避免「计算机-网络技术」被误拆）：
            #   1. 尾部是 2~4 个纯汉字（字母/数字/括号都不算人名）
            #   2. 尾部**不是**学科词尾（网络技术/程序设计/原理…）
            #   3. 头部至少 2 个字（不要把「计算机」这种切出来当课名）
            if (head and len(head) >= 2
                    and re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", tail or "")
                    and not _looks_like_subject_tail(tail)):
                name, teacher = head, tail
                break

    # ---- 第三步：用**空格**再试一次（模型最常用的写法）----
    #
    # 图上是「课名－教师@楼」，但模型输出时**把「－教师」整段丢了**，
    # 只留下「课名 教学楼-教室」，中间用**一个半角空格**分隔，原文：
    #     "高等数学 商德楼-302" <- 教师没了，且楼名与教室是半角「-」
    #     "数据结构 知行楼A-508"
    #     "体育 赵鹏@田径场" <- 这格教师保住了（因为后面还有 @）
    #
    # 所以空格也是合法的「课名 / 地点」分隔符，必须认。判定要**严**：
    #   · 空格后整段必须**含已知楼名**（否则「马克思主义基本原理概论」这种
    #     本身就带空格的课名会被误切）；
    #   · 或空格后是 2~4 个纯汉字且不像学科词尾（教师写法）。
    # 顺序放在分隔符之后：先试更可靠的「-」，再用空格兜底。
    if name and not building:
        head, _, tail = name.rpartition(" ")
        head, tail = head.strip(), tail.strip()
        if head and len(tail) >= 2:
            # 情况 A：空格后是楼名/教室（`商德楼-302`、`知行楼A-508`）
            b2, loc2, unc2 = _norm_building(tail, "")
            if b2 and not unc2:
                name = head
                building, location = b2, loc2
            elif _is_virtual_place(tail):
                name = head
                location = tail
            # 情况 A2：空格后是**楼名形态但不在校园楼栋表**里的地点
            #         （`语德楼-105`、`实验楼-203`、`人文社科楼-102`）。
            #
            #   这三条若整串留在 course.name 里（"大学英语 语德楼-105"），
            #   课名会又长又怪、格子里放不下教室。既然形态上明确是楼名，
            #   就把课名切干净；但因为**查不到坐标**，只能进 location 当备注，
            #   绝不进 building（building 要拿去导航，填假楼名会把人导错）。
            elif _looks_like_place_name(tail):
                name = head
                location = tail
            # 情况 B：空格后是教师名（`高等数学 陈立群`）
            elif (re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", tail)
                    and not _looks_like_subject_tail(tail)
                    and len(head) >= 2):
                name, teacher = head, tail

    # 兜底：teacher 若在 tail 里空着但 @ 前有教师，已被上面处理
    return [{
        "name": name.strip(),
        "teacher": teacher,
        "building": building,
        "location": location,
    }]


def _norm_building(raw: str, location: str) -> tuple[str, str, bool]:
    """把模型给的楼名/教室名对齐到校园真实楼栋表。

    模型经常把楼名塞进 location（"操场"、"博文301"），或写得不全（"博文"），
    这里统一拉到 building 字段，剩下的才当教室号。

    Returns:
        (building, location, uncertain_building)
        building 为空表示「没能对上任一栋楼」，此时 uncertain 为 True，
        前端会把这一格标黄让用户自己选。
    """
    b = str(raw or "").strip()
    loc = str(location or "").strip()

    # 找一个「出现在 b 或 loc 里」的校园楼名（长的优先，避免「博文」被「博」类误配）
    def match(text: str) -> str:
        if not text:
            return ""
        for name in sorted(KNOWN_BUILDINGS, key=len, reverse=True):
            if name in text:
                return name
            # 允许简写：模型写「博文」时也能对上「博文楼」
            short = name.rstrip("楼栋")
            if len(short) >= 2 and short in text:
                return name
        return ""

    # 1) building 为空 -> 从 location 里挖
    if not b:
        hit = match(loc)
        if hit:
            idx = loc.find(hit) if hit in loc else loc.find(hit.rstrip("楼栋"))
            cut = (idx + len(hit)) if hit in loc else (idx + len(hit.rstrip("楼栋")))
            loc = _strip_building_suffix(loc[cut:])
            return hit, loc, False
        # 挖不出来时**不能一律标黄**，这是遇到的误报：
        #
        #     `体育 赵鹏@田径场` 里 location="田径场"，上游 _split_cell_text
        #     已经正确判定它不是教学楼（走 _is_virtual_place → location=田径场），
        #     可这一层又调了一次 _norm_building，而这里 `bool(loc)` 恒为 True，
        #     于是 `uncertain=["building"]` 又被加回去 —— 用户看到一格莫名的黄。
        #
        #     根因：「挖不出楼名」有三种截然不同的原因 ——
        #        · location 本来就**不是教学楼**（田径场/线上/体育馆）—— 正常，不该黄；
        #        · location 是**楼名形态但不在校园楼栋表**（语德楼/实验楼/人文社科楼）
        #          —— 已知它是什么楼，只是没收录、查不到坐标，也不该黄
        #          （黄格是在说「我看不懂」，而这里看得懂）；
        #        · location 是**教室号但没有楼名**（"302"）—— 真的缺信息，才该黄。
        #
        #     前两类都放行，只有第三类标黄。判据复用上游那两个函数，
        #     保证「是否教学楼」的判断**全局只有一套标准**。
        if _is_virtual_place(loc) or _looks_like_place_name(loc):
            return "", loc, False
        # 真的只挖到个教室号（如「302」）却不知道是哪栋楼 —— 这才该标黄
        return "", loc, bool(loc)

    # 2) building 有值 -> 对齐到标准楼名
    hit = match(b)
    if hit:
        if not loc:
            # 楼名里粘了教室号（"博文301"），拆出来
            idx = b.find(hit) if hit in b else b.find(hit.rstrip("楼栋"))
            cut = (idx + len(hit)) if hit in b else (idx + len(hit.rstrip("楼栋")))
            tail = _strip_building_suffix(b[cut:])
            if tail and not match(tail):
                loc = tail
        else:
            # location 里又写了别的楼名（模型把楼名写两遍），以 building 为准
            other = match(loc)
            if other:
                # 写的是同一栋 -> 这格本来就是楼名，location 清空
                loc = "" if other == hit else loc
        return hit, loc, False

    # 3) building 有值但对不上任何楼 —— 学校新楼或模型看错了，保留原文并标黄
    return b, loc, True



def _align_courses(raw_courses: list, slots: list, monday: str,
                   col_headers: list | None = None) -> tuple[list, list]:
    """清洗模型输出：对齐楼名/节次/日期，收集所有不确定项。

    Args:
        col_headers: 模型回读的表头（["周一","周二",...]）。用它把课程列号换算成星期，
                     比直接相信模型的星期编号可靠得多 —— 见下面 weekday 那段的注释。
                     传**原始表头**（可以含 `09月` 这类装饰格）；
                     `raw_courses` 里的 `col_index` 必须已经是**表头下标**。

    Returns:
        (courses, warnings) —— courses 里每条都带 uncertain 字段，
        warnings 是整体性提示（如「有 3 处楼名对不上」）。
    """
    max_order = max((s.order_no for s in slots), default=12)
    out: list = []
    warn_counter: dict[str, int] = {}

    # 节次 -> (start, end)，用于模型没给时间时套学校作息
    slot_map = {s.order_no: s for s in slots}

    # ---- 表头 -> 列号换算表 ----
    # 为什么绕这一圈：模型直接输出 weekday 很容易整体串位（比如把周一的课
    # 一律写成 4），但它**读表头是准的**，而且「这格在第几列」是它数出来的
    # 可观察事实。所以让它先写 col_headers 当标尺，再用「列号 -> 表头星期」
    # 换算，把容易出错的「印象值」换成「查表」。表头不是从周一开始时
    # （如「周三 周四 周五」）这套还天然支持。
    # `col_to_weekday` 的键必须与 `col_index` **同一套坐标**，否则整表错位。
    #
    # 坐标由**上游**统一：`cells` 下标先折算成表头下标（idx - col_shift）
    # 再存进 `col_index`；本函数只按「`col_headers` 的下标」建表，两边一一对应。
    # 「cells 到底带不带 `09月` 装饰位」这个歧义已在上游用内容命中法（`col_shift`）
    # 解掉，本函数不需要再处理。两套坐标一旦错开，整表星期会整体右移一天。
    col_to_weekday: dict[int, int] = {}
    for i, h in enumerate(col_headers or [], start=1):
        wd = _weekday_from_header(str(h))
        if wd:
            col_to_weekday[i] = wd

    for rc in raw_courses:
        if not isinstance(rc, dict):
            continue
        uncertain: list = list(rc.get("uncertain") or [])
        uncertain = [str(u).strip() for u in uncertain if str(u).strip()]
        # 被截断救回来的那条：结束时间/存疑标记都没来得及写，统一标黄
        if rc.get("_truncated"):
            for k in ("time", "slot_order"):
                if k not in uncertain:
                    uncertain.append(k)

        name = str(rc.get("name") or "").strip()
        if not name:
            # 整条都空 = 模型瞎凑的空条目，直接丢掉，不要拿去烦用户。
            # 只有「真读了点东西但名字没认出来」才有保留价值（至少能提示那格有课）。
            others = [rc.get(k) for k in ("teacher", "building", "location", "start", "end")]
            if not any(str(o or "").strip() for o in others):
                continue
            if "name" not in uncertain:
                uncertain.append("name")

        # ---- 节次 ----
        slot_order = rc.get("slot_order")
        try:
            slot_order = int(slot_order) if slot_order is not None else None
        except (TypeError, ValueError):
            slot_order = None
        if slot_order is None or not (1 <= slot_order <= max_order):
            if slot_order is None:
                # 模型没给节次：用开始时间去最近的槽位兜底
                st = _norm_time(rc.get("start"))
                slot_order = _nearest_slot(st, slots)
                if "slot_order" not in uncertain:
                    uncertain.append("slot_order")
            else:
                # 给了但明显越界（模型把「第 13 节」这种也读出来了）
                slot_order = max(1, min(max_order, slot_order))
                if "slot_order" not in uncertain:
                    uncertain.append("slot_order")

        # ---- 教学楼 / 教室 ----
        # 先解析楼名：下面的时间要按「南区还是北区」套作息，得先知道是哪栋楼。
        # 详情轮给的值放在 _raw_* 里，优先用它；
        # 没有详情时退回 rc 自身的 building/location 字段。
        building, location, b_uncertain = _norm_building(
            rc.get("_raw_building", rc.get("building")),
            rc.get("_raw_location", rc.get("location")))
        if b_uncertain and "building" not in uncertain:
            uncertain.append("building")

        # ---- 时间：优先用模型给的；给不出就按节次套学校作息 ----
        # 网格方案下模型不再输出时间（它只报课名），所以基本都走「按节次套作息」
        # 这条路 —— 反而比让模型看书上的小字更稳。
        start = _norm_time(rc.get("start"))
        end = _norm_time(rc.get("end"))
        if not start or not end:
            s = slot_map.get(slot_order)
            if s:
                # 楼名已知就用该区作息（南北区差 5-10 分钟）。
                # 楼名未知 / 线上课（building 为空）一律按**南区** ——
                #    作息是「哪栋楼决定的」，没有楼就没理由套北区时间；
                #    南区是基准作息（start_south 就是默认 start），取它最稳。
                #    前端 toLocalCourse() 走的是同一套口径，别各写各的。
                north = bool(building) and building in NORTH_BUILDINGS
                if not start:
                    start = (s.start_north if north else s.start_south) or s.start
                if not end:
                    end = (s.end_north if north else s.end_south) or s.end
            # 这里不标黄：按节次套作息是**预期的正常路径**，不是识别失败。
            # （只有连节次都认不出来，才会在下面把 slot_order 标黄。）

        # ---- 星期 ----
        # 网格方案下 weekday 是上游按「cells 下标 + 表头」查表算出来的，
        # 属于**程序推导的可验证事实**，不是模型凭印象写的数字，所以默认可信。
        # 只有下面两种情况才需要标黄：
        #   a) 上游压根没算出星期（表头没读到、格子数对不上）
        #   b) 模型同时给了 col_index 且与推导结果矛盾（它自己都没把握）
        weekday = rc.get("weekday")
        try:
            weekday = int(weekday) if weekday is not None else None
        except (TypeError, ValueError):
            weekday = None
        if weekday is not None and not (1 <= weekday <= 7):
            weekday = None

        col_index = rc.get("col_index")
        try:
            col_index = int(col_index) if col_index is not None else None
        except (TypeError, ValueError):
            col_index = None

        if col_index and col_index in col_to_weekday:
            mapped = col_to_weekday[col_index]
            if weekday is not None and mapped != weekday and col_headers:
                # 模型列号与推导结果打架 -> 它自己没把握，标黄（以推导值为准）
                weekday = mapped
                if "weekday" not in uncertain:
                    uncertain.append("weekday")
            elif weekday is None:
                weekday = mapped

        # 到这里 weekday 仍然没值才算「真没认出来」，标黄。
        # 不能叠「if "weekday" not in uncertain: append」式的兜底：上游会往
        #    uncertain 里预置 weekday 占位，那样会把**已经算好 weekday 的课**
        #    一起标黄，满屏黄格全是误报。只认「确实没值」这一种情况。
        if not (weekday and 1 <= weekday <= 7):
            if "weekday" not in uncertain:
                uncertain.append("weekday")
        else:
            # 有确定值就把上游可能预置的占位标记撤掉
            if "weekday" in uncertain and col_index and col_index in col_to_weekday:
                uncertain.remove("weekday")

        # ---- 该行格数与表头对不上：星期不可信，标黄要求核对 ----
        # 放在上面之后，因为上面的逻辑会 remove("weekday")，
        # 而这一条是**独立于「有没有算出星期」的事实**：
        # 行格数错了，算出来的星期就不可靠，必须让用户看一眼。
        # （悄悄挪位置猜对猜错都不知道，标黄至少用户会去确认。）
        if rc.get("_row_weekday_unsure"):
            if "weekday" not in uncertain:
                uncertain.append("weekday")

        # ---- 星期交叉校验：第一轮（按位置推） vs 第二轮（模型独立看图）----
        # 两个来源都是确定的数字却不一致 -> 至少有一个错，标黄让用户对照原图定夺。
        #
        # 逐行比对，而不是只查「格数可疑的行」：后者的判据是「raw_len 比别人短」，
        #   而模型漏格后会把末尾补空串，raw_len 一律等于表头列数，判据几乎不触发，
        #   错位就会静默进库。两类错误的**代价不对称** ——
        #       · 误标黄 = 用户多看一格，改不改由用户定（不损失正确性）；
        #       · 漏标黄 = 错的课表静默进库，等上课才发现（损失严重）。
        #   代价不对称时优先「多标」。
        #
        #   代价量化过：同一张课表图连跑 10 轮、逐格比对真值 ——
        #       第一轮（按位置推） 96% (106/110)
        #       第二轮（独立看图） 90% ( 99/110)
        #       第一轮独错、第二轮对 7 处 <- 逐行比对能兜住的
        #       第二轮独错、第一轮对 4 处 <- 逐行比对的误标黄
        #       两轮都错 4 处 <- 谁也救不了，只能靠提醒用户
        #   7 : 4，净收益为正。
        #
        # **这套校验的能力边界**（当前 10 轮里约 8 轮全对、2 轮静默错位）。
        #   抓不住的是「两轮错得一模一样」：同一个模型看同一张图，第一轮把某行
        #   整体平移一格，第二轮**也**平移一格。
        #
        #   不可行的补救方向：
        #     · 「完全不给参考位置」的提问 -> 模型自己数 8 列的表数不准，
        #       误标黄从 0 涨到 16 格，比不校验还糟。给「第K个星期列」——
        #       即给位置、不给结论，见 services/vision.py 的 _grid_to_text。
        #     · 用「某行首个星期列为空」当错位特征 -> 召回率仅 50%、
        #       误报率 29%，既抓不住又添噪声。
        #     · 用「内容命中数」猜偏移量 -> 目标函数天然偏向大偏移，
        #       且会改坏本来正确的行（见下面 _row_gap 的说明）。
        #
        #   结论：**这类错位没有便宜的事后检测**。把局限讲清楚，
        #   让用户知道"黄格只是辅助、仍需对一眼原图"，而不是伪称已经解决。
        #
        # 判据是「星期**不在候选里**」，不是「候选不等于星期」。
        #   候选是个列表：同一门课一周上两次（周一+周四）时，
        #   两次的「节次+课名」完全相同，没法区分是哪一次，
        #   所以第二轮给出的 1 和 4 都算是这门课的合法答案。
        #   用「不在候选里」判断，才不会把这种正常的重复课误标黄。
        #   （写成 `check_wd != weekday` 时，每张图固定误报 2 格。）
        check_wd = rc.get("_wd_check")
        if (isinstance(check_wd, list) and check_wd
                and weekday and 1 <= weekday <= 7
                and weekday not in check_wd):
            if "weekday" not in uncertain:
                uncertain.append("weekday")
            warn_counter["weekday_check"] = warn_counter.get("weekday_check", 0) + 1

        # ---- 日期：weekday(1..7) + 参考周一 -> 真实日期 ----
        date = str(rc.get("date") or "").strip()
        if not date:
            if weekday and 1 <= weekday <= 7 and monday:
                try:
                    date = (ddate.fromisoformat(monday)
                            + timedelta(days=weekday - 1)).isoformat()
                except ValueError:
                    date = ""
            if not date and "weekday" not in uncertain:
                # 缺参考周一时算不出具体日期，但星期是准的 —— 这属于「信息不全」
                # 而不是「认错了」，所以只加一条轻提示，不把格子标黄。
                uncertain.append("date")

        # ---- 教学楼 / 教室 ----
        # 已在上面（时间之前）解析过了，这里不再重复 —— 时间要靠它判南北区作息。
        if "building" in uncertain and building:
            warn_counter["building"] = warn_counter.get("building", 0) + 1
        if "name" in uncertain:
            warn_counter["name"] = warn_counter.get("name", 0) + 1
        if "weekday" in uncertain:
            warn_counter["weekday"] = warn_counter.get("weekday", 0) + 1

        # 置信度：每多一个存疑字段扣 0.2；「两轮星期不一致」「名字没认出来」
        # 这两类再各扣 0.15。只影响前端提示与排序，不改变保存流程。
        _unc = set(uncertain)
        _conf = 1.0 - 0.2 * len(_unc)
        if "weekday_check" in _unc:
            _conf -= 0.15
        if "name" in _unc:
            _conf -= 0.15
        out.append(ImportedCourse(
            date=date, weekday=weekday, slot_order=slot_order,
            start=start, end=end, name=name,
            teacher=str(rc.get("teacher") or "").strip(),
            building=building,
            location=location or str(rc.get("location") or "").strip(),
            uncertain=sorted(_unc),
            confidence=round(max(0.1, min(1.0, _conf)), 2),
        ))

    warnings = []
    label = {"building": "教学楼名对不上校园楼栋表", "name": "课程名没认出来",
             "weekday": "星期没认准（对照原图核对一下）",
             "weekday_check": "上课星期存在两种判断结果（对照原图核对一下）"}
    for key, n in warn_counter.items():
        if key == "weekday_check":
            warnings.append(
                f"有 {n} 门课的星期，AI 两次看图给出的结果不一致，"
                "已标黄 —— 请对照原图确认这几门课到底在星期几再保存。")
            continue
        warnings.append(f"有 {n} 处的{label.get(key, key)}，已标黄，请核对后手动补全。")
    return out, warnings


def _nearest_slot(hhmm: str, slots: list) -> int:
    """按开始时间找最接近的节次；给不出时间就默认第一节。"""
    if not hhmm:
        return slots[1].order_no if len(slots) > 1 else 1

    def to_min(t: str) -> int:
        try:
            h, m = t.split(":")
            return int(h) * 60 + int(m)
        except (ValueError, AttributeError):
            return -1

    target = to_min(hhmm)
    best, best_diff = slots[0].order_no if slots else 1, 10 ** 9
    for s in slots:
        t = s.start_south or s.start
        d = abs(to_min(t) - target)
        if d < best_diff:
            best, best_diff = s.order_no, d
    return best


# 课表截图的体积上限（base64 字符串长度）。见 import_timetable_image 里的说明。
# 6 MB 原图 base64 后约 8 MB。
VISION_MAX_B64 = 8 * 1024 * 1024


@router.post("/import-image", response_model=ImportImageOut)
async def import_timetable_image(payload: ImportImageIn,
                                 user: User = Depends(get_current_user),
                                 db: Session = Depends(get_db)):
    """把课表截图交给视觉模型识别，返回**结构化但未落库**的课程列表。

    刻意不直接写库：识别结果需要用户过一眼（标黄的那些格），
    确认/补全后再走已有的 POST /timetable 保存，避免脏数据直接进课表。
    """
    # 视觉模型比文本贵得多（一次识别要两轮），连点「重新识别」最容易消耗额度。
    if not _rate_allow(f"import-image:{user.id}", limit=8, window_sec=60):
        raise HTTPException(
            status_code=429,
            detail="识别得有点频繁，等一分钟再试。上一张图还在读。",
        )

    slots = db.query(TimeSlot).order_by(TimeSlot.order_no).all()
    slot_items = [_slot_out(s) for s in slots]
    # 视觉模型一轮要几十秒（两轮更久），别攥着连接等它 —— 同 generate_plan，
    #   并发超过 15 会把 QueuePool 占满。
    db.close()

    img = (payload.image or "").strip()
    if not img:
        raise HTTPException(status_code=400, detail="没收到图片数据")
    # 剥掉 dataURL 前缀，模型只要纯 base64
    if img.startswith("data:"):
        _, _, img = img.partition(",")
    # 体积上限：接口是公开可调的，只限次数不限大小时，
    #   一张 40MB 的 base64
    #   会让进程先吃满内存、再把整串塞进模型请求（必然失败），而额度已经扣了。
    #   按 base64 长度算，6MB 原图 ≈ 8MB 字符串。
    if len(img) > VISION_MAX_B64:
        raise HTTPException(
            status_code=413,
            detail="图片太大了（超过 6 MB）。课表截图压一下再传，"
                   "手机截图一般不到 1 MB 就够清楚。",
        )

    # 两轮识别：先读课程名网格（短、准、不串位），再补教师/教学楼/教室。
    # 详细取舍见 services/vision.py 顶部注释。
    #
    # grid_data 是 vision 层**已经归一化好**的结果（统一成 rows + col_headers，
    #    每行都带 weeks）。这里直接用它，**不要再自己解析一遍 grid_text** ——
    #    两处各解析一遍，只要对「表头行算不算数据行」的理解有一点偏差，
    #    整表星期就会错位。解析只应发生在一个地方。
    grid_text, detail_text, warnings0, grid_data = await recognize_timetable(
        img, VISION_PROMPT, DETAIL_PROMPT)
    warnings: list = list(warnings0)

    # ---- 解析第二轮的 details，做「星期交叉校验」----
    #
    # 为什么需要这一步（此处新加）：
    #   第一轮的星期是「按列位置查表头」推出来的，前提是模型把每行的格子写齐。
    #   glm-4v-flash 常把「左边几列没课」的行写成不带头部空位的短行，
    #   于是那一行**整体左移一格**：周一的课被判成周二。
    #   加强提示词 + 追问补齐能把这种错位从 50% 降到 ~12%，但没法到 0，
    #   而且剩下那部分**静默出错**（不报错、不标黄），用户很可能直接存进课表。
    #
    #   第二轮（补教师/教学楼）本来就要模型再看一遍原图。这版提示词让它
    #   **自己独立判断每格在第几列**（不许照抄给的星期），
    #   于是就有了**第二个独立的星期来源**，可以和第一轮的结果对账：
    #     两边一致 -> 高置信，不动；
    #     两边不一致 -> 至少有一个错，**标黄让用户确认**（不擅自选一个）。
    #   这样即使第一轮错位，用户也会在核对表里看到黄色提示，不会默默存错。
    detail_by_key: dict = {}
    if detail_text:
        d_data, _d_trunc = _extract_json(detail_text)
        for d in (d_data.get("details") if isinstance(d_data, dict) else None) or []:
            if not isinstance(d, dict):
                continue
            try:
                dwd = int(d.get("weekday"))
            except (TypeError, ValueError):
                continue
            if not (1 <= dwd <= 7):
                continue
            # 键用「节次 + 课名」—— 比行号稳（行号在两种格式下含义不同）。
            #
            # 值必须是**列表**，不能直接存单个数字：
            #   同一门课一周上两次很常见（例：「数据库原理与应用」周一和周四各一次），
            #   它们 period 相同、课名相同 -> 键撞车 -> 后一条把前一条**覆盖掉**。
            #   于是周一那门查到的是周四的星期（1 vs 4），实际两边都对，
            #   却被判定为「不一致」而误标黄 —— 每张图固定误报 2 格，
            #   黄格一旦变成常驻噪声，用户就再也不看它了（"狼来了"）。
            #   存成列表后，校验退化为「候选里有没有一个等于我算出来的星期」：
            #     同名课在不同星期 -> 候选 [1, 4]，周一查到含 1 -> 一致，不标黄。
            #   而真正的错位依然查不到 -> 照常标黄。
            key = (str(d.get("slot") or "").strip(), str(d.get("name") or "").strip())
            detail_by_key.setdefault(key, []).append(dwd)
        if detail_by_key:
            logger.info("第二轮独立判定了 %d 格的星期，将用于交叉校验",
                        sum(len(v) for v in detail_by_key.values()))

    def _lookup_wd_check(by_key: dict, period, name: str) -> Optional[list]:
        """查第二轮为这门课独立判定的星期**候选**；查不到返回 None。

        键设计成「节次数字 + 课名」的**宽松匹配**：第二轮给的 slot 可能是
        行号（"3"）也可能是节次文字（"第三节"），课名可能有细微空白差异，
        所以这里两边都抽成数字和去空白的名字再比。

        返回值是**列表**（不是单个数字）—— 见上面 detail_by_key 的注释：
        同一门课一周上两次时，这两次除了星期以外完全一样，
        光靠「节次+课名」没法区分是哪一次。与其赌一个，不如把两个候选都带回去，
        让调用方判断「我算出来的星期在不在候选里」。
        """
        if not by_key or period is None:
            return None
        nm = re.sub(r"\s+", "", str(name or ""))
        if not nm:
            return None
        for (k_slot, k_name), dwds in by_key.items():
            if re.sub(r"\s+", "", k_name) != nm:
                continue
            # 节次：把 "3" / "第三节" / "3,4" 都归一到起始节
            kp = _period_from_label(k_slot)
            if kp is None:
                try:
                    kp = int(k_slot)
                except (TypeError, ValueError):
                    kp = None
            if kp == period:
                return list(dwds) if isinstance(dwds, list) else [dwds]
        return None

    if not grid_text:
        return ImportImageOut(
            ok=False, courses=[], model="",
            warnings=warnings or ["识别失败，请稍后重试。"],
        )

    if not (grid_data.get("rows")):
        # 网格本身没读全就别往下走了 —— 位置错的数据比没有数据更糟。
        # 具体提示语已由 recognize_timetable 按「截断 / 真没读到」分不要给出。
        return ImportImageOut(
            ok=False, courses=[], model=settings_vision_model(),
            warnings=_dedupe_keep_order(warnings) or ["没能从这张图里读出课程，请换一张更清晰的时间表截图重试。"],
            raw=grid_text[:4000],
        )

    # ---- 统一从归一化结果里取行与表头 ----
    #
    # vision 层已经把新格式（二维 grid）和旧格式（col_headers + rows）
    # **统一归一化成同一种形状**（rows 里每行带 cells 和 weeks），
    # 所以这里只认这一种形状即可 —— 不再需要 `if grid ... elif rows ...` 分叉。
    # 分叉解析是列错位的常见源头：两处只要对「表头行算不算数据行」理解不同，
    # 整表星期就会整体错位。解析只应发生在一个地方。
    col_headers = grid_data.get("col_headers") or []
    if not (isinstance(col_headers, list) and col_headers):
        col_headers = _salvage_headers(grid_text)

    # ---- 「cells 的第 i 格」对应「表头第几格」----
    #
    # 归一化之后，cells 的 idx 与表头下标**一一对应**：
    # vision 层生成 rows 时，cells 取的是「去掉第 1 个节次元素」之后的剩余列，
    # 而表头行本身也**不含**节次列 —— 两边都是从「第一个课程/表头列」开始数，
    # 所以不需要任何偏移。
    #
    # 但「一一对应」有个前提：**这一行的 cells 格数必须等于星期列数**。
    #   典型错法：七八节那行正确内容是「周一有课、周三有课」，
    #     模型却输出成 ["七八节 07,08", "", "计算机组成原理…", "", "面向对象…", ""]
    #     —— **开头的空位被它吞了**，整行左移一格。
    #     于是「计算机组成原理」（周一的课）被按位置判成了周二。
    #   这类「模型漏写开头空格」在跨列多的行上很常见（它倾向只写非空格）。
    #
    #   判据必须用 `raw_len`（vision 层在补齐**之前**记下的原始格数），
    #      不能用 len(cells) —— 因为 vision 层会把短行末尾补空串对齐，
    #      补齐后 length 一律等于表头列数，**信号被抹掉了**。
    #
    #   这里**不做自动挪位**，只标记。位置错了该往左还是往右挪，
    #   光看这一行数据判定不了（模型漏的可能是开头、也可能是末尾），
    #   用「内容命中数」猜偏移，结果必然偏向大偏移、还会挪坏本来对的行。
    #   所以策略是：**如实报告 + 标黄让用户核对**。
    rows_raw = [r for r in (grid_data.get("rows") or []) if isinstance(r, dict)]
    n_week_cols = sum(1 for h in col_headers if _weekday_from_header(str(h)))
    n_cols_total = len(col_headers)

    # 本次识别里，模型给到的**最大原始格数**。
    # 判据是「比最长的那行短」而不是「不等于表头列数」——
    # 因为模型常常每一行都少写末尾的空格（只要没有课就不写），
    # 于是**所有行**都比表头短，那是常态、不是错误。
    # 真正可疑的是：**别的行都够长，就这一行特别短** ——
    # 说明它自己漏格了，这一行按位置推出来的星期整体是歪的。
    max_raw_len = max((r.get("raw_len") or 0) for r in rows_raw) if rows_raw else 0

    def _row_gap(r) -> bool:
        """这一行的原始格数是否**明显少于**同一张图里最长的行（= 列对齐不可信）。

        还要求「这一行确实有课」—— 一周全空的行（比如「九十节」没排课）
        本来就短，标黄它纯属噪声。
        """
        raw_len = r.get("raw_len")
        if not isinstance(raw_len, int) or not max_raw_len:
            return False
        if raw_len >= max_raw_len:
            return False
        cells = r.get("cells")
        if not isinstance(cells, list):
            return False
        return any(str(c).strip() for c in cells if c is not None)

    col_shift = 0

    def _wd_for(idx: int, row: dict | None = None) -> Optional[int]:
        """cells 的下标（从 1 开始）-> 星期。取不到返回 None。

        当前 grid 格式下 `weeks` 是直接由表头行生成的一一对应列表，最可靠；
        旧格式没有 weeks，才退回「按位置查表头」（可能带 col_shift 偏移）。

        用 `weeks` 有一个**必须遵守的前提**：这一行的 cells 格数
        要和 weeks 一样长。典型错法：
          模型把「周一有课、周二空」的行输出成开头丢了空位的样子
          （["", "课A", "课B", ""] 而不是 ["课A", "", "课B", ...]），
          cells 比 weeks 短了一截。
          此时若还按 `weeks[idx-1]` 取，整行会**左移一格**：
          周一的课被判成周二 —— 位置对了、星期错了，比读不出来更危险
          （用户不会怀疑，直接保存就进库了）。
        所以长度对不上时**不用 weeks**，改走下面的内容命中法（含逐行右移）。"""
        if row is not None:
            weeks = row.get("weeks")
            cells = row.get("cells") or []
            if isinstance(weeks, list) and len(weeks) == len(cells):
                try:
                    w = int(weeks[idx - 1])
                    if 1 <= w <= 7:
                        return w
                except (TypeError, ValueError, IndexError):
                    pass
        j = idx - col_shift                      # 换成表头下标
        if not (1 <= j <= len(col_headers)):
            return None
        return _weekday_from_header(str(col_headers[j - 1])) or None

    # ---- 不做逐行右移补偿 ----
    #
    # 不用「内容命中法」猜模型漏了几格、再把整行右移对齐：
    #   · 「命中数」这个目标函数天然偏向大偏移（右移越多，非空格越是
    #     全部落在合法星期列上，命中数只增不减），选不出正确答案；
    #   · 它会**改坏本来正确的行**：一二节那行本来就是「第1格=周一」，
    #     却可能算出要右移 1 格 → 周一的课被判成周二。
    # 位置错了该往左还是往右挪，**光看这一行数据无法判定**
    # （模型漏的是开头还是末尾，从结果里看不出来）。
    # 所以**不动数据**，只把「这一行格数异常」如实告诉用户
    # （见下面 _row_gap 的使用处），让用户核对 ——
    # 这比悄悄挪一下、挪错了还进库要好得多。

    # ---- 节次文字 -> 课程序号 / 连堂跨度 ----
    #
    # 模型报的 slot 是「节次列的第几行」这个**行号**，而库里 time_slots.order_no
    # 中间夹着 06:00/07:00/12:00 这些整点行；截图上的节次列本身也可能夹着整点行。
    # 所以「行号」跟「第几节课」根本不是一回事 —— 直接拿行号去套 class_slots
    # 会让第五、六节之后的课整体上移一节。
    # 因此**不信任 slot 数字，而是解析模型照抄回来的 label 文字**（"第五节" -> 5）。
    class_slots = [s for s in slot_items if s.period_type == "class"]
    n2order = {i: s.order_no for i, s in enumerate(class_slots, start=1)}

    def _period_from_label(label: str) -> Optional[int]:
        """从节次列的文字里解析出课程序号 1..N；解析不出返回 None。

        实际见到的写法（阳光学院课表就是这么印的）：
            "第一节" / "第5节" / "第一节课" -> 1 / 5
            "一二节" / "三四节" / "九十节" -> 1 / 3 / 9 连堂的合并写法
            "5" -> 5
            "06:00" / "6:00" -> None（整点行，不是一节课）

        「一二节」这种**不带「第」字**的合并写法最容易漏。
           它一格顶两节课（第 1、2 节连着上），是全周课表最常见的排版。
           只认「第X节」时这种行解析失败 -> 退回用行号 -> 整周节次全错位。
           这里取**起始节**（"三四节" -> 3），因为 order_no 是每节课一个槽，
           连续两节是两条记录，从起始节开始往下排才对得上。
        """
        s = str(label or "").strip()
        if not s:
            return None

        CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
              "十一": 11, "十二": 12}

        def _cn2int(t: str) -> Optional[int]:
            """把「一」「十二」「11」都换成数字。"""
            t = str(t or "").strip()
            if not t:
                return None
            if t.isdigit():
                return int(t)
            return CN.get(t)

        # 纯时间行（06:00 / 6:00）不是一节课 —— 必须先挡掉，
        # 否则下面的数字提取会把 "06:00" 里的 06 当成第 6 节
        if re.match(r"^\d{1,2}\s*[:：.]\s*\d{1,2}$", s):
            return None

        # 1) 「第X节」/「第X节课」
        #    量词 {1,4} 与下面连堂写法保持一致，覆盖「第十一二节」这种写法
        m = re.search(r"第\s*([一二三四五六七八九十]{1,4}|\d{1,2})\s*节", s)
        if m:
            body1 = m.group(1)
            v = _cn2int(body1)
            if v:
                return v
            # 「十一二」这种合并写法不在 CN 表里 —— 和规则 2 一样，
            # 从左往右贪心取最长能识别的前缀（「十一二」-> 11）
            i = 0
            while i < len(body1):
                two = body1[i:i + 2]
                one = body1[i]
                if two in CN:
                    return CN[two]
                if one in CN:
                    return CN[one]
                i += 1
        # 2) 连堂合并写法「一二节」/「十一二节」/「十一十二节」（不含「第」字）
        #
        # 量词必须是 {1,4}，不能是 {1,2}。典型错法：
        #   「十一二节」= 第 11、12 节连堂，节次标签是 **3 个汉字**（十一二）；
        #   「十一十二节」则是 **4 个汉字**（十一十二）。
        #   写成 {1,2} 时 `^([一二三四五六七八九十]{1,2})节` 根本匹配不上——
        #   因为 3/4 个汉字超出了量词上限，于是整行解析返回 None，
        #   第 11、12 节的课**全部落不到正确槽位**（或整行被丢弃）。
        #   这两种写法在周课表里很常见（不少学校一天排 12 节、
        #   并把连堂合并成一个格子），所以必须认。
        #   取起始节（"十一二节" -> 11），因为 order_no 是每节课一个槽。
        #
        # 匹配到之后**不直接查 CN**（「十一二」不在表里），而是从左往右
        # 贪心取最长能识别的前缀：先试「十X」，再试单字。
        m = re.match(r"^([一二三四五六七八九十]{1,4})节", s)
        if m:
            body = m.group(1)
            v = _cn2int(body)
            if v:
                return v
            # 最长前缀优先：「十一二」-> 先命中「十一」(11)，返回 11
            i = 0
            while i < len(body):
                two = body[i:i + 2]
                one = body[i]
                if two in CN:
                    return CN[two]
                if one in CN:
                    return CN[one]
                i += 1
        # 数字写法：「1 2 节」/「01,02节」
        m = re.match(r"^(\d{1,2})\s*[、,，]?\s*\d{1,2}\s*节", s)
        if m:
            return int(m.group(1))

        # 3) 只有序号（"5"）；「01,02」这种取第一个
        m = re.match(r"^(\d{1,2})", s)
        if m:
            return int(m.group(1))
        # 4) 光一个汉字数字（"五"）
        if s in CN:
            return CN[s]
        return None

    def _period_span(label: str) -> int:
        """这一行**盖了几节课**（连堂合并写法时 > 1），解析不出返回 1。

        为什么需要它：阳光学院课表的行标题是「一二节」「三四节」——
        一**行**代表连着上的两**节**课。而库里 order_no 是每节课一个槽
        （第 1、2 节是两个槽），所以这种行要展开成两条记录，
        否则第 2 节就空着，课表看着像缺了一节。

        判据：看 label 里能不能解析出**两个不同的序号**
            「一二节」 -> 1,2 -> 2 节
            「三四节」 -> 3,4 -> 2 节
            「第一节」 -> 1 -> 1 节
            「九十节」 -> 9,10 -> 2 节
        """
        s = str(label or "").strip()
        if not s:
            return 1
        if re.match(r"^\d{1,2}\s*[:：.]\s*\d{1,2}$", s):
            return 1
        CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
              "十一": 11, "十二": 12}

        def _cn(t):
            t = str(t or "").strip()
            return int(t) if t.isdigit() else CN.get(t)

        # 汉字数字串：「一二节」-> ['一','二']「九十节」-> ['九','十']
        m = re.match(r"^([一二三四五六七八九十]{2,6})\s*节", s)
        if m:
            body = m.group(1)
            # 先试双字（十一/十二），再退单字 —— 保证「十一十二节」拆成 11、12
            parts, i = [], 0
            while i < len(body):
                two = body[i:i + 2]
                if two in CN:
                    parts.append(CN[two]); i += 2
                elif body[i] in CN:
                    parts.append(CN[body[i]]); i += 1
                else:
                    i += 1
            if len(parts) >= 2:
                return max(1, parts[-1] - parts[0] + 1)
        # 数字写法「1 2 节」/「01,02」
        m = re.match(r"^(\d{1,2})\s*[、,，]?\s*(\d{1,2})\s*节", s)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if b > a:
                return max(1, b - a + 1)
        return 1


    raw_courses: list = []
    for r in rows_raw:
        try:
            slot_n = int(r.get("slot")) if r.get("slot") is not None else None
        except (TypeError, ValueError):
            slot_n = None
        # 优先用 label 文字定位节次；解析不出才退回 slot 行号（可能带整点行偏移）
        period = _period_from_label(r.get("label"))
        if period is None:
            period = slot_n
        # 这一行盖了几节课（「一二节」-> 2）。课表一行两节时要展开成两条，
        # 否则第 2 节空着，用户看着像少了一节课。
        span = _period_span(r.get("label"))
        # 课程序号 -> 真实 order_no；对不上就留空，下面 _align_courses 会兜底
        slot_order = n2order.get(period)
        cells = r.get("cells")
        if not isinstance(cells, list):
            continue
        # ---- 行对齐可信度检查 ----
        # 判据用 vision 层在**补齐之前**记下的原始格数（raw_len），
        # 不能看补齐后的 len(cells)（那时一律等于表头列数，信号已被抹掉）。
        #
        # 为什么不在这里「自动挪一下对齐」：
        #   位置错了到底该往左还是往右挪，**光看这一行数据判定不了** ——
        #   模型漏的可能是开头的空位，也可能是末尾的空位，从结果里看不出来。
        #   试过用「内容命中数」当目标函数去猜偏移，结果它**必然偏向大偏移**
        #   （右移越多非空格越全落在合法列上），而且会把本来正确的行也挪坏。
        #   所以这里选择**如实报告 + 标黄**，让用户核对 ——
        #   悄悄挪错还进了库，比让用户多点两下有害得多。
        row_gap = bool(col_headers) and _row_gap(r)
        if row_gap:
            warnings.append(
                f"第 {period if period is not None else slot_n} 节这一行的格子数与表头对不上，"
                "该行课程的星期可能整体错位，请在核对表里重点看一眼（已标黄）。"
            )
        for idx, cell in enumerate(cells, start=1):
            if not cell or str(cell).strip().lower() in ("null", "none"):
                continue
            wd = _wd_for(idx, r)
            # 这一格不对应任何星期列就跳过（例如那格月份装饰位）
            if wd is None:
                continue
            # 一格多课用 | 分隔
            for one in str(cell).split("|"):
                one = one.strip()
                if not one:
                    continue
                # 先把「课名-教师@教学楼教室」这串拆开。
                # 见 _split_cell_text 的说明：很多课表格子印的是一整串，
                # 不拆的话课程名会长达二十几个字（表格里显示不下），
                # 而教师/教学楼两栏全空，等于白识别。
                for part in _split_cell_text(one):
                    # 连堂展开。
                    # 行标题「一二节」= 第 1、2 节连着上同一门课，
                    # 库里是每节一个槽，所以要往下连排 span 条。
                    for k in range(span):
                        p_n = (period + k) if period is not None else None
                        p_order = n2order.get(p_n) if p_n is not None else slot_order
                        raw_courses.append({
                            # 星期来自表头行（grid 格式）或位置查表（旧格式），
                            # 都是「程序推导的可验证事实」，不是模型的印象值。
                            "weekday": wd,
                            # col_index 只用于**旧格式**下让 _align_courses
                            #    拿列号查表头复核星期（那时 weekday 是按位置推的）。
                            #    新格式的 weekday 直接来自表头行，是权威值；
                            #    此时传 None，避免下游用另一套坐标把它改错。
                            "col_index": None,
                            "slot_order": p_order if p_order is not None else slot_order,
                            # 课程序号（1=第一节），详情轮用它对齐。
                            "slot_n": period,
                            "name": part["name"],
                            # 这一行的格数与表头对不上 -> 星期不可信，标黄让用户核对。
                            # 这里传的是**程序发现的事实**（格数不匹配），不是模型的印象，
                            # 所以不会像乱标黄那样制造满屏误报。
                            "_row_weekday_unsure": bool(row_gap),
                            # 第二轮模型「独立看图」判定的星期（可能为空表示没拿到）。
                            # 下游会拿它和上面按位置推的 wd 对账，不一致就标黄。
                            "_wd_check": _lookup_wd_check(detail_by_key, period, part["name"]),
                            # 本地拆出来的教师/教学楼先填上；
                            # 第二轮详情识别若拿到值会覆盖它（见下面的贴详情逻辑）
                            "teacher": part["teacher"],
                            "building": part["building"],
                            "location": part["location"],
                            "_from_cell": True,   # 标记：这些值来自本地拆解，不是模型给的
                            "_span_from_label": span > 1,  # 这行本来就是一格两节
                            "uncertain": [],
                        })

    courses, align_warnings = _align_courses(
        raw_courses, slot_items, payload.monday or "", col_headers)
    warnings.extend(align_warnings)

    return ImportImageOut(
        ok=True, courses=courses, warnings=_dedupe_keep_order(warnings),
        slots=sorted({c.slot_order for c in courses if c.slot_order}),
        model=settings_vision_model(), raw=grid_text[:4000],
    )


# 表格里写的「第几节」是**作息序号**（1..12），和库里 TimeSlot.order_no 不是一回事 ——
# order_no 里还夹着若干「整点」占位槽（06:00/07:00/12:00/13:00/18:00/21:00/22:00），
# 所以第 1 节实际是 order_no=3、第 5 节是 9、第 9 节是 14。
# 这张表把「作息第几节 -> 库里 order_no」钉死，避免靠时间去 nearestSlot 猜
# （猜的话「第 1 节 08:10」会正确落到 3，但「傍晚 18:30 的第 9 节」在
#  18:00 整点槽和 18:30 上课槽之间很容易落错）。
_PERIOD_TO_ORDER = {1: 3, 2: 4, 3: 5, 4: 6, 5: 9, 6: 10, 7: 11, 8: 12, 9: 14, 10: 15, 11: 16, 12: 17}

# 「大节」模板专用映射：课名所在的**小节起始号**（1、3、5、7…）-> 该大节的起始 order_no。
#
# 怎么来的（对着真实表格数的，别凭直觉改）：
#   这份模板的节次列仍然写着 1..12（小节号），但**课程单元格是上下合并的**，
#   课名只落在奇数行（1、3、5、7…），偶数行是合并下来的空行：
#
#       节次列 1 <- 课名在这行，实际占「第 1-2 小节」
#       节次列 2 <- 空（被上面合并了）
#       节次列 3 <- 课名，实际占「第 3-4 小节」
#       节次列 4 <- 空
#
#   所以：表格写 1 -> 库里 order_no 3（第一节），再靠 _NEXT_CLASS_ORDER 补出 4（第二节）。
#
# 键是**表格里真实出现的数字**（1,3,5,7,9,11），不是 1..6 的大节序号。
#    按「大节序号 1..6」建这张表时，表格写的 7 查不到
#    全部落到 _nearest_slot 兜底，五门课被挂到了 order_no=2（07:00 占位槽）上 ——
#    界面上那几门课跑到了「07:00」那一行，而且不报任何错。
_BIG_PERIOD_TO_ORDER = {1: 3, 3: 5, 5: 9, 7: 11, 9: 14, 11: 16}

# 「上一个是小节」的下一个小节 order_no。
#
# 为什么要单独一张表、而不是写 `order + 1`：
#   TimeSlot.order_no 里**夹着整点占位槽**（06:00=1/07:00=2/12:00=7/13:00=8/
#   18:00=13/21:00=18/22:00=19），所以小节序号并不是连续的 ——
#   第 1 节=3、第 2 节=4（相邻，+1 可以），但第 4 节=6、第 5 节=9（+1 得 7，
#   而 7 是「12:00」那个占位槽）。
#   写 +1 的后果：连堂的下半节被挂到「12:00」那一行 —— 界面上那行没有课名标签，
#   表现为上午的课有一半落到中午那一行，与 +1 的对应关系被掩盖。
#
# 这张表只描述**小节之间**的相邻关系，不含占位槽，所以不会走错。
_NEXT_CLASS_ORDER = {3: 4, 4: None, 5: 6, 6: None, 9: 10, 10: None,
                     11: 12, 12: None, 14: 15, 15: None, 16: 17, 17: None}


def _next_class_order(order: int):
    """同段落内的「下一小节」order_no；已是该段落最后一节（或不是小节槽）返回 None。

    用 None 而不是抛异常：调用方（导入时展开连堂）拿不到下一节就不展开，
    退化成单节显示，而不是让整张表导入失败。
    """
    return _NEXT_CLASS_ORDER.get(order)


# 课表表格的体积上限。见 import_timetable_sheet 里的说明。
SHEET_MAX_BYTES = 4 * 1024 * 1024


@router.post("/import-sheet", response_model=ImportSheetOut)
async def import_timetable_sheet(payload: ImportSheetIn,
                                 user: User = Depends(get_current_user),
                                 db: Session = Depends(get_db)):
    """解析教务系统导出的课表表格（.xls / .xlsx），返回**未落库**的课程列表。

    为什么单独开一个接口、而不是让前端解析：
        前端是零依赖零构建的（不引 npm、不打包），拿不到 SheetJS 这种库；
        而 .xls 是 OLE2/BIFF 二进制，手写解析器又重又容易出错。
        后端本来就有 pandas + xlrd + openpyxl（识别链路用得上），
        加一个接口的成本远低于在前端重造一个 Excel 解析器。

    和 /import-image 一样**刻意不写库**：结果要用户过一眼再确认，
    复用同一套「核对弹窗 -> 确认导入 -> POST /timetable」流程。
    """
    import binascii

    # 限流 + 体积上限：解析在 async 路由里同步执行（openpyxl 读全表），
    #   一个几万行的 xlsx 能把事件循环卡住几十秒，全站请求排队，低配机器 OOM。
    #   课表 Excel 正常只有几十 KB，4 MB 已经宽到不可能误伤。
    if not _rate_allow(f"import-sheet:{user.id}", limit=6, window_sec=60):
        raise HTTPException(status_code=429, detail="导入太频繁了，歇一分钟再试")

    raw = (payload.data or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="没收到表格数据")
    if raw.startswith("data:"):
        _, _, raw = raw.partition(",")
    # 先在 base64 **字符串**上卡一道：下面那个 len(data) 检查
    #   要先把整个 payload 解码出来才做，等于让 4MB+ 的垃圾先占一次内存。
    #   base64 比原文件大 4/3，这里按同一个上限换算，多加 4KB 余量。
    if len(raw) > SHEET_MAX_BYTES * 4 // 3 + 4096:
        raise HTTPException(
            status_code=413,
            detail="这个文件太大了（超过 4 MB）。课表一般只有几十 KB，"
                   "确认一下是不是选错了文件。",
        )
    try:
        data = base64.b64decode(raw, validate=False)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail="表格数据不完整，请重新选一次文件") from exc
    if not data:
        raise HTTPException(status_code=400, detail="表格是空的，请检查文件")
    if len(data) > SHEET_MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail="这个文件太大了（超过 4 MB）。课表一般只有几十 KB，"
                   "确认一下是不是选错了文件。",
        )

    try:
        # 解析放线程池：openpyxl / xlrd 都是纯同步 IO+CPU，直接在事件循环里跑
        # 会把整个服务按住（见上面的说明）。
        parsed = await asyncio.to_thread(
            parse_timetable_excel, data, payload.name or "", payload.monday or "")
    except ValueError as exc:
        # 解析器抛的都是**已经写好给用户看**的文案（见 services/timetable_excel.py）
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:                                   # noqa: BLE001
        logger.exception("课表表格解析失败: %s", exc)
        # 兜底文案里必须带上异常类型。
        #
        # 这条兜底要带上真实异常信息：只显示「这个表格读不了」时，
        #   真实异常只写在服务器日志里，拿不到具体原因 ——
        # 只能反复猜「是不是文件问题」「是不是版本不兼容」。
        #
        # 现在在文案末尾追加 `[类型名]`，用户截图时就把真凶一起带过来了，
        # 一眼能分清是编码/依赖问题（ModuleNotFoundError）还是数据问题（KeyError）。
        # 对普通用户依然是一句人话，对排查则是决定性线索。
        raise HTTPException(
            status_code=400,
            detail="这个表格读不了，可能是文件损坏或格式太特殊。"
                   f"（问题类型：{type(exc).__name__}）",
        ) from exc

    slots = db.query(TimeSlot).order_by(TimeSlot.order_no).all()
    slot_map = {s.order_no: s for s in slots}
    max_order = max((s.order_no for s in slots), default=17)
    valid_orders = set(slot_map)

    courses: list[ImportedCourse] = []
    warnings: list[str] = list(parsed.get("warnings") or [])
    missing_loc = 0

    for c in parsed.get("courses") or []:
        name = str(c.get("name") or "").strip()
        if not name:
            continue

        # 用 parse_period() 而不是 int()。
        #    不能写 `_PERIOD_TO_ORDER.get(int(period))`：只要格子里不是纯数字
        #    （「第1节」「1-2」「上午」这种在各校教务模板里都很常见）就抛 ValueError，
        #    被最外层兜底 except 抓住 -> 用户看到「这个表格读不了，可能是文件损坏或
        #    格式太特殊」。文件实际好好的，用户却被告知文件坏了，完全无从下手。
        #    现在解析失败只会让这一条标黄，不影响整张表导入。
        period = parse_period(c.get("slot_order"))
        # 按解析器给的 slot_span 选映射表，别自己猜。
        #    span=2 表示这份表是「一大节两行」模板，节次列的数字是大节序号：
        #    表格写 1 -> 该大节起始 order_no = 3（占 3、4 两格）。
        #    用错表不会报错，只会让课落到隔壁节次上 —— 属于「看着像数据问题」
        #    的那类 bug，所以这里显式分支。
        span = int(c.get("slot_span") or 1)
        if period:
            order = (_BIG_PERIOD_TO_ORDER if span > 1 else _PERIOD_TO_ORDER).get(period)
        else:
            order = None
        uncertain: list = []
        if order is None or order not in valid_orders:
            # 表格里写了超出作息范围的节次：就近挂一个合法槽并标黄，
            # 让用户自己在核对表里改 —— 静默丢课的代价高于标黄。
            order = _nearest_slot("", slots) if slots else 3
            order = max(1, min(max_order, order))
            uncertain.append("slot_order")

        # 连堂：这一门课要挂到**哪几个 order_no** 上。
        #
        # 大节模板（span=2）里，表格的一格等于库里的两格（如第一节+第二节），
        # 所以这里**展开成两个相邻的 order_no**，各生成一条记录。
        #
        # 为什么不留一个"跨 2 格"的标记让前端自己画：
        #   课表的渲染、冲突检测、拖拽、学业规划全都按「一条 = 一个节次」工作，
        #   让它们都去理解"这条要占两格"会渗透到十几个地方。
        #   展开成两条则**下游一行都不用改**，而且这两条天然满足
        #   「同一天 + 同课名 + 节次相邻」——正好命中前端已有的**连堂合并显示**
        #   逻辑（computeSpanMap），最终画出来就是一张合并的宽卡片。
        #
        # 相邻性用 _next_class_order() 判断，不能写 order+1：
        #    库里小节之间夹着整点占位槽（第4节=6 的下一个是第5节=9，不是 7），
        #    写 +1 会把课挂到「12:00」这种占位槽上，界面上那一行是空标签。
        orders = [order]
        if span > 1:
            nxt = _next_class_order(order)
            if nxt is not None:
                orders.append(nxt)

        # 星期是表格列头**数出来**的（第几列就是星期几），属于可验证事实，
        #    不像识别图片那样需要标黄。解析器拿不到表头时才会是 0。
        #    用 try 包住 int()：解析器正常时 weekday 一定是 1..7 的整数，
        #    但这里多一道防线 —— 「一个格子的脏值不该让整张表导入失败」。
        try:
            weekday = int(c.get("weekday") or 0)
        except (TypeError, ValueError):
            weekday = 0
        if not (1 <= weekday <= 7):
            uncertain.append("date")

        s0 = slot_map.get(order)
        north = bool(c.get("building")) and c.get("building") in NORTH_BUILDINGS
        start = end = ""
        if s0:
            start = (s0.start_north if north else s0.start_south) or s0.start_time.strftime("%H:%M")
            end = (s0.end_north if north else s0.end_south) or s0.end_time.strftime("%H:%M")

        # 这里**不能**直接把 location 丢给 _norm_building()。
        #
        # _norm_building 是给「模型输出」用的：它假定 building/location 是两个
        # 已经分好的字段，当 building 为空时会去 location 里**从头找楼名、把
        # 楼名之前的部分切掉**。这套逻辑喂给结构化数据会出事 ——
        # 表格里的教室原文是「软件工程实验室二(启智楼306)」这种**楼名在中间**的
        # 形式，一挖就会切成 building=启智楼、location="306)"，把楼名前缀吃掉。
        #
        # 表格数据本身是准的，缺的只是「这串文字属于哪栋楼」。所以这里自己
        # 用同一张楼名表做**包含判断**（不切割原字符串），把 location 原样保留；
        # 只有确实找不出楼名时，才退回去用 _norm_building 的第三类判断
        # （虚拟地点/已知地点放行，纯教室号才标黄）。
        raw_loc = str(c.get("location") or "").strip()
        # 先把**简称**规范成正式楼名，再做后面的包含判断。
        #    必须在这一步做，而不是在判断里加分支：原文「商教514」里
        #    「商教」是楼、「514」是教室号，规范化的结果是「商德楼514」——
        #    这样 building 能认出来、location 也还留着教室号，两个都对。
        #    顺带好处：存进库的就是正式名，以后查数据/导航口径统一，
        #    不会出现同一栋楼在库里既有「商教」又有「商德楼」两种写法。
        raw_loc = _normalize_building_alias(raw_loc)
        building = ""
        for nm in sorted(KNOWN_BUILDINGS, key=len, reverse=True):
            if nm in raw_loc:
                building = nm
                break
        location = raw_loc
        if not building:
            # 复用 image 那条路已经调好的判断：不是「缺楼名」，只是这地点本来
            # 就不属于任何一栋楼（线上/田径场），或者是没收录的楼 —— 都不标黄。
            if raw_loc and not (_is_virtual_place(raw_loc) or _looks_like_place_name(raw_loc)):
                b2, loc2, b_unc = _norm_building("", raw_loc)
                building, location = b2, loc2
                if b_unc:
                    uncertain.append("building")
        if not raw_loc:
            missing_loc += 1

        # 一个大节展开成 2 条时，两条的 start/end 要按**各自的槽**取，
        # 否则第一、二节会显示成同一个时间（用户看到两张卡片时间一样会以为重复了）。
        for oi in orders:
            si = slot_map.get(oi)
            st, en = start, end
            if si:
                st = (si.start_north if north else si.start_south) or si.start_time.strftime("%H:%M")
                en = (si.end_north if north else si.end_south) or si.end_time.strftime("%H:%M")
            courses.append(ImportedCourse(
                date="", weekday=int(weekday) or None, slot_order=oi,
                start=st, end=en, name=name,
                teacher=str(c.get("teacher") or "").strip(),
                building=building, location=location,
                # 周次原样透传给前端（前端渲染时才知道「当前是第几周」）。
                # 解析器读不到周次时这里是空串，前端按「每周都上」处理。
                weeks=str(c.get("weeks") or "").strip(),
                uncertain=uncertain,
            ))

    if missing_loc:
        warnings.append(
            f"有 {missing_loc} 门课没在表格里找到教室，导入后可以手动补上。"
        )
    warnings.append("请核对下面的课程，确认无误后点「确认导入这些课程」。")

    return ImportSheetOut(
        ok=True, courses=courses, warnings=_dedupe_keep_order(warnings),
        sheet=str(parsed.get("sheet") or ""),
        slots=sorted({c.slot_order for c in courses if c.slot_order}),
    )


def _weekday_from_header(text: str) -> int:
    """把表头文字（"周一"/"星期一"/"周二 (3/4)"）解析成 1..7；解析不出返回 0。"""
    if not text:
        return 0
    WD = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7}
    m = re.search(r"周\s*([一二三四五六日天])|星期\s*([一二三四五六日天])", text)
    if m:
        return WD.get(m.group(1) or m.group(2), 0)
    return 0



def _dedupe_keep_order(items: list) -> list:
    """按内容去重且保持原顺序（警告文案去重用）。"""
    seen, out = set(), []
    for x in items:
        k = str(x)
        if k and k not in seen:
            seen.add(k)
            out.append(x)
    return out


def settings_vision_model() -> str:
    """实际使用的视觉模型名（仅用于把信息透出给前端排查）。"""
    try:
        from config import settings
        return getattr(settings, "GLM_VISION_MODEL", "") or "glm-4v-flash"
    except Exception:
        return "glm-4v-flash"


# ===========================================================================
#  学业规划的对话记录
#  ---------------------------------------------------------------------------
#  对话只存在浏览器 localStorage 里，换台设备、换个浏览器就没了。
#  这里把"这一屏对话"存到账号名下 —— 用户换设备打开，还是接着上次聊。
# ===========================================================================

MAX_CHAT_MESSAGES = 12       # 与前端 planner-plan.js 的 PLAN_CHAT_KEEP 对齐
MAX_CHAT_CHARS = 4000        # 单条正文上限（计划正文两三千字，留点余量）
# 12 条 × 4000 字，中文按 UTF-8 是 3 字节 → 理论上能到 14 万字节，
#   而 MySQL 的 TEXT 只有 65535 字节，写进去就是 `1406 Data too long` → 500。
#   SQLite 不拦长度，所以该问题只在换库后出现。存之前按字节裁掉最旧的几条：
#   本来就是「一屏对话」的快照，丢最旧的比整次保存失败合理。
MAX_CHAT_BYTES = 60_000
_ALLOWED_ROLE = ("user", "assistant")


def _clean_plan_messages(raw) -> list:
    """把前端传上来的一屏对话清洗成能安全入库的形状。

    为什么服务端要再筛一遍：前端是**可以被改的**（F12 就能发任意 JSON）。
    这里只认 role / content / trace / failed 四个字段，其余一律丢掉 ——
    否则用户往库里塞什么都可以，迟早塞进不该存的东西。
    """
    out = []
    for m in (raw or []):
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "")
        if role not in _ALLOWED_ROLE:
            continue
        content = m.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        item = {"role": role, "content": content[:MAX_CHAT_CHARS]}
        # 失败标记：重开浏览器 / 换设备后还得看得出"这条没答上来"，
        # 否则它会和一条正经回答长得一样。原文不存 —— 重试时从上一句 user 取。
        if role == "assistant" and m.get("failed") is True:
            item["failed"] = True
        trace = m.get("trace")
        if isinstance(trace, list):
            # 工具轨迹只留四样：名字、成败、有没有命中、一句摘要。
            # 原始参数和返回值不入库（可能含课表位置、待办内容）。
            # `hit` 必须留：只留 ok 的话，「查过、没有」重载后会变回绿勾 ——
            # 那等于告诉学生手册里有这一条。
            item["trace"] = [
                {"tool": str(x.get("tool") or ""),
                 "ok": bool(x.get("ok", True)),
                 "hit": bool(x.get("hit", True)),
                 "summary": str(x.get("summary") or "")[:200]}
                for x in trace if isinstance(x, dict) and x.get("tool")
            ][:10]
        out.append(item)
    return out[-MAX_CHAT_MESSAGES:]


@router.get("/chat", response_model=PlanChatOut)
def get_plan_chat(user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    """读这一页的对话（换设备 / 重开浏览器还能接着看）。"""
    row = db.query(PlanChat).filter(PlanChat.user_id == user.id).one_or_none()
    if not row:
        return PlanChatOut(messages=[])
    try:
        msgs = json.loads(row.messages or "[]")
    except Exception:
        logger.warning("plan_chats.messages 不是合法 JSON，按空处理（user_id=%s）", user.id)
        msgs = []
    return PlanChatOut(messages=msgs if isinstance(msgs, list) else [])


@router.put("/chat", response_model=PlanChatOut)
def put_plan_chat(payload: PlanChatIn, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    """整体覆盖这一页的对话。

    用 PUT 而不是 POST：语义就是"把这屏对话存成这样子"。
       重复提交同一个结果不该产生第二份记录（用户连点两次也不会变成两份）。
    """
    msgs = _clean_plan_messages(payload.messages)
    # 按 UTF-8 字节裁到 `plan_chats.messages`（MySQL TEXT）装得下，从最旧的开始丢。
    # 不做这一步的话，SQLite 上一切正常、换 MySQL 后一次长对话就 500。
    while msgs and len(json.dumps(msgs, ensure_ascii=False).encode("utf-8")) > MAX_CHAT_BYTES:
        msgs.pop(0)
    row = db.query(PlanChat).filter(PlanChat.user_id == user.id).one_or_none()
    if not row:
        row = PlanChat(user_id=user.id, messages="[]")
        db.add(row)
    row.messages = json.dumps(msgs, ensure_ascii=False)
    db.commit()
    return PlanChatOut(messages=msgs)
