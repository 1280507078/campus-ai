// @ts-check
/* 情绪陪伴页顶上那张「要不要把计划拆轻一点」。

 ## 什么时候出现
   两个条件**同时**成立：
     · 最近 7 天里至少 2 天记的是偏低的心情（难过 / 焦虑 / 疲惫 / 迷茫 / 烦躁）；
     · 待办堆着：没做完的 ≥6 件，或者逾期 ≥3 件。
   少一个都不出现 —— 只有心情差不等于「任务多」，只有任务多也不该被说成心情差。

 ## 它不做什么
   · 不调模型、不诊断、不评判，只把用户自己记下的两样东西摆到一起；
   · 不弹窗、不推送；数据只读，除了 localStorage 里那个冷却时间什么都不写；
   · 一周最多出现一次（露过一次就记 7 天），点「先不用」同样记 7 天。
*/

(function initMoodNudge() {
  const box = document.getElementById("mood-nudge");
  if (!box) return;

  /* 与 mood-data.js 的 12 种心情对齐：挑出「偏沉」的那几个。
     不叫「负面情绪」—— 那是在给用户的感受下判断，这里只是按他自己记的标签分类。 */
  const LOW_KEYS = ["sad", "anxious", "tired", "confused", "angry"];
  const OFF_KEY = "mood_nudge_until";
  const COOLDOWN = 7 * 24 * 60 * 60 * 1000;   // 一周最多提一次
  const DAYS = 7;
  const OPEN_HEAVY = 6;                      // 没做完的到这个数才算「堆着」
  const PAST_HEAVY = 3;                      // 逾期到这个数同理

  const readOff = () => {
    try { return Number(localStorage.getItem(OFF_KEY)) || 0; } catch (e) { return 0; }
  };
  const writeOff = () => {
    try { localStorage.setItem(OFF_KEY, String(Date.now() + COOLDOWN)); } catch (e) { /* 隐私模式忽略 */ }
  };
  const todayISO = () => {
    const d = new Date();
    return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0")
      + "-" + String(d.getDate()).padStart(2, "0");
  };

  /* 冷却中：连请求都不发 —— 不然每次进页面都白拉两份数据。 */
  if (Date.now() < readOff()) return;

  const textEl = document.getElementById("mood-nudge-text");
  const goEl = /** @type {HTMLAnchorElement|null} */ (document.getElementById("mood-nudge-go"));

  Promise.all([
    api(`/emotion/moods?days=${DAYS}`).catch(() => null),
    api("/todo/list?status=open").catch(() => null),
  ]).then(([moods, todos]) => {
    const items = (moods && moods.items) || [];
    const lowDays = items.filter((m) => m && LOW_KEYS.indexOf(m.mood) >= 0).length;
    const open = ((todos && todos.todos) || []).filter((t) => t && !t.done);
    const today = todayISO();
    const past = open.filter((t) => t.due_date && t.due_date < today).length;

    if (lowDays < 2) return;
    if (open.length < OPEN_HEAVY && past < PAST_HEAVY) return;

    if (textEl) {
      textEl.textContent = `最近 ${DAYS} 天里有 ${lowDays} 天记的心情偏沉，待办还有 `
        + `${open.length} 件没做。要不要把计划拆轻一点 —— 这周少排一点，先做眼前一件。`;
    }
    if (goEl) {
      /* 只预填一句话，不自动发：发出去就等于替用户把话说死了。 */
      goEl.href = "plan.html?q=" + encodeURIComponent("这周少排一点，先把最急的一件做完");
    }
    box.hidden = false;
    writeOff();       // 露过一次就算提过了，一周内不再提
  }).catch(() => { /* 功能模块在数据获取失败时不应显示内容，避免凭空推测导致信息错误。 */ });
})();

/** 「先不用」：收起来，一周内不再出现（与露过一次同一个冷却键）。 */
function dismissMoodNudge() {
  const box = document.getElementById("mood-nudge");
  if (box) box.hidden = true;
  try {
    localStorage.setItem("mood_nudge_until", String(Date.now() + 7 * 24 * 60 * 60 * 1000));
  } catch (e) { /* 忽略 */ }
}
