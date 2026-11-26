// @ts-check
/* 首页「今天怎么过」卡片：今天几节课 → 下一节在哪、**几点出门** → 有雨带伞。

 ## 数据全部来自真实来源，一个字都不编
   课表   `/api/planner/timetable?start=今天&end=今天`（登录用户自己的课）
   天气   `/api/map/weather`（后端高德 + GLM）；后端拿不到就退浏览器直查 Open-Meteo
   步行   `campus-graph.js` 的 `planCampusRoute()`（自建路网 + Dijkstra，纯前端、不发请求）

 ## 三个刻意的取舍
 1. **不猜「你在哪」**：出发地是一个下拉（默认图书馆，和地图页的默认出发点一致），
    选过之后存在 localStorage。项目早已删掉浏览器定位，这里也不往回加。
 2. **算不出来就少说一句**：教学楼匹配不到点位、或路网里两点不连通时，
    **不显示**步行时间与出门建议，只显示时间和地点 —— 而不是编一个分钟数出来。
 3. **余量要说清楚**：出门时间 = 上课时间 − 步行 − 5 分钟余量，文案里写明这 5 分钟，
    免得用户以为那是精确的步行耗时。

 与情绪模块无关：这是一张**事实卡**（几点、在哪、走多久），不做任何判断或安慰。
*/

/** 出发地存这里（浏览器级偏好，和 theme 一样不属于账号数据） */
const TODAY_ORIGIN_KEY = "today_origin";
/** 默认出发地：与地图页「起点留空」时的默认一致，避免两处说法不一样 */
const TODAY_ORIGIN_DEFAULT = "图书馆";
/** 校内步行速度：80 米/分钟 —— 与 nav.js 的 renderCampusRoute 同一口径 */
const TODAY_WALK_M_PER_MIN = 80;
/** 出门时间额外留的余量（分钟）。写进文案，不藏着 */
const TODAY_LEAVE_BUFFER = 5;

/* ============================================================
   纯函数区（tools/test_today_card.mjs 直接调这几个）
   ============================================================ */

/*Date -> ""（本地日期，不能用 toISOString：那是 UTC，晚上会差一天）
*/
function todayISO(d) {
  const x = d || new Date();
  return x.getFullYear() + "-" + String(x.getMonth() + 1).padStart(2, "0")
    + "-" + String(x.getDate()).padStart(2, "0");
}

/** "08:10" -> 490（分钟）；格式不对返回 NaN */
function hhmmToMin(s) {
  const m = /^(\d{1,2}):(\d{2})$/.exec(String(s || "").trim());
  if (!m) return NaN;
  return Number(m[1]) * 60 + Number(m[2]);
}

/** 490 -> "08:10" */
function minToHHMM(min) {
  const h = Math.floor(min / 60) % 24;
  const m = Math.round(min % 60);
  return String(h).padStart(2, "0") + ":" + String(m).padStart(2, "0");
}

/** 今天（且带完整起止时间）的课，按开始时间排 */
function pickCoursesToday(courses, iso) {
  return (courses || [])
    // 不能写 `c.date === iso`：课表一条记录代表整学期每周重复的那一天，
    //    口径走 common.js 的 courseOnDate()（星期相同 + 周次包含）。
    .filter((c) => c && courseOnDate(c, iso) && hhmmToMin(c.start) === hhmmToMin(c.start)
      && hhmmToMin(c.end) === hhmmToMin(c.end))
    .sort((a, b) => hhmmToMin(a.start) - hhmmToMin(b.start)
      || (Number(a.slot_order) || 0) - (Number(b.slot_order) || 0));
}

/** 下一节 = 第一节「还没下课」的课（正在上的也算，此时文案会变） */
function nextCourse(list, nowMin) {
  return (list || []).find((c) => hhmmToMin(c.end) > nowMin) || null;
}

/**
 * 出门建议。三种状态，各自的话都说清楚。
 * @returns {{text: string, urgent: boolean}}
 */
function leaveAdvice(startMin, walkMin, nowMin) {
  if (!(walkMin > 0)) return { text: "", urgent: false };
  const leave = startMin - walkMin - TODAY_LEAVE_BUFFER;
  if (nowMin < leave) {
    return {
      text: "建议 " + minToHHMM(leave) + " 前出门（走 " + walkMin + " 分钟，另留 "
        + TODAY_LEAVE_BUFFER + " 分钟余量）",
      urgent: false,
    };
  }
  if (nowMin < startMin) {
    return {
      text: "现在出发就来得及 —— 走 " + walkMin + " 分钟，上课前能到",
      urgent: true,
    };
  }
  return { text: "", urgent: false };      // 已经上课了，出门建议没意义
}

