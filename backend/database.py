"""数据库引擎与会话。开发期可用 Navicat Premium 连接 DATABASE_URL 管理表结构。

默认使用 SQLite（零配置，开箱即跑）。要用 MySQL 只需在 .env 里设置：
    DATABASE_URL=mysql+pymysql://root:密码@127.0.0.1:3306/campus_ai?charset=utf8mb4

引擎采用「懒加载」：create_engine 不在 import 时执行，否则配置错误会在
模块导入阶段就抛异常，导致启动期的友好提示没机会打印出来。
"""
import re
import sys

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base
from config import BASE_DIR, settings

Base = declarative_base()

_engine = None
_SessionLocal = None


def _mysql_connect_args(url: str) -> dict:
    """MySQL 连接参数：URL 没写 charset 时补 utf8mb4。

    心情日历存的是 emoji。驱动默认 charset 不一定是 utf8mb4（mysqlclient
      默认 latin1），写 emoji 会直接报 `Incorrect string value` —— 而
      SQLite 上永远看不到这个问题。URL 里显式写了 charset 的以 URL 为准。
    """
    if "charset" in (url or "").lower():
        return {}
    return {"charset": "utf8mb4"}


def _tune_sqlite(engine) -> None:
    """给 SQLite 连接打一组 pragma（MySQL 不走这里）。

    ## 为什么要动默认值

    SQLite 出厂配置是「单机单进程、磁盘很慢」时代的保守值：
    `journal_mode=delete` + `synchronous=FULL`。落到这个项目上就是——

      · **一次写入 = 两次 fsync**（写 journal、写主库、删 journal），
        而 fsync 在普通 SSD 上是 0.2~2 ms/次；
      · `delete` 模式下**写事务持有 RESERVED 锁时会挡住所有读**（只有
        `EXCLUSIVE` 才完全挡，但提交那一下确实要独占）。管理页每 10 秒落一次
        `metric_minutes`、学生随手勾待办，都会在这期间把别人的课表/待办请求
        卡住 —— 单发同一接口只有 2~3ms，16 线程混合负载（约 12% 写）p50 却是
        63ms、p95 110ms，差的那几十毫秒就是这把锁排出来的。

    ## 改了什么

    - `journal_mode=WAL`：读写不再互相阻塞（多个读 + 一个写并发），
      提交只追加 WAL 而不改主库，fsync 次数从 2 次降到 1 次。
      **这是持久属性**，写在库文件头里，一次设置永久生效。
    - `synchronous=NORMAL`：WAL 下只保证「进程崩溃不丢已提交事务」，
      断电可能丢最后几条 —— 对「课表 / 待办 / 心情」这类数据可接受，
      换来的是每次提交少一次 fsync。`FULL` 在这套硬件上是纯粹的等待。
    - `cache_size=-8000`：页缓存 2MB → 8MB。整套库现在不到 1MB，
      相当于把全库常驻内存，重复查询不再读盘；池子放宽到 40 条连接后，
      每条都 8MB 也只是「上限」，实际按访问到的页惰性分配。
    - `temp_store=MEMORY`：聚合/排序的临时表放内存（管理页那几条
      `GROUP BY` / `UNION ALL` 会用到）。
    - `busy_timeout=5000`：拿不到锁时等 5 秒再报错，而不是立刻
      `database is locked`（Python 驱动默认也是 5 秒，这里显式写出来，
      换驱动 / 换连接池时不会悄悄变成 0）。

    ## 为什么不顺手开 `foreign_keys`

    见 `get_engine()` 里那段注释：全项目的级联删除都是手写的，
    现在开外键会让「先删父行再删子行」的既有顺序直接报错。

    ## 失败怎么办

    WAL 在部分网络盘 / 只读挂载上建不起来（`database is locked` 或
    `disk I/O error`）。这里逐条 try，失败就退回原配置并打一行提示 ——
    性能优化不能变成「换个环境就起不来」。设不上 WAL 时其余 pragma 仍然有效。
    """
    from sqlalchemy import event

    stmts = (
        ("journal_mode", "PRAGMA journal_mode=WAL"),
        ("synchronous", "PRAGMA synchronous=NORMAL"),
        ("cache_size", "PRAGMA cache_size=-8000"),
        ("temp_store", "PRAGMA temp_store=MEMORY"),
        ("busy_timeout", "PRAGMA busy_timeout=5000"),
    )
    failed: list[str] = []
    # journal_mode 是**持久属性**（写进库文件头），只需要在第一条连接上设一次。
    #   每条新连接都执行一次的话，正好撞上别人在写就会抛 "database is locked"，
    #   而它已经生效了 —— 白等一次锁，还刷一行假警告。
    state = {"wal_pending": True, "warned": False}

    def _on_connect(dbapi_conn, _record):        # noqa: ANN001 —— SQLAlchemy 回调签名
        cur = dbapi_conn.cursor()
        try:
            for name, sql in stmts:
                if name == "journal_mode":
                    if not state["wal_pending"]:
                        continue
                    state["wal_pending"] = False
                try:
                    cur.execute(sql)
                except Exception:                # noqa: BLE001 —— 单条失败不影响其余
                    failed.append(name)
        finally:
            cur.close()
        # 只提示一次：真设不上（网络盘 / 只读挂载）时用户要知道「性能退回了」，
        #   但不能每条连接都刷一行。
        if failed and not state["warned"]:
            state["warned"] = True
            print(f"[提示] SQLite 未能设置 {', '.join(failed)}（会退回默认配置，"
                  f"功能不受影响）；常见原因是库文件在网络盘或只读挂载上。",
                  file=sys.stderr, flush=True)

    event.listen(engine, "connect", _on_connect)


