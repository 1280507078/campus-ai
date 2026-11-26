/* 找回密码（独立页 forgot.html）
 ------------------------------------------------------------
 链路：填邮箱 → 发验证码 → 填码 + 两遍新密码 → 重设并**直接登录**。

 为什么单独一页：这一步要填四栏、还要等验证码，塞进登录卡会把卡片顶得
   很高，手机上要滚；而且浏览器"后退"回不到登录面（见 login.html 的注释）。

 没填邮箱的账号找不回：接口会回 404 并说清原因，这里把原话显示出来，
   绝不做「已发送」的假动作 —— 否则用户会一直等一封永远不会来的邮件。

 没配发信邮箱时接口回 503（「服务器还没配置发信邮箱」），这里原样显示。
   之前还有个「演示模式」把验证码直接显示在页面上，已按用户要求
   删除 —— 没有开关可忘，就不会在部署时漏关。
*/

/** 重发倒计时（秒） */
const RESEND_SEC = 60;
/** 倒计时定时器 */
let resendTimer = 0;

/* 品牌：和登录页同一套写法（Y 艺术字 + 品牌名），少了这两行会空一块 */
(function paintBrand() {
  const logo = document.getElementById("auth-logo");
  if (logo && typeof logoMark === "function") logo.innerHTML = logoMark(34);
  const name = document.getElementById("auth-name");
  if (name && typeof brandName === "function") name.outerHTML = brandName();
})();

/** 写页面上的错误（空串 = 收起）。元素本身带 role="alert"。 */
function msg(text) {
  const box = document.getElementById("reset-msg");
  if (!box) return;
  box.textContent = text || "";
  box.hidden = !text;
}

/** 邮箱先在前端挡一道，省一个来回 */
function emailOk(v) {
  return /^[^\s@]+@[^\s@]+\.[A-Za-z]{2,}$/.test(v);
}

/** 两次新密码是否一致（口径同注册页：**只在提交时**报，打字时不打断） */
function markMismatch(bad) {
  const hint = document.getElementById("reset-match-hint");
  const p2 = document.getElementById("reset-password2");
  if (hint) {
    hint.textContent = bad ? "两次输入的新密码不一致" : "";
    hint.classList.toggle("bad", bad);
  }
  if (p2) p2.classList.toggle("input-bad", bad);
}

/*60 秒冷却：按钮上直接倒数，不要让人以为没点上
*/
function startResend(btn) {
  clearInterval(resendTimer);
  let left = RESEND_SEC;
  btn.disabled = true;
  btn.textContent = left + " 秒后再发";
  resendTimer = setInterval(() => {
    left -= 1;
    if (left <= 0) {
      clearInterval(resendTimer);
      resendTimer = 0;
      btn.disabled = false;
      btn.textContent = "重新发送";
      return;
    }
    btn.textContent = left + " 秒后再发";
  }, 1000);
}

/**
 * 发验证码。
 * @param {HTMLButtonElement} btn
 */
async function sendCode(btn) {
  if (btn.disabled) return;
  const emailEl = /** @type {HTMLInputElement} */ (document.getElementById("reset-email"));
  const email = emailEl.value.trim();
  if (!emailOk(email)) {
    msg("先填一个能收信的邮箱，格式像 name@example.com");
    emailEl.focus();
    return;
  }
  msg("");
  btn.disabled = true;
  btn.textContent = "发送中…";
  try {
    const r = await api("/auth/forgot/send", { method: "POST", body: { email } });
    const note = document.getElementById("code-note");
    const codeInput = /** @type {HTMLInputElement} */ (document.getElementById("reset-code"));
    if (note) {
      note.hidden = false;
      // 去掉了「演示模式」分支：服务器没配发信邮箱时接口直接 503，
      //   走不到这里。验证码唯一的去处是用户自己的邮箱，页面上不再显示它。
      note.className = "code-note";
      note.textContent = "验证码已发到 " + email + "，" + r.ttl +
                         " 分钟内有效。没收到的话看一眼垃圾箱。";
      announce(note.textContent);
    }
    startResend(btn);
    try { codeInput.focus({ preventScroll: true }); } catch (e) { codeInput.focus(); }
  } catch (err) {
    btn.disabled = false;
    btn.textContent = "发送验证码";
    msg(/** @type {Error} */ (err).message || "发送失败，稍后再试");
  }
}

/**
 * 提交：校验 → 重设 → 直接登录。
 * @param {Event} e
 */
async function doReset(e) {
  e.preventDefault();
  const email = /** @type {HTMLInputElement} */ (document.getElementById("reset-email")).value.trim();
  const code = /** @type {HTMLInputElement} */ (document.getElementById("reset-code")).value.trim();
  const p1 = /** @type {HTMLInputElement} */ (document.getElementById("reset-password")).value;
  const p2 = /** @type {HTMLInputElement} */ (document.getElementById("reset-password2")).value;

  if (!emailOk(email)) { msg("邮箱格式不对，检查一下 @ 前后有没有漏写"); return false; }
  if (!/^\d{6}$/.test(code)) { msg("验证码是 6 位数字，先点「发送验证码」"); return false; }
  if (p1.length < 6) { msg("新密码至少 6 位"); return false; }
  if (p1 !== p2) {
    markMismatch(true);
    msg("两次输入的新密码不一致");
    return false;
  }
  markMismatch(false);

  const btn = document.querySelector("#form-reset button[type='submit']");
  if (btn && btn.disabled) return false;
  if (btn) { btn.disabled = true; btn.textContent = "重设中…"; }
  try {
    const data = await api("/auth/forgot/reset", {
      method: "POST", body: { email, code, new_password: p1 },
    });
    setToken(data.access_token);
    // 换了账号状态，上一个账号留在这台机器上的页面缓存不能带过去
    clearUserScopedData();
    const me = await api("/auth/me");
    setUser(me);
    markFreshLogin();          // 与登录成功同样视为"刚登录"，首页可以弹引导
    toast("密码已重设，正在进入…", "ok");
    setTimeout(() => (location.href = "index.html"), 600);
  } catch (err) {
    msg(/** @type {Error} */ (err).message || "重设失败，稍后再试");
    if (btn) { btn.disabled = false; btn.textContent = "重设密码并登录"; }
  }
  return false;
}

/* 打字过程中不新增报错，只清掉上一次的红字（同注册页的口径） */
document.getElementById("reset-password2").addEventListener("input", () => {
  const hint = document.getElementById("reset-match-hint");
  if (hint && hint.classList.contains("bad")) markMismatch(false);
});

/* 进页面就把光标放在邮箱上 —— 这一步只有一件事要做 */
(function focusFirst() {
  const el = /** @type {HTMLInputElement|null} */ (document.getElementById("reset-email"));
  if (el) { try { el.focus({ preventScroll: true }); } catch (e) { el.focus(); } }
})();
