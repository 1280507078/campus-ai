// @ts-check
/* 「我的」页：身份卡 + 设置行。

 页面只摆**一行一件事**；改昵称、改密码、选说话方式都点开一个小窗（见 openDialog）。
 这样做的原因不是好看：三排输入框常驻时，平时没人改密码，它们却一直占着页面，
 手机上要滚两屏才看到「注销」。

 好几条守卫脚本按**字符串**认这里的东西（tests 里的 account 断言）：
     · const fbCard = el("card-feedback");
     · delBtn.style.display = isAdmin ? "none" : "";
     · VOICE_MODE_KEY / VOICE_READ_KEY 的键名
   改写这段逻辑时保持这些写法，否则守卫会红 —— 它红得有道理：那些是行为契约。
*/

renderTopbar("account");
hydrateIcons();

/** 当前用户（从 /auth/me 拉最新的，避免 localStorage 里是旧昵称） */
let me = getUser();

/** @param {string} id */
function el(id) { return document.getElementById(id); }

/* 未登录直接踢回登录页 */
if (!getToken()) {
  location.href = "login.html";
}

/* ============================================================
   小窗（dialog）
   ------------------------------------------------------------
   一套壳子，内容由下面的几个 open*() 填。要求：
     · 打开后焦点进窗、Tab 不跑到背后的页面上、Esc 关、点遮罩关；
     · 关掉后焦点回到刚才那一行（键盘用户不会掉到页首）；
     · 手机从底部升起，桌面居中 —— 拇指够得到，鼠标也不用追。
   关闭是「先去掉 .is-open（走动画）再 hidden」，不是直接 hidden：
      直接隐藏会硬切一下，看着像闪屏。
   ============================================================
*/

/** 可聚焦元素：Tab 循环用。disabled 的按钮不算。 */
const DLG_FOCUS = [
  "a[href]",
  "button:not([disabled])",
  "input:not([disabled]):not([type='hidden'])",
  "textarea:not([disabled])",
  "select:not([disabled])",
  "[tabindex]:not([tabindex='-1'])",
].join(",");

/** @type {HTMLElement|null} 打开小窗之前焦点在哪 —— 关掉要还回去 */
let dlgPrevFocus = null;
let dlgTimer = 0;

/**
 * 打开一个小窗。
 * @param {{title:string, desc?:string, body?:string, actions?:any[]}} opts
 * @returns {{body:HTMLElement, foot:HTMLElement, close:()=>void,
 *            error:(msg:string)=>void, busy:(btn:any,on:boolean,label?:string)=>void}}
 */
function openDialog(opts) {
  const mask = /** @type {HTMLElement} */ (el("dlg"));
  const titleEl = /** @type {HTMLElement} */ (el("dlg-title"));
  const descEl = /** @type {HTMLElement} */ (el("dlg-desc"));
  const bodyEl = /** @type {HTMLElement} */ (el("dlg-body"));
  const footEl = /** @type {HTMLElement} */ (el("dlg-foot"));

  clearTimeout(dlgTimer);
  // 弹窗里再开一层（注销：输密码 → 再确认）时，第二次 openDialog 会把焦点目标
  //   记成第一层里的按钮，而 `footEl.innerHTML = ""` 紧接着就把它从文档里删掉 ——
  //   关闭时 `document.contains(back)` 为 false，焦点掉回 body（键盘用户要重新
  //   Tab 过整个顶栏）。所以只在**没有目标时**才记。
  if (!dlgPrevFocus) {
    dlgPrevFocus = /** @type {HTMLElement|null} */ (document.activeElement);
  }

  titleEl.textContent = opts.title || "";
  /* desc 是纯文本，descHtml 留给需要在句子里加粗一个名字的地方（注销确认）。
     两条路分开写，别混着用 —— 混着用迟早会把用户输入当 HTML 插进去。 */
  if (opts.descHtml) {
    descEl.innerHTML = opts.descHtml;
    descEl.hidden = false;
  } else {
    descEl.textContent = opts.desc || "";
    descEl.hidden = !opts.desc;
  }
  bodyEl.innerHTML = opts.body || "";
  bodyEl.scrollTop = 0;
  footEl.innerHTML = "";
  footEl.hidden = true;

  const api = {
    body: bodyEl,
    foot: footEl,
    close: closeDialog,
    /*     把错误写在该出错的那一栏下面（不传 fieldId 就写第一条）。
     不用 toast：toast 会飘走，用户回头找不着是哪一栏错了；
       错误离输入框越远，越像"整个表单都错了"。
     @param {string} msg @param {string} [fieldId]
*/
    error(msg, fieldId) {
      bodyEl.querySelectorAll(".dlg-input.is-bad")
        .forEach((n) => n.classList.remove("is-bad"));
      bodyEl.querySelectorAll(".dlg-err")
        .forEach((n) => { /** @type {HTMLElement} */ (n).textContent = ""; });
      if (!msg) return;

      /** @type {HTMLElement|null} */
      let box = null;
      const input = fieldId
        ? /** @type {HTMLElement|null} */ (bodyEl.querySelector("#" + fieldId))
        : null;
      if (input) {
        input.classList.add("is-bad");
        const field = input.closest(".dlg-field");
        box = field ? /** @type {HTMLElement|null} */ (field.querySelector(".dlg-err")) : null;
      }
      if (!box) box = /** @type {HTMLElement|null} */ (bodyEl.querySelector(".dlg-err"));
      if (box) box.textContent = msg;

      const dlg = /** @type {HTMLElement|null} */ (mask.querySelector(".dlg"));
      if (!dlg) return;
      dlg.classList.remove("is-shake");
      void dlg.offsetWidth;                 // 强制重排，同一个错连按两次也还能抖
      dlg.classList.add("is-shake");
    },
    /** 按钮进入「保存中…」，期间不可再点 */
    busy(btn, on, label) {
      if (!btn) return;
      const b = /** @type {HTMLButtonElement} */ (btn);
      if (on) {
        b.dataset.label = b.dataset.label || b.textContent || "";
        b.textContent = label || "处理中…";
        b.disabled = true;
      } else {
        b.textContent = b.dataset.label || b.textContent;
        b.disabled = false;
      }
    },
  };

  /* 没有底栏的小窗（只有选项、选完就关）：给 body 补下边距，
     否则最后一个选项贴着圆角，像被切掉一截。 */
  const dlgEl = /** @type {HTMLElement|null} */ (mask.querySelector(".dlg"));
  if (dlgEl) dlgEl.classList.toggle("is-bare", !(opts.actions || []).length);

  (opts.actions || []).forEach((a) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "btn" + (a.kind === "ghost" ? " ghost" : a.kind === "danger" ? " danger" : "");
    if (a.id) b.id = a.id;
    b.textContent = a.label;
    b.addEventListener("click", () => {
      if (typeof a.onClick === "function") a.onClick(api, b);
      else api.close();
    });
    footEl.append(b);
    footEl.hidden = false;
  });

  lockScroll(true);
  mask.hidden = false;
  // 下一帧再加 .is-open：同一帧加等于没有起点，动画不会播
  requestAnimationFrame(() => mask.classList.add("is-open"));

  // 焦点：优先第一个输入框，其次 footer 的主按钮，最后关闭键
  const first = /** @type {HTMLElement|null} */ (
    bodyEl.querySelector("input, textarea, select")
    || footEl.querySelector(".btn:not(.ghost)")
    || mask.querySelector(".dlg-x")
  );
  if (first) {
    try { first.focus({ preventScroll: true }); } catch (_) { first.focus(); }
    if (first instanceof HTMLInputElement && first.type === "text") first.select();
  }
  return api;
}

