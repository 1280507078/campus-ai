// @ts-check
/* 账号设置页：改昵称 / 改密码 / 注销账号。 */

renderTopbar("account");
hydrateIcons();

/** 当前用户（从 /auth/me 拉最新的，避免 localStorage 里是旧昵称） */
let me = getUser();

function el(id) { return document.getElementById(id); }

/* 未登录直接踢回登录页 */
if (!getToken()) {
  location.href = "login.html";
}

/* ---------- 初始化：显示用户名与昵称 ---------- */
async function init() {
  if (me) fill(me);
  try {
    const fresh = await api("/auth/me");
    me = fresh;
    setUser(fresh);
    fill(fresh);
  } catch {
    /* 网络异常就用本地缓存，不打断页面 */
  }
}

function fill(u) {
  el("acc-username").textContent = u.username || "—";
  el("acc-nickname").value = u.nickname || u.username || "";

  // 管理员：个人页只留「账号相关」的东西。
  //   · 意见反馈（他是**收**反馈的那一方）—— 整张不显示；
  //   · 使用引导照常显示 —— 管理端也有一套（数据 / 趋势 / 反馈 / 主题 / 账号），
  //     重看时按当前页能指到的走，不会指到不存在的功能卡；
  //   · 视角切换卡片 —— 跟着当前视角反过来写（见下面的 paintView）。
  // ⚠️ 这只是**显示开关**，权限在后端（改 localStorage 让按钮出现也没用，接口照样 403）。
  const isAdmin = !!(u && u.is_admin);
  const fbCard = el("card-feedback");
  if (fbCard) fbCard.hidden = isAdmin;

  // 管理员账号**不能注销**（后端 403，见 delete_account）：
  // 与其让人输一遍密码再被拒，不如直接收起按钮、把原因写在原处。
  // ⚠️ 用 style.display 而不是 hidden —— .btn 是 inline-flex，会盖掉 [hidden] 的 display:none。
  const delBtn = /** @type {HTMLElement|null} */ (el("btn-delete"));
  if (delBtn) delBtn.style.display = isAdmin ? "none" : "";
  const dangerNote = el("danger-note");
  if (dangerNote) dangerNote.hidden = isAdmin;
  const adminNote = el("danger-admin-note");
  if (adminNote) adminNote.hidden = !isAdmin;
  const dangerTitle = el("danger-title");
  if (dangerTitle) dangerTitle.textContent = isAdmin ? "退出登录" : "注销账号";
  // 页头那一句也跟着变 —— 管理员根本没有「注销」这个动作
  const sub = el("acc-sub");
  if (sub) {
    sub.textContent = isAdmin
      ? "在这里修改昵称、密码，或退出登录。"
      : sub.textContent;
  }
  const viewCard = el("card-view");
  if (viewCard) viewCard.hidden = !isAdmin;
  if (isAdmin) paintView();
}

/* ---------- 视角切换卡片 ----------
 * 「当前在哪个视角」由 common.js 在每页加载时写进 localStorage.adminView
 * （admin.html / admin-feedback.html 记 admin，其它页面记 user）。
 * 不这么记的话，个人页没法知道自己是从哪边点进来的 —— URL 上看不出来。
 */
function paintView() {
  const inAdmin = (localStorage.getItem("adminView") || "admin") === "admin";
  const title = el("card-view-title");
  const note = el("card-view-note");
  const link = /** @type {HTMLAnchorElement} */ (el("card-view-link"));
  const label = el("card-view-label");
  if (!title || !note || !link || !label) return;

  if (inAdmin) {
    title.textContent = "用户视图";
    note.textContent = "你现在在管理视角。想看看用户那边长什么样，从这里进去；回来随时再点一次。";
    link.href = "index.html?view=user";
    label.textContent = "进入用户视图";
  } else {
    title.textContent = "管理员视图";
    note.textContent = "你现在在用户视角。要回数据大屏和收到的反馈，从这里进去。";
    link.href = "admin.html";
    label.textContent = "进入管理员视图";
  }
}

