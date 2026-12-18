"""
待办模块与时间表模块的分工设计：

    · activity（courses.type="activity"）必须占用一个节次，用于表示"什么时候做什么"；
    · todo 不占用节次，仅表示"有件事还没做"。

    两者为同一数据链的不同状态，非并列数据。待办安排时间后，通过 `POST /{id}/place` 接口转化为 activity，同时待办记录 `course_id` 标记此次转化。

    此设计不包含节次、开始时间等字段，避免形成第二套日程系统，防止用户在功能选择上产生混淆。

    不实现倒计时、逾期标记、连续打卡、拖延统计等功能，避免将"未完成"转化为压力源，与情绪陪伴的产品定位保持一致。
"""
import logging
from datetime import date as ddate, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import get_db
from models.orm import User, Course, Todo, TimeSlot
from models.schemas import (TodoIn, TodoPatchIn, TodoPlaceIn, TodoOut,
                            TodoSuggestOut, TodoBatchIn)
from routers.auth import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter()

WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

# 「建议时段」里一个空档至少要放得下这么长（分钟）才算可用。
# 一个标准节次是 45 分钟，比它短的空档塞一节课进去没意义。
MIN_FREE_MINUTES = 45

# 建议往未来几天里找（含今天）
SUGGEST_DAYS = 7


# ===========================================================================
#  小工具
# ===========================================================================

def _iso_z(dt: datetime | None) -> str:
    """统一成带 Z 的 UTC ISO 串（前端转本地时区显示），与情绪趋势同口径。"""
    return (dt.isoformat() + "Z") if dt else ""


def _course_map(db: Session, uid: int, todos: list[Todo]) -> dict[int, Course]:
    """一次查完所有被引用的课程 id —— 不在循环里逐条查（N+1）。

    查不到就是**悬空引用**（那条活动被用户在时间表里删了）：
    这里不主动清库，只是不把它当成"已安排"（见 `_out`）。
    顺手清掉和"不删数据"的原则冲突，留给用户自己决定。
    """
    ids = {t.course_id for t in todos if t.course_id}
    if not ids:
        return {}
    rows = (db.query(Course)
            .filter(Course.user_id == uid, Course.id.in_(ids)).all())
    return {c.id: c for c in rows}


def _slot_labels(db: Session) -> dict[int, str]:
    """order_no -> 人看的节次名（「第一节」「第二节」…）。

    必须用节次表里的 `label`，不能用 order_no 拼「第 N 节」：
      order_no 是排序序号，前面还排着 06:00、07:00 两个整点槽 ——
      order_no=3 对应的是**第一节**（08:10-08:55）。按 order_no 拼「第 N 节」
      时，待办页显示「已安排 11-23 第 3 节」，而课表格子里同一格写的是
      「第一节」，会以为放错了位置。
    """
    return {int(s.order_no): (s.label or "").strip()
            for s in db.query(TimeSlot).all()}


def _placed_label(c: Course, label: str) -> str:
    """「11-26 第一节 08:10-08:55」—— 已安排的那一格，人一眼知道在哪。

    整点槽的 label 就是时间本身（06:00 / 07:00 / 18:00…），无条件拼进去时
      待办页会显示「已安排 11-26 18:00 18:00-19:00」，同一个时间印了两遍。
      label 与 start_time 相同时只留时间段。
    """
    day = (c.date or "")[5:]
    span = f"{c.start_time}-{c.end_time}"
    name = (label or "").strip()
    if name and name != c.start_time:
        return f"{day} {name} {span}"
    return f"{day} {span}"


def _linked(c: Course | None, t: Todo) -> Course | None:
    """
`course_id` 字段的引用完整性问题：

    `course_id` 为整数类型，无引用完整性约束。时间表采用整段保存机制（删除区间内所有行后重新插入），SQLite 会回收已删除记录的 id。仅通过 id 匹配判断会导致待办页显示错误信息（如显示其他课程的时间安排），同时与 `_placed_activity` 判断不一致，造成数据状态混乱。

    正确判断标准为：记录类型为 activity 且名称未被用户修改（与 `_placed_activity` 同源）。
"""
    if c is None:
        return None
    if (c.type or "") != "activity":
        return None
    if (c.name or "").strip() != (t.title or "").strip():
        return None
    return c


