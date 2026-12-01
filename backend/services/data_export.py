"""数据「输出」：在**删除之前**把库数据与向量库数据导出并打印出来。

## 用户的要求

    「每次换包、用户注销账号都要把个人的或者全部的库里数据，向量库数据输出。」

这两条路径正好对应两个**范围**：

    · **换包**（检测到新的压缩包）-> 范围 = **全部**，带明细（那时一行都没删，导出就是备份）
    · **用户注销账号** -> 范围 = **个人**（只那一个人），**只留条数，不带正文** ——
      注销是用户要求删除，留一份含聊天原文的副本等于换个文件名继续存着

## 为什么必须做

**静默丢数据**是这类工具最严重的一类故障：换一份包、库被重建、账号全没，
而用户那边只表现为"登录不上"，要查很久才发现数据早就不在了。
`_reset_if_stale_package()` 默认只备份不删，正是为了避免这一点。

所以现在的原则是：**数据可以删，但不能悄悄删。**
动手之前先把「有什么、有多少」输出出来：

  1. 落一份 JSON 到 `backend/data_export/`（完整内容，可回溯）；
  2. 在服务端日志里打一份**人能读**的清单（数量 + 账号名，不用翻 JSON）。

## 两条读的人要能一眼看懂的信息

  · 换包那条会打印**涉及哪些账号** —— 因为"清掉 3 个账号"和"清掉谁"是两件事；
  · 注销那条会打印**这个人名下的全部东西**：课表 / 情绪对话 / 测评 / 向量条数。

## 三个必须遵守的约束

  1. **自己吞掉所有异常。** 这个模块是"记录"用的，绝不能因为导出失败就把
     注销 / 换包这些主流程带崩 —— 那等于用一个新故障换掉一个观测手段。
  2. **`data_export/` 必须排除在交付包之外。** 里面是真实用户数据，
     打进 zip 发出去就是隐私事故（两边排除规则：`gtest/pack_zip.py` +
     `tools/gen_structure.py`）。
  3. **不引入 async。** 换包那条路径是在 FastAPI 的 lifespan 里跑的（**已经在事件循环里**），
     那里用 `asyncio.run()` 会直接抛 "cannot be called from a running event loop"。
     所以本模块**保持同步**；需要联网的高成本项（按用户数向量条数）由调用方
     先 await 好再传进来。
"""
from __future__ import annotations

import json
import re
import logging
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

# 导出目录（backend/data_export/）。已在打包与清单两处排除，别往包里带。
EXPORT_DIR = Path(__file__).resolve().parent.parent / "data_export"

# 单次导出最多列几个账号名（免得库大了刷屏；完整名单在 JSON 里）
MAX_LISTED_USERS = 50
# 每个会话最多带几条消息进 JSON（情绪对话可能很长，避免导出文件失控）
MAX_MESSAGES_PER_SESSION = 60


def _iso_now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _plan_msgs(raw) -> list:
    """把 plan_chats.messages（JSON 字符串）解析成列表。

    导出是**删除前**的最后一次机会，所以这里绝不能因为一条脏数据就整份导出失败：
      解析不出来就当空列表，宁可在文件里少一段，也不能让注销流程卡死。
    """
    try:
        v = json.loads(raw or "[]")
        return v if isinstance(v, list) else []
    except Exception:
        return []


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _strip_content(snap: dict) -> dict:
    """去掉明细，只留「哪张表、多少条」与账号标识。

    注销路径用它：删除前的清点是为了「不能悄悄删」，而条数足以证明删了什么；
    正文（对话原文、反馈内容、联系方式）留在服务器上就成了注销没做完。
    """
    out = dict(snap)
    sq = dict(out.get("sqlite") or {})
    for k in [k for k in sq if k.endswith("_detail")]:
        sq.pop(k, None)
    out["sqlite"] = sq
    out["content_kept"] = False
    return out


