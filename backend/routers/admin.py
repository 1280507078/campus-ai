"""管理后台：全站数据统计 + 反馈列表。

## 为什么统计口径都放后端算
前端逐个拉列表再自己 count，看着简单，但会被 `limit` 截断 —— 用户表里
200 个人，前端只拿到一页 50 条，统计就永远是 50。所以计数一律在库里算。

## 这里为什么不提供写用户数据的接口
管理员来这里是为了「看全站怎么样、把学生的问题回掉」，不是为了逐个操作账号。
重置密码本质上是代替本人改密码，一旦点到别人身上就是越权；列表里能看到谁
注册过，也没有必要 —— 该看的是数字。所以这里只有两件事：**看数字**、
**回反馈与审核失物**。统计里连用户名都只在反馈列表出现：反馈是用户主动递给
管理员的，看它不算越权；课表和情绪记录不是。
"""
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.orm import Session

from database import get_db
from models.orm import (User, Course, PlanChat, Assessment, ChatSession,
                        Todo, Feedback, Mood, MoodNote, LostItem, LostClaim)
from models.schemas import FeedbackOut, FeedbackReplyIn
from routers.auth import get_admin_user
from routers.feedback import feedback_to_out, iso_utc, kind_label, FEEDBACK_KINDS

router = APIRouter(dependencies=[Depends(get_admin_user)])

# 服务器本地时区相对 UTC 的偏移。用「本机现在」减「UTC 现在」得到，
# **不写死 +8**：换个时区的机器跑也不会把「今天」算错。
# 为什么需要它：created_at 全部存 UTC，直接按 UTC 日期分桶的话，
# 东八区 0:00-8:00 的操作会被算进「前一天」，看板上今天的数字会偏小。
_OFFSET = datetime.now() - datetime.utcnow()

REPLY_MAX = 500
DAILY_DAYS = 7


def _count(db: Session, model, *criteria) -> int:
    from sqlalchemy import func
    q = db.query(func.count(model.id))
    if criteria:
        q = q.filter(*criteria)
    return int(q.scalar() or 0)


def _only_users(q, model, admin_ids):
    """把**管理员自己的记录**排掉。

    所有统计都排除管理员账号：只排「注册用户 / 活跃 / 有课表」三处时，
    课程条数、对话、测评、待办、反馈、每日走势仍带着管理员自己的操作记录，
    看板数字不可信。带 user_id 的表一律只算普通用户。

    `admin_ids` 为空时**不能**拼 `NOT IN ()`：SQLAlchemy 会渲染成
       `NOT IN (NULL)`，整个结果集变空 —— 一个管理员都没建时看板全 0。
       所以判空后原样返回。
    """
    if not admin_ids:
        return q
    if model is User:
        # User 表的主键叫 id，没有 user_id：只判 hasattr 会让
        #   「近 7 天新增用户」漏掉管理员，而同一屏的 users.total 排掉了，
        #   两个数字对不上。
        return q.filter(~User.id.in_(admin_ids))
    if hasattr(model, "user_id"):
        return q.filter(~model.user_id.in_(admin_ids))
    return q


def _users_of(db: Session, model, since=None, col=None, exclude=None) -> set:
    """某一类记录里出现过的**去重用户**。

    时间列不能默认写 `model.created_at`：`PlanChat` 是「一人一条、原地覆盖」，
       根本没有 created_at（只有 updated_at）。出现过一次 —— 默认值在函数开头求值，
       即使 not since（不用时间列）也会先 `AttributeError`，统计接口直接 500。
       所以这里按「created_at → updated_at」顺序找，找不到才报错。
    """
    if col is None:
        col = getattr(model, "created_at", None) or getattr(model, "updated_at", None)
    q = db.query(model.user_id).distinct()
    if exclude:
        q = q.filter(~model.user_id.in_(exclude))
    if since is not None:
        if col is None:
            raise AttributeError(f"{model.__name__} 既没有 created_at 也没有 updated_at")
        q = q.filter(col >= since)
    return {int(uid) for (uid,) in q.all() if uid}


