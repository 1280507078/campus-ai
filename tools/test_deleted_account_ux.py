#!/usr/bin/env python3
"""注销 / 登录失效的「结果呈现」+ 首次引导的契约测试。

跑法：python tools/test_deleted_account_ux.py

## 为什么需要这组测试

注销本身已经删干净了（见 test_account_purge_fuzz.py），但**用户看不到结果**：

  · 账号被注销后再打开数据大屏，只看到「取数失败，一会儿自动重试」；
  · 被踢回登录页时只有一句一闪而过的 toast「登录状态已过期」；
  · 用户在账号页点完注销，界面直接跳到登录页，不知道到底删了什么。

本测试把「两种 401 必须分开说」「注销要有结果页」「数据大屏要停在原地解释」
以及首次引导的触发条件与红线（不许往顶栏塞第 5 个入口）逐条钉住。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"

_passed = 0
_failed = 0


def check(title: str, cond: bool, detail: str = "") -> None:
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  [PASS] {title}" + (f"  {detail}" if detail else ""))
    else:
        _failed += 1
        print(f"  [FAIL] {title}  {detail}")


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
print("\n① 后端：注销与登录过期必须可区分")
# ---------------------------------------------------------------------------
auth_py = read(BACKEND / "routers" / "auth.py")
check("用户行不存在时带 X-Auth-Reason", "X-Auth-Reason" in auth_py)
check("原因是机器可读的 account_deleted", "account_deleted" in auth_py)
check("detail 明说「账号已注销」", "账号已注销" in auth_py)
check("注销接口回传各表删除行数", '"deleted": report["deleted"]' in auth_py)
check("注销接口回传向量条数", '"vectors": int(vec_points or 0)' in auth_py)
check("最后一个管理员拒绝注销（403）",
      "管理员账号不能注销" in auth_py and "others == 0" in auth_py)
check("拒绝时给出替代做法（退出登录 / 换 ADMIN_USERNAME）",
      "ADMIN_USERNAME" in auth_py and "退出登录" in auth_py)

# ---------------------------------------------------------------------------
print("\n② 前端 api()：按原因分流，页面可自行呈现")
# ---------------------------------------------------------------------------
js = read(FRONTEND / "js" / "common.js")
check("读取响应头 X-Auth-Reason", 'res.headers.get("X-Auth-Reason")' in js)
check("写入 login_kind（登录页据此选文案）", 'setItem("login_kind"' in js)
check("注销文案点明数据已删除", "数据已全部删除" in js)
check("提供 soft401：不强制跳转", "soft401" in js)
check("soft401 抛出带 reason 的错误", ".reason = reason" in js)
# 有回跳机制的树：注销时不能回跳（那一页已经不存在了）；没有该机制的树天然满足
check("注销后不再回跳（那一页已不存在）",
      "if (!deleted) rememberReturnPath();" in js or "rememberReturnPath" not in js)

# ---------------------------------------------------------------------------
print("\n③ 登录页：常驻说明，不是一闪而过的 toast")
# ---------------------------------------------------------------------------
login_html = read(FRONTEND / "login.html")
check("有 auth-notice 容器", 'id="auth-notice"' in login_html)
login_js = read(FRONTEND / "js" / "login.js")
check("注销用 is-deleted 样式", "is-deleted" in login_js)
check("说明文字经 escapeHtml 插入", "escapeHtml(msg)" in login_js)
check("注销后清空残留用户名", 'getElementById("login-username")' in login_js)
check("读完即清（刷新不再提示）",
      'removeItem("login_msg")' in login_js and 'removeItem("login_kind")' in login_js)

# ---------------------------------------------------------------------------
print("\n④ 账号页：注销后给出结果页")
# ---------------------------------------------------------------------------
acc_html = read(FRONTEND / "account.html")
check("有「重新观看引导」入口", 'id="btn-replay-guide"' in acc_html)
# 「我的」页是设置行：引导入口是那一行按钮本身，不是一张卡
check("引导入口在页面里（btn-replay-guide 那一行）",
      'id="btn-replay-guide"' in acc_html)
acc_js = read(FRONTEND / "js" / "account.js")
check("注销成功后进入结果页", "showAccountPurge()" in acc_js)
check("结果页先给「正在清理」态（不是等接口回来才出现）",
      "正在清理账号数据" in acc_js and "is-busy" in acc_js)
check("结果页说明服务器数据已删除", "数据已全部删除" in acc_js)
check("结果页提到本机缓存也清了", "本机缓存" in acc_js)
check("类别由服务端报告决定（不写死一份清单）",
      "report.deleted" in acc_js and "report.vectors" in acc_js)
check("逐条打勾（pending → done）", "is-pending" in acc_js and "is-done" in acc_js)
check("有数据写条数、没数据写「无数据」", "r.n > 0" in acc_js and "无数据" in acc_js)
check("清理失败要说清「账号还在」",
      "注销未完成" in acc_js and "账号还没有注销" in acc_js)
check("清理中有「已用时」计时（不是静止的转圈）",
      "acc-done-elapsed" in acc_js and "elapsed += 1" in acc_js)
check("管理员看不到注销按钮", 'delBtn.style.display = isAdmin ? "none" : ""' in acc_js)
check("管理员看到「不能注销」的说明", 'id="danger-admin-note"' in acc_html)
check("说明里给出替代做法",
      "ADMIN_USERNAME" in acc_html and ("退出登录" in acc_html or "退出" in acc_html))
check("结果页倒计时是活的（setInterval，不是静态文案）",
      "setInterval(" in acc_js and "left -= 1" in acc_js)
check("倒计时数字有独立节点（3 → 2 → 1）", "acc-done-count" in acc_js)
check("每秒重播一次放大动画", "void countEl.offsetWidth" in acc_js)
check("可以「先不返回」停表", "acc-done-hold" in acc_js and "clearInterval(timer)" in acc_js)
check("归零后真的跳登录页", 'location.href = "login.html";' in acc_js)
check("管理员保留引导卡、只看不到反馈卡", 'const fbCard = el("card-feedback");' in acc_js)

# ---------------------------------------------------------------------------
print("\n④-b 删除范围要报全：失物招领、照片、以及以后新增的表")
# ---------------------------------------------------------------------------
check("★ 结果页列了失物招领（启事 + 认领申请）",
      '"lost_items", "lost_claims"' in acc_js)
check("★ 结果页列了邮箱验证码（里面有绑定的邮箱地址）",
      '"email_codes"' in acc_js)
check("★ 照片单独一行、单位是「张」", 'label: "失物招领照片"' in acc_js and 'unit: "张"' in acc_js)
check("★ 照片没删掉时要说明（不能一律显示已删干净）",
      "没删掉" in acc_js and "report.images" in acc_js)
check("★ 报告里有未列出的表 → 落到「其他账号数据」（新表不会被悄悄删）",
      'label: "其他账号数据"' in acc_js and "known.has(t)" in acc_js)
check("★ 注销前的清单只留条数（with_content=False）",
      "with_content=False" in auth_py)
check("★ 导出模块支持去正文（_strip_content）",
      "_strip_content" in read(BACKEND / "services" / "data_export.py"))
check("★ 注销接口回传图片清理结果", '"images": report.get("images")' in auth_py)
check("★ 重复注销（响应丢了再点一次）不显示「未完成」",
      'err.reason === "deleted"' in acc_js and "already: true" in acc_js)
check("★ 本机离线队列按账号清（换人登录不重放上一个人的操作）",
      "oqPurgeUser(" in read(FRONTEND / "js" / "common.js"))

# ---------------------------------------------------------------------------
print("\n⑤ 数据大屏：账号被删 / 登录失效要给结论")
# ---------------------------------------------------------------------------
adm_html = read(FRONTEND / "admin-data.html")
check("有会话失效横幅", 'id="ad-auth-lost"' in adm_html)
check("无权限卡有标题位（文案可换）", 'id="ad-denied-title"' in adm_html)
check("无权限卡有「重新登录」", 'id="ad-denied-login"' in adm_html)
adm_js = read(FRONTEND / "js" / "admin-data.js")
check("权限闸门用 soft401", 'api("/auth/me", { soft401: true })' in adm_js)
check("统计取数也用 soft401", 'api("/admin/stats", { soft401: true })' in adm_js)
check("有统一的失效出口 showAuthLost", "function showAuthLost" in adm_js)
check("失效后停止轮询（不再空转 401）", "stopRealtime();" in adm_js)
check("区分注销与过期", 'err.reason === "deleted"' in adm_js)
check("被降权（403）也停止轮询", "err.status === 403" in adm_js)
check("失效横幅会带「重新登录」按钮", "ad-auth-lost" in adm_js)

# ---------------------------------------------------------------------------
print("\n⑥ 首次引导：触发条件与可访问性")
# ---------------------------------------------------------------------------
check("有 GUIDE_KEY（每账号一次）", "GUIDE_KEY" in js)
check("有 FRESH_LOGIN_KEY（只拦刚登录那一屏）", "FRESH_LOGIN_KEY" in js)
check("有 markFreshLogin", "function markFreshLogin" in js)
check("登录 / 注册 / 扫码三处都触发", login_js.count("markFreshLogin()") >= 3,
      str(login_js.count("markFreshLogin()")))
check("管理员走管理端自己的步骤（不是整段跳过）",
      'nav a[href="admin-data.html"]' in js and "if (me && me.is_admin) return;" not in js)
check("有备选选择器（内页指顶栏）", "s.alt" in js)
check("找不到目标就整步跳过", "filter(Boolean)" in js)
check("目标在视口外先滚进来", "scrollIntoView" in js)
check("焦点陷阱：Tab 不跑出气泡", 'e.key === "Tab"' in js and "document.activeElement === last" in js)
check("背景设为 inert", "inert = true" in js)
check("Esc 可关闭", 'e.key === "Escape"' in js)
check("重看入口真的调用 showGuide", "showGuide()" in acc_js)
check("未登录不弹", "if (!getToken()) return;" in js)
check("已看标记不随换号清理", 'startsWith("guide' not in js)

# ---------------------------------------------------------------------------
print("\n⑥b 首次引导：目标识别（指到当前页的真实控件）")
# ---------------------------------------------------------------------------
check("有页内锚点表 GUIDE_ANCHORS", "const GUIDE_ANCHORS" in js)
check("页面标识表 GUIDE_PAGES", "const GUIDE_PAGES" in js)
check("三级查找：页内锚点 → 功能卡 → 顶栏",
      "own[s.key]" in js and "s.sel" in js and "s.alt" in js)
check("只认看得见的元素（display / visibility / 零尺寸）",
      "function guideVisible" in js and "visibility" in js and "r.width > 2" in js)
check("同一步不指重复元素", "used.has(n)" in js and "used.add(node)" in js)
check("步骤总数按解析结果算（不写死 5）",
      "${steps.length}" in js and "steps.map((_, i)" in js)
check("没有目标时不画遮罩", "if (!steps.length) return false;" in js)
check("「刚登录」标记等画出来才消费",
      "if (!showGuide(active))" in js and
      js.index("removeItem(FRESH_LOGIN_KEY)") > js.index("function maybeShowGuide"))
check("目标晚出现会重试", "GUIDE_TRIES = [320, 900, 1800, 3200, 5000]" in js)
check("页面重刷顶栏会清掉旧定时器", "clearGuideTimers()" in js)
check("课表页导入按钮带引导锚点",
      'data-guide="timetable-import"' in read(FRONTEND / "planner.html"))
# 锚点选择器必须真的存在于对应页面：写错 id 时页面上没人能发现，只会静默退到顶栏
anchor_pages = {
    "#reminder-card": "reminder.html",
    "#plan-msg": "plan.html",
    "#todo-form": "todo.html",
    "#mood-cta": "emotion-trend.html",
    "#msg": "emotion-chat.html",
    "#scale-groups": "emotion-quiz.html",
    "#dest": "nav.html",
    "#canteen-view": "canteen.html",
}
for sel, page_file in anchor_pages.items():
    check(f"锚点 {sel} 存在于 {page_file}",
          f'id="{sel.lstrip("#")}"' in read(FRONTEND / page_file), page_file)

# ---------------------------------------------------------------------------
print("\n⑦ 红线：引导不往顶栏塞入口")
# ---------------------------------------------------------------------------
nav = js[js.index("const NAV_USER"):js.index("const NAV_ADMIN")]
check("用户顶栏仍是 4 项", nav.count("<a href=") == 4, str(nav.count("<a href=")))
check("引导代码不出现在顶栏模板里", "guide" not in nav.lower())

# ---------------------------------------------------------------------------
print("\n⑧ 样式：结果页 / 横幅 / 引导都在")
# ---------------------------------------------------------------------------
css = read(FRONTEND / "css" / "style.css")
for sel, name in ((".guide-pop", "引导气泡"), (".guide-spot", "聚光灯"),
                  (".acc-done", "注销结果页"), (".auth-notice", "登录说明条"),
                  (".adm-auth-lost", "数据大屏失效横幅")):
    check(f"{name}样式存在", sel in css)
check("尊重「减少动效」偏好", "prefers-reduced-motion" in css)
check("倒计时数字样式存在", ".acc-done-count" in css)
check("逐条打勾样式存在", ".acc-done-mark" in css and ".acc-spin" in css)
check("窄屏给按钮让位（进度点隐藏）", ".guide-dots { display: none; }" in css)

# ---------------------------------------------------------------------------
print("\n⑨ 文案口径（旧名不再出现在界面上）")
# ---------------------------------------------------------------------------
index_html = read(FRONTEND / "index.html")
check("顶栏用「学业规划」", ">学业规划</a>" in js)
check("顶栏不再出现「学习规划」", ">学习规划</a>" not in js)
check("首页功能卡不再用「学业规划助手」", "学业规划助手" not in index_html)
check("引导文案提到学业规划", '"学业规划"' in js)

# ---------------------------------------------------------------------------
print("\n" + "=" * 60)
print(f"  结论: {_passed} 通过 / {_failed} 失败")
print("=" * 60)
sys.exit(1 if _failed else 0)
