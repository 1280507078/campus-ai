/*
 * 测评记录区（曲线 + 明细）的页面守卫位于测评页。测试方法为执行 `node tools/test_quiz_history.mjs`。
 *
 * 测评记录区存在测试代码分散在两处的问题：
 * · 两处各保留一份渲染代码，只修改一处会导致两边数据不一致。
 * · 图表组件（emotion-chart.js）在业务脚本之后加载，导致白屏。
 * · 窗口上限与后端 TREND_MAX_DAYS 参数脱钩，后端将 365 天数据截断为 180 天。
 * · 心情日历页新增曲线，导致「心情」和「测评」数据混合。
 * 因此，需固定新位置，并禁止旧位置再次出现。
 */

import fs from "fs";
import path from "path";

const ROOT = path.resolve(import.meta.dirname, "..");
const FE = path.join(ROOT, "frontend");
const read = (p) => fs.readFileSync(path.join(FE, p), "utf8");
const readBackend = (p) => fs.readFileSync(path.join(ROOT, "backend", p), "utf8");

let pass = 0, fail = 0;
const ok = (m) => { pass++; console.log(`  [PASS] ${m}`); };
const bad = (m) => { fail++; console.log(`  [FAIL] ${m}`); };
const check = (cond, m) => (cond ? ok(m) : bad(m));

const TEST_PAGE = read("emotion-quiz.html");      // 测评中心：量表选择 + 记录
const MOOD_PAGE = read("emotion-trend.html");     // 心情日历：只放日历
const RESULT_PAGE = read("emotion-result.html");
const HISTORY = read("js/quiz/quiz-history.js");
const CHART = read("js/emotion-chart.js");
const RESULT = read("js/emotion-result.js");
const MOODJS = read("js/emotion-archive.js");

/* ---------------- ① 搬到位了 ---------------- */
console.log("\n--- ① 搬到位 ---");
check(/id="tr-body"/.test(TEST_PAGE) && /id="tr-list"/.test(TEST_PAGE), "测评页有 #tr-body / #tr-list");
check(/id="tr-ranges"/.test(TEST_PAGE), "测评页有窗口切换 #tr-ranges");
check(TEST_PAGE.includes("我的测评记录"), "测评页那块标题叫「我的测评记录」");
check(/js\/quiz\/quiz-history\.js/.test(TEST_PAGE), "测评页引了 quiz-history.js");

/* ---------------- ② 旧位置不许再长出来 ---------------- */
console.log("\n--- ② 心情日历页不许再有曲线 ---");
check(!/id="tr-body"/.test(MOOD_PAGE), "心情日历页没有 #tr-body");
check(!/id="tr-ranges"/.test(MOOD_PAGE), "心情日历页没有窗口切换");
check(!/js\/emotion-chart\.js/.test(MOOD_PAGE), "心情日历页不再加载画图零件（省一次请求）");
check(!/function\s+histBody|function\s+trBody/.test(MOODJS), "emotion-archive.js 里没有曲线渲染函数");
check(/loadMoods\(/.test(MOODJS), "emotion-archive.js 只负责拉心情");

/* ---------------- ③ 加载顺序 ---------------- */
console.log("\n--- ③ 脚本顺序 ---");
const chartAt = TEST_PAGE.indexOf("js/emotion-chart.js");
const histAt = TEST_PAGE.indexOf("js/quiz/quiz-history.js");
check(chartAt > 0 && histAt > chartAt, "测评页：emotion-chart.js 在 quiz-history.js 之前（否则调 buildTrendChart 白屏）");
check(RESULT_PAGE.indexOf("js/emotion-chart.js") > 0 &&
  RESULT_PAGE.indexOf("js/emotion-chart.js") < RESULT_PAGE.indexOf("js/emotion-result.js"),
  "结果页：画图零件在业务脚本之前");

/* ---------------- ④ 只有一份画图实现 ---------------- */
console.log("\n--- ④ 画图零件唯一 ---");
check(/function\s+buildTrendChart/.test(CHART), "buildTrendChart 定义在 emotion-chart.js");
check(!/function\s+buildTrendChart/.test(HISTORY), "quiz-history.js 只调用，不重复定义");
check(!/function\s+buildTrendChart/.test(RESULT), "emotion-result.js 只调用，不重复定义");
check(/buildTrendChart\(/.test(HISTORY) && /buildTrendChart\(/.test(RESULT), "两处都真的调用了");

/* ---------------- ⑤ 窗口 4 档，上限与后端一致 ---------------- */
console.log("\n--- ⑤ 时间窗口 ---");
const ranges = [...TEST_PAGE.matchAll(/data-days="(\d+)"/g)].map((m) => Number(m[1]));
check(JSON.stringify(ranges) === JSON.stringify([7, 30, 90, 180]), `四档窗口 = 7/30/90/180（实际 ${ranges.join("/")}）`);
check(/let histDays = 30/.test(HISTORY), "默认 30 天");
check(/class="[^"]*btn-on[^"]*"[^>]*data-days="30"|data-days="30"[^>]*class="[^"]*btn-on/.test(TEST_PAGE),
  "页面上默认高亮的是「近 30 天」");

const py = readBackend("routers/emotion.py");
const maxDays = Number((py.match(/TREND_MAX_DAYS\s*=\s*(\d+)/) || [])[1]);
check(maxDays === 180, `后端上限 TREND_MAX_DAYS = ${maxDays}`);
check(Math.max(...ranges) === maxDays, `页面最大窗口 ${Math.max(...ranges)} = 后端上限 ${maxDays}`);

check(/api\("\/emotion\/trend\?days=" \+ histDays\)/.test(HISTORY), "请求的就是当前选中的窗口");
check(/30\)/.test(RESULT) && /days=30/.test(RESULT), "结果页那张趋势卡固定 30 天");

/* ---------------- ⑥ 口径与红线 ---------------- */
console.log("\n--- ⑥ 口径 ---");
check(/不是诊断线/.test(HISTORY), "曲线旁注明参考线不是诊断线");
// 先剥注释再查：文件头本来就写着「不写好转/恶化」，直接 grep 会误判
const strip = (t) => t.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|\s)\/\/[^\n]*/g, "$1");
check(!/好转|恶化|加重|改善/.test(strip(HISTORY)), "文案里没有「好转 / 恶化 / 加重 / 改善」这类判断词");
check(!/好转|恶化|加重|改善/.test(strip(RESULT)), "结果页也没有判断词");
check(/histTable/.test(HISTORY) && /slice\(\)\.reverse\(\)/.test(HISTORY), "明细按「新的在前」排");
check(/new Date\(iso\)|histTime/.test(HISTORY), "时间按本地时区还原（不直接截 UTC 串）");
check(/这里心情/.test(HISTORY) === false, "（占位）");

