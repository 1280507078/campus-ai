// @ts-check
/* 心情日历：每个格子代表一天，点击格子记录一个表情。不依赖测评问卷。与「测评分数」日历的区别：早前版本根据测评分数为格子着色，存在用户参与度低的问题。改为「自己点心情」后，用户可每日点击记录，提高日历使用密度。分数曲线已移至「情绪测评」页（js/quiz/quiz-history.js）。心情记录与量表分数分开显示。未记录的日子保留空白，不绘制任何占位色。每日记录采用覆盖方式（后端 PUT 操作为 upsert），同一天多次记录只保留最后一次。翻月时无需重新请求数据，仅进行本地重绘。不允许记录未来日期的心情（后端也进行拦截）。星期从周一开始 */

/** 当前显示的年月（m 从 0 起） */
let mcalRange = null;
/** @type {Object<string,string>} day -> mood key */
let mcalByDay = {};
/** 正在编辑哪一天（"YYYY-MM-DD"） */
let mcalTarget = "";
/** 最近一次在日历上选中的日期：关掉面板也保留，心情记录跟着它走 */
let mcalPicked = "";

/**
 * 生成一个月的格子（纯函数，测试可直接调）。
 * @param {number} y 年
 * @param {number} m 月（0 起）
 * @param {Object<string,string>} byDay day -> mood key
 * @param {string} todayIso 今天的 "YYYY-MM-DD"
 * @returns {{lead:number, cells:{day:number, iso:string, mood:string|null, isToday:boolean, future:boolean}[]}}
 */