/* ---------- 改昵称 ---------- */
el("btn-save-nick").onclick = async function () {
  const nick = el("acc-nickname").value.trim();
  if (nick.length < 2) { toast("昵称至少 2 个字符", "error"); return; }

  const btn = /** @type {HTMLButtonElement} */ (el("btn-save-nick"));
  btn.disabled = true;
  try {
    const r = await api("/auth/profile", { method: "PATCH", body: { nickname: nick } });
    // 同步本地用户信息 + 顶栏显示名，否则用户以为没生效
    me = Object.assign({}, me, { nickname: r.nickname });
    setUser(me);
    renderTopbar("account");
    hydrateIcons();
    toast(r.unchanged ? "昵称没有变化" : "昵称已更新", "ok");
  } catch (e) {
    toast(/** @type {Error} */ (e).message, "error");
  } finally {
    btn.disabled = false;
  }
};

/* ---------- 改密码 ---------- */
const hint = el("acc-pwd-hint");
function checkMatch() {
  const a = /** @type {HTMLInputElement} */ (el("acc-new-pwd")).value;
  const b = /** @type {HTMLInputElement} */ (el("acc-new-pwd2")).value;
  if (!b) { hint.textContent = ""; hint.className = "pw-hint"; return true; }
  const ok = a === b;
  hint.textContent = ok ? "两次输入一致" : "两次输入的密码不一致";
  hint.className = "pw-hint " + (ok ? "ok" : "bad");
  return ok;
}
el("acc-new-pwd").addEventListener("input", checkMatch);
el("acc-new-pwd2").addEventListener("input", checkMatch);

el("btn-save-pwd").onclick = async function () {
  const oldPwd = /** @type {HTMLInputElement} */ (el("acc-old-pwd")).value;
  const newPwd = /** @type {HTMLInputElement} */ (el("acc-new-pwd")).value;
  if (!oldPwd) { toast("请输入原密码", "error"); return; }
  if (newPwd.length < 6) { toast("新密码至少 6 位", "error"); return; }
  if (!checkMatch()) { toast("两次输入的新密码不一致", "error"); return; }

  const btn = /** @type {HTMLButtonElement} */ (el("btn-save-pwd"));
  btn.disabled = true;
  try {
    await api("/auth/password", {
      method: "POST",
      body: { old_password: oldPwd, new_password: newPwd },
    });
    el("acc-old-pwd").value = "";
    el("acc-new-pwd").value = "";
    el("acc-new-pwd2").value = "";
    hint.textContent = ""; hint.className = "pw-hint";
    toast("密码已修改，下次登录请用新密码", "ok");
  } catch (e) {
    toast(/** @type {Error} */ (e).message, "error");
  } finally {
    btn.disabled = false;
  }
};

/* ---------- 注销账号（弹窗输入密码确认） ---------- */
el("btn-delete").onclick = function () {
  const name = (me && (me.nickname || me.username)) || "当前账号";
  el("modal-title").textContent = "注销账号";
  el("modal-body").innerHTML = `
    <p class="muted" style="margin-top:0;">
      即将注销 <b>${escapeHtml(name)}</b>，账号下的全部数据（课表、对话、测评、反馈等）会一并删除，<b>无法恢复</b>。
    </p>
    <div class="field">
      <label>请输入密码确认</label>
      <input id="del-pwd" type="password" placeholder="输入当前密码" />
    </div>
    <div class="row" style="gap:10px;">
      <button class="btn ghost" style="flex:1" id="del-cancel" type="button">取消</button>
      <button class="btn danger" style="flex:1" id="del-ok" type="button">确认注销</button>
    </div>`;
  el("modal").classList.add("show");

  el("del-cancel").onclick = () => el("modal").classList.remove("show");
  el("del-ok").onclick = async function () {
    const pwd = /** @type {HTMLInputElement} */ (el("del-pwd")).value;
    if (!pwd) { toast("请输入密码", "error"); return; }
    const ok = /** @type {HTMLButtonElement} */ (el("del-ok"));
    ok.disabled = true;
    // 先关确认弹窗、立刻露出结果页（清理中）：删除要一两秒，
    // 不能让用户对着一个不动的弹窗等，也不知道到底在删什么。
    el("modal").classList.remove("show");
    const purge = showAccountPurge();
    try {
      const report = await api("/auth/account", /** @type {any} */ ({ method: "DELETE", body: { password: pwd } }));
      // clearToken 会把本机缓存的对话 / 课表 / 测评结果一并清掉（见 common.js）
      clearToken();
      purge.finish(report);
    } catch (e) {
      purge.fail(/** @type {Error} */ (e).message || "");
      ok.disabled = false;
    }
  };
};

