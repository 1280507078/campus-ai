"""登录 / 注册 / 账号设置。鉴权依赖 get_current_user 供其它路由复用。"""
import hashlib
import hmac
import logging
import os
import re
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from datetime import datetime, timedelta
import jwt

from database import get_db
from models.orm import User
from models.schemas import (UserCreate, UserLogin, Token,
                            ProfileUpdate, PasswordChange, AccountDelete,
                            EmailIn, EmailBindIn, ResetPasswordIn,
                            ScanCreateOut, ScanStatusOut, ScanConfirmIn)
from config import settings

logger = logging.getLogger(__name__)

router = APIRouter()
ALG = "HS256"


# ---- 口令哈希：PBKDF2-HMAC-SHA256（随机盐，12 万轮）----
_PWD_ALGO = "pbkdf2_sha256"
_PWD_ITER = 120_000
_SALT_BYTES = 16


def hash_pwd(p: str) -> str:
    """把口令转成 `算法$轮数$盐$摘要`。每次调用盐都不同。"""
    salt = os.urandom(_SALT_BYTES).hex()
    dk = hashlib.pbkdf2_hmac("sha256", str(p).encode("utf-8"), salt.encode(), _PWD_ITER)
    return f"{_PWD_ALGO}${_PWD_ITER}${salt}${dk.hex()}"


def verify_pwd(stored: str, p: str) -> bool:
    """校验口令。兼容既有库里的明文记录，登录成功后再由 needs_rehash 升级。"""
    stored = str(stored or "")
    if not stored:
        return False
    if not stored.startswith(_PWD_ALGO + "$"):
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


def create_token(uid: int, ver: int = 0) -> str:
    """签一枚登录 token。

    `ver` 是 `users.token_version`：改密码 / 重置密码时 +1，旧 token 立刻作废。
    只带 sub + exp 的话，「改密码」这个最自然的自救动作踢不掉已经拿到 token
      的人。缺省 0 兼容老调用与老账号。
    """
    exp = datetime.utcnow() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    return jwt.encode({"sub": str(uid), "ver": int(ver or 0), "exp": exp},
                      settings.SECRET_KEY, algorithm=ALG)


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    """
    校验登录态，取当前用户。

    为什么不用标准的 `Authorization` 头读 token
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
        _ver = int(payload.get("ver", 0) or 0)
    except Exception:
        raise HTTPException(status_code=401, detail="登录状态已过期，请退出后重新登录")
    user = db.query(User).get(uid)
    if not user:
        # 账号被注销（或整个库被重置）时，token 本身没过期，但人已经不在了。
        #   必须与「token 过期」区分开：前端要明确告诉用户「账号已注销，数据已删除」，
        #   而不是笼统的「登录已过期」—— 后者会让人反复重登，以为系统坏了。
        #   用响应头带一个机器可读的原因，前端据它决定文案（common.js:api）。
        raise HTTPException(
            status_code=401,
            detail="账号已注销或不存在，请重新登录或注册",
            headers={"X-Auth-Reason": "account_deleted"},
        )
    # 改过密码之后，之前签出去的 token 一律作废。
    #   放「账号不存在」之后：注销要优先报注销，不能报成"过期"，否则用户会一直重登。
    if _ver != int(getattr(user, "token_version", 0) or 0):
        raise HTTPException(status_code=401,
                            detail="密码改过了，请用新密码重新登录")
    return user


def get_admin_user(user: User = Depends(get_current_user)) -> User:
    """管理员依赖：在 `get_current_user` 之上再加一道「是不是管理员」。

    为什么**返回 403 而不是 404**（「假装这个接口不存在」）：
      403 能让真正的前端分清「没登录（401）」「登录了但不是管理员（403）」，
      admin.js 据此显示不同的提示；404 会让人以为是路径写错，白查半天。

    为什么读 `is_admin` 时要 `bool(...)` 而不是直接 `if not user.is_admin`：
      老库补列后，历史行的值可能是 NULL（`ALTER TABLE ADD COLUMN` 带 DEFAULT
      在 SQLite 上对已存在行生效，但 MySQL/PG 的语义不完全一样），
      `None` 在布尔上下文里是假，行为正确，但显式写出来省得下次有人怀疑。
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
        # 随机隔离键：向量记忆按它检索/删除，不再依赖会被复用的 users.id。
        memory_scope=uuid.uuid4().hex,
    )
    db.add(user)
    # 上面那次「先查重再插入」挡不住并发：
    #   6 个请求同时注册同一个名字，5 个走到这里，唯一索引让其中几个抛
    #   IntegrityError → 未处理 → 500。用户看到的是「服务器开小差了」，
    #   而用户只要换个名字就能注册成功 —— 这个错完全不该由用户承担。
    #   唯一索引才是最终裁决者，这里把它的拒绝翻译成与上面同一句话。
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=400, detail="该用户名已被注册，换一个试试吧")
    db.refresh(user)

    # 防御性清理：users.id 没有 AUTOINCREMENT，新注册可能**复用**已注销用户的 id。
    #   若上一位持有者注销时云端清理失败（网络抖动等），这里不补一刀，
    #   新账号第一次情绪对话就会检索到别人的隐私记忆（线上验证发生过）。
    #   本账号此刻还没有写过任何向量；memory_scope 是新的，清理只会命中的是
    #   「历史残留」，不会误删本账号的数据。
    # 计时：这一段是**同步**的，注册按钮要等它。慢的时候必须在日志里留一行，
    # 否则输入「注册要五秒」时，日志里只有一条 warning，看不出卡在清理还是别处。
    _t_clean = time.monotonic()
    try:
        from services import qdrant as memory
        if memory.is_configured():
            memory.delete_user_memory_sync(int(user.id), scope=user.memory_scope)
    except Exception as e:                       # noqa: BLE001
        logger.warning("注册时防御性清理旧向量失败（不影响注册）：%s: %s", type(e).__name__, e)
    _cost = time.monotonic() - _t_clean
    if _cost > 1.5:
        logger.info("注册 user_id=%s：记忆清理耗时 %.1fs（正常约 1.9s，超过 3s 多半在重试）",
                    user.id, _cost)

    return Token(access_token=create_token(user.id, user.token_version))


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

    # 老明文 / 低轮数：登录成功这一刻顺便升级（此后不再命中兼容分支）
    if needs_rehash(user.hashed_password):
        user.hashed_password = hash_pwd(data.password)
        db.commit()
    # 老账号可能还没有隔离键（补列后为空）—— 登录时补上，否则情绪记忆查不到。
    _ensure_memory_scope(user, db)
    return Token(access_token=create_token(user.id, user.token_version))