def sqlite_checkpoint() -> None:
    """把 WAL 里的内容并回主库文件（非 SQLite 或失败时静默跳过）。

    谁需要调用它：**任何「直接复制 campus_ai.db 文件」的地方**。
      WAL 模式下最近的提交可能还只在 `campus_ai.db-wal` 里，
      只 `copy2` 主库会得到一份「少了最后几条」的备份 ——
      备份看起来成功、数据却是上一次的，比备份失败更难发现。
      `_reset_if_stale_package` 包更新前留备份就是这个场景。
    """
    engine = _engine
    if engine is None or engine.dialect.name != "sqlite":
        return
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    except Exception as e:                       # noqa: BLE001
        print(f"[提示] WAL checkpoint 失败（备份可能缺最后几条）："
              f"{type(e).__name__}: {e}", flush=True)


def get_engine():
    """首次调用时创建引擎（懒加载，便于统一捕获配置错误）。"""
    global _engine
    if _engine is None:
        url = settings.resolved_database_url()   # 相对路径 -> 基于 backend 目录的绝对路径
        # SQLite 需要 check_same_thread=False，否则多线程下会报线程限制
        connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
        kw: dict = {"pool_pre_ping": True}
        if url.startswith("mysql"):
            # MySQL 的连接会被服务端 wait_timeout（默认 8 小时）单方面掐断，
            #   池子里留下的是死句柄。pool_pre_ping 能在**取出时**发现并重连，
            #   但每次都要多一次往返；pool_recycle 让连接用满 1 小时就换掉，
            #   两者配合才是「既不断线、也不每次都探活」。
            kw["pool_recycle"] = 3600
            connect_args.update(_mysql_connect_args(url))
        else:
            # ---- SQLite 的池与探活 ----
            # 默认池是 5 + 溢出 10 = 最多 15 条。uvicorn 的线程池默认 40 个线程，
            #   16 线程混合负载时 15 条够用，32 线程就开始排队等连接
            #   （实测吞吐从 353 rps 掉到 303 rps，p50 从 49ms 涨到 102ms）。
            #   SQLite 的连接就是「一个文件句柄 + 一点页缓存」，加池子几乎不要钱，
            #   所以放宽到 20 + 溢出 20，让并发读（WAL 下互不阻塞）真正并行。
            kw.update(pool_size=20, max_overflow=20, pool_timeout=15)
            # SQLite 没有网络，连接不会像 MySQL 那样被服务端单方面掐断，
            #   每一次 pre_ping 都只是一次没必要的 `SELECT 1` 往返；
            #   放到这个量级（每请求 1~3 次取连接）就是白烧的几个百分点。
            kw["pool_pre_ping"] = False
        # 这里**没有**开 `PRAGMA foreign_keys=ON`，是有意的：
        #   ORM 里那些 ondelete="CASCADE" 在 SQLite 默认关闭外键时确实不生效，
        #   全项目的级联删除都是**手写**的（delete_item、purge_account 里都能看到）。
        #   现在补开这个 pragma 会让「先删父行再删子行」的既有代码顺序反过来报错，
        #   而且历史库里已经存在孤儿行，一开就会在删除时炸。
        #   所以维护规则是：**新增带子表的删除路径，必须显式删子表**；
        #   修的那处（注销时别人的认领申请）就是漏了这一步。
        _engine = create_engine(url, connect_args=connect_args, **kw)
        if url.startswith("sqlite"):
            # WAL / 缓存 / busy_timeout —— 理由见 _tune_sqlite 的注释。
            # 放在 create_engine 之后、任何连接被取出之前。
            _tune_sqlite(_engine)
    return _engine