function moodMonthCells(y, m, byDay, todayIso) {
  const total = new Date(y, m + 1, 0).getDate();
  // getDay()：周日 = 0；日历第一列是周一，所以 (getDay()+6)%7
  const lead = (new Date(y, m, 1).getDay() + 6) % 7;
  const cells = [];
  for (let d = 1; d <= total; d++) {
    const iso = `${y}-${String(m + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
    cells.push({
      day: d,
      iso,
      mood: byDay[iso] || null,
      isToday: iso === todayIso,
      future: iso > todayIso,
    });
  }
  return { lead, cells };
}

/** 渲染日历本体 */
function renderMoodCalendar() {
  const box = document.getElementById("tr-cal");
  if (!box || !mcalRange) return;
  const { y, m } = mcalRange;
  const todayIso = moodIso(new Date());
  const monthEl = document.getElementById("cal-month");
  if (monthEl) monthEl.textContent = `${y} 年 ${m + 1} 月`;

  const { lead, cells } = moodMonthCells(y, m, mcalByDay, todayIso);

  let html = "";
  for (let i = 0; i < lead; i++) {
    html += `<div class="mcal-cell is-blank" aria-hidden="true"></div>`;
  }
  let marked = 0;
  for (const c of cells) {
    const meta = c.mood ? moodMeta(c.mood) : null;
    if (meta) marked++;
    const cls = [
      "mcal-cell",
      meta ? "has-mood" : "",
      c.isToday ? "is-today" : "",
      c.future ? "is-future" : "",
      // 选中的日期（默认为当天）的心情记录显示为该日期的心情
      c.iso === (mcalPicked || todayIso) ? "is-picked" : "",
    ].filter(Boolean).join(" ");
    const label = `${m + 1} 月 ${c.day} 日，${meta ? meta.label : "还没有记录"}`;
    // 无记录 = 表情槽留白（**不画灰点**：31 天 31 个点，看着像日期上沾了灰）
    const face = meta
      ? `<img src="${meta.img}" alt="" width="44" height="44" loading="lazy" draggable="false" />`
      : "";
    html += `<button type="button" class="${cls}" data-day="${c.iso}"
      aria-label="${label}" title="${label}"
      aria-pressed="${c.iso === (mcalPicked || todayIso) ? "true" : "false"}"
      ${c.future ? " disabled" : ""}>
      <span class="mcal-num">${c.day}</span><span class="mcal-face">${face}</span></button>`;
  }

  box.innerHTML = `
    <div class="mcal-week">${["一", "二", "三", "四", "五", "六", "日"]
      .map((w) => `<span>${w}</span>`).join("")}</div>
    <div class="mcal-grid">${html}</div>
    ${marked ? "" : `<p class="mcal-hint">${cells.some((c) => !c.future)
      ? "这个月还没有记录。点下面那颗按钮，选一下今天的心情。"
      /* 翻到未来的月份时说「还没有记录」是错的：那个月一天都还没到。
         按钮记的仍是今天（mcalPicked 默认今天），所以把这点写清楚。 */
      : "这个月还没到；点下面那颗按钮，记的是今天。"}</p>`}`;

  // 月份下面那句「这个月记下了 N 天」：只报数量，不对心情做任何评价
  const sub = document.getElementById("mcal-sub");
  if (sub) sub.textContent = marked ? `这个月记下了 ${marked} 天` : "";

  wireMoodCells();
}

/* 点击格子选中该日期，不弹出记录面板。点击日期直接跳转到该日期（格子高亮，下方心情记录切换到该日期）。心情记录通过底部按钮进行，点击格子弹出面板时，查看前几天的心情记录会被阻塞，需先关闭面板 */
function wireMoodCells() {
  const box = document.getElementById("tr-cal");
  if (!box) return;
  box.querySelectorAll(".mcal-cell[data-day]").forEach((el) => {
    el.addEventListener("click", () => {
      if (el.hasAttribute("disabled")) return;
      pickMoodDay(el.getAttribute("data-day") || "");
    });
  });
}

/** 选中某一天：高亮 + 同步心情记录的日期 + 换底部按钮文案 */
function pickMoodDay(day) {
  if (!day) return;
  mcalPicked = day;
  document.querySelectorAll(".mcal-cell[data-day]").forEach((el) => {
    const on = el.getAttribute("data-day") === day;
    el.classList.toggle("is-picked", on);
    el.setAttribute("aria-pressed", on ? "true" : "false");
  });
  // 心情记录的日期与日历选中的日期同步：点击 11-03 的格子，下方「心情记录」切换到 11-03
  if (typeof mnotePickDay === "function") mnotePickDay(day);
  paintMoodCta();
}

const MSHEET_LABEL = (iso) => {
  const todayIso = moodIso(new Date());
  if (iso === todayIso) return "今天的心情";
  const d = new Date(iso + "T00:00:00");
  if (isNaN(d.getTime())) return "记录心情";
  return `${d.getMonth() + 1} 月 ${d.getDate()} 日的心情`;
};

/** 打开选择面板（不给 day 就默认今天） */
function openMoodSheet(day) {
  const sheet = document.getElementById("mood-sheet");
  if (!sheet) return;
  mcalTarget = day || moodIso(new Date());
  mcalPicked = mcalTarget;
  // 心情记录的日期与日历选中的日期同步：点击 11-03 的格子，下方「心情记录」切换到 11-03
  if (typeof mnotePickDay === "function") mnotePickDay(mcalTarget);
  // 格子上标出「就是这天」：不然用户只看到日期文字变了，不知道跟日历有关
  // aria-pressed 要跟类一起改，否则读屏软件还停留在上一格
  document.querySelectorAll(".mcal-cell[data-day]").forEach((el) => {
    const on = el.getAttribute("data-day") === mcalTarget;
    el.classList.toggle("is-picked", on);
    el.setAttribute("aria-pressed", on ? "true" : "false");
  });

  // 保存失败时界面显示红字，该红字在 catch 块中设置，不随删除操作清除，导致下次打开面板时红字仍显示，影响界面状态表现。
  const errBox = document.getElementById("mood-sheet-err");
  if (errBox) errBox.textContent = "";

  const title = document.getElementById("mood-sheet-title");
  if (title) title.textContent = MSHEET_LABEL(mcalTarget);

  const cur = mcalByDay[mcalTarget] || "";
  const opts = document.getElementById("mood-opts");
  if (opts) {
    opts.innerHTML = MOODS.map((mo) => `
      <button type="button" class="mood-opt${mo.key === cur ? " is-on" : ""}"
              data-mood="${mo.key}" role="radio" aria-checked="${mo.key === cur}">
        <img src="${mo.img}" alt="" width="46" height="46" loading="lazy" draggable="false" />
        <span>${mo.label}</span>
      </button>`).join("");
  }

  const del = document.getElementById("mood-clear");
  if (del) del.hidden = !cur;

  sheet.hidden = false;
  lockPageScroll();
  // 焦点给面板本身，不要给第一个表情：直接用键盘的人不会想「先按一次 Tab 跳过」
  const panel = sheet.querySelector(".mood-sheet-box");
  if (panel instanceof HTMLElement) panel.focus();
}

function closeMoodSheet() {
  const sheet = document.getElementById("mood-sheet");
  if (!sheet) return;
  const wasOpen = !sheet.hidden;
  sheet.hidden = true;
  unlockPageScroll();
  mcalTarget = "";
  // 关闭操作需将焦点返回至触发关闭的按钮。仅使用 hidden 属性隐藏元素会导致焦点跳转至 <body> 元素，键盘用户需完整 tab 至页面末尾才能返回原位置。
  const cta = document.getElementById("mood-cta");
  if (wasOpen && cta && typeof cta.focus === "function") cta.focus();
}

/** 选了一个心情 -> 存 -> 重绘 */
async function pickMood(key) {
  const day = mcalTarget;
  if (!day) return;
  const opts = document.getElementById("mood-opts");
  if (opts) opts.classList.add("is-busy");
  try {
    await api("/emotion/mood", {
      method: "PUT",
      body: JSON.stringify({ day, mood: key }),
    });
    mcalByDay[day] = key;
    closeMoodSheet();
    renderMoodCalendar();
    paintMoodCta();
  } catch (e) {
    const err = document.getElementById("mood-sheet-err");
    if (err) err.textContent = "没存上，再试一次：" + (/** @type {Error} */ (e).message || "");
  } finally {
    if (opts) opts.classList.remove("is-busy");
  }
}

/** 撤掉某一天（点错了）。走 DELETE，不是把 mood 存成空串。 */
async function clearMood() {
  const day = mcalTarget;
  if (!day) return;
  try {
    await api(`/emotion/mood?day=${encodeURIComponent(day)}`, { method: "DELETE" });
    delete mcalByDay[day];
    closeMoodSheet();
    renderMoodCalendar();
    paintMoodCta();
  } catch (e) {
    const err = document.getElementById("mood-sheet-err");
    if (err) err.textContent = "没删掉，再试一次：" + (/** @type {Error} */ (e).message || "");
  }
}

/** 底部大按钮的文案内容依据当前选中的日期变化（默认为当天）。选中日志记录后显示格式为「11 月 3 日：开心（点一下改）」；未记录时显示「记录 11 月 3 日的心情」。 */
function paintMoodCta() {
  const btn = document.getElementById("mood-cta");
  const hint = document.getElementById("mood-cta-hint");
  if (!btn) return;
  const todayIso = moodIso(new Date());
  const day = mcalPicked || todayIso;
  const isToday = day === todayIso;
  const meta = moodMeta(mcalByDay[day] || "");
  const label = isToday ? "今天" : mcalDayShort(day);
  btn.textContent = meta
    ? `${label}：${meta.label}（点一下改）`
    : (isToday ? "记录今天的心情" : `记录 ${label}的心情`);
  if (hint) {
    hint.textContent = meta
      ? ""
      : (isToday ? "一天点一次就够；改了会覆盖，不会多出一条。"
                 : "给选中的这天补一条；点日历换一天，再点按钮记那天。");
  }
}

/** 「11 月 3 日」——底部按钮用，比完整星期短，窄屏也放得下 */
function mcalDayShort(iso) {
  const d = new Date(iso + "T00:00:00");
  if (isNaN(d.getTime())) return iso;
  return `${d.getMonth() + 1} 月 ${d.getDate()} 日`;
}

/** 拉心情数据（一次取够，翻月不重请求） */
async function loadMoods(days) {
  const res = await api(`/emotion/moods?days=${days || 400}`);
  const by = {};
  ((res && res.items) || []).forEach((it) => {
    if (it && it.day && it.mood) by[it.day] = it.mood;
  });
  mcalByDay = by;
  if (!mcalRange) {
    const now = new Date();
    mcalRange = { y: now.getFullYear(), m: now.getMonth() };
  }
  renderMoodCalendar();
  paintMoodCta();
}

(function wireMoodCalendar() {
  const prev = document.getElementById("cal-prev");
  const next = document.getElementById("cal-next");
  const shift = (delta) => {
    if (!mcalRange) return;
    const d = new Date(mcalRange.y, mcalRange.m + delta, 1);
    mcalRange = { y: d.getFullYear(), m: d.getMonth() };
    renderMoodCalendar();
  };
  if (prev) prev.addEventListener("click", () => shift(-1));
  if (next) next.addEventListener("click", () => shift(1));

  const sheet = document.getElementById("mood-sheet");
  if (sheet) {
    // 点遮罩关闭（点面板内部不关）
    sheet.addEventListener("click", (ev) => {
      if (ev.target === sheet) closeMoodSheet();
    });
    sheet.querySelectorAll("[data-close]").forEach((b) => {
      b.addEventListener("click", closeMoodSheet);
    });
    const opts = document.getElementById("mood-opts");
    if (opts) {
      opts.addEventListener("click", (ev) => {
        const btn = /** @type {HTMLElement} */ (ev.target).closest("[data-mood]");
        if (btn) pickMood(btn.getAttribute("data-mood") || "");
      });
    }
    const clear = document.getElementById("mood-clear");
    if (clear) clear.addEventListener("click", clearMood);
    document.addEventListener("keydown", (ev) => {
      if (sheet.hidden) return;
      if (ev.key === "Escape") { closeMoodSheet(); return; }
      // 焦点陷阱：面板写着 aria-modal="true"，却没有把
      //   Tab 关在里面 —— 键盘用户会一路走到遮罩下面的日历和记录框上。
      if (ev.key !== "Tab") return;
      const items = sheet.querySelectorAll(
        'button:not([disabled]), [href], input:not([disabled]), ' +
        'select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])');
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      const act = document.activeElement;
      const inSheet = act && sheet.contains(act);
      if (ev.shiftKey) {
        if (!inSheet || act === first || act === sheet.querySelector(".mood-sheet-box")) {
          ev.preventDefault();
          /** @type {HTMLElement} */ (last).focus();
        }
      } else if (act === last) {
        ev.preventDefault();
        /** @type {HTMLElement} */ (first).focus();
      }
    });
  }

  const cta = document.getElementById("mood-cta");
  // 按钮记录当前选中的日期，点击日期格子仅选择日期，不再弹出面板。
  if (cta) cta.addEventListener("click", () => openMoodSheet(mcalPicked || ""));
})();
