"""接口压测 / 并发体检：量 p50/p95，并专门看 SQLite 并发写入会不会被锁。

用法（先起一个**临时库**的服务，别对真实数据跑）：

    cd backend
    DATABASE_URL=sqlite:///$TEMP/bench.db PORT=8012 GLM_API_KEY= QDRANT_URL= python main.py
    python tools/bench_api.py http://127.0.0.1:8012

只看两件事：
  1. 读接口的 p50/p95 是否在几十毫秒量级（本地库应该是）；
  2. 并发写课表时有没有 500 / "database is locked"。

⚠️ 只用于单机自测。会把测试账号写进它连的那个库。
"""
import json
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8012").rstrip("/") + "/api"

# 本机常常开着系统代理（HTTPS_PROXY / HTTP_PROXY）。urllib 默认会走它，
# 于是访问 127.0.0.1 也变成「让代理去连」，直接 502 —— 压测全红，看着像服务挂了。
# 这里显式绕开代理：只连本机，本来就不该经过代理。
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(path, data=None, token=None, method=None, timeout=30):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(BASE + path, data=body, method=method)
    if body:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
        req.add_header("X-Campus-Token", token)
    t0 = time.perf_counter()
    try:
        with _opener.open(req, timeout=timeout) as r:
            raw = r.read()
            code = r.status
    except urllib.error.HTTPError as e:
        raw, code = e.read(), e.code
    except Exception as e:                      # noqa: BLE001
        return time.perf_counter() - t0, 0, repr(e)
    return time.perf_counter() - t0, code, raw


def pct(xs, p):
    xs = sorted(xs)
    if not xs:
        return 0.0
    k = min(len(xs) - 1, int(round((len(xs) - 1) * p)))
    return xs[k]


def bench(name, path, token, n=40):
    lat, codes = [], {}
    for _ in range(n):
        dt, code, _body = call(path, token=token)
        lat.append(dt)
        codes[code] = codes.get(code, 0) + 1
    print(f"{name:<22} n={n:<3} p50={pct(lat, .5)*1000:6.1f}ms "
          f"p95={pct(lat, .95)*1000:6.1f}ms max={max(lat)*1000:7.1f}ms codes={codes}")


def register(tag):
    """建一个测试账号，返回 token。"""
    name = f"bench_{tag}_{uuid.uuid4().hex[:6]}"
    _dt, code, body = call("/auth/register", {"username": name, "password": "bench-pass-123"})
    if code != 200:
        raise SystemExit(f"注册失败 {code}: {body[:200]}")
    return json.loads(body)["access_token"]


print("== 1. 单请求延迟 ==")
tok = register("main")
_dt, _c, me = call("/auth/me", token=tok)
print("me:", me[:120])
bench("GET /auth/me", "/auth/me", tok)
bench("GET /planner/slots", "/planner/slots", tok)
bench("GET /planner/timetable", "/planner/timetable", tok)

# quick 路由不调模型，拿来量「框架 + 路由」的底噪
lat = []
for _ in range(20):
    dt, code, body = call("/planner/plan", {"goal": "图书馆在哪", "days": 1}, tok)
    lat.append(dt)
    assert code == 200, (code, body[:200])
print(f"{'POST /plan quick':<22} n=20  p50={pct(lat, .5)*1000:6.1f}ms "
      f"p95={pct(lat, .95)*1000:6.1f}ms")

print("\n== 2. 并发读（12 线程 x 10 次）==")
errs = []
lock = threading.Lock()


def reader(t):
    for _ in range(10):
        code = call("/planner/timetable", token=t)[1]
        if code != 200:
            with lock:
                errs.append(code)


ts = [threading.Thread(target=reader, args=(tok,)) for _ in range(12)]
t0 = time.perf_counter()
for t in ts:
    t.start()
for t in ts:
    t.join()
print(f"120 次并发读 {time.perf_counter()-t0:.2f}s，非 200: {len(errs)}")

print("\n== 3. 并发写（每人不重复日期，20 线程）==")
errs = []
codes = {}


def writer(i):
    t = register(f"w{i}")
    day = f"2026-12-{(i % 28) + 1:02d}"
    payload = {"courses": [{"date": day, "slot_order": 3, "name": f"并发课{i}",
                            "type": "course", "start": "08:10", "end": "08:55"}]}
    code, body = call("/planner/timetable", payload, token=t)[1:]
    with lock:
        codes[code] = codes.get(code, 0) + 1
        if code != 200:
            errs.append(body[:160])


ts = [threading.Thread(target=writer, args=(i,)) for i in range(20)]
t0 = time.perf_counter()
for t in ts:
    t.start()
for t in ts:
    t.join()
print(f"20 个并发写 {time.perf_counter()-t0:.2f}s，状态分布 {codes}")
for e in errs[:3]:
    print("  失败样本:", e)
