// @ts-check
/* 登录页：账号登录 / 注册 / 扫码登录（含二维码轮询）。

 拆成独立 js 的原因：这些逻辑写在 login.html 的 <script> 里，
 加上扫码之后行数翻倍，内联很难维护（而且 HTML 里塞大段 JS 不利于缓存）。
*/

/* ============================================================
   一、进入登录页的第一件事
   ============================================================ */

/* 二维码里带过来的票据（手机扫码打开本页时会有）。

 语义：电脑上点了「扫码登录」出了一张票，手机用微信/QQ 扫到 → 打开本页
 （login.html?t=xxx）。用户在本页注册或登录成功后，**顺便把票核销掉**
 让电脑那端知道「人已经登进来了」。

 票据**不参与登录本身**：登录还是靠用户输的账号密码。
    票据只用来让电脑端同步状态（见 consumeTicketAfterMobileLogin）。
*/
const QR_TICKET = (() => {
  try {
    return new URLSearchParams(location.search).get("t") || "";
  } catch {
    return "";
  }
})();

/* 登录成功后要去哪：优先回跳「被踢出来之前的那一页」，否则进主页。

 为什么登录页要自己维护这个跳转：
   用户可能是在地图导航、待办等页里因为 token 过期被 api() 踢回登录页的，
   登录成功后如果一律跳主页，用户还得自己再找回去。回跳能接上刚才的进度。

 回跳目标要防「又跳回登录页/扫码确认页」的死循环，这里做了兜底校验。
 @returns {string} 目标地址（相对路径）
*/
function afterLoginTarget() {
  const p = consumeReturnPath();
  if (p) {
    const page = (p.split("/").pop() || "").split("?")[0].toLowerCase();
    if (page !== "login.html" && page !== "scan-confirm.html") return p;
  }
  // 管理员有自己的**主页**（admin-home.html），不是面向用户的欢迎页，
  //   也不再直接落到数据大屏 —— 「像用户主页一样」先看一眼概览再进具体页。
  //   放在回跳之后：用户如果是被踢出某个具体页面，还是先回那一页。
  const u = getUser();
  return u && u.is_admin ? "admin-home.html" : "index.html";
}

/* ---- 冷启动提示 ----

 云端服务闲置一段时间会被回收，下一次访问要把容器拉起来，这半分钟到一分钟里
 接口一个都不回。界面上如果只是按钮停在「登录中…」，看起来就是卡死；
 用户接着会做的动作是刷新 —— 而刷新等于把这一分钟的等待从头开始，
 还会让人以为「这站坏了」。

 所以到点就把原因写出来，并明确「不用刷新」。两句分开：2.5 秒说正在唤醒，
 20 秒说明比平时慢、可以继续等 —— 一直不吭声地等一分钟是最难熬的。
*/
const WAKE_STEPS = [
  { after: 2500, cls: "", title: "正在唤醒服务…",
    text: "服务闲置后会休眠，重新启动通常要半分钟到一分钟，请不要刷新页面。" },
  { after: 20000, cls: " is-slow", title: "还在启动，比平时慢一些",
    text: "已填的内容不会丢。可以继续等，也可以稍后重试。" },
];
/** @type {number[]} */
let wakeTimers = [];

function watchWake() {
  stopWake();
  const box = document.getElementById("auth-wake");
  if (!box) return;
  for (const s of WAKE_STEPS) {
    wakeTimers.push(window.setTimeout(() => {
      box.className = "auth-wake" + s.cls;
      box.innerHTML = `<b>${escapeHtml(s.title)}</b><span>${escapeHtml(s.text)}</span>`;
      box.hidden = false;
    }, s.after));
  }
}

function stopWake() {
  wakeTimers.forEach((t) => clearTimeout(t));
  wakeTimers = [];
  const box = document.getElementById("auth-wake");
  if (box) { box.hidden = true; box.textContent = ""; box.className = "auth-wake"; }
}

/* 已经登录就直接进主页。

 不能只看「有没有 token」：token 存在 ≠ token 还有效。
 换了新压缩包 / 新数据库之后，旧 token 指向的账号在库里已经不存在了，
 只看 token 会让用户卡在「进登录页就被弹回主页，可主页又用不了」的死循环。
 所以这里拿 token 去问一次 /auth/me，后端说「账号不存在」就清掉当未登录处理。

 这一句也挂唤醒提示：带着旧 token 打开、正好撞上冷启动时，页面会停在登录框上，
 看起来像「被登出了」，而实际上它只是还在等 /auth/me 回来。
*/
(async function autoEnter() {
  if (!getToken()) return;
  watchWake();
  try {
    const me = await api("/auth/me");
    setUser(me);
    // 是扫码进来的（URL 带票据）-> 顺便核销，让电脑端也亮起来
    await consumeTicketAfterMobileLogin();
    location.replace(afterLoginTarget());
  } catch {
    clearToken();                       // 顺带清掉上一个账号残留的对话/课表
    toast("之前的登录已失效，请重新登录或注册", "info");
  } finally {
    stopWake();
  }
})();

// 品牌 Logo（Y 艺术字）
document.getElementById("auth-logo").innerHTML = logoMark(34);
// 品牌字样：Y 同样用艺术字，跟顶栏保持同一套写法
(function brandNameIn() {
  const el = document.getElementById("auth-name");
  if (el && typeof brandName === "function") el.outerHTML = brandName();
})();

// 扫码头进来时，先给一句「已到达」的反馈，让用户明白自己没有白扫一下
(function showScanArrival() {
  if (!QR_TICKET) return;
  if (!isMobileDevice()) return;   // 电脑上不会有扫码进入这回事，不提示
  toast("已打开登录页，请登录或注册", "ok");
})();

