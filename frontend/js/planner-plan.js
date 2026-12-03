// @ts-check
/* 学业规划 · 学业规划子页（**对话式**）
   ------------------------------------------------------------------
   这一页就是**一个对话框**：用户在下面说，Agent 在上面答。

   为什么是对话而不是表单：一张「生成设置」表单（学习目标 / 计划天数 / 年级 /
   专业 + 一个「生成计划」按钮，下面再挂结果框和独立的「Agent 调用记录」）
   **看起来像一个表单工具，而不是一个 Agent。**
   哪怕后台真的在调工具，用户感受到的也只是"填表 → 等 → 出结果"，
   跟"和一个会自己查资料的人对话"完全是两种心理模型。

   对话形态下几件事跟着定了：
     · 说目标就是打字，不再是"填输入框"；
     · **天数从话里认**（「排 3 天」「排 5 天」都认；超过 7 天按 MAX_PLAN_DAYS 截断，
       没说就沿用上一轮，默认 7 天）
       —— 见 detectDays()；
     · Agent 的工具调用记录**挂在它自己那条回答里**，而不是飘在页面别处 ——
       "谁答的就贴在谁下面"，这一句比任何说明都直白；
     · 支持多轮：前面说过的话会一起发上去，所以「改成 5 天」「再细一点」接得上。

   依赖 planner-core.js（courses 状态 / api / onEl / stripLocal）。

   生成计划时**必须把当前课表一并传给后端**：
      只发 `{goal, days}` 时，后端只能去数据库读 Course 表 ——
      而「刚导入还没点保存」时库里是空的，AI 于是回答
      「你还没有添加任何课程，目前你的课表是空的」，看起来像白填了。
      body 里带上 courses 才是所见即所得。
   ==================================================================
*/

/* ===========================================================================
   状态与常量
   =========================================================================== */

/** 对话记录存本地：换页回来还能看到上一次排的计划。 */
const PLAN_CHAT_KEY = "plan_chat_history";
/** 上一次用的天数。不说天数时沿用 —— 靠这个记住。 */
const PLAN_DAYS_KEY = "plan_days";

/* ===========================================================================
   纯函数区（工具 tools/test_plan_chat.mjs 会把这段单独抠出来 eval，
   所以**这里不许引用 DOM / localStorage / 任何浏览器全局**，
   常量也要放在这一段里面 —— 抠出去之后外面那些声明是不存在的）
   =========================================================================== */

/*本地最多留几条消息。计划正文很长，不设上限会把 localStorage 撑爆。
  与后端 `routers/planner.py` 的 MAX_CHAT_MESSAGES 必须一致（都 12）：
     前端留 12、后端存 12，换设备看到的就是同一屏。
*/
const PLAN_CHAT_KEEP = 12;

/** 天数默认值 / 上下限（与后端 max(1, min(30, days)) 对齐，别一边 30 一边 14）。 */
const DAYS_DEFAULT = 7;
const DAYS_MAX = 30;

/**
 * 把「从本地 / 云端读回来的」对话清洗成能渲染的形状。
 *
 * 为什么两边都要过一遍：localStorage 是用户能改的、云端是网络来的，
 * 都不能直接信任。只认 role 与 content，trace 必须是数组才留。
 *
 * @param {*} raw 可能是 JSON.parse 的结果，也可能是接口返回的数组
 * @returns {Array<{role:string, content:string, trace?:Array, failed?:boolean, retry?:string}>}
 */
function sanitizePlanMessages(raw) {
  if (!Array.isArray(raw)) return [];
  const out = [];
  for (const m of raw) {
    if (!m || typeof m !== "object") continue;
    const role = m.role;
    if (role !== "user" && role !== "assistant") continue;
    const content = typeof m.content === "string" ? m.content : "";
    if (!content) continue;
    const one = { role: role, content: content };
    if (role === "assistant" && Array.isArray(m.trace)) one.trace = m.trace;
    // 失败标记：刷新 / 换设备后「重试这一句」还得在，否则用户只能重打一遍。
    // 云端只存 `failed`（原文不重复存 —— 上一句 user 就是它），
    //    本地则连 `retry` 一起存，重试时优先用本地那份。
    if (role === "assistant" && m.failed === true) {
      one.failed = true;
      if (typeof m.retry === "string" && m.retry.trim()) {
        one.retry = m.retry.slice(0, 300);
      }
    }
    out.push(one);
  }
  return out.slice(-PLAN_CHAT_KEEP);
}


/**
 * 从输入里认「要排几天」。
 *
 * 为什么需要它：天数是个**真参数**（决定 Agent 排几天、也决定发给后端的天数），
 * 不能丢。所以从自然语言里认 —— 这本来也更符合"对话"这件事。
 *
 * 认的顺序是**从具体到笼统**，先数字后汉字：
 *   「3 天」/「三天」/「2周」/「两周」/「半个月」/「一个月」
 * 都认不出来就**沿用上一次**（比如追问「再细一点」时不该跳回 7 天）。
 *
 * @param {string} text 用户这一轮说的话
 * @param {number} [prev] 上一次用的天数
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

/* ---- 开场简报的文案生成（也是纯函数：不发请求、不碰 DOM）----
   放进纯函数区是为了能被 tools/test_plan_chat.mjs 抠出来 eval ——
   "今天几节课 / 最后一节几点结束 / 课表空着怎么说" 这些判断全靠它，
   只有真跑起来才看得见对不对。`nowDate` 是为了测试能注入固定时间。 */

