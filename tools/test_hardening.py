#!/usr/bin/env python3
"""审计修复的守卫：每条对应一个真实出现过或可能出现的问题。

跑法：python tools/test_hardening.py

## 为什么单独一个文件

这一批不是某个功能的契约，而是「同一类错误」的护栏。放在各自的功能测试里
会被后续改动慢慢稀释（改了别的断言，顺手把这条删了也没人发现）。集中在一处，
每条都写清「不修会怎样」，改坏了能立刻定位。

## 钉住的东西

1. **「离图书馆最近的是哪个」不许 500**：没有类目词时 quick_answer 返回 None，
   直接塞进 `PlanResponse(plan: str)` 会 pydantic 校验失败。
2. **认领状态机是单向的**：婉拒后不能撤回再申请（否则防骚扰形同虚设）、
   通过/婉拒之后不能改判、同一人对同一条只能有一条申请（唯一索引兜底）。
3. **改密码要能把旧 token 踢下线**：token 里带 `ver`，改密 +1。
4. **注销账号不能留下孤儿认领**：别人对我启事的申请，user_id 是别人，
   按 user_id 扫的清理逻辑扫不到。
5. **限流的清理不能误伤长窗口**：60 秒窗口的接口不能把「一天 10 封」清掉。
6. **「每天晚上九点到十点」剪空后要补**：有 fill 时早退，补位永远跑不到。
7. **打包清单与打包排除表必须一致**：分叉 = 用户对着清单找不到文件。
8. **接口层的四道闸**：课表导入体积/频率、待办 PATCH 长度、天气 adcode。

全程临时库 + 关掉向量库与模型，不碰 backend/campus_ai.db、不发真邮件。
"""
from __future__ import annotations

import os
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="hardening_")
_db = Path(_tmp) / "hardening.db"
os.environ["DATABASE_URL"] = "sqlite:///" + _db.as_posix()
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""
os.environ["GLM_API_KEY"] = ""
os.environ["AMAP_WEB_KEY"] = ""
os.environ["SMTP_HOST"] = ""
os.environ["SMTP_USER"] = ""
os.environ["SMTP_PASS"] = ""
os.environ["ADMIN_USERNAME"] = "hard_admin"
os.environ["ADMIN_PASSWORD"] = "hard-admin-123456"
os.environ["DEMO_USERNAME"] = ""
os.environ["DEMO_PASSWORD"] = ""

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient                     # noqa: E402
from main import app                                          # noqa: E402
from services.rate_limit import reset as reset_limits          # noqa: E402

_passed = _failed = 0


def check(name: str, ok: bool, extra: str = "") -> None:
    global _passed, _failed
    if ok:
        _passed += 1
        print(f"  [PASS] {name}" + (f"  {extra}" if extra else ""))
    else:
        _failed += 1
        print(f"  [FAIL] {name}" + (f"  {extra}" if extra else ""))


def reg(c, name: str, pwd: str = "pass12345") -> str:
    r = c.post("/api/auth/register", json={"username": name, "password": pwd,
                                           "nickname": name})
    if r.status_code != 200:
        r = c.post("/api/auth/login", json={"username": name, "password": pwd})
    return r.json().get("access_token", "")


