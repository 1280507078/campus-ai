// @ts-check
/* common.js 自己的 ?v=。动态插进来的 y-chat.js 要跟它同一个版本号，
   否则 bump_build 只改 HTML 里的标签，这个引用会一直读到已有缓存。 */
const COMMON_VER = (function () {
  try {
    const s = document.currentScript;
    const m = s && s.src && /[?&]v=([^&]+)/.exec(s.src);
    return m ? m[1] : "";
  } catch { return ""; }
})();

/* 公共工具：登录态、接口封装、Toast、HTML 转义、高德加载。 */

/* ==================================================================
   课程周次 / 「某天有哪些课」——全站唯一口径

   课程是**每周重复**的：库里一条 `date=""`（周二）+
   `weeks="6-8周"`，意思是**那几周的每个周二都上**。
   `date` 只说明「属于星期几」，不是「只在那一天」。

   所以「某天有没有这门课」= 星期相同 + 该日期所在周次在 weeks 里。
   唯一实现是下面的 coursesOnDate() / courseOnDate()：
     · 首页今日卡片（today-card.js）
     · 日程提醒页（planner-reminder.js）
     · 学业规划开场简报（planner-plan.js）
   全都调它。三处各写 `c.date === 今天` 时，用户看到的就是
   「今天 6 节、明天 0 节」，提醒也不会响。

   为什么放在 common.js 而不是 planner-core.js：首页 index.html 只引
   common.js；把 core 引到首页会把整套课表初始化（requireAuth /
   loadTimetable / beforeunload）带上去。

   后端对应实现：services/study_agent.py 的 _course_on_date() / _parse_weeks()，
   跨语言两份，改一边必须改另一边。
   ==================================================================
*/

/** 学期锚点 = 开学第 1 周的周一（第 1 周就是 9/7 那周） */
const SEMESTER_START = "2026-09-07";
const SEM_WEEKS_BEFORE = 0;    // 第 1 周就是能翻到的最早一周，不往前留白
const SEM_WEEKS_AFTER = 19;    // 第 1~20 周（一个标准学期）

/** 学期第 1 周的周一（00:00）。一切周次都以它为原点算。 */
function semesterStart() {
  const d = new Date(SEMESTER_START + "T00:00:00");
  d.setHours(0, 0, 0, 0);
  return d;
}

/** 把 Date 转成 "YYYY-MM-DD"（用本地时区，避免 toISOString 的 UTC 偏移） */
function isoOf(d) {
  const p = n => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

/** 今天是哪天（"YYYY-MM-DD"） */
function todayIso() { return isoOf(new Date()); }

/** 由日期反推星期几（1=周一 ... 7=周日） */
function weekdayOf(iso) {
  const d = new Date(iso + "T00:00:00");
  return ((d.getDay() + 6) % 7) + 1;
}

/* ---------- 上课周次（教务表格里的「第几周上」） ----------
   教务导出的课表里，每门课都标了它上哪几周，验证写法五花八门：

       "1周(全部)"
       "2-3,6-8周(全部) 19周(全部)"
       "14-15周(全部) 2-3,6,10,12-13周(全部) 7-8周(全部) 9,11周(全部) 19周(全部)"
       "1,3,5,7,9,11,13,15周(全部) 2,6,8,10,12,14,16,18周(全部)"

   规律（从这几份真实样例里归纳出来的）：
     · 多个「段」之间用**空格**分隔；
     · 段内用逗号/顿号并列若干「周」；
     · 一个「周」可以是单个数字（7）或连周（6-8）；
     · 段尾常带 "(全部)" 这种括号备注，是噪声。

   这里**存的是原始串**（数据库里也是），解析只在渲染时做。
      理由见 backend/models/orm.py 里 weeks 列的注释：解析规则以后还要改，
      存原始串才改得动；而且空串天然等于「每周都上」，老数据不用回填。
*/

/* 把周次串解析成周次数字集合。

 @param {*} raw 原始周次串（如 "2-3,6-8周(全部) 19周(全部)"）
 @returns {{weeks: number[], all: boolean, parsed: boolean}}
   all=true -> 「每周都上」（weeks 为空或认不出）
   parsed -> 是否至少解析出了一个数字（用于提示，不用于隐藏）

 兜底原则：**优先不隐藏，避免误隐藏**。
    认不出任何数字时一律 all=true（当每周都上），
    绝不返回空集合去把课程藏起来 —— 用户找不到课比多显示一门课严重得多。
*/
function parseWeeks(raw) {
  const s = String(raw == null ? "" : raw).trim();
  const TOTAL = SEM_WEEKS_BEFORE + SEM_WEEKS_AFTER + 1;   // 学期总周数（20）
  if (!s) return { weeks: [], all: true, parsed: false };

  // 「单周/双周」这类整学期周期性写法（其他学校模板有，本地样例没有）。
  // 必须带 `!/\d/` 守卫：串里已经有明确数字说明是**显式列周**
  //    （如 "9,11周(全部)"），此时「周」字只是量词，不能被当成周期性写法。
  if (!/\d/.test(s)) {
    if (/每周|全周|所有周/.test(s)) return { weeks: [], all: true, parsed: false };
    const all = Array.from({ length: TOTAL }, (_, i) => i + 1);
    if (/单周/.test(s)) return { weeks: all.filter(w => w % 2 === 1), all: false, parsed: true };
    if (/双周/.test(s)) return { weeks: all.filter(w => w % 2 === 0), all: false, parsed: true };
  }

  // 常规解析：先清掉噪声，再全局扫「数字」和「数字-数字」。
  // 用全局扫描而不是「按空格分段再按逗号拆」—— 各校分隔符混用（空格/逗号/
  // 顿号/分号都见过），一次扫完省得漏。
  const cleaned = s
    .replace(/[(（][^)）]*[)）]/g, " ")      // 去 "(全部)" 这类括号备注
    .replace(/[，、;；]/g, ",")             // 顿号/全角逗号统一
    .replace(/[－—–~～至]/g, "-");          // 各种连接号统一

  const set = new Set();
  const re = /(\d+)\s*(?:-\s*(\d+))?/g;
  let m;
  while ((m = re.exec(cleaned)) !== null) {
    const a = parseInt(m[1], 10);
    const b = m[2] ? parseInt(m[2], 10) : a;
    if (!Number.isFinite(a) || !Number.isFinite(b)) continue;
    // 连周展开（6-8 -> 6,7,8）；写成倒序（8-6）也容忍；超界裁到学期内
    const lo = Math.max(1, Math.min(a, b));
    const hi = Math.min(TOTAL, Math.max(a, b));
    for (let w = lo; w <= hi; w++) set.add(w);
  }

  if (!set.size) return { weeks: [], all: true, parsed: false };  // 兜底：当每周都上
  return { weeks: [...set].sort((x, y) => x - y), all: false, parsed: true };
}

/**
 * 某个日期落在学期第几周（1 起算）；算不出（学期外/日期非法）返回 null。
 * 原点 = SEMESTER_START（第 1 周 = 9/7 那周），与 planner-core 的 weekDates() 一致。
 */
function weekNumberByDate(iso) {
  if (!iso) return null;
  const d = new Date(String(iso) + "T00:00:00");
  if (isNaN(d.getTime())) return null;
  const diffDays = Math.round((d - semesterStart()) / 86400000);
  const w = Math.floor(diffDays / 7) + 1;
  if (w < 1 || w > SEM_WEEKS_BEFORE + SEM_WEEKS_AFTER + 1) return null;
  return w;
}

/* 这条课在「第 weekNo 周」要不要显示。**全项目唯一判断点。**

 所有「按周隐藏」都必须走这里，不要在别处手写 `c.weeks ? ...` ——
 兜底策略以后要调（比如改成不隐藏只置灰）只改这一个函数。

 `weekNo == null` = 学期外（`weekNumberByDate` 算不出周次）。这时**返回 false**：
    课表只覆盖第 1~20 周，学期结束后再按"每周重复"把课搬到那一天，
    寒假里打开首页就会看到「今天有 3 节课」——那些课早就不上了。
    单日记录（活动 / 待办放进时间表）不走这条，见 `coursesOnDate` 里的
    「日期完全相等」分支，所以真正录在某一天的安排不会消失。
*/
function courseShownInWeek(c, weekNo) {
  if (weekNo == null) return false;         // 学期外：每周重复的课不再出现
  const r = parseWeeks(c && c.weeks);
  if (r.all) return true;                   // 空 / 认不出 = 每周都上
  return r.weeks.includes(weekNo);
}

/** "HH:MM" -> 分钟数（内部用；null/空当 0，调用方自己处理「没填时间」） */
function courseMinutes(hhmm) {
  const [h, m] = String(hhmm || "00:00").split(":").map(Number);
  return (h || 0) * 60 + (m || 0);
}

/**
 * 某一天要上的课（按开始时间排序，没填时间的排最后）。
 *
 * @param {any[]} list 课程列表（整学期）
 * @param {string} iso "YYYY-MM-DD"
 * @returns {any[]}
 */
function coursesOnDate(list, iso) {
  if (!iso) return [];
  const wk = weekNumberByDate(iso);
  const wd = weekdayOf(iso);
  return (list || [])
    .filter(c => {
      if (!c || !c.date) return false;
      // ① 日期完全相等：只有**活动**（待办放进来的、手动加的一次性安排）
      //    才不看周次 —— 它写在哪天就是哪天。
      //    课程不能在这一步放行：课程的 date 只是「第一次出现」的锚点，
      //    上不上由 weeks 决定（见 courseShownInWeek）。若在这一步无条件
      //    return true，date 落在今天、weeks 却不含本周的数据就会
      //    「时间表里没有、日程提醒里却有」—— 同一份数据两个答案。
      if (String(c.date).slice(0, 10) === iso) {
        if ((c.type || "") === "activity") return true;
        // 学期外算不出周次：这条只能是用户明确录在那一天的单日记录，按日期算。
        if (wk == null) return true;
        return courseShownInWeek(c, wk);
      }
      // ② 其它日期：按「星期几 + 周次」判断。学期外算不出周次时
      //    courseShownInWeek 返回 false，不会把「每周重复」的课搬过来。
      if (wk == null) return false;
      return weekdayOf(c.date) === wd && courseShownInWeek(c, wk);
    })
    // 没填时间的排最后（courseMinutes("") 是 0，直接用会把它顶到最前面）
    .sort((a, b) => (a.start ? courseMinutes(a.start) : 9999)
      - (b.start ? courseMinutes(b.start) : 9999));
}

/** 单条：这门课在 iso 这一天要不要上（口径同 coursesOnDate）。 */
function courseOnDate(c, iso) {
  if (!c || !iso || !c.date) return false;
  const wk = weekNumberByDate(iso);
  if (String(c.date).slice(0, 10) === iso) {
    // 同 coursesOnDate ①：活动写在哪天就是哪天；学期外的单日记录也按日期；
    // 学期内的课程仍以 weeks 为准。
    if ((c.type || "") === "activity") return true;
    if (wk == null) return true;
    return courseShownInWeek(c, wk);
  }
  if (wk == null) return false;                           // 学期外：不重复
  if (weekdayOf(c.date) !== weekdayOf(iso)) return false;
  return courseShownInWeek(c, wk);
}


/** @returns {string|null} 本地保存的 JWT token */
function getToken() { return localStorage.getItem("token"); }

/** @param {string} t @returns {void} */
function setToken(t) { localStorage.setItem("token", t); }

/* 清掉登录态。

 这里必须把「跟随账号的本地数据」一并清掉，否则会串号：
 同一个浏览器里注册或切换到新账号后，localStorage 里的情绪对话 / 课表
 还是上一个账号留下的，界面上看起来像「新账号继承了旧对话」。

 后端数据是按 user_id 隔离的（新账号查到的是空库），但前端这几份数据
 存在浏览器里、用的是全局键名，跟账号没关系，所以必须显式清理。
*/
function clearToken() {
  // 先记住是谁：removeItem("user") 之后就查不到 uid 了
  const uid = currentUid();
  localStorage.removeItem("token");
  localStorage.removeItem("user");
  clearUserScopedData(uid);
}

/** 当前账号 id；没登录（或 user 是坏 JSON）返回 0 @returns {number} */
function currentUid() {
  try {
    const u = JSON.parse(localStorage.getItem("user") || "null");
    return (u && Number(u.id)) || 0;
  } catch (e) {
    return 0;
  }
}

/**
 * 清除所有「跟随账号」的本地缓存。
 * 退出登录、以及检测到换账号时都会调用。
 *
 * 除了 localStorage，还要清 IndexedDB 里的两份：
 *   · 离线写队列（断网时排的待办增删改）—— 不清的话，换个人登录后
 *     `oqFlush` 会拿**新账号的 token** 把上一个人的待办重放进他的账号；
 *   · 读缓存（课表 / 待办 / 情绪的最近一次成功结果）—— 断网时会顶上来，
 *     新用户就看到了上一个人的课表。
 * 这两条都不在 localStorage 里，前缀扫描扫不到，必须单独删。
 * @param {number} [uid] 要清的账号；不传 = 清掉队列里所有账号的行（最安全）
 */
function clearUserScopedData(uid) {
  // 已知的、跟随账号的本地数据（键名与各页面保持一致）
  ["emotion_history",          // 情绪陪伴的对话记录
   "timetable_local",          // 课表的本地副本
   "emotion_assess_result",    // 情绪测评结果
   "todo_del_pending",         // 待办「延迟删除」的补发清单（里面是行 id）
  ].forEach(k => {
    try { localStorage.removeItem(k); } catch { /* 忽略 */ }
  });
  // 兜底：把同前缀的其它键也一并清掉，避免以后新增的键忘了加到这里。
  // `plan_` 必须在列：学业规划的对话/天数/耗时估算（plan_chat_history 等）
  //    都是这个前缀 —— 漏了它，注销后换新账号（名字不同）仍会看到
  //    上一个账号的伴学对话。
  try {
    Object.keys(localStorage)
      .filter(k => k.startsWith("emotion_") || k.startsWith("quiz_") ||
                   k.startsWith("timetable_") || k.startsWith("campus_u") ||
                   k.startsWith("plan_"))
      .forEach(k => localStorage.removeItem(k));
  } catch { /* 忽略 */ }

  // IndexedDB 是异步的，这里不等它：清理失败最多留下几条孤儿行，
  // 而 oqFlush / orGet 都会按 uid 过滤，不会把上一个人的东西用到这个人身上。
  try { oqPurgeUser(uid || 0); } catch (e) { /* 隐私模式没有 indexedDB */ }
}

/** @returns {User|null} 当前登录用户 */
function getUser() {
  try { return JSON.parse(localStorage.getItem("user") || "null"); } catch { return null; }
}

/**
 * 记录当前账号，并在「切换了账号」时清掉上一个账号的本地数据。
 *
 * 为什么需要这一步：登录成功后后端换发新 token，但如果用户换了个账号
 * （退出再注册），localStorage 里还留着上一个账号的对话/课表，
 * 页面上会看到别人的内容。这里用 uid 做一次比对，发现换了人就把残留清空。
 * @param {User} u
 * @returns {boolean} 是否发生了账号切换
 */
function setUser(u) {
  let prevUid = null;
  try { prevUid = (JSON.parse(localStorage.getItem("user") || "null") || {}).id || null; } catch { /* 忽略 */ }
  const switched = prevUid !== null && u && u.id != null && String(prevUid) !== String(u.id);
  if (switched) clearUserScopedData();
  localStorage.setItem("user", JSON.stringify(u));
  return switched;
}

/**
 * 转义 HTML 特殊字符，防止 XSS。
 * @param {*} s
 * @returns {string}
 */
function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/** @type {ReturnType<typeof setTimeout>|null} */
let toastTimer = null;

/**
 * 底部提示条。
 * @param {string} msg 提示文案
 * @param {"info"|"ok"|"error"} [kind] 类型，决定图标与配色
 * @returns {void}
 */
function toast(msg, kind = "info") {
  let el = document.querySelector(".toast");
  if (!el) {
    el = document.createElement("div");
    el.className = "toast";
    document.body.appendChild(el);
  }
  const ICON = { ok: "check", error: "alert", info: "chat" };
  el.className = "toast toast-" + kind;
  el.innerHTML =
    `<span class="toast-ico">${icon(/** @type {any} */ (ICON[kind] || ICON.info), 17)}</span>` +
    `<span>${escapeHtml(msg)}</span>`;
  // 触发重排以便重复调用时动画能重放
  void el.offsetWidth;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), kind === "error" ? 3200 : 2200);
  // 无障碍：toast 是视觉反馈，读屏用户看不见 —— 同步播报一遍
  announce(msg);
}

/* ============================================================
   无障碍：状态播报（aria-live）
   ------------------------------------------------------------
   明眼人靠 toast / 转圈消失来判断「操作成功 / 加载完成」，读屏用户
   完全看不见这些。这里放一个始终在 DOM 里的「播报区」（视觉隐藏但
   读屏能读到），任何状态变化调用 announce(msg) 就会自动念出来。
   ============================================================ */

