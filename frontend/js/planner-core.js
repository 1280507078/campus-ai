// @ts-check
/*
 * 学业规划 · 公共核心（课表 / 日程提醒 / 学业规划 三个子页共用）
 *   ------------------------------------------------------------------
 *   本部分仅包含真正跨页共用的功能：日期换算、时间槽、课程读写、公共状态。
 *
 *   渲染按页拆分，每个页面对应一个文件：
 *     · planner-timetable.js 课表页（表格渲染 + 导入 + 核对弹窗 + 增删改）
 *     · planner-reminder.js 日程提醒页（今天/明天清单 + 浏览器通知）
 *     · planner-plan.js 学业规划页（生成学习计划）
 *
 *   三个页脚本均依赖本文件，因此每个 HTML 文件中需先引入 core 文件，再引入页脚本。
 *
 *   关于跨文件共享：本项目无构建工具，采用顶层 <script> 标签，顶层 `function foo(){}` / `let x` 自然共享全局词法环境，可直接跨文件调用，无需 export，也不需挂载到 window 上。
 *   唯一需注意的情况是**同名 const/let 重复声明将导致 SyntaxError** —— 因此每个文件中的顶层变量名需保持唯一，避免重复声明，如 `let courses`。
 *
 *   术语：**界面功能名称统一为「时间表」，不使用「课表」**。
 *   三个子页的胶囊标签 / 标题 / 按钮 / 提示文案 / Agent 工具名已统一修改。
 *   但以下内部名称保持不变，不得修改（修改将导致连锁错误）：
 *     · 变量/函数名 courses / loadTimetable / saveTimetable / renderGrid …
 *     · localStorage `timetable_local`
 *     · DOM id/class `#tt` / `#tt-body` / `.timetable` / `#file-import` …
 *     · 后端接口与字段 `/planner/timetable`、工具名 `get_timetable`、表名 `courses`
 *   → 明确：**「时间表」仅用于界面文案，代码中继续使用 timetable/courses 名称。**
 *     源码注释中出现的「课表」是描述历史与内部机制，非界面文案，不得批量替换
 *     （`tools/test_term_timetable.mjs` 在去除注释后校验界面文案）。
 *   ==================================================================
 */
requireAuth();

const DAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
const LOCAL_KEY = "timetable_local";

/* ---------- 防白屏工具（拆页的关键保障，别绕过它们）---------- */

/**
 * 取元素，取不到返回 null（而不是让 `null.onclick = ...` 直接抛错）。
 *
 * 为什么必须有它：拆页之后同一个 core 被三个页面共用，而**不是每个页面都有
 * 全部元素**（reminder.html 没有 #tt-body，plan.html 没有 #review-mask）。
 * 裸写 `document.getElementById("x").addEventListener(...)` 时，
 * 只要缺一个元素，脚本在那一行就**中断**：后面的函数全部没被定义，
 * 页面渲染不出来 —— 用户看到白屏，控制台只有一句
 * 「Cannot read properties of null」，完全看不出是缺元素导致的。
 *
 * 所以凡「可能不在当前页面」的元素，一律走这个函数。
 * @param {string} id
 * @returns {HTMLElement|null}
 */
function onEl(id) { return document.getElementById(id); }

/**
 * 安全绑事件（元素不存在就静默跳过）。
 * @param {string} id
 * @param {string} ev
 * @param {(e: Event) => void} fn
 * @returns {void}
 */
function onElBind(id, ev, fn) {
  const el = onEl(id);
  if (el) el.addEventListener(ev, /** @type {any} */ (fn));
}

/**
 * 调用某个「按页注册」的函数（当前页没有它就跳过，绝不报错）。
 *
 * 为什么需要：`loadTimetable()` 三个页面都调，但它读完后要刷 UI ——
 * 课表页刷 renderGrid、提醒页刷 renderReminders、计划页刷 updatePlanTip。
 * 若在 core 里无条件调用，在提醒页就会 `ReferenceError: renderGrid is not defined`，
 * 同样中断脚本。统一走这里，谁在就调谁。
 * @param {string} name
 * @returns {void}
 */
function callIfDefined(name) {
  // @ts-ignore —— 故意按名字动态查找：找不到就是「当前页不需要它」
  const fn = typeof globalThis[name] === "function" ? globalThis[name] : null;
  if (fn) { try { fn(); } catch (e) { console.error(`[planner] ${name}() 出错：`, e); } }
}


