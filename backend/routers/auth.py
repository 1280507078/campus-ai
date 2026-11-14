"""登录 / 注册 / 账号设置。鉴权依赖 get_current_user 供其它路由复用。"""
import hashlib
import hmac
import logging
import os
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import or_
from sqlalchemy.orm import Session
from datetime import datetime, timedelta
import jwt

from database import get_db
from models.orm import User
from models.schemas import (UserCreate, UserLogin, Token,
                            ProfileUpdate, PasswordChange, AccountDelete,
                            ScanCreateOut, ScanStatusOut, ScanConfirmIn)
from config import settings

logger = logging.getLogger(__name__)

router = APIRouter()
ALG = "HS256"

# 口令存储：PBKDF2-HMAC-SHA256 + 每人一个随机盐。
#
# 为什么不能存明文：库文件会被导出、备份、拷进压缩包；明文口令等于
# 「谁拿到 db 谁就拿到所有人的密码」—— 而人普遍复用密码，泄露的就不只是
# 这个站。哈希用标准库，不引入 passlib/bcrypt 依赖，解压即跑的性质不变。
_PWD_ALGO = "pbkdf2_sha256"
_PWD_ITER = 120_000
_SALT_BYTES = 16


def hash_pwd(p: str) -> str:
    """把口令转成 `算法$轮数$盐$摘要`。每次调用盐都不同。"""
    salt = os.urandom(_SALT_BYTES).hex()
    dk = hashlib.pbkdf2_hmac("sha256", str(p).encode("utf-8"), salt.encode(), _PWD_ITER)
    return f"{_PWD_ALGO}${_PWD_ITER}${salt}${dk.hex()}"


def verify_pwd(stored: str, p: str) -> bool:
    """校验口令。兼容**既有数据库中的明文记录**，登录成功后再由 `needs_rehash` 升级。

    线上已有账号：若只接受哈希格式，既有账号将无法登录。
    兼容分支只在「存的不是已知哈希格式」时走，升级一次后就不再命中。
    """
    stored = str(stored or "")
    if not stored:
        return False
    if not stored.startswith(_PWD_ALGO + "$"):
        # 老数据：明文比对。用 compare_digest 是为了不让响应时间随前缀匹配长度变化。
        return hmac.compare_digest(stored.encode("utf-8"), str(p).encode("utf-8"))
    try:
        _algo, iter_s, salt, dk_hex = stored.split("$", 3)
        dk = hashlib.pbkdf2_hmac("sha256", str(p).encode("utf-8"),
                                 salt.encode(), int(iter_s))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk.hex(), dk_hex)


def needs_rehash(stored: str) -> bool:
    """这条记录要不要在本次登录后重算（老明文 / 轮数偏低）。"""
    s = str(stored or "")
    if not s.startswith(_PWD_ALGO + "$"):
        return True
    try:
        return int(s.split("$", 2)[1]) < _PWD_ITER
    except (IndexError, ValueError):
        return True


def create_token(uid: int) -> str:
    exp = datetime.utcnow() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    return jwt.encode({"sub": str(uid), "exp": exp}, settings.SECRET_KEY, algorithm=ALG)


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    """
    校验登录态，取当前用户。

    ★ 为什么不用标准的 `Authorization` 头读 token
    ------------------------------------------------------------------------------
    公网部署之后，**托管平台的网关会改写 / 注入 `Authorization` 头**。证据
    （在同一台机器上用 curl 打线上域名）：

      · 客户端**什么都不发** → 后端收到的却不是空 → 走到「解不开 token」分支；
      · 客户端发 `Authorization: Basic abcdef` → 后端照样走到「解不开」分支，
        而按这里的代码，Basic 开头本该落到「你还没有登录」。
      两件事都说明：客户端发的那一版头**根本没到**，后端拿到的是网关塞进来的
      另一个值（响应头里 `Server: CloudStudio Gateway` 就是它）。

    后果不是"偶尔失败"，而是**所有需要登录的接口一律 401**：前端 `api()` 见 401
    就清掉 token、弹「登录状态已过期」、跳回登录页；用户重新登录，token 是新的、
    密码也对，下一次请求还是 401 —— 于是**永远登不进去**（问题记录：
    「一直登录不了」就是这个）。而且它只在部署环境出现，本机怎么测都正常。

    解法：另起一个网关不会去碰的自定义头 `X-Campus-Token`，并**优先**读它；
    `Authorization` 降级为回退 —— 本机 / 局域网 / 其它客户端仍然照旧能用，
    老路径一个字没砍。前端 `api()` 两个头都发，哪条通都能认证。
    """
    token = _token_from_request(request)
    if not token:
        raise HTTPException(status_code=401, detail="你还没有登录，请先登录后再操作")
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[ALG])
        uid = int(payload["sub"])
    except Exception:
        raise HTTPException(status_code=401, detail="登录状态已过期，请退出后重新登录")
    user = db.query(User).get(uid)
    if not user:
        # ★ 账号被注销（或整个库被重置）时，token 本身没过期，但人已经不在了。
        #   必须与「token 过期」区分开：前端要明确告诉用户「账号已注销，数据已删除」，
        #   而不是笼统的「登录已过期」—— 后者会让人反复重登，以为系统坏了。
        #   用响应头带一个机器可读的原因，前端据它决定文案（common.js::api）。
        raise HTTPException(
            status_code=401,
            detail="账号已注销或不存在，请重新登录或注册",
            headers={"X-Auth-Reason": "account_deleted"},
        )
    return user


