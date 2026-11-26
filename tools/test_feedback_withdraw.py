#!/usr/bin/env python3
"""反馈「撤回」的契约测试。

跑法：python tools/test_feedback_withdraw.py

## 这个文件在钉什么

1. **只能撤自己的**：别人的反馈一律 404（不是 403）—— 403 等于承认
   「这个 id 存在，只是不给你」，反馈正文不该靠试 id 探出来；
2. **只撤「还没被回复」的**：管理员已经回复的返回 409，并且那条记录连同
   回复一起留着 —— 撤回不该抹掉对方的工作；
3. **是真删**：撤回后再查、再撤同一个 id 都应当是「不存在」，
   管理员统计里的「待回复」也要跟着减一；
4. **前端契约**：只有待回复的条目渲染按钮、点击要二次确认、请求用 DELETE、
   失败时显示后端原话（例如「管理员已经回复了……」）。

⚠️ 全程用 %TEMP% 下的临时库，不碰 backend/campus_ai.db。
⚠️ 向量库必须断掉：`.env` 里的 QDRANT_URL 指向真实云实例。
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"

_TMP_DB = Path(tempfile.gettempdir()) / f"campus_fbwithdraw_test_{os.getpid()}.db"
if _TMP_DB.exists():
    _TMP_DB.unlink()
os.environ["DATABASE_URL"] = "sqlite:///" + _TMP_DB.as_posix()
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""
# 演示账号自带的课表会进统计，本文件只算反馈，关掉它让数字可预期
os.environ["DEMO_USERNAME"] = ""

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
    from config import settings
    from database import get_session_factory
    from models.orm import Feedback

    def reg(c, name: str) -> dict:
        c.post("/api/auth/register", json={"username": name, "password": "pw-fbtest"})
        tok = c.post("/api/auth/login",
                     json={"username": name, "password": "pw-fbtest"}).json()["access_token"]
        return {"X-Campus-Token": tok}

    def admin_h(c):
        r = c.post("/api/auth/login",
                   json={"username": settings.ADMIN_USERNAME,
                         "password": settings.ADMIN_PASSWORD})
        return {"X-Campus-Token": r.json()["access_token"]}

    def pending(c, h) -> int:
        return int(c.get("/api/admin/stats", headers=h).json()["feedback"]["pending"])

    BODY = {"kind": "bug", "content": "课表导入后周三第三节显示成了周四，用的截图导入。",
            "page": "planner"}

    with TestClient(app) as c:
        A = reg(c, "fbwd_a")
        B = reg(c, "fbwd_b")
        ADMIN = admin_h(c)

        # ------------------------------------------------------------
        print("\n① 提交 → 撤回 → 真的没了")
        # ------------------------------------------------------------
        r = c.post("/api/feedback", json=BODY, headers=A)
        check("提交成功", r.status_code == 201, str(r.status_code))
        fid = r.json().get("id")
        check("返回了 id", isinstance(fid, int) and fid > 0, str(fid))
        check("默认是待回复", not r.json().get("reply"), repr(r.json().get("reply")))

        before = pending(c, ADMIN)
        check("管理员侧「待回复」+1", before >= 1, str(before))

        d = c.delete(f"/api/feedback/{fid}", headers=A)
        check("撤回成功", d.status_code == 200, str(d.status_code))
        check("回 {ok:true, id}", d.json().get("ok") is True and d.json().get("id") == fid,
              str(d.json()))

        mine = c.get("/api/feedback/mine", headers=A).json()
        check("「我的反馈」里没有了", all(x["id"] != fid for x in mine), str(len(mine)))
        check("管理员侧「待回复」跟着减一", pending(c, ADMIN) == before - 1,
              f"{pending(c, ADMIN)} vs {before - 1}")

        again = c.delete(f"/api/feedback/{fid}", headers=A)
        check("再撤同一个 id → 404（真删了，不是打标记）", again.status_code == 404,
              str(again.status_code))
        check("404 的文案不泄露「它曾经存在」",
              "撤回" in again.json().get("detail", ""), again.json().get("detail", "")[:30])

        # ------------------------------------------------------------
        print("\n② 别人的反馈撤不动")
        # ------------------------------------------------------------
        r2 = c.post("/api/feedback", json=BODY, headers=A)
        fid2 = r2.json()["id"]
        d2 = c.delete(f"/api/feedback/{fid2}", headers=B)
        check("B 撤 A 的 → 404（不是 403）", d2.status_code == 404, str(d2.status_code))
        check("A 的反馈还在", len(c.get("/api/feedback/mine", headers=A).json()) == 1)
        d3 = c.delete(f"/api/feedback/{fid2}", headers=ADMIN)
        check("管理员也不能从用户侧撤别人的（404）", d3.status_code == 404, str(d3.status_code))

        # ------------------------------------------------------------
        print("\n③ 已回复的不能撤（409，记录与回复都留着）")
        # ------------------------------------------------------------
        db = get_session_factory()()
        try:
            row = db.query(Feedback).filter(Feedback.id == fid2).first()
            row.reply = "已修，下个版本更新"
            row.replied_at = datetime.utcnow()
            db.commit()
        finally:
            db.close()

        d4 = c.delete(f"/api/feedback/{fid2}", headers=A)
        check("已回复 → 409", d4.status_code == 409, str(d4.status_code))
        detail = d4.json().get("detail", "")
        check("说清为什么（提到「已经回复」）", "回复" in detail, detail[:40])

        mine = c.get("/api/feedback/mine", headers=A).json()
        kept = [x for x in mine if x["id"] == fid2]
        check("记录还在", len(kept) == 1, str(len(kept)))
        check("管理员回复也还在", bool(kept and kept[0].get("reply")), str(kept[:1]))

        # ------------------------------------------------------------
        print("\n④ 前端契约")
        # ------------------------------------------------------------
        fb_js = read(FRONTEND / "js" / "feedback.js")
        fb_html = read(FRONTEND / "feedback.html")
        api_py = read(BACKEND / "routers" / "feedback.py")

        check("按钮只出现在「未回复」分支",
              re.search(r'replied \? "" : `<button[^`]*data-withdraw', fb_js) is not None)
        check("用 DELETE 打 /feedback/{id}", 'method: "DELETE"' in fb_js and "/feedback/${id}" in fb_js)
        check("撤回前二次确认，且说清不可恢复", "撤回后管理员就看不到了" in fb_js)
        check("请求期间按钮置灰防重复点", 'btn.textContent = "撤回中…"' in fb_js)
        check("失败时显示后端原话", "e).message || \"撤回失败" in fb_js.replace("(/** @type {Error} */ ", "("))
        check("事件委托挂在列表容器上（列表会整体重画）",
              'document.getElementById("fb-list")?.addEventListener("click"' in fb_js)
        check("时间与「撤回」同组靠右（窄屏整组换行，不会各占一行）",
              'class="fb-head-end"' in fb_js
              and ".fb-head-end" in read(FRONTEND / "css" / "style.css"))
        check("页面说明提到可以撤回", "撤回" in fb_html)
        check("后端用真删", "db.delete(row)" in api_py)
        check("后端拦已回复（409）", "status_code=409" in api_py and "已经回复" in api_py)
        # 「不是你的」与「不存在」走同一个分支、同一个 404：注释里提到这句话不算
        check("后端把「不是你的」当 404（与不存在同一答案）",
              re.search(r"row is None or int\(row\.user_id or 0\) != int\(user\.id\)",
                        api_py) is not None
              and "status_code=404" in api_py)

    print()
    print("=" * 62)
    print(f"结论: {passed} 通过，{len(failed)} 失败")
    print("=" * 62)
    if failed:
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
