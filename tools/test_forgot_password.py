#!/usr/bin/env python3
"""「忘记密码」的端到端契约测试（邮箱验证码 → 重设密码 → 旧口令失效）。

跑法：python tools/test_forgot_password.py

## 为什么单独立一个测试

这条链跨了五层，任何一层改回去都会**静默**坏掉：

    我的页填邮箱 → users.email
    登录页「忘记密码」→ /api/auth/forgot/send（发码）
                    → /api/auth/forgot/reset（校验 + 改口令 + 直接登录）
    发信 → services/mailer.py（配了 SMTP 就真发 / 没配就 503）
    码 → services/email_code.py（哈希、十分钟、一次一用、错五次作废）

必守的不变量：
  1. 没绑邮箱的账号**不能**用这个功能找回（接口 404，不是"假装发了"）；
  2. 验证码一次一用、过期作废、错五次作废；
  3. 重设成功后**旧口令立刻失效**、新口令能登录；
  4. 换邮箱时旧码作废（否则旧地址还留着能改密码的钥匙）；
  5. 邮箱唯一：不能把别人的邮箱抢过来；
  6. 注销账号时验证码行跟着删（邮箱是个人信息，不能留孤儿）；
  7. **没配 SMTP 就是 503**：2026-11-19 删掉了「演示模式」（把验证码回给
     页面），所以这里不再有第三条路 —— 这条断言反过来钉"演示模式不许回来"。

⚠️ 全程用临时库，不联网、不发真邮件、不碰 backend/campus_ai.db。
⚠️ 验证码靠**替换 `mailer.send_code`** 拿到：测试里绝不能真的连 SMTP，
   也不该依赖任何"把码回给接口"的开关 —— 那正是这一轮删掉的东西。
"""
import os
import sys
import tempfile

_tmp = tempfile.mkdtemp(prefix="forgot_pwd_")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_tmp, "forgot.db").replace(os.sep, "/")
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""
os.environ["AMAP_WEB_KEY"] = ""
os.environ["GLM_API_KEY"] = ""
os.environ["ADMIN_USERNAME"] = ""
os.environ["ADMIN_PASSWORD"] = ""
os.environ["DEMO_USERNAME"] = ""
os.environ["DEMO_PASSWORD"] = ""
# 假 SMTP：只为了让 smtp_configured() 为 True。真正的发送被下面的
# send_code 替掉，既不联网也不碰真邮箱。
os.environ["SMTP_HOST"] = "smtp.example.com"
os.environ["SMTP_PORT"] = "465"
os.environ["SMTP_USER"] = "noreply@example.com"
os.environ["SMTP_PASS"] = "fake-auth-code"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

from fastapi.testclient import TestClient                     # noqa: E402
from main import app                                          # noqa: E402
from database import get_session_factory                      # noqa: E402
from models.orm import EmailCode, User                        # noqa: E402
from services.rate_limit import reset as reset_limits          # noqa: E402
from services import mailer as mailer_mod                      # noqa: E402

# 发出去的验证码按顺序记在这里（下标 -1 就是最新一条）
_SENT: list[str] = []


def _fake_send(to_addr, code, minutes=None):
    _SENT.append(code)


mailer_mod.send_code = _fake_send


def last_code() -> str:
    return _SENT[-1] if _SENT else ""

_passed = 0
_failed = 0