@router.get("/me")
def me(user: User = Depends(get_current_user)):
    # is_admin 一定要带上：前端「我的」页据此决定要不要显示「管理后台」入口。
    # 这只是**显示开关**，真正的权限在后端 get_admin_user —— 前端改 localStorage
    # 顶多让按钮出现，进 admin-data.html 后请求 /api/admin/* 仍然是 403。
    # guide_seen：这个账号是否看过首次引导。只看 localStorage 的话，
    # 换手机 / 清缓存后同一个账号会被当成新用户再弹一遍 —— 以服务端为准。
    return {"id": user.id, "username": user.username, "nickname": user.nickname,
            "is_admin": bool(getattr(user, "is_admin", False)),
            "guide_seen": getattr(user, "guide_seen_at", None) is not None,
            # 「我的」页要显示绑没绑邮箱；找回密码也靠它。
            "email": (getattr(user, "email", "") or ""),
            }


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
    """改密码：先验旧密码，再写新密码。

    限流：登录有 10 次/分钟，这里同样必须有 ——
      否则拿到一枚 token 的人可以在线慢慢猜原密码，猜中即完全接管。
      5 次 / 10 分钟，失败也计数。
    改完把 token_version +1：别的设备上还留着的旧 token 立刻失效，
      同时给当前这台发一枚新 token，别把人自己踢下线。
    """
    from services.rate_limit import allow as _rate_allow
    if not _rate_allow(f"pwd:{user.id}", limit=5, window_sec=600):
        raise HTTPException(status_code=429,
                            detail="原密码试得太多次了，10 分钟后再试")

    if not verify_pwd(user.hashed_password, data.old_password):
        raise HTTPException(status_code=400, detail="原密码不正确，请重新输入")
    if data.new_password == data.old_password:
        raise HTTPException(status_code=400, detail="新密码不能和原密码相同")

    user.hashed_password = hash_pwd(data.new_password)
    user.token_version = int(getattr(user, "token_version", 0) or 0) + 1
    db.commit()
    return {"ok": True, "access_token": create_token(user.id, user.token_version)}


# ---------------- 邮箱：绑定 + 忘记密码时收验证码 ----------------
#
# 产品口径：**没填邮箱的账号不能用验证码找回**。
# 所以「我的」页要能填邮箱；登录页的「忘记密码」只认这条邮箱。
#
# 安全口径：
#   · 验证码只发给**账号自己绑定的地址**，请求里带的邮箱必须能查到账号 ——
#     不给陌生地址发信，否则这个接口就成了免费的群发通道；
#   · 每个邮箱 1 次/分钟、10 次/天，每个 IP 10 次/小时（都是内存限流）；
#   · 库里只存哈希，错 5 次作废（见 services/email_code.py）；
#   · 发不出去时如实报错，不假装"已发送"。

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)+$")


