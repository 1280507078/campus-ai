// @ts-check
/* 失物招领（用户侧）：公告板 + 发布 + 系统的发布。

 ## 两个板块
   公告板 / 发布，一次只显示一个；地址栏 #post 记住当前板块。

 ## 审核（第三轮）
   用户发的启事是「未审核」，**不会**出现在公告板；管理员审核通过后才是「已审核」。
   自己发过的（含未审核）都在发布页底部的「我的发布」里，带状态标记 ——
   没有这一块，用户会以为刚发的启事丢了。

 ## 图片 + AI 识别
   选图后先上传（`POST /lostfound/images`），三张都传完再一起送模型
   （`POST /lostfound/recognize`，逐张串行）。结果**不自动写进输入框**，
   而是出卡片：「像是『一把黑伞』」+ ［填进表单］［系统自己写］，填了可撤销。
   「认完只填空格子」有个硬伤：先打了标题再传图的人，一个字都不变，
   看起来像识别没生效。
   失败不报错，只说说为什么没认出来——这是省打字的功能，不是必需环节。

 ## 看图
   缩略图是 `<button data-photo>`，点了走 `openLightbox()`（common.js）：
   页内全屏、← → 翻、Esc 关，不再跳新标签页。

 ## 地点只作说明，不再给「去这里」
   用户：「把去这里去掉」。启事卡片只留一个地点胶囊（知行楼 / 图书馆），
   点它不跳地图 —— 认领本来就要私下联系，多一颗按钮反而像「线上下单」。
   所以这里只显示 `place` 原文，**不要再拼去地图的深链**。

 ## 联系方式的口径
   后端只把 contact 发给「发布者本人 + 管理员」，其他人拿到的是空串。
   这里按 contactVisible 决定显示什么，但**不做安全判断**。
*/

renderTopbar("map");
hydrateIcons();

const lfEl = (id) => document.getElementById(id);

/** 当前筛选：""=全部 / lost / found；是否含已解决 */
let lfKind = "";
let lfShowClosed = false;
/** 搜索词：交给后端过滤（列表只取最近 50 条，前端过滤会漏掉更早的） */
let lfQ = "";
/** 列表请求序号：连打时丢掉迟到的旧响应 */
let lfSeq = 0;
/** 当前板块：board（公告板）/ post（发布）。地址栏用 #post 记住 */
let lfTab = "board";
/** 公告板缓存 */
let lfRows = [];
/*系统的发布缓存
*/
let lfMineRows = [];
/*系统发出的认领申请（新的在前）。和「我的发布」不是一回事：那是别人找系统。
*/
let lfMyClaimRows = [];
/*正在等待二次确认删除的 id（公告板 / 系统的发布各一份）
*/
let lfDeleting = 0;
let lfDeletingTimer = null;
let lfMineDeleting = 0;
let lfMineDeletingTimer = null;
/** 已选图片：[{file, localUrl, url, error}] */
let lfImages = [];
/** 是否已经自动识别过（每轮发布只自动跑一次） */
let lfAutoRecognized = false;
/** 识别请求进行中 */
let lfRecognizing = false;
/*表单代次：提交成功后加一，防止上一轮还在跑的识不要把结果填进空表单
*/
let lfGen = 0;

/* ---------- 小工具 ---------- */

/** ISO（UTC）-> 「今天 14:05 / 昨天 / 11 月 16 日」 */
function lfTime(iso) {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso || "";
  const p = (n) => String(n).padStart(2, "0");
  const now = new Date();
  const day = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(now) - day(d)) / 86400000);
  const hm = `${p(d.getHours())}:${p(d.getMinutes())}`;
  if (diff === 0) return `今天 ${hm}`;
  if (diff === 1) return `昨天 ${hm}`;
  return `${d.getMonth() + 1} 月 ${d.getDate()} 日`;
}

/** 校内点位候选：与地图页同一份 CAMPUS_PLACES，去重后填进 datalist */
/*启事配图（公告板 / 系统的发布共用）。点开看原图，不在列表里放大。
*/
function lfPhotosHtml(x, extraClass = "") {
  const list = Array.isArray(x.images) ? x.images : [];
  if (!list.length) return "";
  const alt = (x.title || "启事") + " 的图片";
  return `<div class="lf-photos ${extraClass}">${list.map((u, i) =>
    `<button class="lf-photo" type="button" data-photo="${i}"
             aria-label="查看第 ${i + 1} 张图">
       <img src="${escapeHtml(u)}" alt="${escapeHtml(alt + " " + (i + 1))}" loading="lazy" />
     </button>`).join("")}</div>`;
}

/* ---------- 板块切换（公告板 / 发布） ---------- */

function lfTabFromHash() {
  return location.hash === "#post" ? "post" : "board";
}

/**
 * 切到某个板块。
 *
 * 为什么不用 `hidden` 属性一把梭：`[hidden]` 在 flex/grid 子项上会被
 * `display` 覆盖（本项目在 .acc-row 上出现过），所以这里同时写 style.display，
 * 并且把非当前 tab 的 tabindex 改成 -1（标准 tab 键盘模型：
 * Tab 只停在当前项，左右方向键切换）。
 */
function setTab(name, opts = {}) {
  lfTab = name === "post" ? "post" : "board";
  const isPost = lfTab === "post";
  const board = lfEl("lf-panel-board");
  const post = lfEl("lf-panel-post");
  const tabB = lfEl("lf-tab-board");
  const tabP = lfEl("lf-tab-post");

  // 「自己发的会标上我发布的」只对公告板成立：切到发布时藏起来，
  // 但保留占位（visibility），否则整排高度会跳一下、卡片跟着上下动。
  const wrap = document.querySelector(".lf-tabs-wrap");
  if (wrap) wrap.classList.toggle("is-post", isPost);

  if (board) { board.hidden = isPost; board.style.display = isPost ? "none" : ""; }
  if (post) { post.hidden = !isPost; post.style.display = isPost ? "" : "none"; }
  if (tabB) {
    tabB.classList.toggle("is-on", !isPost);
    tabB.setAttribute("aria-selected", String(!isPost));
    tabB.tabIndex = isPost ? -1 : 0;
  }
  if (tabP) {
    tabP.classList.toggle("is-on", isPost);
    tabP.setAttribute("aria-selected", String(isPost));
    tabP.tabIndex = isPost ? 0 : -1;
  }

  // 地址栏记住板块：刷新 / 从别处回来不会跳回公告
  try {
    const want = "#" + (isPost ? "post" : "board");
    if (location.hash !== want) history.replaceState(null, "", want);
  } catch { /* 隐私模式 / 老浏览器：记不住也不影响功能 */ }

  if (opts.focus) (isPost ? tabP : tabB)?.focus();
  if (opts.announce !== false) announce(isPost ? "已切到发布" : "已切到公告板");
}

function bindTabs() {
  ["lf-tab-board", "lf-tab-post"].forEach((id) => {
    const btn = lfEl(id);
    if (!btn) return;
    btn.addEventListener("click", () => {
      setTab(id === "lf-tab-post" ? "post" : "board");
    });
    // 左右方向键 / Home / End：标准 tab 键盘模型
    btn.addEventListener("keydown", (ev) => {
      const k = /** @type {KeyboardEvent} */ (ev).key;
      if (k !== "ArrowLeft" && k !== "ArrowRight" && k !== "Home" && k !== "End") return;
      ev.preventDefault();
      const toPost = k === "ArrowRight" || k === "End"
        ? true
        : (k === "ArrowLeft" || k === "Home" ? false : lfTab !== "post");
      setTab(toPost ? "post" : "board", { focus: true });
    });
  });
}

