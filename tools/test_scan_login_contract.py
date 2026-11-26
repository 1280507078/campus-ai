#!/usr/bin/env python3
"""「扫码登录能用」+「起点兜底不卡死」这条链的静态守卫测试。

## 为什么要单独立一个测试

（一）扫码登录这条链是**四个文件一起**成立的，任何一个被改回旧写法都会悄悄退化：

    start-windows.bat / 启动工具/start.bat   电脑浏览器开 127.0.0.1
            ↓
    backend/main.py 的 /api/system/lan-ip    告诉前端本机局域网 IP
            ↓
    frontend/js/login.js 的 scanHostPrefix   把局域网 IP 写进二维码（手机才扫得通）
            ↓
    frontend/js/nav.js                       起点留空时先试「我的位置」，拿不到才回落图书馆

.bat 那一环由 tools/test_launcher_url.py 覆盖（只读文本，Linux/CI 上也能跑）。
本文件覆盖**其余三环**，全部是纯文本断言，无需浏览器、无需联网。

（二）★ 定位这条链的守卫**换过三次口径**，别按老的看。
    按需求把「我的位置」整个删掉（定位不准），当时这里是
    一组「标识符必须不存在」的负向守卫。2026-10-19 用户又要求做回来，
    而且要「像正常导航那样，走过的线变灰、看得出自己走在路线哪儿」；
    10-21 地图页回退竞赛版时又短暂下线，同日恢复。现在是**正向契约**：
    定位必须在，但要守几条口径（持续跟踪 + 坐标自检 + 丢精度差的点 +
    不安全上下文说实话 + 里程单调 + 清路线要停跟踪）。
    唯一保留的负向守卫是**自签 https 通道**——线上是 https 域名，
    那套「证书按 IP 签、换 WiFi 重签」的基建是真的不需要了。

用法：
    python tools/test_scan_login_contract.py
"""
from __future__ import annotations

import pathlib

BASE = pathlib.Path(__file__).resolve().parent.parent
MAIN_PY = BASE / "backend" / "main.py"
LOGIN_JS = BASE / "frontend" / "js" / "login.js"
NAV_JS = BASE / "frontend" / "js" / "nav.js"
NAV_HTML = BASE / "frontend" / "nav.html"
GRAPH_JS = BASE / "frontend" / "js" / "campus-graph.js"
STYLE_CSS = BASE / "frontend" / "css" / "style.css"

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"  {'[PASS]' if ok else '[FAIL]'} {name}{'  ' + detail if detail else ''}")


def read(p: pathlib.Path) -> str:
    return p.read_text(encoding="utf-8", errors="replace")


print("=" * 62)
print("  扫码登录 + 起点兜底 契约 · 静态守卫测试")
print("=" * 62)

main_py = read(MAIN_PY)
login_js = read(LOGIN_JS)
nav_js = read(NAV_JS)
nav_html = read(NAV_HTML)
_walk_src = read(BASE / "frontend" / "js" / "walk-nav.js")
style_css = read(STYLE_CSS)

# ── 后端：必须提供局域网 IP 接口，且要排除虚拟网卡 ────────────────
print("\n-- 后端 /api/system/lan-ip --")
check("接口已注册", '"/api/system/lan-ip"' in main_py)
check("返回 ip 与 port 两个字段", '"ip": _lan_ip()' in main_py and '"port": _api_port()' in main_py)
check(
    "排除虚拟网卡 / 回环 / APIPA（否则会把手机连不上的地址给前端）",
    all(s in main_py for s in ("192.168.56.", "127.", "169.254.")),
)
check("接口不需要登录（登录页还没登录就要用它）", "Depends" not in main_py.split('"/api/system/lan-ip"')[1][:260])

# ── login.js：二维码要能换成局域网 IP ────────────────────────────
print("\n-- login.js 的二维码兜底 --")
check("会向后端要局域网 IP", "/system/lan-ip" in login_js)
check("区分回环与本机地址", "isLoopbackHost" in login_js)
check(
    "回环时才替换（已在局域网地址上打开就不要画蛇添足）",
    "if (!isLoopbackHost(location.hostname)) return" in login_js,
)
check("端口跟随当前页面（前端单独跑 5500 时也要对）", "location.port ||" in login_js)
check("拿不到局域网 IP 时有提示，不显示一个扫不动的码", "没有检测到局域网 IP" in login_js)
check(
    "scanUrl 仍按当前页面目录拼（不能写死 /app/）",
    "location.pathname.replace" in login_js,
)