def _daily_buckets(db: Session, model, col, since, exclude=None) -> dict:
    """按**服务器本地日期**分桶计数：{"": 3, ...}。"""
    out: dict = {}
    q = _only_users(db.query(col), model, exclude or set())
    for (dt,) in q.filter(col >= since).all():
        if not dt:
            continue
        key = (dt + _OFFSET).date().isoformat()
        out[key] = out.get(key, 0) + 1
    return out


@router.get("/runtime")
def runtime(hours: int = 24, db: Session = Depends(get_db)):
    """运行质量：近 N 小时的请求量 / P95 / 首字 / 降级 / 空检索 / 质检失败。

    数据来自进程内聚合 + `metric_minutes` 表，服务重启不会丢掉已落库的小时。
    这是运维视角，不含任何用户维度字段，也不参与注销清理。
    """
    from services import metrics
    return metrics.history(db, hours=hours)


@router.get("/slow")
def slow(limit: int = 20):
    """最近慢请求样本（进程内，最多 50 条）。

    聚合指标只能回答「今天慢不慢」，回答不了「这一条为什么慢」。
    这里给出方法、路径、耗时、状态码与请求 id —— 拿着 id 去日志里搜，
    能拿到这条请求的全部输出（见 `services/trace.py`）。
    """
    from services import metrics
    return {"items": metrics.slow_list(limit),
            "threshold_ms": metrics.SLOW_MS}