/**
 * 下雨提醒。**只在真的会下的时候出现**，晴天不写"注意防晒"这类凑数的话。
 * @returns {{kind: string, text: string}|null}
 */
function rainAdvice(weather) {
  const w = String(weather || "");
  const v = typeof weatherVisual === "function" ? weatherVisual(w) : null;
  if (!v) return null;
  if (v.name === "storm") return { kind: "storm", text: "有雷阵雨，出门带伞，雷声大的时候别在树下停留。" };
  if (v.name === "rain") return { kind: "rain", text: "今天有雨，出门记得带伞。" };
  if (v.name === "snow") return { kind: "snow", text: "可能下雪，注意保暖和路滑。" };
  return null;
}

/** 课程坐标：课表自己带坐标就用自己的，否则按教学楼名去点位表里找 */
function courseCoords(c) {
  const lng = Number(c.lng);
  const lat = Number(c.lat);
  if (lng && lat) return [lng, lat];
  return nameCoords(c.building || c.location || "");
}

/** 点位名 -> [lng, lat]；找不到返回 null（**不猜**） */
function nameCoords(name) {
  if (typeof findPlace !== "function") return null;
  const p = findPlace(String(name || "").replace(/\s+/g, ""));
  return p ? [p.lng, p.lat] : null;
}

/**
 * 两点间的校内步行耗时。
 * @returns {{meters: number, min: number}|null} null = 算不出来（调用方要少说一句）
 */
function walkBetween(fromPt, toPt) {
  if (!fromPt || !toPt || typeof planCampusRoute !== "function") return null;
  let r = null;
  try { r = planCampusRoute(fromPt, toPt); } catch (e) { r = null; }
  if (!r || !(Number(r.meters) > 0)) return null;
  const meters = Math.round(Number(r.meters));
  return { meters: meters, min: Math.max(1, Math.round(meters / TODAY_WALK_M_PER_MIN)) };
}

/** 出点候选：图书馆 + 各个宿舍（教学楼是"到"的地方，不是"从"的地方） */
function originOptions() {
  const places = typeof CAMPUS_PLACES !== "undefined" ? CAMPUS_PLACES : [];
  const dorms = places.filter((p) => p.type === "dorm").map((p) => p.name);
  return [TODAY_ORIGIN_DEFAULT].concat(dorms.filter((n) => n !== TODAY_ORIGIN_DEFAULT));
}

/* ============================================================
   渲染
   ============================================================ */

let TODAY_COURSES = [];
let TODAY_LIVE = null;
let TODAY_ORIGIN = TODAY_ORIGIN_DEFAULT;
/*未完成的待办条数（首页这张卡只报个数，真正的列表在 todo.html）。
  待办**本来就没有日期**，所以这里**不能说**「今天还有 N 件事」——
  那是一句假话（那件事可能下周才做）。说「还有 N 件事没安排时间」。
*/
let TODAY_TODOS = 0;
/** 课表请求失败（不是"今天没课"）—— 两个结论必须分开说，见 renderBody。 */
let TODAY_FAILED = false;
/** 用户手动展开/收起了「今天的安排」；null = 还没点过 */
let TODAY_REST_OPEN = null;

function readOrigin() {
  try {
    const v = localStorage.getItem(TODAY_ORIGIN_KEY);
    return v && originOptions().includes(v) ? v : TODAY_ORIGIN_DEFAULT;
  } catch (e) { return TODAY_ORIGIN_DEFAULT; }
}

function saveOrigin(v) {
  try { localStorage.setItem(TODAY_ORIGIN_KEY, v); } catch (e) { /* 隐私模式忽略 */ }
}

function weatherChipHtml() {
  const live = TODAY_LIVE || {};
  const weather = String(live.weather || "");
  if (!live.temperature && !weather) return "";
  const badge = [live.city, weather, live.temperature ? live.temperature + "℃" : ""]
    .filter(Boolean).join(" ");
  const v = typeof weatherVisual === "function" ? weatherVisual(weather) : null;
  const color = v ? v.color : "var(--ink-soft)";
  return `<span class="today-wx" style="color:${color}">${icon(v ? v.name : "weather", 16)}${escapeHtml(badge)}</span>`;
}

function rainLineHtml() {
  const advice = rainAdvice((TODAY_LIVE || {}).weather);
  if (!advice) return "";
  return `<div class="today-rain" data-kind="${advice.kind}">
      ${icon(advice.kind === "snow" ? "snow" : "rain", 18)}
      <span>${escapeHtml(advice.text)}</span>
    </div>`;
}

