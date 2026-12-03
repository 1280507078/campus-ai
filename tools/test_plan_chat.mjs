/* 学业规划「对话框式」页面的契约测试（纯 Node，不开浏览器、不起服务）

 跑法：node tools/test_plan_chat.mjs

 为什么要有这个文件：
   这页是「对话框」形态：整页只有一个对话，不是表单 + 生成按钮 + 结果框。
   它最容易被**顺手改回去** —— 把输入框加回来、把天数做成下拉框，页面照样
   能跑、也不报错，但那已经不是这一页的设计。

   所以这里把三件事钉死：
     ① 生成设置表单 / 生成按钮 / 结果框 / 独立调用记录块都**不出现**；
     ② **天数只能从话里认**（页面上没有天数输入框，这是天数的唯一来源）；
     ③ 发送时**必须带上课表** —— 漏了它，AI 会答「你还没有添加任何课程」。

   本文件不需要浏览器，秒级完成，适合放进每次改动的自检链。
*/
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { loadWeekHelpers } from "./_week_helpers.mjs";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const HTML = fs.readFileSync(path.join(ROOT, "frontend/plan.html"), "utf8");
const JS = fs.readFileSync(path.join(ROOT, "frontend/js/planner-plan.js"), "utf8");
const CSS = fs.readFileSync(path.join(ROOT, "frontend/css/style.css"), "utf8");
const CORE = fs.readFileSync(path.join(ROOT, "frontend/js/planner-core.js"), "utf8");
const COMMON = fs.readFileSync(path.join(ROOT, "frontend/js/common.js"), "utf8");

let pass = 0, fail = 0;
function check(title, cond, detail = "") {
  if (cond) { pass++; console.log(`  [PASS] ${title}${detail ? "  " + detail : ""}`); }
  else { fail++; console.log(`  [FAIL] ${title}  ${detail}`); }
}

/* ===========================================================================
   ① 天数识别：把 planner-plan.js 的「纯函数区」抠出来在 Node 里 eval
   ---------------------------------------------------------------------------
   这两行标记是**契约**：纯函数区里不许出现 DOM / localStorage，
   否则这里 eval 就会炸。文件里那段注释也写了这条。
   =========================================================================== */
const PURE_START = JS.indexOf("   纯函数区（工具");
const PURE_END = JS.indexOf("/* ==================== 纯函数区结束");
check("planner-plan.js 里能定位到「纯函数区」标记",
  PURE_START > 0 && PURE_END > PURE_START,
  `start=${PURE_START} end=${PURE_END}`);

const PURE_SRC = PURE_START > 0 && PURE_END > PURE_START
  ? JS.slice(JS.lastIndexOf("/*", PURE_START), PURE_END)
  : "";

const sandbox = {};
// 开场简报 buildBriefing 用 coursesOnDate() 判断「今天有没有课」——
// 口径函数在 common.js（首页也要用），这里先把它载进全局，纯函数区才跑得起来。
Object.assign(globalThis, loadWeekHelpers());
if (PURE_SRC) {
  // eslint-disable-next-line no-eval
  eval(PURE_SRC + ";sandbox.detectDays = detectDays;"
    + "sandbox.DAYS_DEFAULT = DAYS_DEFAULT; sandbox.DAYS_MAX = DAYS_MAX;"
    + "sandbox.buildBriefing = buildBriefing; sandbox.planTodayISO = planTodayISO;"
    + "sandbox.planDateISO = planDateISO; sandbox.isPlanDayLine = isPlanDayLine;"
    + "sandbox.followupChips = followupChips;");
}
const detectDays = sandbox.detectDays;
const DAYS_DEFAULT = sandbox.DAYS_DEFAULT;
const DAYS_MAX = sandbox.DAYS_MAX;
const buildBriefing = sandbox.buildBriefing;
const planTodayISO = sandbox.planTodayISO;
const followupChips = sandbox.followupChips;

console.log("\n--- ① 天数从自然语言里认（下拉框撤了，这是天数的唯一来源）---");
check("默认天数是 7（与后端 / 界面文案一致）", DAYS_DEFAULT === 7, `实际 ${DAYS_DEFAULT}`);
check("上限 30（与后端 max(1, min(30, days)) 对齐，别一边 30 一边 14）",
  DAYS_MAX === 30, `实际 ${DAYS_MAX}`);

// 暂时性死区（TDZ）防护：`let planDays = DAYS_DEFAULT;` 若排在
//   `const DAYS_DEFAULT = 7;` **前面**，脚本顶层就抛 ReferenceError，
//   后果是**整页全哑**（后面的函数都没定义、按钮点了没反应），
//   而语法检查和小白读代码都看不出来 —— 这个 bug 是真浏览器 e2e 抓到的。
const iDaysDefault = JS.indexOf("const DAYS_DEFAULT");
const iPlanDays = JS.indexOf("let planDays");
check("DAYS_DEFAULT 的声明排在用到它的 let planDays 之前（否则整页 TDZ 全哑）",
  iDaysDefault > 0 && iPlanDays > iDaysDefault,
  `const DAYS_DEFAULT@${iDaysDefault}  let planDays@${iPlanDays}`);

if (typeof detectDays === "function") {
  const cases = [
    ["帮我排 3 天", undefined, 3],
    ["排三天", undefined, 3],
    ["我要两周的", undefined, 14],
    ["2周", undefined, 14],
    ["从明天开始排 14 天", undefined, 14],
    ["来个半个月的", undefined, 15],
    ["排一个月", undefined, 30],
    // 上限/下限：说 60 天不能真的排 60 天（后端也只有 30 天数据）
    ["排 60 天", undefined, 30],
    ["排 0 天", undefined, 1],
    // 认不出来的必须**沿用上一次**：追问「再细一点」时跳回 7 天是最烦人的
    ["再细一点", 3, 3],
    ["期末数据结构冲 90 分，顺便把六级过了", undefined, 7],
    // 「周末」「周一」不是天数，不能被当成 14 天
    ["这周末想放松一下", 5, 5],
  ];
  for (const [text, prev, want] of cases) {
    const got = detectDays(text, prev);
    check(`「${text}」${prev ? `（上一轮 ${prev} 天）` : ""} -> ${want} 天`,
      got === want, `实际 ${got}`);
  }
} else {
  fail++; console.log("  [FAIL] 纯函数区没抠出 detectDays —— 后面 12 条断言全部跳过");
}

