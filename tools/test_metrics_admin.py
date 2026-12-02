# -*- coding: utf-8 -*-
"""运行质量指标与管理员主页的守卫测试。

不依赖服务：用内存 SQLite 建表，直接调 `services.metrics`。
覆盖三件事：
  ① 指标聚合（请求量 / P95 / 空检索 / 降级）与分钟落库；
  ② 管理接口与页面接线（/api/admin/runtime、六个指标卡、24 小时柱状图）；
  ③ 埋点位置（首字、质检失败、模型降级）没有被删掉。
"""
from __future__ import annotations

import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import create_engine                    # noqa: E402
from sqlalchemy.orm import sessionmaker                 # noqa: E402

import database                                          # noqa: E402
import models.orm  # noqa: F401,E402  确保模型注册

from services import metrics                             # noqa: E402
from models.orm import MetricMinute                      # noqa: E402

passed = failed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        failed += 1
        print(f"  [FAIL] {name}" + (f"  {detail}" if detail else ""))


def _db():
    eng = create_engine("sqlite://")
    database.Base.metadata.create_all(bind=eng)
    return sessionmaker(bind=eng)()


print("== 1. 指标聚合 ==")
metrics.record_request(12, 200)
metrics.record_request(35, 200)
metrics.record_request(900, 500)
metrics.bump("degraded")
metrics.bump("empty_retrieval")
metrics.record_ttft(420)
snap = metrics.snapshot(60)
check("请求量计数", snap["requests"] == 3, str(snap["requests"]))
check("5xx 单独计数", snap["errors"] == 1, str(snap["errors"]))
check("错误率 = 1/3", abs(snap["error_rate"] - 0.3333) < 0.01, str(snap["error_rate"]))
check("空检索率 = 1/3", abs(snap["empty_rate"] - 0.3333) < 0.01, str(snap["empty_rate"]))
check("降级计数", snap["degraded"] == 1, str(snap["degraded"]))
check("P95 落在 200~1200ms 桶", 200 <= snap["p95"] <= 1200, str(snap["p95"]))
check("首字 P95 落在 300~500ms 桶", 300 <= snap["ttft"] <= 500, str(snap["ttft"]))
check("首字样本数", snap["ttft_n"] == 1, str(snap["ttft_n"]))