// 被 api() 踢回来时，展示一条**常驻**说明（登录过期 / 账号已注销）。
// 用 toast 一闪而过时，还没读完就没了，也不知道「注销」意味着数据已经删了。
(function showKickedMsg() {
  let msg = "", kind = "";
  try {
    msg = sessionStorage.getItem("login_msg") || "";
    kind = sessionStorage.getItem("login_kind") || "";
    sessionStorage.removeItem("login_msg");
    sessionStorage.removeItem("login_kind");
  } catch { /* 隐私模式读不到，按无提示处理 */ }
  if (!msg) return;

  const box = document.getElementById("auth-notice");
  if (!box) { setTimeout(() => toast(msg, kind === "deleted" ? "error" : "info"), 250); return; }

  const deleted = kind === "deleted";
  box.className = "auth-notice " + (deleted ? "is-deleted" : "is-expired");
  box.innerHTML =
    `<span class="an-ico" aria-hidden="true">${deleted ? "!" : "i"}</span>
     <span class="an-body"><b>${deleted ? "账号已注销" : "登录已失效"}</b>
     <span>${escapeHtml(msg)}</span></span>`;
  box.hidden = false;

  // 注销后账号已经不存在：清空残留的用户名，不要让人对着一个不存在的账号反复试密码。
  // （**不**自动切到注册页签 —— 想换号登录的人会被带偏。）
  if (deleted) {
    const u = /** @type {HTMLInputElement|null} */ (document.getElementById("login-username"));
    if (u) u.value = "";
  }
})();

/* ============================================================
   二、一级切换：账号登录 <-> 扫码登录
   ============================================================ */

/** 当前处于哪个一级模式 @type {"pwd"|"scan"} */
let MODE = "pwd";

/** 高度过渡的收尾计时器：快速连点时要能取消上一次 */
let modeAnimTimer = 0;

/** 系统开了「减少动态效果」就只切内容，不做擦除与高度过渡 */
function reduceMotion() {
  try { return window.matchMedia("(prefers-reduced-motion: reduce)").matches; }
  catch (e) { return false; }
}

/**
 * 翻面：卡片绕 Y 轴转 86°，转到侧面再转回来。
 * 手机上用它把二维码"揭"出来；桌面上两栏同时可见，不翻（见 CSS 的 @media）。
 * @param {HTMLElement} card @param {number} h0 翻之前的卡高 @param {number} h1 翻之后
 * @param {1|-1} dir 1 = 向右翻（去扫码），-1 = 向左翻（回密码）
 */
function flipCard(card, h0, h1, dir) {
  if (!card || reduceMotion() || typeof card.animate !== "function") {
    animateCardHeight(card, h0, h1);
    return;
  }
  const half = card.animate([
    { transform: "perspective(1200px) rotateY(0deg) scale(1)", opacity: 1 },
    { transform: `perspective(1200px) rotateY(${dir * 86}deg) scale(.97)`, opacity: .6 },
  ], { duration: 150, easing: "cubic-bezier(.4, 0, .6, 1)", fill: "forwards" });
  half.onfinish = () => {
    /* 必须 cancel：这一段带 fill:forwards，不收掉的话第二段跑完会
       瞬间跳回 86°（卡片变一条线）。cancel 与第二段在同一个任务里，不会闪。
*/
    half.cancel();
    animateCardHeight(card, h0, h1);
    card.animate([
      { transform: `perspective(1200px) rotateY(${-dir * 86}deg) scale(.97)`, opacity: .6 },
      { transform: "perspective(1200px) rotateY(0deg) scale(1)", opacity: 1 },
    ], { duration: 210, easing: "cubic-bezier(.2, 0, .4, 1)" });
  };
}

/* 卡片高度从 h0 平滑到 h1。
 为什么必须做：账号那一面是「两个输入框 + 按钮」，扫码那一面是
    「二维码 + 提示 + 应用图标」，两者差 150px 以上。只切 display 的话，
    居中在页面上的卡片会**瞬间跳一下**，看着像页面重排，不像"揭开"。
 @param {HTMLElement} card @param {number} h0 @param {number} h1
*/
function animateCardHeight(card, h0, h1) {
  if (reduceMotion() || Math.abs(h1 - h0) < 4) return;
  clearTimeout(modeAnimTimer);
  card.style.transition = "none";
  card.style.height = h0 + "px";
  requestAnimationFrame(() => {
    card.style.transition = "height .34s cubic-bezier(.22,.61,.36,1)";
    card.style.height = h1 + "px";
    modeAnimTimer = window.setTimeout(() => {
      card.style.transition = "";
      card.style.height = "";
    }, 380);
  });
}

/** 右上角那颗按钮：一个控件走完「账号 <-> 扫码」两态 */
function toggleAuthMode() {
  switchMode(MODE === "scan" ? "pwd" : "scan");
}

/**
 * 切换一级模式。
 * @param {"pwd"|"scan"} mode
 * @param {{animate?: boolean}} [opts] 初始化时传 animate:false（别一进页面就播动画）
 */