let _liveRegion = null;
function announce(msg) {
  if (typeof document === "undefined") return;
  if (!_liveRegion) {
    _liveRegion = document.createElement("div");
    _liveRegion.setAttribute("aria-live", "polite");   // polite：等当前播报完再插话
    _liveRegion.setAttribute("role", "status");
    _liveRegion.className = "sr-only";
    document.body.appendChild(_liveRegion);
  }
  // 同一句话连续播报时，读屏可能因「内容没变」而跳过 —— 先清空再写，强制重读
  _liveRegion.textContent = "";
  // 下一帧再写，确保清空这一帧被读屏消化掉，避免「清空+写入」合并成一次
  requestAnimationFrame(() => { _liveRegion.textContent = msg; });
}

/* ============================================================
   全屏看图
   ------------------------------------------------------------
   缩略图若用 <a target="_blank">，手机上会跳出 App、回来还得重新找那条
   启事，图片本身也只有 104px，看不清。这里做成页内灯箱 ——
   点缩略图打开原图，Esc / 点背景关，← → 翻多张。
   DOM 只在第一次调用时建一次，挂在 body 末尾（层级比详情小窗高）。
   ============================================================ */

/** 灯箱根节点（第一次 openLightbox 时懒建） */
/** @type {HTMLElement|null} */
let _lb = null;
/** 本次要看的图（绝对或相对 URL） */
/** @type {string[]} */
let _lbUrls = [];
let _lbIndex = 0;
/** 打开前的焦点与 body 滚动锁，关闭时原样还回去 */
/** @type {Element|null} */
let _lbFrom = null;
let _lbLocked = false;

/* ---- 锁页面滚动（带滚动条宽度补偿）----------------------------------------
   直接 `overflow: hidden` 会让桌面滚动条消失、视口宽出 15px：整页内容横向
   跳一下，关掉再跳回来。用户看到的就是「点一下按钮，页面偏移了一点」。
   这里把滚动条占的宽度补成 padding-right，宽度保持不变。

   计数是为了嵌套：详情小窗上面再开大图、小窗里面再开一层确认框，
   先关的那个不能把滚动解开。 */
let _scrollLockN = 0;
let _scrollPrevPad = "";

function lockPageScroll() {
  if (_scrollLockN === 0) {
    const gap = window.innerWidth - document.documentElement.clientWidth;
    _scrollPrevPad = document.body.style.paddingRight || "";
    if (gap > 0) document.body.style.paddingRight = gap + "px";
    document.body.style.overflow = "hidden";
  }
  _scrollLockN += 1;
}

function unlockPageScroll() {
  if (_scrollLockN === 0) return;
  _scrollLockN -= 1;
  if (_scrollLockN > 0) return;
  document.body.style.overflow = "";
  document.body.style.paddingRight = _scrollPrevPad;
  _scrollPrevPad = "";
}

function _lbEnsure() {
  if (_lb) return _lb;
  const box = document.createElement("div");
  box.className = "lf-lightbox";
  box.hidden = true;
  box.setAttribute("role", "dialog");
  box.setAttribute("aria-modal", "true");
  box.setAttribute("aria-label", "查看大图");
  box.innerHTML =
    `<button class="lf-lb-x" type="button" aria-label="关闭大图">×</button>` +
    `<button class="lf-lb-prev" type="button" aria-label="上一张">‹</button>` +
    `<button class="lf-lb-next" type="button" aria-label="下一张">›</button>` +
    `<p class="lf-lb-count" aria-live="polite"></p>`;
  // 大图用 createElement 建，不写进 innerHTML：
  //   ① src 来自上传接口的 URL，走 DOM 属性赋值少一层字符串拼接；
  //   ② 全站约定「静态页面里不放 img 标签」（装饰图走 CSS 背景），
  //      test_theme_guide.mjs 会扫 common.js 的标签字面量 —— 写模板串会直接亮红。
  const img = document.createElement("img");
  img.className = "lf-lb-img";
  img.alt = "";
  box.appendChild(img);
  document.body.appendChild(box);
  box.addEventListener("click", (ev) => {
    const t = ev.target;
    if (!(t instanceof Element)) return;
    if (t === box || t.closest(".lf-lb-x")) { closeLightbox(); return; }
    if (t.closest(".lf-lb-prev")) { _lbShow(_lbIndex - 1); return; }
    if (t.closest(".lf-lb-next")) { _lbShow(_lbIndex + 1); }
  });
  _lb = box;
  return box;
}

function _lbShow(i) {
  if (!_lb || !_lbUrls.length) return;
  const n = _lbUrls.length;
  _lbIndex = ((i % n) + n) % n;          // 首尾相接，按到头绕回去
  const img = /** @type {HTMLImageElement|null} */ (_lb.querySelector(".lf-lb-img"));
  if (img) {
    img.src = _lbUrls[_lbIndex];
    img.alt = `第 ${_lbIndex + 1} 张图`;
  }
  const count = _lb.querySelector(".lf-lb-count");
  if (count) count.textContent = n > 1 ? `${_lbIndex + 1} / ${n}` : "";
  const prev = /** @type {HTMLElement|null} */ (_lb.querySelector(".lf-lb-prev"));
  const next = /** @type {HTMLElement|null} */ (_lb.querySelector(".lf-lb-next"));
  if (prev) prev.hidden = n < 2;
  if (next) next.hidden = n < 2;
}

/**
 * 打开全屏大图。
 * @param {string[]} urls 图片地址（相对 / 绝对都行）
 * @param {number} [start] 从第几张开始，0 起
 */
function openLightbox(urls, start = 0) {
  const list = (Array.isArray(urls) ? urls : []).filter(Boolean);
  if (!list.length) return;
  const box = _lbEnsure();
  _lbUrls = list;
  _lbFrom = document.activeElement;
  _lbShow(start);
  box.hidden = false;
  // 可能已压在详情小窗下面：用计数锁，关大图时不会把那一层也解开
  lockPageScroll();
  _lbLocked = true;
  const x = /** @type {HTMLElement|null} */ (box.querySelector(".lf-lb-x"));
  if (x) x.focus();
  announce(`查看大图，共 ${list.length} 张`);
}

function closeLightbox() {
  if (!_lb || _lb.hidden) return;
  _lb.hidden = true;
  _lbUrls = [];
  if (_lbLocked) { _lbLocked = false; unlockPageScroll(); }
  const back = _lbFrom;
  _lbFrom = null;
  if (back instanceof HTMLElement && back.isConnected) back.focus();
}

document.addEventListener("keydown", (ev) => {
  if (!_lb || _lb.hidden) return;
  if (ev.key === "Escape") {
    ev.preventDefault();
    // 灯箱通常位于详情小窗上层：这次 Esc 只关灯箱，不关闭下层小窗
    ev.stopImmediatePropagation();
    closeLightbox();
    return;
  }
  if (ev.key === "ArrowLeft") { ev.preventDefault(); _lbShow(_lbIndex - 1); return; }
  if (ev.key === "ArrowRight") { ev.preventDefault(); _lbShow(_lbIndex + 1); }
});

/* ============================================================
   无障碍：键盘激活
   ------------------------------------------------------------
   项目里有几处是「div / span + onclick」拼出来的按钮：时间表格子里的「＋」、
   地图点位 chip、测评选项、弹窗关闭。它们本来就 Tab 不到 —— 纯键盘用户
   根本用不了这些功能。
   与其逐个换成 <button>（CSS 与内联样式都要跟着动、容易改坏），不如在这里
   补一层：元素标了 role="button" / role="link" 且可聚焦时，
   Enter 与空格就等价于点击 —— 直接复用原有的 onclick，不重复实现一遍逻辑。
   ============================================================ */

function bindKeyboardActivation() {
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " " && e.key !== "Spacebar") return;
    const t = /** @type {any} */ (e.target);
    if (!t || typeof t.closest !== "function") return;
    const el = /** @type {HTMLElement|null} */ (t.closest('[role="button"],[role="link"]'));
    if (!el) return;
    // 真按钮 / 真链接自己会处理键盘，别重复触发（否则会点两次）
    const tag = el.tagName;
    if (tag === "BUTTON" || tag === "A" || tag === "INPUT" ||
        tag === "SELECT" || tag === "TEXTAREA") return;
    e.preventDefault();      // 空格的默认行为是滚动页面，必须挡掉
    el.click();
  });
}
bindKeyboardActivation();

/* ============================================================
   主题：白天 / 护眼 / 黑夜
   ------------------------------------------------------------
   颜色本身全在 style.css 的令牌层里，这里只负责「选哪一套 + 记住它」。

   为什么放在 common.js：顶栏是 renderTopbar() 统一注入的，
   把开关做进顶栏，就不用每个页面各自接线。

   持久化键 `theme` 是**浏览器级偏好**，不是账号数据 ——
      所以它**不在** clearUserScopedData() 的清理名单里：
      换账号 / 退出登录之后，用户选的还是自己那套主题。
   ============================================================ */

const THEME_KEY = "theme";

/** 四档主题设置。`auto` 是**默认**：系统深色的人第一次打开就是深色。 */
const THEMES = [
  { id: "auto",  label: "跟随系统", icon: "contrast" },
  { id: "light", label: "白天", icon: "sun" },
  { id: "eye",   label: "护眼", icon: "leaf" },
  { id: "dark",  label: "黑夜", icon: "moon" },
];

/** 系统是否偏好深色。matchMedia 在极老的浏览器上可能没有，兜底 false。 */
function systemPrefersDark() {
  try { return window.matchMedia("(prefers-color-scheme: dark)").matches; } catch { return false; }
}

/**
 * 用户**存下来的设置**（可能是 auto）。非法值一律回落 auto。
 * @returns {string}
 */
function getThemeSetting() {
  let t = null;
  try { t = localStorage.getItem(THEME_KEY); } catch { /* 隐私模式下读写会抛 */ }
  return THEMES.some(x => x.id === t) ? String(t) : "auto";
}

/**
 * 当前**实际生效**的主题 —— 把 auto 解析成 light / dark。
 * @param {string} [setting] 不传则读存储
 * @returns {string} light | eye | dark
 */
function resolveTheme(setting) {
  const s = setting || getThemeSetting();
  if (s !== "auto") return s;
  return systemPrefersDark() ? "dark" : "light";
}

/**
 * 把主题写到 <html data-theme> 上 —— 这是「应用主题」的唯一入口。
 * 传 auto 也行（内部先解析）；白天不写属性，直接走 :root 那套默认值。
 * @param {string} [setting]
 * @returns {void}
 */
function applyTheme(setting) {
  const t = resolveTheme(setting);
  const el = document.documentElement;
  if (t === "light") el.removeAttribute("data-theme");
  else el.setAttribute("data-theme", t);
}

/**
 * 主题切换过渡：整页快照交叉淡化（View Transition，550ms）。
 *
 * 以整页快照做画面级混合，背景与文字按同一进度变化。逐元素加颜色 transition
 * 时，深色主题的 font-weight / letter-spacing 会触发重排，文字颜色的过渡被
 * 反复重置，中间帧可能出现深底深字。
 *
 * 不支持 View Transition 的浏览器（如 Firefox）直接切换，不做过渡。
 *
 * @param {() => void} fn 应用主题的动作（含按钮文字同步）
 * @returns {void}
 */
function fadeTheme(fn) {
  const root = document.documentElement;
  let reduce = false;
  try { reduce = matchMedia("(prefers-reduced-motion: reduce)").matches; } catch { /* 老浏览器按普通处理 */ }
  const start = /** @type {any} */ (document).startViewTransition;
  if (reduce || typeof start !== "function") { fn(); return; }

  root.classList.add("theme-vt");
  let ran = false;
  try {
    const vt = start.call(document, () => { ran = true; fn(); });
    /* ready 与 finished 是两条独立的 promise。过渡被浏览器中止时（连点两次主题
       「invalid state」）reject 的是 ready —— 只接住 finished 的话，这条拒绝
       没人管，控制台会记一条「页面出错」，看着像崩了一次。 */
    if (vt.ready && typeof vt.ready.catch === "function") vt.ready.catch(() => {});
    // finished 在动画结束（或被跳过）时结算；下一帧再摘类，避免与最后一帧冲突
    vt.finished.then(
      () => requestAnimationFrame(() => root.classList.remove("theme-vt")),
      () => root.classList.remove("theme-vt"),
    );
  } catch {
    root.classList.remove("theme-vt");
    if (!ran) fn();
  }
}

/**
 * 切换主题并记住。
 * @param {string} id auto | light | eye | dark
 * @returns {void}
 */
function setTheme(id) {
  const safe = THEMES.some(x => x.id === id) ? id : "auto";
  try { localStorage.setItem(THEME_KEY, safe); } catch { /* 存不下不影响本次生效 */ }
  // 按钮文字/图标的重画也放进快照回调里：放外面的话，旧快照会拍到新文字
  fadeTheme(() => { applyTheme(safe); syncThemeUI(); });
}

/**
 * 系统深色偏好变化时**实时跟随** —— 只在 auto 状态下生效。
 * 已经显式选过主题的人，不该被系统设置改掉自己的选择。
 * @returns {void}
 */
let _themeWatcherBound = false;
function watchSystemTheme() {
  if (_themeWatcherBound) return;      // 顶栏会被重建，别重复绑
  _themeWatcherBound = true;
  let mq = null;
  try { mq = window.matchMedia("(prefers-color-scheme: dark)"); } catch { return; }
  const on = () => {
    if (getThemeSetting() !== "auto") return;
    // 系统在日落后切深色也算一次主题变化，同样走渐变的路径
    fadeTheme(() => { applyTheme("auto"); syncThemeUI(); });
  };
  if (mq.addEventListener) mq.addEventListener("change", on);
  else if (mq.addListener) mq.addListener(on);      // 老 Safari
}

/**
 * 新建主题开关的 HTML（按钮 + 下拉菜单）。
 * @returns {string}
 */
function themeSwitchHtml() {
  const setting = getThemeSetting();
  const setT = THEMES.find(x => x.id === setting) || THEMES[0];
  // 按钮图标显示**实际生效**的主题：窄屏会把文字标签藏掉，图标是唯一线索；
  // 文字标签仍显示**存下来的设置**（「跟随系统」），两者各说一件事。
  const eff = THEMES.find(x => x.id === resolveTheme(setting)) || THEMES[1];
  const items = THEMES.map(x =>
    `<button type="button" role="option" data-theme-id="${x.id}"
             aria-selected="${x.id === setting}" class="${x.id === setting ? "active" : ""}">
       <span class="theme-ico">${icon(/** @type {any} */ (x.icon), 16)}</span>${x.label}
     </button>`).join("");
  return `<div class="theme-switch" id="theme-switch">
      <button type="button" class="theme-btn" aria-haspopup="listbox" aria-expanded="false"
              title="主题：${setT.label}（当前显示：${eff.label}）">
        <span class="theme-ico">${icon(/** @type {any} */ (eff.icon), 17)}</span>
        <span class="theme-label">${setT.label}</span>
      </button>
      <div class="theme-menu" role="listbox" aria-label="选择主题" hidden>${items}</div>
    </div>`;
}

/**
 * 同步按钮上的图标/文字与菜单里的选中态。主题变化后调用。
 * @returns {void}
 */
function syncThemeUI() {
  const setting = getThemeSetting();
  const setT = THEMES.find(x => x.id === setting) || THEMES[0];
  const eff = THEMES.find(x => x.id === resolveTheme(setting)) || THEMES[1];
  const btn = document.querySelector(".theme-btn");
  if (btn) {
    // 图标优先交给 js/theme-morph.js（模块，会做太阳/月亮/叶子的变形动画）；
    // 它没接管（模块被裁掉、浏览器不支持 ESM、按钮被换掉了）才整块重画。
    const morph = /** @type {any} */ (window).CampusMorphIcon;
    const morphed = !!(morph && morph.setThemeIcon(eff.icon));
    if (morphed) {
      const lbl = btn.querySelector(".theme-label");
      if (lbl) lbl.textContent = setT.label;
      else btn.insertAdjacentHTML("beforeend", `<span class="theme-label">${setT.label}</span>`);
    } else {
      btn.innerHTML = `<span class="theme-ico">${icon(/** @type {any} */ (eff.icon), 17)}</span>` +
                      `<span class="theme-label">${setT.label}</span>`;
    }
    btn.setAttribute("aria-label", `主题：${setT.label}，当前显示 ${eff.label}`);
    btn.setAttribute("title", `主题：${setT.label}（当前显示：${eff.label}）`);
  }
  document.querySelectorAll(".theme-menu [data-theme-id]").forEach(el => {
    const on = el.getAttribute("data-theme-id") === setting;
    el.classList.toggle("active", on);
    el.setAttribute("aria-selected", on ? "true" : "false");
  });
}

/**
 * 给已插入的主题开关接上交互：点开/收起、选主题、点外面或 Esc 收起。
 * @returns {void}
 */
