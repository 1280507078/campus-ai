// @ts-check
/* 首页「今天」卡牌的折叠（样式见 style.css 的「长内容折叠」）。
   两个面共用这一套：「怎么过」的今天的安排，以及「待办」。

 ## 解决什么
   「今天的安排」是最容易长的一块：今天八节课时整张卡能到 500px 以上，
   待办面同样 —— 攒了十几条未完成，一面就能把首屏的三张功能卡整个顶下去。
   这里照后台「最近慢请求」的做法收口：露前两条 + 第三条只露一条缝并虚化，
   末尾压一层渐隐，下面给「显示完整 / 收起」。
   不做内层滚动区：手机上内层滚动和外层页面滚动会抢手势，卡里滚半天页面不动。

 ## 按条数，不按高度
   课名和楼名长短不一，同一条在窄屏上还会折成两行 —— 同一个像素阈值在两种屏上
   不是一回事（按高度试过：早上「下一节」那一块高，三门课就会被误收起来）。
   所以判断只看「有几条」，具体露几条、怎么虚化全在 CSS 里。

 ## 谁触发重算
   列表由 today-card.js 每分钟重绘一次。这里用 MutationObserver 盯住容器，
   重绘就重新判断 —— 渲染方不用记得调。

 ## 状态
   用户点开过就记住：每分钟重绘不能把人弹回去。
   条数少到不用收时把这个状态清掉，下次再变长重新从收起开始。
*/

/** 露几条（第 3 条只露一条缝，所以大于 3 条才收） */
const FOLD_SHOW = 3;

/** 容器 → 按钮。容器由 today-card.js / today-deck.js 重绘，按钮是它的兄弟节点（不会被 innerHTML 冲掉） */
const FOLD_PAIRS = [
  { body: "today-body", btn: "today-more", rows: ".today-item", show: FOLD_SHOW },
  { body: "deck-todo-body", btn: "deck-todo-more", rows: ".deck-todo-item", show: FOLD_SHOW },
];

/** 用户点开过的容器 id */
const foldOpen = new Set();

/**
 * 把一对容器/按钮刷成该有的样子。
 * @param {{body: string, btn: string, rows: string, show?: number}} pair
 */
function foldApply(pair) {
  const body = document.getElementById(pair.body);
  const btn = document.getElementById(pair.btn);
  if (!body || !btn) return;

  const total = body.querySelectorAll(pair.rows).length;
  const long = total > (pair.show || FOLD_SHOW);
  const open = long && foldOpen.has(pair.body);
  if (!long) foldOpen.delete(pair.body);

  body.classList.toggle("is-folded", long && !open);
  btn.hidden = !long;
  btn.setAttribute("aria-expanded", open ? "true" : "false");
  const label = btn.querySelector(".fold-more-text");
  if (label) label.textContent = open ? "收起" : "显示完整";
}

function foldAll() {
  FOLD_PAIRS.forEach(foldApply);
}

function foldInit() {
  FOLD_PAIRS.forEach((pair) => {
    const body = document.getElementById(pair.body);
    const btn = document.getElementById(pair.btn);
    if (!body || !btn) return;

    /* 只盯内容变化（childList / 文字），不盯属性 —— 下面自己会改 class，
       盯属性会自己触发自己。 */
    new MutationObserver(() => foldApply(pair))
      .observe(body, { childList: true, subtree: true, characterData: true });

    btn.addEventListener("click", () => {
      if (foldOpen.has(pair.body)) foldOpen.delete(pair.body);
      else foldOpen.add(pair.body);
      foldApply(pair);
      /* 收起时列表变短，按钮会跟着往上跳；人还停在下面的话按钮就跑出视口了。
         block:"nearest" 只在真的看不见时才滚，不打断正在看的位置。 */
      if (!foldOpen.has(pair.body)) {
        btn.scrollIntoView({ block: "nearest", behavior: "smooth" });
      }
    });
  });

  foldAll();
}

foldInit();
