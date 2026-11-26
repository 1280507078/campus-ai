// @ts-check
/* 心情日历页的启动脚本。

 ## 这一页现在只做一件事
 显示「每天自己点的心情」。之前它还带着「测评分数曲线 + 测评明细」，
 那两块已经搬去测评页（`emotion-quiz.html`，见 `js/quiz/quiz-history.js`）——
 心情是「我觉得今天怎么样」，测评是「量表分数怎么变」，混在一页会被读成同一件事。

 ## 数据
   GET /emotion/moods?days=400   一次取够，翻月只在本地重绘（见 mood-calendar.js）
 渲染逻辑全在 `mood-calendar.js`，这里只负责「进来、验登录、拉数据」。
*/

renderTopbar("emotion");
hydrateIcons();

if (!getToken()) location.href = "login.html";

/* 400 天 = 后端上限；多取一点，用户往前翻几个月也不至于空着。
   取不到时只把日历区域换成一句提示，页面其余部分照常。 */
loadMoods(400).catch(() => {
  const box = document.getElementById("tr-cal");
  if (box) {
    box.innerHTML = `<p class="muted" style="margin:0;">心情日历暂时取不到，刷新试试。</p>`;
  }
});