def normalize_email(v) -> str:
    """统一小写 + 去空白：库里的地址和用户输入必须是同一种写法，否则查不到。"""
    return str(v or "").strip().lower()


def email_problem(email: str) -> str:
    """空串 = 合法；否则返回给用户看的原因（不抛异常，调用方决定状态码）。"""
    if not email:
        return "请填写邮箱地址"
    if len(email) > 128:
        return "邮箱地址太长了"
    if not _EMAIL_RE.match(email):
        return "邮箱格式不对，检查一下 @ 前后有没有漏写"
    return ""


def find_user_by_email(db: Session, email: str) -> User | None:
    return db.query(User).filter(func.lower(User.email) == email).first()


@router.post("/email")
def set_email(data: EmailBindIn, user: User = Depends(get_current_user),
              db: Session = Depends(get_db)):
    """绑定 / 修改找回密码用的邮箱。

    不在这里发验证码验证邮箱真实性：这是个校赛作品，多一步「验证邮箱」会把
      「我的」页变成一条注册流程。风险是有人填了别人的邮箱 —— 但验证码只发给
      这个地址，填错的人自己收不到，最多是找不回密码，不会拿到别人的账号。

    但**必须验当前密码**：邮箱是账号的找回凭据，
      改它等于换掉「忘记密码」的收件人。不验密码时，「改密码要旧密码」这道门
      形同虚设 —— 拿到一枚 token（共用电脑、token 泄露）的人可以：
        绑自己的邮箱 → /forgot/send → /forgot/reset → 用自己的密码登进去。
      现在它和改密码同级：都要先证明是本人。
    """
    from services.rate_limit import allow as _rate_allow

    # 和改密码共用一个预算：两个接口各自 5 次，等于把猜密码的次数翻倍。
    if not _rate_allow(f"pwd:{user.id}", limit=5, window_sec=600):
        raise HTTPException(status_code=429,
                            detail="密码试得太多次了，10 分钟后再试")
    if not (data.password or "").strip():
        raise HTTPException(status_code=400,
                            detail="请输入当前密码，确认是你本人在改")
    if not verify_pwd(getattr(user, "hashed_password", ""), data.password):
        raise HTTPException(status_code=400, detail="密码不正确，请重新输入")

    email = normalize_email(data.email)
    bad = email_problem(email)
    if bad:
        raise HTTPException(status_code=400, detail=bad)

    if email == normalize_email(getattr(user, "email", "")):
        return {"ok": True, "email": email, "unchanged": True}

    taken = (db.query(User)
             .filter(func.lower(User.email) == email, User.id != user.id)
             .first())
    if taken:
        raise HTTPException(status_code=400, detail="这个邮箱已经绑定在另一个账号上了")

    user.email = email
    db.commit()

    # 换邮箱要把还没用的旧码作废：旧码是寄给旧地址的，
    #   新邮箱的主人换了之后它不该还能改密码。
    from services import email_code
    email_code.invalidate(db, user)
    return {"ok": True, "email": email}