/* ===========================================================================
   ① b 开场简报
   ---------------------------------------------------------------------------
   简报全是本地算的，没有模型参与，所以每一条都必须**只讲事实**：
   课表空着 ≠ 今天没课；没有天气数据就不提天气；没安排的待办才念。
   这些判断一错，用户第一眼看到的就是假话。
   ===========================================================================
*/
console.log("\n--- ① b 开场简报：先说清今天 ---");
{
  const NOW = new Date(2026, 9, 17, 10, 0);   // 周六 10:00
  const C = (o) => Object.assign({ date: "2026-10-17", type: "course" }, o);
  const WEEK = [
    C({ start: "08:00", end: "09:40", name: "数据结构", location: "博文楼-301" }),
    C({ start: "14:00", end: "15:40", name: "大学英语", location: "知行楼A203" }),
    { date: "2026-10-18", type: "course", start: "10:00", end: "11:40", name: "高等数学" },
  ];

  const b1 = buildBriefing(WEEK, [], null, NOW);
  check("有今天 2 节课 → 说清「今天 2 节课」", /今天 2 节课/.test(b1), b1.replace(/\n/g, " / "));
  check("报的是**下一节**（10:00 时下一节是 14:00 大学英语，不是已上完的 08:00）",
    /接下来是 14:00 的大学英语/.test(b1), b1.replace(/\n/g, " / "));
  check("带上上课地点（学生会照着走）", /知行楼A203/.test(b1));
  check("说清最后一节几点结束", /15:40 结束/.test(b1));
  check("日期带星期（周六）", /10 月 17 日（周六）/.test(b1));

  const b2 = buildBriefing(WEEK, [], null, new Date(2026, 9, 17, 21, 0));
  check("20:00 之后 → 说「都上完了」，不再说「接下来」",
    /都上完了/.test(b2) && !/接下来是/.test(b2), b2.replace(/\n/g, " / "));

  // 下午三点打开这页，它得说"这会儿在上什么"—— 正在上的课不能说成"接下来"
  const b5 = buildBriefing(WEEK, [], null, new Date(2026, 9, 17, 14, 30));
  check("正在上课时说「这会儿正在上」，不说「接下来」",
    /这会儿正在上 14:00 的大学英语/.test(b5) && !/接下来是/.test(b5),
    b5.replace(/\n/g, " / "));
  check("正在上课时不重复报结束时间（「15:40 结束」只出现一次）",
    (b5.match(/15:40 结束/g) || []).length === 1, b5.replace(/\n/g, " / "));

  // 这条是「不许凭空断言」的守卫：课表空 ≠ 今天没课
  const b3 = buildBriefing([], [], null, NOW);
  check("课表为空时说「时间表还是空的」，**不许**说「今天没有课」",
    /时间表还是空的/.test(b3) && !/今天没有课/.test(b3), b3.replace(/\n/g, " / "));

  const b4 = buildBriefing(
    [{ date: "2026-10-19", type: "course", start: "08:00", end: "09:40", name: "x" }], [], null, NOW);
  check("课表有内容但今天真没课 → 才说「今天没有课」", /今天没有课/.test(b4), b4.replace(/\n/g, " / "));

  const rainy = buildBriefing(WEEK, [], { weather: "小雨", temperature: "22" }, NOW);
  const sunny = buildBriefing(WEEK, [], { weather: "多云", temperature: "26" }, NOW);
  check("有雨就说带伞", /带伞/.test(rainy), rainy.replace(/\n/g, " / "));
  check("晴天不提带伞，只报温度", !/带伞/.test(sunny) && /26℃/.test(sunny), sunny.replace(/\n/g, " / "));
  check("没有天气数据 → 整句不提（不写「天气未知」这种废话）",
    !/℃|带伞/.test(b3), b3.replace(/\n/g, " / "));

  check("只念**没安排时间**的待办（2 条 → 「2 件事还没安排时间」）",
    /2 件事还没安排时间/.test(buildBriefing(WEEK, [
      { title: "a", placed: false }, { title: "b", placed: false },
    ], null, NOW)));
  check("全都安排好了就不提待办（别在伴学页重复念日程）",
    !/件事/.test(buildBriefing(WEEK, [{ title: "a", placed: true }], null, NOW)));
  check("已完成的不算（open 里混进 done 也不念）",
    !/件事/.test(buildBriefing(WEEK, [{ title: "a", placed: false, done: true }], null, NOW)));

  check("不传时间也能跑（默认取真现在）", typeof buildBriefing(WEEK, [], null) === "string");
  check("今天 ISO 用本地时区（23:30 不会算成明天）",
    planTodayISO(new Date(2026, 9, 17, 23, 30)) === "2026-10-17",
    planTodayISO(new Date(2026, 9, 17, 23, 30)));
}

/* ===========================================================================
   ① c 追问胶囊
   ---------------------------------------------------------------------------
   回答下面会给 1~3 个可点的追问。两条硬要求：
     · 只按回答内容挑，**不能瞎给**（回答里没有排期却给「记成待办」，点了没东西可记）；
     · 「记成待办」那句必须带**指代词**（"刚才那份"）—— 后端正是靠它决定要不要
       把上一条回答一起带给模型。两边是一对，改了这句就得改 planner.py 的 ANAPHORA。
   ===========================================================================
*/
console.log("\n--- ① c 追问胶囊 ---");
{
  const PLAN_TEXT = "**第 1 天（周六）**\n- 19:00-20:30 数据结构 第 6 章，做完 20 道题";
  const c1 = followupChips(PLAN_TEXT);
  check("有计划排期 → 给「记成待办」", c1.some((c) => c.label === "记成待办"),
    JSON.stringify(c1.map((c) => c.label)));
  check("有计划排期 → 也给「再细一点」", c1.some((c) => c.label === "再细一点"));
  check("「记成待办」那句话说清了「刚才那份」——后端靠这个词决定要不要带上下文",
    c1.some((c) => c.label === "记成待办" && /刚才/.test(c.ask)),
    (c1.find((c) => c.label === "记成待办") || {}).ask || "");
  check("最多 3 个（多了会喧宾夺主）", c1.length <= 3, String(c1.length));

  // 真跑出来的计划**都带 find_free_slots 的 trace**，走的是 traceChips 而不是
  //   textChips。这一条若没覆盖，「记成待办」在真实对话里就不会出现。
  const fp1 = followupChips({
    content: "2026-11-16（周一）：\n- 09:00-10:05 复习高等数学",
    trace: [{ tool: "find_free_slots", ok: true, summary: "算出 7 天共 31.5 小时空档" }],
  });
  check("有调用记录的计划也给「记成待办」", fp1.some((c) => c.label === "记成待办"),
    JSON.stringify(fp1.map((c) => c.label)));
  check("有调用记录时那句话仍带「刚才」", fp1.some((c) => c.label === "记成待办" && /刚才/.test(c.ask)),
    (fp1.find((c) => c.label === "记成待办") || {}).ask || "");

  const fp2 = followupChips({
    content: "这周有空档的日期有：10月17日（周六）、10月18日（周日）。",
    trace: [{ tool: "find_free_slots", ok: true, summary: "算出 2 天共 6 小时空档" }],
  });
  check("只列空档（有 trace）也不给「记成待办」", !fp2.some((c) => c.label === "记成待办"),
    JSON.stringify(fp2.map((c) => c.label)));

  const c2 = followupChips("这周有空档的日期有：10月17日（周六）、10月18日（周日）。");
  check("只列空档 → 建议「按空档排 5 天」", c2.some((c) => /按空档排/.test(c.label)),
    JSON.stringify(c2.map((c) => c.label)));
  check("只列空档时**不许**给「记成待办」（没有任务可记）",
    !c2.some((c) => c.label === "记成待办"));

  const c3 = followupChips("平远楼位于北区。");
  check("提到楼 → 问「在哪个校区」", c3.some((c) => /校区/.test(c.label)),
    JSON.stringify(c3.map((c) => c.label)));

  const c4 = followupChips("好的。");
  check("什么线索都没有就不给胶囊（别为了填满而编）", c4.length === 0, JSON.stringify(c4));
  check("空文本不会崩", Array.isArray(followupChips("")) && followupChips("").length === 0);

  /* ---- 有调用记录时：按**这一轮做了什么**给下一步（与竞赛包一致） ---- */
  const tr = (content, ...trace) => followupChips({ content, trace });

  const d1 = tr("手册里没有这条。", { tool: "search_campus_docs", hit: false });
  // 拒答后给的方向是「还能找谁 / 手册里都有什么」，**不该**再给
  // 「这个流程要跑几个部门」——那一轮压根没有流程可讲。
  check("检索拒答 → 给「教务处怎么联系」，不推「这个流程要跑几个部门」",
    d1.some((c) => /教务处/.test(c.ask)) && !d1.some((c) => /几个部门/.test(c.ask)),
    JSON.stringify(d1.map((c) => c.label)));

  // 「没连上」不是「没写」：这时候推「手册里都写了哪些流程」= 把故障说成学校没规定
  const dErr = tr("这次没能连上学校手册的检索 —— 不是「手册里没写」。",
    { tool: "search_campus_docs", ok: false, hit: false });
  check("检索没连上 → 不推「手册里都写了哪些流程」",
    !dErr.some((c) => /手册里都写了哪些流程/.test(c.ask)),
    JSON.stringify(dErr.map((c) => c.label)));
  check("检索没连上 → 仍给「教务处怎么联系」这条出口",
    dErr.some((c) => /教务处/.test(c.ask)), JSON.stringify(dErr.map((c) => c.label)));

  const d2 = tr("按校历，2027-01-21 开始放寒假。", { tool: "search_campus_docs", hit: true });
  check("命中校历 → 给「图书馆几点开门」这类换轨问题",
    d2.some((c) => /图书馆/.test(c.ask)), JSON.stringify(d2.map((c) => c.label)));

  const w1 = tr("明天多云，22~28℃。", { tool: "get_weather" });
  check("查过天气 → 追问仍围绕天气（不要再问课表）",
    w1.every((c) => /天气|带伞|寒假|降温/.test(c.ask)), JSON.stringify(w1.map((c) => c.label)));

  const f1 = tr("这周有空档：周三下午、周五上午。", { tool: "find_free_slots" });
  check("算过空档 → 给「帮我排 3 天」",
    f1.some((c) => /帮我排 3 天/.test(c.label)), JSON.stringify(f1.map((c) => c.label)));

  const t1 = tr("你记了 3 件待办。", { tool: "list_todos" });
  check("读过待办 → 不给「记成待办」（刚看过，不是要写）",
    !t1.some((c) => /记成待办/.test(c.label)), JSON.stringify(t1.map((c) => c.label)));

  /* ---- 候选池与轮换：同一功能要能给出不止一套下一步 ---- */
  check("每类给 4 条候选（渲染时只取 2 条，但池子要有变化）",
    w1.length === 4, `${w1.length} 条`);
  const w2 = tr("后天有雨，18~22℃。", { tool: "get_weather" });
  check("提问没变、回答变了 → 第二条追问也跟着变（不是死板一套）",
    w2[1] && w1[1] && w2[1].ask !== w1[1].ask,
    `${w1[1] && w1[1].ask} / ${w2[1] && w2[1].ask}`);
  check("但第一条永远是最贴题的那句（轮换不许把上下文顶掉）",
    /带伞/.test(w1[0].ask) && /带伞/.test(w2[0].ask), `${w1[0].ask} / ${w2[0].ask}`);
  check("候选池里没有重复句",
    new Set(w1.map((c) => c.ask)).size === w1.length,
    JSON.stringify(w1.map((c) => c.ask)));

  const broke = tr("天气服务这次没连上。",
    { tool: "get_weather", ok: false });
  check("工具失败时不再推同一句天气（那是让人往墙上撞）",
    !broke.some((c) => /明天要带伞|后天天气/.test(c.ask)),
    JSON.stringify(broke.map((c) => c.label)));

  // 快路（没有 trace）也要有下一步：食堂回答里能认出是哪一家
  const canteen = followupChips("那就 **东区餐厅 3 楼 · 六点鲜包（包子·早餐）** 吧。\n"
    + "（随机挑的，不代表它更好吃；想吃别的说「换一家」就行。）");
  check("食堂快答也有追问：给「换一家」",
    canteen.some((c) => c.label === "换一家"), JSON.stringify(canteen.map((c) => c.label)));
  check("从回答里认出食堂名 → 能给「东区餐厅有什么 / 怎么走」",
    canteen.some((c) => /东区餐厅有什么/.test(c.ask))
    && canteen.some((c) => /到东区餐厅怎么走/.test(c.ask)),
    JSON.stringify(canteen.map((c) => c.label)));
  // 路线那颗必须自带起点：只写「东区餐厅怎么走」会反问「从哪走」，点了等于撞墙
  check("路线气泡带起点（「从图书馆到…」）",
    canteen.filter((c) => /怎么走/.test(c.ask)).every((c) => /^从/.test(c.ask)),
    JSON.stringify(canteen.map((c) => c.ask)));
}