/* 点遮罩或 × 关闭弹窗 */
el("modal-close").onclick = () => el("modal").classList.remove("show");
el("modal").addEventListener("click", e => {
  if (/** @type {HTMLElement} */ (e.target).id === "modal") el("modal").classList.remove("show");
});

/* 重新观看首次引导。
   引导的"看过"标记是每个账号一次的，重看**不会**影响那个标记 ——
   点一次就立刻放一遍，看完关掉即可。 */
const replay = el("btn-replay-guide");
if (replay) replay.addEventListener("click", () => showGuide());

init();


/* ---------- 注销：先「正在清理」，再逐条打勾 ----------
 * 注销不可逆，用户必须看得见「删了什么、删了多少」。所以分两段：
 *   ① 点确认后**立刻**出现结果页（不等接口回来），列出要清理的类别，条数先写「…」；
 *   ② 服务端返回报告后**逐条**变成 ✓ 并写真实条数（0 条写「无数据」），
 *      全部打完之后才开始 3 -> 2 -> 1 倒计时。
 * 报告来自 DELETE /auth/account 的 { deleted: {表名: 行数}, vectors: 条数 }。
 * @returns {{finish:(report:any)=>void, fail:(msg:string)=>void}}
 */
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
        <li class="is-pending"><span class="acc-done-mark" aria-hidden="true"></span><span class="acc-done-label">课表与课程</span><span class="acc-done-num">…</span></li>
        <li class="is-pending"><span class="acc-done-mark" aria-hidden="true"></span><span class="acc-done-label">情绪对话与情绪测评</span><span class="acc-done-num">…</span></li>
        <li class="is-pending"><span class="acc-done-mark" aria-hidden="true"></span><span class="acc-done-label">意见反馈与回复</span><span class="acc-done-num">…</span></li>
        <li class="is-pending"><span class="acc-done-mark" aria-hidden="true"></span><span class="acc-done-label">AI 记忆（向量库里的片段）</span><span class="acc-done-num">…</span></li>
      </ul>
      <p class="acc-done-note">本机缓存的对话与课表副本也会一并清空 —— 换个人在这台电脑登录不会看到。</p>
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
   * @param {any} report
   * @returns {{label:string,n:number}[]}
   */
  function rowsOf(report) {
    const d = (report && report.deleted) || {};
    /** @type {{label:string, tables?:string[], vectors?:boolean}[]} */
    const defs = [
      { label: "课表与课程", tables: ["courses"] },
      { label: "待办", tables: ["todos"] },
      { label: "心情记录", tables: ["moods"] },
      { label: "学业规划对话", tables: ["plan_chats"] },
      { label: "情绪对话与情绪测评", tables: ["chat_sessions", "assessments"] },
      { label: "意见反馈与回复", tables: ["feedback"] },
      { label: "AI 记忆（向量库里的片段）", vectors: true },
    ];
    return defs
      .filter((x) => x.vectors || (x.tables || []).some((t) => Object.prototype.hasOwnProperty.call(d, t)))
      .map((x) => ({
        label: x.label,
        n: x.vectors
          ? Number((report && report.vectors) || 0)
          : (x.tables || []).reduce((sum, t) => sum + Number(d[t] || 0), 0),
      }));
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
        if (num) num.textContent = r.n > 0 ? `${r.n} 条` : "无数据";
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

    /* ★ 倒计时必须真的在走：3 -> 2 -> 1，每秒减一；点「先不返回」就停表。 */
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
      reveal(rowsOf(report), () => {
        mask.classList.remove("is-busy");
        mask.setAttribute("aria-busy", "false");
        icoEl.textContent = "✓";
        titleEl.textContent = "账号已注销";
        subEl.textContent = "服务器上属于这个账号的数据已全部删除，无法恢复。";
        startCountdown();
      });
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
