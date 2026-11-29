#!/usr/bin/env python3
"""反馈通道 + 管理后台的契约测试。

跑法：python tools/test_admin_api.py

## 这个文件在钉什么

**1. 管理员账号只能由 seed 产生，密码不会被重启覆盖。**
   如果 `seed_admin` 每次启动都把密码写回 config 里的默认值，那管理员
   改了密码也是白改 —— 重启即重置，这是漏洞而不是便利。

**2. 普通用户拿不到后台数据。**
   前端把「管理后台」入口藏起来只是**显示开关**；真正拦住的是
   `get_admin_user`。这里既钉后端 403，也钉「前端藏入口」这两件事都存在
   （少任何一件都会出事：只藏前端 = 改 localStorage 就进；只拦后端 = 普通用户
   天天看到一个点不进去的按钮）。

**3. 统计数字是真库算的，且不含管理员。**
   `admin` 是系统内置账号，算进「注册用户」会让看板永远多 1 个人。

**4. 注销 / 数据导出必须带上 feedback。**
   加新表最容易漏的两处：注销时删、导出时列。漏了就是「注销成功但反馈还在」。

**5. 情绪档案页与结果页共用同一份画图代码。**
   两份实现迟早对不上（同一个数画成两种样子）。这里钉「只有一个 buildTrendChart」。

全程用 %TEMP% 下的临时库，不碰 backend/campus_ai.db。
向量库必须断掉：`.env` 里的 QDRANT_URL 指向真实云实例。
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"

_TMP_DB = Path(tempfile.gettempdir()) / f"campus_admin_test_{os.getpid()}.db"
if _TMP_DB.exists():
    _TMP_DB.unlink()
os.environ["DATABASE_URL"] = "sqlite:///" + _TMP_DB.as_posix()
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""
# 演示账号（自带课表的学生号）也算「注册用户」。本文件要钉「看板不含管理员」
# 这条精确口径，所以关掉演示账号，只留 admin + 测试自己注册的人。
os.environ["DEMO_USERNAME"] = ""
os.environ["DEMO_PASSWORD"] = ""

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
    from fastapi import HTTPException

    from database import init_db, get_session_factory
    from models.orm import User, Feedback
    from models.schemas import FeedbackIn, FeedbackReplyIn
    from pydantic import ValidationError
    from routers.auth import get_admin_user, hash_pwd, verify_pwd
    from routers.feedback import submit, mine
    from routers.admin import stats, list_feedback, reply_feedback
    from seed import seed_admin

    init_db()
    db = get_session_factory()()

    print("== 1. 管理员账号 ==")
    admin = db.query(User).filter(User.username == "admin").first()
    check("首次启动自动创建 admin", admin is not None)
    check("admin 带 is_admin 标记", bool(admin and admin.is_admin))
    # 用 verify_pwd 比，不能拿哈希串直接比：口令是**每人随机盐**的 PBKDF2
    #   同一个口令两次算出来的串永远不同 —— 直接比大小写会一直红（误报）。
    check("admin 的密码是配置里的默认值（zrc666）",
          bool(admin) and verify_pwd(admin.hashed_password, "zrc666"))
    check("再跑一次 seed_admin 是幂等的（不重复建）", seed_admin(db) == 0)

    # 改密码后再 seed，不能被写回默认值
    admin.hashed_password = hash_pwd("changed-by-admin")
    db.commit()
    seed_admin(db)
    db.refresh(admin)
    check("★ 重启不会把管理员密码重置回默认值",
          verify_pwd(admin.hashed_password, "changed-by-admin"))
    admin.hashed_password = hash_pwd("zrc666")
    db.commit()

    print("== 2. 普通用户与权限 ==")
    u = User(username="normal_u1", hashed_password=hash_pwd("pw123456"), nickname="普通用户")
    db.add(u)
    db.commit()
    db.refresh(u)
    check("普通用户默认不是管理员", not bool(u.is_admin))

    err = None
    try:
        get_admin_user(u)
    except HTTPException as e:
        err = e
    check("get_admin_user 对普通用户抛 403", err is not None and err.status_code == 403,
          str(getattr(err, "status_code", "")))
    check("get_admin_user 对管理员放行", get_admin_user(admin).id == admin.id)

    print("== 3. 反馈提交的边界 ==")
    err = None
    try:
        submit(FeedbackIn(content="不好用"), user=u, db=db)
    except HTTPException as e:
        err = e
    check("少于 4 个字被拒（400）", err is not None and err.status_code == 400,
          str(getattr(err, "status_code", "")))
    check("拒绝理由是中文、能看懂", err is not None and "个字" in str(err.detail), str(getattr(err, "detail", ""))[:30])

    # 超长正文在 **schema 层** 就被 `Field(max_length=1000)` 挡住
    #   （与 orm.Feedback 的列宽 / 前端 maxlength 三处对齐）。SQLite 不校验
    #   VARCHAR 长度，换 MySQL 后超长是 `1406 Data too long` → 500；
    #   在入参层挡住，两种库都返回 422。submit() 里的长度检查保留为第二道闸。
    try:
        FeedbackIn(content="长" * 1001)
        too_long_rejected = False
    except ValidationError:
        too_long_rejected = True
    check("超过 1000 字在入参层被拒（422，不是 MySQL 500）", too_long_rejected)

    out = submit(FeedbackIn(content="课表导入后周三显示成周四", kind="bug",
                            contact="me@example.com", page="feedback"),
                 user=u, db=db)
    check("合法反馈能提交", isinstance(out.id, int))
    check("类型有中文标签（前端直接显示）", out.kindLabel == "问题反馈", out.kindLabel)
    check("时间带 Z（不然后端 UTC 会被当成本地时间，差 8 小时）", out.createdAt.endswith("Z"), out.createdAt)
    check("未知类型回落成「其他」",
          submit(FeedbackIn(content="随便说点什么", kind="weird"), user=u, db=db).kind == "other")

    print("== 4. 用户侧历史 ==")
    rows = mine(limit=20, user=u, db=db)
    check("能看到自己提交的两条", len(rows) == 2, str(len(rows)))
    check("新的在前（按时间倒序）", rows[0].content.startswith("随便说点什么"), rows[0].content[:12])
    check("提交人只能看到自己的（查询起点就锁死 user_id）",
          all(r.content for r in rows) and len(rows) == 2)

    print("== 5. 管理端统计 ==")
    # 这个接口逐数字发 count 时一次 47 条 SQL；管理页 10 秒
    #   刷新一次，10 个并发就能把 P95 从 21ms 推到 200ms+。聚合后是 18 条。
    #   这里直接数 SQL：只靠肉眼 review 迟早会退回逐条 count。
    from sqlalchemy import event as _sa_event
    _q = {"n": 0}

    def _count_sql(*_a, **_k):
        _q["n"] += 1

    _bind = db.get_bind()
    _sa_event.listen(_bind, "before_cursor_execute", _count_sql)
    try:
        s = stats(db=db)
    finally:
        _sa_event.remove(_bind, "before_cursor_execute", _count_sql)
    check("★ 统计走聚合查询（≤25 条 SQL；拆分写法是 47 条）",
          _q["n"] <= 25, f"{_q['n']} 条")
    check("统计返回六组 + daily",
          all(k in s for k in ("users", "courses", "plans", "emotion", "todos", "feedback", "daily")),
          str(list(s.keys()))[:60])
    check("★ 注册用户数不含管理员（只有 normal_u1）", s["users"]["total"] == 1, str(s["users"]["total"]))
    check("反馈总数正确", s["feedback"]["total"] == 2, str(s["feedback"]["total"]))
    check("待回复数正确", s["feedback"]["pending"] == 2, str(s["feedback"]["pending"]))
    check("近 7 天有 7 个点", len(s["daily"]) == 7, str(len(s["daily"])))
    check("daily 的每一项都有 label 与 4 个计数键",
          all({"label", "users", "plans", "assessments", "feedback"} <= set(d) for d in s["daily"]))
    check("情绪均值在没有测评时是 0（不是 None/NaN）",
          s["emotion"]["avgDepression30d"] == 0 and s["emotion"]["avgAnxiety30d"] == 0)
    check("Plans / ChatSession 等空表也是 0，不会因为 PlanChat 没有 created_at 崩",
          s["plans"]["chats"] == 0 and s["plans"]["users"] == 0)

    rows = list_feedback(limit=50, offset=0, only="", db=db)
    check("管理端列表带提交人用户名", rows[0].username == "normal_u1", rows[0].username)
    check("管理端列表能看到联系方式", any(r.contact == "me@example.com" for r in rows))

    print("== 6. 回复 ==")
    fid = rows[0].id
    rep = reply_feedback(fid, FeedbackReplyIn(reply="收到，我们查一下"), admin=admin, db=db)
    check("回复被保存", rep.reply.startswith("收到"))
    check("回复时间被记下", bool(rep.repliedAt))
    check("用户侧立刻能看到", any(r.reply.startswith("收到") for r in mine(limit=20, user=u, db=db)))

    s = stats(db=db)
    check("回复后待回复减一", s["feedback"]["pending"] == 1, str(s["feedback"]["pending"]))

    pending = list_feedback(limit=50, offset=0, only="pending", db=db)
    check("only=pending 只返回没回复的（1 条）", len(pending) == 1, str(len(pending)))

    rep = reply_feedback(fid, FeedbackReplyIn(reply=""), admin=admin, db=db)
    check("空串回复 = 撤回（内容与时间一起清）", rep.reply == "" and rep.repliedAt == "")

    err = None
    try:
        reply_feedback(999999, FeedbackReplyIn(reply="x"), admin=admin, db=db)
    except HTTPException as e:
        err = e
    check("回复不存在的反馈返回 404", err is not None and err.status_code == 404)

    err = None
    try:
        reply_feedback(fid, FeedbackReplyIn(reply="长" * 501), admin=admin, db=db)
    except HTTPException as e:
        err = e
    check("回复超过 500 字被拒（400）", err is not None and err.status_code == 400)

    print("== 6.5 看板只认用户数据：管理员自己点出来的不算 ==")
    # 需求：「数据不要识别管理员，识别的是用户的数据」。
    # 只排「注册用户 / 活跃 / 有课表」时，其余（课程条数、伴学对话、待办、反馈
    # 每日走势）会带着管理员自己的操作数据 —— 那些数字不可信。
    from models.orm import Todo, Course, PlanChat

    base = stats(db=db)
    db.add(Todo(user_id=admin.id, title="管理员自测待办", done=False))
    db.add(Course(user_id=admin.id, date="2026-10-21", slot_order=1,
                  start_time="08:10", end_time="08:55", name="管理员自测课"))
    db.add(PlanChat(user_id=admin.id, messages='[{"role":"user","content":"管理员自测"}]'))
    db.commit()
    submit(FeedbackIn(content="管理员自己提的一条反馈"), user=admin, db=db)

    after = stats(db=db)
    check("★ 课程条数不含管理员的课",
          after["courses"]["total"] == base["courses"]["total"],
          f'{base["courses"]["total"]} -> {after["courses"]["total"]}')
    check("★ 伴学对话不含管理员自己那一条",
          after["plans"]["chats"] == base["plans"]["chats"]
          and after["plans"]["users"] == base["plans"]["users"],
          f'{base["plans"]["chats"]} -> {after["plans"]["chats"]}')
    check("★ 待办不含管理员建的",
          after["todos"]["total"] == base["todos"]["total"],
          f'{base["todos"]["total"]} -> {after["todos"]["total"]}')
    check("★ 反馈列表不含管理员自己提的那条",
          after["feedback"]["total"] == base["feedback"]["total"],
          f'{base["feedback"]["total"]} -> {after["feedback"]["total"]}')
    check("★ 管理员的操作不算「有人在用」（活跃数不变）",
          after["users"]["active7d"] == base["users"]["active7d"],
          f'{base["users"]["active7d"]} -> {after["users"]["active7d"]}')
    check("★ 每日走势也不含管理员的记录",
          [d["plans"] for d in after["daily"]] == [d["plans"] for d in base["daily"]]
          and [d["assessments"] for d in after["daily"]] == [d["assessments"] for d in base["daily"]],
          "plans/assessments 走势应与插入前一致")

    print("== 6.6 数据页：只有大屏，反馈是**另一个页面** ==")
    admin_html = read(FRONTEND / "admin-data.html")
    admin_js2 = read(FRONTEND / "js" / "admin-data.js")
    check("★ 数据页只有「数据」这一块（反馈已经搬走）",
          'id="ad-data"' in admin_html and 'id="ad-fb"' not in admin_html)
    check("  反馈逻辑也确实从 admin.js 里摘掉了（不留两份实现）",
          "loadFeedback" not in admin_js2 and "fbItemHtml" not in admin_js2)
    common_js = read(FRONTEND / "js" / "common.js")
    nav_admin = common_js.split("const NAV_ADMIN = `", 1)[-1].split("`;", 1)[0]
    check("★ 管理员顶栏两个入口指向**两个页面**",
          'href="admin-data.html"' in nav_admin and 'href="admin-feedback.html"' in nav_admin)
    check("★ 管理员顶栏只有「数据」「反馈」，没有用户那四项",
          not any(x in nav_admin for x in ("index.html", "planner.html",
                                           "emotion-chat.html", "nav.html")),
          nav_admin.replace("\n", " ").strip()[:70])
    # 管理页名单必须和磁盘上的 admin*.html **完全一致**。
    #数据页 admin.html -> admin-data.html 改名后，识别用的是
    #   逐个枚举的正则，没跟上 —— 数据页被当成用户页：顶栏换成用户那四项、
    #   「← 返回主页」指向用户欢迎页（线上截图才发现）。名单只维护一处，
    #   这条断言负责在「新增/改名管理页」时立刻变红。
    _admin_block = common_js.split("const ADMIN_PAGES = [", 1)[-1].split("];", 1)[0]
    _declared = set(re.findall(r'"(admin[\w-]*\.html)"', _admin_block))
    _on_disk = {p.name for p in FRONTEND.glob("admin*.html")}
    check("★ 管理页名单与磁盘上的 admin*.html 完全一致（新增/改名只改一处）",
          _declared == _on_disk,
          f"名单 {sorted(_declared)} vs 磁盘 {sorted(_on_disk)}")
    check("★ 数据页算管理页（漏了它，顶栏和「返回主页」都会变成用户的）",
          "admin-data.html" in _declared and "isAdminPagePath" in common_js)
    check("★ ECharts 走本地文件（演示机没外网也要能开，不许外链 CDN）",
          "js/vendor/echarts.min.js" in admin_html
          and not re.search(r'<script[^>]+src="https?://', admin_html))
    _vendor = FRONTEND / "js" / "vendor" / "echarts.min.js"
    check("  真库在包里（> 500KB，不是占位文件）",
          _vendor.exists() and _vendor.stat().st_size > 500_000,
          f"{_vendor.stat().st_size if _vendor.exists() else 0} 字节")
    check("★ 五张图都在（走势 / 反馈类型 / 用户构成 / 待办完成率 / 情绪）",
          all(f'id="ch-{k}"' in admin_html for k in
              ("daily", "fbkind", "users", "todo", "emotion")))
    check("★ 实时：定时拉 /admin/stats，不是只在打开时拉一次",
          "REFRESH_MS" in admin_js2 and "setInterval" in admin_js2)
    check("★ 切主题要重画（图表的颜色是 Canvas 快照，不会自己跟着 CSS 变量变）",
          "data-theme" in admin_js2 and "MutationObserver" in admin_js2
          and "prefers-color-scheme" in admin_js2 and '"storage"' in admin_js2)

    # 数据页叫 admin-data.html，与其它管理页（admin-home / admin-feedback /
    #   admin-lostfound）同一套命名。
    #   旧链接（书签、发出去的地址）必须还能用：
    #   留一个跳板，且**带上 location.search** —— 线上分享链接是 ?sharecode=…，
    #   丢掉它会被网关挡成 403，跳板就等于没有。
    _stub = read(FRONTEND / "admin.html")
    check("★ 老地址 admin.html 留了跳板（旧链接不撞 404）",
          "admin-data.html" in _stub and "location.replace" in _stub)
    check("★ 跳板保留查询串（?sharecode=… 丢了会被网关挡成 403）",
          "location.search" in _stub)

    print("== 6.7 管理员登录后落在「数据 + 反馈」，不看用户的欢迎页 ==")
    # 需求：欢迎页 / 今日怎么过 / 三张功能卡「是给用户看的」，
    # 管理员要的是数据 + 反馈。所以登录落地页和首页都要按 is_admin 分流。
    idx_html = read(FRONTEND / "index.html")
    # 管理员有了自己的主页 admin-home.html（「账号管理」同轮删除）
    check("★ 首页认出管理员就送去 admin-home.html",
          "adminHome" in idx_html and 'location.replace("admin-home.html")' in idx_html)
    check("★ 留了 ?view=user 的口子（否则管理员在用户页点「主页」会被弹回来，死胡同）",
          "view=user" in idx_html)
    login_js = read(FRONTEND / "js" / "login.js")
    check("★ 登录成功后管理员直接进自己的主页（不再先闪一下用户首页）",
          'u.is_admin ? "admin-home.html" : "index.html"' in login_js)
    # 个人页那张"管理后台"卡做**视角切换**，
    # 管理页标题条只留一个刷新（"看用户界面"在个人页那张卡上）。
    acc_html = read(FRONTEND / "account.html")
    acc_js = read(FRONTEND / "js" / "account.js")
    # 管理员也有自己的 5 步引导，所以「新手引导」入口必须留着（可重看）；
    #   只有「意见反馈」收起来 —— 用户是**收**反馈的那一方。
    #   「我的」页是设置行，引导入口不是整张卡（没有 card-guide），
    #   认的是那一行自己（id=btn-replay-guide）；判断的意思没变。
    # 引导那一行**默认可见**（HTML 上不许带 hidden）；反馈那一行由 JS 按身份收起。
    _gi = acc_html.find('id="btn-replay-guide"')
    _guide_row = acc_html[max(0, _gi - 90):_gi + 40]
    check("★ 管理员个人页：只收起「意见反馈」，保留「新手引导」入口",
          _gi > 0 and "hidden" not in _guide_row
          and 'id="card-feedback"' in acc_html
          and 'el("card-feedback")' in acc_js
          and "fbCard.hidden = isAdmin" in acc_js)
    check("★ 后台入口改成「切换视图」：管理视角 -> 进入用户视图，用户视角 -> 进入管理员视图",
          'id="card-view"' in acc_html and "进入用户视图" in acc_js
          and "进入管理员视图" in acc_js and 'index.html?view=user' in acc_js)
    check("  当前视角由 common.js 按路径记下来（account.html 两边同一地址，URL 看不出）",
          'setItem("adminView"' in read(FRONTEND / "js" / "common.js"))
    # 只看标题条那一段：页面里还有「没有访问权限」兜底块的按钮，别一起数进去
    _head = admin_html.split('class="adm-head-actions"', 1)[-1].split("</header>", 1)[0]
    check("★ 数据页标题条只留一个刷新按钮",
          _head.count("class=\"btn ghost sm\"") == 1 and 'id="ad-refresh"' in _head,
          str(_head.count("class=\"btn ghost sm\"")))
    _head2 = read(FRONTEND / "admin-feedback.html").split(
        'class="adm-head-actions"', 1)[-1].split("</header>", 1)[0]
    check("★ 反馈页标题条也只留一个刷新按钮",
          _head2.count("class=\"btn ghost sm\"") == 1 and 'id="fb-refresh"' in _head2,
          str(_head2.count("class=\"btn ghost sm\"")))
    # 需求：「反馈的刷新改的跟数据一样，要立即刷新」
    fb_html = read(FRONTEND / "admin-feedback.html")
    fb_js = read(FRONTEND / "js" / "admin-feedback.js")
    check("★ 反馈页按钮文案是「立即刷新」（跟数据页一致）",
          "立即刷新" in _head2)
    check("★ 反馈页也有实时灯（绿灯 + 最后刷新时间）",
          'id="adm-live"' in fb_html and "adm-live-text" in fb_js)
    check("★ 反馈页每 10 秒自己拉一次，页面在后台时暂停",
          "REFRESH_MS = 10000" in fb_js and "setInterval" in fb_js
          and "visibilityState" in fb_js)

    print("== 6.8 反馈页：独立页面，装的是**收到的**反馈 ==")
    # 原句：「把管理员接收反馈放这里，而不是管理员再提交反馈」。
    # 顶栏「反馈」若指向 feedback.html（用户提交页），管理员点进去看到的是一张
    # 「给谁提意见」的表单 —— 不是管理员要的东西。
    fb_admin_html = read(FRONTEND / "admin-feedback.html")
    fb_admin_js = read(FRONTEND / "js" / "admin-feedback.js")
    check("★ 独立页 admin-feedback.html 存在，且有自己的筛选与列表",
          'id="ad-filters"' in fb_admin_html and 'id="ad-feedback"' in fb_admin_html
          and 'data-only=""' in fb_admin_html)
    check("  它挂了顶栏「反馈」高亮", 'renderTopbar("feedback")' in fb_admin_js)
    check("  它也有权限闸门（非管理员看不到列表）",
          "is_admin" in fb_admin_js and 'id="ad-denied"' in fb_admin_html)
    check("  回复仍然走 PATCH /admin/feedback/{id}",
          '"/admin/feedback/" + id' in fb_admin_js)
    fb_js = read(FRONTEND / "js" / "feedback.js")
    check("★ 管理员误入用户提交页会被送去 admin-feedback.html",
          "u.is_admin" in fb_js and "admin-feedback.html" in fb_js)

    print("== 6.9 管理员主页（2026-11-18 优化轮）==")
    ah_html = read(FRONTEND / "admin-home.html")
    ah_js = read(FRONTEND / "js" / "admin-home.js")
    css_txt = read(FRONTEND / "css" / "style.css")
    check("  抬头有时段问候与日期（#ah-greet / #ah-date）",
          'id="ah-greet"' in ah_html and 'id="ah-date"' in ah_html and "星期" in ah_js)
    check("★ 三张入口卡是 <a href>，不是 div + onclick（右键新开 / 读屏链接列表都靠它）",
          ah_html.count('<a class="card feature admin') == 3
          and 'onclick="location.href' not in ah_html)
    # 三张卡**只用一个色**，不分 .todo / .map 各上一色（三色并排像来自三个系统）：
    # `.card` 把 border-color 设成了 transparent，单靠 `.feature` 的默认色会被
    # 盖掉，所以基础色必须自己显式写一遍。
    check("★ 三张入口卡统一品牌色（不再一卡一色）",
          ".feature.admin { border-top-color: var(--brand); }" in css_txt
          and ".feature.admin.todo" not in css_txt
          and ".feature.admin.map" not in css_txt)
    check("★ 六张运行指标卡各写清口径（每张都有副标题）",
          "运行质量" in ah_html
          and ah_html.count('class="s-sub"') == 6
          and "ah-req-sub" in ah_js and "ah-qc-sub" in ah_js)
    check("★ 待办为 0 时不挂角标（挂个 0 只会让人以为有事）",
          'id="ah-badge-fb"' in ah_html and 'id="ah-badge-lf"' in ah_html
          and "el.hidden = true" in ah_js)
    # 卡片叫「数据看板 / 用户反馈」（与顶栏、页面 h1 同名）；描述里不许出现「答辩」——
    # 这是给学生日常用的，不是给评委看的展板（用户截图圈出了这句话）。
    check("★ 两张卡叫「数据看板」「用户反馈」，文案不再提答辩",
          "<h2>数据看板</h2>" in ah_html and "<h2>用户反馈</h2>" in ah_html
          and "答辩" not in ah_html)
    check("  顶栏同步改名（数据看板 / 用户反馈），不是卡片一套、导航另一套",
          ">数据看板</a>" in read(FRONTEND / "js" / "common.js")
          and ">用户反馈</a>" in read(FRONTEND / "js" / "common.js"))
    check("★ 近 24 小时三条趋势吃 /admin/runtime 的 series",
          'id="ah-trend"' in ah_html and ah_html.count('class="ah-spark"') == 3
          and "rt?.series" in ah_js and "/admin/runtime" in ah_js)

    print("== 7. 静态守卫（跨文件，跑起来看不出来的那些）==")
    main_py = read(BACKEND / "main.py")
    check("main.py 注册了 /api/feedback", 'prefix="/api/feedback"' in main_py)
    check("main.py 注册了 /api/admin", 'prefix="/api/admin"' in main_py)
    check("ping 的 features 里能区分新旧包（feedback / admin-stats）",
          '"feedback"' in main_py and '"admin-stats"' in main_py)

    admin_py = read(BACKEND / "routers" / "admin.py")
    check("整个 admin 路由挂 get_admin_user（不是逐个接口漏挂）",
          "APIRouter(dependencies=[Depends(get_admin_user)])" in admin_py)
    check("统计的注释里写明了「不含管理员」（口径可追溯）", "不含管理员" in admin_py)

    auth_py = read(BACKEND / "routers" / "auth.py")
    # 注销清理已抽到 services/user_purge.py：按 ORM 自动发现所有带 user_id 的表，
    # 所以这里不逐表点名，钉的是「自动发现 + 逐表复核」这两个机制。
    purge_py = read(BACKEND / "services" / "user_purge.py")
    check("注销按 ORM 自动发现带 user_id 的表（新增表不会漏）",
          "Base.registry.mappers" in purge_py
          and 'getattr(cls, "user_id", None)' in purge_py
          and "residue_report" in purge_py)

    exp_py = read(BACKEND / "services" / "data_export.py")
    check("数据导出覆盖 feedback", "Feedback" in exp_py and "feedback_detail" in exp_py)

    cfg = read(BACKEND / "config.py")
    check("管理员账号写在 config（可用 .env 覆盖）",
          "ADMIN_USERNAME" in cfg and "ADMIN_PASSWORD" in cfg)

    acc = read(FRONTEND / "account.html")
    check("「我的」页有跳转到反馈页的按钮", 'href="feedback.html"' in acc)
    check("「我的」页有视角切换入口（只有管理员看得到，默认 hidden）",
          'id="card-view"' in acc and 'hidden' in acc and 'href="admin-data.html"' in acc)

    admin_html = read(FRONTEND / "admin-data.html")
    check("管理页有「没有访问权限」兜底块", 'id="ad-denied"' in admin_html)
    check("管理页没有把密码写进页面", "zrc666" not in admin_html)

    fb_js = read(FRONTEND / "js" / "feedback.js")
    admin_js = read(FRONTEND / "js" / "admin-data.js")
    check("反馈页提交走 /feedback（不是直接写库/写假数据）", 'api("/feedback"' in fb_js)
    check("反馈页能拉自己的历史", "/feedback/mine" in fb_js)
    # 反馈拆成独立页后，这两条要跟着指到 admin-feedback.*
    fb_admin_js2 = read(FRONTEND / "js" / "admin-feedback.js")
    fb_admin_html2 = read(FRONTEND / "admin-feedback.html")
    check("反馈页的回复走 PATCH /admin/feedback/{id}", '"/admin/feedback/" + id' in fb_admin_js2)
    check("反馈页三种筛选齐全（全部/待回复/已回复）",
          all(x in fb_admin_html2 for x in ('data-only=""', 'data-only="pending"', 'data-only="replied"')))
    check("管理页不写死统计数据（全部来自接口）", 'api("/admin/stats"' in admin_js)

    common = read(FRONTEND / "js" / "common.js")
    # 截取范围按「导航模板结束」切，不按固定字数：写死 1400 字时，
    #   renderTopbar 里补了 aria-current 与无障碍注释之后窗口被挤出，
    #   4 个入口只数到 2 个 —— 断言判的是「有没有第 5 个入口」，不该被注释长短影响。
    nav_block = common.split("function renderTopbar")[1].split('const bar = document.createElement')[0]
    # 用户视角「主页」的 href 是 ${homeHref}（管理视角回后台、用户视角回用户主页），
    # 所以这里也要认它，否则会少数一项。
    # ${homeHref} 后面没有 .html（模板里写的是 href="${homeHref}"），
    #    所以两种写法要分开列，不能共用一个 \.html 后缀。
    _user_nav = re.findall(
        r'<a href="(?:\$\{homeHref\}"|(?:index|planner|emotion-trend|nav)\.html")', nav_block)
    check("★ 用户顶栏仍然只有 4 个入口（没加第 5 个）", len(_user_nav) == 4, str(len(_user_nav)))

    # ---- ：大屏要跟上这一轮的新功能 ----
    # 三个真问题：① 心情日历上线了但看板上一个字没有；② 情绪均值把 SCL-90
    # 和趣味测评当成 0 分混进分母（做一次 90 题就能把均值拉低一半）；
    # ③ 图注写死「满分 12」，精简版满分是 27。
    stats_src = (BACKEND / "routers" / "admin.py").read_text(encoding="utf-8")
    check("统计里算了心情记录（moods 组）", '"moods"' in stats_src and "Mood" in stats_src)
    check("情绪均值只收有 depression 的记录（SCL-90 不再当 0 分）",
          "phq_recent" in stats_src and '"depression" in (r or {})' in stats_src)
    check("纵轴满分按记录里的 max 推，不写死", "emo_max" in stats_src and '"maxScore"' in stats_src)
    check("各量表次数分布（byScale）", '"byScale"' in stats_src and "SCALE_LABELS" in stats_src)
    check("记心情也算「活跃」（否则只用日历的人永远不算活跃）",
          "Mood, Mood.created_at" in stats_src and "union_all" in stats_src)
    # 失物招领 才补进看板：审核队列和「待回复反馈」是同一类事，
    #   漏了它，看板上就唯独缺"有东西等人审"这件事。
    # 三档（待审 / 板上在找 / 已解决）必须能相加，饼心才敢写总数。
    check("心情文字也计数（moods.notes，不和打卡混在一起）",
          "notes_total" in stats_src and '"notes"' in stats_src)
    check("失物招领进看板（lostfound 组，三档能相加）",
          '"lostfound"' in stats_src and "lf_pending" in stats_src
          and '"onBoard"' in stats_src and "lf_approved_closed" in stats_src)

    admin_html = (ROOT / "frontend" / "admin-data.html").read_text(encoding="utf-8")
    admin_js = (ROOT / "frontend" / "js" / "admin-data.js").read_text(encoding="utf-8")
    # 先剥 HTML 注释：注释里会解释「满分 12」这件事，直接查会误判
    admin_visible = re.sub(r"<!--[\s\S]*?-->", "", admin_html)
    check("大屏标题不再写死「满分 12」", "满分 12" not in admin_visible)
    check("大屏有「测评类型分布」图", 'id="ch-scales"' in admin_html)
    # 「心情打卡」是日历上点过的表情；「心情记录」是文字（mood_notes）
    check("KPI 里有「心情打卡」", '"心情打卡"' in admin_js)
    check("情绪图纵轴跟 maxScore 走", "Number(e.maxScore) || 27" in admin_js)
    check("测评类型分布画成横条（量表名是长中文）", "function drawScales" in admin_js)
    check("大屏有「失物招领状态」图卡", 'id="ch-lost"' in admin_html)
    check("KPI 里有「失物招领」", '"失物招领"' in admin_js and "function drawLost" in admin_js)

    db.close()
    try:
        _TMP_DB.unlink()
    except OSError:
        pass

    print()
    print(f"结论：{passed} 通过，{len(failed)} 失败")
    if failed:
        for f in failed:
            print("  失败：", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
