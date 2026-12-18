// @ts-check
/* 测评记录：**精简**（PHQ 曲线 + 每次明细）与**完整**（SCL-90 记录表）两类。

 ## 为什么从「心情日历」页搬过来
 心情日历页回答的是「我这阵子心情怎么样」，那是**自己点的心情**；
 曲线回答的是「我做的筛查量表分数怎么变」，属于**测评**。
 两块放在同一页，用户会以为「没点心情 = 没数据」，也会以为
 「曲线掉下来 = 心情变好了」—— 这两件事本来就不该混着看。

 ## 为什么分成「精简 / 完整」两栏，而不是一条曲线
   精简 = PHQ-9 + GAD-7（16 题），抑郁 / 焦虑两个 0~27 的分，能画曲线；
   完整 = SCL-90（90 题），总分 90~450、GSI 是 1~5 的均分、十项因子。
   两把尺子不同，**不能放进同一根纵轴** —— 那会让人误读成「分数腰斩 = 好了一半」。
   所以完整这一栏只列每次的总分 / GSI / 阳性项目，曲线留在精简那一栏。

 ## 只陈述数字
 不写「好转 / 恶化」；参考线是量表的「中等 / 偏高」或筛查提示，不是诊断线。
*/

let histDays = 30;
/** @type {"lite"|"full"} lite = 精简（PHQ 曲线）；full = 完整（SCL-90 记录表） */
let histKind = "lite";
const histEl = (id) => document.getElementById(id);

/** ISO（UTC）-> 本地「10 月 19 日 19:30」 */
function histTime(iso) {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso || "";
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getMonth() + 1} 月 ${d.getDate()} 日 ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/** 窄屏用的紧凑写法「10/19 19:30」—— 表格列多，全称会把后几列挤出屏幕 */
function histTimeShort(iso) {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso || "";
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getMonth() + 1}/${d.getDate()} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/** 当前是不是窄屏（决定表格用全称还是紧凑时间） */
function histNarrow() {
  try { return window.matchMedia("(max-width: 640px)").matches; } catch { return false; }
}

/** 曲线那一块 */
function histBody(points, maxScore) {
  if (!points.length) {
    return `
      <div class="empty">
        <div class="e-ico" data-icon="target" data-icon-size="32"></div>
        <p>这 ${histDays} 天里没有测评记录。</p>
        <p class="muted">换一个更长的时间范围看看，或者做一次常规测评。</p>
        <p style="margin-top:12px;"><a class="btn" href="emotion-quiz-run.html?scale=phq-full">去做精简测评</a></p>
      </div>`;
  }

  const first = points[0];
  const last = points[points.length - 1];
  const peak = points.reduce((a, b) =>
    (Number(b.overall) || Math.max(Number(b.depression) || 0, Number(b.anxiety) || 0)) >
    (Number(a.overall) || Math.max(Number(a.depression) || 0, Number(a.anxiety) || 0)) ? b : a, points[0]);
  const peakScore = Math.max(Number(peak.depression) || 0, Number(peak.anxiety) || 0);
  // 参考线的分值跟图的刻度走（8 题版 4/8、16 题版 10/20），见 emotion-chart.js 的 trendCuts
  const [cutMid, cutHigh] = trendCuts(maxScore);

  const lines = points.length === 1
    ? `这 ${histDays} 天共 1 次测评：抑郁 ${first.depression} 分、焦虑 ${first.anxiety} 分（满分 ${maxScore} 分）。`
    : `这 ${histDays} 天共 ${points.length} 次测评。抑郁 ${first.depression} → ${last.depression} 分，`
      + `焦虑 ${first.anxiety} → ${last.anxiety} 分（满分 ${maxScore} 分）。`
      + `两个维度里较高的一项，最高出现在 ${trendDate(peak.at)}，为 ${peakScore} 分。`;

  return `
    <div class="trend-legend">
      <span class="tl-item"><i style="background:var(--planner)"></i>抑郁</span>
      <span class="tl-item"><i style="background:var(--emotion)"></i>焦虑</span>
      <span class="tl-count muted">共 ${points.length} 次测评</span>
    </div>
    <div class="trend-chart">${buildTrendChart(points, maxScore, histDays)}</div>
    <p class="muted" style="margin:10px 0 0;">${escapeHtml(lines)}</p>
    <p class="muted" style="margin:6px 0 0;font-size:12.5px;">
      横轴按测评先后排列；虚线 ${cutMid} 分、${cutHigh} 分是量表的「中等 / 偏高」参考线，不是诊断线。
      这条线只是你自己填过的分数，用来看变化，<b>不做预测</b>。
    </p>
    `;
}

