// @ts-check
/* 学业规划 · 日程提醒子页
   ------------------------------------------------------------------
   这一页只做一件事：把「今天 / 明天」的安排列出来，并在临近上课时提醒。

   为什么从课表页拆出来：课表页的信息密度已经很高（表格 + 导入 + 核对），
   而「今天要上什么课」是**每天都会看**的高频需求，混在课表页里要滚动半天。
   拆成独立页之后，用户点一下就能看到，还能随手打开浏览器通知。

   依赖 planner-core.js（日期工具 / courses 状态 / loadTimetable / toast）。
   本文件必须在 core 之后引入。
   ================================================================== */

/**
 * 渲染「今天 / 明天」的课程清单。
 *
 * 注意这里**必须容忍 body 不存在**：本函数会被 core 的 refreshAllViews()
 * 按名字动态调用，如果哪天别的页面也碰巧定义了同名函数、或元素被改名，
 * 直接抛错会让整页停摆。所以先取元素、取不到就安静退出。
 */
function renderReminders() {
  const body = onEl("reminder-body");
  if (!body) return;

  const today = todayIso();
  const nowMin = nowMinutes();

  // 今天 / 明天各自的清单（按开始时间排序，无时间的排在最后）
  //
  // ★ 不能使用 `c.date === iso`：date 仅为该课程所属的某一天，
  //   课程实际**每周重复**（见 common.js 的 courseOnDate）。
  //   一条 date=周二、weeks="2-3,6-8周" 的课，第 7 周周二仍需上课。
  //   按 date 相等判断会导致提醒页与课表页结果不一致。
  const listOf = iso => coursesOnDate(courses, iso);

  const hasAny = listOf(today).length || listOf(isoOf(addDays(new Date(), 1))).length;

  if (!courses.length) {
    body.innerHTML = emptyHtml(
      "还没有时间表数据",
      "先去「时间表」页导入或手动添加课程，这里就会自动列出每天的上课安排。",
      "planner.html", "去添加时间表");
    return;
  }

  const tmr = addDays(new Date(), 1);
  body.innerHTML =
    dayBlockHtml(today, `今天（${DAYS[weekdayOf(today) - 1]} ${fmtMD(today)}）`, nowMin)
    + dayBlockHtml(isoOf(tmr), `明天（${DAYS[weekdayOf(isoOf(tmr)) - 1]} ${fmtMD(isoOf(tmr))}）`, nowMin)
    + (hasAny ? "" : `<p class="muted" style="margin-top:14px">
         你的时间表里还没有安排 —— 可能是课都在别的周次。去
         <a href="planner.html">时间表页</a> 看看是不是翻错周了。</p>`);
}

/** 一个「今天/明天」区块的 HTML。 */
function dayBlockHtml(iso, title, nowMin) {
  // ★ 口径与上面一致：走 common.js 的 coursesOnDate（星期 + 周次），
  //   不是 `c.date === iso`。别在这里另写一份过滤条件。
  const list = coursesOnDate(courses, iso);

  if (!list.length) {
    return `<div class="rem-day">
      <div class="rem-day-head"><span class="tag">${escapeHtml(title)}</span>
        <span class="muted">共 0 项</span></div>
      <p class="muted" style="margin:10px 0 0">没有安排，好好休息。</p></div>`;
  }

  const items = list.map(c => {
    const isAct = c.type === "activity";
    const start = toMin(c.start), end = toMin(c.end) || start;
    let badge = "";
    let cls = "";
    if (iso === todayIso()) {
      if (nowMin >= start && nowMin <= end) {
        cls = "now";
        badge = `<span class="rem-badge now">${isAct ? "进行中" : "正在上课"}</span>`;
      } else if (start - nowMin > 0 && start - nowMin <= 30) {
        cls = "soon";
        badge = `<span class="rem-badge soon">${isAct ? "即将开始" : `${start - nowMin} 分钟后上课`}</span>`;
      }
    }
    const where = [c.building, c.location].filter(Boolean).join(" ");
    // 有教学楼则提供「导航」入口；无楼名（体育、线上课等）时不提供，避免跳转落空。
    // 无教室信息时显示灰态「无教室」，表明数据缺失，而非按钮未渲染。
    const nav = c.building
      ? `<a class="rem-nav" href="nav.html?to=${encodeURIComponent(c.building)}"
            title="在地图上导航到${escapeHtml(c.building)}">导航</a>`
      : `<span class="rem-nav is-off" title="这门课没有登记教室">无教室</span>`;
    return `<div class="rem-item ${cls}">
      <div class="rem-time"><b>${escapeHtml(c.start || "—")}</b>
        <span>${escapeHtml(c.end || "")}</span></div>
      <div class="rem-main">
        <div class="rem-name">${escapeHtml(c.name || "（未命名）")}
          ${isAct ? '<span class="tag">活动</span>' : ""}${badge}</div>
        ${where ? `<div class="rem-where muted">${escapeHtml(where)}</div>` : ""}
      </div>
      ${nav}
    </div>`;
  }).join("");

  return `<div class="rem-day">
    <div class="rem-day-head"><span class="tag">${escapeHtml(title)}</span>
      <span class="muted">共 ${list.length} 项</span></div>
    <div class="rem-list">${items}</div></div>`;
}

