"""找回密码的邮箱验证码：生成 / 校验 / 作废。

规则（都写在这里，接口层只管调）：
  · 6 位数字，十分钟过期，**一次一用**；
  · 同一个账号同时只有一条有效码（重新发码会把旧码作废）；
  · 错 5 次作废 —— 6 位数字只有一百万个组合，不设上限等于没设防。

## 为什么存哈希
`sha256(盐 + 明文码)`。6 位数字的哈希离线能穷举，真正的闸门是上面的试错上限
和十分钟过期；存哈希是为了"拿到库文件也读不出别人正在用的码"，顺手也是常识。

## 为什么不是一个纯函数模块
校验要写 `tries` / `used_at`，这些是**状态**。放在服务里，接口只负责限流和文案，
测试可以不启 HTTP 直接拿内存库跑（见 tools/test_forgot_password.py）。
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
    """发一条新码（作废旧码），返回**明文** —— 只用于立刻寄出去，别存别记。"""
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

    ★ 文案分得细一点：过期 / 没发过 / 错了还剩几次，是三种不同的处置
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