print("\n== 2. 分钟落库与 24 小时序列 ==")
db = _db()
# 直接写一条「上一分钟」的历史，验证 history 能读出来并聚合成小时
db.add(MetricMinute(minute=(datetime.utcnow() - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M"),
                    requests=7, errors=1,
                    p95_ms=800, ttft_ms=0, degraded=2,
                    empty_retrieval=1, qc_fail=0))
db.commit()
m = metrics.history(db, hours=24)
check("history 返回 24 个点", len(m["series"]) == 24, str(len(m["series"])))
check("history 含 current/total/series", {"current", "total", "series"} <= set(m))
check("落库行参与 total", m["total"]["requests"] >= 3, str(m["total"]["requests"]))
check("metric_minutes 表建出来了",
      db.query(MetricMinute).count() >= 1, str(db.query(MetricMinute).count()))

print("\n== 2b. 回归：已落库的分钟不许在 total 里再算一遍 ==")
# rows（已落库）与 _counters（24h 内不删）直接相加会算两遍，
#   一条 requests=5 的落库行会读出 10。用一个独立的空库，避免上面的
#   历史行干扰；直接写计数器是因为要造「上一分钟」——record_request 只记当下。
_db2 = _db()
_key = (datetime.utcnow() - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M")
with metrics._lock:
    metrics._counters.clear()
    metrics._request_hist.clear()
    metrics._ttft_hist.clear()
    metrics._flushed.clear()
    metrics._counters[_key]["requests"] = 5
    metrics._hist_for(metrics._request_hist, _key)[metrics._bucket(100)] = 5
_m2 = metrics.history(_db2, hours=24)
check("落库 5 条 → total 也是 5（不是 10）", _m2["total"]["requests"] == 5,
      str(_m2["total"]["requests"]))
check("当前小时柱子同样只算一次",
      _m2["series"][-1]["requests"] <= 5, str(_m2["series"][-1]["requests"]))

print("\n== 2c. 过期行清理按 5 分钟节流（别每次刷新都抢写锁） ==")
_db3 = _db()
_old_key = (datetime.utcnow() - timedelta(hours=25)).strftime("%Y-%m-%dT%H:%M")
_db3.add(MetricMinute(minute=_old_key, requests=1))
_db3.commit()
metrics._last_purge = time.monotonic()
metrics.history(_db3, hours=1)
check("刚清理过：5 分钟内不再发 DELETE",
      _db3.query(MetricMinute).filter(MetricMinute.minute == _old_key).count() == 1)
metrics._last_purge = 0
metrics.history(_db3, hours=1)
check("超过窗口：过期行真的清掉",
      _db3.query(MetricMinute).filter(MetricMinute.minute == _old_key).count() == 0)

print("\n== 3. 接口与页面接线 ==")
admin_py = (ROOT / "backend" / "routers" / "admin.py").read_text(encoding="utf-8")
check("管理路由有 /runtime", '@router.get("/runtime")' in admin_py)
check("接口走 metrics.history", "metrics.history(db" in admin_py)

home_html = (ROOT / "frontend" / "admin-home.html").read_text(encoding="utf-8")
for _id in ("ah-req", "ah-p95", "ah-ttft", "ah-degraded", "ah-empty", "ah-qc"):
    check(f"指标卡 {_id} 在页面里", f'id="{_id}"' in home_html)
check("六指标用 stats-6 布局", 'class="stats stats-6"' in home_html)
check("趋势区改叫近 24 小时", "近 24 小时" in home_html)

home_js = (ROOT / "frontend" / "js" / "admin-home.js").read_text(encoding="utf-8")
check("前端取 /admin/runtime", '"/admin/runtime?hours=24"' in home_js)
check("三条趋势是请求/P95/降级",
      '"req"' in home_js and '"p95"' in home_js and '"degraded"' in home_js)
check("前端按本机时区显示小时", "getHours()" in home_js)
check("不渲染四个数字卡片", 'ahNum("ah-users"' not in home_js)

print("\n== 4. 埋点位置 ==")
planner_py = (ROOT / "backend" / "routers" / "planner.py").read_text(encoding="utf-8")
check("计划流式有首字埋点", "metrics.record_ttft" in planner_py)
check("计划质检失败有埋点", 'metrics.bump("qc_fail")' in planner_py)
check("计划天数上限 7", "MAX_PLAN_DAYS = 7" in planner_py)
check("超 7 天有说明文案", "MAX_PLAN_NOTE" in planner_py and "最多排 7 天" in planner_py)

glm_py = (ROOT / "backend" / "services" / "glm.py").read_text(encoding="utf-8")
check("模型降级有埋点", '_note_degraded()' in glm_py and 'bump("degraded")' in glm_py)

bm_py = (ROOT / "backend" / "services" / "bm25_docs.py").read_text(encoding="utf-8")
check("字面检索空结果有埋点", 'bump("empty_retrieval")' in bm_py)

main_py = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
check("请求记时中间件在", "metrics.record_request" in main_py)
check("探针不参与统计", 'path != "/api/ping"' in main_py)

print("\n== 5. 单请求追踪与慢请求样本 ==")
from services import trace  # noqa: E402

metrics._slow.clear()
for i in range(60):
    metrics.record_slow("POST", f"/api/planner/plan/{i}", 1800 + i,
                        200, f"rid{i:03d}")
_rows = metrics.slow_list(50)
check("慢请求只留最近 50 条", len(_rows) == 50, str(len(_rows)))
check("最新的排在最前", _rows[0]["path"].endswith("/59"), _rows[0]["path"])
check("慢请求带请求 id", _rows[0]["rid"] == "rid059", _rows[0]["rid"])
check("limit 生效", len(metrics.slow_list(8)) == 8, str(len(metrics.slow_list(8))))
check("阈值写成了常量", metrics.SLOW_MS == 1500, str(metrics.SLOW_MS))

check("外部 id 合法就沿用", trace.accept("abc123def456") == "abc123def456")
check("带换行的 id 被丢弃（防日志注入）",
      trace.accept("abc\n2026-01-01 假日志") != "abc\n2026-01-01 假日志")
check("空 id 自动生成 12 位", len(trace.accept("")) == 12, trace.accept(""))

admin_py2 = admin_py
check("管理路由有 /slow", '@router.get("/slow")' in admin_py2)
check("/slow 返回阈值，页面能写清口径", "threshold_ms" in admin_py2)
check("主页有慢请求区", 'id="ah-slow"' in home_html and 'id="ah-slow-list"' in home_html)
check("前端取 /admin/slow", '"/admin/slow?limit=10"' in home_js)
check("页面渲染请求 id", "ah-slow-rid" in home_js)
check("慢请求不混入流式接口（首字另有埋点）",
      'not path.endswith("/stream")' in main_py)
check("响应头回写 X-Request-Id", 'resp.headers["X-Request-Id"] = rid' in main_py)
check("日志格式带 %(rid)s", "%(rid)s" in main_py and "trace.LogFilter" in main_py)
check("中间件里记录了慢请求", "metrics.record_slow(" in main_py)

print("\n" + "=" * 56)
print(f"  结论: {passed} 通过 / {failed} 失败")
print("=" * 56)
raise SystemExit(1 if failed else 0)