/* ---------- 公告板 ---------- */

/* 联系方式那一行。**五种状态，每种都要给出下一步。**

 对所有非本人只印一句「仅本人与管理员可见」是一句**死胡同**：
   看完不知道能做什么。所以按 `myClaim` 分流，卡片上直接看出
   「我申请过没有、对方通没通过」。
*/
function lfContactLineHtml(x, cls = "lf-contact-line") {
  if (x.contactVisible && x.contact) {
    // 通过之后拿到的是**对方**的号，得说清楚是谁的，不然像是自己的
    const from = (!x.mine && x.myClaim === "accepted") ? "对方联系方式：" : "联系方式：";
    return `<p class="${cls}">${from}${escapeHtml(x.contact)}</p>`;
  }
  if (x.mine) return `<p class="${cls} muted">这条没留联系方式</p>`;
  if (x.myClaim === "applied") {
    return `<p class="${cls} muted">已申请认领 · 等对方确认</p>`;
  }
  if (x.myClaim === "rejected") {
    return `<p class="${cls} muted">对方婉拒了你的申请</p>`;
  }
  if (x.status === "closed") return `<p class="${cls} muted">这条已经解决了</p>`;
  return `<p class="${cls} muted">想认领？点开这条发起申请</p>`;
}

/**
 * 把命中的搜索词标出来。
 * 先转义、再包 <mark>：顺序反了等于把用户输入当 HTML 执行。
 * @param {string} text 原文
 * @returns {string} 可直接插进 innerHTML 的 HTML
 */