/* 学期周次范围。
   用横向滚动的周次条，覆盖整学期：「本周 -1 ~ +1」只有三个按钮，只能看三周，
   而课表类应用用户真正需要的是「开学第几周」这个概念 ——
   要能翻到学期末看结课周、翻回第 1 周看开学安排。

   学期锚点 = 开学第 1 周的周一，写死在 SEMESTER_START。
   不能把「本周」当锚点（weekOffset=0 = 本周）：那样**「第 1 周」不是
   一个固定日期** —— 同一份课表，今天打开显示「第 1 周 = 8 月 25 号」，下周打开
   就变成「第 1 周 = 9 月 1 号」，一直在漂。课表上的「第几周」是学校给的绝对概念
   （教务系统、教材进度、考试周次都按它说），会漂就没法用。
   所以以真实开学日为准，weekOffset 表示「相对第 1 周的偏移」：
     weekOffset = 0 -> 第 1 周（开学那周）
     weekOffset = 5 -> 第 6 周
   本周落在学期里哪一周，由 mondayOfThisWeek() 现算，不再用作原点。

   三个学期常量（SEMESTER_START / SEM_WEEKS_BEFORE / SEM_WEEKS_AFTER）与
   「某天有哪些课」的口径（coursesOnDate / courseOnDate / parseWeeks /
   weekNumberByDate / courseShownInWeek）**都搬去了 common.js** ——
   首页今日卡片也要按周次判断，而首页只引 common.js 不引 core。
   本文件只留「按浏览周摆格子」用的 weekOffset / weekDates / weekRange。
*/
/** 当前浏览的周偏移：0 = 第 1 周；负数往过去，正数往未来 */
let weekOffset = 0;
/** 时间槽数据来源于 /api/planner/slots 或本地兜底。 @type {TimeSlot[]} */
let slots = [];
/** 当前账号的全部课程 / 活动（含整学期）。 @type {Course[]} */
let courses = [];

/**
 * 「已保存」基线快照：上一次从账号读取或成功保存时的**指纹**（见 courseFingerprint）。
 * 与当前 courses 比对即可判断有没有未保存的改动，不用在每个修改点手工打标志。
 * @type {string}
 */
let savedSnapshot = "[]";      // 空数组的指纹：还没读到数据时也算「干净」

/* 把 courses 归一成可比对的一串。

 为什么不直接 `JSON.stringify(courses)`：
   `_id` / `_uncertain` / `_renderDate` 这些是**纯前端标记**，渲染和「核对」流程
   会往里写；对象的键顺序也会随「重建对象」而变。只要碰上一次，基线就和当前
   对不上，`isDirty()` 永久为真 —— 只翻了个周次、点了门课看详情，离开时也弹。

   这里只比**会写进后端**的字段（`_` 开头的一律不看），并按「日期 + 节次 + 课名」
   排序：数组顺序变了、键顺序变了都不算改动，改了一个字才算。
 @returns {string}
*/
function courseFingerprint() {
  const rows = courses.map(c => {
    const o = /** @type {Record<string, any>} */ ({});
    Object.keys(c).sort().forEach(k => { if (!k.startsWith("_")) o[k] = c[k]; });
    return o;
  });
  rows.sort((a, b) => String(a.date + "#" + a.slot_order + "#" + (a.name || ""))
    .localeCompare(String(b.date + "#" + b.slot_order + "#" + (b.name || ""))));
  return JSON.stringify(rows);
}

/** 把当前 courses 记为「已保存」基线。 */
function markClean() { savedSnapshot = courseFingerprint(); }

/** 是否有未保存的改动。 */
function isDirty() { return courseFingerprint() !== savedSnapshot; }

/* 有未保存改动时离开页面 → 弹浏览器原生确认框。
   这条只管「关标签页 / 刷新 / 地址栏跳走」：站内跳转由下面的点击拦截接管，
     那边能给出「保存并离开」，浏览器原生框给不了。
*/
window.addEventListener("beforeunload", e => {
  if (leaveByChoice || !isDirty()) return;
  e.preventDefault();
  e.returnValue = "";   // 执行浏览器默认的离开确认操作。
});

