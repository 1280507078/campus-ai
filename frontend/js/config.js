// @ts-check
/* 前端全局配置：API 地址与高德 Key。
 *
 * API_BASE 采用「自动推导」，这是为了让本项目在**任何电脑、任何目录、
 * 任何端口**下都能开箱即用，不需要任何人手动改这一行：
 *
 *   跟随当前网页的 hostname + 8000 端口推导：
 *     - PC 上用 http://127.0.0.1:5500 打开 -> 后端 http://127.0.0.1:8000
 *     - 手机用 http://192.168.x.x:5500 打开 -> 后端 http://192.168.x.x:8000
 *   这样手机访问时不会再去连 localhost（那是手机自己，必然失败）。
 *   若页面是以 file:// 直接双击打开的（没有 hostname），兜底 localhost:8000。
 *
 *   另有 window.__API_PORT__ 作为预留钩子（当前无人注入，详见 resolveApiBase）。
 */

/**
 * @typedef {Object} AppConfig
 * @property {string} API_BASE            后端 FastAPI 地址（自动推导）
 * @property {string} AMAP_JS_KEY         高德 JS API Key（前端地图）
 * @property {string} AMAP_SECURITY_CODE  高德 JS API 安全密钥
 * @property {string} CITY_ADCODE         学校所在城市 adcode（福州；高德天气用）
 */

/** 推导后端地址：跟随当前访问的主机名，端口默认 8000。 */
function resolveApiBase() {
  // 0) 【同源】当前页面的源即为后端时，直接使用（含协议与端口）。
  //
  //    该候选必须置于首位：固定拼接 `http://${host}:8000` 在本机可用，
  //    但公网部署为 https，https 页面请求 http 接口属于「混合内容」，
  //    会被浏览器拦截；表现为整站无法连接后端、控制台报错。
  //    若探测同时超时（后端冷启动），兜底地址仍会落到 http，页面空白。
  //    同源地址继承当前协议，不会触发混合内容限制。
  //
  //    两种「同源即后端」的形态：
  //      ① 页面位于 /app/ 下 —— 本项目**默认部署形态**（后端托管前端）；
  //      ② 页面为 https —— 公网部署时前端由后端托管（项目无独立的
  //         https 前端服务器），因此 https 一定同源。
  //    不将「任意 http 页面」视为同源：前端单独运行在 5500 的开发方式
  //    需保留（见下面第 1 步），此时同源为静态服务器而非后端。
  if (typeof window !== "undefined" && window.location) {
    const loc = window.location;
    const origin = loc.origin || "";
    const isHttpLike = /^https?:$/i.test(loc.protocol);
    const sameOriginIsBackend = isHttpLike && (/^\/app\//.test(loc.pathname) || loc.protocol === "https:");
    if (sameOriginIsBackend) {
      return origin.replace(/\/+$/, "") + "/api";
    }
  }

  // 1) 跟当前网页的 hostname 走 —— 手机 / 前后端分开跑的主路径。
  //    PC 上用 http://127.0.0.1:5500 打开 -> 后端 http://127.0.0.1:8000
  //    手机用 http://192.168.1.5:5500 打开 -> 后端 http://192.168.1.5:8000
  //    ⚠️ 这一步是手机能用的关键：绝不能写死 localhost/127.0.0.1，
  //       否则手机会去连「手机自己」，必然失败。
  if (typeof window !== "undefined" && window.location) {
    const host = window.location.hostname;
    if (host) {
      // __API_PORT__ 为**预留钩子**：当前项目中没有地方注入它。
      // 保留用于将来「启动脚本生成 _env.js 注入真实端口」的方案，
      // 届时前端可零探测直接命中。
      // ⚠️ 启动脚本**不会**注入该值，排查连接问题时无需从此处入手。
      // @ts-ignore
      const port = (window.__API_PORT__ || 8000);
      return `http://${host}:${port}/api`;
    }
  }

  // 2) file:// 直接双击打开时没有 hostname，只能兜底到本机。
  //    这条路径 PC 上可用；手机上不存在（手机不会用 file:// 打开）。
  return "http://localhost:8000/api";
}

/** @type {AppConfig} */
const CONFIG = {
  API_BASE: resolveApiBase(),

  // ---- 高德地图（前端 JS API）----
  // 申请：https://console.amap.com/dev/key/app → 新建 Key → 选「Web端(JS API)」
  //
  // ⚠️ 这两个值**不是一回事**，别填成同一个：
  //
  //   AMAP_JS_KEY         JS API Key，形如 32 位十六进制。用于加载地图 SDK、
  //                       渲染地图、标记点位、展示天气。**不填只是地图空白**。
  //
  //   AMAP_SECURITY_CODE  安全密钥（jscode），在**同一个 Key 的详情页**里生成，
  //                       是一串和 Key 完全不同的随机值（形如
  //                       "a1b2c3d4e5f6...（50 位左右）"）。
  //
  //   为什么必须分开：高德的「路径规划 / 地理编码」接口做了签名校验，
  //   浏览器端由 JS SDK 自动用安全密钥算签名。**地图渲染不需要它，
  //   但点「开始导航」一定会需要** —— 否则高德会返回：
  //       INVALID_USER_SCODE（无效的用户签名）
  //   表现就是「地图能显示、点位能标，但一算路线就失败」。
  //   本项目已按这个错误码给出明确的中文提示（见 js/nav.js 的 startNav）。
  //
  //   取法：控制台 → 应用管理 → 我的应用 → 该 Key 右侧「设置」→ 安全密钥 → 生成。
  //
  // ⚠️ 建议在控制台给这个 Key 配置「域名白名单」，防止被他人盗用额度。
  AMAP_JS_KEY: "5c9db014509e532d761847c6d072660d",
  AMAP_SECURITY_CODE: "44022b965685790b39c4e1c277c475ac",   // 高德控制台生成的安全密钥（路径规划签名用）

  CITY_ADCODE: "350100",                     // 学校所在城市 adcode（福州；高德天气用）
};
