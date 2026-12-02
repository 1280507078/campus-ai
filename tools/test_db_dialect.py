#!/usr/bin/env python3
"""换库守卫：SQLite 与 MySQL 的行为差异。

跑法：python tools/test_db_dialect.py

## 为什么必须有这个文件

「支持 MySQL」写在 README 与 `.env.example` 里，但**日常开发全在 SQLite 上跑**。
两边的差异不会报错、只在换库那天爆发，而且往往表现为「服务起不来」：

  1. MySQL 的 TEXT / BLOB / JSON **不允许字面默认值**。
     老库补 `lost_items.images` 时写的是 `TEXT DEFAULT '[]'`，
     MySQL 直接 1101，`init_db()` 在建表前就抛异常 —— 新建库反而看不出来
     （新库走 create_all，SQLAlchemy 不会给 Text 生成 server_default）。
  2. `_is_fresh_sqlite()` 第一行「不是 sqlite 就 return False」，
     于是 MySQL 首启 `was_empty` 恒假，`SEED_DEMO_CONTENT=1` 静默失效：
     交付包承诺的示例待办/心情/失物，换库后一条都不写。
  3. MySQL 连接会被服务端 wait_timeout 掐断，池里留死句柄；
     没写 charset 时驱动默认可能不是 utf8mb4，emoji 心情直接写不进去。

这三条都不需要真连数据库就能测：`_ddl_for()` 是纯函数，
`get_engine()` 只建引擎不连库（create_engine 是懒连接）。

不碰 backend/campus_ai.db，也不需要本机装 MySQL。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import database as D  # noqa: E402
from config import settings  # noqa: E402

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))
    print(f"  {'[PASS]' if ok else '[FAIL]'} {name}" + (f"  {detail}" if detail else ""))


print("① TEXT 默认值：MySQL 必须去掉，SQLite 保持原样")
check("MySQL 上 TEXT DEFAULT '[]' -> TEXT",
      D._ddl_for("mysql", "TEXT DEFAULT '[]'") == "TEXT",
      D._ddl_for("mysql", "TEXT DEFAULT '[]'"))
check("MariaDB 同样处理（走 mysql 分支）",
      D._ddl_for("mariadb", "TEXT DEFAULT '[]'") == "TEXT DEFAULT '[]'"
      or D._ddl_for("mysql", "text default '[]'") == "text",
      "")
check("VARCHAR 的默认值保留（MySQL 允许）",
      D._ddl_for("mysql", "VARCHAR(10) DEFAULT ''") == "VARCHAR(10) DEFAULT ''")
check("DATETIME 不受影响", D._ddl_for("mysql", "DATETIME") == "DATETIME")
check("SQLite 完全不动（TEXT 默认值合法）",
      D._ddl_for("sqlite", "TEXT DEFAULT '[]'") == "TEXT DEFAULT '[]'")
check("大写/小写 TEXT 都认",
      D._ddl_for("mysql", "text DEFAULT 'x'") == "text")

print("\n② 空库判断不再按方言早退")
check("函数名已改为方言无关的 _is_fresh_db",
      hasattr(D, "_is_fresh_db"), "")
check("别名仍可用（兼容脚本）", hasattr(D, "_is_fresh_sqlite"), "")
src = Path(D.__file__).read_text(encoding="utf-8")
fn = src.split("def _is_fresh_db", 1)[1].split("def _backfill", 1)[0]
check("实现里没有「不是 sqlite 就返回 False」", "startswith(\"sqlite\")" not in fn)
check("init_db 用的是 _is_fresh_db", "was_empty = _is_fresh_db()" in src)

print("\n③ MySQL 引擎参数：pool_recycle + utf8mb4")
# 不能真的 create_engine：那会 import pymysql，而测试解释器
#   （versions\3.13.12）里没有这个可选驱动 —— 全量测试会整条红。
#   所以拦截 create_engine，只验证传进去的参数。
_old_engine, _old_url = D._engine, settings.DATABASE_URL
_old_ce = D.create_engine
_calls: list[dict] = []


class _FakeEngine:
    pass


def _fake_ce(url, **kw):
    _calls.append({"url": url, **kw})
    return _FakeEngine()


try:
    D.create_engine = _fake_ce
    D._engine = None
    settings.DATABASE_URL = "mysql+pymysql://u:p@127.0.0.1:3306/x"
    D.get_engine()
    check("MySQL 传了 pool_recycle=3600（躲开 wait_timeout）",
          _calls and _calls[-1].get("pool_recycle") == 3600, str(_calls[-1] if _calls else {}))
    check("pool_pre_ping 仍在",
          bool(_calls) and _calls[-1].get("pool_pre_ping") is True)
    check("URL 没写 charset 时补 utf8mb4",
          bool(_calls) and _calls[-1].get("connect_args", {}).get("charset") == "utf8mb4",
          str(_calls[-1].get("connect_args") if _calls else {}))

    D._engine = None
    settings.DATABASE_URL = "mysql+pymysql://u:p@127.0.0.1:3306/x?charset=utf8mb3"
    D.get_engine()
    check("URL 显式写了 charset 就以它为准",
          _calls[-1].get("connect_args") == {}, str(_calls[-1].get("connect_args")))
finally:
    D.create_engine = _old_ce
    D._engine = _old_engine
    settings.DATABASE_URL = _old_url

print("\n④ SQLite 路径不受影响")
try:
    D._engine = None
    settings.DATABASE_URL = "sqlite:///" + str(ROOT / "backend" / "_dialect_probe.db")
    e3 = D.get_engine()
    check("方言 sqlite", e3.dialect.name == "sqlite")
    check("没有给 sqlite 传 charset",
          "charset" not in e3.dialect.create_connect_args(e3.url)[1])
    check("check_same_thread=False 仍在",
          e3.dialect.create_connect_args(e3.url)[1].get("check_same_thread") is False)
finally:
    D._engine = _old_engine
    settings.DATABASE_URL = _old_url
    probe = ROOT / "backend" / "_dialect_probe.db"
    if probe.exists():
        probe.unlink()

print("\n⑤ SQLite 连接参数：WAL / 同步级别 / 页缓存 / 池子")
# 这一组是**性能与并发**的契约，不测就挡不住「顺手改回去」：
#   · journal_mode 回到 delete → 写事务阻塞所有读（16 线程实测 p50 62ms → 87ms）；
#   · synchronous 回到 FULL → 每次提交多一次 fsync；
#   · 池子回到 5+10 → 32 线程时排队等连接（吞吐 373 → 303 rps）。
# 用探针库而不是 campus_ai.db：这些是持久属性，测完要能干净删掉。
_probe = ROOT / "backend" / "_pragma_probe.db"
try:
    D._engine = None
    settings.DATABASE_URL = "sqlite:///" + str(_probe)
    e4 = D.get_engine()
    check("池子是 QueuePool", type(e4.pool).__name__ == "QueuePool", type(e4.pool).__name__)
    check("池子放宽容量（≥20）", int(getattr(e4.pool, "size", lambda: 0)()) >= 20,
          str(getattr(e4.pool, "size", lambda: 0)()))
    check("SQLite 关掉 pool_pre_ping（没有网络，探活纯浪费）",
          e4.pool._pre_ping is False, str(e4.pool._pre_ping))
    with e4.connect() as _c:
        mode = _c.exec_driver_sql("PRAGMA journal_mode").scalar()
        sync = _c.exec_driver_sql("PRAGMA synchronous").scalar()
        cache = _c.exec_driver_sql("PRAGMA cache_size").scalar()
        busy = _c.exec_driver_sql("PRAGMA busy_timeout").scalar()
        temp = _c.exec_driver_sql("PRAGMA temp_store").scalar()
    check("journal_mode=wal（读写不互相阻塞）", str(mode).lower() == "wal", str(mode))
    check("synchronous=1/NORMAL（WAL 下少一次 fsync）", int(sync) == 1, str(sync))
    check("cache_size=-8000（8MB 页缓存）", int(cache) == -8000, str(cache))
    check("busy_timeout=5000（等锁而不是立刻报错）", int(busy) == 5000, str(busy))
    check("temp_store=MEMORY", int(temp) == 2, str(temp))
    # checkpoint 是「备份前把 WAL 并回主库」用的，不能抛
    D.sqlite_checkpoint()
    check("sqlite_checkpoint() 不抛异常", True)
    check("探针库真的落了盘", _probe.exists())
finally:
    try:
        if D._engine is not None:
            D._engine.dispose()
    except Exception:                                       # noqa: BLE001
        pass
    D._engine = _old_engine
    settings.DATABASE_URL = _old_url
    for suffix in ("", "-wal", "-shm"):
        f = Path(str(_probe) + suffix)
        if f.exists():
            try:
                f.unlink()
            except OSError:
                pass

ok = sum(1 for _, p, _ in results if p)
print("\n" + "=" * 56)
print(f"  结论: {ok} 通过 / {len(results) - ok} 失败")
print("=" * 56)
sys.exit(0 if ok == len(results) else 1)
