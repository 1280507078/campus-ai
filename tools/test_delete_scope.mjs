/* 删除范围守卫：「只删这一次」vs「删除全部周次」（纯 Node，不开浏览器）

 跑法：node tools/test_delete_scope.mjs

 为什么要有这个文件：
   用户 报「删除课或者活动只能整门删掉」。根因是数据模型：
   一条记录是**每周重复**的（`date` 只说明星期几，`weeks` 才说明哪几周上），
   所以「删掉这一节」本来就有两种意思，而界面只给了一个「删除」。

   修法有两处**天生容易被改坏**：
     1. 「只删这一次」= 把当前这一周从 weeks 里摘掉，再写成 `1-5,7-20周`。
        这依赖「写进去的串能被 parseWeeks 原样解回来」—— 一旦 formatWeeksLabel
        的分隔符或 parseWeeks 的正则任一被改，课程就会**静默消失或复活**。
        所以这里真的把 planner-core.js 跑起来做一次往返验证，而不是只看源码文本。
     2. 删完必须**立刻落库**（提醒页、首页今日卡片都是重新读后端的）。
        原先提示「记得点保存」，用户不点就出现「课删了、提醒还在」。

 反向守卫（比正向更重要）：不许再退回「一个删除按钮 + 记得点保存」的老样子。
*/
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = p => fs.readFileSync(path.join(ROOT, p), "utf8");

const JS_TIMETABLE = "frontend/js/planner-timetable.js";
const JS_CORE = "frontend/js/planner-core.js";
const timetable = read(JS_TIMETABLE);
const core = read(JS_CORE);

let pass = 0, fail = 0;
function check(title, cond, detail = "") {
  if (cond) { pass++; console.log(`  [PASS] ${title}${detail ? "  " + detail : ""}`); }
  else { fail++; console.log(`  [FAIL] ${title}  ${detail}`); }
}

console.log("\n① 两个删除入口都在（课程 / 活动同一套）");
check("详情弹窗用 deleteButtons(c) 生成按钮，不再写死一个「删除」",
  timetable.includes("${deleteButtons(c)}")
  && !/onclick="delCourse\('\$\{c\._id\}'\)">删除<\/button>/.test(timetable), "");
check("「删除本次」按钮存在（文案不带周次，周次写在下面的说明里）",
  timetable.includes(">删除本次</button>"), "");
check("「删除全部」按钮存在（文案不带次数）",
  timetable.includes('"删除全部"'), "");
check("★ 按钮行允许换行（小窗四个按钮并排会超出去）",
  timetable.includes("flex-wrap:wrap"), "");
check("按钮文案不按 type 分叉（活动与课程同一套逻辑，只有「课程/活动」这个词不同）",
  /const label = c\.type === "activity" \? "活动" : "课程";/.test(timetable), "");
check("次数说明 repeatHint 对活动也生效",
  timetable.includes("function repeatHint(c)") && timetable.includes("${repeatHint(c)}"), "");

console.log("\n② 「只删这一次」的判定条件");
check("要有当前浏览周次（weekNumberByDate(weekDates()[0])）",
  timetable.includes("weekNumberByDate(weekDates()[0])"), "");
check("★★ 必须「本来就不止一次」才给这个选项",
  timetable.includes("weeks.length > 1 && weeks.includes(curWeek)"), "");
check("★★ 必须「当前这周确实在上」才给这个选项（weeks.includes(curWeek)）",
  timetable.includes("weeks.includes(curWeek)"), "");
check("空 weeks（每周都上）按整个学期展开，不是当成 0 次",
  timetable.includes("r.all ? termWeeks() : r.weeks"), "");
check("termWeeks 的数量与 parseWeeks 的 TOTAL 同一公式",
  timetable.includes("SEM_WEEKS_BEFORE + SEM_WEEKS_AFTER + 1"), "");