function switchMode(mode, opts) {
  MODE = mode === "scan" ? "scan" : "pwd";
  const isPwd = MODE === "pwd";
  const animate = !(opts && opts.animate === false);

  const card = document.getElementById("auth-card");
  const wrap = document.getElementById("auth-wrap");

  /* 先量高度：换 class 之后高度就已经变了，再量得不到「翻之前」的值。
     角标只换图标/文字，按钮本身不动 —— 焦点不会因为"换了另一个按钮"而掉到 body。
     贴纸在卡片外面（.auth-wrap），所以状态挂在 wrap 上。 */
  const h0 = card ? card.offsetHeight : 0;
  if (wrap) wrap.classList.toggle("is-scan", !isPwd);
  /* 显示哪一栏由 CSS 决定（手机看 .is-scan；桌面两栏都显示），
     所以这里不再写 inline display —— 写了会把桌面的双栏覆盖掉。 */
  const h1 = card ? card.offsetHeight : 0;
  if (animate && card) {
    // 去扫码：向右翻；回密码：向左翻。方向相反，看着像把卡翻回去。
    flipCard(card, h0, h1, isPwd ? -1 : 1);
  }

  requestAnimationFrame(moveSubtabRail);

  // 扫码页的副标题**不再按部署形态分叉**：哪儿都是
  //   「用手机浏览器扫码」。本机形态若写"用手机微信扫一扫"，会与同一屏
  //   下面的提示语、图标必须三处口径一致，否则同一页面自己打架。
  const title = document.getElementById("auth-title");
  if (title) title.textContent = isPwd ? "账号密码登录" : "手机扫码，安全登录";
  document.getElementById("auth-sub").textContent = isPwd
    ? "登录后即可保存课表、情绪记录与常用路线"
    : "用手机浏览器扫码，在手机上打开登录页";


  if (isPwd) {
    // 离开扫码页 -> 停掉轮询，不要让它在后台空跑
    stopPolling();
  } else {
    // 进入扫码页 -> 没有票就申请一张；有票（切走又切回来）就继续轮询
    setScanHint();
    if (!currentTicket) newTicket();
    else startPolling();
  }
}

/** 量出选中页签的位置，把下划线滑过去（切换时是"滑"，不是"闪"） */
function moveSubtabRail() {
  const box = document.getElementById("auth-subtabs");
  if (!box) return;
  const rail = box.querySelector(".subtab-rail");
  const active = box.querySelector("button.active");
  if (!rail || !active) return;
  rail.style.width = active.offsetWidth + "px";
  rail.style.transform = "translateX(" + active.offsetLeft + "px)";
}

/** 二级切换：登录 / 注册（只在账号模式下可见） @param {"login"|"register"} tab */
function switchTab(tab) {
  const isLogin = tab === "login";
  document.getElementById("subtab-login").classList.toggle("active", isLogin);
  document.getElementById("subtab-register").classList.toggle("active", !isLogin);
  document.getElementById("form-login").style.display = isLogin ? "block" : "none";
  document.getElementById("form-register").style.display = isLogin ? "none" : "block";

  /* 进来的那一面轻轻上浮 + 淡入：直接 display 切换会"啪"地换掉，
     加上这一段才像同一张卡里的两个面在换。 */
  const incoming = document.getElementById(isLogin ? "form-login" : "form-register");
  if (incoming && !reduceMotion() && typeof incoming.animate === "function") {
    incoming.animate([
      { opacity: 0, transform: "translateY(6px)" },
      { opacity: 1, transform: "none" },
    ], { duration: 220, easing: "cubic-bezier(.22,.61,.36,1)" });
  }
  requestAnimationFrame(moveSubtabRail);
  if (isLogin) markMismatch(false);
}

/* ============================================================
   三、账号登录 / 注册
   ============================================================ */

/** @param {Event} e */
async function doLogin(e) {
  e.preventDefault();
  const username = /** @type {HTMLInputElement} */ (document.getElementById("login-username")).value.trim();
  const password = /** @type {HTMLInputElement} */ (document.getElementById("login-password")).value;
  if (!username || !password) { toast("请填写用户名和密码", "error"); return false; }
  const btn = document.querySelector("#form-login button[type='submit']");
  if (btn && btn.disabled) return false;   // 已在提交中，别连点
  if (btn) { btn.disabled = true; btn.textContent = "登录中…"; }
  watchWake();
  try {
    const data = await api("/auth/login", { method: "POST", body: { username, password } });
    setToken(data.access_token);
    const me = await api("/auth/me");
    const switched = setUser(me);
    // 若是扫码进来的，顺便核销票据（让电脑那端也亮起来）；失败不影响本地已登录
    await consumeTicketAfterMobileLogin();
    markFreshLogin();   // 允许下一页弹首次引导（只在'刚登录后的那一屏'）
    toast(switched ? "已切换到新账号，正在进入…" : "登录成功，正在进入…", "ok");
    setTimeout(() => (location.href = afterLoginTarget()), 600);
  } catch (err) {
    toast(/** @type {Error} */ (err).message || "登录失败，请稍后重试", "error");
    if (btn) { btn.disabled = false; btn.textContent = "密码登录"; }
  } finally {
    stopWake();
  }
  return false;
}

