// @ts-check
/* 公共工具：登录态、接口封装、Toast、HTML 转义、高德加载。 */

/** @returns {string|null} 本地保存的 JWT token */
function getToken() { return localStorage.getItem("token"); }

/** @param {string} t @returns {void} */
function setToken(t) { localStorage.setItem("token", t); }

/**
 * 清掉登录态。
 *
 * ⚠️ 这里必须把「跟随账号的本地数据」一并清掉，否则会串号：
 * 用户在同一个浏览器里注册了新账号（比如每次都注册 admin），
 * 但 localStorage 里的情绪对话 / 课表还是上一个账号留下的 ——
 * 表现为「更换压缩包后以 admin 注册仍进入同一对话」。
 *
 * 后端数据是按 user_id 隔离的（新账号查到的是空库），但前端这三份数据
 * 存在浏览器里、原本用的是全局键名，跟账号没关系，所以必须显式清理。
 */
function clearToken() {
  localStorage.removeItem("token");
  localStorage.removeItem("user");
  clearUserScopedData();
}

/**
 * 清除所有「跟随账号」的本地缓存。
 * 退出登录、以及检测到换账号时都会调用。
 */
function clearUserScopedData() {
  // 已知的、跟随账号的本地数据（键名与各页面保持一致）
  ["emotion_history",          // 情绪陪伴的对话记录
   "timetable_local",          // 课表的本地副本
   "emotion_assess_result",    // 情绪测评结果
  ].forEach(k => {
    try { localStorage.removeItem(k); } catch { /* 忽略 */ }
  });
  // 兜底：把同前缀的其它键也一并清掉，避免以后新增的键忘了加到这里。
  // ⚠️ `plan_` 必须在列：学业规划的对话 / 天数 / 耗时估算（plan_chat_history 等）
  //    都是这个前缀 —— 漏了它，注销后换新账号（名字不同）仍会看到
  //    上一个账号的规划对话。
  try {
    Object.keys(localStorage)
      .filter(k => k.startsWith("emotion_") || k.startsWith("quiz_") ||
                   k.startsWith("timetable_") || k.startsWith("campus_u") ||
                   k.startsWith("plan_"))
      .forEach(k => localStorage.removeItem(k));
  } catch { /* 忽略 */ }
}

/** @returns {User|null} 当前登录用户 */
function getUser() {
  try { return JSON.parse(localStorage.getItem("user") || "null"); } catch { return null; }
}

/**
 * 记录当前账号，并在「切换了账号」时清掉上一个账号的本地数据。
 *
 * 为什么需要这一步：登录成功后后端换发新 token，但如果用户换了个账号
 * （退出再注册），localStorage 里的对话/课表还是旧的，页面上会看到
 * 上一个账号的内容。这里用 uid 做一次比对，发现换了人就把残留清空。
 * @param {User} u
 * @returns {boolean} 是否发生了账号切换
 */
function setUser(u) {
  let prevUid = null;
  try { prevUid = (JSON.parse(localStorage.getItem("user") || "null") || {}).id || null; } catch { /* 忽略 */ }
  const switched = prevUid !== null && u && u.id != null && String(prevUid) !== String(u.id);
  if (switched) clearUserScopedData();
  localStorage.setItem("user", JSON.stringify(u));
  return switched;
}

/**
 * 转义 HTML 特殊字符，防止 XSS。
 * @param {*} s
 * @returns {string}
 */
function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/** @type {ReturnType<typeof setTimeout>|null} */
let toastTimer = null;

/**
 * 底部提示条。
 * @param {string} msg            提示文案
 * @param {"info"|"ok"|"error"} [kind] 类型，决定图标与配色
 * @returns {void}
 */
function toast(msg, kind = "info") {
  let el = document.querySelector(".toast");
  if (!el) {
    el = document.createElement("div");
    el.className = "toast";
    document.body.appendChild(el);
  }
  const ICON = { ok: "check", error: "alert", info: "chat" };
  el.className = "toast toast-" + kind;
  el.innerHTML =
    `<span class="toast-ico">${icon(/** @type {any} */ (ICON[kind] || ICON.info), 17)}</span>` +
    `<span>${escapeHtml(msg)}</span>`;
  // 触发重排以便重复调用时动画能重放
  void el.offsetWidth;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), kind === "error" ? 3200 : 2200);
}

/**
 * 探测可用的后端地址。
 *
 * 为什么要探测：本项目要求「换台电脑双击就能用」，但后端端口在冲突时
 * 会被启动脚本换掉（8000 -> 8001 ...）。与其让人手改配置，不如让前端
 * 自己试几个候选地址，第一个能用就用它。
 *
 * 候选顺序：
 *   1. 同源 /api —— 本项目默认就是后端托管前端（/app/xxx.html），同源必命中
 *   2. 本机常见端口 8000 / 8001 / 8002 ...（前后端分开跑的老方式）
 *   3. config.js 推导出来的地址（跟随当前 hostname，手机访问必需）
 *
 * 探测结果缓存在 _apiBaseResolved，只做一次。
 */
let _apiBaseResolved = null;
let _apiBaseProbing = null;
/** 探测到的后端自报信息（build / features），供页面显示「后端是不是新版」 */
let _apiInfo = null;

function getApiInfo() { return _apiInfo; }

async function _probeBase(candidate) {
  // 注意：不能用根路径「/」判断，前端静态服务器对 / 同样返回 200，
  // 会把前端误认成后端。必须请求只有后端才有的接口。
  // 此处使用 /api/ping：公开端点，必定返回 200，静态服务器上不存在该路径。
  // （不使用 /api/auth/me：未登录时返回 401，控制台会留下红色报错。）
  const url = candidate.replace(/\/+$/, "") + "/ping";
  try {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 1200);
    // ⚠️ 必须带 cache: "no-store" 和时间戳破缓存。
    //
    // 为什么：这个请求的唯一职责就是**问后端「你是哪一版」**。
    // 如果它被浏览器 HTTP 缓存命中，拿到的就是**上次那个后端**的回答 ——
    // 于是「换了新包、页面却仍显示旧构建号」，而且不管重开多少次都一样，
    // 因为缓存未失效。换包后页脚可能一直显示更早的构建号，
    // 被误判为「未换包成功」，实际是该探测请求被缓存。
    // 判断版本的东西绝不能走缓存 —— 宁可不缓存，也不要一个可能是错的答案。
    const res = await fetch(url + "?t=" + Date.now(), {
      signal: ctl.signal,
      cache: "no-store",
    });
    clearTimeout(timer);
    if (!res.ok) return false;
    // 再校验一下响应体，避免别的服务恰好也返回 200
    const data = await res.json().catch(() => null);
    if (!(data && data.service === "campus-ai")) return false;
    // 记下后端自报的版本信息 —— 这是判断后端版本的可靠依据。
    // 老后端没有这些键，_apiInfo 里就是 undefined。
    _apiInfo = { build: data.build || "", features: data.features || [] };
    return true;
  } catch {
    return false;
  }
}

async function resolveApiBase() {
  if (_apiBaseResolved) return _apiBaseResolved;
  if (_apiBaseProbing) return _apiBaseProbing;

  _apiBaseProbing = (async () => {
    const host = (typeof window !== "undefined" && window.location && window.location.hostname) || "127.0.0.1";

    // 候选顺序：
    //   0) 【同源 /api】最优先 —— 本项目**默认部署方式**（前端由后端托管在 /app 下）。
    //      页面 http://IP:8000/app/nav.html 的后端即 http://IP:8000/api，
    //      同源同端口，无需探测。置于首位可一次命中、无探测延迟。
    //      该候选缺失时，需依次尝试 8000~8005、每个最长等待 1200ms；
    //      首页天气在页面加载时即发起请求，探测排在后面会导致等待后才取得数据。
    //   1) 「与当前页面同主机」的默认端口 —— 兼容前后端分开运行（前端 5500）的部署方式。
    //      手机访问时优先命中电脑的局域网地址（不能使用 localhost，那指向手机自身）。
    //   2) 最后由 config.js 推导出的地址（启动脚本可能已注入实际端口）。
    const candidates = [];

    // 0) 同源（仅 http/https 页面有 origin；file:// 打开时 origin 为 "null"，跳过）
    try {
      const origin = (typeof window !== "undefined" && window.location && window.location.origin) || "";
      if (origin && /^https?:/i.test(origin)) candidates.push(origin + "/api");
    } catch { /* 忽略 */ }

    // 端口候选采用**稀疏采样**，而非从 8000 顺序枚举至 8020。
    //
    // 原因：启动脚本在 8000 被占用时会逐次 +1 至 8020（见 start-windows.bat
    // 的 :portcheck），真实端口可能落在 8006~8020。若候选只列到 8005，
    // 端口为 8009 时全部落空，页面无法连接后端。
    // 但也不宜列出全部 21 个：_probeBase 每个最长等待 1200ms，
    // 全部失败最坏耗时约 25 秒，页面表现为无响应。
    // 因此前 6 个密集覆盖常见端口，其后按 10、20 稀疏兜底，
    // 最坏 8 个候选约 10 秒；同源候选命中时耗时为 0。
    for (const p of [8000, 8001, 8002, 8003, 8004, 8005, 8010, 8020]) {
      candidates.push(`http://${host}:${p}/api`);
    }
    candidates.push(CONFIG.API_BASE);

    const seen = new Set();
    for (const c of candidates) {
      const norm = String(c).replace(/\/+$/, "");
      if (seen.has(norm)) continue;
      seen.add(norm);
      if (await _probeBase(norm)) {
        _apiBaseResolved = norm;
        CONFIG.API_BASE = norm;
        return norm;
      }
    }

    // 全都失败：保留原值，让后续请求报出明确错误
    _apiBaseResolved = CONFIG.API_BASE;
    return _apiBaseResolved;
  })();

  return _apiBaseProbing;
}