# ── nav.js：起点留空不报错卡死 ───────────────────────────────────
print("\n-- nav.js 的起点兜底 --")
check("默认出发点函数在", "function defaultOrigin()" in nav_js)
# 起点留空 = **先试「我的位置」，拿不到才回落到图书馆**（定的口径，
#   10-21 恢复实时行走时一起回来）。不管走哪条，**结果都必须写回输入框** ——
#   否则起点框空着、指引里却写「从图书馆出发」，用户会以为导航算错了。
check("★ 起点留空先试「我的位置」", "const me = await locateOnce();" in nav_js)
check(
    "★ 定位结果写回起点框", 'originEl.value = "我的位置";' in nav_js,
)
# 口径在 改成「**不自动**回落」：起点留空的语义就是"从我的位置出发"，
#   悄悄换成图书馆再写回框里，用户会以为定位成功了（线上被当成算错路线）。
#   现在定位失败只露出一个**显式**的「改用图书馆出发」，点了才写回。
check(
    "★ 定位失败不偷偷换起点，而是露出「改用图书馆出发」",
    "showOriginFallback(me.reason)" in nav_js,
)
check(
    "★ 点了「改用图书馆出发」才把起点写回输入框",
    "function useDefaultOrigin()" in nav_js and "el.value = fb.name;" in nav_js,
)
# 写回框里的「我的位置」不是点位：第二次点「开始导航」时必须仍按留空走定位。
#   漏了这条，改个终点再走就会报「起点识别不了」—— 换终点重走是高频操作。
check(
    "★★ 「我的位置」写回后仍按留空解析（不能进点位查表）",
    "我的位置|当前位置|我" in nav_js and "originRaw" in nav_js,
)
# 取点前必须先停旧跟踪：两个 watchPosition 并发时，部分内核只喂第一个订阅，
#   第二次点「开始导航」会白等到超时、然后悄悄回落到图书馆（起点被换掉）。
check(
    "★★ 留空取点前先停旧跟踪（避免两个 watch 打架）",
    "if (walkState) stopWalk(true);" in nav_js,
)
# ── 实时行走──────────────
# 这一节是**正向契约**：定位必须在，但必须守住几条口径。
# 唯一保留的负向守卫是**自签 https 通道**（见本节上方 / 本文件末尾）。
print("\n-- 实时行走：定位在，但要守口径 --")

