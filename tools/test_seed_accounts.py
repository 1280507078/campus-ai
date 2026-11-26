#!/usr/bin/env python3
"""默认账号（管理员 + 演示账号）的契约测试。

跑法：python tools/test_seed_accounts.py

## 为什么需要这组测试

启动时自动建的两个账号，规则必须**完全一致**，否则很容易出现三种偏差：

  1. **只建了一个**：管理员有、演示账号没有（或反过来），于是「今天有课吗」
     「排一份复习计划」在新装的包上无从演示 —— 首屏一片空态；
  2. **每次启动都重写**：密码被改回默认、演示账号被学生改过的课表被覆盖，
     等于「重启即还原」，用户改动全白费；
  3. **演示账号被当成新用户**：登录就弹首次引导，一层遮罩盖住要讲的功能。

★ 2026-11-24 起「账号」与「内容」分家：`seed_demo` **只建账号**，
  示例课表/待办/失物等一律归 `SEED_DEMO_CONTENT`（默认关）。
  交付包装完应该只有两个空账号，不能带任何测试数据 —— 这条也在这里钉住。

本测试同时钉住：两个账号都建、只在不存在时建、默认不带任何示例内容、
用户自己加的数据重启后不被覆盖、隔离键非空且互不相同。
"""
import os
import sys
import tempfile

_tmp = tempfile.mkdtemp(prefix="seed_accounts_")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_tmp, "seed.db").replace(os.sep, "/")
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""
os.environ["AMAP_WEB_KEY"] = ""
os.environ["GLM_API_KEY"] = ""
os.environ["ADMIN_USERNAME"] = "admin"
os.environ["ADMIN_PASSWORD"] = "pwd-admin-seed-test"
os.environ["DEMO_USERNAME"] = "demo"
os.environ["DEMO_PASSWORD"] = "pwd-demo-seed-test"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

from datetime import date, timedelta                             # noqa: E402

from fastapi.testclient import TestClient                        # noqa: E402
from main import app                                             # noqa: E402
from database import get_session_factory, init_db                # noqa: E402
from models.orm import Course, Todo, User                         # noqa: E402
from routers.auth import hash_pwd, verify_pwd                    # noqa: E402
from seed import seed_demo                                       # noqa: E402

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


def session():
    return get_session_factory()()


def read(rel):
    raw = open(os.path.join(ROOT, rel), "rb").read()
    return raw.decode("utf-8", "replace")


def auth(tok):
    return {"X-Campus-Token": tok, "Authorization": "Bearer " + tok}


