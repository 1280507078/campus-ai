#!/usr/bin/env python3
"""注销清除的随机化测试（多轮、多种数据形态，反复验证「删干净」）。

跑法：python tools/test_account_purge_fuzz.py [--seed 12345]

## 为什么用随机

注销的清除逻辑要面对的是「表有多少张、每张有多少行、用户有几个」都不固定的
真实库。手写一两个用例只能覆盖写用例时想到的形状；这里每轮随机生成
账号数、每张表的行数、向量条数、昵称与课程名，再随机决定注销顺序，
用来兜住「某张表漏了」「只删了一部分」「连别人的一起删了」这三类事故。

每轮固定检查同一组不变量（断言数量固定，便于文档引用）：
  1. 被注销账号在**每一张**带 user_id 的表里都是 0 行；
  2. 它的 users 行不存在；
  3. 其它账号的行数与注销前**完全一致**（不误删）；
  4. 它在向量库（内存假实现）里的条目为 0，其它 scope 不受影响；
  5. 向量删除失败时整体回滚：账号与数据原样保留，重试后能删干净；
  6. 注销后新建账号（SQLite 会复用 id）拿不到任何旧数据。

⚠️ 全程用临时库 + 内存向量库，不碰 backend/campus_ai.db，也不联网。
"""
from __future__ import annotations

import datetime as dt
import os
import random
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"

_TMP_DB = Path(tempfile.gettempdir()) / "campus_ai_purge_fuzz.db"
if _TMP_DB.exists():
    _TMP_DB.unlink()
os.environ["DATABASE_URL"] = "sqlite:///" + _TMP_DB.as_posix()
os.environ["QDRANT_URL"] = ""          # 不联网；向量库用下面的 FakeVectors
os.environ["QDRANT_API_KEY"] = ""
sys.path.insert(0, str(BACKEND))

from database import get_session_factory, init_db          # noqa: E402
from models.orm import User                               # noqa: E402
from services.user_purge import (PurgeIncomplete, purge_account,  # noqa: E402
                                 residue_report, user_models)

_passed = 0
_failed = 0
_seed = 0


def check(title: str, cond: bool, detail: str = "") -> None:
    global _passed, _failed
    if cond:
        _passed += 1
    else:
        _failed += 1
        print(f"  [FAIL] {title}  {detail}")


def note(text: str) -> None:
    print(f"  {text}")


# ---------------------------------------------------------------------------
# 随机造数：不关心每张表具体字段，按列类型生成合法值
# ---------------------------------------------------------------------------
def _value_for(col, rng: random.Random, tag: str):
    try:
        py = col.type.python_type
    except Exception:                       # noqa: BLE001  JSON 等没有 python_type
        py = None
    if py is int:
        return rng.randint(1, 9999)
    if py is bool:
        return rng.choice([True, False])
    if py is float:
        return round(rng.uniform(0, 100), 2)
    if py is str:
        return f"{tag}-{rng.randint(10000, 99999)}"
    if py is dt.datetime:
        return dt.datetime.utcnow()
    if py is dt.date:
        return dt.date.today()
    if py is dt.time:
        return dt.time(rng.randint(6, 20), 0)
    if col.name in ("messages", "result", "result_json", "factors", "answers"):
        return []
    return None


def insert_rows(db, model, uid: int, n: int, rng: random.Random) -> int:
    """往一张表里塞 n 行（唯一约束撞了就跳过），返回实际插入数。"""
    made = 0
    for i in range(n):
        vals = {}
        for col in model.__table__.columns:
            if col.primary_key:
                continue
            if col.name == "user_id":
                vals[col.name] = uid
                continue
            if col.foreign_keys:
                continue                    # 其它外键（食堂等）不在本测试范围
            if col.nullable:
                continue
            if col.default is not None or col.server_default is not None:
                continue
            vals[col.name] = _value_for(col, rng, f"{model.__tablename__}{i}")
        # 保证 (user_id, date, slot_order) 这类唯一约束不互相撞
        for col in model.__table__.columns:
            if col.name == "date":
                vals[col.name] = f"2026-01-{(i % 28) + 1:02d}"
            if col.name == "slot_order":
                vals[col.name] = i
        try:
            with db.begin_nested():
                db.execute(model.__table__.insert().values(**vals))
            made += 1
        except Exception:                   # noqa: BLE001 唯一约束/类型不符：跳过
            continue
    return made