function mountThemeSwitch() {
  const box = document.getElementById("theme-switch");
  if (!box) return;
  const btn = box.querySelector(".theme-btn");
  const menu = box.querySelector(".theme-menu");
  if (!btn || !menu) return;

  const close = () => { menu.hidden = true; btn.setAttribute("aria-expanded", "false"); };
  const open = () => { menu.hidden = false; btn.setAttribute("aria-expanded", "true"); };
  const items = () => /** @type {HTMLElement[]} */ (
    Array.from(menu.querySelectorAll("[data-theme-id]"))
  );

  btn.addEventListener("click", (e) => {
    e.stopPropagation();                       // 别冒泡到 document 上被"点外面"关掉
    if (menu.hidden) open(); else close();
  });
  menu.addEventListener("click", (e) => {
    const hit = /** @type {HTMLElement} */ (e.target).closest("[data-theme-id]");
    if (!hit) return;
    setTheme(hit.getAttribute("data-theme-id") || "light");
    close();
  });
  document.addEventListener("click", (e) => {
    if (!box.contains(/** @type {Node} */ (e.target))) close();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const wasOpen = !menu.hidden;
    close();
    // Esc 收起后焦点要回到按钮，否则焦点留在已被隐藏的菜单里 = 焦点丢失
    if (wasOpen && menu.contains(/** @type {Node} */ (document.activeElement))) {
      btn.focus({ preventScroll: true });
    }
  });

  /* 无障碍：这个菜单对外声明的是 `role="listbox"`，那就得按 listbox 的规矩来 ——
     方向键在选项间移动、Home/End 跳到首尾。只有 Tab 的话，
     读屏用户听到"列表框"却按不动，是个空承诺。
     不抢 Tab：选项仍是普通按钮，Tab 也能走 —— 两套并存比"只留一套"稳，
        不会因为某个浏览器/读屏组合不转发方向键就把人卡死。 */
  menu.addEventListener("keydown", (e) => {
    if (menu.hidden) return;
    const list = items();
    if (!list.length) return;
    const i = list.indexOf(/** @type {HTMLElement} */ (document.activeElement));
    let next = -1;
    if (e.key === "ArrowDown") next = i < 0 ? 0 : (i + 1) % list.length;
    else if (e.key === "ArrowUp") next = i < 0 ? list.length - 1 : (i - 1 + list.length) % list.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = list.length - 1;
    if (next < 0) return;
    e.preventDefault();
    list[next].focus();
  });
  // 打开时把焦点送到当前选中的那一项（方向键语义），避免再从按钮 Tab 一遍
  btn.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowDown" || !menu.hidden) return;
    e.preventDefault();
    open();
    const on = items().find(el => el.getAttribute("aria-selected") === "true");
    (on || items()[0])?.focus();
  });

  // 初始状态由每页 <head> 的内联脚本在首帧前写好（这里不再 apply，免得反而闪一下）；
  // 这里只补「系统偏好变化时实时跟随」的监听。
  watchSystemTheme();
  syncThemeUI();
}

/* ============================================================
   首次引导（新用户第一次进来时的一次分步提示）
   ------------------------------------------------------------
   设计取舍：
     · **不是**一上来铺一屏说明书，而是**指着真实控件**一步步走 ——
       看完就知道东西在哪，而不是记住一段文字。
     · 按「每个账号一次」记（键里带 uid）：换个账号注册会再看一遍，
       同一个账号只弹一次；看过之后可以从「账号设置」重看。
     · 只在「刚登录 / 注册后的那一屏」弹（FRESH_LOGIN_KEY）：
       带着书签直开某页、或自动化测试直接带 token 进来时不会被遮罩挡住。
     · 管理员走另一套步骤 —— 用户的顶栏是「数据 / 反馈」，首页那三张功能卡
       在管理端并不存在，用户导览会跳过一多半。管理端指：数据总览 → 趋势 →
       反馈 → 主题 → 账号。两边都按账号记「看过」。

   ## 目标识别（为什么不是一句 querySelector）

     · **同一个功能在不同页面是不同的控件**：首页是功能卡，课表页是「导入时间表」，
       情绪页是输入框，地图页是目的地输入框。指错位置比不指更差 ——
       用户会以为被指着的那个按钮就是「学业规划」。
       所以按「当前页锚点 → 功能卡 → 顶栏入口」三级查找（见 GUIDE_ANCHORS）。
     · 只认**真的看得见**的元素：`display:none`、`hidden`、宽高为 0 的一律跳过。
       否则光圈会缩成一个 0×0 的点，看起来像没框住。
     · 同一步不指两个相同的位置（去重）；缺目标的整步跳过，步骤总数按
       「实际能指到的」算，不写死 5。
     · 「刚登录」标记要等引导**真的画出来**才消费：这一屏还在加载、一个目标都没有时，
       标记留给下一页，否则新用户会永远错过引导。
   ============================================================ */

const GUIDE_KEY = "guide_seen";

/**
 * 「这次会话刚刚登录 / 注册过」的一次性标记（存 sessionStorage）。
 * 没有它就会变成「没看过就每页都弹」，用户每次刷新都被拦一层。
 */
const FRESH_LOGIN_KEY = "campus_fresh_login";

/**
 * 「刚登录」的有效期。登录成功却在这一屏耽搁很久（切去别的标签页、回来时
 * 页面还开着），翻到某页才突然被引导拦住，会让人莫名其妙；超过这个时间就不再补弹。
 */
const GUIDE_FRESH_MS = 3 * 60 * 1000;

/**
 * 「这一屏有没有东西可指」的复查时刻（毫秒）。
 * 越往后越稀疏：前几次接住入场动画，后两次接住慢接口
 * （地图点位、数据大屏的 KPI 都要等请求回来）。
 */
const GUIDE_TRIES = [320, 900, 1800, 3200, 5000];

/**
 * 管理端这种「主体要等接口」的页面，多等一会儿。
 * 在 `#ad-body` 取消 hidden 之前弹，五步会退化成「数据（指顶栏）+ 反馈 + 主题 + 账号」——
 * 趋势那一步指不到（元素 0×0），而「数据」也指不到 KPI 行。优先等齐再弹，不弹半套。
 */
const GUIDE_READY_TRIES = [320, 900, 1800, 3200, 5000, 8000, 12000, 16000];

/** 登录 / 注册成功后调一次，允许下一屏弹引导。@returns {void} */
function markFreshLogin() {
  try { sessionStorage.setItem(FRESH_LOGIN_KEY, String(Date.now())); } catch { /* 隐私模式忽略 */ }
}

/**
 * 引导是否已看过。键里带 uid，所以是「每个账号一次」。
 * 没有 id 时退到用户名 —— 两者都取不到才用 anon，避免所有账号共用一个标记。
 */
function guideSeenKey() {
  const u = getUser();
  const who = u && (u.id != null ? u.id : u.username);
  return GUIDE_KEY + "_" + String(who || "anon");
}

/**
 * @returns {boolean} 服务端有明确答案（true/false）就用它；拿不到字段时才看本机标记。
 *   隐私模式下 localStorage 写不进，用 sessionStorage 兜底 ——
 *   优先保证新用户至少看到一次，即使本会话只看一次。
 */
function guideDone() {
  const u = getUser();
  /* 服务端能回答时**以服务端为准**（true/false 都算）：
     users.id 没有 AUTOINCREMENT，注销后可能被下一个注册的人复用；
     如果这里优先读本机 guide_seen_<旧 id>，新账号会被误判成「看过」。
     只有拿不到这个字段（接口未返回或响应被缓存）才退回本机标记。 */
  if (u && typeof u.guide_seen === "boolean") return u.guide_seen;
  try { return !!localStorage.getItem(guideSeenKey()); }
  catch {
    try { return !!sessionStorage.getItem(guideSeenKey()); } catch { return true; }
  }
}

/** @returns {void} 本机两份存储都写：localStorage 管长期，sessionStorage 兜隐私模式。 */
function markGuideDone() {
  try { localStorage.setItem(guideSeenKey(), "1"); } catch { /* 存不下 */ }
  try { sessionStorage.setItem(guideSeenKey(), "1"); } catch { /* 忽略 */ }
  // 本机缓存的用户对象也同步一下：清掉 localStorage 标记后再刷新顶栏，
  // guideDone() 仍能从 user.guide_seen 读到「看过」。
  try {
    const u = getUser();
    if (u && !u.guide_seen) {
      u.guide_seen = true;
      localStorage.setItem("user", JSON.stringify(u));
    }
  } catch { /* 隐私模式忽略 */ }
}

/**
 * 引导步骤。
 *
 * 三套：普通用户看「学业规划 → 情绪陪伴 → 天气与地图 → 主题 → 账号」；
 * 管理员**登录落在自己的主页**（admin-home.html），讲「主页概览 → 三个入口 →
 * 近 7 天 → 主题 → 账号」；只有人从数据大屏重播时才讲大屏那一套。
 * 三套的锚点互不存在，混用会让整步被跳过、退化成「指顶栏」。
 *
 * `key` 用来查当前页的页内锚点（GUIDE_ANCHORS）；`sel` 是**页内目标**（块大好指）；
 * `alt` 是**顶栏入口**（任何页面都有）。三级都找不到就整步跳过。
 * @param {string} [page] 页面标识（见 GUIDE_PAGES），决定管理员看哪一套
 * @returns {{key:string,sel:string,alt?:string,title:string,text:string}[]}
 */
function guideSteps(page) {
  const u = getUser();
  if (u && u.is_admin) {
    // 数据大屏：五步都落在大屏自己的区块上
    if (page === "admin") {
      return [
        { key: "admin-data", sel: "#ad-kpis", alt: 'nav a[href="admin-data.html"]',
          title: "数据总览",
          text: "注册用户、7 天活跃、课程、测评、对话、反馈八个数都在这儿，每 10 秒自动刷新；口径不含管理员账号。" },
        { key: "admin-trend", sel: '[data-guide="admin-trend"]', alt: 'nav a[href="admin-data.html"]',
          title: "趋势与分布",
          text: "近 7 天走势看使用节奏，右边几张图分别是反馈类型、用户构成、待办完成率和情绪均值。" },
        { key: "feedback", sel: 'nav a[href="admin-feedback.html"]',
          title: "反馈管理",
          text: "用户提交的意见都在「反馈」页：按待回复 / 已回复筛选，回复后对方在「我的反馈」里能看到。" },
        { key: "theme", sel: "#theme-switch .theme-btn",
          title: "主题",
          text: "白天 / 护眼 / 黑夜三套配色，随手可换，选择会一直记住。" },
        { key: "account", sel: "nav a.user",
          title: "账号",
          text: "改昵称、改密码、切换回用户视角、退出登录 —— 都在这里。" },
      ];
    }
    /* 管理员主页（登录第一屏）：讲「进门先干什么」。
       管理员登录落的是主页，锚点必须在这页上；沿用数据大屏的锚点时，
       五个里有四个不存在，引导会退化成只指顶栏。 */
    return [
      { key: "admin-overview", sel: "#ah-stats", alt: 'nav a[href="admin-home.html"]',
        title: "主页概览",
        text: "进门先看这四个数：注册用户、近 7 天新增、反馈待回复、启事待审核；后两个是待办量，每张卡下面都写了一句口径。" },
      { key: "admin-entries", sel: "#ah-body .features", alt: 'nav a[href="admin-data.html"]',
        title: "三个入口",
        text: "数据看全站曲线，反馈一条条回复，失物招领审核通过后才上公告板；有待办时卡片右上角会挂角标。" },
      { key: "admin-trend", sel: "#ah-trend", alt: 'nav a[href="admin-data.html"]',
        title: "近 24 小时",
        text: "三条迷你柱看最近 24 小时的请求量、响应峰值和模型降级次数，最右是当前小时。" },
      { key: "theme", sel: "#theme-switch .theme-btn",
        title: "主题",
        text: "白天 / 护眼 / 黑夜三套配色，随手可换，选择会一直记住。" },
      { key: "account", sel: "nav a.user",
        title: "账号",
        text: "改昵称密码、进入用户视图看学生那一侧、重看这份引导或退出登录，都在这里。" },
    ];
  }
  return [
    { key: "planner", sel: ".feature.planner", alt: 'nav a[href="planner.html"]',
      title: "学业规划",
      text: "先把时间表导入一次 —— 今天的课、日程提醒和 AI 复习计划就都有依据了。其他三个子页都在这一栏。" },
    { key: "emotion", sel: ".feature.emotion", alt: 'nav a[href="emotion-trend.html"]',
      title: "情绪陪伴",
      text: "今天心情怎么样？记一笔只要几秒。想说话时，这儿还有个会听你说话的 AI。" },
    { key: "map", sel: ".feature.map", alt: 'nav a[href="nav.html"]',
      title: "天气与地图",
      text: "食堂几点开门、这栋楼到那栋楼怎么走，问它就行。地图页右下角的小Y还能语音带路。" },
    /* 主题和账号合成一步：两件都是「设置」，各占一屏会把 5 步的导览拖成 7 步，
       而它们恰恰是用户最不需要被教的（找不到会去「我的」翻）。 */
    { key: "account", sel: "nav a.user",
      title: "主题与账号",
      text: "白天 / 护眼 / 黑夜随时换；改昵称密码、重看这份引导，也都在「我的」里。" },
  ];
}
/**
 * 文件名 → 页面标识。静态托管可能把首页放在目录根（pathname 以 `/` 结尾），
 * 用空串兜住。没列出的页面（登录 / 扫码）不参与引导。
 */
const GUIDE_PAGES = {
  "": "home",
  "index.html": "home",
  "planner.html": "timetable",
  "plan.html": "plan",
  "reminder.html": "reminder",
  "todo.html": "todo",
  "emotion-trend.html": "emotion-trend",
  "emotion-chat.html": "emotion-chat",
  "emotion-quiz.html": "emotion-quiz",
  "emotion-quiz-run.html": "emotion-quiz",
  "emotion-result.html": "emotion-quiz",
  "nav.html": "nav",
  "canteen.html": "canteen",
  "account.html": "account",
  "feedback.html": "feedback",
  "admin-home.html": "admin-home",
  "admin-data.html": "admin",
  "admin-feedback.html": "admin-feedback",
};

/**
 * 每个页面自己的「主操作」：先指这里，指不到才退到功能卡 / 顶栏。
 * 选择器必须对应页面上真实存在的控件（`data-guide` 是为引导显式标出来的）。
 */
const GUIDE_ANCHORS = {
  timetable: { planner: ['[data-guide="timetable-import"]'] },
  todo: { planner: ["#todo-form"] },
  reminder: { planner: ["#reminder-card"] },
  plan: { planner: ["#plan-msg"] },
  "emotion-trend": { emotion: ["#mood-cta"] },
  "emotion-chat": { emotion: ["#msg"] },
  "emotion-quiz": { emotion: ["#scale-groups"] },
  nav: { map: ["#dest"] },
  canteen: { map: ["#canteen-view"] },
  // 管理端：反馈页先指筛选条（列表本身可能很长，框住一屏反而看不清指了哪儿）
  "admin-feedback": { feedback: ["#ad-filters"] },
};

/**
 * 「主体渲染完了没有」——只对由接口驱动的页面声明。
 * 返回 false 时先不弹，等下一次复查；这些页面的目标在数据回来之前根本不存在。
 */
const GUIDE_READY = {
  /* 管理员主页：数字和近 7 天都是**接口回来才显示**的（#ah-body 先解除 hidden，
     数字随后才写入、趋势卡随后才取消 hidden）。等趋势卡出来再弹，否则
     「近 7 天」那一步会退化成指顶栏的「数据」。 */
  "admin-home": () => {
    const stats = document.querySelector("#ah-stats");
    const trend = document.querySelector("#ah-trend");
    return !!stats && guideVisible(stats) && !!trend && guideVisible(trend);
  },
  admin: () => {
    const n = document.querySelector("#ad-kpis");
    return !!n && guideVisible(n);
  },
  "admin-feedback": () => {
    const n = document.querySelector("#ad-feedback");
    return !!n && guideVisible(n) && !!n.querySelector(".fb-item, .empty, .adm-empty");
  },
};

/**
 * 当前页标识。
 * @param {string} [active] renderTopbar 传进来的页名（重看引导时没有）
 * @returns {string}
 */
function guidePageKey(active) {
  let file = "";
  try { file = (location.pathname.split("/").pop() || "").toLowerCase(); } catch { file = ""; }
  if (GUIDE_PAGES[file]) return GUIDE_PAGES[file];
  return String(active || file.replace(/\.html$/, ""));
}

/**
 * 这个元素现在**真的看得见**吗。
 *
 * 只量尺寸、不看 opacity：首页卡片有入场动画，opacity 从 0 起跳，
 * 按透明度判会把正在淡入的卡片误判成隐藏。
 * @param {Element|null} node
 * @returns {boolean}
 */
function guideVisible(node) {
  if (!node || !node.isConnected) return false;
  if (node.closest("[hidden]")) return false;
  let st = null;
  try { st = getComputedStyle(node); } catch { st = null; }
  if (st && (st.display === "none" || st.visibility === "hidden")) return false;
  const r = node.getBoundingClientRect();
  return r.width > 2 && r.height > 2;
}

/**
 * 把步骤解析成「页面上真实存在、且互不重复」的元素，缺目标的整步跳过。
 * @param {string} page 页面标识（见 GUIDE_PAGES）
 * @returns {{key:string,title:string,text:string,node:Element}[]}
 */
