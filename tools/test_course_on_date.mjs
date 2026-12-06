/* 「某天有哪些课」全站唯一口径守护（纯 Node，不开浏览器）
 *
 * 跑法：node tools/test_course_on_date.mjs
 *
 * 为什么要有这个文件：
 *   课表数据模型是「一条记录 = 每周重复」：`date` 只说明星期几，`weeks` 才说明
 *   哪几周上。所以判断「今天有没有这门课」的正确写法是
 *   **星期相同 + 该日期所在周次在 weeks 里**，不是 `c.date === 今天`。
 *
 *   三处各写各的 `c.date === 今天`（日程提醒页 / 首页今日卡片 /
 *   学业规划开场简报）时，用户看到的就是「今天 6 节、明天 0 节」，提醒一条都不响。
 *   所以统一走 common.js 的 coursesOnDate() / courseOnDate()。
 *
 * 这个文件守两件事，缺一不可：
 *   ① 口径函数**只能有一份**（都在 common.js；planner-core 里同名重复声明会把
 *      `const SEMESTER_START` 撞成 SyntaxError → 整页白屏）
 *   ② 三个调用点必须真的调它，而且**不许再出现按具体日期比课**的写法
 *   ③ 真跑一遍 common.js：周次边界、单双周、排序、学期外日期都要对
 */
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = p => fs.readFileSync(path.join(ROOT, p), "utf8");

/** 剥掉 // 与 /* *\/ 注释（断言文案时不能把注释里的字算进来） */
function stripComments(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/(^|[^:])\/\/[^\n]*/g, "$1");
}

const common = read("frontend/js/common.js");
const core = read("frontend/js/planner-core.js");
const plan = stripComments(read("frontend/js/planner-plan.js"));
const reminder = stripComments(read("frontend/js/planner-reminder.js"));
const todayCard = stripComments(read("frontend/js/today-card.js"));
const agent = read("backend/services/study_agent.py");

let pass = 0, fail = 0;
function check(title, cond, detail = "") {
  if (cond) { pass++; console.log(`  [PASS] ${title}${detail ? "  " + detail : ""}`); }
  else { fail++; console.log(`  [FAIL] ${title}  ${detail}`); }
}

console.log("\n① 口径函数只有一份（都在 common.js）");
["coursesOnDate", "courseOnDate", "parseWeeks", "weekNumberByDate",
  "courseShownInWeek", "semesterStart", "isoOf", "todayIso", "weekdayOf"]
  .forEach(fn => {
    check(`common.js 定义 ${fn}()`, new RegExp(`function ${fn}\\s*\\(`).test(common), "");
  });