/* ===========================================================================
   ② HTML：该有的在、该没的没了
   =========================================================================== */
console.log("\n--- ② plan.html：对话框在，旧表单不存在 ---");
const has = (s) => HTML.includes(s);

check("有对话区容器 #plan-chat", has('id="plan-chat"'));
check("有输入框 #plan-msg", has('id="plan-msg"'));
check("有发送按钮 #btn-plan-send", has('id="btn-plan-send"'));
check("回车即可发送", /onkeydown="onPlanInputKey\(event\)"/.test(HTML));
check("输入框是 textarea（单行 input 会把长目标裁掉）",
  /<textarea[^>]*id="plan-msg"/.test(HTML));
check("输入时自动长高（三行封顶）", /oninput="autoGrowPlanInput\(this\)"/.test(HTML));
check("发送按钮绑的是 sendPlan()", has('onclick="sendPlan()"'));
check("有清空对话的入口", has('onclick="clearPlanChat()"'));
check("页脚提示位 #plan-tip 在（天数怎么改全靠它说）", has('id="plan-tip"'));

// 这几条钉住「其他样式已移除」：这些控件不应再出现。
//   必须先**剥掉 HTML 注释**再断言：plan.html 里那段注释正是在说明
//      "这些控件已移除"，直接匹配源码会把**正确实现判成失败**。
//      （同一条约束在这个项目里已经出现过：断言"界面不含某词"之前要先剥注释。）
const HTML_NO_COMMENT = HTML.replace(/<!--[\s\S]*?-->/g, "");
const hasVisible = (s) => HTML_NO_COMMENT.includes(s);

const GONE = [
  ["生成设置表单标题", "生成设置"],
  ["学习目标输入框", 'id="goal"'],
  ["计划天数下拉框", 'id="days"'],
  ["年级输入框", 'id="grade"'],
  ["专业输入框", 'id="major"'],
  ["生成计划按钮", 'id="btn-plan"'],
  ["单独的结果框", 'id="plan"'],
  ["单独的 Agent 调用记录块", 'id="agent-trace"'],
];
for (const [what, needle] of GONE) {
  check(`旧样式不再出现：${what}（${needle}）`, !hasVisible(needle));
}
check("没有裸的 <select>（天数不再是下拉框选的）", !/<select/i.test(HTML_NO_COMMENT));