/** 空态卡片（带一个去时间表页的按钮）。 */
function emptyHtml(title, desc, href, btn) {
  return `<div class="empty">
    <div class="e-ico" data-icon="inbox" data-icon-size="32"></div>
    <p><b>${escapeHtml(title)}</b></p>
    <p class="muted" style="margin:6px 0 14px">${escapeHtml(desc)}</p>
    ${href ? `<a class="btn" href="${href}">${escapeHtml(btn)}</a>` : ""}
  </div>`;
}

/** 当前时间的「分钟数」（0~1439）。 */
function nowMinutes() {
  const n = new Date();
  return n.getHours() * 60 + n.getMinutes();
}

/** 两个数字补零成 hh:mm。 */
function hhmmNow() {
  const n = new Date();
  return String(n.getHours()).padStart(2, "0") + ":" + String(n.getMinutes()).padStart(2, "0");
}

/**
 * 顶部「刷新」按钮。
 *
 * ★ 刷新必须重新取数，不能直接调用 `renderReminders()`：
 *   仅重画内存中的 courses 会得到相同 DOM，点击后页面无变化。
 *
 *   正确流程：重新请求时间表 → 渲染 → 给出明确反馈
 *   （带时分的「已刷新 15:01」，以区分本次与上次）。
 *
 *   刷新期间按钮 disabled 且文案改为「刷新中…」，既作为反馈，也避免连点
 *   导致并发请求返回顺序错乱、覆盖新数据。
 */
async function refreshReminder() {
  const btn = onEl("btn-refresh-reminder");
  if (btn) { btn.disabled = true; btn.textContent = "刷新中…"; }
  try {
    // loadTimetable 内部已经 refreshAllViews()（会调 renderReminders），
    // 这里再显式画一次，是为了以后 core 改了刷新范围也不会漏掉本页。
    await loadTimetable(true);
    renderReminders();
    const t = hhmmNow();
    // 说真话：没连上后端时 loadTimetable 会退到本地缓存，别报「已同步」
    toast(lastLoadSource === "local"
      ? `已刷新（${t}）· 没连上服务器，显示的是本地缓存`
      : `已刷新（${t}）`, lastLoadSource === "local" ? "error" : "ok");
  } catch (e) {
    console.error("[reminder] 刷新失败：", e);
    toast("刷新失败，请检查网络后重试", "error");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "刷新"; }
  }
}

/** Date + n 天（返回新对象，不改原值）。 */
function addDays(d, n) {
  const x = new Date(d);
  x.setDate(x.getDate() + n);
  return x;
}

/* ---------- 浏览器通知 ---------- */
/**
 * 每分钟检查一次「下一节课是不是 10 分钟内开始」，是就发一条系统通知。
 *
 * 注意：只有**用户手动点了按钮**才会启动这个轮询。
 * 不自动申请权限 —— 一进页面就弹权限框很容易被拒，拒了就再也开不了，
 * 不如让用户自己想开时再点。
 */
let notifyTimer = null;
let notifiedKeys = null;   // Set，记录已提醒过的「课程+时间」，避免重复推送

/**
 * 提醒开关是否处于「开启」状态。
 *
 * ⚠️ 不能只依据 `Notification.permission`：
 *
 * 浏览器权限为**站点级**，用户选择「允许」后即为永久的 "granted"。
 * 因此「权限已允许」≠「用户当前需要提醒」——用户可能已授权，
 * 但暂时不希望接收提醒。若只判断权限：
 *   · 关闭操作会再次进入 startNotifyLoop()，文案仍显示「通知已开启」，
 *     缺少关闭路径；
 *   · 按钮语义变为只能开启。
 *
 * 因此将「权限」与「开关意愿」分离：
 *   权限 granted  = 浏览器允许发送通知（点击按钮时申请）
 *   notifyEnabled = 用户当前是否需要提醒（点击按钮切换）
 */
let notifyEnabled = false;

/** 持久化开关状态，刷新或换页后仍为上次选择（按账号隔离）。 */
function notifyPrefKey() {
  const u = (typeof getUser === "function" && getUser()) || null;
  return "notify_on_" + ((u && u.id) || "guest");
}

function loadNotifyPref() {
  try { return localStorage.getItem(notifyPrefKey()) === "1"; } catch { return false; }
}

function saveNotifyPref(on) {
  try { localStorage.setItem(notifyPrefKey(), on ? "1" : "0"); } catch { /* 忽略 */ }
}

/** 把按钮文案/样式同步成当前开关状态。 */
function syncNotifyButton() {
  const btn = onEl("btn-notify");
  if (!btn) return;
  const on = notifyEnabled;
  btn.textContent = on ? "通知已开启（点击关闭）" : "开启通知";
  btn.classList.toggle("btn-on", on);
  btn.setAttribute("aria-pressed", on ? "true" : "false");
  btn.title = on ? "点击关闭上课提醒" : "点击开启上课提醒";
}