/**
 * 统一接口调用：自动带 token，返回 JSON；网络失败抛出便于页面兜底。
 * 后端返回的 detail 已在服务端转为中文，这里只做兜底保证不会漏出英文。
 * @param {string} path                相对 CONFIG.API_BASE 的路径
 * @param {{method?: string, headers?: Record<string,string>, body?: any,
 *          soft401?: boolean}} [opts]
 *   `soft401`：登录失效时**不要**直接跳登录页，而是抛出带 `.status/.reason`
 *   的错误，由页面自己呈现结果（数据大屏要说明「账号已注销」而不是白屏跳走）。
 * @returns {Promise<any>}
 */
async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  const token = getToken();
  if (token) {
    // ★ 两个头都发，别只发 Authorization。
    //
    // 公网部署后，托管平台的网关会**改写 / 注入 Authorization 头**：后端拿到的
    // 永远不是发的那个值，于是所有需要登录的接口一律 401，前端只能弹
    // 「登录状态已过期」并跳回登录页 —— 重新登录也还是一样，永远进不去。
    // 加一个网关不会碰的自定义头就绕开了（后端优先读它，见 routers/auth.py）。
    //
    // Authorization 仍然保留：本机 / 局域网直连后端时它一直是好用的，
    // 而且它是标准形态，别的客户端（curl / 小程序 / 第三方集成）也认。
    headers["X-Campus-Token"] = token;
    headers["Authorization"] = "Bearer " + token;
  }
  if (opts.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";

  const base = await resolveApiBase();

  let res;
  try {
    res = await fetch(base + path, {
      method: opts.method || "GET",
      headers,
      body: opts.body ? (typeof opts.body === "string" ? opts.body : JSON.stringify(opts.body)) : undefined,
    });
  } catch {
    // fetch 抛错 = 网络层就没通，几乎都是后端没启动
    throw new Error("无法连接服务器，请确认后端已启动（看后台那个黑色窗口）");
  }

  const data = await res.json().catch(() => ({}));

  // 只有「带着 token 却被拒绝」才是登录过期。
  // 登录接口本身也会返回 401（密码错误），那种情况必须把后端的中文原因透出来，
  // 否则用户会看到「登录已过期」这种莫名其妙的提示。
  if (res.status === 401 && token) {
    // ★ 后端用响应头 X-Auth-Reason: account_deleted 区分两种 401：
    //     · 账号被注销 -> 数据已删干净，重新注册即可（反复重登没有意义）
    //     · token 过期 -> 重新登录就能接上
    //   若一律提示「登录状态已过期」，用户注销完再打开页面会以为系统坏了；
    //   数据大屏更是只看到一句「取数失败」，不知道账号已经不存在。
    const detail = String((data && data.detail) || "");
    const deleted = res.headers.get("X-Auth-Reason") === "account_deleted" ||
                    /注销|已被删除|不存在/.test(detail);
    const reason = deleted ? "deleted" : "expired";
    clearToken();
    try {
      sessionStorage.setItem("login_msg", deleted
        ? "账号已注销，该账号的数据已全部删除"
        : (detail || "登录状态已过期，请重新登录"));
      sessionStorage.setItem("login_kind", reason);
    } catch { /* 隐私模式写不进去，登录页退回默认文案 */ }

    // soft401：页面自己有能力呈现结果（数据大屏），不要直接跳走
    if (opts.soft401) {
      const err = new Error(deleted ? "账号已注销" : "登录状态已失效，请重新登录");
      /** @type {any} */ (err).status = 401;
      /** @type {any} */ (err).reason = reason;
      throw err;
    }
    location.href = "login.html";
    throw new Error(deleted ? "账号已注销" : "登录状态已失效，请重新登录");
  }

  if (!res.ok) {
    throw new Error(toChineseError(data, res.status));
  }
  return data;
}

/**
 * 把任意错误响应整理成中文提示。
 * 覆盖三种情况：字符串 detail、FastAPI 校验错误的数组 detail、以及完全没 detail。
 * @param {any} data
 * @param {number} status
 * @returns {string}
 */
function toChineseError(data, status) {
  const detail = data && data.detail;
  if (typeof detail === "string" && detail.trim()) return detail;

  // FastAPI 默认的 422 是数组结构，兜底翻译一遍（正常情况下后端已转好）
  if (Array.isArray(detail) && detail.length) {
    const first = detail[0] || {};
    const loc = (first.loc || []).filter((p) => !["body", "query", "path"].includes(p));
    const field = loc.length ? loc[loc.length - 1] : "内容";
    const NAMES = { username: "用户名", password: "密码", nickname: "昵称", name: "课程名称" };
    return `${NAMES[field] || field}填写有误，请检查后重试`;
  }

  const BY_STATUS = {
    400: "请求有误，请检查填写的内容",
    401: "登录状态已失效，请重新登录",
    403: "没有权限执行该操作",
    404: "请求的资源不存在",
    422: "提交的内容不符合要求，请检查后重试",
    429: "操作过于频繁，请稍后再试",
    500: "服务器开小差了，请稍后重试",
    502: "服务暂时不可用，请稍后重试",
    // ★ 这两类错误若统一提示「操作失败，请稍后重试」，无法区分**超时**与**故障**
    //   （排 7 天计划可能超过网关时限，页面仅显示「生成失败」）。
    //   后端已将单次规划限制在 50 秒内（study_agent.BUDGET_S），此处补充面向用户的说明。
    503: "服务器正忙，等几秒再点一次",
    504: "这次算得太久，服务器先断开了 —— 再点一次通常会快很多",
  };
  return BY_STATUS[status] || "操作失败，请稍后重试";
}

/**
 * 需要登录的页面调用：未登录跳登录页。
 * @returns {boolean}
 */
function requireAuth() {
  if (!getToken()) { location.href = "login.html"; return false; }
  return true;
}

/**
 * 每个页面在加载初期调用：未登录时立即跳转登录页。
 * 不使用 requireAuth()：该函数由各页面脚本自行调用，遗漏的页面即失去保护
 * （也无法阻止用户直接在地址栏输入 URL）。此处在 common.js 加载时统一执行，
 * 覆盖全部页面。登录页调用 allowGuest() 放行，否则会循环跳转。
 */
(function guardGate() {
  const page = (location.pathname.split("/").pop() || "index.html").toLowerCase();
  if (page === "login.html") return;                 // 登录页放行
  // 扫码确认页也放行：这一页**必须**能在未登录时打开 ——
  // 它自己会判断登录态并引导去登录。如果在这里就把它重定向到登录页，
  // 页面里那句「请先登录」的提示永远显示不出来，用户只会一脸茫然
  // 地被弹到登录页，也丢掉了 URL 里的票据参数（登录回来就接不上了）。
  if (page === "scan-confirm.html") return;
  if (window.__ALLOW_GUEST__) return;                // 显式放行的页面
  if (!localStorage.getItem("token")) {
    sessionStorage.setItem("login_msg", "请先登录后再使用");
    location.replace("login.html");
  }
})();

/**
 * 取昵称的首字符，用作窄屏顶栏上的圆形头像。
 *
 * 说明：≤361px 的窄机放不下第 6 个文字胶囊（差 6px），
 * 所以「我的」在那一档退化成 30px 的圆形首字母头像。没有昵称时退回用户名，
 * 都取不到就给个问号，保证圆里永远有东西、不会是个空圈。
 *
 * @param {{nickname?: string, username?: string}} user
 * @returns {string}
 */