def get_admin_user(user: User = Depends(get_current_user)) -> User:
    """管理员依赖：在 `get_current_user` 之上再加一道「是不是管理员」。

    ★ 为什么**返回 403 而不是 404**（「假装这个接口不存在」）：
      403 能让真正的前端分清「没登录（401）」「登录了但不是管理员（403）」，
      admin.js 据此显示不同的提示；404 会让人误判为路径错误，耗费排查时间。

    ★ 为什么读 `is_admin` 时要 `bool(...)` 而不是直接 `if not user.is_admin`：
      补列后历史行的值可能是 NULL（`ALTER TABLE ADD COLUMN` 带 DEFAULT
      在 SQLite 上对已存在行生效，但 MySQL/PG 的语义不完全一样），
      `None` 在布尔上下文中为假，行为正确；显式转换可使判断依据明确。
    """
    if not bool(getattr(user, "is_admin", False)):
        raise HTTPException(status_code=403, detail="这个页面需要管理员账号")
    return user


# 读取 token 的请求头，**顺序即优先级**。见上面 get_current_user 的说明。
TOKEN_HEADER_PRIMARY = "x-campus-token"


def _token_from_request(request: Request) -> str:
    """从请求里取出 token：自定义头优先，标准 Authorization 回退。取不到返回 ""。"""
    v = (request.headers.get(TOKEN_HEADER_PRIMARY) or "").strip()
    if v:
        return v
    auth = (request.headers.get("authorization") or "").strip()
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    return ""


def display_name_taken(db: Session, name: str, exclude_uid: int | None = None) -> bool:
    """显示名是否已被占用。

    全站显示名唯一：一个名字要么是某人的用户名、要么是某人的昵称，不能撞车。
    检查时同时比对 username 与 nickname 两列，`exclude_uid` 用于「改自己昵称」时排除自己。
    """
    q = db.query(User).filter(or_(User.username == name, User.nickname == name))
    if exclude_uid is not None:
        q = q.filter(User.id != exclude_uid)
    return db.query(q.exists()).scalar()