check("planner-core.js 不再重复定义 coursesOnDate / courseOnDate（首页不引 core，口径必须搬家）",
  !/function coursesOnDate\s*\(/.test(core) && !/function courseOnDate\s*\(/.test(core), "");
check("planner-core.js 不再声明 SEMESTER_START（两个文件都 `const` 会 SyntaxError）",
  !/^const SEMESTER_START/m.test(core), "");
check("planner-core.js 仍保留按浏览周摆格子用的 weekOffset / weekDates / weekRange",
  /^let weekOffset/m.test(core) && /function weekDates\s*\(/.test(core)
  && /function weekRange\s*\(/.test(core), "");
check("后端同一口径存在：study_agent._course_on_date / _parse_weeks（跨语言两份）",
  /def _course_on_date\s*\(/.test(agent) && /def _parse_weeks\s*\(/.test(agent), "");

console.log("\n② 三个调用点都走统一口径");
check("学业规划开场简报（buildBriefing）用 coursesOnDate(list, today)",
  plan.includes("coursesOnDate(list, today)"), "");
check("日程提醒 · 今天/明天清单用 coursesOnDate(courses, iso)",
  reminder.includes("coursesOnDate(courses, iso)"), "");
check("日程提醒 · 通知扫描用 coursesOnDate(courses, today)",
  reminder.includes("coursesOnDate(courses, today)"), "");
check("首页今日卡片用 courseOnDate(c, iso)",
  todayCard.includes("courseOnDate(c, iso)"), "");

console.log("\n③ 反向守卫：不许再按具体日期比课（注释已剥掉）");
["planner-plan.js", "planner-reminder.js", "today-card.js"].forEach((name, i) => {
  const src = [plan, reminder, todayCard][i];
  check(`${name} 里没有 \`c.date === …\` 这种写法`,
    !/\bc\.date\s*===/.test(src) && !/\bc\.date\s*!==/.test(src), "");
});
check("后端也没有按具体日期比课（c[\"date\"] != d）",
  // 后端那两处命中的是**注释**（讲历史），断言前先剥掉 # 注释
  !/\[\s*["']date["']\s*\]\s*[!=]=/.test(agent.replace(/#[^\n]*/g, "")), "");

console.log("\n④ 运行时口径（真跑 common.js）");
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
  location: { protocol: "file:", pathname: "/index.html", href: "file:///index.html" },
};
vm.createContext(ctx);
vm.runInContext(
  common +
  "\n;globalThis.__t = { coursesOnDate, courseOnDate, parseWeeks, courseShownInWeek," +
  " weekNumberByDate, SEM_WEEKS_BEFORE, SEM_WEEKS_AFTER };",
  ctx
);
const T = ctx.__t;
const total = T.SEM_WEEKS_BEFORE + T.SEM_WEEKS_AFTER + 1;
check(`学期总周数是 ${total} 周`, total === 20, String(total));

// 锚点核对：是第 1 周周一 → 10-13 应是第 6 周周二
check("weekNumberByDate('2026-10-13') === 6", T.weekNumberByDate("2026-10-13") === 6,
  String(T.weekNumberByDate("2026-10-13")));
check("学期开始前算不出周次（返回 null）",
  T.weekNumberByDate("2026-08-01") === null, String(T.weekNumberByDate("2026-08-01")));

/** 周二 9/8 录的一条课（date 只代表星期几） */
const tueRec = { name: "高等数学", date: "2026-09-08", start: "08:00", end: "09:40", weeks: "" };
check("每周都上（weeks 空）：10-13（第 6 周周二）要上",
  T.courseOnDate(tueRec, "2026-10-13") === true, "");
check("每周都上：10-14（周三）不上", T.courseOnDate(tueRec, "2026-10-14") === false, "");
check("每周都上：下一周的周二 10-20 也要上（不是只有录课那天）",
  T.courseOnDate(tueRec, "2026-10-20") === true, "");

const gapRec = { name: "计算机网络", date: "2026-09-08", start: "10:00", end: "11:40", weeks: "6-8周" };
check("weeks='6-8周'：第 6 周周二 10-13 要上", T.courseOnDate(gapRec, "2026-10-13") === true, "");
check("weeks='6-8周'：第 8 周周二 10-27 要上", T.courseOnDate(gapRec, "2026-10-27") === true, "");
check("weeks='6-8周'：第 9 周周二 11-03 不上（周次真的在过滤）",
  T.courseOnDate(gapRec, "2026-11-03") === false, "");
check("weeks='6-8周'：第 5 周周二 10-06 不上", T.courseOnDate(gapRec, "2026-10-06") === false, "");

const oddRec = { name: "体育", date: "2026-09-08", start: "16:00", end: "17:40", weeks: "单周" };
check("单周：第 7 周周二 10-20 要上", T.courseOnDate(oddRec, "2026-10-20") === true, "");
check("单周：第 6 周周二 10-13 不上", T.courseOnDate(oddRec, "2026-10-13") === false, "");

// 学期外：课表只覆盖第 1~20 周。`weekNo == null` 时
//    courseShownInWeek 返回 true（"保守显示"），于是 这种日期会
//    照搬周一的课表 —— 寒假里首页写「今天有 3 节课」，问答里也照答。
check("学期外算不出周次：每周重复的课不再搬到那天（寒假不该有课）",
  T.courseOnDate(tueRec, "2027-03-01") === false, "");
check("学期外 courseShownInWeek(c, null) 为 false（两处口径同一套）",
  T.courseShownInWeek(tueRec, null) === false, "");
check("学期外的 coursesOnDate 不再返回幽灵课",
  T.coursesOnDate([tueRec], "2027-03-01").length === 0,
  JSON.stringify(T.coursesOnDate([tueRec], "2027-03-01").map(c => c.name)));
check("学期外但日期完全相等：单日记录照样算（活动不能消失）",
  T.courseOnDate({ name: "活动", date: "2027-03-01", start: "09:00", weeks: "" },
    "2027-03-01") === true, "");
check("学期外单日记录也能被 coursesOnDate 取到",
  T.coursesOnDate([{ name: "活动", date: "2027-03-01", weeks: "" }], "2027-03-01")
    .map(c => c.name).join("|") === "活动", "");

// 跨语言的第二份实现（backend/services/study_agent.py）也必须认单周/双周，
// 否则课表页只在单周画、AI 却按每周都上来算空档。
check("后端 _parse_weeks 也认「单周 / 双周」（别只改前端这一边）",
  /"单周"\s+in\s+s/.test(agent) && /"双周"\s+in\s+s/.test(agent), "");

const list = [
  { name: "晚课", date: "2026-09-10", start: "19:00", end: "20:40", weeks: "" },   // 周四
  { name: "早课", date: "2026-09-10", start: "08:00", end: "09:40", weeks: "" },   // 周四
  { name: "没填时间", date: "2026-09-10", start: "", end: "", weeks: "" },          // 周四
  tueRec,                                                                          // 周二
];
const thu = T.coursesOnDate(list, "2026-10-15");   // 第 6 周周四
check("某天多门课按开始时间排序，没填时间的排最后",
  thu.map(c => c.name).join("|") === "早课|晚课|没填时间", thu.map(c => c.name).join("|"));
check("别的星期几的课不会被算进这一天", thu.length === 3 && !thu.some(c => c.name === "高等数学"), "");
check("coursesOnDate(null) / 空日期 返回空数组，不抛错",
  Array.isArray(T.coursesOnDate(null, "2026-10-15")) && T.coursesOnDate(list, "").length === 0, "");
check("courseOnDate 遇到缺字段的记录不抛错", (() => {
  try { return T.courseOnDate(null, "2026-10-15") === false && T.courseOnDate({}, "2026-10-15") === false; }
  catch { return false; }
})(), "");

console.log(`\n⑤ 真跑日程提醒页的渲染代码（不是只看源码文本）`);
{
  // 把 common + core + reminder 三个文件按页面里的顺序跑一遍，
  // 给 courses 塞一条「上周同一天录的课」，再看 dayBlockHtml 生成的一日区块里
  // 到底有没有它。用 c.date === iso 时这里会是 0 项。
  const ctx2 = {
    console,
    document: stub(),
    window: stub(),
    localStorage: stub(),
    crypto: stub(),
    navigator: stub(),
    location: { protocol: "file:", pathname: "/reminder.html", href: "file:///reminder.html" },
  };
  vm.createContext(ctx2);
  vm.runInContext(
    "function requireAuth(){};\n" + common + "\n" + core + "\n"
    + read("frontend/js/planner-reminder.js")
    + "\n;globalThis.__r = { dayBlockHtml, setCourses(l){ courses = l; }, isoSame: todayIso,"
    + " listOn: (iso) => coursesOnDate(courses, iso), weekNumberByDate };",
    ctx2
  );
  const R = ctx2.__r;

  // 今天是哪天由运行环境决定 —— 不写死，退 7 天 = 同一个星期几、上一周
  const now = new Date();
  const back = new Date(now.getTime() - 7 * 86400000);
  const isoOfD = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`
    + `-${String(d.getDate()).padStart(2, "0")}`;
  const today = isoOfD(now);
  const lastWeekSameDay = isoOfD(back);

  R.setCourses([
    { name: "上周录的课", date: lastWeekSameDay, start: "08:00", end: "09:40", weeks: "" },
  ]);
  const html = R.dayBlockHtml(today, "今天", 0);
  check("上周同一天录的课，今天（同一个星期几）照样列出来",
    html.includes("上周录的课"), html.slice(0, 80));
  check("这门课不是今天「0 项」", !html.includes("共 0 项"), "");

  R.setCourses([
    { name: "只在第 1 周", date: lastWeekSameDay, start: "08:00", end: "09:40", weeks: "1周" },
  ]);
  const html2 = R.dayBlockHtml(today, "今天", 0);
  check("但 weeks 不含本周时照样不显示（周次过滤没被绕过）",
    !html2.includes("只在第 1 周") && html2.includes("共 0 项"), "");

  // ── 同一份数据，时间表网格 / 日程提醒 / 首页必须给同一个答案 ──
  //   课程：date 只是锚点，上不上看 weeks；活动：date 就是真相。
  //   若对「date 完全相等」一律放行，一条 date 落在今天、
  //   weeks 却不含本周的课就会「时间表里没有、提醒里却有」。
  const wk = R.weekNumberByDate(today);
  const other = wk === 1 ? "2周" : "1周";

  R.setCourses([
    { name: "矛盾课", date: today, type: "course", start: "08:00", end: "09:40", weeks: other },
  ]);
  check("课程 date 落在今天、weeks 不含本周：不出现（与网格同口径）",
    !R.listOn(today).map(c => c.name).includes("矛盾课"),
    R.listOn(today).map(c => c.name).join("|"));

  R.setCourses([
    { name: "一次性活动", date: today, type: "activity", start: "08:00", end: "09:40", weeks: other },
  ]);
  check("活动 date 落在今天、weeks 写错：照样出现（活动看日期，不看周次）",
    R.listOn(today).map(c => c.name).includes("一次性活动"),
    R.listOn(today).map(c => c.name).join("|"));

  R.setCourses([
    { name: "每周课", date: today, type: "course", start: "08:00", end: "09:40", weeks: "" },
  ]);
  check("空 weeks 仍是每周：今天要出现",
    R.listOn(today).map(c => c.name).includes("每周课"), "");
}

console.log(`\n结论：${pass} 通过 / ${fail} 失败`);
process.exit(fail ? 1 : 0);