/* ---------- 站内跳转：有改动才拦，并且能当场保存 ---------- */

/* 用户在对话框里选了「不保存，直接走」时置真：这一跳是本人确认过的，
   beforeunload 不该再拦一次（否则浏览器又弹一句「更改的内容可能不会保存」）。 */
let leaveByChoice = false;

/** 只拦「同一站点里的 .html 页面」，且排除当前页自身（锚点、参数刷新不算离开）。 */
function isAppPageLink(url) {
  try {
    const u = new URL(url, location.href);
    if (u.origin !== location.origin) return false;
    if (!/\.html?$/.test(u.pathname)) return false;
    return !(u.pathname === location.pathname && u.search === location.search);
  } catch { return false; }
}

/* 弹出确认窗口，询问用户是否保存。提供三个选项：保存并离开、不保存直接离开、留在当前页面。若用户未保存数据时尝试离开，则停留在当前页面，避免产生数据已保存的误导。 */
function askLeaveThenGo(href) {
  const backTo = document.activeElement;
  const mask = document.createElement("div");
  mask.className = "leave-mask";
  mask.innerHTML = `
    <div class="leave-box" role="dialog" aria-modal="true" aria-labelledby="leave-title">
      <h2 id="leave-title">时间表还有改动没保存</h2>
      <p>现在离开，这次的修改就没了。要先把它们存进账号吗？</p>
      <div class="leave-actions">
        <button type="button" class="btn" data-act="save">保存并离开</button>
        <button type="button" class="btn ghost" data-act="drop">不保存，直接走</button>
        <button type="button" class="btn ghost" data-act="stay">留下</button>
      </div>
    </div>`;
  document.body.appendChild(mask);

  const onKey = e => {
    if (e.key === "Escape") { e.preventDefault(); close(); return; }
    if (e.key !== "Tab") return;
    // Tab 圈在对话框里：三个按钮之外没有别的可聚焦元素，
    // 不圈的话焦点会跑到背后的表格上，读屏用户就找不到这三颗按钮了。
    const btns = Array.from(mask.querySelectorAll("button"));
    if (!btns.length) return;
    const firstBtn = btns[0], lastBtn = btns[btns.length - 1];
    if (e.shiftKey && document.activeElement === firstBtn) { e.preventDefault(); lastBtn.focus(); }
    else if (!e.shiftKey && document.activeElement === lastBtn) { e.preventDefault(); firstBtn.focus(); }
  };
  function close() {
    document.removeEventListener("keydown", onKey, true);
    mask.remove();
    if (backTo && typeof (/** @type {any} */ (backTo)).focus === "function") {
      /** @type {any} */ (backTo).focus();
    }
  }
  document.addEventListener("keydown", onKey, true);
  /** @type {HTMLButtonElement|null} */
  const first = mask.querySelector("[data-act='save']");
  if (first) first.focus();

  mask.addEventListener("click", async e => {
    if (e.target === mask) { close(); return; }
    const btn = e.target instanceof Element ? e.target.closest("[data-act]") : null;
    if (!btn) return;
    const act = btn.getAttribute("data-act");
    if (act === "stay") { close(); return; }
    if (act === "drop") { leaveByChoice = true; close(); location.href = href; return; }
    if (act !== "save") return;
    /** @type {HTMLButtonElement} */ (btn).disabled = true;
    btn.textContent = "保存中…";
    const ok = await saveTimetable({ quiet: true });
    if (ok) { leaveByChoice = true; close(); location.href = href; return; }
    /** @type {HTMLButtonElement} */ (btn).disabled = false;
    btn.textContent = "保存并离开";
    toast("没保存成功，先留在这页再试一次", "error");
  });
}

document.addEventListener("click", e => {
  if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  if (!isDirty()) return;                    // 没有改动就正常跳，不打扰
  const a = e.target instanceof Element ? e.target.closest("a[href]") : null;
  if (!a || a.target === "_blank" || a.hasAttribute("download")) return;
  const href = a.getAttribute("href") || "";
  if (!href || href.startsWith("#") || href.startsWith("javascript:")) return;
  if (!isAppPageLink(href)) return;
  e.preventDefault();
  askLeaveThenGo(/** @type {HTMLAnchorElement} */ (a).href);
});

