// @ts-check
/* 手机端「确认登录」页。
 *
 * ⚠️ 本页**不是扫码登录的主路径**：
 *   二维码指向 `login.html?t=票据`，手机扫码后直接打开登录页，
 *   在该页注册/登录，手机端自行取得登录态。
 *
 *   本页作为**兜底**保留：
 *     · 旧二维码与收藏的旧链接仍可打开，不会 404；
 *     · 用于演示"授权型"扫码的交互形态。
 *
 * 页面职责：确认是否以当前账号登录另一终端。
 *
 * 三种情况：
 *   1. 已登录 + 票据有效 -> 显示「确认登录」按钮（**需用户点击**）。
 *      不采用扫码即登录：手机若被他人扫码，会直接登录该账号。
 *   2. 未登录            -> 引导登录，登录后返回本页继续确认。
 *   3. 票据无效/过期     -> 明确告知，提示用户在另一端刷新。
 */

(function initLogo() {
  document.getElementById("cf-logo").innerHTML = logoMark(30);
})();

/** 二维码里的票据 */
const TICKET = new URLSearchParams(location.search).get("t") || "";

/** 把 user_id 换成昵称（票据创建时还没登录，所以发起端只知道 id） */
function setText(id, txt) { const el = document.getElementById(id); if (el) el.textContent = txt; }

/** 显示某个状态：ok / warn / error */
function setIcon(kind) {
  const box = document.getElementById("cf-ico");
  box.className = "confirm-ico " + kind;
  box.innerHTML = icon(kind === "ok" ? "check" : kind === "warn" ? "clock" : "alert", 40);
}

function show(body) {
  const btn = document.getElementById("cf-btn");
  const back = document.getElementById("cf-back");
  if (btn) btn.style.display = body === "ready" ? "block" : "none";
  if (back) back.style.display = (body === "need-login" || body === "error") ? "block" : "none";
}

(async function main() {
  if (!TICKET) {
    setIcon("error");
    setText("cf-title", "二维码无效");
    setText("cf-text", "链接里没有二维码参数，请回到发起扫码的那一端重新获取。");
    show("error");
    return;
  }

  // 未登录：先请用户登录，登录时带上本页地址，回来继续确认
  if (!getToken()) {
    setIcon("warn");
    setText("cf-title", "请先登录");
    setText("cf-text", "需要登录你的账号后，才能为另一端授权。");
    const back = /** @type {HTMLAnchorElement} */ (document.getElementById("cf-back"));
    // 登录页目前不解析 next 参数，所以这里直接提示回登录页；
    // 用户登录完再扫一次即可（演示场景下这一步足够顺）。
    back.textContent = "去登录";
    back.href = "login.html";
    show("need-login");
    return;
  }

  // 已登录：确认票据还有效，并把当前账号展示出来
  let me = null;
  try {
    me = await api("/auth/me");
  } catch {
    setIcon("error");
    setText("cf-title", "登录已过期");
    setText("cf-text", "请重新登录后再扫码。");
    show("error");
    return;
  }

  setText("cf-user-name", me.nickname || me.username);
  document.getElementById("cf-user-ico").innerHTML = icon("user", 20);
  document.getElementById("cf-user").style.display = "flex";

  setIcon("ok");
  setText("cf-title", "确认登录");
  setText("cf-text", "另一端正在等待你确认。");
  show("ready");
})();

/** 点「确认登录」 */
async function doConfirm() {
  const btn = /** @type {HTMLButtonElement} */ (document.getElementById("cf-btn"));
  btn.disabled = true;
  btn.textContent = "正在确认…";
  try {
    await api("/auth/scan/confirm", { method: "POST", body: { ticket: TICKET } });
    setIcon("ok");
    setText("cf-title", "登录成功");
    setText("cf-text", "已确认，可以关掉本页了。");
    document.getElementById("cf-btn").style.display = "none";
    document.getElementById("cf-back").style.display = "none";
    document.getElementById("cf-user").style.display = "none";
  } catch (err) {
    setIcon("error");
    setText("cf-title", "确认失败");
    setText("cf-text", /** @type {Error} */ (err).message || "二维码可能已过期，请回电脑刷新。");
    btn.style.display = "none";
    document.getElementById("cf-back").style.display = "block";
  }
}

/* 让手机浏览器可以直接写 onconfirm（内联 onclick）*/
window.doConfirm = doConfirm;
