/*
 * 食堂档口（canteen.html）的契约与行为测试（纯 Node，不开浏览器）
 *
 * 执行方式：node tools/test_canteen.mjs
 *
 * 文件目的：
 * 1. 楼层规则是唯一硬性约束：东区食堂设 7 楼，其他区域不设楼层。该规则通过 seed 数据中的 floors 字段及前端楼层条渲染逻辑实现。数据变更或前端逻辑错误均不会触发报错。
 * 2. 食堂名称必须与地图点位名称完全一致。档口页的「去这里」功能通过 `?to=` 参数传递食堂名称至地图页计算路线。名称差异不会报错，但会导致路线计算失败。
 * 3. 卡片界面仅显示门店名称与主营品类。价位与营业时间不显示且不采集。这两项易被随意添加，添加后不会报错，但会导致界面出现黄色警告提示。
 * 4. 全站禁止裸 `<img>` 标签（图片通过 CSS 背景实现）。档口照片是易违规项。
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (p) => fs.readFileSync(path.join(ROOT, p), "utf8");

/*
 * 剥掉 JS 注释再做源码断言。
 *
 * 此步骤必要性：项目注释中故意包含反例（如「照片走 CSS 背景，不做 <img>」「前端不许写死 7 层」）。若不排除注释内容，正确实现会被误判为失败。排除方式为过滤 `//` 前的 `:` `"` `'` 字符，避免误伤 `https://` 等合法内容。
 */