def collect(user_id: int | None = None, username: str | None = None,
            vector_user_points: int | None = None,
            with_content: bool = True) -> dict:
    """把「要删的东西」清点出来。

    Args:
        user_id: 传了就只清点这一个人（注销账号的场景）；不传 = 全量（换包的场景）。
        username: 仅用于日志可读性。
        vector_user_points: **按用户**的向量条数。由调用方先 await
            `qdrant.count_user_memory()` 得到再传进来 —— 本模块不开事件循环，
            原因见文件顶部第 3 条。全量场景不传（那时用 qdrant.stats()）。
        with_content: 是否带 `*_detail` 明细（课表条目、对话原文、反馈正文…）。
            **注销传 False**：那份 JSON 会在服务器上留 30 天，而用户要的是
            「把我删掉」—— 留一份含正文的副本，等于换个文件名继续存着。
            换包路径保持 True：那时一行数据都没删，导出就是备份。

    Returns:
        可直接 `json.dumps` 的字典。**任何异常都不会抛出去**，出错时返回带
        `"error"` 键的最小结构。
    """
    scope = "user" if user_id else "all"
    snap: dict = {
        "scope": scope,
        "user_id": int(user_id) if user_id else None,
        "username": username,
        "generated_at": _iso_now(),
        # 后端方言名：报告标题按它写「SQLite（本地库）」还是「MySQL（远程库）」
        #   标题**写死** SQLite 时，切到 MySQL 后导出报告仍说「SQLite（本地库）」——
        #   拿这份清单核对「删了哪些数据」时会以为程序看错了库。
        "dialect": "sqlite",
        "sqlite": {},
        "vector": {},
    }

    try:
        from database import get_engine
        snap["dialect"] = get_engine().dialect.name
    except Exception:                             # noqa: BLE001 引擎还没建好也不影响清点
        pass

    try:
        from database import get_session_factory
        from models.orm import (User, Course, ChatSession, Assessment, TimeSlot, Todo,
                                PlanChat, Feedback, Mood, MoodNote, LostItem, LostClaim)

        db = get_session_factory()()
        try:
            if user_id:
                uid = int(user_id)
                u = db.query(User).get(uid)
                snap["sqlite"] = {
                    "users": 1 if u else 0,
                    "courses": db.query(Course).filter(Course.user_id == uid).count(),
                    "todos": db.query(Todo).filter(Todo.user_id == uid).count(),
                    "chat_sessions": db.query(ChatSession).filter(ChatSession.user_id == uid).count(),
                    "plan_chats": db.query(PlanChat).filter(PlanChat.user_id == uid).count(),
                    "assessments": db.query(Assessment).filter(Assessment.user_id == uid).count(),
                    "moods": db.query(Mood).filter(Mood.user_id == uid).count(),
                    "mood_notes": db.query(MoodNote).filter(MoodNote.user_id == uid).count(),
                    "feedback": db.query(Feedback).filter(Feedback.user_id == uid).count(),
                    # 失物招领：发过的启事也属于个人内容，注销一并输出
                    "lost_items": db.query(LostItem).filter(LostItem.user_id == uid).count(),
                    # 认领申请单：申请人填的线索和自己的联系方式
                    #   都在这张表里，是**用户自己写的内容**。清点漏掉这张表时，
                    #   注销时它仍会被删（user_purge 自动发现带 user_id 的表），
                    #   但导出里没有，等于「删掉了却没留档」，与本模块的原则相反。
                    "lost_claims": db.query(LostClaim).filter(LostClaim.user_id == uid).count(),
                    "user": ({"id": u.id, "username": u.username, "nickname": u.nickname,
                              "created_at": str(u.created_at)} if u else None),
                    # 明细：这是"个人的库里数据"的主体，注销后就没了，所以留全
                    "courses_detail": [
                        {"date": c.date, "type": c.type, "start": c.start_time, "end": c.end_time,
                         "name": c.name, "teacher": c.teacher, "location": c.location,
                         "building": c.building, "weeks": c.weeks}
                        for c in db.query(Course).filter(Course.user_id == uid).all()
                    ],
                    "assessments_detail": [
                        {"created_at": str(a.created_at), "result": a.result}
                        for a in db.query(Assessment).filter(Assessment.user_id == uid).all()
                    ],
                    # 心情日历：一天一个标签，是用户自己点的，注销一并输出
                    "moods_detail": [
                        {"day": m.day, "mood": m.mood}
                        for m in db.query(Mood).filter(Mood.user_id == uid)
                                   .order_by(Mood.day.asc()).all()
                    ],
                    # 心情记录：用户自己写的字，属于个人内容，注销一并输出
                    "mood_notes_detail": [
                        {"day": n.day, "text": n.text,
                         "updated_at": str(n.updated_at) if n.updated_at else ""}
                        for n in db.query(MoodNote).filter(MoodNote.user_id == uid)
                                   .order_by(MoodNote.day.asc()).all()
                    ],
                    "todos_detail": [
                        {"title": t.title, "note": t.note or "",
                         "due_date": t.due_date or "", "done": bool(t.done),
                         "done_at": str(t.done_at) if t.done_at else "",
                         "source": t.source or "user",
                         "placed": bool(t.course_id),
                         "created_at": str(t.created_at)}
                        for t in db.query(Todo).filter(Todo.user_id == uid).all()
                    ],
                    "chat_sessions_detail": [
                        {"created_at": str(s.created_at),
                         "message_count": len(s.messages or []),
                         "messages": (s.messages or [])[-MAX_MESSAGES_PER_SESSION:]}
                        for s in db.query(ChatSession).filter(ChatSession.user_id == uid).all()
                    ],
                    # 意见反馈：正文里可能有学号/宿舍号，属于个人内容，注销一并输出
                    "feedback_detail": [
                        {"created_at": str(f.created_at), "kind": f.kind or "other",
                         "content": f.content or "", "contact": f.contact or "",
                         "reply": f.reply or "",
                         "replied_at": str(f.replied_at) if f.replied_at else ""}
                        for f in db.query(Feedback).filter(Feedback.user_id == uid).all()
                    ],
                    # 失物招领：标题/地点/联系方式都是自己写的，注销一并输出
                    "lost_items_detail": [
                        {"created_at": str(x.created_at), "kind": x.kind or "lost",
                         "title": x.title or "", "detail": x.detail or "",
                         "place": x.place or "", "contact": x.contact or "",
                         "status": x.status or "open",
                         "review_status": x.review_status or "pending",
                         "images": x.images or "[]"}
                        for x in db.query(LostItem).filter(LostItem.user_id == uid).all()
                    ],
                    # 系统发起的认领申请。只导出**自己申请的**：
                    # 别人对系统启事的申请里是**对方的**联系方式，不该出现在系统的导出里
                    # （那属于对方的数据，管理员另有入口查看）。
                    "lost_claims_detail": [
                        {"created_at": str(k.created_at), "item_id": k.item_id,
                         "message": k.message or "", "contact": k.contact or "",
                         "status": k.status or "applied",
                         "handled_at": str(k.handled_at) if k.handled_at else ""}
                        for k in db.query(LostClaim).filter(LostClaim.user_id == uid).all()
                    ],
                    # 学业规划的对话（一人一条快照）。和个人课表一样，注销就没了，所以留全。
                    "plan_chat_detail": [
                        {"updated_at": str(p.updated_at),
                         "message_count": len(_plan_msgs(p.messages)),
                         "messages": _plan_msgs(p.messages)}
                        for p in db.query(PlanChat).filter(PlanChat.user_id == uid).all()
                    ],
                }
            else:
                users = db.query(User).order_by(User.id).all()
                snap["sqlite"] = {
                    "users": len(users),
                    "courses": db.query(Course).count(),
                    "todos": db.query(Todo).count(),
                    "chat_sessions": db.query(ChatSession).count(),
                    "plan_chats": db.query(PlanChat).count(),
                    "assessments": db.query(Assessment).count(),
                    "moods": db.query(Mood).count(),
                    "mood_notes": db.query(MoodNote).count(),
                    "feedback": db.query(Feedback).count(),
                    "lost_items": db.query(LostItem).count(),
                    "lost_claims": db.query(LostClaim).count(),
                    "time_slots": db.query(TimeSlot).count(),
                    "usernames": [u.username for u in users[:MAX_LISTED_USERS]],
                    "usernames_truncated": max(0, len(users) - MAX_LISTED_USERS),
                }
        finally:
            db.close()
    except Exception as e:                       # noqa: BLE001
        logger.warning("清点 SQLite 数据失败：%s: %s", type(e).__name__, e)
        snap["sqlite"] = {"error": f"{type(e).__name__}: {e}"}

    try:
        from services import qdrant as memory

        v = memory.stats()
        if user_id:
            v["user_points"] = vector_user_points
        snap["vector"] = v
    except Exception as e:                       # noqa: BLE001
        logger.warning("清点向量库数据失败：%s: %s", type(e).__name__, e)
        snap["vector"] = {"error": f"{type(e).__name__}: {e}"}

    if not with_content:
        snap = _strip_content(snap)
    return snap


