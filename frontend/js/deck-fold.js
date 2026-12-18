// @ts-check
/*
 * 首页「今天」卡牌的折叠（样式见 style.css 的「长内容折叠」）。
 * 两个面共用一套样式：「怎么过」的今天的安排，以及「待办」。
 *
 * ## 解决问题
 * 「今天的安排」是最易长内容的部分：当天八节课时整张卡高度可超 500px，待办面同样 —— 几条未完成可顶住首屏三张功能卡。采用后台「慢请求」的收口方法：显示前两条 + 第三条部分显示并虚化，末尾压渐隐层，下方提供「显示完整 / 收起」按钮。不做内层滚动区：手机端内层滚动与外层页面滚动手势冲突，内层滚动导致页面卡顿。
 *
 * ## 按条数而非高度
 * 课名和楼名长度不一，同一条在窄屏可能折行 —— 同一像素阈值在不同屏幕上效果不同（按高度尝试：早上「下一节」部分高，三门课被误收）。因此判断依据为「条数」，具体显示条数和虚化方式在 CSS 中定义。
 *
 * ## 触发重算
 * 列表由 today-card.js 每分钟重绘一次。使用 MutationObserver 监听容器，重绘时重新判断 —— 渲染方无需记忆调整。
 *
 * ## 状态
 * 用户点击展开后保存状态：每分钟重绘不会将用户弹回。当条数少到无需收起时清除状态，下次变长时重新收起。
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
