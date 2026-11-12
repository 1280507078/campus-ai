"""看板口径：情绪均值只算 PHQ，SCL-90 不混进同一个分母。

## 这条为什么必须钉住

数据大屏底部的「抑郁维度均值 X 分（满分 N）」为对外展示口径。
若所有测评记录的 `depression` 一律用 `or 0` 取值，而 SCL-90 结果不含该字段，
一次 90 题完整版即会显著拉低均值；
满分写死为 12 时，16 题精简版（满分 27）下该说明不成立。

所以这里断言三件事：
1. `assessed30d` 只数**带抑郁分**的记录（SCL-90 不计入）；
2. `avgDepression30d` 不被 SCL-90 的 0 分拉低；
3. `maxScore` 跟着真实记录走，不写死。

跑法：python tools/test_admin_stats.py
"""
import os
import sys
import tempfile

_tmp = tempfile.mkdtemp(prefix="adm_")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_tmp, "adm.db")
os.environ["GLM_API_KEY"] = ""
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""
os.environ["AMAP_WEB_KEY"] = ""
os.environ["ADMIN_USERNAME"] = "admin"
os.environ["ADMIN_PASSWORD"] = "zrc666"
os.environ["DEMO_USERNAME"] = ""
os.environ["DEMO_PASSWORD"] = ""

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from fastapi.testclient import TestClient              # noqa: E402
from main import app                                   # noqa: E402

_pass = _fail = 0


def check(name, ok, detail=""):
    global _pass, _fail
    if ok:
        _pass += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        _fail += 1
        print(f"  [FAIL] {name}  {detail}")


