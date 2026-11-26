// @ts-check
/* 管理员 · 失物招领管理：审核 + 关 / 删。

 ## 与用户侧的两个差别
   1. 列表走 /admin/lostfound，后端用 admin_view=True 序列化，
      所以 contact **一定有值**（学生侧只有本人有）。
   2. 能审 / 能删任何一条（学生侧只能动自己的）。删除是硬删，按钮点两次。

 ## 详情小窗
   需求原文：「管理审核点击也要有详情，要不然怎么看图片」。
   卡片上是 64px 缩略图 + 截断的描述，审核时看不清内容就得点开。
   现在整卡可点（键盘 Enter / 空格也行）→ 小窗里给原尺寸图、完整描述、
   发布人与联系方式，底部直接审 / 关 / 删 —— 不用来回关窗再找卡片。
   图片再点一次进灯箱（common.js 的 openLightbox）。

 ## 为什么没有「代发」
   这一页的职责是审核学生发的东西。管理员要发公告就走用户侧 ——
   同一件事两个入口，迟早出现「哪边才是准的」。

 ## 为什么不在这里回「认领消息」
   公告板没有站内私信。要认领就去点位找人，或者管理员按联系方式牵线 ——
   加一套没有通知、没有已读的私信只会变成第二个没人看的收件箱。
*/

renderTopbar("lostfound");
hydrateIcons();

if (!getToken()) location.href = "login.html";

const alEl = (id) => document.getElementById(id);

/** @type {Array<any>} */
let alRows = [];
let alKind = "";
let alShowClosed = false;
/** 审核筛选：pending（默认）/ approved / all */
let alReview = "pending";
/** 正在二次确认删除的 id */
let alDeleting = 0;
let alDelTimer = null;
/** 详情小窗当前那条；null = 窗没开 */
/** @type {any} */
let alDlgRow = null;
/** @type {Element|null} */
let alDlgFrom = null;
let alDlgOverflow = "";

/* ---------- 工具 ---------- */

function alTime(iso) {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso || "";
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getMonth() + 1} 月 ${d.getDate()} 日 ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/**
 * 缩略图。列表里是小图（64px），详情里给大图（132px，`.lf-dlg` 的样式）。
 * 一律是 <button data-photo>：点了进灯箱看原图，不再跳新标签页。
 * @param {any} x
 * @param {boolean} [big]
 */
function alPhotosHtml(x, big = false) {
  const list = Array.isArray(x.images) ? x.images : [];
  if (!list.length) return "";
  const alt = (x.title || "启事") + " 的图片";
  return `<div class="lf-photos${big ? "" : " is-small"}">${list.map((u, i) =>
    `<button class="lf-photo" type="button" data-photo="${i}"
             aria-label="查看第 ${i + 1} 张图，共 ${list.length} 张">
       <img src="${escapeHtml(u)}" alt="${escapeHtml(alt + " " + (i + 1))}" loading="lazy" />
     </button>`).join("")}</div>`;
}

/* ---------- 权限闸门 ---------- */

async function gate() {
  try {
    const me = await api("/auth/me");
    setUser(me);
    if (!me || !me.is_admin) {
      alEl("ad-denied-msg").textContent =
        `当前登录的是「${(me && (me.nickname || me.username)) || "未知账号"}」，不是管理员账号。`;
      alEl("ad-denied").hidden = false;
      return false;
    }
    alEl("al-body").hidden = false;
    return true;
  } catch (e) {
    alEl("ad-denied-msg").textContent = "取不到登录状态：" +
      (/** @type {Error} */ (e).message || "请重新登录后再试");
    alEl("ad-denied").hidden = false;
    return false;
  }
}

/* ---------- 列表 ---------- */

