// @ts-check
/* 天气工具（**共用**：地图页 nav.html 与首页 index.html 都用这一份）。

 为什么单独一个文件：首页的「今天怎么过」卡片也要出下雨提醒，而这个项目
 **不允许多写一份实现**（两处实现必然越走越远）。这些逻辑放在 nav.js 里时，
 nav.js 依赖高德 JS API，首页不该为了查个天气把高德也拉进来 ——
 所以把「与地图无关」的天气部分抽出来，两边一起引。

 依赖关系：本文件只依赖 `CAMPUS`（campus.js 的校园中心坐标）。
    渲染/取色那些（weatherVisual、resetWeatherVisual）不在这里：
    前者在 icons.js（图标与配色），后者是 nav.html 那个天气条专用的。

 两条取数路径，字段名刻意对齐，所以上层只写一套渲染：
   ① 后端 `/api/map/weather`（高德 + GLM，字段最全）
   ② 浏览器直连 Open-Meteo（免费免 Key，见 fetchOpenMeteo）
*/

/* ----- Open-Meteo 作为备选方案（免费、无需API密钥）----- */

/** WMO 天气码 -> 中文文案。Open-Meteo 用的是这套码。 */
const WMO_TEXT = {
  0: "晴", 1: "晴间多云", 2: "多云", 3: "阴",
  45: "雾", 48: "雾凇",
  51: "毛毛雨", 53: "毛毛雨", 55: "毛毛雨",
  56: "冻雨", 57: "冻雨",
  61: "小雨", 63: "中雨", 65: "大雨",
  66: "冻雨", 67: "冻雨",
  71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
  80: "阵雨", 81: "阵雨", 82: "强阵雨",
  85: "阵雪", 86: "阵雪",
  95: "雷阵雨", 96: "雷阵雨伴冰雹", 99: "雷阵雨伴冰雹",
};

/** 风向度数 -> 中文 8 方位。 */
function degToDir(deg) {
  if (deg == null || isNaN(deg)) return "";
  const dirs = ["北", "东北", "东", "东南", "南", "西南", "西", "西北"];
  const i = Math.round((((deg % 360) + 360) % 360) / 45) % 8;
  return dirs[i];
}

/** 风速 km/h -> 蒲福风级，跟高德 `windpower` 的口径对齐。 */
function kmhToPower(kmh) {
  if (kmh == null || isNaN(kmh)) return "";
  const edges = [1, 6, 12, 20, 29, 39, 50, 62, 75, 89, 103, 118];
  let level = 0;
  for (const e of edges) { if (kmh >= e) level++; else break; }
  return String(level);
}

/**
 * 浏览器直连 Open-Meteo 取实况 + 3 天预报。
 * 校园坐标是固定的，所以不需要定位权限，精度也够用。
 * 返回的字段名刻意对齐高德口径（weather / temperature / humidity…），
 * 这样上层渲染逻辑和后端那条路径完全共用一套，不用写两遍。
 * @returns {Promise<object|null>}
 */
async function fetchOpenMeteo() {
  const c = (typeof CAMPUS !== "undefined" && CAMPUS.center) || [119.447887, 26.005046];
  const url = "https://api.open-meteo.com/v1/forecast"
    + `?latitude=${c[1]}&longitude=${c[0]}`
    + "&current=temperature_2m,relative_humidity_2m,weather_code,"
    + "wind_speed_10m,wind_direction_10m"
    + "&daily=weather_code,temperature_2m_max,temperature_2m_min"
    + "&timezone=Asia%2FShanghai&forecast_days=3";
  try {
    const res = await fetch(url, { cache: "no-store" });
    if (!res.ok) return null;
    const j = await res.json();
    const cur = j.current || {};
    if (cur.temperature_2m == null) return null;
    const daily = j.daily || {};
    const codes = daily.weather_code || [];
    return {
      city: "福州",
      weather: WMO_TEXT[cur.weather_code] || "多云",
      temperature: Math.round(cur.temperature_2m),
      humidity: cur.relative_humidity_2m == null ? "" : String(Math.round(cur.relative_humidity_2m)),
      winddirection: degToDir(cur.wind_direction_10m),
      windpower: kmhToPower(cur.wind_speed_10m),
      forecast: (daily.time || []).map((d, i) => ({
        date: d,
        dayweather: WMO_TEXT[codes[i]] || "",
        nightweather: WMO_TEXT[codes[i]] || "",
        daytemp: Math.round((daily.temperature_2m_max || [])[i]),
        nighttemp: Math.round((daily.temperature_2m_min || [])[i]),
      })),
      source: "open-meteo",
    };
  } catch {
    return null;
  }
}