function initialOf(user) {
  const raw = (user && (user.nickname || user.username)) || "";
  const ch = raw.trim().charAt(0);
  return ch ? ch.toUpperCase() : "?";
}

/* ============================================================
   主题：白天 / 护眼 / 黑夜
   ------------------------------------------------------------
   颜色定义全部位于 style.css 的令牌层，此处仅负责「选择哪一套并持久化」。

   为什么放在 common.js：顶栏是 renderTopbar() 统一注入的，
   把开关做进顶栏，就不用每个页面各自接线。

   ⚠️ 持久化键 `theme` 是**浏览器级偏好**，不是账号数据 ——
      所以它**不在** clearUserScopedData() 的清理名单里：
      换账号 / 退出登录之后，用户选的还是自己那套主题。
   ============================================================ */

const THEME_KEY = "theme";

/** 四档主题设置。`auto` 是**默认**：系统深色的人第一次打开就是深色。 */
const THEMES = [
  { id: "auto",  label: "跟随系统", icon: "contrast" },
  { id: "light", label: "白天", icon: "sun" },
  { id: "eye",   label: "护眼", icon: "leaf" },
  { id: "dark",  label: "黑夜", icon: "moon" },
];

/** 系统是否偏好深色。matchMedia 在极老的浏览器上可能没有，兜底 false。 */
function systemPrefersDark() {
  try { return window.matchMedia("(prefers-color-scheme: dark)").matches; } catch { return false; }
}

/** 用户**存下来的设置**（可能是 auto）。非法值一律回落 auto。 @returns {string} */
function getThemeSetting() {
  let t = null;
  try { t = localStorage.getItem(THEME_KEY); } catch { /* 隐私模式下读写会抛 */ }
  return THEMES.some(x => x.id === t) ? String(t) : "auto";
}

/** 当前**实际生效**的主题 —— 把 auto 解析成 light / dark。
 * @param {string} [setting] 不传则读存储
 * @returns {string} light | eye | dark */
function resolveTheme(setting) {
  const s = setting || getThemeSetting();
  if (s !== "auto") return s;
  return systemPrefersDark() ? "dark" : "light";
}

/** 把主题写到 <html data-theme> 上 —— 这是「应用主题」的唯一入口。
 * 传 auto 也行（内部先解析）；白天不写属性，直接走 :root 那套默认值。
 * @param {string} [setting] @returns {void} */
function applyTheme(setting) {
  const t = resolveTheme(setting);
  const el = document.documentElement;
  if (t === "light") el.removeAttribute("data-theme");
  else el.setAttribute("data-theme", t);
}

/** 切换主题并持久化。 @param {string} id auto | light | eye | dark @returns {void} */
function setTheme(id) {
  const safe = THEMES.some(x => x.id === id) ? id : "auto";
  try { localStorage.setItem(THEME_KEY, safe); } catch { /* 存不下不影响本次生效 */ }
  const apply = () => { applyTheme(safe); syncThemeUI(); };

  /* 整页渐变：把「旧主题的一帧」和「新主题的一帧」交叉淡化，而不是硬切。
     用 View Transition 做，浏览器负责截图与叠化，不用手写过渡属性 ——
     手写 `transition: background-color` 只能覆盖写了这条规则的少数元素，
     卡片、渐变、阴影这些换肤时都会跳一下。
     ⚠️ 用户开了「减少动态效果」就直接切；不支持 View Transition 的浏览器
        （老 Firefox）也只是退回硬切，功能不受影响。 */
  let reduce = false;
  try { reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches; } catch { /* 老浏览器 */ }
  if (typeof document.startViewTransition === "function" && !reduce) {
    document.startViewTransition(apply);
  } else {
    apply();
  }
}

/** 系统深色偏好变化时**实时跟随** —— 只在 auto 状态下生效。
 * 已经显式选过主题的人，不该被系统设置改掉自己的选择。 @returns {void} */
let _themeWatcherBound = false;
function watchSystemTheme() {
  if (_themeWatcherBound) return;      // 顶栏会被重建，别重复绑
  _themeWatcherBound = true;
  let mq = null;
  try { mq = window.matchMedia("(prefers-color-scheme: dark)"); } catch { return; }
  const on = () => {
    if (getThemeSetting() !== "auto") return;
    applyTheme("auto");
    syncThemeUI();
  };
  if (mq.addEventListener) mq.addEventListener("change", on);
  else if (mq.addListener) mq.addListener(on);      // 老 Safari
}

/** 新建主题开关的 HTML（按钮 + 下拉菜单）。 @returns {string} */
function themeSwitchHtml() {
  const setting = getThemeSetting();
  const setT = THEMES.find(x => x.id === setting) || THEMES[0];
  // 按钮图标显示**实际生效**的主题：窄屏会把文字标签藏掉，图标是唯一线索；
  // 文字标签仍显示**存下来的设置**（「跟随系统」），两者各说一件事。
  const eff = THEMES.find(x => x.id === resolveTheme(setting)) || THEMES[1];
  const items = THEMES.map(x =>
    `<button type="button" role="option" data-theme-id="${x.id}"
             aria-selected="${x.id === setting}" class="${x.id === setting ? "active" : ""}">
       <span class="theme-ico">${icon(/** @type {any} */ (x.icon), 16)}</span>${x.label}
     </button>`).join("");
  return `<div class="theme-switch" id="theme-switch">
      <button type="button" class="theme-btn" aria-haspopup="listbox" aria-expanded="false"
              title="主题：${setT.label}（当前显示：${eff.label}）">
        <span class="theme-ico">${icon(/** @type {any} */ (eff.icon), 17)}</span>
        <span class="theme-label">${setT.label}</span>
      </button>
      <div class="theme-menu" role="listbox" aria-label="选择主题" hidden>${items}</div>
    </div>`;
}

/** 同步按钮上的图标/文字与菜单里的选中态。主题变化后调用。 @returns {void} */
function syncThemeUI() {
  const setting = getThemeSetting();
  const setT = THEMES.find(x => x.id === setting) || THEMES[0];
  const eff = THEMES.find(x => x.id === resolveTheme(setting)) || THEMES[1];
  const btn = document.querySelector(".theme-btn");
  if (btn) {
    btn.innerHTML = `<span class="theme-ico">${icon(/** @type {any} */ (eff.icon), 17)}</span>` +
                    `<span class="theme-label">${setT.label}</span>`;
    btn.setAttribute("aria-label", `主题：${setT.label}，当前显示 ${eff.label}`);
    btn.setAttribute("title", `主题：${setT.label}（当前显示：${eff.label}）`);
  }
  document.querySelectorAll(".theme-menu [data-theme-id]").forEach(el => {
    const on = el.getAttribute("data-theme-id") === setting;
    el.classList.toggle("active", on);
    el.setAttribute("aria-selected", on ? "true" : "false");
  });
}

/** 给已插入的主题开关接上交互：点开/收起、选主题、点外面或 Esc 收起。 @returns {void} */
function mountThemeSwitch() {
  const box = document.getElementById("theme-switch");
  if (!box) return;
  const btn = box.querySelector(".theme-btn");
  const menu = box.querySelector(".theme-menu");
  if (!btn || !menu) return;

  const close = () => { menu.hidden = true; btn.setAttribute("aria-expanded", "false"); };
  const open = () => { menu.hidden = false; btn.setAttribute("aria-expanded", "true"); };

  btn.addEventListener("click", (e) => {
    e.stopPropagation();                       // 别冒泡到 document 上被"点外面"关掉
    if (menu.hidden) open(); else close();
  });
  menu.addEventListener("click", (e) => {
    const hit = /** @type {HTMLElement} */ (e.target).closest("[data-theme-id]");
    if (!hit) return;
    setTheme(hit.getAttribute("data-theme-id") || "light");
    close();
  });
  document.addEventListener("click", (e) => {
    if (!box.contains(/** @type {Node} */ (e.target))) close();
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });

  // 初始状态由每页 <head> 的内联脚本在首帧前写好（这里不再 apply，免得反而闪一下）；
  // 这里只补「系统偏好变化时实时跟随」的监听。
  watchSystemTheme();
  syncThemeUI();
}

/**
 * 注入顶部导航（带登录态）。
 *
 * ## 顶栏只保留一个「学业规划」
 *
 * 三个子页（课表 / 日程提醒 / 学业规划）属于**同一功能的三个视图**，
 * 若在顶栏平铺为三个一级项，会占用三格宽度，挤压「情绪陪伴 / 地图导航」，
 * 也会被理解为三个并列模块。分级菜单则需额外悬停或展开，
 * 窄屏下菜单平铺，仍需二次选择。
 *
 * 因此顶栏只保留**一个**「学业规划」，直接指向课表页（planner.html）——
 * 课表是三者中最高频的入口。其余子页入口位于**页面内的胶囊条**
 * （见各页 .subnav-row），进入课表页即可切换。
 *
 * ⚠️ `active` 仍接受全部取值：timetable / reminder / plan / planner 均点亮
 *    同一个「学业规划」项。`planner` 为历史别名，等价于 timetable。
 *
 * @param {"home"|"timetable"|"reminder"|"plan"|"planner"|"emotion"|"map"} active
 * @returns {void}
 */
