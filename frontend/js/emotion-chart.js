// @ts-check
/*
 * 情绪曲线的绘制组件仅包含纯函数，不直接操作 DOM 或发起网络请求。
 *
 * 该组件从两个页面绘制折线图：
 * 1. `emotion-result.html` 页面下方展示最近 30 天数据；
 * 2. `emotion-quiz.html` 页面测评记录区的「精简」栏展示可切换 7/30/90/180 天数据。
 *
 * 组件设计原因：
 * - 组件独立于页面，避免代码重复或页面渲染冗余；
 * - 各页面自行控制绘制时机和数据范围。
 *
 * 技术参数：
 * 1. 总分计算方式为抑郁与焦虑的最大值，前端后端统一采用此标准；
 * 2. 分级阈值为 4 分（中等）、8 分（偏高），参考线分值基于最大量表值动态计算；
 * 3. 时间数据来源于后端 `created_at` 字段（UTC 格式带 Z），前端转换为本地时间。
 *
 * 技术选择：
 * - 采用自绘 SVG 实现折线图，避免引入图表库导致的额外构建和性能开销；
 * - 横轴按测评顺序等距排列，不按真实时间比例，以保持数据点分布清晰；
 * - 通过 CSS 令牌控制颜色主题，实现三套主题的覆盖应用。
 */

/**
 * 两条参考线的分值（「中等」与「偏高」）。
 *
 * 为什么不能一律用 maxScore/3 和 2maxScore/3：那是 8 题版的三等分（4 / 8）。
 * 现在的「精简」是 16 题（PHQ-9 全 9 + GAD-7 全 7，抑郁满分 27），
 * 三等分会算出 9 / 18，而量表原切点是 10（中度起点）/ 20（重度起点）——
 * 图上标着「中等」的线比真正的门槛低 1 分，看着像「到 9 分就该紧张」。
 * @param {number} maxScore
 * @returns {[number, number]}
 */
function trendCuts(maxScore) {
  if (maxScore >= 21) return [10, 20];              // 16 题版：PHQ-9 的原切点
  const mid = Math.round(maxScore / 3);
  return [mid, maxScore - mid];                     // 8 题版：三等分
}

/** ISO 时间 -> "10/16"；解析不出来返回空串 */
function trendDate(iso) {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "";
  return (d.getMonth() + 1) + "/" + d.getDate();
}

/** 给屏幕阅读器的一句话描述（同时也是 <desc>） */
function trendDesc(points, days) {
  const span = days || 30;
  if (!points.length) return "最近 " + span + " 天还没有测评记录。";
  const first = points[0];
  const last = points[points.length - 1];
  const head = `最近 ${span} 天共 ${points.length} 次测评。`;
  if (points.length === 1) {
    return head + `抑郁维度 ${first.depression} 分，焦虑维度 ${first.anxiety} 分。`;
  }
  return head +
    `抑郁维度从 ${first.depression} 分到 ${last.depression} 分，` +
    `焦虑维度从 ${first.anxiety} 分到 ${last.anxiety} 分。`;
}

/**
 * 画折线。
 * @param {Array<{at:string,depression:number,anxiety:number,overall?:number}>} points
 * @param {number} maxScore 量表满分（8 题版 12 / 16 题版 27，由调用方按题量传入）
 * @param {number} [days] 窗口天数，只用于标题/描述文案
 * @returns {string} SVG 字符串
 */
function buildTrendChart(points, maxScore, days) {
  const span = days || 30;
  const W = 640;
  const H = 230;
  const padL = 36, padR = 18, padT = 18, padB = 36;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const n = points.length;

  const yOf = (v) => padT + plotH * (1 - Math.min(maxScore, Math.max(0, v)) / maxScore);
  const xOf = (i) => (n === 1 ? padL + plotW / 2 : padL + (plotW * i) / (n - 1));

  // 横向参考线：0 / 中等 / 偏高 / 满分，后两条是分级门槛，用虚线标出来
  const [midCut, highCut] = trendCuts(maxScore);
  const grid = [0, midCut, highCut, maxScore].map((v) => {
    const y = yOf(v).toFixed(1);
    const isMark = v !== 0 && v !== maxScore;
    return `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="var(--line)" stroke-width="1"` +
      (isMark ? ' stroke-dasharray="4 4"' : "") + "/>" +
      `<text x="${padL - 8}" y="${y}" font-size="10.5" fill="var(--ink-faint)"` +
      ` text-anchor="end" dominant-baseline="central">${v}</text>` +
      (isMark
        ? `<text x="${W - padR - 2}" y="${Number(y) - 6}" font-size="10.5" fill="var(--ink-faint)"` +
          ` text-anchor="end">${v === midCut ? "中等" : "偏高"}</text>`
        : "");
  }).join("");

  const series = [
    { key: "depression", color: "var(--planner)" },
    { key: "anxiety", color: "var(--emotion)" },
  ].map((s) => {
    const pts = points.map((p, i) => `${xOf(i).toFixed(1)},${yOf(Number(p[s.key]) || 0).toFixed(1)}`).join(" ");
    // 只画一个点时没有线可画，留一个点就够
    const line = n > 1
      ? `<polyline points="${pts}" fill="none" stroke="${s.color}" stroke-width="2.2"` +
        ` stroke-linecap="round" stroke-linejoin="round"/>`
      : "";
    const dots = points.map((p, i) =>
      `<circle cx="${xOf(i).toFixed(1)}" cy="${yOf(Number(p[s.key]) || 0).toFixed(1)}" r="3.6"` +
      ` fill="${s.color}" stroke="var(--card)" stroke-width="1.6"/>`).join("");
    return line + dots;
  }).join("");

  /* 横轴刻度按「天」刻，不按「每次」刻。
     同一天做三次测评时并排出现三个「11/17」，会挤在一起、像坐标轴坏了；
     这里把同一天的点归到一组，标签落在当天最后一次上，再按需隔一取一。
*/
  const dayEnds = [];
  points.forEach((p, i) => {
    const d = trendDate(p.at);
    const next = i < n - 1 ? trendDate(points[i + 1].at) : null;
    if (d && d !== next) dayEnds.push(i);
  });
  const step = dayEnds.length > 8 ? Math.ceil(dayEnds.length / 8) : 1;
  const labels = dayEnds.map((i, k) => (k % step === 0 || k === dayEnds.length - 1)
    ? `<text x="${xOf(i).toFixed(1)}" y="${H - 12}" font-size="10.5" fill="var(--ink-faint)"` +
      ` text-anchor="middle">${trendDate(points[i].at)}</text>`
    : "").join("");

  return `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-labelledby="trend-t trend-d">
      <title id="trend-t">最近 ${span} 天情绪测评趋势</title>
      <desc id="trend-d">${escapeHtml(trendDesc(points, span))}</desc>
      ${grid}${series}${labels}
    </svg>`;
}