/* ---------- 日期工具 （isoOf / todayIso / weekdayOf / semesterStart 在 common.js） ---------- */
/** 本周周一（00:00） */
function mondayOfThisWeek() {
  const d = new Date();
  d.setHours(0, 0, 0, 0);
  d.setDate(d.getDate() - ((d.getDay() + 6) % 7));  // 周一为一周之首
  return d;
}

/**
 * 本周落在学期里是第几周（1 起算）。
 *
 * 用来让「打开课表先落在真实的那一周」而不是永远停在第 1 周 ——
 * 学期开始前/结束后会越界，所以夹在 [1, 总周数] 内。
 */
function currentWeekOffset() {
  const diffDays = Math.round(
    (mondayOfThisWeek() - semesterStart()) / 86400000);
  const off = Math.floor(diffDays / 7);
  return Math.max(0, Math.min(SEM_WEEKS_BEFORE + SEM_WEEKS_AFTER, off));
}

/** 当前浏览周的 7 个日期 ["YYYY-MM-DD", ...] */
function weekDates() {
  const mon = semesterStart();
  mon.setDate(mon.getDate() + weekOffset * 7);
  return Array.from({ length: 7 }, (_, i) => {
    const d = new Date(mon);
    d.setDate(mon.getDate() + i);
    return isoOf(d);
  });
}

/** 指定周偏移的起止日期，用于后端区间查询 */
function weekRange(offset) {
  const mon = semesterStart();
  mon.setDate(mon.getDate() + offset * 7);
  const sun = new Date(mon);
  sun.setDate(mon.getDate() + 6);
  return { start: isoOf(mon), end: isoOf(sun) };
}

/* 周次解析（parseWeeks / weekNumberByDate / courseShownInWeek）与「某天有哪些课」
   （coursesOnDate / courseOnDate）已搬到 common.js —— 首页今日卡片也要用。 */

/**
 * 把某一周并进周次串（"1-5周" + 6 -> "1-6周"）。
 *
 * 用途：加课时发现同一个格子里已经有一条课，但它本周被按周次藏起来了
 * （看着是空格、还带「＋」）。这时**不该新建一条**（会撞后端的
 * uq_user_date_slot 唯一约束），而是把当前周并进它的 weeks。
 *
 * @param {*} raw 原周次串（"1-5周" / "2-3,6-8周(全部)" / 空）
 * @param {number} wk 要并进去的周次（1 起算）
 * @returns {string} 新周次串；原串表示「每周都上」时原样返回
 */
function weeksWith(raw, wk) {
  const r = parseWeeks(raw);
  if (r.all) return String(raw == null ? "" : raw);   // 已经每周都上，不用改
  const set = new Set(r.weeks);
  set.add(Number(wk));
  return formatWeeksLabel([...set]);
}

/**
 * 把周次数组压成给用户看的紧凑串（卡片角标、详情页用）。
 *   [1] -> "1周"
 *   [14,15] -> "14-15周"
 *   [2,3,6,7,8,19] -> "2-3,6-8,19周"
 *
 * 直接显示原始串太长（最长那条 60 字符），所以用解析结果重新生成。
 */
function formatWeeksLabel(weeks) {
  if (!weeks || !weeks.length) return "";
  const sorted = [...weeks].sort((a, b) => a - b);
  const parts = [];
  let start = sorted[0], prev = sorted[0];
  // 循环条件为 `i <= sorted.length`。当 `i` 越界时，`sorted[i]` 为 `undefined`，`undefined === prev + 1` 返回 `false`，从而触发最后一次数据刷新。此为哨兵机制设计，非缺陷，不应修改为 `i < length`，否则可能导致最后一段数据丢失。
  for (let i = 1; i <= sorted.length; i++) {
    const cur = sorted[i];
    if (cur === prev + 1) { prev = cur; continue; }
    parts.push(start === prev ? String(start) : `${start}-${prev}`);
    start = prev = cur;
  }
  return parts.join(",") + "周";
}

/* ---------- 时间槽加载 ---------- */
async function loadSlots() {
  try {
    slots = await api("/planner/slots");
    if (!slots || !slots.length) throw new Error("empty");
  } catch {
    slots = TIME_SLOTS.slice();  // 实现离线数据回退机制，使用 `campus.js` 文件。
  }
  slots.sort((a, b) => a.order_no - b.order_no);
  slots.forEach(s => {
    // 节次统一显示成「第一节」「第二节」。
    // 老库里可能存的是「一节」，这里补齐「第」字，不用等后端迁移。
    if (s.label) {
      const t = String(s.label).trim();
      if (/节$/.test(t) && !/^第/.test(t)) s.label = "第" + t;
    }
  });
}