check("nav.html 引入 walk-nav.js", 'src="js/walk-nav.js' in nav_html)
check(
    "★ walk-nav.js 必须在 nav.js **之前**加载",
    'js/walk-nav.js' in nav_html
    and nav_html.index("js/walk-nav.js") < nav_html.index("js/nav.js"),
)
check("★ 持续跟踪（watchPosition）而不是只取一次点", "watchPosition(" in nav_js)
# 「定位到我」不再用 getCurrentPosition 抽一帧就完事 ——
#   单帧在网络定位下等于抽签（这一帧偏 80 米、下一帧偏 600 米）。
#   现在走 locateSamples：用 watchPosition 连采几帧再取中位。
check(
    "★ 单次定位（「定位到我」）改走多点采样，不再抽单帧",
    "function locateMe(" in nav_js and "locateSamples(" in nav_js
    and "getCurrentPosition(" not in nav_js,
)
check(
    "★★ 采样收敛用中位数（平均值会被离群点拽走）",
    "function walkMedianFix(" in _walk_src and "walkMedianFix(" in nav_js,
)
check(
    "★★ 跳变剔除 + 平滑（站着不动却跳 200 米要丢掉）",
    "function walkSmooth(" in _walk_src and "walkSmooth(" in nav_js,
)
check(
    "★ 定位源要分级（卫星 / 混合 / 网络，让用户知道为什么会飘）",
    "function walkFixKind(" in _walk_src and "walkFixKind(" in nav_js,
)
check(
    "★★ 手动校正：地图点一下 = 我在这儿（算法只能猜，人点一定对）",
    "function togglePickMe(" in nav_js and "function applyManualFix(" in nav_js
    and "data-pickme" in nav_html and "walk-picking" in nav_js,
)
check(
    "★ 地址佐证只写文案，不推翻几何判定",
    "function probeAddress(" in nav_js and "function walkJudgeByAddress(" in _walk_src
    and "walkJudgeByAddress(result)" in nav_js,
)
check(
    "★ 无路线时按「离最近点位」裁决坐标系（bbox 有余量，判不出来）",
    "function walkPickCoordByPlaces(" in _walk_src and "walkPickCoordByPlaces(" in nav_js,
)
check(
    "★★★ 吸附半径是「误差圈」口径，且有 120 米硬上限（walkFixRadius）",
    "function walkFixRadius(" in _walk_src
    and "WALK_PLACE_MAX_M = 120" in _walk_src
    and "walkFixPlace(" in nav_js and "walkFixPlace(" in _walk_src
    # 旧的主观判断公式必须消失：它是"箭头贴到 190 米外商德楼"的那条路
    and "Math.max(50, Math.min(400, Number(acc) * 0.9))" not in nav_js,
)
check(
    "★★ 自动吸附：离得近就贴上，不再要求精度 >= 60 才动",
    "meDisplayFix(" in nav_js and "if (!(Number(acc) >= 60)) return { pos, snap: null };" not in nav_js,
)
check(
    "★★ 自动定位：进页面自己跑一次（不用点按钮）",
    "function maybeAutoLocate(" in nav_js and "maybeAutoLocate();" in nav_js
    and "locateMe({ auto: true })" in nav_js,
)
check(
    "★ 自动定位能被关掉并记住（拒绝过权限就不再自动问）",
    "AUTO_LOCATE_KEY" in nav_js and "nav.autoLocate" in nav_js
    and "got.code === 1" in nav_js and "setAutoLocate(false)" in nav_js,
)
check(
    "★ 自动定位开关有 UI（勾选框 + label[for]）",
    'id="auto-locate"' in nav_html and 'for="auto-locate"' in nav_html,
)
# 第五修（用户：「定位到商德楼了，我在学生宿舍」）：
#   显示位置与路线起点必须是**两条口径**，混在一起就会把人搬到别的楼。
check(
    "★★★ 显示位置与路线起点分开（裁决抽成 pickCoordAdjudge）",
    "function pickCoordAdjudge(" in nav_js
    and "function pickCoordNoRoute(" in nav_js
    and "const fx0 = meDisplayFix(" in nav_js
    # 反例：把宽口径结果直接喂给显示 —— 那个 bug 的根
    and "meDisplayFix(pick.pos" not in nav_js
    and "meDisplayFix(pk.pos" not in nav_js,
)
check(
    "★★★ 不可信时**不报楼名**（sure=false 单独一支文案）",
    "sure === false" in nav_js and "定位不准" in nav_js
    and "没贴到某栋楼" in nav_js,
)
check(
    "★★ 记住位置：标过一次就沿用（localStorage: nav.mySpot）",
    "MY_SPOT_KEY" in nav_js and "nav.mySpot" in nav_js
    and "function loadMySpot(" in nav_js and "function saveMySpot(" in nav_js
    and "saveMySpot(pos, nm)" in nav_js,
)
check(
    "★★ 「你在哪」快速选楼（定位不准时直接点一栋）",
    'id="where-pick"' in nav_html and 'id="where-pick-list"' in nav_html
    and "function syncWherePick(" in nav_js and "function pickWhere(" in nav_js
    and "walkWhereCandidates(" in _walk_src,
)
check(
    "★★ 备选楼只取地图上真会显示的类型（读 PLACE_TYPES 的 off，不另抄一份）",
    "function wherePickTypes(" in nav_js and "PLACE_TYPES[k].off" in nav_js
    and "types: wherePickTypes()" in nav_js,
)
# ── 第五修：箭头和路线起点必须同一套判据 ──────────────────
# 上一版的 bug：箭头显示「学生公寓」，起点却走 pickCoordNoRoute 的宽吸附
# （吸到南边那排教学楼）→ 路线第一段就是从错的地方算。问句：「那这样导航还准吗」。
check(
    "★★★ 显示位置与路线起点共用 resolveFix（一个判据，不许两套）",
    "function resolveFix(" in nav_js
    and "const r = resolveFix(adj.pos, acc" in nav_js        # settleFix 里
    and "const r = resolveFix(adj.pos, got.acc" in nav_js,   # locateOnce 里
)
check(
    "★★★ 起点只有三种来源，且各有各的说法（place / spot / guess）",
    'source === "spot"' in nav_js and 'source === "guess"' in nav_js
    and "按你上次标的" in nav_js and "没敢替你选楼" in nav_js,
)
check(
    "★★ 没有可信起点时才退回宽吸附，而且带 guess 标记",
    'if (source === "raw")' in nav_js and 'source = "guess";' in nav_js,
)
check(
    "★★ 行走中烂帧不算进度 / 不判偏航（三样一起判，别误伤操场）",
    "!_fix.sure && Number(acc) >= 60 && pr.offM > 150" in nav_js
    and "进度先按起点算" in nav_js,
)
check(
    "★★ 路线入口先验 [lng, lat]（传 undefined 不许静默落到高德再炸）",
    "const okPt = (p) => Array.isArray(p)" in nav_js
    and "起点或终点没算出来（内部错误）" in nav_js,
)
check(
    "★★ 指南针：deviceorientationabsolute + walkCompassHeading + walkHeadingFuse 三件套",
    'addEventListener("deviceorientationabsolute"' in nav_js
    and "function walkCompassHeading(" in _walk_src
    and "function walkHeadingFuse(" in _walk_src
    and "walkHeadingFuse(" in nav_js,
)
check(
    "★★ 非 absolute 的 alpha 不许当指南针（那是相对开机方向的）",
    "ev.absolute === true" in _walk_src,
)
check(
    "★★ 行走时贴路线（地图匹配）：容忍半径 walkMatchM，离线远了不贴",
    "function walkMatchM(" in _walk_src and "function walkMatchRoute(" in _walk_src
    and "pr.offM <= walkMatchM(acc)" in nav_js,
)
check(
    "★★ 静止冻结：速度 + 位移两个证据（walkHoldStill 接在 onWalkFix）",
    "function walkHoldStill(" in _walk_src
    and "walkHoldStill(walkState.lastFixPos, fixPos, p.coords.speed)" in nav_js,
)
check(
    "★★ 采样收敛早停（walkConverged 接在 locateSamples，不必等满 6 秒）",
    "function walkConverged(" in _walk_src and "walkConverged(fixes)" in nav_js,
)
check(
    "★★★ 人标过的位置优先于算法吸附（人在宿舍被贴到食堂那次："
    "宿舍和食堂同在 120 米误差圈里，算法掷硬币猜了食堂）",
    "const trustM = Math.min(250" in nav_js
    and 'source: "spot"' in nav_js,
)
check(
    "★★ 歧义检测：圈里不止一栋楼 / 精度差 >= 60 米 → guessy，"
    "文案说「大概在…附近」并把「你在哪」摆出来",
    "inCircle" in _walk_src and "guessy" in nav_js
    and "大概在「" in nav_js and "贴错了？点你在哪：" in nav_js
    and 'id="where-pick-t"' in nav_html,
)
check(
    "★★ 手机版式：按钮排允许换行、地图 52vh 封顶、筛选横滑",
    ".map-actions { flex-wrap: wrap" in style_css
    and "min(52vh, 340px)" in style_css
    and "flex-wrap: nowrap; overflow-x: auto" in style_css
    and 'class="row map-actions"' in nav_html,
)
check(
    "★★★ toast 跟着实际显示走：usedSpot 分支必须排在 fx0.snap 之前"
    "（用户在宿舍时 toast 报「已贴到西区餐厅」就是顺序反了）",
    (lambda tail: tail.find("} else if (r.usedSpot) {") == 0
        and 0 < tail.find("else if (r.fx0.snap && r.guessy)")
        < tail.find("else if (r.fx0.snap) {"))(
        nav_js[nav_js.find("} else if (r.usedSpot) {"):])
    if "} else if (r.usedSpot) {" in nav_js else False,
)
check(
    "★★ 地图底图跟主题：data-theme=dark 时 amap dark 底图 + MutationObserver 跟随切换",
    "function mapStyleForTheme(" in nav_js
    and '"amap://styles/dark"' in nav_js
    and 'attributeFilter: ["data-theme"]' in nav_js
    and "map.setMapStyle(" in nav_js,
)
check(
    "★★ 主页三卡边框用令牌 --glass-line（写死近白色会在黑夜下顶一圈亮边）",
    "border: 1px solid var(--glass-line);" in style_css
    and ".stat {\n" in style_css
    and "rgba(231, 234, 243, .9)" not in style_css.split(".stat {")[1].split("}")[0],
)
check(
    "★★ 课表手机端 max-height 有 vh 兜底（老内核不认 dvh，整条丢弃后 "
    "wrap 失去高度上限，sticky 没有行程 → 星期行跟着滚走）",
    "max-height: calc(100vh - var(--topbar-h, 92px) - 90px);\n"
    "    max-height: calc(100dvh - var(--topbar-h, 92px) - 90px);" in style_css,
)
check(
    "★★ 起点来源要**跟路线一起说**（originNote 拼进路线 toast，不然被顶掉）",
    "let originNote = \"\"" in nav_js and "originNote });" in nav_js
    and '${labels.originNote ? `；${labels.originNote}` : ""}' in nav_js,
)
check(
    "★ 精度差的点直接丢（精度门槛）",
    "walkFixUsable" in nav_js and "WALK_FIX_BAD_M" in _walk_src,
)
check(
    "★ 不安全上下文要说实话（内网 http 拿不到定位就说清楚）",
    "window.isSecureContext === false" in nav_js
    and "安全上下文" in nav_js and "function locateSupport(" in nav_js,
)
check(
    "★ 坐标系自检走「两个候选谁离路线近用谁」（不猜 UA）",
    "walkPickCoord" in nav_js and "walkLockOf" in nav_js and "userAgent" not in nav_js,
)
check(
    "★★ 网络定位飘出校园时吸附到最近校园点位",
    "walkSnapToCampus" in nav_js and "pickCoordNoRoute" in nav_js,
)
check(
    "★★ 已走里程单调（GPS 抖一下灰线不往回缩）",
    "walkKeepForward" in nav_js,
)
check(
    "★ 精度圈必须显式 map.add（只传 map 选项静默不画）",
    "map.add(meCircle);" in nav_js,
)
check(
    "★ 箭头旋转只加内层 .walk-me-arrow（不碰高德的定位层）",
    "walk-me-arrow" in nav_js and "walk-me-arrow" in style_css,
)
check(
    "★ 偏航提示有定时器复查（定位稀疏时也要弹）",
    "walkRecheckOff" in nav_js and "walkOffTimer" in nav_js,
)
check(
    "★ 面板元素齐（状态 / 进度条 / 已走剩余 / 偏航条）",
    all(f'id="{i}"' in nav_html
        for i in ("walk-panel", "walk-state", "walk-fill", "walk-walked",
                  "walk-remain", "walk-warn")),
)
check("路线画完自动进入跟踪", "startWalk(route.points, labels);" in nav_js)
check("清路线要停跟踪（别留后台 watchPosition）", "stopWalk(true);" in nav_js)
# 负向：自签 https 那条基建不能回来（线上是 https 域名，不需要它）
check(
    "★ 自签 https 通道仍然不许回来",
    "https_port" not in nav_js and "make_cert" not in nav_js
    and "AMap.Geolocation" not in nav_js,
)

