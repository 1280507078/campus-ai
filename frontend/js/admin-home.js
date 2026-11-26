// @ts-check
/* 管理员 · 主页。

 ## 这一页只做三件事
   1. 报数：注册用户 / 近 7 天新增 / 反馈待回复 / 启事待审核；
   2. 入口：数据、反馈、失物招领（账号管理已整体删除，不再往回加）；
   3. 报「最近」：近 7 天三条迷用户趋势，回答「还有没有人在用」。

 ## 为什么「待办量」要单独取
   /admin/stats 里的 feedback.pending 已经在库里算好，直接用；
   启事的待审核没有计数接口 —— 列表接口最多 200 条，所以这里按**列表长度**
   判断，到上限时显示「200+」而不是假装准确的数字。

 ## 为什么不在这里放「最近几条待审核」
   主页的价值是「一眼知道有没有事要做」。把列表搬过来，它就会变成
   第二个管理页，而且和 admin-lostfound.html 两处都要维护。
*/

renderTopbar("admin-home");
hydrateIcons();

if (!getToken()) location.href = "login.html";

const ahEl = (id) => document.getElementById(id);
const ahReduce = matchMedia("(prefers-reduced-motion: reduce)").matches;

/* ---------- 抬头：时段问候 + 今天几号 ---------- */
/* 问候只是把「你好」换掉，认不出来的时段（或脚本没跑）停在「你好」。 */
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

/* ---------- 近 7 天 ---------- */
/* 三条各按自己的峰值归一：共用一根纵轴的话，注册量几十、测评个位数，
   后两条会被压成一条平线，看着像「没人做测评」。 */
const AH_SERIES = [
  { key: "users", field: "users", label: "新增用户", unit: "人" },
  { key: "plans", field: "plans", label: "学业规划对话", unit: "次" },
  { key: "assess", field: "assessments", label: "测评完成", unit: "份" },
];

const ahDayNo = (iso) => String(iso || "").slice(8, 10).replace(/^0/, "");

function ahTrend(daily) {
  if (!Array.isArray(daily) || !daily.length) return;
  const box = ahEl("ah-trend");
  const range = ahEl("ah-trend-range");
  const first = daily[0];
  const last = daily[daily.length - 1];
  if (range) range.textContent = `${first.label} – ${last.label} · 每天的新增与使用量`;

  AH_SERIES.forEach((s) => {
    const host = document.querySelector(`.ah-spark[data-key="${s.key}"]`);
    if (!host) return;
    const rows = daily.map((d) => ({
      v: Number(/** @type {any} */ (d)[s.field]) || 0,
      label: d.label,
      day: ahDayNo(d.date),
    }));
    const vals = rows.map((r) => r.v);
    const max = Math.max(1, ...vals);
    const sum = vals.reduce((a, b) => a + b, 0);

    const num = host.querySelector(".ah-spark-n");
    if (num) num.textContent = String(sum);

    const bars = host.querySelector(".ah-bars");
    if (bars) {
      bars.textContent = "";
      rows.forEach((r, i) => {
        const b = document.createElement("i");
        b.className = "ah-bar" + (i === rows.length - 1 ? " is-last" : "");
        /* 留 6% 的底：有值但很矮的那天也得看得出「有」 */
        b.style.setProperty("--h", r.v <= 0 ? "0%" : `${Math.max(6, Math.round((r.v / max) * 100))}%`);
        b.title = `${r.label}：${r.v} ${s.unit}`;
        bars.appendChild(b);
      });
      /* 图是装饰，读屏读这一句 —— 逐根柱子念 7 个数字没人听得下去 */
      bars.setAttribute(
        "aria-label",
        `近 ${rows.length} 天${s.label}：${rows.map((r) => `${r.label} ${r.v}`).join("，")}`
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

/** 启事分桶：一次拿全量（上限 200）再数，比分别问 pending / approved 省一次往返。
 *  到上限时写 200+，不谎报精确值。 */
async function loadLostCounts() {
  const rows = await api("/admin/lostfound?review=all&status=all&limit=200");
  const list = Array.isArray(rows) ? rows : [];
  const capped = list.length >= 200;
  const pending = list.filter((r) => r.reviewStatus === "pending").length;
  const approved = list.filter((r) => r.reviewStatus === "approved").length;
  const fmt = (n) => (capped && n >= 200 ? "200+" : String(n));
  return { pending, approved, pendingText: fmt(pending), approvedText: fmt(approved) };
}

async function loadOverview() {
  const first = !ahLoaded;
  ahLoaded = true;
  try {
    const s = await api("/admin/stats");
    const users = Number(s?.users?.total ?? 0);
    const fresh = Number(s?.users?.new7d ?? 0);
    const pendingFb = Number(s?.feedback?.pending ?? 0);
    const totalFb = Number(s?.feedback?.total ?? 0);

    ahNum("ah-users", users, first);
    ahNum("ah-new", fresh, first);
    ahNum("ah-feedback", pendingFb, first);
    ahBadge("ah-badge-fb", pendingFb, "待回复");
    /* 副标题写清口径：用户在截图里问「这是什么都没写清楚」，
       原先第二张只写「近 7 天新增」，看不出新增的是用户还是对话。
*/
    ahSub("ah-users-sub", fresh ? `近 7 天 +${fresh}` : "近 7 天没有新增");
    ahSub("ah-new-sub", fresh ? `平均每天 ${(fresh / 7).toFixed(1)} 人` : "这一周没有新注册");
    ahSub("ah-feedback-sub", `共收到 ${totalFb} 条`);
    ahTrend(s?.daily);

    let pendingLf = 0;
    try {
      const lf = await loadLostCounts();
      pendingLf = lf.pending;
      ahNum("ah-review", lf.pendingText, true);
      ahBadge("ah-badge-lf", lf.pending, "待审核");
      ahSub("ah-review-sub", `公告板 ${lf.approvedText} 条在展示`);
    } catch {
      // 启事接口单独失败不该把整页数字清成「—」：其余三项已经拿到了
      ahNum("ah-review", "—");
      ahBadge("ah-badge-lf", 0, "待审核");
      ahSub("ah-review-sub", "通过后才上公告板");
    }

    // 一句话总结今天有没有事要做 —— 数字是死的，这句是「现在该干什么」
    const sub = ahEl("ah-sub");
    if (sub) {
      const todo = [];
      if (pendingLf) todo.push(`${pendingLf} 条启事待审核`);
      if (pendingFb) todo.push(`${pendingFb} 条反馈待回复`);
      sub.textContent = todo.length
        ? `今天有 ${todo.join("、")}。`
        : "暂时没有待处理的事，可以看看下面近 7 天的走势。";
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

/* 卡片支持键盘打开：入口卡已经是 <a>，回车/空格由浏览器负责，
   这里只兜住还有 role=link 的 div（别对 <a> preventDefault，否则空格不滚动） */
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
