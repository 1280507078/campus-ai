// @ts-check
/* 学业规划 · 学业规划子页（**对话式**）
   ------------------------------------------------------------------
   页面为**单一对话框**：下方输入，上方由 Agent 作答。

   交互模型：对话而非表单。表单形态（学习目标、计划天数、年级、专业
   四个控件 + 生成按钮 + 独立结果框）在感知上属于"填表 → 等待 → 出结果"，
   与"由助手自行查资料后作答"是两种模型，即使后台同样调用了工具。

   对话形态下的四点差异：
     · 目标以自然语言输入，不再填写输入框；
     · **天数从话里识别**（「排 3 天」「排两周」均可，未提及则沿用上一轮，默认 7 天），
       见 detectDays()；
     · Agent 的工具调用记录**挂在对应的回答内**，不单独置于页面其他位置；
     · 支持多轮：上文的对话会一并发送，「改成两周」「再细一点」可接续。

   依赖 planner-core.js（courses 状态 / api / onEl / stripLocal）。

   ⚠️ 修改此处须保留的约束：
      生成计划时**必须把当前课表一并传给后端**。
      若只发送 `{goal, days}`，后端只能从数据库读取 Course 表；
      用户「刚导入尚未保存」时库中为空，模型会回答
      「你还没有添加任何课程，目前你的课表是空的」。
      因此 body 中携带 courses。
   ================================================================== */

/* ===========================================================================
   状态与常量
   =========================================================================== */

/** 对话记录存本地：换页回来还能看到上一次排的计划。 */
const PLAN_CHAT_KEY = "plan_chat_history";
/** 此前用的天数。用户不说天数时沿用 —— 下拉框已移除，改为依赖此键保存。 */
const PLAN_DAYS_KEY = "plan_days";
/** 本地最多留几条消息。计划正文很长，不设上限会把 localStorage 撑爆。 */
const PLAN_CHAT_KEEP = 12;

/* ===========================================================================
   纯函数区（工具 tools/test_plan_chat.mjs 会把这段单独抠出来 eval，
   所以**这里不许引用 DOM / localStorage / 任何浏览器全局**，
   常量也要放在这一段里面 —— 抠出去之后外面那些声明是不存在的）
   =========================================================================== */

/** 天数默认值 / 上下限（与后端 max(1, min(30, days)) 对齐，别一边 30 一边 14）。 */
const DAYS_DEFAULT = 7;
const DAYS_MAX = 30;

/**
 * 从输入里认「要排几天」。
 *
 * 为什么需要它：下拉框被撤掉了（需求："其他样式去掉"），
 * 但天数是个**真参数**（决定 Agent 排几天、也决定发给后端的天数），不能丢。
 * 于是改成从自然语言里认 —— 这本来也更符合"对话"这件事。
 *
 * 认的顺序是**从具体到笼统**，先数字后汉字：
 *   「3 天」/「三天」/「2周」/「两周」/「半个月」/「一个月」
 * 都认不出来就**沿用此前**（比如追问「再细一点」时不该跳回 7 天）。
 *
 * @param {string} text 用户这一轮说的话
 * @param {number} [prev] 此前用的天数
 * @returns {number} 1~30 之间的天数
 */
function detectDays(text, prev) {
  const s = String(text || "");
  const CN = { 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9, 十: 10 };
  const clamp = (n) => Math.max(1, Math.min(DAYS_MAX, Math.round(n)));
  let m;

  if ((m = s.match(/(\d+)\s*天/))) return clamp(Number(m[1]));
  // 「周」单独出现时不算（「周末」「周一会很忙」都不是在说排几天），所以要求前面有数字或汉字数词
  if ((m = s.match(/(\d+)\s*个?\s*周/))) return clamp(Number(m[1]) * 7);
  if ((m = s.match(/([一两二三四五六七八九十])\s*天/))) return clamp(CN[m[1]]);
  if ((m = s.match(/([一两二三四五六七八九十])\s*个?\s*周/))) return clamp(CN[m[1]] * 7);
  if (/半个月/.test(s)) return 15;
  if (/一个月/.test(s)) return 30;

  const p = Number(prev);
  return clamp(p >= 1 && p <= DAYS_MAX ? p : DAYS_DEFAULT);
}

/* ==================== 纯函数区结束 ==================== */

/* ---------------------------------------------------------------------------
   ⚠️ 这两个 `let` 必须放在纯函数区**之后**。
      若 `let planDays = DAYS_DEFAULT;` 出现在 `const DAYS_DEFAULT = 7;` 之前，
      页面脚本会整体中断：`const`/`let` 存在暂时性死区，声明执行前访问即抛出
      `ReferenceError`；异常发生在顶层，后续函数均未定义，按钮点击无响应。
      该问题无法通过阅读代码发现，需由浏览器 e2e 覆盖。
   =========================================================================== */

/** 对话记录：[{role:"user"|"assistant", content:string, trace?:Array}] */
let planMessages = [];
let planDays = DAYS_DEFAULT;

