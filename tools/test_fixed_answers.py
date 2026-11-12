"""固定口径：手册目录、校历放假、以及「不知道就说不知道」。

## 这三条为什么钉在一起

三者均为**追问胶囊中的问题**，触发频率高，答案必须确定且可重复，
不能依赖模型即时生成：

  · 「手册里都写了哪些流程」若落入 plan，会读取课表、计算空档并产出七天计划。
  · 「什么时候放寒假」若交由模型转述校历，可能出现「2027-01-21 开始放寒假」
    与「学校手册里没有写这一条」并存的自相矛盾。
  · 「学校有哪些社团」「推荐几本书」既不在手册中，也不属规划请求，
    应统一回复「未查到，不生成计划」。

跑法：python tools/test_fixed_answers.py
"""
import os
import sys
import tempfile

_tmp = tempfile.mkdtemp(prefix="fixed_")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_tmp, "fixed.db")
os.environ["GLM_API_KEY"] = ""
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""
os.environ["AMAP_WEB_KEY"] = ""
os.environ["ADMIN_USERNAME"] = ""
os.environ["ADMIN_PASSWORD"] = ""
os.environ["DEMO_USERNAME"] = ""
os.environ["DEMO_PASSWORD"] = ""

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from fastapi.testclient import TestClient              # noqa: E402
from main import app                                   # noqa: E402
from routers.planner import _ask_without_plan, _doc_catalog_answer   # noqa: E402
from services.rag_docs import DOC_INDEX, doc_catalog, load_docs       # noqa: E402
from services.study_agent import calendar_answer, calendar_facts      # noqa: E402

_pass = _fail = 0


def check(name, ok, detail=""):
    global _pass, _fail
    if ok:
        _pass += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        _fail += 1
        print(f"  [FAIL] {name}  {detail}")


print("== 1. 手册目录：篇数、分组、每个文件都有短名 ==")
files = [d["name"] for d in load_docs()]
groups = doc_catalog()
counts = {g["group"]: len(g["items"]) for g in groups}
check("语料 29 篇", len(files) == 29, str(len(files)))
check("教务 14 / 图书馆 11 / 后勤 3 / 信息 1",
      counts == {"教务": 14, "图书馆": 11, "后勤": 3, "信息": 1}, str(counts))
missing = [n for n in files if n not in DOC_INDEX]
check("目录里没有漏登记的语料", not missing, str(missing))
extra = [n for n in DOC_INDEX if n not in files]
check("短名表里没有多余条目", not extra, str(extra))
text = _doc_catalog_answer()
check("回答里带总篇数", "29 篇" in text, text[:40])
check("回答里带分组篇数", "教务 14 篇" in text and "图书馆 11 篇" in text, text[:80])
check("回答里能点到具体事项", "休学" in text and "开放时间" in text)
check("目录不是模型生成的（不出现「学习计划」）", "学习计划" not in text)

print("\n== 2. 校历：放假日期直接读文档，不许自相矛盾 ==")
f = calendar_facts()
check("取到寒假/暑假/开学", f.get("winter") == "2027-01-21" and f.get("summer") == "2027-07-08"
      and f.get("term2") == "2027-02-22", str(f))
w = calendar_answer("什么时候放寒假") or ""
check("寒假给日期", "2027-01-21" in w, w[:60])
check("寒假带星期", "周四" in w, w[:60])
check("寒假带第二学期开学", "2027-02-22" in w, w[:80])
check("寒假带出处", "来源：《阳光学院2026-2027学年校历》" in w, w[:100])
check("不再出现「没有写」", "没有写" not in w, w[:80])
s = calendar_answer("什么时候放暑假") or ""
check("暑假给日期", "2027-07-08" in s, s[:60])
check("不是放假题不接", calendar_answer("寒假要准备什么") is None)

print("\n== 3. 「问了事但没让排计划」：该说不知道 ==")
YES = ["学校手册里都写了哪些流程", "学校有哪些社团", "推荐几本书",
       "考试重点是什么", "图书馆周末开吗", "这个专业怎么样"]
NO = ["帮我排这周计划", "这周怎么安排复习", "期末冲刺 7 天怎么排",
      "帮我规划一下明天", "下周要考试了帮我排个计划"]
for q in YES:
    check(f"拦住「{q}」", _ask_without_plan(q))
for q in NO:
    check(f"放行「{q}」", not _ask_without_plan(q))

print("\n== 4. 端到端：四次固定回答，都不排计划 ==")
with TestClient(app) as client:
    r = client.post("/api/auth/register", json={"username": "fixed_user", "password": "fixed-pass-123"})
    tok = r.json()["access_token"]
    H = {"Authorization": "Bearer " + tok, "X-Campus-Token": tok}

    def ask(q):
        r = client.post("/api/planner/plan", json={"goal": q, "days": 7}, headers=H)
        return r.status_code, (r.json().get("plan") or "")

    code, plan = ask("学校手册里都写了哪些流程")
    check("目录题 200", code == 200, str(code))
    check("目录题给的是目录", "29 篇" in plan and "教务 14 篇" in plan, plan[:60])
    check("目录题没有排计划", "学习计划" not in plan and "08:00" not in plan, plan[:80])

    code, plan = ask("什么时候放寒假")
    check("寒假题 200", code == 200, str(code))
    check("寒假题给日期", "2027-01-21" in plan, plan[:60])
    check("寒假题不矛盾", "没有写" not in plan, plan[:80])

    code, plan = ask("学校有哪些社团")
    check("不知道的题 200", code == 200, str(code))
    check("不知道就说不知道", "没查到确定的答案" in plan, plan[:80])
    check("不知道也不排计划", "学习计划" not in plan and "08:00" not in plan, plan[:80])

    # 点名了科目才算"真规划请求"：没课表又没说科目时会先反问（见 test_no_fabrication）。
    code, plan = ask("这周怎么安排高数复习")
    check("真规划请求仍能出计划", code == 200 and len(plan) > 200, f"{code} len={len(plan)}")
    check("没有把规划请求误判成「不知道」", "没查到确定的答案" not in plan, plan[:60])

print(f"\n合计：{_pass} 通过，{_fail} 失败")
sys.exit(1 if _fail else 0)
