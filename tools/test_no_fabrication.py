"""「不知道就别编」：科目与教材进度都不许凭空生成。

## 这条为什么值得单独钉

线上实录（用户截图）：调用记录写着「读到 0 条课程/活动」，计划正文却是

    08:00-10:00 复习高等数学，完成第5章习题
    10:00-12:00 复习线性代数，完成第3章习题
    18:00-20:00 复习英语，完成20道阅读理解题

课表是空的、教材从没读过，**课名和章节全是编的**。用户的质问很直接：
「他都不知道我上什么课，也不知道我书本上什么章节，为什么这样子说」。

三条防线，这里逐条守：

  1. 课表为空且没点名科目 -> 固定反问，**不进模型**（`_NO_SUBJECT_ANSWER`）；
  2. 进了模型也要把可选科目写进消息（`build_user_message(subjects=...)`）；
  3. 出口再洗一遍编出来的「第 N 章」「N 道题」（`strip_fake_progress`）。

跑法：python tools/test_no_fabrication.py
"""
import os
import sys
import tempfile

_tmp = tempfile.mkdtemp(prefix="nofab_")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_tmp, "nofab.db")
os.environ["GLM_API_KEY"] = ""
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""
os.environ["AMAP_WEB_KEY"] = ""
os.environ["ADMIN_USERNAME"] = ""
os.environ["ADMIN_PASSWORD"] = ""
os.environ["DEMO_USERNAME"] = ""
os.environ["DEMO_PASSWORD"] = ""

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import asyncio                        # noqa: E402
import datetime as dt                 # noqa: E402

from fastapi.testclient import TestClient                      # noqa: E402
from main import app                                           # noqa: E402
from routers.planner import _names_subject, _NO_SUBJECT_ANSWER  # noqa: E402
from services import study_agent as A                           # noqa: E402

_pass = _fail = 0


def check(name, ok, detail=""):
    global _pass, _fail
    if ok:
        _pass += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        _fail += 1
        print(f"  [FAIL] {name}  {detail}")


print("== 1. 「这句话有没有点名科目」==")
YES = ["这周想复习高数", "帮我排运筹学的复习", "帮我排考研数学",
       "复习英语", "数据结构还没看完"]
NO = ["帮我排这周的复习计划", "这周怎么安排复习", "先按通用节奏排",
      "开学第一周怎么安排", "同学聚会怎么安排", "帮我做个学习计划",
      # 只说了章节、没说科目 —— 仍然得问「哪门课」
      "这周把第5章过完", "无论怎样都想排个计划"]
for q in YES:
    check(f"认得出「{q}」", _names_subject(q))
for q in NO:
    check(f"不误判「{q}」", not _names_subject(q))

print("\n== 2. 编出来的章节号 / 题量要删掉 ==")
raw = ("- 08:00-10:00 复习高等数学，完成第5章习题\n"
       "- 10:00-12:00 复习线性代数，完成第3章习题\n"
       "- 18:00-20:00 复习英语，完成20道阅读理解题\n"
       "- 19:00-20:00 整理笔记（第2单元）\n"
       "- 做第2套真题，30 道选择题")
out = A.strip_fake_progress(raw, "帮我排这周的复习计划")
check("第5章没了", "第5章" not in out and "第3章" not in out, out.splitlines()[0])
check("20道没了", "20道" not in out, out.splitlines()[2])
check("第2单元没了", "第2单元" not in out, out.splitlines()[3])
check("空括号不留", "（）" not in out, out.splitlines()[3])
check("句子还读得通（留着「习题」）", "完成习题" in out, out.splitlines()[0])
check("时间没被误删", "08:00-10:00" in out and "18:00-20:00" in out, out.splitlines()[0])
check("「阅读理解题」留着", "阅读理解题" in out, out.splitlines()[2])

print("\n== 3. 用户自己说的章节不准动 ==")
goal = "帮我复习高数第5章，做20道题"
same = "复习高数第5章，做20道题"
check("用户点名的原样保留", A.strip_fake_progress(same, goal) == same,
      A.strip_fake_progress(same, goal))
check("别的章节照样删", "第3章" not in A.strip_fake_progress("复习高数第3章", goal))

print("\n== 4. 提示词与消息里的科目约束 ==")
check("提示词有「不许编章节」一条", "⑬ **科目与教材进度都不能编**" in A.SYSTEM_PROMPT)
check("提示词不再要求「写明学哪一章」", "写明学哪一章" not in A.SYSTEM_PROMPT)
check("提示词不再说「按没有排课的一天给通用节奏」",
      "按「一名没有排课的大学生的一天」给通用节奏" not in A.SYSTEM_PROMPT)
