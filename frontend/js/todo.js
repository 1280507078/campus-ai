// @ts-check
/* 待办页：**没有时间点**的一件事。

 第一条设计约束：待办**不是第二套日程**。
    它没有节次、没有开始时间 —— 一旦定了时间，就「放进时间表」变成一条
    activity（复用 courses 表已有的语义：课表网格、日程提醒、今日卡片、
    学业规划的空档计算全都认它），待办这边只用 course_id 记住那次转化。
    所以本页**不许**出现"给待办加个节次"这种字段，也不许让待办出现在课表网格里。
    完整理由见 backend/routers/todo.py 文件头。

 第二条约束：**不接情绪**。
    不做倒计时、不做逾期红字、不做连续打卡、不做拖延统计 ——
    那是待办 App 的标准套路，但会把"没做完"变成压力源，和情绪陪伴的定位
    直接打架（一边说「没做完也别太怪自己」，一边把没做完的事标红）。
    tools/test_todo.mjs 里有反向守卫盯着这一条。
    分组只是**按日期归类**（今天/明天/本周…），不涂色、不排序施压。

 第三条约束：**做过的事要退得回来**。
    删除是「先藏起来、6 秒后才真删」：这 6 秒里点「撤销」等于什么都没发生，
    比「删完再重建一条」诚实（重建会丢掉 course_id 和「AI 记的」标记）。
    离开页面时用 keepalive 把没结算的删除补发出去，最坏情况只是「没删掉」，
    而不会「删了却没删干净」。
*/

let TODOS = [];
let SLOTS = [];
/** 后端给的「建议时段」（进页面时取一次），可能是找不到建议的空壳 */
let SUGGEST = null;
/** 正在「放进时间表」的那条待办 id；0 = 没有展开 */
let placingId = 0;
/*正在「编辑」的那条待办 id；0 = 没有。
  与 placingId **互斥**：同一时刻只展开一个行内表单，
     否则一条待办上会同时出现两个表单，用户不知道该填哪个。
*/
let editingId = 0;
/** 放进时间表表单里当前选的日期 / 节次 */
let placingPick = null;

/** 搜索关键字（同时匹配标题和说明） */
let KEY = "";
/** 批量模式：每一行左侧变成「选择」框，底部出现批量操作条 */
let picking = false;
/** 批量模式下选中的 id */
const pickedIds = new Set();
/** 已「删掉」但还在撤销窗口里的 id：列表先不显示，服务端还没动 */
const pendingDel = new Set();
/** 日期 -> Map(节次号 => 占用它的名字)。没有这个键 = 还没查过那一天 */
const dayBusy = new Map();
/** 当前这条撤销条（同一时刻只有一条） */
let undoBar = null;
const UNDO_MS = 6000;

const listEl = document.getElementById("todo-list");

/* ============================================================
   小工具
   ============================================================ */

function todayISO(d) {
  const x = d || new Date();
  const p = (n) => (n < 10 ? "0" : "") + n;
  return x.getFullYear() + "-" + p(x.getMonth() + 1) + "-" + p(x.getDate());
}

/** 在 ISO 日期上加天数（用本地日期构造，避开 UTC 偏移把日期推错一天） */
function isoAdd(iso, n) {
  const d = new Date(iso + "T00:00:00");
  if (isNaN(d.getTime())) return iso;
  d.setDate(d.getDate() + n);
  return todayISO(d);
}

/** 这一天所在那一周的周日（周一算第一天） */
function weekEndISO(iso) {
  const d = new Date(iso + "T00:00:00");
  if (isNaN(d.getTime())) return iso;
  const mondayFirst = (d.getDay() + 6) % 7;
  return isoAdd(iso, 6 - mondayFirst);
}

/** 是不是一个真实存在的 YYYY-MM-DD（`` 不算） */
function validISO(s) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(s || "")) return false;
  const d = new Date(s + "T00:00:00");
  return !isNaN(d.getTime()) && todayISO(d) === s;
}

/*浏览器对 <input type="date"> 里敲进去的非法日期有两种表现：
  值是空串（多数）或 validity.badInput = true。两种都要拦，
  否则「」会被当成「没填截止日期」静默存下去。 */
function dateProblem(el) {
  if (!el) return "";
  if (el.validity && el.validity.badInput) return "这个日期不存在，重新选一个";
  if (el.value && !validISO(el.value)) return "这个日期不存在，重新选一个";
  return "";
}

/*截止日期只当**事实**显示（「截止 10-20」）——
  刻意不算"还剩几天"、不因为过期变红。见文件头第二条约束。
*/
function dueChip(t) {
  if (!t.due_date) return "";
  return `<span class="todo-due">截止 ${escapeHtml(t.due_date.slice(5))}</span>`;
}