def _out(t: Todo, cmap: dict[int, Course], slots: dict[int, str] | None = None) -> dict:
    c = _linked(cmap.get(t.course_id) if t.course_id else None, t)
    # 节次名取不到就退回「第 N 节」——比空白强，至少说明放在了哪一行
    _label = ((slots or {}).get(int(c.slot_order or 0)) or "").strip() if c else ""
    return {
        "id": t.id,
        "title": t.title,
        "note": t.note or "",
        "due_date": t.due_date or "",
        "tag": t.tag or "",
        "done": bool(t.done),
        "done_at": _iso_z(t.done_at),
        "source": t.source or "user",
        # placed 与 placed_label 都由**那条活动真的还在不在**决定，
        # 不看 course_id 有没有值 —— 否则用户删了课表里那条，待办还显示「已安排」。
        "placed": c is not None,
        "placed_label": (_placed_label(c, _label or f"第 {c.slot_order} 节")
                         if c else ""),
        "created_at": _iso_z(t.created_at),
    }


def _placed_activity(db: Session, t: Todo) -> Course | None:
    """
待办关联活动的有效性判断：

    待办关联的活动记录需同时满足以下条件才视为有效关联：
      · `type == "activity"` —— 防止关联到课程记录；
      · 名称未被修改 —— 用户在时间表中修改名称表明已将其视为个人安排，此时不应跟随待办删除或移动，避免用户自定义数据丢失。

    不满足上述条件的关联视为无效，返回 None。
"""
    if not t.course_id:
        return None
    c = (db.query(Course)
         .filter(Course.id == t.course_id, Course.user_id == t.user_id)
         .one_or_none())
    return _linked(c, t)


def _own_todo(db: Session, user: User, todo_id: int) -> Todo:
    t = (db.query(Todo)
         .filter(Todo.id == todo_id, Todo.user_id == user.id).one_or_none())
    if t is None:
        raise HTTPException(status_code=404, detail="找不到这条待办，可能已被删除")
    return t


def _sort_key(t: Todo):
    """未完成在前；未完成里按截止日期排（没截止的排最后）；已完成的沉底。"""
    return (1 if t.done else 0, t.due_date or "9999-99-99", t.id)


# ===========================================================================
#  列表 / 增删改
# ===========================================================================