/** 一条课：「10:05–10:50 · 数据结构 · 润知楼 301」 */
function courseLineHtml(c, nowMin) {
  const start = hhmmToMin(c.start);
  const end = hhmmToMin(c.end);
  const place = [c.building, c.location].filter(Boolean).join(" ") || "地点待补充";
  const running = nowMin >= start && nowMin < end;
  const done = nowMin >= end;
  return `<li class="today-item${running ? " is-now" : ""}${done ? " is-done" : ""}">
      <span class="ti-time">${escapeHtml(c.start)}–${escapeHtml(c.end)}</span>
      <span class="ti-name">${escapeHtml(c.name || "未命名")}${running ? `<i class="ti-flag">正在上</i>` : ""}</span>
      <span class="ti-place">${escapeHtml(place)}</span>
    </li>`;
}

function renderBody() {
  const box = document.getElementById("today-body");
  if (!box) return;
  const now = new Date();
  const nowMin = now.getHours() * 60 + now.getMinutes();
  const list = TODAY_COURSES;
  const nx = nextCourse(list, nowMin);

  // 实况天气（有就显示一行事实）+ 下雨提醒（只在真会下的时候出现）
  // 天气挪到页头右侧，和「从…出发」同一行 —— 原先它单独占 body 第一行
  //   上面那行只有起点、还靠右，两行各靠一边，中间空一大块。
  const chip = weatherChipHtml();
  const meta = document.getElementById("today-meta");
  if (meta) meta.innerHTML = chip || "";
  const head = rainLineHtml();
  let main = "";

  if (!list.length) {
    // 请求失败不能写成「今天没有课」：
    //   那是一句**肯定性的假事实**，学生可能据此不去上课。信号抖一下、
    //   后端 5xx 都会走到这里，必须说清是"没取到"。
    main = TODAY_FAILED
      ? `<p class="today-empty">课表这会儿取不到。去 <a href="planner.html">时间表</a> 看一眼，
          别按「今天没课」算。</p>`
      : `<p class="today-empty">今天没有课。想安排点别的，可以去 <a href="planner.html">学业规划</a> 里加一条。</p>`;
  } else if (!nx) {
    const last = list[list.length - 1];
    main = `<p class="today-empty">今天的课都上完了（最后一节 ${escapeHtml(last.end)} 结束），剩下的时间交给你。</p>`;
  } else {
    const start = hhmmToMin(nx.start);
    const end = hhmmToMin(nx.end);
    const running = nowMin >= start;
    const originPt = nameCoords(TODAY_ORIGIN);
    const route = walkBetween(originPt, courseCoords(nx));
    const advice = running ? { text: "", urgent: false }
      : leaveAdvice(start, route ? route.min : 0, nowMin);
    const place = [nx.building, nx.location].filter(Boolean).join(" ");
    const toName = nx.building || nx.location || "";

    // 步行/出门这条：算得出就说，算不出就**换成一句诚实的说明**，不留空白也不编数字
    let walkLine = "";
    if (!running) {
      if (route) {
        walkLine = `<p class="tn-leave${advice.urgent ? " is-urgent" : ""}">`
          + `${icon("compass", 15)}从${escapeHtml(TODAY_ORIGIN)}走 ${route.min} 分钟（约 ${route.meters} 米）· `
          + `<b>${escapeHtml(advice.text)}</b></p>`;
      } else if (!courseCoords(nx)) {
        walkLine = `<p class="tn-leave is-muted">地点「${escapeHtml(toName || "未填")}」没匹配到校园点位，`
          + `所以给不出步行时间，出门自己留点余量。</p>`;
      } else {
        walkLine = `<p class="tn-leave is-muted">这两点之间没有可步行的路网，给不出步行时间，出门自己留点余量。</p>`;
      }
    }

    main = `<div class="today-next">
        <div class="tn-tag">${running ? "正在上" : "下一节"}</div>
        <div class="tn-body">
          <div class="tn-title">
            <span class="tn-time">${escapeHtml(nx.start)}–${escapeHtml(nx.end)}</span>
            <b>${escapeHtml(nx.name || "未命名")}</b>
          </div>
          <div class="tn-place">${icon("pin", 15)}${escapeHtml(place || "地点待补充")}</div>
          ${walkLine}
          ${toName ? `<a class="tn-go" href="nav.html?to=${encodeURIComponent(toName)}">看路线 →</a>` : ""}
        </div>
      </div>`;
  }

  // 待办那一行：有才出现（0 条时一个字都不说，不占地方）
  const todoLine = TODAY_TODOS > 0
    ? `<p class="today-todo">${icon("check", 15)}`
      + `<span>另外还有 <b>${TODAY_TODOS}</b> 件事没安排时间</span>`
      + `<a class="tn-go" href="todo.html">去安排 →</a></p>`
    : "";

  // 每分钟重绘会把手动展开的 <details> 弹回去。
  //   记住用户上一次的选择：用户点过就以用户为准，没点过才按条数默认。
  const restEl = box.querySelector(".today-rest");
  if (restEl) TODAY_REST_OPEN = restEl.open;
  const restOpen = TODAY_REST_OPEN === null ? list.length <= 3 : TODAY_REST_OPEN;
  const rest = list.length
    ? `<details class="today-rest"${restOpen ? " open" : ""}>
        <summary>今天的安排（${list.length} 节）</summary>
        <ul>${list.map((c) => courseLineHtml(c, nowMin)).join("")}</ul>
      </details>`
    : "";

  box.innerHTML = head + main + todoLine + rest;
}