/** 时间那一条：已安排就报事实，没安排就说没安排（不追问、不催促） */
function whenHint(t) {
  if (t.placed) {
    return `${icon("calendar", 13)}<span>已安排 ${escapeHtml(t.placed_label)}</span>`;
  }
  return `${icon("clock", 13)}<span class="muted">还没安排时间</span>`;
}

/** 「AI 记的」只在 source==="agent" 时出现（谁建的必须是真的） */
function srcBadge(t) {
  return t.source === "agent"
    ? `<span class="todo-src" title="这条是你在学业规划里说了一句，它替你记下来的">AI 记的</span>`
    : "";
}

/** 说明：加了就显示，没加不占地方（列表里也要看得到，不然写了等于没写） */
function noteHtml(t) {
  const n = (t.note || "").trim();
  if (!n) return "";
  return `<p class="todo-note">${escapeHtml(n)}</p>`;
}

/* ============================================================
   分组（只按日期归类，不涂色、不排名）
   ============================================================ */

const GROUPS = [
  { key: "past", label: "今天之前" },
  { key: "today", label: "今天" },
  { key: "tomorrow", label: "明天" },
  { key: "week", label: "本周" },
  { key: "later", label: "以后" },
  { key: "none", label: "没定日期" },
];

function bucketOf(t) {
  if (!t.due_date) return "none";
  const today = todayISO();
  if (t.due_date < today) return "past";
  if (t.due_date === today) return "today";
  if (t.due_date === isoAdd(today, 1)) return "tomorrow";
  if (t.due_date <= weekEndISO(today)) return "week";
  return "later";
}

/* ============================================================
   渲染
   ============================================================ */

/** 某一天已经占了哪些节次：null = 还没查过（不猜，也不乱灰） */
function busyOf(date) {
  return dayBusy.get(date) || null;
}

function slotName(s) {
  return String(s.label || "").trim() || `第 ${s.order_no} 节`;
}

/*节次下拉：把**这一天真的有安排**的节次灰掉，并写清被谁占了。

  下拉里永远列着全部节次时，只能靠 409 那句话一条条试
  （「这一节已经有「高等数学」了」）。空档数据本来就在手里
  （进页面就取了 /todo/suggest），这里顺手把它变成可选项的状态。
*/
function slotOptionsHtml(date, want) {
  const busy = busyOf(date);
  return SLOTS.map((s) => {
    const who = busy ? busy.get(Number(s.order_no)) : "";
    const selected = Number(s.order_no) === Number(want) && !who;
    const tail = who ? `　已有「${who}」` : `　${s.start}-${s.end}`;
    return `<option value="${s.order_no}"${selected ? " selected" : ""}${who ? " disabled" : ""}>`
      + `${escapeHtml(slotName(s))}${escapeHtml(tail)}</option>`;
  }).join("");
}

function placeHintText(date) {
  if (!SLOTS.length) return "正在读取节次…";
  const busy = busyOf(date);
  if (!busy) return "";
  const free = SLOTS.filter((s) => !busy.get(Number(s.order_no))).length;
  if (!free) return "这一天每一节都排满了，换一天吧";
  if (free === SLOTS.length) return "这一天还空着，挑一节就行";
  return "灰掉的节次已经有安排了，剩下这些都能放";
}

/** 更新「放进时间表」表单里的提示（不动下拉，避免把用户正打开的选择器关掉） */
function updatePlaceHint() {
  const hint = document.getElementById("tp-hint");
  const dateEl = /** @type {HTMLInputElement|null} */ (document.getElementById("tp-date"));
  if (!hint || !dateEl) return;
  const text = placeHintText(dateEl.value);
  hint.textContent = text;
  hint.hidden = !text;
  // 建议那句只对「它建议的那一天」成立：换了日期还挂在下面就是假信息
  const tip = document.getElementById("tp-suggest");
  if (tip) tip.hidden = !(SUGGEST && SUGGEST.date === dateEl.value);
}