function resolveGuideSteps(page) {
  const own = GUIDE_ANCHORS[page] || {};
  const used = new Set();
  return guideSteps(page).map((s) => {
    const sels = [];
    (own[s.key] || []).forEach((x) => sels.push(x));
    if (s.sel) sels.push(s.sel);
    if (s.alt) sels.push(s.alt);
    const node = sels
      .map((sel) => { try { return document.querySelector(sel); } catch { return null; } })
      .find((n) => n && guideVisible(n) && !used.has(n));
    if (!node) return null;
    used.add(node);
    return { key: s.key, title: s.title, text: s.text, node };
  }).filter(Boolean);
}

/**
 * 首次引导的 DOM 与交互（聚光灯 + 气泡）。
 * @param {string} [active] 当前页标识；重看时省略，按路径识别
 * @returns {boolean} 是否真的画出来了（没目标返回 false，调用方据此决定要不要保留触发标记）
 */
function showGuide(active) {
  // 防重入：改完昵称会再调一次 renderTopbar，不挡住会在引导层上面再叠一层
  if (document.querySelector(".guide-pop")) return true;

  // 先把步骤解析成当前页真实存在、且互不重复的元素，缺的整步跳过
  const steps = resolveGuideSteps(guidePageKey(active));
  if (!steps.length) return false;

  const PAD = 6;    // 高亮框比目标大一圈
  const GAP = 12;   // 气泡与高亮框的间距
  let idx = 0;
  const lastFocus = document.activeElement;

  const mask = document.createElement("div");
  mask.className = "guide-mask";
  const spot = document.createElement("div");
  spot.className = "guide-spot";
  const pop = document.createElement("div");
  pop.className = "guide-pop";
  pop.setAttribute("role", "dialog");
  pop.setAttribute("aria-modal", "true");
  pop.setAttribute("aria-label", "新手引导");
  /* tabindex=-1：每一步把焦点收到气泡上，读屏才会念出新的标题与正文（见 render） */
  pop.tabIndex = -1;
  document.body.append(mask, spot, pop);

  /* 遮罩后面的内容设为 inert：键盘 Tab 不会跳到"看不见的"按钮上。
     （不支持 inert 的老浏览器只是少这层保护，引导本身仍可用。） */
  const behind = Array.from(document.body.children)
    .filter((n) => n !== mask && n !== spot && n !== pop);
  behind.forEach((n) => { try { /** @type {any} */ (n).inert = true; } catch { /* 忽略 */ } });

  /** 只量尺寸、摆位置（不在这里滚动，滚动会打断逐帧跟随）。 */
  function measure() {
    const r = steps[idx].node.getBoundingClientRect();

    spot.style.left = (r.left - PAD) + "px";
    spot.style.top = (r.top - PAD) + "px";
    spot.style.width = (r.width + PAD * 2) + "px";
    spot.style.height = (r.height + PAD * 2) + "px";

    // 先量气泡尺寸（此时不可见），再决定放上方还是下方
    pop.style.visibility = "hidden";
    const pw = pop.offsetWidth, ph = pop.offsetHeight;
    const M = 8;
    const vh = window.innerHeight;
    let top;
    if (r.bottom + PAD + GAP + ph <= vh - M) {
      top = r.bottom + PAD + GAP;                    // 下方放得下：优先下方
    } else if (r.top - PAD - GAP - ph >= M) {
      top = r.top - PAD - GAP - ph;                  // 下方不够、上方够
    } else {
      /* 上下都放不下（小屏 + 高卡片，320×568 上就是这种）：
         贴到空间更大的那一侧，宁可压住卡片下半截 —— 标题和图标必须留出来，
         否则聚光灯里的东西等于没看见。 */
      top = (vh - r.bottom) >= r.top ? vh - ph - M : M;
    }
    top = Math.min(Math.max(M, top), Math.max(M, vh - ph - M));
    let left = r.left + r.width / 2 - pw / 2;
    left = Math.min(Math.max(M, left), Math.max(M, window.innerWidth - pw - M));
    pop.style.left = left + "px";
    pop.style.top = top + "px";
    pop.style.visibility = "";
  }

  /** 目标不在视口内就先滚进来（长页面上的「账号」常常在屏幕外）。 */
  function reveal() {
    const r = steps[idx].node.getBoundingClientRect();
    if (r.top < 8 || r.bottom > window.innerHeight - 8) {
      try { steps[idx].node.scrollIntoView({ block: "center", inline: "nearest" }); }
      catch { /* 老浏览器不支持参数对象，忽略 */ }
    }
    measure();
  }

  function finish() {
    markGuideDone();
    /* 服务端也记一笔：换手机 / 清浏览器缓存后不会再把新手指引弹一遍。
       失败不影响关闭 —— 本机标记已经写了；soft401 避免 token 过期时
       因为一次「关引导」把用户踢回登录页。 */
    api("/auth/guide-seen", { method: "POST", soft401: true }).catch(() => { /* 忽略 */ });
    cancelAnimationFrame(followRaf);
    clearInterval(settleTimer);
    if (ro) { try { ro.disconnect(); } catch { /* 忽略 */ } }
    window.removeEventListener("resize", measure);
    window.removeEventListener("scroll", measure, true);
    document.removeEventListener("keydown", onKey);
    behind.forEach((n) => { try { /** @type {any} */ (n).inert = false; } catch { /* 忽略 */ } });
    mask.remove(); spot.remove(); pop.remove();
    // 关掉之后把焦点还给打开它的地方（重看入口是账号页的按钮）
    const back = /** @type {HTMLElement|null} */ (lastFocus);
    if (back && back.isConnected && typeof back.focus === "function") back.focus();
  }

  /** @param {KeyboardEvent} e */
  function onKey(e) {
    if (e.key === "Escape") { finish(); return; }
    if (e.key === "Tab") {
      // 焦点陷阱：Tab 只在气泡里的按钮之间转
      const f = Array.from(pop.querySelectorAll("button:not(:disabled)"))
        .filter((b) => /** @type {HTMLElement} */ (b).offsetParent !== null);
      if (!f.length) return;
      const first = /** @type {HTMLElement} */ (f[0]);
      const last = /** @type {HTMLElement} */ (f[f.length - 1]);
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      return;
    }
    if (e.key === "ArrowRight" || e.key === "Enter") { e.preventDefault(); next(); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); prev(); }
  }

  /* 引导弹在「刚登录的那一屏」，而这一屏的元素正在跑入场动画（rise-in），
     目标位置每帧都在变。只量一次的话，光圈会停在按钮"原来该在"的位置，
     看起来就是没框住。所以前 0.9 秒逐帧跟一遍，之后交给 resize / scroll。
     另外用 ResizeObserver 兜住「图片 / 列表晚一步撑开」的尺寸变化 ——
     位置没变、尺寸变了时 rAF 已经停了，只靠 resize / scroll 不会重排。 */
  let followRaf = 0;
  let ro = null;
  try { ro = new ResizeObserver(() => measure()); } catch { ro = null; }
  /* 首页的「今日卡 / 天气」比功能卡晚一步撑开，会把卡片整体推上去；
     那一刻既没有 resize、也没有 scroll，只有 DOM 变了。低频补量一次，
     比一直跑 rAF 便宜，又能保证光圈跟着元素走。 */
  const settleTimer = setInterval(measure, 200);
  function placeAndFollow() {
    cancelAnimationFrame(followRaf);
    const t0 = performance.now();
    (function tick() {
      measure();
      if (performance.now() - t0 < 900) followRaf = requestAnimationFrame(tick);
    })();
  }

  function next() { if (idx === steps.length - 1) finish(); else { idx++; render(); } }
  function prev() { if (idx > 0) { idx--; render(); } }

  function render() {
    const s = steps[idx];
    // 当前指到哪一类目标（排查 / 契约测试用，不参与样式）
    spot.dataset.step = s.key;
    pop.dataset.step = s.key;
    if (ro) { try { ro.disconnect(); ro.observe(s.node); } catch { /* 忽略 */ } }
    /* 读屏：每换一步，标题和正文都是新的。焦点留在「下一步」上的话，
       读屏只会念一句「下一步」，新内容得自己往回翻才听得到 ——
       所以每一步把焦点放到气泡本身（tabindex=-1），并把标题/正文挂成
       它的可访问名与描述。Enter / ← → 仍由 document 上的键盘处理接管。 */
    pop.setAttribute("aria-label", "新手引导 · " + s.title);
    pop.innerHTML =
      `<div class="guide-head">
         <span class="guide-count">${idx + 1} / ${steps.length}</span>
         <strong>${escapeHtml(s.title)}</strong>
         <button type="button" class="guide-x" aria-label="关闭引导">✕</button>
       </div>
       <p class="guide-text" id="guide-text">${escapeHtml(s.text)}</p>
       <div class="guide-foot">
         <button type="button" class="guide-skip">跳过</button>
         <span class="guide-dots" aria-hidden="true">${steps.map((_, i) =>
            `<i class="${i === idx ? "on" : ""}"></i>`).join("")}</span>
         <button type="button" class="guide-prev"${idx === 0 ? " disabled" : ""}>上一步</button>
         <button type="button" class="guide-next">${idx === steps.length - 1 ? "完成" : "下一步"}</button>
       </div>`;
    pop.setAttribute("aria-describedby", "guide-text");
    pop.querySelector(".guide-x").addEventListener("click", finish);
    pop.querySelector(".guide-skip").addEventListener("click", finish);
    pop.querySelector(".guide-prev").addEventListener("click", prev);
    pop.querySelector(".guide-next").addEventListener("click", next);
    // 顶部渐变进度条（样式在 .guide-pop:before）
    pop.style.setProperty("--p", Math.round(((idx + 1) / steps.length) * 100) + "%");
    reveal();
    placeAndFollow();
    /* 焦点落在气泡上（不是「下一步」）：读屏会把这一屏的标题和正文念出来，
       键盘用户按 Enter 仍能往下走（见 onKey）。 */
    try { pop.focus({ preventScroll: true }); } catch { /* 老浏览器 */ }
  }

  window.addEventListener("resize", measure);
  window.addEventListener("scroll", measure, true);
  document.addEventListener("keydown", onKey);
  render();
  return true;
}

/* 引导的延迟尝试队列：同一个页面可能被 renderTopbar 调用两次
   （账号页改昵称后会重刷顶栏），旧定时器必须先清掉。 */
let guideTimers = [];
function clearGuideTimers() {
  guideTimers.forEach((t) => clearTimeout(t));
  guideTimers = [];
}

/**
 * 该弹首次引导就弹。由 renderTopbar 在顶栏插入后调用。
 * @param {string} [active] 当前页标识
 * @returns {void}
 */
function maybeShowGuide(active) {
  if (!getToken()) return;                                  // 未登录不引导
  if (active === "login" || active === "scan") return;

  /* 「我的 → 新手引导 → 重新看一遍」是跳到首页带 `?guide=1` 过来的：
     这时无视「每个账号看过一次」和「刚登录那一屏」两条闸，直接播一遍。
     播之前先把参数从地址栏抹掉，刷新不会又弹。 */
  let replay = false;
  try {
    const sp = new URLSearchParams(location.search);
    if (sp.get("guide") === "1") {
      replay = true;
      sp.delete("guide");
      const qs = sp.toString();
      history.replaceState(null, "", location.pathname
        + (qs ? "?" + qs : "") + location.hash);
    }
  } catch (e) { replay = false; }

  if (!replay && guideDone()) return;                       // 这个账号已经看过

  // 只拦「刚登录 / 注册后的那一屏」。带 token 直开页面（书签 / 自动化测试 /
  // 从别处跳进来）不弹 —— 否则一层遮罩会把首次点击全挡住。
  // 重播是用户自己点的，不走这条闸。
  if (!replay) {
    let stamp = 0;
    try { stamp = Number(sessionStorage.getItem(FRESH_LOGIN_KEY) || 0); } catch { stamp = 0; }
    const age = Date.now() - stamp;
    if (!(stamp > 0 && age >= 0 && age < GUIDE_FRESH_MS)) return;
  }

  /* 目标可能比顶栏晚出现（地图、测评清单、列表都由接口或脚本渲染）。
     多试几次；全都指不到就把标记留着 —— 这一屏确实没东西可指
     （空白页 / 还在加载），下一页再走一遍，避免新用户错过。
     管理端尤其慢：`#ad-body` 要等 /api/admin/stats 回来才取消 hidden。
     只有 showGuide() 真的画出来才消费标记。 */
  clearGuideTimers();
  const page = guidePageKey(active);
  const ready = GUIDE_READY[page];
  const tries = ready ? GUIDE_READY_TRIES : GUIDE_TRIES;
  tries.forEach((delay, i) => {
    guideTimers.push(setTimeout(() => {
      if (document.querySelector(".guide-pop")) { clearGuideTimers(); return; }
      const last = i === tries.length - 1;
      if (ready && !ready()) { if (last) clearGuideTimers(); return; }
      if (!showGuide(active)) { if (last) clearGuideTimers(); return; }
      clearGuideTimers();
      try { sessionStorage.removeItem(FRESH_LOGIN_KEY); } catch { /* 忽略 */ }
    }, delay));
  });
}

/**
 * 探测可用的后端地址。
 *
 * 为什么要探测：本项目要求「换台电脑双击就能用」，但后端端口在冲突时
 * 会被启动脚本换掉（8000 -> 8001 ...）。与其让人手改配置，不如让前端
 * 自己试几个候选地址，第一个能用就用它。
 *
 * 候选顺序：
 *   1. 同源 /api —— 本项目默认就是后端托管前端（/app/xxx.html），同源必命中
 *   2. 本机常见端口 8000 / 8001 / 8002 ...（前后端分开跑的老方式）
 *   3. config.js 推导出来的地址（跟随当前 hostname，手机访问必需）
 *
 * 探测结果缓存在 _apiBaseResolved，只做一次。
 */
let _apiBaseResolved = null;
let _apiBaseProbing = null;
/** 探测到的后端自报信息（build / features），供页面显示后端构建号 */
let _apiInfo = null;

function getApiInfo() { return _apiInfo; }

async function _probeBase(candidate) {
  // 不能用根路径「/」来判断，因为前端静态服务器对 / 也返回 200，
  // 会把前端自己误认成后端。必须打一个只有后端才有的接口。
  // 这里用 /api/ping：公开端点，必定 200，且静态服务器上没有这个路径。
  // （不用 /api/auth/me：未登录返回 401，控制台会留下红色报错，容易被误认为出错。）
  const url = candidate.replace(/\/+$/, "") + "/ping";
  try {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 1200);
    // 必须带 cache: "no-store" 和时间戳破缓存。
    //
    // 为什么：这个请求的唯一职责就是**问后端「你是哪一版」**。
    // 如果它被浏览器 HTTP 缓存命中，拿到的就是**上次那个后端**的回答 ——
    // 于是页脚会一直显示更早的构建号，不管重开多少次都一样，
    // 因为缓存没失效，看起来就像文件没有更新成功。
    // 版本判断不能走缓存：不缓存优于返回可能错误的答案。
    const res = await fetch(url + "?t=" + Date.now(), {
      signal: ctl.signal,
      cache: "no-store",
    });
    clearTimeout(timer);
    if (!res.ok) return false;
    // 再校验一下响应体，避免别的服务恰好也返回 200
    const data = await res.json().catch(() => null);
    if (!(data && data.service === "campus-ai")) return false;
    // 记下后端自报的版本信息 —— 这是判断后端构建号的唯一可靠依据。
    // 未提供这些字段的后端，_apiInfo 里就是 undefined。
    _apiInfo = { build: data.build || "", features: data.features || [] };
    return true;
  } catch {
    return false;
  }
}

