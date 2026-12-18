// @ts-check
/*
 * 首页「今天」卡牌包含三个面：如何度过 / 待办事项 / 一句名言。采用单卡切换而非三卡并列设计，原因是三个面中每次仅需查看一个，并列布局将首屏扩展为两行，导致用户需滚动查找「学业规划」功能卡，增加操作负担。
 *
 * 分工说明：
 * - JS 负责切面和待办面逻辑；
 * - 「如何度过」面由 js/today-card.js 渲染，包含课表、天气和步行信息；
 * - 「一句」面由 js/daily-quote.js 渲染，每日一句且同日不变。
 *
 * 未登录状态处理：
 * - 「如何度过」和「待办事项」依赖登录，未登录时显示登录提示；
 * - 「一句」面无需登录，正常显示；
 * - 整张卡不因未登录而隐藏，避免用户无法查看名言。
 */

/** 记录上次停留在卡牌的哪个面，同一设备下次访问时直接跳转至该面。 */
const DECK_KEY = "home-deck-tab";
const DECK_TABS = ["today", "todo", "quote"];

function deckPanes() {
  return {
    today: document.getElementById("today-card"),
    todo: document.getElementById("pane-todo"),
    quote: document.getElementById("pane-quote"),
  };
}

/**
 * 切过去的那一面放一次入场（淡入 + 上浮 3px，见 style.css 的 deckIn）。
 * 首屏那一次不播：卡片本身已经在跑 rise-in，再叠一层就是重影。
 */
let deckPainted = false;

/** @param {HTMLElement|null|undefined} pane */
function deckEnter(pane) {
  if (!pane || !deckPainted) return;
  pane.classList.remove("is-swap");
  /* 读一次布局把「移除类名」落到样式上，否则同一帧里再加回来不会重播 */
  void pane.offsetWidth;
  pane.classList.add("is-swap");
}

/**
 * 切到某个面。
 * @param {string} name today | todo | quote
 * @param {boolean} [focusTab] 键盘切换时把焦点也移过去（鼠标点击不用）
 */
function deckShow(name, focusTab) {
  if (!DECK_TABS.includes(name)) return;
  const panes = deckPanes();
  DECK_TABS.forEach((k) => {
    const tab = document.getElementById("tab-" + k);
    const pane = panes[/** @type {keyof typeof panes} */ (k)];
    const on = k === name;
    if (tab) {
      tab.classList.toggle("is-on", on);
      tab.setAttribute("aria-selected", on ? "true" : "false");
      tab.tabIndex = on ? 0 : -1;
      if (on && focusTab) tab.focus();
    }
    if (pane) {
      pane.hidden = !on;
      if (on) deckEnter(pane);
    }
  });
  deckPainted = true;
  try { localStorage.setItem(DECK_KEY, name); } catch (e) { /* 隐私模式：记不住就算了 */ }
}

/** 待办面：列出未完成的（最多 20 条），超过 3 条时由 deck-fold.js 收口 */
async function deckTodo() {
  const box = document.getElementById("deck-todo");
  if (!box) return;

  if (typeof getUser !== "function" || !getUser()) {
    box.innerHTML = `
      <div class="deck-empty">
        <p>登录后这里会列出你还没做完的事。</p>
        <p><a class="btn sm" href="login.html">去登录</a></p>
      </div>`;
    return;
  }

  try {
    const res = await api("/todo/list?status=open");
    const all = (res && res.todos) || [];
    if (!all.length) {
      box.innerHTML = `
        <div class="deck-empty">
          <p>手上没有未完成的待办。</p>
          <p class="muted" style="font-size:13px;">想到什么先记下来，定了时间再放进时间表。</p>
          <p><a class="btn sm ghost" href="todo.html">去记一条</a></p>
        </div>`;
      return;
    }

    /* 排序交给后端（_sort_key 已经按「今天到期 → 有截止 → 没有截止 → 创建时间」排好），
       前端不再排第二次。这里给足 20 条，收不收由 deck-fold.js 按条数决定 ——
       只切 4 条的话，「显示完整」展开后还是 4 条，按钮就成了摆设。
       20 条是上限：再多就超出「扫一眼」的范围，剩下的去待办页看。 */
    const CAP = 20;
    const shown = all.slice(0, CAP);
    const today = todayStr();
    const items = shown.map((t) => {
      const due = t.due_date || "";
      // 只有「今天到期」才标黄：所有日期都染色等于没重点
      const cls = due && due === today ? " is-today" : "";
      const dueTxt = due ? (due === today ? "今天到期" : due.slice(5) + " 截止") : "";
      return `<li class="deck-todo-item">
        <span class="deck-todo-dot" aria-hidden="true"></span>
        <span class="deck-todo-title">${escapeHtml(t.title)}</span>
        ${dueTxt ? `<span class="deck-todo-due${cls}">${escapeHtml(dueTxt)}</span>` : ""}
      </li>`;
    }).join("");

    box.innerHTML = `<ul class="deck-todo-list">${items}</ul>`;
    /* 这一面只留「显示完整 / 收起」，不再写「还有 N 条」，也不挂「全部待办」：
       待办页在顶栏就能进，卡里多一行会把折叠的手势冲淡。 */
  } catch (e) {
    box.innerHTML = `<p class="muted" style="margin:0;">待办暂时取不到，<a href="todo.html">去待办页看看</a>。</p>`;
  }
}

/** 本地日期 "YYYY-MM-DD"（不能用 toISOString：东八区晚上 8 点后会算成第二天） */
function todayStr() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

(function wireDeck() {
  const head = document.getElementById("today-deck");
  if (!head) return;

  head.querySelectorAll("[data-deck]").forEach((tab) => {
    tab.addEventListener("click", () => deckShow(tab.getAttribute("data-deck") || "today"));
  });

  /* 键盘：左右键在三个面之间移动（tabs 的标准交互）。
     不处理 Home/End —— 只有三个面，多这两个键没有实际收益。 */
  head.addEventListener("keydown", (ev) => {
    const active = document.activeElement;
    const cur = active && active.id ? DECK_TABS.indexOf(active.id.replace("tab-", "")) : -1;
    if (cur < 0) return;
    if (ev.key === "ArrowRight" || ev.key === "ArrowLeft") {
      ev.preventDefault();
      const next = (cur + (ev.key === "ArrowRight" ? 1 : -1) + DECK_TABS.length) % DECK_TABS.length;
      deckShow(DECK_TABS[next], true);
    }
  });

  // 初始显示上次查看的面，若未记录则默认显示「如何度过」面。
  let init = "today";
  try {
    const last = localStorage.getItem(DECK_KEY);
    if (last && DECK_TABS.includes(last)) init = last;
  } catch (e) { /* 读不到就用默认 */ }
  deckShow(init);

  deckTodo();
})();