const stripJs = (s) => s
  .replace(/\/\*[\s\S]*?\*\//g, "")
  .replace(/(^|[^:"'\\])\/\/[^\n]*/g, "$1");

let pass = 0, fail = 0;
function check(title, cond, detail = "") {
  if (cond) { pass++; console.log(`  [PASS] ${title}${detail ? "  " + detail : ""}`); }
  else { fail++; console.log(`  [FAIL] ${title}  ${detail}`); }
}

/* ============================================================
   ① 数据与页面都到位
   ============================================================ */
console.log("\n--- ① 文件与数据结构 ---");
for (const f of ["frontend/canteen.html", "frontend/js/canteen.js",
                 "backend/data/canteens.json", "backend/routers/canteen.py"]) {
  check(`${f} 存在`, fs.existsSync(path.join(ROOT, f)));
}

const data = JSON.parse(read("backend/data/canteens.json"));
const canteens = data.canteens || [];
check("食堂一共 5 个（东区/西区/五期/六期/创四）", canteens.length === 5,
  String(canteens.length));
check("只有东区是多层（floors = 7），其余 4 个 floors = 1",
  canteens[0].key === "dongqu" && canteens[0].floors === 7 &&
  canteens.slice(1).every((c) => c.floors === 1),
  canteens.map((c) => `${c.key}:${c.floors}`).join(" "));

/* ============================================================
   ② 食堂名 ↔ 地图点位名（跨文件，最容易悄悄对不上）
   ============================================================ */
console.log("\n--- ② 食堂名必须与地图点位名逐字一致（「去这里」靠它算路线）---");
const campusJs = read("frontend/js/campus.js");
for (const c of canteens) {
  check(`campus.js 里有「${c.name}」这个 type: "food" 点位`,
    campusJs.includes(`name: "${c.name}"`));
}
const canteenPage = read("frontend/canteen.html");
const canteenJs = read("frontend/js/canteen.js");
const canteenSrc = stripJs(canteenJs);          // 源码断言一律用剥过注释的
check("食堂页的「去这里」用 nav.html?to= 深链（复用地图页，不另造一套）",
  /nav\.html\?to=\$\{encodeURIComponent\(c\.name\)\}/.test(canteenSrc));
check("地图页有跳到食堂页的按钮", /href="canteen\.html"/.test(read("frontend/nav.html")));
check("档口小窗的「去这里」带到所在食堂（档口不在路网里，不拿档口名当终点）",
  /go\.href\s*=\s*`nav\.html\?to=\$\{encodeURIComponent\(canteenName/.test(canteenSrc));

/*
 * ============================================================
 *   ③ 楼层：前端不许把数字写死
 *   ============================================================
 */
console.log("\n--- ③ 楼层规则由数据决定，前端不许写死 ---");
check("前端判断用的是 floors > 1（不是写死 7 层）",
  /floors\s*>\s*1/.test(canteenSrc) && !/[^0-9]7\s*层/.test(canteenSrc),
  "canteen.js 里出现了「7 层」这类写死的文案");
check("楼层条只在多层食堂渲染（tabs 由 multi 决定）",
  /const tabs = multi\s*&&\s*floorList\.length\s*\?/.test(canteenSrc));
check("楼层条只列**真有档口**的楼层（东区 1 楼没有档口，不出页签）",
  /floorList\.map/.test(canteenSrc) && !/Array\.from\(\{\s*length:\s*floors/.test(canteenSrc),
  "还在用 1..floors 硬生成楼层，会造出点进去全空的页签");
check("详情接口的楼层来自后端返回的 c.floors",
  /Number\(c\.floors\)/.test(canteenSrc));

/* ============================================================
   ④ 卡片内容：只放门店名 + 主营品类
   ============================================================ */
console.log("\n--- ④ 档口卡只放门店名与主营品类（价位 / 营业时间都不上界面）---");
const css = read("frontend/css/style.css");
const jsonSrc = read("backend/data/canteens.json").slice(
  read("backend/data/canteens.json").indexOf('"canteens"'));
const cardSrc = canteenSrc.slice(canteenSrc.indexOf("function stallCard"),
  canteenSrc.indexOf("function renderDetail"));

check("卡片渲染门店名与主营品类", /stall-name/.test(cardSrc) && /s\.signature/.test(cardSrc));
check("不显示价位（数据里也不写 price 键）",
  !/price/.test(cardSrc) && !/"price"\s*:/.test(jsonSrc));
check("不显示营业时间（没逐档口采集，全填「待采集」就是一排黄色警告）",
  !/hours/.test(cardSrc) && !/营业/.test(cardSrc) && !/open-badge/.test(css));
check("canteen.js 里没有营业时间解析（hoursState / parseSegs 不存在）",
  !/hoursState|parseSegs|toHHMM|TIME_RE/.test(canteenSrc));
check("数据源里也不写 hours（界面不用就别留着诱人加回来）", !/"hours"\s*:/.test(jsonSrc));
check("后端字段仍保留（只是不显示），加回来不用改表",
  /hoursColumn|hours = Column|hours: str/.test(
    read("backend/models/orm.py") + read("backend/models/schemas.py")));
check("照片缺失时给图标占位，不是空白块", /stall-photo is-empty/.test(canteenSrc));

/* ============================================================
   ⑤ 全站约定与无障碍
   ============================================================ */
console.log("\n--- ⑤ 全站约定 / 无障碍 ---");
check("档口照片走 CSS 背景（全站没有 <img>）",
  !/<img[\s>]/.test(stripJs(canteenPage)) && !/<img[\s>]/.test(canteenSrc) &&
  /background-image:url\(/.test(canteenSrc.slice(canteenSrc.indexOf("function stallCard"))));
check("有照片时会带 aria-label（背景图没有 img 的 alt 可挂）",
  /role="img" aria-label=/.test(canteenSrc));
check("页面有 <main id=\"main\">", /<main id="main"/.test(canteenPage));
check("head 里有防闪烁主题脚本", /localStorage\.getItem\("theme"\)/.test(canteenPage));
check("静态资源带构建号版本（?v=）", /canteen\.js\?v=/.test(canteenPage));
// 红线标准为「用户顶栏包含 4 个入口」，而非「common.js 整份文件禁止出现 canteen.html」。common.js 包含页面到页签 key 的映射表，食堂页需在其中登记。使用全文子串匹配会导致正常登记被误判。因此仅检查 NAV_USER 段落内的 <a> 标签数量。
const commonSrc = stripJs(read("frontend/js/common.js"));
const iNavUser = commonSrc.indexOf("const NAV_USER");
const iNavAdmin = commonSrc.indexOf("const NAV_ADMIN");
const navUser = (iNavUser >= 0 && iNavAdmin > iNavUser)
  ? commonSrc.slice(iNavUser, iNavAdmin) : "";
const navUserLinks = (navUser.match(/<a href=/g) || []).length;
check("用户顶栏仍是 4 个入口（红线：不再加第 5 个）",
  navUserLinks === 4, `实测 ${navUserLinks} 个`);
check("食堂页不进顶栏（从地图页的页签进）", !/canteen\.html/.test(navUser));
check("食堂页的顶栏高亮仍走 map（不新增 active 取值）",
  /renderTopbar\("map"\)/.test(canteenJs));
check("可点的都是真元素（a/button），没有 div+onclick 需要补 role",
  !/<div[^>]*onclick=/.test(canteenJs) && /<a class="card canteen-card"/.test(canteenJs));
check("空态给了下一步说明（不是一句「暂无数据」）",
  /档口正在逐个采集/.test(canteenJs));

/* ------------------------------------------------------------------
   「回到食堂列表」必须回**本页的列表态**。
   若 href 写成 nav.html（地图页），文案说「回到食堂列表」、点下去跳到地图 ——
   两个都「能点、不报错」，只有真的点一次才看得出来。这里钉死它。
   ------------------------------------------------------------------
*/
const backTag = (canteenPage.replace(/<!--[\s\S]*?-->/g, "").match(/<a[^>]*id="back-link"[^>]*>/) || [""])[0];
check("「回到食堂列表」指向 canteen.html（不带参数 = 列表态）",
  /href="canteen\.html"/.test(backTag), backTag || "没找到 back-link 这个 <a>");
check("而不是 nav.html（地图页）—— 返回食物列表不能跳去导航",
  backTag !== "" && !/nav\.html/.test(backTag), backTag);

/* ============================================================
   ⑥ 接口契约（源码级）
   ============================================================ */
console.log("\n--- ⑥ 接口 ---");
const routerPy = read("backend/routers/canteen.py");
check("GET /list 与 GET /{key} 两个接口都在", /@router\.get\("\/list"/.test(routerPy) &&
  /@router\.get\("\/\{key\}"/.test(routerPy));
check("参考数据不挂登录依赖（但要靠注释记住：页面本身仍是登录门禁的）",
  /APIRouter\(\)/.test(routerPy) && !/dependencies=\[Depends/.test(routerPy));
check("详情接口对不存在的食堂返回 404", /HTTPException\(status_code=404/.test(routerPy));
check("档口数用一次 group by，不在循环里逐个 count", /func\.count/.test(routerPy));
check("路由已注册到 main.py", /canteen\.router, prefix="\/api\/canteen"/.test(read("backend/main.py")));
check("seed 在 init_db 里被调用", /seed_canteens\(db\)/.test(read("backend/database.py")));

const seedPy = read("backend/seed.py");
check("JSON 是唯一来源：不在 JSON 里的食堂会被删掉",
  /if c\.key not in seen/.test(seedPy));
check("食堂 name 是 NOT NULL —— 新建时必须带上 name 再 add",
  /Canteen\(key=key, name=/.test(seedPy));
check("数据写入失败只警告、不让后端启动崩",
  /db\.rollback\(\)/.test(seedPy) && /不影响启动/.test(seedPy));

/* ============================================================
   ⑦ 「选食堂」这一屏的版式
   ============================================================
*/
console.log("\n--- ⑦ 食堂列表版式 ---");

check("列表是**一行一个**（.canteen-list 用 flex column，不是网格卡片墙）",
  /\.canteen-list\s*\{[^}]*display:\s*flex[^}]*flex-direction:\s*column/.test(css));
/* 关于「要不要给列表加 max-width 收窄」：这是审美口味，不是不变量，
   所以**没有**这条断言 —— 锁进测试只会在下次改版时白添一次改动。
*/
check("不存在 .canteen-grid 卡片墙（不留两套版式）",
  !/\.canteen-grid/.test(css) && !/canteen-grid/.test(canteenSrc));
check("列表行是横排：图标 / 名字 / 层数 / 档口数 / 箭头在一行里",
  /\.canteen-card\s*\{[^}]*align-items:\s*center/.test(css) &&
  /\.cc-ico/.test(css) && /\.cc-name/.test(css) && /\.cc-count/.test(css) && /\.cc-arrow/.test(css));
check("长名字在窄屏走省略号（不把徽章/档口数挤下去）",
  /\.cc-name\s*\{[^}]*text-overflow:\s*ellipsis/.test(css));
/* 窗口只用来确认「这条规则写在那条媒体查询里」，不是量距离。
   写死 220 字太紧：那块里多加一行样式就误红（已经红过一次）。 */
check("窄屏把装饰性的箭头让掉（560px 以下）",
  /@media\s*\(max-width:\s*560px\)[\s\S]{0,400}\.cc-arrow\s*\{\s*display:\s*none/.test(css));

/* --- 这一条是**反向断言** ---
   「多层餐厅，一楼至七楼都有档口」这类字不该出现：层数已经有徽章，
   单层食堂的那句更是废话，所以**列表和详情都不显示**。 */
check("列表与详情都**不显示**食堂说明字段（说明文案已取消）",
  !/c\.note/.test(canteenSrc) && !/cc-note/.test(canteenSrc));
check("CSS 里也没有残留的 .cc-note 规则",
  !/\.cc-note/.test(css));
check("数据源里也不再写 note（界面不用就别留着诱人加回来）",
  !/"note"\s*:/.test(read("backend/data/canteens.json").slice(
    read("backend/data/canteens.json").indexOf('"canteens"'))));
check("后端字段仍保留（只是不显示），加回来不用改表",
  /note = Column|note: str/.test(read("backend/models/orm.py") + read("backend/models/schemas.py")));

/* ---------------- 页头页签 ---------------- */
// 需求原文：「地图也像学习那样的按钮，一个地图导航，一个食堂档口」。
// 加了第三项「失物招领」（同属地图这一组）。
// 口径：几页各一份 .subnav-row，顺序一致、只有自己在的那项高亮 ——
// 点错就会在「地图里显示着食堂高亮」这种小地方露馅。
const navPage = read("frontend/nav.html");
function pillsOf(html) {
  const i = html.indexOf('class="subnav-row"');
  if (i < 0) return { labels: [], active: "" };
  const row = html.slice(i, html.indexOf("</div>", i));
  const labels = [...row.matchAll(/class="subnav-pill[^"]*"[^>]*>([^<]+)</g)].map((m) => m[1].trim());
  const act = row.match(/class="subnav-pill active"[^>]*>([^<]+)</);
  return { labels, active: act ? act[1].trim() : "" };
}
const navPills = pillsOf(navPage);
const canteenPills = pillsOf(canteenPage);
const PILLS = ["地图导航", "食堂档口", "失物招领"];
check(`地图页页签 = ${navPills.labels.join(" / ")}`,
  JSON.stringify(navPills.labels) === JSON.stringify(PILLS));
check(`食堂页页签 = ${canteenPills.labels.join(" / ")}`,
  JSON.stringify(canteenPills.labels) === JSON.stringify(PILLS));
const lfPage = read("frontend/lostfound.html");
const lfPills = pillsOf(lfPage);
check(`失物招领页页签 = ${lfPills.labels.join(" / ")}`,
  JSON.stringify(lfPills.labels) === JSON.stringify(PILLS));
check("失物招领页高亮「失物招领」", lfPills.active === "失物招领", lfPills.active);
check("地图页高亮「地图导航」", navPills.active === "地图导航", navPills.active);
check("食堂页高亮「食堂档口」", canteenPills.active === "食堂档口", canteenPills.active);
check("地图页的「食堂档口」指向 canteen.html",
  /<a class="subnav-pill" href="canteen\.html">食堂档口<\/a>/.test(navPage));
check("食堂页的「地图导航」指向 nav.html",
  /<a class="subnav-pill" href="nav\.html">地图导航<\/a>/.test(canteenPage));
check("不出现「食堂有什么档口」按钮（不跟页签重复）", !/食堂有什么档口/.test(navPage));

/*
 * ============================================================
 *   ⑨ 品类筛选 / 版式切换 / 末行补位（）
 *   ------------------------------------------------------------
 *   这三处均不报错，仅在视觉上异常时暴露问题。需明确判据：
 *     · 品类按 signature 排序，顺序代表优先级；
 *     · 补位卡按实际列数计算，不可写死为 4；
 *     · 两套版式均需可渲染，且选择状态需被保留。
 *   ============================================================
 */
console.log("\n--- ⑨ 品类筛选、版式切换、末行补位 ---");
check("品类按 signature 归类（不按店名猜）", canteenJs.includes("function catOf(signature)"));
check("卤肉饭归「饭」而不是「卤味」（表顺序就是优先级）",
  canteenJs.indexOf('key: "rice"') > -1 && canteenJs.indexOf('key: "rice"') < canteenJs.indexOf('key: "braised"'));
check("「面」排除了「面包」（包子和面包不是一回事）", canteenJs.includes("面(?!包)"));
check("品类胶囊是真 <button>（不是 div+onclick）", canteenJs.includes('<button type="button" class="cat-chip'));
check("品类条只列这一层真有的品类（counts 决定，不是固定 7 个）", canteenJs.includes("if (counts[c.key])"));
check("换楼层会复位品类（不会停在一个空结果上）", canteenJs.includes('curCat = ""'));
check("补位卡的跨度按实际列数算（没有写死 4 列）", canteenJs.includes("el.style.gridColumn"));
check("排满了不追加补位卡（不硬凑）", canteenJs.includes("if (!rest) {") && !canteenJs.includes("if (!rest) return"));
check("排满时仍给一条「去下一层」的文字入口（4 楼补到 8 家后卡片消失过）",
  canteenJs.includes("stall-next") && /\.stall-next\s*\{/.test(css));
check("补位卡铺照片底（否则筛到剩 1 张时是一大块白板）", canteenJs.includes('class="sg-bg"'));
check("两套版式都在（row / wall）",
  canteenJs.includes("function rowHtml") && canteenJs.includes("function wallHtml"));
check("版式选择记在 localStorage（刷新后还是上次那套）",
  canteenJs.includes("canteenView") && canteenJs.includes("localStorage.setItem(VIEW_KEY"));
check("切换控件只在第一态出现（进食堂后没有版式可言）", canteenJs.includes("syncViewSwitch(false)"));
check("CSS 里品类胶囊、补位卡、下一层入口都有样式",
  /\.cat-chip\s*\{/.test(css) && /\.stall-guide\s*\{/.test(css) && /\.stall-next\s*\{/.test(css));

// ---- 档口小窗（照片 / 品类 / 全校标签计数）----
check("档口卡可点开小窗（role=button；卡里不再嵌标签按钮，所以不能是 <button>）",
  canteenJs.includes('role="button" tabindex="0" class="card stall stall-open"')
  && canteenJs.includes('aria-haspopup="dialog"'));
check("小窗用原生 dialog：Esc / 遮罩 / × 都交给浏览器与委托",
  canteenPage.includes('id="stall-dlg"') && canteenJs.includes("dlg.showModal")
  && canteenJs.includes('ev.key === "Escape"') === false   // 原生 dialog 自带 Esc
  && canteenJs.includes('dlg.addEventListener("close"'));
check("关窗后焦点回到那张档口卡（键盘用户不迷路）",
  canteenJs.includes("lastStallBtn.focus()"));
check("没有任何星级/参考分：没有真实打分就不摆星级",
  !/sd-score|sd-stars|stall-score|★|refScore|参考分/.test(canteenSrc));
check("计数来自后端、不是本机伪造（全校共享）",
  canteenJs.includes('api("/canteen/tag-votes")')
  && canteenJs.includes('api("/canteen/tag-vote"')
  && !/canteenTagVotes|voteStore\(\)/.test(canteenSrc));
check("写明计数是全校的、同账号只算一次",
  canteenJs.includes("数字是全校同学点过的次数")
  && canteenJs.includes("同一账号一个标签只算一次"));
check("标签是全档口通用的一套（不按品类分、不读用户内容）",
  canteenJs.includes("const REVIEW_TAGS = [") && !/REVIEW_TAGS\[cat\]/.test(canteenSrc)
  && !/现烤|皮脆|半只|冰饮/.test(canteenSrc));   // 用剥注释的源码，注释里只是反例
check("不编造未采集的人均/距离",
  !/人均\s*\d|距离\s*\d/.test(canteenJs));
check("外面保持线上原样：卡片上不放标签和分数",
  !/stall-tags|stall-score|tagButton\(/.test(canteenJs.split("function stallCard")[1].split("}")[0]));
check("通用标签够多（至少 10 种，不是三五个凑数）",
  (canteenJs.match(/"[^"]+",\s*"[^"]+",\s*"[^"]+"/g) || []).length >= 4);
check("后端按档口 id 去重，唯一约束挡并发双击",
  /uq_stall_tag_user/.test(read("backend/models/orm.py"))
  && read("backend/routers/canteen.py").includes("IntegrityError"));
check("小窗里放档口照片（没有照片时用同尺寸占位）",
  canteenJs.includes('class="sd-photo"') && canteenJs.includes("sd-photo-empty"));
check("小窗样式有 reduced-motion 静态等价物",
  /prefers-reduced-motion[\s\S]{0,120}\.stall-open/.test(css));

console.log("\n" + "=".repeat(60));
console.log(`  结论: ${pass} 通过 / ${fail} 失败`);
console.log("=".repeat(60) + "\n");
process.exit(fail ? 1 : 0);