/*
 * ----- 每日天气数据本地缓存（localStorage，5分钟一档）-----
 *
 * 前端缓存每日天气数据的原因：后端虽具备5分钟缓存，但**每次进入页面仍需发起网络请求**。用户从首页查看课表切换至地图导航，再切回首页时，天气条需重新发起请求并等待响应。实况天气更新周期为20~40分钟，5分钟内的重复请求无实际意义。
 *
 * 三条约束：
 * 1. 仅缓存**成功获取温度**的结果。获取失败时直接报错，不使用上次晴天数据替代——若天气已变雨，界面显示"晴"比不显示更差；
 * 2. 过期数据不是删除，而是重新获取：获取失败时清除旧数据，避免下次重复使用失效数据；
 * 3. 缓存键包含 `adcode`：更换城市时避免数据混淆。
 */
const WX_CACHE_KEY = "wx_cache_v1";
const WX_TTL_MS = 5 * 60 * 1000;

/* 这份实况里有没有**可用的温度**。

 不能写 `if (!live.temperature)`：0℃ 是合法温度，falsy 判断会把它当成
    "没取到" —— 冬天 0℃ 的城市会每进一次页面就重新请求一次，缓存形同虚设，
    页面还可能因为"取不到"而不显示温度。空串 / null / NaN 才是没取到。
 @param {object|null|undefined} live
 @returns {boolean}
*/
function wxHasTemp(live) {
  if (!live) return false;
  const t = live.temperature;
  if (t === null || t === undefined || t === "") return false;
  return !isNaN(Number(t));
}

/** 读缓存；未过期返回 `{live, tip, ageMs}`，过期或损坏返回 null。 */
function wxCacheGet(adcode) {
  try {
    const raw = localStorage.getItem(`${WX_CACHE_KEY}:${adcode}`);
    if (!raw) return null;
    const box = JSON.parse(raw);
    const ts = Number(box && box.ts);
    if (!ts || !wxHasTemp(box && box.live)) return null;
    const age = Date.now() - ts;
    if (!(age >= 0) || age > WX_TTL_MS) return null;
    return { live: box.live, tip: String(box.tip || ""), ageMs: age };
  } catch {
    return null;                     // 隐私模式 / 坏数据：当作没有缓存
  }
}

/** 写缓存。写不进去（配额、隐私模式）不影响本次显示。 */
function wxCacheSet(adcode, live, tip) {
  if (!wxHasTemp(live)) return;
  try {
    localStorage.setItem(`${WX_CACHE_KEY}:${adcode}`,
      JSON.stringify({ ts: Date.now(), live: live, tip: tip || "" }));
  } catch { /* 存不下就算了 */ }
}

/*删掉某城的缓存（取数失败时用：不要让旧值下次又被当成"刚取的"）
*/
function wxCacheDrop(adcode) {
  try { localStorage.removeItem(`${WX_CACHE_KEY}:${adcode}`); } catch { /* 忽略 */ }
}

/** 清掉天气缓存（调试与「换城市」用）。 */
function clearWeatherCache() {
  try {
    Object.keys(localStorage)
      .filter((k) => k.startsWith(`${WX_CACHE_KEY}:`))
      .forEach((k) => localStorage.removeItem(k));
  } catch { /* 忽略 */ }
}

/** 同一城市的取数正在飞：两个调用方共用一次请求。 */
let wxInflight = null;

