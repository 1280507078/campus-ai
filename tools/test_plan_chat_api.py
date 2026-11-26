#!/usr/bin/env python3
"""学业规划对话「存后端」的契约测试。

跑法：python tools/test_plan_chat_api.py

## 这个文件在钉什么

**1. 一人一条，整体覆盖，不做逐条增删。**
   这个接口的语义是「把这一屏对话存成这样子」（PUT，不是 POST 追加）。
   钉它是为了防止有一天有人改成 append —— 那样用户连点两次发送、
   或者手机和电脑同时开着，就会长出两份交错的对话。

**2. 存进来的是**别人写的东西**，必须洗干净再入库。**
   前端的 localStorage 是可以被随手改的（F12 一行代码），
   所以 role 只能是 user/assistant、content 必须是字符串、单条有字数上限、
   trace 只留「工具名 / 成败 / 是否命中 / 一句摘要」。
   ★ 这条尤其重要：trace 里原本带着工具**原始参数和返回值**，
     那些东西可能含课表位置、待办内容，不该被当成日志塞进另一张表。

**3. 12 条上限两端必须一致。**
   前端 `PLAN_CHAT_KEEP`（少存点，localStorage 有配额）与后端
   `MAX_CHAT_MESSAGES`（少存点，别把 SQLite 当对象存储）如果对不上，
   就会出现「刚聊的两句，换个设备打开没了」——而且两边各自看起来都没错。
   ⚠️ 跨语言，静态检查看不出来，所以在这里比对。

**4. 注销 / 数据导出必须带上 plan_chats。**
   与待办同一类问题：加了新表，忘了在 auth 的注销循环里加 ——
   结果就是「注销成功，但你的伴学对话还躺在库里」。跨文件，静态看不出来。

⚠️ 全程用 %TEMP% 下的临时库，不碰 backend/campus_ai.db。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"

_TMP_DB = Path(tempfile.gettempdir()) / f"campus_planchat_test_{os.getpid()}.db"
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
failed: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    global passed
    if cond:
        passed += 1
        print(f"  [PASS] {name}" + (f"  {extra}" if extra else ""))
    else:
        failed.append(name)
        print(f"  [FAIL] {name}  {extra}")


# ===========================================================================
print("\n--- ① 表结构：一人一条快照 ---")
from models.orm import PlanChat                          # noqa: E402

cols = {c.name: c for c in PlanChat.__table__.columns}
check("plan_chats 表存在", PlanChat.__tablename__ == "plan_chats", PlanChat.__tablename__)
check("有 user_id（按用户隔离）", "user_id" in cols)
check("★ user_id 是 unique（一人一条，PUT 才不会长出第二条）",
      bool(cols["user_id"].unique))
check("messages 是文本（存 JSON 字符串）", "messages" in cols)
check("有 updated_at（换设备时能看出这份对话是什么时候的）", "updated_at" in cols)
check("★ 没有 message 明细表（对话是整体覆盖，不拆行）",
      "plan_chat_messages" not in set(PlanChat.metadata.tables.keys()))

# ===========================================================================
print("\n--- ② 接口：往返 / 覆盖 / 洗数据 / 上限 ---")
from fastapi.testclient import TestClient                # noqa: E402
from main import app                                     # noqa: E402
import random                                            # noqa: E402

import routers.planner as planner_mod                    # noqa: E402


def mkuser(client) -> tuple[dict, int]:
    """注册 + 登录，返回（可用的两个头, user_id）。

    ⚠️ 两个头都发：托管网关会改写 Authorization，后端优先读 X-Campus-Token。
    头字典里不要塞非字符串的自定义键 —— httpx 会把它当请求头发出去并报错。
    """
    u = "pc%d" % random.randint(10000000, 99999999)
    client.post("/api/auth/register", json={"username": u, "password": "test123456"})
    d = client.post("/api/auth/login",
                    json={"username": u, "password": "test123456"}).json()
    tk = d["access_token"]
    h = {"X-Campus-Token": tk, "Authorization": "Bearer " + tk}
    uid = client.get("/api/auth/me", headers=h).json()["id"]
    return h, uid


with TestClient(app) as client:
    check("未登录读对话 -> 401", client.get("/api/planner/chat").status_code == 401)
    check("未登录写对话 -> 401",
          client.put("/api/planner/chat", json={"messages": []}).status_code == 401)
    check("未登录也不能把别人的对话清空",
          client.put("/api/planner/chat", json={"messages": []}).status_code == 401)

    A, A_ID = mkuser(client)
    B, B_ID = mkuser(client)

    # ---- 空账号 ----
    r = client.get("/api/planner/chat", headers=A)
    check("新账号读对话 -> 200 且是空列表（不是 404）",
          r.status_code == 200 and r.json()["messages"] == [], str(r.json()))

    # ---- 往返 ----
    msgs = [
        {"role": "user", "content": "帮我排一周的学习计划"},
        {"role": "assistant", "content": "## 周一\n- 高数 2h",
         "trace": [{"tool": "get_timetable", "ok": True, "summary": "读到 6 条安排"},
                   {"tool": "find_free_slots", "ok": True, "summary": "未来 7 天有 12 个空档"}]},
    ]
    r = client.put("/api/planner/chat", json={"messages": msgs}, headers=A)
    check("写对话 -> 200", r.status_code == 200, str(r.status_code))
    back = client.get("/api/planner/chat", headers=A).json()["messages"]
    check("★ 读回来和写进去一致（顺序也不许乱）",
          [m["content"] for m in back] == [m["content"] for m in msgs],
          str([m["role"] for m in back]))
    check("role 保住了", [m["role"] for m in back] == ["user", "assistant"])
    check("trace 也保住了（悬浮能看到 Agent 查了什么）",
          len(back[1].get("trace") or []) == 2, str(back[1].get("trace")))

    # ---- 整体覆盖（不是追加）----
    r = client.put("/api/planner/chat",
                   json={"messages": [{"role": "user", "content": "换成只排两天"}]},
                   headers=A)
    back = client.get("/api/planner/chat", headers=A).json()["messages"]
    check("★★ 再写一次是**覆盖**，不是追加（连点两次不会长出两份）",
          len(back) == 1 and back[0]["content"] == "换成只排两天", str(len(back)))

    from database import get_session_factory              # noqa: E402
    db = get_session_factory()()
    try:
        n_rows = db.query(PlanChat).filter(PlanChat.user_id == A_ID).count()
        n_all = db.query(PlanChat).count()
    finally:
        db.close()
    check("★ 写了三次，这个人库里仍然只有一条（PUT 是覆盖，不会长成三条）",
          n_rows == 1, f"{n_rows} 条")
    check("★ 没写过的人一条都没有（不给他凭空建空行）", n_all == 1, f"库里共 {n_all} 条")

    # ---- 洗数据 ----
    dirty = [
        {"role": "system", "content": "你是一个助手"},                 # 非法 role
        {"role": "user", "content": ""},                              # 空正文
        {"role": "user", "content": "   "},                           # 全空白
        {"role": "user", "content": 123},                             # 不是字符串
        {"role": "tool", "content": "x"},                             # 非法 role
        {"role": "user", "content": "正常一句。", "id": 999, "ts": 1},  # 多余字段
        "不是对象",                                                    # 不是 dict
        None,
    ]
    r = client.put("/api/planner/chat", json={"messages": dirty}, headers=A)
    back = r.json()["messages"]
    check("★ 非法 role（system / tool）被丢", [m["role"] for m in back] == ["user"],
          str([m.get("role") for m in back]))
    check("★ 空正文 / 非字符串正文被丢", len(back) == 1, str(back))
    check("★ 多余字段（id / ts）不入库，只留 role/content",
          set(back[0].keys()) == {"role", "content"}, str(sorted(back[0].keys())))

    # ---- 超长截断 ----
    r = client.put("/api/planner/chat",
                   json={"messages": [{"role": "user", "content": "长" * 9000}]},
                   headers=A)
    n = len(r.json()["messages"][0]["content"])
    check("★ 单条正文被截到 MAX_CHAT_CHARS（别把 SQLite 当对象存储）",
          n == planner_mod.MAX_CHAT_CHARS, f"入库存了 {n} 字")

    # ---- trace 清洗 ----
    fat_trace = [{"tool": f"t{i}", "ok": True, "summary": "摘要" * 300,
                  "args": {"secret": "x"}, "result": {"leak": "课表位置"}}
                 for i in range(20)]
    fat_trace.append({"args": {"no_tool": 1}})          # 没有 tool 名 -> 丢
    fat_trace.append("不是字典")                          # -> 丢
    r = client.put("/api/planner/chat",
                   json={"messages": [{"role": "assistant", "content": "排好了",
                                       "trace": fat_trace}]}, headers=A)
    tr = r.json()["messages"][0]["trace"]
    check("★ trace 最多留 10 条", len(tr) == 10, str(len(tr)))
    check("★ trace 只留 tool/ok/hit/summary 四样（原始参数和返回值不入库）",
          all(set(x.keys()) == {"tool", "ok", "hit", "summary"} for x in tr),
          str(sorted(tr[0].keys())))
    check("hit 默认 true（没传 hit 的老对话不会被画成「没查到」）",
          all(x["hit"] is True for x in tr))
    check("★ trace 的 summary 截到 200 字",
          all(len(x["summary"]) <= 200 for x in tr), str(len(tr[0]["summary"])))
    check("★ trace 里的原始参数 / 返回值被剥掉（可能含课表位置、待办内容）",
          all("args" not in x and "result" not in x for x in tr))

    # ---- hit=false / failed 要活过落库 ----
    # 这两个一旦被洗掉，重开浏览器后「查过、没有」会变回绿勾、
    # 「这条没答上来」会长得和正经回答一样 —— 而这正是它要防的。
    r = client.put("/api/planner/chat", json={"messages": [
        {"role": "user", "content": "校园卡丢了怎么补"},
        {"role": "assistant", "content": "手册里没写，问教务处。", "failed": True,
         "retry": "校园卡丢了怎么补",
         "trace": [{"tool": "search_campus_docs", "ok": True, "hit": False,
                    "summary": "手册里没有相关条目"}]},
    ]}, headers=A)
    back = r.json()["messages"][-1]
    check("★ hit=false 落库后仍是 false（重载不会把「没查到」画成绿勾）",
          back["trace"][0]["hit"] is False, str(back["trace"][0]))
    check("★ failed 落库后仍在（重载后还能看到「没答上来」）",
          back.get("failed") is True, str(back.get("failed")))
    check("retry 原话不重复入库（上一句 user 就是它，省一份冗余）",
          "retry" not in back, str(sorted(back.keys())))

    # ---- 12 条上限 ----
    many = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"第{i}句"}
            for i in range(20)]
    r = client.put("/api/planner/chat", json={"messages": many}, headers=A)
    back = r.json()["messages"]
    check("★ 最多留 MAX_CHAT_MESSAGES 条", len(back) == planner_mod.MAX_CHAT_MESSAGES,
          f"{len(back)} / 上限 {planner_mod.MAX_CHAT_MESSAGES}")
    check("★★ 截掉的是**开头**的，留下的是最近的（否则换设备只看到最早那几句）",
          back[-1]["content"] == "第19句" and back[0]["content"] == "第8句",
          f"{back[0]['content']} … {back[-1]['content']}")

    # ---- 两个账号互不干扰 ----
    back_b = client.get("/api/planner/chat", headers=B).json()["messages"]
    check("★★ 读别人的对话读不到（A 写了 12 条，B 还是空的）", back_b == [], str(len(back_b)))
    client.put("/api/planner/chat", json={"messages": [{"role": "user", "content": "B 的话"}]},
               headers=B)
    back_a = client.get("/api/planner/chat", headers=A).json()["messages"]
    check("B 写完之后 A 的对话没被改", back_a[-1]["content"] == "第19句", back_a[-1]["content"])

    # ---- 清空 ----
    r = client.put("/api/planner/chat", json={"messages": []}, headers=A)
    back = client.get("/api/planner/chat", headers=A).json()["messages"]
    check("★★ 写空列表 = 真清空（「清空对话」靠这条，否则下次进页面又被拉回来）",
          r.status_code == 200 and back == [], str(back))
    db = get_session_factory()()
    try:
        left = db.query(PlanChat).filter(PlanChat.user_id == A_ID).count()
    finally:
        db.close()
    check("清空后那一行还在（只是 messages 空），下次写直接覆盖这一行",
          left == 1, f"{left} 行")

    # ---- 脏 JSON 兜底 ----
    db = get_session_factory()()
    try:
        row = db.query(PlanChat).filter(PlanChat.user_id == A_ID).one()
        row.messages = "{不是 JSON"
        db.commit()
    finally:
        db.close()
    r = client.get("/api/planner/chat", headers=A)
    check("★ 库里的 JSON 坏了也不 500（按空对话处理）",
          r.status_code == 200 and r.json()["messages"] == [],
          f"{r.status_code} {str(r.json())[:40]}")

    # ---- 注销要带走对话 ----
    client.put("/api/planner/chat",
               json={"messages": [{"role": "user", "content": "注销前这句话"}]}, headers=A)
    db = get_session_factory()()
    try:
        before = db.query(PlanChat).filter(PlanChat.user_id == A_ID).count()
    finally:
        db.close()
    r = client.request("DELETE", "/api/auth/account", headers=A,
                       json={"password": "test123456"})
    check("注销 -> 200", r.status_code == 200, str(r.status_code))
    db = get_session_factory()()
    try:
        after_n = db.query(PlanChat).filter(PlanChat.user_id == A_ID).count()
        all_n = db.query(PlanChat).count()
    finally:
        db.close()
    check("★★ 注销后这个人的伴学对话一条不剩（漏了就是隐私事故）",
          before > 0 and after_n == 0, f"注销前 {before} 条 -> 注销后 {after_n} 条")
    check("别人的伴学对话没被误删", all_n > 0, f"库里还剩 {all_n} 条")

# ===========================================================================
print("\n--- ③ 数据导出要带上伴学对话（换包 / 注销前先输出）---")
from services import data_export                          # noqa: E402
from database import get_session_factory as _gsf          # noqa: E402
from models.orm import User as _User                      # noqa: E402

sdb = _gsf()()
try:
    u = _User(username="pc_export_%d" % os.getpid(), hashed_password="x")
    sdb.add(u)
    sdb.commit()
    sdb.add(PlanChat(user_id=u.id,
                     messages=json.dumps([{"role": "user", "content": "导出的这句话"}],
                                         ensure_ascii=False)))
    sdb.commit()
    snap = data_export.collect(user_id=u.id)
    sq = snap.get("sqlite", {})
    check("★ 个人导出里统计到 plan_chats", sq.get("plan_chats") == 1, str(sq.get("plan_chats")))
    detail = sq.get("plan_chat_detail") or []
    check("★ 个人导出里带着对话明细（注销就没了，必须留全）",
          len(detail) == 1 and detail[0]["message_count"] == 1, str(detail)[:80])
    check("明细里能看到那句话",
          detail and detail[0]["messages"][0]["content"] == "导出的这句话")

    allsnap = data_export.collect()
    check("★ 全量导出也统计到 plan_chats",
          (allsnap.get("sqlite") or {}).get("plan_chats", 0) >= 1,
          str((allsnap.get("sqlite") or {}).get("plan_chats")))
finally:
    sdb.close()

src = (BACKEND / "services" / "data_export.py").read_text(encoding="utf-8")
check("★ 导出的打印清单里有「伴学对话」这一行（用户看得懂的中文）",
      '"伴学对话"' in src)

# ===========================================================================
print("\n--- ④ 前后端上限必须一致（跨语言，静态检查看不出来）---")
js = (ROOT / "frontend" / "js" / "planner-plan.js").read_text(encoding="utf-8")
m = None
for line in js.splitlines():
    if line.strip().startswith("const PLAN_CHAT_KEEP"):
        m = line
        break
check("前端有 PLAN_CHAT_KEEP", m is not None, str(m))
if m:
    front_n = int(m.split("=")[1].strip().rstrip(";"))
    check("★★ 前端 PLAN_CHAT_KEEP == 后端 MAX_CHAT_MESSAGES（对不上会「刚聊的两句换设备没了」）",
          front_n == planner_mod.MAX_CHAT_MESSAGES,
          f"前端 {front_n} / 后端 {planner_mod.MAX_CHAT_MESSAGES}")

# ===========================================================================
print("\n--- ⑤ 前端接线（静态）---")
check("initPlanPage 里读了云端对话（syncPlanChatFromServer 被调用）",
      "syncPlanChatFromServer()" in js)
check("★ 云端对话与课表并行读（串行会让顶栏晚一拍）",
      "Promise.all([" in js and "syncPlanChatFromServer()," in js)
check("★★ clearPlanChat 里也清了云端（只清本地的话「清空」是假的）",
      "savePlanChat();" in js.split("function clearPlanChat()")[1].split("\n}")[0])
check("★ 同步失败不弹 toast（他本来只是在聊天）",
      "对话同步到云端失败" in js)
check("★ 云端有数据时简报不覆盖它（loadPlanBriefing 只在没对话时画）",
      "if (!planMessages.length) renderPlanChat();" in js)
check("本地 localStorage 仍然是兜底（离线也能聊）",
      "localStorage.setItem(PLAN_CHAT_KEY" in js)

# ===========================================================================
print("\n" + "=" * 60)
if failed:
    print(f"❌ {passed} 通过，{len(failed)} 失败：")
    for f in failed:
        print("   - " + f)
    print("=" * 60)
    sys.exit(1)
print(f"✅ 全部 {passed} 项通过")
print("=" * 60)

try:
    _TMP_DB.unlink()
except OSError:
    pass
