/* 心情日历的纯逻辑守卫（纯 Node，不开浏览器、不连服务）
 *
 * 跑法：node tools/test_mood_calendar.mjs
 *
 * ## 为什么要单独一个文件
 * 心情日历最容易出错的地方都不是「页面打不开」，而是**悄悄错一天**：
 *   · 每月 1 号落在第几列算错 → 整个月错位
 *   · 用 UTC 日期归格 → 东八区晚上 8 点后记的心情跑到第二天
 *   · 前端 12 个 key 与后端白名单不一致 → 点下去才 422
 *   · 表情图漏一张 → 日历上出现空白格，看着像「没记录」
 * 所以这里既测纯函数，也测「前端清单 == 后端清单 == 磁盘上的图片」三者对齐。
 */

import fs from "fs";
import path from "path";
import vm from "vm";

const ROOT = path.resolve(import.meta.dirname, "..");
const FE = path.join(ROOT, "frontend");
const read = (p) => fs.readFileSync(path.join(FE, p), "utf8");

let pass = 0, fail = 0;
const ok = (m) => { pass++; console.log(`  [PASS] ${m}`); };
const bad = (m) => { fail++; console.log(`  [FAIL] ${m}`); };
const check = (cond, m) => (cond ? ok(m) : bad(m));

/* 在沙箱里跑两个脚本：mood-calendar.js 末尾有一段自执行的 wiring，
   它会去 document.getElementById 拿元素。这里给个「什么都拿不到」的桩，
   wiring 自然空转，纯函数仍然能取到。 */
const ctx = {
  console,
  document: { getElementById: () => null, addEventListener: () => {}, querySelectorAll: () => [] },
  localStorage: { getItem: () => null, setItem: () => {} },
};
vm.createContext(ctx);
for (const f of ["js/mood-data.js", "js/mood-calendar.js"]) {
  vm.runInContext(read(f), ctx, { filename: f });
}
/* vm 里的 `const` 不会挂到 context 上（它只是脚本作用域），必须显式导出来。
   moodMath 这个名字是测试自己起的，不代表前端有这个东西。
*/
const moodMath = vm.runInContext(
  "({ MOODS, moodMeta, moodIso, moodMonthCells })", ctx
);

const { MOODS, moodMeta, moodIso, moodMonthCells } = moodMath;

/* ---------------- ① 12 种心情：清单、唯一性、图片 ---------------- */
console.log("\n--- ① 心情清单 ---");
check(Array.isArray(MOODS) && MOODS.length === 12, `心情共 12 种（实际 ${MOODS && MOODS.length}）`);
const keys = MOODS.map((m) => m.key);
check(new Set(keys).size === keys.length, "key 没有重复");
check(MOODS.every((m) => m.label && m.img), "每种都有中文标签和图片路径");
const missing = MOODS.filter((m) => !fs.existsSync(path.join(FE, m.img)));
check(missing.length === 0, `12 张表情图都在磁盘上${missing.length ? "（缺 " + missing.map((m) => m.img).join(",") + "）" : ""}`);
check(MOODS.every((m) => m.img.endsWith(".webp")), "统一用 webp（8~40KB，比 PNG 小一半以上）");
check(moodMeta("happy") && moodMeta("happy").label === "开心", "moodMeta('happy') = 开心");
check(moodMeta("nope") === null, "不认识的 key 返回 null（不抛异常、也不瞎猜）");

/* ---------------- ② 与后端白名单一致 ---------------- */
console.log("\n--- ② 前后端 key 对齐 ---");
const py = fs.readFileSync(path.join(ROOT, "backend", "models", "schemas.py"), "utf8");
const m = py.match(/MOOD_KEYS\s*=\s*\(([\s\S]*?)\)/);
check(!!m, "后端定义了 MOOD_KEYS");
const pyKeys = m ? [...m[1].matchAll(/"([a-z]+)"/g)].map((x) => x[1]) : [];
check(
  JSON.stringify(pyKeys) === JSON.stringify(keys),
  `后端 MOOD_KEYS 与前端一致（后端 ${pyKeys.length} 个：${pyKeys.join(",")}）`
);

/* ---------------- ③ 月历格子：错位/天数/闰月 ---------------- */
console.log("\n--- ③ 月历格子 ---");
// 是周四；日历第一列是周一 -> lead = 3
const oct = moodMonthCells(2026, 9, {}, "2026-10-23");
check(oct.lead === 3, `2026 年 10 月的 1 号落在第 4 列（lead=3，实际 ${oct.lead}）`);
check(oct.cells.length === 31, `10 月 31 天（实际 ${oct.cells.length}）`);
check(oct.cells[0].iso === "2026-10-01", "第一格的日期是 01 且补零");
check(oct.cells[30].iso === "2026-10-31", "最后一格是 31");

// 闰年 2 月
const feb = moodMonthCells(2024, 1, {}, "2024-02-01");
check(feb.cells.length === 29, `2024 年 2 月有 29 天（闰年，实际 ${feb.cells.length}）`);
const feb25 = moodMonthCells(2025, 1, {}, "2025-02-01");
check(feb25.cells.length === 28, `2025 年 2 月有 28 天（实际 ${feb25.cells.length}）`);

// 周一当第一列：是周一，应该 lead 为 0
const nov = moodMonthCells(2026, 10, {}, "2026-11-01");
check(nov.lead === 6, `2026 年 11 月的 1 号是周日，落在最后一列（lead=6，实际 ${nov.lead}）`);

