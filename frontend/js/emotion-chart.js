// @ts-check
/* 情绪曲线的「画图零件」—— 只有纯函数，不碰 DOM、不发请求。

 ## 为什么单独抽一个文件
 同一张折线现在要在**两个地方**画：
   1. `emotion-result.html` 测评结果页下方（最近 30 天，原先就在这儿）；
   2. `emotion-quiz.html` 测评记录区的「精简」那一栏（可切 7 / 30 / 90 / 180 天）。
      之前这一处画在 `emotion-trend.html` 心情日历页，
      后来跟着「测评明细」一起搬到测评页 —— 心情日历只记心情，不放分数曲线。
 抽出来之前，档案页要么复制一份画图代码（两份一定会漂移：改了一处忘了另一处），
 要么把整张结果页的脚本拖过去（会连带跑一遍结果页的渲染）。
 所以这里只放**不依赖页面**的函数，两个页面各自决定「什么时候画、画几天」。

 ## 三条口径（改这里要一起看）
   1. **总分 = max(抑郁, 焦虑)**，不是相加。前端 buildQuizResult 与后端
      /emotion/trend 都是这个口径。
   2. 分级门槛 4 分 = 中等、8 分 = 偏高（ratio 1/3 与 2/3）。参考线的分值
      是**从 maxScore 推出来的**，绝不写死数字 —— 量表满分会变。
   3. 时间来自后端 `created_at`（UTC，带 Z）→ 由浏览器转本地日期。

 ## 两个刻意的选择
 - **自绘 SVG，不引图表库**：项目零构建、直接 `<script>` 引入，为一张折线图
   引几十 KB 不划算；而且自绘才能让颜色全走 CSS 令牌（三套主题靠令牌覆盖生效）。
 - **横轴按测评先后等距排**，不按真实时间比例：一个月两三次测评是常态，
   按时间比例排会把点挤在同一天，完全看不出变化。代价是不体现间隔多久，
   所以文案里会写明「共 N 次」。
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
     同一天做三次测评时，原先会并排出现三个「11/17」，挤在一起还像坐标轴坏了；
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
