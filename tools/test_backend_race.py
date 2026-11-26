#!/usr/bin/env python3
"""后端「换库 / 并发 / 边界」守卫。

对应这轮实测发现的三个真问题：

1. **并发注册同名 → 500**
   先查重、再插入挡不住并发；唯一索引抛 IntegrityError 没被接住。
   修法：把 IntegrityError 翻成 400（和上面那句「已被注册」同一句）。

2. **入参长度没对齐数据库列宽**
   SQLite 不校验 VARCHAR 长度，300 字课名也能存；MySQL 是
   `1406 Data too long` → 500，而且整批课表都存不进去。
   修法：schema 的 max_length 与 orm 列宽一致。

3. **伴学对话快照可能超过 MySQL TEXT**
   12 条 × 4000 字中文 ≈ 14 万字节，TEXT 只有 65535。
   修法：存入前按 UTF-8 字节裁掉最旧的几条。

跑法：python tools/test_backend_race.py
全程临时库 + 关模型/向量库，不碰 backend/campus_ai.db。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import threading
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="race_")
_db = Path(_tmp) / "race.db"
os.environ["DATABASE_URL"] = "sqlite:///" + _db.as_posix()
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""
os.environ["GLM_API_KEY"] = ""
os.environ["AMAP_WEB_KEY"] = ""
os.environ["SMTP_HOST"] = ""
os.environ["SMTP_USER"] = ""
os.environ["SMTP_PASS"] = ""
os.environ["SEED_DEMO_CONTENT"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

PASS = FAIL = 0
FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        FAILS.append(f"{name} :: {detail}")
        print(f"  FAIL  {name}  ->  {detail}")


def section(t: str) -> None:
    print(f"\n{'=' * 66}\n{t}\n{'=' * 66}")


from fastapi.testclient import TestClient          # noqa: E402
from sqlalchemy.exc import IntegrityError          # noqa: E402
from pydantic import ValidationError               # noqa: E402

from main import app                               # noqa: E402
from database import get_db                        # noqa: E402
from models.schemas import (CourseIn, FeedbackIn, FeedbackReplyIn,   # noqa: E402
                            UserCreate)

# raise_server_exceptions=False：500 会以响应返回，方便断言「不该是 500」
c = TestClient(app, raise_server_exceptions=False)


def register(name, pwd="race123456"):
    return c.post("/api/auth/register", json={"username": name, "password": pwd})


def token_of(name, pwd="race123456"):
    r = c.post("/api/auth/login", json={"username": name, "password": pwd})
    return r.json().get("access_token") if r.status_code == 200 else ""


def H(tok):
    return {"X-Campus-Token": tok}


with c:
    section("① 并发注册：唯一索引拒绝要翻译成 400，不能 500")
    results: list[int] = []
    lock = threading.Lock()

    def _reg():
        # 共用同一个 client：再建 6 个 TestClient 会各自触发一次 lifespan
        # （建表 + 语料入库），测试慢十几秒，而并发性并没有更强。
        r = c.post("/api/auth/register",
                   json={"username": "samerace", "password": "race123456"})
        with lock:
            results.append(r.status_code)

    ts = [threading.Thread(target=_reg) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    check("6 个并发同名注册：恰好 1 个成功", results.count(200) == 1, str(results))
    check("其余全部 400（没有 5xx）",
          all(s in (200, 400) for s in results) and results.count(500) == 0, str(results))
    con = sqlite3.connect(_db)
    n = con.execute("select count(*) from users where username='samerace'").fetchone()[0]
    con.close()
    check("库里只有 1 个同名账号", n == 1, f"{n} 个")

    section("② 唯一索引异常必须被翻译（确定性复现，不靠并发碰运气）")

    class _Boom:
        """commit() 第一次就抛唯一约束冲突，模拟并发抢先插入。"""

        def __init__(self, s):
            self._s, self.fired = s, False

        def __getattr__(self, name):
            return getattr(self._s, name)

        def commit(self):
            if not self.fired:
                self.fired = True
                raise IntegrityError("INSERT INTO users", {}, Exception(
                    "UNIQUE constraint failed: users.username"))
            return self._s.commit()

        def rollback(self):
            return self._s.rollback()

    held = {}

    def _boom_db():
        from database import get_session_factory
        s = get_session_factory()()
        held["s"] = s
        try:
            yield _Boom(s)
        finally:
            s.close()

    app.dependency_overrides[get_db] = _boom_db
    try:
        r = c.post("/api/auth/register",
                   json={"username": "boomuser", "password": "race123456"})
        check("唯一约束冲突 → 400（不是 500）", r.status_code == 400,
              f"{r.status_code} {r.text[:120]}")
        check("文案与「先查重」那条一致", "已被注册" in (r.text or ""), r.text[:120])
    finally:
        app.dependency_overrides.pop(get_db, None)
        if "s" in held:
            held["s"].rollback()
            held["s"].close()

    section("③ 入参长度与数据库列宽一致（MySQL 上超长会 500）")
    base = {"date": "2026-11-24", "name": "高等数学", "start": "08:10", "end": "08:55"}
    limits = [
        ("课程名 64", CourseIn, {**base, "name": "字" * 64}, True),
        ("课程名 65", CourseIn, {**base, "name": "字" * 65}, False),
        ("教师 33", CourseIn, {**base, "teacher": "字" * 33}, False),
        ("教室 65", CourseIn, {**base, "location": "字" * 65}, False),
        ("教学楼 33", CourseIn, {**base, "building": "字" * 33}, False),
        ("周次 129", CourseIn, {**base, "weeks": "1" * 129}, False),
        ("反馈正文 1000", FeedbackIn, {"content": "字" * 1000}, True),
        ("反馈正文 1001", FeedbackIn, {"content": "字" * 1001}, False),
        ("反馈页面 33", FeedbackIn, {"page": "p" * 33}, False),
        ("反馈联系方式 65", FeedbackIn, {"contact": "1" * 65}, False),
        ("管理员回复 1001", FeedbackReplyIn, {"reply": "字" * 1001}, False),
        ("昵称 65", UserCreate, {"username": "nickuser", "password": "race123456",
                                "nickname": "n" * 65}, False),
    ]
    for label, model, kw, should_pass in limits:
        try:
            model(**kw)
            ok = True
            detail = "接受了"
        except ValidationError as e:
            ok = False
            detail = str(e).splitlines()[0][:80]
        check(f"{label} → {'接受' if should_pass else '拒绝'}", ok == should_pass, detail)

    section("④ 伴学对话快照：按字节裁到 MySQL TEXT 装得下")
    tok = token_of("samerace")
    check("拿到登录 token", bool(tok), "")
    big = "计" * 4000
    msgs = [{"role": "user" if i % 2 == 0 else "assistant", "content": big}
            for i in range(12)]
    r = c.put("/api/planner/chat", headers=H(tok), json={"messages": msgs})
    check("12 条 × 4000 字仍保存成功", r.status_code == 200,
          f"{r.status_code} {r.text[:120]}")
    con = sqlite3.connect(_db)
    raw = con.execute("select messages from plan_chats where user_id="
                      "(select id from users where username='samerace')").fetchone()
    con.close()
    stored = raw[0].encode("utf-8") if raw else b""
    check("落库的 JSON ≤ 60000 字节（TEXT 上限 65535）", 0 < len(stored) <= 60_000,
          f"{len(stored)} 字节")
    try:
        parsed = json.loads(raw[0]) if raw else []
        ok_json = isinstance(parsed, list) and all("content" in m for m in parsed)
    except Exception as e:                       # noqa: BLE001
        ok_json, parsed = False, []
    check("裁完仍是合法 JSON、字段完整", ok_json, f"{len(parsed)} 条")

    section("⑤ 并发写同一天心情：不撞唯一约束")
    codes: list[int] = []

    def _mood(m):
        r = c.put("/api/emotion/mood", headers=H(tok),
                  json={"day": "2026-11-24", "mood": m})
        with lock:
            codes.append(r.status_code)

    ts = [threading.Thread(target=_mood, args=(m,)) for m in
          ("happy", "calm", "sad", "tired")]
    [t.start() for t in ts]
    [t.join() for t in ts]
    check("4 个并发全部 200", codes.count(200) == 4, str(codes))
    con = sqlite3.connect(_db)
    uid = con.execute("select id from users where username='samerace'").fetchone()[0]
    rows = con.execute("select count(*) from moods where user_id=? and day=?",
                       (uid, "2026-11-24")).fetchone()[0]
    con.close()
    check("同一天只有 1 行", rows == 1, f"{rows} 行")

print(f"\n{'=' * 66}")
# 结论必须写成运行器认得的格式：`23 通过，0 失败`（数字紧挨「通过」）。
#   写成「通过 23 项，失败 0 项」时，run_all_tests 的 _verdict 抠不到，
#   退化成「出现失败二字 → FAIL」，全绿也会被误判成红。
print(f"{PASS} 通过，{FAIL} 失败")
if FAILS:
    print("\n失败明细：")
    for f in FAILS:
        print("  -", f)
print("=" * 66)
sys.exit(0 if FAIL == 0 else 1)