with TestClient(app) as client:
    def reg(name):
        client.post("/api/auth/register", json={"username": name, "password": "st-pass-123"})
        tok = client.post("/api/auth/login",
                          json={"username": name, "password": "st-pass-123"}).json()["access_token"]
        return {"X-Campus-Token": tok}

    def assess(headers, scale, answers):
        r = client.post("/api/emotion/assess", json={"scale": scale, "answers": answers},
                        headers=headers)
        assert r.status_code == 200, r.text
        return r.json()["result"]

    h1 = reg("stat_a")
    h2 = reg("stat_b")

    print("== 1. 只提交精简版：均值与满分按 16 题算 ==")
    r16 = assess(h1, "phq-full", [2] * 16)          # 抑郁 18 / 焦虑 12，满分 27
    check("精简版抑郁分 18", r16["depression"] == 18, str(r16["depression"]))
    check("精简版满分 27", r16.get("max") == 27, str(r16.get("max")))

    adm = {"X-Campus-Token": client.post(
        "/api/auth/login", json={"username": "admin", "password": "zrc666"}).json()["access_token"]}
    s = client.get("/api/admin/stats", headers=adm).json()["emotion"]
    check("计数 1 次", s["assessed30d"] == 1, str(s["assessed30d"]))
    check("均值 18.0", s["avgDepression30d"] == 18.0, str(s["avgDepression30d"]))
    check("maxScore 27", s["maxScore"] == 27, str(s["maxScore"]))

    print("\n== 2. 再做一次完整 SCL-90：不许进均值、不许拉低 ==")
    r90 = assess(h2, "scl90", [3] * 90)
    check("SCL-90 不给抑郁分", "depression" not in r90, str(list(r90.keys())))
    s = client.get("/api/admin/stats", headers=adm).json()["emotion"]
    check("测评总数 2", s["assessments"] == 2, str(s["assessments"]))
    check("★ 计入均值的仍只有 1 次", s["assessed30d"] == 1, str(s["assessed30d"]))
    check("★ 均值没被拉到 9.0", s["avgDepression30d"] == 18.0, str(s["avgDepression30d"]))
    check("maxScore 仍是 27", s["maxScore"] == 27, str(s["maxScore"]))

    print("\n== 3. 量表分布：只三种，计数真实 ==")
    by = {x["scale"]: x for x in s["byScale"]}
    check("三种量表", set(by) == {"phq-full", "scl90", "phq-lite"}, str(list(by)))
    check("精简 16 题 1 次", by["phq-full"]["count"] == 1, str(by["phq-full"]))
    check("完整 SCL-90 1 次", by["scl90"]["count"] == 1, str(by["scl90"]))
    check("旧版 8 题 0 次", by["phq-lite"]["count"] == 0, str(by["phq-lite"]))
    check("没有趣味量表", not ({"mbti", "disc", "big5"} & set(by)), str(list(by)))

    print("\n== 4. 旧 8 题版混进来：max 取最大，不把 27 改回 12 ==")
    r8 = assess(h1, "phq-lite", [3] * 8)            # 抑郁 12 / 焦虑 12，满分 12
    check("8 题版抑郁 12", r8["depression"] == 12, str(r8["depression"]))
    s = client.get("/api/admin/stats", headers=adm).json()["emotion"]
    check("计入均值的 2 次", s["assessed30d"] == 2, str(s["assessed30d"]))
    check("★ maxScore 取较大者 27", s["maxScore"] == 27, str(s["maxScore"]))
    check("均值 (18+12)/2 = 15.0", s["avgDepression30d"] == 15.0, str(s["avgDepression30d"]))
    by = {x["scale"]: x for x in s["byScale"]}
    check("旧版 8 题计到 1 次", by["phq-lite"]["count"] == 1, str(by["phq-lite"]))

    print("\n== 5. 非管理员拿不到这份数据 ==")
    r = client.get("/api/admin/stats", headers=h1)
    check("普通用户 403", r.status_code == 403, str(r.status_code))
    r = client.get("/api/admin/stats")
    check("未登录 401/403", r.status_code in (401, 403), str(r.status_code))

    print("\n== 6. 完整版因子分：分段算对，且与前端题库一致 ==")
    # 前 12 题（躯体化）全 5 分，其余全 1 分 —— 只有躯体化应该等于 5.0
    ans = [5] * 12 + [1] * 78
    r = client.post("/api/emotion/assess", json={"scale": "scl90", "answers": ans}, headers=h1).json()["result"]
    fs = r.get("factors") or {}
    check("十项因子都在", len(fs) == 10, str(list(fs)))
    check("躯体化 5.0", fs.get("som") == 5.0, str(fs.get("som")))
    check("强迫 1.0", fs.get("obs") == 1.0, str(fs.get("obs")))
    check("睡眠与饮食 1.0", fs.get("add") == 1.0, str(fs.get("add")))
    check("因子值都在 1~5", all(1 <= v <= 5 for v in fs.values()), str(fs))

    print("\n== 7. 后端因子分段 == 前端题库（防两边漂移）==")
    import re as _re
    from routers.emotion import SCL_FACTORS
    js = open(os.path.join(os.path.dirname(__file__), "..", "frontend", "js", "quiz",
                           "scale-scl90.js"), encoding="utf-8").read()
    body = js[js.index("const SCL_ITEMS"): js.index("];", js.index("const SCL_ITEMS"))]
    items = _re.findall(r'\{ n: \d+, f: "(\w+)"', body)
    check("前端仍是 90 题", len(items) == 90, str(len(items)))
    from collections import Counter
    js_cnt = Counter(items)
    js_order = list(dict.fromkeys(items))
    check("因子顺序一致", js_order == [k for k, _l, _a, _b in SCL_FACTORS], str(js_order))
    ok_seg = True
    detail = ""
    for key, _label, a, b in SCL_FACTORS:
        if js_cnt[key] != b - a:
            ok_seg = False
            detail += f"{key} 前端{js_cnt[key]}题/后端{b - a}题 "
    check("★ 每个因子的题数与后端分段一致", ok_seg, detail or "全部匹配")
    check("分段总长 90", sum(b - a for _k, _l, a, b in SCL_FACTORS) == 90, "")

    print("\n== 8. 看板能切换：scl 组单独聚合 ==")
    s2 = client.get("/api/admin/stats", headers=adm).json()["emotion"]
    sc = s2.get("scl") or {}
    check("有 scl 分组", bool(sc), str(sc)[:60])
    check("完整版次数 2", sc.get("count30d") == 2, str(sc.get("count30d")))
    check("GSI 均值算出来了", 1 <= float(sc.get("gsi") or 0) <= 5, str(sc.get("gsi")))
    check("满分 5", sc.get("max") == 5, str(sc.get("max")))
    f2 = {x["key"]: x for x in sc.get("factors") or []}
    # 两次完整版：一次躯体化 5.0、一次全 3.0 -> 均值 4.0
    check("躯体化因子均值 4.0", f2.get("som", {}).get("value") == 4.0, str(f2.get("som")))
    check("每个因子带样本数", all(x["n"] == 2 for x in sc["factors"]), str([x["n"] for x in sc["factors"]]))
    # 精简 1 次 + 旧 8 题 1 次；两次 SCL-90 都不能算进来
    check("PHQ 组不受影响（仍是 2 次）", s2["assessed30d"] == 2, str(s2["assessed30d"]))

print(f"\n合计：{_pass} 通过，{_fail} 失败")
sys.exit(1 if _fail else 0)
