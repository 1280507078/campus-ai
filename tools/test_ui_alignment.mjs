/* 控件「对齐与等高」的契约测试（纯 Node，不开浏览器）
 *
 * 跑法：node tools/test_ui_alignment.mjs
 *
 * ## 为什么要有这个文件
 *
 * 覆盖六类**视觉对齐**，共同点是「页面照样能用，只有肉眼能看出别扭」：
 *
 *   ① 待办表单的输入框/日期框必须与「添加」按钮同高、同风格；
 *   ② 建议胶囊必须与竞赛包一致（浅品牌底、无描边、更紧凑）；
 *   ③ `.btn.ghost` 只保留一处定义，且不带 `margin-top` 偏移；
 *   ④ 首页「今天」三个面 min-height 必须统一，切页签不抽动；
 *   ⑤ 导航「起点留空」即「我的位置」，定位失败不自动改图书馆；
 *   ⑥ 心情日历点格子只切日期，不弹面板。
 *
 * 断言都写成「某条 CSS/JS 里必须/不得出现什么」，因为这类回归不会抛异常。
 */

import fs from "node:fs";
import path from "node:path";

const ROOT = path.resolve(import.meta.dirname, "..");
const FE = path.join(ROOT, "frontend");
const read = (p) => fs.readFileSync(path.join(FE, p), "utf8");

let pass = 0, fail = 0;
const check = (cond, msg, extra = "") => {
  if (cond) { pass++; console.log(`  [PASS] ${msg}${extra ? "  " + extra : ""}`); }
  else { fail++; console.log(`  [FAIL] ${msg}${extra ? "  " + extra : ""}`); }
};

/* 断言前先剥注释：本项目会**故意在注释里写反例**
   （比如上面那段「不要再补 .btn.ghost { margin-top: 9px }」的说明），
   不剥就会把说明文字当成真规则，判出一条永远修不掉的假红。 */
const css = read("css/style.css")
  .replace(/\r\n/g, "\n")
  .replace(/\/\*[\s\S]*?\*\//g, "");

/* ------------------------------------------------------------------ */
console.log("\n--- ① 按钮变体等高（ghost 与实心） ---");
/* ------------------------------------------------------------------ */
check(/\.btn\s*\{[^}]*border:\s*1px solid transparent/.test(css),
  "实心按钮也留 1px 透明边框（否则 ghost 比它高 2px）");
const ghostBlocks = [...css.matchAll(/\.btn\.ghost\s*\{([^}]*)\}/g)].map((m) => m[1]);
check(ghostBlocks.length >= 1, "ghost 变体仍有定义", `共 ${ghostBlocks.length} 处`);
check(!ghostBlocks.some((b) => /margin-top\s*:\s*9px/.test(b)),
  "ghost 不再被旧规则加上 margin-top:9px（那会让它比同排按钮低 9px）");

/* ------------------------------------------------------------------ */
console.log("\n--- ② 待办表单三个控件同一高度 ---");
/* ------------------------------------------------------------------ */
const todoHtml = read("todo.html");
check(/class="todo-add"/.test(todoHtml), "待办表单仍是 .todo-add 一行");
check(/\.todo-add input\s*\{[^}]*height:\s*45px/.test(css), "输入框固定 45px");
check(/\.todo-add \.btn\s*\{[^}]*height:\s*45px/.test(css), "「添加」按钮也是 45px");
check(/\.todo-add input\s*\{[^}]*border:\s*1px solid var\(--line\)/.test(css),
  "输入框有站内描边与圆角（不是原生 2px 灰槽）");
check(/html\[data-theme="dark"\]\s*\.todo-add input\[type="date"\]/.test(css),
  "深色主题下日历图标有单独处理（不然是块浅灰贴纸）");
/* 说明框要独占第二行。这条规则原本就写了，但选择器少一个 `input.`，
   被上面 `input[type="text"]` 的 `flex: 1 1 260px` 压回来 ——
   表现是四样东西挤一行、标题只剩 260px，只有肉眼能看出来。 */
check(/\.todo-add input\.todo-note-in\s*\{[^}]*flex:\s*1 1 100%/.test(css),
  "「补充一句」独占第二行（选择器带 input.，压得过 input[type=text]）");
check(!/\.todo-add \.todo-note-in\s*\{/.test(css),
  "没有同名的低优先级规则在旁边打架");

/* ------------------------------------------------------------------ */
console.log("\n--- ③ 建议胶囊：浅品牌底 + 无描边 ---");
/* ------------------------------------------------------------------ */
const chipBlock = (css.match(/\.chip\s*\{([^}]*)\}/) || [])[1] || "";
check(/background:\s*var\(--brand-soft\)/.test(chipBlock), "胶囊用 --brand-soft 底色");
check(/border:\s*0/.test(chipBlock), "胶囊不再画 1px 描边");
check(/padding:\s*6px 12px/.test(chipBlock), "胶囊内边距与竞赛包一致（6/12）");