def get_session_factory():
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=get_engine())
    return _SessionLocal


def get_db():
    db = get_session_factory()()
    try:
        yield db
    finally:
        db.close()


def init_db():
    """首次运行建表并写入 6:00-23:00 空白时间槽（开发期用；生产建议用 Alembic 迁移）。"""
    import models.orm  # noqa: F401 确保模型被注册
    _reset_if_stale_package()  # 换了一份新的压缩包 -> 丢掉上一份留下的老库
    was_empty = _is_fresh_db()       # 建表前判断：是不是一个全新的空库（两种方言都适用）
    added_cols = _ensure_columns()   # 老库补新列（SQLite 没有自动迁移）
    Base.metadata.create_all(bind=get_engine())
    _ensure_indexes()                # 老库补唯一索引（create_all 只建表，不改老表）
    from seed import (seed_time_slots, migrate_course_dates, polish_slot_labels,
                      seed_canteens, seed_admin, seed_demo, seed_demo_content)
    db = get_session_factory()()
    try:
        seed_time_slots(db)
        polish_slot_labels(db)     # 老库节次名去掉「第」字
        migrate_course_dates(db)   # 旧 day 数据补 date
        seed_canteens(db)          # 食堂 + 档口（参考数据，以 data/canteens.json 为准）
        # 管理员账号（用户名/密码见 config.ADMIN_USERNAME / ADMIN_PASSWORD）。
        # 放在最后：它依赖 users 表已建好，且不该影响任何参考数据的写入。
        seed_admin(db)
        # 演示账号（config.DEMO_USERNAME / DEMO_PASSWORD）与管理员同一套规则：
        # 只在不存在时创建，已存在则不动密码与课表。放在管理员之后、回填之前，
        # 让它的 memory_scope 也走同一条回填路径（否则演示账号的记忆存不进去）。
        seed_demo(db)
        # 示例内容（待办 / 心情 / 失物招领 / 反馈 / 对话…）—— **只在全新库上写**，
        # 而且要 .env 里 SEED_DEMO_CONTENT=1（交付包设 1，开发机默认 0）。
        # 用 was_empty 而不是"demo 有没有数据"：用户在演示账号里删掉待办之后
        # 重启，不该又被塞回一份。放在 _backfill_memory_scope 之前，
        # 让这里新建的 xuezhang 也走同一条回填路径。
        if was_empty and bool(getattr(settings, "SEED_DEMO_CONTENT", True)):
            seed_demo_content(db)
        # 老库补列后 memory_scope 是空串 —— 必须回填随机隔离键，
        # 否则这些账号的情绪记忆既写不进也查不到（检索端 fail-closed）。
        _backfill_memory_scope(db)
        # 首次引导这一列是后加的：只在**这一次补列**时给老账号补「看过」。
        # 有数据的账号上线后突然被新手指引拦住会以为系统坏了；没有数据的账号
        # 本质上还是新用户，应该看到引导。
        if "users.guide_seen_at" in added_cols:
            _backfill_guide_seen(db)
        # 顺便清「传了图但没发布」的孤儿文件（>24 小时且没人引用）。
        # 只跑一次，失败不影响启动 —— 见 lostfound_images.cleanup_orphans。
        try:
            from services import lostfound_images
            _n = lostfound_images.cleanup_orphans(db)
            if _n:
                print(f"[维护] 清理未引用的失物招领图片 {_n} 个")
        except Exception as e:                     # noqa: BLE001
            print(f"[提示] 图片清理跳过（不影响启动）：{type(e).__name__}: {e}")
    finally:
        db.close()
    _write_package_marker()

    if was_empty:
        print("\n" + "=" * 58)
        print("[提示] 检测到数据库是新建的：里面只有启动时内置的账号")
        print("       （管理员 / 演示账号，见 config.py），还没有你自己注册的账号。")
        print("       已注册账号无法登录时，通常是 campus_ai.db 被删除或换了位置")
        print("       —— 这个文件就是账号数据的全部。")
        print("       重新注册一个账号即可继续使用。")
        print("=" * 58 + "\n")