// 是否有一轮请求正在进行。
// ★ 仅禁用按钮不足以阻止并发：输入框回车由内联 `onkeydown` 直接调用 sendPlan()，
//   不受按钮 disabled 约束。等待期间再次回车会**并发**发起两轮：
//   两次模型调用（额度翻倍）、两条回复乱序插入对话，history 还会取到
//   尚未落定的上下文。
let planBusy = false;

/* ===========================================================================
   渲染
   =========================================================================== */

/** 开场白：把"能聊什么"一次说清楚，省得用户对着空框发呆。 */
const PLAN_GREETING =
  "你好，我是你的规划助手。说说你的目标就行 —— 比如"
  + "「期末数据结构冲 90 分，顺便把六级过了」，或者「这周想把高数补一补」。\n"
  + "我会先读你的时间表、算出这期间的空档，再排出每天几点到几点做什么。\n"
  + "想排几天直接说（「排 3 天」「排两周」都行），不说就按 7 天来。";

/** 工具名 -> 给人看的说法。后端返回的是函数名，直接摆给用户看太技术了。 */
const TOOL_LABELS = {
  get_timetable: "读取我的时间表",
  get_class_schedule: "查询节次作息",
  find_free_slots: "计算空闲时段",
  get_building_info: "识别上课地点",
  get_weather: "查询天气",
  search_campus_docs: "查学校手册",
  // 往时间表里写一条固定安排（不是排计划）
  add_schedule: "写入我的时间表",
};

/**
 * 「查看依据」折叠块：把这一步查到的原文片段摊开。
 *
 * ★ 为什么要有它：回答末尾那行 `来源：《休学手续办理流程》` 是**结论**，
 *   学生没有办法核对。评审查代码时会问「你怎么知道它没编」——
 *   能当场点开原文，这个问题就不用解释。
 *
 * 折叠而不是直接铺开：片段动辄一百多字，铺开会把回答挤到屏幕外，
 * 而绝大多数时候用户只想看答案。默认收起、点开看原文，是按需取证的顺序。
 *
 * @param {Array<{source?:string,section?:string,text?:string}>|undefined} list
 * @returns {string} HTML，空数组时是空串（这一步没有依据就不显示）
 */
function snippetsHtml(list) {
  const items = (Array.isArray(list) ? list : [])
    .filter(s => s && (s.text || s.source));
  if (!items.length) return "";
  const rows = items.map((s, i) => {
    // 手册入库时章节名常常等于文件名（《休学手续办理流程》/「休学手续办理流程」），
    // 照抄会渲染成《X》X —— 一样就不重复
    const dup = s.section && s.source && s.section.trim() === s.source.trim();
    const head = escapeHtml(s.source ? "《" + s.source + "》" : "片段 " + (i + 1))
      + (s.section && !dup ? `<span class="at-snip-sec">${escapeHtml(s.section)}</span>` : "");
    return `<li class="at-snip"><div class="at-snip-head">${head}</div>`
      + `<p class="at-snip-text">${escapeHtml(s.text || "")}</p></li>`;
  }).join("");
  return `<details class="at-more"><summary>查看依据 · ${items.length} 篇</summary>`
    + `<ol class="at-snips">${rows}</ol></details>`;
}

/**
 * 渲染 **Agent 的工具调用记录**（一条回答一份，贴在回答上方）。
 *
 * 这一块是「学业规划」和普通「AI 问答」最直观的区别：用户能看见它不是凭空生成，
 * 而是**先查了课表、又算了空档，才动笔**。对答辩/演示来说，这一屏比计划本身更有说服力
 * —— 它把「function calling / tool use」这件本来藏在后端的事摊开了。
 *
 * @param {Array<{tool:string,args?:object,ok?:boolean,summary?:string}>|null} trace
 *        后端返回的调用轨迹。**空/null 时整块不渲染** —— AI 不可用降级成本地计划时
 *        就是空数组，这时候留一个空框只会让人以为出错了。
 * @returns {string} HTML，可能是空串
 */
function traceHtml(trace) {
  const steps = (Array.isArray(trace) ? trace : []).filter(s => s && s.tool);
  if (!steps.length) return "";

  const items = steps.map(s => {
    const label = TOOL_LABELS[s.tool] || s.tool;
    const summary = escapeHtml(s.summary || "");
    // 三种状态要画出区别，不能都是绿勾：
    //   · ok === false  跑失败了（红）—— 「Agent 说它查了」否则无法证伪
    //   · hit === false 跑通了但没这条（灰）—— 拒答时画成绿勾等于说「查到了」
    //   · 其余          拿到东西了（绿）
    const bad = s.ok === false;
    const miss = !bad && s.hit === false;
    const ico = bad ? "⚠️" : miss ? "○" : "✓";
    return `<li class="at-step${bad ? " at-step-bad" : miss ? " at-step-miss" : ""}">`
      + `<span class="at-ico">${ico}</span>`
      + `<span class="at-name">${escapeHtml(label)}</span>`
      + (summary ? `<span class="at-sum">${summary}</span>` : "")
      + snippetsHtml(s.snippets)
      + `</li>`;
  }).join("");

  return `<div class="agent-trace at-inline">`
    + `<div class="at-head">规划助手调用记录`
    + `<span class="at-count">${steps.length} 步</span></div>`
    + `<ol class="at-list">${items}</ol></div>`;
}

