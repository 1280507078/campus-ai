// @ts-check
/*
 * 心情记录功能位于心情日历下方，包含「每天写两句」文本描述。
 *
 * ## 心情记录功能说明
 * 心情日历记录功能表示「那天是什么心情」，通过从十二个表情中选择一种进行快速记录，但无法表达具体原因。实际应用价值在于记录用户的一句话式心情表达，如「上午很难受，下午跟朋友聊完就好多了」，这种表达方式既帮助用户梳理情绪变化，也使情绪记录与上下文内容更加丰富。
 *
 * ## 四条功能约束
 * 1. **每日一条记录**：保存操作为覆盖式（后端 PUT 为 upsert 操作）。同一天多条记录会导致阅读者难以区分最终想法。
 * 2. **支持纯文本记录**：与 moods 表独立，用户在心情不佳时可通过文字记录开始表达。
 * 3. **无判断性处理**：功能仅负责存储用户输入，不进行任何分析、评分或提供建议。
 * 4. **二次确认删除**：首次点击仅将按钮状态改为「再点一次删除」，避免误操作删除重要记录。
 */

/** 一天最多多少字（与后端 `NOTE_MAX_LEN` 同口径，改一处必须改两处） */
const MNOTE_MAX = 500;
/** 最近记录一次取多少条 */
const MNOTE_LIMIT = 30;

/** day -> { text, updated_at } */
let mnoteByDay = {};
/** 有记录的所有日期（后端 `days`，只有日期、不带正文） */
let mnoteDays = new Set();
/** 还没保存的草稿：day -> 原文。切到别的日期再切回来要还在。 */
let mnoteDrafts = {};
/** 已经取过正文的日期（含"确认写过、正文已拿到"） */
let mnoteFetched = new Set();
/** `/notes` 路径的访问失败时，系统需明确无法确定记录所属日期，避免进行无效猜测。 */
let mnoteIndexed = false;
/** 删除按钮是否已进入「再点一次」状态 */
let mnoteArmed = false;
let mnoteArmTimer = 0;

/** 把一个 "YYYY-MM-DD" 说成人话：「11 月 15 日 · 周六」（不是今年就带年份） */
function mnoteDayLabel(iso) {
  const d = new Date(iso + "T00:00:00");
  if (isNaN(d.getTime())) return iso;
  const year = d.getFullYear() === new Date().getFullYear() ? "" : `${d.getFullYear()} 年 `;
  return `${year}${d.getMonth() + 1} 月 ${d.getDate()} 日 · 周${"日一二三四五六"[d.getDay()]}`;
}

/** 页面上的提示语（一次只显示一句，不需要弹窗） */
function mnoteSay(text) {
  const el = document.getElementById("mnote-msg");
  if (el) el.textContent = text || "";
}

/** 这一天已保存的正文（没写过就是空串） */
function mnoteSavedText(iso) {
  const hit = mnoteByDay[iso];
  return hit ? String(hit.text || "") : "";
}

/** 把某一天写了一半的内容存成草稿，等切回来再恢复 */
function mnoteStashDraft(day) {
  const ta = /** @type {HTMLTextAreaElement|null} */ (document.getElementById("mnote-text"));
  if (!ta || !day) return;
  const typed = ta.value || "";
  if (typed.trim() && typed !== mnoteSavedText(day)) mnoteDrafts[day] = typed;
  else delete mnoteDrafts[day];        // 改回原样 / 清空：不算草稿
}

/**
 * 纸张跟着内容长高（最多 420px，再多就内部滚动）。
 * 为什么不用浏览器自带的 resize 手柄：它长在右下角，正好和「保存」按钮
 * 叠在一起，两个把手分不清。
 */
function mnoteAutoGrow() {
  const ta = /** @type {HTMLTextAreaElement|null} */ (document.getElementById("mnote-text"));
  if (!ta) return;
  /* MIN 值从 168 调整为 112。168 对应 6 行（28px 行距）+ 内边距，空框高度达 182px，占用屏幕大部分区域，用户反馈显示内容过长。112 设置为恰好 4 行，适用于随手记录，内容过多时仍自动扩展至 MAX 值。 */
  const MIN = 112, MAX = 420;
  ta.style.height = "auto";
  const full = ta.scrollHeight;
  ta.style.height = Math.min(Math.max(full, MIN), MAX) + "px";
  ta.style.overflowY = full > MAX ? "auto" : "hidden";
}