function lfMark(text) {
  const safe = escapeHtml(String(text || ""));
  const terms = lfQ.split(" ").filter(Boolean).slice(0, 3);
  if (!terms.length) return safe;
  const rx = new RegExp("(" + terms.map((w) =>
    w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|") + ")", "gi");
  return safe.replace(rx, "<mark>$1</mark>");
}

function lfItemHtml(x) {
  const kind = x.kind === "found" ? "found" : "lost";
  const closed = x.status === "closed";
  // 地点是自由输入，原样显示即可（是校内点位还是一句「图书馆三楼」都能写）。
  // 发布人只保留「管理员代发」这一种需要说明的；同学发的不用标。
  const who = x.byAdmin ? "管理员发布" : "";

  return `
    <article class="lf-item${closed ? " is-closed" : ""}${x.mine ? " is-mine" : ""}"
             data-id="${x.id}" tabindex="0" aria-haspopup="dialog">
      <div class="lf-head">
        <span class="lf-badge lf-badge-${kind}">${escapeHtml(x.kindLabel || (kind === "found" ? "拾获" : "寻物"))}</span>
        <h3 class="lf-title">${lfMark(x.title)}</h3>
        <!-- 本人发布的标记：一眼能从一屏里认出「哪条是我发的」 -->
        ${x.mine ? `<span class="lf-badge lf-badge-mine">我发布的</span>` : ""}
        ${x.mine && Number(x.claimCount) > 0
          ? `<span class="lf-badge lf-badge-claim">${Number(x.claimCount)} 人申请</span>` : ""}
        ${closed ? `<span class="lf-state">已解决</span>` : ""}
      </div>
      ${x.detail ? `<p class="lf-detail">${lfMark(x.detail)}</p>` : ""}
      ${lfPhotosHtml(x)}
      <div class="lf-foot">
        ${x.place ? `<span class="lf-place"><span class="h-ico" data-icon="pin" data-icon-size="14"></span>${lfMark(x.place)}</span>` : ""}
        <span class="lf-meta muted">${who ? escapeHtml(who) + " · " : ""}${escapeHtml(lfTime(x.createdAt))}</span>
      </div>
      ${lfContactLineHtml(x)}
      ${x.mine ? `
        <div class="lf-actions">
          <button class="btn ghost sm" type="button" data-act="toggle">
            ${closed ? "重新打开" : "标记已解决"}
          </button>
          <button class="btn ghost sm lf-del" type="button" data-act="del">
            ${lfDeleting === x.id ? "确认删除" : "删除"}
          </button>
        </div>` : ""}
      <span class="sr-only">按回车查看这条启事的详情</span>
    </article>`;
}

function renderList() {
  const box = lfEl("lf-list");
  if (!box) return;

  /* 「找到 N 条」只在搜索时出现：不搜索时列表本身就是全部，
     多一行计数只是噪音。aria-live 让读屏也知道结果变了。 */
  const countEl = lfEl("lf-count");
  if (countEl) {
    const show = !!lfQ && !!getToken();
    countEl.hidden = !show;
    countEl.textContent = show ? `找到 ${lfRows.length} 条` : "";
  }

  if (!getToken()) {
    box.innerHTML = `
      <div class="empty">
        <div class="e-ico" data-icon="inbox" data-icon-size="32"></div>
        <p>登录后才能看公告板和发布启事。</p>
        <p class="muted"><a href="login.html">去登录</a></p>
      </div>`;
    hydrateIcons();
    return;
  }

  if (!lfRows.length) {
    const searching = !!lfQ;
    box.innerHTML = `
      <div class="empty">
        <div class="e-ico" data-icon="inbox" data-icon-size="32"></div>
        <p>${searching ? `没有匹配「${escapeHtml(lfQ)}」的启事。`
          : (lfKind || lfShowClosed ? "这个筛选下还没有启事。" : "公告板还是空的。")}</p>
        <p class="muted">${searching
          ? "换个词试试，或者清空搜索看全部。"
          : "公告板只显示管理员已审核的启事。丢了东西、捡到东西，都可以点「发布」发一条。"}</p>
        ${searching
          ? `<button class="btn ghost sm" type="button" data-act="clear-q">清空搜索</button>`
          : (getToken() ? `<button class="btn ghost sm" type="button" data-act="go-post">去发布</button>` : "")}
      </div>`;
    hydrateIcons();
    return;
  }

  box.innerHTML = lfRows.map(lfItemHtml).join("");
  hydrateIcons();
}

async function loadList() {
  const box = lfEl("lf-list");
  if (!getToken()) { renderList(); return; }
  /* 每次请求领一个号：连打时先发的可能后回来，只认最后一次，
     否则输入框显示「伞」、列表却是上一个词的结果。 */
  const seq = ++lfSeq;
  const qs = new URLSearchParams();
  if (lfKind) qs.set("kind", lfKind);
  qs.set("status", lfShowClosed ? "all" : "open");
  if (lfQ) qs.set("q", lfQ);
  try {
    const rows = await api("/lostfound?" + qs.toString());
    if (seq !== lfSeq) return;
    lfRows = Array.isArray(rows) ? rows : [];
    renderList();
  } catch (e) {
    if (seq !== lfSeq) return;
    const countEl = lfEl("lf-count");
    if (countEl) { countEl.hidden = true; countEl.textContent = ""; }
    box.innerHTML = `<p class="muted">公告板取不到：${
      escapeHtml(/** @type {Error} */ (e).message || "请稍后重试")}</p>`;
  }
}

/* ---------- 系统的发布 ----------
*/

function mineItemHtml(x) {
  const kind = x.kind === "found" ? "found" : "lost";
  const closed = x.status === "closed";
  const approved = x.reviewStatus === "approved";
  return `
    <article class="lf-mine-item" data-id="${x.id}" tabindex="0" aria-haspopup="dialog">
      <div class="lf-mine-top">
        <span class="lf-badge lf-badge-${kind}">${escapeHtml(x.kindLabel || (kind === "found" ? "拾获" : "寻物"))}</span>
        <b class="lf-mine-title">${escapeHtml(x.title || "")}</b>
        <span class="lf-review ${approved ? "is-approved" : "is-pending"}">
          ${escapeHtml(x.reviewLabel || (approved ? "已审核" : "未审核"))}
        </span>
        ${Number(x.claimCount) > 0
          ? `<span class="lf-badge lf-badge-claim">${Number(x.claimCount)} 人申请</span>` : ""}
        ${closed ? `<span class="lf-state">已解决</span>` : ""}
      </div>
      <p class="lf-mine-meta muted">
        ${escapeHtml(lfTime(x.createdAt))}${x.place ? " · " + escapeHtml(x.place) : ""}
        ${approved ? "" : " · 审核通过后才会出现在公告板"}
      </p>
      ${lfPhotosHtml(x, "is-small")}
      <div class="lf-actions">
        <button class="btn ghost sm" type="button" data-act="toggle">
          ${closed ? "重新打开" : "标记已解决"}
        </button>
        <button class="btn ghost sm lf-del" type="button" data-act="del">
          ${lfMineDeleting === Number(x.id) ? "确认删除" : "删除"}
        </button>
      </div>
      <span class="sr-only">按回车查看这条启事的详情</span>
    </article>`;
}

function renderMine() {
  const box = lfEl("lf-mine-list");
  if (!box) return;
  if (!getToken()) {
    box.innerHTML = `<p class="muted">登录后才能看到自己发过的启事。</p>`;
    return;
  }
  if (!lfMineRows.length) {
    box.innerHTML = `<p class="muted lf-mine-empty">还没发过。发一条试试。</p>`;
    return;
  }
  box.innerHTML = lfMineRows.map(mineItemHtml).join("");
  hydrateIcons();
}

async function loadMine() {
  if (!getToken()) { renderMine(); return; }
  try {
    const rows = await api("/lostfound/mine");
    lfMineRows = Array.isArray(rows) ? rows : [];
    renderMine();
  } catch (e) {
    lfEl("lf-mine-list").innerHTML =
      `<p class="muted">取不到自己的发布：${
        escapeHtml(/** @type {Error} */ (e).message || "请稍后重试")}</p>`;
  }
}

/* ---------- 详情小窗 ----------
*/

/*打开前的焦点落点：关掉要还回去，不要把键盘用户丢回页面顶部
*/
let lfDlgFrom = null;
/** 当前详情里那条启事：图被点开时要靠它拿 images 列表 */
/** @type {any} */
let lfDlgRow = null;
/** 打开时 body 的 overflow 原值（手机上是锁滚动，不是锁整页） */
let lfDlgOverflow = "";

/** 两个列表不是同一份数据：公告板只有审核通过的，「我的发布」还含未审核的 */
function lfFindRow(id) {
  return lfRows.find((x) => Number(x.id) === id)
    || lfMineRows.find((x) => Number(x.id) === id)
    || null;
}

/**
 * 小窗里的内容。
 * 全部走 escapeHtml —— 启事是用户写的，不能当 HTML 插进来。
 * 与卡片上的区别：描述不截断、图片给大图、状态（未审核 / 已审核）一并列出；
 * 「我的发布」里那条的联系方式是**自己填的**，公告板里别人的永远看不到。
 */
function lfDetailHtml(x) {
  const kind = x.kind === "found" ? "found" : "lost";
  const closed = x.status === "closed";
  const approved = x.reviewStatus === "approved";
  return `
    <div class="lf-dlg-badges">
      <span class="lf-badge lf-badge-${kind}">${escapeHtml(x.kindLabel || (kind === "found" ? "拾获" : "寻物"))}</span>
      ${x.mine ? `<span class="lf-badge lf-badge-mine">我发布的</span>` : ""}
      ${closed ? `<span class="lf-state">已解决</span>` : ""}
      ${x.mine ? `<span class="lf-review ${approved ? "is-approved" : "is-pending"}">${
        escapeHtml(x.reviewLabel || (approved ? "已审核" : "未审核"))}</span>` : ""}
    </div>
    <p class="lf-dlg-meta">
      ${x.place ? `<span class="lf-place"><span class="h-ico" data-icon="pin" data-icon-size="14"></span>${escapeHtml(x.place)}</span>` : ""}
      <span>${escapeHtml(lfTime(x.createdAt))}</span>
    </p>
    ${x.detail
      ? `<p class="lf-dlg-detail">${escapeHtml(x.detail)}</p>`
      : `<p class="lf-dlg-detail muted">这条没写补充。</p>`}
    ${lfPhotosHtml(x)}
    ${(x.contactVisible && x.contact) || x.mine
      ? lfContactLineHtml(x, "lf-dlg-contact")
      : ""}
    ${lfClaimBoxHtml(x)}
  `;
}

function openDetail(x) {
  const mask = lfEl("lf-dlg");
  const body = lfEl("lf-dlg-body");
  const title = lfEl("lf-dlg-title");
  if (!mask || !body || !title || !x) return;
  lfDlgFrom = document.activeElement;
  lfDlgRow = x;
  title.textContent = x.title || "启事详情";
  body.innerHTML = lfDetailHtml(x);
  hydrateIcons();
  mask.hidden = false;
  lfDlgOverflow = document.body.style.overflow;
  document.body.style.overflow = "hidden";
  const box = mask.querySelector(".lf-dlg");
  if (box instanceof HTMLElement) box.focus();
  announce(`打开了「${x.title || "启事"}」的详情`);
}

function closeDetail() {
  const mask = lfEl("lf-dlg");
  if (!mask || mask.hidden) return;
  mask.hidden = true;
  lfDlgRow = null;
  lfEl("lf-dlg-body").innerHTML = "";      // 不留上一条的字，读屏也不会念到旧内容
  document.body.style.overflow = lfDlgOverflow || "";
  const back = lfDlgFrom;
  lfDlgFrom = null;
  // 弹窗开着时列表可能已经重渲染（提交申请后会 loadList），那张卡片
  //   可能已经不在文档里，`focus()` 会静默失败、焦点掉回 body。落到列表容器上，
  //   键盘用户至少还在同一区域。
  if (back && back.isConnected && typeof back.focus === "function") {
    back.focus();
  } else {
    const list = lfEl("lf-list");
    if (list) list.focus();
  }
}

/* 缩略图点击 → 灯箱。返回 true 表示这一下已经被图片吃掉，不再开详情。
 @param {MouseEvent} ev
 @param {Element} scope 图片所在的容器（列表 / 详情小窗）
*/
function openPhotoFrom(ev, scope) {
  const t = ev.target;
  if (!(t instanceof Element)) return false;
  const ph = t.closest("[data-photo]");
  if (!ph || !scope.contains(ph)) return false;
  const card = ph.closest("[data-id]");
  const row = card ? lfFindRow(Number(card.getAttribute("data-id"))) : lfDlgRow;
  const urls = row && Array.isArray(row.images) ? row.images : [];
  if (!urls.length) return false;
  openLightbox(urls, Number(ph.getAttribute("data-photo")) || 0);
  return true;
}

/**
 * 卡片整块可点。**先看 [data-act]**：卡里还有「标记已解决 / 删除」，
 * 那两颗按钮不能顺带把详情也打开。图片另走灯箱，同样跳过。
 */
function bindDetail(box) {
  if (!box) return;
  const pick = (ev) => {
    const t = ev.target;
    if (!(t instanceof Element)) return null;
    if (t.closest("[data-act], a, button")) return null;
    const card = t.closest(".lf-item, .lf-mine-item");
    if (!card) return null;
    return lfFindRow(Number(card.getAttribute("data-id")));
  };
  box.addEventListener("click", (ev) => {
    if (openPhotoFrom(ev, box)) return;
    const row = pick(ev);
    if (row) openDetail(row);
  });
  box.addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter" && ev.key !== " ") return;
    const row = pick(ev);
    if (!row) return;
    ev.preventDefault();                    // 空格不要把页面往下滚
    openDetail(row);
  });
}