# =====================================================================
# 包更新检测（不自动删库）
# ---------------------------------------------------------------------
# 自动删库的风险高于它解决的问题：重新发布会让源码 mtime 变化，被判定成
#   「换了包」，已注册账号随之清空；浏览器里还留着旧 token，每个请求都 401，
#   表现为「一直登录不了」。本机把安装包解压到原目录同样会静默丢掉
#   课表与情绪记录。因此这里只提示、不删除。
#
#   现在的行为：
#     · 默认什么都不删 —— 把旧库**另存一份备份**（campus_ai.db.bak-<旧标识>），
#       并明确告诉用户数据和备份在哪、想从零开始该怎么做；
#     · 只有显式设了 CAMPUS_RESET_DB=1 才真的删库重建（给确实要干净环境的人）。
#   一句话：数据只在用户亲手要求时才消失。
#
# 只在使用默认 SQLite 时涉及这段；配了 MySQL 的属于自己管数据，一律不动。
# =====================================================================


def _env_truthy(name: str) -> bool:
    import os
    return (os.environ.get(name, "") or "").strip().lower() in ("1", "true", "yes", "on")


# 包标识：用「核心源码最后修改时间」代表这一份包的版本，比手写版本号可靠。
def _package_id() -> str:
    """用核心源码的最新修改时间当作这一份包的标识。"""
    import os
    files = [
        BASE_DIR / "main.py",
        BASE_DIR / "models" / "schemas.py",
        BASE_DIR / "models" / "orm.py",
        BASE_DIR / "seed.py",
    ]
    newest = 0.0
    for f in files:
        try:
            newest = max(newest, os.path.getmtime(f))
        except OSError:
            pass
    return str(int(newest))


def _marker_path():
    return BASE_DIR / ".package_marker"


def _audit_before_reset(old: str, cur: str) -> None:
    """包更新前的「数据输出」：把**全部**库数据 + 向量库数据打印出来并落一份 JSON。

    这里**必须自己吞异常**：导出只是"观测手段"，绝不能因为导出失败
       就把包更新流程带崩（那是用新故障换掉旧手段）。
    用同步调用，**不要**在这里 `asyncio.run()` —— 本函数是在 FastAPI 的
       lifespan 里被调用的，那时事件循环已经在跑，会直接抛
       "cannot be called from a running event loop"。
    """
    try:
        from services import data_export
        data_export.audit_all(f"检测到新压缩包（包标识 {old} -> {cur}）")
    except Exception as e:                                   # noqa: BLE001
        print(f"[警告] 包更新前的数据输出失败（不影响包更新本身）：{type(e).__name__}: {e}",
              flush=True)


