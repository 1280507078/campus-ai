/* 「时间表」术语契约测试（纯 Node，不开浏览器）

 跑法：node tools/test_term_timetable.mjs

 为什么要有这个文件：
   学习规划三个子页里，**界面上这个功能一律叫「时间表」**，不叫「课表」。
   这条约定天生容易被"顺手改回去"——它只是文案，没有类型保护，
   改错了不会报错，只会让页面之间口径打架。

 更要紧的是**边界**：只改「给人看的字」，**不许碰代码里的名字**。
   变量 / 函数 / localStorage key / DOM id / 后端接口 / Agent 工具名，
   继续叫 timetable / courses —— 这些是链条，改一个就断一片。
   所以本文件既做正向断言（新词在），也做反向守卫（旧词没了、内部名没动）。

 源码注释里出现「课表」是**故意的**（它们在讲历史与内部机制），
    所以 HTML 一律先剥掉注释再断言；JS 用「精确文案」而不是全文扫，
    否则会把正确实现判成失败（这个问题在 test_plan_chat.mjs 上已经出现过一次）。
*/
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = p => fs.readFileSync(path.join(ROOT, p), "utf8");
/** 断言只针对可见文本，注释先剥掉（注释里会引用页面名）。 */
const stripHtmlComments = s => s.replace(/<!--[\s\S]*?-->/g, "");

const PAGE_TIMETABLE = "frontend/planner.html";
const PAGE_REMINDER = "frontend/reminder.html";
const PAGE_PLAN = "frontend/plan.html";
const JS_CORE = "frontend/js/planner-core.js";
const JS_TIMETABLE = "frontend/js/planner-timetable.js";
const JS_REMINDER = "frontend/js/planner-reminder.js";
const JS_PLAN = "frontend/js/planner-plan.js";

const PAGES = [PAGE_TIMETABLE, PAGE_REMINDER, PAGE_PLAN];
const JSS = [JS_CORE, JS_TIMETABLE, JS_REMINDER, JS_PLAN];

const html = Object.fromEntries(PAGES.map(p => [p, read(p)]));
const htmlVisible = Object.fromEntries(PAGES.map(p => [p, stripHtmlComments(read(p))]));
const js = Object.fromEntries(JSS.map(p => [p, read(p)]));
const CSS = read("frontend/css/style.css");
const backendAgent = read("backend/services/study_agent.py");
const backendPlanner = read("backend/routers/planner.py");
const backendExcel = read("backend/services/timetable_excel.py");

let pass = 0, fail = 0;
function check(title, cond, detail = "") {
  if (cond) { pass++; console.log(`  [PASS] ${title}${detail ? "  " + detail : ""}`); }
  else { fail++; console.log(`  [FAIL] ${title}  ${detail}`); }
}
/** 统计子串出现次数（负向守卫用 `=== 0`）。 */
const countIn = (text, sub) => text.split(sub).length - 1;

console.log("\n--- ① 三个子页的胶囊标签都叫「时间表」---");
for (const p of PAGES) {
  check(`${path.basename(p)} 的胶囊标签是「时间表」`,
    html[p].includes(">时间表</a>"),
    html[p].includes(">课表</a>") ? "还是「课表」！" : "");
}

console.log("\n--- ② 页面可见区域里不许再出现「课表」（注释已剥）---");
for (const p of PAGES) {
  const n = countIn(htmlVisible[p], "课表");
  check(`${path.basename(p)} 可见文案里「课表」出现 0 次`, n === 0, `实际 ${n} 次`);
}

console.log("\n--- ③ 标题 / 按钮 / 提示 ---");
check("标题是「我的时间表」", html[PAGE_TIMETABLE].includes("我的时间表"));
check("按钮是「导入时间表」", html[PAGE_TIMETABLE].includes("导入时间表"));
check("按钮是「保存时间表」", html[PAGE_TIMETABLE].includes("保存时间表"));
check("导入按钮只提 Excel / JSON / CSV（不支持图片导入）",
  html[PAGE_TIMETABLE].includes("支持 Excel 时间表")
    && !html[PAGE_TIMETABLE].includes("时间表截图"));
