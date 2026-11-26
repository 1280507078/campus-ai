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

const listEl = document.getElementById("todo-list");

/* ============================================================
   小工具
   ============================================================ */

function todayISO(d) {
  const x = d || new Date();
  const p = (n) => (n < 10 ? "0" : "") + n;
  return x.getFullYear() + "-" + p(x.getMonth() + 1) + "-" + p(x.getDate());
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

/* ============================================================
   渲染
   ============================================================ */

/*「放进时间表」的行内表单。日期/节次默认用后端给的**建议**（它知道用户的空档）。
*/
function placeFormHtml(t) {
  const pick = placingPick || {
    date: (SUGGEST && SUGGEST.date) || todayISO(),
    slot_order: (SUGGEST && SUGGEST.slot_order) || (SLOTS[0] && SLOTS[0].order_no) || 0,
  };
  // 选项写节次表里的 label，不写「第 order_no 节」：order_no 是排序序号，
  //   第 3 行是「第一节」，直接拼会和课表格子里的叫法对不上。
  const opts = SLOTS.map((s) => {
    const name = String(s.label || "").trim() || `第 ${s.order_no} 节`;
    return `<option value="${s.order_no}"${s.order_no === pick.slot_order ? " selected" : ""}>`
      + `${escapeHtml(name)}　${escapeHtml(s.start)}-${escapeHtml(s.end)}</option>`;
  }).join("");

  const tip = SUGGEST && SUGGEST.reason
    ? `<p class="tp-tip">${icon("sparkle", 14)}<span>${escapeHtml(SUGGEST.reason)}</span></p>`
    : "";

  return `<div class="todo-place">
    <div class="tp-row">
      <span class="tp-field">
        <label for="tp-date">日期</label>
        <input id="tp-date" type="date" value="${pick.date}" />
      </span>
      <span class="tp-field">
        <label for="tp-slot">节次</label>
        <select id="tp-slot">${opts}</select>
      </span>
      <button class="btn sm" type="button" onclick="confirmPlace(${t.id})">确定放进时间表</button>
      <button class="btn ghost sm" type="button" onclick="cancelPlace()">取消</button>
    </div>
    ${tip}
  </div>`;
}

/*「编辑」的行内表单：改内容与截止日期。

  **只能改这两样**：标题 / 截止日期。时间（第几节）不在这里改 ——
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
    <p class="te-tip muted">截止日期留空就是「没有截止」；要改上课时间请去时间表页改那条活动。</p>
  </div>`;
}

function rowHtml(t) {
  const editing = editingId === t.id;
  return `<div class="todo-item${t.done ? " is-done" : ""}">
    <button class="todo-check" type="button" role="checkbox" aria-checked="${t.done}"
            aria-label="${t.done ? "取消完成" : "标记完成"}：${escapeHtml(t.title)}"
            onclick="toggleDone(${t.id})">${icon("check", 14)}</button>
    <div class="todo-body">
      ${editing ? editFormHtml(t) : `<div class="todo-title">${escapeHtml(t.title)}${
        t.source === "agent"
          ? `<span class="todo-src" title="这条是你在学业规划里说了一句，它替你记下来的">AI 记的</span>`
          : ""}</div>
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

function render() {
  const open = TODOS.filter((t) => !t.done);
  const done = TODOS.filter((t) => t.done);

  if (!TODOS.length) {
    listEl.innerHTML = `<div class="empty">
        <div class="e-ico">${icon("inbox", 40)}</div>
        <p>还没有待办。</p>
        <p class="muted">在上面加一条；也可以去 <a href="plan.html">学业规划</a> 说一句
          「记一下，下周三之前交形策论文」—— 它会替你抽出日期记下来。</p>
      </div>`;
    return;
  }

  const openHtml = open.length
    ? `<div class="todo-group">${open.map(rowHtml).join("")}</div>`
    : `<p class="todo-done-all muted">${icon("check", 14)} 都做完了，剩下的时间交给你。</p>`;

  const doneHtml = done.length
    ? `<details class="todo-done-box">
        <summary>已完成的（${done.length}）</summary>
        <div class="todo-group">${done.map(rowHtml).join("")}</div>
      </details>`
    : "";

  listEl.innerHTML = openHtml + doneHtml;
}

/* ============================================================
   数据
   ============================================================ */

async function loadAll() {
  // 不能把失败吞成空数组：render() 会把「取不到」画成
  //   「还没有待办」，用户以为自己的待办被清空了，而 boot() 的 catch 永远走不到。
  //   待办列表是主数据 —— 失败就让它抛，由 boot 显示错误块。
  //   节次表只影响「放进时间表」那个下拉，拉不到不该让整个列表打不开。
  const [tRes, sRes] = await Promise.all([
    api("/todo/list"),
    api("/planner/slots").catch(() => []),
  ]);
  TODOS = (tRes && tRes.todos) || [];
  SLOTS = Array.isArray(sRes) ? sRes : [];
}

/** 建议时段单独取：拉不到就不显示建议，**不要编一个**（建议错了比没有建议更糟）。 */
async function loadSuggest() {
  try {
    SUGGEST = await api("/todo/suggest");
  } catch (e) {
    SUGGEST = null;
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
async function addTodo(title, due) {
  await api("/todo", { method: "POST", body: { title: title, due_date: due || "" } });
  await refresh();
}

/** 勾选 / 取消完成 */
async function toggleDone(id) {
  const t = TODOS.find((x) => x.id === id);
  if (!t) return;
  try {
    await api(`/todo/${id}`, { method: "PATCH", body: { done: !t.done } });
    await refresh();
  } catch (e) {
    toast(/** @type {Error} */ (e).message || "改不了这条待办", "error");
  }
}

/** 删除。⚠️ 不会连带删掉它放进时间表的那条活动（那已经是时间表的安排了）。 */
async function removeTodo(id) {
  try {
    await api(`/todo/${id}`, { method: "DELETE" });
    if (placingId === id) placingId = 0;
    await refresh();
    toast("已删除");
  } catch (e) {
    toast(/** @type {Error} */ (e).message || "删不掉这条待办", "error");
  }
}

function openPlace(id) {
  placingId = id;
  editingId = 0;                 // 与「编辑」互斥：一次只展开一个表单
  placingPick = null;            // 用建议值
  if (!SUGGEST) loadSuggest().then(render);
  render();
}

function cancelPlace() {
  placingId = 0;
  placingPick = null;
  render();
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
    await refresh();
    toast(`已放进时间表：${(res && res.todo && res.todo.placed_label) || ""}`);
  } catch (e) {
    // 409（那个时间已经有别的安排）是最常见的：把话说清楚，不要只说"失败"
    toast(/** @type {Error} */ (e).message || "放不进去，换个时间试试", "error");
    render();                    // 保留表单，方便直接改
  }
}

/* ---------------- 编辑（改内容 / 截止日期） ---------------- */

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
  if (!titleEl || !dueEl) return;

  const title = (titleEl.value || "").trim();
  // 空标题在服务端会被 422 挡住，但**不要在界面上先清空再报错** ——
  // 直接拦住，用户填的东西还在框里
  if (!title) { toast("内容不能为空", "error"); titleEl.focus(); return; }

  try {
    // 只发这两个字段：PATCH 是局部更新，没传的字段服务端不会动
    await api(`/todo/${id}`, {
      method: "PATCH",
      body: { title: title, due_date: dueEl.value || "" },
    });
    editingId = 0;
    await refresh();
    toast("已保存");
  } catch (e) {
    toast(/** @type {Error} */ (e).message || "改不了，稍后再试", "error");
    render();                    // 保留表单，不要把用户刚敲的字丢掉
  }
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
  if (!form) return;
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const titleEl = /** @type {HTMLInputElement} */ (document.getElementById("tf-title"));
    const dueEl = /** @type {HTMLInputElement} */ (document.getElementById("tf-due"));
    const title = (titleEl.value || "").trim();
    if (!title) { toast("写点什么再添加", "error"); return; }
    // 防重复提交：慢网下连按两次回车就是两条一模一样的待办，
    //   后端 POST /todo 不做去重。同页 confirmPlace / mnoteSave 都有这道闸。
    if (form.dataset.busy === "1") return;
    form.dataset.busy = "1";
    const btn = /** @type {HTMLButtonElement|null} */ (form.querySelector("button[type=submit]"));
    if (btn) btn.disabled = true;
    try {
      await addTodo(title, dueEl.value);
      titleEl.value = "";
      dueEl.value = "";
      titleEl.focus();
    } catch (e) {
      toast(/** @type {Error} */ (e).message || "加不上，稍后再试", "error");
    } finally {
      form.dataset.busy = "";
      if (btn) btn.disabled = false;
    }
  });
}

async function boot() {
  renderTopbar("planner");       // 顶栏仍然高亮「学习规划」——待办是这一组里的子页
  bindForm();
  try {
    await loadAll();
    render();
    loadSuggest().then(render);  // 建议慢一点没关系，不挡住列表
  } catch (e) {
    listEl.innerHTML = `<div class="alert error">${
      escapeHtml(/** @type {Error} */ (e).message || "加载失败，请稍后重试")}</div>`;
  }
}

boot();