/** 关掉小窗，焦点还回原处。 */
function closeDialog() {
  const mask = el("dlg");
  if (!mask || mask.hidden) return;
  mask.classList.remove("is-open");
  lockScroll(false);
  clearTimeout(dlgTimer);
  dlgTimer = window.setTimeout(() => {
    mask.hidden = true;
    /** @type {HTMLElement} */ (el("dlg-body")).innerHTML = "";
    /** @type {HTMLElement} */ (el("dlg-foot")).innerHTML = "";
    const back = dlgPrevFocus;
    dlgPrevFocus = null;
    if (back && document.contains(back)) {
      try { back.focus({ preventScroll: true }); } catch (_) { back.focus(); }
    }
  }, 200);
}

/* 打开小窗时锁住背后的页面。
 交给 common.js 的计数锁：它会把滚动条占的宽度补成 padding-right，
   否则滚动条一消失页面横向撑开 15px、背后内容跟着跳一下。
 用具名函数而不是直接改 `overflow`，还为了和「详情小窗上面再开一层确认框」
   这种嵌套对上账 —— 谁先关都在计数里。
 @param {boolean} on
*/
function lockScroll(on) {
  if (on) lockPageScroll();
  else unlockPageScroll();
}

/* Esc 关、Tab 圈在窗内 */
document.addEventListener("keydown", (e) => {
  const mask = el("dlg");
  if (!mask || mask.hidden) return;
  if (e.key === "Escape") { e.preventDefault(); closeDialog(); return; }
  if (e.key !== "Tab") return;
  const nodes = Array.from(mask.querySelectorAll(DLG_FOCUS))
    .filter((n) => /** @type {HTMLElement} */ (n).offsetParent !== null);
  if (!nodes.length) return;
  const first = nodes[0];
  const last = nodes[nodes.length - 1];
  if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
  else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
});

el("dlg-x").addEventListener("click", closeDialog);
el("dlg").addEventListener("click", (e) => {
  if (/** @type {HTMLElement} */ (e.target).id === "dlg") closeDialog();
});

/* ============================================================
   身份卡 / 页面状态
   ============================================================ */

/** 把用户信息画到身份卡和「昵称」那一行上。 */
function paintIdentity() {
  const u = me || {};
  const name = u.nickname || u.username || "—";
  const isAdmin = !!u.is_admin;

  const avatar = el("acc-avatar");
  if (avatar) avatar.textContent = initialOf(u);
  const nameEl = el("acc-name");
  if (nameEl) nameEl.textContent = name;
  const userEl = el("acc-username");
  if (userEl) userEl.textContent = u.username ? "@" + u.username : "—";
  const nickValue = el("acc-nick-value");
  if (nickValue) nickValue.textContent = name;

  /* 邮箱：没填时那一行写「未填写」并且**弱化**颜色 —— 一眼能看出这个账号
     忘记密码时用不了验证码找回（产品口径，见 account.html 的说明）。 */
  const emailValue = el("acc-email-value");
  if (emailValue) {
    const mail = (u.email || "").trim();
    emailValue.textContent = mail || "未填写";
    emailValue.classList.toggle("is-empty", !mail);
  }

  /* 管理员：用户名后面挂一个「管理员」小标，身份行就不再重复写一遍。
     普通用户反过来 —— 没有标，身份行写「普通用户」。 */
  const tag = el("acc-admin-tag");
  if (tag) tag.hidden = !isAdmin;
  const role = el("acc-role");
  if (role) role.hidden = isAdmin;
  const sep = el("acc-sep");
  if (sep) sep.hidden = isAdmin;

  /* 个人页只留「账号相关」的东西：
       · 意见反馈（管理员是**收**反馈的那一方）—— 整行收起来；
       · 危险区（管理员不能注销）—— 换成「退出登录」；
       · 视角切换 —— 跟着当前视角反过来写（见 paintView）。
     这只是**显示开关**，权限在后端：改 localStorage 让按钮出现，接口照样 403。
*/
  const fbCard = el("card-feedback");
  if (fbCard) fbCard.hidden = isAdmin;

  // 管理员账号**不能注销**（后端 403，见 delete_account）：
  // 与其让人输一遍密码再被拒，不如直接收起这一行、把原因写在原处。
  // 用 style.display 而不是 hidden —— .btn 是 inline-flex，会盖掉 [hidden] 的 display:none。
  const delBtn = /** @type {HTMLElement|null} */ (el("btn-delete"));
  if (delBtn) delBtn.style.display = isAdmin ? "none" : "";
  const outRow = el("row-logout");
  if (outRow) outRow.hidden = !isAdmin;
  const dangerNote = el("danger-note");
  if (dangerNote) dangerNote.hidden = isAdmin;
  const adminNote = el("danger-admin-note");
  if (adminNote) adminNote.hidden = !isAdmin;
  /* 管理员没有"危险区"：那一组只剩「退出登录」。
     标题改字，同时把红边和红标题去掉 —— 退出登录不是危险操作，
     留着那圈红会让人以为点一下会删东西。 */
  const dangerGroup = el("acc-g-danger");
  if (dangerGroup) dangerGroup.textContent = isAdmin ? "退出" : "危险区";
  const dangerSec = el("acc-danger-group");
  if (dangerSec) dangerSec.classList.toggle("acc-group-danger", !isAdmin);
  const dangerCard = el("acc-danger-card");
  if (dangerCard) dangerCard.classList.toggle("danger-zone", !isAdmin);

  const sub = el("acc-sub");
  if (sub) {
    sub.textContent = isAdmin
      ? "账号、偏好与退出，都在这页。"
      : "账号、偏好与数据。点开一行就能改。";
  }

  const viewCard = el("card-view");
  if (viewCard) viewCard.hidden = !isAdmin;
  if (isAdmin) paintView();
}