/* ============================================================
   首次引导（新用户第一次进来时的一次分步提示）
   ------------------------------------------------------------
   设计取舍：
     · **不是**一上来铺一屏说明书，而是**指着真实控件**一步步走 ——
       看完就知道东西在哪，而不是记住一段文字。
     · 按「每个账号一次」记（键里带 uid）：换个账号注册会再看一遍，
       同一个账号只弹一次；看过之后可以从「账号设置」重看。
     · 只在「刚登录 / 注册后的那一屏」弹（FRESH_LOGIN_KEY）：
       带着书签直开某页、或自动化测试直接带 token 进来时不会被遮罩挡住。
     · 管理员走另一套步骤 —— 他的顶栏是「数据 / 反馈」，首页那三张功能卡
       在管理端并不存在，用户导览会跳过一多半。管理端指：数据总览 → 趋势 →
       反馈 → 主题 → 账号。两边都按账号记「看过」。

   ## 目标识别（为什么不是一句 querySelector）

     · **同一个功能在不同页面是不同的控件**：首页是功能卡，课表页是「导入时间表」，
       情绪页是输入框，地图页是目的地输入框。指错地方比不指更糟 ——
       用户会以为被指着的那个按钮就是「学业规划」。
       所以按「当前页锚点 → 功能卡 → 顶栏入口」三级查找（见 GUIDE_ANCHORS）。
     · 只认**真的看得见**的元素：`display:none`、`hidden`、宽高为 0 的一律跳过。
       否则光圈会缩成一个 0×0 的点，看起来像没框住。
     · 同一步不指两个相同的位置（去重）；缺目标的整步跳过，步骤总数按
       「实际能指到的」算，不写死 5。
     · 「刚登录」标记要等引导**真的画出来**才消费：这一屏还在加载、一个目标都没有时，
       标记留给下一页，否则新用户会永远错过引导。
   ============================================================ */

const GUIDE_KEY = "guide_seen";

/**
 * 「这次会话刚刚登录 / 注册过」的一次性标记（存 sessionStorage）。
 * 没有它就会变成「没看过就每页都弹」，用户每次刷新都被拦一层。
 */
const FRESH_LOGIN_KEY = "campus_fresh_login";

/**
 * 「刚登录」的有效期。登录成功却在这一屏耽搁很久（切去别的标签页、回来时
 * 页面还开着），翻到某页才突然被引导拦住，会让人莫名其妙；超过这个时间就不再补弹。
 */
const GUIDE_FRESH_MS = 3 * 60 * 1000;

/**
 * 「这一屏有没有东西可指」的复查时刻（毫秒）。
 * 越往后越稀疏：前几次接住入场动画，后两次接住慢接口
 * （地图点位、数据大屏的 KPI 都要等请求回来）。
 */
const GUIDE_TRIES = [320, 900, 1800, 3200, 5000];

/**
 * 管理端这种「主体要等接口」的页面，多等一会儿。
 * 在 `#ad-body` 取消 hidden 之前弹，五步会退化成「数据（指顶栏）+ 反馈 + 主题 + 账号」——
 * 趋势那一步指不到（元素 0×0），而「数据」也指不到 KPI 行。宁可晚几秒，也别弹半套。
 */
const GUIDE_READY_TRIES = [320, 900, 1800, 3200, 5000, 8000, 12000, 16000];

/** 登录 / 注册成功后调一次，允许下一屏弹引导。@returns {void} */
function markFreshLogin() {
  try { sessionStorage.setItem(FRESH_LOGIN_KEY, String(Date.now())); } catch { /* 隐私模式忽略 */ }
}

/**
 * 引导是否已看过。键里带 uid，所以是「每个账号一次」。
 * 没有 id 时退到用户名 —— 两者都取不到才用 anon，避免所有账号共用一个标记。
 */
function guideSeenKey() {
  const u = getUser();
  const who = u && (u.id != null ? u.id : u.username);
  return GUIDE_KEY + "_" + String(who || "anon");
}

/**
 * @returns {boolean} 服务端有明确答案（true/false）就用它；拿不到字段时才看本机标记。
 *   隐私模式下 localStorage 写不进，用 sessionStorage 兜底 ——
 *   宁可本会话只看一次，也不要新用户一次都看不到。
 */
function guideDone() {
  const u = getUser();
  /* 服务端能回答时**以服务端为准**（true/false 都算）：
     users.id 没有 AUTOINCREMENT，注销后可能被下一个注册的人复用；
     如果这里优先读本机 guide_seen_<旧 id>，新账号会被误判成「看过」。
     只有拿不到这个字段（旧缓存 / 老版本接口）才退回本机标记。 */
  if (u && typeof u.guide_seen === "boolean") return u.guide_seen;
  try { return !!localStorage.getItem(guideSeenKey()); }
  catch {
    try { return !!sessionStorage.getItem(guideSeenKey()); } catch { return true; }
  }
}

/** @returns {void} 本机两份存储都写：localStorage 管长期，sessionStorage 兜隐私模式。 */
function markGuideDone() {
  try { localStorage.setItem(guideSeenKey(), "1"); } catch { /* 存不下 */ }
  try { sessionStorage.setItem(guideSeenKey(), "1"); } catch { /* 忽略 */ }
  // 本机缓存的用户对象也同步一下：清掉 localStorage 标记后再刷新顶栏，
  // guideDone() 仍能从 user.guide_seen 读到「看过」。
  try {
    const u = getUser();
    if (u && !u.guide_seen) {
      u.guide_seen = true;
      localStorage.setItem("user", JSON.stringify(u));
    }
  } catch { /* 隐私模式忽略 */ }
}

/**
 * 引导步骤。
 *
 * 两套：普通用户看「学业规划 → 情绪陪伴 → 天气与地图 → 主题 → 账号」；
 * 管理员看「数据总览 → 趋势 → 反馈 → 主题 → 账号」。管理员顶栏只有
 * 「数据 / 反馈」，用户那套的功能卡一个都不存在，混用会让整步被跳过。
 *
 * `key` 用来查当前页的页内锚点（GUIDE_ANCHORS）；`sel` 是**功能卡**（首页块大好指）；
 * `alt` 是**顶栏入口**（任何页面都有）。三级都找不到就整步跳过。
 * @returns {{key:string,sel:string,alt?:string,title:string,text:string}[]}
 */
function guideSteps() {
  const u = getUser();
  if (u && u.is_admin) {
    return [
      { key: "admin-data", sel: "#ad-kpis", alt: 'nav a[href="admin.html"]',
        title: "数据总览",
        text: "注册用户、7 天活跃、课程、测评、对话、反馈八个数都在这儿，每 10 秒自动刷新；口径不含管理员账号。" },
      { key: "admin-trend", sel: '[data-guide="admin-trend"]', alt: 'nav a[href="admin.html"]',
        title: "趋势与分布",
        text: "近 7 天走势看使用节奏，右边几张图分别是反馈类型、用户构成、待办完成率和情绪均值。" },
      { key: "feedback", sel: 'nav a[href="admin-feedback.html"]',
        title: "反馈管理",
        text: "用户提交的意见都在「反馈」页：按待回复 / 已回复筛选，回复后对方在「我的反馈」里能看到。" },
      { key: "theme", sel: "#theme-switch .theme-btn",
        title: "主题",
        text: "白天 / 护眼 / 黑夜三套配色，随手可换，选择会一直记住。" },
      { key: "account", sel: "nav a.user",
        title: "账号",
        text: "改昵称、改密码、切换回用户视角、退出登录 —— 都在这里。" },
    ];
  }
  return [
    { key: "planner", sel: ".feature.planner", alt: 'nav a[href="planner.html"]',
      title: "学业规划",
      text: "导入时间表、让 AI 排出可执行的学习计划、开课程提醒；点一门课能直接跳到教学楼导航。" },
    { key: "emotion", sel: ".feature.emotion", alt: 'nav a[href="emotion-chat.html"]',
      title: "情绪陪伴",
      text: "想说的时候先聊两句；想看清自己的状态，就做一份情绪测评。" },
    { key: "map", sel: ".feature.map", alt: 'nav a[href="nav.html"]',
      title: "天气与地图",
      text: "今天要不要带伞看这里；教学楼、宿舍、食堂、图书馆都能一键步行导航。" },
    { key: "theme", sel: "#theme-switch .theme-btn",
      title: "主题",
      text: "白天 / 护眼 / 黑夜三套配色，随手可换，选择会一直记住。" },
    { key: "account", sel: "nav a.user",
      title: "账号",
      text: "改昵称、改密码、提交反馈、重看这份引导，或者退出登录 —— 都在这里。" },
  ];
}

