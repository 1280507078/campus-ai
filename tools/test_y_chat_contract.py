#!/usr/bin/env python3
"""地图页小Y（js/y-chat.js）的契约测试。

跑法：python tools/test_y_chat_contract.py

## 为什么用静态检查，而不是再起一个浏览器

小Y 的判断全是前端本地的正则 + 白名单调用，跑起来要地图 SDK、定位权限、
语音包三样东西，e2e 在 CI 上是注定不稳的。但**出错的地方很固定**，
都在下面这几条上（每条都有复现）：

1. **只操作地图**：不调 /planner、不发请求；能动的只有
   startNav / clearRoute / locateMe / toggleType / setZoomAndCenter + 两个输入框。
2. **图上没有的点不能算认得**：`findPlace` 查的是 CAMPUS_PLACES（44 个），
   地图只画 POIS（24 个），停车场这类不在图上 —— 必须再核一次 `onMap`。
   犯这个错的表现是「说认识北门停车场，地图上却没有这个点」。
3. **「从这出发」不能被上一轮的起点顶掉**，否则会算出「图书馆 → 图书馆」。
4. **导航失败要把起终点一起还原**：只还原路线摘要，会出现「线还是去餐厅的，
   输入框却写着游泳馆」。
5. **「图书馆几点关门」不是「现在几点」**：时间分支必须整句锚定。
6. **朗读要念得顺**：符号换停顿、℃ 念摄氏度、7-ELEVEn 念「七幺幺」（口语里没人带「便利店」后缀）、
   长回答按句切段（Chrome 对超长 utterance 会中途静音）。
7. **两个开关的键名两边一致**：yVoiceMode / yVoiceOn，account 页写、地图页读。
8. **收起面板不能丢上下文**：只隐藏正文与输入区，DOM 里的对话一条都不能删。

这是**静态契约**，不验证运行时行为；真正跑一遍靠 gtest 里的 e2e。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "frontend/js/y-chat.js"
NAV = ROOT / "frontend/nav.html"
COMMON = ROOT / "frontend/js/common.js"
ACC_HTML = ROOT / "frontend/account.html"
ACC_JS = ROOT / "frontend/js/account.js"

passed = 0
failed = 0


def chk(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"[ OK ] {name}")
    else:
        failed += 1
        print(f"[FAIL] {name}" + (f" —— {detail}" if detail else ""))


def main() -> int:
    for p in (JS, NAV, COMMON, ACC_HTML, ACC_JS):
        if not p.exists():
            print(f"[FAIL] 缺文件：{p}")
            return 1

    js = JS.read_text(encoding="utf-8")
    nav = NAV.read_text(encoding="utf-8")
    common = COMMON.read_text(encoding="utf-8")
    acc_html = ACC_HTML.read_text(encoding="utf-8")
    acc_js = ACC_JS.read_text(encoding="utf-8")

    # ---------- 1. 只操作地图 ----------
    # 只看**字符串字面量**：文件头注释里就写着「不调 /planner/chat」，
    # 直接搜 /planner 会把那句说明也算成调用。
    # 取朗读音频是唯一允许的外部请求：它返回 wav，不调模型、不产生对话内容。
    #   除此之外（问路、清单、报位置）全部在本地算完，一次请求都不发。
    _tts_fetch = js.count('fetch(base + "/tts/speak"')
    # 按词边界数：函数名叫 prefetch 时，字面上的 "fetch(" 也会命中，
    # 数出来是 2 —— 那是名字，不是请求。
    _fetch_calls = len(__import__("re").findall(r"(?<![\w.])fetch\(", js))
    # 课表和待办的数据在 planner-core / todo 的模块作用域里（`let courses`），
    # 面板读不到，只能读一次接口。所以这条从「一个请求都不发」收成**只读不写**：
    # 白名单之外出现任何路径、或带 method 的写调用都算越界。
    # 失物公告板是第三条只读：查「有没有人捡到 X」要看真数据，
    # 只查已审核 + 还在找的拾获启事，不碰发布和认领。
    # 手册速查是第四条：只回片段与出处，不调模型（/planner/chat 仍在禁区）。
    _api_paths = set(__import__("re").findall(r"""api\(\s*["'`](/[^"'`?]+)""", js))
    chk("只读：只调课表/待办/失物/手册四条 GET，没有 /planner/chat，也没有写请求",
        not __import__("re").search(r"""["'`]/planner/chat""", js)
        and not __import__("re").search(r"api\([^)]*method\s*:", js)
        and _api_paths <= {"/planner/timetable", "/todo/list", "/lostfound",
                           "/planner/docs/search"}
        and _fetch_calls == _tts_fetch == 1)
    for fn in ("startNav(", "clearRoute(", "locateMe(", "toggleType(", "setZoomAndCenter("):
        chk(f"白名单操作存在：{fn}", fn in js)

    # ---------- 2. 图上有没有这个点 ----------
    chk("findPlace 的结果要过 onMap 判定（直接信它会承诺图外点位）",
        "onMap(p.name)" in js and "onMap(a.name)" in js)

    # ---------- 3. 起点沿用 ----------
    chk("起点沿用有 fromHere 守卫（「从这出发」不被上一轮顶掉）",
        "opts.fromHere" in js and "fromHere:" in js)
    chk("要去的正好是上一轮起点时不沿用",
        "cur !== toName" in js)
    # 语音助手要能按点选的位置导航：
    #   点完位置只画箭头时，语音里的「我的位置」仍走 GPS，导航起点也仍去定位，
    #   GPS 一失败就回「没能定位」——点选的意义就没了。
    chk("语音的「我的/这里」先看手动点选的位置（manualFix）",
        "manualFixUsable()" in js and "typeof manualFixUsable" in js)
    chk("点过位置后不沿用上一轮起点（否则「去图书馆」从旧起点出发）",
        "!_mf" in js)

    # ---------- 4. 失败还原 ----------
    chk("导航失败会把起点写回输入框", "oEl.value = beforeFrom" in js)
    chk("导航失败会把终点写回输入框", "dEl.value = beforeDest" in js)

    # ---------- 5. 时间 / 日期 ----------
    chk("「几点」必须是整句（否则「图书馆几点关门」被答成现在几点）",
        "(?:现在)?(?:是)?(?:几点了?|现在时间|现在钟点)" in js)
    chk("「几点关门」走开放时间口径，指向手册问答",
        "开放和营业时间" in js)

    # ---------- 6. 朗读 ----------
    for token, why in (("摄氏度", "℃ 要念摄氏度"),
                       ('replace(/7-ELEVEn|7-11|711/gi, "七幺幺")', "7-ELEVEn 念「七幺幺」，不带后缀"),
                       ("chunkText", "长回答按句切段"),
                       ("speakToken", "新朗读要能作废上一次的排队"),
                       ("speechSynthesis.cancel", "要能中途停")):
        chk(f"朗读：{why}", token in js)
    chk("「小Y」念「小歪」（字母 Y 在中文里就是「歪」）",
        r'replace(/小\s*Y/gi, "小歪")' in js)
    chk("报警号码念「幺二零」，不念「一百二十」",
        '"幺二零"' in js and '"幺幺零"' in js)
    chk("号码换读法卡 \\b（1200 米不能被念成幺二零0 米）",
        r'replace(/(打|拨|拨打|叫|电话|急救|报警|火警|匪警)' in js
        and '"幺二零"' in js
        and r'replace(/\b120\b/g' not in js)
    chk("朗读文本去掉只给眼睛看的备注（校内路线）",
        "校内路线" in js and "replace(/[（(]" in js)
    chk("「食堂餐饮」不直接念给用户（内部标签要削后缀）",
        'replace(/餐饮$/, "")' in js)
    chk("圈码①②③④ 念成「第一，」（语音合成会念成圈一或跳过）",
        "charCodeAt(0) - 0x2460" in js and "第\" + [\"一\"" in js)
    chk("「」换成停顿而不是删掉（否则一长串没呼吸）",
        '.replace(/[「」『』]/g, "，")' in js)
    chk("短名字直接去掉引号（别念成「从，图书馆，到」）",
        r'.replace(/「([^「」]{1,10})」/g, "$1")' in js)
    chk("括号插入语换逗号（有的引擎会念「左括号」）",
        '.replace(/[）)]/g, "，")' in js)
    chk("± 念「正负」", 'replace(/±/g, "正负")' in js)
    # 时间段先换「X 点 Y 分」，再让冒号走「换逗号」那条 —— 顺序反了就成了「零九，五五」
    chk("「09:55–10:40」念成「9 点 55 分 到 10 点 40 分」（冒号不能按字面蹦数字）",
        "function clockWords(" in js
        and 'return clockWords(h1, m1) + " 到 " + clockWords(h2, m2);' in js
        and js.index("clockWords(h1, m1)") < js.index('.replace(/[：:]/g, "，")'))
    chk("单个时间也换（「12:30 截止」不能念成「一二，三零」）",
        '.replace(/(\\d{1,2}):(\\d{2})/g, function (m, h, mi) {' in js)
    # 半路降级不能从头念：前半段人已经听过了
    chk("服务端音色中途失败时，从当前这一片接着用本机音色念",
        'const rest = pieces.slice(playIdx).join("");' in js
        and "speakLocal(rest, token, chain);" in js)
    chk("降级时把预取到一半的下一片一起作废（blob 没人播也没人回收）",
        'if (pending) pending.then(function (o) { drop(o.url); }).catch(function () {});' in js)
    chk("预取时就把 <audio> 建好并 preload（句间空档是从这儿省出来的）",
        'a.preload = "auto";' in js and "return { a: a, url: url };" in js)
    chk("「12-03 截止」念成「12 月 3 日」（「-」按字面会念成「杠」）",
        '.replace(/(?<!\\d)(\\d{2})-(\\d{2})(?!\\d)' in js
        and '" 月 " + Number(d) + " 日"' in js)
    chk("「信息楼-402」中间的杠也断开（房号不念「杠」）",
        '.replace(/([\\u4e00-\\u9fa5])-(?=\\d)/g, "$1 ")' in js)
    chk("楼名重复时只说一遍（location 常自带楼名：信息楼 + 信息楼-402）",
        "loc.indexOf(bd) === 0 ? loc" in js)

    # ---------- 6.5 语音输入的现实问题 ----------
    chk("语音识别的词间空格会被清掉（「从 图书馆 到」）",
        "[\\s\\u3000]+" in js)
    chk("同音错字有纠正表（图使馆→图书馆、游泳管→游泳馆）",
        "ASR_FIX" in js and "图使馆" in js and "游泳管" in js)
    chk("纠错只整词替换，不动单字", "for (let i = 0; i < ASR_FIX.length" in js)

    # ---------- 6.6 多轮指代与候选 ----------
    chk("「第二个 / 最后一家」有指代解析", "takeOrdinal" in js)
    chk("指代只认两轮以内", "turn - lastOptTurn > 2" in js)
    chk("候选会渲染成可点胶囊", "pushOptions" in js and "clearOptions" in js)
    chk("起点候选点一下要问「从 X 到 Y」（不能只说 X）",
        'say: "从" + p.name' in js)
    chk("每轮开始清掉旧候选（否则会点到上一轮的）", "pendingOptions = [];" in js)
    chk("首屏给三个例子", '"去东区餐厅", say: "去东区餐厅"' in js)
    css = (ROOT / "frontend/css/style.css").read_text(encoding="utf-8")
    chk("胶囊样式在 CSS 里（含手机端字号）",
        ".y-quick" in css and ".y-q" in css and ".y-q { font-size: 12px" in css)

    # ---------- 6.7 最近 / 附近 ----------
    chk("有「最近/附近」的问答", "nearbyAnswer" in js)
    chk("距离用 haversine 自己算（不编一个步行距离）",
        "metersBetween" in js and "6378137" in js)
    chk("文案写「直线约」，不冒充步行距离",
        "直线约 " in js and "步行约" not in js)
    chk("定位拿不到就如实说，不拿地图中心点冒充",
        "没拿到你的位置，说不出哪个最近" in js)
    chk("定位有第二来源：缓存优先，拿不到再连采",
        "async function myPos" in js and "locateOnce(5000)" in js)
    chk("「从 A 到最近的 B」按距离直接挑，不反问",
        "wantNearest" in js and "b.kind === \"many\" && wantNearest" in js)

    # ---------- 6.8 「我在哪」要答到楼和方向 ----------
    chk("有「我在哪」的问答", "whereAmI" in js and "quickPos" in js)
    chk("方向用八方位算，不写死", "bearingText" in js and "东北|东南" not in js)
    chk("定位精度差时不给方向（±100 米外说方向等于瞎猜）",
        "acc > 100" in js and "方向就不猜了" in js)
    chk("自己就在点上时直说「你就在这儿」", "你就在「" in js)
    chk("「我在哪」与「定位到我」分成两个动作",
        "②.1 定位到我" in js and "想知道自己在哪栋楼旁边" in js)

    # ---------- 6.9 路线能追问细节 ----------
    chk("有「这条路怎么走」的分步讲解", "routeDetail" in js)
    chk("分步讲解读的是页面上真实的指引（#route-steps li）",
        'querySelectorAll("li")' in js and "route-steps" in js)
    chk("分步文本去掉序号、给距离补逗号（不然念成「东区餐厅268 米」）",
        "cloneNode(true)" in js and 'em.textContent = "，"' in js)
    chk("只有一段时不硬凑「一步一步」", "items.length <= 1" in js)
    chk("「这条路线怎么走」必须指着已有的路，别误伤「我现在去食堂怎么走」",
        "aboutThisRoute" in js)

    # ---------- 6.10 再画一次 ----------
    chk("记住上一次导航，支持「再画一次」",
        "lastNav = { from: from, to: toName }" in js
        and "doNavigate(lastNav.from, lastNav.to" in js)
    chk("没画过路线时如实说，不装作有", "还没画过路线" in js)

    # ---------- 6.11 收起看地图 ----------
    chk("面板有收起按钮与距离角标（common.js 注入）",
        'id="y-min"' in common and 'id="y-badge"' in common)
    chk("收起态只藏正文与输入区，对话不销毁",
        ".y-panel.is-min .y-body" in css and ".y-panel.is-min .y-form" in css)
    chk("收起后箭头翻转（方向别让人猜）",
        ".y-panel.is-min .y-min svg" in css)
    chk("画完路线写距离角标", "noteRoute" in js and 'badge.textContent' in js)
    chk("清掉路线时角标一起收", "badge.hidden = true" in js)
    chk("窄屏才自动收起（桌面收起来反而多一步）",
        'matchMedia("(pointer: coarse)")' in js and "setMin(true)" in js)
    chk("Esc 在收起态先展开，再按一次才关", "panel.classList.contains(\"is-min\")" in js)
    chk("收起时点悬浮球先展开（不是直接关掉）",
        'else if (panel.classList.contains("is-min")) setMin(false);' in js)

    # ---------- 6.12 语音细节 ----------
    chk("识别允许停顿后接着说（continuous=true）", "rec.continuous = true" in js)
    chk("静下来自己收尾（continuous 下引擎不会自己停）",
        "armSettle" in js and "if (heard()) stopListen();" in js)
    chk("收尾分两档：有定稿 1.2 秒就走，只有临时结果才多等",
        "const wait = finalText ? 1200 : 2000;" in js)
    chk("已经听到内容就不报「没听到声音」", "if (heard()) { stopListen(); return; }" in js)
    chk("只有临时结果也算听到（引擎不一定给 final）",
        "let interimText" in js and "const heard = function" in js
        and "const q = heard();" in js)
    chk("定稿与临时结果重叠时不重复（同一句的两种状态）",
        "a.indexOf(b) === 0" in js and "b.indexOf(a) === 0" in js)
    chk("关面板等于这句不要了（中止而不是收尾发送）",
        "function abortListen" in js and "abortListen();" in js
        and "rec.abort()" in js)
    chk("话筒按下态告诉读屏（aria-pressed）",
        'aria-pressed="false"' in common and 'setAttribute("aria-pressed"' in js)
    # 收成小窗后 .y-voice-tip 是 display:none，朗读却还在继续 —— 没有这个按钮，
    #   人得先展开再停，边走边听时腾不出手。所以「小窗 + 在说」必须出现一个停。
    chk("小窗朗读时有「停止朗读」按钮（状态条在小窗下是隐藏的）",
        'id="y-stop-speak"' in common and "stopSpeakBtn" in js
        and "stopSpeakBtn.addEventListener" in js)
    chk("停止朗读按钮平时不占位（只有 is-min + is-speaking 才出现）",
        re.search(r"\.y-stop-speak \{[^}]*display: none", css) is not None
        and ".y-panel.is-min.is-speaking .y-stop-speak" in css)
    # 「我的」页那个开关叫「连续对话」，地图页的提示叫「继续听」——
    #   混着说的人不少（「关掉连续听」就是两种叫法的拼接），三种都得认。
    chk("「关掉连续听 / 连续对话」「打开连续听」都认",
        "(?:连着|连续)?听" in js and "连续(?:对话|收听|听)" in js)
    chk("没有语音识别时不教人点话筒（开场白改说「打字问」）",
        'let how = "打字问"' in js and "explainNoVoice()" in js)
    chk("提示类状态条不跳波形（只有在听 / 在说才跳）",
        ".y-panel.is-listening .y-wave i" in css
        and ".y-panel.is-speaking .y-wave i" in css)
    chk("打字即停朗读（想插话不用先找按钮）",
        'input.addEventListener("input"' in js and "is-speaking" in js)
    chk("startNav 抛错有自己的话术，不落成「刚才没处理过来」",
        "地图这会儿没响应" in js)

    # ---------- 6.14 脏输入：零宽 / emoji ----------
    chk("解析前洗掉零宽字符与 emoji（否则切出「😀带我」这种假地名）",
        "NOISE_RE" in js and "cleanQuery(raw)" in js)
    chk("气泡里仍显示原话（只清判断用的副本）", 'push("me", mdLite(q))' in js)

    # ---------- 6.15 定位只写一份 ----------
    chk("「我在哪」与「最近」共用 myPos（避免一处修好另一处仍出错）",
        "async function myPos" in js and js.count("await myPos()") >= 2)

    # ---------- 6.16 清路线要清干净 ----------
    chk("清除路线同时清掉起终点输入框", '["origin", "dest"].forEach' in js and 'el.value = ""' in js)
    chk("「当前路线」以图上的摘要为准，不只看输入框", "!d.trim() || !meta" in js)

    # ---------- 6.17 无障碍 ----------
    chk("面板是 dialog 且带 aria-labelledby",
        'setAttribute("role", "dialog")' in common
        and 'setAttribute("aria-labelledby", "y-title")' in common)
    chk("语音状态条是 role=status（读屏能听到「在听」）",
        'id="y-voice-tip" role="status"' in common and 'aria-live="polite"' in common)
    chk("收起按钮有 aria-expanded", 'id="y-min"' in common and 'aria-expanded="true"' in common)

    # ---------- 6.18 清单与追问 ----------
    chk("「有几个食堂 / 食堂有哪些 / 那食堂呢」有清单口径",
        "const LIST_RE" in js and "function listAnswer" in js)
    chk("清单数字现算，不写死「5 个食堂」",
        "function overviewAnswer" in js and "poiCounts()" in js)
    chk("「学校有什么」给按类型的总览", "图上一共 " in js)
    chk("「换一家」接上一轮清单，只认两轮",
        "function nextOfList" in js and "turn - lastList.turn > 2" in js)
    chk("清单记在 rememberList 里（吃的与类目共用）",
        "function rememberList" in js and js.count("rememberList(") >= 3)
    chk("追问「多远」读图上的摘要，不重新算一遍",
        "function contextAnswer" in js and "return currentRoute();" in js)
    chk("「那图书馆呢」指位置并给一颗「去」的胶囊", "要我带你过去吗" in js)

    # ---------- 6.19 距离 / 参照 / 视野 ----------
    chk("「A 离 B 多远」只报直线距离，不画线",
        "function apartAnswer" in js and "mApart" in js)
    chk("「离」在「从 A 到 B」之前判（问距离别被画成路线）",
        js.index("mApart") < js.index("for (let i = 0; i < PAIR_RES.length"))
    chk("一头是「我」时现定位，拿不到就如实说", "算不出你离" in js)
    chk("「距离图书馆多远」没主语也能当「我」问", '|| "我";' in js)
    chk("距离回答给「画路线」胶囊（直线不等于步行时间）",
        'label: "画路线"' in js and "直线距离；要算上绕路" in js)
    chk("「旁边 / 边上 / 跟前」也算参照点", "旁边|边上|跟前" in js)
    chk("放大 / 缩小 / 全图走地图视野白名单",
        "function zoomBy" in js and "function zoomAll" in js)
    chk("缩放回读 getZoom 再算（手捏过之后不能用记的数）", "map.getZoom()" in js)
    chk("起终点相同时直接说不用走（不然画出 0 米的线）", "这段不用走" in js)

    # ---------- 6.20 天气 ----------
    # 小Y 挂每一页，但 #weather-text 只有地图页有；首页的天气在 .today-wx 上。
    #   只认那个 id 时，在首页问天气会答「没取到」，而屏幕右上角正显示着「多云 17℃」。
    _rw = js.split("function rawWeather()", 1)[-1].split("function weatherInfo()", 1)[0]
    chk("首页天气读 .today-wx（不只认地图页的 #weather-text）",
        "today-wx" in _rw)
    chk("  卡面还没画出来时读 5 分钟缓存兜底", "wxCacheGet" in _rw)
    chk("明天 / 后天读 3 天预报缓存，不拿今天冒充",
        "function forecastFor" in js and "wxCacheGet" in js)
    chk("预报读不到就说读不到", "预报我这会儿没拿到" in js)
    chk("预报按日期对，不按下标猜", "slice(0, 10) === key" in js)
    # 卡面拆不下来时返回 null，绝不带着 temp=null 往下拼「null 度」
    _wi = js.split("function weatherInfo()", 1)[-1].split("/** 明天", 1)[0]
    chk("拆不出温度 → 返回 null（不小Y 念「null 度」）",
        "return null;" in _wi and "temp: null" not in _wi and "isFinite(temp)" in _wi)
    chk("  温度按「数字 + ℃」取，天气词缺一个也能读", "℃/" in _wi)

    # ---------- 6.21 重听 / 忙时说话 ----------
    chk("最后一条回答挂「再念一遍」", "function addReplay" in js and '"y-replay"' in js)
    chk("重听按钮只留一条（新的来了旧的摘掉）",
        "function clearReplay" in js and "clearReplay();" in js)
    chk("「再念一遍」的样式在 CSS 里", ".y-replay" in css)
    chk("正在答话时按话筒有提示，不静默吞掉", "等我说完这句" in js)
    chk("「再说一遍 / 没听清」把上一条回答原样重念",
        "let lastReply" in js and "lastReply ||" in js)

    # ---------- 6.22 方位 / 反向 / 全显 ----------
    chk("「X 在 Y 的哪边」能用八方位算",
        "function sideAnswer" in js and "bearingText(fromPos, toPos)" in js)
    chk("方位一定连距离一起说（只说「在东边」等于没说）",
        '+ dir + "边，直线约 "' in js)
    chk("「我往哪走能到 X」给方向 + 距离",
        "function goAnswer" in js and 'return "朝" + dir + "走' in js)
    chk("方位在「X 在哪」之前判（哪边 ≠ 在哪）",
        js.index("mSide") < js.index("const mw = q.match"))
    chk("「带我去最近的食堂」直接画线（祈使句不是问句）",
        "fromHere: !centerName" in js)
    chk("「全部显示」能恢复筛选（不能掉兜底）",
        js.count('toggleType("__all__")') >= 2)
    chk("「反过来走」交换起终点", "doNavigate(lastNav.to, lastNav.from" in js)
    chk("从定位出发的路线反不了，要说清终点", "反过来得先知道终点" in js)

    # ---------- 6.23 没有的点位不硬指 ----------
    chk("厕所 / 快递 / 医务室有专门话术，不答「没有这个地方」",
        "function notMappedAnswer" in js and "图上没收录厕所" in js)
    chk("这类问题先于「附近」判（否则答成最近的食堂）",
        js.index("const nm = notMappedAnswer(q)") < js.index("const nav = await runMapSkill(q)"))

    # ---------- 6.25 回程 / 报位置 / 收线 ----------
    # 「回去」三种口语表达使用同一条反向分支：不支持的表达将触发兜底处理   # 其中「我要回去」更糟 —— 被 ⑤ 切成地名「去」，答「地图上没有「去」」。
    chk("「回去 / 往回走 / 怎么回去」都走反向那条",
        "原路返回|回去(?:一趟)?|往回走" in js)
    chk("回程许可是可选的（我要 / 想 / 怎么 都能说）",
        "(?:要|想|得|该)?(?:先|就)?(?:怎么|如何)?(?:反过来" in js)
    chk("回程排在单点之前（否则「我要回去」被切成地名）",
        js.index("回去(?:一趟)?") < js.index("// ⑤ 单点"))
    chk("「去刚才那个」复用上一次目的地，不再问一遍",
        "还没说过要去哪儿" in js
        and js.index("还没说过要去哪儿") < js.index("// ⑤ 单点"))

    chk("「我在图书馆」记成起点，不再画一条「去图书馆」",
        "记下了，起点是" in js and "const mHere" in js)
    chk("它排在配对之后（「我在 A，要去 B」仍算路线）",
        js.index("const mHere") > js.index("for (let i = 0; i < PAIR_RES.length"))
    chk("它排在单点之前（否则先被 ⑨ 裸地名抓走）",
        js.index("const mHere") < js.index("// ⑤ 单点"))
    chk("「我在食堂」给「我在 X」胶囊，点一下记成起点",
        'say: "我在" + p.name' in js and "我把它记成起点" in js)
    chk("报位置时收掉从别处出发的旧路线（否则摘要和起点打架）",
        "刚才那条路线我收起来了" in js and "const stale = routeOnMap()" in js)

    chk("一句「好 / 嗯 / 知道了」是应答，不落兜底",
        "(?:好|行|嗯|恩|哦|噢|可以|收到|知道了" in js)
    chk("应答看图上有没有路线（清掉之后不再说「路上小心」）",
        "routeOnMap()" in js and js.count("routeOnMap()") >= 2)
    chk("「别念了」关掉本页朗读，且不把自己念出来",
        "let muteNext" in js and "if (muteNext)" in js
        and "voiceOn = false; muteNext = true" in js)
    chk("「念给我听」能重新打开朗读（关了就回不来是死路）",
        "念给我听" in js and "voiceOn = true" in js)
    chk("「没听清」时顺手打开朗读（重念得让人听见）",
        "if (lastReply) voiceOn = true" in js)
    chk("「说慢点 / 说快点」改的是朗读语速，且写进本机（刷新不丢）",
        "function setRate(r)" in js and "setRate(0.86)" in js
        and "localStorage.setItem(RATE_KEY" in js)
    chk("音高与语速按音色分档：拼接音不抬音高、默认降一档",
        "u.pitch = isNaturalVoice(v) ? 1.04 : 1" in js
        and "function speechRate(v)" in js
        and "return isNaturalVoice(v) ? 1 : 0.95" in js)
    chk("朗读先要后端 wav，拿不到才回落浏览器语音",
        "/tts/speak" in js and "serverVoice = false" in js
        and "function speakLocal(" in js and "function speakServer(" in js)
    chk("关掉朗读只影响声音，不掐断「接着说」（否则麦克风再也不亮）",
        "let silent = !voiceOn;" in js
        and "if (silent || (!serverVoice && !canTTS) || !text) {\n      finishSpeak(token, chain);" in js)
    chk("后端语音连错两次才降级，一分钟后允许再试（冷启动超时不该毁掉整场）",
        "serverVoiceFails >= 2" in js and "SERVER_VOICE_COOL" in js
        and "function maybeRetryServerVoice(" in js)
    chk("切到后台停念、收麦（后台念是对空气说话，收麦是录环境音）",
        'document.addEventListener("visibilitychange"' in js
        and "abortListen();" in js)
    chk("念的时候点那段话也能停（人去点文字，不会去找状态条）",
        'e.target.closest(".y-bubble")' in js)
    chk("识别中的文字不往读屏里灌（几十毫秒一版，会把半句话念成一串）",
        'showTip("在听… " + heard(), true)' in js
        and 'tip.setAttribute("aria-live", quiet ? "off" : "polite")' in js)
    chk("后端一次只收 300 字：超长句按逗号再切一刀",
        "function splitLong(" in js and 'rest.length > 280' in js)
    chk("第一片只放一句（200 字要合成 0.6 秒，第一句只要 50 毫秒）",
        "function planPieces(" in js and "text.match(/^[\\s\\S]*?[。！？；]/)" in js)
    chk("播完/停止要释放 blob，否则长会话一直涨内存",
        "URL.revokeObjectURL" in js and "function releaseAudio(" in js
        and "releaseAudio();" in js)
    chk("变速不变调（快进磁带那种人声比听不清更难受）",
        "preservesPitch" in js)
    chk("「等等 / 等一下」不追一句「要去哪儿」",
        "好，不急，我在这儿" in js)

    chk("「带我去吃早饭」直接挑最近的画线（不是报菜名）",
        "const meal = /早饭|午饭" in js
        and 'return await doNavigate("", best.p.name' in js)
    chk("「早饭有什么」仍走清单（祈使句与提问分开）",
        "(nearAsk || !/有什么|有哪些" in js)
    chk("「随便 / 不知道去哪」按定位挑一个最近的",
        "function undecidedAnswer" in js and "那我替你挑个近的" in js)
    chk("拿不到定位时改成反问，不编一个「最近的」",
        "是去吃饭，还是去自习" in js)

    chk("兜底也给三颗胶囊（有路线时给这条路的追问）",
        "function fallbackAnswer" in js and 'label: "这条路怎么走"' in js)
    chk("没路线时兜底给三个常用入口",
        'label: "最近的食堂", say: "最近的食堂"' in js
        and 'label: "我在哪", say: "我在哪"' in js)
    chk("「我在哪边」也算问位置", "我在哪(儿|呢|边)?" in js)

    # ---------- 6.24 口语输入 / 有没有 / 起点是「这」 ----------
    chk("填充词能连着剥（「嗯嗯那个我想去图书馆」）",
        "^(?:(?:请问" in js and ")+/i" in js)
    chk("「学校有游泳馆吗」问的是有没有，不是画路线", "const mHave" in js and "有，「" in js)
    chk("「有区别吗」这种不像地名的别硬接", "if (looksLikePlace(word)) return unknownPlaceAnswer(word);" in js)
    chk("「从这到最近的食堂」按定位挑最近（不只认具体点位）",
        'a.kind === "one" || a.kind === "here"' in js)
    chk("「最近的食堂怎么走」直接画线（怎么走 = 要路线）",
        "走一趟|怎么走|怎么去|咋走" in js)
    chk("「去最近的食堂」也算祈使（不只有「带我去」）", "|^去|^到/" in js)
    chk("「算了 / 不用了 / 就这些谢谢」收住话题，不硬塞兜底",
        "(?:算了|没事了|不用了|不问了|就这些|就这样)" in js)

    # ---------- 6.12b 语音输入容错 ----------
    chk("口语先擦一遍再匹配（口气词 / 语气词 / 咋·啥 / 同音字）",
        "const V_HEAD" in js and "const V_TAIL" in js
        and "const V_WORDS" in js and "function voiceTidy" in js)
    chk("擦洗只用于判断，气泡里还是原话",
        "const q = voiceTidy(ord ? ord.say : rawQ);" in js
        and 'push("me", mdLite(q));' in js)
    chk("地名同音字复用 ASR_FIX（不另维护一份）",
        "let t = fixAsr(String(s || \"\").replace" in js
        and "地名同音字不在这里列" in js)
    chk("「啦」不当语气词抹掉（「到啦」不能只剩「到」）",
        "const V_TAIL = /(?:啊|呀|吧|呢|呗|嘛|哦|噢|哈" in js)
    chk("「到了」整句锚定（「我手机找不到了」不能答「到了就好」）",
        "/^(?:我)?(?:已经)?到(?:了|啦)" in js)
    chk("音量与语速分开（「大声点」不改语速）",
        "function setVol" in js and "a.volume = voiceVol;" in js
        and "u.volume = voiceVol;" in js)
    chk("听得见吗 / 怎么没声音 / 你说话呀 都有回应",
        "听得见吗|听得清吗" in js and "怎么(?:没|不出)(?:声音|声)" in js
        and "怎么不说话|你咋不(?:说话|出声)" in js)
    chk("同音表补了平远楼 / 创四小镇 / 学生公寓", "创世小镇" in js and "平原楼" in js)

    # ---------- 6.12c 语音场景：按时刻、按课名、纠正、控制回执 ----------
    chk("按时刻问课（「八点有课吗」不必先说「现在」）",
        "function askClock(q)" in js and "const clk = askClock(q);" in js)
    chk("12 小时制的那半边再试一次（「两点有课吗」= 下午两点）",
        "pmHint && clk.h < 12" in js and "at(clk.h + 12, clk.m)" in js)
    chk("时刻念中文（下午两点 / 九点三十分，不念「14 点」）",
        'h12 === 2 ? "两"' in js and "function cnMinute(m)" in js)
    chk("「高数在哪个教室 / 英语谁教」按课程名答，不答成今天随便一节",
        "function nearestOfCourse" in js and "const attrAsk =" in js
        and "老师没写在课表里" in js)
    chk("「高数几点上课 / 数据结构几点下课」先认课名",
        "const nc2 = courseNamed(list, q);" in js)
    chk("「这礼拜 / 下礼拜」与「这周」同义",
        "|(?:这|本|下)(?:个)?(?:周|礼拜|星期))/" in js)
    chk("「待会儿有课吗」答接下来那一节",
        "(待会|待会儿|一会|一会儿|过会|过会儿|等下|等会儿|接下来)" in js
        and "接下来是 " in js)
    chk("语音纠正：「我说的是明天」按新日子重答",
        "async function correctAnswer(q)" in js
        and "lastQuestion.replace(new RegExp(DAYS" in js
        and '"按「" + what + "」——"' in js)
    chk("「我刚才问的是什么」答上一问，且不覆盖上一问",
        "你刚才问的是「" in js and "keepQuestion = true;" in js)
    chk("控制回执不进 lastReply（说完「慢点」再「再说一遍」念的是真答案）",
        "let ctlTurn = false;" in js and "if (!ctlTurn) {" in js
        and "SMALL_TALK[i].ctl" in js)
    chk("「停 / 安静 / 声音太大了」都能停",
        "(?:停|停一下|停一停|停止|安静|安静点|闭嘴)" in js
        and "(?:太|有点)?(?:大|响)(?:了|啦)" in js)
    chk("百分比念「百分之三十」，不念「三十百分之」",
        "function pctWords(n)" in js and '"百分之" + pctWords(n)' in js)
    chk("固定电话先摘横杠（0591-83969815 不被当成 91 月 83 日）",
        '(\\d{3,4})-(\\d{7,8})' in js and "b.split(\"\").join(\" \")" in js)
    chk("「这个月 / 这个点」不被当口气词剥掉",
        "这个(?!页|月|星期|礼拜|学期|时候|点)" in js)
    chk("「这周末有课吗」只答周六周日",
        "(周末|礼拜六|礼拜天|星期六|星期日|星期天)" in js and "周末没课。" in js)
    chk("「高数一周上几次」按本周七天里数，不拿记录数除学期周数",
        "一周|每周|一星期" in js and '"」这周 " + per + " 节。' in js)
    chk("「明天要带什么书」说清课表不记教材",
        "课表里不记教材" in js)
    chk("「几点出门」按下一节往前推十分钟",
        "提前十分钟出门的话" in js)
    chk("「校医院怎么走」不被电话那条抢（问路就问路）",
        "怎么走|怎么去|在哪|路线|导航|多远" in js)

    # ---------- 6.13 能力自述 ----------
    chk("问「你会什么」给四个可点的入口", "我会四件事" in js and "能干什么" in js)

    # ---------- 6.26 距离 / 比较 / 目的地 ----------
    chk("「最近的操场」问的是某个点，不是「附近有什么」",
        "let target = null" in js and "你要问哪一处离你多远" in js)
    chk("这个分支只在没点名类目、也不是 X 附近时生效",
        "if (!word && !around)" in js)
    chk("「最近的银行 / 医院」如实说在校外",
        "else if (isOutsidePlace(t)) {" in js)
    chk("「A 和 B 哪个近」能比（不是答附近三处）",
        "function compareNear" in js and "更近，" in js)
    chk("比较排在「附近」之前（否则被当成附近有什么）",
        js.index("const mCmp") < js.index("const near = await nearbyAnswer(q)"))
    chk("差 20 米内说差不多（定位误差比它大）", "df - dn < 20" in js)
    chk("「X 远不远」报距离，不画线（不能被 ⑨ 当成喊地名）",
        "const mFar" in js and "远不远|近不近|远吗|近吗" in js)
    chk("「从宿舍出发去东区餐厅」剥掉「出发」",
        "出发|动身|起身|走" in js)
    chk("「食堂人多吗」如实说没数据（不编「现在人不多」）",
        "function queueAnswer" in js and "看不到队有多长" in js)
    chk("「太远了」报真实里程 + 两条出路",
        "function tooFarAnswer" in js and "是不算近" in js)
    chk("「我要去上课」问楼名，不推去学业规划",
        "function goingToClassAnswer" in js)
    chk("上课分支排在配对之前（否则被切成 我要 / 上课）",
        js.index("const cls = goingToClassAnswer") < js.index("for (let i = 0; i < PAIR_RES.length"))

    # ---------- 6.27 走路途中：进度 / 走错 / 下一步 ----------
    chk("剩余里程读 nav.js 的实时进度（不是拿全程当剩余）",
        "function walkProgress" in js and "walkState.walked" in js)
    chk("进度用页面自己的 walkMinutes 折算分钟（不另编一个速度）",
        "walkMinutes(remain)" in js)
    chk("快到 15 米内改说「快到了」", "WALK_ARRIVE_M" in js and "快到了 ——" in js)
    chk("「还有多久到 / 快到了吗 / 走到哪了」都走进度",
        "const askLeft" in js and "还有多久(?:才)?(?:能)?到" in js)
    chk("「还有多久下课」不算路线（带课的一律放过）",
        "!/上课|下课|放假|开学|考试|几点/" in js)
    chk("「走反了 / 走错路了」是对脚下这条路的反馈",
        "function wrongWayAnswer" in js and "那就掉头" in js)
    chk("「现在往哪走」念图上这条路的第一步",
        "function nowStepAnswer" in js and "第一步：" in js)
    chk("分步文本只写一份（routeDetail 与「往哪走」共用）",
        "function stepTextOf" in js and js.count("stepTextOf(") >= 3)
    chk("「现在往哪走」不被 mGo 当成目的地「现在」",
        "const goWord = String(mGo[1]).replace" in js)
    chk("「有近道吗」如实说已是最短（Dijkstra）",
        "没有更近的道了" in js)
    chk("「那东区餐厅呢」不再只认五个名字",
        "(?:那|那么|还有|另外)(.{2,14})$" in js)
    chk("校门没画在图上时不说「没有北门」",
        "校门本身没画在图上" in js)
    chk("「我走了 / 先回了」收线（且不误伤「我走了多久了」）",
        "走了|走啦|回去(?:了|啦)" in js and "我走了多久了" in js)
    chk("距离显示取整（实时剩余是浮点）",
        "Math.round(Number(m) || 0)" in js)

    # ---------- 7. 开关键名两边一致 ----------
    chk("地图页读 yVoiceMode", '"yVoiceMode"' in js)
    chk("地图页读 yVoiceOn", '"yVoiceOn"' in js)
    # 「我的」里那个开关管的是**小Y 显不显示**（yFabOn），
    # 不是"把回答念出来"。朗读（yVoiceOn）只由地图页里的「别念了 / 念给我听」控制。
    chk("account.js 写的是说话方式 + 显示开关这两个键",
        'VOICE_MODE_KEY = "yVoiceMode"' in acc_js and 'FAB_KEY = "yFabOn"' in acc_js)
    chk("地图页读同一个显示键", '"yFabOn"' in js)
    chk("显示开关有 for 且 id 对得上",
        'for="toggle-y-fab-acc"' in acc_html and 'id="toggle-y-fab-acc"' in acc_html)
    chk("账号页不再管朗读（避免两个开关打架）",
        "yVoiceOn" not in acc_js and 'id="toggle-voice-read"' not in acc_html)
    # 叫法：用户定的是「小Y语音助手」，不是按位置起的名。
    chk("「我的」页那一行叫「小Y语音助手」",
        'id="y-fab-label">小Y语音助手<' in acc_html
        and "地图页的小Y助手</p>" not in acc_html)
    # 邮箱是找回凭据：改它要当前密码，不能只凭一枚 token
    chk("改邮箱的小窗里有「当前密码」一栏",
        'pwField("acc-email-pwd"' in acc_js
        and 'querySelector("#acc-email-pwd")' in acc_js)
    chk("提交时把 password 一起发（后端要验）",
        "password: pwd.value" in acc_js)
    # 单选就是答案：选完自动收，不用再点「完成」。
    chk("说话方式选完自动关（单选不需要第二个动作）",
        "window.setTimeout(d.close, 160)" in acc_js and 'label: "完成"' not in acc_js)
    chk("开关切换有读屏播报（只变颜色，读屏听不出结果）",
        "小Y语音助手已隐藏" in acc_js and "announce(" in acc_js)

    # ---------- 8. 面板结构 ----------
    # 结构由 common.js 注入（mountYAssistant）：小Y 现在挂在每一页上，
    # 写在 nav.html 里就只有地图页能用。这里查注入源，不查具体某一页。
    for el in ("y-fab", "y-panel", "y-body", "y-form", "y-mic", "y-input", "y-voice-tip"):
        chk(f"common.js 注入 #{el}", f'id="{el}"' in common or f'"{el}"' in common)
    chk("每一页都挂（顶栏渲染时一起插，管理员页与学业规划页除外）",
        # 学业规划页本身就是「和小Y聊聊」的整屏对话，再挂悬浮球就是同一个助手
        # 两个入口，手机上还会压住对话内容与输入区。
        "if (!showAdminNav && !isPlanPage) mountYAssistant();" in common)
    chk("重复调用不会插出第二个（幂等）",
        'if (document.getElementById("y-panel")) { loadYChat(); return; }' in common)
    chk("y-chat.js 由公共脚本按同一版本号加载（bump_build 只改 HTML 里的标签）",
        "js/y-chat.js" in common and "COMMON_VER" in common)

    # ---------- 8.4 能力说明（问「能干什么」要说得具体） ----------
    chk("能力清单按「想干的事」分类，不是一句「我会四件事」",
        "① 带路" in js and "② 找地方" in js and "⑤ 天气和位置" in js)
    chk("每类都带一句真能照着说的例子",
        "从图书馆到东区餐厅" in js and "最近的操场" in js and "还有多久到" in js)
    chk("结尾告诉他能要更细的（「详细点」）", "想听更细的就说「详细点」" in js)
    chk("「详细点 / 还有呢」有单独一支", "还有呢" in js and "就这些" in js)
    chk("详细版摊开成六类以上，且带可点的胶囊",
        "细一点说，我能办这些" in js and "· 画路线" in js and "· 谈" not in js)
    chk("详细版说清「什么不归我管」（课表 / 成绩 / 心情）",
        "课表、成绩、心情这些不归我管" in js)

    # ---------- 8.5 显示开关（「我的位置」那一排的滑块） ----------
    chk("nav.html 有「小Y语音助手」滑块", 'id="y-fab-toggle"' in nav)
    chk("滑块默认是开的（第一次来应该看得见小Y）",
        'id="y-fab-toggle" checked' in nav)
    # 名字统一「小Y语音助手」。和「我的」页那一行同名 ——
    #   两处指的是同一个东西，叫法不一样会被当成两个开关。
    chk("滑块有配对的 label（点文字也能切），且名字是「小Y语音助手」",
        'for="y-fab-toggle"' in nav and ">小Y语音助手<" in nav)
    chk("滑块和「自动定位」同一排（都在我的位置这组）",
        nav.index('id="y-fab-toggle"') > nav.index('id="auto-locate"'))
    chk("滑动样式：轨道与滑块都画在 label 上",
        ".y-switch label::before" in css and ".y-switch label::after" in css)
    chk("input 没用 display:none（否则键盘和读屏都碰不到）",
        ".y-switch input" in css and "display: none" not in css.split(".y-switch input")[1][:200])
    chk(".y-fab-wrap[hidden] 显式 display:none（不然被 flex 盖掉，关了还在）",
        ".y-fab-wrap[hidden] { display: none; }" in css)
    chk("开关状态记本机", 'FAB_KEY = "yFabOn"' in js and "localStorage.setItem(FAB_KEY" in js)
    chk("关掉时把面板一起收起、招呼也收掉",
        "function applyFabVisible" in js and "hideHello()" in js
        and "if (!panel.hidden) closePanel()" in js)
    chk("刷新后的状态要读回来", "initFabVisible" in js and "getItem(FAB_KEY)" in js)
    chk("关掉后焦点留在开关上（closePanel 会把焦点给隐藏的球）",
        "fabToggle.focus({ preventScroll: true })" in js)
    chk("地图页只管看不看得见，不替「我的」写另外两个键",
        'setItem("yVoiceOn"' not in js and 'setItem("yVoiceMode"' not in js)
    chk("关掉/打开都当场说一句（球没了，页面上没别的入口）",
        "function fabFeedback" in js and "旁边这个开关可以再打开" in js)

    # ---------- 9. 校外 / 校内 ----------
    chk("校外词表认火车站、机场", "火车站" in js and "机场" in js)
    chk("「菜鸟驿站」不被 /站$/ 误判成校外", "驿站$" in js)

    # ---------- 10. 连续对话（答完自己接着听） ----------
    chk("开关键和「我的」页是同一个（yAutoListen）",
        'AUTO_KEY = "yAutoListen"' in js and 'AUTO_LISTEN_KEY = "yAutoListen"' in acc_js
        and 'id="toggle-auto-listen-acc"' in acc_html)
    chk("只有用嘴问的那一轮才续（打字/点胶囊不亮麦克风）",
        "pendingVoiceAsk = true" in js
        and "const byVoice = pendingVoiceAsk;" in js
        and "speak(reply, { chain: byVoice })" in js)
    chk("续听前四个前提：开关、面板没收起、页面在前台、识别可用",
        "!chain || !autoListen || panel.hidden" in js
        and 'classList.contains("is-min")' in js
        and 'document.visibilityState !== "visible"' in js
        and 'mic.dataset.off === "1"' in js)
    chk("改用手打字/点胶囊时先把还开着的麦克风收掉",
        "if (listening) abortListen();" in js)
    chk("能口头开关续听（关掉后点话筒照样能用）",
        "setAuto(false)" in js and "setAuto(true)" in js
        and "好，我答完就停" in js)
    chk("续听提示只在第一轮教一次", "chainTipShown" in js and "不用点话筒" in js)

    # ---------- 11. 每一页都能用（页面技能） ----------
    # 小Y 从「地图页的悬浮助手」变成「每一页都能叫」：没有地图的页面，
    # 路线类问题转成「去地图问」的按钮，页内的事直接替用户按。
    chk("认得自己在哪一页（路径 → 页面键）",
        "function pageOf()" in js and 'nav: "map"' in js and 'todo: "todo"' in js)
    chk("没有地图的页面不假装在等地图加载",
        "function hasMap()" in js and 'typeof map !== "undefined"' in js
        and '地图页还没加载完，等我一下再说一次。' in js)
    chk("路线类问题转成「去地图上问这句」，原话带过去",
        "function mapElsewhere()" in js and 'href: "nav.html?q=" + encodeURIComponent(q)' in js)
    chk("地图页带参数可以直接问（nav.html?q=…）",
        'params.get("q")' in js and "function waitMap()" in js)
    chk("跳转胶囊是链接（不是再问一遍，会死循环）",
        'document.createElement(o.href ? "a" : "button")' in js)
    chk("每一页有自己的说明（问「这页能干什么」答这一页）",
        "const PAGE_HELP" in js and "这一页是待办" in js and "这一页是失物招领" in js)
    chk("页内操作只调页面自己的入口，不自己拼请求",
        "function pageCall(name)" in js
        and 'pageCall("openNick")' in js and 'pageCall("setTab", "post")' in js
        and 'window.addTodo(t.title, t.due, "")' in js)
    chk("只有这一页真有这个函数才动手（找不到就直说）",
        'if (typeof fn !== "function") return false;' in js)
    chk("「加一条待办 明天交实验报告」能拆出标题与日期",
        "function parseTodoText(q)" in js and "大后天" in js and "due = shift(1)" in js)
    chk("换页只在没有地图的页面上做（地图页「去食堂」要画路线）",
        "if (!hasMap()) {\n      const go = goPageAnswer(q);" in js)
    chk("页面技能排在「图上没这个地方」之前（否则「去待办」被当地名）",
        js.index("const here0 = await pageSkill(q);") < js.index("const nm = notMappedAnswer(q);"))
    chk("兜底按当前页说话（不再一律「我只认路」）",
        "function fallbackText()" in js and 'PAGE_NAME[pageOf()]' in js)
    chk("右下角压住「发送」的页面把球抬起来（学业规划 / 情绪对话）",
        ".y-fab-wrap.is-lifted" in css and ".plan-composer, .chat-input-row" in common)

    # ---- 每页的「事实性问题」与兜底口径 ----
    # 兜底句根据当前页面的能力清单：当能力为「指路、看天气、换页面」时，   # 在待办页问一句得到的是地图页的能力清单 —— 等于答了另一页的问题。
    _can = js.split("const PAGE_CAN = {", 1)[1].split("};", 1)[0]
    chk("兜底句改读按页的能力清单（PAGE_CAN 覆盖每一页）",
        "PAGE_CAN[pg]" in js
        and all(k in _can for k in ("home:", "plan:", "timetable:", "reminder:",
                                    "todo:", "mood:", "emotion:", "quiz:",
                                    "lostfound:", "canteen:", "account:",
                                    "feedback:", "map:")))
    chk("兜底句不再写死「指路（会把你带去地图页）」",
        "指路（会把你带去地图页）" not in js)

    # 情绪陪伴页说「我最近很累」不是问路，是在犹豫要不要开口
    chk("情绪页接住「累 / 难受」并把光标放进输入框",
        'document.getElementById("msg")' in js and "这一页就是聊这个的" in js)

    # 食堂页说「食堂有什么好吃的」不是问路，是问当前页
    chk("食堂页把「有什么 / 哪个窗口」当页内问题答（不再说食堂不在图上）",
        "这一层今天有 " in js and "个食堂：" in js)
    chk("食堂页不承诺营业时间（数据没采集，点开也没有）",
        "营业时间我没采集" in js and "能看窗口位置和营业时间" not in js)
    # ---- 学期进度 / 时间感知 / 只读问答 ----
    chk("能答「这周是第几周 / 还剩几周」（从学期锚点算，不请求接口）",
        "function termAnswer" in js and "weekNumberByDate(todayIso())" in js
        and "还剩 " in js)
    chk("「今天还有几节 / 下午有课 / 来得及」按当前时间算，不推去学业规划",
        "还有几节|还剩几节" in js
        and "(上午|早上|中午|下午|晚上|今晚|明早|明晚|今早)(有课|的课|有安排|上课|没课|有空|没空)" in js
        and "来得及|赶得上" in js)
    chk("「这学期几门课」与「这周几门课」分开答",
        '(isTerm ? "这学期 " : "这周 ")' in js and "isTerm" in js)
    chk("「去上课来得及吗」先过课表问答（不被地图拆成「去 + 上课」）",
        js.count("const tt = await coursesAnswer(q);") >= 2)
    _todo_acts = js.split("todo: [", 1)[1].split("emotion:", 1)[0]
    chk("待办页能数逾期，且排在数总数之前",
        "逾期|过期|超期" in _todo_acts
        and _todo_acts.index("逾期") < _todo_acts.index("/几条|多少条/"))
    chk("账号页「我叫什么 / 我邮箱是什么」只说明，不弹窗",
        "acc-nick-value" in js and "acc-email-value" in js)
    chk("「周几」整句锚定（别把「这周几门课」答成今天星期几）",
        r"q.match(/^(今天|明天|后天|现在)?(是)?(星期几|周几)" in js)
    # ---- 第三轮：日子追问 / 节次口径 / 待办数 / 换页 ----
    chk("「下周三」要算到下周（前缀写成并列组时永远匹配不到下）",
        "(下|这|本|上)?(?:个)?(?:周|星期|礼拜)" in js
        and 'm[1] === "下"' in js and "m[1] === \"上\"" in js)
    chk("「这周还有几节」算到今天之后到周日，不拿今天冒充整周",
        "/(?:这|本)(?:个)?(?:周|礼拜|星期)/.test(q)" in js
        and "|还剩|剩下|剩几|几节|几门|多少门|多少节)/.test(q)" in js
        and "这周还有 " in js)
    chk("「今天几点下课」答最后一节的结束时间",
        "/几点(下课|放学|结束)|什么时候(下课|放学)|下课时间/" in js
        and "最后一节到 " in js and "下课。" in js)
    chk("「第一节课几点」答最早那一节的开始时间",
        "/第一节|头一节|最早" in js and '第一节 " + first.start' in js)
    chk("「今天几点下课」不许被「今天要做什么」抢走（闸门要有动作词）",
        "const wants =" in js and "if (!wants) return null;" in js
        and "if (!isWeek && !isToday && !askDay) return null;" in js)
    chk("「明天有什么安排」按那一天答（几节课 + 那天到期的待办）",
        "const askDay = isToday ? null : dayOfAsk(q);" in js
        and '那天到期 " + due.length + " 条待办：' in js)
    chk("「我几号放假」不许答成今天几号（几号也要整句）",
        "(几号|几月几号|几月几日|什么日子)" in js
        and r"/^(今天|现在)?(是)?(几号|几月几号|几月几日|什么日子)[？?。！!]*$/" in js)
    chk("「下周有几节课」按下一整周算，带星期几的（下周三）不算",
        "!/(?:下)(?:个)?(?:周|礼拜|星期)[一二三四五六日天1-7]/.test(q)" in js
        and '下周 " + count + " 节' in js)
    chk("待办能数条数、能说最早到期的是哪条",
        "async function todoAnswer" in js and "最早到期的是「" in js
        and "条待办没做" in js)
    chk("「那明天呢」接上一轮的课表问题，只换日子",
        "function followUpDay" in js and 'lastKind === "courses"' in js
        and 'fu + "有课吗"' in js and '"这周还有几节课"' in js)
    chk("「能打开待办页吗」也是换页（前缀不只认「去 / 打开」）",
        "|能|可以|帮我|我想|我要)/.test(q)" in js)
    chk("校历 / 作息 / 快递这类指到手册问答，不落「没听明白」",
        "校历、作息和校园服务" in js and "|门禁|熄灯|热水|快递|驿站" in js)

    # 待办页「今天有几条待办」
    chk("待办页能数当前列表几条、其中几条勾掉了",
        'querySelectorAll(".todo-item")' in js
        and 'querySelectorAll(".todo-item.is-done")' in js)

    # 失物页「有没有人捡到伞」是在打听，不是要发布
    chk("失物页先分清「问」和「发」：「有没有人捡到」不打开发布表单",
        js.index("有没有|有人") < js.index("发布拾物的表单开了"))

    # 账号页「我换过密码吗」不该直接弹出改密码窗口
    chk("账号页「换过密码吗」只说明，不弹窗",
        "密码只存加密后的" in js)

    # ---- 第四轮：此刻在不在上课 / 某一门课在不在那天 / 早八 ----
    chk("「现在有课吗」「还有多久下课」按此刻正在上的那一节算",
        "function runningNow(" in js
        and "现在正在上 " in js and "分钟下课" in js)
    chk("上着课报剩余分钟，没上课就报下一节几点下（不拿今天最后一节冒充）",
        '还有 " + (hmMin(running.end) - nowMin) + " 分钟下课（' in js
        and "现在没在上课。下一节 " in js)
    chk("「下节课几点下课」问的是结束时间（先让给下课那支，不进「来得及」）",
        '&& !/(下课|放学|结束)/.test(q))' in js
        and 'nx.end + " 下课。"' in js)
    chk("「周三有高数吗」要先认出这门课才接（否则「今天有课吗」也当成问某门课）",
        "function courseNamed(" in js and "function nameHit(" in js
        and "if (asked && " in js)
    chk("口语简称靠小表认（高数→高等数学），不按字面硬猜",
        "const COURSE_ALIAS" in js and '["高数", "高等数学"]' in js)
    chk("句中没「课」字也算课表问题，但只在带日子词时才去拉课表（「你在吗」不拉）",
        "const COURSE_ASK_DAY" in js and "!TT_ASK.test(q) && !named" in js)
    chk("「明天有英语课吗」答那天有没有这门课，没有就把那天的课报出来",
        'label1 + "没有" + name' in js and 'label1 + "有"' in js)
    chk("「有早八吗」按 8:30 前有没有第一节算（没说是哪天就是今天）",
        "|早八|来得及|赶得上" in js and "没有早八，第一节 " in js)
    chk("「这周几节课」与「这周还有几节」分开算（前者是整周总数）",
        "const onlyLeft = /还有|还剩|剩下|剩几/.test(q);" in js
        and '(onlyLeft ? "这周还有 " : "这周共 ")' in js)
    chk("「这周哪天有课」按天分两堆报",
        "这周有课的是 " in js and "每天都有课。" in js)
    chk("「明天几点上课」不许拿今天下一节顶上（日子不同就不进「来得及」）",
        "const aboutToday = !askDay0 ||" in js
        and "|几点上课|什么时候上课/.test(q)) {" in js)
    chk("食堂页「随便选一家」按当前档口真挑一家，不是只报「这页有什么」",
        "function canteenPickAnswer(q)" in js
        and "run: canteenPickAnswer" in js
        and "canteenPickIdx % got.items.length" in js)
    chk("「帮我随便选一家吃的」在非食堂页也接得住（按定位挑最近吃处）",
        "const wantPick = /随便|你定|你选|帮我(选|挑)" in js
        and js.count('"就这家：') >= 2)
    chk("点名某个食堂时报它的档口数，不回「一共 5 个食堂」",
        'const named = got.items.filter(function (x) { return q.indexOf(x.name) >= 0; })[0];' in js)
    chk("「这周哪天空」按空档日答（不含「课」字也进课表问答）",
        "const freeAsk = /(?:这|本|下)(?:个)?(?:周|礼拜|星期)/" in js
        and "!TT_ASK.test(q) && !named && !freeAsk" in js)
    chk("非地图页也有点位（spots 从 CAMPUS_PLACES 兜底，首页「今天吃什么」才答得出）",
        'typeof CAMPUS_PLACES !== "undefined"' in js)
    chk("转介带可点入口（「去学业规划」不只是嘴上说）",
        "const go = GO_PAGES.filter" in js and "setOptions([go" in js)
    chk("转介把原话带给学业规划（?q= 预填，过去不用再打一遍）",
        'go.href + "?q=" + encodeURIComponent(q)' in js
        and "const carry = !!go && go.href === \"plan.html\"" in js)
    chk("操作类问题单独成表（改密码 / 导入课表 / 换主题不该落兜底）",
        "function howToAnswer(q)" in js and "const HOW_TO = [" in js
        and "/导入课表|课表导入|导入" in js and "/换主题|换个?配色" in js)
    chk("「帮我排一下今天的计划」连人带话送去学业规划",
        "carry: true" in js and "去学业规划排一下" in js)
    chk("失物问答查真数据（只查已审核、还在找的拾获启事）",
        "async function lostAsk(q)" in js
        and '"/lostfound?kind=found&status=open&q="' in js)
    chk("「上午 / 晚上 / 明早有课吗」按半天答（不只认下午）",
        "const halfWord = /(上午|早上|中午|下午|晚上|今晚|明早|明晚|今早)/" in js
        and "/上午|早上|明早|今早/.test(half)" in js)
    chk("「第一节课几点」不带日子时按今天算",
        "let day = dayOfAsk(q);" in js and "day = new Date();" in js)
    chk("「最早的待办是什么」也认（不只「最早到期」）",
        "(最早|最近|最先).{0,4}(到期|待办|任务|一件|事)" in js)
    chk("「哪个食堂近」与「最近的食堂」同一条路",
        "const nearAsk = /(哪个|哪家).{0,4}(食堂|餐厅)" in js)
    chk("手册速查：答不了先查原文（分数 + 篇名双闸，防止答非所问）",
        "async function docsLookup(q)" in js
        and '"/planner/docs/search?q="' in js
        and "Number(h.score) < 0.55" in js
        and "src.indexOf(t) >= 0" in js)
    chk("转介前先试手册（查得到就不说「没有资料」）",
        "async function offTopicAnswer(q)" in js
        and "const doc = await docsLookup(q);" in js)
    chk("话题词先剥动词（「补办校园卡」不该命中《学生证补办流程》）",
        "^(补办|办理|报名|申请|查询|领取|缴纳|预约|借用)" in js)
    chk("动作词要出现在正文（「校园网怎么连」不拿《密码找回》顶）",
        "q.match(/怎么(连|上网|用|充|报|申请|办理|预约|借|查|找回|补办|报销)/)" in js)

    # ---------- 语音口语：节次 / 陈述句 / 纠错 / 情绪 ----------
    chk("dayLabel 两边都归零点（过了中午不会把今天说成明天）",
        "const day = new Date(d.getFullYear(), d.getMonth(), d.getDate());" in js
        and "const diff = Math.round((day - base) / 86400000);" in js)
    chk("节次问法：第 N 节 / 头两节 / 最后一节 / 倒数第 N 节按当天顺序数",
        "const nth = q.match(" in js and "sortedN.slice(0, n2)" in js
        and "倒数第" in js)
    chk("节次超出当天节数时说清一共几节，不硬凑",
        "节，没有第" in js)
    chk("「九点半上课在哪」问的是地点（命中课程时报教室，不只报有没有课）",
        'clockText + "是 "' in js)
    chk("「带我去上课 / 去教室」直接按下一节的地点导航",
        "const GO_CLASS_ASK =" in js and 'doNavigate("", locC, {})' in js)
    chk("「我下课了」回一句辛苦 + 下一节（不推给学业规划）",
        "要回宿舍或者去吃饭" in js)
    chk("「马上上课了 / 要迟到了」按下一节报剩余时间",
        "马上(?:就)?(?:要)?上课" in js and "要迟到了" in js)
    chk("「我在上课」按此刻正在上的那一节答",
        "^(?:我)?(?:现在)?(?:在|上着)?(?:上课|课)" in js)
    chk("语音纠正认「不是我是说明天」（是 / 说 顺序反过来也对）",
        "(?:我)?(?:就)?是(?:说|问|要)" in js)
    chk("纠正维度词（「我问的是教室 / 几点」）换一面重问，不当地名",
        "按「教室」" in js and "按「时间」" in js)
    chk("「刚才那个再说一遍」也重听（指代在前不挡）",
        "(?:刚才|刚刚|上面|上一条|上一句|前面)(?:那个|那句|那条|这个|这句)?" in js)
    chk("「再读一遍」也认（说 / 念 / 讲 / 读 都算）",
        "(?:说|念|讲|读|重复)" in js)
    chk("「你刚说几点」只报上一条里的时间，不整段重念",
        "刚说的是 " in js)
    chk("一句情绪先接住再指去情绪陪伴（不答「没听明白」）",
        "function moodAnswer(q)" in js and "去情绪陪伴" in js)
    chk("情绪只在整句都是情绪时接（带在哪 / 几点的不抢）",
        "/在哪|怎么|几点|多少|有没有|能不能|可不可以|吗$|么$|呢$/" in js)
    chk("「声音太小了」调大音量（和「太大了」方向相反）",
        "(?:太|有点|好|很)小(?:了|啦|点|点儿)" in js)
    chk("「语速太快了 / 说得太快了」放慢（必须带语速 / 说 / 念）",
        "(?:说话|说|语速|速度|念|读)(?:得|的)?(?:太|有点|好|很)快" in js)
    chk("课名同音字只在认课名时用（高属 / 大雾 / 思休）",
        '["高属", "高等数学"]' in js and '["大雾", "大学物理"]' in js)
    chk("「第二结课」按「第二节」认（只改带数字的第 N 结 / 界）",
        "第([一二三四五六七八九十两\\d]{1,2})[结届界]" in js)
    chk("「那明天呢」接完天气接日期（不只接课表）",
        'lastKind = "weather"' in js and 'lastKind = "date"' in js)
    chk("手册话题词剥评价词（「转专业难吗」认得出《转专业申请流程》）",
        "标准难易累烦值贵" in js)
    chk("「挂科」按手册里的「重修」查（别名只在原词对不上时用）",
        '"挂科": "重修"' in js)

    print()
    print(f"{passed} 通过，{failed} 失败")
    print(f"[ OK ] {passed} 项全部通过" if not failed else "[FAIL] 见上面")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