def _clear_vector_store() -> None:
    """清空向量库（Qdrant）的全部记忆。失败只警告，不阻断清库流程。"""
    try:
        from services import qdrant as memory
        result = memory.clear_all_memory()
        if result.get("skipped"):
            print("[提示] 未配置 Qdrant，向量库无需清理。", flush=True)
        elif result.get("ok"):
            print(f"[提示] 向量库已一并清空（原有向量 {result.get('before')} 条）。", flush=True)
        else:
            print(f"[警告] 清空向量库失败：{result.get('error')}；"
                  "数据库已清，向量可能残留，请手动处理。", flush=True)
    except Exception as e:                                   # noqa: BLE001
        print(f"[警告] 清空向量库时出错（库已清）：{type(e).__name__}: {e}", flush=True)


def _reset_if_stale_package():
    """包标识变化时：默认**保留数据并另存备份**；只有 CAMPUS_RESET_DB=1 才真删库。"""
    if not settings.resolved_database_url().startswith("sqlite"):
        return                                    # MySQL 不动
    db_file = BASE_DIR / "campus_ai.db"
    if not db_file.exists():
        return                                    # 本来就没有，没必要处理

    marker = _marker_path()
    try:
        old = marker.read_text(encoding="utf-8").strip() if marker.exists() else ""
    except OSError:
        old = ""
    cur = _package_id()

    # 包标识未变（old == cur），或原包没留标记、无从判断（not old）—— 都不动。
    if not old or old == cur:
        return

    # 包标识确实变了。**先把库里有什么输出出来**。
    #   范围 = 「全部」：包更新这条路要么清库、要么整份换掉，
    #   而"删掉了什么、涉及哪些账号"必须留下痕迹 —— 库被重建、账号全没时，
    #   用户侧只表现为"登录不上"，事后无从追溯。
    _audit_before_reset(old, cur)

    if _env_truthy("CAMPUS_RESET_DB"):
        try:
            # 顺序：先丢连接池，再删文件。
            #   Windows 上只要还有连接占着这个文件，unlink 就会失败（WinError 32），
            #   而失败被下面的 except OSError 接住后只打一句「请手动删除」——
            #   表现为清库没有真正生效，实际一条没删。开了 WAL 之后还多两个旁文件
            #   （-wal / -shm），更必须先放开句柄。
            get_engine().dispose()
            db_file.unlink()
            for suffix in ("-wal", "-shm"):
                side = db_file.with_name(db_file.name + suffix)
                if side.exists():
                    side.unlink()
            print("\n" + "=" * 58)
            print("[提示] 你设了 CAMPUS_RESET_DB=1，已按你的要求清空本地数据库。", flush=True)
            print("       现在是一套全新环境，重新注册账号即可开始使用。", flush=True)
            print("       想保留数据就删掉这个环境变量再启动。", flush=True)
            # 清库必须**连向量库一起清**。
            #   为什么不能只清 SQLite：users.id 没有 AUTOINCREMENT，清库后
            #   第一个注册的用户会拿到 id=1，而 id=1 的历史向量还躺在 Qdrant 里，
            #   新用户直接检索到**上一个人的隐私片段**（auth.py 注销账号时
            #   反复强调的同一个理由，只是"清库"这条路更容易被忘掉）。
            _clear_vector_store()
            print("=" * 58 + "\n")
        except OSError as e:
            print(f"[警告] 想清空既有数据库但失败了：{e}。"
                  f"请手动删除 {db_file} 后重启。", flush=True)
        return

    import shutil
    backup = BASE_DIR / f"campus_ai.db.bak-{old}"
    saved = False
    try:
        # WAL 模式下最近提交可能还在 -wal 里，先并回主库再复制，
        # 否则备份出来的是一份「少了最后几条」的数据。
        sqlite_checkpoint()
        if not backup.exists():
            shutil.copy2(db_file, backup)
        saved = True
    except OSError as e:
        print(f"[警告] 想给既有数据库留备份但没成功：{e}（数据本身没有被改动）。", flush=True)

    print("\n" + "=" * 58)
    print("[提示] 检测到安装包已更新。", flush=True)
    print("       为**不丢数据**，现有账号 / 课表 / 情绪记录继续沿用，没有清空。", flush=True)
    if saved:
        print(f"       旧库另存了一份备份：{backup.name}", flush=True)
        print("       （确认新环境没问题后，这个备份可以手动删除。）", flush=True)
    print("       想从零开始：删掉 backend/campus_ai.db 再启动，", flush=True)
    print("       或者设环境变量 CAMPUS_RESET_DB=1 启动一次。", flush=True)
    print("=" * 58 + "\n")