def main() -> int:
    with TestClient(app) as c:
        print("\n① 「离图书馆最近的是哪个」不许 500")
        # ------------------------------------------------------------------
        tok = reg(c, "hard_a")
        h = {"X-Campus-Token": tok}
        reset_limits()
        r = c.post("/api/planner/plan",
                   json={"goal": "离图书馆最近的是哪个", "days": 7}, headers=h)
        body = r.json() if r.status_code == 200 else {}
        check("返回 200（不是 500）", r.status_code == 200, str(r.status_code))
        check("问回去要类目，而不是给一句空话",
              "哪个食堂" in (body.get("plan") or ""), (body.get("plan") or "")[:40])

        print("\n② 认领状态机：单向、不可绕过")
        # ------------------------------------------------------------------
        # 造一条启事并由管理员审核通过
        r = c.post("/api/lostfound",
                   json={"kind": "found", "title": "捡到一个黑色水杯",
                         "detail": "食堂二楼靠窗，杯身有划痕", "place": "食堂二楼",
                         "contact": "wx:owner"}, headers=h)
        item = r.json()["id"]
        adm = c.post("/api/auth/login",
                     json={"username": "hard_admin",
                           "password": "hard-admin-123456"}).json()["access_token"]
        ha = {"X-Campus-Token": adm}
        c.patch(f"/api/admin/lostfound/{item}/review", json={"review": "approved"},
                headers=ha)

        hb = {"X-Campus-Token": reg(c, "hard_b")}
        reset_limits()
        r = c.post(f"/api/lostfound/{item}/claims",
                   json={"message": "杯底有个贴纸，是我的", "contact": "wx:b"},
                   headers=hb)
        cid = r.json().get("id", 0)
        check("申请人能提交", r.status_code == 200 and cid > 0, str(r.status_code))

        r = c.post(f"/api/lostfound/{item}/claims",
                   json={"message": "再申请一次", "contact": "wx:b"}, headers=hb)
        check("同一人重复申请被拒（409）", r.status_code == 409, str(r.status_code))

        r = c.patch(f"/api/lostfound/claims/{cid}", json={"status": "rejected"},
                    headers=h)
        check("发布者能婉拒", r.status_code == 200, str(r.status_code))
        r = c.delete(f"/api/lostfound/claims/{cid}", headers=hb)
        check("★ 婉拒后不能撤回（否则『申请→婉拒→撤回→再申请』无限循环）",
              r.status_code == 400, str(r.status_code))
        r = c.patch(f"/api/lostfound/claims/{cid}", json={"status": "accepted"},
                    headers=h)
        check("★ 终态不能改判（409）", r.status_code == 409, str(r.status_code))

        # 唯一索引确实落到库里（应用层挡不住并发）
        con = sqlite3.connect(_db)
        idx = [row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='index' "
            "AND name='uq_lost_claim_item_user'")]
        con.close()
        check("★ 库里有 (item_id,user_id) 唯一索引", idx == ["uq_lost_claim_item_user"],
              str(idx))

        print("\n⑨ 接口层的四道闸（导入体积 / 频率 / 待办长度 / 天气参数）")
        # ------------------------------------------------------------------
        import base64 as _b64

        big = _b64.b64encode(b"A" * (4 * 1024 * 1024 + 64)).decode()
        r = c.post("/api/planner/import-sheet",
                   json={"data": big, "name": "x.xlsx"}, headers=h)
        check("★ 超过 4MB 的表格 413（不先解码、不解析）",
              r.status_code == 413, str(r.status_code))

        reset_limits()
        codes = [c.post("/api/planner/import-sheet",
                        json={"data": "notbase64", "name": "x.xlsx"},
                        headers=h).status_code for _ in range(7)]
        check("★ 课表导入限 6 次/分钟，第 7 次 429",
              codes[-1] == 429 and codes[0] != 429, str(codes))

        reset_limits()
        tid = c.post("/api/todo", json={"title": "长度上限"}, headers=h).json().get("id")
        r = c.request("PATCH", f"/api/todo/{tid}",
                      json={"note": "长" * 600}, headers=h)
        check("★ PATCH 待办也挡超长备注（422，POST 早就挡了）",
              r.status_code == 422, str(r.status_code))

        r = c.get("/api/map/weather?city_adcode=../etc")
        check("★ 天气接口拒绝非 6 位 adcode（400）",
              r.status_code == 400, str(r.status_code))

        # 朗读：三条路都要能走通。这条最容易退化 —— 换台机器没装语音模型时，
        # 接口必须明确返回 503 让前端回落，而不是 500 或者干等。
        from services import tts as _tts

        r = c.post("/api/tts/speak", json={"text": "你好"})
        check("★ 朗读要登录（没 token 401，不然谁都能白嫖后端 CPU）",
              r.status_code == 401, str(r.status_code))

        r = c.post("/api/tts/speak", json={"text": "长" * 600}, headers=h)
        check("★ 一次只念一句：超 300 字 422（长回答由前端切开）",
              r.status_code == 422, str(r.status_code))

        class _FakeVoice:
            """写 0.1 秒静音，形状与 PiperVoice.synthesize_wav 一致。"""

            def synthesize_wav(self, text, wav_file, syn_config=None):
                wav_file.setnchannels(1)
                wav_file.setsampwidth(2)
                wav_file.setframerate(22050)
                wav_file.writeframes(b"\x00\x00" * 2205)

        _keep = (_tts._voice, _tts._load_failed)
        try:
            _tts.clear_cache()
            _tts._voice = None
            _tts._load_failed = True
            r = c.post("/api/tts/speak", json={"text": "你好"}, headers=h)
            check("★ 没有语音模型时 503（前端据此回落浏览器语音）",
                  r.status_code == 503, str(r.status_code))

            _tts._load_failed = False
            _tts._voice = _FakeVoice()
            r = c.post("/api/tts/speak", json={"text": "你好"}, headers=h)
            check("★ 合成成功返回 wav 二进制（不是 JSON 包 base64）",
                  r.status_code == 200
                  and r.headers.get("content-type", "").startswith("audio/wav")
                  and r.content[:4] == b"RIFF"
                  and len(r.content) > 44,
                  "%s %s" % (r.status_code, r.headers.get("content-type")))

            calls = []
            _orig = _tts._voice.synthesize_wav

            def _count(text, wav_file, syn_config=None):
                calls.append(text)
                return _orig(text, wav_file, syn_config)

            _tts._voice.synthesize_wav = _count
            for _ in range(2):
                c.post("/api/tts/speak", json={"text": "同一句话"}, headers=h)
            check("★ 同一句话第二次走缓存，不重复过模型",
                  len(calls) == 1, str(calls))
        finally:
            _tts.clear_cache()
            _tts._voice, _tts._load_failed = _keep

        # 课表截图：限次数之外还要限大小。不限的话 40MB 的 base64 会先占满内存，
        # 再被原样塞进模型请求（必然失败），而额度已经扣了。
        from routers.planner import VISION_MAX_B64 as _vmax
        r = c.post("/api/planner/import-image",
                   json={"image": "A" * (_vmax + 8)}, headers=h)
        check("★ 超过 8MB 的课表截图 413（不送模型）",
              r.status_code == 413, str(r.status_code))

        # 课表保存：不可能的时间 / 渲染不出来的节次
        _day = "2026-12-20"
        r = c.post("/api/planner/timetable",
                   json={"courses": [{"date": _day, "slot_order": 3,
                                      "start": "25:99", "end": "08:55",
                                      "name": "坏时间"}]}, headers=h)
        check("★ 25:99 这种时间 400（存进去会让格子印出 25:99、空档跟着算错）",
              r.status_code == 400, str(r.status_code))
        r = c.post("/api/planner/timetable",
                   json={"courses": [{"date": _day, "slot_order": 3,
                                      "start": "09:00", "end": "08:00",
                                      "name": "倒序"}]}, headers=h)
        check("★ 结束早于开始 → 400", r.status_code == 400, str(r.status_code))

        r = c.post("/api/planner/timetable",
                   json={"courses": [{"date": _day, "slot_order": 0,
                                      "start": "08:10", "end": "08:55",
                                      "name": "零号格"}]}, headers=h)
        con = sqlite3.connect(_db)
        _so = con.execute(
            "SELECT slot_order FROM courses WHERE name='零号格' "
            "AND user_id=(SELECT id FROM users WHERE username='hard_a')").fetchall()
        con.close()
        check("★ slot_order=0 落到真实节次（0 不在任何格子里，写进去看不见）",
              r.status_code == 200 and bool(_so) and _so[0][0] > 0, str(_so))

        # 建议时段的叫法必须和课表一致。order_no 是排序序号：3 = 「第一节」
        # （前面还排着 06:00、07:00 两个整点槽），不能直接拼成「第 3 节」。
        r = c.get("/api/todo/suggest", headers=h)
        body = r.json() if r.status_code == 200 else {}
        con = sqlite3.connect(_db)
        row = con.execute("SELECT label FROM time_slots WHERE order_no=?",
                          (body.get("slot_order", 0),)).fetchone()
        con.close()
        check("★ 建议时段的叫法与课表一致（不是『第 N 节』）",
              r.status_code == 200 and bool(row)
              and body.get("slot_label") == row[0],
              f"{body.get('slot_label')} / {row}")

        print("\n③.5 找回密码：没配 SMTP 不能白烧「每邮箱」额度")
        # ------------------------------------------------------------------
        # 顺序错了会怎样：SMTP 没配时点一次「发送」就扣掉一格，扣满 10 次后
        # 提示变成「这个邮箱今天已经发了 10 条」——而实际一封都没发出去。
        # 本文件开头把 SMTP_* 清空了，所以这里每一次都该是 503。
        reset_limits()
        reg(c, "hard_d", "d-pass-123")
        hd = {"X-Campus-Token": c.post(
            "/api/auth/login",
            json={"username": "hard_d", "password": "d-pass-123"}).json()["access_token"]}
        r = c.post("/api/auth/email",
                   json={"email": "hard-d@example.com", "password": "d-pass-123"},
                   headers=hd)
        check("绑定邮箱（要当前密码）200", r.status_code == 200, str(r.status_code))
        r = c.post("/api/auth/email",
                   json={"email": "hard-d2@example.com"}, headers=hd)
        check("★ 只给邮箱、不给密码 → 400（不能拿 token 换找回凭据）",
              r.status_code == 400, str(r.status_code))

        r1 = c.post("/api/auth/forgot/send", json={"email": "hard-d@example.com"})
        r2 = c.post("/api/auth/forgot/send", json={"email": "hard-d@example.com"})
        check("没配发信 → 503", r1.status_code == 503, str(r1.status_code))
        check("★ 第二次还是 503，不是「刚发过一条」的 429",
              r2.status_code == 503, f"{r2.status_code} {r2.text[:60]}")

        print("\n⑩ 课表「删到一门不剩」也要真的删掉")
        # ------------------------------------------------------------------
        # 只按提交里的课程日期推删除区间时：删掉某天最后一门课，提交里没有那天了，
        # 服务端一天都不删；整段删空（courses=[]）更是直接空转 —— 刷新后又回来。
        _d10 = "2026-12-21"
        _one = {"courses": [{"date": _d10, "slot_order": 3, "start": "08:10",
                             "end": "08:55", "name": "独苗"}],
                "start": _d10, "end": _d10}
        r = c.post("/api/planner/timetable", json=_one, headers=hd)
        check("先存一门课（带区间）", r.status_code == 200, str(r.status_code))
        _tm = c.get(f"/api/planner/timetable?start={_d10}&end={_d10}", headers=hd).json()
        check("读回来有这门课", len(_tm.get("courses") or []) == 1, str(_tm)[:80])

        r = c.post("/api/planner/timetable",
                   json={"courses": [], "start": _d10, "end": _d10}, headers=hd)
        check("★ 提交空课表 + 同一区间 → 200", r.status_code == 200, str(r.status_code))
        _tm = c.get(f"/api/planner/timetable?start={_d10}&end={_d10}", headers=hd).json()
        check("★★ 那门课真的被删掉了（不能「删了刷新又回来」）",
              not (_tm.get("courses") or []), str(_tm)[:80])

        print("\n⑪ 日期与空输入：宁可报错，不许静默")
        # ------------------------------------------------------------------
        # 这一类 bug 的共同点是**不报错**：接口 200、页面一片空、数据悄悄不对，
        # 用户要么以为自己的数据没了，要么根本不知道哪一条错了。
        r = c.get("/api/planner/timetable?start=abc&end=xyz", headers=hd)
        check("★ 课表区间写错 → 400（原来 200 + 空表，用户以为课表没了）",
              r.status_code == 400, str(r.status_code))
        r = c.get("/api/planner/timetable?start=2026-12-31&end=2026-01-01", headers=hd)
        check("★ 开始晚于结束 → 400", r.status_code == 400, str(r.status_code))

        print("\n⑪.5 单日查课表：看「那天上不上」，不是「记录日期等于那天」")
        # ------------------------------------------------------------------
        # `courses.date` 是这门课**第一次出现**的那天，`weeks` 才说明哪几周上。
        # 一门「每周一 08:10」的课 date 永远是第 1 周。
        # GET 按 Course.date BETWEEN start AND end 过滤时，单日查询查不到它 ——
        # 首页今日卡片正是 `?start=今天&end=今天`，于是整学期都显示「今天没有安排」，
        # 而课表页（一次拉整学期）却是对的。两个页面给出相反答案。
        c.post("/api/planner/timetable",
               json={"courses": [], "start": "2026-09-07", "end": "2027-01-24"},
               headers=hd)
        c.post("/api/planner/timetable",
               json={"courses": [{"date": "2026-09-07", "slot_order": 3,
                                  "start": "08:10", "end": "08:55",
                                  "name": "每周一", "weeks": ""}],
                     "start": "2026-09-07", "end": "2026-09-07"}, headers=hd)
        _mon = c.get("/api/planner/timetable?start=2026-11-23&end=2026-11-23",
                     headers=hd).json()
        check("★★ 单日查询能查到「每周都上」的课（首页今日卡片就靠它）",
              any(x["name"] == "每周一" for x in _mon.get("courses") or []),
              str(_mon)[:100])
        _sun = c.get("/api/planner/timetable?start=2026-11-22&end=2026-11-22",
                     headers=hd).json()
        check("★ 星期不对的那天不返回", not (_sun.get("courses") or []), str(_sun)[:80])
        _out = c.get("/api/planner/timetable?start=2027-03-01&end=2027-03-01",
                     headers=hd).json()
        check("★ 学期外不返回（寒假里不该显示出每周一）",
              not (_out.get("courses") or []), str(_out)[:80])

        # 待办「建议时段」同理：只查未来 7 天时，长期课一条都不在
        # courses 里，于是把建议排在上课时间上。这里直接看同一天的空档。
        _sg = c.get("/api/todo/suggest", headers=hd).json()
        _hit = [f for f in (_sg.get("free") or []) if f.get("date") == "2026-11-23"]
        check("★★ 建议空档不会被「每周都上」的课占掉（08:10-08:55 必须被扣掉）",
              not any(f["start"] <= "08:10" and f["end"] >= "08:55" for f in _hit),
              str(_hit)[:120])
        if _sg.get("date"):
            _same = c.get(f"/api/planner/timetable?start={_sg['date']}"
                          f"&end={_sg['date']}", headers=hd).json()
            check("★★ 建议出来的 (日期, 节次) 真的没被占用",
                  not any((x.get("slot_order") or 0) == _sg.get("slot_order")
                          for x in (_same.get("courses") or [])),
                  f"{_sg.get('date')} slot={_sg.get('slot_order')} {_same.get('courses')}"[:120])

        # 上课日期本身：坏日期存进去页面永远不显示（weekdayOf 算出 NaN），
        # 沿用上周读它时 date.fromisoformat 抛错 → 整个接口 500。
        r = c.post("/api/planner/timetable",
                   json={"courses": [{"date": "2026-13-40", "slot_order": 3,
                                      "start": "08:10", "end": "08:55", "name": "坏日期"}],
                         "start": "2026-12-01", "end": "2026-12-01"}, headers=hd)
        check("★ 上课日期 2026-13-40 → 422", r.status_code == 422, str(r.status_code))
        check("  并且指到具体哪一条", "第 1 项" in r.text, r.text[:80])

        # 空目标：被替换成「全面提升成绩」时，带「成绩」会被判成文档题
        # 用户什么都没说，却收到一段「学分认定怎么申请」外加出处。
        r = c.post("/api/planner/plan", json={"goal": "   ", "days": 1}, headers=hd)
        check("★ 空目标 → 400（不替用户编一个目标去查手册）",
              r.status_code == 400, str(r.status_code))
        # 只打标点 = 什么都没说：不许查课表回一段「今天有两节课…」
        from services import refusals as _R
        r = c.post("/api/planner/plan", json={"goal": "??", "days": 1}, headers=hd)
        check("★ 只打「??」→ 未识别口径，不是课表播报",
              r.status_code == 200 and r.json().get("plan") == _R.UNRECOGNIZED,
              r.text[:60])

        # 校验文案：字段名要中文，校验器写的那句话要原样给用户
        import datetime as _dt
        r = c.put("/api/emotion/mood",
                  json={"day": _dt.date.today().isoformat(), "mood": "怪"},
                  headers=hd)
        check("★ 心情不认识 → 「未知的心情」（不是 mood填写有误）",
              r.status_code == 422 and "未知的心情" in r.text, r.text[:80])
        r = c.post("/api/todo", json={"title": "   "}, headers=hd)
        check("★ 空待办 → 「待办内容不能为空」（不是 title填写有误）",
              r.status_code == 422 and "待办内容不能为空" in r.text, r.text[:80])

        # 导出系统的数据：认领申请里是用户自己写的线索和自己的联系方式
        # 注销时会被删掉，导出却漏了这张表 —— 等于「删掉了却没留档」。
        r = c.post("/api/lostfound",
                   json={"title": "导出用启事", "kind": "lost", "place": "图书馆"},
                   headers=hd)
        _item = (r.json() or {}).get("id")
        con = sqlite3.connect(_db)
        _uid = con.execute("SELECT id FROM users WHERE username='hard_d'").fetchone()[0]
        con.execute("INSERT INTO lost_claims (item_id, user_id, message, contact, status, "
                    "created_at) VALUES (?,?,?,?,?,datetime('now'))",
                    (_item, _uid, "蓝色水杯", "13800000000", "applied"))
        con.commit()
        con.close()
        from services.data_export import collect as _collect
        _snap = _collect(user_id=_uid, username="hard_d")
        _sq = _snap.get("sqlite") or {}
        _claims = _sq.get("lost_claims_detail") or []
        check("★ 导出我的数据包含「我发起的认领申请」（原来漏了这张表）",
              _sq.get("lost_claims") == 1
              and any(d.get("item_id") == _item for d in _claims),
              f"count={_sq.get('lost_claims')} detail={len(_claims)}")

        print("\n③ 改密码要把旧 token 踢下线")
        # ------------------------------------------------------------------
        reg(c, "hard_c", "old-pass-123")
        t_old = c.post("/api/auth/login",
                       json={"username": "hard_c",
                             "password": "old-pass-123"}).json()["access_token"]
        ho = {"X-Campus-Token": t_old}
        r = c.post("/api/auth/password",
                   json={"old_password": "old-pass-123",
                         "new_password": "new-pass-456"}, headers=ho)
        new_tok = r.json().get("access_token", "")
        check("改密成功并回发新 token", r.status_code == 200 and bool(new_tok),
              str(r.status_code))
        check("★ 旧 token 立刻失效（401）",
              c.get("/api/auth/me", headers=ho).status_code == 401)
        check("新 token 可用（200）",
              c.get("/api/auth/me",
                    headers={"X-Campus-Token": new_tok}).status_code == 200)

        print("\n④ 注销不留孤儿认领")
        # ------------------------------------------------------------------
        # hard_a 的启事上有一条 hard_b 的申请（上面已被婉拒，仍是别人写的行）
        con = sqlite3.connect(_db)
        before = con.execute("SELECT COUNT(*) FROM lost_claims WHERE item_id=?",
                             (item,)).fetchone()[0]
        con.close()
        check("注销前确实有别人的申请", before >= 1, str(before))

        # httpx 的 TestClient.delete 不接 json，改用 request()
        r = c.request("DELETE", "/api/auth/account",
                      json={"password": "pass12345"}, headers=h)
        check("注销成功", r.status_code == 200, str(r.status_code))
        con = sqlite3.connect(_db)
        left = con.execute("SELECT COUNT(*) FROM lost_claims WHERE item_id=?",
                           (item,)).fetchone()[0]
        orphan = con.execute(
            "SELECT COUNT(*) FROM lost_claims c "
            "LEFT JOIN lost_items i ON i.id = c.item_id WHERE i.id IS NULL"
        ).fetchone()[0]
        con.close()
        check("★ 那条申请随启事一起消失（不是只删启事）", left == 0, str(left))
        check("★ 库里没有指向不存在启事的孤儿行", orphan == 0, str(orphan))

        print("\n⑤ 限流清理不误伤长窗口")
        # ------------------------------------------------------------------
        from services import rate_limit as rl
        rl.reset()
        rl.allow("mailday:a@b.com", 10, 86400)
        # 必须把开始时间往回拨：不拨的话它「刚创建」，
        #   任何实现都删不掉它，这条断言恒真、对回归零敏感度。
        #   拨 2 小时之后，只有「按每个键自己的窗口清理」才能留住它。
        rl._windows["mailday:a@b.com"]["start"] -= 7200
        for i in range(600):
            rl.allow(f"filler{i}", 100, 60)
        rec = rl._windows.get("mailday:a@b.com")
        check("★ 60 秒窗口清 600 个键，24 小时窗口的计数还在",
              bool(rec) and int(rec.get("count") or 0) == 1, str(rec))

        print("\n⑥ 每天固定时段：全剪空时要用 fill 补回来")
        # ------------------------------------------------------------------
        from services.plan_review import clamp_daily_window
        plan = ("**周四**\n- 08:00-10:00：背单词，新词 50 个\n"
                "**周五**\n- 09:00-11:00：背单词，新词 50 个\n")
        out = clamp_daily_window(plan, 21 * 60, 22 * 60,
                                 fill=lambda d: "- 21:00-22:00：背单词，新词 50 个")
        check("★ 白天的段落被剪掉", "08:00" not in out and "09:00" not in out)
        check("★ 两天都被补上 21:00-22:00",
              out.count("21:00-22:00") == 2, str(out.count("21:00-22:00")))

        print("\n⑦ 打包清单与打包排除表一致")
        # ------------------------------------------------------------------
        gen = (ROOT / "tools" / "gen_structure.py").read_text(encoding="utf-8")
        pack_path = Path("C:/Users/z1280/WorkBuddy/2026-10-12-11-02-53/gtest/pack_zip.py")

        # 期望值内联在这里：只读项目外的 pack_zip.py 时，
        #   文件不存在就 SKIP 且**不计失败** —— 这条守卫在最需要它的机器上
        #   （换机器 / CI）静默失效。所以先验清单脚本自己，再做两侧交叉比对。
        EXPECTED_DIRS = {".git", ".codebuddy", "node_modules", "__pycache__",
                         "screenshots", ".pytest_cache", ".mypy_cache", ".venv",
                         "venv", "dist", "build", "certs",
                         # 隐私目录：数据导出、报告、用户上传
                         "data_export", "reports", "uploads"}
        EXPECTED_REL = {"backend/.package_marker", "backend/campus_ai.db",
                        "docs/README.pdf", "docs/技术文档.md",
                        "backend/data/.docs_fingerprint"}

        def named_set(src: str, name: str, open_ch: str = "{"):
            """从源码里抠出 `NAME = {...}` / `NAME = (...)` 里的字符串集合。"""
            m = re.search(name + r"\s*=\s*" + re.escape(open_ch), src)
            if not m:
                return None
            end_ch = "}" if open_ch == "{" else ")"
            end = src.find(end_ch, m.end())
            if end < 0:
                return None
            return set(re.findall(r'"([^"]+)"', src[m.end():end]))

        gen_dirs = named_set(gen, "EXCLUDE_DIRS") or set()
        gen_rel = named_set(gen, "EXCLUDE_REL") or set()
        check("★ 清单的 EXCLUDE_DIRS 覆盖全部隐私目录（data_export/reports/uploads）",
              gen_dirs == EXPECTED_DIRS,
              f"缺: {sorted(EXPECTED_DIRS - gen_dirs)} / 多: {sorted(gen_dirs - EXPECTED_DIRS)}")
        check("★ 清单的 EXCLUDE_REL 与约定一致（含 docs 两份与语料指纹）",
              gen_rel == EXPECTED_REL,
              f"缺: {sorted(EXPECTED_REL - gen_rel)} / 多: {sorted(gen_rel - EXPECTED_REL)}")

        if pack_path.exists():
            pack = pack_path.read_text(encoding="utf-8")
            pairs = [("EXCLUDE_DIRS", "{"), ("EXCLUDE_NAMES", "{"),
                     ("EXCLUDE_REL", "{"), ("EXCLUDE_REL_PREFIX", "(")]
            bad = []
            for name, ch in pairs:
                x, y = named_set(gen, name, ch), named_set(pack, name, ch)
                if x is None or y is None or x != y:
                    bad.append(f"{name}: 只清单 {sorted((x or set()) - (y or set()))} / "
                               f"只打包 {sorted((y or set()) - (x or set()))}")
            check("★ 清单与打包的四张排除表逐项相同", not bad, "；".join(bad))
            check("★ 打包脚本会把 .env 里的 SECRET_KEY 清空（分发件不共用密钥）",
                  "_sanitize" in pack and "SECRET_KEY" in pack)
        else:
            print("  [NOTE] 本机没有 pack_zip.py：跳过两侧交叉比对"
                  "（上面的期望值检查仍然生效）")

        print("\n⑧ 发信密钥不是代码里的默认值")
        # ------------------------------------------------------------------
        # 真调一次 _ensure_secret_key：只读 settings 时，
        #   config 在 import 时就已经换过了 —— 把整个函数删掉这条也还是绿的。
        #   用临时 .env，不碰本机 backend/.env。
        import shutil as _sh
        import tempfile as _tf
        import config as cfgmod

        _old_base, _old_key = cfgmod.BASE_DIR, cfgmod.settings.SECRET_KEY
        _old_env = os.environ.get("SECRET_KEY")
        _tmp = Path(_tf.mkdtemp(prefix="seckey_"))
        try:
            ( _tmp / ".env").write_text("A=1\nSECRET_KEY=\n", encoding="utf-8")
            cfgmod.BASE_DIR = _tmp
            cfgmod.settings.SECRET_KEY = cfgmod._SECRET_DEFAULT
            os.environ.pop("SECRET_KEY", None)
            cfgmod._ensure_secret_key()
            _txt = (_tmp / ".env").read_text(encoding="utf-8")
            _line = [l for l in _txt.splitlines() if l.startswith("SECRET_KEY=")]
            _val = _line[0].split("=", 1)[1] if _line else ""
            check("★ 默认密钥会被换成随机串并写回 .env",
                  len(_val) >= 32 and "change-me-in-production" not in _val,
                  f"{len(_val)} 位")
            check("★ 换完后进程内用的是同一把（不是只写文件）",
                  cfgmod.settings.SECRET_KEY == _val)
            check("★ 写回时不动其它配置项", "A=1" in _txt)

            # env 注入（这里是空串）时不许写 .env —— 写了也读不到，下次启动又换
            (_tmp / ".env").write_text("SECRET_KEY=\n", encoding="utf-8")
            cfgmod.settings.SECRET_KEY = cfgmod._SECRET_DEFAULT
            os.environ["SECRET_KEY"] = ""
            cfgmod._ensure_secret_key()
            check("★ 部署环境用 env 注入时不写 .env（否则每次重启都换钥匙）",
                  (_tmp / ".env").read_text(encoding="utf-8").strip() == "SECRET_KEY=")
            check("★ 但进程内已经换成随机串（本次运行仍然安全）",
                  cfgmod.settings.SECRET_KEY != cfgmod._SECRET_DEFAULT
                  and len(cfgmod.settings.SECRET_KEY) >= 32)
        finally:
            cfgmod.BASE_DIR, cfgmod.settings.SECRET_KEY = _old_base, _old_key
            if _old_env is None:
                os.environ.pop("SECRET_KEY", None)
            else:
                os.environ["SECRET_KEY"] = _old_env
            _sh.rmtree(_tmp, ignore_errors=True)

    # ---------------- ⑨ 长耗时接口不许攥着数据库连接 ----------------
    # 调模型要 10~60 秒，而 `Depends(get_db)` 的连接在请求结束前不归还；
    # QueuePool 只有 5+10，25 个并发同时点「生成计划」时前 15 个占满池子，
    # 其余等 30 秒抛 `sqlalchemy.exc.TimeoutError` → **500**（验证 4/25）。
    # 修法：调模型前 `db.close()`。Session 之后仍可用（会自动重取连接），
    # 所以这条断言钉的是**顺序**——close 跑到调模型后面等于没修。
    def _func_body(rel: str, marker: str) -> str:
        src = (ROOT / "backend" / rel).read_text(encoding="utf-8")
        i = src.find(marker)
        if i < 0:
            return ""
        j = src.find("@router.", i + 1)
        return src[i:j if j > i else len(src)]

    # 锚点必须是 `_plan_impl`：`/plan` 只是薄壳，
    #    实现和 db.close() 都在 `_plan_impl` 里。
    _plan_body = _func_body("routers/planner.py", "async def _plan_impl")
    _close_at = _plan_body.find("db.close()")
    check("★ 生成计划：调模型前已归还连接（否则并发 15+ 就 500）",
          _close_at >= 0 and 0 <= _close_at < _plan_body.find("run_study_agent"),
          f"close@{_close_at} / agent@{_plan_body.find('run_study_agent')}")

    _img_body = _func_body("routers/planner.py", "async def import_timetable_image")
    _close_at = _img_body.find("db.close()")
    _model_at = _img_body.find("vision")
    check("★ 课表识图：调视觉模型前已归还连接",
          _close_at >= 0 and 0 <= _close_at < _model_at,
          f"close@{_close_at} / vision@{_model_at}")

    _emo_body = _func_body("routers/emotion.py", "async def chat(")
    _close_at = _emo_body.find("db.close()")
    # 用**实际调用**作锚点：注释里也会出现 search_memory 这个词。
    #   外面套了一层 asyncio.wait_for（检索带超时），所以别锁 "await memory." 前缀。
    _model_at = _emo_body.find("memory.search_memory(")
    check("★ 情绪对话：检索与生成前已归还连接",
          _close_at >= 0 and 0 <= _close_at < _model_at,
          f"close@{_close_at} / search@{_model_at}")

    # ---------------- ⑩ Embedding 熔断 ----------------
    # 余额不足时 embedding 返回 429，每条消息都白等两次（约 3 秒）
    # 而情绪页是流式接口，这 3 秒正好卡在**首字之前**（验证单路首字 9.9 秒）。
    # 8 路并发时同一秒能打出 6 次无效请求。熔断 + 探路窗口负责止损。
    def _fn(rel: str, marker: str) -> str:
        src = (ROOT / "backend" / rel).read_text(encoding="utf-8")
        i = src.find(marker)
        if i < 0:
            return ""
        ends = [x for x in (src.find("\nasync def ", i + 1),
                            src.find("\ndef ", i + 1)) if x > 0]
        return src[i:min(ends) if ends else len(src)]

    _glm_src = (ROOT / "backend" / "services" / "glm.py").read_text(encoding="utf-8")
    for token in ("_EMBED_BACKOFF", "_embed_down_until", "_embed_probe_until"):
        check(f"glm.py 有 {token}", token in _glm_src)
    # 熔断判断在 `_embed_remote` 里：`glm_embed` 先查缓存，命中就不进这一层。
    #   口径不变 —— 「发请求之前」必须判熔断与探路窗口。
    _emb = _fn("services/glm.py", "async def _embed_remote")
    _down = _emb.find("now < _embed_down_until")
    _probe = _emb.find("now < _embed_probe_until")
    _http = _emb.find("httpx.AsyncClient")
    check("★ 熔断与探路判断都在发请求之前",
          0 <= _down < _http and 0 <= _probe < _http,
          f"down@{_down} probe@{_probe} http@{_http}")
    # 探路窗口只能管**熔断恢复期**。健康时也拦的话，并发的第二个调用会静默拿到
    #   空向量 —— 情绪陪伴每轮有检索 + 写记忆两次调用，后一次常落在前一次的
    #   时间窗里，表现成「记忆一会儿有一会儿没有」。
    check("★ 探路窗口只在熔断恢复期生效（健康时不拦并发）",
          "_embed_down_until and now < _embed_probe_until" in _emb,
          _emb[_emb.find("if now < _embed_down_until"):][:220].replace("\n", " "))
    check("★ 成功一次就清零（不等冷却结束）", "_embed_down_until = 0.0" in _emb)
    check("★ 失败后进入冷却", "time.monotonic() + _EMBED_BACKOFF" in _emb)
    _main = _fn("services/glm.py", "async def glm_embed")
    check("★ 缓存命中在打上游之前（重复问句不算第二次向量）",
          _main.find("_cache_get(k)") < _main.find("_embed_one"))

    # 「没拿到向量」（余额/网络）与「维度不符」（模型降级）必须分开记：
    # 两者都报「维度不符」时，排查会被引到 embedding-2 降级上去。
    for fn_name in ("async def add_memory", "async def search_memory"):
        _b = _fn("services/qdrant.py", fn_name)
        _empty = _b.find("if not vecs")
        _dim = _b.find("向量维度不符")
        check(f"★ {fn_name.split()[-1]}：空向量与维度不符分开判",
              0 <= _empty < _dim, f"empty@{_empty} dim@{_dim}")
        check(f"★ {fn_name.split()[-1]}：不再把空向量写成「维度不符」",
              "if vecs else 0" not in _b)

    # ---------------- ⑪ 计划流式 ----------------
    # 同步接口要等 20~40 秒，用户全程只看到转圈。流式把 Agent 每跑完一个工具的
    # 真实结果推出去；正文仍一次给全（Agent 多轮工具调用，正文可能被质检整份替换）。
    _pl_src = (ROOT / "backend" / "routers" / "planner.py").read_text(encoding="utf-8")
    check("★ 有 /plan/stream 路由", '@router.post("/plan/stream")' in _pl_src)
    _st = _func_body("routers/planner.py", "async def generate_plan_stream")
    check("★ 流式响应的 media type 是 text/event-stream",
          'media_type="text/event-stream"' in _st)
    check("★ 带 X-Accel-Buffering: no（否则 nginx 会攒成一整块）",
          "X-Accel-Buffering" in _st)
    check("★ 限流在开始推流之前（429 必须是真状态码，不是一条 error 事件）",
          0 <= _st.find("_check_plan_limit(user)") < _st.find("StreamingResponse"),
          f"limit@{_st.find('_check_plan_limit(user)')} / resp@{_st.find('StreamingResponse')}")
    check("★ 心跳（: ping）在场：等模型时别让网关 60 秒断连", '": ping\\n\\n"' in _st or ": ping" in _st)
    check("★ 取消时把还在跑的任务停掉（否则关页面还在白烧模型）",
          "task.cancel()" in _st)
    check("★ on_stage 透传给 Agent（首发 + 重排两处）",
          _pl_src.count("on_stage=on_stage") >= 2,
          f"{_pl_src.count('on_stage=on_stage')} 处")

    _sa_src = (ROOT / "backend" / "services" / "study_agent.py").read_text(encoding="utf-8")
    check("★ Agent 每跑完一个工具就推一次进度",
          _sa_src.find("_stage(summary)") > _sa_src.find("trace.append(trace_step"))
    _stage_fn = _fn("services/study_agent.py", "def _stage")
    check("★ 进度回调抛异常不影响主流程（否则推送失败会把计划弄丢）",
          "except Exception" in _stage_fn)

    _common_src = (ROOT / "frontend" / "js" / "common.js").read_text(encoding="utf-8")
    check("★ 前端有流式读取入口 apiStream", "async function apiStream" in _common_src)
    check("★ 拿不到流时退回普通 JSON（旧后端/代理吃流也不崩）",
          "text/event-stream" in _common_src and "res.json()" in _common_src)
    _pp_src = (ROOT / "frontend" / "js" / "planner-plan.js").read_text(encoding="utf-8")
    check("★ 计划页走流式接口", "/planner/plan/stream" in _pp_src)
    check("★ 真实进度会替换轮播文案", ".wait-step" in _common_src or "wait-step" in _pp_src)

    # ---- ⑨ 静态资源压缩 ----
    # style.css 386 KB、common.js 121 KB，每个页面都要下。不压的话首屏最大的一笔
    #   开销就是它们；压了大约只剩 1/7。这条防的是「哪天换个后端又把中间件丢了」。
    print("\n--- ⑨ 静态资源 gzip ---")
    from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES
    _main_src = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
    check("★ main.py 装了 GZipMiddleware",
          "add_middleware(GZipMiddleware" in _main_src)
    check("★ 没自定义排除表（用默认值，SSE 才不会被压）",
          "exclude_content_types" not in _main_src
          and "text/event-stream" in DEFAULT_EXCLUDED_CONTENT_TYPES)
    with TestClient(app) as c:
        plain = c.get("/app/css/style.css",
                      headers={"Accept-Encoding": "identity"})
        # 用 stream + iter_raw 拿**解压前**的字节：httpx 的 .content 会自动解压，
        #   拿它比大小永远是「一样大」。
        with c.stream("GET", "/app/css/style.css",
                      headers={"Accept-Encoding": "gzip"}) as gz:
            gz_raw = b"".join(gz.iter_raw())
            gz_enc = gz.headers.get("content-encoding")
        check("★ 带 gzip 的请求拿到压缩体", gz_enc == "gzip", str(gz_enc))
        check("★ 不带 gzip 的请求原样返回（老客户端不能被压坏）",
              not plain.headers.get("content-encoding"))
        check("★ 压完明显变小（386KB -> 百来 KB）",
              0 < len(gz_raw) < len(plain.content) * 0.5,
              f"{len(gz_raw)} vs {len(plain.content)}")

    # 注销会触发一次「数据输出」，在本机 data_export/ 留一份 JSON。那是测试账号的
    # 假数据，不该攒在开发目录里（虽然打包时已排除），跑完自己清掉。
    for f in (ROOT / "backend" / "data_export").glob("*-user-hard_*.json"):
        try:
            f.unlink()
        except OSError:
            pass

    print("\n" + "=" * 62)
    print(f"  结论: {_passed} 通过 / {_failed} 失败")
    print("=" * 62)
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