/*「放进时间表」的行内表单。日期/节次默认用后端给的**建议**（它知道用户的空档）。
*/
function placeFormHtml(t) {
  const pick = placingPick || {
    date: (SUGGEST && SUGGEST.date) || todayISO(),
    slot_order: (SUGGEST && SUGGEST.slot_order) || (SLOTS[0] && SLOTS[0].order_no) || 0,
  };
  // 选项写节次表里的 label，不写「第 order_no 节」：order_no 是排序序号，
  //   第 3 行是「第一节」，直接拼会和课表格子里的叫法对不上。
  const opts = SLOTS.length
    ? slotOptionsHtml(pick.date, pick.slot_order)
    : `<option value="0">正在读取节次…</option>`;

  const tip = SUGGEST && SUGGEST.reason
    ? `<p class="tp-tip" id="tp-suggest"${SUGGEST.date === pick.date ? "" : " hidden"}>`
      + `${icon("sparkle", 14)}<span>${escapeHtml(SUGGEST.reason)}</span></p>`
    : "";

  return `<div class="todo-place">
    <div class="tp-row">
      <span class="tp-field">
        <label for="tp-date">日期</label>
        <input id="tp-date" type="date" value="${pick.date}" onchange="onPlaceDate()" />
      </span>
      <span class="tp-field">
        <label for="tp-slot">节次</label>
        <select id="tp-slot">${opts}</select>
      </span>
      <button class="btn sm" type="button" onclick="confirmPlace(${t.id})">确定放进时间表</button>
      <button class="btn ghost sm" type="button" onclick="cancelPlace()">取消</button>
    </div>
    <p class="tp-hint muted" id="tp-hint">${escapeHtml(placeHintText(pick.date))}</p>
    ${tip}
  </div>`;
}

/*「编辑」的行内表单：改内容、说明与截止日期。

  **只能改这三样**：标题 / 说明 / 截止日期。时间（第几节）不在这里改 ——
     它属于「放进时间表」那一步，时间表里那条活动要改就回时间表页改。
     在这里放一个节次选择器，等于把待办又变回第二套日程（见文件头第一条约束）。
*/
function editFormHtml(t) {
  return `<div class="todo-edit">
    <div class="te-row">
      <span class="tp-field">
        <label for="te-title">内容</label>
        <input id="te-title" type="text" maxlength="128" value="${escapeHtml(t.title)}"
               onkeydown="if (event.key === 'Enter') { event.preventDefault(); confirmEdit(${t.id}); }" />
      </span>
      <span class="tp-field">
        <label for="te-due">截止日期</label>
        <input id="te-due" type="date" value="${escapeHtml(t.due_date || "")}" />
      </span>
      <button class="btn sm" type="button" onclick="confirmEdit(${t.id})">保存</button>
      <button class="btn ghost sm" type="button" onclick="cancelEdit()">取消</button>
    </div>
    <span class="tp-field te-note">
      <label for="te-note">说明（可不填）</label>
      <input id="te-note" type="text" maxlength="500" value="${escapeHtml(t.note || "")}"
             placeholder="第几章、找谁签字、要带什么"
             onkeydown="if (event.key === 'Enter') { event.preventDefault(); confirmEdit(${t.id}); }" />
    </span>
    <p class="te-tip muted">截止日期留空就是「没有截止」；要改上课时间请去时间表页改那条活动。</p>
  </div>`;
}

function rowHtml(t) {
  // 批量模式：左侧勾选框改成「选择」，行内操作收起来（底部那条统一处理）
  if (picking) {
    const on = pickedIds.has(t.id);
    return `<div class="todo-item is-pick${on ? " is-picked" : ""}">
      <button class="todo-check todo-pick" type="button" role="checkbox" aria-checked="${on}"
              aria-label="选择：${escapeHtml(t.title)}" data-pick="${t.id}"
              onclick="togglePick(${t.id})">${icon("check", 14)}</button>
      <div class="todo-body">
        <div class="todo-title">${escapeHtml(t.title)}${srcBadge(t)}</div>
        ${noteHtml(t)}
        <div class="todo-when">${dueChip(t)}${whenHint(t)}</div>
      </div>
    </div>`;
  }

  const editing = editingId === t.id;
  return `<div class="todo-item${t.done ? " is-done" : ""}">
    <button class="todo-check" type="button" role="checkbox" aria-checked="${t.done}"
            aria-label="${t.done ? "取消完成" : "标记完成"}：${escapeHtml(t.title)}"
            onclick="toggleDone(${t.id})">${icon("check", 14)}</button>
    <div class="todo-body">
      ${editing ? editFormHtml(t) : `<div class="todo-title">${escapeHtml(t.title)}${srcBadge(t)}</div>
      ${noteHtml(t)}
      <div class="todo-when">${dueChip(t)}${whenHint(t)}</div>`}
      ${!editing && placingId === t.id ? placeFormHtml(t) : ""}
    </div>
    <div class="todo-acts">${editing ? "" : `
      ${t.done || t.placed ? "" : `<button class="btn ghost sm" type="button"
         onclick="openPlace(${t.id})">放进时间表</button>`}
      <button class="btn ghost sm" type="button" onclick="openEdit(${t.id})"
              aria-label="编辑：${escapeHtml(t.title)}">编辑</button>
      <button class="btn ghost sm" type="button" onclick="removeTodo(${t.id})"
              aria-label="删除：${escapeHtml(t.title)}">删除</button>`}
    </div>
  </div>`;
}

