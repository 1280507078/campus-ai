// @ts-check
/* 测评结果页：按结果类型渲染五种报告。
 *
 *   phq —— 抑郁/焦虑两个维度 + 安慰文案 + 三件小事 + 求助提示（预警型）
 *   scl90 —— 十项因子剖面 + 总均分 GSI + 阳性项目数（同样是预警型）
 *   mbti —— 四个维度各一条左右对抗的条 + 16 型的一句话
 *   disc —— 四种风格的分 + 最突出的一维
 *   big5 —— 五个维度各一条，不做「高就好」的暗示
 *
 * ## 一条红线
 * 趣味测评（mbti / disc / big5）**不许**出现「你适合做什么」「你不擅长什么」这类判断。
 * 它们只描述倾向，没有好坏；写成能力评价会让用户拿它当筛子用（DISC 在招聘场景
 * 里就常被滥用）。所以这几种结果的文案统一是「你可能更习惯……」，不加职业建议。
 */

requireAuth();
renderTopbar("emotion");
hydrateIcons();

const resultParams = new URLSearchParams(location.search);
const wantScale = resultParams.get("scale") || "";

/** @type {any} */
let current = null;

const TONE_COLOR = { high: "var(--danger)", mid: "var(--warn)", low: "var(--ok)" };
const TONE_LABEL = { high: "偏高", mid: "中等", low: "较低" };