@router.post("/forgot/send")
def forgot_send(data: EmailIn, request: Request, db: Session = Depends(get_db)):
    """给已绑定的邮箱发一条验证码（公开接口：忘记密码的人还没登录）。"""
    email = normalize_email(data.email)
    bad = email_problem(email)
    if bad:
        raise HTTPException(status_code=400, detail=bad)

    from services.rate_limit import allow as _allow, refund as _refund
    from services import email_code, mailer

    ip = (request.client.host if request.client else "") or "-"
    if not _allow(f"mailip:{ip}", limit=10, window_sec=3600):
        raise HTTPException(status_code=429,
                            detail="这个网络今天要的验证码有点多，过一会儿再试")

    # 顺序：服务器没配发信、邮箱没绑账号，这两件事都是
    #   **看一眼就知道**的结果，必须在扣「每邮箱」额度**之前**判掉。
    #   它们若排在限流后面 —— SMTP 没配时点一次「发送」就白扣一格
    #   点满 10 次后提示变成「这个邮箱今天已经发了 10 条」，而实际一封都没发。
    if not mailer.smtp_configured():
        raise HTTPException(
            status_code=503,
            detail="服务器还没配置发信邮箱，暂时发不了验证码。可以先用扫码登录；"
                   "管理员在 backend/.env 里填 SMTP 四项（主机 / 账号 / 授权码）就能真发信。",
        )

    user = find_user_by_email(db, email)
    if not user:
        # 这里**明说**查不到，而不是笼统回「已发送」：
        # 这个系统的账号是同学自己注册的，邮箱本来就不可枚举；含糊其辞只会让人
        # 反复点「发送」，等一封永远不会来的邮件。
        raise HTTPException(
            status_code=404,
            detail="这个邮箱还没有绑定账号。先在「我的」里填上邮箱，之后才能用验证码找回。",
        )

    if not _allow(f"mail:{email}", limit=1, window_sec=60):
        raise HTTPException(status_code=429, detail="刚发过一条，60 秒后再点一次")
    # 一天之内同一个邮箱最多 10 条：个人邮箱的日发信量有限，被刷一次会被服务商拦。
    if not _allow(f"mailday:{email}", limit=10, window_sec=24 * 3600):
        raise HTTPException(status_code=429,
                            detail="这个邮箱今天已经发了 10 条，明天再试或联系管理员")

    code = email_code.issue(db, user, email)
    try:
        mailer.send_code(email, code)
    except mailer.MailError as e:
        # 发失败 = 这个码不能留着（用户根本没见过它），额度也要退回去：
        # 否则「过一会儿再试一次」这句话是假的 —— 下一次点就是 429。
        logger.warning("验证码邮件没发出去：%s", e)
        email_code.invalidate(db, user)
        _refund(f"mail:{email}")
        _refund(f"mailday:{email}")
        raise HTTPException(
            status_code=502,
            detail="邮件没发出去（可能是网络或邮箱配置的问题），过一会儿再试一次",
        )

    # 只回 ok/email/ttl。**没有 demo_code 了**：
    #   验证码唯一的去处是用户自己的邮箱，接口响应里不该出现它。
    return {"ok": True, "email": email, "ttl": int(settings.EMAIL_CODE_TTL_MIN)}


@router.post("/forgot/reset", response_model=Token)
def forgot_reset(data: ResetPasswordIn, db: Session = Depends(get_db)):
    """凭验证码重设密码，成功即登录（省得再填一遍）。"""
    email = normalize_email(data.email)
    bad = email_problem(email)
    if bad:
        raise HTTPException(status_code=400, detail=bad)

    from services.rate_limit import allow as _allow
    from services import email_code

    if not _allow(f"reset:{email}", limit=10, window_sec=600):
        raise HTTPException(status_code=429, detail="试得有点频繁，过十分钟再试")

    user = find_user_by_email(db, email)
    if not user:
        raise HTTPException(
            status_code=404,
            detail="这个邮箱还没有绑定账号，没法用验证码找回",
        )

    ok, why = email_code.check(db, user, data.code)
    if not ok:
        raise HTTPException(status_code=400, detail=why)

    user.hashed_password = hash_pwd(data.new_password)
    # 重设密码 = 账号可能已经被别人用过，所有旧 token 必须作废。
    user.token_version = int(getattr(user, "token_version", 0) or 0) + 1
    db.commit()
    logger.info("账号已用邮箱验证码重设密码：uid=%s", user.id)
    return Token(access_token=create_token(user.id, user.token_version))