/** 当前符合条件的待办（搜索 + 待删除的都排除掉） */
function visibleTodos() {
  const q = KEY.trim().toLowerCase();
  return TODOS
    .filter((t) => !pendingDel.has(t.id))
    .filter((t) => !q
      || (t.title + " " + (t.note || "")).toLowerCase().indexOf(q) >= 0);
}

function emptySearchHtml() {
  return `<div class="empty">
      <div class="e-ico">${icon("inbox", 32)}</div>
      <p>没有找到「${escapeHtml(KEY.trim())}」。</p>
      <button class="btn ghost sm" type="button" onclick="clearSearch()">清空搜索</button>
    </div>`;
}

function emptyAllHtml() {
  return `<div class="empty">
      <div class="e-ico">${icon("inbox", 40)}</div>
      <p>还没有待办。</p>
      <p class="muted">在上面加一条；也可以去 <a href="plan.html">学业规划</a> 说一句
        「记一下，下周三之前交形策论文」—— 它会替你抽出日期记下来。</p>
    </div>`;
}

/* 整块重绘列表。
   顺手保住「已完成」那一块的展开状态：搜索每敲一个字都会重绘，
   刚点开的折叠区会被一个字关回去 —— 看起来像点错了。 */
function paintList(html) {
  const prev = listEl.querySelector(".todo-done-box");
  const wasOpen = Boolean(prev && prev.open);
  listEl.innerHTML = html;
  if (wasOpen) {
    const next = listEl.querySelector(".todo-done-box");
    if (next) next.open = true;
  }
}

function render() {
  if (!TODOS.length) {
    paintList(emptyAllHtml());
    renderBatch();
    return;
  }

  const hit = visibleTodos();
  if (!hit.length) {
    paintList(KEY.trim() ? emptySearchHtml() : emptyAllHtml());
    renderBatch();
    return;
  }

  const open = hit.filter((t) => !t.done);
  const done = hit.filter((t) => t.done);
  const allOpen = TODOS.filter((t) => !t.done && !pendingDel.has(t.id));

  let openHtml = "";
  if (KEY.trim()) {
    // 搜索时不分日期组：结果本来就少，再分组反而更碎
    openHtml = open.length
      ? `<div class="todo-group">${open.map(rowHtml).join("")}</div>`
      : "";
  } else {
    const buckets = new Map(GROUPS.map((g) => [g.key, []]));
    for (const t of open) buckets.get(bucketOf(t)).push(t);
    openHtml = GROUPS.map((g) => {
      const rows = buckets.get(g.key);
      if (!rows.length) return "";
      return `<h2 class="todo-group-head">${g.label}<span class="tg-n">${rows.length}</span></h2>
        <div class="todo-group">${rows.map(rowHtml).join("")}</div>`;
    }).join("");
  }

  if (!allOpen.length && !picking && !KEY.trim()) {
    openHtml = `<p class="todo-done-all muted">${icon("check", 14)} 都做完了，剩下的时间交给你。</p>`;
  }

  const doneHtml = done.length
    ? `<details class="todo-done-box">
        <summary>已完成的（${done.length}）</summary>
        <div class="todo-group">${done.map(rowHtml).join("")}</div>
      </details>`
    : "";

  paintList(openHtml + doneHtml);
  renderBatch();
}

/** 批量条：只在批量模式下出现，选了几条、能做什么都写在上面 */
function renderBatch() {
  const bar = document.getElementById("todo-batch");
  const btn = /** @type {HTMLButtonElement|null} */ (document.getElementById("btn-pick"));
  if (!bar || !btn) return;
  btn.textContent = picking ? "退出批量" : "批量";
  btn.setAttribute("aria-pressed", picking ? "true" : "false");
  if (!picking) {
    bar.hidden = true;
    bar.innerHTML = "";
    return;
  }
  const n = pickedIds.size;
  const openAll = visibleTodos().filter((t) => !t.done);
  const allOn = openAll.length > 0 && pickedIds.size >= openAll.length;
  bar.hidden = false;
  bar.innerHTML = `
    <button class="btn ghost sm" type="button" onclick="pickAll()">${allOn ? "取消全选" : "全选"}</button>
    <span class="tb-count">已选 ${n} 条</span>
    <button class="btn ghost sm" type="button" onclick="batchDone()"${n ? "" : " disabled"}>标记完成</button>
    <button class="btn ghost sm" type="button" onclick="batchRemove()"${n ? "" : " disabled"}>删除</button>`;
}