function toggleNotify() {
  if (!("Notification" in window)) return toast("当前浏览器不支持通知功能", "error");

  // ---- 已经开着 -> 这一次点击是「关掉」 ----
  if (notifyEnabled) {
    stopNotifyLoop();
    notifyEnabled = false;
    saveNotifyPref(false);
    syncNotifyButton();
    return toast("已关闭上课提醒", "ok");
  }

  // ---- 当前是关的 -> 尝试开启 ----
  if (Notification.permission === "granted") {
    enableNotify();
    return;
  }
  if (Notification.permission === "denied") {
    // 被拒之后浏览器**不会再弹框**，只能让用户去设置里改，这里必须说清楚
    return toast("通知权限已被拒绝，请在浏览器地址栏左侧的站点设置里手动允许", "error");
  }
  Notification.requestPermission().then(p => {
    if (p === "granted") {
      enableNotify();
    } else {
      toast("你拒绝了通知权限，可在浏览器设置中开启", "error");
    }
  });
}

/** 统一「开启成功」后的收尾（起轮询 + 记状态 + 刷按钮）。 */
function enableNotify() {
  startNotifyLoop();
  notifyEnabled = true;
  saveNotifyPref(true);
  syncNotifyButton();
  toast("已开启上课提醒", "ok");
}

function startNotifyLoop() {
  if (notifyTimer) return;
  checkUpcoming();
  notifyTimer = setInterval(checkUpcoming, 60 * 1000); // 每分钟检查
}

/** 停掉轮询。⚠️ 必须 clearInterval 并把句柄置空，
 *  否则 notifyTimer 留着旧句柄，下次 startNotifyLoop 会因为
 *  `if (notifyTimer) return` 直接返回，**再也开不起来**。 */
function stopNotifyLoop() {
  if (notifyTimer) {
    clearInterval(notifyTimer);
    notifyTimer = null;
  }
}

function checkUpcoming() {
  // 开关关着就什么都不做（哪怕权限是 granted）
  if (!notifyEnabled) return;
  if (!("Notification" in window) || Notification.permission !== "granted") return;
  if (!notifiedKeys) notifiedKeys = new Set();

  const nowMin = nowMinutes();
  const today = todayIso();
  courses.filter(c => c.date === today).forEach(c => {
    const diff = toMin(c.start) - nowMin;
    const key = (c._id || c.name) + "@" + c.date + "@" + c.start;
    if (diff > 0 && diff <= 10 && !notifiedKeys.has(key)) {
      notifiedKeys.add(key);
      const isAct = c.type === "activity";
      new Notification(`${isAct ? "即将开始" : "即将上课"}：${c.name}`, {
        body: `${c.start} 在 ${c.location || c.building || "教室"}`,
      });
    }
  });
}

/** 切回本页时立刻刷新一次（避免停留在页面上半天看到的还是旧数据）。 */
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) callIfDefined("renderReminders");
});

/* ============================================================
   提醒页首屏骨架
   ------------------------------------------------------------
   与课表页相同：`bootPlanner` 中 await loadTimetable() 完成之前，
   #reminder-body 为空，页面呈现空白卡片，无法区分「加载中」与「无课程」。

   结构照真实 .rem-item 铺设（左 time 块 + 两行文字），4 行即可：
   提醒清单通常不长，行数过多会被理解为"大量待办"。
   数据到达后 renderReminders() 重建整块内容，占位随之消失。
   ============================================================ */
function remSkeleton() {
  const body = onEl("reminder-body");
  if (!body) return;
  const row = `
    <div class="rem-item" aria-hidden="true">
      <div class="rem-time">
        <span class="skel-line" style="width:34px;height:12px"></span>
        <span class="skel-line" style="width:26px;height:10px;margin-top:6px"></span>
      </div>
      <div style="flex:1 1 auto;min-width:0">
        <span class="skel-line w60" style="display:block;height:13px"></span>
        <span class="skel-line w40" style="display:block;height:11px"></span>
      </div>
    </div>`;
  body.innerHTML = row.repeat(4);
}

/* ---------- 启动 ---------- */
(async function initReminderPage() {
  remSkeleton();                       // 先占位，别让卡片空着
  await bootPlanner("reminder", ["renderReminders"]);

  // 恢复上次的开关选择。两个条件必须同时满足：
  //   · 用户**此前开启过**（记录于 localStorage）
  //   · 浏览器权限**仍然允许**（用户可能在站点设置中撤回）
  // 均满足才自动进入轮询，否则按钮显示「开启通知」。
  const wantOn = loadNotifyPref();
  if (wantOn && "Notification" in window && Notification.permission === "granted") {
    startNotifyLoop();
    notifyEnabled = true;
  } else {
    notifyEnabled = false;
  }
  syncNotifyButton();
})();