def emit(snapshot: dict, reason: str) -> dict:
    """把清点结果**输出**：写 JSON 文件 + 打一份人能读的日志。

    Args:
        snapshot: `collect()` 的返回值。
        reason: 人话原因，如「检测到新压缩包」「用户主动注销账号」。

    Returns:
        {"json": 文件路径或 None, "log": 日志文本}
    """
    scope = snapshot.get("scope")
    scope_cn = "全部" if scope == "all" else f"个人（{snapshot.get('username') or snapshot.get('user_id')}）"
    lines = [
        "",
        "=" * 62,
        f"[数据输出] 范围：{scope_cn}    原因：{reason}",
        f"           时间：{snapshot.get('generated_at')}",
    ]

    s = snapshot.get("sqlite") or {}
    _is_mysql = (snapshot.get("dialect") or "sqlite") == "mysql"
    lines.append(f"  ── {'MySQL（远程库）' if _is_mysql else 'SQLite（本地库）'}──")
    if "error" in s:
        lines.append(f"     ！清点失败：{s['error']}")
    else:
        pairs = [(k, v) for k, v in s.items() if isinstance(v, int)]
        lines.append("     " + "  ".join(f"{k}={v}" for k, v in pairs))
        if snapshot.get("user_id"):
            u = s.get("user") or {}
            if u:
                lines.append(f"     账号：{u.get('username')}（昵称 {u.get('nickname')}，建于 {u.get('created_at')}）")
            for key, label in (("courses_detail", "时间表"), ("todos_detail", "待办"),
                               ("assessments_detail", "测评"),
                               ("moods_detail", "心情记录"),
                               ("chat_sessions_detail", "情绪对话"),
                               ("plan_chat_detail", "伴学对话"),
                               ("lost_claims_detail", "认领申请"),
                               ("feedback_detail", "意见反馈")):
                items = s.get(key) or []
                if label in ("情绪对话", "伴学对话"):
                    lines.append(f"     {label}：{len(items)} 个会话，共 "
                                 f"{sum(i.get('message_count', 0) for i in items)} 条消息")
                elif items:
                    lines.append(f"     {label}：{len(items)} 条")
        else:
            names = s.get("usernames") or []
            if names:
                more = s.get("usernames_truncated") or 0
                lines.append(f"     涉及账号：{'、'.join(names)}" + (f" …另 {more} 个" if more else ""))

    v = snapshot.get("vector") or {}
    lines.append("  ── 向量库（Qdrant，情绪长期记忆）──")
    if "error" in v:
        lines.append(f"     ！清点失败：{v['error']}")
    else:
        lines.append(f"     已配置：{'是' if v.get('configured') else '否'}"
                     f"   可连通：{'是' if v.get('reachable') else '否'}"
                     f"   总向量数：{v.get('points', 0)}")
        if snapshot.get("user_id"):
            up = v.get("user_points")
            lines.append(f"     该用户向量数：{'未知（查询失败）' if up is None else up}")

    # 落盘。失败只降级成"日志里没有文件路径"，不影响主流程。
    path = None
    try:
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        # 用户名只校验了长度，可以含 / \ ..：
        #   直接拼文件名时 write_text 会抛错，而异常被下面吞掉 ——
        #   这个人的数据被删了却没有留档，违反本模块「不能悄悄删」的原则。
        #   统一白名单化；同时去掉首尾的点，避免出现 `user-..` 这种怪名字。
        if snapshot.get("user_id"):
            _raw = str(snapshot.get("username") or snapshot.get("user_id"))
            _safe = re.sub(r"[^0-9A-Za-z_.-]", "_", _raw).strip(". ") or str(snapshot["user_id"])
            slug = "user-%s" % _safe
        else:
            slug = "all"
        f = EXPORT_DIR / f"{_stamp()}-{slug}.json"
        f.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        path = str(f)
        # 注销那份只含条数：标题写「完整清单」会让人以为正文也在里面
        bare = snapshot.get("content_kept") is False
        lines.append("  ── 清单已落盘（只含条数，不含正文）──" if bare else "  ── 完整清单已落盘 ──")
        lines.append(f"     {path}")
        lines.append("     【注意】该目录不进交付包（里面是真实用户数据）。")
    except Exception as e:                       # noqa: BLE001
        logger.warning("写导出文件失败：%s: %s", type(e).__name__, e)
        lines.append("  ── 完整清单落盘失败（不影响主流程，上面的统计仍然有效）──")

    lines.append("=" * 62)
    text = "\n".join(lines)
    # 直接 print 而不是只走 logger：这是给**看启动窗口 / 沙箱日志**的人看的，
    # 而那些场景里 uvicorn 未必把 root logger 输出到同一个地方（见 main.py 顶部说明）。
    print(text, flush=True)
    logger.info("[数据输出] 范围=%s 原因=%s 清单=%s", scope, reason, path)
    return {"json": path, "log": text}