/* ============================================================
   撤销条（删除 / 勾选都能退回来）
   ============================================================ */

function showUndo(text, onUndo, onCommit) {
  hideUndo(true);                       // 上一条还没结算的先结算，别攒着
  undoBar = { onUndo: onUndo, onCommit: onCommit, timer: 0 };
  const bar = document.getElementById("todo-undo");
  const txt = document.getElementById("todo-undo-text");
  if (txt) txt.textContent = text;
  if (bar) bar.hidden = false;
  announce(text + "，可以撤销");
  undoBar.timer = window.setTimeout(() => hideUndo(true), UNDO_MS);
}

/** @param {boolean} commit 到点了（或被打断）要不要真的执行 */
function hideUndo(commit) {
  if (!undoBar) return;
  clearTimeout(undoBar.timer);
  const u = undoBar;
  undoBar = null;
  const bar = document.getElementById("todo-undo");
  if (bar) bar.hidden = true;
  if (commit && typeof u.onCommit === "function") u.onCommit();
}

function undoLast() {
  if (!undoBar) return;
  clearTimeout(undoBar.timer);
  const u = undoBar;
  undoBar = null;
  const bar = document.getElementById("todo-undo");
  if (bar) bar.hidden = true;
  if (typeof u.onUndo === "function") u.onUndo();
}

/* ============================================================
   数据
   ============================================================ */

async function loadAll() {
  // 不能把失败吞成空数组：render() 会把「取不到」画成
  //   「还没有待办」，用户以为自己的待办被清空了，而 boot() 的 catch 永远走不到。
  //   待办列表是主数据 —— 失败就让它抛，由 boot 显示错误块。
  //
  // 进页面只取这一样。节次表（/planner/slots）与建议时段（/todo/suggest）
  //   只在点「放进时间表」时才需要：前者是一张静态表、后者要算未来 7 天的空档
  //   （服务端要读全部课程）。每次打开待办页都白拿这两样时，
  //   而大多数访问根本不排时间 —— 现在按需取，见 openPlace()。
  const tRes = await api("/todo/list");
  TODOS = (tRes && tRes.todos) || [];
}

/** 节次表按需加载一次（「放进时间表」的下拉要用它） */
let slotsLoading = false;
async function ensureSlots() {
  if (SLOTS.length || slotsLoading) return;
  slotsLoading = true;
  try {
    const rows = await api("/planner/slots");
    SLOTS = Array.isArray(rows) ? rows : [];
  } catch (e) {
    SLOTS = [];                     // 拉不到就留空，下拉显示「正在读取节次…」
  } finally {
    slotsLoading = false;
  }
}

/** 建议时段按需取一次：拉不到就不显示建议，**不要编一个**（建议错了比没有建议更糟）。 */
let suggestTried = false;
async function loadSuggest() {
  if (SUGGEST || suggestTried) return;
  suggestTried = true;              // 一次页面只试一次，失败就当没有建议
  try {
    SUGGEST = await api("/todo/suggest");
  } catch (e) {
    SUGGEST = null;
  }
}

/** 某一天已经被哪些安排占了（节次号 -> 名字）；取不到就当不知道，不灰任何一节 */
async function loadDayBusy(date) {
  if (!validISO(date)) return null;
  try {
    const res = await api(`/planner/timetable?start=${date}&end=${date}`);
    const map = new Map();
    for (const c of (res && res.courses) || []) {
      if (c && c.slot_order) map.set(Number(c.slot_order), c.name || "别的安排");
    }
    dayBusy.set(date, map);
    return map;
  } catch (e) {
    dayBusy.set(date, new Map());
    return null;
  }
}

async function refresh() {
  await loadAll();
  render();
}

/* ============================================================
   操作（行内 onclick 调的，必须挂全局）
   ============================================================ */

/** 新建 */
async function addTodo(title, due, note) {
  await api("/todo", {
    method: "POST",
    body: { title: title, due_date: due || "", note: note || "" },
  });
  await refresh();
}

/** 勾选 / 取消完成。撤销条给 6 秒：再点一下就把状态改回去。 */
async function toggleDone(id) {
  const t = TODOS.find((x) => x.id === id);
  if (!t) return;
  const next = !t.done;
  try {
    await api(`/todo/${id}`, { method: "PATCH", body: { done: next } });
    await refresh();
    const text = next ? `已完成「${t.title}」` : `「${t.title}」又放回没做完`;
    showUndo(text, async () => {
      try {
        await api(`/todo/${id}`, { method: "PATCH", body: { done: !next } });
        await refresh();
        toast("改回来了");
      } catch (e) {
        toast(/** @type {Error} */ (e).message || "改不回来，手动点一下", "error");
      }
    });
  } catch (e) {
    toast(/** @type {Error} */ (e).message || "改不了这条待办", "error");
  }
}

