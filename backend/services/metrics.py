"""运行质量指标：进程内聚合 + 分钟级落库（保留 24 小时）。

为什么不用 Prometheus / OpenTelemetry
------------------------------------
交付包是「解压即用」的单机服务，评审机器上不会再装一套采集端。
这里只需要回答管理页的六个问题：请求量、P95、首字、降级、空检索、质检失败。
用一个进程内的直方图 + 一张 SQLite/MySQL 小表就够了，零新依赖。

口径
----
- 只统计 `/api/*` 的业务请求，不含静态页与 `/api/ping`；
- P95 用固定桶近似（50ms~30s），桶上界即返回值 —— 管理页显示的是量级，不是计费口径；
- 分钟键统一用 UTC，`YYYY-MM-DDTHH:MM`，与数据库里的 `created_at` 一致；
- 落库只写「已经结束的分钟」，当前分钟留在内存里，避免每 15 秒覆盖同一行。

线程安全
--------
uvicorn 的同步路由跑在线程池里，指标更新必须加锁。锁只包住几次整数加法，
不会成为瓶颈；落库在锁外做（那一步可能碰磁盘）。
"""
from __future__ import annotations

import threading
import time
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta

# 直方图桶上界（毫秒）。最后一个是「超过 30s」的溢出桶。
BUCKETS = (50, 100, 200, 300, 500, 800, 1200, 2000,
           3000, 5000, 8000, 12000, 20000, 30000)

KEEP_MINUTES = 24 * 60
# 过期行清理的节流窗口。管理页 10 秒刷新一次，每次取数都发一条
#   DELETE + commit 时，绝大多数时候一行都删不掉，却在和用户写入抢 SQLite
#   的写锁。这里最多 5 分钟清一次；内存里的旧分钟仍然每次清（无锁竞争）。
PURGE_EVERY = 300.0
_last_purge = 0.0

_lock = threading.Lock()
_counters: dict[str, Counter] = defaultdict(Counter)
_request_hist: dict[str, list[int]] = {}
_ttft_hist: dict[str, list[int]] = {}
_flushed: set[str] = set()


def _minute(at: datetime | None = None) -> str:
    return (at or datetime.utcnow()).strftime("%Y-%m-%dT%H:%M")


def _bucket(ms: float) -> int:
    for i, upper in enumerate(BUCKETS):
        if ms <= upper:
            return i
    return len(BUCKETS)


def _hist_for(store: dict[str, list[int]], key: str) -> list[int]:
    h = store.get(key)
    if h is None:
        h = [0] * (len(BUCKETS) + 1)
        store[key] = h
    return h


def _p95(counts: list[int]) -> int:
    total = sum(counts)
    if total <= 0:
        return 0
    target = total * 0.95
    acc = 0
    for i, n in enumerate(counts):
        acc += n
        if acc >= target:
            return BUCKETS[i] if i < len(BUCKETS) else BUCKETS[-1]
    return BUCKETS[-1]


def record_request(ms: float, status: int) -> None:
    """记一次 API 请求。4xx 与 5xx 分开计，管理页只看 5xx 作为「错误」。"""
    key = _minute()
    with _lock:
        c = _counters[key]
        c["requests"] += 1
        if status >= 500:
            c["errors"] += 1
        elif status >= 400:
            c["client_errors"] += 1
        _hist_for(_request_hist, key)[_bucket(ms)] += 1


def record_ttft(ms: float) -> None:
    """首字延迟：流式接口从开始到第一段文本的时间。"""
    key = _minute()
    with _lock:
        _counters[key]["ttft_n"] += 1
        _hist_for(_ttft_hist, key)[_bucket(ms)] += 1


def bump(name: str, n: int = 1) -> None:
    """事件计数：degraded / empty_retrieval / qc_fail。"""
    with _lock:
        _counters[_minute()][name] += n


# ---------------------------------------------------------------------------
# 慢请求样本：聚合数字只能回答「今天慢不慢」，回答不了「这一条为什么慢」。
#   只留最近 50 条，进程重启即清空 —— 它不是审计日志，是排查用的现场。
# ---------------------------------------------------------------------------
SLOW_MS = 1500
_SLOW_KEEP = 50
_slow: deque = deque(maxlen=_SLOW_KEEP)


