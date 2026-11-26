"""发信：把找回密码的验证码寄出去。

两种状态，行为必须分得清（否则用户只会看到「发了但没收到」）：

  1. **配了 SMTP** → 真发。四项在 `backend/.env`：SMTP_HOST / SMTP_PORT /
     SMTP_USER / SMTP_PASS（QQ / 163 邮箱要的是**授权码**，不是登录密码）。
  2. **没配** → 由接口回 503，直说「还没配发信服务」，不许假装成功。

## 演示模式已删除

原来还有第三种状态：没配 SMTP 但 `EMAIL_CODE_DEBUG=1` 时，验证码直接随
HTTP 响应回到页面（「演示模式」）。用户要求「弄好邮箱就可以直接用邮箱了，
把演示模式去掉」，这个分支连同配置项一起删了。

理由不只是"现在有邮箱了"：那个开关一旦在部署时忘了关，就等于把任意账号
的验证码发给任何能打开页面的人 —— 安全性不该依赖「记得关开关」。
现在**没有开关可忘**：填了四项就真发，没填就 503。

## 为什么不用第三方邮件 API
邮件推送服务（阿里云 DirectMail 之类）要自己的域名、国内还要备案，为了一个
校赛作品去备案一个域名不划算。个人邮箱的 SMTP 授权码零成本、当天可用 ——
缺点是发到 Gmail/Outlook 容易进垃圾箱、每日有发送量上限，所以**验证码只能
发给账号自己绑定的邮箱**（见 routers/auth.py 的口径），不做群发。

## ⚠️ 不要把验证码写进日志
`logger.info` 里只允许出现「发给谁、成功/失败」。服务器日志是长期留存物，
写进去就等于永久泄露 —— 现在也没有任何"为了方便演示"的例外了。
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
    """三项都填了才算配好 —— 只填一半时宁可当没配，也别发到半路报错。"""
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
