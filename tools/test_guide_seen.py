#!/usr/bin/env python3
"""首次引导「该不该弹」的契约测试。

跑法：python tools/test_guide_seen.py

## 为什么需要这组测试

「看过就只弹一次」这条判断很容易写成三种错法，而且都不会报错：

  1. **只看 localStorage**：换手机、清缓存、换浏览器后同一个账号又被当成新用户，
     每换一台设备就弹一遍；
  2. **老账号全弹**：引导是新加的功能，库里所有老账号都没有标记 ——
     上线后人人被拦一层，有课表有记录的用户会以为系统坏了；
  3. **「刚登录」标记只看有没有**、不看多久以前：登录后把页面挂一小时再翻页，
     引导突然盖上来，用户不知道它在说什么。

本测试把「服务端权威标记」「老账号按数据回填」「刚登录有时效」「隐私模式兜底」
逐条钉住，并验证一个账号的标记不会影响另一个账号。
"""
import os
import sys
import tempfile

_tmp = tempfile.mkdtemp(prefix="guide_seen_")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_tmp, "guide.db").replace(os.sep, "/")
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""
os.environ["AMAP_WEB_KEY"] = ""
os.environ["GLM_API_KEY"] = ""
os.environ["ADMIN_USERNAME"] = ""
os.environ["ADMIN_PASSWORD"] = ""
os.environ["DEMO_USERNAME"] = ""
os.environ["DEMO_PASSWORD"] = ""

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

from fastapi.testclient import TestClient                      # noqa: E402
from main import app                                           # noqa: E402
from database import get_session_factory, _backfill_guide_seen  # noqa: E402
from models.orm import ChatSession, Feedback, User              # noqa: E402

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


def read(rel):
    """按 UTF-8 读；schema.sql 在部分分支里是 GBK 存的，不能一刀切。"""
    raw = open(os.path.join(ROOT, rel), "rb").read()
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def auth(tok):
    return {"X-Campus-Token": tok, "Authorization": "Bearer " + tok}


print("=" * 60)
print("  首次引导「该不该弹」契约测试")
print("=" * 60)

# ---------------------------------------------------------------------------
print("\n① 新账号：没看过 -> 记一次 -> 跨请求生效")
# ---------------------------------------------------------------------------
with TestClient(app) as client:
    r = client.post("/api/auth/register",
                    json={"username": "guide-new", "password": "guide-pass-1"})
    check("注册 200", r.status_code == 200, str(r.status_code))
    tok = r.json()["access_token"]
    H = auth(tok)

    r = client.get("/api/auth/me", headers=H)
    body = r.json()
    check("/auth/me 回传 guide_seen", "guide_seen" in body, str(body))
    check("新账号 guide_seen = False", body.get("guide_seen") is False, str(body.get("guide_seen")))

    r = client.post("/api/auth/guide-seen", headers=H)
    check("记录接口 200", r.status_code == 200, str(r.status_code))
    check("回传 ok", r.json().get("ok") is True, str(r.json()))

    r = client.get("/api/auth/me", headers=H)
    check("记过之后 guide_seen = True", r.json().get("guide_seen") is True,
          str(r.json().get("guide_seen")))

    r = client.post("/api/auth/guide-seen", headers=H)
    check("重复记录幂等（仍 200）", r.status_code == 200, str(r.status_code))

    # 另一个账号不能被带着一起标成看过
    r2 = client.post("/api/auth/register",
                     json={"username": "guide-other", "password": "guide-pass-2"})
    H2 = auth(r2.json()["access_token"])
    check("另一个账号仍是 False",
          client.get("/api/auth/me", headers=H2).json().get("guide_seen") is False)

    r = client.post("/api/auth/guide-seen")
    check("未登录不能记录（401）", r.status_code == 401, str(r.status_code))

# ---------------------------------------------------------------------------
print("\n② 老库补列：有数据的账号回填「看过」，没数据的保留引导")
# ---------------------------------------------------------------------------
db = get_session_factory()()
try:
    no_data = User(username="legacy-empty", hashed_password="x", nickname="空账号")
    with_data = User(username="legacy-used", hashed_password="x", nickname="老用户")
    fb_only = User(username="legacy-fb", hashed_password="x", nickname="提过反馈")
    db.add_all([no_data, with_data, fb_only])
    db.commit()
    db.add(ChatSession(user_id=with_data.id, messages=[]))
    db.add(Feedback(user_id=fb_only.id, content="只用过反馈"))
    db.commit()

    marked = _backfill_guide_seen(db)
    db.expire_all()
    no_data = db.query(User).filter(User.username == "legacy-empty").first()
    with_data = db.query(User).filter(User.username == "legacy-used").first()
    fb_only = db.query(User).filter(User.username == "legacy-fb").first()
    check("有数据的账号被标成看过", with_data.guide_seen_at is not None)
    check("只提交过反馈也算用过", fb_only.guide_seen_at is not None)
    check("没数据的账号保留 NULL（还该看引导）", no_data.guide_seen_at is None)
    check("只标记了有数据的两个", marked == 2, str(marked))

    check("再跑一次不会改已标记的账号",
          _backfill_guide_seen(db) == 0)
