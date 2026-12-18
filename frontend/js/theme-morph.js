// @ts-check
/* 主题按钮的图标变形：太阳 ⇄ 月亮 ⇄ 叶子，用 morphicons（MIT，vendored）。

 ## 为什么是模块脚本
 morphicons 只有 ESM 产物（`vendor/morphicons/dom.js` 及其四个 chunk，
 零依赖、合计 ~49KB / gzip ~16KB）。全站其余脚本都是经典脚本，
 这里单独一个 `type="module"` 文件，互不影响：模块失败也只是图标不动。

 ## 只用在这个按钮上
 它只写**一条** `<path>` 的 `d`。本项目的图标集是「圆 + 多段路径」
 子路径条数差得远的配对（太阳 9 条 vs 月牙 1 条）中段会糊成一团。
 17px 的按钮上看不出来，放大到 56px 就很明显 —— 所以**不要**拿它去
 做全站图标切换，只让它管这一个按钮。

 ## 图标数据
 三个图标与 js/icons.js 里的同名图标是**同一份几何**，只是把 `<circle>`
 换成两段弧、多条 `<path>` 合成一条 `d`（多子路径）——这是 morphicons
 唯一能吃的格式（Lucide 的 IconNode：`[["path", { d }]]`）。
 改 icons.js 里的 sun / moon / leaf 时，这三个常量要一起改，否则按钮
    上的图标会和菜单里的小图标长得不一样。
*/

import { createMorph } from "../vendor/morphicons/dom.js";

/** 与 js/icons.js 同名图标同几何，合并成单条 d（多子路径） */
const PATHS = {
  sun:
    "M16.6 12A4.6 4.6 0 1 1 7.4 12A4.6 4.6 0 1 1 16.6 12Z" +
    "M12 2.6V4.8M12 19.2V21.4M4.4 12H2.2M21.8 12H19.6" +
    "M6.3 6.3L4.8 4.8M19.2 19.2L17.7 17.7M17.7 6.3L19.2 4.8M4.8 19.2L6.3 17.7",
  moon: "M20.6 14.9A8.8 8.8 0 0 1 9.1 3.4a8.8 8.8 0 1 0 11.5 11.5z",
  leaf:
    "M20.6 3.4C10.2 3.4 3.4 8.3 3.4 15.6c0 2.9 2.3 5.1 5.2 5.1 7.3 0 12-6.8 12-17.3z" +
    "M3.4 20.6c2.2-5.6 5.6-9.5 10.4-12.2",
};

const SVG_OPEN =
  '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
  'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">';

/** @type {any} */
let morph = null;
/** @type {SVGPathElement|null} */
let pathEl = null;
let cur = "";

/**
 * 按钮此刻该显示哪个图标。
 * 读 `<html data-theme>` 而不是读设置项：按钮图标一直跟的是**实际生效**的主题
 * （「跟随系统」时也要显示白天/黑夜），而 data-theme 就是生效结果。
 * @returns {"sun"|"moon"|"leaf"}
 */
function effectiveIcon() {
  const t = document.documentElement.getAttribute("data-theme");
  return t === "dark" ? "moon" : t === "eye" ? "leaf" : "sun";
}

/*把按钮里那个 `<svg>` 换成本项目自己的单路径版本，并建好 morph 实例
*/
function mount() {
  const ico = document.querySelector(".theme-btn .theme-ico");
  if (!ico) return false;
  ico.innerHTML = `${SVG_OPEN}<path d=""></path></svg>`;
  pathEl = /** @type {SVGPathElement|null} */ (ico.querySelector("path"));
  if (!pathEl) return false;
  cur = effectiveIcon();
  // reducedMotion: "user" —— 开了「减少动态效果」的系统就直接跳变，不做补间
  morph = createMorph(pathEl, [["path", { d: PATHS[cur] }]], {
    strokeWidth: 1.8,
    reducedMotion: "user",
  });
  return true;
}

/** 顶栏被整体重建过就重新挂一次（否则 morph 还对着已经脱离文档的 path 写 d） */
function ensure() {
  if (morph && pathEl && pathEl.isConnected) return true;
  return mount();
}

/**
 * 切到某个主题图标。同步返回「这件事我接管了没有」——
 * common.js 的 syncThemeUI 靠它决定是只换文字，还是整块重画。
 * @param {string} name
 * @returns {boolean}
 */
function setThemeIcon(name) {
  if (!(name in PATHS)) return false;
  if (!ensure()) return false;
  if (name === cur) return true;
  // 用 smooth（临界阻尼、无过冲）而不是 snappy：整页颜色是 0.6s 渐变，
  // 图标若 0.2s 就变完，会显得"图标抢跑、页面还在慢慢变色"。两者同步呼吸。
  morph.morphTo([["path", { d: PATHS[name] }]], "smooth");
  cur = name;
  return true;
}

// common.js 同步调用；模块加载完把握手函数挂到 window 上。
(/** @type {any} */ (window)).CampusMorphIcon = { setThemeIcon };

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", mount);
} else {
  mount();
}