@router.get("/list")
def list_todos(status: str = Query("all", pattern="^(all|open|done)$"),
               user: User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    """读待办。

    Args:
        status: "open"（未完成）/ "done"（已完成）/ "all"（都取，默认）。
                排序在前端分组显示时用得上：未完成在上、已完成可折叠。
                写错（"doing"、"done "）直接 422：任意字符串都当 all 时，
                  调用方以为筛过了，实际拿到全量，只有界面看着不对。
    """
    q = db.query(Todo).filter(Todo.user_id == user.id)
    if status == "open":
        q = q.filter(Todo.done == False)          # noqa: E712  （SQLAlchemy 要写 == False）
    elif status == "done":
        q = q.filter(Todo.done == True)           # noqa: E712
    rows = q.all()
    rows.sort(key=_sort_key)
    cmap = _course_map(db, user.id, rows)
    slots = _slot_labels(db)
    return {"todos": [_out(t, cmap, slots) for t in rows]}


@router.post("", response_model=TodoOut)
@router.post("/", include_in_schema=False, response_model=TodoOut)
def create_todo(payload: TodoIn, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    """新建待办。source 一律记 "user"（谁建的必须是真的）。"""
    t = Todo(user_id=user.id, title=payload.title.strip(),
             note=(payload.note or "").strip(), due_date=payload.due_date or "",
             tag=payload.tag or "", source="user")
    db.add(t)
    db.commit()
    db.refresh(t)
    return _out(t, {})


@router.patch("/{todo_id}", response_model=TodoOut)
def patch_todo(todo_id: int, payload: TodoPatchIn,
               user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """局部更新。勾上「完成」时记 done_at，取消勾选时把它清掉。

    只记 `done_at` 这一个时间戳，**不累计"连续完成天数"** ——
    那是"打卡"，会把工具变成监督者（见文件头）。
    """
    t = _own_todo(db, user, todo_id)
    if payload.title is not None:
        t.title = payload.title.strip()
    if payload.note is not None:
        t.note = payload.note.strip()
    if payload.due_date is not None:
        t.due_date = payload.due_date
    if payload.tag is not None:
        t.tag = payload.tag
    if payload.done is not None:
        t.done = bool(payload.done)
        t.done_at = datetime.utcnow() if payload.done else None
    db.commit()
    db.refresh(t)
    return _out(t, _course_map(db, user.id, [t]), _slot_labels(db))


@router.delete("/{todo_id}")
def delete_todo(todo_id: int, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    """
删除待办时，同时删除关联的时间表条目。

    若仅删除待办而保留时间表条目，会导致时间表显示已删除的待办。
    此行为会造成用户困惑，因为时间表中的条目与待办状态不一致。
    `_placed_activity` 实现了折中方案：仅删除与原始待办名称相同的时间表条目。
"""
    t = _own_todo(db, user, todo_id)
    c = _placed_activity(db, t)
    if c is not None:
        db.delete(c)
    db.delete(t)
    db.commit()
    return {"ok": True}


@router.post("/batch")
def batch_todos(payload: TodoBatchIn, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    """批量标记完成 / 取消完成 / 删除。

    只动**自己的**那几条：`user_id` 写在 WHERE 里，别人的 id 混进来
      也只是"没匹配到"，不会跨账号改数据（越权在批量接口里最容易漏）。
    一次事务：要么全改，要么全不改 —— 前端不用处理"改了一半"。
    """
    ids = [int(i) for i in (payload.ids or [])][:100]
    if not ids:
        return {"ok": True, "count": 0}

    rows = (db.query(Todo)
            .filter(Todo.user_id == user.id, Todo.id.in_(ids)).all())
    if payload.action == "delete":
        for t in rows:
            # 和单条删除同一口径：连它放进时间表的那条一起删（见 _placed_activity）
            c = _placed_activity(db, t)
            if c is not None:
                db.delete(c)
            db.delete(t)
    else:
        val = payload.action == "done"
        for t in rows:
            t.done = val
            # 和单条 PATCH 同一口径：勾上记时间，取消就清掉
            t.done_at = datetime.utcnow() if val else None
    db.commit()
    return {"ok": True, "count": len(rows)}


# ===========================================================================
#  放进时间表（待办 -> activity）
# ===========================================================================

@router.post("/{todo_id}/place")
def place_todo(todo_id: int, payload: TodoPlaceIn,
               user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """把待办放进时间表：在那个节次上建一条活动，并回写 course_id。

    为什么是「建一条 activity」而不是给待办加时间字段：
    `courses` 表已经有活动的完整语义（会出现在课表网格、日程提醒、
    今日卡片、学业规划的空档计算里），复用它是零成本的；
    给待办加一套时间字段则要在上面四个地方各写一遍适配。
    """
    t = _own_todo(db, user, todo_id)

    slot = (db.query(TimeSlot)
            .filter(TimeSlot.order_no == payload.slot_order).one_or_none())
    if slot is None:
        raise HTTPException(status_code=400, detail=f"没有第 {payload.slot_order} 节")

    # 已经安排过就**先收旧的那条**：换一节 = 挪过去，不是再建一条。
    #   只改 course_id、旧活动留在原地，会让日程提醒出现两条同名安排
    #   （同一件事占两节），表现为重复而非改期。
    old = _placed_activity(db, t)
    if old is not None:
        same = (old.date == payload.date
                and int(old.slot_order or 0) == int(payload.slot_order))
        if same:
            # 重复点「确定」不该报 409，也不该多出一条：按原样返回
            return {
                "ok": True,
                "todo": _out(t, {old.id: old},
                             {int(slot.order_no): (slot.label or "").strip()}),
                "course": {"id": old.id, "date": old.date, "type": old.type,
                           "slot_order": old.slot_order, "start": old.start_time,
                           "end": old.end_time, "name": old.name,
                           "weeks": old.weeks or ""},
            }

    # 一个时间点只能放一条安排（与 courses 的唯一约束一致）。先查再插，
    # 目的是给一句**能读懂**的话，而不是让唯一约束抛 500。
    occupied = (db.query(Course)
                .filter(Course.user_id == user.id, Course.date == payload.date,
                        Course.slot_order == payload.slot_order).one_or_none())
    if occupied is not None and (old is None or occupied.id != old.id):
        raise HTTPException(
            status_code=409,
            detail=f"{payload.date[5:]} 第 {payload.slot_order} 节已经有「{occupied.name}」了，"
                   f"换一节，或者先去时间表把那条移走",
        )

    if old is not None:
        # 先落删除再插新行；后面插入失败会 rollback，旧安排原样回来
        db.delete(old)
        db.flush()

    # 活动是**一次性的**，所以 weeks 必须写死成那一天所在的周
    #   。空 weeks 在课表里的含义是「每周都上」：
    #   一条「周五前交作业」的待办放进时间表之后，从此**每个周五**那一节
    #   都会显示它，AI 算空档时也会把那个时段永久占掉 —— 用户排计划总是
    #   绕开一个根本不存在的事，而且完全看不出原因在哪。
    from services.study_agent import _week_number

    _wk = _week_number(ddate.fromisoformat(payload.date))
    c = Course(
        user_id=user.id, date=payload.date, type="activity",
        slot_order=payload.slot_order,
        start_time=slot.start_time.strftime("%H:%M"),
        end_time=slot.end_time.strftime("%H:%M"),
        name=t.title, teacher="", location="", building="",
        weeks=f"{_wk}周" if _wk else "",
        lng="", lat="",
    )
    db.add(c)
    try:
        db.flush()                  # 拿到自增 id 再回写，省一次查询
    except IntegrityError:
        # 上面那次「先查有没有被占」挡不住并发：
        #   双击「放进时间表」、或两个标签页同时点，两个请求都能通过检查，
        #   然后撞上 courses 的 uq_user_date_slot 唯一约束 → 500。
        #   这里翻译成和上面同一句话，让用户知道换一节即可。
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail=f"{payload.date[5:]} 第 {payload.slot_order} 节刚被别的安排占了，换一节",
        )
    t.course_id = c.id
    db.commit()
    db.refresh(t)
    db.refresh(c)
    return {
        "ok": True,
        "todo": _out(t, {c.id: c}, {int(slot.order_no): (slot.label or "").strip()}),
        "course": {"id": c.id, "date": c.date, "type": c.type,
                   "slot_order": c.slot_order, "start": c.start_time,
                   "end": c.end_time, "name": c.name,
                   # weeks 也要给出去：前端如果拿这条回执直接插进本地课表，
                   #   少了这个字段就会按「每周都上」显示（见上面 weeks 的说明）。
                   "weeks": c.weeks or ""},
    }


# ===========================================================================
#  建议时段（其他待办工具没有的能力）
# ===========================================================================

def _minutes(hhmm: str) -> int:
    try:
        h, m = str(hhmm).strip().split(":")[:2]
        return int(h) * 60 + int(m)
    except Exception:               # noqa: BLE001
        return -1


def _day_cn(iso: str, today: str) -> str:
    """今天 / 明天 / 周三 —— 给人读的，不是一个日期字符串。"""
    if iso == today:
        return "今天"
    try:
        d = ddate.fromisoformat(iso)
        t = ddate.fromisoformat(today)
    except ValueError:
        return iso
    if (d - t).days == 1:
        return "明天"
    return WEEKDAY_CN[d.weekday()]


@router.get("/suggest", response_model=TodoSuggestOut)
def suggest_slot(due: str = Query("", max_length=10),
                 user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    """
从未完成待办中查找最近的可用时间槽。

    此功能区别于其他待办应用，因为其他应用无法获取用户的课程安排。
    复用 `find_free_slots` 函数进行时间槽计算，避免重复实现。
    使用学校的节次表将时间槽映射为具体节次。

    若无可用时间槽，返回空值。前端将显示提示信息，不生成建议时间。
    错误的时间建议可能误导用户安排，因此不提供自动建议。
"""
    today = ddate.today().isoformat()
    days = SUGGEST_DAYS

    # 截止日期仅用于选择，不缩小搜索窗口。缩小到截止日期会导致无法安排时，系统将不返回任何结果。保留7天窗口可确保至少返回一个可用时间。   #   "截止前排不下，最近能放的是明天" —— 比一个空建议有用。
    due_iso = ""
    try:
        if due:
            due_iso = ddate.fromisoformat(due[:10]).isoformat()
    except ValueError:
        due_iso = ""

    # 1) 获取该学生全部课程（格式与Agent工具要求一致）
    #
    # 不能添加`Course.date >= today`条件：`date`字段表示课程首次出现日期，`weeks`字段指定上课周数。例如一门每周一上课的课程，其`date`值固定为学期第1周。仅查询未来7天时，此类课程将无法被`_course_on_date`函数识别，导致系统认为该时间段无课程，建议直接返回上课时间。   #   课程总量是几十条，全取回来在 Python 里按「星期 + 周次」筛，成本可以忽略。
    rows = (db.query(Course).filter(Course.user_id == user.id).all())
    # 必须把 weeks 一起带上：漏了它，`_course_on_date`
    #   会把「1-8 周」的课当成每周都上 —— 第 12 周实际空着，建议却退到更晚的时段。
    courses = [{"date": c.date, "start": c.start_time, "end": c.end_time,
                "name": c.name, "weeks": c.weeks or "",
                "location": c.location or c.building} for c in rows]

    # 2) 节次表：既用来把"空档"翻译成"第几节"，也用来定「一天算到几点」。
    #    先取它，是因为最后那一节（22:00-23:00）必须落进空档窗口：
    #    窗口停在 22:00 时，晚上 21:40 之后今天就没有候选了，
    #    一条今天截止的待办会被建议到明天。
    slots = db.query(TimeSlot).order_by(TimeSlot.order_no).all()
    slot_defs = [{"order": s.order_no, "label": s.label or "",
                  "start": s.start_time.strftime("%H:%M"),
                  "end": s.end_time.strftime("%H:%M")} for s in slots]
    _ends = [_minutes(sd["end"]) for sd in slot_defs]
    last_end = max([m for m in _ends if m > 0] or [22 * 60])

    from services.study_agent import free_slots as _free_slots
    # now_pad=0：待办要的是「哪一节还空着」，不是「现在起还能学多久」。
    #   留 10 分钟起身余量时，21:52 想放进 22:00 那节会被判成整节已开始。
    data = _free_slots(courses, today, days, end_min=last_end, now_pad=0)

    free_all: list[dict] = []
    candidates: list[dict] = []
    for day in data.get("days") or []:
        d = day.get("date") or ""
        for seg in day.get("free") or []:
            free_all.append({"date": d, "start": seg["start"], "end": seg["end"],
                             "minutes": seg["minutes"]})
            if seg["minutes"] < MIN_FREE_MINUTES:
                continue
            lo, hi = _minutes(seg["start"]), _minutes(seg["end"])
            for sd in slot_defs:
                s0, s1 = _minutes(sd["start"]), _minutes(sd["end"])
                if s0 >= lo and s1 <= hi and s1 > s0:
                    # 显示名要用节次表里的 label：
                    #   order_no 是**排序序号**，不是节次号 —— 3 对应的是「第一节」
                    #   （前面还排着 06:00、07:00 两个整点槽）。写成「第 3 节」
                    #   会和课表格子里的叫法对不上，看起来像算错了。
                    label = (sd.get("label") or "").strip()
                    label = label or f"{sd['start']}-{sd['end']}"
                    candidates.append({
                        "date": d,
                        "slot_order": sd["order"],
                        "slot_label": label,
                        "start": sd["start"], "end": sd["end"],
                        "free_minutes": seg["minutes"],
                        "reason": (f"{_day_cn(d, today)} {seg['start']}-{seg['end']} "
                                   f"空着 {seg['minutes'] / 60:.1f} 小时，"
                                   f"{label}（{sd['start']}-{sd['end']}）放得下"),
                    })
                    break

    # 存在截止日期时，优先筛选截止日期之前的空闲时间段。   #   截止今天 22:00 的事，被建议到明天 10:55，等于给了一个已经过期的安排。
    picked: dict | None = None
    late = False
    if due_iso:
        picked = next((c for c in candidates if c["date"] <= due_iso), None)
        if picked is None and candidates:
            picked = candidates[0]
            late = True
    elif candidates:
        picked = candidates[0]

    if picked is not None:
        # 找到建议也**不提前 return**：直接 return 时
        #   `free` 只装到「建议那一天」为止 —— 字段名叫 free（全部空档），
        #   实际只给了前一半，前端拿它画可选时段就会缺天。
        if late:
            picked["reason"] = (
                f"截止 {due_iso[5:]}，之前几天排不下；最近能放的是 "
                + picked["reason"] + "（会晚于截止）"
            )
        picked["free"] = free_all
        return picked

    return {
        "date": "", "slot_order": 0, "slot_label": "", "start": "", "end": "",
        "free_minutes": 0,
        "reason": f"接下来 {days} 天没有够长的空档（都排满了），你手动选一个时间吧",
        "free": free_all,
    }
