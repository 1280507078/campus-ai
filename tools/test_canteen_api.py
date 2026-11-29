#!/usr/bin/env python3
"""食堂档口 + 情绪趋势的契约测试。

跑法：python tools/test_canteen_api.py

## 为什么这两块要单独钉住

**食堂档口**是「食堂 → 档口」**两层**结构。早前版本用一层结构去装它，表达不了
归属关系，档口数据只能删掉一次。所以这里把结构本身钉死：一共 5 个食堂、
只有东区是多层（7 层）、档口按楼层排序、脏数据不许把启动带崩。

还有一条跨文件的隐式契约：**食堂的 name 必须和地图点位名逐字一致**，
因为档口页的「去这里」是把 name 交给地图页的 `?to=` 深链去算路线的 ——
名字对不上不会报错，只会静默地导不出路线。

**情绪趋势**要防的是一个很隐蔽的错误：总分口径。前端是
`overallScore = max(depression, anxiety)`（**取较大者，不是相加**），
后端趋势接口必须同口径；两边不一致不会报错，只会让曲线和结果页对不上。

全程用 %TEMP% 下的临时库，不碰 backend/campus_ai.db —— 那个文件一旦出现在
   项目目录里，下次部署就会被推上线覆盖真实数据（这种情况出现过一次）。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"

# 必须在 import 后端任何模块之前设好，否则会落到 backend/campus_ai.db
_TMP_DB = Path(tempfile.gettempdir()) / f"campus_canteen_test_{os.getpid()}.db"
if _TMP_DB.exists():
    _TMP_DB.unlink()
os.environ["DATABASE_URL"] = "sqlite:///" + _TMP_DB.as_posix()

# 向量库必须断掉：本文件用**临时 SQLite**，但 `.env` 里的
#    QDRANT_URL 指向**真实云实例**。临时库里 user_id 从 1 开始，
#    走一次「注销账号」就会按 id 去清真实向量库 —— 清掉的是**别的真人的情绪记忆**。
#    空 URL 会让 services.qdrant.is_configured() 直接返回 False，全程 no-op。
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""


sys.path.insert(0, str(BACKEND))

passed = 0
failed = []


def check(name: str, cond: bool, extra: str = "") -> None:
    global passed
    if cond:
        passed += 1
        print(f"  \u2713 {name}")
    else:
        failed.append(name)
        print(f"  \u2717 {name}" + (f"  -> {extra}" if extra else ""))


DATA_FILE = BACKEND / "data" / "canteens.json"
EXPECTED = [
    # (key, name, floors) —— 顺序即页面展示顺序
    ("dongqu", "东区餐厅", 7),
    ("xiqu", "西区餐厅", 1),
    ("wuqi", "五期餐厅", 1),
    ("liuqi", "六期餐厅", 1),
    ("chuangsi", "创四小镇", 1),
]

print("\n[1] 数据文件本身")
check("data/canteens.json 存在", DATA_FILE.exists(), str(DATA_FILE))
raw = json.loads(DATA_FILE.read_text(encoding="utf-8"))
items = raw.get("canteens") or []
check(f"食堂数 = {len(EXPECTED)}", len(items) == len(EXPECTED), f"实际 {len(items)}")
for (key, name, floors), it in zip(EXPECTED, items):
    check(f"  {key}: name={name} floors={floors}",
          it.get("key") == key and it.get("name") == name
          and int(it.get("floors") or 1) == floors,
          json.dumps(it, ensure_ascii=False)[:80])
check("★ 只有东区是多层（其余 floors=1）",
      sum(1 for it in items if int(it.get("floors") or 1) > 1) == 1)

print("\n[2] 食堂名必须与地图点位名逐字一致（否则「去这里」算不出路线）")
campus_js = (ROOT / "frontend" / "js" / "campus.js").read_text(encoding="utf-8")
for _key, name, _f in EXPECTED:
    check(f"  campus.js 里有 type: \"food\" 的「{name}」",
          f'name: "{name}"' in campus_js)

print("\n[3] 建表 + seed")
from database import init_db, get_session_factory           # noqa: E402
from models.orm import Canteen, Stall                        # noqa: E402
import seed                                                  # noqa: E402

init_db()
db = get_session_factory()()
check("canteens 表里有 5 行", db.query(Canteen).count() == 5,
      str(db.query(Canteen).count()))
order = [(c.key, c.name, c.floors) for c in
         db.query(Canteen).order_by(Canteen.order_no).all()]
check("按 order_no 排出来的顺序与声明一致",
      order == [(k, n, f) for k, n, f in EXPECTED], str(order))
check("东区楼层 = 7", db.query(Canteen).filter(Canteen.key == "dongqu").one().floors == 7)

print("\n[4] 幂等 + 脏数据兜底（采集时会遇到的真实情况）")
real_loader = seed.load_canteen_data
seed.load_canteen_data = lambda: [{
    "key": "dongqu", "name": "东区餐厅", "short": "东区", "floors": 7, "order": 1,
    "stalls": [
        {"floor": 3, "name": "老碗面", "hours": "10:30-13:30,16:30-19:30", "price": 12,
         "signature": "油泼面"},
        {"floor": 1, "name": "牛肉面", "price": "15元"},     # 价位写成 "15元"
        {"floor": 2, "name": ""},                            # 没名字 -> 跳过
        {"floor": 0, "name": "负楼层"},                      # floor=0 -> 夹到 1
    ],
}]
n1 = seed.seed_canteens(db)
check("写入了 3 条档口（没名字的那条被跳过）", n1 == 3, str(n1))
rows = db.query(Stall).order_by(Stall.floor, Stall.order_no).all()
check("档口按楼层升序返回", [s.floor for s in rows] == [1, 1, 3], str([s.floor for s in rows]))
check("★ 价位 \"15元\" 解析不出来时留空，不许猜成 15 或 0",
      next(s for s in rows if s.name == "牛肉面").price is None,
      str(next(s for s in rows if s.name == "牛肉面").price))
check("floor=0 被夹到 1",
      all(s.floor >= 1 for s in rows))
check("hours 没采集时是空串（不是「全天」）",
      next(s for s in rows if s.name == "牛肉面").hours == "")
n2 = seed.seed_canteens(db)
check("★ 再跑一次不重复插入（档口整组重建，数量不变）",
      n2 == 3 and db.query(Stall).count() == 3, f"{n2} / {db.query(Stall).count()}")
seed.load_canteen_data = real_loader
seed.seed_canteens(db)     # 还原成真实数据
_real_stalls = sum(len(c.get("stalls") or []) for c in (real_loader() or []))
check("★ 还原后档口数 = JSON 里的档口总数（旧数据一条不留）",
      db.query(Stall).count() == _real_stalls,
      f"{db.query(Stall).count()} != {_real_stalls}")
check("★ 说明「撤掉一个食堂，它的档口也跟着走」，不留孤儿行",
      db.query(Stall).filter(Stall.canteen_id.is_(None)).count() == 0)
db.close()

print("\n[5] 坏数据不许把后端启动带崩 + JSON 是唯一来源")
db2 = get_session_factory()()
# 5.1 先塞一条「假食堂」，看它会不会被下一次 seed 清掉
seed.load_canteen_data = lambda: [{"key": "x", "name": "X", "stalls": []}]
seed.seed_canteens(db2)
check("假食堂 x 已写入（构造现场）",
      db2.query(Canteen).filter(Canteen.key == "x").count() == 1)

# 5.2 脏数据（档口没名字、floor 是 "abc"）不许抛异常把启动带崩
seed.load_canteen_data = lambda: [{"key": "x", "name": "X",
                                  "stalls": [{"floor": "abc"}]}]
try:
    n3 = seed.seed_canteens(db2)
    check("脏数据不会抛异常，返回 0（没名字的档口被跳过）", n3 == 0, str(n3))
except Exception as e:                                       # noqa: BLE001
    check("脏数据不会抛异常，返回 0（没名字的档口被跳过）", False, repr(e))

# 5.3 换回真实数据：不在 JSON 里的食堂必须被清掉，否则会留一个查不出来历的食堂
seed.load_canteen_data = real_loader
seed.seed_canteens(db2)
check("★ 不在 JSON 里的食堂会被清掉（JSON 是唯一来源）",
      db2.query(Canteen).filter(Canteen.key == "x").count() == 0)
check("恢复真实数据后仍只有 5 个食堂", db2.query(Canteen).count() == 5,
      str(db2.query(Canteen).count()))
db2.close()

print("\n[6] HTTP 接口")
from fastapi.testclient import TestClient                     # noqa: E402
from main import app                                          # noqa: E402

with TestClient(app) as client:
    r = client.get("/api/canteen/list")
    check("GET /api/canteen/list 不需要登录（200）", r.status_code == 200, str(r.status_code))
    body = r.json().get("canteens") or []
    check("返回 5 个食堂", len(body) == 5, str(len(body)))
    check("每项都带 key/name/floors/stallCount",
          all({"key", "name", "floors", "stallCount"} <= set(c) for c in body))
    check("顺序 = 东区、西区、五期、六期、创四",
          [c["key"] for c in body] == [k for k, _, _ in EXPECTED],
          str([c["key"] for c in body]))
    check("东区 floors=7，其余 =1",
          body[0]["floors"] == 7 and all(c["floors"] == 1 for c in body[1:]))
    check("列表带封面（每个食堂最多 3 张，且都有）",
          all(1 <= len(c.get("covers") or []) <= 3 for c in body),
          str([len(c.get("covers") or []) for c in body]))
    check("列表带前三个档口名（最多 3 个）",
          all(1 <= len(c.get("top") or []) <= 3 for c in body),
          str([len(c.get("top") or []) for c in body]))
    dq = next(c for c in body if c["key"] == "dongqu")
    d = client.get("/api/canteen/dongqu").json()["stalls"]
    check("★ 列表的 top 就是详情里最先出现的三家（同一套排序）",
          dq["top"] == [s["name"] for s in d[:3]], str(dq["top"]))
    check("★ 封面用的是档口照片（不是另造一张图）",
          dq["covers"][0] == next(s["photo"] for s in d if s.get("photo")), dq["covers"][0])

    r = client.get("/api/canteen/dongqu")
    check("GET /api/canteen/dongqu 200", r.status_code == 200, str(r.status_code))
    check("详情里 floors=7、stalls 是数组",
          r.json().get("floors") == 7 and isinstance(r.json().get("stalls"), list))
    check("GET /api/canteen/不存在的 -> 404",
          client.get("/api/canteen/nope").status_code == 404)

    check("★ GET /api/emotion/trend 未登录 -> 401",
          client.get("/api/emotion/trend").status_code == 401,
          str(client.get("/api/emotion/trend").status_code))

print("\n[7] 情绪趋势：登录后能拿到按时间升序的点")
with TestClient(app) as client:
    u = f"ct{os.getpid() % 100000:05d}"
    client.post("/api/auth/register", json={"username": u, "password": "test123456"})
    tok = client.post("/api/auth/login", json={"username": u, "password": "test123456"}).json()
    token = tok.get("token") or (tok.get("access_token") if isinstance(tok, dict) else None)
    check("注册并拿到 token", bool(token), json.dumps(tok, ensure_ascii=False)[:120])
    h = {"X-Campus-Token": token} if token else {}
    client.post("/api/emotion/assess", json={"scale": "phq-full",
                                             "answers": [3] * 9 + [0] * 7}, headers=h)
    r = client.get("/api/emotion/trend?days=30", headers=h)
    check("GET /api/emotion/trend 200", r.status_code == 200, str(r.status_code))
    d = r.json()
    check("maxScore = 27（16 题版抑郁满分）", d.get("maxScore") == 27, str(d.get("maxScore")))
    check("count >= 1", (d.get("count") or 0) >= 1, str(d.get("count")))
    p = (d.get("points") or [{}])[0]
    check("★ overall = max(抑郁, 焦虑)（不是相加）",
          p.get("overall") == max(p.get("depression", -1), p.get("anxiety", -1)),
          json.dumps(p, ensure_ascii=False))
    check("抑郁维度 = 27（前 9 题全 3 分）", p.get("depression") == 27, str(p.get("depression")))
    check("at 是带 Z 的 ISO 时间（前端才能按本地时区还原日期）",
          str(p.get("at", "")).endswith("Z"), str(p.get("at")))
    check("★ days 有上限（防全表扫描）", client.get("/api/emotion/trend?days=99999", headers=h)
          .json().get("days") == 180,
          str(client.get("/api/emotion/trend?days=99999", headers=h).json().get("days")))

print(f"\n{'=' * 58}")
print(f"通过 {passed} 项，失败 {len(failed)} 项")
if failed:
    for f in failed:
        print("  ✗ " + f)
    print("=" * 58)
    sys.exit(1)
print("全部通过")
print("=" * 58)