/* 管理员：退出登录（危险区里那一行） */
const outRow = el("row-logout");
if (outRow) {
  outRow.addEventListener("click", () => {
    clearToken();
    location.href = "login.html";
  });
}

/* ============================================================
   改昵称（小窗）
   ============================================================ */

function openNick() {
  const cur = (me && (me.nickname || "")) || "";
  const d = openDialog({
    title: "修改昵称",
    desc: "昵称是别人看到的名字。2–32 个字符，不能和其他人的用户名或昵称重复。",
    body: `
      <div class="dlg-field">
        <label class="dlg-label" for="acc-nickname">新昵称</label>
        <input class="dlg-input" id="acc-nickname" maxlength="32" autocomplete="nickname"
               spellcheck="false" value="${escapeHtml(cur)}" placeholder="2-32 个字符" />
        <p class="dlg-err" role="alert"></p>
      </div>`,
    actions: [
      { label: "取消", kind: "ghost" },
      { label: "保存", id: "btn-save-nick", onClick: save },
    ],
  });

  const input = /** @type {HTMLInputElement} */ (d.body.querySelector("#acc-nickname"));
  input.focus();
  input.select();
  input.addEventListener("input", () => d.error(""));
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); save(); }
  });

  /** @param {any} _api @param {HTMLButtonElement} btn */
  async function save(_api, btn) {
    const v = input.value.trim();
    if (v.length < 2) { d.error("昵称至少 2 个字符", "acc-nickname"); input.focus(); return; }
    if (v === cur) { d.close(); toast("昵称没有变化", "info"); return; }

    d.busy(btn, true, "保存中…");
    try {
      const r = await api("/auth/profile", { method: "PATCH", body: { nickname: v } });
      // 同步本地用户信息 + 顶栏显示名，否则改动看起来没生效
      me = Object.assign({}, me, { nickname: r.nickname });
      setUser(me);
      paintIdentity();
      renderTopbar("account");
      hydrateIcons();
      d.close();
      toast("昵称已更新", "ok");
    } catch (e) {
      d.busy(btn, false);
      d.error(/** @type {Error} */ (e).message || "保存失败，请稍后再试");
    }
  }
}

el("row-nick").addEventListener("click", openNick);

/* ============================================================
   填写邮箱（小窗）
   ------------------------------------------------------------
   找回密码靠它收验证码（登录页「忘记密码」）。
   不填也能正常用系统，只是忘记密码时没有这条路 —— 所以这是可选项，
     文案里不许写成「必须填写」，也不弹任何提醒逼人填。
   ============================================================
*/

function openEmail() {
  const cur = (me && me.email) || "";
  const d = openDialog({
    title: cur ? "修改邮箱" : "填写邮箱",
    desc: "忘记密码时，验证码会发到这个邮箱。请填一个你能收到信的地址 —— 不填的话，密码忘了就找不回来。它不会用来发别的。为了确认是本人，改这个地址要输一次当前密码。",
    body: `
      <div class="dlg-field">
        <label class="dlg-label" for="acc-email">邮箱</label>
        <input class="dlg-input" id="acc-email" type="email" maxlength="128"
               autocomplete="email" inputmode="email" spellcheck="false"
               value="${escapeHtml(cur)}" placeholder="name@example.com" />
        <p class="dlg-err" role="alert"></p>
      </div>`
      + pwField("acc-email-pwd", "当前密码", "确认是本人操作", "current-password"),
    actions: [
      { label: "取消", kind: "ghost" },
      { label: "保存", id: "btn-save-email", onClick: save },
    ],
  });

  const input = /** @type {HTMLInputElement} */ (d.body.querySelector("#acc-email"));
  const pwd = /** @type {HTMLInputElement} */ (d.body.querySelector("#acc-email-pwd"));
  input.focus();
  if (input.value) input.select();
  input.addEventListener("input", () => d.error(""));
  pwd.addEventListener("input", () => d.error(""));

  /* 眼睛：同一个按钮切 type（与改密码那套同口径，读屏要能知道现在是明文还是密文） */
  d.body.querySelectorAll("[data-eye]").forEach((b) => {
    b.addEventListener("click", () => {
      const target = /** @type {HTMLInputElement} */ (
        d.body.querySelector("#" + (/** @type {HTMLElement} */ (b).getAttribute("data-eye") || "")));
      if (!target) return;
      const show = target.type === "password";
      target.type = show ? "text" : "password";
      /** @type {HTMLElement} */ (b).setAttribute("aria-pressed", show ? "true" : "false");
      /** @type {HTMLElement} */ (b).setAttribute("aria-label", show ? "隐藏密码" : "显示密码");
      target.focus();
    });
  });

  [input, pwd].forEach((el0) => {
    el0.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); save(null, /** @type {any} */ (d.foot.querySelector("#btn-save-email"))); }
    });
  });

  /** @param {any} _api @param {HTMLButtonElement} btn */
  async function save(_api, btn) {
    const v = input.value.trim();
    if (!/^[^\s@]+@[^\s@]+\.[A-Za-z]{2,}$/.test(v)) {
      d.error("邮箱格式不对，检查一下 @ 前后有没有漏写", "acc-email");
      input.focus();
      return;
    }
    if (v.toLowerCase() === String(cur).toLowerCase()) { d.close(); toast("邮箱没有变化", "info"); return; }
    if (!pwd.value) { d.error("请输入当前密码", "acc-email-pwd"); pwd.focus(); return; }

    d.busy(btn, true, "保存中…");
    try {
      const r = await api("/auth/email", { method: "POST", body: { email: v, password: pwd.value } });
      me = Object.assign({}, me, { email: r.email });
      setUser(me);              // 顶栏/其它页读的是这份缓存，必须同步
      paintIdentity();
      d.close();
      toast("邮箱已保存", "ok");
    } catch (e) {
      d.busy(btn, false);
      const msg = /** @type {Error} */ (e).message || "保存失败，请稍后再试";
      // 密码错就标在密码栏，不要让人回头找是哪一栏
      if (/密码/.test(msg)) {
        d.error(msg, "acc-email-pwd");
        pwd.focus();
        pwd.select();
      } else {
        d.error(msg);
      }
    }
  }
}

el("row-email").addEventListener("click", openEmail);

/* ============================================================
   改密码（小窗）
   ------------------------------------------------------------
   三个框一列排：并排两列在 460px 的窗里只剩 200px，
   密码点被遮住一半，反而更难看。
   ============================================================ */