finally:
    db.close()

from database import _ensure_columns  # noqa: E402
check("列已存在时不再补列（不会每次启动都回填）",
      "users.guide_seen_at" not in _ensure_columns())

# ---------------------------------------------------------------------------
print("\n③ 管理员账号：也要能记「看过」（管理端有自己的导览）")
# ---------------------------------------------------------------------------
from routers.auth import create_token, hash_pwd            # noqa: E402

db = get_session_factory()()
try:
    admin = User(username="guide-admin", hashed_password=hash_pwd("admin-pass-1"),
                 nickname="管理员", is_admin=True)
    db.add(admin)
    db.commit()
    aid = admin.id
finally:
    db.close()

HA = auth(create_token(aid))
with TestClient(app) as client:
    body = client.get("/api/auth/me", headers=HA).json()
    check("管理员 /auth/me 带 is_admin", body.get("is_admin") is True, str(body))
    check("管理员初始 guide_seen = False", body.get("guide_seen") is False,
          str(body.get("guide_seen")))

    r = client.post("/api/auth/guide-seen", headers=HA)
    check("管理员记录接口 200（不因身份被拒）", r.status_code == 200, str(r.status_code))

    check("管理员看过状态落库（guide_seen_at 非空）",
          client.get("/api/auth/me", headers=HA).json().get("guide_seen") is True)

db = get_session_factory()()
try:
    row = db.query(User).filter(User.username == "guide-admin").first()
    first_at = row.guide_seen_at
    check("库里确实写了时间戳", first_at is not None)
finally:
    db.close()

with TestClient(app) as client:
    client.post("/api/auth/guide-seen", headers=HA)

db = get_session_factory()()
try:
    row = db.query(User).filter(User.username == "guide-admin").first()
    check("重复记录不刷新时间戳（幂等）", row.guide_seen_at == first_at,
          f"{row.guide_seen_at} vs {first_at}")
finally:
    db.close()

# ---------------------------------------------------------------------------
print("\n④ 静态契约：服务端权威 + 前端只认「刚登录这几分钟」")
# ---------------------------------------------------------------------------
orm_src = read("backend/models/orm.py")
check("User 模型有 guide_seen_at", "guide_seen_at = Column" in orm_src)
check("schema.sql 有该列", "guide_seen_at" in read("backend/schema.sql"))

db_src = read("backend/database.py")
check("补列清单含 guide_seen_at", '("guide_seen_at", "DATETIME")' in db_src)
check("_ensure_columns 回传本次补了哪些列", "return added" in db_src)
check("只在补列那一次回填",
      'if "users.guide_seen_at" in added_cols:' in db_src and "_backfill_guide_seen(db)" in db_src)

auth_src = read("backend/routers/auth.py")
check("记录接口存在", '@router.post("/guide-seen")' in auth_src)
check("/auth/me 带上 guide_seen", '"guide_seen":' in auth_src)

js = read("frontend/js/common.js")
check("前端以服务端布尔值为准（false 也压过本机旧标记）",
      'typeof u.guide_seen === "boolean"' in js)
check("关闭引导时写服务端", '"/auth/guide-seen"' in js)
check("刚登录标记存时间戳", "String(Date.now())" in js)
check("刚登录有有效期", "GUIDE_FRESH_MS" in js and "age < GUIDE_FRESH_MS" in js)
check("隐私模式用 sessionStorage 兜底", "sessionStorage.getItem(guideSeenKey())" in js)
check("标记键优先用 id、退到用户名", "u.username" in js)
check("管理端有独立步骤，不再整段跳过",
      'nav a[href="admin-data.html"]' in js and 'nav a[href="admin-feedback.html"]' in js
      and "if (me && me.is_admin) return;" not in js)

# ---------------------------------------------------------------------------
print("\n" + "=" * 60)
print(f"  结论: {_passed} 通过 / {_failed} 失败")
print("=" * 60)
sys.exit(1 if _failed else 0)