# ── 登录页「右上角贴纸 + 翻面」与构建号解析──
LOGIN_HTML = BASE / "frontend" / "login.html"
login_html = LOGIN_HTML.read_text(encoding="utf-8")
check(
    "★ 登录页右上角是贴纸入口（#tab-scan 仍在，扫码测试靠它进扫码面）",
    'id="tab-scan"' in login_html and "auth-corner" in login_html
    and "auth-tabs" not in login_html,
)
check(
    "★ 贴纸在卡片外面（卡里 overflow:hidden 会把贴纸裁掉半个）",
    'class="auth-wrap"' in login_html
    and login_html.index('class="auth-wrap"') < login_html.index('class="auth-card"'),
)
check(
    "★ 翻面不是换页签：login.js 有 flipCard 与 86°（90° 会闪成一条线）",
    "function flipCard" in login_js and "* 86" in login_js,
)
check(
    "★ 桌面双栏 + 手机单栏：两栏都靠 CSS 的 .is-scan 控制，JS 不写 inline display",
    ".auth-wrap:not(.is-scan) .auth-col-form" in style_css
    and ".auth-wrap.is-scan .auth-col-qr" in style_css
    and "pane-pwd').style.display" not in login_js,
)
# 前端构建号解析必须是 1~2 个字母：z 之后是 aa/ab…，只抓一个字母会把
#   `-ag` 截成 `-a`，于是每个双字母版本都会在登录页弹一条红色的
#   「页面版本对不上」。这条守的是那个问题，不是格式洁癖。
check(
    "★ 登录页解析构建号用 [a-z]{1,2}（单字母会把 ag 截成 a，误报版本不一致）",
    "[a-z]{1,2}" in login_js and "[a-z])/.exec" not in login_js,
)

# ── 汇总（这一段原先接在文件末尾，删定位那节时被一起切掉了，补回来）──
print()
print("=" * 62)
bad = [r for r in results if not r[1]]
print(f"  结论: {len(results) - len(bad)} 通过 / {len(bad)} 失败")
for name, _, detail in bad:
    print(f"    失败: {name}  {detail}")
print("=" * 62)