check("解析进度弹窗标题已同步（不再是截图识别）", html[PAGE_TIMETABLE].includes("正在解析时间表"));
check("日程提醒页加载文案已同步", html[PAGE_REMINDER].includes("正在读取你的时间表"));
check("学业规划页副标题已同步", html[PAGE_PLAN].includes("我会先去查你的时间表和空档"));

console.log("\n--- ④ JS 里给人看的文案 ---");
check("planner-core 三条 toast 已改",
  js[JS_CORE].includes('"已从账号读取你的时间表"')
  && js[JS_CORE].includes('"已读取本地时间表（未连接后端）"')
  && js[JS_CORE].includes('"时间表已保存到你的账号"'));
// 「沿用上周」整条链路不存在（前端函数 + 后端接口），
//   所以「保存时间表」的提示少一处 —— 5 处变 4 处（改/新增/删/导入）。
check("「保存时间表」在 planner-timetable 里出现 4 次（改/新增/删/导入 四处提示）",
  countIn(js[JS_TIMETABLE], "「保存时间表」") === 4,
  `实际 ${countIn(js[JS_TIMETABLE], "「保存时间表」")} 次`);
check("planner-reminder 空态文案已改",
  js[JS_REMINDER].includes('"还没有时间表数据"')
  && js[JS_REMINDER].includes("先去「时间表」页导入或手动添加课程")
  && js[JS_REMINDER].includes('"去添加时间表"')
  && js[JS_REMINDER].includes("你的时间表里还没有安排"));
check("plan 页 Agent 工具名（给人看的说法）已改",
  js[JS_PLAN].includes('get_timetable: "读取我的时间表"'));
// 开场白压在 3 行以内，下面要接「今天」简报，并写明「想排几天直接说」。
//   改文案就得同步改这里 —— 文案和断言是一对。
check("plan 页开场白 / 页脚提示已改",
  js[JS_PLAN].includes("我会先查你的时间表和空档再排")
  && js[JS_PLAN].includes("想排几天直接说")
  && js[JS_PLAN].includes("条时间表安排")
  && js[JS_PLAN].includes("当前时间表为空也没关系")
  && js[JS_PLAN].includes("先回时间表页导入"));
check("plan 页三条等待语已改",
  js[JS_PLAN].includes('"我在查你的时间表和空闲时段，先看清楚再动笔。"')
  && js[JS_PLAN].includes('"正在翻你这几天的时间表，看看哪些时段是空的。"')
  && js[JS_PLAN].includes('"先把你的时间表和你说的目标对一遍，马上开始排。"'));

console.log("\n--- ⑤ 负向守卫：不出现过时文案 ---");
const OLD = [
  ["planner-core", JS_CORE, '"已从账号读取你的课表"'],
  ["planner-core", JS_CORE, '"已读取本地课表（未连接后端）"'],
  ["planner-core", JS_CORE, '"课表已保存到你的账号"'],
  ["planner-timetable", JS_TIMETABLE, "「保存课表」"],
  ["planner-timetable", JS_TIMETABLE, "课表一般不会这么大"],
  ["planner-timetable", JS_TIMETABLE, "确认一下选的是课表文件吗"],
  ["planner-timetable", JS_TIMETABLE, "个时间点课表里已经有了"],
  ["planner-reminder", JS_REMINDER, '"还没有课表数据"'],
  ["planner-reminder", JS_REMINDER, '"去添加课表"'],
  ["planner-reminder", JS_REMINDER, "你的课表里还没有安排"],
  ["planner-plan", JS_PLAN, 'get_timetable: "读取我的课表"'],
  ["planner-plan", JS_PLAN, "条课表安排"],
  ["planner-plan", JS_PLAN, "当前课表为空也没关系"],
  ["planner-plan", JS_PLAN, "先回课表页导入"],
  ["planner-plan", JS_PLAN, "我会先读你的课表"],
  ["planner-plan", JS_PLAN, '"我在查你的课表和空闲时段'],
  ["planner-plan", JS_PLAN, '"正在翻你这几天的课表'],
  ["planner-plan", JS_PLAN, '"先把你的课表和你说的目标对一遍'],
];
for (const [label, file, lit] of OLD) {
  const n = countIn(js[file], lit);
  check(`不出现过时文案：${label} · ${lit}`, n === 0, `实际 ${n} 次`);
}