function alItemHtml(x) {
  const kind = x.kind === "found" ? "found" : "lost";
  const closed = x.status === "closed";
  const approved = x.reviewStatus === "approved";
  const who = x.byAdmin
    ? "管理员发布"
    : (x.username ? `@${x.username}` : "（发布人已注销）");

  return `
    <article class="lf-item${closed ? " is-closed" : ""}" data-id="${x.id}"
             tabindex="0" aria-label="${escapeHtml((x.title || "启事") + "，查看详情")}">
      <div class="lf-head">
        <span class="lf-badge lf-badge-${kind}">${escapeHtml(x.kindLabel || (kind === "found" ? "拾获" : "寻物"))}</span>
        <h3 class="lf-title">${escapeHtml(x.title || "")}</h3>
        <span class="lf-review ${approved ? "is-approved" : "is-pending"}">
          ${escapeHtml(x.reviewLabel || (approved ? "已审核" : "未审核"))}
        </span>
        ${closed ? `<span class="lf-state">已解决</span>` : ""}
      </div>
      ${x.detail ? `<p class="lf-detail">${escapeHtml(x.detail)}</p>` : ""}
      ${alPhotosHtml(x)}
      <div class="lf-foot">
        ${x.place ? `<span class="lf-place"><span class="h-ico" data-icon="pin" data-icon-size="14"></span>${escapeHtml(x.place)}</span>` : ""}
        <span class="lf-meta muted">${escapeHtml(who)} · ${escapeHtml(alTime(x.createdAt))}</span>
      </div>
      <p class="lf-contact-line">
        联系方式：${x.contact
          ? escapeHtml(x.contact) + ` <span class="muted">（仅管理端可见）</span>`
          : `<span class="muted">没留</span>`}
      </p>
      <div class="lf-actions">
        ${approved
          ? `<button class="btn ghost sm" type="button" data-act="unreview">撤回审核</button>`
          : `<button class="btn sm" type="button" data-act="approve">通过并公开</button>`}
        <button class="btn ghost sm" type="button" data-act="toggle">
          ${closed ? "重新打开" : "标记已解决"}
        </button>
        <button class="btn ghost sm lf-del" type="button" data-act="del">
          ${alDeleting === Number(x.id) ? "确认删除" : "删除"}
        </button>
      </div>
    </article>`;
}

function alRender() {
  const box = alEl("al-list");
  if (!alRows.length) {
    box.innerHTML = `
      <div class="empty">
        <div class="e-ico" data-icon="inbox" data-icon-size="32"></div>
        <p>${alReview === "pending" ? "没有待审核的启事。" : "这个筛选下没有启事。"}</p>
        <p class="muted">学生发的会先出现在「未审核」里；审核通过才会上公告板。</p>
      </div>`;
    hydrateIcons();
    return;
  }
  box.innerHTML = alRows.map(alItemHtml).join("");
  hydrateIcons();
}

async function alLoad() {
  const qs = new URLSearchParams();
  if (alKind) qs.set("kind", alKind);
  qs.set("review", alReview);
  qs.set("status", alShowClosed ? "all" : "open");
  try {
    const rows = await api("/admin/lostfound?" + qs.toString());
    alRows = Array.isArray(rows) ? rows : [];
    alRender();
    setLive("ok");
  } catch (e) {
    alEl("al-list").innerHTML = `<p class="muted">列表取不到：${
      escapeHtml(/** @type {Error} */ (e).message || "请稍后重试")}</p>`;
    setLive("err");
  }
}

/* ---------- 详情小窗 ---------- */

function alDetailHtml(x) {
  const kind = x.kind === "found" ? "found" : "lost";
  const closed = x.status === "closed";
  const approved = x.reviewStatus === "approved";
  const who = x.byAdmin
    ? "管理员发布"
    : (x.username ? `@${x.username}` : "（发布人已注销）");

  return `
    <div class="lf-dlg-badges">
      <span class="lf-badge lf-badge-${kind}">${escapeHtml(x.kindLabel || (kind === "found" ? "拾获" : "寻物"))}</span>
      <span class="lf-review ${approved ? "is-approved" : "is-pending"}">${escapeHtml(x.reviewLabel || (approved ? "已审核" : "未审核"))}</span>
      ${closed ? `<span class="lf-state">已解决</span>` : ""}
    </div>
    <p class="lf-dlg-meta">
      ${x.place ? `<span class="lf-place"><span class="h-ico" data-icon="pin" data-icon-size="14"></span>${escapeHtml(x.place)}</span>` : ""}
      <span>${escapeHtml(alTime(x.createdAt))}</span>
      <span>${escapeHtml(who)}</span>
    </p>
    <p class="lf-dlg-detail">${x.detail
      ? escapeHtml(x.detail)
      : `<span class="muted">这条没写补充。</span>`}</p>
    ${alPhotosHtml(x, true)}
    <p class="lf-dlg-contact">联系方式：${x.contact
      ? escapeHtml(x.contact) + ` <span class="muted">（仅管理端可见）</span>`
      : `<span class="muted">没留</span>`}</p>
    <div class="lf-actions lf-dlg-acts">
      ${approved
        ? `<button class="btn ghost sm" type="button" data-act="unreview">撤回审核</button>`
        : `<button class="btn sm" type="button" data-act="approve">通过并公开</button>`}
      <button class="btn ghost sm" type="button" data-act="toggle">
        ${closed ? "重新打开" : "标记已解决"}
      </button>
      <button class="btn ghost sm lf-del" type="button" data-act="del">
        ${alDeleting === Number(x.id) ? "确认删除" : "删除"}
      </button>
    </div>`;
}

/** 只重画内容（不碰焦点与滚动锁）：动作做完后就靠它把窗里的状态更新 */
function alRenderDetail() {
  if (!alDlgRow) return;
  alEl("al-dlg-title").textContent = alDlgRow.title || "启事详情";
  alEl("al-dlg-body").innerHTML = alDetailHtml(alDlgRow);
  hydrateIcons();
}

