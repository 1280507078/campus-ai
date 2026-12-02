/* 首页「今天怎么过」卡片（含下雨提醒）的契约与行为测试（纯 Node，不开浏览器）
 *
 * 跑法：node tools/test_today_card.mjs
 *
 * ## 为什么要有这个文件
 *
 * 1. **这张卡最容易变成"编数据"。** 它要说的话里有三类数字：几点上课（课表给的）、
 *    走几分钟（路网算的）、现在几点（系统的）。前两类只要有一类拿不到，
 *    最省事的写法就是"目测差不多 5 分钟"——**那是假数据，而且查不出来**。
 *    所以这里钉死：**算不出来必须返回 null，并走"少说一句"的分支**。
 * 2. **下雨提醒只在真会下的时候出现。** 晴天写"记得带伞以防万一"是凑数，
 *    会让提醒失去意义（天天提醒 = 不提醒）。所以晴/多云必须返回 null。
 * 3. **出门时间里的 5 分钟余量必须写在文案里**，不能让用户以为那是精确步行耗时。
 * 4. 天气工具只能有**一份**实现：nav.js 与首页共用 `weather.js`。
 *    项目已经因为"两处实现越走越远"出现过不止一次，这里用断言挡住。
 */
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";
import { loadWeekHelpers } from "./_week_helpers.mjs";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (p) => fs.readFileSync(path.join(ROOT, p), "utf8");
const stripJs = (s) => s
  .replace(/\/\*[\s\S]*?\*\//g, "")
  .replace(/(^|[^:"'\\])\/\/[^\n]*/g, "$1");

let pass = 0, fail = 0;
function check(title, cond, detail = "") {
  if (cond) { pass++; console.log(`  [PASS] ${title}${detail ? "  " + detail : ""}`); }
  else { fail++; console.log(`  [FAIL] ${title}  ${detail}`); }
}

const SRC = read("frontend/js/today-card.js");
const S = stripJs(SRC);
const INDEX = stripJs(read("frontend/index.html"));
const NAV = read("frontend/nav.html");
const NAVJS = stripJs(read("frontend/js/nav.js"));
const CSS = read("frontend/css/style.css");

/* ============================================================
   ① 接线
   ============================================================ */
console.log("\n--- ① 接线 ---");
check("frontend/js/today-card.js 存在", fs.existsSync(path.join(ROOT, "frontend/js/today-card.js")));
check("首页有 #today-card 容器", /id="today-card"/.test(INDEX));
/* 它不再是独立一张卡，而是「今日卡牌」三个面里的一个。
   整块不再 hidden —— 「一句」不需要登录，藏掉连鸡汤都没了（由 today-deck.js 管显示哪个面）。 */
check("它是「今日卡牌」#today-deck 里的一个面", /id="today-deck"[\s\S]{0,2500}id="today-card"/.test(INDEX));
check("面板自己不再 hidden（由 today-deck.js 决定显示哪个面）", !/id="today-card"[^>]*hidden/.test(INDEX));
check("首页引入了 today-card.js（带构建号）", /js\/today-card\.js\?v=/.test(INDEX));
check("首页引了自建路网（步行时间要用）", /js\/campus-graph\.js\?v=/.test(INDEX));
check("首页引了天气工具", /js\/weather\.js\?v=/.test(INDEX));
check("今日卡片排在内联脚本之后（顶栏已铺好）",
  INDEX.indexOf('src="js/today-card.js') > INDEX.indexOf('renderTopbar("home")'),
  `script@${INDEX.indexOf('src="js/today-card.js')} 顶栏@${INDEX.indexOf('renderTopbar("home")')}`);
check("出发地下拉带 label[for]", /<label class="today-origin" for="today-origin">/.test(INDEX));

/* ============================================================
   ② 天气只能有一份实现
   ============================================================ */
console.log("\n--- ② 天气工具只有一份（两处实现必然越走越远）---");
check("frontend/js/weather.js 存在", fs.existsSync(path.join(ROOT, "frontend/js/weather.js")));
check("nav.js 里不再有 WMO_TEXT / fetchOpenMeteo 的定义", !/const WMO_TEXT/.test(NAVJS) &&
  !/async function fetchOpenMeteo/.test(NAVJS));
check("nav.html 在 nav.js 之前引入 weather.js",
  NAV.indexOf("js/weather.js") > -1 && NAV.indexOf("js/weather.js") < NAV.indexOf("js/nav.js"));
check("nav.js 的 loadWeather 用的是共用的 loadWeatherLive()",
  /loadWeatherLive\(CONFIG\.CITY_ADCODE\)/.test(NAVJS));
const WJ = read("frontend/js/weather.js");
check("weather.js 提供 loadWeatherLive / fetchOpenMeteo / buildWeatherTip",
  /async function loadWeatherLive/.test(WJ) && /async function fetchOpenMeteo/.test(WJ) &&
  /function buildWeatherTip/.test(WJ));
check("weather.js 不依赖高德（首页不该为查天气拉 AMap）", !/AMap|map\.js/.test(stripJs(WJ)));

/* ============================================================
   ③ 行为：把 today-card.js 放进沙箱真跑
   ============================================================ */
console.log("\n--- ③ 行为（沙箱里真跑）---");
const PLACES = [
  { name: "图书馆", type: "other", lng: 119.447093, lat: 26.003678 },
  { name: "东区宿舍", type: "dorm", lng: 119.450065, lat: 26.004041 },
  { name: "润知楼", type: "teaching", lng: 119.448, lat: 26.0045 },
  { name: "知行楼", type: "teaching", lng: 119.4475, lat: 26.0046 },
];
const sandbox = {
  document: { getElementById: () => null },
  console, Date, Math, Number, String, Array, Object, JSON, isNaN, Boolean, RegExp,
  encodeURIComponent, decodeURIComponent, setInterval,
  localStorage: { getItem: () => null, setItem: () => {} },
  CAMPUS_PLACES: PLACES,
  findPlace: (n) => PLACES.find((p) => p.name === String(n).replace(/\s+/g, "")),
  planCampusRoute: (a, b) => (a && b && a.join() === b.join() ? null : { meters: 560 }),
  weatherVisual: (w) => {
    if (/雷/.test(w)) return { name: "storm", color: "#7c3aed", label: "雷阵雨" };
    if (/雪/.test(w)) return { name: "snow", color: "#0ea5e9", label: "雪" };
    if (/雨/.test(w)) return { name: "rain", color: "#2563eb", label: "雨" };
    if (/晴/.test(w)) return { name: "sun", color: "#f59e0b", label: "晴" };
    return { name: "cloudy", color: "#f59e0b", label: "多云" };
  },
  escapeHtml: (s) => String(s == null ? "" : s),
  icon: () => "<svg></svg>",
  api: async () => ({ courses: [] }),
};
// 今天有没有这门课的口径（courseOnDate / parseWeeks …）在 common.js 里，
// 首页只引 common.js 不引 planner-core —— 所以测试里也得先把它载进来。
Object.assign(sandbox, loadWeekHelpers());
// 饭点推荐要挑「最近的那家」：给两个距离不同的餐厅，否则测不出选没选对
PLACES.push({ name: "东区餐厅", type: "food", lng: 119.4486, lat: 26.0043 },
            { name: "西区餐厅", type: "food", lng: 119.4463, lat: 26.0047 });
sandbox.planCampusRoute = (a, b) => {
  if (!a || !b || a.join() === b.join()) return null;
  const far = Math.abs(b[0] - a[0]) > 0.001;   // 经度差大 = 远的那家
  return { meters: far ? 800 : 320 };
};
vm.createContext(sandbox);
vm.runInContext(SRC + `
  ;globalThis.__out = { todayISO, hhmmToMin, minToHHMM, pickCoursesToday, nextCourse,
    leaveAdvice, rainAdvice, walkBetween, nameCoords, courseCoords, originOptions,
    mealWindowEnd, classNearNow, nearestCanteen, mealHintHtml,
    TODAY_LEAVE_BUFFER, TODAY_WALK_M_PER_MIN };`, sandbox);
const O = sandbox.__out;

check("todayISO 用本地日期（不能用 toISOString，那是 UTC）",
  O.todayISO(new Date(2026, 9, 16, 23, 30)) === "2026-10-16",
  O.todayISO(new Date(2026, 9, 16, 23, 30)));
check("hhmmToMin / minToHHMM 往返正确",
  O.hhmmToMin("08:10") === 490 && O.minToHHMM(490) === "08:10");
check("分钟格式坏掉返回 NaN（不猜 0）", isNaN(O.hhmmToMin("八点半")) && isNaN(O.hhmmToMin("")));

const raw = [
  { date: "2026-10-16", start: "10:05", end: "10:50", name: "数据结构", building: "润知楼", slot_order: 5 },
  { date: "2026-10-16", start: "08:10", end: "08:55", name: "高数", building: "知行楼", slot_order: 3 },
  { date: "2026-10-17", start: "08:10", end: "08:55", name: "别的日子", building: "知行楼", slot_order: 3 },
  { date: "2026-10-16", start: "", end: "", name: "缺时间", building: "知行楼", slot_order: 9 },
];
const today = O.pickCoursesToday(raw, "2026-10-16");
check("只取今天的课，并按开始时间排序", today.length === 2 && today[0].name === "高数",
  today.map((c) => c.name).join(","));
check("缺起止时间的条目被丢掉（算不出就别显示）", !today.some((c) => c.name === "缺时间"));

check("nextCourse 跳过已下课的", O.nextCourse(today, O.hhmmToMin("10:20")).name === "数据结构");
check("正在上的那节算「下一节」（文案会变，但不能跳过它）",
  O.nextCourse(today, O.hhmmToMin("08:30")).name === "高数");
check("全上完返回 null", O.nextCourse(today, O.hhmmToMin("23:00")) === null);

console.log("\n--- ④ 出门建议：三态 + 余量写清楚 ---");
const adv = O.leaveAdvice(O.hhmmToMin("10:05"), 7, O.hhmmToMin("09:00"));
check("还没到出门时间 -> 给出「建议 HH:MM 前出门」",
  /建议 09:53 前出门/.test(adv.text), adv.text);
check("文案里写明「7 分钟」与「5 分钟余量」（不让用户以为是精确耗时）",
  /走 7 分钟/.test(adv.text) && /5 分钟余量/.test(adv.text), adv.text);
check("此时不算紧急", adv.urgent === false);
const adv2 = O.leaveAdvice(O.hhmmToMin("10:05"), 7, O.hhmmToMin("10:00"));
check("过了出门时间但没上课 -> 「现在出发就来得及」", /现在出发就来得及/.test(adv2.text), adv2.text);
check("此时标成紧急（配色会变）", adv2.urgent === true);
check("已经上课了 -> 不给出门建议（说了没意义）",
  O.leaveAdvice(O.hhmmToMin("10:05"), 7, O.hhmmToMin("10:30")).text === "");
check("算不出步行时间（walkMin=0）-> 一个字都不说，不编分钟数",
  O.leaveAdvice(O.hhmmToMin("10:05"), 0, O.hhmmToMin("09:00")).text === "");

console.log("\n--- ⑤ 下雨提醒：只在真会下的时候出现 ---");
for (const [w, kind] of [["小雨", "rain"], ["雷阵雨", "storm"], ["中雪", "snow"]]) {
  check(`「${w}」-> 出提醒`, O.rainAdvice(w) && O.rainAdvice(w).kind === kind,
    JSON.stringify(O.rainAdvice(w)));
}
for (const w of ["晴", "多云", "阴", ""]) {
  check(`「${w || "空"}」-> **不出**提醒（天天提醒 = 不提醒）`, O.rainAdvice(w) === null);
}
check("下雨说的是带伞，下雪说的是保暖路滑（不混用）",
  /带伞/.test(O.rainAdvice("小雨").text) && /保暖/.test(O.rainAdvice("小雪").text));

console.log("\n--- ⑥ 「不猜」：拿不到就返回 null ---");
check("点位表里没有的教学楼 -> 坐标 null", O.nameCoords("不存在的楼") === null);
check("空名字 -> null", O.nameCoords("") === null);
check("能匹配上就给坐标", Array.isArray(O.nameCoords("润知楼")));
check("路网算不出 -> null（调用方会换成一句说明，而不是编个分钟数）",
  O.walkBetween([0, 0], [0, 0]) === null);
check("能算出来时返回米数与分钟（80 米/分，与地图页同口径）",
  O.walkBetween([119.447093, 26.003678], [119.448, 26.0045]).min === 4,
  JSON.stringify(O.walkBetween([119.447093, 26.003678], [119.448, 26.0045])));
check("课程自带坐标时优先用课表里的（比按楼名猜更准）",
  JSON.stringify(O.courseCoords({ lng: "119.5", lat: "26.1", building: "不存在" })) === "[119.5,26.1]");
check("出点候选 = 我的位置 + 图书馆 + 各宿舍（教学楼是「到」的地方）",
  O.originOptions()[0] === "我的位置" && O.originOptions().includes("图书馆")
  && O.originOptions().includes("东区宿舍")
  && !O.originOptions().includes("润知楼"), O.originOptions().join(","));

/* ============================================================
   ⑦ 全站约定 / 无障碍
   ============================================================ */
console.log("\n--- ⑦ 全站约定 / 无障碍 ---");
check("没有裸 <img>（全站图片走 CSS 背景）", !/<img[\s>]/.test(INDEX) && !/<img[\s>]/.test(S));
check("没有 div/span + onclick（用真链接/真按钮）", !/<(div|span)[^>]*onclick=/.test(S));
check("「带我去」是真链接，且复用地图页 ?to= 深链（带 go=1 直接算）",
  /<a class="tn-go tn-go-primary" href="nav\.html\?to=/.test(S) && /go=1/.test(S));
check("css 里下雨提醒走 warn 令牌（不是写死颜色）",
  /\.today-rain\s*\{[\s\S]*?var\(--warn-bg\)/.test(CSS));
check("☂ 下雨条不用红调（红＝危险，下雨不是）",
  !/\.today-rain\s*\{[\s\S]{0,200}var\(--danger-bg\)/.test(CSS));
check("不显示假数据：没登录时这一面换成登录提示，不编课表/天气",
  /typeof getUser !== "function" \|\| !getUser\(\)\)/.test(S) &&
  /去登录/.test(S) &&
  /deck-empty/.test(S));
check("只调这两个数据源，不额外发明接口",
  /\/planner\/timetable\?start=/.test(S) && /loadWeatherLive|fetchOpenMeteo/.test(S) &&
  !/api\(`\/[a-z]+\/(today|card)/.test(S));
check("课表与天气分开渲染：天气慢（后端要让 GLM 写建议）也不许拖住「几点出门」",
  /await coursesP/.test(S) && /weatherP\.then\(/.test(S) &&
  S.indexOf("await coursesP") < S.indexOf("weatherP.then("));
// 课表失败必须**记下来**（TODAY_FAILED），不能和「今天真没课」
//   走同一条渲染路径 —— 那是一句肯定性的假事实，学生可能据此不去上课。
check("课表失败只让课表部分为空、天气失败只少一条提醒（各自 catch）",
  /\.catch\(\(\) => \{ TODAY_FAILED = true; return \[\]; \}\)/.test(S) &&
  /weatherP[\s\S]{0,240}\.catch\(\(\) => \{/.test(S));
check("课表取不到时不许说「今天没有课」",
  /TODAY_FAILED\s*\n\s*\?/.test(S) && /课表这会儿取不到/.test(S));
check("用共用的 loadWeatherLive（与地图页同一份取数逻辑）",
  /loadWeatherLive\(/.test(S));
check("每分钟刷新状态文字（下拉不会被重置）", /setInterval\(renderBody, 60000\)/.test(S));

/* ---- 饭点：下课去哪儿吃 ---- */
check("饭点窗口：中午到 13:30、晚上到 18:45",
  O.mealWindowEnd(11 * 60) === 13 * 60 + 30 && O.mealWindowEnd(17 * 60) === 18 * 60 + 45,
  String(O.mealWindowEnd(11 * 60)));
check("非饭点不提示（下午三点、深夜都不是）",
  O.mealWindowEnd(15 * 60) === null && O.mealWindowEnd(23 * 60) === null);
const mealList = [{ name: "线性代数", start: "10:05", end: "11:40" }];
check("刚下课 20 分钟内算「从这栋楼出发」",
  (O.classNearNow(mealList, 11 * 60 + 55) || {}).name === "线性代数");
check("下课一小时以上就不算了（人早走了，别再让他回教学楼）",
  O.classNearNow(mealList, 13 * 60) === null);
check("今天这个点没课 → 饭点那行整句不出现（不硬凑推荐）",
  O.mealHintHtml([], 12 * 60) === "");
// 19:00 的课在 18:30 就算「在附近」，但那节课九点才下 —— 这时候说
//   「下课后去吃饭」等于让人九点再去食堂，窗口早关了。
const hintSoon = O.mealHintHtml([{ name: "概率论", start: "19:00", end: "21:00", building: "知行楼" }], 18 * 60 + 30);
check("课还没开始：说「上课前去」，不说「下课后去」",
  /上课前去/.test(hintSoon) && !/下课后去/.test(hintSoon), hintSoon);
const hintJust = O.mealHintHtml([{ name: "线性代数", start: "10:05", end: "11:40", building: "知行楼" }], 11 * 60 + 55);
check("刚下课时仍说「下课后去」", /下课后去/.test(hintJust), hintJust);
check("推荐最近的一家（不是列表里第一家）",
  (O.nearestCanteen([119.4478, 26.0040]) || {}).name === "东区餐厅",
  JSON.stringify(O.nearestCanteen([119.4478, 26.0040])));
check("算不出路网就返回 null，不编分钟数",
  O.nearestCanteen(null) === null);
check("出发地第一项是「我的位置」，而且就是默认",
  O.originOptions()[0] === "我的位置"
    && /const TODAY_ORIGIN_DEFAULT = TODAY_ORIGIN_ME;/.test(S),
  JSON.stringify(O.originOptions()));
check("「带我去」：默认不带 from（让地图页按实时定位算），选了固定地点才带",
  S.includes('nav.html?to=${encodeURIComponent(toName)}')
    && S.includes('atMe ? "" : `&amp;from=')
    && S.includes('go=1'),
  "只写死 from=图书馆 会把起点钉死，人就不在图书馆");
// 课表里的楼名来自用户自己填的单元格，「信息楼」这种图上没有的名字一定会有。
//   若照样挂「带我去」，链接把楼名当终点带过去，地图只能回
//   「终点「信息楼」不是校园里的点位」—— 演示账号第一步就撞墙。
check("楼不在图上时不给「带我去」，换成「在地图上选终点」",
  S.includes("const picked = courseCoords(nx);")
    && S.includes('href="nav.html">在地图上选终点'),
  "不知道楼在哪儿，就别把一个必定报错的终点带过去");
// 卡片上同时有三处可点（带我去 / 去食堂 / 去安排）。主操作要**说明目的地**，
//   并且是**实心按钮**：只写「带我去」、样式又是浅色描边胶囊时，和上面
//   「下一节」那个标签几乎一样 —— 看不出是按钮，也分不清去教室还是去食堂。
check("主按钮文字带目的地（带我去<楼>）",
  /带我去\$\{escapeHtml\(toName\)\}/.test(S), "光写「带我去」，人分不清去教室还是去食堂");
check("主按钮是实心的（描边胶囊和「下一节」标签混在一起看不出是按钮）",
  /\.tn-go-primary\s*\{[^}]*background:\s*var\(--brand-fill-deep\)/.test(CSS)
  && /\.tn-go-primary\s*\{[^}]*color:\s*#fff/.test(CSS));
check("主按钮底色不用 --brand 渐变（#0891b2 上白字只有 3.68:1，不到 AA）",
  !/\.tn-go-primary\s*\{[^}]*background:\s*linear-gradient\([^)]*--brand-fill\b/.test(CSS));
check("「楼不在图上」这句要排在「我的位置」那支之前（按钮已换，别再让人点「带我去」）",
  S.indexOf("if (!picked) {") > 0 && S.indexOf("if (!picked) {") < S.indexOf("} else if (atMe) {"));

console.log("\n" + "=".repeat(60));
console.log(`  结论: ${pass} 通过 / ${fail} 失败`);
console.log("=".repeat(60) + "\n");
process.exit(fail ? 1 : 0);