/**
 * 一个带「显示密码」眼睛的输入框。
 * @param {string} id @param {string} label @param {string} ph @param {string} ac
 */
function pwField(id, label, ph, ac) {
  return `
    <div class="dlg-field">
      <label class="dlg-label" for="${id}">${label}</label>
      <div class="dlg-pw">
        <input class="dlg-input" id="${id}" type="password" maxlength="64"
               autocomplete="${ac}" placeholder="${ph}" />
        <button class="dlg-eye" type="button" data-eye="${id}"
                aria-label="显示密码" aria-pressed="false">
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor"
               stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"
               aria-hidden="true">
            <path d="M2 12s3.6-6.5 10-6.5S22 12 22 12s-3.6 6.5-10 6.5S2 12 2 12Z" />
            <circle cx="12" cy="12" r="2.8" />
          </svg>
        </button>
      </div>
      <p class="dlg-err" role="alert"></p>
    </div>`;
}

function openPassword() {
  const d = openDialog({
    title: "修改密码",
    desc: "改完这次登录仍然有效，下次登录请用新密码。",
    body:
      pwField("acc-old-pwd", "原密码", "请输入当前密码", "current-password")
      + pwField("acc-new-pwd", "新密码", "至少 6 位", "new-password")
      + pwField("acc-new-pwd2", "确认新密码", "再输入一遍", "new-password")
      + '<p class="pw-hint" id="acc-pwd-hint"></p>',
    actions: [
      { label: "取消", kind: "ghost" },
      { label: "修改密码", id: "btn-save-pwd", onClick: save },
    ],
  });

  const oldPwd = /** @type {HTMLInputElement} */ (d.body.querySelector("#acc-old-pwd"));
  const newPwd = /** @type {HTMLInputElement} */ (d.body.querySelector("#acc-new-pwd"));
  const newPwd2 = /** @type {HTMLInputElement} */ (d.body.querySelector("#acc-new-pwd2"));
  const hint = /** @type {HTMLElement} */ (d.body.querySelector("#acc-pwd-hint"));

  /* 眼睛：同一个按钮切 type。aria-pressed 一起变 —— 读屏用户也要知道现在是明文还是密文。 */
  d.body.querySelectorAll("[data-eye]").forEach((b) => {
    b.addEventListener("click", () => {
      const input = /** @type {HTMLInputElement} */ (el(/** @type {HTMLElement} */ (b).getAttribute("data-eye") || ""));
      if (!input) return;
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      /** @type {HTMLElement} */ (b).setAttribute("aria-pressed", show ? "true" : "false");
      /** @type {HTMLElement} */ (b).setAttribute("aria-label", show ? "隐藏密码" : "显示密码");
      input.focus();
    });
  });

  /** 两次是否一致 —— 边打边给，别等按了按钮才说。 */
  function checkMatch() {
    if (!newPwd2.value) { hint.textContent = ""; hint.className = "pw-hint"; return true; }
    const ok = newPwd.value === newPwd2.value;
    hint.textContent = ok ? "两次输入一致" : "两次输入的密码不一致";
    hint.className = "pw-hint " + (ok ? "ok" : "bad");
    return ok;
  }
  newPwd.addEventListener("input", () => { d.error(""); checkMatch(); });
  newPwd2.addEventListener("input", () => { d.error(""); checkMatch(); });
  oldPwd.addEventListener("input", () => d.error(""));
  [oldPwd, newPwd, newPwd2].forEach((input) => {
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); save(null, /** @type {any} */ (d.foot.querySelector("#btn-save-pwd"))); }
    });
  });

  /** @param {any} _api @param {HTMLButtonElement} btn */
  async function save(_api, btn) {
    if (!oldPwd.value) { d.error("请输入原密码", "acc-old-pwd"); oldPwd.focus(); return; }
    if (newPwd.value.length < 6) { d.error("新密码至少 6 位", "acc-new-pwd"); newPwd.focus(); return; }
    if (newPwd.value !== newPwd2.value) {
      d.error("两次输入的新密码不一致", "acc-new-pwd2"); newPwd2.focus(); return;
    }
    if (newPwd.value === oldPwd.value) {
      d.error("新密码不能和原密码相同", "acc-new-pwd"); newPwd.focus(); return;
    }

    d.busy(btn, true, "修改中…");
    try {
      const r = await api("/auth/password", {
        method: "POST",
        body: { old_password: oldPwd.value, new_password: newPwd.value },
      });
      // 改密码会让**所有旧 token 失效**（别的设备上的也算）。后端把当前这台
      //   的新 token 一起发回来，必须换掉本地那枚，否则下一个请求就被踢下线。
      if (r && r.access_token) setToken(r.access_token);
      d.close();
      toast("密码已修改，其他设备需要重新登录", "ok");
    } catch (e) {
      d.busy(btn, false);
      // 后端说"原密码不正确"就标在原密码那一栏，不要让人回头一个个试
      const msg = /** @type {Error} */ (e).message || "修改失败，请稍后再试";
      d.error(msg, /原密码/.test(msg) ? "acc-old-pwd" : "");
    }
  }
}

el("row-pwd").addEventListener("click", openPassword);

/* ============================================================
   语音对话方式（小窗）
   ------------------------------------------------------------
   存在本机：同一台电脑换账号互不影响，换台设备各自决定。
   键名改了要同步 js/y-chat.js（地图页读的是同一个键）。
   ============================================================
*/
const VOICE_MODE_KEY = "yVoiceMode";

/** @returns {"tap"|"hold"} */
function readVoiceMode() {
  try { return localStorage.getItem(VOICE_MODE_KEY) === "hold" ? "hold" : "tap"; }
  catch { return "tap"; }
}

function paintVoiceRow() {
  const value = el("acc-voice-value");
  if (value) value.textContent = readVoiceMode() === "hold" ? "按住说话" : "点一下说话";
}