/** @param {any} x */
function alOpenDetail(x) {
  const mask = alEl("al-dlg");
  if (!mask || !x) return;
  const wasOpen = !mask.hidden;
  alDlgRow = x;
  alRenderDetail();
  if (!wasOpen) {
    alDlgFrom = document.activeElement;
    alDlgOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    mask.hidden = false;
    const box = mask.querySelector(".lf-dlg");
    if (box instanceof HTMLElement) box.focus();
    announce(`打开了「${x.title || "启事"}」的详情`);
  }
}

function alCloseDetail() {
  const mask = alEl("al-dlg");
  if (!mask || mask.hidden) return;
  mask.hidden = true;
  alDlgRow = null;
  alEl("al-dlg-body").innerHTML = "";     // 不留上一条的字，读屏也不会念到旧内容
  document.body.style.overflow = alDlgOverflow || "";
  const back = alDlgFrom;
  alDlgFrom = null;
  if (back instanceof HTMLElement && back.isConnected) back.focus();
  else {
    const list = alEl("al-list");
    if (list) list.focus();
  }
}

/**
 * 动作做完后的收尾：刷新列表，再把窗里的那条换成新数据。
 * 行没了（审完从「未审核」里消失 / 被删）就关窗 —— 留在一条已经不存在的启事上很奇怪。
 * @param {number} id
 */
function alSyncDialog(id) {
  if (!alDlgRow) return;
  const row = alRows.find((x) => Number(x.id) === Number(id));
  if (!row) { alCloseDetail(); return; }
  alDlgRow = row;
  alRenderDetail();
}

/* ---------- 行内 / 详情里的动作 ---------- */

/**
 * @param {number} id
 * @param {string|null} act
 * @param {HTMLButtonElement|null} btn
 */
async function alAct(id, act, btn) {
  if (act === "del" && alDeleting !== id) {
    // 第一次点只改文案：删除是硬删，误触没得恢复
    alDeleting = id;
    if (alDelTimer) clearTimeout(alDelTimer);
    alDelTimer = setTimeout(() => {
      alDeleting = 0;
      alRender();
      alRenderDetail();
    }, 3000);
    alRender();
    alRenderDetail();
    return;
  }

  if (act === "approve" || act === "unreview") {
    const approve = act === "approve";
    if (btn) { btn.disabled = true; btn.textContent = approve ? "通过中…" : "撤回中…"; }
    try {
      await api(`/admin/lostfound/${id}/review`, {
        method: "PATCH", body: { review: approve ? "approved" : "pending" },
      });
      toast(approve ? "已通过，公告板上能看到了" : "已撤回审核，公告板上不再显示", "ok");
      await alLoad();
      alSyncDialog(id);
    } catch (e) {
      toast(/** @type {Error} */ (e).message || "审核失败，请稍后重试", "error");
      if (btn) { btn.disabled = false; btn.textContent = approve ? "通过并公开" : "撤回审核"; }
    }
    return;
  }

  if (act === "toggle") {
    const row = alRows.find((x) => Number(x.id) === id);
    if (!row) return;
    const next = row.status === "closed" ? "open" : "closed";
    if (btn) { btn.disabled = true; btn.textContent = "处理中…"; }
    try {
      await api(`/admin/lostfound/${id}`, { method: "PATCH", body: { status: next } });
      toast(next === "closed" ? "已标记为「已解决」" : "已重新打开", "ok");
      await alLoad();
      alSyncDialog(id);
    } catch (e) {
      toast(/** @type {Error} */ (e).message || "改不了状态，请稍后重试", "error");
      if (btn) { btn.disabled = false; btn.textContent = next === "closed" ? "标记已解决" : "重新打开"; }
    }
    return;
  }

  if (act === "del") {
    alDeleting = 0;
    if (alDelTimer) clearTimeout(alDelTimer);
    if (btn) { btn.disabled = true; btn.textContent = "删除中…"; }
    try {
      await api(`/admin/lostfound/${id}`, { method: "DELETE" });
      toast("已删除", "ok");
      await alLoad();
      alSyncDialog(id);              // 行没了 → 关窗
    } catch (e) {
      toast(/** @type {Error} */ (e).message || "删除失败，请稍后重试", "error");
      if (btn) { btn.disabled = false; btn.textContent = "删除"; }
    }
  }
}

/* ---------- 列表：点图 / 点按钮 / 点卡片 ---------- */