/**
 * 文件名 → 页面标识。静态托管可能把首页放在目录根（pathname 以 `/` 结尾），
 * 用空串兜住。没列出的页面（登录 / 扫码）不参与引导。
 */
const GUIDE_PAGES = {
  "": "home",
  "index.html": "home",
  "planner.html": "timetable",
  "plan.html": "plan",
  "reminder.html": "reminder",
  "emotion-chat.html": "emotion-chat",
  "emotion-quiz.html": "emotion-quiz",
  "emotion-quiz-run.html": "emotion-quiz",
  "emotion-result.html": "emotion-quiz",
  "nav.html": "nav",
  "canteen.html": "canteen",
  "account.html": "account",
  "feedback.html": "feedback",
  "admin.html": "admin",
  "admin-feedback.html": "admin-feedback",
};

/**
 * 每个页面自己的「主操作」：先指这里，指不到才退到功能卡 / 顶栏。
 * 选择器必须对应页面上真实存在的控件（`data-guide` 是为引导显式标出来的）。
 */
const GUIDE_ANCHORS = {
  timetable: { planner: ['[data-guide="timetable-import"]'] },
  reminder: { planner: ["#reminder-card"] },
  plan: { planner: ["#plan-msg"] },
  "emotion-chat": { emotion: ["#msg"] },
  "emotion-quiz": { emotion: ["#scale-groups"] },
  nav: { map: ["#dest"] },
  canteen: { map: ["#canteen-view"] },
  // 管理端：反馈页先指筛选条（列表本身可能很长，框住一屏反而看不清指了哪儿）
  "admin-feedback": { feedback: ["#ad-filters"] },
};

/**
 * 「主体渲染完了没有」——只对由接口驱动的页面声明。
 * 返回 false 时先不弹，等下一次复查；这些页面的目标在数据回来之前根本不存在。
 */
const GUIDE_READY = {
  admin: () => {
    const n = document.querySelector("#ad-kpis");
    return !!n && guideVisible(n);
  },
  "admin-feedback": () => {
    const n = document.querySelector("#ad-feedback");
    return !!n && guideVisible(n) && !!n.querySelector(".fb-item, .empty, .adm-empty");
  },
};

/**
 * 当前页标识。
 * @param {string} [active] renderTopbar 传进来的页名（重看引导时没有）
 * @returns {string}
 */
function guidePageKey(active) {
  let file = "";
  try { file = (location.pathname.split("/").pop() || "").toLowerCase(); } catch { file = ""; }
  if (GUIDE_PAGES[file]) return GUIDE_PAGES[file];
  return String(active || file.replace(/\.html$/, ""));
}

/**
 * 这个元素现在**真的看得见**吗。
 *
 * 只量尺寸、不看 opacity：首页卡片有入场动画，opacity 从 0 起跳，
 * 按透明度判会把正在淡入的卡片误判成隐藏。
 * @param {Element|null} node
 * @returns {boolean}
 */
function guideVisible(node) {
  if (!node || !node.isConnected) return false;
  if (node.closest("[hidden]")) return false;
  let st = null;
  try { st = getComputedStyle(node); } catch { st = null; }
  if (st && (st.display === "none" || st.visibility === "hidden")) return false;
  const r = node.getBoundingClientRect();
  return r.width > 2 && r.height > 2;
}

/**
 * 把步骤解析成「页面上真实存在、且互不重复」的元素，缺目标的整步跳过。
 * @param {string} page 页面标识（见 GUIDE_PAGES）
 * @returns {{key:string,title:string,text:string,node:Element}[]}
 */
function resolveGuideSteps(page) {
  const own = GUIDE_ANCHORS[page] || {};
  const used = new Set();
  return guideSteps().map((s) => {
    const sels = [];
    (own[s.key] || []).forEach((x) => sels.push(x));
    if (s.sel) sels.push(s.sel);
    if (s.alt) sels.push(s.alt);
    const node = sels
      .map((sel) => { try { return document.querySelector(sel); } catch { return null; } })
      .find((n) => n && guideVisible(n) && !used.has(n));
    if (!node) return null;
    used.add(node);
    return { key: s.key, title: s.title, text: s.text, node };
  }).filter(Boolean);
}

/**
 * 首次引导的 DOM 与交互（聚光灯 + 气泡）。
 * @param {string} [active] 当前页标识；重看时省略，按路径识别
 * @returns {boolean} 是否真的画出来了（没目标返回 false，调用方据此决定要不要保留触发标记）
 */