console.log("\n--- ⑥ 反向守卫：代码里的名字一个都不许动 ---");
check("localStorage key 仍是 timetable_local",
  js[JS_CORE].includes('const LOCAL_KEY = "timetable_local"'));
check("函数名 loadTimetable / saveTimetable 未改",
  js[JS_CORE].includes("async function loadTimetable(")
  && js[JS_CORE].includes("async function saveTimetable("));
check("页面脚本函数名未改（importTimetable / handleImport）",
  js[JS_TIMETABLE].includes("function importTimetable(")
  && js[JS_TIMETABLE].includes("function handleImport("));
check("后端接口路径未改：/planner/timetable · /planner/import-sheet · /planner/plan",
  js[JS_CORE].includes('api("/planner/timetable"')
  && js[JS_TIMETABLE].includes('api("/planner/import-sheet"')
  // 计划页用流式接口（同一个路径 + /stream），守卫同时认两种
  && (js[JS_PLAN].includes('apiStream("/planner/plan/stream"')
      || js[JS_PLAN].includes('api("/planner/plan"')));
check("DOM 锚点未改：#tt / #tt-body / #file-import / #plan-chat",
  html[PAGE_TIMETABLE].includes('id="tt"')
  && html[PAGE_TIMETABLE].includes('id="tt-body"')
  && html[PAGE_TIMETABLE].includes('id="file-import"')
  && html[PAGE_PLAN].includes('id="plan-chat"'));
check("Agent 工具名仍是 get_timetable（这是接口契约，不是文案）",
  backendAgent.includes('"name": "get_timetable"'));
check("Agent 五个工具的 key 未增未减",
  ["get_timetable", "get_class_schedule", "find_free_slots", "get_building_info", "get_weather"]
    .every(k => backendAgent.includes(`"name": "${k}"`)),
  ["get_timetable", "get_class_schedule", "find_free_slots", "get_building_info", "get_weather"]
    .filter(k => !backendAgent.includes(`"name": "${k}"`)).join(",") || "全在");
check("Excel 导入接口路径未改", backendPlanner.includes('@router.post("/import-sheet"'));
check("Excel 解析里识别工作表名的关键词未改（要匹配真实表名，属于数据不是文案）",
  backendExcel.includes('for kw in ("模版", "模板", "课表", "课程表")'));

console.log("\n--- ⑦ 后端展示给用户的文案 ---");
// 只查**代码**，不查注释：注释里会用对照说明解释「为什么用这句」
//   （「这里写成…会错」），连注释一起查反而会把断言弄红。
const plannerCode = backendPlanner.replace(/#.*$/gm, "");
check("兜底计划的说明已改（说人话，不露「AI 未配置」这种实现词）",
  plannerCode.includes("这次没能一次排到位")
  && plannerCode.includes("你的时间表还是空的")
  && !plannerCode.includes("未接入 AI")
  && !plannerCode.includes("AI 服务未配置"));
check("表格导入的失败提示已改",
  backendExcel.includes("没在这张表里找到「星期一~日」的时间表格子")
  && backendExcel.includes("如果时间表在别的工作表里"));
check("截图导入的失败提示已改",
  backendPlanner.includes("请换一张更清晰的时间表截图重试"));
check("Agent 提示词里的用词已改（模型会照着措辞写正文）",
  backendAgent.includes("基于这名学生的**真实时间表**")
  && backendAgent.includes("不要凭印象编造学生的时间表"));

/* ---------- 离开确认：只有真有改动才拦 ----------
   需求原文：「系统想要的是时间表有变动才提示注意保存，现在系统只查看或者点
   其他子页也会弹提示。」根因是拿 `JSON.stringify(courses)` 直接当基线：
   `_id` / `_uncertain` 这类前端标记与键顺序都会让它对不上，于是永远「脏」。
   这组断言钉住「比的是落库字段 + 站内跳转有三分支对话框」。
*/
const coreCode = js[JS_CORE];
check("脏判定走 courseFingerprint（只比落库字段，忽略 _ 开头的前端标记）",
  coreCode.includes("function courseFingerprint()")
  && coreCode.includes('if (!k.startsWith("_")) o[k] = c[k];')
  && /function isDirty\(\) \{ return courseFingerprint\(\) !== savedSnapshot; \}/.test(coreCode));
check("空课表也算干净（基线初值是 \"[]\"，不是空串）",
  coreCode.includes('let savedSnapshot = "[]"'));
check("站内跳转只在 isDirty() 时拦，且给三个选择",
  /if \(!isDirty\(\)\) return;\s+\/\/ 没有改动就正常跳/.test(coreCode)
  && coreCode.includes('data-act="save"') && coreCode.includes('data-act="drop"')
  && coreCode.includes('data-act="stay"'));
check("选「不保存直接走」后不再弹浏览器原生框",
  coreCode.includes("leaveByChoice = true")
  && coreCode.includes("if (leaveByChoice || !isDirty()) return;"));
check("  「保存并离开」保存失败就留在原地（不许假装跳走）",
  coreCode.includes('toast("没保存成功，先留在这页再试一次", "error")'));

/* ---- 空课表的引导与清空 ---- */
const TT_HTML = htmlVisible[PAGE_TIMETABLE];
const TT_JS = js[JS_TIMETABLE];

check("空时间表时有引导块（不是只有一句「还没有数据」）",
  /id="tt-empty"/.test(TT_HTML) && /还没有时间表/.test(TT_HTML));
check("引导块给两条路：导入我的时间表 / 先看示例时间表",
  /onclick="importTimetable\(\)"/.test(TT_HTML) && /insertSampleTimetable\(\)/.test(TT_HTML));
check("有一门课就把引导块收起来（不长期占位）",
  /getElementById\("tt-empty"\)[\s\S]{0,120}hidden = courses\.length > 0/.test(TT_JS));
check("引导块与表格之间留了间距（两块白卡不能贴着）",
  /\.tt-empty \{[^}]*margin[^}]*18px/.test(CSS));
