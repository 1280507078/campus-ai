// @ts-check
/* 心情日历：一格一天，点了就记一个表情（不依赖测评问卷）。

 ## 和「测评分数」那套日历的区别
 早前这里按**测评分数**给格子涂三档颜色。问题很实在：做一次问卷要 8 道题，
 大多数人一周都不会做一次，日历长期是一片空白。改成「自己点心情」之后，
 每天点一下即可 —— 这才是日历该有的密度。分数曲线不在这页：
 起跟着「测评明细」一起搬到「情绪测评」页（js/quiz/quiz-history.js），
 心情和量表分数不该同屏。

 ## 几个刻意的决定
 1. **没记录的日子留白**，不画任何占位色：涂灰会被看成「这天心情一般」。
 2. **一天一条**，改就是覆盖（后端 PUT 是 upsert）。同一天点两次不会出现两个脸。
 3. **翻月不重新请求**：一次取 400 天，翻页只做本地重绘。
 4. **不能给未来记心情**：还没过完的一天不该被先定义（后端也挡了）。
 5. 星期从**周一**起（和原先的日历一致，国内日历习惯）。
*/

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
      // 选中的那天（默认今天）：心情记录写的就是它，格子上要看得出来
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

/* 点格子 = **选中那一天**，不弹记录面板。

 需求：点日期就直接跳到那一天（格子高亮、下面的心情记录跟着换到那天），
 记心情统一走底部那颗大按钮 —— 原先一点格子就弹面板，想翻看前几天
 记过什么会被面板挡住，得先关掉才能看。
*/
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
  // 心情记录的日期跟着日历点的那天走：点 11-03 的格子，下面「心情记录」
  // 也切到 11-03 —— 否则看那天写了什么还得再手动改一次日期。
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
  // 心情记录的日期跟着日历点的那天走：点 11-03 的格子，下面「心情记录」
  // 也切到 11-03 —— 否则看完那天的心情还得再手动改一次日期。
  if (typeof mnotePickDay === "function") mnotePickDay(mcalTarget);
  // 格子上标出「就是这天」：不然用户只看到日期文字变了，不知道跟日历有关
  // aria-pressed 要跟类一起改，否则读屏软件还停留在上一格
  document.querySelectorAll(".mcal-cell[data-day]").forEach((el) => {
    const on = el.getAttribute("data-day") === mcalTarget;
    el.classList.toggle("is-picked", on);
    el.setAttribute("aria-pressed", on ? "true" : "false");
  });

  // 上一次保存失败的红字要清掉：它原先只在 catch 里写
  //   从不删除，下次打开面板还挂着，看起来像"这次一点就失败了"。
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
  document.body.classList.add("sheet-open");
  // 焦点给面板本身，不要给第一个表情：直接用键盘的人不会想「先按一次 Tab 跳过」
  const panel = sheet.querySelector(".mood-sheet-box");
  if (panel instanceof HTMLElement) panel.focus();
}

function closeMoodSheet() {
  const sheet = document.getElementById("mood-sheet");
  if (!sheet) return;
  const wasOpen = !sheet.hidden;
  sheet.hidden = true;
  document.body.classList.remove("sheet-open");
  mcalTarget = "";
  // 关闭要把焦点还给打开它的按钮：只 hidden 的话焦点
  //   掉回 <body>，键盘用户要从头 Tab 一整页才能回来。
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

/** 底部大按钮的文案：跟着**当前选中的那天**走（默认今天）。
 *  选中日志过 -> 「11 月 3 日：开心（点一下改）」；没记过 -> 「记录 11 月 3 日的心情」 */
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
  // 按钮记的是**当前选中的那天**（点格子只是选日期，不再弹面板）
  if (cta) cta.addEventListener("click", () => openMoodSheet(mcalPicked || ""));
})();