/**
 * 计划正文 -> 带基础排版的 HTML。
 *
 * 模型输出的计划为 **Markdown 风格纯文本**：「**10月15日（周四）：**」这类
 * 小标题、`- ` 开头的条目。渲染进对话气泡后字号更大，
 * 未处理的 `**` 会显示为裸符号。
 *
 * ⚠️ 安全边界：**先 `escapeHtml` 再替换**。顺序颠倒会引入 XSS
 *    （计划正文可包含任意用户输入内容）。此处只识别 `**加粗**` 一种记号，
 *    不引入第三方 Markdown 库：计划较长且需逐字渲染，引入库只会增加耗时与不确定性。
 *
 * @param {string} text
 * @returns {string}
 */
function planTextHtml(text) {
  return escapeHtml(String(text || ""))
    .replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>")
    .replace(/^###?\s+(.+)$/gm, "<b>$1</b>")
    // ★ 行内反引号：模型可能把「`来源：《图书馆开放时间》`」连同反引号一起输出，
    //   而正文只识别加粗，反引号会显示为裸符号。
    //   此处只**去除**，不渲染为 <code>：正文中的反引号并非代码标记，
    //   渲染为等宽块会让「来源」一行看起来像另一段代码。
    //   提示词中已不再用反引号举例，此处为兜底。
    .replace(/`([^`\n]+)`/g, "$1")
    // 出处那行（`来源：《休学手续办理流程》`）单独成块、灰一档：
    // 它是**证据**不是答案，和正文糊在一起学生会以为"这句话也是结论"。
    // 连前面的换行一起吃掉 —— .chat-box 是 pre-wrap，留着会多一个空行。
    .replace(/\n*来源：([^\n]+)/g, '<span class="doc-src">来源：$1</span>');
}

/* ===========================================================================
   回答下方的跳转按钮
   ---------------------------------------------------------------------------
   与后端 `PlanAction` 一一对应（label / href / hint）。目前仅情绪类回答携带：
   提出「我最近睡不好」后，回答下方提供直接进入「情绪陪伴」的入口，
   用户无需自行前往顶栏并重新输入原话。

   ⚠️ href 只放行**站内相对地址**。后端当前返回常量 + 原话（已 urlencode），
      但这段代码将来可能接别处的 action，`javascript:` 进 href 就是一个 XSS 口子。
      判据：带协议头（`xxx:`）或协议相对（`//`）的一律丢掉。
   =========================================================================== */

/** @param {string} h @returns {string} 安全的站内地址，不安全则空串 */
function safeHref(h) {
  const s = String(h || "").trim();
  if (!s) return "";
  if (/^[a-z][a-z0-9+.-]*:/i.test(s)) return "";   // javascript: / data: / http:
  if (s.startsWith("//")) return "";               // 协议相对，会跳到别的站
  return s;
}

/** 把 action 渲染成一行（没有就返回空串，什么都不占）。 */
function actHtml(a) {
  if (!a || typeof a !== "object") return "";
  const href = safeHref(a.href);
  if (!href) return "";
  const hint = a.hint ? `<p class="plan-act-hint">${escapeHtml(a.hint)}</p>` : "";
  return `<div class="plan-act">`
    + `<a href="${escapeHtml(href)}">${escapeHtml(a.label || "去这里")}`
    + `<span aria-hidden="true">→</span></a>${hint}</div>`;
}

/* ===========================================================================
   示例问题（胶囊）
   ---------------------------------------------------------------------------
   两个地方用到：
     ① 空对话时 —— 对着输入框不知道能问什么，用户只能自己先想一句；
     ② 一条回答之后 —— 给「接下来还能问什么」，多轮才接得下去。

   两处都只**填进输入框**、不自动发送：点一下就发，来不及改字，
   演示时也容易连点出一串回答。
   =========================================================================== */

/** @param {string[]} items */
function chipsHtml(items) {
  if (!items || !items.length) return "";
  return `<div class="plan-chips">`
    + items.map(t => `<button type="button" class="plan-chip"`
      + ` onclick="fillPlanChip(this)">${escapeHtml(t)}</button>`).join("")
    + `</div>`;
}

/** 点胶囊 -> 填进输入框，光标落到末尾。 */
function fillPlanChip(btn) {
  const input = onEl("plan-msg");
  if (!input || !btn) return;
  input.value = (btn.textContent || "").trim();
  autoGrowPlanInput(input);
  input.focus();
  try { input.setSelectionRange(input.value.length, input.value.length); } catch (e) { /* 忽略 */ }
}

/**
 * 空对话时问什么：有课表就围绕课表问，没有就先给两句不依赖课表的。
 *
 * ⚠️ 每一条都必须**能被稳定回答**：胶囊是该页对外的承诺，点击后无法作答
 *    比不提供更差。因此只保留三类——查课表 / 查手册 / 问能力。
 *    「什么时候放寒假」列入的原因：校历收在文档库中（2026-2027 学年校历），
 *    可给出具体日期与出处；
 *    「你能做什么」由后端固定文案回答，不经过模型，不会编出不存在的功能。
 */
function emptyChips() {
  const n = (typeof courses !== "undefined" ? courses : []).filter(c => c.name).length;
  return n
    ? ["我今天下午有课吗", "什么时候放寒假", "你能做什么"]
    : ["帮我排这周的复习计划", "什么时候放寒假", "你能做什么"];
}

/**
 * 追问建议最终显示哪两条。
 *
 * ★ 必须剔掉**刚问过的那句**：问「明天有几节课」，答完又给一句「明天有几节课」，
 *   点下去问的还是同一件事 —— 看起来像系统没在听。候选池留 3 条、剔掉刚问的、
 *   只显示 2 条，就不会撞。
 *
 * @param {object} m  刚渲染的这条 AI 消息
 * @param {number} idx 它在本轮 `planMessages` 里的下标
 */
function pickChips(m, idx) {
  const prev = planMessages[idx - 1];
  const asked = (prev && prev.role === "user" ? String(prev.content || "") : "").trim();
  const pool = followupChips(m);
  const rest = pool.filter(t => t !== asked);
  return (rest.length ? rest : pool).slice(0, 2);
}

/**
 * 一条回答之后还能问什么 —— 看这一轮**实际用了什么、拿到了什么**决定。
 * 不用固定三句：问完手册却让人接着问课表，等于没读上下文。
 */
function followupChips(m) {
  const trace = (Array.isArray(m && m.trace) ? m.trace : []).filter(t => t && t.tool);
  const tools = trace.map(t => t.tool);
  const docs = trace.filter(t => t.tool === "search_campus_docs").pop();

  if (docs) {
    // ★ 拒答之后不能再给「这个流程要跑几个部门」：这一轮压根没有流程可讲。
    //   那时候用户真正想知道的是「那我该找谁 / 还能问点别的什么」。
    const refused = docs.hit === false
      || /没有(?:相关)?条目|没有写|未收录|查不到/.test(String((m && m.content) || ""));
    if (refused) return ["学校手册里都写了哪些流程", "教务处怎么联系", "你能做什么"];
    // ★ 胶囊一律使用**固定整句**：不拼接检索词与部门数量，
    //   不补主语、不猜上下文。拼接两个不相干的意图会导致点击后答非所问。
    return ["教务处怎么联系", "什么时候放寒假", "图书馆几点开门"];
  }
  if (tools.indexOf("get_building_info") >= 0 || tools.indexOf("get_weather") >= 0) {
    return ["走过去要多久", "博文楼在哪", "什么时候放寒假"];
  }
  // ★ 课表为空时后端回的是「先告诉我你在上什么课」—— 这一轮没有计划可改，
  //   底下挂「帮我改成 3 天」等于让人去改一份不存在的计划。
  //   给出口：一句放行（先按通用节奏排）+ 两句换轨。
  if (/不知道你在上什么课/.test(String((m && m.content) || ""))) {
    return ["先按通用节奏排", "明天有几节课", "什么时候放寒假"];
  }
  // ★ 排过计划（动了 find_free_slots）就围绕这份计划改，别再让人从课表问起
  if (tools.indexOf("find_free_slots") >= 0) {
    return ["帮我改成 3 天", "再细一点", "明天有几节课"];
  }
  if (tools.indexOf("get_timetable") >= 0
      || tools.indexOf("get_class_schedule") >= 0) {
    // ★ 不再给「这周哪天空」：每轮都挂同一句，重复度高，而且和刚答的内容常是一回事
    //   （刚报完明天几节课，再问哪天空等于让人把课表再念一遍）。
    //   换成两句**换轨**的：一句按时段问（新能力）、一句跨到校历。
    return ["明天有几节课", "有晚课吗", "什么时候放寒假"];
  }
  // 走到这儿的多半是"没动工具就答完"的轮次（能力清单、此刻建议、寒暄）——
  // 再给「你能做什么」等于刚答完又问一遍。换成换个方向的：排计划 / 校历。
  return ["帮我排这周的复习计划", "什么时候放寒假", "我现在该干什么"];
}

/**
 * 一条消息 -> HTML。
 *
 * ⚠️ 注意这里**不写跨行的模板字符串**：外层 `.chat-box` 上有 `white-space: pre-wrap`
 *    （那是给"计划正文"用的），模板里的换行和缩进会被原样渲染成空行，
 *    消息之间就会莫名其妙多出一片空白。所以一律用单行拼接。
 *
 * @param {{role:string, content:string, trace?:Array, failed?:boolean}} m
 * @param {boolean} [isLast] 最后一条才挂「接下来还能问什么」
 * @param {number} [idx] 在 planMessages 里的下标（失败那条的「重试」要它定位原话）
 */
function planMsgHtml(m, isLast, idx) {
  if (m.role === "user") {
    return `<div class="msg me"><div class="bubble">${escapeHtml(m.content)}</div></div>`;
  }
  // 失败这一条不给追问建议：这一轮什么都没答上，接着问什么都是空的
  if (m.failed) {
    return `<div class="msg ai"><div class="stack">`
      + `<div class="bubble plan-text plan-failed">${planTextHtml(m.content)}</div>`
      + `<div class="plan-fail-act">`
      + `<button type="button" class="plan-chip" onclick="retryPlan(${Number(idx) || 0})">重试这一句</button>`
      + `</div></div></div>`;
  }
  // AI 这条：调用记录在上、正文在下，一起包在 .stack 里（宽度比普通气泡宽）
  // ★ 带 action（情绪类）的那一条**不挂追问胶囊**：这一轮的下一步很明确 ——
  //   去情绪页。底下再摆两句「帮我排这周的复习计划」，等于刚说完"先不排计划"
  //   就把人往计划上拽。少给一个选项，是把注意力留给那个按钮。
  return `<div class="msg ai"><div class="stack">${traceHtml(m.trace)}`
    + `<div class="bubble plan-text">${planTextHtml(m.content)}</div>`
    + actHtml(m.action)
    + (isLast && !m.action ? chipsHtml(pickChips(m, idx)) : "")
    + `</div></div>`;
}

/**
 * 「重试这一句」：摘掉失败那条，把原话重新发一次。
 *
 * ⚠️ 上一条用户消息要一起摘掉 —— `sendPlan()` 会重新 push 用户这句，
 *    不摘的话对话里会出现两条一模一样的提问，看着像连点了两次。
 */
function retryPlan(idx) {
  const m = planMessages[idx];
  if (!m || !m.retry) return;
  const q = m.retry;
  const keep = planMessages.slice(0, idx);
  const last = keep[keep.length - 1];
  if (last && last.role === "user" && last.content === q) keep.pop();
  planMessages = keep;
  try { localStorage.setItem(PLAN_CHAT_KEY, JSON.stringify(planMessages)); } catch (e) { /* 忽略 */ }
  const input = onEl("plan-msg");
  if (input) { input.value = q; autoGrowPlanInput(input); }
  sendPlan();
}

/** 整屏重绘。开场白**永远在最上面**，清空对话也留着 —— 它是这页的说明书。 */
function renderPlanChat() {
  const box = onEl("plan-chat");
  if (!box) return;
  // 开场白额外挂一个 `greeting` 类：它和"AI 的回答"长得一样（都是 .bubble.plan-text），
  // 验收脚本要靠这个类把两者区分开（数"AI 回了几条"时不能把开场白算进去）。
  // 空对话时才给示例问题：已经聊过还挂着，看着像没生效。
  box.innerHTML = `<div class="msg ai"><div class="stack">`
    + `<div class="bubble plan-text greeting">${escapeHtml(PLAN_GREETING)}</div></div></div>`
    + (planMessages.length ? "" : chipsHtml(emptyChips()))
    + planMessages.map((m, i) => planMsgHtml(m, i === planMessages.length - 1, i)).join("");
  box.scrollTop = box.scrollHeight;
}

/** 追加一条并落盘（只留最近 PLAN_CHAT_KEEP 条，计划正文太占地方）。 */
function pushPlanMsg(msg) {
  planMessages.push(msg);
  if (planMessages.length > PLAN_CHAT_KEEP) {
    planMessages = planMessages.slice(-PLAN_CHAT_KEEP);
  }
  try { localStorage.setItem(PLAN_CHAT_KEY, JSON.stringify(planMessages)); } catch (e) {
    // 存不下（隐私模式 / 配额满）不该影响这一轮对话，静默跳过
    console.warn("[学业规划] 对话记录写本地失败：", e);
  }
  renderPlanChat();
}

/**
 * 页脚那句提示：说清「AI 这次能看到几门课」，并提醒**天数可以直接说**。
 * 天数输入框撤掉之后，这句是用户唯一能知道"还能改天数"的地方。
 */
function updatePlanTip() {
  const tip = onEl("plan-tip");
  if (!tip) return;
  const n = (typeof courses !== "undefined" ? courses : []).filter(c => c.name).length;
  const how = "想改天数直接说「排 3 天」或「排两周」。";
  tip.textContent = n
    ? `已读到你的 ${n} 条时间表安排 —— 我会避开上课时间，只往空档里排。${how}`
    : `当前时间表为空也没关系 —— 直接说「周六 18-19 点上钢琴课」这类话，`
      + `我会写进时间表；想要更贴合就先回时间表页导入课程。${how}`;
}

/* ===========================================================================
   等待体验
   ---------------------------------------------------------------------------
   与「情绪陪伴」页统一口径：
     ① **不使用省略号** —— 连续的点号近似卡死，也显得敷衍；
     ② 给出**预计剩余时间**；
     ③ 措辞保持**温度**。

   本页等待明显长于情绪页（需多轮工具调用并生成 7 天计划，通常 1 分钟以上），
   因此预估兜底值取 60 秒，并使用"Agent 正在处理"的表述。
   =========================================================================== */

const ETA_KEY = "plan_reply_ms";
const ETA_DEFAULT = 60000;        // 排计划：要跑几轮工具 + 写一整天安排
const ETA_DEFAULT_SHORT = 15000;  // 查手册 / 查数据：一次检索或一次接口
/** 低于这个耗时就不记 —— 一次极快的回复会把预估拉得很低，下次真慢下来用户会觉得被骗。 */
const ETA_MIN_RECORD = 8000;
const ETA_MAX_RECORD = 300000;

/** 三类请求分开记：拿排计划的 60 秒去给"查一条流程"报时，等于骗人。 */
function etaKey(kind) { return ETA_KEY + "_" + (kind || "plan"); }

/* 等待文案**按问句类型分三套**。
   单一文案会在文档类问题上给出不相关提示：询问「校园卡怎么补」时显示
   "正在计算空档"，与问题无关。

   ⚠️ 此处分组只用于**选择文案**，不参与路由：路由由后端 route_of() 决定，
      前端判断偏差只影响文案贴切度，不改变回答走向，因此判据可以较粗。 */
const ASK_KIND = {
  plan: /排|计划|规划|安排|作息|复习|冲刺|备考/,
  docs: /手册|流程|办理|材料|规定|手续|申请|补办|补卡|学分|休学|转学|退学|复学|校历|图书馆|报修|一卡通|报销/,
};

/** 猜这句话属于哪类（只影响等待文案与按钮字）。 */
function guessAskKind(text) {
  const s = String(text || "");
  if (ASK_KIND.plan.test(s)) return "plan";
  if (ASK_KIND.docs.test(s)) return "docs";
  // 短追问沿用上一轮的类别：「那要多久」本身没有关键词，但它接的是上一件事。
  // 同理，上一轮查的是手册，这一轮八成还在同一篇里。
  if (s.length <= 10) {
    const last = planMessages.slice().reverse()
      .find(m => m && m.role === "assistant" && Array.isArray(m.trace) && m.trace.length);
    if (last) {
      const tools = last.trace.map(t => t && t.tool);
      if (tools.indexOf("search_campus_docs") >= 0) return "docs";
      if (tools.indexOf("find_free_slots") >= 0) return "plan";
    }
  }
  return "quick";
}

const WAIT_LINES = {
  plan: [
    "我在查你的时间表和空闲时段，先看清楚再动笔。",
    "正在翻你这几天的时间表，看看哪些时段是空的。",
    "先把你的时间表和你说的目标对一遍，马上开始排。",
    "在算未来几天的空档，算完就给你排每天的安排。",
  ],
  docs: [
    "我在翻学校公开的手册，找到原文再回答。",
    "手册按部门分篇，我找对应那一篇，别急。",
    "先核对原文，再决定怎么答 —— 这类问题我不想凭印象说。",
  ],
  quick: [
    "我查一下，这条不用推理，取到数据就告诉你。",
    "稍等，我去查一下这一条。",
    "这个查一下就知道，马上好。",
  ],
};

/** 超出预估之后的话：**不报负数秒数**，换成安抚。 */
const OVERRUN_LINES = {
  plan: [
    "计划要写得细一点，还在写，再等我一会儿。",
    "正在把每天的时间段一条条排出来，马上就好。",
    "就快好了，我想把每个时段都写具体些，别急。",
  ],
  docs: [
    "手册那篇有点长，我在核对原文，别急。",
    "再看一眼原文，免得说错一个字。",
  ],
  quick: [
    "数据还没回来，再等一下。",
    "就快好了，在等接口返回。",
  ],
};

/** @param {string[]} arr */
function pickOne(arr) {
  return arr[Math.floor(Math.random() * arr.length)];
}

/** 预估此处耗时（毫秒）。按问句类型分开取，互不污染。 */
function estimatedMs(kind) {
  const v = Number(localStorage.getItem(etaKey(kind)) || "");
  const fallback = kind === "plan" ? ETA_DEFAULT : ETA_DEFAULT_SHORT;
  return (v >= ETA_MIN_RECORD && v <= ETA_MAX_RECORD) ? v : fallback;
}

/** 记下此处真实耗时，做指数平滑（新值占 4 成）。 */
function rememberMs(ms, kind) {
  if (!(ms >= ETA_MIN_RECORD && ms <= ETA_MAX_RECORD)) return;
  const k = etaKey(kind);
  const prev = Number(localStorage.getItem(k) || "");
  const next = prev >= ETA_MIN_RECORD ? Math.round(prev * 0.6 + ms * 0.4) : Math.round(ms);
  try { localStorage.setItem(k, String(next)); } catch (e) { /* 存不下就算了 */ }
}

/**
 * 在对话流末尾挂一个「正在做」的气泡，每秒更新剩余时间。
 *
 * 这个气泡**不进 planMessages**（那会污染记录、还会被写进 localStorage）——
 * 它只是 DOM 上的临时节点，回复到了就摘掉。
 *
 * @param {number} estMs 预估耗时
 * @param {"plan"|"docs"|"quick"} [kind] 问句类型，只决定说哪套话
 * @returns {{stop: () => void}}
 */
function showPlanWaiting(estMs, kind) {
  const box = onEl("plan-chat");
  if (!box) return { stop() {} };
  const heads = WAIT_LINES[kind] || WAIT_LINES.plan;
  const overs = OVERRUN_LINES[kind] || OVERRUN_LINES.plan;

  const wrap = document.createElement("div");
  wrap.className = "msg ai";
  const stack = document.createElement("div");
  stack.className = "stack";
  const bubble = document.createElement("div");
  bubble.className = "bubble wait-bubble";
  stack.appendChild(bubble);
  wrap.appendChild(stack);
  box.appendChild(wrap);
  box.scrollTop = box.scrollHeight;

  const head = pickOne(heads);
  const t0 = Date.now();

  const paint = () => {
    const left = Math.ceil((estMs - (Date.now() - t0)) / 1000);
    // 还有 1 秒以上就报数；否则换成安抚语 —— 报「还要 -3 秒」比不报更伤信任
    const tail = left > 1 ? `大概还要 ${left} 秒。` : pickOne(overs);
    bubble.innerHTML = `${escapeHtml(head)}`
      + `<span class="wait-eta">${escapeHtml(tail)}</span>`;
    box.scrollTop = box.scrollHeight;
  };
  paint();
  const timer = setInterval(paint, 1000);

  return {
    stop() { clearInterval(timer); if (wrap.parentNode) wrap.remove(); },
  };
}

/* ===========================================================================
   输入框：随内容长高（1~3 行）
   =========================================================================== */

/**
 * 输入框按内容自己长高，最多 3 行，再长就在框里滚。
 *
 * 为什么不用纯 CSS 的 `field-sizing: content`：只有很新的 Chrome 支持，
 * 微信内置浏览器 / iOS Safari 基本没有 —— 手机上等于没写。
 * 为什么必须先 `height = "auto"`：不归零的话删字时高度只涨不缩，
 * 删完一段话输入框还支棱着三行。
 * ⚠️ 3 行的高度要**现算**，不能写死 108px：手机端字号 16px（行高 24）、
 *    桌面端 14px（行高 21），再加上下 padding 各 10 —— 写死一个数就会
 *    「说好 3 行却露出 4 行」或者「只显示 2 行半」。就是露了 4 行。
 */
function autoGrowPlanInput(el) {
  const box = el || onEl("plan-msg");
  if (!box) return;
  const cs = getComputedStyle(box);
  const lh = parseFloat(cs.lineHeight) || 21;
  const pad = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0);
  const max = Math.round(lh * 3 + pad);
  box.style.height = "auto";
  box.style.height = Math.min(box.scrollHeight, max) + "px";
}

