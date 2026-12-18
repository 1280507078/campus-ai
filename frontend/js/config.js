// @ts-check
/* 前端全局配置 API 地址与高德 Key。API_BASE 通过自动推导实现，基于当前网页 hostname + 8000 端口推导后端地址，支持不同设备、目录、端口环境。文件协议打开时兜底 localhost:8000。保留 window.__API_PORT__ 预留钩子。 */

/**
 * @typedef {Object} AppConfig
 * @property {string} API_BASE 后端 FastAPI 地址（自动推导）
 * @property {string} AMAP_JS_KEY 高德 JS API Key（前端地图）
 * @property {string} AMAP_SECURITY_CODE 高德 JS API 安全密钥
 * @property {string} CITY_ADCODE 学校所在城市 adcode（福州；高德天气用）
 */

/** 推导后端地址：跟随当前访问的主机名，端口默认 8000。
 *
 *  名字**不能**叫 resolveApiBase()：common.js 里那个同名的 async 函数会
 *  盖掉这个全局，两边行为还不一样（这个只读地址、那个要探测端口）。
 *  同名时改错文件不会有任何报错，只是「改了没生效」—— 分开叫，各管一段：
 *  这里的 baseFromPage() 只在 config.js 解析期算一次 CONFIG.API_BASE，
 *  运行时的探测与缓存归 common.js 的 resolveApiBase()。
 */
function baseFromPage() {
  // 0) 当当前页面源与后端相同时，直接使用该源 —— 包括协议和端口。
//
// 原因：必须优先处理同源情况。直接拼接 `http://${host}:8000` 在本机环境下无问题，但在公网部署后需使用 https。若使用拼接的 https 页面连接 http 接口，将触发浏览器混合内容拦截，导致浏览器静默拦截连接，表现为整站无法连接后端，控制台显示错误信息，最坏情况是后端冷启动超时，兜底方案也失效，页面完全白屏。同源地址天然包含当前协议，http 页面需使用 http，https 页面需使用 https，不会触发混合内容拦截。
//
// 两种「同源即后端」形态：
// ① 页面部署在 /app/ 下 —— 本项目默认部署形态（后端托管前端）。
// ② 页面使用 https —— 公网部署时前端由后端托管（本项目无独立 https 前端服务器），因此 https 必定为同源。
// 不将「任意 http 页面」视为同源：需保留前端单独运行在 5500 端口的开发习惯（见下一步），此时同源为静态服务器而非后端。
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
  //    这一步是手机能用的关键：绝不能写死 localhost/127.0.0.1，
  //       否则手机会去连「手机自己」，必然失败。
  if (typeof window !== "undefined" && window.location) {
    const host = window.location.hostname;
    if (host) {
      // __API_PORT__ 为预留钩子：当前项目无任何地方使用该变量。
// 保留用于启动脚本生成 _env.js 注入真实端口，使前端无需探测直接连接。在此之前该变量恒为 undefined，使用 8000 端口。
      const port = (window.__API_PORT__ || 8000);
      return `http://${host}:${port}/api`;
    }
  }

  // 2) 当使用 file:// 协议直接双击打开时，因缺少 hostname，需兜底至本机。
// 该路径在 PC 端可用；在手机端不存在（手机端不使用 file:// 打开）。
  return "http://localhost:8000/api";
}

/** @type {AppConfig} */
const CONFIG = {
  API_BASE: baseFromPage(),

  // ---- 高德地图（前端 JS API）----
// 申请：https://console.amap.com/dev/key/app → 新建 Key → 选择「Web端(JS API)」
//
// 两个值必须区分：
// AMAP_JS_KEY JS API Key，形如 32 位十六进制。用于加载地图 SDK、渲染地图、标记点位、展示天气。不填则地图空白。
// AMAP_SECURITY_CODE 安全密钥（jscode），在相同 Key 的详情页生成，为与 Key 不同的随机值（形如 "a1b2c3d4e5f6...（50 位左右）"）。
//
// 必须分开的原因：高德路径规划 / 地理编码接口进行签名校验，浏览器端由 JS SDK 自动使用安全密钥计算签名。地图渲染不需要安全密钥，但「开始导航」需要 —— 否则高德返回 INVALID_USER_SCODE（无效用户签名），表现为地图可显示、点位可标记，但导航失败。本项目已按该错误码给出中文提示（见 js/nav.js 的 startNav）。
//
// 取法：控制台 → 应用管理 → 系统的应用 → 该 Key 右侧「设置」→ 安全密钥 → 生成。
//
// 建议在控制台为该 Key 配置「域名白名单」，防止被用户盗用额度。
  AMAP_JS_KEY: "5c9db014509e532d761847c6d072660d",
  AMAP_SECURITY_CODE: "44022b965685790b39c4e1c277c475ac",   // 高德控制台生成的安全密钥（路径规划签名用）

  CITY_ADCODE: "350100",                     // 学校所在城市 adcode（福州；高德天气用）
};