function bindDialog() {
  const mask = lfEl("lf-dlg");
  if (!mask) return;
  mask.addEventListener("click", (ev) => {
    const t = ev.target;
    if (t === mask) { closeDetail(); return; }
    if (t instanceof Element && t.closest("[data-dlg-close], .lf-dlg-x")) closeDetail();
  });
  document.addEventListener("keydown", (ev) => {
    if (mask.hidden) return;
    if (ev.key === "Escape") { ev.preventDefault(); closeDetail(); return; }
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
  // 认领区块是打开详情时才生成的，事件只能委托到容器上；
  // 详情里的大图也走这条委托（图片是 button[data-photo]，里面没有 data-id）。
  const body = lfEl("lf-dlg-body");
  if (body) body.addEventListener("click", (ev) => {
    if (openPhotoFrom(ev, body)) return;
    onClaimClick(ev);
  });
}

/* ---------- 认领申请 ----------
*/
/* 这一块补的是「看到启事之后能做什么」。

 后端只做一件事：申请人先交自己的联系方式，发布者通过之后才把自己的
 联系方式放回来（见 routers/lostfound.py 的 `to_claim_out`）。
 前端要保证的是三方在同一个位置看到**各自该看的东西**：
   · 发布者 -> 「N 人申请」+ 名单，带通过 / 婉拒；
   · 申请人 -> 自己的进度；通过后给出对方联系方式；
   · 旁观者 -> 一个「我要认领」，点开在**原位**展开表单。

 表单为什么内联展开、不另开一个 dialog：两层遮罩的 Esc 处理和焦点
   归还很难写对，详情小窗本来就够高。原位替换只需要管一个焦点。
*/

function lfClaimBoxHtml(x) {
  const closed = x.status === "closed";
  const claim = x.myClaim || "";

  // ---- 发布者：谁申请了 ----
  if (x.mine) {
    const n = Number(x.claimCount) || 0;
    const done = Number(x.handledCount) || 0;
    if (!n) {
      // 处理完的申请不能"就此消失"：只数待处理时
      //   婉拒完最后一份，发布者看到的是「还没有人申请」，而申请人那边
      //   实际写着「对方婉拒了」—— 两边对不上账。
      if (done) {
        return closed
          ? `<p class="lf-claim-note muted">这条已经解决了，${done} 份申请都处理完了。</p>`
          : `<p class="lf-claim-note muted">已经处理过 ${done} 份申请（被婉拒的不能再申请）。</p>`;
      }
      return closed
        ? `<p class="lf-claim-note muted">这条已经标记解决了。</p>`
        : `<p class="lf-claim-note muted">还没有人申请。审核通过后别人才能看到这条。</p>`;
    }
    return `
      <div class="lf-claim-box" data-claim-item="${x.id}">
        <div class="lf-claim-head">
          <b>${n} 人想认领</b>
          <span class="muted">看完线索再决定，别只看名字${done ? `（另有 ${done} 份已处理）` : ""}</span>
        </div>
        <button class="btn ghost sm" type="button" data-act="claim-list">查看这 ${n} 份申请</button>
        <div class="lf-claim-list" id="lf-claim-list-${x.id}"></div>
      </div>`;
  }

  // ---- 申请人：系统的进度 ----
  if (claim === "accepted") {
    return `
      <div class="lf-claim-box is-ok">
        <p><b>对方通过了你的认领。</b>按上面的联系方式约个时间，当面把东西还回来。</p>
      </div>`;
  }
  if (claim === "applied") {
    return `
      <div class="lf-claim-box" data-claim-item="${x.id}">
        <p class="muted">已提交认领申请，等对方确认。通过之后这里会出现对方的联系方式。</p>
        <button class="btn ghost sm" type="button" data-act="claim-withdraw"
                data-claim-id="${Number(x.myClaimId) || 0}">撤回申请</button>
      </div>`;
  }
  if (claim === "rejected") {
    return `
      <div class="lf-claim-box">
        <p class="muted">对方婉拒了你的申请。如果确认东西是你的，
        可以当面说明，或者找管理员帮忙对一下。</p>
      </div>`;
  }

  // ---- 旁观者：发起申请 ----
  if (closed) {
    return `<p class="lf-claim-note muted">这条已经解决了，不用再申请。</p>`;
  }
  return `
    <div class="lf-claim-box" data-claim-item="${x.id}">
      <p class="lf-claim-intro">觉得是你的？写一句只有失主才知道的细节，再留个联系方式 ——
        对方确认后才看得到，公告板上不会显示。</p>
      <div id="lf-claim-slot-${x.id}">
        <button class="btn sm" type="button" data-act="claim-open">我要认领</button>
      </div>
    </div>`;
}

function lfClaimFormHtml(itemId) {
  return `
    <div class="lf-claim-form">
      <label for="lf-claim-msg">东西有什么特征，或者你什么时候看到的</label>
      <textarea id="lf-claim-msg" rows="2" maxlength="200"
                placeholder="颜色、品牌、有没有磕碰或划痕，里面还放着什么…"></textarea>
      <label for="lf-claim-contact">你的联系方式</label>
      <input id="lf-claim-contact" maxlength="64" autocomplete="off"
             placeholder="微信号 / 手机号" />
      <p class="lf-contact-tip muted">只给这条启事的发布者看，不会出现在公告板上。</p>
      <div class="lf-claim-actions">
        <button class="btn sm" type="button" data-act="claim-submit" data-id="${itemId}">提交申请</button>
        <button class="btn ghost sm" type="button" data-act="claim-cancel">取消</button>
      </div>
      <p class="lf-claim-err" hidden></p>
    </div>`;
}

/** 发布者看到的单份申请：名字、线索、联系方式、通过 / 婉拒 */
function lfClaimRowHtml(c) {
  const st = c.status || "applied";
  return `
    <div class="lf-claim-row is-${st}">
      <div class="lf-claim-row-top">
        <b>${escapeHtml(c.username || "同学")}</b>
        <span class="lf-claim-state is-${st}">${escapeHtml(c.statusLabel || "等待确认")}</span>
      </div>
      <p class="lf-claim-msg">${escapeHtml(c.message || "")}</p>
      <p class="lf-claim-contact">联系方式：${escapeHtml(c.contact || "没留")}</p>
      ${st === "applied" ? `
        <div class="lf-actions">
          <button class="btn sm" type="button" data-act="claim-pass"
                  data-claim-id="${c.id}">是我的，通过</button>
          <button class="btn ghost sm" type="button" data-act="claim-no"
                  data-claim-id="${c.id}">不是我的</button>
        </div>` : ""}
    </div>`;
}

async function onClaimClick(ev) {
  const t = ev.target;
  if (!(t instanceof Element)) return;
  const btn = t.closest("[data-act]");
  if (!btn) return;
  const act = btn.getAttribute("data-act") || "";
  if (!act.startsWith("claim-")) return;

  const box = btn.closest("[data-claim-item]");
  const itemId = box ? Number(box.getAttribute("data-claim-item")) : 0;

  if (act === "claim-open") {
    const slot = lfEl(`lf-claim-slot-${itemId}`);
    if (!slot) return;
    slot.innerHTML = lfClaimFormHtml(itemId);
    const ta = lfEl("lf-claim-msg");
    if (ta) ta.focus();
    announce("展开认领申请表单");
    return;
  }

  if (act === "claim-cancel") {
    const slot = lfEl(`lf-claim-slot-${itemId}`);
    if (!slot) return;
    slot.innerHTML = `<button class="btn sm" type="button" data-act="claim-open">我要认领</button>`;
    announce("收起认领申请表单");
    return;
  }

  if (act === "claim-submit") {
    const form = btn.closest(".lf-claim-form");
    const errEl = form ? form.querySelector(".lf-claim-err") : null;
    const msgEl = lfEl("lf-claim-msg");
    const ctEl = lfEl("lf-claim-contact");
    const message = msgEl ? msgEl.value.trim() : "";
    const contact = ctEl ? ctEl.value.trim() : "";
    // 客户端先挡一道，服务端才是边界（同一条规则写两遍是故意的）
    const bad = message.length < 4
      ? "写一句线索（至少 4 个字），对方才好判断是不是自己的"
      : (!contact ? "留个联系方式，对方确认后才能找到你" : "");
    if (bad) {
      if (errEl) { errEl.textContent = bad; errEl.hidden = false; }
      const focusEl = message.length < 4 ? msgEl : ctEl;
      if (focusEl) focusEl.focus();
      return;
    }
    btn.disabled = true;
    btn.textContent = "提交中…";
    try {
      await api(`/lostfound/${itemId}/claims`, {
        method: "POST", body: { message, contact },
      });
      const row = lfFindRow(itemId);
      if (row) row.myClaim = "applied";
      const holder = btn.closest(".lf-claim-box");
      if (holder) {
        holder.classList.add("is-ok");
        holder.innerHTML = `<p><b>已提交。</b>对方通过后，这里会出现他的联系方式。</p>`;
      }
      announce("已提交认领申请，等对方确认");
      loadList();
      loadMyClaims();
    } catch (e) {
      btn.disabled = false;
      btn.textContent = "提交申请";
      if (errEl) {
        errEl.textContent = /** @type {Error} */ (e).message || "提交失败，请稍后重试";
        errEl.hidden = false;
      }
    }
    return;
  }

  if (act === "claim-withdraw") {
    const cid = Number(btn.getAttribute("data-claim-id") || 0);
    if (!cid) return;
    btn.disabled = true;
    try {
      await api(`/lostfound/claims/${cid}`, { method: "DELETE" });
      const row = lfFindRow(itemId);
      if (row) { row.myClaim = ""; row.myClaimId = 0; }
      const holder = btn.closest(".lf-claim-box");
      if (holder) {
        holder.classList.remove("is-ok");
        holder.innerHTML = `
          <p class="lf-claim-intro">已撤回。觉得是你的，可以重新申请。</p>
          <div id="lf-claim-slot-${itemId}">
            <button class="btn sm" type="button" data-act="claim-open">我要认领</button>
          </div>`;
      }
      announce("已撤回认领申请");
      loadList();
      loadMyClaims();
    } catch (e) {
      btn.disabled = false;
      // 只调 announce()（.sr-only + aria-live）时**屏幕上看不见**，
      //   会以为没点上、反复点。toast 内部已经播报，不要再调 announce。
      toast("撤回失败：" + (/** @type {Error} */ (e).message || "请稍后重试"), "error");
    }
    return;
  }

  if (act === "claim-list") {
    const listEl = lfEl(`lf-claim-list-${itemId}`);
    if (!listEl) return;
    btn.disabled = true;
    listEl.innerHTML = `<p class="muted">正在取申请…</p>`;
    try {
      const rows = await api(`/lostfound/${itemId}/claims`);
      const arr = Array.isArray(rows) ? rows : [];
      listEl.innerHTML = arr.length
        ? arr.map(lfClaimRowHtml).join("")
        : `<p class="muted">还没有人申请。</p>`;
      btn.hidden = true;
      announce(`这条启事有 ${arr.length} 份认领申请`);
    } catch (e) {
      listEl.innerHTML = `<p class="muted">取不到申请：${
        escapeHtml(/** @type {Error} */ (e).message || "请稍后重试")}</p>`;
      btn.disabled = false;
    }
    return;
  }

  if (act === "claim-pass" || act === "claim-no") {
    const cid = Number(btn.getAttribute("data-claim-id") || 0);
    if (!cid) return;
    const pass = act === "claim-pass";
    btn.disabled = true;
    try {
      await api(`/lostfound/claims/${cid}`, {
        method: "PATCH", body: { status: pass ? "accepted" : "rejected" },
      });
      // 重新取一遍名单：同一行里「通过 / 婉拒」两颗按钮要一起消失
      const rows = await api(`/lostfound/${itemId}/claims`);
      const listEl = lfEl(`lf-claim-list-${itemId}`);
      if (listEl) {
        listEl.innerHTML = (Array.isArray(rows) ? rows : []).map(lfClaimRowHtml).join("");
      }
      announce(pass ? "已通过这份申请，对方能看到你的联系方式了" : "已婉拒这份申请");
      loadList();
      loadMine();
    } catch (e) {
      btn.disabled = false;
      toast("处理失败：" + (/** @type {Error} */ (e).message || "请稍后重试"), "error");
    }
  }
}

/* ---------- 系统发出的认领 ----------
*/

function myClaimHtml(c) {
  const st = c.status || "applied";
  const kind = c.itemKind === "found" ? "found" : "lost";
  return `
    <article class="lf-myclaim is-${st}">
      <div class="lf-myclaim-top">
        <span class="lf-badge lf-badge-${kind}">${kind === "found" ? "拾获" : "寻物"}</span>
        <b class="lf-myclaim-title">${escapeHtml(c.itemTitle || "")}</b>
        <span class="lf-claim-state is-${st}">${escapeHtml(c.statusLabel || "等待确认")}</span>
      </div>
      <p class="lf-myclaim-meta muted">${escapeHtml(lfTime(c.createdAt))}${
        c.itemPlace ? " · " + escapeHtml(c.itemPlace) : ""}</p>
      <p class="lf-myclaim-msg">${escapeHtml(c.message || "")}</p>
      ${st === "accepted" && c.ownerContact
        ? `<p class="lf-myclaim-contact">对方联系方式：${escapeHtml(c.ownerContact)}</p>`
        : `<p class="lf-myclaim-contact muted">${
            st === "rejected" ? "对方婉拒了这份申请"
              : st === "applied" ? "等对方确认后，这里会出现他的联系方式"
                : "对方没留联系方式"}</p>`}
    </article>`;
}

function renderMyClaims() {
  const box = lfEl("lf-myclaims-list");
  if (!box) return;
  if (!getToken()) {
    box.innerHTML = `<p class="muted">登录后才能看自己发出过的申请。</p>`;
    return;
  }
  if (!lfMyClaimRows.length) {
    box.innerHTML = `<p class="muted lf-mine-empty">还没申请过。看到和自己丢的东西对得上，点开那条申请认领。</p>`;
    return;
  }
  box.innerHTML = lfMyClaimRows.map(myClaimHtml).join("");
}

async function loadMyClaims() {
  const box = lfEl("lf-myclaims-list");
  if (!box) return;
  if (!getToken()) { renderMyClaims(); return; }
  try {
    const rows = await api("/lostfound/my-claims");
    lfMyClaimRows = Array.isArray(rows) ? rows : [];
    renderMyClaims();
  } catch (e) {
    box.innerHTML = `<p class="muted">取不到自己的申请：${
      escapeHtml(/** @type {Error} */ (e).message || "请稍后重试")}</p>`;
  }
}

/* ---------- 公告板事件：关 / 删 ---------- */

lfEl("lf-list").addEventListener("click", async (ev) => {
  const btn = /** @type {HTMLElement} */ (ev.target).closest("[data-act]");
  if (!btn) return;
  const act = btn.getAttribute("data-act");
  if (act === "go-post") {
    setTab("post", { focus: true });
    return;
  }
  if (act === "clear-q") {
    clearSearch();
    return;
  }
  const card = btn.closest(".lf-item");
  if (!card) return;
  const id = Number(card.getAttribute("data-id"));

  if (act === "toggle") {
    const row = lfRows.find((x) => Number(x.id) === id);
    if (!row) return;
    const next = row.status === "closed" ? "open" : "closed";
    btn.setAttribute("disabled", "disabled");
    try {
      await api(`/lostfound/${id}`, { method: "PATCH", body: { status: next } });
      // toast 内部已经 announce()，这里再播一次读屏会连听两遍
      toast(next === "closed" ? "已标记为「已解决」" : "已重新打开", "ok");
      await Promise.all([loadList(), loadMine()]);
    } catch (e) {
      toast(/** @type {Error} */ (e).message || "改不了状态，请稍后重试", "error");
    } finally {
      btn.removeAttribute("disabled");
    }
    return;
  }

  if (act === "del") {
    // 两次点击：第一下只把字改成「确认删除」，**不发请求**。
    if (lfDeleting !== id) {
      lfDeleting = id;
      if (lfDeletingTimer) clearTimeout(lfDeletingTimer);
      lfDeletingTimer = setTimeout(() => { lfDeleting = 0; renderList(); }, 3000);
      renderList();
      return;
    }
    lfDeleting = 0;
    if (lfDeletingTimer) clearTimeout(lfDeletingTimer);
    btn.setAttribute("disabled", "disabled");
    try {
      await api(`/lostfound/${id}`, { method: "DELETE" });
      toast("已删除", "ok");
      await Promise.all([loadList(), loadMine()]);
    } catch (e) {
      toast(/** @type {Error} */ (e).message || "删除失败，请稍后重试", "error");
      btn.removeAttribute("disabled");
    }
  }
});

/* 地址栏里的 hash 被人手动改 / 从别处链进来时（同一文档内只换 hash 不会刷新页面），
   也要跟着切板块。没有这一条，`#post` 只有在首次加载时才生效。 */
window.addEventListener("hashchange", () => {
  const want = lfTabFromHash();
  if (want !== lfTab) setTab(want);
});

/* ---------- 筛选 ---------- */

lfEl("lf-show-closed").addEventListener("change", (ev) => {
  lfShowClosed = /** @type {HTMLInputElement} */ (ev.target).checked;
  loadList();
});

document.querySelectorAll("[data-kind]").forEach((b) => {
  b.addEventListener("click", () => {
    lfKind = b.getAttribute("data-kind") || "";
    document.querySelectorAll("[data-kind]").forEach((x) => {
      x.classList.toggle("btn-on", x === b);
    });
    loadList();
  });
});

/* 搜索：停 250ms 再发请求，逐字发等于把公告板刷成压力测试 */
const lfQInput = /** @type {HTMLInputElement|null} */ (lfEl("lf-q"));
const lfQX = /** @type {HTMLButtonElement|null} */ (lfEl("lf-q-clear"));
let lfQTimer = 0;

/** 有字才露出 ✕：空框挂一颗清空按钮只会让人以为点得动 */
function syncSearchX() {
  if (lfQX) lfQX.hidden = !(lfQInput && lfQInput.value);
}

/** 清空搜索：输入框、状态、列表一起回到不筛选的形态 */
function clearSearch() {
  lfQ = "";
  if (lfQTimer) clearTimeout(lfQTimer);
  if (lfQInput) {
    lfQInput.value = "";
    lfQInput.focus();
  }
  syncSearchX();
  loadList();
}

function applyQ(raw) {
  const next = String(raw || "").replace(/\s+/g, " ").trim().slice(0, 32);
  if (next === lfQ) return;
  lfQ = next;
  loadList();
}

if (lfQInput) {
  lfQInput.addEventListener("input", () => {
    syncSearchX();
    if (lfQTimer) clearTimeout(lfQTimer);
    lfQTimer = setTimeout(() => applyQ(lfQInput.value), 250);
  });
  lfQInput.addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape" || !lfQInput.value) return;
    ev.preventDefault();
    clearSearch();
  });
  if (lfQX) lfQX.addEventListener("click", clearSearch);
  syncSearchX();
}