@router.delete("/account")
async def delete_account(data: AccountDelete, user: User = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    """注销账号：输入密码确认后，删除账号及其**全部**数据，不可恢复。

    要清的东西（漏一个都会出隐私事故）：
      1. SQLite：**所有**带 user_id 的表（课表 / 待办 / 对话 / 测评 / 心情 / 反馈 /
         以后新增的），以及 users 行本身 —— 清单由 `services/user_purge`
         按 ORM 自动发现，删完逐表 count 复核；
      2. Qdrant：该用户的全部向量记忆（按 `memory_scope` + `user_id` 两把过滤器删）。

    第 2 条**不能省**：users.id 没有 AUTOINCREMENT，注销后 id 会被下一个
    注册的用户复用；向量记忆靠 payload.memory_scope 隔离（user_id 只是兜底与审计），
    不删就会让新用户检索到前一个人的隐私记录（同 id 下含学号的旧记忆）。
    取 user.id / memory_scope 必须在清除**之前** —— 删了就取不到了。
    清除失败（向量删不掉 / 某表仍有残留）直接 503 中止，SQLite 一行不动。
    """
    if not verify_pwd(user.hashed_password, data.password):
        raise HTTPException(status_code=400, detail="密码不正确，无法注销账号")

    # 管理员不能注销（最后一个管理员时）。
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

    uid = int(user.id) # 先留存，后面 db.delete 之后就取不到了
    mem_scope = (user.memory_scope or "").strip() # 隔离键同理，先留存

    # --- 0) 先把这个人的数据**输出**出来，再动手删---
    #    范围 = 「个人」：SQLite 的课表 / 情绪对话原文 / 测评 + 向量库条数，
    #    打印一份人能读的清单，并落一份 JSON 到 backend/data_export/。
    #    顺序很重要 —— 必须在 db.delete 之前，删完就什么都读不到了。
    #    向量条数先 await 出来再交给同步的导出模块：data_export **不开事件循环**
    #       （它同时被 lifespan 里的换包流程调用，那里已经在循环里了，见其文件头）。
    #    整体 try 住：导出失败不能让用户注销不掉。
    vec_points = None # 向量条数（拿不到就按 0 报；下面的报告要用）
    try:
        from services import data_export
        # 必须在这里**自己导入** qdrant：本函数下面的「清向量」块里才写了
        #    `from services import qdrant as memory`，那是一个**函数内局部名**，
        #    在这段代码的位置上还不存在 —— 直接用 `memory` 会抛
        #    `UnboundLocalError: cannot access local variable 'memory'`。
        #    （遇到：被下面的 try 吞掉，表现为"注销成功但没有任何输出"，
        #      也就是用户最不想要的那种静默失败。）
        from services import qdrant as memory_svc
        vec_points = await memory_svc.count_user_memory(uid, scope=mem_scope)
        data_export.audit_user(uid, username=user.username,
                               vector_user_points=vec_points,
                               reason="用户主动注销账号",
                               # 只留条数：这份 JSON 会在服务器上留到过期，
                               #   而注销的用户要的是「把我的数据删掉」
                               with_content=False)
    except Exception as e: # noqa: BLE001
        logger.warning("注销前的数据输出失败（不影响注销）：%s: %s", type(e).__name__, e)

    # --- 1) 全量清除：向量记忆 + 所有带 user_id 的表 + users 行 ---
    # 表清单由 services/user_purge 按 ORM 自动发现（新增表不用改这里），
    #   删完逐表复核；任何一张表还有残留就整体回滚，绝不留「孤儿数据」。
    # 向量删不掉同样中止：此时 SQLite 一行没动，账号还在，用户稍后可重试。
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
    # 把「到底删了什么」一并回给前端：结果页要逐条打勾，而不是先画四个 ✓ 再说。
    #   条数是删除前统计的真实行数（0 就如实报 0，UI 显示「无数据」）。
    return {
        "ok": True,
        "deleted": report["deleted"],
        "vectors": int(vec_points or 0),
        # 图片文件在 uploads/ 下，不在「表」里，单独报一行：删失败时前端要能说清
        "images": report.get("images") or {"deleted": 0, "failed": 0},
    }


# ---------------- 扫码登录（演示级：链路完整，见 services/scan_login.py） ----------------

@router.post("/scan/create", response_model=ScanCreateOut)
def scan_create(old_ticket: str = Query("", max_length=64)):
    """① 电脑端：申请一张扫码票据，前端把它编码成二维码显示。

    这是**公开接口**（还没登录的人才能扫码登录），所以不带鉴权。
    返回的 ticket 里没有任何用户信息，即便被别人看到也无法据此登录
    —— 必须手机端已登录并确认，电脑端才能换到 token。

    `old_ticket`：点「刷新二维码」时前端把上一张票带上来，这里当场作废
      。不调用 `scan_login.revoke_ticket()` 时，刷新只是再要一张，
      旧票在剩下的 TTL 里**仍然能扫、仍然能换登录态** ——
      「刷新」这个动作在用户理解里就是「这张作废」，不实现等于留了个小口子。
      票据是随机串，被猜中的概率极低；但「界面上说作废、实际没作废」是明确的错。
    """
    from services import scan_login

    if old_ticket:
        scan_login.revoke_ticket(old_ticket)
    info = scan_login.create_ticket()
    return ScanCreateOut(ticket=info["ticket"], expires_in=info["expires_in"])


@router.get("/scan/status", response_model=ScanStatusOut)
def scan_status(ticket: str):
    """② 电脑端：轮询票据状态（pending / scanned / confirmed / expired）。

    这个接口**不签发 token**，只汇报状态。真正的登录态由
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
    return Token(access_token=create_token(user.id, user.token_version))


@router.post("/scan/confirm")
def scan_confirm(data: ScanConfirmIn, user: User = Depends(get_current_user)):
    """④ 手机端：确认用**当前登录的账号**给这张票授权。

    必须已登录（Depends(get_current_user)）：
    这样「扫了别人的码」只会用你自己的账号登进电脑端，不会造成用户人信息泄露；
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