/**
 * 按 order_no 查时间槽。
 * @param {number} order
 * @returns {TimeSlot|undefined}
 */
function slotByOrder(order) { return slots.find(s => s.order_no === order); }

/* ---------- 加载 / 保存（按账号关联）---------- */

/*整学期（周次条覆盖的全部周）的起止日期。

  这里是和「周次条」联动的关键：数据只取「本周 ±1 周」时
  翻不到第 10 周 —— 就算界面给了入口，也拿不到那周的课。
  现在把范围放开到周次条同款区间，翻到哪周都有数据。

  一次拉整学期而不是「翻到哪周就拉哪周」：一个学期的课表也就几百条，
  体积比一张图还小；换来的是翻周**零延迟**，且「沿用上周」能跨任意周工作。
*/
function semRange() {
  const a = weekRange(-SEM_WEEKS_BEFORE);
  const b = weekRange(SEM_WEEKS_AFTER);
  return { start: a.start, end: b.end };
}

/** 读取整学期的课程
 *  @param {boolean} [silent] 静默模式：不弹「已读取」提示（给沿用上周等场景用）
 */
async function loadTimetable(silent, opts) {
  // keepLocal=true：失败时**不要**退回 localStorage。给「保存后回读」用 ——
  // localStorage 里存的是保存前的旧 _id，退回去会指向已删除的记录。
  const keepLocal = !!(opts && opts.keepLocal);
  const sem = semRange();
  try {
    const data = await api(`/planner/timetable?start=${sem.start}&end=${sem.end}`);
    courses = (data.courses || []).map(c => ({
      ...c,
      _id: c.id ? String(c.id) : (crypto.randomUUID ? crypto.randomUUID() : String(Math.random())),
      type: c.type || "course",
      // 当后端未返回 `weeks` 字段或本地缓存缺失该字段时，显式补充为空字符串，表示「每周都上」。此处理方式与「无法读取则视为每周都上」的兜底逻辑保持一致。
      weeks: c.weeks || "",
      _uncertain: [],        // 从库里读回来的都已确认过，不存在存疑标记
    }));
    markClean();          // 刚从账号读回来 = 没有未保存改动
    refreshAllViews();
    if (!silent) toast("已从账号读取你的时间表", "ok");
  } catch (e) {
    if (keepLocal) throw e;      // 由调用方决定用户交互文案，不应隐式替换为缓存数据。
    courses = JSON.parse(localStorage.getItem(LOCAL_KEY) || "[]");
    markClean();
    refreshAllViews();
    if (!silent) toast("已读取本地时间表（未连接后端）", "ok");
  }
}

/**
 * 数据变化后刷新「当前页面上存在的」那些视图。
 *
 * 两行裸调用 `renderGrid(); renderReminders();` 在拆页后会出问题：
 * 提醒页没有 renderGrid、课表页的 renderReminders 又在另一个文件里，
 * 裸调用会 ReferenceError —— 而且是在 await 之后的回调里抛，
 * 表现为「数据读到了但页面永远不刷新」，极难排查。
 * 统一走 callIfDefined，谁在调谁，都不在也不报错。
 */
function refreshAllViews() {
  callIfDefined("renderGrid");
  callIfDefined("renderReminders");
  // 提示由 updatePlanTip 负责（"AI 能看到几门课"那句）。
  // **这里必须用这个名字** ——
  // callIfDefined 找不到函数是静默跳过的，写错了不会报错，只是那句提示永远不刷新。
  callIfDefined("updatePlanTip");
}

