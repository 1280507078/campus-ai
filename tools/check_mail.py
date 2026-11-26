#!/usr/bin/env python3
"""发信自检：确认 backend/.env 里的 SMTP 能不能真的把邮件发出去。

跑法：
    python tools/check_mail.py                  # 只看配置填全了没有，不连网
    python tools/check_mail.py you@example.com  # 真发一封测试邮件到该地址

## 为什么需要这个脚本

「忘记密码」只有两种状态：配了 SMTP 就真发，
没配就 503。所以配错一个字符的后果是**用户收不到验证码、还不知道为什么**
（只能看到「邮件没发出去」）。

这个脚本把可能出错的四件事分开报：
  1. 四项有没有填（少一项就当成没配，见 mailer.smtp_configured）
  2. 能不能连上（端口 / SSL / 防火墙）
  3. 能不能登录（最常见的是把**登录密码**填成了授权码）
  4. 能不能投递（收件人被服务商拒、发信量超限）

## 安全

· 只打印授权码的**长度**，不打印内容；
· 只有显式传了收件地址才真发，默认只做本地检查；
· 测试邮件的正文里没有验证码，也不含任何账号信息。
"""
from __future__ import annotations

import smtplib
import ssl
import sys
from email.message import EmailMessage
from email.utils import formataddr, formatdate
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from config import settings          # noqa: E402
from services import mailer          # noqa: E402


def show() -> None:
    host = (settings.SMTP_HOST or "").strip()
    user = (settings.SMTP_USER or "").strip()
    pwd = (settings.SMTP_PASS or "").strip()
    port = int(settings.SMTP_PORT or 465)
    frm = mailer.from_addr()

    print("配置（backend/.env）")
    print(f"  SMTP_HOST   {host or '（空）'}")
    print(f"  SMTP_PORT   {port}  {'SSL' if port == 465 else 'STARTTLS / 明文'}")
    print(f"  SMTP_USER   {user or '（空）'}")
    print(f"  SMTP_PASS   {'已填，' + str(len(pwd)) + ' 位' if pwd else '（空）'}")
    print(f"  发件人      {frm or '（空）'}  · 显示名 {settings.SMTP_FROM_NAME}")
    print()

    if mailer.smtp_configured():
        print("结论：四项已填全 —— 忘记密码会走真发信。")
        if port == 465:
            print("      465 走 SSL；如果连不上，试试 587（STARTTLS）。")
        return

    print("结论：**没配全**，忘记密码会直接回 503（不会假装发出去）。")
    print()
    print("怎么填（163 邮箱为例）：")
    print("  1. 登录 mail.163.com → 设置 → 「POP3/SMTP/IMAP」")
    print("  2. 开启「SMTP 服务」→ 新增「授权密码」（会要手机短信验证）")
    print("  3. 把那串授权密码填进 backend/.env 的 SMTP_PASS")
    print("     ★ 不是网页登录密码 —— 填错时登录会报 535 / authentication failed")
    print("  4. SMTP_HOST=smtp.163.com  SMTP_PORT=465  SMTP_USER=你的完整邮箱")
    print()
    print("填完再跑：python tools/check_mail.py 你的邮箱@example.com")


def send_test(to_addr: str) -> int:
    if not mailer.smtp_configured():
        print("没有配置发信服务，先按上面的步骤填 backend/.env。")
        return 2

    host = (settings.SMTP_HOST or "").strip()
    port = int(settings.SMTP_PORT or 465)
    msg = EmailMessage()
    msg["Subject"] = "小Y同学 · 发信自检"
    msg["From"] = formataddr((settings.SMTP_FROM_NAME or "小Y同学", mailer.from_addr()))
    msg["To"] = to_addr
    msg["Date"] = formatdate(localtime=True)
    msg.set_content(
        "这是一封发信自检邮件。\n\n"
        "收到它说明 backend/.env 里的 SMTP 配置可用，"
        "「忘记密码」的验证码可以正常寄出。\n"
        "里面没有验证码，也不含任何账号信息。\n"
    )

    print(f"正在连接 {host}:{port} …")
    try:
        if port == 465:
            ctx = ssl.create_default_context()
            with smtplib.SMTP_SSL(host, port, timeout=15, context=ctx) as s:
                print("  连接成功（SSL）")
                s.login((settings.SMTP_USER or "").strip(), settings.SMTP_PASS)
                print("  登录成功")
                s.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=15) as s:
                print("  连接成功")
                s.ehlo()
                if s.has_extn("starttls"):
                    s.starttls(context=ssl.create_default_context())
                    s.ehlo()
                    print("  已升级 STARTTLS")
                s.login((settings.SMTP_USER or "").strip(), settings.SMTP_PASS)
                print("  登录成功")
                s.send_message(msg)
    except smtplib.SMTPAuthenticationError as e:
        print(f"\n失败：登录被拒（{e.smtp_code}）。")
        print("  最常见的原因是 SMTP_PASS 填了**网页登录密码**。")
        print("  要去邮箱设置里「开启 SMTP 服务」后生成的那串**授权码**才对。")
        return 1
    except smtplib.SMTPRecipientsRefused as e:
        print(f"\n失败：收件人被拒 {e.recipients}。")
        print("  换个地址试试；有些服务商不允许给自己域外发信。")
        return 1
    except (OSError, ssl.SSLError) as e:
        print(f"\n失败：连不上 {host}:{port}（{type(e).__name__}: {e}）")
        print("  检查网络 / 防火墙；465 不通就换 587（STARTTLS）。")
        return 1
    except Exception as e:                    # noqa: BLE001
        print(f"\n失败：{type(e).__name__}: {e}")
        return 1

    print(f"\n成功：测试邮件已投递到 {to_addr}。")
    print("  没收到的话看一眼垃圾箱；163/QQ 对新发件人偶尔会先拦一轮。")
    return 0


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    print("=" * 58)
    show()
    print("=" * 58)
    if not args:
        print()
        print("要真发一封测试邮件，把收件地址带上：")
        print("  python tools/check_mail.py 你的邮箱@example.com")
        return 0
    print()
    return send_test(args[0])


if __name__ == "__main__":
    sys.exit(main())