async function resolveApiBase() {
  if (_apiBaseResolved) return _apiBaseResolved;
  if (_apiBaseProbing) return _apiBaseProbing;

  _apiBaseProbing = (async () => {
    const host = (typeof window !== "undefined" && window.location && window.location.hostname) || "127.0.0.1";

    // 候选顺序很关键：
    //   0) 【同源 /api】最优先 —— 这是本项目**默认部署方式**（前端由后端托管在 /app 下）。
    //      页面 http://IP:8000/app/nav.html 的后端就是 http://IP:8000/api，
    //      同源同端口，不该再去猜端口。放在最前面 = 一次命中、零探测延迟。
    //      没有这一项时会挨个试 8000~8005，每个最多等 1200ms；
    //      首页的天气是「页面加载即请求」，一旦探测排在后面就会迟迟拿不到数据，
    //      表现为「暂时拿不到天气」，而后端实际正常运行。
    //   1) 再试「跟当前页面同主机」的默认端口 —— 兼容前后端分开跑（前端 5500）的老方式，
    //      手机访问时会优先命中电脑的局域网地址（不能用 localhost，那是手机自己）。
    //   2) 最后试 config.js 推导出的地址（启动脚本可能已注入实际端口）。
    const candidates = [];

    // 0) 同源（仅 http/https 页面有 origin；file:// 打开时 origin 为 "null"，跳过）
    try {
      const origin = (typeof window !== "undefined" && window.location && window.location.origin) || "";
      if (origin && /^https?:/i.test(origin)) candidates.push(origin + "/api");
    } catch { /* 忽略 */ }

    // 端口候选用**稀疏采样**，不是从 8000 挨个数到 8020。
    //
    // 为什么：启动脚本在 8000 被占用时会一直 +1 试到 8020（见 start-windows.bat
    // 的 :portcheck）。所以真实端口完全可能落在 8006~8020 区间 —— 只列到
    // 8005，一旦真落到 8009，所有候选全部落空，页面就永远连不上后端。
    // 但也不能真的列 21 个：_probeBase 每个最多等 1200ms，
    // 21 个全失败最坏要 25 秒，用户会以为页面卡死了。
    // 折中：前 6 个密集（最常见的端口都在这里，通常第一个就命中），
    // 后面按 10,20 稀疏兜底，最坏 8 个 ≈ 10 秒，且同源那次命中时只花 0 秒。
    for (const p of [8000, 8001, 8002, 8003, 8004, 8005, 8010, 8020]) {
      candidates.push(`http://${host}:${p}/api`);
    }
    candidates.push(CONFIG.API_BASE);

    const seen = new Set();
    for (const c of candidates) {
      const norm = String(c).replace(/\/+$/, "");
      if (seen.has(norm)) continue;
      seen.add(norm);
      if (await _probeBase(norm)) {
        _apiBaseResolved = norm;
        CONFIG.API_BASE = norm;
        return norm;
      }
    }

    // 全都失败：保留原值，让后续请求报出明确错误
    _apiBaseResolved = CONFIG.API_BASE;
    return _apiBaseResolved;
  })();

  return _apiBaseProbing;
}

/**
 * 统一接口调用：自动带 token，返回 JSON；网络失败抛出便于页面兜底。
 * 后端返回的 detail 已在服务端转为中文，这里只做兜底保证不会漏出英文。
 * @param {string} path 相对 CONFIG.API_BASE 的路径
 * @param {{method?: string, headers?: Record<string,string>, body?: any,
 *          soft401?: boolean}} [opts]
 *   `soft401`：登录失效时**不要**直接跳登录页，而是抛出带 `.status/.reason`
 *   的错误，由页面自己呈现结果（数据大屏要说明「账号已注销」而不是白屏跳走）。
 * @returns {Promise<any>}
 */
async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  const token = getToken();
  if (token) {
    // 两个头都发，不只发 Authorization。
    //
    // 公网部署后，托管平台的网关会**改写 / 注入 Authorization 头**：后端拿到的
    // 永远不是发的那个值，于是所有需要登录的接口一律 401，前端只能弹
    // 「登录状态已过期」并跳回登录页 —— 重新登录也还是一样，永远进不去。
    // 加一个网关不会碰的自定义头就绕开了（后端优先读它，见 routers/auth.py）。
    //
    // Authorization 仍然保留：本机 / 局域网直连后端时它一直是好用的，
    // 而且它是标准形态，别的客户端（curl / 小程序 / 第三方集成）也认。
    headers["X-Campus-Token"] = token;
    headers["Authorization"] = "Bearer " + token;
  }
  if (opts.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";

  const base = await resolveApiBase();
  const method = opts.method || "GET";
  /* 请求体的**文本形态**只算一次：fetch 用它，离线队列也存它。
     若在这里各算一遍，队列重放时可能因为对象被改过而发出不同的内容。 */
  const bodyText = opts.body
    ? (typeof opts.body === "string" ? opts.body : JSON.stringify(opts.body))
    : undefined;

  // GET 是「读数据」，幂等，可以放心自动重试一次 ——
  // 校门口 / 教学楼里信号抖一下，第一次 fetch 直接抛错是常事，
  // 手动重来很烦。POST/PUT/DELETE 会改数据，绝不自动重试（可能重复下单）。
  const maxAttempts = method === "GET" ? 2 : 1;

  let res;
  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    try {
      res = await fetch(base + path, {
        method,
        headers,
        // 所有接口响应都不许进浏览器缓存：这些数据全是
        //   按用户、按当下算的（课表、待办、失物列表），一旦被缓存命中，
        //   用户会看到「刚保存的没生效 / 刚删的还在」，刷新也不管用 ——
        //   与「/api/ping 被缓存导致构建号不更新」是同一类问题。
        //   这些请求本来就是几百毫秒的本地调用，不缓存没有性能代价。
        cache: "no-store",
        body: bodyText,
      });
      break;   // 成功拿到响应（不管状态码），跳出重试
    } catch (err) {
      // 网络层失败（后端没起 / 断网 / 抖动）：GET 再试一次，最后一次才抛出
      if (attempt < maxAttempts) {
        await new Promise(r => setTimeout(r, 600));   // 稍等再试，别立刻猛打
        continue;
      }
      // 离线写队列：只接**待办**的写操作（新建 / 勾选 / 改期 / 删除）。
      //   登录、反馈、失物不入队：它们需要即时反馈，排队重放会造成
      //   「以为没发出去，过一会儿又发出去了」这种更难解释的状态。
      if (method !== "GET" && /^\/todo(\/|$)/.test(path)
          && typeof oqEnqueue === "function") {
        try {
          await oqEnqueue({ path, method, body: bodyText });
          toast("网络不稳定，这次修改已排队，联网后自动保存", "info");
          return { queued: true, offline: true };
        } catch (_) { /* 队列也写不进去（隐私模式）→ 照常报错 */ }
      }
      // 断网读：白名单里的 GET 用上一次成功的结果顶上。
      //   只在两次都失败之后才走这里 —— 有网时永远读实时数据。
      if (method === "GET" && orCacheable(path) && typeof orGet === "function") {
        const hit = await orGet(path);
        if (hit) {
          const now = Date.now();
          if (now - _orToastAt > 60000) {
            _orToastAt = now;
            toast(`当前离线，显示 ${hit.time} 缓存的数据`, "info");
          }
          try { return JSON.parse(hit.text); } catch (_) { /* 坏数据：按断网报错 */ }
        }
      }
      throw new Error("连不上服务器：如果刚启动，等几秒再试；一直这样就把页面刷新一次");
    }
  }

  const data = await res.json().catch(() => ({}));

  // 只有「带着 token 却被拒绝」才是登录过期。
  // 登录接口本身也会返回 401（密码错误），那种情况必须把后端的中文原因透出来，
  // 否则用户会看到「登录已过期」这种莫名其妙的提示。
  if (res.status === 401 && token) {
    // 后端用响应头 X-Auth-Reason: account_deleted 区分两种 401：
    //     · 账号被注销 -> 数据已删干净，重新注册即可（反复重登没有意义）
    //     · token 过期 -> 重新登录就能接上
    //   一律提示「登录状态已过期」时，注销后再打开页面会以为系统坏了；
    //   数据大屏更是只看到一句「取数失败」，不知道账号已经不存在。
    const detail = String((data && data.detail) || "");
    const deleted = res.headers.get("X-Auth-Reason") === "account_deleted" ||
                    /注销|已被删除|不存在/.test(detail);
    const reason = deleted ? "deleted" : "expired";

    // 只有当「被拒的就是当前这枚 token」时才清登录态。
    //   改密码会让旧 token 立刻失效（后端的 token_version 机制），同一个浏览器
    //   另一个标签页还在用旧 token 轮询；它收到 401 时会把**刚换上的新 token**
    //   一起清掉，用户表现为「改完密码又被踢回登录页」。
    if (getToken() !== token) {
      const stale = new Error("登录状态已更新，这次请求作废");
      /** @type {any} */ (stale).status = 401;
      /** @type {any} */ (stale).stale = true;
      throw stale;
    }
    clearToken();
    try {
      sessionStorage.setItem("login_msg", deleted
        ? "账号已注销，该账号的数据已全部删除"
        : (detail || "登录状态已过期，请重新登录"));
      sessionStorage.setItem("login_kind", reason);
    } catch { /* 隐私模式写不进去，登录页退回默认文案 */ }
    // 注销后不回跳：那一页的数据已经不存在了，回去只会又被打出来
    if (!deleted) rememberReturnPath();   // 登录成功后自动回到刚才这一页

    // soft401：页面自己有能力呈现结果（数据大屏），不要直接跳走
    if (opts.soft401) {
      const err = new Error(deleted ? "账号已注销" : "登录状态已失效，请重新登录");
      /** @type {any} */ (err).status = 401;
      /** @type {any} */ (err).reason = reason;
      throw err;
    }
    location.href = "login.html";
    throw new Error(deleted ? "账号已注销" : "登录状态已失效，请重新登录");
  }

  if (!res.ok) {
    throw new Error(toChineseError(data, res.status));
  }
  // 读缓存：成功就顺手存一份，断网时顶上。不 await —— 写缓存不能拖慢请求。
  if (method === "GET" && orCacheable(path) && typeof orPut === "function") {
    try { orPut(path, JSON.stringify(data)); } catch (_) { /* 忽略 */ }
  }
  /* 需要总数的调用方（公告板分页）自己读响应头。
     不把 body 改成 `{items,total}`：那会牵动所有调用方，
     连离线缓存里存过的旧形状也要跟着迁移，为一个页码不值。 */
  if (opts.meta) return { data, total: Number(res.headers.get("X-Total-Count") || 0) };
  return data;
}

/**
 * 流式接口：按 SSE 一行行读，边读边回调。
 *
 * 与 `api()` 的分工：`api()` 等整包 JSON，适合几十毫秒的读；计划生成要 20~40 秒，
 * 中间必须能显示「Agent 在干什么」，所以单独一个读流的入口。
 *
 * 三种响应都要能处理：
 *   ① `text/event-stream`（正常）；
 *   ② 普通 JSON（后端或中间代理不支持流式）→ 当一次性结果返回，功能不降级；
 *   ③ 非 2xx（429 限流、401 过期）→ 走和 `api()` 一样的中文提示。
 *
 * @param {string} path
 * @param {{body?: any, onEvent?: (ev: {event: string, data: any}) => void,
 *          signal?: AbortSignal}} opts
 * @returns {Promise<any>} 最终 `plan` 事件里的 payload
 */
async function apiStream(path, opts = {}) {
  const headers = { "Content-Type": "application/json" };
  const token = getToken();
  if (token) {
    // 和 api() 保持一致：两个头都发（网关会改写 Authorization）
    headers["X-Campus-Token"] = token;
    headers["Authorization"] = "Bearer " + token;
  }
  const base = await resolveApiBase();

  let res;
  try {
    res = await fetch(base + path, {
      method: "POST",
      headers,
      cache: "no-store",
      body: JSON.stringify(opts.body || {}),
      signal: opts.signal,
    });
  } catch (err) {
    if (err && err.name === "AbortError") throw err;
    throw new Error("无法连接服务器，请确认后端已启动（看后台那个黑色窗口）");
  }

  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    if (res.status === 401 && token) {
      // 只清「被拒的就是当前这枚 token」的情况，不要清掉另一个标签页刚换上的新 token
      if (getToken() === token) {
        clearToken();
        try { sessionStorage.setItem("login_msg", "登录状态已过期，请重新登录"); } catch { /* 忽略 */ }
        location.href = "login.html";
      }
      throw new Error("登录状态已失效，请重新登录");
    }
    throw new Error(toChineseError(data, res.status));
  }

  const ctype = String(res.headers.get("content-type") || "");
  if (!ctype.includes("text/event-stream") || !res.body) {
    // ② 没拿到流：按 JSON 处理，调用方不用为「后端版本不同」写两套逻辑
    const data = await res.json().catch(() => ({}));
    if (opts.onEvent) opts.onEvent({ event: "plan", data });
    return data;
  }

  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  /** @type {any} */
  let final = null;
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let cut;
    while ((cut = buf.indexOf("\n\n")) >= 0) {
      const raw = buf.slice(0, cut);
      buf = buf.slice(cut + 2);
      let ev = "message";
      let payloadText = "";
      for (const line of raw.split("\n")) {
        if (line.startsWith("event:")) ev = line.slice(6).trim();
        // 只取 data: 开头的行；`: ping` 心跳没有冒号后的内容，自然被跳过
        else if (line.startsWith("data:")) payloadText += line.slice(5).trim();
      }
      if (!payloadText) continue;
      let payload;
      try { payload = JSON.parse(payloadText); } catch { continue; }
      if (ev === "error") throw new Error(payload.message || "这次没生成出来");
      if (ev === "plan") final = payload;
      if (opts.onEvent) opts.onEvent({ event: ev, data: payload });
    }
  }
  if (!final) throw new Error("连接中途断了，没收到完整结果");
  return final;
}

/**
 * 把任意错误响应整理成中文提示。
 * 覆盖三种情况：字符串 detail、FastAPI 校验错误的数组 detail、以及完全没 detail。
 * @param {any} data
 * @param {number} status
 * @returns {string}
 */
function toChineseError(data, status) {
  const detail = data && data.detail;
  if (typeof detail === "string" && detail.trim()) return detail;

  // FastAPI 默认的 422 是数组结构，兜底翻译一遍（正常情况下后端已转好）
  if (Array.isArray(detail) && detail.length) {
    const first = detail[0] || {};
    const loc = (first.loc || []).filter((p) => !["body", "query", "path"].includes(p));
    const field = loc.length ? loc[loc.length - 1] : "内容";
    const NAMES = { username: "用户名", password: "密码", nickname: "昵称", name: "课程名称" };
    return `${NAMES[field] || field}填写有误，请检查后重试`;
  }

  const BY_STATUS = {
    400: "请求有误，请检查填写的内容",
    401: "登录状态已失效，请重新登录",
    403: "没有权限执行该操作",
    404: "请求的资源不存在",
    422: "提交的内容不符合要求，请检查后重试",
    429: "操作过于频繁，请稍后再试",
    500: "服务器开小差了，请稍后重试",
    502: "服务暂时不可用，请稍后重试",
    // 503 / 504 单独给一句人话：线上网关约 60 秒就断连，
    //   AI 规划跑太久时表现为「操作失败」，看不出是「太慢了」。
    //   504 那句还要告诉用户「再点一次通常会快很多」—— 因为第二次往往命中缓存/短路径，
    //   同一句请求第一次 63 秒超时、第二次 22 秒就成功了。
    503: "服务器正忙，等几秒再点一次",
    504: "这次算得太久，服务器先断开了 —— 再点一次通常会快很多",
  };
  return BY_STATUS[status] || "操作失败，请稍后重试";
}

/**
 * 需要登录的页面调用：未登录跳登录页。
 * @returns {boolean}
 */
function requireAuth() {
  if (!getToken()) { location.href = "login.html"; return false; }
  return true;
}

/**
 * 记下「当前这一页」，供登录成功后自动回跳。
 *
 * 为什么用 sessionStorage 而不是 URL 参数：URL 参数会在用户刷新、收藏、
 * 分享时被带出去，而且登录页自己已经用 `?t=` 传扫码票据了，再塞回跳
 * 路径会互相打架。sessionStorage 只活在当前标签页，登录回来就清掉，
 * 语义干净。
 *
 * 只记「可安全回跳」的页面：登录页自己、扫码确认页不能记（否则登录
 *    成功又跳回登录页，死循环）。地址里带 `?to=` 的地图/课程跳转也照记，
 *    因为那正是「从哪来就回哪去」要保留的上下文。
 */
function rememberReturnPath() {
  try {
    const page = (location.pathname.split("/").pop() || "index.html").toLowerCase();
    if (page === "login.html" || page === "scan-confirm.html") return;
    // 只存「路径 + 查询串」，不存域名/协议（同源内跳转，够用且不会泄出去）
    sessionStorage.setItem("login_return", location.pathname + location.search);
  } catch { /* 隐私模式写不进就放弃回跳，不影响主流程 */ }
}

/**
 * 取出并清掉回跳路径。登录成功后调用，返回要跳的目标（无则空串）。
 * @returns {string}
 */
function consumeReturnPath() {
  try {
    const p = sessionStorage.getItem("login_return") || "";
    sessionStorage.removeItem("login_return");
    return p;
  } catch { return ""; }
}

/**
 * 每个页面在加载最早期就调用：只要没登录，立刻跳登录页。
 * 为什么不用 requireAuth()：requireAuth 由各页面脚本自己调用，一旦某个页面
 * 忘了写就漏出去了（也挡不住用户直接在地址栏敲 URL）。这里由 common.js
 * 在脚本加载时就执行一次，属于「堵在门口」，任何页面都躲不过。
 * 登录页自己会调用 allowGuest() 放行，否则会无限跳转。
 */
(function guardGate() {
  const page = (location.pathname.split("/").pop() || "index.html").toLowerCase();
  if (page === "login.html") return;                 // 登录页放行
  // 扫码确认页也放行：这一页**必须**能在未登录时打开 ——
  // 它自己会判断登录态并引导去登录。如果在这里就把它重定向到登录页，
  // 页面里那句「请先登录」的提示永远显示不出来，用户只会一脸茫然
  // 地被弹到登录页，也丢掉了 URL 里的票据参数（登录回来就接不上了）。
  if (page === "scan-confirm.html") return;
  // 找回密码页也一样：忘了密码的人**必然是未登录**的。
  //   不放行的话，点「忘记密码」会先被弹回登录页 —— 这一页永远打不开。
  if (page === "forgot.html") return;
  if (window.__ALLOW_GUEST__) return;                // 显式放行的页面
  if (!localStorage.getItem("token")) {
    sessionStorage.setItem("login_msg", "请先登录后再使用");
    rememberReturnPath();                            // 登录后自动回到本页
    location.replace("login.html");
  }
})();

