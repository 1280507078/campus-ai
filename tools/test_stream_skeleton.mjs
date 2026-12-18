// @ts-check
/*
 * 两段式流式接线守卫。
 *
 * 第一段：空档骨架（由后端计算生成，耗时几百毫秒）→ 触发 `skeleton` 事件。
 * 第二段：模型正文（触发 `stage` 事件，最终触发 `plan` 事件）。
 *
 * 守卫事项：
 * ① 骨架仅由计算生成的空档数据生成，不调用模型。
 * ② 骨架不计入首字统计，首字仍由模型生成，否则指标会虚高。
 * ③ 骨架排除饭点时段，每天最多 4 段，避免等待面板被填满。
 * ④ 前端需识别 `skeleton` 事件，并具备对应样式。
 */
import fs from "node:fs";

const P = fs.readFileSync("backend/routers/planner.py", "utf8");
const J = fs.readFileSync("frontend/js/planner-plan.js", "utf8");
const C = fs.readFileSync("frontend/css/style.css", "utf8");
let pass = 0;
let fail = 0;

/** @param {string} name @param {boolean} cond @param {string} [detail] */
function check(name, cond, detail = "") {
  if (cond) { pass++; console.log(`  [PASS] ${name}${detail ? "  " + detail : ""}`); }
  else { fail++; console.log(`  [FAIL] ${name}${detail ? "  " + detail : ""}`); }
}

console.log("== 后端 ==");
check("实现里开了 on_skeleton 回调",
  /on_skeleton=None/.test(P) && /if on_skeleton:/.test(P));
check("骨架由 free_slots 算出来（不调模型）",
  /_sk = free_slots\(courses/.test(P) && /on_skeleton\(\{"days": _sk_out\}\)/.test(P));
check("骨架有独立事件名", /_sse\("skeleton", payload\)/.test(P));
check("骨架不计入首字（先 continue，再记 ttft）",
  /if event == "skeleton":[\s\S]{0,160}continue[\s\S]{0,220}if first_stage:/.test(P));
check("饭点不进骨架", /if not x\.get\("meal"\)/.test(P));
check("每天最多 4 段（等待面板不塞满）", /\[:4\]/.test(P));
check("天数仍受 7 天上限约束", /min\(MAX_PLAN_DAYS, _plan_days_of/.test(P));
check("骨架失败不影响正文",
  /骨架生成失败（不影响计划）/.test(P));

console.log("\n== 前端 ==");
check("认得 skeleton 事件", /ev\.event === "skeleton"/.test(J)
  && /wait\.skeleton\(ev\.data\)/.test(J));
check("等待面板有 skeleton() 方法", /skeleton\(data\) \{/.test(J));
check("骨架渲染成按天的胶囊", /wait-skel/.test(J) && /周\$\{escapeHtml\(d\.weekday/.test(J));
check("骨架有样式（含窄屏可换行）", /\.wait-skel \{/.test(C)
  && /flex-wrap: wrap/.test(C));
check("骨架先到也不提前摘掉等待面板（正文到才 stop）",
  /wait\.stop\(\)/.test(J) && /finally \{[\s\S]{0,80}wait\.stop\(\)/.test(J));

console.log("\n" + "=".repeat(56));
console.log(`  结论: ${pass} 通过 / ${fail} 失败`);
console.log("=".repeat(56));
process.exit(fail ? 1 : 0);