/* ---------- 图片：选择 / 上传 / 预览 ---------- */

function lfFileError(file) {
  if (!/^image\/(jpeg|png|gif|webp)$/.test(file.type || "")) {
    return "只支持 jpg / png / gif / webp";
  }
  if (file.size > 3 * 1024 * 1024) return "单张不能超过 3 MB";
  return "";
}

function renderThumbs() {
  const box = lfEl("lf-thumbs");
  if (!box) return;
  box.innerHTML = lfImages.map((it, i) => {
    const src = it.url || it.localUrl || "";
    return `<div class="lf-thumb${it.url ? "" : " is-loading"}">
      ${src ? `<img src="${escapeHtml(src)}" alt="已选图片 ${i + 1}" />` : ""}
      ${it.url ? "" : `<span class="lf-thumb-cover">${it.error ? "上传失败" : "上传中…"}</span>`}
      <button type="button" class="lf-thumb-x" data-rm="${i}" aria-label="移除第 ${i + 1} 张图片">×</button>
    </div>`;
  }).join("");
  const recogBtn = lfEl("lf-recog-btn");
  if (recogBtn) recogBtn.hidden = !lfImages.some((x) => x.url);
}

async function uploadOne(item) {
  try {
    const base = await resolveApiBase();
    const fd = new FormData();
    fd.append("file", item.file, item.file.name || "photo");
    const token = getToken() || "";
    const res = await fetch(base + "/lostfound/images", {
      method: "POST",
      headers: { "X-Campus-Token": token, "Authorization": "Bearer " + token },
      body: fd,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "上传失败");
    item.url = data.url || "";
    item.error = "";
    renderThumbs();
    // 这一批都传完了再一起认（三张图各看一遍，见 runRecognize）
    lfMaybeAutoRecognize();
  } catch (e) {
    item.error = /** @type {Error} */ (e).message || "上传失败";
    renderThumbs();
    lfMaybeAutoRecognize();        // 剩下传成功的那些也要认
    toast("图片上传失败：" + item.error, "error");
  }
}

lfEl("lf-image-input").addEventListener("change", (ev) => {
  const input = /** @type {HTMLInputElement} */ (ev.target);
  const picked = Array.from(input.files || []);
  input.value = "";                      // 允许再次选同一个文件
  if (!picked.length) return;

  const room = 3 - lfImages.length;
  if (room <= 0) return toast("最多放 3 张图片", "info");
  if (picked.length > room) toast(`最多 3 张，这次只收前 ${room} 张`, "info");

  const added = [];
  for (const file of picked.slice(0, room)) {
    const bad = lfFileError(file);
    if (bad) { toast(`${file.name || "这张图"}：${bad}`, "error"); continue; }
    added.push({ file, localUrl: URL.createObjectURL(file), url: "", error: "" });
  }
  if (!added.length) return;
  lfImages.push(...added);
  renderThumbs();
  added.forEach((it) => uploadOne(it));
});

lfEl("lf-thumbs").addEventListener("click", (ev) => {
  const btn = /** @type {HTMLElement} */ (ev.target).closest("[data-rm]");
  if (!btn) return;
  const i = Number(btn.getAttribute("data-rm"));
  const [gone] = lfImages.splice(i, 1);
  if (gone && gone.localUrl) URL.revokeObjectURL(gone.localUrl);
  // 图删光了：这轮识别作废，再把「自动认一次」的闸门打开
  // （不复位时，删掉重传的新图不会自动认）
  if (!lfImages.length) {
    lfAutoRecognized = false;
    lfRecog = null;
    lfRecogSnap = null;
    renderRecog();
  }
  renderThumbs();
});

/* ---------- AI 识别 ----------
*/
/* ## 为什么不「认完直接写进输入框」
 原因不在模型，在交互：
   ① 只填空着的格子 —— 先打了标题再传图的人，认完一个字都不变；
   ② 认错了要手删，认对了也只是一行 12.5px 的灰字，看不出发生过什么。
 所以用一张卡片：AI 说像什么 + ［填进表单］［我自己写］，填了还能撤销。

 ## 多图一起认
 三张图（全景 / 细节 / 标签）分别送模型，标题取第一张认出来的（主图），
 描述去重后拼起来。串行发请求：限流是 8 次/分钟，三张够用，
 并发反而容易被 429。
*/

/** 当前这轮识别：null 没认过 / {busy} / {ok} / {ok:false} */
/** @type {any} */
let lfRecog = null;
/** 点「填进表单」之前的原文，供撤销 */
/** @type {{title: string, detail: string}|null} */
let lfRecogSnap = null;

/** 描述合并上限：表单允许 300，但三张图各写一句会很啰嗦 */
const RECOG_MAX_DETAIL = 120;

/** 已上传成功的图（最多 3 张，与发布上限一致） */
function lfUrls() {
  return lfImages.map((x) => x.url).filter(Boolean).slice(0, 3);
}

/** 多张图的描述合并：完全重复 / 互相包含的只留一条 */
function recogMergeDetail(list) {
  /** @type {string[]} */
  const out = [];
  for (const raw of list) {
    const t = String(raw || "").trim();
    if (!t) continue;
    if (out.some((o) => o.includes(t) || t.includes(o))) continue;
    out.push(t);
  }
  return out.join("；").slice(0, RECOG_MAX_DETAIL);
}

function renderRecog() {
  const box = lfEl("lf-recog");
  if (!box) return;
  if (!lfRecog) { box.hidden = true; box.innerHTML = ""; return; }
  box.hidden = false;
  box.innerHTML = recogCardHtml();
  hydrateIcons();
}

function recogCardHtml() {
  const r = lfRecog;
  if (r.busy) {
    const n = r.total > 1 ? `第 ${Math.min(r.done + 1, r.total)}/${r.total} 张` : "这张图";
    return `<div class="lf-recog-card is-busy">
      <p class="lf-recog-lead">AI 正在看${n}…</p>
    </div>`;
  }
  if (!r.ok) {
    return `<div class="lf-recog-card is-failed">
      <p class="lf-recog-lead">${escapeHtml(r.reason || "这张图没认出来")}</p>
      <p class="lf-recog-note">照片已经存好了，自己写一句也行。</p>
      <div class="lf-recog-acts">
        <button class="btn ghost sm" type="button" data-recog="skip">我自己写</button>
      </div>
    </div>`;
  }

  const titleEl = /** @type {HTMLInputElement} */ (lfEl("lf-title"));
  const detailEl = /** @type {HTMLTextAreaElement} */ (lfEl("lf-detail"));
  const hasTitle = !!titleEl.value.trim();
  const hasDetail = !!detailEl.value.trim();
  /** 两格都写满了 → 主按钮变成「换成 AI 写的」（会覆盖，但可以撤销） */
  const full = hasTitle && hasDetail;
  const more = r.count > 1 ? `（${r.count} 张图一起看的）` : "";

  if (r.applied) {
    return `<div class="lf-recog-card is-done">
      <p class="lf-recog-lead">
        <span class="lf-recog-tag">AI 写的</span>像是「<b>${escapeHtml(r.title)}</b>」
        ${r.filled.length ? `已填进${r.filled.join("和")}` : ""}${escapeHtml(more)}
      </p>
      ${r.detail ? `<p class="lf-recog-sub">${escapeHtml(r.detail)}</p>` : ""}
      <div class="lf-recog-acts">
        <button class="btn ghost sm" type="button" data-recog="undo">撤销，恢复我写的</button>
      </div>
    </div>`;
  }

  return `<div class="lf-recog-card">
    <p class="lf-recog-lead">
      <span class="lf-recog-tag">AI 看图</span>像是「<b>${escapeHtml(r.title)}</b>」${escapeHtml(more)}
    </p>
    ${r.detail ? `<p class="lf-recog-sub">${escapeHtml(r.detail)}</p>` : ""}
    ${full ? `<p class="lf-recog-note">你已经写了标题和补充，点「换成 AI 写的」会覆盖它们。</p>` : ""}
    <div class="lf-recog-acts">
      <button class="btn sm" type="button" data-recog="${full ? "replace" : "use"}">
        ${full ? "换成 AI 写的" : "填进表单"}
      </button>
      <button class="btn ghost sm" type="button" data-recog="skip">我自己写</button>
    </div>
  </div>`;
}

/**
 * 把识别结果写进表单。
 * @param {boolean} replace true = 连已经写了的格子一起换掉
 */
function recogFill(replace) {
  if (!lfRecog || !lfRecog.ok) return;
  const titleEl = /** @type {HTMLInputElement} */ (lfEl("lf-title"));
  const detailEl = /** @type {HTMLTextAreaElement} */ (lfEl("lf-detail"));
  lfRecogSnap = { title: titleEl.value, detail: detailEl.value };
  const filled = [];
  if (!titleEl.value.trim() || replace) {
    titleEl.value = lfRecog.title;
    filled.push("标题");
  }
  if (lfRecog.detail && (!detailEl.value.trim() || replace)) {
    detailEl.value = lfRecog.detail;
    filled.push("补充");
  }
  lfRecog.applied = true;
  lfRecog.filled = filled;
  renderRecog();
  announce(filled.length ? `已把 AI 的识别结果填进${filled.join("和")}` : "没有可填的格子");
  if (!filled.length) toast("这两个格子你都已经写了", "info");
}

function recogUndo() {
  if (!lfRecogSnap || !lfRecog) return;
  /** @type {HTMLInputElement} */ (lfEl("lf-title")).value = lfRecogSnap.title;
  /** @type {HTMLTextAreaElement} */ (lfEl("lf-detail")).value = lfRecogSnap.detail;
  lfRecogSnap = null;
  lfRecog.applied = false;
  lfRecog.filled = [];
  renderRecog();
  announce("已撤销，恢复成你原来写的内容");
}

function recogSkip() {
  lfRecog = null;
  lfRecogSnap = null;
  renderRecog();
  const titleEl = /** @type {HTMLInputElement} */ (lfEl("lf-title"));
  if (!titleEl.value.trim()) titleEl.focus();
  announce("已收起 AI 识别结果");
}

lfEl("lf-recog").addEventListener("click", (ev) => {
  const t = ev.target;
  if (!(t instanceof Element)) return;
  const btn = t.closest("[data-recog]");
  if (!btn) return;
  const act = btn.getAttribute("data-recog");
  if (act === "use") recogFill(false);
  else if (act === "replace") recogFill(true);
  else if (act === "undo") recogUndo();
  else if (act === "skip") recogSkip();
});

/**
 * 逐张识别并合并。三张串行，任何一张失败都不影响其他张。
 * @param {string[]} urls 已上传成功的图片地址
 * @param {boolean} [auto] 是不是上传后自动触发（决定第一句提示语）
 */
async function runRecognize(urls, auto = false) {
  const list = (Array.isArray(urls) ? urls : [urls]).filter(Boolean).slice(0, 3);
  if (lfRecognizing || !list.length) return;
  const gen = lfGen;
  const btn = /** @type {HTMLButtonElement|null} */ (lfEl("lf-recog-btn"));
  lfRecognizing = true;
  lfRecogSnap = null;
  lfRecog = { busy: true, done: 0, total: list.length };
  renderRecog();
  if (btn) { btn.disabled = true; btn.textContent = "识别中…"; }

  try {
    /** @type {any[]} */
    const hits = [];
    let reason = "";
    for (let i = 0; i < list.length; i++) {
      // 表单已经提交过一轮了：这批结果属于上一张图，不能再画进新表单
      if (gen !== lfGen) return;
      lfRecog = { busy: true, done: i, total: list.length };
      renderRecog();
      /** @type {any} */
      let r = null;
      try {
        r = await api("/lostfound/recognize", { method: "POST", body: { url: list[i] } });
      } catch (e) {
        reason = reason || (/** @type {Error} */ (e).message || "");
      }
      if (gen !== lfGen) return;
      if (r && r.ok && r.title) hits.push(r);
      else if (!reason && r && r.reason) reason = r.reason;
    }

    if (!hits.length) {
      lfRecog = { ok: false, reason: reason || "这几张图都没看出明显的物品" };
      renderRecog();
      announce("AI 没认出图里的物品，可以自己写");
      return;
    }
    lfRecog = {
      ok: true,
      title: hits[0].title,                       // 第一张通常是主图，标题以它为准
      detail: recogMergeDetail(hits.map((x) => x.detail)),
      count: hits.length,
      filled: [],
      applied: false,
    };
    renderRecog();
    announce(`AI 看图，像是${hits[0].title}`);
  } finally {
    lfRecognizing = false;
    if (btn) { btn.disabled = false; btn.textContent = "重新识别"; }
  }
}

lfEl("lf-recog-btn").addEventListener("click", () => {
  const urls = lfUrls();
  if (!urls.length) return toast("先选一张图片", "info");
  runRecognize(urls, false);
});

/**
 * 等这一批图都传完了再自动认一次（三张一起看）。
 * 只在上传回调里调 —— 少一张还在传就等，别认了半批。
 */
function lfMaybeAutoRecognize() {
  if (lfAutoRecognized || !lfImages.length) return;
  if (lfImages.some((x) => !x.url && !x.error)) return;   // 还有在传的
  const urls = lfUrls();
  if (!urls.length) return;
  lfAutoRecognized = true;
  runRecognize(urls, true);
}

/* ---------- 发布 ---------- */

lfEl("lf-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  if (!getToken()) {
    toast("登录后才能发布", "info");
    location.href = "login.html";
    return;
  }

  const title = (/** @type {HTMLInputElement} */ (lfEl("lf-title")).value || "").trim();
  const place = (/** @type {HTMLInputElement} */ (lfEl("lf-place")).value || "").trim();
  const detail = (/** @type {HTMLTextAreaElement} */ (lfEl("lf-detail")).value || "").trim();
  const contact = (/** @type {HTMLInputElement} */ (lfEl("lf-contact")).value || "").trim();
  const kindEl = /** @type {HTMLInputElement|null} */ (
    document.querySelector('input[name="lf-kind"]:checked'));
  const kind = kindEl ? kindEl.value : "lost";

  if (title.length < 2) return toast("写一下丢了 / 捡到了什么（至少 2 个字）", "error");
  if (!place) return toast("写个地点，别人才能知道去哪儿找", "error");
  if (lfImages.some((x) => x.error)) {
    return toast("有一张图片没上传成功，点缩略图右上角的 × 移除后再发", "error");
  }
  if (lfImages.some((x) => !x.url)) return toast("图片还在上传，等一两秒再发", "info");
  const imgs = lfImages.map((x) => x.url).filter(Boolean);

  const btn = /** @type {HTMLButtonElement} */ (lfEl("lf-submit"));
  btn.disabled = true;
  btn.textContent = "提交中…";
  try {
    await api("/lostfound", { method: "POST", body: { kind, title, detail, place, contact, images: imgs } });
    toast("已提交，管理员审核通过后会出现在公告板", "ok");
    announce("已提交，等待管理员审核");
    /** @type {HTMLFormElement} */ (lfEl("lf-form")).reset();
    lfImages.forEach((x) => x.localUrl && URL.revokeObjectURL(x.localUrl));
    lfImages = [];
    lfAutoRecognized = false;
    lfRecog = null;
    lfRecogSnap = null;
    lfGen++;                      // 作废上一轮还在跑的识别
    renderThumbs();
    renderRecog();
    // 留在「发布」板块：新启事还没审核，切回公告板会看不到它。
    // 底下的「我的发布」会立刻多出一条带「未审核」标记的记录。
    await loadMine();
  } catch (e) {
    toast(/** @type {Error} */ (e).message || "发布失败，请稍后重试", "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "发到公告板";
  }
});