/**
 * 取昵称的首字符，用作窄屏顶栏上的圆形头像。
 *
 * 说明：≤361px 的窄机放不下第 6 个文字胶囊（差 6px），
 * 所以「我的」在那一档退化成 30px 的圆形首字母头像。没有昵称时退回用户名，
 * 都取不到就给个问号，保证圆里永远有东西、不会是个空圈。
 *
 * @param {{nickname?: string, username?: string}} user
 * @returns {string}
 */
function initialOf(user) {
  const raw = (user && (user.nickname || user.username)) || "";
  const ch = raw.trim().charAt(0);
  return ch ? ch.toUpperCase() : "?";
}

/**
 * 注入顶部导航（带登录态）。
 *
 * ## 顶栏只放一个「学业规划」入口，直达时间表页（planner.html）
 *
 * 时间表 / 日程提醒 / 学业规划是**同一件事的三个视图**：
 *   · 平铺成三项会让人以为是三个并列的功能模块，还把「情绪陪伴 / 地图导航」
 *     挤到边上；
 *   · 做成悬停下拉则多一次交互，手机窄屏下菜单还会被摊平。
 * 三者里时间表最高频，所以顶栏一项直达；另外两个入口放在页面内的胶囊条
 * （各页的 .subnav-row），从时间表页即可切换，功能不受影响。
 *
 * `active` 取值全部继续接受：timetable / reminder / plan / planner 都会
 *    点亮同一个「学业规划」项 —— 它们在用户眼里本就是同一块功能。
 *    `planner` 是历史别名，等价于 timetable。
 *
 * @param {"home"|"timetable"|"reminder"|"plan"|"planner"|"emotion"|"map"} active
 * @returns {void}
 */
/* 管理端页面的文件名单。
 *
 * 这里必须是**完整名单**，不能再用正则逐个枚举。
 *    不能用 `admin(?:-home|-feedback|-lostfound)?\.html` 这类正则枚举：
 *    admin-data.html 不在名单里，数据页会被认成**用户页** ——
 *    顶栏换成用户那四项（主页 / 学业规划 / 地图导航 / 情绪陪伴），
 *    「← 返回主页」也指向用户欢迎页。
 *    `tools/test_admin_api.py` 会拿磁盘上真实的 admin*.html 和这份名单对账，
 *    以后新增或改名管理页，漏改这里会直接红。
 */
const ADMIN_PAGES = ["admin.html", "admin-home.html", "admin-data.html",
                     "admin-feedback.html", "admin-lostfound.html"];

/** 当前地址是不是管理端页面（只看文件名，不管查询串）。 */
function isAdminPagePath(path) {
  const name = String(path || "").split("/").pop().toLowerCase();
  return ADMIN_PAGES.includes(name);
}

function renderTopbar(active) {
  const user = getUser();
  // 记下"当前在哪个视角"：管理页记 admin，其它页面记 user。
  //   个人页那张「切换视图」卡片靠它决定写"进入用户视图"还是"进入管理员视图" ——
  //   URL 上看不出来人是从哪边点进来的（account.html 两边是同一个地址）。
  const isAdminPage = isAdminPagePath(location.pathname);
  try {
    const path = location.pathname;
    if (isAdminPage) {
      localStorage.setItem("adminView", "admin");
    } else if (!/(?:^|\/)(?:account|login)\.html$/.test(path)) {
      // 个人页（account.html）**自己不写**这个标记：它两边共用同一个地址，
      //   写一次就会把"从管理视角点进来"这件事抹掉，卡片永远翻不回去（出现过）。
      localStorage.setItem("adminView", "user");
    }
  } catch { /* 隐私模式写不了 localStorage，卡片会退回默认（admin），不影响功能 */ }
  // 课表 / 日程提醒 / 学业规划 三个子页共用顶栏这一个入口
  const PLANNER_KEYS = ["timetable", "reminder", "plan", "planner"];
  const plannerOn = PLANNER_KEYS.includes(active);
  const isAdmin = !!(user && user.is_admin);

  /* 当前**视角**由 `adminView` 决定，管理端与用户视图各一套顶栏。
   *   该值在上面刚写过，因此这里读到的是「这一页属于哪一边」：
   *     · 管理页 -> admin
   *     · 其它页 -> user（管理员点「进入用户视图」后逛的每一页都落在这里）
   *   同一个管理员在两个视角里看到两套顶栏：
   *     管理视角：主页 / 数据 / 反馈 / 失物招领（主页 -> admin-home.html）
   *     用户视角：主页 / 学业规划 / 地图导航 / 情绪陪伴（主页 -> index.html?view=user）
   *   不能只按 is_admin 判断：那样管理员在用户视图里点「主页」会被送回后台。
   */
  let viewMode = "admin";
  try { viewMode = localStorage.getItem("adminView") || "admin"; } catch { /* 隐私模式：按管理视角 */ }
  /* `&& !isAdminPage`：管理页永远走管理视角，哪怕 localStorage 里还留着
     user（隐私模式写不进去、或标签页还开着改名前的旧状态）。页面身份优先于标记。 */
  const inUserView = isAdmin && viewMode === "user" && !isAdminPage;
  const showAdminNav = isAdmin && !inUserView;
  const homeHref = inUserView ? "index.html?view=user" : "index.html";

  /* 管理员的顶栏只有管理自己的几页，不出现用户的入口。
   *
   *   原文：「管理员顶栏有反馈，数据」「这些管理员不需要，这些是给用户看的」
   *   ——「主页 / 学业规划 / 地图导航 / 情绪陪伴」是**用户**的四个入口。
   *   管理员的入口：主页 / 数据 / 反馈 / 失物招领（起）。
   *
   *   用户顶栏仍然是 4 项（红线：不加第 5 个）—— 这里只是按身份**二选一**，
   *      不是往用户那一排里塞东西。管理员的项数不受那条红线约束：
   *      后台的页面本来就该在这里找得到，藏起来反而只能靠记地址。
   */
  /* 当前所在的那一项要能被读屏念出来。
     只给 `.active` 视觉类名时，明眼人看得出「这页高亮」，
     读屏用户听到的四个链接完全一样，无法判断自己在哪一页。 */
  const at = (on) => (on ? ' aria-current="page"' : "");

  const NAV_USER = `
      <a href="${homeHref}" class="${active === 'home' ? 'active' : ''}"${at(active === 'home')}>主页</a>
      <a href="planner.html" class="${plannerOn ? 'active' : ''}"${at(plannerOn)}>学业规划</a>
      <a href="nav.html" class="${active === 'map' ? 'active' : ''}"${at(active === 'map')}>地图导航</a>
      <a href="emotion-trend.html" class="${active === 'emotion' ? 'active' : ''}"${at(active === 'emotion')}>情绪陪伴</a>`;
  // 管理员也有自己的**主页**，第一项就是它 —— 进后台先看一眼全站怎么样，
  //   再从主页进四个具体页面。
  //     主页 -> admin-home.html （概览 + 入口）
  //     数据 -> admin-data.html （ECharts 大屏）
  //     反馈 -> admin-feedback.html （收到的反馈 + 回复）
  //     失物招领 -> admin-lostfound.html （公告板审核）
  //   「反馈」不是 feedback.html、「失物招领」不是 lostfound.html ——
  //      那两个是**用户**侧的页子，管理员点进去只能看到自己的视角。
  //   不做账号管理：管理员只看全站、回学生的问题，逐个操作账号属于越权。
  const NAV_ADMIN = `
      <a href="admin-home.html" class="${active === 'admin-home' ? 'active' : ''}"${at(active === 'admin-home')}>主页</a>
      <a href="admin-data.html" class="${active === 'admin' ? 'active' : ''}"${at(active === 'admin')}>数据看板</a>
      <a href="admin-feedback.html" class="${active === 'feedback' ? 'active' : ''}"${at(active === 'feedback')}>用户反馈</a>
      <a href="admin-lostfound.html" class="${active === 'lostfound' ? 'active' : ''}"${at(active === 'lostfound')}>失物招领</a>`;

  const bar = document.createElement("div");
  bar.className = "topbar";
  bar.innerHTML = `
    <div class="logo"><span class="logo-mark">${logoMark(28)}</span>${brandName()}</div>
    <nav aria-label="${showAdminNav ? '管理导航' : '主导航'}">
      ${showAdminNav ? NAV_ADMIN : NAV_USER}
      ${themeSwitchHtml()}
      ${user ? `<a class="user" href="account.html" title="账号设置">
                  <span class="u-avatar" aria-hidden="true">${escapeHtml(initialOf(user))}</span>
                  <span class="u-short">${icon("user", 14)} 我的</span>
                  <span class="u-name">${icon("user", 15)} ${escapeHtml(user.nickname || user.username)}</span>
                  <span class="sr-only">（账号设置）</span>
                </a>
                <a href="#" id="logout">退出</a>`
              : `<a href="login.html">登录</a>`}
    </nav>`;

  // 必须幂等：先删掉**已存在的**顶栏再插入新的。
  //
  // 注意点（可见）：账号设置页改完昵称后，顶栏变成了**两条** ——
  // 上面一条是旧昵称、下面一条是新昵称，像页面被复制了一份。
  //
  // 原因：改昵称成功后 account.js 会再调一次 `renderTopbar("account")`
  // 刷新显示名；本函数若无条件 `document.body.prepend(bar)`，新旧两条会并存。
  // 刷新显示名本身正确，问题在插入前没有清掉已有节点。
  //
  // 所有现存的顶栏都带 .topbar 类，一并移除即可 ——
  // 用 querySelectorAll 而不是 querySelector，是为了把多余顶栏
  // （比如已经叠了两条的页面）一次清干净，而不是每刷新一次只去掉一条。
  document.querySelectorAll("body > .topbar").forEach(el => el.remove());
  document.querySelectorAll("body > .skip-link").forEach(el => el.remove());

  document.body.prepend(bar);

  /* 顶栏「滚动浮起」。
     只切换一个 class，class 里只有 box-shadow —— **绝不改高度**。
        --topbar-h 按顶栏实际高度测得，改动后课表表头会钻进顶栏底下
        （tools/test_timetable_freeze.mjs 会直接报错）。
     监听只绑一次：改昵称会再调 renderTopbar，重复绑会越滚越多。 */
  const syncBarLift = () => bar.classList.toggle("is-scrolled", window.scrollY > 8);
  syncBarLift();
  if (!window.__campusBarLift) {
    window.__campusBarLift = true;
    window.addEventListener("scroll", () => {
      const b = document.querySelector("body > .topbar");
      if (b) b.classList.toggle("is-scrolled", window.scrollY > 8);
    }, { passive: true });
  }

  // 跳转链接必须是 body 里**第一个可聚焦元素**，所以要在顶栏 prepend **之后**再 prepend
  // （prepend 是往前插，后插的更靠前）。纯键盘用户按一次 Tab 就能跳过整条顶栏。
  const skip = document.createElement("a");
  skip.className = "skip-link";
  skip.href = "#main";
  skip.textContent = "跳到主要内容";
  document.body.prepend(skip);

  /* 光有 `href="#main"` 不够：`<main>` 本身不可聚焦，浏览器只把「顺序焦点起点」
     挪过去（Chrome / Firefox 会，老 Safari 不一定），`activeElement` 仍停在 body ——
     读屏用户听不到任何"已经到了正文"的确认。给它 `tabindex="-1"` 再显式聚焦，
     三种浏览器行为才一致（GOV.UK 的 skip link 就是这么做的）。
     焦点落到整块 main 上时不要画焦点圈：那不是可操作控件，
        画一个绕全页的框只会让人以为页面坏了（样式见 `#main:focus`）。 */
  const mainEl = document.getElementById("main");
  if (mainEl && !mainEl.hasAttribute("tabindex")) mainEl.setAttribute("tabindex", "-1");
  skip.addEventListener("click", (e) => {
    if (!mainEl) return;
    e.preventDefault();
    mainEl.focus({ preventScroll: true });
    mainEl.scrollIntoView({ block: "start" });
    if (location.hash !== "#main") history.replaceState(null, "", "#main");
  });

  const lo = /** @type {HTMLAnchorElement|null} */ (bar.querySelector("#logout"));
  if (lo) lo.onclick = (e) => { e.preventDefault(); clearToken(); location.href = "login.html"; };

  // 顶栏插好了才能给主题开关接线（它是顶栏的一部分）
  mountThemeSwitch();

  // 首次引导要指着顶栏里的真实元素，所以放在顶栏之后
  maybeShowGuide(active);

  // 每个页面顶部都补一个「← 返回主页」（幂等，重复调用不会叠出两个）
  injectBackHome();
  injectCampusDeco();

  // 小Y 挂在每一页上（管理员页不给：那里是审内容，不指路）
  // 学业规划页例外：这一页本身就是「和小Y聊聊」的整屏对话，再挂一个悬浮球
  //   就是同一个助手两个入口；手机上它还会压住对话内容与输入区。
  const isPlanPage = /\/plan\.html$/.test(location.pathname);
  if (!showAdminNav && !isPlanPage) mountYAssistant();
}

/* ==================================================================
   小Y 的挂载：每一页都有，但只有地图页能画线
   ------------------------------------------------------------------
   这段结构由公共脚本注入：学生问「现在去食堂来得及吗」时，
   往往正站在学业规划或情绪页上；写在 nav.html 里则只有地图页能叫出小Y。
   一处维护，所有页面同一份。

   没有地图的页面由 y-chat.js 自己判（hasMap）：路线类问题会转成
   「去地图上问这句」的按钮，带上原话跳过去，不装作查过。
   ================================================================== */

/* common.js 自己的 ?v= 在文件开头（COMMON_VER）：动态插进来的 y-chat.js
   要跟它同一个版本号，否则 bump_build 只改 HTML 里的标签，这里会一直读到已有缓存。 */
function loadYChat() {
  if (document.querySelector('script[src*="y-chat.js"]')) return;
  const s = document.createElement("script");
  s.src = "js/y-chat.js" + (COMMON_VER ? "?v=" + encodeURIComponent(COMMON_VER) : "");
  document.head.appendChild(s);
}

/**
 * 把悬浮球与对话面板插进页面（幂等：已存在就不重复插）。
 * @returns {void}
 */
function mountYAssistant() {
  if (document.getElementById("y-panel")) { loadYChat(); return; }

  const wrap = document.createElement("div");
  wrap.className = "y-fab-wrap";
  wrap.innerHTML = `
    <div class="y-fab-hello" id="y-fab-hello" hidden>要去哪儿？我带路</div>
    <button class="y-fab" id="y-fab" type="button"
            aria-expanded="false" aria-controls="y-panel" aria-label="打开小Y对话">
      <span class="y-fab-in">
        <span class="y-halo" aria-hidden="true"></span>
        <svg class="y-ring" viewBox="0 0 64 64" aria-hidden="true">
          <defs>
            <linearGradient id="yRing" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0%" stop-color="var(--y-r1)" />
              <stop offset="52%" stop-color="var(--y-r2)" />
              <stop offset="100%" stop-color="var(--y-r3)" />
            </linearGradient>
          </defs>
          <circle cx="32" cy="32" r="30" fill="none" stroke="url(#yRing)" stroke-width="4" />
        </svg>
        <span class="y-ball" aria-hidden="true">
          <svg width="24" height="24" viewBox="0 0 100 100">
            <circle cx="36" cy="46" r="5.4" fill="#fff" />
            <circle cx="64" cy="46" r="5.4" fill="#fff" />
            <path d="M38 61q12 9 24 0" stroke="#fff" stroke-width="5.5"
                  stroke-linecap="round" fill="none" />
          </svg>
        </span>
        <i class="y-dot" aria-hidden="true"></i>
      </span>
    </button>`;

  const panel = document.createElement("section");
  panel.className = "y-panel";
  panel.id = "y-panel";
  panel.hidden = true;
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-modal", "false");
  panel.setAttribute("aria-labelledby", "y-title");
  panel.innerHTML = `
    <header class="y-head">
      <span class="y-head-ava" aria-hidden="true">
        <svg width="20" height="20" viewBox="0 0 100 100">
          <circle cx="36" cy="46" r="5.6" fill="#fff" />
          <circle cx="64" cy="46" r="5.6" fill="#fff" />
          <path d="M38 61q12 9 24 0" stroke="#fff" stroke-width="5.5"
                stroke-linecap="round" fill="none" />
        </svg>
      </span>
      <span class="y-head-txt"><b id="y-title">小Y同学</b><i>只认路，但认得准</i></span>
      <span class="y-badge" id="y-badge" hidden></span>
      <!-- 收成小窗之后状态条也藏起来了：正在念的时候得留一个能停的地方，
           否则要先展开再停 —— 边走边听的人腾不出手。只在「小窗 + 正在说」时出现。 -->
      <button class="y-stop-speak" id="y-stop-speak" type="button" aria-label="停止朗读">
        <svg width="13" height="13" viewBox="0 0 24 24" aria-hidden="true">
          <rect x="7" y="7" width="10" height="10" rx="2" fill="currentColor" />
        </svg>
      </button>
      <button class="y-min" id="y-min" type="button" aria-expanded="true"
              aria-label="收起面板看地图">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <path d="M6 15l6-6 6 6" stroke="currentColor" stroke-width="2"
                stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      </button>
      <button class="y-close" id="y-close" type="button" aria-label="收起对话">×</button>
    </header>
    <div class="y-body" id="y-body" aria-live="polite"></div>
    <div class="y-voice-tip" id="y-voice-tip" role="status" aria-live="polite" hidden>
      <span class="y-wave" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></span>
      <span id="y-voice-text">在听…</span>
    </div>
    <form class="y-form" id="y-form">
      <button class="y-mic" id="y-mic" type="button" aria-pressed="false"
              aria-label="点一下说话（再点一下结束）" hidden>
        <svg width="19" height="19" viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <rect x="9" y="3" width="6" height="11" rx="3" fill="currentColor" />
          <path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3" stroke="currentColor"
                stroke-width="1.8" stroke-linecap="round" />
        </svg>
      </button>
      <input id="y-input" type="text" autocomplete="off"
             placeholder="说个地方，我带你走…" aria-label="输入问题" />
      <button class="y-send" id="y-send" type="submit">发送</button>
    </form>`;

  document.body.append(wrap, panel);
  loadYChat();

  /* 学业规划与情绪对话这两页底部自带输入框，右下角正好是「发送」——
     球压在上面时，那一下点的是球不是发送。抬一档（见 .y-fab-wrap.is-lifted），
     别的页面不抬：多抬一截反而飘在半空。 */
  if (document.querySelector(".plan-composer, .chat-input-row")) {
    wrap.classList.add("is-lifted");
  }
}