/* 删除：先从列表里收起来，6 秒后才真的发删除请求。
   撤销 = 把 id 从「待删」里拿掉再拉一次列表（服务端根本没动，所以连
   course_id 和「AI 记的」标记都原样回来）。见文件头第三条约束。

   这 6 秒的窗口如果被刷新 / 关标签页打断，删除**不能丢**：
   id 同时记进 localStorage（common.js 的 todoDelMark），
   任何一页下次加载时都会补发（todoDelFlush）。
   为什么不在 pagehide 里补发：实测卸载阶段的 fetch（含 keepalive）
   在渲染进程拆除时发不出去，写了也不生效。 */
function removeTodo(id) {
  const t = TODOS.find((x) => x.id === id);
  if (!t) return;
  if (placingId === id) placingId = 0;
  if (editingId === id) editingId = 0;
  pendingDel.add(id);
  if (typeof todoDelMark === "function") todoDelMark([id]);
  render();
  armDeleteUndo([t]);
}

function armDeleteUndo(items) {
  const ids = items.map((t) => t.id);
  const text = ids.length === 1 ? `已删除「${items[0].title}」` : `已删除 ${ids.length} 条`;
  showUndo(text, () => {
    for (const id of ids) pendingDel.delete(id);
    if (typeof todoDelUnmark === "function") todoDelUnmark(ids);
    refresh();
    toast("回来了");
  }, () => commitDelete(ids));
}

async function commitDelete(ids) {
  try {
    if (ids.length === 1) {
      await api(`/todo/${ids[0]}`, { method: "DELETE" });
    } else {
      await api("/todo/batch", { method: "POST", body: { ids: ids, action: "delete" } });
    }
    if (typeof todoDelUnmark === "function") todoDelUnmark(ids);
    for (const id of ids) pendingDel.delete(id);
  } catch (e) {
    // 删不掉就放回列表：宁可「没删成」，也不要让它从界面上凭空消失
    if (typeof todoDelUnmark === "function") todoDelUnmark(ids);
    for (const id of ids) pendingDel.delete(id);
    toast(/** @type {Error} */ (e).message || "删不掉这条待办", "error");
    refresh();
  }
}

/* ============================================================
   离开页面（见 removeTodo / commitDelete 的说明）
   ------------------------------------------------------------
   这里**不发请求**：卸载阶段的 fetch 发不出去。
   撤销窗口被刷新 / 关页打断时，删除会由 localStorage 里那条记录
   在下次任意一页加载时补上（common.js 的 todoDelFlush）。
   ============================================================ */

function openPlace(id) {
  placingId = id;
  editingId = 0;                 // 与「编辑」互斥：一次只展开一个表单
  placingPick = null;            // 用建议值
  render();

  /* 表单要两样东西：节次表（下拉的选项）和建议时段（默认落在哪一节）。
     两样都按需取；谁先到都先画一版，全到了再画一版。
     之后再按**建议的那一天**去查真实占用（下拉要灰掉已被占的节次）。 */
  const ensureBusy = () => {
    if (placingId !== id) return;
    const date = (SUGGEST && SUGGEST.date) || todayISO();
    if (dayBusy.has(date)) return;
    loadDayBusy(date).then(() => { if (placingId === id) render(); });
  };
  const refreshForm = () => {
    if (placingId !== id) return;
    render();
    ensureBusy();       // 建议可能刚换了日期，按新日期再查一次占用
  };
  Promise.all([ensureSlots(), loadSuggest()]).then(refreshForm);
  ensureBusy();         // 先用今天（或已知的建议）画一版，别让表单空着
}

function cancelPlace() {
  placingId = 0;
  placingPick = null;
  render();
}

/** 换日期：只刷新节次下拉与提示，不整页重绘（否则选择器会被关掉） */
async function onPlaceDate() {
  const dateEl = /** @type {HTMLInputElement|null} */ (document.getElementById("tp-date"));
  const slotEl = /** @type {HTMLSelectElement|null} */ (document.getElementById("tp-slot"));
  if (!dateEl || !slotEl) return;
  const date = dateEl.value || "";
  placingPick = { date: date, slot_order: Number(slotEl.value) || 0 };
  if (!validISO(date)) {
    slotEl.innerHTML = slotOptionsHtml("", placingPick.slot_order);
    updatePlaceHint();
    return;
  }
  if (!SLOTS.length) await ensureSlots();
  if (!dayBusy.has(date)) await loadDayBusy(date);
  const busy = busyOf(date);
  if (busy && busy.get(Number(placingPick.slot_order))) {
    const free = SLOTS.find((s) => !busy.get(Number(s.order_no)));
    placingPick.slot_order = free ? free.order_no : 0;
  }
  slotEl.innerHTML = slotOptionsHtml(date, placingPick.slot_order);
  updatePlaceHint();
}

