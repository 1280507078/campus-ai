// @ts-check
/* 管理后台：数据大屏（ECharts）+ 用户反馈回复。

 ## 为什么只有「数据」和「反馈」
   需求：管理页只管这两件事，
   「主页 / 学业规划 / 情绪陪伴 / 地图导航」那些是**用户界面**的入口，
   不挂在管理页上（所以本文件不再调 renderTopbar）。

 ## 四条口径
   1. **权限只在后端**。这里先问一次 /auth/me 的 is_admin，只是为了不要把
      后台界面摆给普通用户看；真正的门是 /api/admin/* 上的 get_admin_user，
      改 localStorage 让界面出现，请求照样 403。
   2. **统计数字不在前端算**。后端一次给齐，前端只负责显示 ——
      前端自己数会被分页截断（200 个用户只拉到 50 条，统计就永远 50）。
   3. **统计不含管理员**（后端就排掉了）。这条是用户明确要的：
      「数据不要识别管理员，识别的是用户的数据」——看板上永远是**用户**的数字，
      管理员自己进来看看板，不会让"注册用户 +1"。
   4. **回复是单向的**：管理员回一条，用户在自己的反馈页看到。
*/
/* 这是「数据」那一页（反馈在 admin-feedback.html，两个页面分开） */
renderTopbar("admin");
hydrateIcons();
if (!getToken()) location.href = "login.html";

/** 最近一次统计（切主题时要用它重画，不能重新请求） */
let lastStats = /** @type {any} */ (null);

const el = (id) => document.getElementById(id);