/** @param {Event} e */
async function doRegister(e) {
  e.preventDefault();
  const username = /** @type {HTMLInputElement} */ (document.getElementById("reg-username")).value.trim();
  const pwd = /** @type {HTMLInputElement} */ (document.getElementById("reg-password")).value;
  const pwd2 = /** @type {HTMLInputElement} */ (document.getElementById("reg-password2")).value;

  if (username.length < 2) { toast("用户名至少 2 个字符", "error"); return false; }
  if (pwd.length < 6) { toast("密码至少 6 位", "error"); return false; }
  if (pwd !== pwd2) { toast("两次输入的密码不一致，请检查", "error"); markMismatch(true); return false; }

  const btn = document.querySelector("#form-register button[type='submit']");
  if (btn && btn.disabled) return false;   // 已在提交中，别连点
  if (btn) { btn.disabled = true; btn.textContent = "注册中…"; }
  watchWake();
  try {
    const data = await api("/auth/register", { method: "POST", body: { username, password: pwd } });
    setToken(data.access_token);
    // 新账号必须是「干净的开始」：上一个账号留在浏览器里的对话/课表一律清掉
    clearUserScopedData();
    const me = await api("/auth/me");
    setUser(me);
    // 扫码进来的话，注册成功也算「人到位了」，顺便核销票据
    await consumeTicketAfterMobileLogin();
    markFreshLogin();   // 新用户注册完正好落在首页，是弹引导最合适的时机
    toast("注册成功，正在进入…", "ok");
    setTimeout(() => (location.href = afterLoginTarget()), 600);
  } catch (err) {
    toast(/** @type {Error} */ (err).message || "注册失败，请稍后重试", "error");
    if (btn) { btn.disabled = false; btn.textContent = "注册并登录"; }
  } finally {
    stopWake();
  }
  return false;
}

/** 实时提示两次密码是否一致 @param {boolean} bad */
function markMismatch(bad) {
  const hint = document.getElementById("reg-match-hint");
  const p2 = document.getElementById("reg-password2");
  hint.textContent = bad ? "两次输入的密码不一致" : "";
  hint.classList.toggle("bad", bad);
  p2.classList.toggle("input-bad", bad);
}

document.getElementById("reg-password2").addEventListener("input", () => {
  /* 只在**点「注册并登录」时**才报「两次不一致」。
     边输边判时，确认框刚敲进第一个字符，红框和红字就一起冒出来 ——
     输到一半本来就不可能一致，这不是错误，是过程中的正常状态。
     所以打字时只做一件事：如果上一次报过错，把红字**清掉**，不新增报错。
*/
  const hint = document.getElementById("reg-match-hint");
  if (hint && hint.classList.contains("bad")) markMismatch(false);
});


/* ============================================================
   四、扫码登录（把登录页「送到手机」）
   ============================================================ */

/** 当前票据；null 表示还没申请或已失效 */
let currentTicket = null;
/** 轮询定时器 */
let pollTimer = null;
/** 倒计时定时器 */
let tickTimer = null;
/** 剩余秒数 */
let secondsLeft = 0;
/** 是否正在领取 token（防止轮询与倒计时同时触发重复领取） */
let consuming = false;

/* 当前设备是不是手机/平板。

 为什么不能只看 UA：
   UA 可以随便伪造；而且**新款 iPad 的 UA 和 Mac 一模一样**（都是 "Macintosh"），
   只认 UA 会把它当成电脑。所以这里用「任一命中」的宽松策略：
     ① UA 里有明显的移动端关键字；或
     ② 有触摸屏 **且** 屏幕较窄（iPad 就靠这一条认出来）
   优先把窄屏电脑误判成手机（后果只是文案变一句），
   也不要把手机漏判成电脑（后果是让用户对着手机扫自己屏幕上的码）。
*/
function isMobileDevice() {
  const ua = (typeof navigator !== "undefined" && navigator.userAgent) || "";
  const uaHit = /Android|iPhone|iPad|iPod|Windows Phone|Mobile|HarmonyOS/i.test(ua);
  const touch = (typeof navigator !== "undefined" && (navigator.maxTouchPoints || 0) > 0);
  const w = Math.min(
    (typeof window !== "undefined" && window.innerWidth) || 9999,
    (typeof window !== "undefined" && window.screen && window.screen.width) || 9999
  );
  return uaHit || (touch && w < 768);
}

// 供 login.html 的文案切换使用（本项目没有模块系统，只能挂到 window 上共享）
window.isMobileDevice = isMobileDevice;

/* 二维码里放什么地址。

 语义（**这是本项目扫码登录的核心，改之前务必读懂**）：
   二维码指向的是**登录页自己**（login.html?t=票据），不是哪个确认页。
   手机用微信/QQ「扫一扫」扫到这个码 → 手机上直接打开登录页 →
   用户在那里**注册或登录** → 手机自己拿到 token，进入移动版。

   一句话：**扫码负责「把登录页送到手机上」，注册/登录还是走表单。**

 为什么不能做到「扫完自动登录」：
   票据里不能携带密码（那等于把账号明文写进二维码）。纯网页没有原生的
   账号体系可供静默授权，所以「扫码即登录」在纯网页下做不到 ——
   这是形态的边界，不是实现偷懒。真实 App（微信等）能扫码即登录，
   是因为扫码方和被登录方都在**同一个 App 的账号体系**内。

 路径前缀**不能写死 `/app/`**：
   页面既可能在后端托管下（http://IP:8000/app/login.html），
   也可能用 python -m http.server 单跑前端（http://IP:5500/login.html）。
   写死 /app/ 时后者会 404（二维码打开是错误页）。所以按**当前页面所在目录**推。

 主机名**要看情况换**（见 scanHostPrefix）：电脑端请用 localhost 打开
   （理由见下），此时 `location.host` 是 127.0.0.1 —— 直接写进二维码，
   手机扫到连的是手机自己。所以要换成后端告诉的局域网 IP。
*/

/** 当前页面的主机是不是「本机回环」 */
function isLoopbackHost(h) {
  return !h || h === "localhost" || h === "127.0.0.1" || h === "::1" || h === "[::1]";
}