console.log("\n③ 删完必须立刻落库（不许再提示「记得点保存」）");
check("★★ 反向守卫：删除那条「记得点「保存时间表」」的老提示没了",
  !timetable.includes('toast("已删除，记得点「保存时间表」同步到账号"'),
  "（添加/修改仍可提示「记得点保存」，那两条不是删除）");
check("「只删这一次」走 saveTimetable({ quiet: true })",
  /await saveTimetable\(\{ quiet: true \}\)/.test(timetable), "");
check("按返回的 boolean 分别给成功/失败提示（不许假装成功）",
  timetable.includes("没能同步到账号"), "");
check("已持久化的行优先走 DELETE /planner/timetable/{id}",
  timetable.includes("/planner/timetable/${id}") && timetable.includes('method: "DELETE"'), "");
// 判据是「失败时必须 return false」——不许假装成功。
//   起返回值还多一层含义：**保存后的回读失败也算没对齐**，
//   这时要 return false（且不许 markClean），否则用户以为可以放心删课。
//   所以除了 catch 里的 false，还要看回读那条路。
check("saveTimetable 返回 boolean，且回读失败也算 false（planner-core）",
  /return reloaded;/.test(core) && /catch[\s\S]{0,400}return false;/.test(core), "");
check("★ 保存后回读失败不许退回 localStorage 的旧 _id",
  /loadTimetable\(true, \{ keepLocal: true \}\)/.test(core) &&
  /if \(keepLocal\) throw e;/.test(core), "");

console.log("\n④ 运行时：周次串的往返解析（关键，真跑 planner-core.js）");
function stub() {
  const f = function () { return stub(); };
  return new Proxy(f, {
    get: (t, k) => (k === "then" || k === Symbol.toPrimitive ? undefined : stub()),
    apply: () => stub(),
    construct: () => stub(),
    has: () => true,
  });
}
const ctx = {
  console,
  document: stub(),
  window: stub(),
  localStorage: stub(),
  crypto: stub(),
  navigator: stub(),
  // 周次口径（parseWeeks / SEM_WEEKS_*）搬到了 common.js —— 首页也要用。
  // 所以这里必须先跑 common.js，再跑 core；location 给真对象，让 PWA 注入那段直接 return。
  location: { protocol: "file:", pathname: "/planner.html", href: "file:///planner.html" },
};
vm.createContext(ctx);
vm.runInContext(
  "function requireAuth(){}; " + read("frontend/js/common.js") + core +
  "\n;globalThis.__t = { parseWeeks, formatWeeksLabel, SEM_WEEKS_BEFORE, SEM_WEEKS_AFTER };",
  ctx
);
const T = ctx.__t;
const TOTAL = T.SEM_WEEKS_BEFORE + T.SEM_WEEKS_AFTER + 1;
const allWeeks = Array.from({ length: TOTAL }, (_, i) => i + 1);
check(`学期总周数算出来是 ${TOTAL} 周`, TOTAL === 20, String(TOTAL));

[1, 2, 6, 10, 20].forEach(drop => {
  const rest = allWeeks.filter(w => w !== drop);
  const text = T.formatWeeksLabel(rest);
  const back = T.parseWeeks(text);
  check(`去掉第 ${drop} 周：存 "${text}" 能原样解回 ${rest.length} 周`,
    !back.all && back.weeks.length === rest.length && rest.every(w => back.weeks.includes(w)),
    `解回 ${back.weeks.length}`);
});

const single = T.parseWeeks("6周");
check("只剩一周时可正常解析（此时应改走「删全部」）",
  !single.all && single.weeks.length === 1 && single.weeks[0] === 6, JSON.stringify(single.weeks));
check("空 weeks 仍然 = 每周都上（兜底逻辑没被改坏）",
  T.parseWeeks("").all === true, "");

console.log(`\n结论：${pass} 通过 / ${fail} 失败`);
process.exit(fail ? 1 : 0);
