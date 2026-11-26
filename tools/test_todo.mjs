/* 待办（todo.html）的前端契约测试（纯 Node，不开浏览器）
 *
 * 跑法：node tools/test_todo.mjs
 *
 * ## 为什么要有这个文件
 *
 * 1. **「待办不是第二套日程」这条设计最容易在改版里被破坏。**
 *    `courses.type="activity"` 已经能放"非课程安排"了。要是哪天有人给新建待办
 *    也加一个"第几节"下拉，产品里就会冒出两个能放待办的地方 ——
 *    用户第一步就不知道该往哪放，而"放进时间表"这个动作也随之失去意义。
 *
 * 2. **「不接情绪」是此处唯一一条产品红线。**
 *    倒计时 / 逾期标红 / 连续打卡 / 拖延统计是待办 App 的标准套路，
 *    但会把「没做完」变成压力源，和情绪陪伴的定位直接打架
 *    （一边说「没做完也别太怪自己」，一边把没做完的事标红）。
 *    这条没有报错、没有崩溃，只有用户慢慢觉得这 App 在催用户 —— 所以必须静态钉住。
 *
 * 3. **四个子页的胶囊顺序是用户指定的**（时间表 / 待办 / 日程提醒 / 学业规划），
 *    少写一个页面、或者顺序排错，都不会报错。
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (p) => fs.readFileSync(path.join(ROOT, p), "utf8");

/*剥掉 JS 注释再做源码断言。
  本项目的注释里**故意**写着反例（「不做倒计时」「不许加节次」），
     不剥就会把正确实现判成失败 —— 这种情况已经出现过几次。
*/
const stripJs = (s) => s
  .replace(/\/\*[\s\S]*?\*\//g, "")
  .replace(/(^|[^:"'\\])\/\/[^\n]*/g, "$1")
  .replace(/<!--[\s\S]*?-->/g, "");

let pass = 0, fail = 0;
function check(title, cond, detail = "") {
  if (cond) { pass++; console.log(`  [PASS] ${title}${detail ? "  " + detail : ""}`); }
  else { fail++; console.log(`  [FAIL] ${title}  ${detail}`); }
}

const page = read("frontend/todo.html");
const js = read("frontend/js/todo.js");
const pageSrc = stripJs(page);
const jsSrc = stripJs(js);
const css = read("frontend/css/style.css");
const today = read("frontend/js/today-card.js");
const todaySrc = stripJs(today);

/* ============================================================
   ① 页面与全站约定
   ============================================================ */
console.log("\n--- ① 页面与全站约定 ---");
check("todo.html / js/todo.js 都在", page.length > 0 && js.length > 0);
check("页面有 <main id=\"main\">", /<main id="main"/.test(page));
check("head 里有防闪烁主题脚本", /localStorage\.getItem\("theme"\)/.test(page));
check("静态资源带构建号版本（?v=）", /todo\.js\?v=/.test(page));
check("顶栏高亮仍走 planner（待办是「学习规划」这一组里的子页，不新增顶栏入口）",
  /renderTopbar\("planner"\)/.test(js));
check("页面里的输入控件都有 label[for]（全站无障碍约定）",
  /<label[^>]*for="tf-title"/.test(page) && /<label[^>]*for="tf-due"/.test(page));
check("★ 可点的都是真元素（button/a），没有 div+onclick",
  !/<(div|span)[^>]*onclick=/.test(jsSrc));

/* ============================================================
   ② 四个子页的胶囊顺序（用户指定）
   ============================================================ */
console.log("\n--- ② 子页胶囊：时间表 / 待办 / 日程提醒 / 学业规划 ---");
const WANT = ["planner.html", "todo.html", "reminder.html", "plan.html"];
for (const f of WANT) {
  const src = read("frontend/" + f);
  const hrefs = [...src.matchAll(/class="subnav-pill[^"]*"\s+href="([^"]+)"/g)].map((m) => m[1]);
  check(`${f} 的胶囊顺序正确`, JSON.stringify(hrefs) === JSON.stringify(WANT), JSON.stringify(hrefs));
  check(`  ${f} 的当前页高亮只有一个`,
    (src.match(/subnav-pill active/g) || []).length === 1);
}

/* ============================================================
   ③ ★★ 待办**不是**第二套日程
   ============================================================ */
console.log("\n--- ③ 待办不是第二套日程（节次只属于「放进时间表」）---");
check("★ 新建待办的表单里**没有**节次选择器（只有标题 + 截止日期）",
  !/id="tf-slot"/.test(pageSrc) && /id="tf-title"/.test(pageSrc) && /id="tf-due"/.test(pageSrc));
check("★ 唯一的节次选择器在「放进时间表」的表单里", /id="tp-slot"/.test(jsSrc));
const slice = (a, b) => {
  const i = jsSrc.indexOf(a), j = jsSrc.indexOf(b);
  return i >= 0 && j > i ? jsSrc.slice(i, j) : "";
};
const rowSrc = slice("function rowHtml", "function render");
const whenSrc = slice("function whenHint", "function placeFormHtml");
check("★ 待办行本身**不渲染节次/时间字段**（时间状态交给 whenHint 读后端的 placed_label）",
  rowSrc.length > 0 && !/slot_order/.test(rowSrc) && /whenHint\(t\)/.test(rowSrc),
  rowSrc ? "" : "切不出 rowHtml 这一段");
check("★ whenHint 读的是后端算好的 placed_label，不是前端拿节次自己拼",
  whenSrc.length > 0 && /placed_label/.test(whenSrc) && !/slot_order/.test(whenSrc));
check("★ 「放进时间表」走的是后端 /todo/{id}/place（复用 courses 表，不另建一套）",
  /\/todo\/\$\{id\}\/place/.test(jsSrc));
check("★ 日期留空时**不自己补今天**（那会把「放进周三」悄悄变成「放进今天」）",
  /if \(!date\)/.test(jsSrc));
check("冲突（409）时保留表单让用户改，不是一关了之",
  /catch[\s\S]{0,320}render\(\)/.test(jsSrc));

/* ============================================================
   ④ ★★ 不接情绪：不做倒计时 / 逾期标红 / 打卡
   ============================================================ */
console.log("\n--- ④ 不接情绪（产品红线）---");
const BANNED = ["还剩", "剩余", "天后", "逾期", "超期", "已过期", "打卡", "streak", "overdue", "daysLeft", "priority"];
for (const w of BANNED) {
  check(`源码里没有「${w}」（倒计时/逾期/打卡那一套）`,
    !pageSrc.includes(w) && !jsSrc.includes(w) && !today.includes(w));
}
check("★ 截止日期只当事实显示（截止 MM-DD），不算天数",
  /due_date\.slice\(5\)/.test(jsSrc) && !/Math\.(ceil|round|floor)\([^)]*due/.test(jsSrc));
check("★ .todo-due 不用危险色（不许因为过期变红）",
  !/\.todo-due\s*\{[^}]*danger/.test(css));
check("★ CSS 里没有任何 overdue/late/urgent 这类催办类名",
  !/\.todo-(overdue|late|urgent|warn|alert)/.test(css));
check("页面上写清了「不催你」这条定位",
  /不倒计时/.test(page) && /标红/.test(page));
check("完成后是一句松口气的话，不是「你完成了 N 项」这种 KPI 口吻",
  /剩下的时间交给你/.test(jsSrc));

/* ============================================================
   ⑤ 细节：完成态 / AI 标记 / 空态 / 今日卡片那一行
   ============================================================ */
console.log("\n--- ⑤ 完成态 / AI 标记 / 空态 / 今日卡片 ---");
check("勾选框是 <button role=\"checkbox\">（能聚焦、键盘可用）",
  /<button class="todo-check"[^>]*role="checkbox"/.test(jsSrc));
check("勾选框带 aria-checked（读屏能读出完成状态）", /aria-checked=/.test(jsSrc));
check("★ 「AI 记的」只在 source===\"agent\" 时出现（谁建的必须是真的）",
  /t\.source === "agent"/.test(jsSrc));
check("空态指向学业规划，并给出「说一句话就能记下来」的例子",
  /plan\.html/.test(jsSrc) && /记一下/.test(jsSrc));
check("已完成的折叠在 <details> 里（不占主视线）", /todo-done-box/.test(jsSrc));
check("★ 今日卡片那一行说的是「没安排时间」而不是「今天还有」",
  // 必须剥注释：today-card.js 的注释里**故意**写着「不能说『今天还有 N 件事』」，
  //    不剥就会把正确实现判成失败（这种情况本项目出现过几次）。
  /另外还有/.test(todaySrc) && /没安排时间/.test(todaySrc) && !/今天还有[^<]*件/.test(todaySrc));
check("★ 待办 0 条时那一行不出现（不留一句「0 件事」）", /TODAY_TODOS > 0/.test(today));
check("★ 今日卡片只拉条数、不把待办清单搬过去（列表只属于待办页）",
  /\/todo\/list\?status=open/.test(today) && !/todo-item/.test(today));

/* ============================================================
   ⑥ 编辑
   ============================================================
*/
console.log("\n--- ⑥ 编辑已添加的待办 ---");
const editSrc = slice("function editFormHtml", "function rowHtml");
check("★ 每一行都有「编辑」按钮（走 openEdit）", /onclick="openEdit\(\$\{t\.id\}\)"/.test(jsSrc));
check("编辑表单存在，且只渲染在正在编辑的那一条上",
  editSrc.length > 0 && /editing \? editFormHtml\(t\)/.test(jsSrc));
check("★ 走 PATCH（局部更新，不传的字段服务端不动）",
  /method: "PATCH"/.test(jsSrc) && /body: \{ title: title, due_date: dueEl\.value/.test(jsSrc));
check("★ **编辑表单里没有节次选择器** —— 改了时间就等于把待办做成第二套日程",
  !/id="te-slot"|slot_order/.test(editSrc));
// jsSrc 已剥注释，所以只能断言代码本身，不能断言那句「与…互斥」的注释
const openPlaceSrc = slice("function openPlace", "function cancelPlace");
const openEditSrc = slice("function openEdit", "function cancelEdit");
check("★ 「编辑」与「放进时间表」互斥：一次只展开一个表单",
  /editingId = 0/.test(openPlaceSrc) && /placingId = 0/.test(openEditSrc),
  `openPlace=${openPlaceSrc.length} openEdit=${openEditSrc.length}`);
check("编辑表单的两个字段都有 label[for]（全站无障碍约定）",
  /<label for="te-title"/.test(editSrc) && /<label for="te-due"/.test(editSrc));
check("内容为空时不提交（不在界面上先清空再报错）", /if \(!title\)/.test(jsSrc));
check("保存失败时保留表单，不丢掉刚敲的字", /catch[\s\S]{0,260}render\(\)/.test(jsSrc));
check("回车即保存（列表页改一条不该非用鼠标不可）",
  /onkeydown="if \(event\.key === 'Enter'\)/.test(editSrc));
check("保存成功后给一句「已保存」", /toast\("已保存"\)/.test(jsSrc));
check("编辑态下不显示那三个行操作按钮（表单里有保存/取消，不重复）",
  /<div class="todo-acts">\$\{editing \? "" : `/.test(jsSrc));

console.log("\n" + "=".repeat(60));
console.log(`  结论: ${pass} 通过 / ${fail} 失败`);
console.log("=".repeat(60) + "\n");
process.exit(fail ? 1 : 0);