/* ------------------------------------------------------------------ */
console.log("\n--- ④ 首页「今天」三个面同高 ---");
/* ------------------------------------------------------------------ */
const paneH = (css.match(/\.deck-pane\s*\{[^}]*min-height:\s*(\d+)px/) || [])[1];
const emptyH = (css.match(/\.deck-empty\s*\{[^}]*min-height:\s*(\d+)px/) || [])[1];
const quoteH = (css.match(/\.deck-quote-pane\s*\{[^}]*min-height:\s*(\d+)px/) || [])[1];
check(!!paneH && paneH === emptyH && emptyH === quoteH,
  "三面 min-height 取同一个值", `${paneH} / ${emptyH} / ${quoteH}`);
/* 168 → 132。用户拿线上版（首页没有这张卡）对比，说「太长」；
   132 是「一句」面装得下引语两行 + 换一句按钮的最小值（内容更多时 min-height
   只是下限，卡会自己长高），所以这里守 132。
*/
check(paneH === "132", "高度是 132px（放得下一句 + 换一句，又不至于空一大块）", String(paneH));

/* ------------------------------------------------------------------ */
console.log("\n--- ⑤ 导航：起点留空只走定位，失败不偷偷换起点 ---");
/* ------------------------------------------------------------------ */
const navJs = read("js/nav.js").replace(/\r\n/g, "\n");
const navHtml = read("nav.html");
const startNav = navJs.slice(navJs.indexOf("async function startNav"));
const elseBranch = startNav.slice(startNav.indexOf("// 起点留空"),
  startNav.indexOf("walkRoute(origin, dest"));
check(/locateOnce\(\)/.test(elseBranch), "起点留空时会取一次定位");
check(!/originEl\.value\s*=\s*fb\.name/.test(elseBranch),
  "定位失败时**不**把默认出发点写进输入框（写进去会让人以为定位成功）");