@router.post("/register", response_model=Token)
def register(data: UserCreate, db: Session = Depends(get_db)):
    if display_name_taken(db, data.username):
        raise HTTPException(status_code=400, detail="该用户名已被注册，换一个试试吧")
    # 昵称默认等于用户名（注册页不单独填昵称）
    nickname = (data.nickname or "").strip() or data.username
    if nickname != data.username and display_name_taken(db, nickname):
        raise HTTPException(status_code=400, detail="该昵称已被占用，换一个试试吧")
    user = User(
        username=data.username,
        hashed_password=hash_pwd(data.password),
        nickname=nickname,
        # ★ 随机隔离键：向量记忆按它检索/删除，不再依赖会被复用的 users.id。
        memory_scope=uuid.uuid4().hex,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    # ★ 防御性清理：users.id 没有 AUTOINCREMENT，新注册可能**复用**已注销用户的 id。
    #   若上一位持有者注销时云端清理失败（网络抖动等），这里不补一刀，
    #   新账号第一次情绪对话就会检索到别人的隐私记忆。
    #   本账号此刻还没有写过任何向量；memory_scope 是新的，所以清理
    #   只会命中的是「历史残留」，不会误删本账号的数据。
    try:
        from services import qdrant as memory
        if memory.is_configured():
            memory.delete_user_memory_sync(int(user.id), scope=user.memory_scope)
    except Exception as e:                       # noqa: BLE001
        logger.warning("注册时防御性清理旧向量失败（不影响注册）：%s: %s", type(e).__name__, e)

    return Token(access_token=create_token(user.id))


def _ensure_memory_scope(user: User, db: Session) -> str:
    """确保账号有随机记忆隔离键，并返回它。

    老库补列后 `memory_scope` 是空串；空键会让情绪记忆 fail-closed（查不到、
    也写不进），所以登录时补一次。正常账号直接返回，不写库。
    """
    scope = (getattr(user, "memory_scope", "") or "").strip()
    if scope:
        return scope
    user.memory_scope = uuid.uuid4().hex
    db.commit()
    return user.memory_scope


@router.post("/login", response_model=Token)
def login(data: UserLogin, db: Session = Depends(get_db)):
    # 登录闸：同一个用户名每分钟最多试 10 次。
    # 为什么要限：PBKDF2 只是让离线爆破变慢，**在线**猜密码它挡不住 ——
    # 一个脚本换着密码打同一个账号，服务端照样每次都认真算一遍。
    # 按用户名（而不是 IP）计数：同一间机房 NAT 出去是一个 IP，
    # 按 IP 限会把正常同学一起拦掉，而攻击者换个代理就绕开了。
    from services.rate_limit import allow as _rate_allow
    if not _rate_allow(f"login:{str(data.username or '').strip().lower()}",
                       limit=10, window_sec=60):
        raise HTTPException(
            status_code=429,
            detail="密码试得有点多，等一分钟再试。忘记密码可以先用扫码登录。",
        )

    user = db.query(User).filter(User.username == data.username).first()
    if not user or not verify_pwd(user.hashed_password, data.password):
        raise HTTPException(status_code=401, detail="用户名或密码不正确，请重新输入")
    # 旧库（明文 / 轮数较低）在登录成功后**同时升级**哈希，用户无感知。
    # 该逻辑置于登录流程而非启动迁移：仅本人输入口令时才能取得明文，
    # 启动阶段不具备该条件；明文存量因此随用户登录逐步减少。
    if needs_rehash(user.hashed_password):
        user.hashed_password = hash_pwd(data.password)
        db.commit()
    # 老账号可能还没有隔离键（补列后为空）—— 登录时补上，否则情绪记忆查不到。
    _ensure_memory_scope(user, db)
    return Token(access_token=create_token(user.id))


@router.get("/me")
def me(user: User = Depends(get_current_user)):
    # is_admin 一定要带上：前端「我的」页据此决定要不要显示「管理后台」入口。
    # 这只是**显示开关**，真正的权限在后端 get_admin_user —— 前端改 localStorage
    # 顶多让按钮出现，进 admin.html 后请求 /api/admin/* 仍然是 403。
    #
    # guide_seen：这个账号是否看过首次引导。只看 localStorage 的话，
    # 换手机 / 清缓存后同一个账号会被当成新用户再弹一遍 —— 以服务端为准。
    return {"id": user.id, "username": user.username, "nickname": user.nickname,
            "is_admin": bool(getattr(user, "is_admin", False)),
            "guide_seen": getattr(user, "guide_seen_at", None) is not None}


@router.post("/guide-seen")
def mark_guide_seen(user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    """记下「这个账号看过首次引导」—— 跨设备只弹一次的权威口径。

    前端在引导关闭（完成 / 跳过 / Esc）时调用。重复调用幂等：
    已经有时间戳就不再改，避免每次重看都把时间刷新。
    """
    if getattr(user, "guide_seen_at", None) is None:
        user.guide_seen_at = datetime.utcnow()
        db.commit()
    return {"ok": True, "guide_seen": True}


# ---------------- 账号设置：改昵称 / 改密码 / 注销 ----------------

@router.patch("/profile")
def update_profile(data: ProfileUpdate, user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    """改昵称。用户名不可改；昵称要与其他人的用户名/昵称都不重复。"""
    nick = data.nickname.strip()
    if len(nick) < 2:
        raise HTTPException(status_code=400, detail="昵称至少 2 个字符")

    # 昵称和当前一致 → 视为成功，避免用户点一下报错
    if nick == user.nickname:
        return {"ok": True, "nickname": nick, "unchanged": True}

    if display_name_taken(db, nick, exclude_uid=user.id):
        raise HTTPException(status_code=400, detail="该昵称已被占用，换一个试试吧")

    user.nickname = nick
    db.commit()
    db.refresh(user)
    return {"ok": True, "nickname": user.nickname}


@router.post("/password")
def change_password(data: PasswordChange, user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    """改密码：先验旧密码，再写新密码。"""
    if not verify_pwd(user.hashed_password, data.old_password):
        raise HTTPException(status_code=400, detail="原密码不正确，请重新输入")
    if data.new_password == data.old_password:
        raise HTTPException(status_code=400, detail="新密码不能和原密码相同")

    user.hashed_password = hash_pwd(data.new_password)
    db.commit()
    return {"ok": True}


@router.delete("/account")
async def delete_account(data: AccountDelete, user: User = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    """注销账号：输入密码确认后，删除账号及其**全部**数据，不可恢复。

    要清的东西（漏一个都会出隐私事故）：
      1. SQLite：**所有**带 user_id 的表（课表 / 对话 / 测评 / 反馈 / 以后新增的），
         以及 users 行本身 —— 清单由 `services/user_purge` 按 ORM 自动发现；
      2. Qdrant：该用户的全部向量记忆（按 memory_scope + user_id 两把过滤器删）。

    ⚠️ 第 2 条**不能省**：users.id 没有 AUTOINCREMENT，注销后 id 会被下一个
    注册的用户复用；向量记忆靠 payload.memory_scope 关联，不删就会让新用户
    检索到前一个人的隐私记录（如含学号的历史对话）。
    ⚠️ 取 user.id / memory_scope 必须在清除**之前** —— 删了就取不到了。
    ⚠️ 清除失败（向量删不掉 / 某表仍有残留）直接 503 中止，SQLite 一行不动。
    """
    if not verify_pwd(user.hashed_password, data.password):
        raise HTTPException(status_code=400, detail="密码不正确，无法注销账号")

    # ★ 管理员不能注销（最后一个管理员时）。
    #   两个原因，任一都足够：
    #     ① 管理员是数据大屏与反馈处理的**唯一入口**，删掉就没人能管后台；
    #     ② 启动时 seed_admin 会按配置里的 ADMIN_USERNAME / ADMIN_PASSWORD
    #        把不存在的管理员**重新建出来** —— 所谓注销只是暂时消失，
    #        重启后又回来（还带着配置里的口令）。让用户以为删干净了，比拒绝更糟。
    #   将来真有多名管理员时，允许「还有别的管理员」的情况下注销自己。
    if bool(getattr(user, "is_admin", False)):
        others = db.query(User).filter(User.is_admin.is_(True),
                                       User.id != user.id).count()
        if others == 0:
            raise HTTPException(
                status_code=403,
                detail="管理员账号不能注销：它是数据大屏和反馈处理的唯一入口。"
                       "要退出请用「退出登录」；确需更换管理员，"
                       "请改 .env 里的 ADMIN_USERNAME 并用新账号重启。",
            )

    uid = int(user.id)          # 先留存，后面 db.delete 之后就取不到了
    mem_scope = (user.memory_scope or "").strip()   # 隔离键同理，先留存

    # --- 0) ★ 先把这个人的数据**输出**出来，再动手删---
    #    范围 = 「个人」：SQLite 的课表 / 情绪对话原文 / 测评 + 向量库条数，
    #    打印一份人能读的清单，并落一份 JSON 到 backend/data_export/。
    #    ⚠️ 顺序很重要 —— 必须在 db.delete 之前，删完就什么都读不到了。
    #    ⚠️ 向量条数先 await 出来再交给同步的导出模块：data_export **不开事件循环**
    #       （它同时被 lifespan 里的换包流程调用，那里已经在循环里了，见其文件头）。
    #    ⚠️ 整体 try 住：导出失败不能让用户注销不掉。
    vec_points = None          # 向量条数（拿不到就按 0 报；下面的报告要用）
    try:
        from services import data_export
        # ⚠️ 必须在这里**自己导入** qdrant：本函数下面的「清向量」块里才写了
        #    `from services import qdrant as memory`，那是一个**函数内局部名**，
        #    在这段代码的位置上还不存在 —— 直接用 `memory` 会抛
        #    `UnboundLocalError: cannot access local variable 'memory'`；
        #    该异常会被下面的 try 吞掉，表现为"注销成功但没有任何输出"。
        from services import qdrant as memory_svc
        vec_points = await memory_svc.count_user_memory(uid, scope=mem_scope)
        data_export.audit_user(uid, username=user.username,
                               vector_user_points=vec_points,
                               reason="用户主动注销账号")
    except Exception as e:                       # noqa: BLE001
        logger.warning("注销前的数据输出失败（不影响注销）：%s: %s", type(e).__name__, e)

    # --- 1) 全量清除：向量记忆 + 所有带 user_id 的表 + users 行 ---
    # ★ 表清单由 services/user_purge 按 ORM 自动发现（新增表不用改这里），
    #   删完逐表复核；任何一张表还有残留就整体回滚，绝不留「孤儿数据」。
    # ★ 向量删不掉同样中止：此时 SQLite 一行没动，账号还在，用户稍后可重试。
    #   反过来先删 SQLite 就糟了 —— users.id 会被下一个人复用，而向量还挂着它。
    from services import qdrant as memory
    from services.user_purge import PurgeIncomplete, purge_account

    vector_purge = None
    if memory.is_configured():
        def vector_purge(uid_, scope_):
            return memory.delete_user_memory_sync(uid_, scope=scope_)

    try:
        report = purge_account(db, user, vector_purge=vector_purge)
    except PurgeIncomplete as e:
        logger.warning("注销中止：uid=%s 仍有残留 %s", uid, e.left)
        raise HTTPException(
            status_code=503,
            detail="账号数据清理未完成，账号暂时没有注销。请稍后重试；多次失败请联系管理员处理。",
        )
    logger.info("注销完成：uid=%s 各表删除 %s", uid, report["deleted"])
    # ★ 把「到底删了什么」一并回给前端：结果页要逐条打勾，而不是先画四个 ✓ 再说。
    #   条数是删除前统计的真实行数（0 就如实报 0，UI 显示「无数据」）。
    return {
        "ok": True,
        "deleted": report["deleted"],
        "vectors": int(vec_points or 0),
    }


# ---------------- 扫码登录（演示级：链路完整，见 services/scan_login.py） ----------------

@router.post("/scan/create", response_model=ScanCreateOut)
def scan_create():
    """① 电脑端：申请一张扫码票据，前端把它编码成二维码显示。

    这是**公开接口**（还没登录的人才能扫码登录），所以不带鉴权。
    返回的 ticket 里没有任何用户信息，即便被别人看到也无法据此登录
    —— 必须手机端已登录并确认，电脑端才能换到 token。
    """
    from services import scan_login

    info = scan_login.create_ticket()
    return ScanCreateOut(ticket=info["ticket"], expires_in=info["expires_in"])


@router.get("/scan/status", response_model=ScanStatusOut)
def scan_status(ticket: str):
    """② 电脑端：轮询票据状态（pending / scanned / confirmed / expired）。

    ⚠️ 这个接口**不签发 token**，只汇报状态。真正的登录态由
    `/scan/consume` 领取 —— 这样即使有人拿到票号反复查状态，
    也拿不到任何人的登录凭证。
    """
    from services import scan_login

    st = scan_login.peek_status(ticket)
    if st is None:
        # 票据不存在或已过期，统一回 expired（不区分，避免泄露票号是否合法）
        return ScanStatusOut(status="expired", expires_in=0)
    return ScanStatusOut(status=st["status"], expires_in=st["expires_in"],
                         scanned=st["status"] in ("scanned", "confirmed"))


@router.post("/scan/consume", response_model=Token)
def scan_consume(ticket: str, db: Session = Depends(get_db)):
    """③ 电脑端：票据已确认 → **一次性领取**登录 token。

    票据在这里被销毁（见 scan_login.consume_ticket），同一张票换不了第二次。
    另外这里会再查一次用户是否还存在 —— 手机上确认完之后、电脑端来领取之前
    这段时间里账号被注销了，就不该再发出 token。
    """
    from services import scan_login

    uid = scan_login.consume_ticket(ticket)
    if uid is None:
        raise HTTPException(status_code=400, detail="二维码已过期或尚未确认，请刷新后重试")

    user = db.query(User).get(uid)
    if not user:
        raise HTTPException(status_code=401, detail="该账号已被注销，请重新注册")
    return Token(access_token=create_token(user.id))


@router.post("/scan/confirm")
def scan_confirm(data: ScanConfirmIn, user: User = Depends(get_current_user)):
    """④ 手机端：确认用**当前登录的账号**给这张票授权。

    ⚠️ 必须已登录（Depends(get_current_user)）：
    这样「扫了别人的码」只会用你自己的账号登进电脑端，不会造成他人信息泄露；
    反过来也意味着**不要把自己的确认链接发给别人**。
    """
    from services import scan_login

    ticket = (data.ticket or "").strip()
    if not ticket:
        raise HTTPException(status_code=400, detail="缺少二维码参数")

    # 先标记已扫描（第一次调用时），再确认。两步都做，兼容手机端
    # 「打开页面就确认」和「打开页面 -> 点按钮确认」两种交互。
    scan_login.mark_scanned(ticket, user.id)
    ok = scan_login.confirm_ticket(ticket, user.id)
    if not ok:
        raise HTTPException(status_code=400, detail="二维码已过期，请在电脑上刷新后重新扫描")

    return {"ok": True, "nickname": user.nickname or user.username}


@router.get("/scan/stats")
def scan_stats():
    """票据概况：只返回数量统计，不暴露任何票据 ID。用于自检/演示讲原理。"""
    from services import scan_login

    return scan_login.stats()