/** ISO（UTC）-> 本地「10 月 19 日 19:30」 */
function adTime(iso) {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso || "";
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getMonth() + 1} 月 ${d.getDate()} 日 ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/** 时分秒，用于「最后刷新 17:42:03」这种实时感更强的时间戳 */
function hms(d) {
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

/* ============ 1. 权限闸门 ============ */
/* 会话已经不可用（账号被注销 / token 过期）时的统一出口。

 为什么要单独处理：这一页每 10 秒轮询一次 /admin/stats，账号被注销之后
   每次都是 401。这时 `api()` 若直接把人踹到登录页，连一句解释都没有；
   留在本页又只有「取数失败，一会儿自动重试」—— 两条路都看不出
   「账号已经不存在了」。

 @param {boolean} deleted true=账号已注销；false=token 过期
 @returns {void}
*/
function showAuthLost(deleted) {
  stopRealtime();                        // 不再空转出 401
  const title = deleted ? "账号已注销" : "登录已失效";
  const text = deleted
    ? "这个账号的数据已全部删除，统计里不再包含它。"
    : "登录状态已过期，请重新登录后再看数据。";

  const banner = el("ad-auth-lost");
  if (banner) {
    const t = banner.querySelector(".aal-title");
    const d = banner.querySelector(".aal-text");
    if (t) t.textContent = title;
    if (d) d.textContent = text;
    banner.hidden = false;
  }

  // 一进来就失效（还没画过任何数字）：走「没有访问权限」那张卡，别留一片空白。
  if (!el("ad-body") || el("ad-body").hidden) {
    const tt = el("ad-denied-title");
    if (tt) tt.textContent = title;
    el("ad-denied-msg").textContent = text;
    const back = el("ad-denied-back");
    const login = el("ad-denied-login");
    if (back) back.hidden = true;        // 「回到我的」也进不去（同样 401）
    if (login) login.hidden = false;
    el("ad-denied").hidden = false;
  }
  setLive("err", title);
}

async function gate() {
  try {
    // soft401：让本页自己说明「账号已注销」，而不是被 api() 静默踹走
    const me = await api("/auth/me", { soft401: true });
    setUser(me);                        // 顺便把 is_admin 写回本地，供「我的」页用
    if (!me || !me.is_admin) {
      el("ad-denied-msg").textContent = `当前登录的是「${(me && (me.nickname || me.username)) || "未知账号"}」，不是管理员账号。`;
      el("ad-denied").hidden = false;
      return false;
    }
    el("ad-body").hidden = false;
    return true;
  } catch (e) {
    const err = /** @type {any} */ (e);
    if (err && err.status === 401) {
      showAuthLost(err.reason === "deleted");
      return false;
    }
    el("ad-denied-msg").textContent = "取不到登录状态：" +
      (/** @type {Error} */ (e).message || "请重新登录后再试");
    el("ad-denied").hidden = false;
    return false;
  }
}

/* ============ 2. 主题令牌 -> 图表配色 ============
 * Canvas 画不出 CSS 变量，所以每次画之前把令牌**读成具体颜色**再喂给 ECharts。
 * 这样切主题（含跟随系统切深色）时图表跟着变，不用维护第二套配色表。
 */
function tokens() {
  const cs = getComputedStyle(document.documentElement);
  const v = (n, fb) => (cs.getPropertyValue(n) || "").trim() || fb;
  return {
    brand: v("--brand", "#0891b2"),
    brand2: v("--brand-2", "#2563eb"),
    planner: v("--planner", "#3b82f6"),
    emotion: v("--emotion", "#ec4899"),
    map: v("--map", "#10b981"),
    warn: v("--warn", "#f59e0b"),
    danger: v("--danger", "#ef4444"),
    ink: v("--ink", "#1a1f2e"),
    soft: v("--ink-soft", "#5b6478"),
    faint: v("--ink-faint", "#646e85"),
    line: v("--line", "#e7eaf3"),
    card: v("--card", "#ffffff"),
  };
}

/* 折线图的四色。

 **刻意不用功能令牌**：--brand(青 #0891b2) 与 --planner(蓝 #3b82f6) 色相接近，
 --emotion(粉 #ec4899) 与 --danger(红 #ef4444) 只差 25°，四条线叠在一起根本分不清
 哪条是哪条。
 这里换成色相间隔 ≥45° 的一组：蓝 220° / 青绿 175° / 琥珀 38° / 玫红 330°。
 深色主题给一组更亮的同色相，不然青绿和蓝在深底上会发黑。
 切主题会重画图表（见 admin.js 的主题监听），所以这里按当前主题取值即可。
*/
function linePalette() {
  const dark = (document.documentElement.getAttribute("data-theme") || "") === "dark";
  return dark
    ? ["#60a5fa", "#2dd4bf", "#fbbf24", "#f472b6"]
    : ["#2563eb", "#0d9488", "#d97706", "#db2777"];
}

/* ============ 3. KPI 数字 ============ */
function kpiList(s) {
  const n = (v) => String(v == null ? 0 : v);
  // 各量表次数（后端 emotion.byScale 给的累计分布）
  const byScale = (s.emotion && s.emotion.byScale) || [];
  const scaleCount = (k) => {
    const hit = byScale.find((x) => x.scale === k);
    return hit ? hit.count : 0;
  };
  const m = s.moods || {};
  // 失物招领：补进看板 —— 审核队列和「待回复反馈」是同一类事，
  //   只挂在列表页的话，看板上会唯独缺这一件事。
  const lf = s.lostfound || {};
  return [
    { label: "注册用户", value: n(s.users.total), sub: `近 7 天 +${n(s.users.new7d)}` },
    { label: "7 天活跃", value: n(s.users.active7d), sub: "测评 / 心情 / 学业规划 / 反馈 / 待办" },
    { label: "有课表的人", value: n(s.users.withCourses), sub: `课程 ${n(s.courses.total)} 条` },
    { label: "学业规划对话", value: n(s.plans.chats), sub: `覆盖 ${n(s.plans.users)} 人 · 近 7 天 ${n(s.plans.updated7d)}` },
    // 情绪测评下面把「完整版」单独点出来 —— 五种量表里
    //   只有它会出十维剖面，答辩最常被追问「完整版真的有人做完 90 题吗」。
    { label: "情绪测评", value: n(s.emotion.assessments), sub: `覆盖 ${n(s.emotion.users)} 人 · SCL-90 ${n(scaleCount("scl90"))} 次` },
    // 叫「打卡」不叫「记录」：文字那一栏（mood_notes）才是「记录」，
    // 这一格数的是日历上点过的表情，两个词混用会让人以为同一个数。
    { label: "心情打卡", value: n(m.total), sub: `覆盖 ${n(m.users)} 人 · 今天 ${n(m.today)} 条` },
    // 文字记录（mood_notes）单开一格：它是「只写字不点表情也能发」的另一条路径，
    //   混进「心情打卡」会让那个数变成两种东西相加。凑满 12 格 = 4 行，不留半行。
    { label: "心情文字", value: n(m.notes), sub: "只写字、不点表情也能发" },
    { label: "情绪陪伴对话", value: n(s.emotion.chats), sub: "已保存的会话" },
    { label: "待办", value: n(s.todos.total), sub: `已完成 ${n(s.todos.done)} 条` },
    { label: "待回复反馈", value: n(s.feedback.pending), sub: `共 ${n(s.feedback.total)} 条`, hot: Number(s.feedback.pending) > 0 },
    {
      label: "失物招领", value: n(lf.total),
      sub: `待审 ${n(lf.pending)} · 板上在找 ${n(lf.onBoard)}`,
      hot: Number(lf.pending) > 0,
    },
    // 认领申请是失物那条线的下一步（拾获人 → 失主），
    //   只挂在列表页里就没人知道「有几个在等我确认」。
    {
      label: "失物认领", value: n(lf.claims),
      sub: `待确认 ${n(lf.claimsPending)} 条`,
      hot: Number(lf.claimsPending) > 0,
    },
  ];
}

function renderKpis(s) {
  el("ad-kpis").innerHTML = kpiList(s).map((c) => `
    <div class="adm-kpi${c.hot ? " is-hot" : ""}">
      <div class="k-label">${escapeHtml(c.label)}</div>
      <div class="k-num">${escapeHtml(c.value)}</div>
      <div class="k-sub">${escapeHtml(c.sub)}</div>
    </div>`).join("");

  // 情绪均值只陈述数字，不做判断（模块红线：不写「好转 / 恶化」）
  const e = s.emotion;
  // 满分不再写死 12：精简版是 27（16 题），老数据里还有 8 题版的 12。
  // 后端把这一批记录的 max 取最大传上来（emotion.maxScore），前端跟着它说。
  const emoTxt = e.assessed30d
    ? `近 30 天有抑郁/焦虑分的测评 ${e.assessed30d} 次，抑郁维度均值 ${e.avgDepression30d} 分、焦虑维度均值 ${e.avgAnxiety30d} 分（满分 ${Number(e.maxScore) || 27}）。`
    : "近 30 天没有带分数的测评记录。";
  el("ad-generated").textContent =
    `统计时间 ${adTime(s.generatedAt)} · 口径不含管理员账号 · ${emoTxt}`;
}

/* ============ 4. 图表 ============ */
const charts = {};
/** @param {string} id */
function chartOf(id) {
  if (!charts[id]) {
    const dom = el(id);
    if (!dom) return null;
    charts[id] = echarts.init(dom, null, { renderer: "canvas" });
  }
  return charts[id];
}

/** 空数据时的统一提示（不要画一张空白坐标系，看着像坏了） */
const EMPTY = (t) => ({
  graphic: {
    type: "text", left: "center", top: "middle",
    style: { text: t, fill: tokens().faint, fontSize: 12.5 },
  },
});

function axisStyle(t) {
  return {
    axisLine: { lineStyle: { color: t.line } },
    axisTick: { show: false },
    axisLabel: { color: t.faint, fontSize: 11 },
    splitLine: { lineStyle: { color: t.line, type: "dashed" } },
  };
}

/* ---- 4.1 近 7 天走势 ---- */
function drawDaily(daily) {
  const t = tokens();
  const ch = chartOf("ch-daily");
  if (!ch) return;
  const rows = Array.isArray(daily) ? daily : [];
  const flat = rows.flatMap((r) => [r.users, r.plans, r.assessments, r.feedback].map(Number));
  if (!rows.length || Math.max(0, ...flat) === 0) {
    ch.setOption(EMPTY("近 7 天还没有任何记录"), true);
    return;
  }
  // 四条线用**独立的图表色板**，不跟功能色令牌走（理由见 linePalette 注释）
  const pal = linePalette();
  const series = [
    { key: "users", label: "新用户", color: pal[0] },
    { key: "plans", label: "学业规划", color: pal[1] },
    { key: "assessments", label: "测评", color: pal[2] },
    { key: "feedback", label: "反馈", color: pal[3] },
  ];
  ch.setOption({
    color: series.map((s) => s.color),
    // right 不能太小：最后一个日期标签（11/16）是**从刻度点往右画**的，
    // 只留 12px 时它会被画布右边缘切掉半个字（截图里就是「11/1…」）。
    grid: { left: 8, right: 26, top: 30, bottom: 4, containLabel: true },
    tooltip: {
      trigger: "axis",
      backgroundColor: t.card, borderColor: t.line,
      textStyle: { color: t.ink, fontSize: 12 },
    },
    legend: {
      top: 0, right: 0, icon: "roundRect", itemWidth: 9, itemHeight: 9,
      textStyle: { color: t.soft, fontSize: 11.5 },
    },
    xAxis: { type: "category", boundaryGap: false, data: rows.map((r) => r.label), ...axisStyle(t) },
    // 计数是整数，纵轴必须留余量：数据最大只有 1 时，max 取 2 才看得出高低差。
    //   不留余量的话所有点都贴在顶边，看着像"掉下来一条线"。
    yAxis: {
      type: "value", minInterval: 1,
      max: (v) => Math.max(1, Math.ceil((v.max || 0) * 1.25)),
      ...axisStyle(t),
    },
    series: series.map((s) => ({
      // 不用 smooth：0/1 这种两三个点的计数，平滑插值会拱出"浪"，
      //   看起来像数据在剧烈波动，只是 0 和 1 两个值。
      name: s.label, type: "line", smooth: false, symbolSize: 5,
      lineStyle: { width: 2 },
      areaStyle: s.key === "users" ? { opacity: 0.10 } : undefined,
      data: rows.map((r) => Number(r[s.key]) || 0),
    })),
  }, true);
}

/* ---- 4.2 反馈类型分布 ---- */
function drawFbKind(fb) {
  const t = tokens();
  const ch = chartOf("ch-fbkind");
  if (!ch) return;
  const kinds = (fb.byKind || []).filter((k) => Number(k.count) > 0);
  if (!kinds.length) {
    ch.setOption(EMPTY("还没有用户反馈"), true);
    return;
  }
  ch.setOption({
    color: [t.brand, t.warn, t.planner, t.faint],
    tooltip: {
      trigger: "item", backgroundColor: t.card, borderColor: t.line,
      textStyle: { color: t.ink, fontSize: 12 },
    },
    legend: {
      bottom: 0, icon: "circle", itemWidth: 8, itemHeight: 8,
      textStyle: { color: t.soft, fontSize: 11.5 },
    },
    series: [{
      type: "pie", radius: ["46%", "68%"], center: ["50%", "44%"],
      avoidLabelOverlap: true,
      itemStyle: { borderColor: t.card, borderWidth: 2 },
      label: { color: t.soft, fontSize: 11.5, formatter: "{b} {c}" },
      labelLine: { length: 8, length2: 8, lineStyle: { color: t.line } },
      data: kinds.map((k) => ({ name: k.label, value: Number(k.count) })),
    }],
  }, true);
}

/* ---- 4.3 用户构成（有课表 / 没课表） ---- */
function drawUsers(u) {
  const t = tokens();
  const ch = chartOf("ch-users");
  if (!ch) return;
  const total = Number(u.total) || 0;
  const withC = Number(u.withCourses) || 0;
  if (!total) {
    ch.setOption(EMPTY("还没有注册用户"), true);
    return;
  }
  ch.setOption({
    color: [t.brand, t.faint],
    tooltip: {
      trigger: "item", backgroundColor: t.card, borderColor: t.line,
      textStyle: { color: t.ink, fontSize: 12 },
    },
    series: [{
      type: "pie", radius: ["52%", "72%"], center: ["50%", "48%"],
      itemStyle: { borderColor: t.card, borderWidth: 2 },
      label: {
        show: true, position: "center", formatter: `${total}\n注册用户`,
        color: t.ink, fontSize: 13, lineHeight: 18, fontWeight: 700,
      },
      emphasis: { label: { show: true } },
      data: [
        { name: "有课表", value: withC },
        { name: "还没课表", value: Math.max(0, total - withC) },
      ],
    }],
    legend: {
      bottom: 0, icon: "circle", itemWidth: 8, itemHeight: 8,
      textStyle: { color: t.soft, fontSize: 11.5 },
    },
  }, true);
}

/* ---- 4.4 待办完成率 ---- */
function drawTodo(td) {
  const t = tokens();
  const ch = chartOf("ch-todo");
  if (!ch) return;
  const total = Number(td.total) || 0;
  const done = Number(td.done) || 0;
  if (!total) {
    ch.setOption(EMPTY("还没有待办"), true);
    return;
  }
  const rate = Math.round((done / total) * 100);
  ch.setOption({
    series: [{
      type: "gauge", startAngle: 210, endAngle: -30, radius: "92%", center: ["50%", "58%"],
      min: 0, max: 100, splitNumber: 4,
      progress: { show: true, width: 12, itemStyle: { color: t.map } },
      axisLine: { lineStyle: { width: 12, color: [[1, t.line]] } },
      axisTick: { show: false },
      splitLine: { length: 8, lineStyle: { color: t.line } },
      axisLabel: { color: t.faint, fontSize: 10, distance: 12 },
      pointer: { width: 3, itemStyle: { color: t.soft } },
      detail: {
        valueAnimation: true, formatter: "{value}%", offsetCenter: [0, "-6%"],
        color: t.ink, fontSize: 22, fontWeight: 700,
      },
      title: { show: false },
      data: [{ value: rate }],
    }],
  }, true);
}

/* ---- 4.5 情绪两个维度（近 30 天均值） ---- */
function drawEmotion(e) {
  const t = tokens();
  const ch = chartOf("ch-emotion");
  if (!ch) return;
  if (!Number(e.assessed30d)) {
    ch.setOption(EMPTY("近 30 天没有测评"), true);
    return;
  }
  ch.setOption({
    grid: { left: 8, right: 34, top: 10, bottom: 6, containLabel: true },
    tooltip: {
      trigger: "item", backgroundColor: t.card, borderColor: t.line,
      textStyle: { color: t.ink, fontSize: 12 },
    },
    xAxis: { type: "value", max: Number(e.maxScore) || 27, ...axisStyle(t) },
    yAxis: {
      type: "category", data: ["抑郁", "焦虑"],
      ...axisStyle(t), splitLine: { show: false },
    },
    series: [{
      type: "bar", barWidth: 18,
      itemStyle: { borderRadius: [0, 9, 9, 0] },
      label: { show: true, position: "right", color: t.soft, fontSize: 11.5 },
      data: [
        { value: Number(e.avgDepression30d) || 0, itemStyle: { color: t.brand } },
        { value: Number(e.avgAnxiety30d) || 0, itemStyle: { color: t.emotion } },
      ],
    }],
  }, true);
}

/* ---- 4.6 测评类型分布（五种量表 + 旧的 8 题版） ---- */
/* 为什么要单独一张图：KPI 里「情绪测评」只有一个总数，看不出
   「完整版 90 题真有人做」还是「大家都只点精简」。答辩必被问这一句。
   用横向条形不用饼图：量表名是长中文（「完整 SCL-90」），饼图的标签会打结。 */
function drawScales(byScale) {
  const t = tokens();
  const ch = chartOf("ch-scales");
  if (!ch) return;
  // 只画真的有人做过的量表：0 次的那几条不占一行，看板才读得清
  const items = (byScale || []).filter((x) => x && x.label && Number(x.count) > 0);
  if (!items.length || items.every((x) => !Number(x.count))) {
    ch.setOption(EMPTY("还没有测评记录"), true);
    return;
  }
  ch.setOption({
    grid: { left: 8, right: 44, top: 6, bottom: 4, containLabel: true },
    tooltip: {
      trigger: "item", backgroundColor: t.card, borderColor: t.line,
      textStyle: { color: t.ink, fontSize: 12 },
      formatter: (p) => `${p.name}：${p.value} 次`,
    },
    xAxis: { type: "value", ...axisStyle(t) },
    yAxis: {
      type: "category",
      // ECharts 的类目轴从下往上排，倒一次让「精简 16 题」落在最上面
      data: items.map((x) => x.label).reverse(),
      ...axisStyle(t), splitLine: { show: false },
    },
    series: [{
      type: "bar", barWidth: 15,
      itemStyle: { borderRadius: [0, 8, 8, 0], color: t.brand },
      label: { show: true, position: "right", color: t.soft, fontSize: 11.5 },
      data: items.map((x) => Number(x.count) || 0).reverse(),
    }],
  }, true);
}

/* ---- 4.7 失物招领状态（待审核 / 板上在找 / 已解决） ---- */
/* 三块刻意能相加 = 总数：后端按「未审核」「已审核且 open」「已审核且 closed」
   切的，饼心写总数时不会出现「三块加起来比总数多」的对不上账。
   寻物 / 拾获的比例不单独占一张图 —— 它已经写在 KPI 的副标题里。 */
function drawLost(lf) {
  const t = tokens();
  const ch = chartOf("ch-lost");
  if (!ch) return;
  const d = lf || {};
  const total = Number(d.total) || 0;
  if (!total) {
    ch.setOption(EMPTY("还没有失物启事"), true);
    return;
  }
  ch.setOption({
    color: [t.warn, t.brand, t.map],
    tooltip: {
      trigger: "item", backgroundColor: t.card, borderColor: t.line,
      textStyle: { color: t.ink, fontSize: 12 },
      formatter: (p) => `${p.name}：${p.value} 条（${p.percent}%）`,
    },
    series: [{
      type: "pie", radius: ["52%", "72%"], center: ["50%", "48%"],
      itemStyle: { borderColor: t.card, borderWidth: 2 },
      label: {
        show: true, position: "center", formatter: `${total}\n条启事`,
        color: t.ink, fontSize: 13, lineHeight: 18, fontWeight: 700,
      },
      emphasis: { label: { show: true } },
      data: [
        { name: "待审核", value: Number(d.pending) || 0 },
        { name: "板上在找", value: Number(d.onBoard) || 0 },
        { name: "已解决", value: Number(d.closed) || 0 },
      ],
    }],
    legend: {
      bottom: 0, icon: "circle", itemWidth: 8, itemHeight: 8,
      textStyle: { color: t.soft, fontSize: 11.5 },
    },
  }, true);
}

function drawAll(s) {
  drawDaily(s.daily);
  drawFbKind(s.feedback);
  drawUsers(s.users);
  drawTodo(s.todos);
  drawEmotion(s.emotion);
  drawScales(s.emotion.byScale);
  drawLost(s.lostfound);
}

/* ============ 6. 数据加载 + 实时 ============ */
const REFRESH_MS = 10000;
let timer = null;

function setLive(state, text) {
  const box = el("adm-live");
  if (box) box.setAttribute("data-state", state);
  const t = el("adm-live-text");
  if (t) t.textContent = text;
}

async function loadStats() {
  try {
    const s = await api("/admin/stats", { soft401: true });
    lastStats = s;
    const lost = el("ad-auth-lost");
    if (lost) lost.hidden = true;        // 重新登录回来了就收起横幅
    renderKpis(s);
    drawAll(s);
    setLive("ok", `实时 · 最后一次 ${hms(new Date())}`);
  } catch (e) {
    const err = /** @type {any} */ (e);
    // 账号被注销 / token 过期：这一页再也不会成功，停止轮询并给出明确结论
    if (err && err.status === 401) { showAuthLost(err.reason === "deleted"); return; }
    // 被降权（不再是管理员）：同样别继续刷
    if (err && err.status === 403) {
      stopRealtime();
      el("ad-denied").hidden = false;
      el("ad-denied-msg").textContent = "当前账号已不是管理员，看不到这些数据。";
      setLive("err", "没有权限");
      return;
    }
    setLive("err", "取数失败，一会儿自动重试");
    if (!lastStats) {
      el("ad-kpis").innerHTML = `<p class="muted" style="margin:0;">统计取不到：${
        escapeHtml(/** @type {Error} */ (e).message || "请稍后重试")}</p>`;
    }
  }
}

function startRealtime() {
  stopRealtime();
  timer = setInterval(() => {
    // 页面在后台时不刷 —— 省流量，也避免回来时大量过期请求挤在一起
    if (document.visibilityState === "visible") loadStats();
  }, REFRESH_MS);
}
function stopRealtime() {
  if (timer) { clearInterval(timer); timer = null; }
}

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState !== "visible") return;
  loadStats();                       // 切回来先补一次，别等下一个 10 秒
});