/* 二维码该用的「协议 + 主机 + 端口」前缀；不需要替换时返回 ""。

 ## 为什么电脑端要用 127.0.0.1 打开

 因为**它永远能解析** —— 不受「启动脚本挑到虚拟网卡」影响。若开的是
 `http://局域网IP:端口` 而那个 IP 恰好是 VMware / VirtualBox / WSL 的虚拟网段，
 浏览器会停在永远打不开的页面上，启动第一屏就出错，很容易被当成程序坏了。

 （这个选择让电脑端能用浏览器定位：浏览器只在 https / localhost
 这类安全上下文里给坐标。现在没有定位功能，但「必然能打开」这条结论保留。）

 代价是二维码不能再用当前页面地址（那会变成 127.0.0.1，手机打不开）。
 于是本函数在「当前是本机回环、但机器还有局域网 IP」时，向
 后端 `/system/lan-ip` 要一个局域网 IP 顶上去；拿不到就返回 ""（保持原样，
 页面另有提示文案告诉用户改用局域网地址打开）。
*/
async function scanHostPrefix() {
  if (!isLoopbackHost(location.hostname)) return "";   // 已经开局域网地址：手机能连，不用换
  if (_scanHostCache !== null) return _scanHostCache;
  try {
    const d = await api("/system/lan-ip");
    const ip = (d && d.ip) ? String(d.ip) : "";
    const port = location.port || (d && d.port ? String(d.port) : "");
    _scanHostCache = ip ? `http://${ip}${port ? ":" + port : ""}` : "";
  } catch (_) {
    _scanHostCache = "";   // 后端没起来/老版本没有这个接口：退回当前地址
  }
  return _scanHostCache;
}

/** 局域网地址查询结果缓存：null=还没查过，""=查过但没有 */
let _scanHostCache = null;

/**
 * 二维码里放什么地址（具体实现）。
 * @param {string} ticket 票据
 * @param {string} [hostPrefix] scanHostPrefix() 的结果，覆盖当前页面的主机
 */
function scanUrl(ticket, hostPrefix) {
  // file:// 打开时 origin 是 "null"，此时拼出来的地址没意义，交给页面上层提示
  const fallback = (location.origin && /^https?:/i.test(location.origin)) ? location.origin : "";
  const origin = hostPrefix || fallback;
  // 取当前页面所在目录：/app/login.html -> /app/ ； /login.html -> /
  const dir = location.pathname.replace(/[^/]*$/, "");
  return `${origin}${dir}login.html?t=${encodeURIComponent(ticket)}`;
}

/** 申请新票据并重新渲染二维码 */
async function newTicket() {
  stopPolling();
  const qrBox = document.getElementById("scan-qr");
  const mask = document.getElementById("scan-mask");
  mask.style.display = "none";
  // 刷新时把倒计时那行恢复显示（过期时被藏起来过）
  const timer = document.querySelector(".scan-timer");
  if (timer) timer.style.display = "";
  setScanHint();
  qrBox.innerHTML = '<div class="scan-qr-loading"><span class="spin"></span></div>';

  try {
    // 刷新即作废旧票：后端 scan_create 收到 old_ticket 会当场
    //   把它从内存里删掉。不带这个参数，旧二维码在剩余 TTL 内还能扫、还能换登录态，
    //   而界面上已经换了新码 —— 用户以为旧码失效了，实际没有。
    const q = currentTicket ? `?old_ticket=${encodeURIComponent(currentTicket)}` : "";
    const data = await api(`/auth/scan/create${q}`, { method: "POST" });
    currentTicket = data.ticket;
    secondsLeft = data.expires_in || 120;

    // 生成二维码（纯前端，离线也能用）
    try {
      // 电脑端用 127.0.0.1 打开时（推荐：这个地址永远能解析，不受虚拟网卡影响），
      // 二维码里的主机得换成局域网 IP，否则手机连的是它自己。
      const prefix = await scanHostPrefix();
      qrBox.innerHTML = qrSvg(scanUrl(currentTicket, prefix), { size: 176, margin: 2, ecc: "M" });
      // 换不到局域网 IP（没网卡 / 旧后端）：二维码是 127.0.0.1，手机扫了打不开，
      // 与其让用户对着一个「扫了没反应」的码发呆，不如直接把原因和办法说清楚。
      if (!prefix && isLoopbackHost(location.hostname) && !isMobileDevice()) {
        const hint = document.getElementById("scan-hint");
        if (hint) hint.textContent = "没有检测到局域网 IP，二维码只能在本机用；"
          + "手机登录请把地址栏里的 127.0.0.1 换成电脑的局域网 IP 后重新打开本页";
      }
    } catch (err) {
      qrBox.innerHTML = '<p class="scan-err">二维码生成失败，请刷新页面重试</p>';
      console.warn("二维码生成失败", err);
    }

    startCountdown();
    startPolling();
  } catch (err) {
    qrBox.innerHTML = '<p class="scan-err">二维码获取失败，请检查后端是否已启动</p>';
    currentTicket = null;
    console.warn("申请票据失败", err);
  }
}

/* 按「当前是手机还是电脑」写扫码区的提示文案。

 本机 / 公网**不再分两套话术**。
   本来这里按 isLocalOnlyOrigin() 分了两套：本机说「手机微信扫一扫」、公网说
   「手机浏览器扫码打开」。用户的意见是：**界面上只需要回答"用什么打开"这一个
   问题**，哪儿都答「用浏览器」最省事、也不会在不同页面看到互相打架的说法。
   于是提示语 / 副标题 / 图标三处全部合并成一套，见下面的 scanNoteHtml 与
   SCAN_APPS。
*/
function setScanHint() {
  const hint = document.getElementById("scan-hint");
  const note = document.getElementById("scan-note");
  const label = document.getElementById("scan-apps-label");
  if (!hint) return;
  if (isMobileDevice()) {
    // 已经在手机上了，再让用户"扫手机上这个码"很荒谬
    hint.textContent = "本页已在手机上，直接用下面的账号密码登录或注册即可";
    if (note) note.style.display = "none";
    if (label) label.textContent = "或在电脑上打开本页，用手机浏览器扫码";
  } else {
    hint.textContent = "请用手机浏览器扫码打开";
    if (note) { note.style.display = ""; note.innerHTML = scanNoteHtml(); }
    if (label) label.textContent = "用手机浏览器扫一扫";
  }
}

