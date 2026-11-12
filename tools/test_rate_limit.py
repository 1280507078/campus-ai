"""限流闸：烧额度的接口要有上限，正常使用不能被打扰。

## 为什么值得单独测

限流最常见的失效不是「没限住」，而是**限错了对象**：

  · key 里没带 user.id，所有人共用一个计数 -> 第一个用户问满 20 次，
    全站其他人全部 429；
  · 限得太紧，正常用户连问几句就被拦 -> 正常使用被误伤；
  · 状态跨请求不累积（每次新建计数器）-> 看着有闸，实际一次没拦。

所以下面三条都要断言：**能拦住、只拦该拦的人、正常量放行**。

跑法：python tools/test_rate_limit.py
"""
import os
import sys
import tempfile

_tmp = tempfile.mkdtemp(prefix="rate_")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_tmp, "rate.db")
os.environ["GLM_API_KEY"] = ""
os.environ["QDRANT_URL"] = ""
os.environ["AMAP_WEB_KEY"] = ""
os.environ["ADMIN_USERNAME"] = ""
os.environ["ADMIN_PASSWORD"] = ""
os.environ["DEMO_USERNAME"] = ""
os.environ["DEMO_PASSWORD"] = ""

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from fastapi.testclient import TestClient          # noqa: E402
from main import app                               # noqa: E402
from services.rate_limit import allow, reset       # noqa: E402

_pass = _fail = 0


def check(name, ok, detail=""):
    global _pass, _fail
    if ok:
        _pass += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        _fail += 1
        print(f"  [FAIL] {name}  {detail}")


def login(client, name):
    client.post("/api/auth/register", json={"username": name, "password": "rate-pass-123"})
    r = client.post("/api/auth/login", json={"username": name, "password": "rate-pass-123"})
    tok = r.json()["access_token"]
    return {"Authorization": "Bearer " + tok, "X-Campus-Token": tok}


print("== 1. 纯函数：窗口、上限、隔离 ==")
reset()
check("第一次放行", allow("k", 2, 60))
check("第二次放行", allow("k", 2, 60))
check("第三次拦住", not allow("k", 2, 60))
check("换一个 key 不受影响", allow("k2", 2, 60))
reset()
check("reset 后重新计数", allow("k", 2, 60))
check("时间窗口过期后重新放行", allow("w", 1, 0.01) and (__import__("time").sleep(0.05) or allow("w", 1, 0.01)))

print("\n== 2. 计划接口：20 次内放行，第 21 次 429 ==")
with TestClient(app) as client:
    A = login(client, "rate_a")
    B = login(client, "rate_b")
    reset()

    codes = []
    for i in range(20):
        r = client.post("/api/planner/plan", json={"goal": "现在几点", "days": 1}, headers=A)
        codes.append(r.status_code)
    check("前 20 次都是 200", codes == [200] * 20, str(codes[-5:]))
    r = client.post("/api/planner/plan", json={"goal": "现在几点", "days": 1}, headers=A)
    check("第 21 次 429", r.status_code == 429, str(r.status_code))
    check("429 说的是人话", "快" in r.text, r.text[:80])

    # 错的时候：key 没带 user.id，A 用满之后 B 也进不来。
    r = client.post("/api/planner/plan", json={"goal": "现在几点", "days": 1}, headers=B)
    check("另一个用户不受影响", r.status_code == 200, str(r.status_code))

    print("\n== 3. 识图：8 次内放行（未配模型也要计数）==")
    reset()
    tiny = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
            "YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
    codes = []
    for i in range(9):
        r = client.post("/api/planner/import-image", json={"image": tiny}, headers=B)
        codes.append(r.status_code)
    check("前 8 次不是 429", all(c != 429 for c in codes[:8]), str(codes))
    check("第 9 次 429", codes[8] == 429, str(codes))

    print("\n== 4. 情绪对话：30 次内放行 ==")
    reset()
    codes = []
    for i in range(31):
        r = client.post("/api/emotion/chat", json={"message": "有点累"}, headers=B)
        codes.append(r.status_code)
    check("前 30 次不是 429", all(c != 429 for c in codes[:30]), str(set(codes[:30])))
    check("第 31 次 429", codes[30] == 429, str(codes[-3:]))

    print("\n== 5. 登录：同一用户名 10 次失败后限流 ==")
    reset()
    codes = []
    for i in range(11):
        r = client.post("/api/auth/login", json={"username": "nobody_here", "password": f"wrong-{i}"})
        codes.append(r.status_code)
    check("前 10 次是 401", codes[:10] == [401] * 10, str(codes))
    check("第 11 次 429", codes[10] == 429, str(codes[-3:]))
    # 被锁的是这个用户名，不能连累别人
    r = client.post("/api/auth/login", json={"username": "rate_b", "password": "rate-pass-123"})
    check("另一个用户名还能登录", r.status_code == 200, str(r.status_code))

print(f"\n合计：{_pass} 通过，{_fail} 失败")
sys.exit(1 if _fail else 0)