# ----------------------------------------------------------------
print("\n① 首次启动：两个默认账号都要建出来")
# ----------------------------------------------------------------
with TestClient(app) as client:          # 进上下文才会跑 lifespan -> init_db
    db = session()
    admin = db.query(User).filter(User.username == "admin").first()
    demo = db.query(User).filter(User.username == "demo").first()

    check("管理员账号已创建", admin is not None)
    check("演示账号已创建", demo is not None)
    check("管理员标了 is_admin", bool(admin and admin.is_admin))
    check("演示账号**不是**管理员", bool(demo and not demo.is_admin))
    check("演示账号有昵称", bool(demo and demo.nickname), demo.nickname if demo else "")

    # ------------------------------------------------------------
    print("\n② 账号与内容分家：默认不带任何示例数据")
    # ------------------------------------------------------------
    # 交付包默认 SEED_DEMO_CONTENT=0，装完只有两个账号：
    #   课表空、待办空、失物空。用户拿到的是一个干净系统，不是一份测试数据。
    rows = (db.query(Course).filter(Course.user_id == demo.id).all()) if demo else []
    check("演示账号的课表是空的（不再预置 7 门课）", len(rows) == 0, f"{len(rows)} 条")
    todos = (db.query(Todo).filter(Todo.user_id == demo.id).all()) if demo else []
    check("演示账号没有预置待办", len(todos) == 0, f"{len(todos)} 条")

    # ------------------------------------------------------------
    print("\n③ 首次引导口径：演示账号不弹，管理员要弹")
    # ------------------------------------------------------------
    check("演示账号已标记看过引导", bool(demo and demo.guide_seen_at))
    check("管理员未标记（首次登录要看到引导）",
          bool(admin and admin.guide_seen_at is None))

    # ------------------------------------------------------------
    print("\n④ 向量隔离键：两个账号都要有，且不能相同")
    # ------------------------------------------------------------
    check("管理员 memory_scope 非空", bool(admin and admin.memory_scope))
    check("演示账号 memory_scope 非空", bool(demo and demo.memory_scope))
    check("两个 scope 不重复",
          bool(admin and demo and admin.memory_scope != demo.memory_scope))

    # ------------------------------------------------------------
    print("\n⑤ 登录与视图边界（走真实接口）")
    # ------------------------------------------------------------
    r = client.post("/api/auth/login", json={"username": "demo",
                                             "password": "pwd-demo-seed-test"})
    check("演示账号能登录", r.status_code == 200, str(r.status_code))
    dtok = (r.json() or {}).get("access_token", "") if r.status_code == 200 else ""
    check("演示账号拿到 token", bool(dtok))

    me = client.get("/api/auth/me", headers=auth(dtok)).json() if dtok else {}
    check("/auth/me 里 guide_seen 为 true（不弹引导）", me.get("guide_seen") is True, str(me))
    check("/auth/me 里 is_admin 为 false", me.get("is_admin") is False, str(me))

    tt = client.get("/api/planner/timetable", headers=auth(dtok))
    check("课表接口可用且为空（新装的包就该是空的）", tt.status_code == 200 and
          len((tt.json() or {}).get("courses", [])) == 0,
          str(tt.status_code))

    r = client.get("/api/admin/stats", headers=auth(dtok))
    check("演示账号进不了管理接口（403）", r.status_code == 403, str(r.status_code))

    r = client.post("/api/auth/login", json={"username": "admin",
                                             "password": "pwd-admin-seed-test"})
    atok = (r.json() or {}).get("access_token", "") if r.status_code == 200 else ""
    ame = client.get("/api/auth/me", headers=auth(atok)).json() if atok else {}
    check("管理员 /auth/me 里 guide_seen 为 false（要弹）",
          ame.get("guide_seen") is False, str(ame))
    check("管理员 /auth/me 里 is_admin 为 true", ame.get("is_admin") is True, str(ame))

    # ------------------------------------------------------------
    print("\n⑥ 幂等：第二次启动不重建、不重置")
    # ------------------------------------------------------------
    demo.nickname = "改过的昵称"
    # 顺便把密码也改掉：重启后如果被按配置重写，这两种改动都会消失
    demo.hashed_password = hash_pwd("changed-by-user-1")
    # 再让用户自己排一门课：这是「重启不能覆盖用户数据」最直接的证据。
    #   原先这条靠「示例课表 7 条还在」间接验证，现在账号里本来就没课
    #   必须自己写一条进去才测得出来。
    _mon = date.today() - timedelta(days=date.today().weekday())
    db.add(Course(user_id=demo.id, date=_mon.isoformat(), type="course",
                  slot_order=1, start_time="08:00", end_time="08:45",
                  name="用户自己加的课", weeks=""))
    db.commit()
    uid_before = demo.id
    db.close()

    init_db()                       # 再跑一次启动初始化

    db = session()
    demo2 = db.query(User).filter(User.username == "demo").first()
    check("账号没有被重建（id 不变）", bool(demo2 and demo2.id == uid_before),
          f"{demo2.id if demo2 else None} / {uid_before}")
    check("改过的昵称没被覆盖", bool(demo2 and demo2.nickname == "改过的昵称"),
          demo2.nickname if demo2 else "")
    check("改过的密码没被重置回配置值",
          bool(demo2 and verify_pwd(demo2.hashed_password, "changed-by-user-1")
               and not verify_pwd(demo2.hashed_password, "pwd-demo-seed-test")))
    # 用户自己排的一门课：重启后必须原样还在，而且不能凭空多出示例课。
    check("用户自己加的课没被覆盖（仍是 1 条）",
          db.query(Course).filter(Course.user_id == uid_before).count() == 1,
          str(db.query(Course).filter(Course.user_id == uid_before).count()))
    check("重启不会补上示例课表",
          db.query(Course).filter(Course.user_id == uid_before).count() != 7)
    check("用户总数没有多出来", db.query(User).count() == 2,
          str(db.query(User).count()))

    # ------------------------------------------------------------
    print("\n⑦ 配置留空 = 不建账号（不会留下空口令账号）")
    # ------------------------------------------------------------
    from config import settings
    old_name, old_pwd = settings.DEMO_USERNAME, settings.DEMO_PASSWORD
    settings.DEMO_USERNAME, settings.DEMO_PASSWORD = "demo_off", ""
    made = seed_demo(db)
    settings.DEMO_USERNAME, settings.DEMO_PASSWORD = old_name, old_pwd
    check("演示口令留空时不建号", made == 0)
    check("确实没有建出 demo_off",
          db.query(User).filter(User.username == "demo_off").first() is None)
    db.close()


print(f"\n结论：{_passed} 通过，{_failed} 失败\n")
sys.exit(1 if _failed else 0)