/* ---------------- ④ 记录 / 未来 / 今天 ---------------- */
console.log("\n--- ④ 记录与未来 ---");
const byDay = { "2026-10-01": "happy", "2026-10-23": "grateful" };
const cells = moodMonthCells(2026, 9, byDay, "2026-10-23").cells;
check(cells[0].mood === "happy", "10-01 读到了 happy");
check(cells[22].mood === "grateful", "10-23 读到了 grateful");
check(cells[1].mood === null, "没记录的日子是 null（不默认成某个心情）");
check(cells[22].isToday === true, "10-23 标记为今天");
check(cells[23].future === true && cells[22].future === false, "24 号算未来，23 号不算");
check(cells.every((c) => c.iso >= "2026-10-01" && c.iso <= "2026-10-31"), "所有 iso 都在本月范围内（不会跨月串格）");

/* ---------------- ⑤ 本地日期，不是 UTC ---------------- */
console.log("\n--- ⑤ 日期口径 ---");
const d = new Date(2026, 9, 23, 23, 30);   // 本地 23:30
check(moodIso(d) === "2026-10-23", "晚上 23:30 仍算当天（toISOString 会算成第二天）");
check(moodIso(new Date(2026, 0, 5)) === "2026-01-05", "月份/日补零到两位");

/* ---------------- ⑥ 交互里必须有的守卫 ---------------- */
console.log("\n--- ⑥ 交互守卫 ---");
const cal = read("js/mood-calendar.js");
check(/c\.future \? " disabled"/.test(cal) || /future \? " disabled"/.test(cal), "未来日期在页面上是 disabled");
check(/if \(el\.hasAttribute\("disabled"\)\) return;/.test(cal), "点未来日期直接返回（不弹面板）");
check(/method: "PUT"/.test(cal), "保存心情用 PUT（一天一条，覆盖而不是新增）");
check(/method: "DELETE"/.test(cal), "「删掉这条」走 DELETE，不是把 mood 存成空串");
check(/Escape/.test(cal), "Esc 能关面板");
check(/ev\.target === sheet/.test(cal), "点遮罩能关面板");
check(!/Math\.random/.test(cal), "没有随机数");

/* ---------------- ⑧ 这一页只说心情 ---------------- */
// 这一页只说心情：曲线与明细在测评页，页面上不存在这两样东西。
// 文案说了页面上没有的东西，比没写更糟。
// 先把 HTML 注释剥掉再查：注释里要解释「为什么搬走」，必然会出现这些词。
console.log("\n--- ⑧ 心情日历只说心情 ---");
const trendHtml = read("emotion-trend.html");
const visibleTrend = trendHtml.replace(/<!--[\s\S]*?-->/g, "");
check(!/曲线/.test(visibleTrend), "不再提「曲线」（曲线已在测评页）");
check(!/明细/.test(visibleTrend), "不再提「明细」");
check(!/上次结果/.test(visibleTrend), "页头没有「上次结果」按钮（那是测评的东西）");
check(!/emotion-result\.html/.test(visibleTrend), "页面里没有指向结果页的链接");
const quizHtml = read("emotion-quiz.html");
check(/href="emotion-result\.html"/.test(quizHtml), "「上次结果」入口留在测评页（没把功能删掉，只是搬了家）");

/* ---------------- ⑨ 情绪 × 待办的「拆轻一点」 ---------------- */
// 连着几天心情偏沉 + 待办堆着，才出现的一句提示：纯规则、不调模型、一周最多一次。
console.log("\n--- ⑨ 情绪 × 待办的提示 ---");
const nudge = read("js/mood-nudge.js");
const chatHtml = read("emotion-chat.html");
const planJs = read("js/planner-plan.js");
check(/id="mood-nudge"[^>]*hidden/.test(chatHtml) && /js\/mood-nudge\.js\?v=/.test(chatHtml),
  "情绪页有提示卡（默认隐藏）并引入脚本");
check(/const LOW_KEYS = \["sad", "anxious", "tired", "confused", "angry"\]/.test(nudge),
  "「偏低」按 mood-data 的 key 分类，不另起一套词");
check(/lowDays < 2/.test(nudge), "最近 7 天至少 2 天偏低才提");
check(/OPEN_HEAVY = 6/.test(nudge) && /PAST_HEAVY = 3/.test(nudge),
  "待办堆着的门槛：没做完 ≥6 件，或逾期 ≥3 件");
check(!/emotion\/chat/.test(nudge) && !/fetch\(/.test(nudge),
  "不调模型：只读 /emotion/moods 与 /todo/list 两条");
check(!/抑郁|症/.test(nudge), "不做诊断：文案里没有病名");
check(/mood_nudge_until/.test(nudge) && /7 \* 24 \* 60 \* 60 \* 1000/.test(nudge),
  "一周最多提一次，点「先不用」也记冷却");
check(/URLSearchParams\(location\.search\)\.get\("q"\)/.test(planJs)
  && /plan-msg/.test(planJs), "「把计划改轻」到规划页只预填、不自动发");

console.log("\n" + "=".repeat(60));
console.log(`  结论: ${pass} 通过 / ${fail} 失败`);
console.log("=".repeat(60));
process.exit(fail ? 1 : 0);
