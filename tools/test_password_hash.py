"""口令存储：新账号必须存哈希，既有数据库中的明文账号要能登录并自动升级。

## 为什么必须钉住

改哈希最怕的不是「算错」，而是「把人锁在门外」：

  · 新注册写进去的是哈希，登录却还拿 `== 明文` 比 -> 全员登不上；
  · 既有数据库中已是明文的账号，改动后直接拒绝 -> 存量用户全部无法登录；
  · 改密码 / 注销还按明文比对 -> 用户改不了密码，也注销不掉。

这三条都在下面的用例里。最后一条「哈希不等于明文」是底线：
它一旦回退，库文件被拷走就等于密码泄露。

跑法：python tools/test_password_hash.py
"""
import os
import sys
import tempfile

_tmp = tempfile.mkdtemp(prefix="pwd_")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_tmp, "pwd.db")
os.environ["GLM_API_KEY"] = ""
os.environ["QDRANT_URL"] = ""
os.environ["AMAP_WEB_KEY"] = ""
os.environ["ADMIN_USERNAME"] = ""
os.environ["ADMIN_PASSWORD"] = ""
os.environ["DEMO_USERNAME"] = ""
os.environ["DEMO_PASSWORD"] = ""

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from fastapi.testclient import TestClient          # noqa: E402
from main import app                               # noqa: E402
from database import get_session_factory           # noqa: E402
from models.orm import User                        # noqa: E402
from routers.auth import hash_pwd, verify_pwd      # noqa: E402

_pass = _fail = 0


def check(name, ok, detail=""):
    global _pass, _fail
    if ok:
        _pass += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        _fail += 1
        print(f"  [FAIL] {name}  {detail}")


def stored(name):
    db = get_session_factory()()
    try:
        u = db.query(User).filter(User.username == name).first()
        return u.hashed_password if u else None
    finally:
        db.close()


print("== 1. 纯函数：哈希形状与校验 ==")
h = hash_pwd("abc12345")
check("带算法前缀", h.startswith("pbkdf2_sha256$"), h[:30])
check("不等于明文", h != "abc12345")
check("同一个口令两次哈希不同（有随机盐）", h != hash_pwd("abc12345"))
check("正确口令通过", verify_pwd(h, "abc12345"))
check("错误口令不通过", not verify_pwd(h, "abc1234"))
check("空口令不通过", not verify_pwd(h, ""))
check("损坏的记录不通过", not verify_pwd("pbkdf2_sha256$xx$bad$zz", "abc12345"))
check("老明文记录可通过（兼容）", verify_pwd("oldplain", "oldplain"))
check("老明文记录错口令不通过", not verify_pwd("oldplain", "nope"))

print("\n== 2. 注册后库里是哈希 ==")
with TestClient(app) as client:
    r = client.post("/api/auth/register", json={"username": "alice", "password": "alice-pass-1"})
    check("注册 200", r.status_code == 200, str(r.status_code))
    s = stored("alice")
    check("库里不是明文", s != "alice-pass-1", str(s)[:40])
    check("库里是标准哈希", str(s).startswith("pbkdf2_sha256$"), str(s)[:40])

    print("\n== 3. 登录：新哈希 / 老明文 / 错口令 ==")
    r = client.post("/api/auth/login", json={"username": "alice", "password": "alice-pass-1"})
    check("新账号能登录", r.status_code == 200, str(r.status_code))
    r = client.post("/api/auth/login", json={"username": "alice", "password": "wrong-pass"})
    check("错口令 401", r.status_code == 401, str(r.status_code))

    # 直接塞一条「历史遗留的明文账号」
    db = get_session_factory()()
    db.add(User(username="legacy", hashed_password="legacy-pass-9", nickname="老用户"))
    db.commit()
    db.close()
    check("既有数据确实为明文", stored("legacy") == "legacy-pass-9", str(stored("legacy")))

    r = client.post("/api/auth/login", json={"username": "legacy", "password": "legacy-pass-9"})
    check("老明文账号还能登进来", r.status_code == 200, str(r.status_code))
    s = stored("legacy")
    check("登录后自动升级成哈希", str(s).startswith("pbkdf2_sha256$"), str(s)[:40])
    r = client.post("/api/auth/login", json={"username": "legacy", "password": "legacy-pass-9"})
    check("升级后再登一次仍可", r.status_code == 200, str(r.status_code))

    print("\n== 4. 改密码 ==")
    tok = r.json()["access_token"]
    H = {"Authorization": "Bearer " + tok, "X-Campus-Token": tok}
    r = client.post("/api/auth/password",
                    json={"old_password": "wrong", "new_password": "new-pass-88"}, headers=H)
    check("原密码错 -> 400", r.status_code == 400, str(r.status_code))
    r = client.post("/api/auth/password",
                    json={"old_password": "legacy-pass-9", "new_password": "new-pass-88"}, headers=H)
    check("改密码 200", r.status_code == 200, str(r.status_code))
    r = client.post("/api/auth/login", json={"username": "legacy", "password": "legacy-pass-9"})
    check("旧密码失效", r.status_code == 401, str(r.status_code))
    r = client.post("/api/auth/login", json={"username": "legacy", "password": "new-pass-88"})
    check("新密码可登录", r.status_code == 200, str(r.status_code))

    print("\n== 5. 注销要验密码 ==")
    tok = r.json()["access_token"]
    H = {"Authorization": "Bearer " + tok, "X-Campus-Token": tok}
    r = client.request("DELETE", "/api/auth/account",
                       json={"password": "wrong"}, headers=H)
    check("密码错不能注销", r.status_code == 400, str(r.status_code))
    check("账号还在", stored("legacy") is not None)
    r = client.request("DELETE", "/api/auth/account",
                       json={"password": "new-pass-88"}, headers=H)
    check("密码对可以注销", r.status_code == 200, str(r.status_code))
    check("账号已删除", stored("legacy") is None)

print(f"\n合计：{_pass} 通过，{_fail} 失败")
sys.exit(1 if _fail else 0)
