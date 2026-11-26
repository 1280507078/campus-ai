#!/usr/bin/env python3
"""心情记录（每天一段话）的契约测试。

跑法：python tools/test_mood_notes.py

## 这个文件在钉什么

1. **一天一条**：同一天再保存是覆盖，不是追加 —— 否则同一天堆出好几段，
   读的人分不清哪段是最后的想法；
2. **只写字不选脸也成立**：心情记录与心情日历是两张表，互不依赖；
3. **空内容、超长、未来日期都挡住**（前端也挡一层，但后端才是真正的那道）；
4. **只看得到自己的**：A 写的记录，B 登录后一条也不该出现；
5. **注销会带走**：`mood_notes` 有 user_id，`user_purge` 按 ORM 自动发现时要覆盖到；
6. **前端契约**：日历下面那张卡、textarea 的 maxlength 与后端同口径、
   日期只读跟随日历、保存后正文留在横格纸上（不再重复一张卡片）。

⚠️ 全程用 %TEMP% 下的临时库，不碰 backend/campus_ai.db。
⚠️ 向量库必须断掉：`.env` 里的 QDRANT_URL 指向真实云实例。
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"

_TMP_DB = Path(tempfile.gettempdir()) / f"campus_moodnote_test_{os.getpid()}.db"
if _TMP_DB.exists():
    _TMP_DB.unlink()
os.environ["DATABASE_URL"] = "sqlite:///" + _TMP_DB.as_posix()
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
        print(f"  [FAIL] {name}" + (f"  {extra}" if extra else ""))


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def main() -> int:
    from fastapi.testclient import TestClient
    from main import app

    today = date.today().isoformat()
    yday = (date.today() - timedelta(days=1)).isoformat()

    def reg(c, name: str) -> dict:
        c.post("/api/auth/register", json={"username": name, "password": "pw-notetest"})
        tok = c.post("/api/auth/login",
                     json={"username": name, "password": "pw-notetest"}).json()["access_token"]
        return {"X-Campus-Token": tok}

    with TestClient(app) as c:
        A = reg(c, "mnote_a")
        B = reg(c, "mnote_b")

        # ------------------------------------------------------------
        print("\n① 写 / 改 / 列 / 删")
        # ------------------------------------------------------------
        r = c.put("/api/emotion/note", json={"day": today, "text": "今天有点累，晚上散了步好多了"}, headers=A)
        check("写入成功", r.status_code == 200, str(r.status_code))
        check("回的是规范化后的日期", r.json().get("day") == today, r.text[:60])
        check("带更新时间", bool(r.json().get("updated_at")), r.json().get("updated_at", ""))

        r2 = c.put("/api/emotion/note",
                   json={"day": today, "text": "改一下：散步后心情不错"}, headers=A)
        check("同一天再存是覆盖", r2.status_code == 200 and "散步后" in r2.json().get("text", ""))
        lst = c.get("/api/emotion/notes", headers=A).json()
        check("一天只留一条", lst.get("count") == 1, str(lst.get("count")))
        check("内容是最后写的那版", "散步后" in lst["items"][0]["text"], lst["items"][0]["text"][:20])

        c.put("/api/emotion/note", json={"day": yday, "text": "昨天很平静"}, headers=A)
        lst = c.get("/api/emotion/notes", headers=A).json()
        check("按日期倒序（今天在最上面）",
              [it["day"] for it in lst["items"]] == sorted([today, yday], reverse=True),
              str([it["day"] for it in lst["items"]]))

        d = c.delete(f"/api/emotion/note?day={today}", headers=A)
        check("删除成功", d.status_code == 200 and d.json().get("ok") is True)
        check("删完只剩另一条", c.get("/api/emotion/notes", headers=A).json().get("count") == 1)

        # ------------------------------------------------------------
        print("\n② 只写字不选脸也成立（与心情日历互不依赖）")
        # ------------------------------------------------------------
        moods = c.get("/api/emotion/moods", headers=A).json()
        check("没选心情也能写字（moods 里没有今天）",
              all(it["day"] != yday for it in moods.get("items", [])),
              str(moods.get("count")))
        c.put("/api/emotion/mood", json={"day": yday, "mood": "calm"}, headers=A)
        check("选了心情也不影响文字记录",
              c.get("/api/emotion/notes", headers=A).json().get("count") == 1)

        # ------------------------------------------------------------
        print("\n③ 空 / 超长 / 未来日期都要挡住")
        # ------------------------------------------------------------
        check("空内容 422",
              c.put("/api/emotion/note", json={"day": today, "text": "   "}, headers=A).status_code == 422)
        check("超过 500 字 422",
              c.put("/api/emotion/note", json={"day": today, "text": "字" * 501},
                    headers=A).status_code == 422)
        check("刚好 500 字能存",
              c.put("/api/emotion/note", json={"day": today, "text": "字" * 500},
                    headers=A).status_code == 200)
        check("未来日期 400",
              c.put("/api/emotion/note",
                    json={"day": (date.today() + timedelta(days=3)).isoformat(), "text": "x"},
                    headers=A).status_code == 400)
        check("日期格式错 422",
              c.put("/api/emotion/note", json={"day": "2026/11/15", "text": "x"},
                    headers=A).status_code == 422)

        # ------------------------------------------------------------
        print("\n④ 只看得到自己的")
        # ------------------------------------------------------------
        bl = c.get("/api/emotion/notes", headers=B).json()
        check("B 看不到 A 的记录", bl.get("count") == 0, str(bl.get("count")))
        c.put("/api/emotion/note", json={"day": today, "text": "B 自己的一条"}, headers=B)
        check("B 写自己的不影响 A",
              c.get("/api/emotion/notes", headers=A).json().get("count") == 2)
        check("B 的列表只有自己那条",
              [it["text"] for it in c.get("/api/emotion/notes", headers=B).json()["items"]]
              == ["B 自己的一条"])

        # ------------------------------------------------------------
        print("\n⑤ 老记录：列表窗口之外也要能按天取到")
        # ------------------------------------------------------------
        # 列表只给最近 N 条，但日历能翻到几个月前。点那一天时必须知道
        # "写过没有、写了什么"，否则旧记录显示成空白，一存还会覆盖掉。
        old = (date.today() - timedelta(days=100)).isoformat()
        c.put("/api/emotion/note", json={"day": old, "text": "很久以前的一条"}, headers=A)
        slim = c.get("/api/emotion/notes?limit=2", headers=A).json()
        check("列表只给最近 2 条", slim.get("count") == 2, str(slim.get("count")))
        check("列表正文里没有这条老记录", all(it["day"] != old for it in slim["items"]))
        check("days 索引里有它", old in (slim.get("days") or []), str((slim.get("days") or []))[-40:])
        one = c.get(f"/api/emotion/note?day={old}", headers=A)
        check("按天取能取到正文",
              one.status_code == 200 and one.json().get("text") == "很久以前的一条", one.text[:60])
        blank = c.get(f"/api/emotion/note?day={(date.today() - timedelta(days=77)).isoformat()}",
                      headers=A)
        check("没写过的那天返回空正文（不 404）",
              blank.status_code == 200 and blank.json().get("text") == "")
        check("取单天也只看自己的",
              c.get(f"/api/emotion/note?day={old}", headers=B).json().get("text") == "")

    # ----------------------------------------------------------------
    print("\n⑥ 注销与导出：新表不能漏")
    # ----------------------------------------------------------------
    purge = read(BACKEND / "services" / "user_purge.py")
    check("注销按 ORM 自动发现表（mood_notes 有 user_id，不会漏）",
          "Base.registry.mappers" in purge and 'getattr(cls, "user_id", None)' in purge)
    orm = read(BACKEND / "models" / "orm.py")
    # 窗口按 1200 字取：这个模型的 docstring 说明较长，400 字切不到字段区
    check("mood_notes 表有 user_id（自动发现的前提）",
          "class MoodNote" in orm and "user_id = Column" in orm.split("class MoodNote")[1][:1200])
    exp = read(BACKEND / "services" / "data_export.py")
    check("注销导出个人数据时带上 mood_notes",
          "mood_notes_detail" in exp and "MoodNote" in exp)
    check("全部导出也统计 mood_notes", '"mood_notes": db.query(MoodNote).count()' in exp)

    # ----------------------------------------------------------------
    print("\n⑦ 前端契约")
    # ----------------------------------------------------------------
    html = read(FRONTEND / "emotion-trend.html")
    js = read(FRONTEND / "js" / "mood-notes.js")
    schemas = read(BACKEND / "models" / "schemas.py")

    check("日历下面有「心情记录」卡", 'id="mnote-card"' in html and "心情记录" in html)
    check("卡在日历卡之后",
          html.find('id="tr-cal"') < html.find('id="mnote-card"'))
    check("有日期状态位与正文框", 'id="mnote-day"' in html and 'id="mnote-text"' in html)
    check("日期不给手选（hidden，不是 date 控件）",
          'type="hidden" id="mnote-day"' in html and '<input type="date"' not in html)
    check("显示只读的日期文字", 'id="mnote-day-text"' in html)
    check("label 都指到控件（无障碍守卫要求）", 'for="mnote-text"' in html)
    check("正文有 maxlength", re.search(r'id="mnote-text"[^>]*maxlength="500"', html, re.S) is not None)
    check("maxlength 与后端 NOTE_MAX_LEN 一致",
          re.search(r"NOTE_MAX_LEN = 500", schemas) is not None)
    check("引了 mood-notes.js", 'src="js/mood-notes.js' in html)
    check("保存后不在下面重复一条（没有记录列表）",
          'id="mnote-list"' not in html and "mnote-item" not in html)
    check("正文不当 HTML 插", "innerHTML = item.text" not in js)
    check("「记下来」是 PUT（一天一条靠 upsert）", '"/emotion/note"' in js and '"PUT"' in js)
    check("删除要点两次", "mnoteArmed" in js and "再点一次删除" in js)
    check("日期只跟随日历（没有可改日期的监听）",
          "mnotePickDay" in js and 'dayEl.addEventListener("change"' not in js)
    check("日期文字由 fill 统一更新", 'document.getElementById("mnote-day-text")' in js)
    css = read(FRONTEND / "css" / "style.css")
    check("输入区是横格纸（等距横线 + 行距对齐）",
          ".mnote-paper" in css and "repeating-linear-gradient" in css
          and "background-attachment: local" in css)
    cal = read(FRONTEND / "js" / "mood-calendar.js")
    check("日历点哪天，记录就写哪天", "mnotePickDay(mcalTarget)" in cal)
    check("选中的格子在日历上标出来",
          'classList.toggle("is-picked"' in cal and ".mcal-cell.is-picked" in css)
    # 表情槽与图片必须读同一个变量：≥1440 时只放大图片、槽还停在 44，
    #   脸就从格子里挂出去一截。
    check("★ 表情尺寸只有一处来源（槽与图片都读 --mcal-face）",
          "--mcal-face" in css
          and ".mcal-face" in css and "var(--mcal-face)" in css
          and re.search(r"\.mcal-cell img\s*\{[^}]*var\(--mcal-face\)", css) is not None)
    check("Ctrl+Enter 保存", "ctrlKey" in js and "preventDefault" in js)
    check("占位文案不提快捷键（手机没有 Ctrl）",
          'placeholder="哪一刻让你停了一下？"' in html)
    check("引导语与占位文案不重复",
          "写两笔就够了" not in html and "发生了什么、心情怎么变的。" not in html)
    check("快捷键提示只在有键盘的设备上显示",
          ".mnote-kbd" in css and "@media (hover: none), (pointer: coarse)" in css)
    check("日期变化会播报给读屏",
          'aria-live="polite"' in html and 'aria-describedby="mnote-day-text"' in html)
    check("保存/删除在纸张外面（不压正文）",
          "mnote-paper-actions" not in html
          and 'id="mnote-del"' in html and 'id="mnote-save"' in html
          and ".mnote-foot" in css)
    check("纸张随内容长高（不用 resize 手柄）",
          "mnoteAutoGrow" in js and "resize: none" in css)
    check("切日期前把没保存的内容存成草稿", "mnoteStashDraft" in js and "mnoteDrafts" in js)
    check("老记录按天补取（列表窗口之外）",
          "/emotion/note?day=" in js and "async function mnoteFetch" in js)
    check("用 days 索引判断这天写过没有", "res.days" in js and "mnoteDays" in js)
    check("加载失败的提示不会被 fill 清掉",
          js.find('err = "记录没取到') < js.find("if (err) mnoteSay(err)"))

    print()
    if failed:
        print(f"[ FAIL ] {passed} 通过 / {len(failed)} 失败")
        for n in failed:
            print(f"   - {n}")
        return 1
    print(f"[ OK ] {passed} 项全部通过")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        try:
            _TMP_DB.unlink(missing_ok=True)
        except Exception:
            pass