/** 明细表（新的在前） */
function histTable(points) {
  if (!points.length) return `<p class="muted" style="margin:0;">这个时间范围里没有记录。</p>`;
  const time = histNarrow() ? histTimeShort : histTime;
  const rows = points.slice().reverse().map((p) => {
    const overall = Math.max(Number(p.depression) || 0, Number(p.anxiety) || 0);
    return `<tr>
      <td>${escapeHtml(time(p.at))}</td>
      <td>${p.depression}</td>
      <td>${p.anxiety}</td>
      <td>${overall}</td>
    </tr>`;
  }).join("");
  return `
    <div class="tr-table-wrap">
      <table class="tr-table">
        <caption class="sr-only">最近 ${histDays} 天每次测评的两个维度分数</caption>
        <thead>
          <tr><th scope="col">时间</th><th scope="col">抑郁</th><th scope="col">焦虑</th><th scope="col">较高的一项</th></tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
}

/** 完整的 SCL-90 记录：一张表 + 一句汇总（**不画曲线**，尺子和精简版不同） */
function sclBody(items) {
  if (!items.length) {
    return `
      <div class="empty">
        <div class="e-ico" data-icon="target" data-icon-size="32"></div>
        <p>这 ${histDays} 天里没有完整测评的记录。</p>
        <p class="muted">完整版是 SCL-90：90 题、约 15 分钟，出十项因子剖面。</p>
        <p style="margin-top:12px;"><a class="btn" href="emotion-quiz-run.html?scale=scl90">去做完整测评</a></p>
      </div>`;
  }

  const last = items[items.length - 1];
  const time = histNarrow() ? histTimeShort : histTime;
  const rows = items.slice().reverse().map((it) => `
    <tr>
      <td>${escapeHtml(time(it.at))}</td>
      <td>${it.total} <span class="muted">/ ${it.max}</span></td>
      <td>${it.gsi}</td>
      <td>${it.positive}</td>
      <td class="tr-col-level">${escapeHtml(it.level || "—")}</td>
    </tr>`).join("");

  return `
    <p class="muted" style="margin:0 0 12px;">
      这 ${histDays} 天共 ${items.length} 次完整测评（SCL-90）。最近一次总分
      <b>${last.total}</b> / ${last.max}，GSI ${last.gsi}，阳性项目 ${last.positive} 项，
      整体<b>${escapeHtml(last.level || "—")}</b>。
    </p>
    <div class="tr-table-wrap">
      <table class="tr-table">
        <caption class="sr-only">最近 ${histDays} 天每次 SCL-90 的总分、GSI、阳性项目数与整体评价</caption>
        <thead>
          <tr><th scope="col">时间</th><th scope="col">总分</th><th scope="col">GSI</th><th scope="col">阳性项目</th><th scope="col" class="tr-col-level">整体</th></tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
    <p class="muted" style="margin:12px 0 0;font-size:12.5px;">
      总分 160、阳性项目 43、任一因子均分 2 是筛查参考线，不是诊断。
      十项因子的剖面在测评结果页里看。
    </p>`;
}

/** 拉数据并渲染两块 */
async function loadHistory() {
  const body = histEl("tr-body");
  const list = histEl("tr-list");
  const listCard = histEl("tr-list-card");
  if (!body) return;

  // 完整那一栏表格已经含全部信息，「测评明细」那块就收起来（空着反而像加载失败）
  if (listCard) listCard.hidden = histKind === "full";

  body.innerHTML = `<div class="skel-line w60"></div><div class="skel-line w40"></div>`;
  if (list) list.innerHTML = `<div class="skel-line w40"></div>`;

  try {
    if (histKind === "full") {
      const res = await api(`/emotion/history?scale=scl90&days=${histDays}`);
      body.innerHTML = sclBody((res && res.items) || []);
      if (typeof hydrateIcons === "function") hydrateIcons();
      return;
    }
    const res = await api("/emotion/trend?days=" + histDays);
    const points = (res && res.points) || [];
    const maxScore = Number((res && res.maxScore) || 12);
    body.innerHTML = histBody(points, maxScore);
    if (list) list.innerHTML = histTable(points);
    /* 没有记录时「测评明细」只剩一个标题 —— 上面那块空状态已经把话说完了，
       再挂一个空表格像加载失败。有记录才展开。 */
    if (listCard) listCard.hidden = !points.length;
    if (typeof hydrateIcons === "function") hydrateIcons();
  } catch (e) {
    const msg = escapeHtml(/** @type {Error} */ (e).message || "请稍后重试");
    body.innerHTML = `<p class="muted" style="margin:0;">记录暂时取不到：${msg}</p>`;
    if (list) list.innerHTML = `<p class="muted" style="margin:0;">记录暂时取不到。</p>`;
    if (listCard) listCard.hidden = true;   // 两块说同一句，留一块就够
  }
}

(function wireHistoryRanges() {
  const box = histEl("tr-ranges");
  if (!box) return;
  box.addEventListener("click", (ev) => {
    const btn = /** @type {HTMLElement} */ (ev.target).closest("[data-days]");
    if (!btn) return;
    const d = Number(btn.getAttribute("data-days"));
    if (!d || d === histDays) return;
    histDays = d;
    box.querySelectorAll("[data-days]").forEach((b) => b.classList.toggle("btn-on", b === btn));
    loadHistory();
  });
})();

/* 首次加载也必须调 loadHistory()：只在切「类型 / 范围」时才调时，
   直接进「情绪测评」页，这块会停在骨架屏 + 空的「测评明细」——
   看起来像一直没加载完。
*/
if (histEl("tr-body")) loadHistory();

(function wireHistoryKinds() {
  const box = histEl("tr-kinds");
  if (!box) return;
  box.addEventListener("click", (ev) => {
    const btn = /** @type {HTMLElement} */ (ev.target).closest("[data-kind]");
    if (!btn) return;
    const k = btn.getAttribute("data-kind");
    if (k !== "lite" && k !== "full") return;
    if (k === histKind) return;
    histKind = /** @type {"lite"|"full"} */ (k);
    box.querySelectorAll("[data-kind]").forEach((b) => b.classList.toggle("btn-on", b === btn));
    // 空状态里的按钮和文案跟着换，所以重新拉一次（不缓存）
    loadHistory();
  });
})();
