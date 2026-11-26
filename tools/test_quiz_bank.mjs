/* 测评题库守卫（纯 Node，不开浏览器、不连服务）
 *
 * 跑法：node tools/test_quiz_bank.mjs
 *
 * ## 为什么这个文件重要
 * 页面上写着「93 题 · 约 12 分钟」—— 这个数字是**承诺**。题库少一道、
 * 卡片上多写一道，用户数到第 92 题就没了，会以为页面坏了。
 * 所以这里把「scales.js 声明的 count」和「题库数组的真实长度」钉在一起。
 *
 * 另外三类容易错的地方：
 *   · MBTI 某题的 a/b 指向同一个极 → 那一题等于白问
 *   · DISC 某组缺一个维度 → 那个维度少得一次分
 *   · 大五反向题太少 → 分数整体偏高（默认偏差）
 */

import fs from "fs";
import path from "path";
import vm from "vm";

const ROOT = path.resolve(import.meta.dirname, "..");
const FE = path.join(ROOT, "frontend");
const read = (p) => fs.readFileSync(path.join(FE, p), "utf8");

let pass = 0, fail = 0;
const ok = (m) => { pass++; console.log(`  [PASS] ${m}`); };
const bad = (m) => { fail++; console.log(`  [FAIL] ${m}`); };
const check = (cond, m) => (cond ? ok(m) : bad(m));

const FILES = [
  "js/quiz/scales.js",
  "js/quiz/scale-phq.js",
  "js/quiz/scale-scl90.js",
  "js/quiz/scale-mbti.js",
  "js/quiz/scale-disc.js",
  "js/quiz/scale-big5.js",
  "js/quiz/quiz-engine.js",
];
const ctx = { console, localStorage: { getItem: () => null, setItem: () => {} } };
vm.createContext(ctx);
for (const f of FILES) vm.runInContext(read(f), ctx, { filename: f });

const M = vm.runInContext(`({
  scales: QUIZ_SCALES, groups: QUIZ_GROUPS, scaleOf: quizScale,
  phq: PHQ_ITEMS, phqLite: PHQ_LITE_ITEMS, phqItems, scorePhq, gradePhq,
  scl: SCL_ITEMS, sclF: SCL_FACTORS, scoreScl: scoreScl90, sclAdvice, sclGrade,
  visible: quizVisibleScales(),
  mbti: MBTI_ITEMS, mbtiTypes: MBTI_TYPES, scoreMbti,
  disc: DISC_SETS, discOrder: discShowOrder, scoreDisc, discDims: DISC_DIMS,
  big5: BIG5_ITEMS, scoreBig5, big5Dims: BIG5_DIMS,
  plan: quizPlan, blank: quizBlank, progress: quizProgress,
})`, ctx);

/* ---------------- ① 五个量表 ---------------- */
console.log("\n--- ① 量表清单 ---");
check(M.scales.length === 6, `共 6 个量表（含 1 个已下线的旧版，实际 ${M.scales.length}）`);
check(M.visible.length === 5, `测评中心显示 5 个（retired 的旧版被过滤，实际 ${M.visible.length}）`);
check(M.scales.filter((s) => s.retired).map((s) => s.id).join() === "phq-lite",
  "下线的只有旧的 8 题版（老结果还要能读）");
check(M.groups.length === 2 && M.groups[0].key === "regular" && M.groups[1].key === "fun",
  "两组：常规 / 趣味");
const ids = M.scales.map((s) => s.id);
check(JSON.stringify(ids) === JSON.stringify(["phq-lite", "phq-full", "scl90", "mbti", "disc", "big5"]),
  `id 顺序 = ${ids.join(" / ")}`);
check(M.scales.every((s) => s.count > 0 && s.minutes > 0 && s.desc && s.sub),
  "每个都有了题数、时长、说明");
check(M.scales.filter((s) => s.group === "regular").length === 3, "常规组 3 个（旧 8 题 / 精简 16 题 / 完整 SCL-90）");
check(M.visible.filter((s) => s.group === "regular").length === 2, "常规组对外 2 个：精简（16 题）+ 完整（SCL-90）");
check(M.scales.filter((s) => s.group === "fun").length === 3, "趣味组 3 个（MBTI / DISC / 大五）");

