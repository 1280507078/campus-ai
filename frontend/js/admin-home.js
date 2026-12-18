// @ts-check
/*
 * 管理员 · 主页：实现以下核心功能
 * 1. 运行质量监控：展示请求量、P95 响应时间、首字加载时间、服务降级事件、空检索次数、质检失败次数。
 * 2. 功能入口：提供数据管理、用户反馈、失物招领功能入口（不包含账号管理功能，管理员仅查看全站数据及回复学生反馈）。
 * 3. 近期趋势：展示近 24 小时内三条关键指标趋势，用于快速评估服务稳定性。
 *
 * ## 指标卡设计说明
 * 累计用户数指标在数据大屏页面展示。主页作为管理员入口页面，重点展示当前服务状态。待办量指标保留在入口卡角标位置，未移除。
 *
 * ## 待审核列表说明
 * 主页不展示待审核列表，以保持页面简洁，避免功能分散。待审核列表在 admin-lostfound.html 页面展示，需维护两处数据。
 */

renderTopbar("admin-home");
hydrateIcons();

if (!getToken()) location.href = "login.html";

const ahEl = (id) => document.getElementById(id);
const ahReduce = matchMedia("(prefers-reduced-motion: reduce)").matches;

/* ---------- 抬头：时段问候 + 今天几号 ---------- */
/* 问候语根据时段动态调整，未识别时段或脚本未运行时显示默认问候语"你好"。 */
function ahPaintHead() {
  const now = new Date();
  const h = now.getHours();
  const greet =
    h < 5 ? "晚上好" : h < 11 ? "早上好" : h < 14 ? "中午好" : h < 18 ? "下午好" : "晚上好";
  const g = ahEl("ah-greet");
  if (g) g.textContent = greet;

  const d = ahEl("ah-date");
  if (!d) return;
  const week = "日一二三四五六"[now.getDay()];
  /* 「今天」跟着本机时区走，与统计接口的 UTC 口径可能差一天 ——
     这一行是给人看的日期，不是数据口径，不要拿它去对接口的 daily.date。 */
  d.textContent = `${now.getMonth() + 1} 月 ${now.getDate()} 日 · 星期${week}`;
}

function ahSetLive(state) {
  const box = ahEl("adm-live");
  if (box) box.setAttribute("data-state", state);
  const t = ahEl("adm-live-text");
  if (!t) return;
  if (state !== "ok") {
    t.textContent = state === "err" ? "取数失败，一会儿自动重试" : "连接中…";
    return;
  }
  const d = new Date();
  const p2 = (n) => String(n).padStart(2, "0");
  t.textContent = `实时 · 最后一次 ${p2(d.getHours())}:${p2(d.getMinutes())}:${p2(d.getSeconds())}`;
}

/* ---------- 数字 ---------- */
const ahCounted = new Set();
/** 首屏标一次：只有第一次取数才滚数字，之后（含 15 秒轮询）直接写值 */
let ahLoaded = false;