def record_slow(method: str, path: str, ms: float, status: int,
                rid: str = "", ttft_ms: int = 0) -> None:
    with _lock:
        _slow.appendleft({
            "t": datetime.utcnow().strftime("%H:%M:%S"),
            "method": (method or "GET")[:6],
            "path": (path or "")[:120],
            "ms": int(ms),
            "status": int(status),
            "rid": rid or "-",
            "ttft": int(ttft_ms or 0),
        })


def slow_list(limit: int = 20) -> list:
    n = max(1, min(_SLOW_KEEP, int(limit or 20)))
    with _lock:
        return list(_slow)[:n]


def _aggregate(keys: list[str]) -> dict:
    c = Counter()
    req_hist = [0] * (len(BUCKETS) + 1)
    ttft = [0] * (len(BUCKETS) + 1)
    for k in keys:
        c.update(_counters.get(k, {}))
        h = _request_hist.get(k)
        if h:
            for i, n in enumerate(h):
                req_hist[i] += n
        t = _ttft_hist.get(k)
        if t:
            for i, n in enumerate(t):
                ttft[i] += n
    req = int(c.get("requests", 0))
    empty = int(c.get("empty_retrieval", 0))
    return {
        "requests": req,
        "errors": int(c.get("errors", 0)),
        "client_errors": int(c.get("client_errors", 0)),
        "p95": _p95(req_hist),
        "ttft": _p95(ttft),
        "ttft_n": int(c.get("ttft_n", 0)),
        "degraded": int(c.get("degraded", 0)),
        "empty_retrieval": empty,
        "qc_fail": int(c.get("qc_fail", 0)),
        # 分母是 API 请求数，而一次请求可能检索多次（向量补位 + 文件名兜底），
        #   所以分子偶尔会大于分母。页面要的是「有多大比例的空检索」，
        #   封顶 100% 比显示 180% 更不容易被误读。
        "empty_rate": round(min(1.0, empty / req), 4) if req else 0.0,
        "error_rate": round(int(c.get("errors", 0)) / req, 4) if req else 0.0,
    }


def snapshot(minutes: int = 60) -> dict:
    """最近 N 分钟（含当前这一分钟）的汇总。"""
    now = datetime.utcnow()
    start = now - timedelta(minutes=max(1, minutes))
    with _lock:
        keys = [k for k in _counters if k >= _minute(start)]
    return _aggregate(keys)


def flush(db) -> None:
    """把已结束的分钟写进 metric_minutes；顺带删掉 24 小时前的行。

    只在管理页取数时调用 —— 没有后台线程，也不会因为没人看就不写：
    任何一次打开管理页都会把攒下的分钟一次补齐。
    """
    from models.orm import MetricMinute

    current = _minute()
    with _lock:
        pending = [k for k in _counters if k < current and k not in _flushed]
        payload = {k: (_aggregate([k]), dict(_counters[k])) for k in pending}
        _flushed.update(pending)

    if payload:
        try:
            for key in sorted(payload):
                agg, _ = payload[key]
                row = db.query(MetricMinute).filter(MetricMinute.minute == key).first()
                if row is None:
                    row = MetricMinute(minute=key)
                    db.add(row)
                row.requests = agg["requests"]
                row.errors = agg["errors"]
                row.p95_ms = agg["p95"]
                row.ttft_ms = agg["ttft"]
                row.degraded = agg["degraded"]
                row.empty_retrieval = agg["empty_retrieval"]
                row.qc_fail = agg["qc_fail"]
            db.commit()
        except Exception:                       # noqa: BLE001
            db.rollback()
            # 落库失败不能影响接口：把标记退回去，下次再试
            with _lock:
                _flushed.difference_update(pending)

    cutoff = _minute(datetime.utcnow() - timedelta(minutes=KEEP_MINUTES))
    global _last_purge
    now_mono = time.monotonic()
    if now_mono - _last_purge >= PURGE_EVERY:
        _last_purge = now_mono
        try:
            deleted = db.query(MetricMinute).filter(
                MetricMinute.minute < cutoff).delete(synchronize_session=False)
            # 没有要删的就回滚，别留一个空事务占着写锁。
            if deleted:
                db.commit()
            else:
                db.rollback()
        except Exception:                       # noqa: BLE001
            db.rollback()

    with _lock:
        for store in (_counters, _request_hist, _ttft_hist):
            for k in [k for k in store if k < cutoff]:
                store.pop(k, None)
        _flushed.intersection_update({k for k in _flushed if k >= cutoff})