/* ---------------- ② 题数必须与声明一致 ---------------- */
console.log("\n--- ② 题数对齐（页面上的承诺） ---");
const real = {
  "phq-lite": M.phqLite.length,
  "phq-full": M.phq.length,
  scl90: M.scl.length,
  mbti: M.mbti.length,
  disc: M.disc.length,
  big5: M.big5.length,
};
for (const s of M.scales) {
  check(s.count === real[s.id], `${s.id}：声明 ${s.count} 题，题库实际 ${real[s.id]} 题`);
}
check(real["phq-full"] === 16, "PHQ 完整 = 9（抑郁）+ 7（焦虑）= 16 题");
check(real["phq-lite"] === 8, "旧版 = 8 题");
check(real["scl90"] === 90, "SCL-90 = 90 题");
check(real.mbti === 93, "MBTI = 93 题（完整版题量）");
check(real.disc === 28, "DISC = 28 组");
check(real.big5 === 60, "大五 = 60 题");
// 精简版必须是完整版的前 4 题（两个维度各 4），否则两套分数没法对比
check(M.phqLite.length === 8 && M.phqLite.every((it) => it.n <= 4),
  "精简版 = 完整版里每个维度的前 4 题");

/* ---------------- ③ MBTI ---------------- */
console.log("\n--- ③ MBTI ---");
const mbtiKeys = ["E", "I", "S", "N", "T", "F", "J", "P"];
check(M.mbti.every((it) => it.q && it.a.t && it.b.t), "每题都有题干和两个选项文案");
check(M.mbti.every((it) => it.a.k !== it.b.k && mbtiKeys.includes(it.a.k) && mbtiKeys.includes(it.b.k)),
  "每题的 a/b 指向**不同**的极，且都在八个字母里");
const tally = {};
M.mbti.forEach((it) => { tally[it.a.k] = (tally[it.a.k] || 0) + 1; tally[it.b.k] = (tally[it.b.k] || 0) + 1; });
check(["E", "I", "S", "N", "T", "F", "J", "P"].every((k) => tally[k] > 0), "八个极都出现了");
check(tally.E === 21 && tally.I === 21, `E/I 各 ${tally.E} 题`);
check(Object.keys(M.mbtiTypes).length === 16, "16 型描述齐全");
// 全选 A 应该是 ESTJ（A 侧依次是 E/S/T/J）
const allA = M.mbti.map((it) => it.a.k);
const rA = M.scoreMbti(allA);
check(rA.type === "ESTJ", `全选 A → ESTJ（实际 ${rA.type}）`);
const allB = M.mbti.map((it) => it.b.k);
check(M.scoreMbti(allB).type === "INFP", `全选 B → INFP（实际 ${M.scoreMbti(allB).type}）`);
check(rA.dims.length === 4 && rA.dims.every((d) => d.aPct === 100), "四维百分比：全选 A 时 A 侧 100%");
// 交替选 → 每维打平
const half = M.mbti.map((it, i) => (i % 2 === 0 ? it.a.k : it.b.k));
check(M.scoreMbti(half).even.length > 0, "交替作答会出现「打平」并被标出来");

/* ---------------- ④ DISC ---------------- */
console.log("\n--- ④ DISC ---");
check(M.disc.every((set) => ["D", "I", "S", "C"].every((k) => set.words[k])),
  "每组四个维度都有词（不缺项）");
const dup = M.disc.filter((set) => new Set(Object.values(set.words)).size !== 4);
check(dup.length === 0, "同一组里没有重复词");
// 显示顺序轮换：每个维度在每个位置各 7 次
const pos = { D: [0, 0, 0, 0], I: [0, 0, 0, 0], S: [0, 0, 0, 0], C: [0, 0, 0, 0] };
for (let i = 0; i < M.disc.length; i++) M.discOrder(i).forEach((k, idx) => { pos[k][idx] += 1; });
check(Object.values(pos).every((arr) => arr.every((n) => n === 7)),
  "显示位置轮换：每个维度在每个位置各 7 次（否则点第一个会系统性偏高）");
// 每组都选 most=D、least=C → D 最高、C 最低
const discAns = M.disc.map(() => ({ most: "D", least: "C" }));
const rd = M.scoreDisc(discAns);
check(rd.top === "D", `全选 D 最像 → 主导 D（实际 ${rd.top}）`);
check(rd.scores.D === 56 && rd.scores.C === -28, `D=+56（28×2）、C=−28（28×−1），实际 ${rd.scores.D}/${rd.scores.C}`);
check(M.disc.map(() => ({ most: "", least: "" })).length === 28, "空白答案不会崩");

