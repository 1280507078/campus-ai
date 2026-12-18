"""
找回密码的邮箱验证码功能包含生成、校验和作废操作。

验证码规则如下：
- 验证码为 6 位数字。
- 验证码有效期为十分钟。
- 验证码一次一用。
- 同一账号同时只能存在一条有效验证码，重新发送验证码将作废旧码。
- 错误尝试 5 次后验证码作废。

存储验证码采用 `sha256(盐 + 明文码)` 哈希算法。采用哈希存储是为了确保即使数据库泄露，也无法直接获取当前正在使用的验证码。同时，结合验证码的试错次数上限和有效期，能够有效防止暴力破解。

验证码生成和校验功能并非纯函数模块，需要维护验证码的使用次数 (`tries`) 和使用时间 (`used_at`) 等状态信息。将功能集成到服务中，接口层主要负责限流和文案展示，便于在测试环境中不启动 HTTP 服务的情况下，使用内存中的数据模拟运行（参考 `tools/test_forgot_password.py`）。
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from config import settings
from models.orm import EmailCode, User

CODE_LEN = 6
MAX_TRIES = 5
PURPOSE = "reset"


def new_code() -> str:
    """六位数字，允许前导零（`randbelow` 是 0..999999 的均匀分布）。"""
    return f"{secrets.randbelow(10 ** CODE_LEN):0{CODE_LEN}d}"


def normalize_code(v) -> str:
    """把用户输入里的空格、全角数字等杂质去掉，只留前 6 个数字。"""
    out = []
    for ch in str(v or ""):
        if ch.isdigit():
            out.append(ch)
        if len(out) >= CODE_LEN:
            break
    return "".join(out)


def _hash(salt: str, code: str) -> str:
    return hashlib.sha256(f"{salt}:{code}".encode("utf-8")).hexdigest()


def invalidate(db: Session, user: User, commit: bool = True) -> int:
    """把这个账号还没用过的码全部作废（`used_at` 置上，不做物理删除）。"""
    n = (db.query(EmailCode)
         .filter(EmailCode.user_id == int(user.id),
                 EmailCode.purpose == PURPOSE,
                 EmailCode.used_at.is_(None))
         .update({EmailCode.used_at: datetime.utcnow()}, synchronize_session=False))
    if commit:
        db.commit()
    return int(n or 0)


def issue(db: Session, user: User, email: str) -> str:
    """发送新验证码时，系统会作废旧的验证码，并返回明文验证码。该验证码仅用于立即发送给用户，不应被存储或记录。"""
    invalidate(db, user, commit=False)
    salt = secrets.token_hex(8)
    code = new_code()
    db.add(EmailCode(
        user_id=int(user.id),
        email=email,
        purpose=PURPOSE,
        code_hash=_hash(salt, code),
        salt=salt,
        expires_at=datetime.utcnow() + timedelta(minutes=int(settings.EMAIL_CODE_TTL_MIN)),
    ))
    db.commit()
    return code


def latest(db: Session, user: User) -> EmailCode | None:
    return (db.query(EmailCode)
            .filter(EmailCode.user_id == int(user.id), EmailCode.purpose == PURPOSE)
            .order_by(EmailCode.id.desc())
            .first())


def check(db: Session, user: User, raw_code: str) -> tuple[bool, str]:
    """校验并**消耗**验证码。返回 (是否通过, 给用户看的错误文案)。

    文案分得细一点：过期 / 没发过 / 错了还剩几次，是三种不同的处置
      —— 只说「验证码不正确」会让人反复重填同一个已经过期的码。
    """
    code = normalize_code(raw_code)
    if len(code) != CODE_LEN:
        return False, f"验证码是 {CODE_LEN} 位数字"

    row = latest(db, user)
    if not row or row.used_at is not None:
        return False, "还没有可用的验证码，先点「发送验证码」"
    if row.expires_at <= datetime.utcnow():
        return False, "验证码已过期，请重新获取"
    if int(row.tries or 0) >= MAX_TRIES:
        return False, "试错次数太多，这个验证码已作废，请重新获取"

    if not hmac.compare_digest(row.code_hash, _hash(row.salt, code)):
        row.tries = int(row.tries or 0) + 1
        left = MAX_TRIES - row.tries
        db.commit()
        if left <= 0:
            return False, "验证码不正确，次数已用完，请重新获取"
        return False, f"验证码不正确，还可以再试 {left} 次"

    row.used_at = datetime.utcnow()
    db.commit()
    return True, ""
