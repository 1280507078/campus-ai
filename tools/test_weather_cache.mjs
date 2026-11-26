/* 天气缓存（前端 5 分钟那份）的行为测试（纯 Node，不开浏览器）
 *
 * 跑法：node tools/test_weather_cache.mjs
 *
 * ## 为什么单独钉这几条
 *
 * 缓存的错都不会"报错"，只会表现得像"天气不准"或"每次都在转圈"：
 *   1. **0℃ 被当成没取到** —— `if (!live.temperature)` 把合法温度判成空，
 *      冬天每进一次页面就重新请求一次，缓存等于没有；
 *   2. **取失败还留着旧值** —— 注释说"取失败清掉"，代码不写就等于没做，
 *      下次进来又拿旧晴天顶上（外面已经下雨了）；
 *   3. **5 分钟没过就再打一次接口** —— 首页 / 地图来回切，每次都要等一次网络。
 *
 * 这里用 vm 把 weather.js 放进假 localStorage + 假接口里跑真代码，
 * 不靠读源码字符串猜行为。
 */
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const SRC = fs.readFileSync(path.join(ROOT, "frontend/js/weather.js"), "utf8");

let pass = 0, fail = 0;
function check(title, cond, detail = "") {
  if (cond) { pass++; console.log(`  [PASS] ${title}${detail ? "  " + detail : ""}`); }
  else { fail++; console.log(`  [FAIL] ${title}  ${detail}`); }
}

/** 造一个沙箱：localStorage / api / fetch 都是假的，只有 weather.js 是真的 */
function makeSandbox(state) {
  const store = new Map();
  const localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(String(k), String(v)); },
    removeItem: (k) => { store.delete(String(k)); },
    key: (i) => [...store.keys()][i] ?? null,
    get length() { return store.size; },
  };
  const sandbox = {
    localStorage,
    CAMPUS: { center: [119.447887, 26.005046] },
    console,
    api: async () => {
      state.apiCalls++;
      if (state.apiFails) throw new Error("network down");
      return { raw: state.live, tip: "" };
    },
    // 兜底那条也要能"失败"：返回 ok:false，fetchOpenMeteo 会返回 null
    fetch: async () => ({ ok: false }),
  };
  vm.createContext(sandbox);
  vm.runInContext(SRC + `
    ;globalThis.__wx = { loadWeatherLive, wxCacheGet, wxCacheSet, wxCacheDrop,
                         wxHasTemp, clearWeatherCache, WX_TTL_MS };`, sandbox);
  return { W: sandbox.__wx, store };
}

const CODE = "350100";
const state = {
  apiCalls: 0,
  apiFails: false,
  live: { temperature: 0, weather: "晴", humidity: "55" },
};
const { W, store } = makeSandbox(state);

console.log("\n① 0℃ 是合法温度，不是「没取到」");
check("wxHasTemp(0) 为真", W.wxHasTemp({ temperature: 0 }) === true);
check("wxHasTemp(\"0\") 为真（接口给字符串）", W.wxHasTemp({ temperature: "0" }) === true);
check("空串 / null 为假", W.wxHasTemp({ temperature: "" }) === false
  && W.wxHasTemp({ temperature: null }) === false);
check("没有 live 为假", W.wxHasTemp(null) === false);

const t = await W.loadWeatherLive(CODE);
check("取到 0℃ 实况", t.live && Number(t.live.temperature) === 0, JSON.stringify(t.live));
check("确实打了一次接口", state.apiCalls === 1, String(state.apiCalls));
check("0℃ 也写进了缓存", W.wxCacheGet(CODE) !== null);

console.log("\n② 5 分钟内不再请求");
const again = await W.loadWeatherLive(CODE);
check("第二次走缓存（带 cached 标记）", again.cached === true);
check("接口调用次数没变", state.apiCalls === 1, String(state.apiCalls));