def _write_package_marker():
    try:
        _marker_path().write_text(_package_id(), encoding="utf-8")
    except OSError:
        pass


def _is_fresh_db() -> bool:
    """建表**之前**：这个库是不是完全空的（SQLite / MySQL 同一套判断）。

    判断依据与方言无关：库里一张表都没有 = 全新库。
      若按方言提前返回（非 SQLite 即 False），MySQL 下 `was_empty` 恒假，
      `SEED_DEMO_CONTENT=1` 会静默失效，首启的示例待办 / 心情 / 失物不会写入。
    """
    from sqlalchemy import inspect
    try:
        return not inspect(get_engine()).get_table_names()
    except Exception:
        return False


# 兼容别名（脚本或文档可能按这个名字找）
_is_fresh_sqlite = _is_fresh_db


def _backfill_memory_scope(db) -> int:
    """给还没有隔离键的账号补一个随机 memory_scope（幂等）。

    `users.id` 会被复用，不能当向量记忆的隔离键；scope 在注册时生成、
    终身不变、跨账号不重复。老库补列后该字段是空串，这里一次性补齐。
    返回补了几个，方便启动日志核对。
    """
    import uuid

    from models.orm import User

    rows = db.query(User).filter(
        (User.memory_scope == None) | (User.memory_scope == "")  # noqa: E711
    ).all()
    for u in rows:
        u.memory_scope = uuid.uuid4().hex
    if rows:
        db.commit()
    return len(rows)


def _backfill_guide_seen(db) -> int:
    """老库第一次补上 guide_seen_at 时，把**已经有数据**的账号标记为「看过」。

    为什么按数据判断而不是一律标成看过：
      · 有课表 / 对话 / 测评的老账号，早就过了「第一次进来」的阶段，
        上线后突然弹一层新手指引只会让人以为系统坏了；
      · 注册了但一条数据都没有的账号，本质上还是新用户，应该看到引导。

    只在补列那一次调用（见 init_db）；每次启动都跑会把新用户误标成看过。
    返回标记了几个，方便启动日志核对。
    """
    from datetime import datetime

    from models.orm import (Assessment, ChatSession, Course, Feedback,
                            Mood, PlanChat, Todo, User)

    used = set()
    for model in (Course, ChatSession, Assessment, Feedback, Mood, PlanChat, Todo):
        for (uid,) in db.query(model.user_id).distinct().all():
            if uid is not None:
                used.add(int(uid))
    if not used:
        return 0
    # 分块更新：IN (...) 的参数个数在部分数据库上有上限，一次塞进去会在
    # 用户量大的库上直接报错 —— 这条路径只在补列时跑一次，优先多几条语句。
    total = 0
    ids = sorted(used)
    for i in range(0, len(ids), 500):
        total += db.query(User).filter(
            User.id.in_(ids[i:i + 500]),
            User.guide_seen_at.is_(None),
        ).update({User.guide_seen_at: datetime.utcnow()}, synchronize_session=False) or 0
    if total:
        db.commit()
    return int(total)


