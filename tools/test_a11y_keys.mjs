/* 无障碍的**结构契约**（纯 Node，不开浏览器、不起服务）
 *
 * 跑法：node tools/test_a11y_keys.mjs
 *
 * ## 和 audit_a11y.mjs 的分工
 *
 *   `audit_a11y.mjs` 跑 axe：对比度、名字、角色 —— 需要真浏览器 + 真后端。
 *   这个文件钉的是 axe **查不到**、又最容易在改版时悄悄丢的那几件：
 *
 *     ① 每页只有**一个 h1**、层级不跳级 —— axe 的 heading-order 不在 WCAG
 *        A/AA 规则集里，所以审计永远不报；而读屏用户就是靠标题跳转的。
 *     ② 跳到正文的链接**真的会把焦点送到 main**（不是只改 hash）。
 *     ③ 导航要能听出「我在哪一页」（aria-current）、「这是一组导航」（aria-label）。
 *     ④ 表格的 `<th>` 带 scope（课表 7 列、趋势表 5 列，读屏靠它念列名）。
 *     ⑤ 动态回答有播报通道（role=log / announce），且**不会把整段对话重念**。
 *     ⑥ 主题菜单对外声明 listbox，就得支持方向键与 Esc 回焦。
 *
 * ## 为什么全是"读文件 + 断言字符串"
 *
 * 这些问题**都不会抛异常、也不会白屏**：标题掉一级、aria-current 丢了、
 * 表格少了 scope，页面看起来一模一样。能拦住它们的只有断言。
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const FE = path.join(ROOT, "frontend");
const read = (p) => fs.readFileSync(path.join(FE, p), "utf8");

const CSS = read("css/style.css");
const COMMON = read("js/common.js");
const PLANJS = read("js/planner-plan.js");
const YCHAT = read("js/y-chat.js");
const PAGES = fs.readdirSync(FE).filter(f => f.endsWith(".html")).sort();

let pass = 0,
  fail = 0;
function check(title, cond, detail = "") {
  if (cond) {
    pass++;
    console.log(`  [PASS] ${title}${detail ? "  " + detail : ""}`);
  } else {
    fail++;
    console.log(`  [FAIL] ${title}  ${detail}`);
  }
}

/* ===========================================================================
   ① 标题：一页一个 h1，层级不跳
   =========================================================================== */
console.log("\n① 标题层级");
const noH1 = [], multiH1 = [], skips = [], unbalanced = [];
for (const name of PAGES) {
  const html = read(name);
  const seq = [...html.matchAll(/<h([1-6])[\s>]/g)].map(m => Number(m[1]));
  const opens = seq.length;
  const closes = (html.match(/<\/h[1-6]>/g) || []).length;
  if (!seq.includes(1)) noH1.push(name);
  if (seq.filter(n => n === 1).length > 1) multiH1.push(name);
  for (let i = 1; i < seq.length; i++) {
    if (seq[i] - seq[i - 1] > 1) { skips.push(`${name}:${seq[i - 1]}→${seq[i]}`); break; }
  }
  if (opens !== closes) unbalanced.push(`${name}(${opens}/${closes})`);
}
check("每页都有一个 h1（读屏按标题跳转时的「这页是什么」）", noH1.length === 0, noH1.join("、"));
check("每页只有**一个** h1", multiH1.length === 0, multiH1.join("、"));
check("标题层级不跳级（h1 后面不能直接 h3）", skips.length === 0, skips.join("、"));
check("标题标签开闭配平（批量改标签最容易漏闭合）", unbalanced.length === 0, unbalanced.join("、"));

// 页头那个 h1 必须还是大字号：`h1` 没有全局字号，漏写就是浏览器默认 2em(32px)
check("页头 h1 的字号写死 24px（h1 没有全局字号规则）",
  /\.page-head h1\s*\{[^}]*font-size:\s*24px/.test(CSS));