/* 左下角的校园底图：全站共用一层，样式见 `.campus-deco`。
 *
 * index / login 的 HTML 里直接写了这一层，其余页面由这里补上 ——
 * 否则页面之间跳转时，背景一半有一半没有，看起来像两个站点。
 *
 * 幂等：首页与登录页本来就有，重复插入会让水印叠成两倍浓度。
 * 层叠：这一层是 fixed + z-index 0，正文容器靠
 *    `.campus-deco ~ .container` 提到 z-index 1，见 style.css。
 */
function injectCampusDeco() {
  if (document.querySelector(".campus-deco")) return;
  const deco = document.createElement("div");
  deco.className = "campus-deco";
  deco.setAttribute("aria-hidden", "true");
  document.body.prepend(deco);
}

/* 首屏之后再把「大图背景」挂上（命中 style.css 里的 `html.img-ready`）。
 *
 * 挂的是哪几张：首屏轮播的两张实景照片（桌面 260 KB、手机 93 KB）和每页
 *   左下角那张装饰水印（113 KB）。三张都是 `background-image`，分别藏在
 *   `opacity: 0` 的轮播层和 `aria-hidden` 的装饰层里 —— **用户看不见，
 *   浏览器却照下不误**。限速实测（1.6 Mbps / 4× CPU）里，首页 LCP 是
 *   3.9 秒，而 LCP 元素就是那张水印；把图挡掉后降到 1.8 秒。
 *
 * 时机：`load` 之后再等一次空闲（requestIdleCallback，1.5 秒兜底）。
 *   · 不提前：提前了就是跟 CSS、字体、首屏接口抢带宽，等于没改；
 *   · 也拖不久：用户在图还没挂上时就点轮播的话，`pointerdown` / `keydown`
 *     的监听会立刻补上，切换动画里不会出现空图；
 *   · 万一这段脚本没跑（老浏览器 / 脚本被拦），页面只是少一张水印和
 *     两张「点了才看得到」的照片，正文一个字都不少。
 */
function scheduleHeavyArt() {
  var root = document.documentElement;
  if (!root || root.classList.contains("img-ready")) return;
  var done = false;
  function enable() {
    if (done) return;
    done = true;
    root.classList.add("img-ready");
  }
  ["pointerdown", "keydown", "touchstart"].forEach(function (t) {
    window.addEventListener(t, enable, { once: true, passive: true });
  });
  function idle() {
    if (typeof window.requestIdleCallback === "function") {
      window.requestIdleCallback(enable, { timeout: 1500 });
    } else {
      setTimeout(enable, 300);
    }
  }
  if (document.readyState === "complete") idle();
  else window.addEventListener("load", idle, { once: true });
}

/* 每个页面都放一个「← 返回主页」。
 *
 * 为什么不靠顶栏就够了：顶栏确实有「主页」，但
 *   ① 课表 / 导航这类长页面要往上滑才看得到；
 *   ② 管理员的顶栏只有「数据 / 反馈」，压根没有回用户主页的入口。
 *
 * 为什么写在 common.js 而不是 17 个 html 各加一行：renderTopbar 是全站唯一的
 * 顶栏注入点，在这里补一次就全站生效，也不会漏页（漏一页比多一行更难发现）。
 *
 * 返回目标跟着**当前视角**走，不跟着身份走：
 *    · 管理视角（admin-data.html / admin-feedback.html）-> **不注入**
 *      （顶栏已有「数据 · 反馈」，该按钮会与页头抢位置）
 *    · 用户视角（管理员点「进入用户视图」之后逛的每一页）-> **用户主页**
 *    · 普通用户 -> index.html
 *
 *   管理员在用户视图里点「返回主页」应落在用户欢迎页，而不是数据大屏。
 *
 *   用户视角的目标要带 `?view=user`：index.html 开头的 adminHome()
 *      会对「管理员 + 无此参数」执行 replace 回 admin-data.html，不带参数等于点完被弹走。
 *
 * 视角靠 localStorage 的 `adminView` 判断，它由 renderTopbar 在调用本函数之前写好，
 *    因此这里读到的是「当前页属于哪个视角」。不能读 location.search：
 *    只有 index.html 会带 ?view=user，从它进入 planner 后就丢失了。
 *
 * 这条链上不要再写死 `href="index.html"`（account.html 页头也不可写死，
 *    与这里注入的按钮并排出现，且不带 ?view=user，管理员点了会被弹回数据大屏）。
 *    全站只留这一处，改跳转改这里。
 */
function injectBackHome() {
  const page = (location.pathname.split("/").pop() || "index.html").toLowerCase();
  const user = getUser();
  const isAdmin = !!(user && user.is_admin);
  // 当前视角：admin = 数据/反馈那一侧，user = 管理员点的「进入用户视图」
  let viewMode = "admin";
  try { viewMode = localStorage.getItem("adminView") || "admin"; } catch { /* 隐私模式：按管理视角 */ }
  // 管理页一律按管理视角算（与 renderTopbar 同一条判断，名单只维护一份）
  const onAdminPage = isAdminPagePath(location.pathname);
  const inUserView = isAdmin && viewMode === "user" && !onAdminPage;

  /* 管理视角**也挂上**这颗按钮。
     管理页有三张子页（数据 / 反馈 / 失物招领），从任意一张返回都要先找
     顶栏；一颗常驻的「← 返回主页」比找顶栏快。落点是**管理员主页** admin-home.html，
     和顶栏第一项「主页」一致（不再指回数据大屏）。 */
  const home = isAdmin && !inUserView ? "admin-home.html"
    : inUserView ? "index.html?view=user"
      : "index.html";
  // 「自己的主页」不注入：管理视角的 admin-home / 用户视角的 index 都是主页本身
  const onOwnHome = page === "index.html" || page === "admin-home.html";
  /* 登录页 / 找回密码页不注入：这两页本来就是**未登录**时看的，
     「返回主页」点下去会被门禁弹回登录页，等于死循环；
     而且它们在 .auth-page 这个居中容器里，按钮会被挤成左侧一竖行。 */
  if (page === "login.html" || page === "forgot.html" || onOwnHome) return;
  if (document.querySelector(".back-home")) return;   // 幂等：顶栏可能被刷新多次

  const host = document.querySelector("main") || document.body;
  const a = document.createElement("a");
  a.className = "back-home";
  a.href = home;
  // 三个视角回的都是「各自的主页」，文案就一句「← 返回主页」，不再分叉
  a.textContent = "← 返回主页";
  host.insertBefore(a, host.firstChild);
}

// 少数页面（二维码落点等）没有顶栏，也要有返回入口
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", injectBackHome);
} else {
  injectBackHome();
  injectCampusDeco();
}

/**
 * 动态加载高德 JS API（需填入 CONFIG.AMAP_JS_KEY）。
 *
 * 加载的插件：
 *   · AMap.Walking —— 步行路径规划（校外的起终点走它）
 *   · AMap.Geocoder —— 逆地理编码
 *
 * @returns {Promise<any>} 解析为 window.AMap
 */
function loadAMap() {
  return new Promise((resolve, reject) => {
    if (window.AMap) return resolve(window.AMap);
    if (!CONFIG.AMAP_JS_KEY) {
      return reject(new Error("未配置高德 JS API Key（请在 js/config.js 填入）"));
    }
    window._AMapSecurityConfig = { securityJsCode: CONFIG.AMAP_SECURITY_CODE };
    const s = document.createElement("script");
    s.src = `https://webapi.amap.com/maps?v=2.0&key=${CONFIG.AMAP_JS_KEY}`
      + `&plugin=AMap.Walking,AMap.Geocoder`;
    s.onload = () => resolve(window.AMap);
    s.onerror = () => reject(new Error("高德地图加载失败"));
    document.head.appendChild(s);
  });
}

/* ============================================================
   PWA：注册 Service Worker（离线缓存 + 加到主屏）
   ------------------------------------------------------------
   只负责「注册」，缓存策略在 sw.js 里。放 common.js 是因为每个页面
   都引它，注册一次全站生效，不用给 13 个页面各写一遍。

   只在 http/https 下注册：file:// 双击打开时 navigator.serviceWorker
      不存在（也不该有），直接跳过。
   只同源注册：sw.js 必须和页面同源，否则浏览器拒绝。
   ============================================================ */
(function registerServiceWorker() {
  if (!("serviceWorker" in navigator)) return;   // 老浏览器 / file://
  if (!/^https?:/i.test(location.protocol)) return;   // 非 http(s) 跳过

  // manifest 用 JS 注入而不是在 13 个 html 的 <head> 各写一行：
  // common.js 全站引入，一处注入全站生效，且不依赖各页面 head 的排版。
  // （浏览器对动态插入的 rel=manifest 一样会解析并支持「加到主屏」。）
  try {
    if (!document.querySelector('link[rel="manifest"]')) {
      const link = document.createElement("link");
      link.rel = "manifest";
      link.href = "manifest.json";
      document.head.appendChild(link);
    }
    if (!document.querySelector('meta[name="theme-color"]')) {
      const meta = document.createElement("meta");
      meta.name = "theme-color";
      meta.content = "#2A6FF3";
      document.head.appendChild(meta);
    }
  } catch { /* 忽略 */ }

  try {
    navigator.serviceWorker.register("sw.js")
      .catch(() => { /* 注册失败（如离线首次加载）静默，不影响页面 */ });
  } catch { /* 忽略 */ }
})();

/* ============================================================
   逐字晕开（视觉升级）
   ------------------------------------------------------------
   为什么不逐字 setInterval 改 textContent：那样每加一个字都要重排一次布局，
   计划正文常上千字，会明显掉帧；而且中间态还会把标点顶到行首。
   这里一次性把文字拆成 <span class="ch">，每个 span 只做 opacity + blur
   的合成动画，主线程不参与，长文也顺。

   只给**新出现的**那条 AI 回复调用（调用方负责判断），别对整屏消息重跑：
      重绘一次就重播一次，读起来像页面在抽搐。
   超过 ~800 字不做逐字（见下面的 step 收敛）：2000 字逐字要 20 秒，
      用户不会等它"晕"完，直接看到一片模糊反而像坏了。

   @param {Element|null} el 目标气泡
   @param {{per?: number}} [opts] per = 相邻字错开的毫秒数
   ============================================================ */
function inkIn(el, opts) {
  if (!el || el.nodeType !== 1) return;
  try {
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    if (el.classList.contains("ink")) return;          // 幂等
    const per = (opts && opts.per) || 14;

    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT, null);
    const nodes = [];
    let total = 0;
    while (walker.nextNode()) {
      const n = walker.currentNode;
      if (!n.nodeValue || !n.nodeValue.trim()) continue;
      if (n.parentElement && n.parentElement.closest(".ch")) continue;
      nodes.push(n);
      total += n.nodeValue.length;
    }
    if (!nodes.length) return;

    // 字越多错开越小，整段总时长压在 ~2.6 秒以内
    const step = total > 260 ? Math.max(3, Math.round(2600 / total)) : per;
    let i = 0;
    nodes.forEach((n) => {
      const frag = document.createDocumentFragment();
      for (const ch of n.nodeValue) {
        if (ch === "\n" || ch === " " || ch === "\u3000") {
          frag.appendChild(document.createTextNode(ch));
          continue;
        }
        const span = document.createElement("span");
        span.className = "ch";
        span.textContent = ch;
        span.style.animationDelay = Math.min(i * step, 1600) + "ms";
        frag.appendChild(span);
        i += 1;
      }
      n.parentNode.replaceChild(frag, n);
    });
    el.classList.add("ink");
  } catch { /* 动画不是功能，出错就当没有 */ }
}

/* ============================================================
   卡片光斑跟随指针
   ------------------------------------------------------------
   首页三张功能卡上本来有一团固定在右上角的柔光。这里让它跟着指针走：
   像用手电照一张贴纸，光斑落在哪儿、卡片就在哪儿"亮"一下。

   实现上只往卡片上写两个 CSS 变量（--mx / --my，百分比），
   **不动 DOM、不加节点** —— 首页卡片结构被测试盯着。
   CSS 兜底值 74% / 6%（默认位置），所以：
     · JS 未执行、脚本报错 -> 与默认样式一致；
     · 触屏没有"悬停"这回事 -> 直接 return，不再写变量；
     · prefers-reduced-motion -> 由 CSS 决定不动，这里照常写也没影响。
   指针移动的写入合并到一帧里做（rAF），连续滑动不会每像素重排一次。
   ============================================================ */
(function cardGlow() {
  if (typeof document === "undefined" || !document.addEventListener) return;
  let queued = null;
  let raf = 0;

  function flush() {
    raf = 0;
    if (!queued) return;
    const { card, x, y } = queued;
    queued = null;
    card.style.setProperty("--mx", x + "%");
    card.style.setProperty("--my", y + "%");
  }

  document.addEventListener("pointermove", (e) => {
    // 触屏的 pointermove 只在拖动时零星触发，没有"光标位置"的语义
    if (e.pointerType && e.pointerType !== "mouse" && e.pointerType !== "pen") return;
    const t = e.target;
    const card = t && t.closest ? t.closest(".feature") : null;
    if (!card) return;
    const r = card.getBoundingClientRect();
    if (!r.width || !r.height) return;
    queued = {
      card,
      x: (((e.clientX - r.left) / r.width) * 100).toFixed(1),
      y: (((e.clientY - r.top) / r.height) * 100).toFixed(1),
    };
    if (!raf && typeof requestAnimationFrame === "function") raf = requestAnimationFrame(flush);
    else if (!raf) flush();
  }, { passive: true });
})();

/* ============================================================
   滚动渐入：内容进入视口才淡入上浮

   CSS 见 style.css 末尾「滚动渐入」段。这里只负责挂类，不预设隐藏。

   约束：
     · 初始化时已经在折叠线上方的块直接不挂 —— 首屏交给 ⑥ 的 rise-in，
       同一块动两次会看到回弹；浏览器恢复滚动位置刷新时，也不会出现
       "上面的内容反而看不见"。
     · 列表由各页脚本渲染，用 MutationObserver 补扫；已经在视口内的新块
       先挂 .rv、下一帧再上 .is-in，才有淡入。
     · 隐藏容器（未选中的页签、折叠面板）里的块只标记、不挂动画：
       否则切过去时还停在 opacity:0，内容会一直不显示。
     · 地图容器自带图层与定位，不参与。
   ============================================================ */
