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
const CACHE = "campus-ai-v53";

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

/* 导航请求等网络的上限。超过就先给缓存页 —— 服务端冷启动要半分钟到一分钟，
   让它一直挡在导航上，用户只会看到白屏，然后刷新（等于把等待重新开始）。 */
const NAV_TIMEOUT = 3000;

/* 页面在缓存里的键：去掉查询串。
   登录页会带 ?sharecode= / ?t= 这类参数，而缓存里存的是不带参数的那一份；
   按完整 URL 去 match 会命中不到，于是退回 index.html —— 登录地址上显示主页空壳。
   写和读都用这个键，也不会为每个参数值各存一份。 */
function pageKey(req) {
  const u = new URL(req.url);
  return u.origin + u.pathname;
}

/* 写缓存。非 2xx 不写：没有 sharecode 时后端会回 403 页，
   那份要是进了缓存，下次正经访问就会拿到「无访问权限」。 */
function stashPage(key, res) {
  if (!res || !res.ok) return;
  const copy = res.clone();
  caches.open(CACHE).then((c) => c.put(key, copy)).catch(() => {});
}

function wait(ms) {
  return new Promise((r) => setTimeout(() => r(null), ms));
}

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

  // 边界 2：导航（页面）走 network-first，但**有时限**
  if (req.mode === "navigate") {
    const key = pageKey(req);
    const net = fetch(req);
    net.then((res) => stashPage(key, res)).catch(() => {});

    event.respondWith((async () => {
      const cached = await caches.match(key);
      if (!cached) return net;                 // 头一次来，没得挑，只能等

      /* 有缓存还得给网络设个上限：服务端冷启动时浏览器一两分钟拿不到 HTML，
         那段时间里缓存一秒都没被用上，用户看到的是纯白屏。
         超时先给缓存页，网络那一份继续跑完写回缓存。 */
      const hit = await Promise.race([net.catch(() => null), wait(NAV_TIMEOUT)]);
      if (hit) return hit;
      event.waitUntil(net.catch(() => {}));     // 拖住 SW，别在写缓存前被回收
      return cached;
    })());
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