/* 「手机怎么扫」那段说明。

 动作那句话**全站一套**：`请用手机上的浏览器扫上面这个码…`

   **界面上只回答「用什么打开」，不解释谁不行、也不解释为什么** ——
   把平台限制或技术原因写进用户界面，既啰嗦，又容易被误读成
   "这应用有问题"。所以不按部署形态分话术：哪儿都只有「用浏览器打开」这一句。

 唯一保留的差别是**「要不要连同一个网络」这个前提**，而且它不是话术差异、
   是**事实差异**：
     · 本机 / 局域网：二维码里放的是局域网 IP（见 scanUrl），手机不连同一个
       网络**就是打不开**。这属于"使用前提"，不写用户会以为应用坏了。
     · 公网部署：二维码里已经是公网域名，手机用 4G/5G 就能开，这句话直接删掉。
   写死任何一句都会在另一个形态下变成错话，所以只有这一句跟着 isLocalOnlyOrigin() 走。
*/
function scanNoteHtml() {
  /* 这句要在**左栏 240px** 里排成整齐的两行。
     写「手机要和电脑连同一个网络（同一个 Wi-Fi）。用手机浏览器扫码登录。」时，
     收窄栏宽后会断成「…用手机浏览 / 器扫码登录。」—— 断在词中间，很难看。
     「浏览器」不能省（微信内置浏览器打不开局域网 http，必须提示用系统浏览器），
     所以改成**手动两行**：前半句一行、后半句一行，宽度怎么变都不会切词。
*/
  const net = isLocalOnlyOrigin() ? "手机和电脑连同一个网络，" : "";
  return net
    ? `ⓘ ${net}<br>用手机<b>浏览器</b>扫码登录。`
    : `ⓘ 用手机<b>浏览器</b>扫码登录。`;
}

/* 当前页面地址是不是「手机不换网络就够不着」的那种（回环 / 局域网 / file://）。
 用来决定上面那段说明该说「要同一个 Wi-Fi」还是「不用」。

 判据要和 scanUrl() 实际用的主机保持一致：那里是「非回环就用 location.origin」，
    所以只要能出现在 origin 里、又是外网够不着的地址，都算 local-only。
    172 段只认 16~31（172.16.0.0/12），172.32+ 是公网地址，别误伤。
*/
function isLocalOnlyOrigin() {
  if (!/^https?:$/i.test(location.protocol)) return true;   // file:// 双击打开的
  const h = location.hostname;
  if (isLoopbackHost(h)) return true;                       // 127.0.0.1 / localhost / ::1
  return /^10\./.test(h)
    || /^192\.168\./.test(h)
    || /^172\.(1[6-9]|2\d|3[01])\./.test(h)
    || /\.local$/i.test(h);
}

/** 倒计时：到点把二维码标成「已过期」 */
function startCountdown() {
  clearInterval(tickTimer);
  const el = document.getElementById("scan-countdown");
  el.textContent = String(secondsLeft);
  tickTimer = setInterval(() => {
    secondsLeft -= 1;
    el.textContent = String(Math.max(0, secondsLeft));
    if (secondsLeft <= 0) {
      clearInterval(tickTimer);
      showExpired();
    }
  }, 1000);
}

/** 轮询票据状态 */
function startPolling() {
  stopPolling();
  pollTimer = setInterval(async () => {
    if (!currentTicket || consuming) return;
    try {
      const st = await api(`/auth/scan/status?ticket=${encodeURIComponent(currentTicket)}`);
      if (st.status === "expired") { showExpired(); return; }
      if (st.status === "scanned") {
        // 手机已经打开登录页了 —— 提示电脑这端「手机那边正在操作」，
        // 否则电脑前的人看着纹丝不动的二维码会以为卡死
        showScannedHint();
      }
      if (st.status === "confirmed") {
        // 手机那边登录成功并核销了票据 -> 电脑这端**也**顺势登录同一个账号。
        // 这是"两头都亮"的 bonus：手机登录是主线，电脑登录是顺带。
        await consumeAndEnter();
      }
    } catch {
      // 轮询失败（后端重启/短暂断网）不弹错，下一轮继续试即可
    }
  }, 1500);
}

function stopPolling() {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
}

/** 手机已经打开登录页：给一句进度反馈（不遮二维码，方便继续扫）*/
function showScannedHint() {
  const hint = document.getElementById("scan-hint");
  if (hint && !isMobileDevice()) {
    hint.innerHTML = '<b class="scan-ok">手机已打开登录页</b>，请在那台手机上完成登录';
  }
}

/** 显示「已过期」遮罩 */
function showExpired() {
  stopPolling();
  clearInterval(tickTimer);
  const mask = document.getElementById("scan-mask");
  document.getElementById("scan-mask-ico").innerHTML = icon("clock", 34);
  document.getElementById("scan-mask-text").textContent = "二维码已过期";
  mask.style.display = "flex";
  setScanHint();
  document.getElementById("scan-hint").textContent = "二维码已失效，点「刷新二维码」重新获取";
  // 倒计时那行此时已无意义（会停在「0 秒后失效」），藏掉免得看着别扭
  const timer = document.querySelector(".scan-timer");
  if (timer) timer.style.display = "none";
  currentTicket = null;
}

