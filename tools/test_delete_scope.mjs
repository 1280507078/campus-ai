/* 删除范围守卫的实现方式包括「只删这一次」和「删除全部周次」，采用纯 Node.js 环境，无需打开浏览器。执行方式为运行 `node tools/test_delete_scope.mjs`。该文件存在的必要性源于数据模型的设计：单条记录表示每周重复的课程，其中 `date` 字段仅说明星期几，`weeks` 字段才说明具体周次。因此，「删除这一节」存在两种含义，而界面仅提供一个「删除」按钮。修改涉及两个易出错点：1. 「只删这一次」操作需从 `weeks` 中移除当前周次，并重新格式化为 `1-5,7-20周` 形式。此操作依赖 `parseWeeks` 函数能正确解析 `formatWeeksLabel` 输出的字符串，一旦相关函数格式或正则表达式被修改，课程可能发生静默消失或复活。因此，需通过运行 `planner-core.js` 进行往返验证，而非仅检查源码文本。2. 删除操作完成后必须立即写入数据库，因为提醒页和首页今日卡片均依赖后端重新读取数据。若未保存，可能出现课程已删除但提醒仍在的情况。反向守卫要求禁止回归到「一个删除按钮 + 提醒保存」的旧模式。 */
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
check("按钮行允许换行（小窗四个按钮并排会超出去）",
  timetable.includes("flex-wrap:wrap"), "");
check("按钮文案不按 type 分叉（活动与课程同一套逻辑，只有「课程/活动」这个词不同）",
  /const label = c\.type === "activity" \? "活动" : "课程";/.test(timetable), "");
check("次数说明 repeatHint 对活动也生效",
  timetable.includes("function repeatHint(c)") && timetable.includes("${repeatHint(c)}"), "");

console.log("\n② 「只删这一次」的判定条件");
check("要有当前浏览周次（weekNumberByDate(weekDates()[0])）",
  timetable.includes("weekNumberByDate(weekDates()[0])"), "");
check("必须「本来就不止一次」才给这个选项",
  timetable.includes("weeks.length > 1 && weeks.includes(curWeek)"), "");
check("必须「当前这周确实在上」才给这个选项（weeks.includes(curWeek)）",
  timetable.includes("weeks.includes(curWeek)"), "");
check("空 weeks（每周都上）按整个学期展开，不是当成 0 次",
  timetable.includes("r.all ? termWeeks() : r.weeks"), "");
check("termWeeks 的数量与 parseWeeks 的 TOTAL 同一公式",
  timetable.includes("SEM_WEEKS_BEFORE + SEM_WEEKS_AFTER + 1"), "");

console.log("\n③ 删完必须立刻落库（不许再提示「记得点保存」）");
check("反向守卫：删除那条「记得点「保存时间表」」的老提示没了",
  !timetable.includes('toast("已删除，记得点「保存时间表」同步到账号"'),
  "（添加/修改仍可提示「记得点保存」，那两条不是删除）");
check("「只删这一次」走 saveTimetable({ quiet: true })",
  /await saveTimetable\(\{ quiet: true \}\)/.test(timetable), "");
check("按返回的 boolean 分别给成功/失败提示（不许假装成功）",
  timetable.includes("没能同步到账号"), "");
check("已持久化的行优先走 DELETE /planner/timetable/{id}",
  timetable.includes("/planner/timetable/${id}") && timetable.includes('method: "DELETE"'), "");
// 函数失败的判据为返回 `false`，不允许假装成功。返回值具有双重含义：保存后的回读失败也视为未对齐，此时必须返回 `false` 且不允许调用 `markClean` 函数，否则可能导致误判为可安全删除课程。因此，除 `catch` 块中的 `false` 返回外，还需检查回读路径。
check("saveTimetable 返回 boolean，且回读失败也算 false（planner-core）",
  /return reloaded;/.test(core) && /catch[\s\S]{0,400}return false;/.test(core), "");
check("保存后回读失败不许退回 localStorage 的旧 _id",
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