msg_empty = A.build_user_message(dt.date(2026, 11, 12), 3, "帮我排复习计划", subjects=[])
check("空课表：明说不要写课程名", "不要写任何具体课程名" in msg_empty, msg_empty[:60])
msg_have = A.build_user_message(dt.date(2026, 11, 12), 3, "排复习计划",
                                subjects=["高等数学", "大学英语"])
check("有课表：把课名写成白名单", "高等数学、大学英语" in msg_have and "只能排这些课" in msg_have,
      msg_have[:80])
check("调用方没给科目时不乱加约束",
      "不要写任何具体课程名" not in A.build_user_message(dt.date(2026, 11, 12), 3, "g"))

print("\n== 5. 模型真的编了，也会被洗掉 ==")


async def _fake_tools(messages, tools, **kw):
    return {"content": "2026年11月12日（周四）的学习计划如下：\n"
                       "- 08:00-10:00 复习高等数学，完成第5章习题\n"
                       "- 10:00-12:00 复习线性代数，完成第3章习题\n"
                       "- 18:00-20:00 复习英语，完成20道阅读理解题",
            "tool_calls": []}


_real = A.glm_chat_tools
A.glm_chat_tools = _fake_tools
try:
    plan, trace = asyncio.run(A.run_study_agent(
        db=None, user=None, courses=[], goal="帮我排这周的复习计划", days=7))
finally:
    A.glm_chat_tools = _real
check("输出里没有第5章", "第5章" not in plan and "第3章" not in plan, plan[:60])
check("输出里没有 20 道", "20道" not in plan, plan[:60])
check("正文没被洗空", len(plan) > 40, str(len(plan)))

print("\n== 6. 端到端：课表为空时不排计划 ==")
with TestClient(app) as client:
    client.post("/api/auth/register", json={"username": "nofab", "password": "nofab-pass-123"})
    tok = client.post("/api/auth/login",
                      json={"username": "nofab", "password": "nofab-pass-123"}).json()["access_token"]
    H = {"X-Campus-Token": tok}

    def ask(q):
        r = client.post("/api/planner/plan", json={"goal": q, "days": 7}, headers=H)
        return r.status_code, r.json()

    code, j = ask("帮我排这周的复习计划")
    plan = j.get("plan") or ""
    check("截图那句话 200", code == 200, str(code))
    check("直接说清「不知道你上什么课」", "不知道你在上什么课" in plan, plan[:50])
    # 回答里**不许**再举那个编出来的例子：用户不需要被提醒"你差点排了高数第 5 章"，
    # 那既像辩解，也把他的科目名重新念了一遍。
    check("没有排出任何时段", "08:00" not in plan and "10:00-" not in plan, plan[:80])
    check("不引用编造的例子", "高等数学" not in plan and "第 5 章" not in plan, plan[:80])
    check("说清为什么排不了", "对不上" in plan, plan[:60])
    check("给出两条出路", "导入课表" in plan and "通用节奏" in plan, plan[-60:])
    check("调用记录如实写着 0 条",
          any(t.get("summary") == "读到 0 条课程/活动" for t in (j.get("trace") or [])),
          str(j.get("trace")))

    code, j = ask("这周怎么安排复习")
    check("同义句一样拦", "不知道你在上什么课" in (j.get("plan") or ""), (j.get("plan") or "")[:40])

    # 说了「先按通用节奏排」就放行 —— 这是给没有课表的用户的出口，不能堵死
    code, j = ask("先按通用节奏排")
    plan = j.get("plan") or ""
    check("说了通用节奏就照排", code == 200 and "时间表还是空的" in plan, plan[:60])
    check("通用框架里也没有具体课名", "高等数学" not in plan, plan[:80])

print("\n== 7. 有课表时：科目来自课表，章节仍然不许编 ==")
with TestClient(app) as client:
    tok = client.post("/api/auth/login",
                      json={"username": "nofab", "password": "nofab-pass-123"}).json()["access_token"]
    H = {"X-Campus-Token": tok}
    client.post("/api/planner/timetable", headers=H, json={"courses": [
        {"date": "2026-11-12", "slot_order": 1, "name": "数据结构",
         "type": "course", "start": "08:10", "end": "08:55"},
        {"date": "2026-11-12", "slot_order": 2, "name": "大学英语",
         "type": "course", "start": "09:00", "end": "09:45"},
    ]})
    r = client.post("/api/planner/plan",
                    json={"goal": "帮我排这周的复习计划", "days": 3}, headers=H)
    plan = r.json().get("plan") or ""
    check("有课表就不再说不知道", "不知道你在上什么课" not in plan, plan[:60])
    check("有课表时照常出计划", len(plan) > 100, str(len(plan)))
    check("计划里没编章节", "第5章" not in plan and "第3章" not in plan, plan[:80])

print(f"\n合计：{_pass} 通过，{_fail} 失败")
sys.exit(1 if _fail else 0)