/* 【手机侧】登录成功之后，把二维码里的票据「消费」掉。

 为什么要有这一步：
   票据是一次性的。手机扫码打开的是 login.html?t=xxx，
   用户在这个页面上完成登录后，如果不去处理票据，电脑那端会一直
   轮询到 120 秒超时，看起来像"扫了没反应"。
   这里主动 confirm 一下，让电脑端立刻收到 confirmed → 自动进主页，
   两头都亮，演示效果完整。

 全程静默、失败不打扰：用户**已经登录成功了**，
    票据没核销只是"电脑那端没同步"，不影响用户自己用。
    这里一旦弹错误提示，用户会以为「登录失败了」，反而更糟。
*/
async function consumeTicketAfterMobileLogin() {
  // 票据有两个来源，别漏了 URL 那个：
  //   · currentTicket —— 本页自己开票时（电脑端点「扫码登录」）设的
  //   · QR_TICKET —— 手机扫码打开本页时，票据在 URL 里（?t=xxx）
  // 手机上属于后者：这一页从来没调过 newTicket()，currentTicket 一直是 null。
  const ticket = currentTicket || QR_TICKET;
  if (!ticket) return;
  try {
    await api("/auth/scan/confirm", { method: "POST", body: { ticket } });
    currentTicket = null;
  } catch {
    // 忽略：票据过期/已被消费都无所谓，用户自己已经登录好了
  }
}

/* 【电脑侧】轮询到票据已确认 → 领取 token 并进入主页。

 与 consumeTicketAfterMobileLogin 的分工（别混淆）：
   · 手机侧 confirm（核销）→ 告诉后端"有人登录了"
   · 电脑侧 consume（领取）→ 把 token 取回来自己用
 一个票只能被领一次（consume_ticket 弹出即销毁），所以电脑端领到就是领到了，
 领不到（比如手机先领走了）就安静地把码刷新一下，不弹错误吓人。
*/
async function consumeAndEnter() {
  if (consuming) return;
  consuming = true;
  stopPolling();
  clearInterval(tickTimer);
  try {
    const data = await api(`/auth/scan/consume?ticket=${encodeURIComponent(currentTicket)}`,
                           { method: "POST" });
    setToken(data.access_token);
    const me = await api("/auth/me");
    const switched = setUser(me);
    markFreshLogin();   // 扫码登录也算「刚登录」
    toast(switched ? "已通过手机扫码登录，正在进入…" : "扫码登录成功，正在进入…", "ok");
    setTimeout(() => (location.href = afterLoginTarget()), 500);
  } catch (err) {
    consuming = false;
    // 票据被手机端先领走 / 已过期，都属于正常竞争，不当成错误弹红字，
    // 直接换一张新码让用户可以再试。
    toast("这张二维码已失效，已为你刷新，请重新扫一次", "info");
    newTicket();
  }
}

/* ============================================================
   五、底部「支持扫码的 App」图标
   ============================================================ */

/* 支持扫码的 App —— **只有一个：浏览器**。

 列多个图标（校园 App / 微信 / 支付宝 / QQ …）看着热闹，
   但"我该用哪个"的决策成本全甩给了用户；**界面上只需要回答"用什么打开"**，
   而"用浏览器打开"是唯一一个在本机、局域网、公网三种形态下都成立、
   且不用附带任何解释的答案。
   （托管平台对微信内置浏览器直接 403，把微信列上去等于劝人点一个打不开的入口。）

 这里**用品牌配色 + 首字自绘，不是厂商的官方 logo 素材**。
 直接内嵌真 logo 有商标与版权风险（离线包里也不该塞别人的品牌资源），
 所以做成「品牌配色 + 文字标记」的形态：既传达了"这个能扫"，
 又不涉及侵权。
*/
const SCAN_APPS = [
  { name: "浏览器", color: "#2A6FF3", init: "浏" },
];

function renderScanApps() {
  const box = document.getElementById("scan-apps");
  if (!box) return;
  box.innerHTML = SCAN_APPS.map(a => `
    <div class="scan-app" title="${escapeHtml(a.name)}">
      <span class="scan-app-ico" style="background:${a.color}">${escapeHtml(a.init)}</span>
      <span class="scan-app-name">${escapeHtml(a.name)}</span>
    </div>`).join("");
}

renderScanApps();

/* ============================================================
   六、初始化：定好「进来时停在哪个视图」
   ============================================================ */