function openVoice() {
  /* 小Y 关着的时候仍然可以选说话方式（下次打开就按这个来），但得先说清楚
     现在选了也看不见人 —— 否则用户会以为这个设置没生效。 */
  const fabOff = !readFabOn();
  const d = openDialog({
    title: "小Y的说话方式",
    desc: "地图页那个小Y，说话时用哪种方式。"
      + (fabOff ? "小Y 现在是关着的 —— 上面那个开关打开它才会出现。" : ""),
    body: `
      <div class="dlg-opts" role="radiogroup" aria-label="说话方式">
        <label class="dlg-opt" for="voice-mode-tap">
          <input type="radio" id="voice-mode-tap" name="voice-mode" value="tap" />
          <span class="dlg-opt-main"><b>点一下说话</b><span>说完自己发出去，适合连着问几句。</span></span>
          <span class="dlg-opt-mark" aria-hidden="true"></span>
        </label>
        <label class="dlg-opt" for="voice-mode-hold">
          <input type="radio" id="voice-mode-hold" name="voice-mode" value="hold" />
          <span class="dlg-opt-main"><b>按住说话</b><span>按住话筒说，松开才发，适合一口气说长句。</span></span>
          <span class="dlg-opt-mark" aria-hidden="true"></span>
        </label>
      </div>`,
  });

  const opts = Array.from(d.body.querySelectorAll('input[name="voice-mode"]'));
  const cur = readVoiceMode();

  /** @param {"tap"|"hold"} v */
  function paint(v) {
    opts.forEach((o) => {
      const on = /** @type {HTMLInputElement} */ (o).value === v;
      /** @type {HTMLInputElement} */ (o).checked = on;
      const lab = /** @type {HTMLElement} */ (o).closest(".dlg-opt");
      if (lab) lab.classList.toggle("is-on", on);
    });
  }
  paint(cur);

  opts.forEach((o) => o.addEventListener("change", () => {
    if (!/** @type {HTMLInputElement} */ (o).checked) return;
    const v = /** @type {HTMLInputElement} */ (o).value === "hold" ? "hold" : "tap";
    try { localStorage.setItem(VOICE_MODE_KEY, v); } catch { /* 隐私模式：这次生效，刷新后回默认 */ }
    paint(v);
    paintVoiceRow();
    /* 单选就是答案，不用再点一次「完成」—— 系统设置里都是选完就收。
       留 160ms 让勾选先被看见（否则手指还没离开，窗就没了，像点空了）。
*/
    const picked = v === "hold" ? "按住说话" : "点一下说话";
    announce("说话方式已改为" + picked);
    window.setTimeout(d.close, 160);
  }));
}

el("row-voice").addEventListener("click", openVoice);

/* ============================================================
   小Y语音助手：显不显示（开关）
   ------------------------------------------------------------
   这个开关管的是**看不看得见**（那颗球整个不出现），
     不是"念不念出来"—— 念不念由地图页里说「别念了 / 念给我听」控制。
   名字统一叫「小Y语音助手」，不再写
     「地图页的小Y助手」—— 用户在外面认的是这个叫法。
   键 yFabOn 和地图页顶部那个同款滑块是**同一个**：
     两处都能改，改完刷新地图页就生效（那边在 initFabVisible 里读）。
   键名改了要同步 y-chat.js。
   ============================================================
*/
const FAB_KEY = "yFabOn";

/** @returns {boolean} 小Y 现在显不显示（读不到就当显示） */
function readFabOn() {
  try { return localStorage.getItem(FAB_KEY) !== "0"; } catch { return true; }
}

function bindFabSwitch() {
  const box = /** @type {HTMLInputElement|null} */ (el("toggle-y-fab-acc"));
  if (!box) return;

  box.checked = readFabOn();

  const hint = el("y-fab-hint");
  if (hint) hint.hidden = box.checked;

  box.addEventListener("change", () => {
    const v = box.checked;
    try { localStorage.setItem(FAB_KEY, v ? "1" : "0"); } catch { /* 隐私模式：这次生效 */ }
    if (hint) hint.hidden = v;
    /* 开关本身只有颜色变化，读屏用户听不出"关掉之后会怎样" —— 用一句话说清结果。
       （整页重绘的列表不挂 aria-live，这里用 announce 单条播报。） */
    announce(v ? "小Y语音助手已显示，地图页右下角会出现"
      : "小Y语音助手已隐藏，地图页右下角不再出现");
  });
}

/* 连续对话：答完自动开麦。
   键 yAutoListen 和地图页（js/y-chat.js）是同一个；那边读的是初次加载时的值，
     所以这里改完要说清「下次进地图页生效」，免得人以为没写进去。 */
const AUTO_LISTEN_KEY = "yAutoListen";

function bindAutoListenSwitch() {
  const box = /** @type {HTMLInputElement|null} */ (el("toggle-auto-listen-acc"));
  if (!box) return;

  try { box.checked = localStorage.getItem(AUTO_LISTEN_KEY) !== "0"; } catch { box.checked = true; }

  const hint = el("auto-listen-hint");
  if (hint) hint.hidden = box.checked;

  box.addEventListener("change", () => {
    const v = box.checked;
    try { localStorage.setItem(AUTO_LISTEN_KEY, v ? "1" : "0"); } catch { /* 隐私模式：这次生效 */ }
    if (hint) hint.hidden = v;
    announce(v ? "连续对话已打开，答完小Y会接着听"
      : "连续对话已关闭，每句都要点一下话筒");
  });
}

/* ============================================================
   首页「今天」卡片开关
   ------------------------------------------------------------
   存在 localStorage：这是**本机显示偏好**，不是账号数据。
   键里带账号标识，是为了同一台电脑上换账号时互不影响 ——
   没有它的话，A 关掉卡片后 B 登录进来也看不到（而 B 可能就想看）。
   真正"不显示"发生在首页：index.html 头部那段内联脚本读同一个键，
      给 <html> 加 .no-today-deck。这里只负责把开关状态写对。
   ============================================================
*/
const TODAY_OFF_KEY = "home-today-off";

function todayOffKey() {
  const u = me || getUser();
  const who = (u && (u.id || u.username)) || "guest";
  return `${TODAY_OFF_KEY}:${who}`;
}

function isTodayDeckOff() {
  try { return localStorage.getItem(todayOffKey()) === "1"; } catch { return false; }
}

/** 把「现在关着没有」画到开关上。 */
function paintTodaySwitch() {
  const box = /** @type {HTMLInputElement|null} */ (el("toggle-today-deck"));
  if (!box) return;
  box.checked = !isTodayDeckOff();
  const hint = el("today-hint");
  if (hint) hint.hidden = box.checked;
}

function bindTodaySwitch() {
  const box = /** @type {HTMLInputElement|null} */ (el("toggle-today-deck"));
  if (!box) return;
  box.addEventListener("change", () => {
    const on = box.checked;
    try {
      if (on) localStorage.removeItem(todayOffKey());
      else localStorage.setItem(todayOffKey(), "1");
    } catch { /* 隐私模式：这次生效，刷新后回到默认（默认是显示） */ }
    const hint = el("today-hint");
    if (hint) hint.hidden = on;
    announce(on ? "首页「今天」卡片已显示" : "首页「今天」卡片已关闭，首页从功能卡开始");
  });
}