async function bootTodayCard() {
  const card = document.getElementById("today-card");
  if (!card) return;

  /* 未登录：只把「怎么过」这一面换成登录提示。
     整张卡不再 hidden —— 它现在有三个面，「一句」不需要登录，
        整块藏掉用户连鸡汤都看不到了（today-deck.js 负责切面）。
*/
  if (typeof getUser !== "function" || !getUser()) {
    const head = card.querySelector(".today-head");
    if (head) head.hidden = true;                 // 「从哪出发」下拉没登录也没意义
    const body = document.getElementById("today-body");
    if (body) {
      body.innerHTML = `
        <div class="deck-empty">
          <p>登录后可以看到今天的课、下一节在哪、几点出门。</p>
          <p><a class="btn sm" href="login.html">去登录</a></p>
        </div>`;
    }
    return;
  }
  card.classList.add("is-visible");

  // 出发地下拉（先建控件，再拉数据，控件不参与重渲染）
  const sel = document.getElementById("today-origin");
  if (sel) {
    TODAY_ORIGIN = readOrigin();
    sel.innerHTML = originOptions()
      .map((n) => `<option value="${escapeHtml(n)}"${n === TODAY_ORIGIN ? " selected" : ""}>${escapeHtml(n)}</option>`)
      .join("");
    sel.addEventListener("change", () => {
      TODAY_ORIGIN = sel.value;
      saveOrigin(sel.value);
      renderBody();
    });
  }

  const box = document.getElementById("today-body");
  if (box) box.innerHTML = `<div class="skel-line w60"></div><div class="skel-line w40"></div>`;

  // 课表与天气**分开渲染**，这是有意的：
  // 天气那条要走后端（还可能让 GLM 写一句出行建议），慢的时候要好几秒 ——
  // 不能让它拖住「几点出门」这个主要信息。所以先把课表那部分显示出来，
  // 天气到了再补一条下雨提醒（没有雨就什么都不加）。
  const coursesP = api(`/planner/timetable?start=${todayISO()}&end=${todayISO()}`)
    .then((r) => { TODAY_FAILED = false; return (r && r.courses) || []; })
    .catch(() => { TODAY_FAILED = true; return []; });
  const weatherP = typeof loadWeatherLive === "function"
    ? loadWeatherLive((typeof CONFIG !== "undefined" && CONFIG.CITY_ADCODE) || "350100")
    : Promise.resolve(null);

  TODAY_COURSES = pickCoursesToday(await coursesP, todayISO());
  renderBody();

  // 待办条数：单独拉。拿不到就当 0（那一行不出现），不影响卡片其余部分。
  api("/todo/list?status=open")
    .then((r) => { TODAY_TODOS = ((r && r.todos) || []).length; renderBody(); })
    .catch(() => { /* 拿不到就不出那一行 */ });

  weatherP.then((got) => {
    if (got && got.live) { TODAY_LIVE = got.live; renderBody(); }
  }).catch(() => { /* 天气拿不到就不出天气条，卡片其余部分照常 */ });

  // 用户手动展开/收起后记下来（重绘时要还原，见 renderBody）
  if (box) {
    box.addEventListener("toggle", (ev) => {
      const d = /** @type {HTMLElement} */ (ev.target);
      if (d && d.classList && d.classList.contains("today-rest")) {
        TODAY_REST_OPEN = /** @type {HTMLDetailsElement} */ (d).open;
      }
    }, true);          // toggle 不冒泡，必须用捕获
  }

  // 每分钟刷一次状态文字（"还赶得上" 会随时间变），下拉不会被重置
  setInterval(renderBody, 60000);
}

bootTodayCard();