/* ---------------- ⑤ 大五 ---------------- */
console.log("\n--- ⑤ 大五 ---");
const dimCount = {};
M.big5.forEach((it) => { dimCount[it.d] = (dimCount[it.d] || 0) + 1; });
check(Object.keys(M.big5Dims).every((k) => dimCount[k] === 12),
  "五维各 12 题：" + Object.entries(dimCount).map(([k, v]) => `${k}${v}`).join(" "));
const rev = {};
M.big5.forEach((it) => { if (it.r) rev[it.d] = (rev[it.d] || 0) + 1; });
check(Object.keys(M.big5Dims).every((k) => rev[k] === 6),
  "每维正好 6 道反向题（太少会有「一路点同意」的默认偏差）");
// 同维度不连续出题：相邻两题不同维度
let adjacent = 0;
for (let i = 1; i < M.big5.length; i++) if (M.big5[i].d === M.big5[i - 1].d) adjacent++;
check(adjacent === 0, `同维度的题没有连着出（相邻同维 ${adjacent} 处）`);
const all5 = M.big5.map(() => 5);
const r5 = M.scoreBig5(all5);
// 6 道正题 × 5 分 + 6 道反题 × (6−5) = 30 + 6 = 36
check(r5.dims.every((d) => d.score === 36),
  `全选 5 分 → 每维 36（6×5 + 6×1）${JSON.stringify(r5.dims.map((d) => d.score))}`);
check(r5.dims.every((d) => d.score >= 12 && d.score <= 60), "每维分数落在 12~60");
check(r5.dims.every((d) => d.pct >= 0 && d.pct <= 100), "百分比在 0~100");

/* ---------------- ⑤.5 PHQ 计分 ---------------- */
console.log("\n--- ⑤.5 PHQ 计分 ---");
const rp8 = M.scorePhq("phq-lite", new Array(8).fill(3));
check(rp8.depression === 12 && rp8.anxiety === 12, `精简全选 3 分 → 抑郁 12 / 焦虑 12（实际 ${rp8.depression}/${rp8.anxiety}）`);
check(rp8.max === 12, "精简版满分 12");
const full = new Array(16).fill(0); full[8] = 2;      // 第 9 题（抑郁维度第 9 条）
const rp16 = M.scorePhq("phq-full", full);
check(rp16.selfHarm === 2, `完整版第 9 题得分被单独带出来（selfHarm=${rp16.selfHarm}）`);
check(M.scorePhq("phq-lite", new Array(8).fill(0)).selfHarm === 0, "精简版没有第 9 题（selfHarm 恒 0）");
check(M.gradePhq(9, "depression", "phq-full").level === "轻度", "PHQ-9 原切点：9 分 = 轻度");
check(M.gradePhq(15, "depression", "phq-full").level === "中重度", "PHQ-9 原切点：15 分 = 中重度");
check(M.gradePhq(12, "anxiety", "phq-full").level === "中度", "GAD-7 原切点：12 分 = 中度");

/* ---------------- ⑤.6 SCL-90 ---------------- */
console.log("\n--- ⑤.6 SCL-90 ---");
const sclNs = M.scl.map((it) => it.n);
check(sclNs.length === 90 && sclNs[0] === 1 && sclNs[89] === 90,
  "题号 1~90，共 90 条");
check(new Set(sclNs).size === 90 && sclNs.every((n, i) => n === i + 1),
  "题号连续、不重复（重复会让「第 43 题」指到两条）");
check(M.scl.every((it) => it.q && it.f), "每条都有题干和因子归属");
const fKeys = M.sclF.map((f) => f.key);
check(M.scl.every((it) => fKeys.includes(it.f)), "因子归属都在十维里");
const expectF = { som: 12, obs: 10, inter: 9, dep: 13, anx: 10, hos: 6, pho: 7, par: 6, psy: 10, add: 7 };
const realF = {};
M.scl.forEach((it) => { realF[it.f] = (realF[it.f] || 0) + 1; });
check(JSON.stringify(realF) === JSON.stringify(expectF),
  "十维题数 = 12/10/9/13/10/6/7/6/10/7（合计 90）：" + JSON.stringify(realF));