/** 本地「今天」的 ISO（不用 toISOString：那是 UTC，晚上 8 点后会算成明天）。 */
function planTodayISO(nowDate) {
  const d = nowDate instanceof Date ? nowDate : new Date();
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

/** 本地「现在几点」的 HH:MM（和课表里的 start/end 同一种格式，能直接比大小）。 */
function planNowHM(nowDate) {
  const d = nowDate instanceof Date ? nowDate : new Date();
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

/**
 * 拼出开场简报的几句话。
 *
 * @param {Array} allCourses 整学期的时间表
 * @param {Array} openTodos 未完成的待办
 * @param {object|null} live 天气（{weather, temperature}）
 * @param {Date} [nowDate] 注入"现在"用（测试用；不传就是真现在）
 * @returns {string} 每句一行；确实没有可说的就返回空串
 */
function buildBriefing(allCourses, openTodos, live, nowDate) {
  const d = nowDate instanceof Date ? nowDate : new Date();
  const list = Array.isArray(allCourses) ? allCourses : [];
  const wd = "日一二三四五六"[d.getDay()];
  const out = [];

  const today = planTodayISO(d);
  const now = planNowHM(d);
  // 不能写 `c.date === today`：课表里一条记录是「每周重复」的，
  //     date 只说明它是星期几。唯一口径走 coursesOnDate()（按星期 + 周次判断）。
  const mine = coursesOnDate(list, today);

  if (!list.length) {
    // 不能说「今天没有课」—— 课表空着的时候**不知道**用户今天有没有课，
    //    只知道用户没导进来。这两件事说混了，等于凭空断言。
    out.push("你的时间表还是空的，导入之后我就能对着你的课来排。");
  } else if (!mine.length) {
    out.push(`今天是 ${d.getMonth() + 1} 月 ${d.getDate()} 日（周${wd}），今天没有课。`);
  } else {
    const left = mine.filter((c) => String(c.end || c.start || "") >= now);
    const head = `今天是 ${d.getMonth() + 1} 月 ${d.getDate()} 日（周${wd}），`;
    const cnt = `今天 ${mine.length} 节课`;
    // 正在上课时不能说"接下来是 21:00 的课"—— 那节已经在上了。
    // 这个分支是真人会立刻察觉的细节：下午三点打开，它得说"这会儿在上什么"。
    const nx = left[0];
    const ongoing = nx && String(nx.start || "") <= now && now <= String(nx.end || "");
    const nxName = nx ? (nx.name || "一节课") : "";
    const nxWhere = nx ? (nx.location || nx.building || "") : "";
    if (ongoing) {
      out.push(`${head}${cnt}，这会儿正在上 ${nx.start} 的${nxName}`
        + `${nxWhere ? `（${nxWhere}）` : ""}，${nx.end} 结束。`);
    } else if (nx) {
      out.push(`${head}${cnt}，接下来是 ${nx.start} 的${nxName}`
        + `${nxWhere ? `（${nxWhere}）` : ""}。`);
    } else {
      out.push(`${head}今天的 ${mine.length} 节课都上完了。`);
    }
    // 只说最后一节结束时间，不去算"空档共几小时"—— 那要扣节次表，
    // 算法一旦和课表页不一致，两页就会各说各话。
    // 正在上课那天已经说过"XX 结束"，不重复。
    const lastEnd = mine.map((c) => String(c.end || "")).sort().pop();
    if (nx && !ongoing && lastEnd) out.push(`最后一节 ${lastEnd} 结束，之后就空着了。`);
  }

  // 天气：只说"现在"—— 接口给的就是实时天气，写成"明天"就是编。
  const w = live && live.weather ? String(live.weather) : "";
  const t = live && live.temperature ? String(live.temperature) : "";
  if (/雨|雪|雷|冰雹|冻/.test(w)) {
    out.push(`外面${w}${t ? `，${t}℃` : ""}，出门记得带伞。`);
  } else if (w || t) {
    out.push(`现在${w}${t ? `，${t}℃` : ""}。`);
  }

  // 待办：只说"还没安排时间的"—— 已安排的不用在伴学页再念一遍。
  const todos = (Array.isArray(openTodos) ? openTodos : []).filter((x) => x && !x.done);
  const unplaced = todos.filter((x) => !x.placed);
  if (unplaced.length) {
    out.push(`你记了 ${unplaced.length} 件事还没安排时间，要我按空档给个建议就说一声。`);
  }

  return out.join("\n");
}

/* ---------------------------------------------------------------------------
   追问胶囊
   ---------------------------------------------------------------------------
   计划排完，用户最可能想说三件事之一：「记成待办」「再细一点」「改成几天」。
   让用户自己把这些话说出来，等于又回到空白输入框的老问题 —— 所以直接给成胶囊。

   挑法和竞赛包一致：**看这一轮实际调了哪些工具、拿到了什么**（`m.trace`），
     而不是只看正文里出现了哪些字。问完校历却让人接着问课表，等于没读上下文。
     没有调用记录的轮次（能力清单、食堂快答、寒暄）才退回按正文挑（`textChips`）。
   「记成待办」发出去的话里带**指代词**（"刚才那份"）—— 后端正是靠这个词
     决定要不要把用户的上一条回答一起带上（见 routers/planner.py 的 ANAPHORA）。
     两边是一对，改一边要同时改另一边。
   -------------------------------------------------------------------------
*/

/** 把一句话包成胶囊：`label` 是显示文案，`ask` 是**发出去的整句**。
 *  两者故意用同一句 —— 追问要能一眼扫完，也就一句话的长度。 */
const chipOf = (s) => ({ label: s.replace(/[。？]$/, ""), ask: s });

/* 有调用记录时：按「这一轮做了什么」给下一步。

 和竞赛包同一套分支顺序（docs → 天气/地点 → 空课表 → 空档 → 课表），
 另外补了 dev 独有的待办与食堂两条。

 每一类给 4 条候选、只显示 2 条（`pickChips`），并按**这一条回答**轮换起点
   （`rotateChips`）：同一个功能连着问两次也能看到不同的下一步，
   而不是永远那两条。轮换用内容算种子，同一句话每次打开还是同一对 ——
   随机挑会让结果不可复现，也让测试没法断言。

 @param {{content?:string, trace?:Array}} m
 @returns {Array<{label:string, ask:string}>} 4 条候选（渲染前还会剔掉刚问过的那句）
*/
function traceChips(m) {
  const content = String((m && m.content) || "");
  const trace = (Array.isArray(m && m.trace) ? m.trace : []).filter((t) => t && t.tool);
  const tools = trace.map((t) => t.tool);
  const docs = trace.filter((t) => t.tool === "search_campus_docs").pop();
  /*这一轮有没有「跑失败」的步骤：失败就不再推同类问题，那是让人往墙上撞
*/
  const broke = trace.some((t) => t && t.ok === false);

  if (docs) {
    // 三态里的 hit 现在真的会传上来了（`AgentStep.hit`）。
    // 拒答之后不能再给「手册里还写了什么流程」：这一轮压根没有流程可讲。
    // `ok === false` 是「检索没连上」，不是「手册没写」—— 这时候推
    //    「手册里都写了哪些流程」等于把故障说成学校没有这份规定。
    if (docs.ok === false) {
      return rotateChips(["教务处怎么联系？", "你有什么功能？", "明天有几节课？"].map(chipOf), content);
    }
    const refused = docs.hit === false
      || /没有(?:相关)?条目|没有写|未收录|查不到/.test(content);
    return rotateChips((refused
      ? ["教务处怎么联系？", "图书馆几点开门？", "什么时候放寒假？", "你有什么功能？"]
      : ["教务处怎么联系？", "图书馆几点开门？", "什么时候放寒假？", "休学要准备什么材料？"]
    ).map(chipOf), content);
  }
  if (tools.indexOf("get_weather") >= 0) {
    if (broke) {
      return rotateChips(["今天天气怎么样？", "什么时候放寒假？", "明天有几节课？"].map(chipOf), content);
    }
    return rotateChips(["明天要带伞吗？", "后天天气怎么样？", "这周会降温吗？", "什么时候放寒假？"]
      .map(chipOf), content);
  }
  if (tools.indexOf("get_building_info") >= 0) {
    // 同样不带孤零零的「怎么走」：起点留空会走定位，拿不到就反问，点了等于撞墙。
    return rotateChips(["从宿舍到知行楼怎么走？", "博文楼在哪？", "明天有几节课？", "什么时候放寒假？"]
      .map(chipOf), content);
  }
  // 课表为空时后端会反问「你在上什么课」—— 这一轮没有计划可改，
  // 挂「帮我改成 3 天」等于让人去改一份不存在的计划。
  if (/不知道你在上什么课/.test(content)) {
    return rotateChips(["先按通用节奏排", "明天有几节课？", "什么时候放寒假？", "我记了哪些事？"]
      .map(chipOf), content);
  }
  if (tools.indexOf("find_free_slots") >= 0) {
    // 「记成待办」不能只挂在没有调用记录的计划上（textChips 那条路）：
    //   正常排出来的计划**都有** find_free_slots 的 trace，那样最有用的一颗
    //   永远不会出现。这里按内容判：真排出了「日期 + 时段」才给，
    //   只列空档（「这周哪天空」）不给 —— 那时候没有任务可记。
    const hasPlan = /(第\s*1\s*天|\d{4}-\d{2}-\d{2}|\d{1,2}\s*月\s*\d{1,2}\s*[日号])/.test(content)
      && /\d{1,2}:\d{2}\s*[-–—~]\s*\d{1,2}:\d{2}/.test(content);
    const pool = hasPlan
      ? [{ label: "记成待办", ask: "把刚才那份计划里的任务记成待办，最多 5 条。" },
        "帮我排 3 天", "再细一点", "明天有几节课？"]
      : ["帮我排 3 天", "再细一点", "明天有几节课？", "这周还有哪天没课？"];
    return rotateChips(pool.map(x => (typeof x === "string" ? chipOf(x) : x)), content);
  }
  if (tools.indexOf("get_timetable") >= 0 || tools.indexOf("get_class_schedule") >= 0) {
    return rotateChips(["明天有几节课？", "这周有几节课？", "这周哪天空？", "什么时候放寒假？"]
      .map(chipOf), content);
  }
  if (tools.indexOf("list_todos") >= 0 || tools.indexOf("create_todo") >= 0) {
    return rotateChips(["我记了哪些事？", "帮我记一下：周四要交作业。", "帮我排这周的复习计划", "明天有几节课？"]
      .map(chipOf), content);
  }
  return rotateChips(["帮我排这周的复习计划", "什么时候放寒假？", "你有什么功能？", "我记了哪些事？"]
    .map(chipOf), content);
}

/**
 * 按内容把候选池转一下，让不同回答看到不同的下一步。
 *
 * 只做**稳定**的轮换（同一段文字永远得到同一个顺序），不是 Math.random：
 * 演示要对得上稿子，测试也要能断言。
 *
 * Args:
 *   keep: 前 N 条**不参与轮换**。默认留 1 条 —— 每类都有一条最贴题的
 *     （问完天气第一条必须是「明天要带伞吗？」），轮换只发生在后面几条上。
 *     全池轮换会让「问完天气」的第一条变成「什么时候放寒假」，看着像没读上下文。
 */
function rotateChips(list, seedText, keep = 1) {
  const n = list.length;
  if (n <= 1) return list;
  const head = list.slice(0, Math.max(0, Math.min(keep, n - 1)));
  const tail = list.slice(head.length);
  if (tail.length <= 1) return list;
  const s = String(seedText || "");
  let sum = s.length;
  for (let i = 0; i < Math.min(s.length, 16); i++) sum += s.charCodeAt(i);
  const k = sum % tail.length;
  return head.concat(tail.slice(k), tail.slice(0, k));
}

/**
 * @param {string|{content?:string, trace?:Array}} m 回答正文，或整条消息（带调用记录）
 * @returns {Array<{label: string, ask: string}>} 最多 3 个
 */
function followupChips(m) {
  const msg = (typeof m === "string") ? { content: m, trace: [] } : (m || {});
  const trace = (Array.isArray(msg.trace) ? msg.trace : []).filter((t) => t && t.tool);
  if (trace.length) return traceChips(msg);
  return textChips(String(msg.content || ""));
}

/**
 * 没有调用记录时，按回答正文挑（本地规则，不花模型钱）：
 *   · 出现了"第 1 天 / 19:00-20:30"这类排期 → 给「记成待办」和「再细一点」；
 *   · 只列了空档 → 给「按空档排 5 天」；
 *   · 提到了课 / 教室 / 楼 → 给「在哪个校区」。
 *
 * @param {string} text AI 这一条回答的正文
 * @returns {Array<{label: string, ask: string}>} 最多 3 个
 */
function textChips(text) {
  const t = String(text || "");
  const chips = [];
  // 「已写进时间表」不是一份计划，是一条固定安排。
  //   不早返回的话，下面 `hasSchedule` 会被「18:00–19:00」命中，
  //   弹出「记成待办」「再细一点」—— 对一条课来说两个都没意义。
  if (/已写进时间表/.test(t)) {
    return [{ label: "排个学习计划", ask: "帮我排 7 天的学习计划。" }];
  }

  // 没有 trace 的轮次（食堂快答、路线、天气快答）也要有下一步 ——
  //   否则那几条回答下面永远空着，用户只能自己想「接下来问什么」。
  //   能给的都必须是**后端真答得出来**的（食堂/路线/待办/天气各有快路）。
  if (/随机挑的|个档口|档口：/.test(t)) {
    const m = t.match(/\*\*([^*\n]+?)\s*(?:\d+\s*楼)?\s*·/);
    const place = m ? m[1].trim() : "";
    const pool = [];
    if (/随机挑的/.test(t)) pool.push("换一家");
    if (place) {
      // 已经知道是哪一家了，就顺着这一家问；不再推「随机换一家奶茶店」
      // 那等于把刚给的信息丢掉。池子控制在 4 条，两条都看得见。
      //
      // 路线那颗必须**带起点**：起点留空会走定位，拿不到就反问
      //    「得先知道从哪走」—— 一颗气泡点下去换一个问题，等于死胡同。
      pool.push(`${place}有什么`, `从图书馆到${place}怎么走？`, "有没有麻辣烫？");
    } else {
      pool.push("有没有麻辣烫？", "随机推荐一家奶茶店");
    }
    return rotateChips(pool.map(chipOf), t).slice(0, 4);
  }
  if (/步行约\s*\d+\s*米|校内步行/.test(t)) {
    // 同样必须带起点终点：只写「图书馆怎么走」会反问「从哪走」。
    return rotateChips(["从图书馆到东区餐厅怎么走？", "哪个食堂离图书馆最近？",
      "从宿舍到知行楼怎么走？", "什么时候放寒假？"].map(chipOf), t);
  }
  if (/℃/.test(t)) {
    return rotateChips(["明天要带伞吗？", "后天天气怎么样？", "这周会降温吗？"]
      .map(chipOf), t);
  }
  if (/待办/.test(t)) {
    return rotateChips(["我记了哪些事？", "帮我记一下：明天交作业。", "帮我排这周的复习计划"]
      .map(chipOf), t);
  }
  if (/第\s*\d+\s*周/.test(t)) {
    return rotateChips(["这周哪几天有空档？", "明天有几节课？", "什么时候放寒假？"]
      .map(chipOf), t);
  }

  const hasSchedule = /(第\s*1\s*天|\d{1,2}:\d{2}\s*[-–—~]\s*\d{1,2}:\d{2})/.test(t);

  if (hasSchedule) {
    chips.push({ label: "记成待办", ask: "把刚才那份计划里的任务记成待办，最多 5 条。" });
    chips.push({ label: "再细一点", ask: "再细一点，每个时段写清做什么、做到什么程度。" });
  } else if (/空档/.test(t)) {
    chips.push({ label: "按空档排 5 天", ask: "帮我按这些空档排 5 天的学习计划。" });
  }
  // 「10-22（周四）没有课。」里也有「课」字，但这时候问
  //   「在哪个校区」是废话 —— 没有课可问。所以要先排除"否定的答法"。
  if (!/没有课|没课|暂无|空的/.test(t) && /课|教室|楼/.test(t)) {
    chips.push({ label: "在哪个校区", ask: "这门课在南区还是北区？" });
    chips.push({ label: "明天有几节课", ask: "明天有几节课？" });
  }
  return rotateChips(chips, t).slice(0, 4);
}

/* ---- 计划正文的日期行识别 ----
   放在纯函数区里，是为了让 `tools/test_plan_chat.mjs` 能抠出来 eval，
     把这三种写法各钉一条断言。它们只做字符串判断，没有 DOM 依赖。
*/

/*从一行里抠日期并归一成 ISO；抠不出来返回 ""。

  必须同时认「」「」「11月17日」「11/17」四种写法。
    只认横杠时，模型一旦写成「（周日）：」，`isPlanDayLine` 一条都
    认不出来 —— 整份七天计划退化成**一大段纯文本**：分块、时间左列、「今天」标签
    全部失效（验证一次就是这样，页面上看起来像把 markdown 原样贴了出来）。
    模型每次的写法不固定，所以判据要放宽，而**归一**要唯一。
*/
/*只有「几月几日」时补年份：补**离今天最近**的那一年。

  不能直接写「今年」：12 月 31 日晚上生成、1 月 1 日凌晨看，或者反过来，
    都会整整差一年 —— `iso === today` 永远不成立，「今天」标签消失，
    「今天已过去的时段」也判不到。差半年以上就换一年，是补年份的通用判据。
 月日不合法（2 月 30 日）返回空串，绝不让 Date 自己进位成 3 月 2 日 ——
    那会把一天凭空挪到另一天，比认不出来更糟。
*/
function planNearestISO(month, day, nowDate) {
  const p = (n) => String(n).padStart(2, "0");
  const now = nowDate instanceof Date ? nowDate : new Date();
  const mo = Number(month), da = Number(day);
  const at = (yy) => new Date(yy, mo - 1, da);
  let d = at(now.getFullYear());
  if (Number.isNaN(d.getTime())) return "";
  if (d.getMonth() !== mo - 1 || d.getDate() !== da) return "";
  const HALF_YEAR = 183 * 864e5;
  if (d - now > HALF_YEAR) d = at(now.getFullYear() - 1);
  else if (d - now < -HALF_YEAR) d = at(now.getFullYear() + 1);
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

function planDateISO(line, nowDate) {
  const s = String(line || "");
  let m = s.match(/(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})/);
  if (m) return m[1] + "-" + String(m[2]).padStart(2, "0") + "-" + String(m[3]).padStart(2, "0");
  m = s.match(/(\d{1,2})\s*月\s*(\d{1,2})\s*日?/);
  if (m) return planNearestISO(m[1], m[2], nowDate);
  m = s.match(/^(\d{1,2})\/(\d{1,2})(?!\d)/);
  if (m) return planNearestISO(m[1], m[2], nowDate);
  return "";
}

/* 一行是不是「这一天的开头」：（周一）/ / 第 3 天 / 周一：
*/
function isPlanDayLine(line) {
  // 先剥行首的列表符号。AI 不可用时的本地兜底计划写成「· 第 6 天」，
  //   不剥的话整份兜底计划一个日期行都认不出来，只能当纯文本躺着。
  const s = String(line || "").replace(/^[\s>*#·•\-–—]+/, "").trim();
  if (!s) return false;
  // 只看行首这一段。日期行后面常常直接跟着一条任务
  //   （「2026-12-04（周五）晚上19:00-21:00：高数，搭建框架…」），
  //   整行能有七八十个字；用整行长度卡会把这一天判成正文，它的任务挂到上一天下面。
  // 年份或「N 月」仍必须**在行首**：否则「截止 交表」也会被当成一天的开头。
  const head = s.slice(0, 28);
  if (/^(?:\*\*)?\s*\d{4}\s*[-/.年]\s*\d{1,2}/.test(head)) return true;
  if (/^(?:\*\*)?\s*\d{1,2}\s*月\s*\d{1,2}\s*日/.test(head)) return true;
  if (/^(?:\*\*)?\s*\d{1,2}\/\d{1,2}(?!\d)/.test(head)) return true;
  if (/^(?:\*\*)?\s*第\s*\d+\s*天/.test(head)) return true;
  if (/^[（(]?\s*(?:周|星期|礼拜)[一二三四五六日天]\s*[）)]?\s*(?:[：:]|\*\*|$)/.test(head)) return true;
  return false;
}

/** 日期行里「这一天」那一段（后面的任务留给 afterDayTitle）。 */
function dayTitleOf(line) {
  // 先把 `**` 摘掉再取标题。不摘的话「**（周一）**」会被截成
  //   「**（周一）」—— 剩下的星号配不成对，bold() 不认，
  //   于是标题里裸着两个星号（这是渲染出来才看得见的问题）。
  const s = String(line || "").replace(/^[\s>*#·•\-–—]+/, "").trim().replace(/\*\*/g, "");
  const m = s.match(/^(.+?[）)])\s*[：:]?/);
  if (m && m[1].length <= 30) return m[1];
  // 没有括号的那一天：标题只到**钟点之前**。钟点自己带冒号，从第一个冒号
  //   切会把「12/04 19:00-21:00 高数」切成标题「12/04 19」+ 正文
  //   「00-21:00 高数」，时间列只剩半天。
  const noClock = s.replace(/\s*\d{1,2}[:：]\d{2}.*$/, "");
  if (noClock !== s) return noClock.trim();
  return s.replace(/[：:]\s*.*$/, "").trim();
}

/*日期行后面若还跟着一条任务（「：09:00-11:00 复习」），单独取出来。
*/
function afterDayTitle(line) {
  const s = String(line || "").trim();
  const clean = (t) => String(t || "").replace(/^[*`\s]+/, "").trim();
  /* 「时段 + 任务」，中间**有没有冒号都认**。模型两种都写：
       「2026-12-04（周五）晚上 19:00-21:00：高数」
       「12/04 19:00-21:00 高数，搭建框架」
     只认带冒号那种时，后一种整行只剩标题，那一节任务被整段吞掉。
     时段先整段认出来，才能避开 18:45 里那个冒号（否则时间列印「45-20:45」）。 */
  const slot = s.match(
    /(\d{1,2}[:：]\d{2})\s*[-–—~至到]\s*(\d{1,2}[:：]\d{2})\s*[：:]?\s*(.*)$/);
  const clock = (t) => String(t || "").replace("：", ":");
  if (slot) {
    const what = clean(slot[3]);
    return clock(slot[1]) + "-" + clock(slot[2]) + (what ? " " + what : "");
  }
  /* 只有**单个钟点**的也认：「12/04 19:00 小组讨论」。
     整段丢掉时，标题按第一个冒号切成「12/04 19」，正文从「00 小组讨论」
     开始又不含时间，被当成不是任务，两处都没留住它。 */
  const one = s.match(/(\d{1,2}[:：]\d{2})\s+(\S.*)$/);
  if (one) {
    const what = clean(one[2]);
    /* 交给 planLineHtml 时要带一个列表符：它那条「单个钟点」的分支要求行首有
       「- / · / 1.」，光秃秃的「19:00 小组讨论」会被当成一句普通说明，
       时间就进不了左列（整张作息表看着像流水账）。 */
    if (what) return "- " + clock(one[1]) + " " + what;
  }
  // 冒号切分要**避开钟点里的那个**：「12/04 19:00-21:00」没有任务时，
  //   第一个冒号是 19:00 的，切出来的「00-21:00」会被当成任务。
  //   不用正则后行断言 `(?<!\d)`：老 Safari 会在**解析期**就抛错，
  //   整个 planner-plan.js 都不会执行（页面看着像死了），为这一行不值得。
  let cut = -1;
  for (let i = 0; i < s.length; i++) {
    const ch = s.charAt(i);
    if ((ch === "：" || ch === ":") && !/\d/.test(s.charAt(i - 1))) { cut = i; break; }
  }
  if (cut < 0) return "";
  const rest = clean(s.slice(cut + 1));
  return /\d{1,2}:\d{2}/.test(rest) ? rest : "";
}

/* ==================== 纯函数区结束 ==================== */
/* ---------------------------------------------------------------------------
   这两个 `let` 必须放在纯函数区**后面**。
      放在前面（`let planDays = DAYS_DEFAULT;` 在 `const DAYS_DEFAULT = 7;` 之前）会让
      **整个页面全哑** —— `const`/`let` 有"暂时性死区"，声明语句执行到之前
      访问就抛 `ReferenceError: Cannot access 'DAYS_DEFAULT' before initialization`，
      而它发生在脚本顶层，于是后面所有函数都没定义、按钮点了没反应。
      静态检查（甚至只读代码）都看不出来，只有真浏览器 e2e 能抓到。
   ===========================================================================
*/

/** 对话记录：[{role:"user"|"assistant", content:string, trace?:Array}] */
let planMessages = [];
let planDays = DAYS_DEFAULT;

/* 开场简报（异步算出来的一段话，见 loadPlanBriefing）。
 空串 = 还没算好、或者今天确实没什么可说的 —— 两种都**不显示**，别留一个空行。
 它只拼在开场白后面，不进 planMessages：它不是"对话"，清空对话也不该把它清掉。
*/
let planBrief = "";

/* ===========================================================================
   渲染
   =========================================================================== */

/*开场白：把"能聊什么"一次说清楚，省得用户对着空框发呆。
  压在 3 行以内：从 起下面还接一段「今天」的简报（见 buildBriefing），
     说明书写太长，一屏就全被"介绍"占满了，真正有用的今天反而要往下翻。
*/
const PLAN_GREETING =
  "你好，我是小Y，你的学业规划助手。直接说目标就行 —— 比如「期末数据结构冲 90 分，顺便把六级过了」。\n"
  + "我会先查你的时间表和空档再排；想排几天直接说（「排 3 天」「排 5 天」都行，一次最多 7 天），不说就按 7 天来。\n"
  + "引用学校手册的回答，点上面的「查看依据」能展开原文自己核对 —— 手册里没写的，我会直说没写。";

/** 窄屏版：390 宽下上面三段会折成 9~10 行，开场白变成一堵墙，胶囊和输入框全被顶下去。
 *  只留「怎么开口 + 会先查课表」两句；手册依据等真用到时（回答里的「查看依据」）再说。 */
const PLAN_GREETING_NARROW =
  "你好，我是小Y，你的学业规划助手。直接说目标就行 —— 比如「期末数据结构冲 90 分」。\n"
  + "我会先查时间表和空档再排；排几天直接说。";

/*开场白最后那句**只在这排胶囊真的显示时**才带上（见 greetChipsHtml）：
  第一句问完之后胶囊就让位给追问气泡了，这句话还留着就成了空话。
  不要写「几个」：手机端开场白这排要横向滑动才看得全（回答里的追问仍只留一颗），
     说"几个"不如说"这排"准确。
*/
const GREET_CHIPS_LINE = "下面的常用问法，点一下就直接发出去。";

/** 工具名 -> 给人看的说法。后端返回的是函数名，直接摆给用户看太技术了。 */
const TOOL_LABELS = {
  get_timetable: "读取我的时间表",
  get_class_schedule: "查询节次作息",
  find_free_slots: "计算空闲时段",
  get_building_info: "识别上课地点",
  get_weather: "查询天气",
  // 这三条之前没登记，轨迹里直接露出 `search_campus_docs` / `list_todos` ——
  // 用户看到的是一串函数名，和「把工具调用摊开给人看」的初衷正好相反。
  search_campus_docs: "查询学校手册",
  list_todos: "读取我的待办",
  create_todo: "记一条待办",
  // 「周六18-19点上钢琴课，排2周」这类话不再排计划，
  // 而是直接把这条安排写进时间表 —— 轨迹里要让用户看见它真的写了。
  add_schedule: "写入我的时间表",
};

/* 「查看依据」折叠块：把这一步查到的原文片段摊开。

 为什么要有它：回答末尾那行 `来源：《休学手续办理流程》` 是**结论**，
   学生无法核对「它有没有编」—— 能当场点开原文，这个问题就不需要解释。
   这也是这条链路唯一可验证的部分：检索 → 片段 → 回答，能对上。

 折叠而不是直接铺开：片段动辄一百多字，铺开会把回答挤到屏幕外，
 而绝大多数时候用户只想看答案。默认收起、点开看原文，是按需核对的顺序。

 @param {Array<{source?:string,section?:string,text?:string}>|undefined} list
 @returns {string} HTML，空数组时是空串（这一步没有依据就不显示）
*/
function snippetsHtml(list) {
  const items = (Array.isArray(list) ? list : [])
    .filter((s) => s && (s.text || s.source));
  if (!items.length) return "";
  const rows = items.map((s, i) => {
    // 手册入库时章节名常常等于文件名（《休学手续办理流程》/「休学手续办理流程」），
    // 照抄会渲染成《X》X —— 一样就不重复
    const dup = s.section && s.source && String(s.section).trim() === String(s.source).trim();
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
 * 而是**先查了课表、又算了空档，才动笔**。这一屏比计划本身更能说明过程
 * —— 它把「function calling / tool use」这件本来藏在后端的事摊开了。
 *
 * @param {Array<{tool:string,args?:object,ok?:boolean,hit?:boolean,summary?:string,snippets?:Array}>|null} trace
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
    //   · ok === false 跑失败了（红）—— 「Agent 说它查了」否则无法证伪
    //   · hit === false 跑通了但没这条（灰）—— 拒答时画成绿勾等于说「查到了」
    //   · 其余 拿到东西了（绿）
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

  // 只有一步时压成一行：单步也走「标题 + 计数 + 列表」那套盒子，
  //   手机上占掉近三分之一屏，而里面只有「读了一次课表」。
  //   一行「✓ 读取我的时间表 · 读到 0 条」自己说得清，标题省掉；
  //   aria-label 留在容器上，读屏仍然知道这是调用记录。
  if (steps.length === 1) {
    const only = escapeHtml(TOOL_LABELS[steps[0].tool] || steps[0].tool);
    return `<div class="agent-trace at-inline at-one" aria-label="Agent 调用记录：${only}">`
      + `<ol class="at-list">${items}</ol></div>`;
  }

  return `<div class="agent-trace at-inline">`
    + `<div class="at-head">Agent 调用记录`
    + `<span class="at-count">${steps.length} 步</span></div>`
    + `<ol class="at-list">${items}</ol></div>`;
}

/* 计划正文里唯一的记号：`**加粗**`。

 必须是**模块级函数**，不能写成 `planTextHtml` 里的局部箭头函数：
    `planLineHtml` 也要用它，局部函数在那儿是 `ReferenceError` ——
    而且只在"真的分天"时才炸，测试不覆盖就是线上白屏。
*/
function planBold(x) {
  return String(x == null ? "" : x).replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>");
}

/** 「休息 / 吃饭」这类行：可以出现在计划里，但不是学习任务，观感要压下去。 */
const PLAN_REST_LINE = /^(?:休息|午休|午餐|午饭|晚饭|晚餐|吃饭|机动|放松)/;

/* 计划正文 -> 带一点排版的 HTML。

 模型输出的计划是 **Markdown 味的纯文本**：「**10月15日（周四）：**」这样的
 小标题、`- ` 开头的条目。进了对话气泡（字号更大、更显眼）之后，
 `**` 若裸着就很像"没渲染出来"。

 安全边界：**先 `escapeHtml` 再替换**。顺序反了就是自己给自己开一个 XSS 口子
    （计划正文里可以出现任意用户输入的内容）。这里只认 `**加粗**` 一种记号，
    不引第三方 Markdown 库 —— 计划长、要逐字渲染，库进来只会更慢更不确定。

 @param {string} text
 @returns {string}
*/
function planTextHtml(text) {
  const esc = escapeHtml(String(text || ""));
  const bold = planBold;

  const lines = esc.split("\n");
  // 只有**真的分天**的正文才进分块渲染。问答、能力清单、拒答这些没有日期行，
  // 走纯文本直出 —— 否则一句「你好」也会被包进一个 plan-day 里。
  // 只有一天、但那天带着时段（「周六上午 08:00-10:00 复习英语」）也算计划：
  //   单点时段（「周六上午去图书馆复习英语」）排出来就是一天三条，
  //   卡在 2 天以上会让它退回纯文本，时间列全丢。
  const dayCnt = lines.filter(isPlanDayLine).length;
  const hasSlot = lines.some((l) =>
    /\d{1,2}:\d{2}\s*[-–—~至到]\s*\d{1,2}:\d{2}/.test(l));
  if (dayCnt < 2 && !(dayCnt === 1 && hasSlot)) {
    return bold(esc).replace(/^###?\s+(.+)$/gm, "<b>$1</b>");
  }

  const today = planTodayISO();
  const out = [];
  let open = false;
  let lastIso = "";                            // 上一个块是哪一天
  let tail = false;                            // 是否进到「最后一天之后」的尾注
  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) continue;                       // 空行交给 CSS 的块间距，不再堆空 div
    if (isPlanDayLine(line)) {
      const iso = planDateISO(dayTitleOf(line) || line);
      // 同一天被写了两遍日期行时，**不再开第二个块**。
      //    模型偶尔会先写一行「（周三）今天」，紧接着又写一行
      //    「（周三）今天」—— 两种写法都能被识别，于是同一天出现两个
      //    标题、两个「今天」标签，下面 28 行正文被劈成两半（验证过）。
      if (iso && iso === lastIso) continue;
      if (open) out.push("</div>");
      const title = dayTitleOf(line);
      // 标题只取到第一个「）」为止，「今天」这类字样本来就不在里面（它后面才是日期），
      // 所以「今天」统一由标签说，不会出现「今天 今天」。
      out.push('<div class="plan-day"><div class="plan-day-h">'
        + bold(title)
        + (iso && iso === today ? '<span class="plan-today">今天</span>' : "")
        + "</div>");
      open = true;
      lastIso = iso || "";
      tail = false;                            // 新的一天开始，尾注状态清掉
      const rest = afterDayTitle(line);
      if (rest) out.push(planLineHtml(rest));
      continue;
    }
    // 【执行建议】这类尾注属于**整份计划**，不是最后一天的任务。
    //   之前它们全被塞进最后一个 plan-day 块里（复查兜底计划时发现：
    //   5 条建议挂在最后一天下面，看起来像那天排了 5 件事）。
    // 【阶段】是**整份计划**的节奏抬头（4 天以上才有），不是某一天的任务：
    //   先收掉当前那天，再单独渲染一条抬头，下一行日期会重新开块。
    if (/^【阶段】/.test(line)) {
      if (open) { out.push("</div>"); open = false; }
      out.push('<div class="plan-phase">'
        + bold(line.replace(/^【阶段】\s*/, "")) + "</div>");
      lastIso = "";
      tail = false;
      continue;
    }
    if (/^【[^】]+】/.test(line)) {
      if (open) { out.push("</div>"); open = false; }
      tail = true;
    }
    if (!open || tail) {                       // 日期行之前 / 最后一天之后的说明
      out.push('<div class="plan-note">' + bold(line) + "</div>");
      continue;
    }
    out.push(planLineHtml(line));
  }
  if (open) out.push("</div>");
  return out.join("");
}

/** 一条任务：把「09:45-11:45」单独拎出来，右侧是做什么。 */
function planLineHtml(line) {
  const s = String(line || "").trim();
  // 时间**不必顶格**：兜底计划（AI 超时那版）写的是
  //   「- 上午 08:00-10:05：攻难点」「- 已有安排：10:50-11:35 计算机网络」，
  //   时间前面还有时段词或「已有安排：」。要求紧跟列表符时，这些行一条都进不了
  //   左列，整份兜底计划看起来像没有时间轴的流水账。
  //   `[^\d:]{0,6}` 卡住前缀长度且不许含数字，避免把正文里的「如果 9 点」也算进去。
  // 前缀要**单独捕获**：「已有安排：10:05-10:50 计算机网络」是**课**，不是任务。
  //   前缀一旦被整段吃掉，这一行和「08:00-10:00 过一遍范围」长得一模一样 ——
  //   用户扫下来会以为十点那格是自习，可那是上课。
  // 列表符是**可选**的：模型也常写成「19:00-21:00 英语，专项突破」这种光秃秃的一行，
  //   或者日期行后面直接跟「19:00-21:00 高数」。要求必须有 `- ` 时，这些行进不了
  //   左列，整份计划看着像没有时间轴的流水账。
  const m = s.match(/^(?:[-·*•]|\d+[.、)])?\s*(?:([^\d:：]{0,6})\s*[：:]?\s*)?(\d{1,2}:\d{2}\s*[-–—~至到]\s*\d{1,2}:\d{2})\s*(.*)$/);
  if (m) {
    const tag = (m[1] || "").trim();
    const what = m[3].replace(/^[：:，,、\s]+/, "");
    // 先判「这是不是休息/吃饭」再排版：带时段的「12:00-13:00 午餐和休息」
    //   会走进普通任务那一支，和「复习数据结构」长得一模一样 ——
    //   一眼扫下来会以为一天排了三段学习。
    if (PLAN_REST_LINE.test(what)) {
      return '<div class="plan-rest">' + m[2].replace(/\s/g, "") + " "
        + planBold(what) + "</div>";
    }
    if (/已有安排/.test(tag)) {
      return '<div class="plan-line is-class"><span class="plan-time">'
        + m[2].replace(/\s/g, "")
        + '</span><span class="plan-what"><span class="plan-tag">课</span>'
        + (what ? planBold(what) : "") + "</span></div>";
    }
    return '<div class="plan-line"><span class="plan-time">' + m[2].replace(/\s/g, "")
      + '</span><span class="plan-what">' + (what ? planBold(what) : "") + "</span></div>";
  }
  if (PLAN_REST_LINE.test(s.replace(/^[-·*•]\s*/, ""))) {
    return '<div class="plan-rest">' + planBold(s) + "</div>";
  }
  // 单个钟点（没有区间）：「- 23:30 上床 —— 比目标晚半小时」。
  //   作息计划（早睡早起）每一行都是这种形状。落进最后那条 .plan-note 时
  //   时间不进左列，整张作息表看起来像几段说明，不像时间表。
  const m1 = s.match(/^(?:[-·*•]|\d+[.、)])\s*(?:([^\d:：]{0,6})\s*[：:]?\s*)?(\d{1,2}:\d{2})\s+(\S.*)$/);
  if (m1) {
    const what1 = m1[3].replace(/^[：:，,、\s]+/, "");
    if (PLAN_REST_LINE.test(what1)) {
      return '<div class="plan-rest">' + m1[2] + " " + planBold(what1) + "</div>";
    }
    return '<div class="plan-line"><span class="plan-time">' + m1[2]
      + '</span><span class="plan-what">' + planBold(what1) + "</span></div>";
  }
  return '<div class="plan-note">' + planBold(s) + "</div>";
}

/* 一条消息 -> HTML。

 注意这里**不写跨行的模板字符串**：外层 `.chat-box` 上有 `white-space: pre-wrap`
    （那是给"计划正文"用的），模板里的换行和缩进会被原样渲染成空行，
    消息之间就会莫名其妙多出一片空白。所以一律用单行拼接。
*/
function planMsgHtml(m, extra, idx) {
  if (m.role === "user") {
    return `<div class="msg me"><div class="bubble">${escapeHtml(m.content)}</div></div>`;
  }
  // AI 这条：调用记录在上、正文在下，一起包在 .stack 里（宽度比普通气泡宽）
  // `extra` 是回答下面那排追问胶囊（见 followupChips）—— 塞进 .stack 里才能和气泡左对齐
  //
  // 失败的一条要**看得出是失败**，并且给一个「重试这一句」：
  //   否则用户只能自己把刚才那句话重打一遍，而这页本来就有一半时间在等模型。
  const failed = m.failed === true;
  const retry = failed
    ? `<div class="plan-fail-act"><button type="button" class="chip chip-sm"`
      + ` onclick="retryPlan(${Number(idx) || 0})">重试这一句</button></div>`
    : "";
  return `<div class="msg ai"><div class="stack">${traceHtml(m.trace)}`
    + `<div class="bubble plan-text${failed ? " plan-failed" : ""}">${planTextHtml(m.content)}</div>`
    + `${retry}${extra || ""}</div></div>`;
}

/**
 * 「重试这一句」：摘掉失败那条，把原文重新发一次。
 *
 * 为什么要连上面那句 user 一起摘：`sendPlan()` 会重新 push 一条 user，
 * 不摘的话对话里会出现两条一模一样的话，看起来像自己说了两遍。
 *
 * @param {number} idx 失败那一条在 planMessages 里的下标
 */
function retryPlan(idx) {
  const m = planMessages[idx];
  if (!m || m.failed !== true) return;
  // 原文优先用本地存的 `retry`；从云端读回来的那条只有 `failed`，
  // 这时取**紧接着的上一条 user** —— 它就是当时发出去的那句。
  const prev = planMessages[Number(idx) - 1];
  const q = String(m.retry
    || (prev && prev.role === "user" ? prev.content : "")
    || "").trim();
  if (!q) return;
  const keep = planMessages.slice(0, idx);
  const last = keep[keep.length - 1];
  if (last && last.role === "user" && last.content === q) keep.pop();
  planMessages = keep;
  try { localStorage.setItem(PLAN_CHAT_KEY, JSON.stringify(planMessages)); } catch (e) { /* 忽略 */ }
  const input = onEl("plan-msg");
  if (input) { input.value = q; autoGrowPlanInput(input); }
  sendPlan();
}


/**
 * 最终显示哪两条（和竞赛包一样：先剔掉**刚问过的那句**，再取前两条）。
 *
 * 为什么要剔：问「明天有几节课」，答完底下又摆一句「明天有几节课」，
 * 点下去问的还是同一件事 —— 看起来像系统没在听。
 *
 * @param {object} m 刚渲染的这条 AI 消息
 * @param {number} idx 它在本轮 planMessages 里的下标
 */
function pickChips(m, idx) {
  const prev = planMessages[Number(idx) - 1];
  const asked = (prev && prev.role === "user" ? String(prev.content || "") : "").trim();
  const pool = followupChips(m);
  const rest = pool.filter((c) => c.ask !== asked);
  return (rest.length ? rest : pool).slice(0, 2);
}

/** 把这排追问渲染成 HTML；不需要时返回空串（不留空容器）。 */
function followupHtml(m, idx) {
  if (!m || m.role !== "assistant") return "";
  const text = String(m.content || "");
  // 失败提示下面不该出现"再细一点"——那会像在推荐用户继续问一个已经坏掉的东西
  if (!text || m.failed === true || text.indexOf("生成失败") === 0) return "";

  const chips = pickChips(m, idx);
  if (!chips.length) return "";

  return '<div class="follow-chips">' + chips.map((c) =>
    `<button type="button" class="chip chip-sm" data-ask="${escapeHtml(c.ask)}"`
    + ` onclick="askQuick(this)">${escapeHtml(c.label)}</button>`).join("") + "</div>";
}

/*首屏那 5 条胶囊：**只在对话为空时**克隆到开场白下面（用户截图：
  「这些像竞赛包一样放在开场白下面」）。

  两条约束：
    ① 一问一答开始后就不再显示 —— 那个位置让给 `followupHtml()` 的追问气泡，
       两排叠着会让人不知道该点哪一排；
    ② 内容仍然写在 plan.html 的 `<template id="plan-chips-tpl">` 里，这里只搬不改，
       免得同一排胶囊在两处维护、改一处漏一处（`test_plan_chat.mjs` 直接查那份标记）。
*/
function greetChipsHtml() {
  if (planMessages.length) return "";
  const tpl = onEl("plan-chips-tpl");
  const html = tpl && tpl.innerHTML ? tpl.innerHTML : "";
  if (!html) return "";
  const n = (typeof courses !== "undefined" ? courses : []).filter(c => c.name).length;
  if (n) return html;
  // 课表空着时，开场白会劝「先回时间表页导入」—— 但页面上没有直达入口，
  //   得自己去找那个页签。这里补一条直达链接。
  //   不塞进 `.chip-row`：窄屏那条规则只显示第一颗胶囊，
  //     塞进去在手机上就被一起藏掉了；放在胶囊下面单独一行，两种宽度都看得见。
  return html
    + '<a class="plan-empty-link" href="planner.html">'
    + '<span class="h-ico" data-icon="upload" data-icon-size="14"></span>'
    + '去导入课程 →</a>';
}

/*已经做过逐字晕开的消息条数（见 renderPlanChat 末尾）。
  必须声明在 renderPlanChat **之前**：这页在脚本末尾就会渲染一次，
     用 `let` 却写在后面就是教科书式的 TDZ（Cannot access before initialization）。
*/
let inkedUpTo = 0;
/* 只有**这一轮刚拿到的回答**才晕开一次。翻页、重开、拉云端历史都不重播：
   一份四十行的计划重新晕一遍要一两秒，那段时间气泡里是空的，像没加载出来。 */
let inkNext = false;

/** 整屏重绘。开场白**永远在最上面**，清空对话也留着 —— 它是这页的说明书。 */
function renderPlanChat() {
  const box = onEl("plan-chat");
  if (!box) return;
  // 开场白额外挂一个 `greeting` 类：它和"AI 的回答"长得一样（都是 .bubble.plan-text），
  // 验收脚本要靠这个类把两者区分开（数"AI 回了几条"时不能把开场白算进去）。
  // 简报接在开场白后面（同一段文字、同一行距），不单独开一条气泡 ——
  // 它读起来应该是"Agent 一开口就知道我的情况"，而不是"又弹了一条通知"。
  const greetChips = greetChipsHtml();
  // 窄屏用短版开场白：长版在 390 宽下要占 9~10 行，开场白自己就把一屏吃完了
  const greetBase = (typeof matchMedia === "function" && matchMedia("(max-width: 640px)").matches)
    ? PLAN_GREETING_NARROW
    : PLAN_GREETING;
  const greet = (planBrief ? greetBase + "\n\n" + planBrief : greetBase)
    + (greetChips ? "\n" + GREET_CHIPS_LINE : "");
  const last = planMessages.length - 1;
  box.innerHTML = `<div class="msg ai greet"><div class="stack">`
    + `<div class="bubble plan-text greeting">${escapeHtml(greet)}</div>`
    + greetChips
    + `</div></div>`
    + planMessages.map((m, i) => planMsgHtml(m, i === last ? followupHtml(m, i) : "", i)).join("");
  // 胶囊刚从 <template> 里搬出来，图标还没成 SVG（见 plan.html 的注释）
  if (greetChips) hydrateIcons();
  /* 有对话才贴底；只有开场白时留在顶部。
     开场白 + 五颗胶囊在手机上比对话区高，一律 scrollTop = scrollHeight 会把
     开头切成半截（看到的第一句是「了。直接说目标…」）。 */
  const isFresh = inkNext && planMessages.length > inkedUpTo;
  box.classList.toggle("is-chat", planMessages.length > 0);
  if (!planMessages.length) {
    // 只有开场白：留在顶部（见上）
    box.scrollTop = 0;
  } else {
    /* 新回答比对话区高时，贴底会让人从计划的**最后一天**开始读 ——
       等了十几秒，第一眼却是结尾。先定位到这条回答的开头；
       短回答依旧贴底，像普通聊天。 */
    const fresh = isFresh ? [...box.querySelectorAll(".msg.ai")].pop() : null;
    if (fresh && fresh.offsetHeight > box.clientHeight - 24) {
      /* offsetTop 相对 .plan-chat-box（CSS 里 position:relative）：
         用 rect 相减会被 .msg 的入场 transform 带偏 8px，开头那条被切掉。 */
      box.scrollTop = Math.max(0, fresh.offsetTop - 10);
    } else {
      box.scrollTop = box.scrollHeight;
    }
  }

  // 逐字晕开只给**这一轮新拿到**的那条回答（sendPlan 里置的标记）。
  //   按「条数变多」判断会把历史也一起算进去：重开页面时最后一条计划
  //   会在已经排满的气泡里重新晕一遍，一两秒内看着像空的。
  if (isFresh) {
    const ai = [...box.querySelectorAll(".msg.ai .bubble.plan-text")].pop();
    const days = ai ? ai.querySelectorAll(".plan-day") : [];
    if (days.length >= 2) {
      /* 多天计划：一天一天展开（CSS 的 planDayIn）。这是这一页唯一的编排：
         把「接下来几天怎么过」按天依次放到眼前，比整块砸下来更符合阅读顺序。
         错开上限 6 档，7 天计划最后两天同时出现，不让最后一天等太久。 */
      ai.classList.add("is-stagger");
      for (let i = 0; i < days.length; i++) {
        days[i].style.setProperty("--i", String(Math.min(i, 6)));
      }
    } else if (ai && (ai.textContent || "").length <= 80) {
      /* 一两句的短回答才逐字晕开（见上） */
      inkIn(ai, { per: 13 });
    }
  }
  inkNext = false;
  inkedUpTo = planMessages.length;
}

/* ===========================================================================
   开场简报
   ---------------------------------------------------------------------------
   为什么值得做：开场白若是**放之四海皆准**的一句话（"说说用户的目标"），
   谁来都是这句。而这一页实际已经握着系统的时间表、待办和天气 ——
   先说出来，用户第一眼就明白"它读的是我的数据，不是模板"。

   三条硬规矩：
     ① **不调模型**。全部用已有接口 + 本地算术，打开就出来，0 等待 0 成本；
        也因此不用担心"AI 今天抽风"。
     ② **算不出来就少说一句**（全站同一条原则）：课表空着不说"今天没课"，
        要说"时间表还是空的"；天气拿不到就整句不提；没有待办就不提待办。
     ③ 只在**没有历史对话**时重绘。用户聊到一半，不该因为简报晚到而把页面重排、
        把滚动位置跳到底部。
   ===========================================================================
*/

/** 取课程 / 待办 / 天气三份数据，算出简报。任何一份失败都只是少说一句。 */
async function loadPlanBriefing() {
  // 天气走 weather.js 的共用缓存（5 分钟内不发请求）：首页 → 地图 → 这里连着点，
  // 外面只被打一次。weather.js 没加载时才退回直接问接口。
  const wxP = typeof loadWeatherLive === "function"
    ? loadWeatherLive("350100")
    : api("/map/weather?city_adcode=350100")
        .then((r) => ({ live: (r && r.raw) || null }));
  const [todoRes, wxRes] = await Promise.allSettled([
    api("/todo/list?status=open"),
    wxP,
  ]);

  const openTodos = todoRes.status === "fulfilled" && todoRes.value
    ? (Array.isArray(todoRes.value) ? todoRes.value : (todoRes.value.todos || []))
    : [];
  const live = wxRes.status === "fulfilled" && wxRes.value
    ? (wxRes.value.raw || wxRes.value.live || null)   // 两条路径的字段名不同，取到哪个用哪个
    : null;

  try {
    planBrief = buildBriefing(
      (typeof courses !== "undefined" ? courses : []),
      openTodos,
      live,
    );
  } catch (e) {
    // 简报是锦上添花，它出错绝不能影响这一页能不能用
    console.warn("[学业规划] 开场简报生成失败：", e);
    planBrief = "";
  }

  // 用户已经开始聊了就别重排页面（会把滚动位置拉到底）
  if (!planMessages.length) renderPlanChat();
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
  savePlanChat();          // 顺便同步到账号名下（换设备还能接着看）
}

/* ===========================================================================
   对话的云端同步
   ---------------------------------------------------------------------------
   只写 localStorage 时，换台电脑、换个浏览器、清一次缓存，对话就没了。
   现在同时写一份到账号名下（`PUT /api/planner/chat`，一人一条、整体覆盖）。

   为什么还用 localStorage：它是**离线兜底**。
     网络断了、接口 500 了，这一页照样得能用 —— 聊天工具死在"存不上"最冤。
   ===========================================================================
*/

/** 防抖计时器：一轮对话会 push 两条（用户 + AI），没必要发两次请求。 */
let planSaveTimer = 0;

/* 把当前这一屏对话整体推给后端。

 失败**不报错、不弹 toast**：离线时就只留本地，下一轮 push 会再试。
    这条链路坏了不该让用户看到红字 —— 用户本来只是在聊天。
*/
function savePlanChat() {
  clearTimeout(planSaveTimer);
  planSaveTimer = setTimeout(async () => {
    try {
      await api("/planner/chat", { method: "PUT", body: { messages: planMessages } });
    } catch (e) {
      console.warn("[学业规划] 对话同步到云端失败，先只留本地：", e);
    }
  }, 600);
}

/**
 * 启动时把云端对话拉下来。三种情况都要想清楚：
 *   · 云端有 → 用云端的（它才是"这个账号的对话"）；
 *   · 云端空、本地有 → 把本地的搬上去（老用户第一次升级走这条，对话不丢）；
 *   · 都空 → 什么都不做。
 * 拉取失败（离线 / 接口挂了）→ 继续用本地，不打扰用户。
 */
async function syncPlanChatFromServer() {
  try {
    const d = await api("/planner/chat");
    const remote = sanitizePlanMessages(d && d.messages);
    if (remote.length) {
      planMessages = remote;
      try { localStorage.setItem(PLAN_CHAT_KEY, JSON.stringify(planMessages)); } catch (e) { /* 忽略 */ }
      renderPlanChat();
    } else if (planMessages.length) {
      savePlanChat();
    }
  } catch (e) {
    console.warn("[学业规划] 读云端对话失败，先用本地：", e);
  }
}

/**
 * 页脚那句提示：说清「AI 这次能看到几门课」，并提醒**天数可以直接说**。
 * 天数只能从话里说，这句是用户唯一能知道"还能改天数"的地方。
 */
function updatePlanTip() {
  const tip = onEl("plan-tip");
  if (!tip) return;
  const n = (typeof courses !== "undefined" ? courses : []).filter(c => c.name).length;
  // 手机上一句长提示要占三行，把输入框挤出首屏 —— 留最短的那半句就够：
  //   已经读到几条、想改天数怎么说。桌面上仍写全。
  const narrow = typeof matchMedia === "function" && matchMedia("(max-width: 640px)").matches;
  // 上限是 MAX_PLAN_DAYS=7（后端 `_plan_days_of` 截断并追加 MAX_PLAN_NOTE），
  // 所以这里不能再举「排两周」——用户照说一句，拿到的还是 7 天。
  const how = narrow
    ? "想改天数说「排 3 天」；一次最多 7 天。"
    : "想改天数直接说「排 3 天」「排 5 天」；一次最多 7 天，更长就下周说「接着排这周」。";
  tip.textContent = n
    ? narrow
      ? `已读到 ${n} 条安排，只往空档里排。${how}`
      : `已读到你的 ${n} 条时间表安排 —— Agent 会避开上课时间，只往空档里排。${how}`
    : narrow
      ? `时间表为空也能排（先导课程会更贴合）。${how}`
      : `当前时间表为空也没关系 —— 直接说「周六 18-19 点上钢琴课」这类话，`
        + `我会写进时间表；想要更贴合就先回时间表页导入课程。${how}`;
}

/* ===========================================================================
   等待体验
   ---------------------------------------------------------------------------
   与「情绪陪伴」页同一套口径（用户定的，这里是照搬不是新发明）：
     ① **不要省略号** —— 一串点点看着像卡死，也像敷衍；
     ② 要给出**大概还要多久**，让人心里有数；
     ③ 措辞要有**温度**。

   这里的等待比情绪页长得多（要跑好几轮工具 + 写一份 7 天计划，验证 1 分钟起步）
   所以预估的兜底值按 60 秒起，并且换了"Agent 在干活"的说法。
   ===========================================================================
*/

const ETA_KEY = "plan_reply_ms";
const ETA_DEFAULT = 60000;        // 排计划：要跑几轮工具 + 写一整天的安排
const ETA_DEFAULT_SHORT = 15000;  // 查手册 / 查数据：一次检索或一次接口
/** 低于这个耗时就不记 —— 一次极快的回复会把预估拉得很低，下次真慢下来用户会觉得被骗。 */
const ETA_MIN_RECORD = 8000;
const ETA_MAX_RECORD = 300000;

/** 三类请求分开记：拿排计划的 60 秒去给「查一条流程」报时，等于骗人。 */
function etaKey(kind) { return ETA_KEY + "_" + (kind || "plan"); }

/* 等待文案**按问句类型分三套**。
   用户截图：「虽然回答是正确的但思考时的文案该修改」——
   问「什么时候放寒假」，气泡里却在说"在算未来几天的空档，算完就给用户排每天的安排"，
   答的实际是校历，跟排计划毫无关系，看着像答错了题。

   此处分组**只用来选文案**，不参与路由（路由仍是后端 route_of()）：
      猜偏了只影响措辞贴不贴切，不会改变回答走向，所以判据可以粗一点。
*/
const ASK_KIND = {
  /* 查课表是**取一条事实**：后端在本地按课表算，一秒内返回，不进模型。
     必须先于 plan 判 —— 「安排」在 plan 里，可「这周的课程安排」是名词短语；
     更要紧的是下面「短句沿用上一轮」那条：「今天有几节课」只有六个字，
     上一轮排过计划就会被当成追问，气泡写「正在排，大概还要 60 秒」，
     而答案其实立刻就到。用户看到的「又在排计划」就是这么来的。 */
  quick: /几节课|几门课|有课吗|有课么|有课没|有课不|上什么课|什么课|课表|课程表|课程安排|第几节|第几周|几点上课|几点下课|几点放学|哪个教室|哪间教室|哪个楼|谁教|哪个老师|早八|早课|晚课|有课吧/,
  // 「冲 90 分」「考到 85」这类**目标句**必须算 plan。它们一个"排/计划/安排"都不带，
  //   却被这一页最常发的东西撞上：验证「期末数据结构冲 90 分」判成 quick
  //   气泡报「大概还要 13 秒」，实际跑了 54 秒 —— 用户等到 13 秒就开始怀疑卡死了。
  //   报时间这件事，优先一开始报长，也不要先骗一次再改口。
  plan: /排|计划|规划|安排|作息|复习|冲刺|备考|复盘|提分|刷题|背单词|冲\s*[0-9一二三四五六七八九十]|考\s*[0-9]+\s*分/,
  docs: /手册|流程|办理|材料|规定|手续|申请|补办|补卡|学分|休学|转学|退学|复学|校历|图书馆|报修|一卡通|报销|放假|假期|寒假|暑假|开学|节日/,
};

/** 猜这句话属于哪类（只影响等待文案与按钮字）。 */
function guessAskKind(text) {
  const s = String(text || "");
  if (ASK_KIND.quick.test(s)) return "quick";
  if (ASK_KIND.plan.test(s)) return "plan";
  if (ASK_KIND.docs.test(s)) return "docs";
  /* 短追问沿用上一轮的类别：「那要多久」「改成 5 天」本身没有关键词。
     只认真的接话形状 —— 所有短句都沿用会把「今天有雨吗」这种独立的小问题
     接到上一轮的计划上，同样报成「正在排」。 */
  const follow = s.length <= 12
    && (/^(?:那|这|改|换|再|还|然后|接着)/.test(s) || /(?:呢|吧)[？?。！!~～\s]*$/.test(s));
  if (follow) {
    const last = planMessages.slice().reverse()
      .find(m => m && m.role === "assistant" && Array.isArray(m.trace) && m.trace.length);
    if (last) {
      const tools = last.trace.map(t => t && t.tool);
      if (tools.indexOf("search_campus_docs") >= 0) return "docs";
      if (tools.indexOf("find_free_slots") >= 0) return "plan";
    }
  }
  // 都没命中：这一页的长句基本是在「说目标」（「数据结构两周内过一遍」），短句更像
  // 顺便问一句。猜偏只影响报时口径与按钮字，不影响路由（路由在后端 route_of）。
  return s.length > 12 ? "plan" : "quick";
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
  const prev = Number(localStorage.getItem(etaKey(kind)) || "");
  const next = prev >= ETA_MIN_RECORD ? Math.round(prev * 0.6 + ms * 0.4) : Math.round(ms);
  try { localStorage.setItem(etaKey(kind), String(next)); } catch (e) { /* 存不下就算了 */ }
}

/* 在对话流末尾挂一个「正在做」的气泡，每秒更新剩余时间。

 这个气泡**不进 planMessages**（那会污染记录、还会被写进 localStorage）——
 它只是 DOM 上的临时节点，回复到了就摘掉。

 @param {number} estMs 预估耗时
 @param {string} kind 问句类型（plan / docs / quick），只影响文案
 @returns {{stop: () => void, stage: (text: string) => void}}
   `stage()` 喂**真实**进度（后端 SSE 推过来的「算出 7 天共 31.5 小时空档」），
   一有它就不再显示轮播文案 —— 真话永远比安抚语好。
*/
function showPlanWaiting(estMs, kind, onCancel) {
  const box = onEl("plan-chat");
  if (!box) return { stop() {}, stage() {} };

  const wrap = document.createElement("div");
  wrap.className = "msg ai";
  const stack = document.createElement("div");
  stack.className = "stack";
  const bubble = document.createElement("div");
  bubble.className = "bubble wait-bubble";
  /* 正文单独一层：下面那颗「不等了」不能跟着每秒的 paint() 一起被 innerHTML 冲掉 */
  const body = document.createElement("div");
  body.className = "wait-body";
  bubble.appendChild(body);
  let cancelBtn = null;
  if (typeof onCancel === "function") {
    cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "wait-cancel";
    cancelBtn.textContent = "不等了";
    cancelBtn.setAttribute("aria-label", "取消这一轮，问题放回输入框");
    cancelBtn.addEventListener("click", function () {
      if (cancelBtn.disabled) return;
      cancelBtn.disabled = true;
      cancelBtn.textContent = "正在取消…";
      onCancel();
    });
    bubble.appendChild(cancelBtn);
  }
  stack.appendChild(bubble);
  wrap.appendChild(stack);
  box.appendChild(wrap);
  box.scrollTop = box.scrollHeight;

  const lines = WAIT_LINES[kind] || WAIT_LINES.quick;
  const overrun = OVERRUN_LINES[kind] || OVERRUN_LINES.quick;
  const head = pickOne(lines);
  const t0 = Date.now();
  /** @type {string[]} */
  const stages = [];
  /** 骨架：后端先算好的「哪天有几段空档」。没有就留空，不占位。 */
  let skelHtml = "";

  const paint = () => {
    const left = Math.ceil((estMs - (Date.now() - t0)) / 1000);
    // 还有 1 秒以上就报数；否则换成安抚语 —— 报「还要 -3 秒」比不报更伤信任
    const tail = left > 1 ? `大概还要 ${left} 秒。` : pickOne(overrun);
    // 有真实进度就只显示最近 5 条，并去掉轮播的那句（两套话叠在一起很吵）
    const html = stages.length
      ? stages.slice(-5).map(s => `<span class="wait-step">✓ ${escapeHtml(s)}</span>`).join("")
      : `${escapeHtml(head)}<span class="wait-eta">${escapeHtml(tail)}</span>`;
    body.innerHTML = html + (skelHtml ? `<div class="wait-skel">${skelHtml}</div>` : "");
    box.scrollTop = box.scrollHeight;
  };
  paint();
  const timer = setInterval(paint, 1000);

  return {
    stop() { clearInterval(timer); if (wrap.parentNode) wrap.remove(); },
    stage(text) {
      const t = String(text || "").trim();
      if (!t || stages[stages.length - 1] === t) return;   // 重复的查询不重复打勾
      stages.push(t);
      paint();
    },
    /* 骨架：后端把「哪天有几段空档」先算完推过来（几百毫秒），
       正文还在模型那边。先给一行总览 + 每天的段数，页面就不是空的。 */
    skeleton(data) {
      const days = Array.isArray(data && data.days) ? data.days : [];
      if (!days.length) return;
      const total = days.reduce((n, d) => n + ((d.slots || []).length), 0);
      /* 不塞进 stages：骨架是先算好的事实，比 Agent 的第一句进度更早到 ——
         塞进去会排成「空档已算出 → 收到，正在读…」，读起来是倒的。 */
      skelHtml = `<b class="wait-skel-head">${days.length} 天共 ${total} 段空档</b>`
        + days.map((d) => {
        const md = String(d.date || "").slice(5).replace("-", "/");
        const n = (d.slots || []).length;
          return `<span>${escapeHtml(md)} 周${escapeHtml(d.weekday || "")} · ${n} 段</span>`;
        }).join("");
      paint();
    },
  };
}

/* ===========================================================================
   快捷命令（输入框上方那一排胶囊）
   ---------------------------------------------------------------------------
   为什么这页特别需要它：**空白输入框是最难的提示词**。
   这页的能力很宽（查空档 / 排计划 / 记待办 / 查天气 / 判校区）
   但用户站在一个空框前面，只会打出「帮我排个计划」这种没头没尾的话 ——
   模型再反问一句「你想排什么」，就白等一分钟。胶囊把"该怎么问"写出来，
   点一下就是一个**完整、能被工具接住**的问句。

   三条约束（改胶囊之前先读）：
     ① 每个胶囊必须对应后端**真有的**工具（plan.html 里逐个标了对应关系）。
        为了凑行数编一个"帮我写论文"上去，点了只会得到一段无关的话。
     ② 点一下是**直接发送**，不是填进输入框。快捷命令的价值就在省掉那一步；
        用户已经打了字的时候例外 —— 见 askQuick()，那时只追加、不代发。
     ③ 胶囊的可用状态跟着发送按钮走：正在答上一轮时**真的 disabled**。
        不这么做的话连点几下会并发开出好几轮请求，每轮都在烧额度。
   ===========================================================================
*/

/**
 * 把胶囊整体设成可用/不可用（跟发送按钮同步）。
 * @param {boolean} busy 是否正在等上一轮的回答
 */
function setChipsBusy(busy) {
  const row = onEl("plan-chips");
  if (!row) return;
  row.querySelectorAll("button.chip").forEach((b) => { b.disabled = !!busy; });
}

/**
 * 点胶囊：把它那句完整的话发出去。
 *
 * 两种情形分开处理，是因为它们对用户的意图不一样：
 *   · 输入框**空着** —— 用户就是要问这个，直接发；
 *   · 输入框**已经打了字** —— 那是用户自己组织了一半的话，不能被胶囊顶掉，
 *     也不该替用户按下发送（可能还没写完）。所以只把胶囊接在后面，让用户自己回车。
 *
 * @param {HTMLElement} btn 被点的胶囊
 */
function askQuick(btn) {
  const input = onEl("plan-msg");
  const send = onEl("btn-plan-send");
  if (!input || !send) return;

  const ask = (btn && btn.getAttribute("data-ask")) || "";
  if (!ask) return;

  // 防御：按钮已经 disabled 时浏览器不会派发 click，但键盘/脚本触发仍可能进来
  if (send.disabled) { toast("这一轮还没排完，等它说完再点下一个", "info"); return; }

  const typed = input.value.trim();
  if (typed) {
    input.value = `${typed}，${ask}`;
    autoGrowPlanInput(input);        // 接上一句后内容变长，框也要跟着长
    input.focus();
    toast("已接在你写的话后面，按回车发送", "info");
    return;
  }
  input.value = ask;
  autoGrowPlanInput(input);
  sendPlan();
}

/* ===========================================================================
   输入框：自动长高 + 回车发送
   =========================================================================== */

/* 让输入框按内容长高，最多 3 行，再长就自己滚动。

 为什么必须有这个：
   输入框原为单行 `<input>`，而目标是长句
   （「期末数据结构冲 90 分，顺便把六级过了」）—— 后半截直接被裁掉，
   连滚动条都没有，输入框里的字显示不全。
   换成 textarea 后如果不定高，它又会一直保持 rows=1 的高度，
   所以每敲一个字就现算一次内容高度。

 上限**现算**而不是写死 108px：手机和桌面的行高、字号、内边距都不一样，
   写死的话要么提前截断、要么多留一行空白。这里按
   `lineHeight × 3 + padding` 算出上限，三行封顶在任何设备上都准。

 @param {HTMLTextAreaElement} el
*/
function autoGrowPlanInput(el) {
  if (!el) return;
  const cs = getComputedStyle(el);
  const lh = parseFloat(cs.lineHeight) || 21;          // 兜底 21px ≈ 14px × 1.5
  const pad = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0);
  const border = (parseFloat(cs.borderTopWidth) || 0) + (parseFloat(cs.borderBottomWidth) || 0);
  const max = Math.round(lh * 3 + pad + border);       // 三行封顶
  el.style.height = "auto";                            // 先归零，否则删字时不会缩回去
  const need = el.scrollHeight + border;
  el.style.height = Math.min(need, max) + "px";
  el.style.overflowY = need > max ? "auto" : "hidden";
}

/* 输入框里的按键：Enter 发送，Shift+Enter 换行。

 必须跳过输入法选字：中文输入时按回车是「选词」，不是「发送」。
    漏了这一条，用拼音打「高数」按回车选词，消息就被提前发出去了 ——
    发出去的是半截拼音。`isComposing` 与 keyCode 229 是两套浏览器的信号，
    两个都判才稳。

 @param {KeyboardEvent} e
*/
function onPlanInputKey(e) {
  if (!e) return;
  if (e.key !== "Enter") return;
  if (e.shiftKey) return;                       // Shift+Enter：换行，交给浏览器
  if (e.isComposing || e.keyCode === 229) return;   // 输入法选字中
  e.preventDefault();                           // 不要在 textarea 里插一个换行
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

  // 防重入：还在排的时候，回车 / 点发送 / 点胶囊都能再进来一次。
  //   不管住的话就是**并发两轮请求**，各自跑一次 4 轮工具调用（还都烧额度），
  //   回答还会乱序贴进对话里。按钮 disabled 挡不住回车（内联的 onkeydown 照跳）。
  if (btn.disabled) return;

  const text = input.value.trim();
  if (!text) { toast("先说点什么吧，比如「期末数据结构冲 90 分」", "info"); return; }

  // 天数从这句话里认（认不出来沿用上一次）。必须在发请求**之前**算好。
  planDays = detectDays(text, planDays);
  try { localStorage.setItem(PLAN_DAYS_KEY, String(planDays)); } catch (e) { /* 忽略 */ }

  // 这句是"排计划"还是"查手册"，决定等待文案与按钮字（见 WAIT_LINES）。
  //   必须在 pushPlanMsg() **之前**算：短追问要靠上一轮的 trace 判断类别，
  //     先把这一条塞进 planMessages，反查到的就变成自己了。
  const askKind = guessAskKind(text);

  // 上下文要取「**这一条之前**」的消息。取完再 push 当前这条，
  //    否则同一句话会既出现在 history 里、又作为 goal 发一次。
  const history = planMessages.slice(-8).map(m => ({ role: m.role, content: m.content }));

  input.value = "";
  autoGrowPlanInput(input);        // 清空后收回一行，别留着一个大空框
  pushPlanMsg({ role: "user", content: text });

  // 发送期间禁止重复点击，避免连点产生多轮请求
  const originalHtml = btn.innerHTML;
  btn.disabled = true;
  // 问流程却写「正在排」，等于把「正在排」当成默认意图
  btn.textContent = askKind === "plan" ? "正在排" : "正在查";   // 不带省略号
  setChipsBusy(true);                      // 胶囊跟着按钮一起置灰（同一个理由）

  /* 「不等了」：模型卡住时能自己收手。取消 = 这句当没发过 ——
     提问撤掉、文字放回输入框，屏幕上不留一条没人回的消息。 */
  const ac = new AbortController();
  let cancelled = false;
  const wait = showPlanWaiting(estimatedMs(askKind), askKind, function () {
    cancelled = true;
    try { ac.abort(); } catch (e) { /* 已经结束 */ }
  });
  // 等待气泡每秒刷新倒计时，读屏念不了它 —— 开头播报一次"已经在办了"
  try { announce(askKind === "plan" ? "正在排计划，稍等。" : "正在查学校手册，稍等。"); }
  catch (e) { /* 无 announce 时静默 */ }
  const t0 = Date.now();
  let plan = "";
  let trace = [];
  let failed = false;
  try {
    // 走流式：阶段进度一边跑一边显示，正文最后一次性给。
    //   后端版本过旧 / 代理吃掉流时，apiStream 会自动退回「当普通 JSON 用」。
    const data = await apiStream("/planner/plan/stream", {
      body: {
        goal: text,
        days: planDays,
        // 年级 / 专业不用再单独填了 —— 用户想说的话自己会说（「我是大二软件工程的」），
        // 后端也只需要一个字符串，模型能从 goal 里读出来。这里保留字段是为了接口不变。
        grade: "",
        major: "",
        // 把课表带上 —— 这是「AI 看到空课表」那个 bug 的根治点。
        //   只传后端认的字段，_id/_uncertain 这些前端标记会被 stripLocal 剥掉。
        courses: (typeof courses !== "undefined" ? courses : [])
          .filter(c => c.name || c.building)
          .map(stripLocal),
        // 多轮上下文：后端只取其中的 user 原文，用来读懂「改成两周」这类短追问
        history,
      },
      signal: ac.signal,
      // 阶段进度：真话（「算出 7 天共 31.5 小时空档」），不是轮播文案
      onEvent: (ev) => {
        if (!ev || !ev.data) return;
        if (ev.event === "skeleton") wait.skeleton(ev.data);
        else if (ev.event === "stage" && ev.data.text) wait.stage(ev.data.text);
      },
    });
    plan = String(data.plan || "").trim();
    trace = Array.isArray(data.trace) ? data.trace : [];
    // 空回答也是失败：给一句「换个说法再问一次」等于让用户自己重打。
    // 统一走失败气泡 + 重试按钮，路径只有一条。
    if (!plan) {
      failed = true;
      plan = "这次没拿到内容：模型返回了空回答。\n点下面的「重试这一句」，通常再试一次就好。";
    }
  } catch (e) {
    if (cancelled || (e && e.name === "AbortError")) {
      cancelled = true;                     // 用户自己收的手，不是失败
    } else {
      failed = true;
      // 给人话，不给状态码：`api()` 抛出来的已经是中文原因（网关 504 / 限流 429
      //   都翻译过了）。再补一句「可以重试」——失败气泡下面就有那颗按钮。
      plan = "这次没生成出来：" + (e && e.message ? e.message : "后端没有响应")
        + "\n点下面的「重试这一句」，通常再试一次就好。";
    }
  } finally {
    wait.stop();
    /* 取消的那一轮耗时没有参考价值：记进去会把下一轮的预估秒数拉成 1 秒 */
    if (!cancelled) rememberMs(Date.now() - t0, askKind);
    btn.disabled = false;
    btn.innerHTML = originalHtml;
    setChipsBusy(false);                   // 无论成功失败都要放开，否则整页像卡住
  }

  /* 取消：把提问一起撤掉，文字放回输入框让人改。
     留一条「已取消」的回复没有意义 —— 用户要的是换句话再问一次。 */
  if (cancelled) {
    planMessages.pop();
    renderPlanChat();
    savePlanChat();
    input.value = text;
    autoGrowPlanInput(input);
    // 手机不抢焦点：文字已经放回去了，再弹一次软键盘只会盖住对话
    if (!window.matchMedia("(pointer: coarse)").matches) input.focus({ preventScroll: true });
    toast("已取消，这句话放回输入框了", "info");
    return;
  }

  // 失败也照样入列，但打上标记：气泡变红、下面挂「重试这一句」，
  //   并且不再给追问胶囊（推荐用户接着问一个已经坏掉的东西是误导）。
  inkNext = true;                       // 只给这一条做晕开
  const msg = { role: "assistant", content: plan, trace };
  if (failed) { msg.failed = true; msg.retry = text; }
  pushPlanMsg(msg);

  /* 无障碍：这一页是**整屏重绘**（`box.innerHTML = …`），所以不能给容器挂
     aria-live —— 每来一条回答都会把整段对话重念一遍。只能在这一处单独播报
     一句摘要：读屏用户知道"答完了、答的是什么"，细节再自己往下读。 */
  try {
    const brief = plan.replace(/\s+/g, " ").slice(0, 90);
    announce((failed ? "这次没答出来：" : "AI 回答：") + brief + (plan.length > 90 ? "……" : ""));
  } catch (e) { /* announce 不可用时不影响主流程 */ }

  // 刚往时间表里写了一条，就把本地那份课表读回来。
  //   不读的话页面内存里的 `courses` 还是上一次的：
  //     ① 页脚那句还是「当前时间表为空也没关系」—— 跟刚写进去的那条自相矛盾；
  //     ② 下一句问「周六有没有课」，上送的是**旧课表**，可能漏掉这条新安排。
  //   `loadTimetable(true)` 静默读，不弹 toast（用户刚看过"已写进时间表"那一句）。
  if (trace.some(t => t && t.tool === "add_schedule")) {
    try { await loadTimetable(true); }
    catch (e) { console.warn("[学业规划] 写入后重读时间表失败：", e); }
  }

  if (input.focus) input.focus();
}

/** 清空对话：记录、天数、估算全归零（估算留着会让下一轮的第一个提示秒数很怪）。 */
function clearPlanChat() {
  // 清空是不可撤销的：本地和云端那份一起清（见下面的 savePlanChat），
  //   误点一下整屏对话就没了。和「情绪对话」「删除课程」保持一致，先问一句。
  if (!window.confirm("清空这页的对话？\n清空后不能恢复，之前排的计划也要重新说一次。")) return;
  planMessages = [];
  planDays = DAYS_DEFAULT;
  try {
    localStorage.removeItem(PLAN_CHAT_KEY);
    localStorage.removeItem(PLAN_DAYS_KEY);
    localStorage.removeItem(ETA_KEY);
  } catch (e) { /* 忽略 */ }
  renderPlanChat();
  // 云端那份也要清掉：只清本地的话，下次进页面又被 syncPlanChatFromServer 拉回来，
  //   「清空」就成了假的（用户会以为没清掉，反复点）。
  savePlanChat();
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

  /* 别处带一句话过来（情绪页的「把计划改轻」）：只预填，**不自动发**。
     自动发等于替用户把请求说死了，他再改就得先撤销一轮。 */
  const pre = new URLSearchParams(location.search).get("q");
  if (pre) {
    const input = /** @type {HTMLTextAreaElement|null} */ (document.getElementById("plan-msg"));
    if (input) {
      input.value = pre.slice(0, 200);
      autoGrowPlanInput(input);
    }
  }

  // bootPlanner 里会先注入顶栏、再读课表；读完课表后那句提示才知道"能看到几门课"
  // 云端对话和课表**并行**读：串行的话（先等云端再读课表）顶栏会晚一拍才出现。
  await Promise.all([
    bootPlanner("plan", ["updatePlanTip"]),
    syncPlanChatFromServer(),
  ]);

  // 简报要等课表读完之后才算（它第一句就是"今天几节课"）。
  //   不 await：天气和待办各要走一次网络，不该把输入框晾在那儿等。
  //   放在 sync 之后：简报只在**没有对话**时才画，云端有记录时不该盖掉它。
  loadPlanBriefing();
})();
