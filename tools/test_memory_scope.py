#!/usr/bin/env python3
"""向量记忆隔离（memory_scope）的契约测试。

跑法：python tools/test_memory_scope.py

## 为什么需要这组测试

注销账号后若 Qdrant 里的向量没删掉，新注册的账号（昵称完全不同）
第一次情绪对话就会"记得"前一个人的内容。根因有两条：

  1. 注销时的云端删除失败被「失败不阻塞注销」吞掉；
  2. 向量按 `users.id` 隔离，而 `users.id` 没有 AUTOINCREMENT，
     注销后会被下一个注册的人复用 —— 于是旧向量"认"了新账号。

修复分两层，缺一不可：
  · **隔离键换掉**：注册时生成随机 `memory_scope`，检索/删除都按它来。
    随机串不复用，删除失败最多留一份查不到的孤儿数据，不会串号。
  · **删除必须确认**：注销时删不干净就中止（503），SQLite 不动。

本测试固定上述每一条，防止以后"顺手简化"时又退回按 user_id 隔离。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"

# ★ 先改环境再 import backend 模块（settings 在导入时就实例化）
_TMP_DB = Path(tempfile.gettempdir()) / "campus_ai_scope_test.db"
if _TMP_DB.exists():
    _TMP_DB.unlink()
os.environ["DATABASE_URL"] = "sqlite:///" + _TMP_DB.as_posix()
os.environ["QDRANT_URL"] = ""          # 不碰云端：本测试只验契约与本地迁移
os.environ["QDRANT_API_KEY"] = ""
sys.path.insert(0, str(BACKEND))

from database import get_session_factory, init_db, _backfill_memory_scope  # noqa: E402
from models.orm import User                                                 # noqa: E402
from services import qdrant as Q                                            # noqa: E402

_passed = 0
_failed = 0


def check(title: str, cond: bool, detail: str = "") -> None:
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  [PASS] {title}" + (f"  {detail}" if detail else ""))
    else:
        _failed += 1
        print(f"  [FAIL] {title}  {detail}")


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


print("=" * 60)
print("  向量记忆隔离（memory_scope）契约测试")
print("=" * 60)

# ---------------------------------------------------------------------------
print("\n① 数据库：users 表必须有隔离键，且老账号能回填")
# ---------------------------------------------------------------------------
orm_src = read(BACKEND / "models" / "orm.py")
check("User 模型声明 memory_scope 列", "memory_scope = Column" in orm_src)

db_src = read(BACKEND / "database.py")
check("_ensure_columns 给老库补 users.memory_scope",
      '"users"' in db_src and "memory_scope" in db_src, "ALTER TABLE 路径")
check("init_db 会回填隔离键", "_backfill_memory_scope(db)" in db_src)
check("回填函数存在", "def _backfill_memory_scope" in db_src)

init_db()
sf = get_session_factory()

with sf() as db:
    # 模拟"老库"：直接建一个 scope 为空的账号
    legacy = User(username="legacy_user", hashed_password="x", nickname="老账号",
                  memory_scope="")
    fresh = User(username="fresh_user", hashed_password="x", nickname="新账号",
                 memory_scope="")
    db.add_all([legacy, fresh])
    db.commit()

    filled = _backfill_memory_scope(db)
    db.refresh(legacy)
    db.refresh(fresh)
    check("回填补到了空键账号", filled >= 2, f"补了 {filled} 个")
    check("回填值是 32 位十六进制", len(legacy.memory_scope) == 32,
          legacy.memory_scope[:8] + "…")
    check("两个账号的隔离键不同", legacy.memory_scope != fresh.memory_scope)
    check("回填幂等：再跑一次不重复写", _backfill_memory_scope(db) == 0)
    check("回填后值保持不变", len(legacy.memory_scope) == 32)

    # 注册路径：新账号必须自带随机键（源码断言 —— 注册走 API，这里不启服务）
    auth_src = read(BACKEND / "routers" / "auth.py")
    check("注册时生成 memory_scope", "memory_scope=uuid.uuid4().hex" in auth_src)
    check("注册兜底清理带 scope",
          "delete_user_memory_sync(int(user.id), scope=user.memory_scope)" in auth_src)
    check("登录时补老账号隔离键", "_ensure_memory_scope(user, db)" in auth_src)

# ---------------------------------------------------------------------------
print("\n② 注销：必须删干净才允许继续（不能被 try 吞掉）")
# ---------------------------------------------------------------------------
check("注销把 scope 传给删除",
      "delete_user_memory_sync(uid_, scope=scope_)" in auth_src)
check("注销走统一的全表清除", "purge_account(db, user" in auth_src)
check("注销统计向量条数也带 scope",
      "count_user_memory(uid, scope=mem_scope)" in auth_src)
check("删除失败时中止注销（503）",
      "账号数据清理未完成" in auth_src and "status_code=503" in auth_src)
check("注销不再吞异常放行",
      "注销时清空向量记忆失败（不影响账号注销）" not in auth_src)

# ---------------------------------------------------------------------------
print("\n③ Qdrant：按 scope 隔离，没有 scope 就 fail-closed")
# ---------------------------------------------------------------------------
q_src = read(BACKEND / "services" / "qdrant.py")
check("写入时带 memory_scope", '"memory_scope": scope' in q_src)
check("检索过滤 memory_scope", 'key="memory_scope"' in q_src)
check("无 scope 时检索直接返回空",
      'if not query or not scope or not is_configured():' in q_src, "fail-closed")
check("无 scope 时不写入记忆",
      'if not text or not scope or not is_configured():' in q_src)
check("删除同时按 scope 与 user_id 兜底",
      "filters.append" in q_src and "user_id" in q_src and "memory_scope" in q_src)
check("删除后逐条 count 验证", "remaining += int(getattr(res" in q_src)
check("给 memory_scope 建 payload 索引",
      '"memory_scope", PayloadSchemaType.KEYWORD' in q_src)

# 行为断言：未配置 Qdrant 时，两个入口都不能抛异常
try:
    import asyncio
    r1 = asyncio.run(Q.search_memory(1, "测试", dim=2048, scope=""))
    r2 = asyncio.run(Q.add_memory(1, "测试", dim=2048, scope=""))
    check("无 scope 检索返回 []", r1 == [])
    check("无 scope 写入返回 False", r2 is False)
except Exception as e:  # noqa: BLE001
    check("无 scope 调用不抛异常", False, f"{type(e).__name__}: {e}")

# ---------------------------------------------------------------------------
print("\n④ 情绪对话：检索/写入都传当前账号的 scope")
# ---------------------------------------------------------------------------
emo_src = read(BACKEND / "routers" / "emotion.py")
check("检索传 scope", "search_memory(user.id, data.message, dim=EMBED_DIM," in emo_src
                      and "scope=user.memory_scope" in emo_src)
check("写入传 scope", emo_src.count("scope=user.memory_scope") >= 3,
      f"出现 {emo_src.count('scope=user.memory_scope')} 次")

# ---------------------------------------------------------------------------
print("\n⑤ 前端：注销/换号后学业规划缓存也要清")
# ---------------------------------------------------------------------------
js = read(FRONTEND / "js" / "common.js")
check("清理前缀包含 plan_", 'startsWith("plan_")' in js)
check("清理入口包含 emotion_ / timetable_",
      'startsWith("emotion_")' in js and 'startsWith("timetable_")' in js)

# ---------------------------------------------------------------------------
print("\n⑥ 参考 DDL 与代码一致")
# ---------------------------------------------------------------------------
schema = (BACKEND / "schema.sql").read_bytes().decode("gbk")
check("schema.sql users 表有 memory_scope", "memory_scope" in schema)
check("schema.sql users 表有 is_admin", "is_admin" in schema)

# 清理测试库
try:
    sf.dispose()
    if _TMP_DB.exists():
        _TMP_DB.unlink()
except Exception:  # noqa: BLE001
    pass

print("\n" + "=" * 60)
print(f"  结论: {_passed} 通过 / {_failed} 失败")
print("=" * 60)
sys.exit(1 if _failed else 0)