@router.get("/stats")
def stats(db: Session = Depends(get_db)):
    """全站概览。数字全部是**真实库里的**，没有演示用的假数据。

    为什么分成 users / courses / plans / emotion / todos / feedback 六组：
    答辩时最常被问的三个问题是「有多少人用」「有多少真实数据」「AI 真被用了吗」，
    分组之后一眼能答；平铺十几个数字反而没人看。

    `active7d` 的口径写清楚：近 7 天**产生过动作**（测评 / 伴学对话 /
    反馈 / 情绪对话 / 待办）的去重用户数。它不等于「打开过页面」——
    项目没有埋点，也刻意不做（埋点会记 IP 和停留时长，对一个学生项目没必要）。
    """
    now = datetime.utcnow()
    since7 = now - timedelta(days=DAILY_DAYS)
    since30 = now - timedelta(days=30)

    # 统计**不含管理员账号**：admin 是系统内置的，把它算进「注册用户」
    #   会让看板永远多 1 个人，答辩时说「有 1 个真实用户」对不上数字。
    #   活跃用户也要扣掉 —— 管理员自己进来看看板不该算「有人在用」。
    admin_ids = {int(i) for (i,) in
                 db.query(User.id).filter(User.is_admin == True).all()}   # noqa: E712

    # 按表聚合，条件计数用 `sum(case ...)`（SQLite / MySQL 都支持，不用
    #   `FILTER`）。管理页 10 秒刷新一次，逐条 count 会在 10 并发下把 P95
    #   推到 200ms 以上；聚合成 18 条 SQL 后仍保持约 100 rps。
    from sqlalchemy import and_, case, func, select, union_all

    def _ints(row) -> list[int]:
        return [int(x or 0) for x in row]

    # ---- 用户 ----
    users_total, users_new7 = _ints(_only_users(
        db.query(func.count(User.id),
                 func.sum(case((User.created_at >= since7, 1), else_=0))),
        User, admin_ids).one())

    # ---- 课程 ----
    course_total, course_users = _ints(_only_users(
        db.query(func.count(Course.id),
                 func.count(func.distinct(Course.user_id))),
        Course, admin_ids).one())

    # ---- 伴学对话（一人一条、原地覆盖，没有 created_at）----
    plans_total, plans_users, plans_updated7 = _ints(_only_users(
        db.query(func.count(PlanChat.id),
                 func.count(func.distinct(PlanChat.user_id)),
                 func.sum(case((PlanChat.updated_at >= since7, 1), else_=0))),
        PlanChat, admin_ids).one())

    # ---- 测评：一次扫完，总数 / 人数 / 近 30 天均值 / 量表分布都从这批算 ----
    #   result 是 JSON 列，按里面的 scale 分组各家数据库写法不同；表只有几百行，
    #   直接取三列在 Python 里分桶，省事也可移植。
    assess_rows = _only_users(
        db.query(Assessment.user_id, Assessment.created_at, Assessment.result),
        Assessment, admin_ids).all()
    assess_total = len(assess_rows)
    assess_users = len({int(uid) for uid, _, _ in assess_rows if uid})
    active_assess = {int(uid) for uid, created, _ in assess_rows
                     if uid and created and created >= since7}

    # 只收**带 depression 字段**的记录（现役只有 phq-full）。
    #   SCL-90 与趣味测评（MBTI / DISC / 大五）的结果里没有这两个字段，
    #   若用 `or 0` 把缺失结果当 0 分塞进均值，做一次 SCL-90 就能把
    #   「抑郁维度均值」拉低一半。
    phq_recent = [r for _, created, r in assess_rows
                  if created and created >= since30 and "depression" in (r or {})]
    dep = [int((r or {}).get("depression") or 0) for r in phq_recent]
    anx = [int((r or {}).get("anxiety") or 0) for r in phq_recent]
    avg = lambda xs: round(sum(xs) / len(xs), 1) if xs else 0

    # 纵轴满分按记录自带的 max 取最大（8 题版 12 / 16 题版 27），不写死 ——
    # 前端趋势图也是这个口径（emotion-chart.js 的 trendCuts），两边别各写各的。
    emo_max = max([int((r or {}).get("max") or 0) for r in phq_recent] or [0]) or 27

    # ---- 各量表各做过几次（答辩要能答「五种测评都有人用」）----
    SCALE_LABELS = [
        ("phq-full", "精简 16 题"),
        ("scl90", "完整 SCL-90"),
        ("mbti", "MBTI"),
        ("disc", "DISC"),
        ("big5", "大五"),
    ]
    scale_counts: dict = {}
    for _, _, r in assess_rows:
        key = (r or {}).get("scale")
        if key in dict(SCALE_LABELS):
            scale_counts[key] = scale_counts.get(key, 0) + 1
    by_scale = [{"scale": k, "label": lab, "count": scale_counts.get(k, 0)}
                for k, lab in SCALE_LABELS]

    # ---- 心情日历 ----
    # 「今天」按服务器本地日期算，与 /emotion/moods 里 day 的存法一致
    today_str = (datetime.utcnow() + _OFFSET).date().isoformat()
    moods_total, moods_users, moods_today = _ints(_only_users(
        db.query(func.count(Mood.id),
                 func.count(func.distinct(Mood.user_id)),
                 func.sum(case((Mood.day == today_str, 1), else_=0))),
        Mood, admin_ids).one())
    # 文字记录是另一个功能（只写字不点脸也能发），单独计数；
    #   并进 moods_total 会让「心情打卡」这个数变成两种东西的混合。
    notes_total = int(_only_users(
        db.query(func.count(MoodNote.id)), MoodNote, admin_ids).scalar() or 0)

    # ---- 反馈：按类型分组一次算完（含待回复数）----
    fb_rows = _only_users(
        db.query(Feedback.kind, func.count(Feedback.id),
                 func.sum(case((and_(Feedback.reply != "",
                                     Feedback.reply.isnot(None)), 1), else_=0)),
                 func.sum(case((Feedback.created_at >= since7, 1), else_=0))),
        Feedback, admin_ids).group_by(Feedback.kind).all()
    fb_total = sum(int(c or 0) for _, c, _, _ in fb_rows)
    fb_replied = sum(int(rep or 0) for _, _, rep, _ in fb_rows)
    fb_new7 = sum(int(new or 0) for _, _, _, new in fb_rows)
    kind_counts: dict = {}
    for kind, c, _, _ in fb_rows:
        n = int(c or 0)
        if kind in FEEDBACK_KINDS:
            kind_counts[kind] = kind_counts.get(kind, 0) + n
        elif kind is not None:
            # 词表外的旧值并进 other：直接 append 新记录会让 byKind 出现
            #   两个 "other"，前端多一行、合计也对不上。
            kind_counts["other"] = kind_counts.get("other", 0) + n
    by_kind = [{"kind": k, "label": v, "count": kind_counts.get(k, 0)}
               for k, v in FEEDBACK_KINDS.items()]

    # ---- 近 7 天每日走势 ----
    d_users = _daily_buckets(db, User, User.created_at, since7, exclude=admin_ids)
    d_plans = _daily_buckets(db, PlanChat, PlanChat.updated_at, since7, exclude=admin_ids)
    d_assess = _daily_buckets(db, Assessment, Assessment.created_at, since7, exclude=admin_ids)
    d_fb = _daily_buckets(db, Feedback, Feedback.created_at, since7, exclude=admin_ids)
    daily = []
    for i in range(DAILY_DAYS - 1, -1, -1):
        day = (now + _OFFSET) - timedelta(days=i)
        key = day.date().isoformat()
        daily.append({
            "date": key,
            "label": f"{day.month}/{day.day}",
            "users": d_users.get(key, 0),
            "plans": d_plans.get(key, 0),
            "assessments": d_assess.get(key, 0),
            "feedback": d_fb.get(key, 0),
        })

    # ---- 失物招领 ----
    # 为什么进看板：审核队列是管理员**每天**要看的东西，只挂在列表页的话，
    #   看板上「待办 / 待回复反馈」都有数字、唯独失物没有，等于漏了一件事。
    # 三档口径刻意能相加：待审核 + 板上在找 + 已解决 = 全部，饼图不会出现
    #   「加起来不等于总数」这种对不上账的图。
    (lf_total, lf_pending, lf_approved_open, lf_approved_closed,
     lf_lost, lf_found) = _ints(_only_users(
        db.query(
            func.count(LostItem.id),
            func.sum(case((LostItem.review_status == "pending", 1), else_=0)),
            func.sum(case((and_(LostItem.review_status == "approved",
                                LostItem.status == "open"), 1), else_=0)),
            func.sum(case((and_(LostItem.review_status == "approved",
                                LostItem.status == "closed"), 1), else_=0)),
            func.sum(case((LostItem.kind == "lost", 1), else_=0)),
            func.sum(case((LostItem.kind == "found", 1), else_=0)),
        ), LostItem, admin_ids).one())
    claim_total, claim_pending = _ints(_only_users(
        db.query(func.count(LostClaim.id),
                 func.sum(case((LostClaim.status == "applied", 1), else_=0))),
        LostClaim, admin_ids).one())

    # ---- 待办 ----
    todos_total, todos_done, todos_placed = _ints(_only_users(
        db.query(func.count(Todo.id),
                 func.sum(case((Todo.done == True, 1), else_=0)),      # noqa: E712
                 func.sum(case((Todo.course_id.isnot(None), 1), else_=0))),
        Todo, admin_ids).one())

    # ---- 情绪陪伴对话 ----
    chats_total = int(_only_users(
        db.query(func.count(ChatSession.id)), ChatSession, admin_ids).scalar() or 0)

    # ---- 活跃口径 ----
    # 近 7 天产生过动作的去重用户（测评 / 伴学对话 / 反馈 / 情绪对话 / 待办 / 心情）。
    # 六张表用 UNION 一次算完，不再逐表发 6 条 `_users_of`。
    parts = []
    for model, col in ((Feedback, Feedback.created_at),
                       (ChatSession, ChatSession.created_at),
                       (Todo, Todo.created_at),
                       (Mood, Mood.created_at),
                       (PlanChat, PlanChat.updated_at)):
        q = select(model.user_id.label("uid")).where(col >= since7)
        if admin_ids:
            q = q.where(~model.user_id.in_(admin_ids))
        parts.append(q)
    sub = union_all(*parts).subquery()
    active = active_assess | {
        int(uid) for (uid,) in
        db.execute(select(func.distinct(sub.c.uid))).all() if uid
    }

    return {
        "generatedAt": iso_utc(now),
        "users": {
            "total": users_total,
            "new7d": users_new7,
            "active7d": len(active),
            "withCourses": course_users,
        },
        "courses": {
            "total": course_total,
            "users": course_users,
        },
        "plans": {
            "chats": plans_total,
            "users": plans_users,
            "updated7d": plans_updated7,
        },
        "emotion": {
            "assessments": assess_total,
            "users": assess_users,
            "chats": chats_total,
            "avgDepression30d": avg(dep),
            "avgAnxiety30d": avg(anx),
            # 近 30 天**有抑郁/焦虑分**的测评次数（不含 SCL-90 与趣味测评），
            # 均值和纵轴上限都按这一批算，不要把两种尺子混着一个分母
            "assessed30d": len(phq_recent),
            "maxScore": emo_max,
            "byScale": by_scale,
        },
        "moods": {
            "total": moods_total,
            "users": moods_users,
            "today": moods_today,
            "notes": notes_total,
        },
        "todos": {
            "total": todos_total,
            "done": todos_done,
            "placed": todos_placed,
        },
        "feedback": {
            "total": fb_total,
            "new7d": fb_new7,
            "replied": fb_replied,
            "pending": max(0, fb_total - fb_replied),
            "byKind": by_kind,
        },
        "lostfound": {
            "total": lf_total,
            "pending": lf_pending,
            "onBoard": lf_approved_open,
            "closed": lf_approved_closed,
            "lost": lf_lost,
            "found": lf_found,
            "claims": claim_total,
            "claimsPending": claim_pending,
        },
        "daily": daily,
    }