/* 把表单填成某一天：有记录就带出正文与删除按钮，没有就清空。

 切换日期前先把**上一天没保存的内容**收进 `mnoteDrafts`：
    日历是"点哪天就切到哪天"，点击本来就比打字随意 —— 不存草稿的话，
    手指碰一下日历，刚写的一段就没了（而且没有任何提示）。
 @param {string} iso
 @param {{keepMsg?: boolean}} [opts] keepMsg = 保留当前提示语（批量初始化时用）
*/
function mnoteFill(iso, opts) {
  const ta = /** @type {HTMLTextAreaElement|null} */ (document.getElementById("mnote-text"));
  const dayEl = /** @type {HTMLInputElement|null} */ (document.getElementById("mnote-day"));
  const del = document.getElementById("mnote-del");
  if (!ta || !dayEl) return;
  if (!iso) iso = moodIso(new Date());      // 日期框被清空时回到今天，不留一个"无日期"的问题

  const prevDay = dayEl.value;
  if (prevDay && prevDay !== iso) mnoteStashDraft(prevDay);

  const hit = mnoteByDay[iso];
  const draft = mnoteDrafts[iso];
  if (iso) dayEl.value = iso;
  const dayText = document.getElementById("mnote-day-text");
  if (dayText) dayText.textContent = mnoteDayLabel(iso);
  ta.value = draft != null ? draft : (hit ? hit.text : "");
  mnoteAutoGrow();
  if (del) del.hidden = !hit && draft == null;
  mnoteDisarm();
  if (!(opts && opts.keepMsg)) {
    mnoteSay(draft != null
      ? `${mnoteDayLabel(iso)} 有一份没保存的草稿，改完点「记下来」就好。`
      : "");
  }

  // 列表只载入最近 N 条；更早的日子点进来时按需取一次正文
  if (iso && !hit && mnoteIndexed && mnoteDays.has(iso) && !mnoteFetched.has(iso)) {
    mnoteFetch(iso);
  }
}

/* 按需取某一天的正文（只给列表窗口之外的老记录用）。
 取回来只在"还停在这天、且用户没开始打字"时回填，不要把正在写的内容冲掉。
 @param {string} iso
*/
async function mnoteFetch(iso) {
  if (mnoteFetched.has(iso)) return;
  mnoteFetched.add(iso);
  try {
    const out = await api(`/emotion/note?day=${encodeURIComponent(iso)}`);
    const text = (out && out.text) || "";
    if (!text) return;
    mnoteByDay[iso] = { text: text, updated_at: (out && out.updated_at) || "" };
    mnotePaintCount();
    const ta = /** @type {HTMLTextAreaElement|null} */ (document.getElementById("mnote-text"));
    const dayEl = /** @type {HTMLInputElement|null} */ (document.getElementById("mnote-day"));
    const del = document.getElementById("mnote-del");
    if (dayEl && dayEl.value === iso && ta && !(ta.value || "").trim()
        && mnoteDrafts[iso] == null) {
      ta.value = text;
      mnoteAutoGrow();
      if (del) del.hidden = false;
    }
  } catch {
    mnoteFetched.delete(iso);          // 没取到，下次点这天再试
  }
}

/**
 * 心情记录功能与日历功能联动：日历选中某日期时，日期框自动跳转至该日期并加载对应日期的心情记录。该功能由 mood-calendar.js 的 openMoodSheet() 函数调用实现（调用方负责存在性判断）。
 * @param {string} iso "YYYY-MM-DD"
 */
function mnotePickDay(iso) {
  const dayEl = /** @type {HTMLInputElement|null} */ (document.getElementById("mnote-day"));
  if (!dayEl || !iso) return;
  if (dayEl.value === iso) return;          // 同一天不必重填（会把正在打的字冲掉）
  const hadDraft = mnoteDrafts[iso] != null;
  mnoteFill(iso);
  mnoteSay(hadDraft
    ? `${mnoteDayLabel(iso)}：这天的草稿还在，记得记下来。`
    : `${mnoteDayLabel(iso)}：这天的心情记录可以写在下面。`);
}

/** 删除按钮退回「安全」状态 */
function mnoteDisarm() {
  mnoteArmed = false;
  if (mnoteArmTimer) { clearTimeout(mnoteArmTimer); mnoteArmTimer = 0; }
  const del = document.getElementById("mnote-del");
  if (del) del.textContent = "删除这天的记录";
}

/**
 * 只刷新右上角的「记了几天」。
 *
 * 为什么不列「最近记录」：正文已经在那张横格纸上了，下面再重复一张带日期的
 * 卡片，读起来像两份不同的东西；而且那张卡片的日期是个按钮，容易被当成
 * "再点一下会打开别的东西"。翻旧记录本来就有更自然的地方 —— 上面的日历。
 */
function mnotePaintCount() {
  const count = document.getElementById("mnote-count");
  const total = mnoteDays.size;
  if (count) count.textContent = total ? `留下了 ${total} 天` : "";
}

/** 拉最近记录 */
async function mnoteLoad() {
  let err = "";
  try {
    const res = await api(`/emotion/notes?limit=${MNOTE_LIMIT}`);
    const map = {};
    ((res && res.items) || []).forEach((it) => {
      if (it && it.day) map[it.day] = { text: it.text || "", updated_at: it.updated_at || "" };
    });
    mnoteByDay = map;
    // days 是"所有有记录的日期"；老后端没有这个字段时退回已载入的日期
    mnoteDays = new Set((res && res.days) || Object.keys(map));
    mnoteFetched = new Set(Object.keys(map));
    mnoteIndexed = true;
  } catch (e) {
    // 读不到就保持空列表，但要说清是"没取到"而不是"用户没写过"
    err = "记录没取到，刷新一下试试：" + (/** @type {Error} */ (e).message || "");
  }
  mnotePaintCount();
  const dayEl = /** @type {HTMLInputElement|null} */ (document.getElementById("mnote-day"));
  mnoteFill((dayEl && dayEl.value) || moodIso(new Date()));
  // 提示语放在 fill 之后：fill 会清空上一次的提示（它不知道要保留什么）
  if (err) mnoteSay(err);
}