def _ensure_indexes() -> list[str]:
    """补唯一索引（`create_all` 只建不存在的表，不会给老表加约束）。

    `lost_claims(item_id, user_id)` 必须唯一：
      申请入口是「先查有没有 → 没有再插」，双击发布按钮或两个并发请求
      会同时通过检查，插出两条一模一样的申请。应用层挡不住并发，
      边界只能由数据库来划。

    老库里如果已经有重复行，先留最新的一条再建索引 —— 否则 CREATE 会失败，
    而失败会被静默吞掉（这个函数只返回补了哪些，不抛异常）。
    """
    from sqlalchemy import inspect as _inspect, text

    engine = get_engine()
    try:
        if "lost_claims" not in set(_inspect(engine).get_table_names()):
            return []
    except Exception as e:                    # noqa: BLE001
        print(f"[提示] 检查 lost_claims 失败，跳过索引维护：{type(e).__name__}: {e}", flush=True)
        return []

    done: list[str] = []
    dialect = engine.dialect.name
    try:
        with engine.begin() as conn:
            if dialect == "sqlite":
                has = conn.execute(text(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='index' AND name='uq_lost_claim_item_user'"
                )).fetchone()
            elif dialect in ("mysql", "mariadb"):
                # 不能一律查 sqlite_master：MySQL 下这张表不存在，
                #   语句当场报错 → 启动失败；而 main.py 会把它误报成「数据库连接不上」，
                #   用户去查密码查服务，越查越远。MySQL 查 information_schema。
                has = conn.execute(text(
                    "SELECT index_name FROM information_schema.statistics "
                    "WHERE table_schema = DATABASE() "
                    "  AND table_name = 'lost_claims' "
                    "  AND index_name = 'uq_lost_claim_item_user' LIMIT 1"
                )).fetchone()
            else:
                has = None
            if has:
                return done

            # 老库里的重复行必须先清掉，否则 CREATE UNIQUE INDEX 会失败。
            # 保留哪一条：**优先 accepted**。
            #   留 MAX(id) 会删掉「已通过、双方已互见联系方式」的那条，
            #   留下重复提交的 applied，申请人手里的联系方式就会消失。
            #   三步走：accepted 组内去重 → 有 accepted 的组删掉其余 → 剩下的留最大 id。
            #   子查询都套一层派生表：MySQL 不允许 DELETE 时直接 SELECT 同一张表。
            n1 = conn.execute(text(
                "DELETE FROM lost_claims WHERE status='accepted' AND id NOT IN ("
                "  SELECT MAX(id) FROM ("
                "    SELECT id, item_id, user_id, status FROM lost_claims) t"
                "  WHERE t.status='accepted' GROUP BY t.item_id, t.user_id)"
            )).rowcount
            n2 = conn.execute(text(
                "DELETE FROM lost_claims WHERE status<>'accepted' AND EXISTS ("
                "  SELECT 1 FROM ("
                "    SELECT item_id, user_id FROM lost_claims WHERE status='accepted') c2"
                "  WHERE c2.item_id = lost_claims.item_id"
                "    AND c2.user_id = lost_claims.user_id)"
            )).rowcount
            n3 = conn.execute(text(
                "DELETE FROM lost_claims WHERE id NOT IN ("
                "  SELECT MAX(id) FROM ("
                "    SELECT id, item_id, user_id FROM lost_claims) t2"
                "  GROUP BY t2.item_id, t2.user_id)"
            )).rowcount
            removed = int(n1 or 0) + int(n2 or 0) + int(n3 or 0)
            conn.execute(text(
                "CREATE UNIQUE INDEX uq_lost_claim_item_user "
                "ON lost_claims(item_id, user_id)"
            ))
            done.append("lost_claims.uq_lost_claim_item_user")
            if removed:
                print(f"[迁移] lost_claims 清掉 {removed} 条重复申请（accepted 优先保留）",
                      flush=True)
    except Exception as e:                    # noqa: BLE001
        # 维护动作失败不应阻止启动，因此整段包在 try 里。
        print(f"[提示] 认领申请唯一索引没建上（不影响启动）：{type(e).__name__}: {e}",
              flush=True)
    return done