/**
 * 回车键：Enter 发送，Shift+Enter 换行。
 *
 * ⚠️ 两个注意点：
 *   1. <textarea> 里 Enter 默认是**换行**，不 preventDefault 就是「按了没反应」；
 *   2. 中文输入法选字时按的回车不能当发送（isComposing / keyCode 229），
 *      否则「打拼音按回车选第一个词」会直接把半句话发出去。
 */
function onPlanInputKey(e) {
  if (e.key !== "Enter" || e.shiftKey) return;
  if (e.isComposing || e.keyCode === 229) return;
  e.preventDefault();
  sendPlan();
}

/* ===========================================================================
   发送
   =========================================================================== */

/**
 * 发一轮：把输入原句交给后端 Agent，把计划贴回对话里。
 * @returns {Promise<void>}
 */
async function sendPlan() {
  const input = onEl("plan-msg");
  const btn = onEl("btn-plan-send");
  if (!input || !btn) return;

  const text = input.value.trim();
  if (!text) { toast("先说点什么吧，比如「期末数据结构冲 90 分」", "info"); return; }
  if (planBusy) { toast("上一条还在答，等它出来再发", "info"); return; }

  // ★ 天数从这句话里认（认不出来沿用此前）。必须在发请求**之前**算好。
  planDays = detectDays(text, planDays);
  try { localStorage.setItem(PLAN_DAYS_KEY, String(planDays)); } catch (e) { /* 忽略 */ }

  // 只用来选等待文案 / 按钮字，不参与路由（真路由在后端 route_of）
  const askKind = guessAskKind(text);

  // ⚠️ 上下文要取「**这一条之前**」的消息。取完再 push 当前这条，
  //    否则同一句话会既出现在 history 里、又作为 goal 发一次。
  // ★ assistant 那条额外带 `steps`：把上一轮的工具与结论压成一行。
  //   不回灌正文（计划两三千字，既贵又没用），后端只需要知道"上一轮查到了什么"，
  //   否则「那怎么走」这类追问会丢指代对象。
  const history = planMessages.slice(-8).map(m => ({
    role: m.role,
    content: m.content,
    steps: (Array.isArray(m.trace) ? m.trace : [])
      .filter(t => t && t.tool)
      .map(t => (TOOL_LABELS[t.tool] || t.tool) + "：" + (t.summary || ""))
      .join("；"),
  }));

  input.value = "";
  autoGrowPlanInput(input);      // 清空后把高度收回一行，不然会留着一块空白
  pushPlanMsg({ role: "user", content: text });

  // 发送期间禁止重复点击，避免连点产生多轮请求
  planBusy = true;
  const originalHtml = btn.innerHTML;
  btn.disabled = true;
  // 问流程却写「正在排」，等于告诉用户"我以为你要排计划"
  btn.textContent = askKind === "plan" ? "正在排" : "正在查";   // ★ 不带省略号

  const wait = showPlanWaiting(estimatedMs(askKind), askKind);
  const t0 = Date.now();
  let plan = "";
  let trace = [];
  let action = null;
  let failed = false;
  try {
    const data = await api("/planner/plan", {
      method: "POST",
      body: {
        goal: text,
        days: planDays,
        // 年级 / 专业不用再单独填了 —— 用户想说的话自己会说（「我是大二软件工程的」），
        // 后端也只需要一个字符串，模型能从 goal 里读出来。这里保留字段是为了接口不变。
        grade: "",
        major: "",
        // ★ 把课表带上 —— 这是「AI 看到空课表」那个 bug 的根治点。
        //   只传后端认的字段，_id/_uncertain 这些前端标记会被 stripLocal 剥掉。
        courses: (typeof courses !== "undefined" ? courses : [])
          .filter(c => c.name || c.building)
          .map(stripLocal),
        // ★ 多轮上下文：后端只取其中的 user 原话，用来读懂「改成两周」这类短追问
        history,
      },
    });
    plan = data.plan || "（这次没有拿到内容，换个说法再问一次试试）";
    trace = data.trace || [];
    action = data.action || null;
  } catch (e) {
    // ★ 失败时需保留可继续的路径：仅将错误文本写入气泡，用户只能重新输入。
    //   重试按钮保留原话（`retry`）。
    // ⚠️ 技术细节只写入控制台，界面只呈现可理解的说明。
    failed = true;
    plan = "这一句没答上 —— 服务暂时没有响应。\n"
      + "点下面的「重试这一句」，通常再试一次就好。";
    console.warn("[学业规划] 请求失败：", e);
  } finally {
    rememberMs(Date.now() - t0, askKind);
    wait.stop();
    planBusy = false;
    btn.disabled = false;
    btn.innerHTML = originalHtml;
  }

  pushPlanMsg(failed
    ? { role: "assistant", content: plan, trace, failed: true, retry: text }
    : { role: "assistant", content: plan, trace, action });

  // ★ 刚往时间表里写了一条，就把本地那份课表读回来。
  //   不读的话页面内存里的 courses 还是旧的：页脚还说「当前时间表为空」，
  //   下一句问「周六有没有课」也会拿旧课表去答。
  if ((trace || []).some(t => t && t.tool === "add_schedule")) {
    try { await loadTimetable(true); }
    catch (e) { console.warn("[学业规划] 写入后重读时间表失败：", e); }
  }
  if (input.focus) input.focus();
}