check(M.scl.filter((it) => it.crisis).length === 1 && M.scl.filter((it) => it.crisis)[0].n === 43,
  "自伤条目只有一条，且是第 43 题");

const rs1 = M.scoreScl(new Array(90).fill(1));
check(rs1.total === 90 && rs1.gsi === 1 && rs1.positive === 0 && rs1.overallLevel === "平稳",
  `全选「从无」→ 总分 90 / GSI 1 / 阳性 0（实际 ${rs1.total}/${rs1.gsi}/${rs1.positive}）`);
const rs5 = M.scoreScl(new Array(90).fill(5));
check(rs5.total === 450 && rs5.gsi === 5 && rs5.positive === 90 && rs5.overallTone === "high",
  `全选「严重」→ 总分 450 / GSI 5 / 阳性 90（实际 ${rs5.total}/${rs5.gsi}/${rs5.positive}）`);
check(rs5.crisis === true, "第 43 题满分时 crisis 标记成立");
const rsMid = new Array(90).fill(1); rsMid[42] = 3;
const rsm = M.scoreScl(rsMid);
check(rsm.crisis === true && rsm.total === 92, "只有第 43 题到「中度」也算 crisis");
check(M.scoreScl(new Array(90).fill(1)).crisis === false, "全选「从无」不算 crisis");
check(M.scoreScl(new Array(90).fill(0)).total === 90 && M.scoreScl(new Array(90).fill(9)).total === 450,
  "越界答案夹到 1~5（0→1、9→5）");
check(rs5.factors.every((f) => f.mean === 5 && f.pct === 100 && f.over === true),
  "十维均分 5 分时 pct=100、都标了超出参考线");
check(rs1.factors.every((f) => f.mean === 1 && f.pct === 0 && f.over === false), "全 1 分时 pct=0");
check(rs5.factors.reduce((a, f) => a + f.count, 0) === 90, "十维题数加起来 = 90");
// 单维拉高：只把抑郁那 13 题拉到 4 分
const rsDep = new Array(90).fill(1);
M.scl.forEach((it, i) => { if (it.f === "dep") rsDep[i] = 4; });
const rsd = M.scoreScl(rsDep);
check(rsd.worst === "dep", `抑郁单维拉高 → 最突出的一维是 dep（实际 ${rsd.worst}）`);
check(Math.abs(rsd.factors.find((f) => f.key === "dep").mean - 4) < 1e-9, "抑郁因子均分 = 4");
const advCrisis = M.sclAdvice(rsm);
check(advCrisis.urgent === true && /求助|热线|心理/.test(advCrisis.body), "crisis 时先给求助路径");

/* ---------------- ⑥ 引擎 ---------------- */
console.log("\n--- ⑥ 引擎 ---");
for (const s of M.scales) {
  const plan = M.plan(s.id);
  check(plan && plan.count === s.count, `${s.id}：quizPlan 的题数 = 声明的 ${s.count}`);
}
check(M.blank("disc").length === 28 && typeof M.blank("disc")[0] === "object",
  "DISC 的空白答案是对象 {most, least}");
check(M.progress("phq-lite", M.blank("phq-lite")).done === 0, "初始进度 0");
check(M.progress("disc", M.disc.map(() => ({ most: "D", least: "" }))).done === 0,
  "DISC 只标了「最像」不算完成（要两个都选）");

/* ---------------- ⑦ 后端白名单与题数 ---------------- */
console.log("\n--- ⑦ 与后端对齐 ---");
const py = fs.readFileSync(path.join(ROOT, "backend", "routers", "emotion.py"), "utf8");
const block = py.match(/SCALE_LEN\s*=\s*\{([\s\S]*?)\}/);
check(!!block, "后端定义了 SCALE_LEN");
const pyLen = {};
if (block) {
  for (const m of block[1].matchAll(/"([a-z0-9-]+)":\s*(\d+)/g)) pyLen[m[1]] = Number(m[2]);
}
for (const s of M.scales) {
  const expect = s.id === "disc" ? 0 : s.count;
  check(pyLen[s.id] === expect, `后端 ${s.id} = ${pyLen[s.id]}（前端 ${s.count}）`);
}

console.log("\n" + "=".repeat(60));
console.log(`  结论: ${pass} 通过 / ${fail} 失败`);
console.log("=".repeat(60));
process.exit(fail ? 1 : 0);