@router.get("/feedback", response_model=list[FeedbackOut])
def list_feedback(limit: int = Query(50, ge=1, le=200),
                  offset: int = Query(0, ge=0),
                  only: str = Query("", pattern="^(|pending|replied)$"),
                  db: Session = Depends(get_db)):
    """反馈列表（最近的在前），带提交人和回复。

    `only=pending` 是管理员最常用的视图：只看待回复的。
    为什么不在前端过滤：前端过滤要先拉全量，反馈一多就是几百条，
    而「待回复」恰好是索引能直接筛掉的。
    """
    q = db.query(Feedback, User.username).outerjoin(User, User.id == Feedback.user_id)
    if only == "pending":
        q = q.filter((Feedback.reply == "") | (Feedback.reply.is_(None)))
    elif only == "replied":
        q = q.filter(Feedback.reply != "", Feedback.reply.isnot(None))
    rows = (q.order_by(Feedback.created_at.desc(), Feedback.id.desc())
             .offset(offset).limit(limit).all())
    return [feedback_to_out(row, uname or "") for row, uname in rows]


@router.patch("/feedback/{fid}", response_model=FeedbackOut)
def reply_feedback(fid: int, data: FeedbackReplyIn,
                   admin: User = Depends(get_admin_user),
                   db: Session = Depends(get_db)):
    """回复一条反馈；传空串 = 撤回回复。

    回复存进反馈本身，**不另建 messages 表**：一来一回在这里是常态之外的
      少数情况（要追问就再提一条），为它建会话表只会让「有没有回复」
      这个最简单的判断变成一次 join。
    `replied_by` 记的是管理员 id：出问题时能查到是谁回的，
      但页面上不显示（对用户没有意义）。
    """
    row = db.get(Feedback, int(fid))       # Query.get 在 2.1 会移除
    if not row:
        raise HTTPException(status_code=404, detail="这条反馈不存在，可能已被删除")

    txt = (data.reply or "").strip()
    if len(txt) > REPLY_MAX:
        raise HTTPException(status_code=400, detail=f"回复最多 {REPLY_MAX} 字")

    if txt:
        row.reply = txt
        row.replied_at = datetime.utcnow()
        row.replied_by = int(admin.id)
    else:
        # 撤回：把三处一起清掉，否则会留下「没有回复内容但有回复时间」的脏数据
        row.reply = ""
        row.replied_at = None
        row.replied_by = None
    db.commit()
    db.refresh(row)

    uname = ""
    if row.user_id:
        u = db.get(User, int(row.user_id))
        uname = (u.username if u else "")
    return feedback_to_out(row, uname)