alEl("al-list").addEventListener("click", (ev) => {
  const t = ev.target;
  if (!(t instanceof Element)) return;
  const card = t.closest(".lf-item");
  if (!card) return;
  const id = Number(card.getAttribute("data-id"));
  const row = alRows.find((x) => Number(x.id) === id);

  const photo = t.closest("[data-photo]");
  if (photo) {
    if (row && Array.isArray(row.images)) {
      openLightbox(row.images, Number(photo.getAttribute("data-photo")) || 0);
    }
    return;
  }
  const btn = t.closest("[data-act]");
  if (btn) {
    alAct(id, btn.getAttribute("data-act"), /** @type {HTMLButtonElement} */ (btn));
    return;
  }
  if (row) alOpenDetail(row);
});

/*键盘：卡片能 Tab 到，Enter / 空格打开详情（空格不要把页面滚下去）
*/
alEl("al-list").addEventListener("keydown", (ev) => {
  if (ev.key !== "Enter" && ev.key !== " ") return;
  const t = ev.target;
  if (!(t instanceof Element) || t.closest("button, a")) return;
  const card = t.closest(".lf-item");
  if (!card) return;
  const row = alRows.find((x) => Number(x.id) === Number(card.getAttribute("data-id")));
  if (!row) return;
  ev.preventDefault();
  alOpenDetail(row);
});

/* ---------- 详情：点图 / 点按钮 / 点遮罩关闭 ---------- */

alEl("al-dlg").addEventListener("click", (ev) => {
  const t = ev.target;
  if (!(t instanceof Element)) return;
  const mask = alEl("al-dlg");
  if (t === mask || t.closest("[data-dlg-close]")) { alCloseDetail(); return; }

  const photo = t.closest("[data-photo]");
  if (photo && alDlgRow && Array.isArray(alDlgRow.images)) {
    openLightbox(alDlgRow.images, Number(photo.getAttribute("data-photo")) || 0);
    return;
  }
  const btn = t.closest("[data-act]");
  if (btn && alDlgRow) {
    alAct(Number(alDlgRow.id), btn.getAttribute("data-act"),
          /** @type {HTMLButtonElement} */ (btn));
  }
});

document.addEventListener("keydown", (ev) => {
  const mask = alEl("al-dlg");
  if (!mask || mask.hidden) return;
  if (ev.key === "Escape") { ev.preventDefault(); alCloseDetail(); return; }
  if (ev.key !== "Tab") return;
  // Tab 圈在小窗里：到底回到第一颗，反着来到底下那颗
  const items = [...mask.querySelectorAll("button, [href], input, [tabindex]:not([tabindex='-1'])")]
    .filter((el) => !(el instanceof HTMLElement) || !el.hasAttribute("disabled"));
  if (!items.length) return;
  const first = items[0];
  const last = items[items.length - 1];
  if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
  else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
});

/* ---------- 筛选 ---------- */

alEl("al-show-closed").addEventListener("change", (ev) => {
  alShowClosed = /** @type {HTMLInputElement} */ (ev.target).checked;
  alLoad();
});

document.querySelectorAll("[data-review]").forEach((b) => {
  b.addEventListener("click", () => {
    alReview = b.getAttribute("data-review") || "pending";
    document.querySelectorAll("[data-review]").forEach((x) => {
      x.classList.toggle("btn-on", x === b);
    });
    alLoad();
  });
});

document.querySelectorAll("[data-kind]").forEach((b) => {
  b.addEventListener("click", () => {
    alKind = b.getAttribute("data-kind") || "";
    document.querySelectorAll("[data-kind]").forEach((x) => {
      x.classList.toggle("btn-on", x === b);
    });
    alLoad();
  });
});

/* ---------- 刷新 / 实时 ---------- */

alEl("al-refresh").addEventListener("click", async () => {
  toast("正在刷新…", "info");
  await alLoad();
  if (alDlgRow) alSyncDialog(alDlgRow.id);
});

function setLive(state) {
  const box = alEl("adm-live");
  if (box) box.setAttribute("data-state", state);
  const t = alEl("adm-live-text");
  if (!t) return;
  if (state !== "ok") {
    t.textContent = state === "err" ? "取数失败，一会儿自动重试" : "连接中…";
    return;
  }
  const d = new Date();
  const p2 = (n) => String(n).padStart(2, "0");
  t.textContent = `实时 · 最后一次 ${p2(d.getHours())}:${p2(d.getMinutes())}:${p2(d.getSeconds())}`;
}

/* 15 秒一拉；有行在等确认删除 / 详情开着时跳过
   （重渲染会把「确认删除」收回去，也会把窗里的按钮打回原样） */
let alTimer = null;
function alStartRealtime() {
  if (alTimer) clearInterval(alTimer);
  alTimer = setInterval(() => {
    if (document.visibilityState !== "visible" || alDeleting || alDlgRow) return;
    alLoad();
  }, 15000);
}

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && !alDeleting && !alDlgRow) alLoad();
});

/* ---------- 启动 ---------- */

(async function start() {
  if (!(await gate())) return;
  await alLoad();
  alStartRealtime();
})();
