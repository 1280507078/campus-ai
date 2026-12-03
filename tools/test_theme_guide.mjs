/* 主题（白天/护眼/黑夜）与首次引导的契约测试（纯 Node，不开浏览器、不起服务）

 跑法：node tools/test_theme_guide.mjs

 为什么要有这个文件：
   这两块功能都有"改错了不报错、只在特定机器/特定路径上才暴露"的特征 ——
     ① 主题：加主题时最省事的做法是**直接写选择器覆盖**（`html[data-theme=dark] .card{...}`），
        这么写能跑，但会滚成一个没人敢动的巨型覆盖块。本文件把
        「主题块只许改令牌、不许写选择器」这条架构约束钉死。
     ② 防闪烁：那段内联脚本**必须**留在每页 <head> 里、且必须在样式表之前。
        它很容易在"整理 head"时被顺便挪走或改成外链 —— 那样不会报错
        只会让每次刷新闪一下白，很难被当成 bug 报上来。
     ③ 引导：按账号只弹一次，靠 localStorage 键；键名/前缀一旦落进
        clearUserScopedData 的清理范围，就会变成"每次刷新都弹"。

 断言界面文案前**先剥 HTML 注释**：这些文件的注释里大量引用旧词与举例，
    全文扫会把正确实现判成失败（test_plan_chat / test_term_timetable 都出现过）。
*/
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = p => fs.readFileSync(path.join(ROOT, p), "utf8");
const stripHtmlComments = s => s.replace(/<!--[\s\S]*?-->/g, "");
const stripCssComments = s => s.replace(/\/\*[\s\S]*?\*\//g, "");
const countIn = (t, sub) => t.split(sub).length - 1;

const CSS_PATH = "frontend/css/style.css";
const COMMON = "frontend/js/common.js";
const ICONS = "frontend/js/icons.js";
const ACCOUNT_HTML = "frontend/account.html";
const ACCOUNT_JS = "frontend/js/account.js";

const cssRaw = read(CSS_PATH);
const css = stripCssComments(cssRaw);
const common = read(COMMON);
const icons = read(ICONS);

const PAGES = fs.readdirSync(path.join(ROOT, "frontend"))
  .filter(f => f.endsWith(".html")).sort();

let pass = 0, fail = 0;
function check(title, cond, detail = "") {
  if (cond) { pass++; console.log(`  [PASS] ${title}${detail ? "  " + detail : ""}`); }
  else { fail++; console.log(`  [FAIL] ${title}  ${detail}`); }
}

/** 取出 `选择器 { ... }` 的块内容（不处理嵌套，本文件的用法里没有嵌套）。 */
function blockOf(text, selector) {
  const i = text.indexOf(selector + " {");
  if (i < 0) return "";
  const j = text.indexOf("}", i);
  return j < 0 ? "" : text.slice(i + selector.length + 2, j);
}

/* ============================================================
   ① 令牌层：三套主题共用的那套语义令牌必须齐
   ============================================================ */
console.log("\n--- ① 设计令牌层 ---");
const root = blockOf(css, ":root");
const NEED = [
  "--bg", "--card", "--card-2", "--card-3",
  "--ink", "--ink-soft", "--ink-faint", "--line",
  "--glass", "--glass-strong", "--glass-line", "--topbar-line", "--scrim",
  "--scroll", "--scroll-hover", "--skel-1", "--skel-2", "--on-brand",
  "--brand-soft", "--brand-soft-2", "--brand-line", "--brand-chip-bg", "--brand-chip-ink",
  "--ok-bg", "--ok-line", "--ok-ink",
  "--warn-bg", "--warn-line", "--warn-ink",
  "--danger-bg", "--danger-line", "--danger-ink",
  "--info-bg", "--info-line", "--info-ink",
  "--chip-neutral-bg", "--chip-neutral-ink",
  "--tint-planner", "--tint-emotion",
];
const missing = NEED.filter(k => !root.includes(k + ":"));
check(`:root 定义了全部 ${NEED.length} 个语义令牌`, missing.length === 0,
  missing.length ? "缺：" + missing.join(", ") : "");
check("--on-brand 是白色（彩色底上的文字，任何主题都不翻转）",
  /--on-brand:\s*#fff/.test(root));

/* ============================================================
   ② 两套主题的覆盖块
   ============================================================ */
console.log("\n--- ② 护眼 / 黑夜覆盖块 ---");
const dark = blockOf(css, 'html[data-theme="dark"]');
const eye = blockOf(css, 'html[data-theme="eye"]');
check("存在 html[data-theme=\"dark\"] 覆盖块", dark.length > 0);
check("存在 html[data-theme=\"eye\"] 覆盖块", eye.length > 0);

const CORE = ["--bg", "--card", "--ink", "--ink-soft", "--ink-faint", "--line"];
for (const [name, body] of [["黑夜", dark], ["护眼", eye]]) {
  const lack = CORE.filter(k => !body.includes(k + ":"));
  check(`${name}主题覆盖了全部核心中性令牌`, lack.length === 0,
    lack.length ? "缺：" + lack.join(", ") : "");
  const lack2 = ["--glass", "--scrim", "--brand-soft", "--ok-bg", "--warn-bg", "--danger-bg", "--info-bg"]
    .filter(k => !body.includes(k + ":"));
  check(`${name}主题覆盖了毛玻璃/遮罩/品牌淡色/四个状态色`, lack2.length === 0,
    lack2.length ? "缺：" + lack2.join(", ") : "");
  // 架构守卫：主题块里只许出现令牌声明，出现 `{` 就说明写了嵌套选择器
  check(`${name}主题块里**只有令牌**、没有选择器覆盖`, !body.includes("{") && !body.includes("}"),
    body.includes("{") ? "块里出现了嵌套选择器" : "");
  const nonToken = body.split(";").map(s => s.trim())
    .filter(s => s && !s.startsWith("--"));
  check(`${name}主题块的每条声明都是令牌（--xxx: …）`, nonToken.length === 0,
    nonToken.length ? "多出：" + nonToken.slice(0, 2).join(" | ") : "");
}
check("color-scheme 跟随主题（否则日期选择器/下拉还是白面板）",
  /html\[data-theme="dark"\]\s*\{\s*color-scheme:\s*dark/.test(css));

/* ============================================================
   ③ 硬编码颜色迁移（这是黑夜模式能不能成立的前提）
   ============================================================ */
console.log("\n--- ③ 硬编码表面色已迁到令牌 ---");
// 锚点**不能**用那条注释（`/* ---------- 基础 ---------- */`）——
//    上面已经把 css 的注释剥掉了，用注释当锚点会 indexOf 得到 -1、
//    slice(-1) 只剩最后一个字符，后面三条断言会全部假失败。
const afterTokens = css.slice(css.indexOf("* { box-sizing: border-box; }"));
const bgWhite = afterTokens.match(/background:\s*#fff\b/g) || [];
// 允许剩下的两类，都是**彩色实底上的白点**（跟着主题翻就没对比度了）：
//   ① 主视觉轮播的当前页白点（.hero-dot.is-active:before）
//   ② 「显示小Y」开关的圆钮（.y-switch label:after，轨道是 --brand-fill）
check("令牌区之后只剩主视觉白点 + 开关圆钮这两处 `background: #fff`",
  bgWhite.length === 2, "还剩 " + bgWhite.length + " 处");
check("开关圆钮保持 #fff（彩底白点，不随主题翻）",
  /\.y-switch label::after \{[^}]*background: #fff/.test(afterTokens));
check("mask-image 里的 #000 保持原样（改掉会让遮罩失效）",
  countIn(afterTokens, "mask-image: linear-gradient(90deg, transparent 0, #000") === 2);
// 白点改由 :before 绘制：按钮本体放大到 34×44 只为扩大点击热区（WCAG 2.5.8），
// 视觉圆点仍在 :before 上，颜色仍然是 #fff（这一处永远不跟主题翻转）。
check("主视觉上的白点（.hero-dot）保持 #fff",
  afterTokens.includes(".hero-dot.is-active::before { width: 18px; background: #fff; }"));
check("彩色底上的白字仍写 color: #fff（不能跟着主题翻）",
  countIn(afterTokens, "color: #fff") >= 12);
check("顶栏毛玻璃走 --glass", /\.topbar\s*\{[\s\S]*?background:\s*var\(--glass\)/.test(css));

/* ============================================================
   ④ 顶栏高度契约（加控件最容易在这里出错）
   ============================================================ */
console.log("\n--- ④ 顶栏高度契约 ---");
const tbBreaks = [
  [/@media \(max-width: 780px\) \{\s*:root \{ --topbar-h: 92px; \}/, "641~780px 折两行 -> 92px"],
  [/@media \(max-width: 640px\) \{\s*:root \{ --topbar-h: 96px; \}/, "<=640px -> 96px"],
  [/@media \(max-width: 381px\) \{\s*:root \{ --topbar-h: 96px; \}/, "<=381px -> 96px"],
];
for (const [re, label] of tbBreaks) check("--topbar-h 断点：" + label, re.test(css));
check("窄屏主题开关是绝对定位（不参与导航行宽度分配，否则必然多折一行）",
  /@media \(max-width: 640px\) \{\s*\.theme-switch \{ position: absolute/.test(css));

/* ============================================================
   ⑤ 切换器 + 持久化
   ============================================================ */
console.log("\n--- ⑤ 主题切换器 ---");
check("common.js 定义了 THEME_KEY = \"theme\"", /const THEME_KEY = "theme";/.test(common));
for (const id of ['id: "auto"', 'id: "light"', 'id: "eye"', 'id: "dark"']) {
  check("THEMES 含 " + id, common.includes(id));
}
for (const fn of ["getThemeSetting", "resolveTheme", "systemPrefersDark", "applyTheme", "setTheme",
                  "themeSwitchHtml", "syncThemeUI", "mountThemeSwitch", "watchSystemTheme"]) {
  check(`实现了 ${fn}()`, new RegExp(`function ${fn}\\(`).test(common));
}
/* 跟随系统：默认档是 auto，且系统偏好变了要实时跟随（但只在 auto 档生效）
*/
check("auto 是默认档（没存过偏好就跟随系统）",
  /return THEMES\.some\(x => x\.id === t\) \? String\(t\) : "auto";/.test(common));
check("resolveTheme 会把 auto 解析成 dark / light",
  /if \(s !== "auto"\) return s;[\s\S]{0,60}systemPrefersDark\(\) \? "dark" : "light"/.test(common));
check("监听了 prefers-color-scheme 的变化",
  /mq\.addEventListener\("change", on\)/.test(common));
check("系统偏好变化只在 auto 档生效（显式选过的主题不被系统改掉）",
  /if \(getThemeSetting\(\) !== "auto"\) return;/.test(common));
check("icons.js 加了「跟随系统」图标", /\bcontrast:\s*`/.test(icons));
// 联合类型必须覆盖全部图标名：加了个图标却忘了往 @param 里补一个 `|"xxx"`，
//   编辑器和 tsc 就会把合法的 icon("xxx") 报成参数类型错误 —— 加 food 时遇到过。
//   所以这里**反过来**从 PATHS 里点名，逐个核对联合类型里有没有。
const iconUnion = /@param \{([^}]*)\}\s*name/.exec(icons);
const iconKeys = [...icons.matchAll(/^ {4}([a-z][a-z0-9]*):\s*`/gm)].map((m) => m[1]);
const iconMissing = iconUnion
  ? iconKeys.filter((n) => !iconUnion[1].includes(`"${n}"`))
  : ["未找到 @param 联合类型"];
check(`icons.js 的 @param 联合类型覆盖全部 ${iconKeys.length} 个图标名`,
  iconMissing.length === 0, iconMissing.join(", "));
check("renderTopbar 把开关渲染进顶栏", common.includes("${themeSwitchHtml()}"));
check("renderTopbar 插完顶栏后给开关接线", /mountThemeSwitch\(\);\s*\n/.test(common) ||
  common.includes("mountThemeSwitch();"));
check("icons.js 加了月亮图标（黑夜）", /\bmoon:\s*`/.test(icons));
check("icons.js 加了叶子图标（护眼）", /\bleaf:\s*`/.test(icons));
check("icon() 的类型联合里有 moon / leaf",
  /\|"moon"\|"leaf"\}/.test(icons) || icons.includes('|"moon"|"leaf"'));
// 反向守卫：主题是浏览器级偏好，不能进账号清理名单
const scoped = blockOf(common, "function clearUserScopedData()");
check("主题键不在 clearUserScopedData 的清理前缀里（否则换账号主题被重置）",
  !scoped.includes('"theme_') && !scoped.includes('"theme"') &&
  !/startsWith\("theme/.test(scoped));
check("引导键也不在清理前缀里",
  !scoped.includes("guide_seen") && !/startsWith\("guide/.test(scoped));

/* ============================================================
   ⑥ 防闪烁：每页 head 里都要有、且在样式表之前
   ============================================================ */
console.log("\n--- ⑥ 防闪烁内联脚本 ---");
// 新增 feedback.html / admin-data.html / emotion-trend.html（13 -> 16）。
// 这个数字是**故意写死**的：多出来的页面必须有人确认它是故意加的，
// 而不是某个脚本误生成的文件。
// 找回密码独立成页：forgot.html
// 失物招领三页与管理员主页：lostfound.html / admin-home.html / admin-lostfound.html
// admin.html 留成跳板（既有链接不撞 404），
//   所以这里多算一页（22 -> 23）。跳板同样要有防闪烁脚本：跳过去之前也会闪。
check(`frontend 下有 ${PAGES.length} 个页面`, PAGES.length === 23);
for (const f of PAGES) {
  const s = read("frontend/" + f);
  const hasInline = /localStorage\.getItem\("theme"\)/.test(s);
  const styleAt = s.indexOf('href="css/style.css');
  const inlineAt = s.indexOf('localStorage.getItem("theme")');
  check(`${f} 的 head 里有防闪烁脚本`, hasInline);
  if (hasInline && styleAt >= 0) {
    check(`   ${f} 的脚本排在样式表之前`, inlineAt >= 0 && inlineAt < styleAt);
  }
  // 内联脚本也要认「跟随系统」，否则系统深色的人刷新时会先闪一下浅色
  check(`${f} 的内联脚本含 prefers-color-scheme`,
    /prefers-color-scheme:\s*dark/.test(s));
}

/* ============================================================
   ⑦ 首次引导
   ============================================================ */
console.log("\n--- ⑦ 首次引导 ---");
check("定义了 GUIDE_KEY = \"guide_seen\"", /const GUIDE_KEY = "guide_seen";/.test(common));
for (const fn of ["guideSeenKey", "guideDone", "markGuideDone", "guideSteps",
                  "showGuide", "maybeShowGuide"]) {
  check(`实现了 ${fn}()`, new RegExp(`function ${fn}\\(`).test(common));
}
check("引导按**账号**记（键里带 uid，换账号会再看一遍）",
  /const who = u && \(u\.id != null \? u\.id : u\.username\)/.test(common) &&
  /GUIDE_KEY \+ "_" \+ String\(who/.test(common));
check("renderTopbar 里会触发 maybeShowGuide(active)", common.includes("maybeShowGuide(active)"));
check("未登录不引导", /function maybeShowGuide\(active\) \{\s*\n\s*if \(!getToken\(\)\) return;/.test(common));
// 只拦「刚登录后的那一屏」。每页都拦的写法会把带 token 直开页面的场景
//   （书签 / 自动化测试 / 从别处跳进来）一起挡住，会让既有测试
//   在第一次点击时就 timeout（guide-mask intercepts pointer events）。
check("引导只在「刚登录/注册后的一次会话」里弹", common.includes('const FRESH_LOGIN_KEY = "campus_fresh_login";'));
check("实现了 markFreshLogin()", /function markFreshLogin\(\)/.test(common));
check("maybeShowGuide 里以「刚登录」时间戳做闸门（有有效期）",
  /stamp = Number\(sessionStorage\.getItem\(FRESH_LOGIN_KEY\) \|\| 0\)/.test(common) &&
  /age < GUIDE_FRESH_MS/.test(common));
check("闸门用完即清（导航到下一页不会再弹）",
  /sessionStorage\.removeItem\(FRESH_LOGIN_KEY\)/.test(common));
const loginJs = read("frontend/js/login.js");
check("三条登录路径（登录 / 注册 / 扫码）都打了标记",
  countIn(loginJs, "markFreshLogin()") === 3,
  "只有 " + countIn(loginJs, "markFreshLogin()") + " 处");
check("有防重入守卫（刷新顶栏不会叠出第二层引导）",
  common.includes('if (document.querySelector(".guide-pop")) return true;'));
check("引导文案经过 escapeHtml（不直接拼进 innerHTML）",
  common.includes("escapeHtml(s.title)") && common.includes("escapeHtml(s.text)"));
check("支持 Esc 关闭", /if \(e\.key === "Escape"\) \{ finish\(\); return; \}/.test(common));
check("引导步骤指向的都是真实存在的页面",
  common.includes('nav a[href="planner.html"]') &&
  common.includes('nav a[href="emotion-trend.html"]') &&
  common.includes('nav a[href="nav.html"]') &&
  common.includes("#theme-switch .theme-btn") &&
  common.includes("nav a.user"));

/* 重播入口长在「我的」页，但四步导览里的功能卡只长在首页上 ——
   站在「我的」页直接 showGuide()，三步都指不到，会整体退化成指顶栏，
   看起来像「引导只围着这一页转」。所以重播要跳回首页再放。 */
check("重播引导回首页（管理员回管理主页）",
  /\(u\.is_admin \? "admin-home\.html" : "index\.html"\) \+ "\?guide=1"/.test(read(ACCOUNT_JS)));
check("?guide=1 跳过「这个账号看过」的闸门",
  /if \(sp\.get\("guide"\) === "1"\)/.test(common) &&
  /if \(!replay && guideDone\(\)\) return;/.test(common));
check("重播参数播完即抹（刷新不会又弹）",
  /sp\.delete\("guide"\)/.test(common) &&
  /history\.replaceState\(null, "", location\.pathname/.test(common));

/* 管理端那套：顶栏只有「数据 / 反馈」，用户导览的功能卡一个都不在 ——
   整段跳过时，管理员既看不到引导、guide_seen_at 也永远是空。
   所以两套步骤并存，管理员登录后照样弹一次并写库。
*/
check("管理员不再被整段跳过（maybeShowGuide 里没有 is_admin 早退）",
  !/if \(me && me\.is_admin\) return;/.test(common));
check("管理端有自己的步骤（数据 / 趋势 / 反馈）",
  common.includes('nav a[href="admin-data.html"]') &&
  common.includes('nav a[href="admin-feedback.html"]') &&
  common.includes('[data-guide="admin-trend"]'));
check("管理端页面认得出来（GUIDE_PAGES 里有 admin-data.html / admin-feedback.html）",
  /"admin-data\.html": "admin"/.test(common) &&
  /"admin-feedback\.html": "admin-feedback"/.test(common));
check("数据大屏「近 7 天走势」卡带 data-guide（框整张卡，不只框画布）",
  read("frontend/admin-data.html").includes('data-guide="admin-trend"'));
check("账号页对管理员保留「使用引导」卡（只收起反馈卡）",
  /const fbCard = el\("card-feedback"\);/.test(read(ACCOUNT_JS)) &&
  countIn(read(ACCOUNT_JS), '"card-guide"') === 0);
// 用 search 而不是 indexOf 找函数头：起签名是 `guideSteps(page)`
//    （管理员主页与数据大屏各一套步骤），写死 `guideSteps()` 会返回 -1，
//    切片变成空串，下面那条「时间表」断言就会假红。
const gsStart = common.search(/function guideSteps\(/);
// 只用 "\n}" 收尾，不再带第三个 "\n"：这个仓库的行尾并不统一（有 CRLF 也有 LF）
//    一旦匹配不上就会退化成"从 guideSteps 一路截到文件末尾"，把后面注释里的词也算进来 ——
//    就因此假报了一次「引导文案含课表」。
const gsEnd = common.indexOf("\n}", gsStart);
const guideText = common.slice(gsStart, gsEnd > gsStart ? gsEnd : gsStart + 2000);
check("引导里这个功能叫「时间表」（界面口径）", guideText.includes("时间表导入一次"));
check("引导文案不含「课表」", countIn(guideText, "课表") === 0);
check("引导文案不含「评委」", countIn(guideText, "评委") === 0);
// 管理员登录落的是 admin-home，引导却还指着数据大屏的 #ad-kpis，
// 结果整份引导退化成「只指顶栏」。现在两页各有一套，锚点必须落在自己页上。
check("管理员主页有独立引导标识（不再借用数据大屏那套）",
  /"admin-home\.html": "admin-home"/.test(common));
check("管理员主页的引导等趋势卡出来再弹（否则「近 7 天」那步退化）",
  /"admin-home": \(\) => \{/.test(common) &&
  common.slice(common.indexOf('"admin-home": () => {'), common.indexOf('"admin-home": () => {') + 260)
    .includes("#ah-trend"));
check("管理员主页的引导三步落在主页元素上（数字 / 入口 / 近 7 天）",
  ["admin-overview", "admin-entries", "admin-trend", "#ah-stats", "#ah-trend"]
    .every((k) => guideText.includes(k)) && /page === "admin"/.test(guideText));

/* 普通用户这套：4 步、讲"先做什么"而不是复述卡片文案。
   主题和账号合成一步 —— 两件都是设置项，各占一屏会把导览拖成 7 步。 */
check("普通用户 4 步：学业规划 / 情绪陪伴 / 天气与地图 / 主题与账号",
  ["title: \"学业规划\"", "title: \"情绪陪伴\"", "title: \"天气与地图\"", "title: \"主题与账号\""]
    .every((t) => guideText.includes(t)));
check("第一步给的是动作（先导入时间表），不是功能清单",
  /先把时间表导入一次/.test(guideText));
check("主题与账号合在一步里（不再各占一屏）",
  guideText.includes("title: \"主题与账号\"") &&
  guideText.includes("重看这份引导"));

/* 气泡位置：上下都放不下时（320×568 + 高卡片）贴空间大的一侧，
   不能盖住卡片标题 —— 盖住了聚光灯里的东西等于没看见。 */
check("气泡上下都放不下时贴视口边缘（不盖卡片标题）",
  /\(vh - r\.bottom\) >= r\.top \? vh - ph - M : M/.test(common));
check("气泡位置兜底夹在视口内",
  /Math\.max\(M, vh - ph - M\)/.test(common));
/* 读屏：每换一步焦点收到气泡上，标题/正文挂成可访问名与描述 */
check("每步把焦点给气泡本身（否则读屏只念「下一步」）",
  common.includes("pop.tabIndex = -1") && common.includes("pop.focus({ preventScroll: true })"));
check("气泡有动态可访问名与正文描述",
  /setAttribute\("aria-label", "新手引导 · " \+ s\.title\)/.test(common) &&
  common.includes('setAttribute("aria-describedby", "guide-text")'));
check("气泡有高度上限（小屏长文案不把「下一步」顶出屏幕）",
  /\.guide-pop \{[^}]*max-height: calc\(100vh - 16px\)/.test(css));

const acctHtml = stripHtmlComments(read(ACCOUNT_HTML));
check("账号页有「重新观看引导」按钮", acctHtml.includes('id="btn-replay-guide"'));
// 只框住**新增的那张卡片**（标题 + 说明都在按钮之前）。
// 窗口不能往后再开太宽：下面紧接着就是注销卡片，
//    它那句「账号下的全部课表…」是**数据描述**、口径没问题
//    （术语统一只覆盖学习规划那三个子页），一起扫会把正确实现判成失败。
const btnAt = acctHtml.indexOf('id="btn-replay-guide"');
const guideCard = acctHtml.slice(Math.max(0, btnAt - 520), btnAt + 110);
check("新增的引导卡片文案不含「课表」", countIn(guideCard, "课表") === 0,
  countIn(guideCard, "课表") ? "卡片里出现了「课表」" : "");
check("account.js 给重播按钮接了线（跳首页带 ?guide=1 重播）",
  /btn-replay-guide[\s\S]*\?guide=1/.test(read(ACCOUNT_JS)));

/* ============================================================
   ⑧ 反向守卫：这次的改动不许碰坏老东西
   ============================================================ */
console.log("\n--- ⑧ 反向守卫 ---");
check("顶栏仍然是那 4 个一级入口（没被主题开关挤掉）",
  common.includes(">主页</a>") && common.includes(">学业规划</a>") &&
  common.includes(">情绪陪伴</a>") && common.includes(">地图导航</a>"));
check("顶栏导航样式没被主题开关的样式污染（.topbar nav a 仍是胶囊）",
  /\.topbar nav a \{\s*\n\s*color: var\(--ink-soft\); font-size: 14px/.test(css));
check("引导的「下一步」是彩底白字（跟着主题翻会看不清）",
  /\.guide-next \{\s*\n\s*color: #fff;/.test(css));
check("主题块里没有把 --on-brand 改成非白",
  !/--on-brand:\s*(?!fff)/.test(dark) && !/--on-brand:\s*(?!fff)/.test(eye));
check("样式表没有出现空 var()", countIn(css, "var()") === 0);

/* ============================================================
   ⑨ 无障碍（landmark / 可访问名 / 焦点 / 键盘可达）
   ============================================================ */
console.log("\n--- ⑨ 无障碍 ---");
const htmlAll = PAGES.map(f => [f, stripHtmlComments(read("frontend/" + f))]);

// ① main landmark（跳转链接的落点）
for (const [f, s] of htmlAll) {
  const n = countIn(s, "<main");
  check(`${f} 有且只有一个 <main> landmark`, n === 1, "实际 " + n + " 个");
  check(`   ${f} 的 <main> 带 id="main"`, s.includes('<main id="main"'));
}

// ② 可见表单控件都要有可访问名
const unlabeled = [];
for (const [f, s] of htmlAll) {
  const forIds = new Set((s.match(/<label[^>]*\bfor="[^"]+"/g) || [])
    .map(x => x.replace(/.*for="([^"]+)".*/, "$1")));
  for (const m of s.matchAll(/<(input|select|textarea)\b([^>]*)>/g)) {
    const a = m[2];
    if (/type="(hidden|file)"/.test(a)) continue;   // 隐藏控件 / 由可见按钮触发
    const idm = a.match(/\bid="([^"]+)"/);
    if (!((idm && forIds.has(idm[1])) || a.includes("aria-label"))) {
      unlabeled.push(`${f} <${m[1]}${a.slice(0, 34)}…>`);
    }
  }
}
check("所有可见表单控件都有 label[for] 或 aria-label", unlabeled.length === 0,
  unlabeled.slice(0, 3).join(" | "));

// ③ label 必须带 for（此处修掉 12 处"有 label 但没关联"）
let noFor = 0;
for (const [, s] of htmlAll) {
  for (const m of s.matchAll(/<label\b([^>]*)>/g)) if (!m[1].includes("for=")) noFor++;
}
check("所有 <label> 都带 for 属性（否则屏幕阅读器读不出字段名）", noFor === 0,
  "还有 " + noFor + " 个缺 for");

// ④ 图片：本项目图片**全部**是 CSS 背景，没有 <img> —— 所以 alt 不适用。
//    这条是反向守卫：哪天有人塞了裸 <img> 却没写 alt，这里会亮。
const imgCount = htmlAll.reduce((n, [, s]) => n + countIn(s, "<img"), 0)
  + countIn(common, "<img") + countIn(icons, "<img");
check("全站没有裸 <img>（图片走 CSS 背景 + 卡片文字，装饰图不需 alt）",
  imgCount === 0, "发现 " + imgCount + " 个 <img>");

// ⑤ 非语义可点元素必须可聚焦
const clickFiles = ["frontend/index.html", "frontend/planner.html",
  "frontend/js/quiz/quiz-run.js", "frontend/js/nav.js", "frontend/js/planner-timetable.js"];
const unfocusable = [];
for (const f of clickFiles) {
  const s = read(f);
  for (const m of s.matchAll(/<(div|span)\b([^>]*\bonclick\b[^>]*)>/g)) {
    if (!m[2].includes("role=") || !m[2].includes("tabindex=")) unfocusable.push(f);
  }
}
check("所有 div/span+onclick 都带 role 与 tabindex（键盘 Tab 得到）",
  unfocusable.length === 0, unfocusable.join(", "));

// ⑥ 统一键盘激活层
check("common.js 有统一键盘激活（Enter/空格 等价 click）",
  /function bindKeyboardActivation\(\)/.test(common) && /el\.click\(\);/.test(common));
check("键盘激活不对真按钮/真链接重复触发（否则会点两次）",
  /tag === "BUTTON" \|\| tag === "A"/.test(common));

// ⑦ 跳到主要内容
check("有「跳到主要内容」链接的样式", /\.skip-link\s*\{/.test(css));
check("跳转链接由 renderTopbar 注入且指向 #main",
  common.includes("skip-link") && common.includes('href = "#main"'));
check("跳转链接插在顶栏之前（Tab 第一下就落在它上面）",
  common.indexOf("document.body.prepend(skip)") > common.indexOf("document.body.prepend(bar)"));

// ⑧ 焦点可见
check("有全局 :focus-visible 兜底（只覆盖按钮/圆点/卡片会漏）",
  css.includes(":where(a, button, input, select, textarea, summary, [tabindex]):focus-visible"));
check("全局焦点样式用 :where() 压成 0 权重，不覆盖组件自己的光环",
  /:where\(a, button, input, select, textarea, summary, \[tabindex\]\):focus-visible/.test(css));

/* ============================================================
   ⑩ 对比度（直接算令牌，不依赖浏览器）
   ------------------------------------------------------------
   为什么把它做成断言：文字颜色是"调一调就好"的东西，最容易在改主题时
   顺手调浅 —— 而对比度不足**不会报错、不会白屏**，只有低视力用户受影响，
   极难被自己发现。实测会抓到 `--ink-faint` 在白底上只有 3.04:1
   （AA 要求正文 ≥4.5:1），三套主题都不达标。
   ============================================================ */
console.log("\n--- ⑩ 对比度（WCAG AA）---");

function lumOf(h) {
  const s = h.replace("#", "");
  const full = s.length === 3 ? s.split("").map(c => c + c).join("") : s;
  const [r, g, b] = [0, 2, 4].map(i => parseInt(full.slice(i, i + 2), 16) / 255);
  const f = v => (v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4));
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}
function contrast(a, b) {
  const la = lumOf(a), lb = lumOf(b);
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}
/** 从某个令牌块里取 hex 值（取不到就返回 null）。 */
function tok(block, name) {
  const m = block.match(new RegExp(name.replace(/[-]/g, "\\-") + ":\\s*(#[0-9a-fA-F]{3,8})"));
  return m ? m[1] : null;
}

const THEME_TOKENS = [
  ["白天", root],
  ["护眼", eye],
  ["黑夜", dark],
];
const TEXT_LEVELS = [["正文", "--ink"], ["次要", "--ink-soft"], ["注释", "--ink-faint"]];
const SURFACES = ["--bg", "--card", "--card-2"];
for (const [themeName, block] of THEME_TOKENS) {
  let worst = { r: 99, desc: "" };
  for (const [lvlName, lvlTok] of TEXT_LEVELS) {
    const fg = tok(block, lvlTok);
    if (!fg) { check(`${themeName} 取到令牌 ${lvlTok}`, false); continue; }
    for (const sTok of SURFACES) {
      const bg = tok(block, sTok) || tok(root, sTok);
      if (!bg) continue;
      const r = contrast(fg, bg);
      if (r < worst.r) worst = { r, desc: `${lvlName}${fg} on ${sTok}${bg}` };
    }
  }
  check(`${themeName}主题：正文/次要/注释在三种表面上对比度均 ≥4.5:1`,
    worst.r >= 4.5, `最差 ${worst.desc} = ${worst.r.toFixed(2)}:1`);
}
// 反向守卫：注释色不许又调浅回去
check("--ink-faint 三套主题都不是「太浅的灰」",
  !/--ink-faint:\s*#8b94a8/.test(css) && !/--ink-faint:\s*#88917b/.test(css) &&
  !/--ink-faint:\s*#7b85a0/.test(css));

/* ============================================================
   主题按钮的图标变形（morphicons，vendored）
   ------------------------------------------------------------
   这块的失败方式很隐蔽：vendor 里的 chunk 名是**哈希**的，删/换文件时
   dom.js 的 import 会 404，而按钮只是"不变形了"——页面一切正常，
   没人会报这个 bug。所以这里钉三件事：
     · 每个用顶栏的页面都挂了模块脚本；
     · vendor 里 dom.js 依赖的四个 chunk 一个不少；
     · 三个图标常量都在（太阳/月亮/叶子），别让人顺手删一个。
   ============================================================ */
console.log("\n--- 主题按钮变形（morphicons）---");
import { existsSync } from "node:fs";
const MORPH_JS = "frontend/js/theme-morph.js";
check("theme-morph.js 存在", existsSync(path.join(ROOT, MORPH_JS)));
const morphSrc = read(MORPH_JS);
check("三个可变形图标都在（sun / moon / leaf）",
  /sun:/.test(morphSrc) && /moon:/.test(morphSrc) && /leaf:/.test(morphSrc));
check("用的是 Lucide IconNode 格式（[\"path\", { d }]），不是裸 d 串",
  /\[\["path", \{ d:/.test(morphSrc), "裸 d 串在 DOM 层会抛 icon is not iterable");
check("尊重系统「减少动态效果」", /reducedMotion: "user"/.test(morphSrc));

const vendorOk = ["dom.js", "normalize-CYnN3Npw.js", "resample-CXlaZ5ZQ.js",
  "spring-B_P92nf6.js", "region-BjECuWZR.js"].every(f =>
  existsSync(path.join(ROOT, "frontend/vendor/morphicons", f)));
check("vendor/morphicons 的 5 个文件齐全（少一个 = import 404，按钮静默不动）", vendorOk);
check("LICENSE 一起带着（MIT，不能只拷代码）",
  existsSync(path.join(ROOT, "frontend/vendor/morphicons/LICENSE")));

const pages = fs.readdirSync(path.join(ROOT, "frontend")).filter(f => f.endsWith(".html"));
const withCommon = pages.filter(f => /js\/common\.js/.test(read("frontend/" + f)));
const withoutMorph = withCommon.filter(f => !/js\/theme-morph\.js/.test(read("frontend/" + f)));
check(`用了顶栏的 ${withCommon.length} 个页面都挂了变形模块`, withoutMorph.length === 0,
  withoutMorph.join(" "));
check("模块脚本带 ?v=（否则换版后浏览器缓存旧文件）",
  withCommon.every(f => /theme-morph\.js\?v=\d/.test(read("frontend/" + f))));

/* ============================================================
   主题切换的过渡（View Transition）
   ------------------------------------------------------------
   主题切换要慢：硬切是整屏白闪，眼睛难受。这里钉住三件事：
     · 走的是 startViewTransition（画面级混合），**不是**逐属性 transition
       —— 逐属性验证背景 0.6s 变完、文字只走 10%，中间「深底深字」更糟；
     · 时长 ≥ .6s，「缓慢」是需求，不是审美偏好；
     · 没有 View Transition 的浏览器直接切，不许留半套 CSS 过渡。
   ============================================================
*/
console.log("\n--- 主题切换的过渡 ---");
const commonSrc = read("frontend/js/common.js");
check("主题切换走 startViewTransition（画面级混合）",
  /startViewTransition/.test(commonSrc));
check("切换瞬间挂 .theme-vt 类，动画只在那段时间生效", /theme-vt/.test(commonSrc));
check("没有 VT 就直切，不退回逐属性过渡（那条路会「深底深字」）",
  !/theme-fade/.test(commonSrc) && !/theme-fade/.test(cssRaw));
check("动画时长 ≥ .6s（用户要的是缓慢，不是默认 250ms）",
  /theme-vt-in\s+\.[6-9]\d*s/.test(cssRaw), "现在写的是 " + (cssRaw.match(/theme-vt-in\s+([^;]+)/) || [,"?"])[1]);
check("body 撑满视口（否则短页面底部会露出一条异色接缝）",
  /body\s*\{[^}]*min-height:[ ]*100vh/.test(css),
  "实测过：body 高度 = 内容高（461 < 540），下方 79px 露出 html 白底");
check("深色 / 护眼主题补回 background-attachment: fixed（简写会重置成 scroll）",
  /html\[data-theme="dark"\] body[^{]*\{[^}]*background-attachment:[ ]*fixed/.test(css) &&
  /html\[data-theme="eye"\] body[^{]*\{[^}]*background-attachment:[ ]*fixed/.test(css));
check("空态文案不跟着宽屏限宽（否则文字会整块偏左）",
  // 用去过注释的 css：注释里就有「.empty p … 72ch」这段说明，用原文会自匹配
  !/\.empty p[^{}]*\{[^}]*max-width:[ ]*72ch/.test(css),
  "⊘ .empty 是 text-align:center 的，p 被压窄后块本身仍从左排起");

/* ---------- 窄屏栅格的「裸 1fr」 ----------
   裸 1fr 的最小宽 = min-content：卡片里装 ECharts 画布时，画布会保留上一档的
   像素宽（验证 700→560 时还是 642px），单列被顶成 668px、整页横向滚。
   只有「桌面打开后缩小窗口」才复现，直接用小屏打开一切正常 —— 所以别靠肉眼。
*/
check("管理端单列断点用 minmax(0, 1fr)，不许裸 1fr（图表会把栅格撑破）",
  /\.adm-grid\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)/.test(css) &&
  /\.adm-kpis\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)/.test(css));

/* ============================================================ */
console.log("\n" + "=".repeat(60));
console.log(`  结论: ${pass} 通过 / ${fail} 失败`);
console.log("=".repeat(60) + "\n");
process.exit(fail ? 1 : 0);