function showGuide(active) {
  // 防重入：改完昵称会再调一次 renderTopbar，不挡住会在引导层上面再叠一层
  if (document.querySelector(".guide-pop")) return true;

  // 先把步骤解析成当前页真实存在、且互不重复的元素，缺的整步跳过
  const steps = resolveGuideSteps(guidePageKey(active));
  if (!steps.length) return false;

  const PAD = 6;    // 高亮框比目标大一圈
  const GAP = 12;   // 气泡与高亮框的间距
  let idx = 0;
  const lastFocus = document.activeElement;

  const mask = document.createElement("div");
  mask.className = "guide-mask";
  const spot = document.createElement("div");
  spot.className = "guide-spot";
  const pop = document.createElement("div");
  pop.className = "guide-pop";
  pop.setAttribute("role", "dialog");
  pop.setAttribute("aria-modal", "true");
  pop.setAttribute("aria-label", "首次使用引导");
  document.body.append(mask, spot, pop);

  /* 遮罩后面的内容设为 inert：键盘 Tab 不会跳到"看不见的"按钮上。
     （不支持 inert 的老浏览器只是少这层保护，引导本身仍可用。） */
  const behind = Array.from(document.body.children)
    .filter((n) => n !== mask && n !== spot && n !== pop);
  behind.forEach((n) => { try { /** @type {any} */ (n).inert = true; } catch { /* 忽略 */ } });

  /** 只量尺寸、摆位置（不在这里滚动，滚动会打断逐帧跟随）。 */
  function measure() {
    const r = steps[idx].node.getBoundingClientRect();

    spot.style.left = (r.left - PAD) + "px";
    spot.style.top = (r.top - PAD) + "px";
    spot.style.width = (r.width + PAD * 2) + "px";
    spot.style.height = (r.height + PAD * 2) + "px";

    // 先量气泡尺寸（此时不可见），再决定放上方还是下方
    pop.style.visibility = "hidden";
    const pw = pop.offsetWidth, ph = pop.offsetHeight;
    let top = r.bottom + PAD + GAP;
    if (top + ph > window.innerHeight - 8) top = Math.max(8, r.top - PAD - GAP - ph);
    let left = r.left + r.width / 2 - pw / 2;
    left = Math.min(Math.max(8, left), Math.max(8, window.innerWidth - pw - 8));
    pop.style.left = left + "px";
    pop.style.top = top + "px";
    pop.style.visibility = "";
  }

  /** 目标不在视口内就先滚进来（长页面上的「账号」常常在屏幕外）。 */
  function reveal() {
    const r = steps[idx].node.getBoundingClientRect();
    if (r.top < 8 || r.bottom > window.innerHeight - 8) {
      try { steps[idx].node.scrollIntoView({ block: "center", inline: "nearest" }); }
      catch { /* 老浏览器不支持参数对象，忽略 */ }
    }
    measure();
  }

  function finish() {
    markGuideDone();
    /* 服务端也记一笔：换手机 / 清浏览器缓存后不会再把新手指引弹一遍。
       失败不影响关闭 —— 本机标记已经写了；soft401 避免 token 过期时
       因为一次「关引导」把用户踢回登录页。 */
    api("/auth/guide-seen", { method: "POST", soft401: true }).catch(() => { /* 忽略 */ });
    cancelAnimationFrame(followRaf);
    clearInterval(settleTimer);
    if (ro) { try { ro.disconnect(); } catch { /* 忽略 */ } }
    window.removeEventListener("resize", measure);
    window.removeEventListener("scroll", measure, true);
    document.removeEventListener("keydown", onKey);
    behind.forEach((n) => { try { /** @type {any} */ (n).inert = false; } catch { /* 忽略 */ } });
    mask.remove(); spot.remove(); pop.remove();
    // 关掉之后把焦点还给打开它的地方（重看入口是账号页的按钮）
    const back = /** @type {HTMLElement|null} */ (lastFocus);
    if (back && back.isConnected && typeof back.focus === "function") back.focus();
  }

  /** @param {KeyboardEvent} e */
  function onKey(e) {
    if (e.key === "Escape") { finish(); return; }
    if (e.key === "Tab") {
      // 焦点陷阱：Tab 只在气泡里的按钮之间转
      const f = Array.from(pop.querySelectorAll("button:not(:disabled)"))
        .filter((b) => /** @type {HTMLElement} */ (b).offsetParent !== null);
      if (!f.length) return;
      const first = /** @type {HTMLElement} */ (f[0]);
      const last = /** @type {HTMLElement} */ (f[f.length - 1]);
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      return;
    }
    if (e.key === "ArrowRight" || e.key === "Enter") { e.preventDefault(); next(); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); prev(); }
  }

  /* ⚠️ 引导弹在「刚登录的那一屏」，而这一屏的元素正在跑入场动画（rise-in），
     目标位置每帧都在变。只量一次的话，光圈会停在按钮"原来该在"的位置，
     看起来就是没框住。所以前 0.9 秒逐帧跟一遍，之后交给 resize / scroll。
     另外用 ResizeObserver 兜住「图片 / 列表晚一步撑开」的尺寸变化 ——
     位置没变、尺寸变了时 rAF 已经停了，只靠 resize / scroll 不会重排。 */
  let followRaf = 0;
  let ro = null;
  try { ro = new ResizeObserver(() => measure()); } catch { ro = null; }
  /* 首页的「今日卡 / 天气」比功能卡晚一步撑开，会把卡片整体推上去；
     那一刻既没有 resize、也没有 scroll，只有 DOM 变了。低频补量一次，
     比一直跑 rAF 便宜，又能保证光圈跟着元素走。 */
  const settleTimer = setInterval(measure, 200);
  function placeAndFollow() {
    cancelAnimationFrame(followRaf);
    const t0 = performance.now();
    (function tick() {
      measure();
      if (performance.now() - t0 < 900) followRaf = requestAnimationFrame(tick);
    })();
  }

  function next() { if (idx === steps.length - 1) finish(); else { idx++; render(); } }
  function prev() { if (idx > 0) { idx--; render(); } }

  function render() {
    const s = steps[idx];
    // 当前指到哪一类目标（排查 / 契约测试用，不参与样式）
    spot.dataset.step = s.key;
    pop.dataset.step = s.key;
    if (ro) { try { ro.disconnect(); ro.observe(s.node); } catch { /* 忽略 */ } }
    pop.innerHTML =
      `<div class="guide-head">
         <span class="guide-count" aria-live="polite">${idx + 1} / ${steps.length}</span>
         <strong>${escapeHtml(s.title)}</strong>
         <button type="button" class="guide-x" aria-label="关闭引导">✕</button>
       </div>
       <p class="guide-text">${escapeHtml(s.text)}</p>
       <div class="guide-foot">
         <button type="button" class="guide-skip">跳过</button>
         <span class="guide-dots" aria-hidden="true">${steps.map((_, i) =>
            `<i class="${i === idx ? "on" : ""}"></i>`).join("")}</span>
         <button type="button" class="guide-prev"${idx === 0 ? " disabled" : ""}>上一步</button>
         <button type="button" class="guide-next">${idx === steps.length - 1 ? "完成" : "下一步"}</button>
       </div>`;
    pop.querySelector(".guide-x").addEventListener("click", finish);
    pop.querySelector(".guide-skip").addEventListener("click", finish);
    pop.querySelector(".guide-prev").addEventListener("click", prev);
    pop.querySelector(".guide-next").addEventListener("click", next);
    // 顶部渐变进度条（样式在 .guide-pop::before）
    pop.style.setProperty("--p", Math.round(((idx + 1) / steps.length) * 100) + "%");
    reveal();
    placeAndFollow();
    // 焦点落在主按钮上：键盘用户一进来就能回车往下走
    const nextBtn = /** @type {HTMLElement|null} */ (pop.querySelector(".guide-next"));
    if (nextBtn) nextBtn.focus();
  }

  window.addEventListener("resize", measure);
  window.addEventListener("scroll", measure, true);
  document.addEventListener("keydown", onKey);
  render();
  return true;
}

/* 引导的延迟尝试队列：同一个页面可能被 renderTopbar 调用两次
   （账号页改昵称后会重刷顶栏），旧定时器必须先清掉。 */
let guideTimers = [];
function clearGuideTimers() {
  guideTimers.forEach((t) => clearTimeout(t));
  guideTimers = [];
}

/**
 * 该弹首次引导就弹。由 renderTopbar 在顶栏插入后调用。
 * @param {string} [active] 当前页标识
 * @returns {void}
 */
function maybeShowGuide(active) {
  if (!getToken()) return;                                  // 未登录不引导
  if (active === "login" || active === "scan") return;
  if (guideDone()) return;                                  // 这个账号已经看过

  // 只拦「刚登录 / 注册后的那一屏」。带 token 直开页面（书签 / 自动化测试 /
  // 从别处跳进来）不弹 —— 否则一层遮罩会把首次点击全挡住。
  // 存的是时间戳而不是 "1"：登录后过了很久才翻到有内容的页面，不该再弹出。
  let stamp = 0;
  try { stamp = Number(sessionStorage.getItem(FRESH_LOGIN_KEY) || 0); } catch { stamp = 0; }
  const age = Date.now() - stamp;
  if (!(stamp > 0 && age >= 0 && age < GUIDE_FRESH_MS)) return;

  /* 目标可能比顶栏晚出现（地图、测评清单、列表都由接口或脚本渲染）。
     多试几次；全都指不到就把标记留着 —— 这一屏确实没东西可指
     （空白页 / 还在加载），下一页再走一遍，别让新用户永远错过。
     管理端尤其慢：`#ad-body` 要等 /api/admin/stats 回来才取消 hidden。
     ⚠️ 只有 showGuide() 真的画出来才消费标记。 */
  clearGuideTimers();
  const page = guidePageKey(active);
  const ready = GUIDE_READY[page];
  const tries = ready ? GUIDE_READY_TRIES : GUIDE_TRIES;
  tries.forEach((delay, i) => {
    guideTimers.push(setTimeout(() => {
      if (document.querySelector(".guide-pop")) { clearGuideTimers(); return; }
      const last = i === tries.length - 1;
      if (ready && !ready()) { if (last) clearGuideTimers(); return; }
      if (!showGuide(active)) { if (last) clearGuideTimers(); return; }
      clearGuideTimers();
      try { sessionStorage.removeItem(FRESH_LOGIN_KEY); } catch { /* 忽略 */ }
    }, delay));
  });
}