/**
 * 取天气：5 分钟内直接给缓存（**不发请求**），过期才问后端；
 * 后端拿不到再直连 Open-Meteo。
 * 两级都失败返回 `{live: null}` —— **调用方必须容忍 null**，不要拿假数据顶上。
 * @param {string} [adcode] 城市 adcode，默认福州
 * @param {{force?: boolean}} [opts] `force` = 忽略缓存（手动刷新用）
 * @returns {Promise<{live: object|null, tip: string, cached?: boolean}>}
 */
async function loadWeatherLive(adcode, opts) {
  const code = String(adcode || "350100");
  const force = !!(opts && opts.force);

  if (!force) {
    const hit = wxCacheGet(code);
    if (hit) return { live: hit.live, tip: hit.tip, cached: true };
  }

  if (wxInflight && wxInflight.code === code) return wxInflight.promise;

  const p = (async () => {
    let live = null;
    let tip = "";
    try {
      const data = await api(`/map/weather?city_adcode=${code}`);
      live = (data && data.raw) || null;
      tip = (data && data.tip) || "";
      if (!wxHasTemp(live)) live = await fetchOpenMeteo();
    } catch {
      live = await fetchOpenMeteo();
    }
    if (wxHasTemp(live) && !tip) tip = buildWeatherTip(live);
    // 取到才写；没取到就把这一城旧值清掉（见上面约束 ②）
    if (wxHasTemp(live)) wxCacheSet(code, live, tip);
    else wxCacheDrop(code);
    return { live: live, tip: tip };
  })();

  wxInflight = { code: code, promise: p };
  try {
    return await p;
  } finally {
    if (wxInflight && wxInflight.promise === p) wxInflight = null;
  }
}

/*
 * 前端规则版出行建议 —— 与后端 `_rule_based_tip` **采用同一判定逻辑**。
 *
 * 当前模型输出示例「福州市 晴 22℃ · 今天阴天，带伞防小雨」存在问题：
 * 左侧为实况数据（19:02 晴），右侧为当日预报（白天阴、夜间小雨），模型将预报误作当前状态描述，用户易产生混淆。现规则：**描述当前状态仅使用实况数据，描述未来状态必须附带时间限定词**（如「夜里」「晚归」「白天」）。
 * 文案可适当口语化、包含具体温度，但**禁止将预报误作当前状态描述**。修改此规则需同步调整 `backend/routers/map_weather.py`，确保前后端口径一致。
 */
function buildWeatherTip(live) {
  const rainy = (s) => /雨|雪|雷|冰雹|冻/.test(String(s || ""));
  const w = String((live && live.weather) || "");
  const fc = (live && live.forecast) || [];
  const today = fc[0] || {};
  const night = String(today.nightweather || "");

  let head;
  if (rainy(w)) head = `正下着${/雪/.test(w) ? "雪" : "雨"}呢，出门记得带伞，别淋着。`;
  else if (rainy(night)) head = `夜里转${night}，晚归记得带把伞。`;  // 「当前天气晴」由界面徽章显示，避免重复说明。
  else head = "今天不用带伞，放心出门。";

  // 已经在说伞的那句里就不再叠穿衣建议：避免两句都提伞
  if (rainy(w) || rainy(night)) return head;

  const hi = Number(today.daytemp);
  const lo = Number(today.nighttemp);
  const hasHi = today.daytemp != null && !isNaN(hi);
  const hasLo = today.nighttemp != null && !isNaN(lo);
  if (hasHi && hi >= 32) return head + `白天最高 ${hi} 度，有点热，防晒和水别忘。`;
  if (hasLo && lo <= 5) return head + `夜里低到 ${lo} 度，帽子围巾都戴上，别冻着。`;
  if (hasHi && hasLo && hi - lo >= 9) {
    return head + `白天 ${hi} 度、夜里 ${lo} 度，温差有点大，带件外套热了能脱。`;
  }
  const t = hasHi ? hi : (hasLo ? lo : NaN);
  if (isNaN(t)) return head;
  if (t >= 26) return head + `气温 ${t} 度，穿短袖正合适，舒服着来。`;
  if (t >= 18) return head + `气温 ${t} 度，一件轻薄长袖刚好，不冷不热。`;
  return head + `气温才 ${t} 度，出门多带件外套，别着凉。`;
}