/** 首屏滚一次（520ms）；轮询刷新直接写值 —— 每 15 秒跳一次太晃眼 */
function ahNum(id, v, animate = false) {
  const el = ahEl(id);
  if (!el) return;
  if (typeof v !== "number") {
    el.textContent = v;
    return;
  }
  if (!animate || ahReduce || v <= 0 || ahCounted.has(id)) {
    el.textContent = String(v);
    return;
  }
  ahCounted.add(id);
  const t0 = performance.now();
  const dur = 520;
  const tick = (t) => {
    const k = Math.min(1, (t - t0) / dur);
    /* easeOutCubic：起步快、收尾稳，数字不会在最后一帧「跳」一下 */
    el.textContent = String(Math.round(v * (1 - Math.pow(1 - k, 3))));
    if (k < 1) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

/* ---------- 待办角标 ---------- */
/* 0 条不显示：一颗「0 待处理」的红点只会让人以为有事。 */
function ahBadge(id, n, word) {
  const el = ahEl(id);
  if (!el) return;
  if (!n) {
    el.hidden = true;
    return;
  }
  el.hidden = false;
  el.textContent = `${n >= 200 ? "200+" : n} ${word}`;
}

/* ---------- 近 24 小时 ---------- */
/* 三条各按自己的峰值归一：共用一根纵轴的话，请求量上千、降级个位数，
   后两条会被压成一条平线，看着像「没有降级」。 */
const AH_SERIES = [
  { key: "req", field: "requests", label: "请求量", unit: "次", sum: true },
  { key: "p95", field: "p95", label: "P95 响应", unit: "ms", sum: false },
  { key: "degraded", field: "degraded", label: "模型降级", unit: "次", sum: true },
];

/** 后端给的是 UTC 小时键 2026-11-27T00:00；横轴按**本机时区**显示。 */
const ahHour = (iso) => {
  const s = String(iso || "");
  if (s.length < 13) return "";
  const d = new Date(`${s}:00Z`);
  return Number.isNaN(d.getTime())
    ? s.slice(11, 13)
    : String(d.getHours()).padStart(2, "0");
};

function ahTrend(series) {
  if (!Array.isArray(series) || !series.length) return;
  const box = ahEl("ah-trend");
  const range = ahEl("ah-trend-range");
  if (range) range.textContent = `最近 ${series.length} 小时 · 每小时汇总`;

  AH_SERIES.forEach((s) => {
    const host = document.querySelector(`.ah-spark[data-key="${s.key}"]`);
    if (!host) return;
    const rows = series.map((p, i) => ({
      v: Number(/** @type {any} */ (p)[s.field]) || 0,
      label: `${ahHour(p.t)}:00`,
      /* 24 个刻度全写会挤成一团：每 4 小时标一个，最后一根永远标 */
      day: (i % 4 === 0 || i === series.length - 1) ? ahHour(p.t) : "",
    }));
    const vals = rows.map((r) => r.v);
    const max = Math.max(1, ...vals);
    const sum = vals.reduce((a, b) => a + b, 0);
    const peak = Math.max(...vals);

    const num = host.querySelector(".ah-spark-n");
    if (num) num.textContent = String(s.sum ? sum : peak);

    const bars = host.querySelector(".ah-bars");
    if (bars) {
      bars.textContent = "";
      rows.forEach((r, i) => {
        const b = document.createElement("i");
        b.className = "ah-bar" + (i === rows.length - 1 ? " is-last" : "");
        /* 留 6% 的底：有值但很矮的那小时也得看得出「有」 */
        b.style.setProperty("--h", r.v <= 0 ? "0%" : `${Math.max(6, Math.round((r.v / max) * 100))}%`);
        b.title = `${r.label}：${r.v} ${s.unit}`;
        bars.appendChild(b);
      });
      /* 图是装饰，读屏读这一句 —— 逐根柱子念 24 个数字没人听得下去 */
      bars.setAttribute(
        "aria-label",
        `最近 ${rows.length} 小时${s.label}：${rows.filter((r) => r.v > 0).map((r) => `${r.label} ${r.v}`).join("，") || "全部为 0"}`
      );
    }

    const days = host.querySelector(".ah-days");
    if (days) {
      days.textContent = "";
      rows.forEach((r, i) => {
        const sp = document.createElement("span");
        sp.textContent = r.day;
        if (i === rows.length - 1) sp.className = "is-last";
        days.appendChild(sp);
      });
    }
  });

  if (box) box.hidden = false;
}

/* ---------- 取数 ---------- */
/** 数字卡下面那行小字：只解释「这个数是什么」，不重复上面的大数字 */
function ahSub(id, text) {
  const el = ahEl(id);
  if (el) el.textContent = text;
}

/** 启事数据采用分桶处理方式：一次性获取全部数据（上限 200 条），然后进行计数。此方法比分别查询 pending 和 approved 状态减少一次接口调用。达到上限时显示"200+"，不精确显示实际数量。 */
async function loadLostCounts() {
  const rows = await api("/admin/lostfound?review=all&status=all&limit=200");
  const list = Array.isArray(rows) ? rows : [];
  const capped = list.length >= 200;
  const pending = list.filter((r) => r.reviewStatus === "pending").length;
  const approved = list.filter((r) => r.reviewStatus === "approved").length;
  const fmt = (n) => (capped && n >= 200 ? "200+" : String(n));
  return { pending, approved, pendingText: fmt(pending), approvedText: fmt(approved) };
}

/* ---------- 最近慢请求 ---------- */
/* 聚合数字回答「今天慢不慢」，这一块回答「哪一条慢」。
   每条带请求 id：拿它去后端日志里搜，能捞到这条请求的全部输出。

   默认露 SLOW_COLLAPSED 条；按钮文案是「显示完整（最新 N 条）」，
   点开就是最新 10 条，再点「收起」。
   按钮**不删**，文案是「显示完整（最新 10 条）」：少了「最新」，
     看不出这 10 条是哪 10 条。 */
const SLOW_MAX = 10;
const SLOW_COLLAPSED = 3;

function ahSlow(rows) {
  const box = ahEl("ah-slow");
  const body = ahEl("ah-slow-body");
  const list = ahEl("ah-slow-list");
  const more = ahEl("ah-slow-more");
  const moreText = ahEl("ah-slow-more-text");
  if (!box || !list || !body || !more) return;
  list.textContent = "";
  // 每 10 秒会重拉一次：用户已经展开时不能被新数据「弹回去」，状态要带过去
  const keepOpen = body.classList.contains("is-open");
  const items = (Array.isArray(rows) ? rows : []).slice(0, SLOW_MAX);
  if (!items.length) {
    const li = document.createElement("li");
    li.className = "ah-slow-empty";
    li.textContent = "最近没有超过 1.5 秒的请求。";
    list.appendChild(li);
    more.hidden = true;
    body.classList.remove("is-open", "is-long");
  } else {
    items.forEach((r) => {
      const li = document.createElement("li");
      const p = document.createElement("span");
      p.className = "ah-slow-path";
      const m = document.createElement("b");
      m.textContent = String(r?.method || "GET");
      p.append(m, document.createTextNode(String(r?.path || "")));
      const t = document.createElement("span");
      t.className = "ah-slow-ms";
      t.textContent = `${((Number(r?.ms) || 0) / 1000).toFixed(2)}s`;
      const id = document.createElement("code");
      id.className = "ah-slow-rid";
      id.textContent = String(r?.rid || "-");
      li.append(p, t, id);
      li.title = `${r?.t || ""} · HTTP ${r?.status || "?"}`;
      list.appendChild(li);
    });
    // 超过 3 条才折叠 + 渐隐；3 条以内直接全露，不给「最新 N 条」按钮
    const long = items.length > SLOW_COLLAPSED;
    const open = long && keepOpen;
    body.classList.toggle("is-long", long);
    body.classList.toggle("is-open", open);
    more.hidden = !long;
    (moreText || more).textContent = open ? "收起" : `显示完整（最新 ${items.length} 条）`;
    more.setAttribute("aria-expanded", open ? "true" : "false");
  }
  box.hidden = false;
}

function bindSlowToggle() {
  const body = ahEl("ah-slow-body");
  const more = ahEl("ah-slow-more");
  const moreText = ahEl("ah-slow-more-text");
  if (!body || !more || more.dataset.bound) return;
  more.dataset.bound = "1";
  more.addEventListener("click", () => {
    const open = body.classList.toggle("is-open");
    more.setAttribute("aria-expanded", open ? "true" : "false");
    (moreText || more).textContent = open ? "收起" : `显示完整（最新 ${body.querySelectorAll(".ah-slow-list li").length} 条）`;
  });
}

async function loadSlow() {
  try {
    const d = await api("/admin/slow?limit=10");
    ahSlow(d?.items);
  } catch {
    ahSlow([]);
  }
  bindSlowToggle();
}

async function loadOverview() {
  const first = !ahLoaded;
  ahLoaded = true;
  try {
    const rt = await api("/admin/runtime?hours=24");
    const cur = rt?.current || {};
    const ms = (v) => (Number(v) > 0 ? `${Math.round(Number(v))} ms` : "—");
    const pct = (v) => `${(Number(v) * 100).toFixed(1)}%`;

    ahNum("ah-req", Number(cur.requests) || 0, first);
    ahNum("ah-p95", ms(cur.p95), false);
    ahNum("ah-ttft", ms(cur.ttft), false);
    ahNum("ah-degraded", Number(cur.degraded) || 0, first);
    ahNum("ah-empty", pct(cur.empty_rate), false);
    ahNum("ah-qc", Number(cur.qc_fail) || 0, first);

    ahSub("ah-req-sub", `错误 ${Number(cur.errors) || 0} 次 · 错误率 ${pct(cur.error_rate)}`);
    ahSub("ah-p95-sub", "响应头就绪即计时，不含正文传输");
    ahSub("ah-ttft-sub", `样本 ${Number(cur.ttft_n) || 0} 次流式计划`);
    ahSub("ah-degraded-sub", "超时、配额不足或未配置 Key");
    ahSub("ah-empty-sub", `空 ${Number(cur.empty_retrieval) || 0} 次 / 请求 ${Number(cur.requests) || 0} 次`);
    ahSub("ah-qc-sub", "自检打回、重排一次");
    ahTrend(rt?.series);
    await loadSlow();

    /* 待办角标仍来自 /admin/stats 与启事列表：它们是「现在该处理什么」，
       与运行指标无关，用户点名要换的只是上面那组大数字。 */
    let pendingFb = 0;
    let pendingLf = 0;
    try {
      const s = await api("/admin/stats");
      pendingFb = Number(s?.feedback?.pending ?? 0);
      ahBadge("ah-badge-fb", pendingFb, "待回复");
    } catch {
      ahBadge("ah-badge-fb", 0, "待回复");
    }
    try {
      const lf = await loadLostCounts();
      pendingLf = lf.pending;
      ahBadge("ah-badge-lf", lf.pending, "待审核");
    } catch {
      ahBadge("ah-badge-lf", 0, "待审核");
    }

    // 一句话总结：先说要干什么，再说服务状态
    const sub = ahEl("ah-sub");
    if (sub) {
      const todo = [];
      if (pendingLf) todo.push(`${pendingLf} 条启事待审核`);
      if (pendingFb) todo.push(`${pendingFb} 条反馈待回复`);
      const run = `近 1 小时 ${Number(cur.requests) || 0} 次请求，P95 ${ms(cur.p95)}`;
      sub.textContent = todo.length
        ? `今天有 ${todo.join("、")}；${run}。`
        : `暂时没有待处理的事；${run}。`;
    }
    ahSetLive("ok");
  } catch (e) {
    ahSetLive("err");
    const sub = ahEl("ah-sub");
    if (sub) {
      sub.textContent = "概览取不到：" +
        (/** @type {Error} */ (e).message || "请稍后重试");
    }
  }
}

/* 15 秒一拉：管理员常常把这一页开着当看板 */
let ahTimer = null;
function ahStartRealtime() {
  if (ahTimer) clearInterval(ahTimer);
  ahTimer = setInterval(() => {
    if (document.visibilityState === "visible") loadOverview();
  }, 15000);
}

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") loadOverview();
});