function fmtTime(ts) {
  if (!ts) return "—";
  const d = new Date(ts);
  if (isNaN(d.getTime())) return "—";
  const p = (n) => String(n).padStart(2, "0");
  return `测评时间：${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/** 一条左右对抗的进度条（MBTI 用） */
function versusBar(dim) {
  const leftPct = dim.aPct;
  return `
    <div class="pd-row">
      <span class="pd-side${dim.winner === dim.a ? " is-win" : ""}">${dim.a}</span>
      <div class="pd-bar" title="${dim.a} ${leftPct}% / ${dim.b} ${100 - leftPct}%">
        <i style="width:${leftPct}%"></i>
      </div>
      <span class="pd-side${dim.winner === dim.b ? " is-win" : ""}">${dim.b}</span>
    </div>
    <div class="pd-meta">
      <span>${MBTI_DIMS[dim.key].label}</span>
      <span>${dim.a} ${leftPct}% · ${dim.b} ${100 - leftPct}%${dim.even ? "（打平）" : ""}</span>
    </div>`;
}

/** 一条单向的分数条（大五 / DISC 用） */
function scoreBar(opt) {
  const pct = Math.max(0, Math.min(100, opt.pct));
  return `
    <div class="pd-row">
      <span class="pd-side">${escapeHtml(opt.left)}</span>
      <div class="pd-bar"><i style="width:${pct}%; background:${opt.color || "var(--brand)"}"></i></div>
      <span class="pd-side">${escapeHtml(opt.right || "")}</span>
    </div>
    <div class="pd-meta"><span>${escapeHtml(opt.metaLeft)}</span><span>${escapeHtml(opt.metaRight)}</span></div>`;
}

/* ---------------- 四种结果 ---------------- */

/** SCL-90 的一条因子：名字 + 均分条 + 数值（参考线画在均分 2 的位置） */
function sclRow(f) {
  const pct = Math.max(0, Math.min(100, f.pct));
  const line = ((2 - 1) / 4) * 100;          // 均分 2 分 = 25%
  return `
    <div class="scl-row${f.over ? " is-over" : ""}">
      <div class="scl-name">${escapeHtml(f.name)}<span class="scl-count">${f.count} 题</span></div>
      <div class="scl-bar">
        <i style="width:${pct}%; background:${SCL_BAR_COLOR}"></i>
        <b class="scl-line" style="left:${line}%" title="参考线：均分 2 分"></b>
      </div>
      <div class="scl-val">${f.mean.toFixed(2)}</div>
    </div>`;
}

function renderScl(r) {
  const advice = sclAdvice(r);
  const over = r.factors.filter((f) => f.over);

  document.getElementById("result-hero").innerHTML = `
    <div class="rh-wrap">
      <div class="rh-main">
        <div class="rh-title">${escapeHtml(advice.headline)}</div>
        <p class="rh-body">${escapeHtml(advice.body)}</p>
      </div>
      <div class="rh-score">
        <div class="rh-num" style="color:${TONE_COLOR[advice.tone]}">${r.total}</div>
        <div class="rh-max">/ ${r.max}</div>
        <div class="tag" style="margin-top:6px;">${escapeHtml(r.overallLevel)}</div>
      </div>
    </div>`;

  document.getElementById("result-body").innerHTML = `
    <div class="result-grid" style="margin-bottom:20px;">
      <div class="card dim-card">
        <div class="dim-head">
          <span class="h-ico" data-icon="target" data-icon-size="20"></span>
          <div>
            <div class="dim-title">总均分 GSI</div>
            <div class="muted" style="font-size:12.5px;">总分 ÷ 90 题</div>
          </div>
          <span class="dim-score" style="color:${TONE_COLOR[advice.tone]}">${r.gsi.toFixed(2)}<small>/5</small></span>
        </div>
        <div class="bar" style="margin-top:12px;">
          <i style="width:${Math.round(((r.gsi - 1) / 4) * 100)}%; background:${TONE_COLOR[advice.tone]}"></i>
        </div>
        <div class="spread" style="margin-top:8px;">
          <span class="muted">1 分</span><span class="tag">${escapeHtml(r.overallLevel)}</span><span class="muted">5 分</span>
        </div>
      </div>

      <div class="card dim-card">
        <div class="dim-head">
          <span class="h-ico" data-icon="check" data-icon-size="20"></span>
          <div>
            <div class="dim-title">阳性项目</div>
            <div class="muted" style="font-size:12.5px;">打了 2 分及以上的题</div>
          </div>
          <span class="dim-score">${r.positive}<small>/90</small></span>
        </div>
        <div class="bar" style="margin-top:12px;">
          <i style="width:${Math.round((r.positive / 90) * 100)}%; background:var(--planner)"></i>
        </div>
        <div class="spread" style="margin-top:8px;">
          <span class="muted">0 项</span>
          <span class="tag">${over.length ? `${over.length} 个因子均分 >2` : "各因子均在参考线内"}</span>
          <span class="muted">90 项</span>
        </div>
      </div>
    </div>

    <div class="card" style="margin-bottom:20px;">
      <h2 class="acc-title">十项因子剖面</h2>
      <div class="scl-list">
        ${r.factors.map(sclRow).join("")}
      </div>
      <p class="muted" style="margin:14px 0 0; font-size:12.5px;">
        每一条是该因子所有题的平均分（1 分＝从无，5 分＝严重）；虚线是 2 分的常用参考线。
        十维**没有总分排名**，也不存在「哪一维不好」—— 看图是看形状，不是看谁高谁低。
      </p>
    </div>

    <div class="card" style="margin-bottom:20px;">
      <h2 style="display:flex; align-items:center; margin-top:0;">
        <span class="h-ico" data-icon="sparkle" data-icon-size="20"></span>接下来可以做的三件小事
      </h2>
      <div>${sclActions(r).map((a, i) => `
        <div class="action-row"><span class="action-no">${i + 1}</span><span>${escapeHtml(a)}</span></div>`).join("")}</div>
    </div>`;

  /* 三条档位，不要只写「有/没有预警」：
     GSI 2.11 + 6 个因子 >2 的情况，如果只给一条绿色的「都没超参考线」，
     和上面那张「6 个因子均分 >2」的卡直接打架。
*/
  const helpBox = document.getElementById("result-help");
  if (sclNeedHelp(r)) {
    helpBox.innerHTML = `<div class="alert error">
         <span class="h-ico" data-icon="alert" data-icon-size="18"></span>
         <div>
           <b>这不是你一个人的问题，也不用自己硬扛。</b><br>
           建议联系学校心理健康中心做一次专业评估，或拨打全国心理援助热线
           <b>400-161-9995</b>（24 小时）。如果需要紧急帮助，请直接联系辅导员或就近的医疗机构。
         </div>
       </div>`;
  } else if (over.length) {
    helpBox.innerHTML = `<div class="alert warn">
         <span class="h-ico" data-icon="alert" data-icon-size="18"></span>
         <div>
           有 <b>${over.length}</b> 项的均分略高于 2 分的参考线（${over.map((f) => f.name).join("、")}）。
           这不算异常，但值得留意：把睡眠和节奏调回来，两周后再测一次看有没有回落；
           如果一直不降，找专业老师聊聊会更省力。
         </div>
       </div>`;
  } else {
    helpBox.innerHTML = `<div class="alert ok">
         <span class="h-ico" data-icon="check" data-icon-size="18"></span>
         <div>十项都没有超出参考线。隔一两个月再做一次，能看出变化。</div>
       </div>`;
  }

  document.getElementById("result-note").textContent =
    "SCL-90（90 题 / 十项因子）自评，题目按各因子的公开描述改编，不是官方量表。"
    + "结果仅供自我参考，不作为医学诊断；总分 ≥160、阳性项目 >43、或任一因子均分 >2 时需要留意。";
}

function renderPhq(r) {
  const advice = phqAdvice(r);
  const maxDep = (r.dimMax && r.dimMax.depression) || 12;
  const maxAnx = (r.dimMax && r.dimMax.anxiety) || 12;

  document.getElementById("result-hero").innerHTML = `
    <div class="spread" style="align-items:flex-start;">
      <div style="flex:1; min-width:220px;">
        <div class="rh-title">${escapeHtml(advice.headline)}</div>
        <p class="rh-body">${escapeHtml(advice.body)}</p>
      </div>
      <div class="rh-score">
        <div class="rh-num" style="color:${TONE_COLOR[advice.tone]}">${r.overallScore}</div>
        <div class="rh-max">/ ${r.max}</div>
        <div class="tag" style="margin-top:6px;">${escapeHtml(TONE_LABEL[advice.tone] || "")}</div>
      </div>
    </div>`;

  document.getElementById("result-body").innerHTML = `
    <div class="result-grid" style="margin-bottom:20px;">
      <div class="card dim-card">
        <div class="dim-head">
          <span class="h-ico" data-icon="emotion" data-icon-size="20"></span>
          <div>
            <div class="dim-title">抑郁维度</div>
            <div class="muted" style="font-size:12.5px;">${r.scale === "phq-full" ? "PHQ-9 全部 9 题" : "PHQ-9 前 4 题"}</div>
          </div>
          <span class="dim-score" style="color:${TONE_COLOR[r.depressionTone]}">${r.depression}<small>/${maxDep}</small></span>
        </div>
        <div class="bar" style="margin-top:12px;">
          <i style="width:${Math.round((r.depression / maxDep) * 100)}%; background:${TONE_COLOR[r.depressionTone]}"></i>
        </div>
        <div class="spread" style="margin-top:8px;">
          <span class="muted">0 分</span><span class="tag">${escapeHtml(r.depressionLevel)}</span><span class="muted">${maxDep} 分</span>
        </div>
      </div>

      <div class="card dim-card">
        <div class="dim-head">
          <span class="h-ico" data-icon="brain" data-icon-size="20"></span>
          <div>
            <div class="dim-title">焦虑维度</div>
            <div class="muted" style="font-size:12.5px;">${r.scale === "phq-full" ? "GAD-7 全部 7 题" : "GAD-7 前 4 题"}</div>
          </div>
          <span class="dim-score" style="color:${TONE_COLOR[r.anxietyTone]}">${r.anxiety}<small>/${maxAnx}</small></span>
        </div>
        <div class="bar" style="margin-top:12px;">
          <i style="width:${Math.round((r.anxiety / maxAnx) * 100)}%; background:${TONE_COLOR[r.anxietyTone]}"></i>
        </div>
        <div class="spread" style="margin-top:8px;">
          <span class="muted">0 分</span><span class="tag">${escapeHtml(r.anxietyLevel)}</span><span class="muted">${maxAnx} 分</span>
        </div>
      </div>
    </div>

    <div class="card" style="margin-bottom:20px;">
      <h2 style="display:flex; align-items:center; margin-top:0;">
        <span class="h-ico" data-icon="sparkle" data-icon-size="20"></span>接下来可以做的三件小事
      </h2>
      <div>${phqActions(r).map((a, i) => `
        <div class="action-row"><span class="action-no">${i + 1}</span><span>${escapeHtml(a)}</span></div>`).join("")}</div>
    </div>`;

  document.getElementById("result-help").innerHTML = phqNeedHelp(r)
    ? `<div class="alert error">
         <span class="h-ico" data-icon="alert" data-icon-size="18"></span>
         <div>
           <b>你不是一个人在面对这些。</b><br>
           建议联系学校心理健康中心进行专业评估，或拨打全国心理援助热线
           <b>400-161-9995</b>（24 小时）。如果需要紧急帮助，请直接联系辅导员或就近的医疗机构。
         </div>
       </div>`
    : `<div class="alert ok">
         <span class="h-ico" data-icon="check" data-icon-size="18"></span>
         <div>目前没有明显的预警信号。定期做一次自评，有助于及早发现情绪的变化。</div>
       </div>`;

  document.getElementById("result-note").textContent =
    `${r.scale === "phq-full" ? "PHQ-9（9 题）/ GAD-7（7 题）" : "PHQ-9 / GAD-7 各取前 4 题"}自评，仅供自我参考，不作为医学诊断。`;
}

function renderMbti(r) {
  const meta = r.meta || {};
  document.getElementById("result-hero").innerHTML = `
    <div style="min-width:220px;">
      <div class="rh-title">你的倾向是 <span class="mbti-code">${escapeHtml(r.type)}</span>${meta.name ? ` · ${escapeHtml(meta.name)}` : ""}</div>
      <p class="rh-body">${escapeHtml(meta.line || "四个维度上你更倾向这一侧。")}</p>
      <div class="row tight" style="margin-top:10px;">
        ${(meta.tags || []).map((t) => `<span class="tag">${escapeHtml(t)}</span>`).join("")}
      </div>
    </div>`;

  document.getElementById("result-body").innerHTML = `
    <div class="card" style="margin-bottom:20px;">
      <h2 class="acc-title">四个维度</h2>
      ${r.dims.map(versusBar).join("")}
      <p class="muted" style="margin:14px 0 0; font-size:12.5px;">
        条越长的那一侧，是你更常用的方式。${r.even.length ? `其中 ${r.even.join(" / ")} 打平了，说明两个方向你都用得差不多，别把它当定论。` : ""}
      </p>
    </div>`;

  document.getElementById("result-note").textContent =
    "四个维度的倾向本来就会随情境变化，MBTI 也只是其中一种描述方式（且是商标）。题目按公开描述改编，不是官方测试，仅供自我了解。";
}

function renderDisc(r) {
  const dims = ["D", "I", "S", "C"].map((k) => ({
    key: k,
    ...DISC_DIMS[k],
    score: r.scores[k],
    pct: r.pct[k],
  }));
  const top = dims.find((d) => d.key === r.top);
  const tieTxt = r.tie.length > 1 ? `（${r.tie.join(" / ")} 并列）` : "";

  document.getElementById("result-hero").innerHTML = `
    <div style="min-width:220px;">
      <div class="rh-title">你最常用的是 <span class="mbti-code">${escapeHtml(r.top)}</span> · ${escapeHtml(top.name)}${tieTxt}</div>
      <p class="rh-body">${escapeHtml(top.line)}</p>
      <p class="muted" style="margin:8px 0 0; font-size:12.5px;">
        这只是「你习惯怎么做」，不是能力强弱，也不代表你只能这样。
      </p>
    </div>`;

  document.getElementById("result-body").innerHTML = `
    <div class="card" style="margin-bottom:20px;">
      <h2 class="acc-title">四种风格的相对高低</h2>
      ${dims.map((d) => scoreBar({
        left: d.key,
        right: "",
        pct: d.pct,
        metaLeft: `${d.name} ${d.en}`,
        metaRight: `原始分 ${d.score}`,
        // 并列第一的都要高亮，不能只给数组里的第一个上色
        color: d.score === r.scores[r.top] ? "var(--brand)" : "var(--line)",
      })).join("")}
      <p class="muted" style="margin:14px 0 0; font-size:12.5px;">
        每组选「最像」记 +2、「最不像」记 −1，所以原始分可能为负 —— 负数只表示
        你很少用这种方式，不代表它「差」。
      </p>
    </div>`;

  document.getElementById("result-note").textContent =
    "DISC 描述的是行为风格，换个环境（换了团队、换了任务）表现可能不同，不适合用来给人贴标签或做筛选。";
}

function renderBig5(r) {
  const dims = r.dims;
  document.getElementById("result-hero").innerHTML = `
    <div style="min-width:220px;">
      <div class="rh-title">你的五维画像</div>
      <p class="rh-body">
        ${dims.map((d) => `${d.name}${d.level}`).join("、")}。
        五条分数没有总分，也不存在「好的组合」——每一维的两端都有它的用处。
      </p>
    </div>`;

  document.getElementById("result-body").innerHTML = `
    <div class="card" style="margin-bottom:20px;">
      <h2 class="acc-title">五个维度</h2>
      ${dims.map((d) => scoreBar({
        left: d.name,
        right: "",
        pct: d.pct,
        metaLeft: `${d.en} · ${d.level}`,
        metaRight: `${d.score} 分 / 60`,
        // 五维统一用一个颜色：给 N 单独上粉色会暗示「这个维度不好」，
        // 而这里恰恰要说「两端都有用」。
        color: "var(--planner)",
      })).join("")}
      <p class="muted" style="margin:14px 0 0; font-size:12.5px;">
        ${dims.map((d) => `${d.name}：${d.desc}。`).join(" ")}
      </p>
    </div>`;

  document.getElementById("result-note").textContent =
    "大五（OCEAN）是研究中最常用的人格框架，但分数仍然只是自评的结果，受当天状态影响，不作为诊断或评价依据。";
}

/* ---------------- 渲染入口 ---------------- */
function render() {
  const all = allQuizResults();
  if (!all.length) {
    document.getElementById("empty-card").hidden = false;
    document.getElementById("result-main").hidden = true;
    return;
  }

  current = (wantScale && loadQuizResult(wantScale)) || all[0];
  document.getElementById("empty-card").hidden = true;
  document.getElementById("result-main").hidden = false;

  const scale = quizScale(current.scale);
  document.getElementById("result-title").textContent = scale ? `${scale.name} · 结果` : "你的测评结果";
  document.getElementById("result-time").textContent = fmtTime(current.at);

  if (current.kind === "mbti") renderMbti(current);
  else if (current.kind === "disc") renderDisc(current);
  else if (current.kind === "big5") renderBig5(current);
  else if (current.kind === "scl90") renderScl(current);
  else renderPhq(current);

  renderOthers(all, current);
  hydrateIcons();
  revealResult();

  // 常规测评才画趋势（趣味测评没有抑郁/焦虑分数）
  if (current.kind === "phq") renderTrend();
}

/* ---------------- 结果「定格」 ----------------
 这一页是整条测评的落点。原来的写法是分数直接砸出来、条形一出生就是终值 ——
 但那几条 `width` 过渡（.bar > i / .pd-bar i / .scl-bar i）其实一直在样式里，
 只是元素创建时就带着终值，过渡永远不会被触发。这里补的是**起点**：
 数字从 0 滚到实际值，条形从 0 长到占比，十维那组按行错开。
 减少动效偏好下整段跳过，直接给终值（信息一点不少）。 */
const REVEAL_MS = 620;

function countUp(el, to) {
  const t0 = performance.now();
  const tick = (t) => {
    const k = Math.min(1, (t - t0) / REVEAL_MS);
    /* easeOutCubic：起步快、收尾稳，最后几帧不会「跳」一下 */
    el.textContent = String(Math.round(to * (1 - Math.pow(1 - k, 3))));
    if (k < 1) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

function revealResult() {
  if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const main = document.getElementById("result-main");
  if (!main) return;

  /* 大分数：只有数字型的量表有 .rh-num（MBTI / DISC 是分类结果，没有分数） */
  const big = main.querySelector(".rh-num");
  if (big) {
    const n = Number((big.textContent || "").replace(/[^\d]/g, ""));
    if (Number.isFinite(n) && n > 0) {
      big.textContent = "0";
      countUp(big, n);
    }
  }

  /* 条形：读回行内终值 -> 归零 -> 下一帧放回去，交给 CSS 过渡。
     错开 40ms 是为了让 SCL-90 那十行像「一行行扫过去」，全排一起会糊成一片。 */
  const bars = [...main.querySelectorAll(".bar > i, .pd-bar > i, .scl-bar > i")];
  bars.forEach((el, i) => {
    const to = el.style.width;
    if (!to || !/%$/.test(to)) return;
    el.style.width = "0%";
    el.style.transitionDelay = Math.min(i * 40, 240) + "ms";
    requestAnimationFrame(() => requestAnimationFrame(() => { el.style.width = to; }));
  });
}

/** 其他量表的结果入口：一个设备上做过几份就列几个 */
function renderOthers(all, cur) {
  const box = document.getElementById("other-results");
  const rest = all.filter((r) => r.scale !== cur.scale);
  if (!rest.length) { box.hidden = true; return; }
  box.hidden = false;
  box.innerHTML = `
    <h2 class="acc-title">这台设备上的其他结果</h2>
    <div class="row" style="gap:8px; flex-wrap:wrap;">
      ${rest.map((r) => {
        const s = quizScale(r.scale);
        // 标签要给出「一眼能区分」的东西：类型字母 / 主导风格 / 分数。
        // 之前统一用量表名，phq 会显示成「情绪状态 · 精简 · 情绪状态 · 精简」。
        const label = r.kind === "mbti" ? r.type
          : r.kind === "disc" ? r.top
          : r.kind === "big5" ? "五维"
          : r.kind === "scl90" ? `GSI ${Number(r.gsi || 0).toFixed(2)}`
          : (r.overallScore != null ? `${r.overallScore} 分` : "已做");
        return `<a class="btn ghost sm" href="emotion-result.html?scale=${encodeURIComponent(r.scale)}">
          ${escapeHtml(s ? s.name : r.scale)} · ${escapeHtml(String(label))}
        </a>`;
      }).join("")}
    </div>
    <p class="muted" style="margin:10px 0 0; font-size:12.5px;">
      结果只存在这台设备的浏览器里；换设备看不到。
    </p>`;
}

/** 30 天趋势（只有常规测评有） */
async function renderTrend() {
  const card = document.getElementById("trend-card");
  if (!card) return;
  card.hidden = false;
  card.innerHTML = `<h2 class="acc-title">最近 30 天的常规测评</h2><div class="skel-line w60"></div>`;
  try {
    const res = await api("/emotion/trend?days=30");
    const points = (res && res.points) || [];
    const maxScore = Number((res && res.maxScore) || 12);
    if (!points.length) {
      card.innerHTML = `<h2 class="acc-title">最近 30 天的常规测评</h2>
        <p class="muted" style="margin:0;">这 30 天只有这一次记录，多做几次就能看到曲线。</p>`;
      return;
    }
    card.innerHTML = `
      <h2 class="acc-title">最近 30 天的常规测评</h2>
      <div class="trend-chart">${buildTrendChart(points, maxScore, 30)}</div>
      <p class="muted" style="margin:10px 0 0; font-size:12.5px;">
        共 ${points.length} 次。虚线是量表的「中等 / 偏高」参考线，不是诊断线。
        这条线只是你自己填过的分数，用来看变化，<b>不做预测</b>。
        完整的曲线和明细在 <a href="emotion-quiz.html">测评页</a>。
      </p>`;
  } catch {
    card.innerHTML = `<h2 class="acc-title">最近 30 天的常规测评</h2>
      <p class="muted" style="margin:0;">趋势暂时取不到。</p>`;
  }
}

render();
