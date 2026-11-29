// @ts-check
/* 粒子滤波的数值测试：直线行走 + ±30 米定位噪声，滤波后的误差应明显小于原始点。
   用固定种子的 LCG 替换 Math.random，结果可复现。 */
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const WF = require("../frontend/js/walk-filter.js");

let pass = 0;
let fail = 0;
/** @param {string} name @param {boolean} cond @param {string} [detail] */
function check(name, cond, detail = "") {
  if (cond) { pass++; console.log(`  [PASS] ${name}${detail ? "  " + detail : ""}`); }
  else { fail++; console.log(`  [FAIL] ${name}${detail ? "  " + detail : ""}`); }
}

let seed = 20261127;
Math.random = () => {
  seed = (seed * 1103515245 + 12345) % 2147483648;
  return seed / 2147483648;
};
function gauss() {
  let u = 0, v = 0;
  while (!u) u = Math.random();
  while (!v) v = Math.random();
  return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v);
}

const START = [119.4450, 26.0040];
const STEP_M = 1.4;
const LAT_PER_M = 1 / 110540;
let truth = START.slice();
let state = null;
let rawErr = 0;
let fltErr = 0;
let n = 0;
let fallbacks = 0;

for (let i = 1; i <= 220; i++) {
  truth = [truth[0], truth[1] + STEP_M * LAT_PER_M];
  const fix = [truth[0] + gauss() * 30 / (111320 * Math.cos(26 * Math.PI / 180)),
               truth[1] + gauss() * 30 / 110540];
  const r = WF.step(state, fix, 30, 0, 1, null);
  state = r.state;
  if (r.fallback) fallbacks++;
  if (i > 40) {                       // 前 40 步是收敛期，不计误差
    rawErr += WF._meters(fix, truth);
    fltErr += WF._meters(r.pos, truth);
    n++;
  }
}

const rawAvg = rawErr / n;
const fltAvg = fltErr / n;
console.log(`\n  原始平均误差 ${rawAvg.toFixed(1)} 米 / 滤波 ${fltAvg.toFixed(1)} 米（${n} 步）`);
check("滤波误差小于原始点", fltAvg < rawAvg * 0.8, `${fltAvg.toFixed(1)} < ${rawAvg.toFixed(1)}*0.8`);
check("滤波不会频繁跑飞（回退次数 < 10%）", fallbacks < 22, String(fallbacks));
check("输出是合法经纬度", Number.isFinite(state.pos[0]) && Number.isFinite(state.pos[1]));
check("粒子数保持 120", state.particles.length === 120, String(state.particles.length));

// 静止时不应持续漂移
let st2 = null;
let first = null;
for (let i = 0; i < 60; i++) {
  const r = WF.step(st2, START, 8, 0, 1, null);
  st2 = r.state;
  if (i === 20) first = r.pos;
}
const drift = WF._meters(first, st2.pos);
check("静止 40 秒漂移 < 8 米", drift < 8, drift.toFixed(1) + " 米");

console.log("\n" + "=".repeat(56));
console.log(`  结论: ${pass} 通过 / ${fail} 失败`);
console.log("=".repeat(56));
process.exit(fail ? 1 : 0);
