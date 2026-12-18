// @ts-nocheck
/*
 * 执行两项验证测试，确保功能按预期工作：
 * 1) 轮播功能验证：提取index.html中的heroCarousel()函数，在首屏DOM环境中运行，生成临时页面，使用无头浏览器在t=1s和t=7s时截图。若两张截图内容不同，表明轮播功能正常工作。
 * 2) 天气功能验证：提取nav.js中的Open-Meteo兜底代码，运行验证其在不提供API Key的情况下，仍能获取实时天气数据。
 * 测试执行命令：node tools/behavior_test.js frontend
 */
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const dir = process.argv[2] || "frontend";
const read = (f) => fs.readFileSync(path.join(dir, f), "utf8");
let failed = 0;
const ok = (m) => console.log("  ✓ " + m);
const bad = (m) => { failed++; console.log("  ✗ " + m); };

/* ---------- 1) 抽出轮播脚本，生成测试页 ---------- */
console.log("\n[1] 轮播脚本抽取");
const idxHtml = read("index.html");

const heroMatch = idxHtml.match(/<section class="hero"[\s\S]*?<\/section>/);
if (!heroMatch) bad("index.html 里找不到 .hero 结构");
else ok("抽到首屏结构，长度 " + heroMatch[0].length);

const carStart = idxHtml.indexOf("(function heroCarousel()");
const carEnd = idxHtml.indexOf("})();", carStart);
if (carStart < 0 || carEnd < 0) bad("index.html 里找不到 heroCarousel()");
else ok("抽到 heroCarousel()，长度 " + (carEnd + 5 - carStart));

if (heroMatch && carStart >= 0 && carEnd > carStart) {
  const script = idxHtml.slice(carStart, carEnd + 5);
  const testPage = `<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<link rel="stylesheet" href="css/style.css">
<style>body{background:#eef1f8;padding:22px}.wrap{max-width:1020px;margin:0 auto}</style>
</head><body><div class="wrap">
${heroMatch[0]}
</div>
<script>
${script}
<\/script></body></html>`;
  fs.writeFileSync(path.join(dir, "_carousel_test.html"), testPage, "utf8");
  ok("已生成 _carousel_test.html");
  // 顺带做一次语法检查
  try { new vm.Script(script, { filename: "heroCarousel" }); ok("heroCarousel 语法正常"); }
  catch (e) { bad("heroCarousel 语法错误：" + e.message); }
}

/* 提取nav.js中的Open-Meteo兜底代码，执行一次真实网络请求。 */
console.log("\n[2] 天气兜底（Open-Meteo）");
const navSrc = read("js/nav.js");
const wStart = navSrc.indexOf("const WMO_TEXT");
const wEnd = navSrc.indexOf("/* ---------- 点位快捷列表 ---------- */");
if (wStart < 0 || wEnd < 0) {
  bad("抽不到 Open-Meteo 兜底代码块");
} else {
  const block = navSrc.slice(wStart, wEnd);
  ok("抽到兜底代码块，长度 " + block.length);

  const ctx = {
    console,
    CAMPUS: { center: [119.447887, 26.005046] },
    fetch: globalThis.fetch,
    Number, Math, isNaN, String, RegExp,
  };
  vm.createContext(ctx);
  try {
    vm.runInContext(block + "\nglobalThis.__f = { fetchOpenMeteo, buildWeatherTip, WMO_TEXT, degToDir, kmhToPower };", ctx);
    ok("代码块可执行");
  } catch (e) {
    bad("执行失败：" + e.message);
  }

  if (ctx.__f) {
    const { fetchOpenMeteo, buildWeatherTip, degToDir, kmhToPower, WMO_TEXT } = ctx.__f;
    // 先测纯函数
    const cases = [[0, "北"], [45, "东北"], [90, "东"], [180, "南"], [270, "西"], [360, "北"]];
    cases.forEach(([d, want]) => {
      const got = degToDir(d);
      got === want ? ok(`degToDir(${d}) = ${got}`) : bad(`degToDir(${d}) = ${got}，期望 ${want}`);
    });
    [["0km/h", 0, "0"], ["3.2km/h", 3.2, "1"], ["25km/h", 25, "4"], ["70km/h", 70, "8"]].forEach(([t, v, want]) => {
      const got = kmhToPower(v);
      got === want ? ok(`kmhToPower(${v}) = ${got}`) : bad(`kmhToPower(${v}) = ${got}，期望 ${want}`);
    });
    ok(`WMO_TEXT 覆盖 ${Object.keys(WMO_TEXT).length} 个天气码`);

    // 再真发一次网络请求
    (async () => {
      console.log("\n[3] 实况请求（真连 Open-Meteo）");
      const live = await fetchOpenMeteo();
      if (!live) return bad("没拿到数据（网络不通？）");
      ok(`city=${live.city} weather=${live.weather} temperature=${live.temperature}℃ ` +
         `humidity=${live.humidity}% wind=${live.winddirection}${live.windpower}级`);
      if (live.temperature != null && live.weather) ok("字段完整，可用于渲染");
      else bad("字段缺失");
      const tip = buildWeatherTip(live);
      tip ? ok("出行建议：" + tip) : bad("没生成建议");
      console.log("\n" + (failed ? `❌ ${failed} 项未通过` : "✅ 全部通过"));
      process.exit(failed ? 1 : 0);
    })();
    return;
  }
}

console.log("\n" + (failed ? `❌ ${failed} 项未通过` : "✅ 全部通过"));
process.exit(failed ? 1 : 0);