check("引入了 planner-plan.js", /src="js\/planner-plan\.js\?v=/.test(HTML));

/* ===========================================================================
   ② b 快捷命令胶囊（用户 ：「显示一些快捷命令在输入框上」）
   ---------------------------------------------------------------------------
   这一排最容易出现的两种退化，都**不会报错**，所以只能用断言钉住：
     · 胶囊越加越多、或者混进一个后端根本没有工具支持的问法
       （比如「帮我写论文」）→ 点了只会得到一段无关的话，等于自曝短板；
     · 为了排版方便改回 `<div onclick>` → 键盘和读屏用户点不到，
       也违反全站「可点击必须是真 button/a」的规范。
   =========================================================================== */
console.log("\n--- ② b plan.html：快捷命令胶囊 ---");

const CHIP_ROW = /class="chip-row" id="plan-chips"/.test(HTML);
check("有快捷命令行 #plan-chips", CHIP_ROW);

// 胶囊住进 <template>，由 renderPlanChat() 搬到开场白下面；**不能**留成
// 输入框上方那条独立行 —— 那种排法看着像"发送设置"的一部分，而不是开场白的例子。
check("胶囊有模板 #plan-chips-tpl（加载时不渲染）",
  /<template id="plan-chips-tpl">/.test(HTML));
{
  const iTpl = HTML.indexOf('<template id="plan-chips-tpl">');
  const iChips = HTML.indexOf('class="chip-row" id="plan-chips"');
  const iClose = HTML.indexOf("</template>", iChips);
  const iInput = HTML.indexOf('id="plan-msg"');
  check("胶囊整块裹在 template 里（不再占输入框上方那一行）",
    iTpl > 0 && iChips > iTpl && iClose > iChips && iClose < iInput,
    `tpl@${iTpl} chips@${iChips} close@${iClose} input@${iInput}`);
}
check("开场白下方克隆这排胶囊，且只在对话为空时显示",
  /function greetChipsHtml\(\)/.test(JS)
  && /if \(planMessages\.length\) return "";/.test(JS)
  && /\+ greetChips/.test(JS));
check("克隆后补一次图标注入（template 里的元素扫不到，否则是空 span）",
  /if \(greetChips\) hydrateIcons\(\);/.test(JS));
check("开场白最后那句「下面的常用问法」只在胶囊真显示时才出现",
  /greetChips \? "\\n" \+ GREET_CHIPS_LINE : ""/.test(JS));
// 用户截图：「手机端就留『你有什么功能』，要不然放不下」——
// 5 颗在 390px 上折成 4~5 行，开场白被顶得老高。
check("手机端只留第一颗胶囊（display:none，不留空位也不进 Tab 序列）",
  /@media \(max-width: 620px\) \{[\s\S]*?\.msg\.ai \.stack \.chip-row \.chip:nth-child\(n \+ 2\) \{ display: none; \}/.test(CSS));
check("开场白那句不写「几个」（手机端只有一颗，写「几个」自相矛盾）",
  !/下面有几个常用问法/.test(JS));

const CHIP_TAGS = HTML_NO_COMMENT.match(/<button[^>]*class="chip"[^>]*>/g) || [];
// 首屏固定 5 条：
//   用户有什么功能 / 我记了哪些事 / 随机推荐一家档口 / 明天天气怎么样 / 什么时候放寒假。
//   其余能力（空档、排计划、写待办）不再占首屏，改由**追问气泡**按上下文出现。
check("首屏胶囊是 5 个（只放任何账号都用得上的问法）",
  CHIP_TAGS.length === 5, `实际 ${CHIP_TAGS.length} 个`);
check("胶囊都是真 <button type=\"button\">（不是 div+onclick）",
  CHIP_TAGS.length > 0 && CHIP_TAGS.every(t => /type="button"/.test(t) && /class="chip"/.test(t)));
check("页面里没有裸的 div+onclick（全站无障碍规范）",
  !/<div[^>]*\sonclick=/i.test(HTML_NO_COMMENT));

// 每个胶囊都要有 data-ask，而且必须是**完整句子**：
// 「排一下」这种发给模型只会换来一句反问，用户白等一分钟。
const ASKS = [...HTML_NO_COMMENT.matchAll(/data-ask="([^"]+)"/g)].map(m => m[1]);
check("每个胶囊都有 data-ask", ASKS.length === CHIP_TAGS.length,
  `ask=${ASKS.length} chip=${CHIP_TAGS.length}`);
check("data-ask 都是完整句子（长度 >= 6，别只写「排一下」）",
  ASKS.length > 0 && ASKS.every(s => Array.from(s).length >= 6),
  ASKS.map(s => `${s}(${Array.from(s).length})`).join(" / ").slice(0, 120));
check("data-ask 都以问号或句号收尾（是话，不是关键词）",
  ASKS.length > 0 && ASKS.every(s => /[？?。]$/.test(s)));

// 首屏这 5 个问法要能对上后端真有的能力（对方答不出来就是白点）
{
  const want = [
    ["能力清单", /功能/, "small_talk()"],
    ["读待办", /待办/, "list_todos"],
    ["档口", /档口/, "_canteen_reply"],
    ["天气", /天气/, "get_weather"],
    /* 这一条守的是「有一个问学期时间的胶囊 -> search_campus_docs」。
       它容易悄悄失效 —— 校历能不能被检索到取决于 `docs_fallback.py` 的别名表
       （寒假/开学/放假 -> 《…学年校历》），所以那儿还有一条守卫
       （tools/test_docs_fallback.py）。 */
    ["学期时间", /寒假|暑假|放.*假|开学/, "search_campus_docs"],
  ];
  const joined = ASKS.join(" ");
  for (const [name, re, tool] of want) {
    check(`有「${name}」的问法（对得上 ${tool}）`, re.test(joined));
  }
}

// 空档 / 排计划 / 写待办 这三件事没丢，只是从首屏挪到了**追问气泡**里：
// 由 planner-plan.js 的 traceChips() 按这一轮调过的工具生成。
{
  const JS = fs.readFileSync(path.join(ROOT, "frontend/js/planner-plan.js"), "utf8");
  check("追问里有「空档/排计划」（find_free_slots 那一支）",
    /find_free_slots/.test(JS) && /帮我排 3 天/.test(JS));
  check("追问里有「写待办」的后续（list_todos / create_todo 那一支）",
    /list_todos|create_todo/.test(JS));
}

// 图标名必须真的在 icons.js 里 —— 写错一个名字不会报错，只是那个位置空白
{
  const ICONS = fs.readFileSync(path.join(ROOT, "frontend/js/icons.js"), "utf8");
  const names = [...HTML_NO_COMMENT.matchAll(/data-icon="([a-z_]+)"/g)]
    .map(m => m[1])
    .filter(n => !["brain", "chat", "wand"].includes(n)); // 页头/按钮上的，前面已存在
  const missing = names.filter(n => !new RegExp(`\\b${n}\\s*:`).test(ICONS));
  check("胶囊用的图标名在 icons.js 里都存在（写错只会静默变空白）",
    missing.length === 0, missing.length ? `缺：${missing.join(",")}` : `${names.length} 个全在`);
}

console.log("\n--- ③ planner-plan.js：对话逻辑 ---");
for (const fn of ["sendPlan", "clearPlanChat", "renderPlanChat", "pushPlanMsg",
                  "traceHtml", "planMsgHtml", "showPlanWaiting", "updatePlanTip",
                  "askQuick", "setChipsBusy"]) {
  check(`定义了 ${fn}()`, new RegExp(`function ${fn}\\s*\\(`).test(JS));
}

// ---- 页面的三条结构契约 ----
// ① 单步调用记录不再摆「标题 + N 步」那套盒子：手机上它占掉近三分之一屏，
//    而里面只有「读了一次课表」。压成一行，答案就能在首屏里看见。
check("单步调用记录压成一行（.at-one，不摆标题+计数）",
  /if \(steps\.length === 1\)/.test(JS) && /at-one/.test(JS));
check("单步那块样式真的存在（.at-one 隐藏标题）",
  /\.at-one \{/.test(CSS) && /\.at-one \.at-head \{ display: none; \}/.test(CSS));
// ② 课表为空时，开场白劝用户「去时间表导入」却没有入口 —— 补一条直达链接。
//    放在 .chip-row 之外：窄屏那条规则只显示第一颗胶囊，塞进去会被一起藏掉。
check("课表为空时给「去导入课程」直达链接",
  /plan-empty-link/.test(JS) && /href="planner.html"/.test(JS));
check("它不塞进 .chip-row（否则窄屏只剩第一颗时会被藏掉）",
  JS.indexOf('class="plan-empty-link"') > JS.indexOf("return html"));
// ③ 清空对话不可撤销（本地 + 云端一起清），先问一句 —— 和情绪对话/删除课程同一套。
check("清空对话前有确认",
  /function clearPlanChat\(\)[\s\S]{0,260}?confirm\(/.test(JS));

// ---- 快捷命令的行为契约----
{
  const SEND = JS.slice(JS.indexOf("async function sendPlan"), JS.indexOf("function clearPlanChat"));
  // 这条是**真 bug 的守卫**：按钮 disabled 挡不住回车 ——
  //   输入框的 onkeydown 是内联的，disabled 状态照样调 sendPlan()。
  //   用户发完又问一句、再按回车，就会并发跑两轮 Agent（各 4 轮工具调用，都烧额度）。
  check("sendPlan 一进来就挡重入（否则回车能并发开出两轮请求）",
    /async function sendPlan\(\)[\s\S]{0,400}?if \(btn\.disabled\) return;/.test(JS));
  check("等待期间胶囊一起置灰（否则连点胶囊也会并发）",
    /btn\.disabled = true;[\s\S]{0,200}?setChipsBusy\(true\)/.test(SEND));
  // 失败/超时也要放开：忘了放开的话，一次网络错误会让整排胶囊永久点不动
  check("finally 里放开胶囊（否则一次失败就永久点不动）",
    /finally\s*\{[\s\S]*?setChipsBusy\(false\)/.test(SEND));

  // 模型卡住时要有出口：卡到一分钟只能刷新页，连刚打的字一起丢
  check("等待时能取消（abort 真的传到 fetch）",
    /showPlanWaiting\(estimatedMs\(askKind\), askKind, function/.test(SEND)
    && /signal: ac\.signal/.test(SEND)
    && /\.wait-cancel/.test(CSS));
  check("取消 = 这句当没发过（撤提问、字放回输入框）",
    /if \(cancelled\) \{[\s\S]{0,220}?planMessages\.pop\(\)/.test(SEND)
    && /input\.value = text;/.test(SEND)
    && /已取消，这句话放回输入框了/.test(SEND));
  check("取消的那轮不记耗时（否则下一轮预估只剩 1 秒）",
    /if \(!cancelled\) rememberMs\(/.test(SEND));
  check("骨架总览是标题行，不混进进度列表（否则顺序读起来是倒的）",
    /wait-skel-head/.test(JS) && /\.wait-skel-head \{/.test(CSS));

  const ASK = JS.slice(JS.indexOf("function askQuick"), JS.indexOf("async function sendPlan"));
  check("输入框已有内容时不顶掉用户的话（只追加、不代发）",
    /const typed = input\.value\.trim\(\);/.test(ASK)
    && /\$\{typed\}，\$\{ask\}/.test(ASK)
    && /if \(typed\) \{[\s\S]*?return;/.test(ASK));
  check("输入框空着时点了就直接发（快捷命令省的就是这一步）",
    /input\.value = ask;\s*[\r\n]+\s*autoGrowPlanInput\(input\);\s*[\r\n]+\s*sendPlan\(\);/.test(ASK)
    || /input\.value = ask;[\s\S]{0,80}sendPlan\(\);/.test(ASK));

  // 回车键的三条边界：
  //   textarea 里回车默认是**换行**，所以必须 preventDefault，否则会插进一个空行；
  //   Shift+Enter 要留给用户换行；输入法选字时的回车绝不能当发送
  //   （中文打「高数」按回车选词，漏判就会把半截拼音发出去）。
  const KEY = JS.slice(JS.indexOf("function onPlanInputKey"));
  check("Enter 发送前要 preventDefault（textarea 里回车默认是换行）",
    /onPlanInputKey[\s\S]{0,700}?preventDefault\(\)/.test(JS));
  check("Shift+Enter 不发送，留给换行",
    /if \(e\.shiftKey\) return;/.test(JS));
  check("输入法选字中不发送（isComposing / keyCode 229 两个都判）",
    /e\.isComposing \|\| e\.keyCode === 229/.test(JS));
  check("自动长高有 3 行封顶（上限现算，不写死）",
    /lineHeight \* 3|lineHeight\)\(\) \|\| 21|Math\.round\(lh \* 3/.test(JS));
  check("胶囊取的是 data-ask，不是按钮上的短文案",
    /getAttribute\("data-ask"\)/.test(ASK));
}

// 调用记录要挂在 **AI 自己那条消息**里。单独一块 div 飘在表单下面，
//   正是"看起来不像 Agent"的根源，所以这条要钉住。
// 重开页面时最后一条计划不该重新晕一遍：四十行的气泡空一两秒，看着像没加载出来
check("只有这一轮新拿到的回答才晕开（历史不重播）",
  /let inkNext = false/.test(JS)
  && /const isFresh = inkNext && planMessages\.length > inkedUpTo/.test(JS)
  && /if \(isFresh\)/.test(JS)
  && /inkNext = false;\s*\n\s*inkedUpTo = planMessages\.length;/.test(JS));
// 计划动辄四五十行：逐字包 span 要两秒，刚等完十几秒的人第一眼是糊字，
// 而且换行被改写会把「从开头读」的滚动位置带偏。
check("长计划不逐字晕开（只有一两句的短回答才做动效）",
  /days\.length >= 2/.test(JS) && /length <= 80\)/.test(JS));
check("多天计划按天依次入场（不是整块砸下来）",
  /classList\.add\("is-stagger"\)/.test(JS)
  && /--i/.test(JS) && /animation: planDayIn/.test(CSS)
  && /prefers-reduced-motion: reduce[\s\S]{0,120}is-stagger/.test(CSS));
check("空对话时开场白从顶部开始（贴底会把第一句切掉半截）",
  /if \(!planMessages\.length\) \{[\s\S]{0,160}box\.scrollTop = 0;/.test(JS));
check("新回答比对话区高时从开头读（不落到计划的最后一天）",
  /offsetHeight > box\.clientHeight - 24/.test(JS)
  && /fresh\.offsetTop - 10/.test(JS));

check("工具调用记录由 traceHtml() 渲染，且挂在 AI 消息内部（不是独立区块）",
  /function planMsgHtml/.test(JS)
  && /traceHtml\(m\.trace\)/.test(JS)
  && /class="msg ai"><div class="stack">/.test(JS));

// 开场白和"AI 的回答"长得一模一样（都是 .bubble.plan-text），验收脚本靠 greeting 类区分。
// 少了这个类，「AI 回了几条」会把开场白也算进去，导致 e2e 在第一轮就误判成功。
check("开场白带 greeting 类（e2e 靠它把开场白和真回答分开）",
  /class="bubble plan-text greeting"/.test(JS));

// 计划正文带一点点排版（**小标题**），但**必须先转义再替换** ——
//   顺序反了就是给自己开一个 XSS 口子（正文里可能有任意用户输入）。
{
  const seg = JS.slice(JS.indexOf("function planTextHtml"), JS.indexOf("function planMsgHtml"));
  const iEsc = seg.indexOf("escapeHtml");
  const iRep = seg.indexOf(".replace(");
  check("计划正文先转义、再套加粗（顺序反了就是 XSS 口子）",
    iEsc > 0 && iRep > iEsc, `escapeHtml@${iEsc} replace@${iRep}`);
}

// core 里那句 `callIfDefined("...")` 是**按名字**找函数的：找不到就静默跳过。
//   所以页面里的函数一改名，这里不改**不会报任何错**，只是"课表变了页脚提示不刷新"。
//   这类静默失效只能靠断言钉住。
check("planner-core 刷新时叫的是页面上真实存在的函数名（updatePlanTip）",
  /callIfDefined\("updatePlanTip"\)/.test(CORE) && !/callIfDefined\("renderPlanHint"\)/.test(CORE));

// 防回归：「AI 看到空课表」是真实边界（刚导入还没保存时库里是空的）
check("发送时带上当前课表（别改回只发 goal/days）",
  /courses:\s*\(typeof courses/.test(JS) && /\.map\(stripLocal\)/.test(JS));
check("发送时带上对话上下文 history（多轮追问才接得住）",
  /history,/.test(JS) || /history:/.test(JS));

// 顺序守卫：history 必须在 push 当前这条**之前**取。
//   反了的话，同一句话会既在 history 里、又作为 goal 发一次（提示词里说两遍）。
const iHistory = JS.indexOf("const history = planMessages");
const iPush = JS.indexOf('pushPlanMsg({ role: "user"');
check("history 在 push 用户消息之前取（否则同一句话会发两遍）",
  iHistory > 0 && iPush > 0 && iHistory < iPush,
  `history@${iHistory} push@${iPush}`);

// 等待体验：这三条是用户 定的口径，学业规划页照搬
const WAIT_BLOCK = JS.slice(JS.indexOf("const WAIT_LINES"), JS.indexOf("function pickOne"));
check("等待文案**不含省略号**",
  !/[…]{1}|\.\.\.|。。。/.test(WAIT_BLOCK));
check("超出预估后不报负数秒数（改用安抚语）", /left > 1\s*\?/.test(JS));
// 用户截图：问「什么时候放寒假」，等待气泡里却是"在算未来几天的空档，
// 算完就给用户排每天的安排" —— 答的是校历，提示却在说排计划，看着像答错了题。
check("等待文案按问句分三套（plan / docs / quick）",
  /const WAIT_LINES = \{/.test(JS) && /\n  plan: \[/.test(JS)
  && /\n  docs: \[/.test(JS) && /\n  quick: \[/.test(JS));
check("分组只用来选文案、不参与路由（注释里写明）", /不参与路由/.test(JS));
// 实测：上一轮排过计划之后问「今天有几节课」，按钮变成「正在排」、
// 气泡报「大概还要 60 秒」，而课表答案不到一秒就回来了。
// 问课是取事实，必须先于 plan 与「短句沿用上一轮」判。
check("问课/查课表不按「排计划」报时（quick 先于 plan）",
  JS.indexOf('if (ASK_KIND.quick.test(s)) return "quick"') > 0
  && JS.indexOf('if (ASK_KIND.quick.test(s)) return "quick"')
     < JS.indexOf('if (ASK_KIND.plan.test(s)) return "plan"'));
check("只有像追问的短句才沿用上一轮类别（独立短句不沿用）",
  JS.indexOf("const follow = s.length <= 12") > 0
  && JS.indexOf("那|这|改|换|再|还|然后|接着") > 0);
check("耗时预估按类别分开记（别拿排计划的 60 秒给「查一条流程」报时）",
  /function etaKey\(kind\)/.test(JS) && /estimatedMs\(askKind\)/.test(JS)
  && /rememberMs\(Date\.now\(\) - t0, askKind\)/.test(JS));
check("按钮字跟着问句走（正在排 / 正在查）",
  /askKind === "plan" \? "正在排" : "正在查"/.test(JS));
check("短追问沿用上一轮类别（算在 push 之前，否则反查到的是自己）",
  JS.indexOf("const askKind = guessAskKind(text)") > 0
  && JS.indexOf("const askKind = guessAskKind(text)") < JS.indexOf('pushPlanMsg({ role: "user"'));
check("等待气泡不进对话记录（只挂 DOM 节点）",
  /stack\.appendChild\(bubble\)/.test(JS) && !/pushPlanMsg\(\{\s*role:\s*"assistant",\s*content:\s*pickOne/.test(JS));

// CSS：计划正文必须保留换行、AI 气泡必须比普通气泡宽
console.log("\n--- ④ 样式：长计划的观感 ---");
check("AI 气泡保留换行（计划是分天分条的，塌成一段没法照做）",
  /\.msg \.bubble\.plan-text \{ white-space: pre-wrap;/.test(CSS));
check("对话容器显式写回 white-space: normal（否则模板里的换行会渲染成空行）",
  /\.plan-chat-box \{[^}]*white-space: normal/.test(CSS));
check("AI 气泡比普通气泡宽（计划很长，挤在 78% 里会拖得过分）",
  /\.msg\.ai \.stack \{[^}]*max-width: 92%/.test(CSS));
check("调用记录进气泡后不再要下外边距", /\.at-inline \{ margin: 0; \}/.test(CSS));

// 快捷命令胶囊：窄屏要能横向滑，**不能换行**（换行会把输入框一直往下顶）
check("胶囊不换行（允许换行的话窄屏会折成三行，一屏只剩胶囊）",
  /\.chip \{[^}]*white-space: nowrap/.test(CSS));
check("胶囊行横向滚动（窄屏放不下时能滑，不是被裁掉）",
  /\.chip-row \{[^}]*overflow-x: auto/.test(CSS));
check("胶囊行藏掉滚动条（移动端那根灰杠很难看）",
  /\.chip-row::-webkit-scrollbar \{ display: none; \}/.test(CSS)
  && /\.chip-row \{[^}]*scrollbar-width: none/.test(CSS));
check("胶囊内的图标清掉全局 margin-right（间距交给 gap，否则图标后多一段空白）",
  /\.chip \.h-ico \{ margin: 0;/.test(CSS));
check("忙碌态真的置灰（视觉上要能看出点不动）",
  /\.chip:disabled \{ opacity: \.5/.test(CSS));

// 手机整页当聊天用：固定内容占掉五百多，再给对话区 40dvh 会把输入框与提示
// 挤出首屏（页高 951 / 视口 844）。整页 flex，对话区吃掉剩余高度。
check("手机上对话区吃掉剩余高度（输入框与提示留在首屏）",
  /\.page-plan main\.container \{[\s\S]{0,120}min-height: calc\(100dvh - var\(--topbar-h\)\)/.test(CSS)
  && /\.page-plan \.plan-chat-box \{[\s\S]{0,80}flex: 1 1 0/.test(CSS));
check("开场白那排能滑到全部 5 颗（回答里的追问仍只留 1 颗）",
  /\.page-plan \.msg\.ai \.stack #plan-chips \{[\s\S]{0,200}flex-wrap: nowrap/.test(CSS)
  && /#plan-chips \.chip:nth-child\(n\)/.test(CSS));

/* ===========================================================================
   ⑤ 计划正文按天分块
   ---------------------------------------------------------------------------
   一周的计划原为一坨纯文本，七天的日期、时段、任务一样粗细
   想找"今天做什么"得从头扫到尾。现在每天一个块、时间单独一列。
   这里直接 eval 渲染函数来钉结构 —— 纯字符串处理，不需要浏览器。
   ===========================================================================
*/
console.log("\n--- ⑤ 计划正文按天分块 ---");

const RENDER_START = JS.indexOf("function planBold");
// 终点用下一个函数的定义位置，不要用注释原文去锚 —— 注释改一个字就断，而断掉时
// 只是"跳过这段测试"，看起来还是全绿（这种静默失效最贵）。
const RENDER_END = JS.indexOf("function planMsgHtml");
check("planner-plan.js 里能定位到分块渲染那一组函数",
  RENDER_START > 0 && RENDER_END > RENDER_START,
  `start=${RENDER_START} end=${RENDER_END}`);

const RENDER_SRC = RENDER_START > 0 && RENDER_END > RENDER_START
  ? JS.slice(RENDER_START, RENDER_END)
  : "";
let planTextHtml = () => "";
if (RENDER_SRC) {
  // IIFE 包起来：planTextHtml 用到的 planTodayISO / escapeHtml 都在里面自给自足，
  // 不往模块作用域里塞任何声明（两次 eval 同名 const 会直接抛错）。
  // escapeHtml 直接从 common.js 抠出来用，不要在这里再抄一遍 ——
  // 抄的那份一旦和真实实现不一致（比如少转义一个引号），测出来的安全性就是假的。
  const ESC_AT = COMMON.indexOf("function escapeHtml");
  const ESC_END = ESC_AT >= 0 ? COMMON.indexOf("\n}", ESC_AT) + 2 : 0;
  const ESC_SRC = ESC_AT >= 0 && ESC_END > ESC_AT ? COMMON.slice(ESC_AT, ESC_END) : "";
  check("能定位到 common.js 的 escapeHtml（分块渲染要用它）", Boolean(ESC_SRC));
  planTextHtml = (0, eval)("(function(){"
    + ESC_SRC + PURE_SRC + RENDER_SRC + "return planTextHtml;})()");
}

function isoPlus(n) {
  const d = new Date();
  d.setDate(d.getDate() + n);
  const p = (x) => String(x).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}
const WD = ["日", "一", "二", "三", "四", "五", "六"];
const wdOf = (n) => WD[new Date(Date.now() + n * 86400000).getDay()];

const WEEK_PLAN = [
  `**${isoPlus(0)}（周${wdOf(0)}）**`,
  "- 09:45-11:00 数据结构：手写第 6 章遍历代码",
  "- 14:00-15:30 英语：精读 1 篇真题",
  "",
  `**${isoPlus(1)}（周${wdOf(1)}）**`,
  "- 08:00-09:30 数据结构：重做昨天错的 3 道",
  "- 12:00-13:00 午餐和休息",
].join("\n");

const weekHtml = planTextHtml(WEEK_PLAN);
// 样本是**两天**（今天 + 明天）：两个块；学习段 3 条（午餐那条算 rest，不算时段列）
check("每天包成一个块", (weekHtml.match(/class="plan-day"/g) || []).length === 2,
  String((weekHtml.match(/class="plan-day"/g) || []).length));
check("时段单独一列（时间一行、任务一行，扫左边就是时间轴）",
  (weekHtml.match(/class="plan-time"/g) || []).length === 3,
  String((weekHtml.match(/class="plan-time"/g) || []).length));
check("今天那一块挂「今天」标记",
  /plan-today[^>]*>今天</.test(weekHtml));
check("标题里的 ** 不会裸着留下", !/\*\*/.test(weekHtml));
check("「午餐和休息」单独一种样式（不当成学习任务）", /class="plan-rest"/.test(weekHtml));

const QA = "你可以问我：\n1. 排一份期末计划\n2. 查学校手册\n这不是计划，不该分块。";
check("不是计划的回答不分块（一句「你好」不该被包进 plan-day）",
  !/plan-day/.test(planTextHtml(QA)));

const FALLBACK = [
  `· 第 1 天（${isoPlus(0)} 周${wdOf(0)}）`,
  "    - 上午 08:00-11:30：攻难点 / 写作业（最难的事放在最前面）",
  `· 第 2 天（${isoPlus(1)} 周${wdOf(1)}）`,
  "    - 下午 14:00-17:00：刷题 / 实验 / 项目实践",
].join("\n");
check("AI 不可用时的本地兜底计划（「第 N 天」）也能分块",
  (planTextHtml(FALLBACK).match(/class="plan-day"/g) || []).length === 2,
  planTextHtml(FALLBACK).slice(0, 120));

// 最后一天之后的【执行建议】是整份计划的尾注，不是那一天的任务。
//   之前它们被塞进最后一个 plan-day 块里 —— 5 条建议看起来像那天排了 5 件事
//   。
const TAILED = [
  `· 第 1 天（${isoPlus(0)} 周${wdOf(0)}）`,
  "    - 08:00-10:00：过一遍范围",
  `· 第 2 天（${isoPlus(1)} 周${wdOf(1)}）`,
  "    - 13:00-14:00：换一类题型巩固",
  "【执行建议】",
  "1. 每天先做最难的那件事。",
].join("\n");
const tailHtml = planTextHtml(TAILED);
check("最后一天之后的「执行建议」按说明渲染，不塞进那一天",
  (tailHtml.match(/class="plan-day"/g) || []).length === 2
  && (tailHtml.match(/class="plan-note"/g) || []).length >= 2,
  tailHtml.slice(-240));

// 兜底计划里的「已有安排：10:05-10:50 计算机网络」是**课**，不是自习。
//   前缀被整段吃掉时，这一行和「08:00-10:00 过一遍范围」长得一模一样 ——
//   用户扫下来会以为十点那格能安排自己的事，而那正是上课时间。
// 必须给**两天**：`planTextHtml` 只在认出两个以上日期行时才分块，
//    只写一天会原样返回纯文本，这条断言就永远看不到 is-class。
const CLS_LINE = planTextHtml(
  `· 第 1 天（${isoPlus(0)} 周${wdOf(0)}）\n`
  + "    - 已有安排：10:05-10:50 计算机网络\n"
  + "    - 08:00-10:00：过一遍范围\n"
  + `· 第 2 天（${isoPlus(1)} 周${wdOf(1)}）\n`
  + "    - 13:00-14:00：换一类题型巩固\n");
check("「已有安排」标成课（is-class + 「课」标签），不和自习长得一样",
  /is-class/.test(CLS_LINE) && /plan-tag/.test(CLS_LINE), CLS_LINE.slice(0, 160));
check("普通任务不带课标签",
  (CLS_LINE.match(/is-class/g) || []).length === 1,
  String((CLS_LINE.match(/is-class/g) || []).length));

// 作息计划（早睡早起）每行只有一个钟点：「- 23:30 上床 —— …」。
//   没有区间的行若落进 plan-note，时间不进左列 —— 整张作息表看着像几段说明。
const HABIT_LINE = planTextHtml(
  `· 第 1 天（${isoPlus(0)} 周${wdOf(0)}）\n`
  + "    - 23:30 上床 —— 比目标晚半小时\n"
  + "    - 06:50 起床 —— 不管昨晚几点睡\n"
  + `· 第 2 天（${isoPlus(1)} 周${wdOf(1)}）\n`
  + "    - 23:00 上床 —— 到点就关灯\n");
check("单个钟点（23:30 上床）也进时间列，不当成灰色注释",
  (HABIT_LINE.match(/class="plan-time"/g) || []).length === 3
  && /23:30<\/span>/.test(HABIT_LINE) && /06:50<\/span>/.test(HABIT_LINE),
  HABIT_LINE.slice(0, 220));

// 只有一天的带时段计划（「周六上午去图书馆复习英语」）也要进分块，
//   否则时间列全丢，三条任务躺成一段纯文本。
const ONE_DAY = [
  `2026-11-21（周${wdOf(5)}）上午的学习计划如下：`,
  "- 08:00-10:00：复习英语",
  "- 10:30-12:00：做英语限时自测",
].join("\n");
const oneHtml = planTextHtml(ONE_DAY);
check("只有一天的带时段计划也进分块（时间列不丢）",
  /plan-day/.test(oneHtml)
  && (oneHtml.match(/class="plan-time"/g) || []).length === 2,
  oneHtml.slice(0, 160));
check("只有日期、没有时段的问句仍走直出（不被包成计划块）",
  !/plan-day/.test(planTextHtml("2026-11-21 这天有课吗？")));

check("计划正文照样转义（XSS 边界没被分块破坏）",
  !/<img/.test(planTextHtml(`2026-11-16（周一）\n- 08:00-09:00 <img src=x onerror=alert(1)>`)));

check("CSS：每天一块之间的间距 / 时间列等宽数字",
  /\.plan-day \{/.test(CSS) && /font-variant-numeric: tabular-nums/.test(CSS));
check("CSS：窄屏时间列不再定宽（否则数字会竖着排）",
  /@media \(max-width: 520px\)[^@]*\.plan-time \{ min-width: 0;/.test(CSS));

/* ===========================================================================
   ⑨ 日期行识别：模型写「」也必须分块
   ---------------------------------------------------------------------------
   这是实际运行撞出来的：模型某次把七天计划的日期写成「（周日）：」
     而识别器只认「」，于是一天都没认出来 —— 整份计划退化成一大段纯文本，
     分块、时间左列、「今天」标签全部失效，页面上像把 markdown 原样贴了出来。
     模型每次用哪种写法不固定，所以四种写法都要钉住。
   ===========================================================================
*/
console.log("\n--- ⑨ 日期行：四种写法都要认出来，且不许误伤正文 ---");
const planDateISO = sandbox.planDateISO;
const isPlanDayLine = sandbox.isPlanDayLine;
check("「2026年11月22日（周日）」→ 2026-11-22",
  planDateISO("2026年11月22日（周日）") === "2026-11-22", planDateISO("2026年11月22日（周日）"));
check("「2026-11-22（周日）」→ 2026-11-22",
  planDateISO("2026-11-22（周日）") === "2026-11-22");
check("「11月22日」补今年", planDateISO("11月22日").endsWith("-11-22"), planDateISO("11月22日"));
// 跨年：只有月日时补「离今天最近」的那一年，不能一律补今年。
//   一律补今年的话，「12月31日」在 1 月 1 日凌晨看会差整整一年 ——
//   `iso === today` 永远不成立，「今天」标签直接消失。
check("1 月 1 日看「12月31日」→ 归到上一年",
  planDateISO("12月31日（周四）", new Date(2027, 0, 1)) === "2026-12-31",
  planDateISO("12月31日（周四）", new Date(2027, 0, 1)));
check("12 月 31 日看「1月2日」→ 归到下一年",
  planDateISO("1月2日（周六）", new Date(2026, 11, 31)) === "2027-01-02",
  planDateISO("1月2日（周六）", new Date(2026, 11, 31)));
check("不跨年时仍是今年",
  planDateISO("11月22日", new Date(2026, 10, 18)) === "2026-11-22");
check("不存在的月日（2月30日）宁可认不出来，也不许 Date 自己进位",
  planDateISO("2月30日", new Date(2026, 10, 18)) === "",
  planDateISO("2月30日", new Date(2026, 10, 18)));
check("中文日期行算「一天的开头」", isPlanDayLine("2026年11月22日（周日）：") === true);
check("「截止 2026-11-20 交表」不算（日期不在行首）",
  isPlanDayLine("截止 2026-11-20 交表，记得带材料。") === false);
check("「第 3 天（2026-11-21 周六）」仍然算", isPlanDayLine("第 3 天（2026-11-21 周六）") === true);

const CN_DATE_PLAN = "2026年11月22日（周日）：\n- 09:00-11:00 复习数据结构\n\n"
  + "2026年11月23日（周一）：\n- 09:00-11:00 做基础题";
const cnHtml = planTextHtml(CN_DATE_PLAN);
check("中文日期计划真的分成了两块",
  (cnHtml.match(/class="plan-day"/g) || []).length === 2,
  `块数=${(cnHtml.match(/class="plan-day"/g) || []).length}`);
check("时间被拎进左列（不是和任务挤在一行）",
  (cnHtml.match(/class="plan-time"/g) || []).length === 2);

// 模型也常把日期和时段写在同一行，且后面几天的条目不带列表符：
//   2026-12-04（周五）晚上19:00-21:00：高数，搭建框架
//   2026-12-05（周六）
//   19:00-21:00 英语，专项突破
// 这行整句超过 48 字时，按整行长度判会把这一天漏掉、任务挂到上一天下面。
const INLINE_PLAN = "2026-12-04（周五）晚上19:00-21:00：高数，搭建这周要考的范围框架，标出不会的部分\n"
  + "2026-12-05（周六）\n19:00-21:00 英语，专项突破，挑最弱的一块集中攻\n"
  + "2026-12-06（周日）\n19:00-21:00 高数，综合题";
check("日期行带着长任务时仍算「一天的开头」",
  isPlanDayLine("2026-12-04（周五）晚上19:00-21:00：高数，搭建这周要考的范围框架，标出不会的部分") === true);
const inlineHtml = planTextHtml(INLINE_PLAN);
check("日期与时段同行：仍分成三天",
  (inlineHtml.match(/class="plan-day"/g) || []).length === 3,
  `块数=${(inlineHtml.match(/class="plan-day"/g) || []).length}`);
check("无列表符的时段条目也进左列（三条都在）",
  (inlineHtml.match(/class="plan-time"/g) || []).length === 3,
  `时间列=${(inlineHtml.match(/class="plan-time"/g) || []).length}`);
check("日期行只剩日期，时段没留在标题里",
  !/plan-day-h[^>]*>[^<]*(?:19:00-21:00)/.test(inlineHtml));

// 第三种写法：日期 + 时段 + 任务，**中间没有冒号**。
//   12/04 19:00-21:00 高数，搭建这周要考的范围框架
// 标题从**第一个冒号**切会被钟点里的冒号切断 —— 标题成了「12/04 19」、
// 正文成了「00-21:00 高数…」，时间列印出半天。
const NO_COLON_PLAN = "12/04 19:00-21:00 高数，搭建这周要考的范围框架\n"
  + "12/05 19:00-21:00 英语，专项突破";
const ncHtml = planTextHtml(NO_COLON_PLAN);
check("没有冒号的「日期 时段 任务」：标题只到日期",
  // 「今天」徽章会挂在日期后面（跑测试当天正好是 12/04 时才有）——
  //   断言不能假定那天不是今天，否则每天过零点就红一次。
  /<div class="plan-day-h">12\/04(?:<span class="plan-today">今天<\/span>)?<\/div>/.test(ncHtml),
  ncHtml.slice(0, 120));
check("标题里不许留半截钟点（12/04 19）",
  !/plan-day-h[^>]*>[^<]*\s\d{1,2}<\/div>/.test(ncHtml));
check("正文不许从分钟开始（「00-21:00 高数」）",
  !/plan-what">00-21:00/.test(ncHtml) && !/plan-note">00-21:00/.test(ncHtml));
check("没冒号时任务仍进左列（两条都在）",
  (ncHtml.match(/<span class="plan-time">19:00-21:00<\/span>/g) || []).length === 2,
  `时间列=${(ncHtml.match(/class="plan-time"/g) || []).length}`);
check("全角冒号的时段也认（19：00-20：00）",
  /plan-time">19:00-20:00</.test(
    planTextHtml("12/04 19：00-20：00 高数\n12/05 19：00-20：00 英语")));
// 只有单个钟点、没有区间：「12/04 19:00 小组讨论」。
//   标题按第一个冒号切成「12/04 19」，正文「00 小组讨论」又不含时间，
//   两边都不认 —— 这一节内容会整段消失（渲染出来只剩日期，没有任务）。
const oneClock = planTextHtml("12/04 19:00 小组讨论\n12/05 09:00 交表");
check("单个钟点的行整段保留（标题只到日期、时间进左列）",
  /plan-time">19:00</.test(oneClock) && /小组讨论/.test(oneClock)
  && /plan-time">09:00</.test(oneClock) && /交表/.test(oneClock), oneClock.slice(0, 160));

// 模型偶尔同一天写两遍日期行（「（周三）今天」+「（周三）今天」），
// 两种写法都识别得出来 —— 于是同一天出现两个标题、两个「今天」标签。
const T0 = isoPlus(0);
const DUP_DAY = `${T0}（周${wdOf(0)}）今天\n${T0}（周${wdOf(0)}）今天\n- 09:00-11:00 复习数据结构`;
const dupHtml = planTextHtml(DUP_DAY);
check("同一天写了两遍日期行 -> 只开一个块、只挂一个「今天」",
  (dupHtml.match(/class="plan-day"/g) || []).length === 1
  && (dupHtml.match(/plan-today/g) || []).length === 1,
  `块数=${(dupHtml.match(/class="plan-day"/g) || []).length} `
  + `今天=${(dupHtml.match(/plan-today/g) || []).length}`);

console.log("\n" + "=".repeat(60));
console.log(`  结论: ${pass} 通过 / ${fail} 失败`);
console.log("=".repeat(60) + "\n");
process.exit(fail ? 1 : 0);
