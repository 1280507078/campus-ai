// @ts-check
/* 测评中心功能：渲染可测评项目列表。卡片上的题数与时长完全来源于 scales.js，页面内不直接写入数字，以确保题库更新时（例如 MBTI 从 93 题变为 94 题），卡片上的题数能同步更新，避免两处数据不一致。用户首先看到的是题数信息。「上次做过」功能读取 localStorage 中的结果时间，仅显示本机完成的记录，更换浏览器后信息消失，此为设计要求（隐私保护），服务端仅存储分数。 */

requireAuth();
renderTopbar("emotion");
hydrateIcons();

/** 本树只有一个分组（竞赛包只有常规筛查量表）。
 *  只有一个分组时，「常规测评」这个分组标题和页头说的是同一件事，不渲染。
 *  卡片右上角不再挂「常规 / 趣味」徽章：分组标题就在正上方，五张卡再各喊一遍
 *  是纯重复（徽章也没有颜色区分，只是把标题缩小贴了一遍）。 */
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
        <h3>${escapeHtml(s.name)}</h3>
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
        <h2>${escapeHtml(g.title)}</h2>
        <p class="muted">${g.lead}</p>
      </div>` : ""}
      <div class="scale-grid${g.key === "regular" ? " is-duo" : ""}">
        ${quizVisibleScales().filter((s) => s.group === g.key).map(scaleCard).join("")}
      </div>
    </section>`).join("");
  hydrateIcons();
})();
