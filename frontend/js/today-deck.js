// @ts-check
/* 首页「今天」卡牌：一张卡、三个面（怎么过 / 待办 / 一句）。

 ## 为什么是一张卡里切，而不是三张并列
 三个面里每次只想看一个，并列会把首屏撑成两行 —— 首屏的下一屏就是功能卡，
 挤压之后用户要滚动才能看到「学业规划」，损失比多一个面大得多。

 ## 分工
 - 这里的 JS 只管**切面**和**待办面**；
 - 「怎么过」面由 js/today-card.js 渲染（课表 + 天气 + 步行），不要在这里重复实现；
 - 「一句」面由 js/daily-quote.js 渲染（每天一句，同一天不变）。

 ## 未登录
 「怎么过 / 待办」依赖登录，显示登录提示；「一句」不需要登录，照常能看 ——
 所以整张卡**不**因为未登录而隐藏（整块 hidden 时连鸡汤都看不到了）。
*/

/** 记住上次停在哪个面（同一台设备下次进来直接到那个面） */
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

/** 待办面：最多列 4 条未完成的，剩下的给一个「全部 N 条」入口 */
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
       这里只切前 4 条 —— 前端再排一次，两处口径迟早会不一致。 */
    const shown = all.slice(0, 4);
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

    const rest = all.length - shown.length;
    box.innerHTML = `
      <ul class="deck-todo-list">${items}</ul>
      <div class="deck-more">
        <span class="muted">${rest > 0 ? `还有 ${rest} 条没列出来` : `共 ${all.length} 条未完成`}</span>
        <a class="deck-more-link" href="todo.html">全部待办 →</a>
      </div>`;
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

  // 初始面：上次看过的那个；没记过就「怎么过」
  let init = "today";
  try {
    const last = localStorage.getItem(DECK_KEY);
    if (last && DECK_TABS.includes(last)) init = last;
  } catch (e) { /* 读不到就用默认 */ }
  deckShow(init);

  deckTodo();
})();
