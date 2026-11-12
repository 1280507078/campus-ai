// @ts-check
/* 测评中心：把「有哪些测评」渲染出来。
 *
 * 卡片上的题数与时长**全部来自 scales.js**，页面里不手写数字 ——
 * 题库一改（比如 MBTI 从 93 变成 94），卡片上的「93 题」必须跟着变，
 * 两处各写一份必然对不上，而用户第一眼看到的就是这个数字。
 *
 * 「上次做过」读 localStorage 里的结果时间：本机做过的会显示，
 * 换浏览器就没了 —— 这不是 bug，结果只存在本机（隐私），服务端只存分数。
 */

requireAuth();
renderTopbar("emotion");
hydrateIcons();

/** 本树只有一个分组（竞赛包只有常规筛查量表）。
 *  只有一个分组时，「常规测评」这个分组标题和页头说的是同一件事，
 *  每张卡右上角的「常规」徽章也变成一排重复字 —— 都不渲染。 */
const MULTI_GROUP = QUIZ_GROUPS.length > 1;

/** @param {number} ts */
function centerWhen(ts) {
  const d = new Date(ts);
  if (isNaN(d.getTime())) return "";
  return `${d.getMonth() + 1}-${String(d.getDate()).padStart(2, "0")}`;
}

/** @param {any} s */
function scaleCard(s) {
  const last = typeof loadQuizResult === "function" ? loadQuizResult(s.id) : null;
  const when = last && last.at ? centerWhen(last.at) : "";
  const done = when ? `<span class="scale-pill is-done">上次 ${when}</span>` : "";
  return `
    <article class="card scale-card">
      <div class="scale-head">
        <h4>${escapeHtml(s.name)}</h4>
        ${MULTI_GROUP ? `<span class="scale-badge ${s.group === "regular" ? "is-regular" : "is-fun"}">
          ${s.group === "regular" ? "常规" : "趣味"}
        </span>` : ""}
      </div>
      <p class="scale-sub">${escapeHtml(s.sub)}</p>
      <p class="scale-desc">${escapeHtml(s.desc)}</p>
      <div class="scale-meta">
        <span class="scale-pill">${s.count} 题</span>
        <span class="scale-pill">约 ${s.minutes} 分钟</span>
        ${done}
      </div>
      <a class="btn block scale-go" href="emotion-quiz-run.html?scale=${encodeURIComponent(s.id)}">
        ${when ? "再做一次" : "开始测评"}
      </a>
    </article>`;
}

(function renderScales() {
  const box = document.getElementById("scale-groups");
  if (!box) return;
  box.innerHTML = QUIZ_GROUPS.map((g) => `
    <section class="quiz-group">
      ${MULTI_GROUP ? `<div class="quiz-group-head">
        <h3>${escapeHtml(g.title)}</h3>
        <p class="muted">${g.lead}</p>
      </div>` : ""}
      <div class="scale-grid">
        ${quizVisibleScales().filter((s) => s.group === g.key).map(scaleCard).join("")}
      </div>
    </section>`).join("");
  hydrateIcons();
})();