/* 把当前时间表写回账号。

 @param {{quiet?: boolean}} [opts] quiet=true 时不弹「已保存」提示（给删除等
        自己有话要说的场景用，免得两条 toast 打架）
 @returns {Promise<boolean>} 是否真的写到了账号

 返回值是给「删完立刻落库」用的：调用方必须能分清「真同步了」和
   「只改本机」，失败时如实提示。
*/
async function saveTimetable(opts) {
  const quiet = !!(opts && opts.quiet);
  // 整表提交 + 后端整段删了重插：连点两次会互相覆盖，慢网下最容易出错。
  if (saveTimetable._busy) return false;
  saveTimetable._busy = true;
  const btn = document.querySelector("[data-save-timetable]");
  const btnText = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "保存中…"; }
  // 只提交整学期区间内的数据，避免覆盖范围外的记录
  const sem = semRange();
  const mine = courses.filter(c => c.date >= sem.start && c.date <= sem.end);
  localStorage.setItem(LOCAL_KEY, JSON.stringify(courses));
  try {
    await api("/planner/timetable", {
      // _ 开头的是纯前端标记（_id / _uncertain），后端不认识，统一剥掉
      method: "POST",
      // `start` 和 `end` 参数用于标识本次保存覆盖的日期范围，即本页读取的整个学期。服务端根据此范围进行数据删除。若仅依据课程日期推算范围，可能导致某天最后一门课程被删除后，提交数据中不包含该天课程，导致该课程无法删除并在刷新后重新出现。
      body: { courses: mine.map(stripLocal), start: sem.start, end: sem.end },
    });
    // 保存操作由后端删除指定日期范围内的所有数据，并重新插入，主键将全部重新生成。若不回填新主键，内存中的 `_id` 仍为旧主键，后续删除课程时将返回 404 错误（提示未连接后端）。若旧主键被新数据复用，可能导致其他课程被静默删除。因此，保存成功后需立即执行一次数据重读，将 `_id` 更新为新主键。若重读失败，则不应回退至 `localStorage` 中的旧主键，也不应标记为干净（`markClean`），而应通知用户保存成功但主键未同步，避免用户继续删除课程操作。
    let reloaded = true;
    try {
      await loadTimetable(true, { keepLocal: true });
    } catch {
      reloaded = false;
    }
    if (reloaded) markClean();   // 已落库 = 不再有未保存改动
    if (!quiet) {
      toast(reloaded
        ? "时间表已保存到你的账号"
        : "已保存到账号，但没刷新回主键：先别删课，重新进本页会自动对齐",
        reloaded ? "ok" : "error");
    }
    return reloaded;
  } catch (e) {
    // 不接 `e`、一律说「未连接后端」时，后端 400/422 的中文原因
    //   （哪门课有问题）被吞掉，用户去重启后端，越修越远。
    const msg = String((e && e.message) || "");
    const offline = /无法连接服务器/.test(msg);
    toast(offline
      ? "已存到本机，但没连上服务器 —— 联网后再点一次保存"
      : "保存失败：" + (msg || "请稍后重试"), "error");
    return false;
  } finally {
    saveTimetable._busy = false;
    if (btn) { btn.disabled = false; btn.textContent = btnText || "保存时间表"; }
  }
}

/** 去掉前端专用字段（_id / _uncertain / _probable），只留后端认的字段 */
function stripLocal(c) {
  const out = {};
  Object.keys(c).forEach(k => { if (!k.startsWith("_")) out[k] = c[k]; });
  return out;
}

/* ---------- 时间换算（跨页共用）---------- */
/** "HH:MM" -> 分钟数。给不出合法值就当 0。 */
function toMin(hhmm) {
  const [h, m] = String(hhmm || "00:00").split(":").map(Number);
  return (h || 0) * 60 + (m || 0);
}

/* ---------- 弹窗基础 ----------
   showModal / closeModal 各页都可能用到（详情弹窗、核对弹窗都靠它），所以留在 core。
   但**事件绑定必须走 onElBind**：reminder.html / plan.html 里没有 #modal 和
   #review-mask，老式裸绑会在这里直接抛 TypeError，把后面所有代码（包括启动流程）
   一起中断 —— 白屏。 */
function showModal() {
  const m = onEl("modal");
  if (m) m.classList.add("show");
  // 无障碍：弹窗打开后把焦点移进弹窗（读屏 / 键盘用户不会「焦点还停在背后按钮上」）
  _modalPrevFocus = document.activeElement;
  const focusTarget = document.querySelector("#modal [autofocus], #modal button, #modal input, #modal [tabindex]");
  if (focusTarget) focusTarget.focus();
}
function closeModal() {
  const m = onEl("modal");
  if (m) m.classList.remove("show");
  // 关闭后把焦点还给打开它的那个按钮
  if (_modalPrevFocus && typeof _modalPrevFocus.focus === "function") {
    try { _modalPrevFocus.focus(); } catch (_) { /* 忽略 */ }
  }
  _modalPrevFocus = null;
}
let _modalPrevFocus = null;