def check(title, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  [PASS] {title}" + (f"  {detail}" if detail else ""))
    else:
        _failed += 1
        print(f"  [FAIL] {title}  {detail}")


def auth(tok):
    return {"X-Campus-Token": tok, "Authorization": "Bearer " + tok}


print("=" * 62)
print("  忘记密码（邮箱验证码）契约测试")
print("=" * 62)

with TestClient(app) as client:
    # ------------------------------------------------------------------
    print("\n① 没绑邮箱：这个功能必须明确说「找不回」")
    # ------------------------------------------------------------------
    reset_limits()
    r = client.post("/api/auth/register",
                    json={"username": "forgot-a", "password": "old-pass-123"})
    check("注册 200", r.status_code == 200, str(r.status_code))
    tok = r.json()["access_token"]

    r = client.get("/api/auth/me", headers=auth(tok))
    check("/auth/me 回传 email（空串）", r.json().get("email") == "", str(r.json()))

    r = client.post("/api/auth/forgot/send", json={"email": "nobody@example.com"})
    check("没绑过的邮箱 → 404", r.status_code == 404, str(r.status_code))
    check("文案点明「先在「我的」里填邮箱」", "我的" in r.json().get("detail", ""),
          r.json().get("detail", ""))

    # ------------------------------------------------------------------
    print("\n② 绑定邮箱：统一小写、格式校验、不许抢别人的")
    # ------------------------------------------------------------------
    # 邮箱是账号的找回凭据：改它要当前密码。
    #   不验密码时，「改密码要旧密码」可以绕过 —— 绑自己的邮箱再走找回流程即可。
    r = client.post("/api/auth/email", headers=auth(tok),
                    json={"email": "  Alice@Example.COM "})
    check("★ 不带密码 → 400（不能只凭 token 换邮箱）", r.status_code == 400,
          str(r.status_code))
    r = client.post("/api/auth/email", headers=auth(tok),
                    json={"email": "  Alice@Example.COM ", "password": "wrong-pass"})
    check("★ 密码错 → 400", r.status_code == 400 and "密码" in r.json().get("detail", ""),
          r.json().get("detail", ""))

    r = client.post("/api/auth/email", headers=auth(tok),
                    json={"email": "  Alice@Example.COM ", "password": "old-pass-123"})
    check("绑定 200", r.status_code == 200, str(r.status_code))
    check("存成小写去空白", r.json().get("email") == "alice@example.com", str(r.json()))

    r = client.post("/api/auth/email", headers=auth(tok),
                    json={"email": "not-an-email", "password": "old-pass-123"})
    check("格式不对 → 400", r.status_code == 400, str(r.status_code))

    r = client.post("/api/auth/register",
                    json={"username": "forgot-b", "password": "b-pass-123"})
    tok_b = r.json()["access_token"]
    r = client.post("/api/auth/email", headers=auth(tok_b),
                    json={"email": "alice@example.com", "password": "b-pass-123"})
    check("同一个邮箱不能绑两个账号 → 400", r.status_code == 400, str(r.status_code))

    # ------------------------------------------------------------------
    print("\n③ 发码与校验：错五次作废、重发作废旧码、一次一用")
    # ------------------------------------------------------------------
    reset_limits()
    r = client.post("/api/auth/forgot/send", json={"email": "alice@example.com"})
    body = r.json()
    check("发码 200", r.status_code == 200, str(r.status_code))
    code1 = last_code()
    # 关键断言：验证码**不许**出现在 HTTP 响应里。原为演示模式特意回传的
    #   现在唯一的去处是用户自己的邮箱 —— 这条把"演示模式回来"钉死在这里。
    check("★ 接口响应里没有验证码（只有邮箱拿得到）",
          "demo_code" not in body and "demo" not in body, str(body))
    check("发信被调用，码是 6 位", len(code1) == 6, code1)

    reset_limits()
    for i in range(1, 6):
        r = client.post("/api/auth/forgot/reset",
                        json={"email": "alice@example.com", "code": "000000"
                              if code1 != "000000" else "111111",
                              "new_password": "new-pass-456"})
        detail = r.json().get("detail", "")
        check(f"错码第 {i} 次 → 400", r.status_code == 400, str(r.status_code))
        if i < 5:
            check(f"第 {i} 次提示还剩 {5 - i} 次", f"{5 - i} 次" in detail, detail)
        else:
            check("第 5 次提示次数用完", "用完" in detail, detail)

    r = client.post("/api/auth/forgot/reset",
                    json={"email": "alice@example.com", "code": code1,
                          "new_password": "new-pass-456"})
    check("作废后的正确码也不放行", r.status_code == 400, str(r.status_code))
    check("原因是试错次数太多", "试错次数" in r.json().get("detail", ""),
          r.json().get("detail", ""))

    reset_limits()
    r = client.post("/api/auth/forgot/send", json={"email": "alice@example.com"})
    code2 = last_code()
    check("重新发码拿到新码", len(code2) == 6 and code2 != code1, code2)

    r = client.post("/api/auth/forgot/reset",
                    json={"email": "alice@example.com", "code": code1,
                          "new_password": "new-pass-456"})
    check("旧码不能再用 → 400", r.status_code == 400, str(r.status_code))

    # ------------------------------------------------------------------
    print("\n④ 重设成功：直接登录、旧口令失效、新口令可用")
    # ------------------------------------------------------------------
    reset_limits()
    r = client.post("/api/auth/forgot/reset",
                    json={"email": "alice@example.com", "code": code2,
                          "new_password": "new-pass-456"})
    check("正确码重设 200", r.status_code == 200, str(r.status_code))
    tok_new = r.json().get("access_token", "")
    check("直接回登录 token", bool(tok_new))

    r = client.post("/api/auth/login",
                    json={"username": "forgot-a", "password": "old-pass-123"})
    check("旧口令登录 → 401", r.status_code == 401, str(r.status_code))
    r = client.post("/api/auth/login",
                    json={"username": "forgot-a", "password": "new-pass-456"})
    check("新口令登录 200", r.status_code == 200, str(r.status_code))

    r = client.post("/api/auth/forgot/reset",
                    json={"email": "alice@example.com", "code": code2,
                          "new_password": "another-789"})
    check("同一个码不能用第二次", r.status_code == 400, str(r.status_code))

    # ------------------------------------------------------------------
    print("\n⑤ 换邮箱：旧地址的钥匙立刻作废")
    # ------------------------------------------------------------------
    reset_limits()
    r = client.post("/api/auth/forgot/send", json={"email": "alice@example.com"})
    code3 = last_code()
    check("换邮箱前先要一条码", len(code3) == 6, code3)

    r = client.post("/api/auth/email", headers=auth(tok_new),
                    json={"email": "alice2@example.com", "password": "new-pass-456"})
    check("换绑 200", r.status_code == 200 and r.json().get("email") == "alice2@example.com",
          str(r.json()))

    # 同一邮箱 60 秒只能要一条码（限流），这里验的是"旧地址查不到账号"，
    # 跟限流无关 —— 先把窗口清掉，不要让 429 盖住真正要断言的 404。
    reset_limits()
    r = client.post("/api/auth/forgot/send", json={"email": "alice@example.com"})
    check("旧邮箱已经查不到账号 → 404", r.status_code == 404, str(r.status_code))

    reset_limits()
    r = client.post("/api/auth/forgot/reset",
                    json={"email": "alice2@example.com", "code": code3,
                          "new_password": "another-789"})
    check("发给旧邮箱的码在新地址上无效", r.status_code == 400, str(r.status_code))

    # ------------------------------------------------------------------
    print("\n⑤·五 没配 SMTP：必须 503，不许假装发出去")
    # ------------------------------------------------------------------
    # 演示模式删掉之后，这是唯一的一条"没配就报错"路径。patch 掉配置判断，
    # 不碰真环境变量（Settings 只在启动时读一次）。
    _old_ok = mailer_mod.smtp_configured
    mailer_mod.smtp_configured = lambda: False
    try:
        reset_limits()
        r = client.post("/api/auth/forgot/send", json={"email": "alice2@example.com"})
        detail = r.json().get("detail", "")
        check("503", r.status_code == 503, str(r.status_code))
        check("文案说清是「没配发信邮箱」", "发信邮箱" in detail, detail)
        check("给出去路（扫码登录 / 填 SMTP）", "扫码" in detail and "SMTP" in detail, detail)
        check("★ 响应里依然没有验证码（不会因为是错误就漏出来）",
              "demo_code" not in r.text, r.text[:80])
    finally:
        mailer_mod.smtp_configured = _old_ok

    # ------------------------------------------------------------------
    print("\n⑥ 注销：验证码行跟着删，不留孤儿")
    # ------------------------------------------------------------------
    # httpx 的 delete() 没有 json 参数，要显式用 request()
    r = client.request("DELETE", "/api/auth/account", headers=auth(tok_new),
                       json={"password": "new-pass-456"})
    check("注销 200", r.status_code == 200, str(r.status_code))

    db = get_session_factory()()
    try:
        uid = db.query(User).filter(User.username == "forgot-a").first()
        check("users 行已删除", uid is None)
        left = db.query(EmailCode).filter(EmailCode.email == "alice2@example.com").count()
        check("email_codes 没有残留", left == 0, f"left={left}")
    finally:
        db.close()

# ---------------------------------------------------------------------------
# 静态守卫：示例配置必须默认关演示模式（否则一份示例就能让人重置别人密码）
# ---------------------------------------------------------------------------
print("\n⑦ 配置口径与页面契约")
with open(os.path.join(ROOT, "backend", ".env.example"), encoding="utf-8") as f:
    example = f.read()
# ：演示模式整个删掉，示例里不该再留这个**配置项**。
#   注释里提一句"它已经删除"是有用的历史说明，所以这里查的是带等号的赋值，
#   不是字符串本身 —— 判据要盯住"会不会被读成配置"，而不是"有没有提过"。
check("示例里已经没有这个配置项（演示模式已删除）",
      "EMAIL_CODE_DEBUG=" not in example)
check("示例里写清「两种状态」（真发 / 503），不留第三条路",
      "只有两种状态" in example and "503" in example)
check("示例里写清 QQ 授权码（不是登录密码）", "授权码" in example and "SMTP_HOST=" in example)

with open(os.path.join(ROOT, "backend", "routers", "auth.py"), encoding="utf-8") as f:
    auth_src = f.read()
check("找回密码两个接口都在", '"/forgot/send"' in auth_src and '"/forgot/reset"' in auth_src)
check("发码接口不做「假装已发送」", "这个邮箱还没有绑定账号" in auth_src)
check("换邮箱时作废旧码", "email_code.invalidate(db, user)" in auth_src)

# 用户口径：「找回密码跳新页面」。
#   守两件事：登录页是**链接**跳过去（不是卡内面板），且新页能在未登录时打开。
with open(os.path.join(ROOT, "frontend", "login.html"), encoding="utf-8") as f:
    login_html = f.read()
check("登录页「忘记密码」是链接到 forgot.html",
      'href="forgot.html"' in login_html and 'id="link-forgot"' in login_html)
check("登录页不再有卡内找回面板（pane-reset 已删除）", "pane-reset" not in login_html)

with open(os.path.join(ROOT, "frontend", "js", "login.js"), encoding="utf-8") as f:
    login_js = f.read()
check("login.js 不再持有找回流程", "function showReset" not in login_js and "doReset" not in login_js)

forgot_html = os.path.join(ROOT, "frontend", "forgot.html")
check("forgot.html 存在", os.path.exists(forgot_html))
if os.path.exists(forgot_html):
    with open(forgot_html, encoding="utf-8") as f:
        fh = f.read()
    check("找回页有自己的 h1（读屏有页面标题）", "<h1" in fh)
    check("找回页能返回登录", 'href="login.html"' in fh)
    check("找回页带验证码输入框（one-time-code）", 'autocomplete="one-time-code"' in fh)

with open(os.path.join(ROOT, "frontend", "js", "common.js"), encoding="utf-8") as f:
    common_js = f.read()
check("未登录也能打开找回页（guardGate 放行）", 'page === "forgot.html"' in common_js)
check("找回页不注入「返回主页」（点了会被弹回登录）",
      'page === "forgot.html" || onOwnHome' in common_js)

# ---------------- 配置工具：tools/setup_mail.py ----------------
# 这个脚本替人改 .env，改错就会把 GLM / 高德的 Key 连带写没，或者写错主机端口，
# 表现是「配了但发不出去」。三条：域名推得对、只动那五行、缺项能追加。
print("\n⑥ 配置工具（setup_mail.py）")
import importlib.util                                          # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "setup_mail", os.path.join(ROOT, "tools", "setup_mail.py"))
setup_mail = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(setup_mail)

check("★ 163 / 126 / QQ / Gmail 的主机端口都认得",
      setup_mail.guess_host("a@163.com") == ("smtp.163.com", 465)
      and setup_mail.guess_host("a@126.com") == ("smtp.126.com", 465)
      and setup_mail.guess_host("a@qq.com") == ("smtp.qq.com", 465)
      and setup_mail.guess_host("a@gmail.com") == ("smtp.gmail.com", 465))
check("认不出的域名不乱猜主机（交回默认端口，由主流程提示手填）",
      setup_mail.guess_host("a@some-university.edu.cn")[0] == "")
_src = "GLM_API_KEY=keep-me\nSMTP_HOST=\nSMTP_FROM_NAME=小Y同学\n"
_out = setup_mail.upsert_env(_src, {"SMTP_HOST": "smtp.163.com", "SMTP_PASS": "x" * 16})
check("★ 改 .env 时保留其他 Key（只动 SMTP_ 那几行）",
      "GLM_API_KEY=keep-me" in _out and "SMTP_FROM_NAME=小Y同学" in _out)
check("已有的 SMTP_ 行就地替换，不重复追加",
      _out.count("SMTP_HOST=") == 1 and "SMTP_HOST=smtp.163.com" in _out)
check("原来没有的键追加到末尾", "SMTP_PASS=" + "x" * 16 in _out)

print("\n" + "=" * 62)
print(f"  结论: {_passed} 通过 / {_failed} 失败")
print("=" * 62)
sys.exit(1 if _failed else 0)
