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
const COMMON = stripJs(read("frontend/js/common.js"));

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
check("可点的都是真元素（button/a），没有 div+onclick",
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
   ③ 待办**不是**第二套日程
   ============================================================ */
console.log("\n--- ③ 待办不是第二套日程（节次只属于「放进时间表」）---");
check("新建待办的表单里**没有**节次选择器（只有标题 + 截止日期）",
  !/id="tf-slot"/.test(pageSrc) && /id="tf-title"/.test(pageSrc) && /id="tf-due"/.test(pageSrc));
check("唯一的节次选择器在「放进时间表」的表单里", /id="tp-slot"/.test(jsSrc));
const slice = (a, b) => {
  const i = jsSrc.indexOf(a), j = jsSrc.indexOf(b);
  return i >= 0 && j > i ? jsSrc.slice(i, j) : "";
};
const rowSrc = slice("function rowHtml", "function render(");
const whenSrc = slice("function whenHint", "function placeFormHtml");
check("待办行本身**不渲染节次/时间字段**（时间状态交给 whenHint 读后端的 placed_label）",
  rowSrc.length > 0 && !/slot_order/.test(rowSrc) && /whenHint\(t\)/.test(rowSrc),
  rowSrc ? "" : "切不出 rowHtml 这一段");
check("whenHint 读的是后端算好的 placed_label，不是前端拿节次自己拼",
  whenSrc.length > 0 && /placed_label/.test(whenSrc) && !/slot_order/.test(whenSrc));
check("「放进时间表」走的是后端 /todo/{id}/place（复用 courses 表，不另建一套）",
  /\/todo\/\$\{id\}\/place/.test(jsSrc));
check("日期留空时**不自己补今天**（那会把「放进周三」悄悄变成「放进今天」）",
  /if \(!date\)/.test(jsSrc));
check("冲突（409）时保留表单让用户改，不是一关了之",
  /catch[\s\S]{0,320}render\(\)/.test(jsSrc));

/* ============================================================
   ④ 不接情绪：不做倒计时 / 逾期标红 / 打卡
   ============================================================ */
console.log("\n--- ④ 不接情绪（产品红线）---");
const BANNED = ["还剩", "剩余", "天后", "逾期", "超期", "已过期", "打卡", "streak", "overdue", "daysLeft", "priority"];
for (const w of BANNED) {
  check(`源码里没有「${w}」（倒计时/逾期/打卡那一套）`,
    !pageSrc.includes(w) && !jsSrc.includes(w) && !today.includes(w));
}
check("截止日期只当事实显示（截止 MM-DD），不算天数",
  /due_date\.slice\(5\)/.test(jsSrc) && !/Math\.(ceil|round|floor)\([^)]*due/.test(jsSrc));
check(".todo-due 不用危险色（不许因为过期变红）",
  !/\.todo-due\s*\{[^}]*danger/.test(css));
check("CSS 里没有任何 overdue/late/urgent 这类催办类名",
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
check("「AI 记的」只在 source===\"agent\" 时出现（谁建的必须是真的）",
  /t\.source === "agent"/.test(jsSrc));
check("空态指向学业规划，并给出「说一句话就能记下来」的例子",
  /plan\.html/.test(jsSrc) && /记一下/.test(jsSrc));
check("已完成的折叠在 <details> 里（不占主视线）", /todo-done-box/.test(jsSrc));
check("今日卡片那一行说的是「没安排时间」而不是「今天还有」",
  // 必须剥注释：today-card.js 的注释里**故意**写着「不能说『今天还有 N 件事』」，
  //    不剥就会把正确实现判成失败（这种情况本项目出现过几次）。
  /另外还有/.test(todaySrc) && /没安排时间/.test(todaySrc) && !/今天还有[^<]*件/.test(todaySrc));
check("待办 0 条时那一行不出现（不留一句「0 件事」）", /TODAY_TODOS > 0/.test(today));
check("今日卡片只拉条数、不把待办清单搬过去（列表只属于待办页）",
  /\/todo\/list\?status=open/.test(today) && !/todo-item/.test(today));

/* ============================================================
   ⑥ 编辑
   ============================================================
*/
console.log("\n--- ⑥ 编辑已添加的待办 ---");
const editSrc = slice("function editFormHtml", "function rowHtml");
check("每一行都有「编辑」按钮（走 openEdit）", /onclick="openEdit\(\$\{t\.id\}\)"/.test(jsSrc));
check("编辑表单存在，且只渲染在正在编辑的那一条上",
  editSrc.length > 0 && /editing \? editFormHtml\(t\)/.test(jsSrc));
check("走 PATCH（局部更新，不传的字段服务端不动）",
  /method: "PATCH"/.test(jsSrc) && /due_date: dueEl\.value/.test(jsSrc)
  && /note: \(noteEl && noteEl\.value\)/.test(jsSrc));
check("**编辑表单里没有节次选择器** —— 改了时间就等于把待办做成第二套日程",
  !/id="te-slot"|slot_order/.test(editSrc));
// jsSrc 已剥注释，所以只能断言代码本身，不能断言那句「与…互斥」的注释
const openPlaceSrc = slice("function openPlace", "function cancelPlace");
const openEditSrc = slice("function openEdit", "function cancelEdit");
check("「编辑」与「放进时间表」互斥：一次只展开一个表单",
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

/* ============================================================
   ⑦ 说明（note）全流程：能写、能改、列表里能看见
   ============================================================ */
console.log("\n--- ⑦ 说明：添加 / 编辑 / 列表三处都要有 ---");
check("添加表单里有说明输入框（可选）",
  /id="tf-note"/.test(pageSrc) && /<label[^>]*for="tf-note"/.test(page));
check("编辑表单里有说明输入框",
  /id="te-note"/.test(jsSrc) && /<label for="te-note"/.test(jsSrc));
check("新增时把 note 一起发出去（后端字段一直有，前端不传就等于没有）",
  /body: \{ title: title, due_date: due \|\| "", note: note \|\| ""/.test(jsSrc)
  && /tag: tag \|\| ""/.test(jsSrc));
check("编辑时也发 note（PATCH 只改传上来的字段）",
  /note: \(noteEl && noteEl\.value\) \|\| ""/.test(jsSrc));
check("列表里显示说明（写了却看不见，等于白写）",
  /function noteHtml/.test(jsSrc) && /class="todo-note"/.test(jsSrc));
check("说明有换行/长文本的排版（pre-wrap + 断词）",
  /\.todo-note\s*\{[^}]*white-space:\s*pre-wrap/.test(css));

/* ============================================================
   ⑧ 搜索 + 按日期分组
   ============================================================ */
console.log("\n--- ⑧ 搜索 + 分组 ---");
check("搜索框有 label（无障碍）",
  /id="tf-q"/.test(pageSrc) && /<label[^>]*for="tf-q"/.test(page));
check("搜索同时匹配标题和说明", /t\.title \+ " " \+ \(t\.note \|\| ""\)/.test(jsSrc));
check("搜不到时有专门的空态 + 清空搜索（不是「还没有待办」）",
  /emptySearchHtml/.test(jsSrc) && /clearSearch\(\)/.test(jsSrc));
check("分组按日期归类（今天/明天/本周/以后/没定日期）",
  /label: "今天"/.test(jsSrc) && /label: "明天"/.test(jsSrc)
  && /label: "本周"/.test(jsSrc) && /label: "没定日期"/.test(jsSrc));
check("分组只是归类，没有按天数排序或算剩余天数的代码",
  !/Math\.(ceil|round|floor)\([^)]*due/.test(jsSrc) && /bucketOf/.test(jsSrc));
check("搜索时不再分组（结果少，分组更碎）", /if \(KEY\.trim\(\)\)/.test(jsSrc));

/* ============================================================
   ⑨ 批量：勾几条一起完成 / 删除
   ============================================================ */
console.log("\n--- ⑨ 批量操作 ---");
check("批量走一个接口（不是前端循环发 N 次 PATCH）",
  /api\("\/todo\/batch", \{ method: "POST", body: \{ ids: ids, action: "done" \} \}\)/.test(jsSrc));
check("批量条只在批量模式下出现（默认 hidden，不挤占列表）",
  /id="todo-batch" hidden/.test(pageSrc) && /bar\.hidden = true/.test(jsSrc));
check("选中状态用 role=checkbox + aria-checked（读屏能读出来）",
  /class="todo-check todo-pick"[^>]*role="checkbox"[^>]*aria-checked=/.test(jsSrc));
check("全选 / 标记完成 / 删除 三个动作都在批量条里",
  /function pickAll/.test(jsSrc) && /function batchDone/.test(jsSrc)
  && /function batchRemove/.test(jsSrc));
check("批量模式退出会清掉选中（不会带着上次的勾去删）",
  /function togglePicking[\s\S]{0,120}pickedIds\.clear\(\)/.test(jsSrc));
check("搜索词一变就清空选中（免得删掉看不见的行）",
  /KEY = q\.value \|\| "";[\s\S]{0,120}pickedIds\.clear\(\)/.test(jsSrc));

/* ============================================================
   ⑩ 撤销：删除 / 勾选都能退回来
   ============================================================ */
console.log("\n--- ⑩ 撤销 ---");
check("删除是「先藏起来、到点才真删」（undo 才能原样回来）",
  /const pendingDel = new Set\(\)/.test(jsSrc)
  && /pendingDel\.add\(id\)/.test(jsSrc) && /showUndo\(text, \(\) =>/.test(jsSrc));
check("撤销条是固定条 + 一颗「撤销」按钮（不是只能等它消失）",
  /id="todo-undo"/.test(pageSrc) && /onclick="undoLast\(\)"/.test(pageSrc));
check("撤销删除只是把 id 拿掉再拉一次列表（服务端没动过，course_id / AI 标记都在）",
  /for \(const id of ids\) pendingDel\.delete\(id\);[\s\S]{0,80}refresh\(\)/.test(jsSrc));
check("撤销窗口被刷新 / 关页打断时，删除记在本地、下次任意一页加载时补发",
  /todoDelMark\(\[id\]\)/.test(jsSrc) && /todoDelMark\(ids\)/.test(jsSrc)
  && /todoDelPending\(\)/.test(jsSrc) && /todoDelFlushPromise/.test(jsSrc));
check("补发走批量删除、成功后清记录、失败留着下次再试",
  /function todoDelFlush/.test(COMMON)
  && /action: "delete"/.test(COMMON) && /todoDelUnmark\(ids\)/.test(COMMON));
check("补发不依赖 pagehide（卸载阶段的请求实测发不出去）",
  !/addEventListener\("pagehide"/.test(jsSrc) && !/keepalive: true/.test(jsSrc));
check("勾选也有撤销（再点一下改回去）", /已完成「/.test(jsSrc) && /改回来了/.test(jsSrc));

/* ============================================================
   ⑪ 放进时间表：节次下拉要知道哪一节已经被占
   ============================================================ */
console.log("\n--- ⑪ 放进时间表：不靠 409 试错 ---");
check("选日期时会去查那一天的真实占用（不是把全部节次都列出来）",
  /function loadDayBusy/.test(jsSrc) && /\/planner\/timetable\?start=\$\{date\}&end=\$\{date\}/.test(jsSrc));
check("被占的节次在下拉里 disabled，并写清被谁占了",
  /who \? " disabled"/.test(jsSrc) && /已有「/.test(jsSrc));
check("换日期只刷新下拉与提示（整页重绘会把选择器关掉）",
  /onchange="onPlaceDate\(\)"/.test(jsSrc) && /slotEl\.innerHTML = slotOptionsHtml/.test(jsSrc));
check("进页面只拉 /todo/list：节次表与建议时段按需取（大多数访问根本不排时间）",
  !/api\("\/planner\/slots"\)/.test(slice("async function loadAll", "let slotsLoading"))
  && /async function ensureSlots/.test(jsSrc)
  && /Promise\.all\(\[ensureSlots\(\), loadSuggest\(t\.due_date\)\]\)/.test(jsSrc));
check("建议时段一次表单只试一次（失败就当没有建议，不反复打服务端）",
  /suggestTried = true/.test(jsSrc) && /if \(suggestTried\) return/.test(jsSrc)
  && /SUGGEST = null;\s*\n\s*suggestTried = false;/.test(jsSrc));
check("搜索重绘不把「已完成」的折叠区关回去（一个字就关掉像点错了）",
  /function paintList/.test(jsSrc) && /wasOpen\) \{[\s\S]{0,80}next\.open = true/.test(jsSrc));
check("当前选的节次被占时自动落到第一个空着的",
  /const free = SLOTS\.find\(\(s\) => !busy\.get\(Number\(s\.order_no\)\)\)/.test(jsSrc));
check("这一天排满时说人话（不是留一个空下拉让人瞎试）",
  /这一天每一节都排满了/.test(jsSrc));

/* ============================================================
   ⑫ 手机端：操作不能挤标题
   ============================================================ */
console.log("\n--- ⑫ 手机端行内按钮换行 ---");
const mobileCss = (css.match(/@media \(max-width: 640px\) \{[\s\S]*?\n\}/g) || [])
  .find((b) => /\.todo-acts/.test(b)) || "";
check("窄屏下三颗行内按钮换到下一行（标题不再被挤成两三个字一行）",
  /\.todo-acts\s*\{[^}]*flex: 1 1 100%/.test(mobileCss), mobileCss.slice(0, 80));
check("换行后与正文左对齐（不是贴在最左边）",
  /\.todo-acts\s*\{[^}]*margin-left:\s*34px/.test(mobileCss));

/* ============================================================
   ⑬ 本周回顾：位置、开关、口径
   ============================================================ */
console.log("\n--- ⑬ 本周回顾（周报） ---");
check("回顾卡在子页签**下面**（它属于待办页的内容，不是全站级的东西）",
  page.indexOf('id="todo-recap"') > page.indexOf('class="subnav-row"'));
check("有「本周回顾」入口按钮", /id="btn-recap"/.test(page));
check("图标柱与统计都是空壳，数字由脚本填（不写死）",
  /id="recap-stats"[\s\S]{0,40}><\/ul>/.test(page) && /id="recap-bars"[^>]*><\/div>/.test(page));
check("关掉开关后连按钮一起收起来（不是换个地方藏）",
  /function recapEnabled/.test(jsSrc) && /rbtn\.hidden = true/.test(jsSrc));
check("逾期只陈述、不叫「延期」也不染色",
  !/延期/.test(jsSrc) && /过了自己写的日期/.test(jsSrc));
check("不统计连续天数、不给拖延排名（口径写进页面，防止以后加回来）",
  /不统计连续天数/.test(jsSrc));
check("课时按周次与单日记录算，不拿 date 直比今天",
  /coursesOnDate\(list, iso\)/.test(jsSrc));
const accPage = read("frontend/account.html");
const accJs = stripJs(read("frontend/js/account.js"));
check("「我的」里有这个开关", /id="toggle-recap"/.test(accPage) && /id="recap-label"/.test(accPage));
check("开关与待办页用同一个键",
  /RECAP_KEY = "todoRecapOn"/.test(accJs) && /getItem\("todoRecapOn"\)/.test(jsSrc));
check("开关默认是开的", /!== "0"/.test(jsSrc) && /!== "0"/.test(accJs));

// 食堂档口的版式（列表 / 卡片）：入口在「我的」，但改的是食堂页的样子。
//   两边必须是同一个键，否则在我的里点了卡片、进食堂还是列表。
const canteenJs = stripJs(read("frontend/js/canteen.js"));
check("「我的」里有食堂档口的版式切换",
  /id="canteen-view-switch"/.test(accPage)
  && /data-view="row"/.test(accPage) && /data-view="wall"/.test(accPage));
check("与食堂页共用 canteenView 键（不是各存一份）",
  /"canteenView"/.test(accJs) && /"canteenView"/.test(canteenJs));
check("切换后写 aria-pressed（不只是换颜色）",
  /setAttribute\("aria-pressed"/.test(accJs));
check("偏好区按「页面显示 → 小Y」排（回顾、食堂版式都在小Y之前）",
  accPage.indexOf('id="recap-label"') < accPage.indexOf('id="canteen-view-label"')
  && accPage.indexOf('id="canteen-view-label"') < accPage.indexOf('id="y-fab-label"'));

/* ---- 类型标签（作业 / 考试 / 社团 / 生活 / 学习） ---- */
const schemas = read("backend/models/schemas.py");
check("后端有类型白名单（不是想写什么就写什么）",
  /TODO_TAGS = \("作业", "考试", "社团", "生活", "学习"\)/.test(schemas));
check("非法类型 422 并说清可选值",
  /待办类型只能是/.test(schemas) && /_tag_or_raise/.test(schemas));
check("出参带 tag（列表能显示徽章）", /tag: str = ""/.test(schemas));
check("前端有五个类型按钮", /id="tf-tag-row"/.test(read("frontend/todo.html"))
  && /data-tag="作业"/.test(read("frontend/todo.html")));
check("卡片显示类型徽章", /function tagChip/.test(jsSrc) && /\.todo-tag\b/.test(css));
check("筛选按类型过滤，且能一键回「全部」",
  jsSrc.includes("TAG_FILTER") && jsSrc.includes("setTagFilter('')"));
check("类型只用来找：不按类型排序（反向守卫）",
  !/sort\([^)]*\.tag/.test(jsSrc) && !/sort\([^)]*tag/.test(jsSrc));
check("规划转的待办标成「学习」", /tag="学习"/.test(read("backend/services/study_agent.py")));
check("切回页面时重新拉列表（别处删了 / 安排了，回来要能看到）",
  /syncTodosOnReturn/.test(jsSrc) && /visibilitychange/.test(jsSrc));
check("切回刷新不冲掉正在填的表单",
  /function syncTodosOnReturn[\s\S]{0,300}placingId \|\| editingId/.test(jsSrc));

console.log("\n" + "=".repeat(60));
console.log(`  结论: ${pass} 通过 / ${fail} 失败`);
console.log("=".repeat(60) + "\n");
process.exit(fail ? 1 : 0);
