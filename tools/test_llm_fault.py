"""故障注入：把模型端打坏，看对话还能不能好好说话。

## 为什么单独立一个测试

单元测试都是「模型正常返回」的世界。真实世界最常见的不是正常，而是：

  · 额度用尽 —— 智谱返回 429（这正是本项目实际遇到过的）
  · 网关抽风 —— 返回 500 或一坨 HTML
  · 兼容层升级 —— 返回体里少了 choices / content 变成 null

这几种情况下，`services/glm.py` 的约定是「一律返回空、由上层降级」。
但只要上层某个分支没考虑空串（比如 `reply[:20]` 或 `json.loads`），
用户看到的就是 500 或白屏 —— 而本机一切正常，最难复现。

所以这里用**本地假模型**逐个模拟这些返回，然后断言三件事：
  1. HTTP 还是 200（不把上游故障变成自己的 500）；
  2. 正文非空（有降级文案，不是空泡泡）；
  3. 不泄露技术细节（正文里没有 Traceback / Exception / http 状态码原文）。

跑法：python tools/test_llm_fault.py
"""
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ── 假模型：行为由一个全局变量切换，测一个模式改一次 ──────────────────
MODE = {"name": "ok"}

_OK_BODY = {
    "model": "mock",
    "choices": [{"message": {"role": "assistant", "content": "【MOCK】先看课表，再安排复习。"}}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):        # 别把假模型的访问日志刷满屏
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)            # 必须读完，否则客户端会看到连接被重置
        mode = MODE["name"]
        if mode == "quota":
            body, code = b'{"error":{"code":"1302","message":"quota exceeded"}}', 429
        elif mode == "server500":
            body, code = b"<html>502 Bad Gateway</html>", 500
        elif mode == "badjson":
            body, code = b"not a json at all", 200
        elif mode == "emptychoices":
            body, code = b'{"choices":[]}', 200
        elif mode == "nullcontent":
            body, code = b'{"choices":[{"message":{"content":null}}]}', 200
        elif mode == "html200":
            # 有些网关出错时返回 200 + 登录页 HTML，json 解析会抛异常
            body, code = b"<html><body>gateway error</body></html>", 200
        else:
            body, code = json.dumps(_OK_BODY).encode(), 200
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


_srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
threading.Thread(target=_srv.serve_forever, daemon=True).start()
_mock_base = f"http://127.0.0.1:{_srv.server_port}/v1/"

# ── 环境必须在导入后端之前设好（config.settings 在 import 时读取）──────
_tmp = tempfile.mkdtemp(prefix="llm_fault_")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_tmp, "fault.db")
os.environ["GLM_API_KEY"] = "mock-key"          # 有 key 才会真的去请求
os.environ["GLM_BASE_URL"] = _mock_base
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""
os.environ["AMAP_WEB_KEY"] = ""
os.environ["ADMIN_USERNAME"] = ""
os.environ["ADMIN_PASSWORD"] = ""
os.environ["DEMO_USERNAME"] = ""
os.environ["DEMO_PASSWORD"] = ""

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from fastapi.testclient import TestClient            # noqa: E402
from main import app                                 # noqa: E402

_pass = _fail = 0


def check(name, ok, detail=""):
    global _pass, _fail
    if ok:
        _pass += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        _fail += 1
        print(f"  [FAIL] {name}  {detail}")


def _leaks(text: str) -> bool:
    bad = ("Traceback", "Exception", "Error 500", "Internal Server Error",
           "httpx.", "pydantic", "127.0.0.1:", "mock-key")
    return any(b in text for b in bad)