/* ---------- 系统的发布：关 / 删 ----------
*/

lfEl("lf-mine-list").addEventListener("click", async (ev) => {
  const btn = /** @type {HTMLElement} */ (ev.target).closest("[data-act]");
  if (!btn) return;
  const card = btn.closest(".lf-mine-item");
  if (!card) return;
  const id = Number(card.getAttribute("data-id"));
  const act = btn.getAttribute("data-act");

  if (act === "toggle") {
    const row = lfMineRows.find((x) => Number(x.id) === id);
    if (!row) return;
    const next = row.status === "closed" ? "open" : "closed";
    btn.setAttribute("disabled", "disabled");
    try {
      await api(`/lostfound/${id}`, { method: "PATCH", body: { status: next } });
      toast(next === "closed" ? "已标记为「已解决」" : "已重新打开", "ok");
      await Promise.all([loadMine(), loadList()]);
    } catch (e) {
      toast(/** @type {Error} */ (e).message || "改不了状态，请稍后重试", "error");
      btn.removeAttribute("disabled");
    }
    return;
  }

  if (act === "del") {
    if (lfMineDeleting !== id) {
      lfMineDeleting = id;
      if (lfMineDeletingTimer) clearTimeout(lfMineDeletingTimer);
      lfMineDeletingTimer = setTimeout(() => { lfMineDeleting = 0; renderMine(); }, 3000);
      renderMine();
      return;
    }
    lfMineDeleting = 0;
    if (lfMineDeletingTimer) clearTimeout(lfMineDeletingTimer);
    btn.setAttribute("disabled", "disabled");
    try {
      await api(`/lostfound/${id}`, { method: "DELETE" });
      toast("已删除", "ok");
      await Promise.all([loadMine(), loadList()]);
    } catch (e) {
      toast(/** @type {Error} */ (e).message || "删除失败，请稍后重试", "error");
      btn.removeAttribute("disabled");
    }
  }
});

/* ---------- 启动 ---------- */

(async function start() {
  bindTabs();
  bindDialog();
  bindDetail(lfEl("lf-list"));
  bindDetail(lfEl("lf-mine-list"));
  setTab(lfTabFromHash(), { announce: false });
  const tip = lfEl("lf-form-tip");
  if (!getToken() && tip) {
    tip.innerHTML = '还没登录 —— <a href="login.html">登录后</a>就能发布。';
  } else if (tip) {
    tip.textContent = "发布后需要管理员审核，通过后才会出现在公告板。";
  }
  await Promise.all([loadList(), loadMine(), loadMyClaims()]);
})();