/* ---- 食堂档口的版式（列表 / 卡片）----------------------------------------
   键和食堂页右上角那个分段控件**是同一个**（canteenView）：
   在这里改完，进食堂页就是新样子；在食堂页改完，回到这里也显示对。
   食堂页每次加载都会读一次，所以这边只管写、不用通知它。 */
const CANTEEN_VIEW_KEY = "canteenView";

function readCanteenView() {
  try { return localStorage.getItem(CANTEEN_VIEW_KEY) === "wall" ? "wall" : "row"; }
  catch { return "row"; }
}

function paintCanteenViewSwitch() {
  const box = el("canteen-view-switch");
  if (!box) return;
  const cur = readCanteenView();
  box.querySelectorAll("[data-view]").forEach((b) => {
    const on = b.getAttribute("data-view") === cur;
    b.classList.toggle("is-on", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
}

function bindCanteenViewSwitch() {
  const box = el("canteen-view-switch");
  if (!box) return;
  box.addEventListener("click", (e) => {
    const btn = /** @type {HTMLElement|null} */ (e.target instanceof Element
      ? e.target.closest("[data-view]") : null);
    if (!btn) return;
    const v = btn.getAttribute("data-view") === "wall" ? "wall" : "row";
    try { localStorage.setItem(CANTEEN_VIEW_KEY, v); } catch { /* 隐私模式：这次生效 */ }
    paintCanteenViewSwitch();
    announce(v === "wall" ? "食堂档口改为卡片版式" : "食堂档口改为列表版式");
  });
  paintCanteenViewSwitch();
}

/* ---- 待办页的「本周回顾」开关 ---------------------------------------------
   默认开。关掉只影响待办页的回顾卡与那颗按钮，不影响待办本身，
   也不清任何数据 —— 下周想看了再打开，数字还是按库算的。 */
const RECAP_KEY = "todoRecapOn";

function isRecapOff() {
  try { return localStorage.getItem(RECAP_KEY) === "0"; } catch { return false; }
}

function paintRecapSwitch() {
  const box = /** @type {HTMLInputElement|null} */ (el("toggle-recap"));
  if (!box) return;
  box.checked = !isRecapOff();
  const hint = el("recap-hint");
  if (hint) hint.hidden = box.checked;
}

function bindRecapSwitch() {
  const box = /** @type {HTMLInputElement|null} */ (el("toggle-recap"));
  if (!box) return;
  box.addEventListener("change", () => {
    const on = box.checked;
    try { localStorage.setItem(RECAP_KEY, on ? "1" : "0"); } catch { /* 隐私模式：这次生效 */ }
    const hint = el("recap-hint");
    if (hint) hint.hidden = on;
    announce(on ? "待办周回顾已开启" : "待办周回顾已关闭，待办页不再出现回顾卡");
  });
}

/* ============================================================
   注销账号（两步确认，然后交给结果页）
   ============================================================ */
function openDelete() {
  const name = (me && (me.nickname || me.username)) || "当前账号";

  const d = openDialog({
    title: "注销账号",
    descHtml: `即将注销 <b>${escapeHtml(name)}</b>。时间表、待办、情绪记录与测评、`
      + `规划对话、失物招领、意见反馈会一并删除，<b>无法恢复</b>。`,
    body: pwField("del-pwd", "请输入密码确认", "输入当前密码", "current-password"),
    actions: [
      { label: "取消", kind: "ghost" },
      { label: "确认注销", kind: "danger", id: "del-ok", onClick: next },
    ],
  });

  const pwd = /** @type {HTMLInputElement} */ (d.body.querySelector("#del-pwd"));
  pwd.addEventListener("input", () => d.error(""));

  /** 第一步：校验密码非空；通过后**不立刻删**，而是换成第二次确认。 */
  function next() {
    if (!pwd.value) { d.error("请输入密码", "del-pwd"); pwd.focus(); return; }
    // 注销前再提示一遍，确定才注销；不引入需要手动输入用户名的步骤。
    confirmFinal(pwd.value);
  }
}

/** @param {string} pwd */
function confirmFinal(pwd) {
  const name = (me && (me.nickname || me.username)) || "当前账号";
  const d = openDialog({
    title: "确定要注销吗？",
    descHtml: `账号 <b>${escapeHtml(name)}</b> 与它的全部数据（课表、待办、情绪、规划、`
      + `失物、反馈）将被永久删除，<b>此操作无法恢复</b>。`,
    body: '<p class="dlg-lead">真的要注销吗？</p>',
    actions: [
      { label: "再想想", kind: "ghost" },
      { label: "确定注销", kind: "danger", id: "del-ok2", onClick: purge },
    ],
  });

  /** @param {any} _api @param {HTMLButtonElement} btn */
  async function purge(_api, btn) {
    d.busy(btn, true, "注销中…");
    // 先关确认窗、立刻露出结果页（清理中）：删除要一两秒，
    // 不能让用户对着一个不动的弹窗等，也不知道到底在删什么。
    closeDialog();
    const job = showAccountPurge();
    try {
      /* soft401：删成功之后这条 token 就作废了，万一响应在路上丢了、用户又点了
         一次，第二次会拿到 401。默认的 401 处理会当场跳登录页，把「已注销」
         的结果页冲掉 —— 而那种情况恰恰是「上一次其实删成功了」。 */
      const report = await api("/auth/account",
        /** @type {any} */ ({ method: "DELETE", body: { password: pwd }, soft401: true }));
      // clearToken 会把本机缓存的对话 / 时间表 / 离线队列一并清掉（见 common.js）
      clearToken();
      job.finish(report);
    } catch (e) {
      const err = /** @type {any} */ (e);
      if (err && err.status === 401 && err.reason === "deleted") {
        clearToken();
        job.finish({ deleted: {}, vectors: 0, already: true });
        return;
      }
      job.fail(/** @type {Error} */ (e).message || "");
    }
  }
}

el("btn-delete").addEventListener("click", openDelete);

/* ============================================================
   视角切换（管理员）
   ------------------------------------------------------------
   「当前在哪个视角」由 common.js 在每页加载时写进 localStorage.adminView
   （admin-home.html / admin-data.html / admin-feedback.html / admin-lostfound.html
   记 admin，其它页面记 user）。
   不这么记的话，个人页没法知道自己是从哪边点进来的 —— URL 上看不出来。
   ============================================================ */
function paintView() {
  const inAdmin = (localStorage.getItem("adminView") || "admin") === "admin";
  const title = el("card-view-title");
  const value = el("card-view-label");
  const link = /** @type {HTMLAnchorElement|null} */ (el("card-view"));
  if (!title || !value || !link) return;

  if (inAdmin) {
    title.textContent = "用户视图";
    value.textContent = "进入用户视图";
    link.href = "index.html?view=user";
  } else {
    title.textContent = "管理员视图";
    value.textContent = "进入管理员视图";
    link.href = "admin-home.html";
  }
}

/* ============================================================
   首次引导重播
   ------------------------------------------------------------
   引导本身的"看过"标记是每个账号一次的，重看**不会**影响那个标记 ——
   点一次就立刻放一遍，看完关掉即可，不用再改任何状态。

   重播回首页放：四步导览里的功能卡（学业规划 / 情绪陪伴 / 地图）
   只长在首页上，站在「我的」页直接 `showGuide()` 时三步都指不到，
   会整体退化成指顶栏，看起来像「引导只围着这一页转」。
   管理员回他的主页，`guideSteps` 会按 admin-home 那套走。
   ============================================================ */
const replay = el("btn-replay-guide");
if (replay) replay.addEventListener("click", () => {
  const u = (typeof getUser === "function" ? getUser() : null) || me || {};
  location.href = (u.is_admin ? "admin-home.html" : "index.html") + "?guide=1";
});

/* ============================================================
   初始化
   ============================================================ */
async function init() {
  if (me) paintIdentity();
  paintTodaySwitch();
  paintVoiceRow();
  bindFabSwitch();
  bindAutoListenSwitch();
  bindTodaySwitch();
  bindRecapSwitch();
  paintRecapSwitch();
  bindCanteenViewSwitch();
  try {
    const fresh = await api("/auth/me");
    me = fresh;
    setUser(fresh);
    paintIdentity();
    paintTodaySwitch();   // 键里带账号 id，必须等用户确定之后再画一次
  } catch {
    /* 网络异常就用本地缓存，不打断页面 */
  }
}

init();

/* ============================================================
   注销：先「正在清理」，再逐条打勾
   ------------------------------------------------------------
   注销不可逆，用户必须看得见「删了什么、删了多少」。所以分两段：
     ① 点确认后**立刻**出现结果页（不等接口回来），列出要清理的类别，条数先写「…」；
     ② 服务端返回报告后**逐条**变成 ✓ 并写真实条数（0 条写「无数据」），
        全部打完之后才开始 3 -> 2 -> 1 倒计时。
   报告来自 DELETE /auth/account 的 { deleted: {表名: 行数}, vectors: 条数 }。
   @returns {{finish:(report:any)=>void, fail:(msg:string)=>void}}
   ============================================================ */
function showAccountPurge() {
  const mask = document.createElement("div");
  mask.className = "acc-done is-busy";
  mask.setAttribute("role", "alertdialog");
  mask.setAttribute("aria-modal", "true");
  mask.setAttribute("aria-busy", "true");
  mask.setAttribute("aria-labelledby", "acc-done-title");
  mask.innerHTML = `
    <div class="acc-done-card">
      <div class="acc-done-ico" aria-hidden="true"><span class="acc-spin"></span></div>
      <h2 id="acc-done-title">正在清理账号数据…</h2>
      <p class="acc-done-sub">正在删除服务器上属于这个账号的全部数据，请不要关闭页面。</p>
      <p class="acc-done-elapsed" id="acc-done-elapsed" aria-live="polite">已用时 0 秒…</p>
      <ul class="acc-done-list" id="acc-done-list">
        <li class="is-pending"><span class="acc-done-mark" aria-hidden="true"></span><span class="acc-done-label">时间表与课程</span><span class="acc-done-num">…</span></li>
        <li class="is-pending"><span class="acc-done-mark" aria-hidden="true"></span><span class="acc-done-label">情绪陪伴与情绪测评</span><span class="acc-done-num">…</span></li>
        <li class="is-pending"><span class="acc-done-mark" aria-hidden="true"></span><span class="acc-done-label">意见反馈与回复</span><span class="acc-done-num">…</span></li>
        <li class="is-pending"><span class="acc-done-mark" aria-hidden="true"></span><span class="acc-done-label">AI 记忆（向量库里的片段）</span><span class="acc-done-num">…</span></li>
      </ul>
      <p class="acc-done-note">本机缓存的对话、时间表、断网时排的待办改动也会一并清空 —— 换个人在这台电脑登录不会看到。服务端只保留一份不含正文的删除清单，30 天后自动清理。</p>
      <a class="btn block" href="login.html" id="acc-done-back" hidden>返回登录页</a>
      <p class="acc-done-auto" id="acc-done-auto" hidden></p>
    </div>`;
  document.body.append(mask);

  const titleEl = /** @type {HTMLElement} */ (mask.querySelector("#acc-done-title"));
  const subEl = /** @type {HTMLElement} */ (mask.querySelector(".acc-done-sub"));
  const icoEl = /** @type {HTMLElement} */ (mask.querySelector(".acc-done-ico"));
  const listEl = /** @type {HTMLElement} */ (mask.querySelector("#acc-done-list"));
  const backEl = /** @type {HTMLAnchorElement} */ (mask.querySelector("#acc-done-back"));
  const autoEl = /** @type {HTMLElement} */ (mask.querySelector("#acc-done-auto"));
  const elapsedEl = /** @type {HTMLElement} */ (mask.querySelector("#acc-done-elapsed"));

  /* 「正在清理」可能持续几秒（向量库要删两次：删除 + 校验），页面必须
     看得出还在动。除了转圈，再给一个每秒 +1 的已用时长 —— 静止的数字不会骗人。 */
  let elapsed = 0;
  const elapsedTimer = setInterval(() => {
    elapsed += 1;
    if (elapsedEl) elapsedEl.textContent = `已用时 ${elapsed} 秒…`;
  }, 1000);

  /**
   * 报告 -> 要展示的类别。
   * 表名来自后端（按 ORM 自动发现），这里只负责翻译成人话；
   * 本树没有的表（比如竞赛包没有 todos / moods / plan_chats）不会出现在报告里，
   * 对应类别自然不显示 —— 不写死一份「应该有」的清单。
   * 报告里出现、但这里没列到的表统一落到「其他账号数据」——
   * 以后新增一张带 user_id 的表，用户也不会「什么都没看到就被删了」。
   * @param {any} report
   * @returns {{label:string,n:number,unit?:string,note?:string}[]}
   */
  function rowsOf(report) {
    const d = (report && report.deleted) || {};
    /** @type {{label:string, tables?:string[], vectors?:boolean}[]} */
    const defs = [
      { label: "时间表与课程", tables: ["courses"] },
      { label: "待办", tables: ["todos"] },
      { label: "心情打卡", tables: ["moods"] },
      // 文字记录是另一张表（mood_notes）：注销时也要逐条报告，不能悄悄删
      { label: "心情记录", tables: ["mood_notes"] },
      { label: "学业规划对话", tables: ["plan_chats"] },
      { label: "情绪陪伴与情绪测评", tables: ["chat_sessions", "assessments"] },
      { label: "意见反馈与回复", tables: ["feedback"] },
      // 发过的启事、申请过的认领：正文里有联系方式，是最该让用户看到被删的一类
      { label: "失物招领与认领", tables: ["lost_items", "lost_claims"] },
      // 找回密码时留档的邮箱地址也在这张表里，同样是个人信息
      { label: "邮箱验证码与绑定邮箱", tables: ["email_codes"] },
      { label: "AI 记忆（向量库里的片段）", vectors: true },
    ];

    const known = new Set();
    defs.forEach((x) => (x.tables || []).forEach((t) => known.add(t)));

    const rows = defs
      .filter((x) => x.vectors || (x.tables || []).some((t) => Object.prototype.hasOwnProperty.call(d, t)))
      .map((x) => ({
        label: x.label,
        n: x.vectors
          ? Number((report && report.vectors) || 0)
          : (x.tables || []).reduce((sum, t) => sum + Number(d[t] || 0), 0),
      }));

    const rest = Object.keys(d).filter((t) => !known.has(t))
      .reduce((sum, t) => sum + Number(d[t] || 0), 0);
    if (rest > 0) rows.push({ label: "其他账号数据", n: rest });

    // 图片是文件，不在「表」里，条数也不算行；单独一行，删失败要说出来
    const img = (report && report.images) || null;
    if (img && (Number(img.deleted) || Number(img.failed))) {
      const bad = Number(img.failed) || 0;
      rows.push({ label: "失物招领照片", n: (Number(img.deleted) || 0) + bad, unit: "张",
                  note: bad ? `${bad} 张没删掉` : "" });
    }
    return rows;
  }

  /** 逐条把「…」换成 ✓ + 真实条数（间隔 140ms，让每一条都看得见）。 */
  function reveal(rows, done) {
    listEl.innerHTML = "";
    rows.forEach((r, i) => {
      const li = document.createElement("li");
      li.className = "is-pending";
      li.innerHTML = `<span class="acc-done-mark" aria-hidden="true"></span>
        <span class="acc-done-label">${escapeHtml(r.label)}</span>
        <span class="acc-done-num">…</span>`;
      listEl.append(li);
      setTimeout(() => {
        li.classList.remove("is-pending");
        li.classList.add("is-done");
        const mark = /** @type {HTMLElement|null} */ (li.querySelector(".acc-done-mark"));
        const num = /** @type {HTMLElement|null} */ (li.querySelector(".acc-done-num"));
        if (mark) mark.textContent = "✓";
        if (num) {
          num.textContent = r.n > 0 ? `${r.n} ${r.unit || "条"}` : "无数据";
          if (r.note && r.n > 0) num.textContent += ` · ${r.note}`;
        }
      }, 140 * i + 80);
    });
    setTimeout(done, 140 * rows.length + 420);
  }

  /** 全部打完之后才给按钮与倒计时，避免「还没看完就被带走」。 */
  function startCountdown() {
    try {
      sessionStorage.setItem("login_msg", "账号已注销，该账号的数据已全部删除");
      sessionStorage.setItem("login_kind", "deleted");
    } catch { /* 隐私模式写不进去，登录页会退回默认文案 */ }

    backEl.hidden = false;
    backEl.focus();
    autoEl.hidden = false;
    autoEl.innerHTML =
      `<span class="acc-done-count" id="acc-done-count" aria-live="polite">3</span>
       <span>秒后自动返回登录页</span>
       <button type="button" class="acc-done-hold" id="acc-done-hold">先不返回</button>`;

    /* 倒计时必须真的在走：3 -> 2 -> 1，每秒减一；点「先不返回」就停表。
*/
    let left = 3;
    let timer = 0;
    const countEl = /** @type {HTMLElement|null} */ (autoEl.querySelector("#acc-done-count"));
    const holdBtn = /** @type {HTMLButtonElement|null} */ (autoEl.querySelector("#acc-done-hold"));

    function paintCount() {
      if (!countEl) return;
      countEl.textContent = String(left);
      countEl.classList.remove("is-tick");
      void countEl.offsetWidth;          // 强制重排，让放大动画每秒重播
      countEl.classList.add("is-tick");
    }

    timer = setInterval(() => {
      left -= 1;
      if (left <= 0) {                   // 0 秒 -> 真的走
        clearInterval(timer);
        timer = 0;
        location.href = "login.html";
        return;
      }
      paintCount();
    }, 1000);

    if (holdBtn) {
      holdBtn.addEventListener("click", () => {
        if (timer) { clearInterval(timer); timer = 0; }
        autoEl.innerHTML = "<span>已暂停自动返回，看完再点上面的按钮。</span>";
      });
    }
  }

  return {
    /** 服务端确认删干净了：逐条打勾，**全部打完**才切成「已注销」并开始倒计时。 */
    finish(report) {
      clearInterval(elapsedTimer);
      if (elapsedEl) elapsedEl.hidden = true;
      /* `already` = 上一次其实已经删成功、这次只是补一个结论（响应丢包后重试）。
         那一刻没有任何东西可打勾，直接给结果。 */
      const already = !!(report && report.already);
      const rows = already ? [] : rowsOf(report);
      if (!rows.length) listEl.hidden = true;

      const done = () => {
        mask.classList.remove("is-busy");
        mask.setAttribute("aria-busy", "false");
        icoEl.textContent = "✓";
        titleEl.textContent = "账号已注销";
        subEl.textContent = already
          ? "这个账号此前已注销，服务器上没有残留数据。"
          : "服务器上属于这个账号的数据已全部删除，无法恢复。";
        startCountdown();
      };
      if (!rows.length) { setTimeout(done, 240); return; }
      reveal(rows, done);
    },
    /** 没删成（密码错 / 503 清理未完成）：说清楚「账号还在」。 */
    fail(msg) {
      clearInterval(elapsedTimer);
      if (elapsedEl) elapsedEl.hidden = true;
      mask.classList.remove("is-busy");
      mask.classList.add("is-failed");
      mask.setAttribute("aria-busy", "false");
      icoEl.textContent = "!";
      titleEl.textContent = "注销未完成";
      subEl.textContent = msg || "账号还没有注销，请稍后重试。";
      listEl.hidden = true;
      backEl.textContent = "关闭";
      backEl.removeAttribute("href");
      backEl.onclick = (e) => { e.preventDefault(); mask.remove(); };
      backEl.hidden = false;
      backEl.focus();
    },
  };
}