function renderTopbar(active) {
  const user = getUser();
  // ★ 记下「当前在哪个视角」：管理页记 admin，其它页面记 user。
  //   个人页那张「切换视图」卡片靠它决定写「进入用户视图」还是「进入管理员视图」——
  //   URL 上看不出来人是从哪边点进来的（account.html 两边是同一个地址）。
  try {
    const path = location.pathname;
    if (/(?:^|\/)admin(?:-feedback)?\.html$/.test(path)) {
      localStorage.setItem("adminView", "admin");
    } else if (!/(?:^|\/)(?:account|login)\.html$/.test(path)) {
      // ⚠️ 个人页（account.html）**自己不写**这个标记：它两边共用同一个地址，
      //   写一次就会把「从管理视角点进来」这件事抹掉，卡片无法翻回。
      localStorage.setItem("adminView", "user");
    }
  } catch { /* 隐私模式写不了 localStorage，卡片会退回默认（admin），不影响功能 */ }
  // 课表 / 日程提醒 / 学业规划 三个子页共用顶栏这一个入口
  const PLANNER_KEYS = ["timetable", "reminder", "plan", "planner"];
  const plannerOn = PLANNER_KEYS.includes(active);
  const isAdmin = !!(user && user.is_admin);

  /* ★★ 管理员看到的顶栏只有「数据」和「反馈」。
   *
   *   「主页 / 学业规划 / 情绪陪伴 / 地图导航」是**用户**的四个入口，
   *   管理员的入口换成他自己的两件事：看数据、看反馈。
   *
   *   ⚠️ 用户顶栏仍然是 4 项（红线：不加第 5 个）—— 这里只是按身份**二选一**，
   *      不是往用户那一排里塞东西。
   */
  const NAV_USER = `
      <a href="index.html" class="${active === 'home' ? 'active' : ''}">主页</a>
      <a href="planner.html" class="${plannerOn ? 'active' : ''}">学业规划</a>
      <a href="emotion-chat.html" class="${active === 'emotion' ? 'active' : ''}">情绪陪伴</a>
      <a href="nav.html" class="${active === 'map' ? 'active' : ''}">地图导航</a>`;
  // ★ 管理员的两件事是**两个页面**：
  //     数据 -> admin.html            （ECharts 大屏）
  //     反馈 -> admin-feedback.html   （收到的反馈 + 回复）
  //   ⚠️ 「反馈」不是 feedback.html —— 那是**用户**提交反馈的页子。
  const NAV_ADMIN = `
      <a href="admin.html" class="${active === 'admin' ? 'active' : ''}">数据</a>
      <a href="admin-feedback.html" class="${active === 'feedback' ? 'active' : ''}">反馈</a>`;

  const bar = document.createElement("div");
  bar.className = "topbar";
  bar.innerHTML = `
    <div class="logo"><span class="logo-mark">${logoMark(28)}</span> 校园 AI 助手</div>
    <nav>
      ${isAdmin ? NAV_ADMIN : NAV_USER}
      ${themeSwitchHtml()}
      ${user ? `<a class="user" href="account.html" title="账号设置"
                  aria-label="账号设置：我的 ${escapeHtml(user.nickname || user.username)}">
                  <span class="u-avatar" aria-hidden="true">${escapeHtml(initialOf(user))}</span>
                  <span class="u-short" aria-hidden="true">${icon("user", 14)} 我的</span>
                  <span class="u-name">${icon("user", 15)} ${escapeHtml(user.nickname || user.username)}</span>
                </a>
                <a href="#" id="logout" title="退出登录">退出</a>`
              : `<a href="login.html">登录</a>`}
    </nav>`;

  // ⚠️⚠️ 必须幂等：先移除**已存在的**顶栏，再插入新的。
  //
  // 若直接 document.body.prepend(bar)，改昵称后刷新顶栏会得到两条：
  // 旧昵称在上、新昵称在下（account.js 修改成功后再次调用 renderTopbar）。
  //
  // 现存的顶栏均带 .topbar 类，可一并移除。
  // 使用 querySelectorAll 而非 querySelector，以便同时清除已叠加的多余顶栏。
  document.querySelectorAll("body > .topbar").forEach(el => el.remove());

  document.body.prepend(bar);
  const lo = /** @type {HTMLAnchorElement|null} */ (bar.querySelector("#logout"));
  if (lo) lo.onclick = (e) => { e.preventDefault(); clearToken(); location.href = "login.html"; };

  // 主题开关的交互必须在这里挂 —— 顶栏刚被插进 DOM，元素才存在
  mountThemeSwitch();

  // 首次引导要指着顶栏里的真实元素，所以放在顶栏之后
  maybeShowGuide(active);

  /* 每个页面顶部补一个「← 返回主页」。
     ⚠️ 必须在**写完 adminView 之后**调用，否则读到的是上一页的视角。 */
  injectBackHome();
  injectCampusDeco();
}

/* ★ 左下角的校园底图：全站共用一层，样式见 `.campus-deco`。
 *
 * index / login 的 HTML 里直接写了这一层，其余页面由这里补上 ——
 * 否则页面之间跳转时，背景一半有一半没有，看起来像两个站点。
 *
 * ⚠️ 幂等：登录页与首页本来就有，重复插入会让水印叠成两倍浓度。
 * ⚠️ 层叠：这一层是 fixed + z-index 0，正文容器要靠
 *    `.campus-deco ~ .container` 提到 z-index 1，见 style.css。
 */
function injectCampusDeco() {
  if (document.querySelector(".campus-deco")) return;
  const deco = document.createElement("div");
  deco.className = "campus-deco";
  deco.setAttribute("aria-hidden", "true");
  document.body.prepend(deco);
}

/* ★ 每个页面都提供「← 返回主页」。
 *
 * 顶栏已有「主页」，但存在两个缺口：
 *   ① 课表 / 地图等长页面需滚至顶部才可见；
 *   ② **管理员的顶栏只有「数据 / 反馈」，没有返回用户主页的入口**——
 *      进入用户视图后，点击「数据」会被带回数据大屏。
 *
 * ★★★ 返回目标跟随**当前视角**，而非账号身份：
 *    · 管理视角（数据 / 反馈两页）-> **不注入**：顶栏已含这两项；
 *      页头再提供「回到数据大屏」属于重复入口。
 *    · 用户视角（管理员进入用户视图后的所有页面）-> **用户主页**，
 *      文案与普通用户一致：「← 返回主页」。
 *    · 普通用户 -> index.html。
 *
 *   管理员在用户视图点击「返回主页」应落在用户欢迎页，可继续浏览；
 *   若返回数据大屏，用户视图无法连续使用。
 *
 *   ⚠️ 用户视角的目标须带 `?view=user`：index.html 的 adminHome()
 *      会在「管理员 + 缺少该参数」时 replace 回 admin.html。
 *      保留该参数可避免后续改动引入该行为。
 *
 * ⚠️ 视角取自 localStorage 的 `adminView`，由 renderTopbar 在**调用本函数之前**写入。
 *    不可改为读取 location.search：仅 index.html 会带 ?view=user，进入其他页即丢失。
 */
function injectBackHome() {
  const page = (location.pathname.split("/").pop() || "index.html").toLowerCase();
  const user = getUser();
  const isAdmin = !!(user && user.is_admin);
  // 当前视角：admin = 数据/反馈那一侧，user = 管理员点的「进入用户视图」
  let viewMode = "admin";
  try { viewMode = localStorage.getItem("adminView") || "admin"; } catch { /* 隐私模式：按管理视角 */ }
  const inUserView = isAdmin && viewMode === "user";

  const home = !isAdmin ? "index.html"
    : inUserView ? "index.html?view=user"
      : "admin.html";
  /* ★ 管理视角（数据 / 反馈）不注入返回入口。
     管理员的顶栏本来就只有「数据」「反馈」两项，两个页面互相跳靠顶栏就行；
     页头再挂一条「← 回到数据大屏」既是重复入口，又在浅色页头和 H1 之间多出
     一个白胶囊，看起来和标题不齐。 */
  if (isAdmin && !inUserView) return;
  // 「自己的主页」不注入：用户视角里 index.html 就是主页
  const onOwnHome = page === "index.html";
  if (page === "login.html" || onOwnHome) return;
  if (document.querySelector(".back-home")) return;   // 幂等：顶栏可能被刷新多次

  /* ⚠️ 容器选择要多一层兜底：各页面的容器写法不统一 —— 有的用 <main class="container">，
     有的是 <div class="container">（index/planner/account/plan），还有 index 那个
     带 role="main"。只认 <main> 的话，一半页面会把按钮插到 body 最前面 ——
     贴着屏幕左上角、没有左右留白。 */
  const host = document.querySelector("main")
    || document.querySelector('[role="main"]')
    || document.querySelector(".container")
    || document.body;
  const a = document.createElement("a");
  a.className = "back-home";
  a.href = home;
  // 走到这里的只有两种人：普通用户，以及管理员点的「进入用户视图」——
  // 两边看到的都是用户侧页面，文案统一为「← 返回主页」。
  a.textContent = "← 返回主页";
  host.insertBefore(a, host.firstChild);
}

// 少数页面（二维码落点、没有顶栏的页）也要有返回入口与底图
function afterCommonReady() {
  injectBackHome();
  injectCampusDeco();
}
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", afterCommonReady);
} else {
  afterCommonReady();
}

/**
 * 动态加载高德 JS API（需填入 CONFIG.AMAP_JS_KEY）。
 *
 * 加载的插件：
 *   · AMap.Walking      —— 步行路径规划（校外的起终点走它）
 *   · AMap.Geocoder     —— 逆地理编码
 *
 * @returns {Promise<any>} 解析为 window.AMap
 */
function loadAMap() {
  return new Promise((resolve, reject) => {
    if (window.AMap) return resolve(window.AMap);
    if (!CONFIG.AMAP_JS_KEY) {
      return reject(new Error("未配置高德 JS API Key（请在 js/config.js 填入）"));
    }
    window._AMapSecurityConfig = { securityJsCode: CONFIG.AMAP_SECURITY_CODE };
    const s = document.createElement("script");
    s.src = `https://webapi.amap.com/maps?v=2.0&key=${CONFIG.AMAP_JS_KEY}`
      + `&plugin=AMap.Walking,AMap.Geocoder`;
    s.onload = () => resolve(window.AMap);
    s.onerror = () => reject(new Error("高德地图加载失败"));
    document.head.appendChild(s);
  });
}