/** 保存（PUT：同一天再存是覆盖） */
async function mnoteSave() {
  const ta = /** @type {HTMLTextAreaElement|null} */ (document.getElementById("mnote-text"));
  const dayEl = /** @type {HTMLInputElement|null} */ (document.getElementById("mnote-day"));
  if (!ta || !dayEl) return;
  const day = dayEl.value || moodIso(new Date());
  const text = (ta.value || "").trim();
  if (!text) { mnoteSay("空着就不用记了，想写的时候再写。"); ta.focus(); return; }
  if (text.length > MNOTE_MAX) { mnoteSay(`最多 ${MNOTE_MAX} 字，收一收再记。`); return; }

  const btn = /** @type {HTMLButtonElement|null} */ (document.getElementById("mnote-save"));
  if (btn) { btn.disabled = true; btn.textContent = "记下来…"; }
  try {
    const out = await api("/emotion/note", {
      method: "PUT",
      body: JSON.stringify({ day: day, text: text }),
    });
    mnoteByDay[day] = { text: (out && out.text) || text, updated_at: (out && out.updated_at) || "" };
    delete mnoteDrafts[day];
    mnoteDays.add(day);
    mnoteFetched.add(day);
    mnotePaintCount();
    const del = document.getElementById("mnote-del");
    if (del) del.hidden = false;
    mnoteSay(`写好了，${mnoteDayLabel(day)}的这一段，就留在这里。`);
  } catch (e) {
    mnoteSay("没记上，再试一次：" + (/** @type {Error} */ (e).message || ""));
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "记下来"; }
  }
}

/** 删除：第一次点只是"上膛"，第二次才真删 */
async function mnoteDelete() {
  const dayEl = /** @type {HTMLInputElement|null} */ (document.getElementById("mnote-day"));
  const del = /** @type {HTMLButtonElement|null} */ (document.getElementById("mnote-del"));
  const day = (dayEl && dayEl.value) || "";
  if (!day || !del) return;

  if (!mnoteArmed) {
    mnoteArmed = true;
    del.textContent = "再点一次删除";
    mnoteSay("删掉就找不回来了。确定的话再点一次。");
    mnoteArmTimer = window.setTimeout(mnoteDisarm, 4000);
    return;
  }

  del.disabled = true;
  try {
    await api(`/emotion/note?day=${encodeURIComponent(day)}`, { method: "DELETE" });
    delete mnoteByDay[day];
    delete mnoteDrafts[day];
    mnoteDays.delete(day);
    mnoteFetched.add(day);              // 确认过：这天现在没有记录，不用再查
    mnotePaintCount();
    mnoteFill(day);
    mnoteSay(`${mnoteDayLabel(day)} 的记录删掉了。`);
  } catch (e) {
    mnoteSay("没删掉，再试一次：" + (/** @type {Error} */ (e).message || ""));
  } finally {
    del.disabled = false;
    mnoteDisarm();
  }
}

(function wireMoodNotes() {
  const dayEl = /** @type {HTMLInputElement|null} */ (document.getElementById("mnote-day"));
  const ta = /** @type {HTMLTextAreaElement|null} */ (document.getElementById("mnote-text"));
  const save = document.getElementById("mnote-save");
  const del = document.getElementById("mnote-del");
  if (!dayEl || !save) return;                 // 不是这一页，直接不初始化

  // 默认今天。用本地日期，不能用 toISOString（那是 UTC，晚上 8 点后会差一天）
  // 日期框是 hidden 的：页面上不出现可点的日期控件，只有一行只读文字
  dayEl.value = moodIso(new Date());
  const dayText0 = document.getElementById("mnote-day-text");
  if (dayText0) dayText0.textContent = mnoteDayLabel(dayEl.value);

  if (save) save.addEventListener("click", mnoteSave);
  if (del) del.addEventListener("click", mnoteDelete);

  if (ta) {
    ta.addEventListener("input", () => {
      mnoteAutoGrow();
      const n = (ta.value || "").length;
      const left = MNOTE_MAX - n;
      // maxlength 已经挡住超长，这里只在快写满时提醒还剩多少
      if (left <= 40) mnoteSay(left > 0 ? `还可以写 ${left} 字。` : "已经到 500 字了。");
      else if (mnoteArmed) mnoteDisarm();
      else mnoteSay("");
    });
    ta.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) {
        ev.preventDefault();
        mnoteSave();
      }
    });
  }

  // 日期不给选（见上面的说明）：这里不再监听日期控件，也不设 max ——
  // 未来日期在日历上本来就是 disabled，后端还有一道 400。
  // 换行重排后行数会变，纸张高度要跟着重算
  window.addEventListener("resize", mnoteAutoGrow);
  mnoteLoad();
})();