check(/showOriginFallback\(/.test(elseBranch), "失败时改为显示「改用图书馆出发」的入口");
check(/id="origin-fallback"/.test(navHtml) && /useDefaultOrigin\(\)/.test(navHtml),
  "页面里有那一行，且按钮走 useDefaultOrigin（由人点，不自动）");
check(/不会自动换成/.test(navHtml), "说明文案与行为一致（写明不会自动换起点）");

/* ------------------------------------------------------------------ */
console.log("\n--- ⑥ 心情日历：点日期只选中，记心情走底部按钮 ---");
/* ------------------------------------------------------------------ */
const mcal = read("js/mood-calendar.js").replace(/\r\n/g, "\n");
const wire = mcal.slice(mcal.indexOf("function wireMoodCells"), mcal.indexOf("function pickMoodDay"));
check(/pickMoodDay\(/.test(wire), "点格子调 pickMoodDay（只选中）");
check(!/openMoodSheet\(/.test(wire), "点格子不再直接弹记录面板");
check(/cta\.addEventListener\("click", \(\) => openMoodSheet\(mcalPicked/.test(mcal),
  "底部按钮打开的是当前选中那天");
check(/aria-pressed=/.test(mcal), "格子带 aria-pressed（读屏能知道选中了哪天）");

/* ------------------------------------------------------------------ */
console.log("\n--- ⑦ 管理员状态行：胶囊与刷新按钮同高 ---");
/* ------------------------------------------------------------------ */
check(/\.adm-head-actions \.adm-live,\s*\n?\.adm-head-actions \.btn\s*\{[^}]*height:\s*32px/.test(css),
  "两者固定 32px（32.6 / 28 时中线对齐但边缘错开）");

/* ------------------------------------------------------------------ */
console.log("\n--- ⑧ 对话页气泡：首屏固定 5 条，其余按调用记录动态生成 ---");
/* ------------------------------------------------------------------ */
const planHtml = read("plan.html");
const planJs = read("js/planner-plan.js").replace(/\r\n/g, "\n");
const chipLabels = [...planHtml.matchAll(/class="chip"[\s\S]*?<\/button>/g)]
  .map((m) => (m[0].match(/>([^<>]+)<\/button>/) || [])[1]?.trim() || "");
const chipAsks = [...planHtml.matchAll(/class="chip" data-ask="([^"]+)"/g)].map((m) => m[1]);

check(JSON.stringify(chipLabels) === JSON.stringify([
  "你有什么功能", "我记了哪些事", "随机推荐一家档口", "明天天气怎么样", "什么时候放寒假",
]), "首屏就是这 5 条，顺序固定", chipLabels.join(" / "));
check(!/这周哪天空|帮我排 3 天|记一下周四交作业/.test(planHtml),
  "3 条不占首屏（改由追问气泡按上下文出现）");
check(chipAsks.length === 5, "每颗都有 data-ask（发出去的是完整句子）", String(chipAsks.length));
check(chipAsks.includes("你有什么功能？"), "能力那颗的整句能被 small_talk 整句匹配");
check(chipAsks.includes("食堂随便推荐一家档口吧。"), "档口那颗带「食堂」+「推荐一家」，才落 canteen 快路");

// 追问气泡：必须有「按 trace 生成 + 剔掉刚问过 + 只留两条」这三件事
check(/function traceChips\(/.test(planJs), "追问按调用记录生成（traceChips）");
for (const tool of ["search_campus_docs", "get_weather", "find_free_slots", "get_timetable", "list_todos"]) {
  check(new RegExp(`"${tool}"`).test(planJs), `trace 分支里有 ${tool}`);
}
check(/function pickChips\(/.test(planJs) && /c\.ask !== asked/.test(planJs),
  "渲染前剔掉刚问过的那句");
check(/\.slice\(0, 2\)/.test(planJs), "每条回答最多挂 2 个追问（和竞赛包一致）");
check(/followupHtml\(m, i\)/.test(planJs), "渲染时把消息下标传进去（用于剔重）");

/* ------------------------------------------------------------------ */
console.log("\n--- ⑩ 检索依据 / 三态 / 失败重试 ---");
/* ------------------------------------------------------------------ */
// 「查看依据」：只回一句结论，学生无法核对它有没有编。必须能点开原文。
check(/function snippetsHtml\(/.test(planJs), "有「查看依据」折叠块（snippetsHtml）");
check(/<details class="at-more">/.test(planJs), "依据用 <details> 折起来（默认收起，点开才占屏）");
check(/snippetsHtml\(s\.snippets\)/.test(planJs), "trace 的每一步会渲染自己的片段");
check(/at-snips/.test(css) && /max-height:\s*232px/.test(css),
  "依据块限高 232px（三篇原文不把回答挤出屏幕）");
check(/\.at-snip-text[\s\S]{0,160}white-space:\s*pre-wrap/.test(css),
  "片段保留原文换行（条目分隔是信息）");

// 三态：ok=false 红、hit=false 灰、其余绿
check(/hit === false/.test(planJs) && /"○"/.test(planJs),
  "检索没命中画成灰点（查过、没有 ≠ 查到了）");
check(/\.at-step-miss \.at-ico/.test(css), "灰点有对应样式（不然和绿勾没区别）");
check(/flex-wrap:\s*wrap/.test(css), "依据块独占一行（不挤在摘要右边）");

// 失败重试
check(/function retryPlan\(/.test(planJs), "失败气泡有「重试这一句」");
check(/m\.failed === true/.test(planJs) && /plan-failed/.test(css),
  "失败气泡标红（\`.msg\` 前缀，否则被 .plan-text 盖掉）");
check(/msg\.failed = true; msg\.retry = text;/.test(planJs), "失败时记住原话，重试发的是同一句");
check(/m\.failed === true/.test(planJs) && /one\.retry = m\.retry\.slice\(0, 300\)/.test(planJs),
  "刷新后重试按钮还在（本地缓存不乱塞长文本）");

// 追问池：4 条候选、按内容轮换、首条不轮换
check(/function rotateChips\(/.test(planJs), "追问候选池会轮换（多几种下一步）");
check(/const head = list\.slice\(0, Math\.max\(0, Math\.min\(keep, n - 1\)\)\)/.test(planJs),
  "轮换保留第一条（最贴题那句不许被顶掉）");

// 工具名必须都有中文说法，否则轨迹里露出函数名（`search_campus_docs`）
for (const tool of ["search_campus_docs", "list_todos", "create_todo"]) {
  check(new RegExp(`\\b${tool}: "`).test(planJs), `${tool} 有中文标签（轨迹里不露函数名）`);
}

/* ------------------------------------------------------------------ */
console.log("\n--- ⑪ 输入区：输入框与发送按钮必须同高 ---");
/* ------------------------------------------------------------------ */
// 两个对话输入区受同一个约束：`.btn` 默认 10px 内边距（总高 41），
// 输入框是 11px（43）；字号 16px 时输入框长到 46，按钮仍停在 41 ——
// 并排时右边那颗矮 2~5px，正是「这按钮看着没对齐」的来源。
const chatHtml = read("emotion-chat.html");
check(/--composer-line:\s*21px/.test(css) && /--composer-line:\s*24px/.test(css),
  "学业规划输入区用 --composer-line 统一定义行盒（桌面 21 / 窄屏 24）");
check(/#btn-plan-send\s*\{[^}]*line-height:\s*var\(--composer-line\)/.test(css),
  "发送按钮的行盒与输入框同源（否则矮 2~5px）");
check(/#btn-send\s*\{[^}]*padding:\s*11px 16px[^}]*line-height:\s*19px/.test(css),
  "情绪对话发送按钮 11px 内边距 + 19px 行盒（与输入框同一公式）");
check(!/id="msg"[^>]*style="[^"]*padding:/.test(chatHtml),
  "情绪对话输入框的样式在 CSS 里（行内样式没法按断点改字号）");
check(/#msg\s*\{[^}]*font-size:\s*16px/.test(css),
  "窄屏下 #msg 用 16px（iOS 聚焦小字号输入框会整页放大）");

/* ------------------------------------------------------------------ */
console.log("\n--- ⑫ 浏览器图标必须是当前品牌色 ---");
/* ------------------------------------------------------------------ */
/* favicon / PWA 图标是二进制产物，颜色抄在像素里：改品牌色时页面本身一切正常，
   只有标签页上那个小方块还是上一版的紫 —— 页面上完全看不出来。
   三份图标都由 `node tools/make_icons.mjs` 从 icons.js 的 logoMark() 重画，
   这里就读它们的调色板（索引色 PNG，PLTE 是明文的三元组）。 */
function pngPalette(file) {
  const d = fs.readFileSync(path.join(FE, file));
  let i = 8;
  while (i + 8 <= d.length) {
    const len = d.readUInt32BE(i), typ = d.toString("ascii", i + 4, i + 8);
    if (typ === "PLTE") return d.subarray(i + 8, i + 8 + len);
    if (typ === "IEND") break;
    i += 12 + len;
  }
  return null;
}
function nearestColor(pal, [r, g, b]) {
  let best = 1e9;
  for (let i = 0; i < pal.length; i += 3) {
    const d = Math.hypot(pal[i] - r, pal[i + 1] - g, pal[i + 2] - b);
    if (d < best) best = d;
  }
  return best;
}
const BRAND_INDIGO = [0x4f, 0x46, 0xe5];   // logoMark 渐变的终点色
for (const f of ["favicon.png", "img/icon-192.png", "img/icon-512.png"]) {
  const pal = pngPalette(f);
  const d = pal ? nearestColor(pal, BRAND_INDIGO) : -1;
  check(pal && d <= 12,
    `${f} 的调色板里有品牌靛 #4f46e5（最近距离 ${pal ? d.toFixed(1) : "无调色板"}）`,
    pal ? "" : "→ 图标不是 tools/make_icons.mjs 生成的，改色后请重跑一次");
}

/* ---------------- ⑦ 动效口径：空闲时只允许一个常驻动画 ---------------- */
/* 悬浮小Y 挂在每一页。它身上原本有三个无限动画（呼吸 / 光晕 / 环转），
   全站就一直在动 —— 而它自己的注释写的是「常驻只跑呼吸」。
   这里按**规则块**取，不全文搜关键词：is-busy / is-listening / is-speaking
   三态本来就该动，只有空闲态那几条基础规则不许有 animation。
   加动画最容易，删动画最难，所以钉住的是「哪几条不该有」。 */
console.log("\n--- ⑦ 动效口径 ---");
const cssBlock = (sel) => {
  const i = css.indexOf(sel + " {");
  if (i < 0) return "";
  return css.slice(i + sel.length, css.indexOf("}", i));
};
check(cssBlock(".y-fab-in") !== "" && /animation:\s*yBreathe/.test(cssBlock(".y-fab-in")),
  "悬浮小Y 空闲时只跑「呼吸」");
check(!/animation\s*:/.test(cssBlock(".y-halo")),
  "空闲光晕不呼吸（常驻脉动会一直把视线拽向右下角）",
  "→ 只在 .is-busy / .is-listening / .is-speaking 下起 animation");
check(!/animation\s*:/.test(cssBlock(".y-ring")),
  "空闲时环不转（转速是状态，不是装饰）");
/* 空闲没有动画时，只改 duration 是起不来的 —— 三态必须写完整 animation。 */
check(/animation:\s*ySpin/.test(cssBlock(".y-fab.is-busy .y-ring")),
  "「正在答」时环用完整 animation 起转（不是只改 duration）");

check(/@keyframes deckIn/.test(css) && /\.deck-pane\.is-swap \{ animation: deckIn/.test(css),
  "三面切换有入场（deckIn）");
check(/\.deck-pane\.is-swap \{ animation: none; \}/.test(css),
  "减少动效时切面不播（信息一个字不少）");

console.log(`\n结论: ${pass} 通过 / ${fail} 失败\n`);
process.exit(fail ? 1 : 0);