def _ensure_columns():
    """给已存在的旧库补上后加的列（SQLite 用 ALTER TABLE ADD COLUMN 即可）。

    只处理「加了新字段」的增量场景；如果列已经存在会抛错，忽略即可。
    老库的 courses 表若已存在，create_all 不会改结构，所以这里必须显式补列。
    """
    engine = get_engine()
    # 表名 -> [(列名, 类型定义)]
    wanted = {
        "courses": [("date", "VARCHAR(10)"), ("type", "VARCHAR(8) DEFAULT 'course'"),
                    # 上课周次原始串，空 = 每周都上（老数据天然是空，不用回填）
                    ("weeks", "VARCHAR(128) DEFAULT ''")],
        "time_slots": [("start_south", "VARCHAR(8) DEFAULT ''"),
                       ("end_south", "VARCHAR(8) DEFAULT ''"),
                       ("start_north", "VARCHAR(8) DEFAULT ''"),
                       ("end_north", "VARCHAR(8) DEFAULT ''")],
        # 管理员标记：老库没有这一列，补上后已有行默认 0（普通用户）。
        # 管理员本身由 seed_admin 在启动时创建/升级，不靠这个默认值。
        # memory_scope：向量记忆隔离键（见 models/orm.py 注释）；老账号补列后为空，
        # 由 _backfill_memory_scope 生成随机值。
        # 失物招领的审核与图片。已有启事在加审核前就是公开的，补列时默认
        #   approved，避免把已经在公告板上的内容隐藏。
        "todos": [("tag", "VARCHAR(8) DEFAULT ''")],
        "lost_items": [("review_status", "VARCHAR(10) DEFAULT 'approved'"),
                       ("reviewed_at", "DATETIME"),
                       ("reviewed_by", "INTEGER"),
                       ("images", "TEXT DEFAULT '[]'"),
                       # 匹配用的派生字段（类别 / 主色），见 services/lostfound_match.py。
                       # 老启事补列后是空串：匹配时按文字现算类别，只是没有主色。
                       ("cat", "VARCHAR(12) DEFAULT ''"),
                       ("tone", "VARCHAR(4) DEFAULT ''")],
        "users": [("is_admin", "BOOLEAN DEFAULT 0"),
                  ("memory_scope", "VARCHAR(64) DEFAULT ''"),
                  ("guide_seen_at", "DATETIME"),
                  # 改密码后作废旧 token（见 models/orm.py 的注释）。
                  # 老库补列默认 0，与「从没改过密码」的语义一致。
                  ("token_version", "INTEGER DEFAULT 0"),
                  # 找回密码的邮箱（空串 = 没填，不能用验证码找回）
                  ("email", "VARCHAR(128) DEFAULT ''")],
    }
    from sqlalchemy import text, inspect
    insp = inspect(engine)
    existing_tables = set(insp.get_table_names())
    dialect = engine.dialect.name
    added = set()
    with engine.begin() as conn:
        for table, cols in wanted.items():
            if table not in existing_tables:
                continue                      # 新库交给 create_all 建全字段
            have = {c["name"] for c in insp.get_columns(table)}
            for name, ddl in cols:
                if name not in have:
                    ddl = _ddl_for(dialect, ddl)
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
                    added.add(f"{table}.{name}")
    return added


def _ddl_for(dialect: str, ddl: str) -> str:
    """按方言修一下补列的 DDL。

    MySQL 的 TEXT / BLOB / JSON **不允许字面默认值**：
        ALTER TABLE lost_items ADD COLUMN images TEXT DEFAULT '[]'
        -> (1101, "BLOB, TEXT, GEOMETRY or JSON column 'images' can't have a default value")
      `init_db()` 在建表之前就跑 `_ensure_columns()`，所以旧库（缺 images 列）
      一换到 MySQL 就直接抛异常、**服务起不来** —— 新建库反而看不出问题
      （新库走 create_all，SQLAlchemy 不会给 Text 生成 server_default）。

      去掉默认值后补出来的列是 NULL：读取处已经按 `row.images or "[]"` 兜底
      （routers/lostfound.py 的 `_row_images`），老数据的语义不变。
      MySQL 8.0.13+ 虽然支持 `DEFAULT ('[]')` 这种**表达式**默认，但写成带括号的
      形式在 SQLite / 老 MySQL 上又不通用，不如统一不给默认值。
    """
    if dialect == "mysql" and re.match(r"^\s*(TEXT|BLOB|JSON)\b", ddl, re.I):
        return re.sub(r"\s+DEFAULT\s+'[^']*'", "", ddl, flags=re.I)
    return ddl
