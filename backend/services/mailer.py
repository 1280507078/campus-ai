"""
验证码通过 SMTP 发送。SMTP 服务器配置在 `backend/.env` 文件中，包括 SMTP_HOST、SMTP_PORT、SMTP_USER 和 SMTP_PASS。授权码用于 QQ 或 163 邮箱，而非登录密码。若未配置 SMTP，接口返回 503 状态码，明确提示「发信服务未配置」。若配置 SMTP，验证码实际发送。

不存在演示模式开关。未配置 SMTP 时，验证码无法回传至页面。安全性不依赖开关状态，填入 SMTP 配置即发送，未填则返回 503。

不使用第三方邮件 API。因需独立域名及备案，成本高。个人邮箱 SMTP 授权码零成本且即时可用，但易进入垃圾箱且有发送量限制。验证码仅发送至用户绑定的邮箱，不进行群发。

验证码不记录在日志中。日志仅记录发送对象及成功/失败状态，避免长期泄露。无例外情况。
"""
from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from config import settings

logger = logging.getLogger(__name__)


class MailError(RuntimeError):
    """邮件没发出去（配置错 / 网络不通 / 被服务商拒收）。"""


def smtp_configured() -> bool:
    """SMTP 配置需完整填写 SMTP_HOST、SMTP_PORT、SMTP_USER 和 SMTP_PASS 四项。若不完整，视为未配置，不发送验证码。"""
    return bool((settings.SMTP_HOST or "").strip()
                and (settings.SMTP_USER or "").strip()
                and (settings.SMTP_PASS or "").strip())


def from_addr() -> str:
    return (settings.SMTP_FROM or settings.SMTP_USER or "").strip()


def _body_text(code: str, minutes: int) -> str:
    return (
        "你正在找回「小Y同学」的登录密码。\n\n"
        f"验证码：{code}\n"
        f"{minutes} 分钟内有效，只能使用一次。\n\n"
        "如果不是你本人操作，忽略这封邮件即可 —— 密码不会被改动。\n"
        "这封邮件由系统自动发出，请勿直接回复。\n"
    )


def _body_html(code: str, minutes: int) -> str:
    """一封极简的 HTML：只求在 QQ / 163 里不像广告，不引外部图片。"""
    return f"""\
<div style="font-family:-apple-system,'Segoe UI','Microsoft YaHei',sans-serif;
            max-width:480px;padding:24px;color:#1f2433">
  <p style="margin:0 0 14px;font-size:15px">你正在找回「小Y同学」的登录密码。</p>
  <p style="margin:0 0 6px;font-size:13px;color:#6b7280">验证码</p>
  <p style="margin:0 0 14px;font-size:30px;font-weight:700;letter-spacing:6px;
            color:#6366f1">{code}</p>
  <p style="margin:0 0 14px;font-size:13px;color:#6b7280">
    {minutes} 分钟内有效，只能使用一次。</p>
  <p style="margin:0;font-size:12.5px;color:#6b7280;line-height:1.7">
    如果不是你本人操作，忽略这封邮件即可 —— 密码不会被改动。</p>
</div>"""


def send_code(to_addr: str, code: str, minutes: int | None = None) -> None:
    """把验证码发给 `to_addr`。失败抛 MailError（调用方负责回滚并给用户文案）。"""
    if not smtp_configured():
        raise MailError("没有配置发信服务")

    ttl = int(minutes or settings.EMAIL_CODE_TTL_MIN)
    msg = EmailMessage()
    msg["Subject"] = "小Y同学 · 找回密码验证码"
    # formataddr 会把中文显示名按 RFC 2047 编码；直接拼字符串在部分客户端会乱码
    msg["From"] = formataddr((settings.SMTP_FROM_NAME or "小Y同学", from_addr()))
    msg["To"] = to_addr
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=(from_addr().split("@")[-1] or "localhost"))
    msg.set_content(_body_text(code, ttl))
    msg.add_alternative(_body_html(code, ttl), subtype="html")

    host = settings.SMTP_HOST.strip()
    port = int(settings.SMTP_PORT or 465)
    try:
        if port == 465:
            ctx = ssl.create_default_context()
            with smtplib.SMTP_SSL(host, port, timeout=12, context=ctx) as s:
                s.login(settings.SMTP_USER.strip(), settings.SMTP_PASS)
                s.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=12) as s:
                s.ehlo()
                if s.has_extn("starttls"):
                    s.starttls(context=ssl.create_default_context())
                    s.ehlo()
                s.login(settings.SMTP_USER.strip(), settings.SMTP_PASS)
                s.send_message(msg)
    except Exception as e:                     # noqa: BLE001
        # 只记异常类型，不记 SMTP_PASS、也不记验证码
        raise MailError(f"{type(e).__name__}: {e}") from e

    logger.info("验证码邮件已发出：to=%s", to_addr)