(function scrollReveal() {
  if (typeof document === "undefined" || !document.addEventListener) return;
  if (typeof IntersectionObserver !== "function") return;
  if (typeof matchMedia === "function" &&
      matchMedia("(prefers-reduced-motion: reduce)").matches) return;

  var SEL = [
    "#main > .card > *",        // 主内容卡里的一层（表格、聊天框、筛选条）
    "#main .adm-block > *",     // 管理端：指标 / 图表区 / 说明
    "#main .adm-grid > *",
    "#main .features > *",
    "#main .stats > *",
    "#main .canteen-list > *",  // 食堂列表（row 版式）
    "#main .cw-grid > *",       // 食堂列表（wall 版式）
    "#main .stall-list > *",    // 档口
    "#main .fb-item",
    "#main .deck-todo-item",
    "#main .pd-row",
    "#main .empty"
  ].join(",");

  var seen = new WeakSet();
  var io = null;
  var pending = false;

  /* 输入区永远不参与渐入。
     卡片的直接子元素全在 SEL 里，包括两个 composer；它落在折叠线以下时
     只会挂 .rv（opacity:0），要等用户滚动才出现 —— 手机上也就是
     「打开聊天页看不见输入框」。表单控件不能靠滚动才显形。 */
  var NO_RV = ".chat-input-row, .chat-safety, .plan-composer";

  function showNext(el) {
    requestAnimationFrame(function () {
      requestAnimationFrame(function () { el.classList.add("is-in"); });
    });
  }

  function watch(el, animate, order) {
    el.classList.add("rv");
    if (animate) {
      // 同一批渲染出来的列表项依次淡入，不整排同时出现
      if (order) el.style.setProperty("--rv-d", Math.min(order, 6) * 45 + "ms");
      showNext(el);
    } else {
      io.observe(el);
    }
  }

  function scan(animate) {
    var vh = window.innerHeight || document.documentElement.clientHeight || 0;
    if (!vh) return;
    var nodes = document.querySelectorAll(SEL);
    var order = 0;
    for (var i = 0; i < nodes.length; i++) {
      var el = nodes[i];
      if (seen.has(el)) continue;
      seen.add(el);
      if (el.matches && el.matches(NO_RV)) continue;
      if (el.closest(".map-layout, #map")) continue;
      // 祖先已在做渐入时不再套一层，否则同一块会连动两次
      if (el.parentElement && el.parentElement.closest(".rv")) continue;
      var r = el.getBoundingClientRect();
      // 高度 0 = 还没显示（隐藏页签 / 空占位），标记后不再处理
      if (r.height < 18 || r.height > vh * 1.3) continue;
      // 视口上半部分不动：那是眼睛落点，藏一下再淡入会被当成闪烁。
      // 下半部分与更下面的内容都走渐入，滚动时依次出现。
      if (r.top < vh * 0.55) {
        if (animate) watch(el, true, order++);
        continue;
      }
      watch(el, false);
    }
  }

  function schedule() {
    if (pending) return;
    pending = true;
    requestAnimationFrame(function () { pending = false; scan(true); });
  }

  function boot() {
    io = new IntersectionObserver(function (entries) {
      var n = 0;
      for (var i = 0; i < entries.length; i++) {
        var e = entries[i];
        if (!e.isIntersecting) continue;
        var el = e.target;
        io.unobserve(el);
        var d = Math.min(n, 6) * 45;
        if (d) el.style.setProperty("--rv-d", d + "ms");
        n++;
        el.classList.add("is-in");
      }
    }, { rootMargin: "0px 0px -6% 0px", threshold: 0.01 });

    scan(false);

    if (typeof MutationObserver === "function") {
      new MutationObserver(function (list) {
        for (var i = 0; i < list.length; i++) {
          if (list[i].addedNodes && list[i].addedNodes.length) { schedule(); return; }
        }
      }).observe(document.body, { childList: true, subtree: true });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot, { once: true });
  } else {
    boot();
  }
})();

/* ============================================================
   离线写队列（只接待办的写操作）
   ------------------------------------------------------------
   教学楼 / 食堂角落信号差，勾一下待办直接报「无法连接服务器」，
   用户只能记住「回去再点一次」，十有八九会忘。
   这里把写请求连同方法、路径、请求体存进 IndexedDB，联网后按原顺序重放。

   三条边界：
   1. 只接 `/todo` 的写操作 —— 其它写操作需要即时反馈，不能悄悄排队；
   2. 4xx 直接丢弃（请求本身有问题，重放多少次都一样），5xx / 网络错误保留；
   3. 重放按入队顺序，遇到失败就停，避免后一条先于前一条生效。
   ============================================================ */
const OQ_DB = "campus-offline";
const OQ_STORE = "writes";
const OR_STORE = "reads";

/* 读缓存：断网时至少能看到「上次打开时的课表 / 待办」。
   - 只缓存**读接口**，写操作走上面的队列；
   - 只缓存白名单里的路径（见 orCacheable），不把整个后台搬进 IndexedDB；
   - 12 小时过期，最多 60 条：缓存是应急的，不是第二份数据库。 */
const OR_TTL_MS = 12 * 60 * 60 * 1000;
const OR_MAX = 60;
const OR_PREFIX = [
  "/timetable", "/todo", "/mood", "/assessment", "/canteen", "/map",
  "/lostfound", "/feedback", "/admin/stats", "/admin/runtime", "/term",
];
var _orToastAt = 0;

function orCacheable(path) {
  var p = String(path || "");
  for (var i = 0; i < OR_PREFIX.length; i++) {
    if (p === OR_PREFIX[i] || p.indexOf(OR_PREFIX[i] + "/") === 0
        || p.indexOf(OR_PREFIX[i] + "?") === 0) return true;
  }
  return false;
}

function oqOpen() {
  return new Promise(function (resolve, reject) {
    if (typeof indexedDB === "undefined") return reject(new Error("no-idb"));
    /* 版本 2：写队列（writes）+ 读缓存（reads）。老库升上来时只补缺的 store，
       已有写队列不受影响 —— 升级不能把没发出去的待办弄丢。 */
    var req = indexedDB.open(OQ_DB, 2);
    req.onupgradeneeded = function () {
      var db = req.result;
      if (!db.objectStoreNames.contains(OQ_STORE)) {
        db.createObjectStore(OQ_STORE, { keyPath: "id", autoIncrement: true });
      }
      if (!db.objectStoreNames.contains(OR_STORE)) {
        db.createObjectStore(OR_STORE, { keyPath: "path" });
      }
    };
    req.onsuccess = function () { resolve(req.result); };
    req.onerror = function () { reject(req.error); };
  });
}

/* 写一条读缓存。调用方**不要 await**：缓存失败不能拖慢正常请求。 */
async function orPut(path, text) {
  try {
    var db = await oqOpen();
    var now = Date.now();
    await new Promise(function (resolve, reject) {
      var tx = db.transaction(OR_STORE, "readwrite");
      var store = tx.objectStore(OR_STORE);
      store.put({ path: path, text: text, at: now, uid: currentUid() });
      /* 顺手清理：过期条目删掉；总量超上限时按时间删最早的。
         放在同一个事务里，避免并发写时清出个半截。 */
      var all = store.getAll();
      all.onsuccess = function () {
        var rows = all.result || [];
        rows.sort(function (a, b) { return (b.at || 0) - (a.at || 0); });
        rows.forEach(function (r, i) {
          if (now - (r.at || 0) > OR_TTL_MS || i >= OR_MAX) store.delete(r.path);
        });
      };
      tx.oncomplete = function () { db.close(); resolve(true); };
      tx.onerror = function () { db.close(); reject(tx.error); };
    });
  } catch (_) { /* 隐私模式 / 配额满：不缓存，不影响这次请求 */ }
}

async function orGet(path) {
  try {
    var db = await oqOpen();
    var row = await new Promise(function (resolve, reject) {
      var tx = db.transaction(OR_STORE, "readonly");
      var req = tx.objectStore(OR_STORE).get(path);
      req.onsuccess = function () { resolve(req.result || null); };
      req.onerror = function () { reject(req.error); };
    });
    db.close();
    if (!row || !row.text) return null;
    /* 只认当前账号写下的那一份。断网顶上来的必须是自己的课表，
       换了账号还拿上一个人的缓存顶上，比没有缓存更糟。 */
    if (Number(row.uid || 0) !== currentUid()) return null;
    if (Date.now() - (row.at || 0) > OR_TTL_MS) return null;
    var d = new Date(row.at || Date.now());
    var p2 = function (n) { return String(n).padStart(2, "0"); };
    return { text: row.text, at: row.at,
             time: p2(d.getHours()) + ":" + p2(d.getMinutes()) };
  } catch (_) {
    return null;
  }
}

async function oqEnqueue(item) {
  var db = await oqOpen();
  return new Promise(function (resolve, reject) {
    var tx = db.transaction(OQ_STORE, "readwrite");
    var store = tx.objectStore(OQ_STORE);
    var body = item.body || null;
    /* 同一笔写操作只留一条：断网时连点两下，或在两个页面各点一次，
       重放时会把两条都发出去，服务端就多出一条一模一样的待办。 */
    var req = store.getAll();
    req.onsuccess = function () {
      var dup = (req.result || []).some(function (r) {
        return r.path === item.path && r.method === item.method
          && (r.body || null) === body;
      });
      if (!dup) {
        store.add({ path: item.path, method: item.method, body: body, at: Date.now(),
                    uid: currentUid() });
      }
    };
    tx.oncomplete = function () { db.close(); resolve(true); };
    tx.onerror = function () { db.close(); reject(tx.error); };
  });
}

async function oqAll() {
  var db = await oqOpen();
  return new Promise(function (resolve, reject) {
    var tx = db.transaction(OQ_STORE, "readonly");
    var req = tx.objectStore(OQ_STORE).getAll();
    req.onsuccess = function () { db.close(); resolve(req.result || []); };
    req.onerror = function () { db.close(); reject(req.error); };
  });
}

async function oqDrop(id) {
  var db = await oqOpen();
  return new Promise(function (resolve) {
    var tx = db.transaction(OQ_STORE, "readwrite");
    tx.objectStore(OQ_STORE).delete(id);
    tx.oncomplete = function () { db.close(); resolve(true); };
    tx.onerror = function () { db.close(); resolve(false); };
  });
}

async function oqCount() {
  try { return (await oqAll()).length; } catch (_) { return 0; }
}

/* 清掉某个账号在离线库里的两份数据：写队列 + 读缓存。
   退出登录、注销账号都走这里。`uid` 传 0 表示「不知道是谁」——
   那就两处全清：多删几条孤儿行无所谓，把别人的待办留在设备上才是问题。 */
async function oqPurgeUser(uid) {
  var want = Number(uid) || 0;
  var db;
  try { db = await oqOpen(); } catch (_) { return false; }
  return new Promise(function (resolve) {
    var tx = db.transaction([OQ_STORE, OR_STORE], "readwrite");
    [[OQ_STORE, "id"], [OR_STORE, "path"]].forEach(function (pair) {
      var store = tx.objectStore(pair[0]);
      var req = store.getAll();
      req.onsuccess = function () {
        (req.result || []).forEach(function (row) {
          if (want && Number(row.uid || 0) !== want) return;
          store.delete(row[pair[1]]);
        });
      };
    });
    tx.oncomplete = function () { db.close(); resolve(true); };
    tx.onerror = function () { db.close(); resolve(false); };
  });
}

async function oqFlush() {
  if (!navigator.onLine) return { ok: 0, left: await oqCount() };
  var rows = [];
  try { rows = await oqAll(); } catch (_) { return { ok: 0, left: 0 }; }
  if (!rows.length) return { ok: 0, left: 0 };   // 队列空时不要每次都去解析 API 地址
  var base = await resolveApiBase();
  var uid = currentUid();
  var ok = 0;
  for (var i = 0; i < rows.length; i++) {
    var r = rows[i];
    /* 不是当前账号排的队：直接丢掉，绝不重放。
       否则上一个人断网时排的待办改动，会拿**这个人的 token** 发出去 ——
       轻则多出几条别人的待办，重则删掉自己同 id 的那条。 */
    if (Number(r.uid || 0) !== uid) { await oqDrop(r.id); continue; }
    var headers = { "Content-Type": "application/json" };
    var token = getToken();
    if (token) {
      headers["X-Campus-Token"] = token;
      headers["Authorization"] = "Bearer " + token;
    }
    try {
      var res = await fetch(base + r.path, {
        method: r.method, headers: headers, body: r.body || undefined, cache: "no-store",
      });
      if (res.status >= 400 && res.status < 500) { await oqDrop(r.id); continue; }
      if (!res.ok) break;
      await oqDrop(r.id);
      ok += 1;
    } catch (_) {
      break;               // 还断着：保留这一条与它后面的，下次按序再来
    }
  }
  return { ok: ok, left: await oqCount() };
}

// 测试（node vm）里没有 window / setInterval：只在浏览器环境挂这两处。
if (typeof window !== "undefined" && window.addEventListener) {
  window.addEventListener("online", function () {
    oqFlush().then(function (r) {
      if (r.ok) toast("网络已恢复，补传 " + r.ok + " 条修改", "ok");
    });
  });
}
if (typeof setInterval === "function") {
  setInterval(function () {
    /* 页面在后台时不碰 IndexedDB：手机上切走之后还在每 30 秒开一次事务，
       除了耗电没有任何收益。切回来由下面的 visibilitychange 补一次。 */
    if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
    if (typeof navigator !== "undefined" && navigator.onLine) oqFlush();
  }, 30000);
}
if (typeof document !== "undefined" && document.addEventListener) {
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState !== "visible") return;
    if (typeof navigator !== "undefined" && navigator.onLine) oqFlush();
  });
}

/* ============================================================
   待办删除的「补发」
   ------------------------------------------------------------
   待办页的删除带 6 秒撤销窗口：这 6 秒里服务端**还没动过**，
   点「撤销」等于什么都没发生（course_id、「AI 记的」都原样留着）。
   但窗口没走完就刷新 / 关标签页时，那次删除不能就这么丢 ——
   否则用户下次进来会看到「明明删掉的那条又回来了」。

   做法：待删的 id 同时写进 localStorage，任何一页加载时补发一次，
   成功后清掉记录。**不依赖 pagehide**：实测卸载阶段的 fetch
   （哪怕 keepalive）在渲染进程拆除时发不出去，写了也不生效。

   什么时候该写、什么时候该清，由待办页（js/todo.js）负责；
     这里只提供「记一笔 / 抹掉 / 补发」三个动作。
   ============================================================ */
var TODO_DEL_KEY = "todo_del_pending";

/* 记下的形状是 `{uid, ids}`：只写一个 id 数组时，分不清是谁的 ——
   上一个人排在窗口里没发出去的那条删除，会在下一个人登录后被补发，
   而待办 id 是小整数，很容易正好删掉这个人的某一条。
   纯数组（没有 uid）的既有数据无法归属，一律当作不属于任何人。 */
function todoDelRead() {
  try {
    var raw = localStorage.getItem(TODO_DEL_KEY);
    var obj = raw ? JSON.parse(raw) : null;
    if (Array.isArray(obj)) return { uid: 0, ids: obj };
    if (!obj || typeof obj !== "object") return { uid: 0, ids: [] };
    return { uid: Number(obj.uid) || 0, ids: Array.isArray(obj.ids) ? obj.ids : [] };
  } catch (e) {
    return { uid: 0, ids: [] };
  }
}

/** @returns {number[]} 还没补发的待删 id（脏数据、别人的一律丢掉） */
function todoDelPending() {
  var rec = todoDelRead();
  if (rec.uid !== currentUid()) return [];
  return rec.ids.map(function (x) { return Number(x); })
    .filter(function (x) { return x > 0; });
}

/** @param {number[]} ids */
function todoDelMark(ids) {
  try {
    var cur = todoDelPending();
    for (var i = 0; i < ids.length; i++) {
      if (cur.indexOf(ids[i]) < 0) cur.push(ids[i]);
    }
    localStorage.setItem(TODO_DEL_KEY, JSON.stringify({ uid: currentUid(), ids: cur }));
  } catch (e) { /* 存不下就算了：这一次的撤销窗口仍然有效 */ }
}

/** @param {number[]} ids */
function todoDelUnmark(ids) {
  try {
    var left = todoDelPending().filter(function (x) { return ids.indexOf(x) < 0; });
    if (left.length) {
      localStorage.setItem(TODO_DEL_KEY, JSON.stringify({ uid: currentUid(), ids: left }));
    } else {
      localStorage.removeItem(TODO_DEL_KEY);
    }
  } catch (e) { /* 忽略 */ }
}

/** 补发：一次批量删掉所有记着的 id；失败就留着，下次加载再试 */
async function todoDelFlush() {
  var ids = todoDelPending();
  if (!ids.length) return { ok: 0 };
  try {
    await api("/todo/batch", { method: "POST", body: { ids: ids, action: "delete" } });
    todoDelUnmark(ids);
    return { ok: ids.length };
  } catch (e) {
    return { ok: 0 };
  }
}

// 任何一页加载时补发一次（没登录就跳过：登录页不该发 /todo 请求）。
// 待办页要等这次补发结束再决定「那几行还显示不显示」，所以把 Promise 留着。
var todoDelFlushPromise = null;
if (typeof window !== "undefined" && typeof getToken === "function" && getToken()) {
  todoDelFlushPromise = Promise.resolve().then(function () { return todoDelFlush(); });
}

/* 全站统一在这里排「大图背景」的加载（与页面结构无关，登录页 / 管理页都覆盖）。
   放在文件末尾：函数声明已提升，但真正合适的时机也是等本文件解析完。 */
if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", scheduleHeavyArt, { once: true });
  } else {
    scheduleHeavyArt();
  }
}