/** 清空对话：记录、天数、估算全归零（估算留着会让下一轮的第一个提示秒数很怪）。 */
function clearPlanChat() {
  if (!confirm("清空后这次规划对话就找不回来了，确定清空吗？")) return;
  planMessages = [];
  planDays = DAYS_DEFAULT;
  try {
    localStorage.removeItem(PLAN_CHAT_KEY);
    localStorage.removeItem(PLAN_DAYS_KEY);
    // 三类估算全清（含旧版的单一键）
    localStorage.removeItem(ETA_KEY);
    ["plan", "docs", "quick"].forEach(k => localStorage.removeItem(etaKey(k)));
  } catch (e) { /* 忽略 */ }
  renderPlanChat();
  toast("对话已清空", "ok");
}

/* ---------- 启动 ---------- */
(async function initPlanPage() {
  try {
    const saved = JSON.parse(localStorage.getItem(PLAN_CHAT_KEY) || "[]");
    if (Array.isArray(saved)) {
      planMessages = saved.filter(m => m && typeof m.content === "string");
    }
  } catch (e) { planMessages = []; }
  planDays = detectDays("", Number(localStorage.getItem(PLAN_DAYS_KEY) || ""));

  // 先画一次：即使后面读课表失败，用户至少能看到开场白和一个可用的输入框
  renderPlanChat();

  // bootPlanner 里会先注入顶栏、再读课表；读完课表后那句提示才知道"能看到几门课"
  // ★ renderPlanChat 也要等课表读完再跑一次：空态示例问题是按"有没有课表"选的，
  //   在课表到达之前画，永远是"没有课表"那一套。
  await bootPlanner("plan", ["updatePlanTip", "renderPlanChat"]);
})();