/* ---------------- ⑦ 趣味测评不进曲线 ---------------- */
console.log("\n--- ⑦ 趣味测评不进曲线 ---");
check(/"depression" not in res/.test(py), "后端趋势跳过没有 depression 字段的记录（趣味测评）");
check(/PHQ_SCALES/.test(py), "后端区分 PHQ 类与非 PHQ 类");
check(/scale not in PHQ_SCALES/.test(py), "非 PHQ 量表只记录「做过」，不写分数");
check(/"kind":\s*"fun"/.test(py), "趣味测评的 result.kind = fun");

/* ---------------- ⑧ 空状态 ---------------- */
console.log("\n--- ⑧ 空状态 ---");
check(/没有测评记录/.test(HISTORY), "没记录时给的是「这 N 天里没有测评记录」");
check(/emotion-quiz-run\.html\?scale=phq-full/.test(HISTORY), "空状态直接给一个「去做精简测评」的入口（16 题那个）");
check(/换一个更长的时间范围/.test(HISTORY), "提示可以换更长窗口");

check(/不做预测/.test(HISTORY), "曲线旁写明「不做预测」（只回看，不预测）");
check(/不是诊断线/.test(HISTORY), "参考线说明仍在（不是诊断线）");

/* ---------------- ⑨ 结果「定格」 ---------------- */
/* 分数和条形图由计算结果生成。直接显示分数和条形图，页面显示效果如同页面本身包含这些元素。条形图的 width 过渡效果在样式中定义，但元素生成时即达到终值，不会播放过渡动画。这几项需确保元素存在，缺少任何一项仅导致显示效果不佳，不会引发错误。 */
console.log("\n--- ⑨ 结果定格 ---");
check(/function revealResult\(/.test(RESULT), "结果页有 revealResult()");
check(/revealResult\(\);/.test(RESULT), "render() 里真调了（不是写了没接）");
check(/el\.style\.width = "0%"/.test(RESULT) && /el\.style\.width = to/.test(RESULT),
  "条形先归零再放回终值（否则 .bar > i 的过渡永远不触发）");
check(/big\.textContent = "0"/.test(RESULT) && /countUp\(big, n\)/.test(RESULT),
  "大分数从 0 滚到实际值");
check(/prefers-reduced-motion: reduce[\s\S]{0,40}return;/.test(RESULT),
  "减少动效时整段跳过，直接给终值");

console.log("\n" + "=".repeat(60));
console.log(`  结论: ${pass} 通过 / ${fail} 失败`);
console.log("=".repeat(60));
process.exit(fail ? 1 : 0);