/* 卡片支持键盘操作：入口卡使用 <a> 标签实现，浏览器默认支持回车/空格键触发链接。本页面额外处理 role=link 的 div 元素，避免对 <a> 标签调用 preventDefault 导致空格键无法触发滚动。 */
document.querySelectorAll(".feature").forEach((card) => {
  if (card.tagName === "A") return;
  card.addEventListener("keydown", (ev) => {
    const k = /** @type {KeyboardEvent} */ (ev).key;
    if (k === "Enter" || k === " ") {
      ev.preventDefault();
      /** @type {HTMLElement} */ (card).click();
    }
  });
});

(async function start() {
  ahPaintHead();
  if (!(await gate())) return;
  await loadOverview();
  ahStartRealtime();
})();

async function gate() {
  try {
    const me = await api("/auth/me");
    setUser(me);
    if (!me || !me.is_admin) {
      const msg = ahEl("ad-denied-msg");
      if (msg) {
        msg.textContent =
          `当前登录的是「${(me && (me.nickname || me.username)) || "未知账号"}」，不是管理员账号。`;
      }
      const denied = ahEl("ad-denied");
      if (denied) denied.hidden = false;
      return false;
    }
    ahNum("ah-name", me.nickname || me.username || "管理员");
    const body = ahEl("ah-body");
    if (body) body.hidden = false;
    return true;
  } catch (e) {
    const msg = ahEl("ad-denied-msg");
    if (msg) {
      msg.textContent = "取不到登录状态：" +
        (/** @type {Error} */ (e).message || "请重新登录后再试");
    }
    const denied = ahEl("ad-denied");
    if (denied) denied.hidden = false;
    return false;
  }
}