/* ============================================================
   学期日历 · 「某天需要上哪些课」
   ------------------------------------------------------------
   该判断放在 common.js：课表页、日程提醒页、首页「今日课程」卡
   与后端算空档**四处共用同一口径**。

   数据模型：一条课程记录的是**某一周的某一天**（date="2026-10-18"），
   weeks 说明该课程在哪些周上课。因此「某天是否上课」= 星期相同 + 该周在 weeks 内，
   **不是** date 相等；date 只表示该课程属于星期几。
   若按 `c.date === 今天` 判断，同一份课表会在不同页面得到不同结果
   （课表页显示无课，提醒页与首页卡显示 6 节）。

   判断统一收在此处 courseOnDate()，任何「某天有什么课」的查询都调用它。
   ⚠️ 页面中不得再手写 `c.date === iso`。
   ============================================================ */

/** 开学第 1 周的周一（学校给的绝对概念，写死；不要用「本周」当原点，会漂） */
const SEMESTER_START = "2026-09-07";
const SEM_WEEKS_BEFORE = 0;            // 第 1 周就是最早的一周
const SEM_WEEKS_AFTER = 19;            // 第 1~20 周（一个标准学期）

/** 学期第 1 周的周一（00:00）。 */
function semesterStart() {
  const d = new Date(SEMESTER_START + "T00:00:00");
  d.setHours(0, 0, 0, 0);
  return d;
}

/** 把 Date 转成 "YYYY-MM-DD"（用本地时区，避免 toISOString 的 UTC 偏移） */
function isoOf(d) {
  const p = n => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

/** 今天是哪天（"YYYY-MM-DD"） */
function todayIso() { return isoOf(new Date()); }

/** 由日期反推星期几（1=周一 ... 7=周日） */
function weekdayOf(iso) {
  const d = new Date(String(iso || "") + "T00:00:00");
  if (isNaN(d.getTime())) return 0;
  return ((d.getDay() + 6) % 7) + 1;
}

/**
 * 把周次串解析成周次数字集合。
 *
 * 教务导出的写法五花八门：
 *   "1周(全部)" / "2-3,6-8周(全部) 19周(全部)" / "1,3,5,7周(全部) 2,6,8周(全部)"
 *
 * ⚠️ 兜底原则：**宁可不隐藏，也不要误隐藏**。
 *    认不出任何数字时一律 all=true（当每周都上），绝不返回空集合把课藏起来。
 *
 * @param {*} raw 原始周次串（存的是原文，解析只在这里做）
 * @returns {{weeks: number[], all: boolean, parsed: boolean}}
 */
function parseWeeks(raw) {
  const s = String(raw == null ? "" : raw).trim();
  const TOTAL = SEM_WEEKS_BEFORE + SEM_WEEKS_AFTER + 1;   // 学期总周数（20）
  if (!s) return { weeks: [], all: true, parsed: false };

  // 「单周/双周」这类整学期周期性写法。
  // ⚠️ 必须带 `!/\d/` 守卫：串里已有明确数字说明是显式列周
  //    （如 "9,11周(全部)"），此时「周」字只是量词，不能被当成周期性写法。
  if (!/\d/.test(s)) {
    if (/每周|全周|所有周/.test(s)) return { weeks: [], all: true, parsed: false };
    const all = Array.from({ length: TOTAL }, (_, i) => i + 1);
    if (/单周/.test(s)) return { weeks: all.filter(w => w % 2 === 1), all: false, parsed: true };
    if (/双周/.test(s)) return { weeks: all.filter(w => w % 2 === 0), all: false, parsed: true };
  }

  const cleaned = s
    .replace(/[(（][^)）]*[)）]/g, " ")      // 去 "(全部)" 这类括号备注
    .replace(/[，、;；]/g, ",")             // 顿号/全角逗号统一
    .replace(/[－—–~～至]/g, "-");          // 各种连接号统一

  const set = new Set();
  const re = /(\d+)\s*(?:-\s*(\d+))?/g;
  let m;
  while ((m = re.exec(cleaned)) !== null) {
    const a = parseInt(m[1], 10);
    const b = m[2] ? parseInt(m[2], 10) : a;
    if (!Number.isFinite(a) || !Number.isFinite(b)) continue;
    const lo = Math.max(1, Math.min(a, b));
    const hi = Math.min(TOTAL, Math.max(a, b));
    for (let w = lo; w <= hi; w++) set.add(w);
  }

  if (!set.size) return { weeks: [], all: true, parsed: false };  // 兜底：当每周都上
  return { weeks: [...set].sort((x, y) => x - y), all: false, parsed: true };
}

/**
 * 某个日期落在学期第几周（1 起算）；算不出（学期外/日期非法）返回 null。
 * 原点与课表页的周次条完全一致 = SEMESTER_START（第 1 周 = 9/7 那周）。
 */
function weekNumberByDate(iso) {
  if (!iso) return null;
  const d = new Date(String(iso) + "T00:00:00");
  if (isNaN(d.getTime())) return null;
  const diffDays = Math.round((d - semesterStart()) / 86400000);
  const w = Math.floor(diffDays / 7) + 1;
  if (w < 1 || w > SEM_WEEKS_BEFORE + SEM_WEEKS_AFTER + 1) return null;
  return w;
}

/** 这条课在第 weekNo 周要不要显示（周次过滤的唯一判断点）。 */
function courseShownInWeek(c, weekNo) {
  if (weekNo == null) return true;          // 日期算不出周次：保守显示，别藏课
  const r = parseWeeks(c && c.weeks);
  if (r.all) return true;                   // 空 / 认不出 = 每周都上
  return r.weeks.includes(weekNo);
}

/**
 * 把周次数组压成给用户看的紧凑串。
 *   [1] -> "1周"；[14,15] -> "14-15周"；[2,3,6,7,8,19] -> "2-3,6-8,19周"
 */
function formatWeeksLabel(weeks) {
  if (!weeks || !weeks.length) return "";
  const sorted = [...weeks].sort((a, b) => a - b);
  const parts = [];
  let start = sorted[0], prev = sorted[0];
  // ⚠️ 循环条件为 `i <= sorted.length`（刻意越界一格）：越界时 sorted[i] 为 undefined，
  //    `undefined === prev + 1` 为 false，触发最后一次 flush。
  //    改为 i < length 会丢失最后一段。
  for (let i = 1; i <= sorted.length; i++) {
    const cur = sorted[i];
    if (cur === prev + 1) { prev = cur; continue; }
    parts.push(start === prev ? String(start) : `${start}-${prev}`);
    start = prev = cur;
  }
  return parts.join(",") + "周";
}

/**
 * 这条课在 iso 这一天要不要上。★ 全站唯一口径（课表页 / 提醒页 / 首页卡共用）。
 *
 * 判断两条，缺一不可：
 *   1. 星期相同 —— 一条课的 date 只说明「它属于星期几」（"2026-09-08" = 周二）
 *   2. 该日期所在周次在 weeks 里 —— 空串/认不出按「每周都上」
 *
 * ⚠️ 不要用 `c.date === iso`：那会让「每周重复」的课只在录它那一周出现一次，
 *    反过来也不会把别周的课挡掉 —— 两个方向都错。
 *
 * @param {any} c 课程记录
 * @param {string} iso "YYYY-MM-DD"
 * @returns {boolean}
 */
function courseOnDate(c, iso) {
  if (!c || !c.date || !iso) return false;
  if (weekdayOf(c.date) !== weekdayOf(iso)) return false;
  return courseShownInWeek(c, weekNumberByDate(iso));
}

/**
 * 把某一周并进「上课周次」串，返回新的周次串（写回数据库用）。
 *
 * 用途：同一时间点已经有一门课、但它只在别的周上，用户又要它在当前周出现时，
 * 不该新建一条（会撞 uq_user_date_slot），而是把当前周并进它的 weeks。
 *
 * @param {*} raw 原周次串（"1-5周" / "2-3,6-8周(全部)" / 空）
 * @param {number} wk 要并进去的周次（1 起算）
 * @returns {string} 新周次串；原串表示「每周都上」时原样返回
 */
function weeksWith(raw, wk) {
  const r = parseWeeks(raw);
  if (r.all) return String(raw == null ? "" : raw);   // 已经每周都上，不用改
  const set = new Set(r.weeks);
  set.add(Number(wk));
  return formatWeeksLabel([...set]);
}

/**
 * 某一天要上的课（按开始时间排序）。
 * @param {any[]} list 课程列表（整学期）
 * @param {string} iso "YYYY-MM-DD"
 * @returns {any[]}
 */
function coursesOnDate(list, iso) {
  return (list || [])
    .filter(c => courseOnDate(c, iso))
    .sort((a, b) => {
      const x = String(a.start || "99:99");
      const y = String(b.start || "99:99");
      return x < y ? -1 : x > y ? 1 : 0;
    });
}
