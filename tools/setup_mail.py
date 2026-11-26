#!/usr/bin/env python3
"""把发信邮箱配进去：一条命令写完 backend/.env，再当场发一封测试信。

跑法：
    python tools/setup_mail.py 你的邮箱@163.com 授权码
    python tools/setup_mail.py 你的邮箱@163.com 授权码 --no-send   # 只写配置
    python tools/setup_mail.py 你@qq.com 授权码 --env 备份.env      # 写到别的文件（自测用）

## 为什么要有这个脚本

「忘记密码」只有两种状态：配了 SMTP 就真发，没配就 503。而配错一个字符的后果是
**用户收不到验证码、也不知道为什么**。人工改 `.env` 有四件事容易错：

  1. 端口（465 是 SSL，587 是 STARTTLS —— 填错连不上）；
  2. 主机名（163 / 126 / QQ / Gmail 各不相同，写错就是 DNS 失败）；
  3. 把**网页登录密码**当成授权码填进去（登录报 535）；
  4. 改完忘了重启服务，代码里读到的还是旧值。

这个脚本把这四件事分开做：按域名推主机与端口 → 备份原 `.env` → 只改那五行
（其余内容一字不动）→ 另起进程真发一封（`tools/check_mail.py` 走完整协议，
不是「看起来发出去了」）。

## 安全

· 授权码只写进 `.env`，终端上只打印长度，不打印内容；
· 原文件先备份成 `.env.bak-mail-<时分>`，写坏了能一行命令退回去；
· `--env` 只给自测用，正常跑永远改 `backend/.env`。
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / "backend" / ".env"

# 常见邮箱的主机与端口。查表比让用户自己填可靠 —— 端口填 587 但没开 STARTTLS
# 的报错是「连接超时」，最容易被当成「网络问题」。
HOSTS = {
    "163.com": ("smtp.163.com", 465),
    "126.com": ("smtp.126.com", 465),
    "yeah.net": ("smtp.yeah.net", 465),
    "qq.com": ("smtp.qq.com", 465),
    "foxmail.com": ("smtp.qq.com", 465),
    "gmail.com": ("smtp.gmail.com", 465),
    "outlook.com": ("smtp.office365.com", 587),
    "hotmail.com": ("smtp.office365.com", 587),
}


def guess_host(email: str) -> tuple[str, int]:
    """按域名推主机与端口；认不出的域名按 163 的写法兜底，并提醒手填。"""
    domain = (email or "").rsplit("@", 1)[-1].strip().lower()
    return HOSTS.get(domain, ("", 465))


def upsert_env(text: str, values: dict[str, str]) -> str:
    """把 values 写进 .env 文本：已有的行就地替换，没有的追加到末尾。

    ★ 只动这几个 KEY= 开头的行，注释与其他配置一律不碰 —— 这个文件里有
      GLM / 高德的 Key，整份重写会丢东西。
    """
    lines = text.splitlines()
    seen: set[str] = set()
    for i, line in enumerate(lines):
        m = re.match(r"^(\w+)\s*=", line)
        if m and m.group(1) in values:
            key = m.group(1)
            lines[i] = f"{key}={values[key]}"
            seen.add(key)
    missing = [k for k in values if k not in seen]
    if missing:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("# ---------- 发信（tools/setup_mail.py 写入） ----------")
        lines.extend(f"{k}={values[k]}" for k in missing)
    return "\n".join(lines) + "\n"


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    no_send = "--no-send" in sys.argv
    env_path = ENV_PATH
    if "--env" in sys.argv:
        idx = sys.argv.index("--env")
        if idx + 1 < len(sys.argv):
            env_path = Path(sys.argv[idx + 1])
            args = [a for a in args if a != sys.argv[idx + 1]]

    if len(args) < 2:
        print("用法：python tools/setup_mail.py 你的邮箱@163.com 授权码 [--no-send]")
        print()
        print("授权码不是登录密码：登录网页版邮箱 → 设置 → 「POP3/SMTP/IMAP」")
        print("→ 开启「SMTP 服务」→ 新增「授权密码」，会要一次手机短信验证。")
        return 2

    email, code = args[0].strip(), args[1].strip().replace(" ", "")
    if "@" not in email:
        print(f"这不像一个邮箱地址：{email}")
        return 2

    host, port = guess_host(email)
    if not host:
        domain = email.rsplit("@", 1)[-1]
        host = f"smtp.{domain}"
        print(f"[提示] {domain} 不在常见表里，按 smtp.{domain}:465 猜的；连不上就手改 .env")

    values = {
        "SMTP_HOST": host,
        "SMTP_PORT": str(port),
        "SMTP_USER": email,
        "SMTP_PASS": code,
        "SMTP_FROM": email,
    }

    if not env_path.exists():
        print(f"找不到 {env_path}；先把 .env.example 复制成 .env 再跑。")
        return 2

    backup = env_path.with_name(f"{env_path.name}.bak-mail-{datetime.now():%H%M%S}")
    shutil.copy2(env_path, backup)
    env_path.write_text(upsert_env(env_path.read_text(encoding="utf-8"), values),
                        encoding="utf-8")

    print(f"已写入 {env_path.name}：{email} · {host}:{port} · 授权码 {len(code)} 位")
    print(f"  原文件备份：{backup.name}")
    if no_send:
        print("  （--no-send：没有真发信）")
        return 0

    print()
    print("正在真发一封测试信（走完整 SMTP 协议）…")
    py = sys.executable or "python"
    r = subprocess.run([py, str(ROOT / "tools" / "check_mail.py"), email],
                       cwd=str(ROOT))
    if r.returncode == 0:
        print()
        print("接下来：重新打交付包，让 .env 跟着进包 ——")
        print("  python tools/bump_build.py <新构建号>")
        return 0
    print()
    print("配置已写入，但测试信没发出去。按上面的提示改（多半是授权码或端口），")
    print(f"改完再跑：python tools/check_mail.py {email}")
    print(f"要退回原配置：copy {backup.name} {env_path.name}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