class FakeVectors:
    """内存版向量库：scope -> [文本]。只实现注销用到的两个语义。"""

    def __init__(self):
        self.data: dict = {}

    def add(self, scope: str, n: int, rng: random.Random) -> None:
        self.data.setdefault(scope, []).extend(f"m{i}-{rng.randint(1, 999)}" for i in range(n))

    def counts(self) -> dict:
        return {k: len(v) for k, v in self.data.items() if v}

    def purge(self, uid: int, scope: str) -> bool:
        self.data.pop(scope, None)
        return True

    def purge_fail(self, uid: int, scope: str) -> bool:
        return False

    def total(self) -> int:
        return sum(len(v) for v in self.data.values())


def snapshot(db, models, users) -> dict:
    """(uid, 表名) -> 行数，用来核对「别人的数据没被动」。"""
    out = {}
    for u in users:
        uid = int(u.id)
        for m in models:
            out[(uid, m.__tablename__)] = db.query(m).filter(m.user_id == uid).count()
    return out


def main() -> int:
    global _seed
    if "--seed" in sys.argv:
        _seed = int(sys.argv[sys.argv.index("--seed") + 1])
    else:
        _seed = int.from_bytes(os.urandom(4), "little")
    rng = random.Random(_seed)

    print("=" * 62)
    print(f"  注销清除 · 随机化测试（seed={_seed}）")
    print("=" * 62)

    init_db()
    sf = get_session_factory()
    models = user_models()
    table_names = [m.__tablename__ for m in models]

    # ---- 静态不变量 -------------------------------------------------------
    check("自动发现至少覆盖 4 张表", len(models) >= 4, ",".join(table_names))
    check("漏过的 feedback 已在清单里", "feedback" in table_names)
    check("清单不含 users 自己", "users" not in table_names)
    auth_src = (BACKEND / "routers" / "auth.py").read_text(encoding="utf-8")
    check("注销走统一的 purge_account", "purge_account(db, user" in auth_src)
    check("注销不再手写删除清单", "for model in (Course, ChatSession, Assessment)" not in auth_src)
    note(f"表清单：{', '.join(table_names)}")

    vec = FakeVectors()
    ROUNDS = 12
    for rd in range(1, ROUNDS + 1):
        users = []
        with sf() as db:
            # 1) 随机造 3 个账号，每个账号随机造各表数据
            for k in range(3):
                u = User(username=f"fuzz{rd}_{k}_{rng.randint(1000, 9999)}",
                         hashed_password="x", nickname=f"同学{k}",
                         memory_scope=uuid.uuid4().hex)
                db.add(u)
                db.commit()
                db.refresh(u)
                for m in models:
                    insert_rows(db, m, int(u.id), rng.randint(0, 4), rng)
                vec.add(u.memory_scope, rng.randint(0, 5), rng)
                users.append(u)
            db.commit()

            before = snapshot(db, models, users)
            scopes = {int(u.id): u.memory_scope for u in users}
            vec_before = vec.counts()
            alive = set(scopes)
            tables = [m.__tablename__ for m in models]

            # 2) 随机顺序全部注销
            order = users[:]
            rng.shuffle(order)
            for u in order:
                uid = int(u.id)
                purge_account(db, u, vector_purge=vec.purge)
                left = residue_report(db, uid)
                check(f"R{rd} uid={uid} 每张表 0 行", all(v == 0 for v in left.values()),
                      str({k: v for k, v in left.items() if v}))
                check(f"R{rd} uid={uid} users 行已删",
                      db.query(User).filter(User.id == uid).first() is None)
                alive.discard(uid)
                after = {(oid, t): db.query(m).filter(m.user_id == oid).count()
                         for oid in alive for m, t in zip(models, tables)}
                check(f"R{rd} uid={uid} 未误删别人",
                      all(after[(oid, t)] == before[(oid, t)]
                          for oid in alive for t in tables))
                check(f"R{rd} uid={uid} 向量已清且别人的还在",
                      vec.counts().get(scopes[uid], 0) == 0
                      and all(vec.counts().get(scopes[oid], 0) == vec_before.get(scopes[oid], 0)
                              for oid in alive))

            # 3) 每 4 轮做一次「向量删除失败」注入：必须整体回滚
            if rd % 4 == 0:
                u = User(username=f"fail{rd}_{rng.randint(1000, 9999)}",
                         hashed_password="x", nickname="失败注入",
                         memory_scope=uuid.uuid4().hex)
                db.add(u)
                db.commit()
                db.refresh(u)
                for m in models:
                    insert_rows(db, m, int(u.id), rng.randint(1, 3), rng)
                vec.add(u.memory_scope, rng.randint(1, 3), rng)
                db.commit()
                uid = int(u.id)
                baseline = residue_report(db, uid)
                try:
                    purge_account(db, u, vector_purge=vec.purge_fail)
                    check(f"R{rd} 向量失败应抛错", False, "没有抛 PurgeIncomplete")
                except PurgeIncomplete:
                    check(f"R{rd} 向量失败抛 PurgeIncomplete", True)
                check(f"R{rd} 失败后数据原样保留", residue_report(db, uid) == baseline,
                      str(residue_report(db, uid)))
                check(f"R{rd} 失败后账号仍存在",
                      db.query(User).filter(User.id == uid).first() is not None)
                check(f"R{rd} 失败后向量未被清掉", vec.counts().get(u.memory_scope, 0) > 0)
                # 重试成功
                purge_account(db, u, vector_purge=vec.purge)
                check(f"R{rd} 重试后删干净",
                      all(v == 0 for v in residue_report(db, uid).values())
                      and vec.counts().get(u.memory_scope, 0) == 0)

            # 4) id 复用：注销后新建账号（SQLite 会复用 id）不能捡到旧数据
            new_u = User(username=f"reuse{rd}_{rng.randint(1000, 9999)}",
                         hashed_password="x", nickname="新同学",
                         memory_scope=uuid.uuid4().hex)
            db.add(new_u)
            db.commit()
            db.refresh(new_u)
            check(f"R{rd} 新账号各表为空",
                  all(v == 0 for v in residue_report(db, int(new_u.id)).values()))
            check(f"R{rd} 新账号向量为空",
                  vec.counts().get(new_u.memory_scope, 0) == 0
                  and new_u.memory_scope not in scopes.values())

        if rd % 3 == 0:
            note(f"第 {rd}/{ROUNDS} 轮完成（当前假向量库共 {vec.total()} 条）")

    # ---- 审计导出文件的保留期 -------------------------------------------
    import time as _time
    from services import data_export as DX
    tmp_exp = Path(tempfile.mkdtemp(prefix="purge_export_"))
    old_f = tmp_exp / "old.json"
    new_f = tmp_exp / "new.json"
    old_f.write_text("{}", encoding="utf-8")
    new_f.write_text("{}", encoding="utf-8")
    os.utime(old_f, (_time.time() - 40 * 86400,) * 2)
    DX.EXPORT_DIR = tmp_exp
    removed = DX.purge_expired(30)
    check("超过 30 天的导出被清理", removed == 1 and not old_f.exists(), f"removed={removed}")
    check("未过期的导出保留", new_f.exists())
    check("保留天数=0 时不清", DX.purge_expired(0) == 0 and new_f.exists())

    try:
        sf.dispose()
        if _TMP_DB.exists():
            _TMP_DB.unlink()
    except Exception:                       # noqa: BLE001
        pass

    print("\n" + "=" * 62)
    print(f"  结论: {_passed} 通过 / {_failed} 失败  （seed={_seed}，可复现）")
    print("=" * 62)
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
