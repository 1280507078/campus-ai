#!/usr/bin/env python3
"""
待办的契约测试。

跑法：python tools/test_todo_api.py

## 这个文件在钉什么

**1. 「待办不是第二套日程」这条设计。**
   `courses.type="activity"` 已经能装「非课程安排」了。待办要是也带节次，
   产品里就会出现两个能放待办的地方，用户第一步就不知道该往哪放。
   所以这里既钉**正向**（放进时间表真的建出一条 activity），
   也钉**反向**（todos 表里不许出现 slot_order / start_time 字段）。

**2. 空档建议不许编。**
   「建议时段」是待办唯一的差异化点（其他待办工具不知道用户几点下课）。
   但建议错了比没有建议更糟 —— 用户会照着排，然后发现时间不对。
   所以这里钉两条：建议出来的 (日期, 节次) **真的没被占用**；
   7 天全排满时必须**诚实地说没有建议**，而不是随便给一个。

**3. 注销 / 数据导出必须带上 todos。**
   这是最容易漏的一类：加了新表，忘了在 auth 的注销循环和 data_export 的
   清点里加上 —— 结果就是「注销成功但数据还在库里」。跨文件，静态看不出来。

全程用 %TEMP% 下的临时库，不碰 backend/campus_ai.db。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"

_TMP_DB = Path(tempfile.gettempdir()) / f"campus_todo_test_{os.getpid()}.db"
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
print("\n--- ① 表结构：待办**不许**长成第二套日程 ---")
from models.orm import Todo                              # noqa: E402

cols = {c.name for c in Todo.__table__.columns}
check("todos 表存在且有 user_id（按用户隔离）", "user_id" in cols)
check("todos 表**没有** slot_order（待办不是「什么时候上什么课」）",
      "slot_order" not in cols, str(sorted(cols)))
check("todos 表**没有** start_time / end_time（没有时间点，时间由放进时间表决定）",
      "start_time" not in cols and "end_time" not in cols)
check("有 course_id（记「放进时间表」那一次转化）", "course_id" in cols)
check("有 source（区分是用户手填还是 AI 记的）", "source" in cols)
check("有 done + done_at（完成状态）", "done" in cols and "done_at" in cols)
check("有 due_date（可空的截止日期）", "due_date" in cols)
check("**没有** priority / streak / 逾期标记这类字段（不接情绪那条线）",
      not ({"priority", "streak", "overdue", "remind_count"} & cols), str(sorted(cols)))

# ===========================================================================
print("\n--- ② 数据导出与注销都要带上 todos（跨文件，最容易漏）---")
auth_src = (BACKEND / "routers" / "auth.py").read_text(encoding="utf-8")
de_src = (BACKEND / "services" / "data_export.py").read_text(encoding="utf-8")
# 注销清理已抽到 services/user_purge.py，按 ORM 自动发现带 user_id 的表 ——
# todos 有 user_id，所以天然被覆盖（不必再在 auth.py 里点名）。
purge_src = (BACKEND / "services" / "user_purge.py").read_text(encoding="utf-8")
check("注销按 ORM 自动发现表（todos 有 user_id，漏不掉）",
      "Base.registry.mappers" in purge_src and "user_id" in purge_src)
check("data_export 的清点里有 todos 计数", '"todos"' in de_src)
check("data_export 里有待办明细（注销前要能输出「个人的库里数据」）",
      "todos_detail" in de_src)
check("输出清单里打得出「待办」这一行", '("todos_detail", "待办")' in de_src)

# ===========================================================================
print("\n--- ③ 接口（起一个真 app，走 TestClient）---")
from fastapi.testclient import TestClient                # noqa: E402
from main import app                                     # noqa: E402

import random                                            # noqa: E402


def mkuser(client) -> dict:
    """注册 + 登录，返回可用的两个头（网关会改写 Authorization，所以两个都发）。"""
    u = "td%d" % random.randint(10000000, 99999999)
    client.post("/api/auth/register", json={"username": u, "password": "test123456"})
    d = client.post("/api/auth/login",
                    json={"username": u, "password": "test123456"}).json()
    tk = d["access_token"]
    return {"X-Campus-Token": tk, "Authorization": "Bearer " + tk, "_u": u, "_tk": tk}


with TestClient(app) as client:
    check("未登录读待办 -> 401", client.get("/api/todo/list").status_code == 401)
    check("未登录建待办 -> 401",
          client.post("/api/todo", json={"title": "x"}).status_code == 401)

    A = mkuser(client)

    # ---- 建 / 读 ----
    r = client.post("/api/todo", json={"title": "交形策论文", "due_date": "2026-10-20"},
                    headers=A)
    check("建待办 -> 200", r.status_code == 200, str(r.status_code))
    t1 = r.json()
    check("source 记 user（不是客户端说了算）", t1["source"] == "user")
    check("还没放进时间表时 placed=False", t1["placed"] is False)

    r = client.post("/api/todo", json={"title": "买牙膏"}, headers=A)
    t2 = r.json()
    check("建第二条（不带日期）-> 200", r.status_code == 200 and t2["due_date"] == "")
    # 日期框写「」也能存进去：后端把坏日期**静默吞成空**时，
    #   表现为「保存成功，截止日期没了」。
    #   接口层返回 422，并把「为什么」写进 detail。
    bad = client.post("/api/todo", json={"title": "买牙膏2", "due_date": "2026-13-45"},
                      headers=A)
    check("不存在的日期 -> 422（不再默默存成「没有截止」）",
          bad.status_code == 422, str(bad.json())[:140])
    check("而且一条都没建进库（422 不该留下半个对象）",
          all(x["title"] != "买牙膏2"
              for x in client.get("/api/todo/list", headers=A).json()["todos"]))
    check("空标题 -> 422", client.post("/api/todo", json={"title": "   "},
                                    headers=A).status_code == 422)
    check("超长标题 -> 422",
          client.post("/api/todo", json={"title": "长" * 200}, headers=A).status_code == 422)

    lst = client.get("/api/todo/list", headers=A).json()["todos"]
    check("列表按「未完成在前、有截止的先」排",
          [x["title"] for x in lst] == ["交形策论文", "买牙膏"],
          str([x["title"] for x in lst]))

    # ---- 完成态 ----
    r = client.patch(f"/api/todo/{t2['id']}", json={"done": True}, headers=A).json()
    check("勾完成 -> done=True 且写了 done_at", r["done"] is True and r["done_at"] != "")
    r = client.patch(f"/api/todo/{t2['id']}", json={"done": False}, headers=A).json()
    check("取消完成 -> done_at 被清掉（不留一个假的完成时间）",
          r["done"] is False and r["done_at"] == "")
    check("只看未完成 status=open",
          len(client.get("/api/todo/list?status=open", headers=A).json()["todos"]) == 2)
    # 任意字符串都当 all 的话，调用方以为自己筛过了、实际拿到全量，
    #   只有界面看着不对，最难查。写错就 422。
    check("status 写错 -> 422（不静默退回 all）",
          client.get("/api/todo/list?status=doing", headers=A).status_code == 422)

    # ---- 编辑（改内容 / 截止日期）----
    # 已添加的待办可以修改。前端只发这两个字段，
    # 这里同时钉住「局部更新」这条语义：没传的字段不许被清掉。
    r = client.patch(f"/api/todo/{t2['id']}",
                     json={"title": "买牙膏和洗发水", "due_date": "2026-10-25"}, headers=A)
    check("改内容 + 截止日期 -> 200", r.status_code == 200, str(r.status_code))
    e = r.json()
    check("两个字段都改到了",
          e["title"] == "买牙膏和洗发水" and e["due_date"] == "2026-10-25", str(e))
    check("due_date 传空串 = 清掉截止（不是「删不掉」）",
          client.patch(f"/api/todo/{t2['id']}", json={"due_date": ""},
                       headers=A).json()["due_date"] == "")
    only_note = client.patch(f"/api/todo/{t2['id']}", json={"note": "看看有没有优惠"},
                             headers=A).json()
    check("只传 note 时 title 不动（PATCH 是局部更新，不是整条覆盖）",
          only_note["title"] == "买牙膏和洗发水", str(only_note["title"]))
    check("改内容为空 -> 422",
          client.patch(f"/api/todo/{t2['id']}", json={"title": "  "},
                       headers=A).status_code == 422)
    check("编辑时给坏日期 -> 422（不是静悄悄把截止日期清空）",
          client.patch(f"/api/todo/{t2['id']}", json={"due_date": "10/25"},
                       headers=A).status_code == 422)
    check("编辑不改完成状态（done 没传就不动）",
          client.get("/api/todo/list?status=done", headers=A).json()["todos"] == [])

    # ---- 批量（勾几条一起处理）----
    # 为什么不在前端循环 PATCH：中途失败会留下「一半完成一半没完成」，
    #   用户看不出到底改到哪一条。后端一个事务、一个回执，前端只刷新一次。
    b1 = client.post("/api/todo", json={"title": "批量一"}, headers=A).json()
    b2 = client.post("/api/todo", json={"title": "批量二"}, headers=A).json()
    r = client.post("/api/todo/batch",
                    json={"ids": [b1["id"], b2["id"]], "action": "done"}, headers=A)
    check("批量标记完成 -> 200 且回执说清改了几条",
          r.status_code == 200 and r.json().get("count") == 2, str(r.json()))
    done_now = [x["title"] for x in
                client.get("/api/todo/list?status=done", headers=A).json()["todos"]]
    check("两条都真的变成已完成", sorted(done_now) == ["批量一", "批量二"], str(done_now))
    r = client.post("/api/todo/batch",
                    json={"ids": [b1["id"], b2["id"]], "action": "open"}, headers=A)
    check("批量取消完成（撤销用）-> 200",
          r.status_code == 200 and r.json().get("count") == 2, str(r.json()))
    check("两条又回到未完成",
          {b1["id"], b2["id"]} <= {x["id"] for x in
                                  client.get("/api/todo/list?status=open",
                                             headers=A).json()["todos"]})
    check("批量 action 乱写 -> 422（不是悄悄什么都不做）",
          client.post("/api/todo/batch", json={"ids": [b1["id"]], "action": "炸"},
                      headers=A).status_code == 422)
    # 越权在批量接口里最容易漏：别人的 id 混进来只能是「没匹配到」
    B0 = mkuser(client)
    _bx = client.post("/api/todo", json={"title": "B 的一条"}, headers=B0).json()
    r = client.post("/api/todo/batch", json={"ids": [_bx["id"]], "action": "delete"},
                    headers=A)
    check("批量删除别人的 id -> 一条也没删到", r.json().get("count") == 0, str(r.json()))
    check("别人的那条还在", any(x["id"] == _bx["id"] for x in
                              client.get("/api/todo/list", headers=B0).json()["todos"]))
    r = client.post("/api/todo/batch",
                    json={"ids": [b1["id"], b2["id"]], "action": "delete"}, headers=A)
    check("批量删除 -> 200 且两条都没了",
          r.status_code == 200 and r.json().get("count") == 2
          and all(x["id"] not in (b1["id"], b2["id"])
                  for x in client.get("/api/todo/list", headers=A).json()["todos"]))
    check("未登录批量 -> 401",
          client.post("/api/todo/batch", json={"ids": [1], "action": "delete"}).status_code == 401)

    # ---- 越权 ----
    B = mkuser(client)
    # B 自己的那条：注销 A 之后它必须还在（"别人的待办没被误删"要有东西可验）
    client.post("/api/todo", json={"title": "B 自己的待办"}, headers=B)
    check("改别人的待办 -> 404", client.patch(f"/api/todo/{t1['id']}",
                                            json={"done": True},
                                            headers=B).status_code == 404)
    check("删别人的待办 -> 404", client.delete(f"/api/todo/{t1['id']}",
                                             headers=B).status_code == 404)
    blist = client.get("/api/todo/list", headers=B).json()["todos"]
    check("别人的列表看不到我的待办（只有他自己那条）",
          [x["title"] for x in blist] == ["B 自己的待办"], str([x["title"] for x in blist]))

    # ---- 放进时间表 ----
    slots = client.get("/api/planner/slots", headers=A).json()   # 这个接口要登录
    check("节次表拿得到（放进时间表要用它把「第几节」翻成具体时间）", len(slots) > 5, str(len(slots)))
    slot3 = next(s for s in slots if s["order_no"] == 3)
    day = "2026-11-03"

    r = client.post(f"/api/todo/{t1['id']}/place",
                    json={"date": day, "slot_order": 3}, headers=A)
    check("放进时间表 -> 200", r.status_code == 200, str(r.status_code))
    pl = r.json()
    check("真的建出一条 activity（课表页/日程提醒/今日卡片都认得它）",
          pl["course"]["type"] == "activity" and pl["course"]["name"] == "交形策论文")
    check("起止时间来自节次表（不是待办自己编的）",
          pl["course"]["start"] == slot3["start"] and pl["course"]["end"] == slot3["end"],
          f"{pl['course']['start']}-{pl['course']['end']} vs {slot3['start']}-{slot3['end']}")
    # 节次名必须和课表格子里的叫法一致（order_no 是排序序号，3 对应「第一节」）
    check("待办回写 placed + placed_label（用节次表里的名字，不是序号）",
          pl["todo"]["placed"] is True and slot3["label"] in pl["todo"]["placed_label"],
          f"{pl['todo']['placed_label']} vs {slot3['label']}")

    # 实测：整点槽（06:00 / 07:00 / 18:00…）的 label **就是时间本身**
    #   无条件拼进 placed_label 时，显示「已安排 11-26 18:00 18:00-19:00」——
    #   同一个时间印两遍，看着像放错了。label 与 start_time 相同时只留时间段。
    _hour_slot = next((s for s in slots
                       if (s.get("label") or "").strip() == s.get("start")), None)
    if _hour_slot:
        _th = client.post("/api/todo", json={"title": "整点槽"}, headers=A).json()
        _rh = client.post(f"/api/todo/{_th['id']}/place",
                          json={"date": "2026-11-04",
                                "slot_order": _hour_slot["order_no"]}, headers=A)
        _lab = ((_rh.json() or {}).get("todo") or {}).get("placed_label", "") \
            if _rh.status_code == 200 else ""
        check("整点槽的 placed_label 不把时间印两遍",
              bool(_lab) and _lab.count(_hour_slot["start"]) == 1,
              f"{_lab!r}（start={_hour_slot['start']}）")

    # 一次性的安排不能变成「每周都上」：weeks 空 = 每周，于是「交形策论文」
    #    会出现在之后每个周二的那一节里，AI 算空档也会永久占掉那个时段。
    from datetime import date as _dd
    from services.study_agent import _week_number
    _wk = _week_number(_dd.fromisoformat(day))
    check("放进去的活动只在该周显示（weeks 钉到那一周）",
          pl["course"].get("weeks") == f"{_wk}周", str(pl["course"].get("weeks")))

    tm = client.get(f"/api/planner/timetable?start={day}&end={day}", headers=A).json()
    check("时间表里查得到这条活动",
          any(c["name"] == "交形策论文" and c["type"] == "activity" for c in tm["courses"]))

    t3 = client.post("/api/todo", json={"title": "另一件"}, headers=A).json()
    check("同一个节次再放一条 -> 409（一个时间点只放一条安排）",
          client.post(f"/api/todo/{t3['id']}/place",
                      json={"date": day, "slot_order": 3}, headers=A).status_code == 409)
    check("不存在的节次 -> 400",
          client.post(f"/api/todo/{t3['id']}/place",
                      json={"date": day, "slot_order": 99}, headers=A).status_code == 400)
    check("坏日期 -> 422",
          client.post(f"/api/todo/{t3['id']}/place",
                      json={"date": "2026/11/03", "slot_order": 4}, headers=A).status_code == 422)

    # ---- 悬空引用：时间表里那条被删掉之后 ----
    cid = pl["course"]["id"]
    client.delete(f"/api/planner/timetable/{cid}", headers=A)
    after = next(x for x in client.get("/api/todo/list", headers=A).json()["todos"]
                 if x["id"] == t1["id"])
    check("时间表里那条活动被删掉后，待办不再显示「已安排」（悬空引用要当没安排）",
          after["placed"] is False and after["placed_label"] == "")

    # ---- 删待办要连带删掉它放进时间表的那条 ----
    #   若按"放进时间表算交付"判断，日程提醒里会一直挂着已删的待办。
    r = client.post(f"/api/todo/{t1['id']}/place",
                    json={"date": day, "slot_order": 5}, headers=A)
    cid2 = r.json()["course"]["id"]
    check("删待办 -> 200", client.delete(f"/api/todo/{t1['id']}", headers=A).status_code == 200)
    tm2 = client.get(f"/api/planner/timetable?start={day}&end={day}", headers=A).json()
    check("删待办连带删掉时间表里那条活动（否则日程提醒里会一直挂着它）",
          all(c["id"] != cid2 for c in tm2["courses"]))

    # 但在时间表里**改过名**的，说明用户已经把它当成自己的安排：保留。
    t5 = client.post("/api/todo", json={"title": "会被改名的安排"}, headers=A).json()
    p5 = client.post(f"/api/todo/{t5['id']}/place",
                     json={"date": day, "slot_order": 7}, headers=A).json()
    _c5 = p5["course"]
    client.post("/api/planner/timetable",
                json={"courses": [{"date": _c5["date"], "type": "activity",
                                   "slot_order": _c5["slot_order"],
                                   "start": _c5["start"], "end": _c5["end"],
                                   "name": "改名后的安排", "teacher": "",
                                   "location": "", "building": "",
                                   "weeks": _c5["weeks"], "lng": "", "lat": ""}],
                      "start": day, "end": day}, headers=A)
    client.delete(f"/api/todo/{t5['id']}", headers=A)
    tm5 = client.get(f"/api/planner/timetable?start={day}&end={day}", headers=A).json()
    check("改过名的那条不跟着待办删（用户已经把它当成自己的安排）",
          any(c["name"] == "改名后的安排" for c in tm5["courses"]))

    # ---- 同一件事改期：只留新的那条，不能堆出两条 ----
    t6 = client.post("/api/todo", json={"title": "改期的事"}, headers=A).json()
    p6a = client.post(f"/api/todo/{t6['id']}/place",
                      json={"date": day, "slot_order": 8}, headers=A).json()
    p6b = client.post(f"/api/todo/{t6['id']}/place",
                      json={"date": day, "slot_order": 9}, headers=A).json()
    check("改期 -> 200", p6b["course"]["slot_order"] == 9, str(p6b["course"]))
    tm6 = client.get(f"/api/planner/timetable?start={day}&end={day}", headers=A).json()
    _same = [c for c in tm6["courses"] if c["name"] == "改期的事"]
    check("改期只留一条（旧那条要删掉，否则提醒里出现两条同名）",
          len(_same) == 1 and _same[0]["slot_order"] == 9,
          str([(c["slot_order"], c["name"]) for c in _same]))
    check("旧那一节已经空了（不是靠 id 判断：删完再插可能复用同一个自增 id）",
          all(not (c["slot_order"] == 8 and c["name"] == "改期的事")
              for c in tm6["courses"]),
          str([(c["slot_order"], c["name"]) for c in tm6["courses"]]))
    r6 = client.post(f"/api/todo/{t6['id']}/place",
                     json={"date": day, "slot_order": 9}, headers=A)
    check("同一格重复提交 -> 200 且不新增（不是 409）",
          r6.status_code == 200
          and len([c for c in client.get(
              f"/api/planner/timetable?start={day}&end={day}", headers=A
          ).json()["courses"] if c["name"] == "改期的事"]) == 1,
          str(r6.status_code))

    # ---- 保存课表（区间内整段删了重插）之后，待办的「已安排」不能丢 ----
    # 保存 = delete + insert，courses.id 全部重生。待办的 course_id 不跟着搬
    # 就是悬空引用：用户只改了另一门课，所有「已放进时间表」的待办却变回未安排。
    t4 = client.post("/api/todo", json={"title": "保存课表后还在"}, headers=A).json()
    pl4 = client.post(f"/api/todo/{t4['id']}/place",
                      json={"date": day, "slot_order": 3}, headers=A).json()
    _old_cid = pl4["course"]["id"]
    _day_courses = client.get(f"/api/planner/timetable?start={day}&end={day}",
                              headers=A).json()["courses"]
    _keep = ["date", "type", "slot_order", "start", "end", "name",
             "teacher", "location", "building", "weeks", "lng", "lat"]
    r = client.post("/api/planner/timetable",
                    json={"courses": [{k: x.get(k, "") for k in _keep}
                                      for x in _day_courses],
                          "start": day, "end": day}, headers=A)
    check("保存课表（区间内整段重插）→ 200", r.status_code == 200, str(r.status_code))
    _after = next(x for x in client.get("/api/todo/list", headers=A).json()["todos"]
                  if x["id"] == t4["id"])
    check("保存课表后待办仍是「已安排」（主键重生，course_id 要跟着搬）",
          _after["placed"] is True and bool(_after["placed_label"]),
          f"{_after['placed']} {_after['placed_label']}")
    _tm_after = client.get(f"/api/planner/timetable?start={day}&end={day}",
                           headers=A).json()["courses"]
    _act = [x for x in _tm_after if x["name"] == "保存课表后还在"]
    check("并且那条活动真的还在时间表里（不是只改了个标记）", len(_act) == 1)
    check("主键确实变了（证明是靠映射搬过去的，不是恰好没重生）",
          bool(_act) and _act[0]["id"] != _old_cid,
          f"{_old_cid} -> {_act[0]['id'] if _act else None}")

    # ---- 建议时段 ----
    S = mkuser(client)
    sg = client.get("/api/todo/suggest", headers=S).json()
    check("建议时段 -> 给出日期 + 节次 + 一句能解释的理由",
          bool(sg["date"]) and sg["slot_order"] > 0 and sg["reason"], str(sg["reason"]))
    # 不要写死「第 X 节」：晚上的建议会落在 21:00 这类钟点上，实现这时用
    #   时钟时间更直观（「第 17 节」没人注意住）。两种都算人话。
    check("建议的理由是人话（含「空着」+ 节次或钟点）",
          "空着" in sg["reason"] and ("节" in sg["reason"] or ":" in sg["reason"]),
          sg["reason"])
    busy = client.get(f"/api/planner/timetable?start={sg['date']}&end={sg['date']}",
                      headers=S).json()["courses"]
    check("建议出来的 (日期, 节次) 真的没被占用 —— 编一个假建议比没建议更糟",
          not any((c["slot_order"] or 0) == sg["slot_order"] for c in busy),
          f"{sg['date']} 第 {sg['slot_order']} 节")

    # 截止日期要参与挑选：截止今天的事被建议到明天，等于给了一个过期安排
    from datetime import date as _due_d          # noqa: E402
    _today = _due_d.today().isoformat()
    sgd = client.get("/api/todo/suggest?due=2020-01-01", headers=S).json()
    check("截止日期早已过去时，明确提示会晚于截止（不假装来得及）",
          "会晚于截止" in sgd["reason"], sgd["reason"])
    sgt = client.get(f"/api/todo/suggest?due={_today}", headers=S).json()
    check("带截止日期时只挑截止之前的空档；排不下就明说",
          (sgt["date"] and sgt["date"] <= _today) or "会晚于截止" in sgt["reason"],
          f"{sgt['date']} | {sgt['reason']}")

    # 把接下来 7 天全排满 -> 必须诚实地说没有建议
    slots_all = client.get("/api/planner/slots", headers=S).json()
    from datetime import date as _d, timedelta as _td          # noqa: E402
    bulk = []
    for i in range(7):
        d = (_d.today() + _td(days=i)).isoformat()
        for s in slots_all:
            bulk.append({"date": d, "type": "course", "slot_order": s["order_no"],
                         "start": s["start"], "end": s["end"], "name": f"占位{i}-{s['order_no']}"})
    r = client.post("/api/planner/timetable", json={"courses": bulk}, headers=S)
    check("把 7 天排满 -> 200", r.status_code == 200, str(r.status_code))
    sg2 = client.get("/api/todo/suggest", headers=S).json()
    check("排满之后**诚实地说没有建议**（不编一个时间出来）",
          sg2["date"] == "" and sg2["slot_order"] == 0, sg2["reason"])
    check("没有建议时也给一句人话解释", "排满" in sg2["reason"], sg2["reason"])

    # ---- 注销要带走待办 ----
    from database import get_session_factory                  # noqa: E402
    t_uid = client.get("/api/auth/me", headers=A).json().get("id")
    db = get_session_factory()()
    try:
        before = db.query(Todo).filter(Todo.user_id == t_uid).count()
    finally:
        db.close()
    r = client.request("DELETE", "/api/auth/account", headers=A,
                       json={"password": "test123456"})
    check("注销 -> 200", r.status_code == 200, str(r.status_code))
    db = get_session_factory()()
    try:
        after_n = db.query(Todo).filter(Todo.user_id == t_uid).count()
        all_n = db.query(Todo).count()
    finally:
        db.close()
    check("注销后这个人的待办一条不剩（漏了会泄露隐私）",
          before > 0 and after_n == 0, f"注销前 {before} 条 -> 注销后 {after_n} 条")
    check("别人的待办没被误删", all_n > 0, f"库里还剩 {all_n} 条")

# ===========================================================================
print("\n--- ④ Agent 的两个工具（直接调，不发模型请求）---")
from database import get_session_factory as _gsf          # noqa: E402
from models.orm import User as _User                      # noqa: E402
from services import study_agent as agent                 # noqa: E402

sdb = _gsf()()
try:
    u = _User(username="agent_td_%d" % os.getpid(), hashed_password="x")
    sdb.add(u)
    sdb.commit()
    ctx = {"db": sdb, "user": u, "courses": [], "window": ("", "")}

    # 直接调同步工具表（_run_tool 是 async 的，这里不需要绕一圈）
    res, summary = agent._SYNC_TOOLS["create_todo"](ctx, {"title": "预习第三章",
                                                          "due_date": "2026-11-01"})
    check("create_todo 落库成功", res.get("title") == "预习第三章", str(res))
    check("Agent 建的那条 source=agent（待办页会显示「AI 记的」）",
          sdb.query(Todo).filter(Todo.user_id == u.id, Todo.source == "agent").count() == 1)
    check("摘要里带上日期（前端「Agent 调用记录」直接显示这句话）",
          "11-01" in summary, summary)

    res2, s2 = agent._SYNC_TOOLS["create_todo"](ctx, {"title": "   ", "due_date": ""})
    check("空标题不建库、返回 error", "error" in res2 and "没给事项" in s2)

    res3, s3 = agent._SYNC_TOOLS["create_todo"](ctx, {"title": "编日期", "due_date": "下周"})
    check("模型给出坏日期时被吞成空，不写进库", res3.get("due_date") == "", str(res3))

    # 一句话里有好几件事（「记一下：周三交论文、周五交报告」）：
    #   只能一条一条调时，模型经常只记下第一条就收尾。
    #   现在 items 一次落完，空白标题跳过而不是整批失败。
    res5, s5 = agent._SYNC_TOOLS["create_todo"](ctx, {"items": [
        {"title": "交论文", "due_date": "2026-11-05"},
        {"title": "交报告", "due_date": "2026-11-07"},
        {"title": "   "},
    ]})
    check("items 一次建多条（空白标题跳过，不整批失败）",
          res5.get("count") == 2 and len(res5.get("todos") or []) == 2, str(res5)[:140])
    check("摘要把两条都说出来了（前端轨迹直接显示这句）",
          s5.count("条") and "交论文" in s5 and "交报告" in s5, s5)
    check("超过 5 条时只建前 5 条（工具描述里的上限要真的生效）",
          agent._SYNC_TOOLS["create_todo"](
              ctx, {"items": [{"title": f"第{i}件"} for i in range(8)]}
          )[0].get("count") == 5)

    _SYNC_TOOLS = agent._SYNC_TOOLS
    todo_id = res["id"]
    sdb.query(Todo).filter(Todo.id == todo_id).update({Todo.done: True})
    sdb.commit()
    res4, s4 = _SYNC_TOOLS["list_todos"](ctx, {})
    check("list_todos 只返回**未完成**的（已完成的不该占 Agent 的上下文）",
          all(x["title"] != "预习第三章" for x in res4["todos"]), str(res4))
    check("list_todos 的摘要说清了几条", "待办" in s4, s4)

    # 空档算两次必须一样（待办页与 学业规划共用同一份实现）
    fs = agent.free_slots([], "2026-11-03", 1)
    check("free_slots 的对外入口能跑（待办的「建议时段」复用它）",
          bool(fs.get("days")) and fs["days"][0]["date"] == "2026-11-03")
    check("空课表时整天都是空档（08:00-22:00 = 840 分钟）",
          fs["days"][0]["free_total_minutes"] == 840,
          str(fs["days"][0]["free_total_minutes"]))

    # 待办建议必须覆盖节次表的最后一节（22:00-23:00）。
    #   窗口停在 22:00 时，晚上 21:40 之后今天一个候选都没有，
    #   一条「今天截止」的待办会被推到明天 —— 表现为
    #   「今天加的待办，安排在了明天」。
    late = agent.free_slots([], "2026-11-03", 1, end_min=23 * 60, now_pad=0)
    check("传 end_min 后窗口到 23:00（22:00 那一节建议得到）",
          late["days"][0]["free_total_minutes"] == 900,
          str(late["days"][0]["free_total_minutes"]))
    check("默认口径没被改：仍是 08:00-22:00",
          agent.free_slots([], "2026-11-03", 1)["days"][0]["free_total_minutes"] == 840)
finally:
    sdb.close()

# ===========================================================================
print(f"\n{'=' * 58}")
print(f"通过 {passed} 项，失败 {len(failed)} 项")
if failed:
    for f in failed:
        print("  ✗ " + f)
    print("=" * 58)
    sys.exit(1)
print("全部通过")
print("=" * 58)
