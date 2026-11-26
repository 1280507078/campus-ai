// @ts-check
/* Service Worker：只做「静态资源离线缓存」，让手机从桌面打开时秒开、断网也能看界面。
 *
 * 三条硬边界（改之前务必读懂）：
 *   1. 绝不缓存 /api/ —— 那是实时数据（课表、待办、天气、登录态），
 *      缓存了会拿到过期数据，甚至把别人的登录态串掉。API 一律放行直连。
 *   2. 导航请求（*.html）走 network-first —— 页面本身必须是最新的，
 *      否则「换了新包页面还是旧的」这个老问题会以另一种形式复现。
 *      只有断网时才退回缓存里的旧页面。
 *   3. 静态资源走 stale-while-revalidate —— 先用缓存（快），后台静默更新。
 *      项目用 ?v=<构建号> 破缓存，版本号一变就是新 URL，天然触发更新。
 */

/* 缓存桶的版本号。**换掉不带 ?v= 的静态资源（比如 img/mood/*.webp 表情图）时，
   必须把这个数字加一** —— 那些图片的 URL 不变，stale-while-revalidate 会先把
   旧图吐给用户，看起来像「改了没生效」。加一之后 activate 会删掉整个旧桶。 */
const CACHE = "campus-ai-v27";

/* 哪些静态资源要预缓存：入口页 + 全局脚本/样式 + 图标。
 * 其余页面/脚本在第一次访问时被运行时缓存。 */
const PRECACHE = [
  "index.html",
  "login.html",
  "css/style.css",
  "js/common.js",
  "js/icons.js",
  "js/config.js",
  "favicon.png",
  "manifest.json",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then((c) => c.addAll(PRECACHE))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(
        keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))
      ))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);

  // 边界 1：API 完全放行（同源 /api/，以及探测后端的 /ping）
  if (url.pathname.startsWith("/api/") || url.pathname.endsWith("/ping")) {
    return;
  }

  // 边界 2：导航（页面）走 network-first
  if (req.mode === "navigate") {
    event.respondWith(
      fetch(req)
        .then((res) => {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(req, copy));
          return res;
        })
        .catch(() => caches.match(req).then((hit) => hit || caches.match("index.html")))
    );
    return;
  }

  // 其余静态资源：stale-while-revalidate
  event.respondWith(
    caches.match(req).then((cached) => {
      const network = fetch(req)
        .then((res) => {
          if (res && res.ok) {
            const copy = res.clone();
            caches.open(CACHE).then((c) => c.put(req, copy));
          }
          return res;
        })
        .catch(() => cached);
      return cached || network;
    })
  );
});