console.log("\n③ 过期后重新取");
const key = [...store.keys()][0];
const box = JSON.parse(store.get(key));
box.ts = Date.now() - (W.WX_TTL_MS + 1000);
store.set(key, JSON.stringify(box));
check("过期的缓存读不出来", W.wxCacheGet(CODE) === null);
const fresh = await W.loadWeatherLive(CODE);
check("过期后重新请求了一次", state.apiCalls === 2, String(state.apiCalls));
check("重新取到的是实况而不是空", fresh.live && Number(fresh.live.temperature) === 0);

console.log("\n④ 取失败要清掉旧值（不能拿上次的晴天冒充）");
state.apiFails = true;
const bad = await W.loadWeatherLive(CODE, { force: true });
check("失败时返回 live=null（调用方按没有处理）", bad.live === null, JSON.stringify(bad));
check("旧缓存被清掉", W.wxCacheGet(CODE) === null);
check("localStorage 里也没有残留", store.size === 0, String(store.size));

console.log("\n⑤ 换城市不串味");
state.apiFails = false;
state.live = { temperature: 21, weather: "多云" };
await W.loadWeatherLive("110101");
check("北京有自己的一份", W.wxCacheGet("110101") !== null);
check("福州没有被写进北京的值", W.wxCacheGet(CODE) === null);

/* ======================================================================
 ⑥ 地图页小Y 的念天气：卡片文字拆不下来时**不许**念「null 度」

 实际运行表现：卡面是「福州市 阴 20℃ · 建议…」，小Y 却答「现在，null 度」——
 因为 `weatherInfo()` 正则不匹配时返回 `temp: null`，调用方照样拼句子。
 这里把 y-chat.js 里的函数原样抠出来跑（不复制一份实现，改坏了这里就红）。
 ====================================================================
*/
console.log("\n⑥ 小Y 念天气：拆不出温度就闭嘴，不念 null");

function extractFn(src, name) {
  const i = src.indexOf("function " + name + "(");
  if (i < 0) return "";
  let depth = 0, started = false;
  for (let k = i; k < src.length; k++) {
    const ch = src[k];
    if (ch === "{") { depth++; started = true; }
    else if (ch === "}") {
      depth--;
      if (started && depth === 0) return src.slice(i, k + 1);
    }
  }
  return "";
}

const ysrc = fs.readFileSync(path.join(ROOT, "frontend/js/y-chat.js"), "utf8");
const wiSrc = extractFn(ysrc, "weatherInfo");
const yBox = { console, rawWeather: () => yBox.raw };
vm.createContext(yBox);
vm.runInContext(wiSrc + "\n;globalThis.__wi = weatherInfo;", yBox);
const wi = (text) => { yBox.raw = text; return yBox.__wi(); };

check("能拆出函数（y-chat.js 里改名/改结构时这里先红）", typeof yBox.__wi === "function");

const full = wi("福州市 阴 20℃ · 今天不用带伞。");
check("正常卡面：城市/天气/温度/建议各就位",
  full && full.city === "福州市" && full.weather === "阴" && full.temp === 20
  && full.tip === "今天不用带伞。", JSON.stringify(full));

const noWeather = wi("福州市 22℃");
check("★ 天气词缺一个也能读（不再整串匹配失败）",
  noWeather && noWeather.temp === 22, JSON.stringify(noWeather));

for (const t of ["暂时拿不到实时天气，出门前记得看一眼窗外。", "正在获取天气…", ""]) {
  check(`★ 「${t.slice(0, 8)}…」→ 返回 null（不往下拼 null 度）`, wi(t) === null, String(wi(t)));
}

check("★ 函数体里不再有 temp: null 这种「带着空值往下走」的返回",
  !/temp:\s*null/.test(wiSrc));

console.log();
if (fail) {
  console.log(`[ FAIL ] ${pass} 通过 / ${fail} 失败`);
  process.exit(1);
}
console.log(`[ OK ] ${pass} 项全部通过`);