async function confirmPlace(id) {
  const dateEl = /** @type {HTMLInputElement} */ (document.getElementById("tp-date"));
  const slotEl = /** @type {HTMLSelectElement} */ (document.getElementById("tp-slot"));
  if (!dateEl || !slotEl) return;
  const date = dateEl.value;
  const slot = Number(slotEl.value) || 0;
  placingPick = { date: date, slot_order: slot };

  // 日期留空时**不要**自己补一个今天 —— 那会让"放进星期三"变成"放进今天"，
  // 而且用户完全看不出来。直接拦住。
  if (!date) { toast("先选个日期", "error"); return; }
  if (!slot) { toast("先选第几节", "error"); return; }

  try {
    const res = await api(`/todo/${id}/place`, {
      method: "POST", body: { date: date, slot_order: slot },
    });
    placingId = 0;
    placingPick = null;
    dayBusy.delete(date);          // 这一天空档变了，下次重新查
    await refresh();
    toast(`已放进时间表：${(res && res.todo && res.todo.placed_label) || ""}`);
  } catch (e) {
    // 409（那个时间已经有别的安排）是最常见的：把话说清楚，不要只说"失败"
    toast(/** @type {Error} */ (e).message || "放不进去，换个时间试试", "error");
    render();                    // 保留表单，方便直接改
  }
}

/* ---------------- 编辑（改内容 / 说明 / 截止日期） ---------------- */

function openEdit(id) {
  editingId = id;
  placingId = 0;                 // 与「放进时间表」互斥
  placingPick = null;
  render();
}

function cancelEdit() {
  editingId = 0;
  render();
}

async function confirmEdit(id) {
  const titleEl = /** @type {HTMLInputElement} */ (document.getElementById("te-title"));
  const dueEl = /** @type {HTMLInputElement} */ (document.getElementById("te-due"));
  const noteEl = /** @type {HTMLInputElement} */ (document.getElementById("te-note"));
  if (!titleEl || !dueEl) return;

  const title = (titleEl.value || "").trim();
  // 空标题在服务端会被 422 挡住，但**不要在界面上先清空再报错** ——
  // 直接拦住，用户填的东西还在框里
  if (!title) { toast("内容不能为空", "error"); titleEl.focus(); return; }

  const bad = dateProblem(dueEl);
  if (bad) { toast(bad, "error"); dueEl.focus(); return; }

  try {
    // 只发这三个字段：PATCH 是局部更新，没传的字段服务端不会动
    await api(`/todo/${id}`, {
      method: "PATCH",
      body: { title: title, due_date: dueEl.value || "", note: (noteEl && noteEl.value) || "" },
    });
    editingId = 0;
    await refresh();
    toast("已保存");
  } catch (e) {
    toast(/** @type {Error} */ (e).message || "改不了，稍后再试", "error");
    render();                    // 保留表单，不要把用户刚敲的字丢掉
  }
}

/* ---------------- 批量 ---------------- */

function togglePicking() {
  picking = !picking;
  pickedIds.clear();
  editingId = 0;
  placingId = 0;
  placingPick = null;
  render();
}

function togglePick(id) {
  if (pickedIds.has(id)) pickedIds.delete(id);
  else pickedIds.add(id);
  render();
  // 整列表重绘会丢焦点：键盘用户连选几条时会「点到第二行就找不到光标」
  const again = /** @type {HTMLElement|null} */ (document.querySelector(`.todo-pick[data-pick="${id}"]`));
  if (again) again.focus();
}

function pickAll() {
  const open = visibleTodos().filter((t) => !t.done);
  if (open.length && open.every((t) => pickedIds.has(t.id))) {
    for (const t of open) pickedIds.delete(t.id);
  } else {
    for (const t of open) pickedIds.add(t.id);
  }
  render();
}