def audit_all(reason: str) -> dict:
    """全量输出（**换包**路径用）。"""
    return emit(collect(), reason)


def audit_user(snapshot_user_id: int, username: str | None = None,
               vector_user_points: int | None = None, reason: str = "用户主动注销账号",
               with_content: bool = True) -> dict:
    """个人输出（**注销账号**路径用）。

    `with_content=False` 只留「哪张表、多少条」和账号标识：这份 JSON 会在服务器上
    留 30 天，而注销的用户要的是「把我删掉」——正文不能跟着留下来。
    """
    return emit(collect(user_id=snapshot_user_id, username=username,
                        vector_user_points=vector_user_points,
                        with_content=with_content), reason)


def purge_expired(days: int | None = None) -> int:
    """删掉过期的导出文件（默认保留 30 天），返回删除个数。

    注销前导出的 JSON 里是**这个人的完整对话与课表**，属于短期审计材料；
    无限期堆在服务器上等于换个文件名继续留着已注销用户的隐私。
    """
    import time
    from config import settings

    keep = int(getattr(settings, "EXPORT_RETENTION_DAYS", 30) or 0)
    if days is not None:
        keep = int(days)
    if keep <= 0:
        return 0
    cutoff = time.time() - keep * 86400
    removed = 0
    try:
        for f in EXPORT_DIR.glob("*.json"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
                    removed += 1
            except OSError:
                continue
    except Exception as e:                       # noqa: BLE001
        logger.warning("清理过期导出文件失败：%s: %s", type(e).__name__, e)
        return 0
    if removed:
        logger.info("已清理 %s 个过期导出文件（保留 %s 天）。", removed, keep)
    return removed