/* 为什么必须有这个函数（之前缺了它，是个真实缺陷）：
   HTML 里账号模式的 class/display 是**写死在标签上的默认值**，页面一加载就是
   「账号登录 + 登录表单」。而 switchMode / switchTab / setScanHint 只在**用户点击**
   时才被调用 —— 从没有人在初始化时叫过它们。
   后果：手机扫码打开 login.html?t=xxx 时，setScanHint() 从来没执行，
   scan-hint 一直是给电脑看的「请用手机微信/QQ扫一扫」（手机上看到这句很荒谬）。
   所以这里补一次初始化，把界面收敛到与「谁、从哪来」相符的状态。
*/
function initAuthView() {
  // 默认视图：账号登录 + 登录子页。
  // 让 class/display 与 JS 状态 MODE 一致，避免"看起来在 A，实际状态是 B"。
  switchMode("pwd", { animate: false });
  switchTab("login");

  /* 进页面就先按形态写一次扫码区文案。
     为什么不能只靠"用户点了扫码页签再写"：switchMode("pwd") 走的是账号分支，
     不会调 setScanHint()，于是扫码区的提示 / 图标**在首次点开页签之前一直是
     HTML 里那套静态默认值** —— 公网部署时那套默认值说的是"用手机微信扫一扫"，
     而微信在公网根本打不开（平台 403）。文案要么一开始就写对，要么就会在
     某个时刻给人看错话。放在这里，一次写清，后面点不点都对。
*/
  setScanHint();

  /* 桌面是双栏：二维码一进来就在左边，必须同时申请票并开始轮询 ——
     否则那张码永远停在加载圈（手机上只有切到扫码面才会申请）。
     这个 900px 必须和 CSS 里 .auth-cols 的断点一致。
*/
  if (window.matchMedia && window.matchMedia("(min-width: 900px)").matches) {
    if (!currentTicket) newTicket();
  }

  // 欢迎语：扫码来的说清楚「你在手机上打开的是登录页」，
  // 其余情况用通用副标题。
  const sub = document.getElementById("auth-sub");
  if (sub && QR_TICKET && isMobileDevice()) {
    sub.textContent = "已打开登录页，请登录或注册";
  }

  // 扫码到达的横幅：直接复用扫码头文案位，不额外占用垂直空间。
  if (QR_TICKET && isMobileDevice()) {
    const hint = document.getElementById("scan-hint");
    if (hint) hint.textContent = "已打开登录页，请在下方登录或注册";
  }
}

initAuthView();

window.addEventListener("resize", () => requestAnimationFrame(moveSubtabRail));

/* 窗口从窄拉宽到双栏时，二维码会突然出现 —— 补一张票，不要让它空转加载圈
*/
try {
  const dual = window.matchMedia("(min-width: 900px)");
  dual.addEventListener("change", (e) => {
    if (e.matches && !currentTicket) newTicket();
  });
} catch (e) { /* 老浏览器 / 隐私模式：不监听也能用（刷新一次即可）
*/ }

/* 在页脚显示**后端自报**的构建标记。

 为什么值得单独做这一块：
   这个项目交付方式是「发压缩包、用户解压覆盖」。只说一句「重新解压再用」，
   用户**没有任何办法确认自己换成功了** ——
   新旧版本的界面长得一模一样，于是会出现「换过了、还是不行」的来回拉扯。

   后端的 /api/ping 会自报 build 与 features，登录页把它显示出来：
   用户打开页面就能看到「后端构建 …」，一眼确认是不是新版。
   万一还是旧版，页面上会明确写「旧版」并提示要重启后端。

   为什么还要把「前端自己的构建号」一起显示出来：
   真实事故 —— 用户换包后、旧文件也删了、旧窗口也关了，页脚却仍显示
   更早的构建号，看起来就像「包没换成功」。
   实际上新代码在跑，只是**浏览器把旧的 login.html 缓存住了**，
   根本没去服务器拿新页面。只显示后端版本时，这种情况完全看不出来
   （因为后端版本是实时请求来的，是对的；错的是这个页面本身）。
   把前端自己的号也摆出来，两边一比就能立刻区分「后端旧」还是「页面旧」。
*/
async function showBackendBuild() {
  const el = document.getElementById("backend-build");
  if (!el) return;

  // 前端自己的构建号：写死在这个页面里，页面被缓存 -> 这个号就是旧的。
  // 所以它是「这个页面有多旧」的证据。
  const feBuild = (() => {
    const t = document.querySelector(".build-tag");
    if (!t) return "";
    /* 必须是 `{1,2}`：构建号从 z 之后变成 aa、ab…，只抓一个字母时
       `-ag` 会被截成 `-a`，于是**每个双字母版本**
       都会在登录页弹一条红色的「页面版本对不上」。
*/
    const m = /(\d{4}-\d{2}-\d{2}-[a-z]{1,2})/.exec(t.textContent || "");
    return m ? m[1] : "";
  })();

  try {
    await resolveApiBase();          // 复用已有的探测，不额外发请求
    const info = (typeof getApiInfo === "function") ? getApiInfo() : null;
    const build = info && info.build;

    // 情况一：前后端构建号不一致 —— 最可能的原因就是「这个页面是缓存里的旧页面」。
    // 这条判定比后面所有情况都更该优先说，因为它是最容易被误判的一种。
    if (build && feBuild && build !== feBuild) {
      el.hidden = false;
      el.className = "backend-build is-old";
      el.textContent =
        `页面版本对不上：这个页面是 ${feBuild}，后端是 ${build}。` +
        `请按 Ctrl+F5（强刷）重新加载本页；若仍如此，说明浏览器缓存了旧页面。`;
      return;
    }

    if (!build) {
      // 老后端没有 build 字段 —— 说明跑的是旧代码，这本身就是最有用的信息
      el.hidden = false;
      el.className = "backend-build is-old";
      el.textContent = "服务端还是旧版，请更新后重新启动";
      return;
    }
    /* 版本一致 = 没有需要诊断的东西。这一行常驻页脚时，和上面的
       构建标记凑成两行小字，登录页显得很啰嗦；所以只在「旧版 / 对不上」
       这两种需要人动手的情况下才出现。
*/
    el.hidden = true;
    el.textContent = "";
  } catch {
    // 探测失败不打扰用户：这只是个诊断信息，不该影响登录
    el.hidden = true;
  }
}

showBackendBuild();

/* 页面被切到后台时暂停轮询、切回来恢复 —— 省电，也避免电脑端
   在锁屏期间把票据轮询到过期还没提示。 */
document.addEventListener("visibilitychange", () => {
  if (MODE !== "scan") return;
  if (document.hidden) {
    stopPolling();
  } else if (currentTicket) {
    startPolling();
  }
});