check("示例课是「每周都上」（weeks 留空），翻到哪一周都在",
  /SAMPLE_COURSES = \[/.test(TT_JS) && /weeks: "",\s+\/\/ 每周都上/.test(TT_JS));
check("示例课走正常保存（落库，不是只改本机）",
  /insertSampleTimetable[\s\S]{0,900}saveTimetable\(\{ quiet: true \}\)/.test(TT_JS));
const SAMPLE_FN = TT_JS.slice(TT_JS.indexOf("async function insertSampleTimetable"),
  TT_JS.indexOf("(async function initTimetablePage"));
check("示例课放进当前周并切过去（不是当前浏览的那一周，插完不用翻）",
  /const off = currentWeekOffset\(\);/.test(SAMPLE_FN)
    && /weekDatesAt\(off\)/.test(SAMPLE_FN) && /shiftWeek\(off\)/.test(SAMPLE_FN)
    && !/weekDates\(\)/.test(SAMPLE_FN));

check("「清空本周」按当前浏览周判断，不是今天那周",
  /function clearWeekCourses[\s\S]{0,260}weekDates\(\)/.test(TT_JS)
  && /function clearWeekCourses[\s\S]{0,420}courseOnDate\(c, d\)/.test(TT_JS));
check("清空用 courseOnDate 逐天问（每周重复的课 date 只是锚点）",
  !/clearWeekCourses[\s\S]{0,300}\.date >= days\[0\]/.test(TT_JS));
check("清空要有二次确认 + 能撤回",
  /window\.confirm\(\`清空这一周的/.test(TT_JS) && /function undoClearCourses/.test(TT_JS));
check("清空「全部」也确认，且写明会存到账号",
  /清空全部 \$\{n\} 门课？会立刻存到账号/.test(TT_JS));
check("撤回后重新落库（不是只把界面加回来）",
  /function undoClearCourses[\s\S]{0,500}saveTimetable\(\{ quiet: true \}\)/.test(TT_JS));
check("切回页面时重新读课表（另一个标签页删了安排，回来不能还是旧的）",
  /syncTimetableOnReturn/.test(coreCode) && /visibilitychange/.test(coreCode)
  && /function syncTimetableOnReturn[\s\S]{0,400}loadTimetable\(true\)/.test(coreCode));
check("切回刷新不冲掉未保存的编辑",
  /function syncTimetableOnReturn[\s\S]{0,300}isDirty\(\)/.test(coreCode));

console.log("\n" + "=".repeat(60));
console.log(`  结论: ${pass} 通过 / ${fail} 失败`);
console.log("=".repeat(60) + "\n");
process.exit(fail ? 1 : 0);