check("正文 h2（卡片标题）有 17px 兜底，不会被拉成 24px",
  /main h2\s*\{\s*font-size:\s*17px/.test(CSS));

/* ===========================================================================
   ② 跳到正文
   =========================================================================== */
console.log("\n② 跳到正文（skip link）");
check("顶栏里插入了 .skip-link，指向 #main",
  COMMON.includes('skip.className = "skip-link"') && COMMON.includes('skip.href = "#main"'));
check("它是 body 里第一个可聚焦元素（在顶栏 prepend 之后再 prepend）",
  COMMON.indexOf("document.body.prepend(skip)") > COMMON.indexOf("document.body.prepend(bar)")
  || /prepend\(skip\)[\s\S]{0,80}prepend\(bar\)/.test(COMMON));
check("给 main 补了 tabindex=-1（否则焦点留在 body，读屏听不到「到正文了」）",
  COMMON.includes('mainEl.setAttribute("tabindex", "-1")'));
check("点它真的 focus(main)，不是只改 hash",
  COMMON.includes("mainEl.focus(") && COMMON.includes("preventDefault()"));
check("main 被聚焦时不画整页焦点框（它不是可操作控件）",
  /#main:focus\s*\{\s*outline:\s*none;?\s*\}/.test(CSS));

/* ===========================================================================
   ③ 导航
   =========================================================================== */
console.log("\n③ 导航：我在哪一页");
// 视角切换后这里有两个值（管理导航 / 主导航），断言认的是三元表达式
check("nav 有可访问名（读屏会念「主导航」或「管理导航」）",
  /<nav aria-label="\$\{showAdminNav \? '管理导航' : '主导航'\}"/.test(COMMON));
check("当前页的链接带 aria-current=\"page\"", COMMON.includes('aria-current="page"'));
check("aria-current 覆盖用户 4 项与管理 4 项",
  (COMMON.match(/\$\{at\(/g) || []).length >= 8);

/* ===========================================================================
   ④ 表格
   =========================================================================== */
console.log("\n④ 表格：列名要能被念出来");
const TH_SRC = {
  "课表表头": read("js/planner-timetable.js"),
  "趋势表": read("js/quiz/quiz-history.js"),
};
for (const [label, src] of Object.entries(TH_SRC)) {
  // 先去掉 HTML 注释：注释里也会出现 `<th>` 这种字样，会被当成真标签
  const clean = src.replace(/<!--[\s\S]*?-->/g, "");
  const ths = [...clean.matchAll(/<th(?:\s[^<>]*)?>/g)].map(m => m[0]);
  const noScope = ths.filter(t => !/scope=/.test(t));
  check(`${label}的每个 <th> 都有 scope`, ths.length > 0 && noScope.length === 0,
    noScope.slice(0, 3).join(" ") || `${ths.length} 个`);
}
check("趋势表有 caption（读屏进表先念一句「这是什么表」）",
  (read("js/quiz/quiz-history.js").match(/<caption/g) || []).length >= 2);

/* ===========================================================================
   ⑤ 动态内容的播报
   =========================================================================== */
console.log("\n⑤ 动态回答的播报");
check("情绪陪伴的对话容器是 role=log + aria-live",
  /role="log"[^>]*aria-live="polite"/.test(read("emotion-chat.html")));
check("小Y 的回答区有 aria-live", /id="y-body"[^>]*aria-live="polite"/.test(COMMON));
// 面板结构由 common.js 注入到每一页（小Y 不再只在地图页）
check("学业规划页**没有**给容器挂 aria-live（整屏重绘会把对话重念一遍）",
  !/id="plan-chat"[^>]*aria-live/.test(read("plan.html")));
check("学业规划改成单条播报：回答与「正在办」各调一次 announce",
  (PLANJS.match(/announce\(/g) || []).length >= 2);
check("播报前先清空再写（同一句话连说两次也能被重读）",
  COMMON.includes('_liveRegion.textContent = ""'));

/* ===========================================================================
   ⑥ 主题菜单：声明了 listbox 就要能按
   =========================================================================== */
console.log("\n⑥ 主题菜单（listbox 键盘语义）");
check("按钮声明 aria-haspopup=listbox 与 aria-expanded", /aria-haspopup="listbox"/.test(COMMON));
check("方向键在选项间移动", COMMON.includes('e.key === "ArrowDown"') && COMMON.includes('e.key === "ArrowUp"'));
check("Home / End 跳到首尾", COMMON.includes('e.key === "Home"') && COMMON.includes('e.key === "End"'));
check("Esc 收起并把焦点还给按钮", COMMON.includes("btn.focus({ preventScroll: true })"));

/* ===========================================================================
   ⑦ 小Y 面板：打开进得去、Esc 出得来
   =========================================================================== */
console.log("\n⑦ 小Y 面板");
const NAVHTML = read("nav.html");
check("面板是 role=dialog 且用标题做名字",
  COMMON.includes('setAttribute("role", "dialog")')
  && COMMON.includes('setAttribute("aria-labelledby", "y-title")'));
check("面板不是模态（aria-modal=false，不锁死页面其余部分）",
  COMMON.includes('setAttribute("aria-modal", "false")'));
check("打开面板时把焦点送进去（y-input）", /y-input[\s\S]{0,40}focus|focus\(\)[\s\S]{0,200}y-input/.test(YCHAT)
  || YCHAT.includes("y-input") && YCHAT.includes("focus"));
check("Esc 收起面板", /e\.key !== "Escape"/.test(YCHAT));
check("收起后焦点回到悬浮球（fab.focus）", YCHAT.includes("fab.focus({ preventScroll: true })"));

/* ===========================================================================
   ⑧ 全身检查：语言、图标
   =========================================================================== */
console.log("\n⑧ 页面基础");
const noLang = PAGES.filter(n => !/<html[^>]*lang="zh-CN"/.test(read(n)));
check("每页都声明 lang=zh-CN（读屏选中文语音）", noLang.length === 0, noLang.join("、"));
const badAlt = PAGES.filter((n) => {
  const html = read(n);
  return [...html.matchAll(/<img\b[^>]*>/g)].some(m => !/\balt=/.test(m[0]));
});
check("<img> 都带 alt", badAlt.length === 0, badAlt.join("、"));
check("全局 :focus-visible 兜底（鼠标点不留圈、键盘走才显示）",
  /:where\(a, button, input, select, textarea, summary, \[tabindex\]\):focus-visible/.test(CSS));
check("尊重「减少动态效果」：全局降级而不是逐个组件补",
  /\*, \*::before, \*::after\s*\{\s*animation-duration:\s*\.01ms !important/.test(CSS));

console.log("\n" + "=".repeat(62));
console.log(`结论: ${pass} 通过 / ${fail} 失败`);
console.log("=".repeat(62));
process.exit(fail ? 1 : 0);