async function batchDone() {
  const ids = [...pickedIds];
  if (!ids.length) return;
  const n = ids.length;
  try {
    await api("/todo/batch", { method: "POST", body: { ids: ids, action: "done" } });
    pickedIds.clear();
    picking = false;
    await refresh();
    showUndo(`已把 ${n} 条标记完成`, async () => {
      try {
        await api("/todo/batch", { method: "POST", body: { ids: ids, action: "open" } });
        await refresh();
        toast("改回来了");
      } catch (e) {
        toast(/** @type {Error} */ (e).message || "改不回来，手动点一下", "error");
      }
    });
  } catch (e) {
    toast(/** @type {Error} */ (e).message || "批量改不了，稍后再试", "error");
  }
}

function batchRemove() {
  const ids = [...pickedIds];
  if (!ids.length) return;
  const items = ids
    .map((id) => TODOS.find((t) => t.id === id))
    .filter((t) => Boolean(t));
  pickedIds.clear();
  picking = false;
  for (const id of ids) pendingDel.add(id);
  if (typeof todoDelMark === "function") todoDelMark(ids);
  render();
  armDeleteUndo(items);
}

/* ---------------- 搜索 ---------------- */

function clearSearch() {
  KEY = "";
  const q = /** @type {HTMLInputElement|null} */ (document.getElementById("tf-q"));
  if (q) q.value = "";
  render();
}

/* ============================================================
   启动
   ============================================================ */

/* 有行内表单（编辑 / 放进时间表）展开时离开 → 弹浏览器原生确认。
   这两个表单都是「展开即改、没单独保存按钮就关闭页面会丢」的形态，
   所以只要展开就提醒，与时间表页的 isDirty 基线是同一类保护。 */
window.addEventListener("beforeunload", (e) => {
  if (editingId === 0 && placingId === 0) return;
  e.preventDefault();
  e.returnValue = "";   // 触发浏览器默认的「离开此网站？」确认
});

function bindForm() {
  const form = document.getElementById("todo-form");
  if (form) {
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const titleEl = /** @type {HTMLInputElement} */ (document.getElementById("tf-title"));
      const dueEl = /** @type {HTMLInputElement} */ (document.getElementById("tf-due"));
      const noteEl = /** @type {HTMLInputElement} */ (document.getElementById("tf-note"));
      const title = (titleEl.value || "").trim();
      if (!title) { toast("写点什么再添加", "error"); return; }
      const bad = dateProblem(dueEl);
      if (bad) { toast(bad, "error"); dueEl.focus(); return; }
      // 防重复提交：慢网下连按两次回车就是两条一模一样的待办，
      //   后端 POST /todo 不做去重。同页 confirmPlace / mnoteSave 都有这道闸。
      if (form.dataset.busy === "1") return;
      form.dataset.busy = "1";
      const btn = /** @type {HTMLButtonElement|null} */ (form.querySelector("button[type=submit]"));
      if (btn) btn.disabled = true;
      try {
        await addTodo(title, dueEl.value, noteEl ? noteEl.value : "");
        titleEl.value = "";
        dueEl.value = "";
        if (noteEl) noteEl.value = "";
        titleEl.focus();
      } catch (e) {
        toast(/** @type {Error} */ (e).message || "加不上，稍后再试", "error");
      } finally {
        form.dataset.busy = "";
        if (btn) btn.disabled = false;
      }
    });
  }

  const q = /** @type {HTMLInputElement|null} */ (document.getElementById("tf-q"));
  if (q) {
    q.addEventListener("input", () => {
      KEY = q.value || "";
      pickedIds.clear();          // 搜索变了，之前勾的就不算了，免得删掉看不见的行
      render();
    });
  }
}

async function boot() {
  renderTopbar("planner");       // 顶栏仍然高亮「学业规划」——待办是这一组里的子页
  bindForm();

  /* 上次没走完撤销窗口的删除（刷新 / 关标签页打断）：
     先挡住这几行，等 common.js 那边补发完再决定去留 —— 不能让它们
     闪着出现一下又消失。 */
  const left = typeof todoDelPending === "function" ? todoDelPending() : [];
  for (const id of left) pendingDel.add(id);

  try {
    await loadAll();
    render();
    /* 建议时段不在这里取：它要算未来 7 天的空档，而大多数访问只看一眼列表。
       点「放进时间表」时由 openPlace() 按需拉（见那里的说明）。 */
    if (left.length) {
      const p = (typeof todoDelFlushPromise !== "undefined") ? todoDelFlushPromise : null;
      Promise.resolve(p).then(() => {
        // 补发成功 = 服务端已经没有了；失败 = 如实放回来（刷新一次以库为准）
        for (const id of left) pendingDel.delete(id);
        refresh();
      });
    }
  } catch (e) {
    listEl.innerHTML = `<div class="alert error">${
      escapeHtml(/** @type {Error} */ (e).message || "加载失败，请稍后重试")}</div>`;
  }
}

boot();