def history(db, hours: int = 24) -> dict:
    """管理页用：当前汇总 + 按小时聚合的 24 小时序列。"""
    from models.orm import MetricMinute

    hours = max(1, min(72, int(hours or 24)))
    flush(db)
    cutoff = _minute(datetime.utcnow() - timedelta(hours=hours))
    rows = (db.query(MetricMinute)
            .filter(MetricMinute.minute >= cutoff)
            .order_by(MetricMinute.minute.asc())
            .all())

    buckets: dict[str, dict] = {}
    for r in rows:
        hour = r.minute[:13] + ":00"
        b = buckets.setdefault(hour, {
            "t": hour, "requests": 0, "errors": 0, "p95": 0,
            "ttft": 0, "degraded": 0, "empty_retrieval": 0, "qc_fail": 0,
        })
        b["requests"] += int(r.requests or 0)
        b["errors"] += int(r.errors or 0)
        b["degraded"] += int(r.degraded or 0)
        b["empty_retrieval"] += int(r.empty_retrieval or 0)
        b["qc_fail"] += int(r.qc_fail or 0)
        b["p95"] = max(b["p95"], int(r.p95_ms or 0))
        b["ttft"] = max(b["ttft"], int(r.ttft_ms or 0))

    # 补齐空小时，前端画柱状图不会出现「时间轴跳一段」
    series: list[dict] = []
    now = datetime.utcnow().replace(minute=0, second=0, microsecond=0)
    for i in range(hours - 1, -1, -1):
        key = (now - timedelta(hours=i)).strftime("%Y-%m-%dT%H:00")
        series.append(buckets.get(key) or {
            "t": key, "requests": 0, "errors": 0, "p95": 0,
            "ttft": 0, "degraded": 0, "empty_retrieval": 0, "qc_fail": 0,
        })

    # 当前这一小时还没落库（flush 只写已结束的分钟）：把内存里的这一小时
    # 并进最后一根柱子，否则图上「今天」永远是 0，和上面的卡片对不上。
    hour_key = now.strftime("%Y-%m-%dT%H:00")
    with _lock:
        cur_keys = [k for k in _counters if k >= hour_key]
    if cur_keys and series and series[-1]["t"] == hour_key:
        cur = _aggregate(cur_keys)
        for field in ("requests", "errors", "p95", "ttft",
                      "degraded", "empty_retrieval", "qc_fail"):
            series[-1][field] = cur[field]

    total_keys = [r.minute for r in rows]
    # `rows` 是已落库的分钟；同一分钟的计数器在内存里还留着（24 小时内不删）。
    #   两边直接相加会把每个已落库的分钟算两遍 —— 管理页的 24 小时总量
    #   会膨胀近一倍（例如一条 requests=5 的落库行，total 会读出 10）。
    #   按分钟键去重，内存只补「还没落库」的那些。
    _seen = set(total_keys)
    with _lock:
        total_keys += [k for k in _counters if k >= cutoff and k not in _seen]
    total = _aggregate(total_keys) if total_keys else {
        "requests": 0, "errors": 0, "client_errors": 0, "p95": 0, "ttft": 0,
        "ttft_n": 0, "degraded": 0, "empty_retrieval": 0, "qc_fail": 0,
        "empty_rate": 0.0, "error_rate": 0.0,
    }
    return {
        "hours": hours,
        "current": snapshot(60),
        "total": total,
        "series": series,
    }