onElBind("modal", "click", e => {
  const t = /** @type {HTMLElement} */ (e.target);
  if (t.id === "modal") closeModal();
});
// 验证弹窗关闭条件，识别特定进度弹窗时保持其关闭状态，防止被误判为卡死而触发重复点击。
onElBind("review-mask", "click", e => {
  const t = /** @type {HTMLElement} */ (e.target);
  if (t.id === "review-mask") callIfDefined("closeReview");
});
// ESC 关闭核对弹窗
document.addEventListener("keydown", e => {
  if (e.key !== "Escape") return;
  const rm = onEl("review-mask");
  if (rm && rm.classList.contains("show")) callIfDefined("closeReview");
});

/* ============================================================
   跨页共用启动流程
   ------------------------------------------------------------
   三个页面启动时都要做同一件事：
     注入顶栏 -> 加载时间槽 -> 读课表数据 -> 刷新本页视图
   所以抽成 bootPlanner()，各页只传「自己是谁」+「自己的渲染函数」。

   刻意**不自动执行**：由各页脚本在文件末尾显式调用。
   若放在 core 里自动跑，任何页面引入 core 都会启动一遍，
   而 core 并不知道当前页有哪些元素 —— 「缺元素就抛错」的老问题会立刻回来。
   ============================================================
*/
/**
 * 各页统一入口。
 * @param {"timetable"|"reminder"|"plan"} active 当前页（用于点亮顶栏）
 * @param {string[]} [extraViews] 该页额外要刷新的函数名（如 ["renderGrid"]）
 * @param {boolean} [needSlots] 是否需要时间槽（默认要；课表页/提醒页都要它算时间）
 * @returns {Promise<void>}
 */
async function bootPlanner(active, extraViews, needSlots) {
  // 顶栏：必须最先注入，否则页面会先闪一下再出现导航
  renderTopbar(active);

  // 教学楼候选（只有课表页的表单引用这个 datalist，别的页没有就跳过）
  const bl = onEl("building-list");
  if (bl) {
    bl.innerHTML = BUILDINGS
      .map(b => `<option value="${escapeHtml(b.name)}">${b.region === "south" ? "南区" : "北区"}</option>`)
      .join("");
  }

  if (needSlots !== false) {
    try { await loadSlots(); } catch (e) { console.error("[planner] 时间槽加载失败：", e); }
  }

  // 各页自己的初始化钩子（课表页用它定位周次条）
  // @ts-ignore
  const pageInit = globalThis.__plannerPageInit;
  if (typeof pageInit === "function") {
    try { pageInit(); } catch (e) { console.error("[planner] 页面初始化出错：", e); }
  }

  if (typeof hydrateIcons === "function") hydrateIcons();

  // 读课表；读完 core 内部已 refreshAllViews()，再补上本页特有的渲染
  try { await loadTimetable(true); } catch (e) { console.error("[planner] 课表加载失败：", e); }
  (extraViews || []).forEach(n => callIfDefined(n));
}


/* 从别的标签页 / 窗口切回来时，重新读一次时间表。
   日程提醒、时间表、学业规划三页共用这份 `courses`，它只在进页面时拉过一次 ——
   另一个标签页里删掉一条待办（连带删了它放进时间表的安排），
   切回来看到的仍是旧的，「删了还在」就是这么来的。
   三条保护：
     · 有未保存改动时不重载，否则会把用户正在编辑的格子冲掉；
     · 5 秒内只同步一次，来回切标签页不会反复打接口；
     · 失败静默 —— 这是后台刷新，不该弹提示打断用户。
*/
let _lastSyncAt = Date.now();
function syncTimetableOnReturn() {
  if (document.hidden) return;
  if (typeof loadTimetable !== "function") return;
  if (typeof isDirty === "function" && isDirty()) return;
  const now = Date.now();
  if (now - _lastSyncAt < 5000) return;
  _lastSyncAt = now;
  loadTimetable(true).catch(() => {});
}
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) syncTimetableOnReturn();
});
window.addEventListener("focus", syncTimetableOnReturn);