el("ad-refresh").addEventListener("click", async () => {
  toast("正在刷新…", "info");
  await loadStats();
});

/* 切主题要重画：Canvas 里的颜色是"快照"，不会自己跟着 CSS 变量变。
 *
 * 三条触发都接上，缺一条就会留下"页面变深色、图表还是浅色"的斑：
 *   ① `<html data-theme>` 变化 —— 手动切换走这条（applyTheme 的唯一出口）；
 *   ② 系统深浅色翻转 —— 「跟随系统」时由 common.js 重新 applyTheme，
 *      但如果它把属性**删掉**（切回浅色），属性没有"变化"事件，所以这里单独听；
 *   ③ storage —— 另一个标签页切了主题（同一份 localStorage）。
 */
const redrawCharts = () => { if (lastStats) drawAll(lastStats); };
new MutationObserver(redrawCharts)
  .observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
try {
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", redrawCharts);
} catch { /* 老浏览器没有 addEventListener 版本的 matchMedia，忽略 */ }
window.addEventListener("storage", (e) => {
  if (!e.key || e.key === "theme") redrawCharts();
});

let rzTimer = null;
window.addEventListener("resize", () => {
  if (rzTimer) clearTimeout(rzTimer);
  rzTimer = setTimeout(() => {
    Object.values(charts).forEach((c) => /** @type {any} */ (c).resize());
  }, 160);
});

/* ============ 启动 ============ */
(async function start() {
  if (!(await gate())) return;
  await loadStats();
  startRealtime();
})();