print("== 0. 建一个干净账号 ==")
with TestClient(app) as client:
    r = client.post("/api/auth/register", json={"username": "fault_user", "password": "fault-pass-123"})
    check("注册成功", r.status_code == 200, str(r.status_code))
    tok = r.json().get("access_token", "")
    H = {"Authorization": "Bearer " + tok, "X-Campus-Token": tok}

    MODES = ["ok", "quota", "server500", "badjson", "emptychoices", "nullcontent", "html200"]

    print("\n== 1. 排计划：模型八种返回都要能落地 ==")
    # 错的时候：429 直接把异常抛到接口层，用户看到 500 + 一页 Traceback；
    # 或者降级计划是空字符串，对话框里只有一个空气泡。
    for mode in MODES:
        MODE["name"] = mode
        r = client.post("/api/planner/plan",
                        json={"goal": "帮我排一份这周的学习计划，期末高数想上 85", "days": 7},
                        headers=H)
        ok = r.status_code == 200
        body = r.text
        plan = (r.json().get("plan") or "") if ok else ""
        check(f"[{mode}] 计划接口 200", ok, f"{r.status_code} {body[:120]}")
        check(f"[{mode}] 计划正文非空", bool(plan.strip()), f"len={len(plan)}")
        check(f"[{mode}] 不泄露技术细节", not _leaks(body))

    print("\n== 2. 情绪陪伴：模型挂了也要接住人 ==")
    for mode in ["quota", "server500", "nullcontent", "html200"]:
        MODE["name"] = mode
        r = client.post("/api/emotion/chat", json={"message": "我最近很累，什么都不想干"}, headers=H)
        ok = r.status_code == 200
        reply = (r.json().get("reply") or "") if ok else ""
        check(f"[{mode}] 对话接口 200", ok, str(r.status_code))
        check(f"[{mode}] 有一句能读的回复", len(reply.strip()) >= 6, reply[:60])
        check(f"[{mode}] 不泄露技术细节", not _leaks(r.text))

    print("\n== 3. 识图：模型全挂时要说人话，不是 500 ==")
    # 1x1 透明 PNG，足够触发「图能收到、模型读不出」的路径
    tiny = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
            "YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
    for mode in ["quota", "badjson", "nullcontent"]:
        MODE["name"] = mode
        r = client.post("/api/planner/import-image", json={"image": tiny}, headers=H)
        check(f"[{mode}] 识图不 500", r.status_code < 500, f"{r.status_code} {r.text[:120]}")
        if r.status_code < 500:
            check(f"[{mode}] 识图不泄露技术细节", not _leaks(r.text))

    print("\n== 4. 空图：应当 400 + 中文原因 ==")
    r = client.post("/api/planner/import-image", json={"image": ""}, headers=H)
    check("空图 400", r.status_code == 400, str(r.status_code))
    check("空图给的是人话", "图片" in r.text, r.text[:80])

    print("\n== 5. 天气 Key 为空：降级不报 500 ==")
    r = client.get("/api/map/weather", headers=H)
    check("天气接口 200", r.status_code == 200, str(r.status_code))
    data = r.json() if r.status_code == 200 else {}
    # 没配 Key 时必须明确告诉前端「这是占位」，否则界面会把假提示当实况。
    check("没 Key 时标成 placeholder", data.get("source") == "placeholder", str(data)[:100])
    check("占位也有一句能读的提示", bool((data.get("tip") or "").strip()), str(data)[:100])

    print("\n== 6. 高德路径规划不可用时，接口结构不能变 ==")
    # 前端读 raw.paths；没有 Key 时返回空 raw + configured=false，
    # 而不是把 null 丢过去让前端 `raw.paths.length` 报错。
    r = client.post("/api/map/route",
                    json={"origin": "119.2,26.0", "destination": "119.21,26.01"}, headers=H)
    check("路线接口 200", r.status_code == 200, str(r.status_code))
    if r.status_code == 200:
        data = r.json()
        check("无 Key 时 configured=false", data.get("configured") is False, str(data)[:80])
        check("raw 仍是对象", isinstance(data.get("raw"), dict), str(type(data.get("raw"))))

print(f"\n合计：{_pass} 通过，{_fail} 失败")
_srv.shutdown()
sys.exit(1 if _fail else 0)
