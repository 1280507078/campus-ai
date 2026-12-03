/* 首页功能卡 + 今日三面卡牌 + 情绪三页签 + 全站「返回主页」的契约测试（纯 Node，不开浏览器）

 跑法：node tools/test_home_cards.mjs

 ## 为什么要有这个文件
 这两轮改动都是**结构**层面的：
   · 首页功能卡 3 张（规划 / 导航 / 情绪）—— 待办与鸡汤搬进了「今日卡牌」
   · 「今日卡牌」是一张卡、三个面（怎么过 / 待办 / 一句），标签切换
   · 情绪这条线拆成三个页签（心情日历 / 情绪陪伴 / 情绪测评）
   · 每个页面顶部由 common.js 注入「← 返回主页」
 这些都没有"跑起来会报错"的失败模式 —— 少一张卡、顺序排错、页签少一个、
 三个面少一个，页面照样能打开，只有人工看才能发现。所以用断言把它们钉住。
*/

import fs from "fs";
import path from "path";

const ROOT = path.resolve(import.meta.dirname, "..");
const FE = path.join(ROOT, "frontend");
const read = (p) => fs.readFileSync(path.join(FE, p), "utf8");

let pass = 0, fail = 0;
const ok = (m) => { pass++; console.log(`  [PASS] ${m}`); };
const bad = (m) => { fail++; console.log(`  [FAIL] ${m}`); };
const check = (cond, m) => (cond ? ok(m) : bad(m));

/* ---------------- ① 首页功能卡：3 张，顺序固定 ---------------- */
console.log("\n--- ① 首页功能卡 ---");
const index = read("index.html");
const featureBlock = index.slice(
  index.indexOf('<section class="features">'),
  index.indexOf("</section>", index.indexOf('<section class="features">'))
);
// 卡片标题是 h2
const titles = [...featureBlock.matchAll(/<h2>([^<]+)<\/h2>/g)].map((m) => m[1].trim());

check(titles.length === 3, `首页功能卡共 3 张（实际 ${titles.length}：${titles.join(" / ")}）`);
check(
  // 叫法只有三个：学业规划 / 情绪陪伴 / 情绪测评（不叫「学业规划助手」）
  JSON.stringify(titles) === JSON.stringify(["学业规划", "天气地图导航", "情绪陪伴"]),
  "卡片顺序 = 规划 / 导航 / 情绪"
);
check(!featureBlock.includes("todo.html"), "待办**不在**功能卡里（它属于今日卡牌的一个面）");
check(!featureBlock.includes("quote-text"), "鸡汤**不在**功能卡里（同上）");

/* ---------------- ② 今日卡牌：一张卡三个面 ---------------- */
console.log("\n--- ② 今日三面卡牌 ---");
const deck = index.slice(index.indexOf('id="today-deck"'), index.indexOf("</section>", index.indexOf('id="today-deck"')));
const tabLabels = [...deck.matchAll(/class="deck-tab[^"]*"[^>]*data-deck="(\w+)"[^>]*>([^<]+)</g)]
  .map((m) => [m[1], m[2].trim()]);

check(tabLabels.length === 3, `今日卡牌有 3 个面（实际 ${tabLabels.length}）`);
check(
  JSON.stringify(tabLabels.map((t) => t[0])) === JSON.stringify(["today", "todo", "quote"]),
  "三个面的顺序 = 怎么过 / 待办 / 一句"
);
check(
  JSON.stringify(tabLabels.map((t) => t[1])) === JSON.stringify(["怎么过", "待办", "一句"]),
  "标签文案 = 怎么过 / 待办 / 一句"
);
check(deck.includes('id="today-card"') && deck.includes('id="pane-todo"') && deck.includes('id="pane-quote"'),
  "三个面板容器都在（today-card / pane-todo / pane-quote）");
check(deck.includes('role="tablist"') && deck.includes('role="tab"') && deck.includes('role="tabpanel"'),
  "tablist / tab / tabpanel 三个角色齐全（键盘与读屏要用）");
check(
  /id="pane-todo"[^>]*hidden/.test(deck) && /id="pane-quote"[^>]*hidden/.test(deck),
  "初始只有「怎么过」可见，另两面带 hidden"
);
check(deck.includes('id="quote-text"') && deck.includes('id="quote-next"'), "一句面有 #quote-text / #quote-next 两个锚点");
check(deck.includes('id="today-body"') && deck.includes('id="today-origin"'), "怎么过面保留了 #today-body / #today-origin");

const deckJs = read("js/today-deck.js");
check(/function deckShow\(/.test(deckJs), "today-deck.js 定义了 deckShow()");
check(/ArrowRight/.test(deckJs) && /ArrowLeft/.test(deckJs), "左右方向键能切面");
check(/getElementById\("deck-todo"\)/.test(deckJs), "待办面由 deckTodo() 填充");
check(/api\("\/todo\/list\?status=open"\)/.test(deckJs), "待办面走 /todo/list?status=open（不是编的）");
check(/const CAP = 20/.test(deckJs) && /all\.slice\(0, CAP\)/.test(deckJs),
  "待办面给足 20 条，收不收交给 deck-fold（只切 4 条时「显示完整」就是摆设）");
check(!/还有 \$\{rest\} 条没列出来/.test(deckJs), "待办面不写「还有 N 条」，只留显示完整 / 收起");
check(/home-deck-tab/.test(deckJs), "记住上次停在哪个面");
/* 切面入场：只对「用户切过去」播，首屏那次不播 ——
   首屏已经有 #main 的 rise-in，再叠一层淡入就是重影。
   写成两条断言，是因为「给所有切面都播」和「首屏也播」都只靠肉眼才看得出来。 */
check(/if \(on\) deckEnter\(pane\)/.test(deckJs), "切面给新显示的那一面放入场");
check(/!deckPainted\) return/.test(deckJs) && /deckPainted = true;/.test(deckJs),
  "首屏那一次不播（deckPainted 在首轮结束后才置真）");

const deckPos = index.indexOf("js/today-deck.js");
const cardPos = index.indexOf("js/today-card.js");
check(deckPos > 0 && cardPos > deckPos, "today-deck.js 在 today-card.js 之前加载（否则会把用户上次的面拉回默认）");
check(/js\/daily-quote\.js/.test(index) && index.indexOf("js/daily-quote.js") < index.indexOf("renderTopbar("),
  "daily-quote.js 在页面脚本之前加载");

const todayCard = read("js/today-card.js");
check(!/card\.hidden\s*=\s*false/.test(todayCard), "today-card.js 不碰面板的 hidden（显示哪个面归 today-deck.js 管）");

/* ---------------- ②b 长内容折叠（今天几节课不该把首屏顶下去） ---------------- */
console.log("\n--- ②b 课程列表折叠 ---");
const foldHtml = deck.slice(deck.indexOf('id="today-body"'));
check(/id="today-body"[^>]*class="fold-body"/.test(deck), "#today-body 带 fold-body（折叠样式挂在这上面）");
check(
  /class="fold-more" id="today-more"[^>]*aria-controls="today-body"/.test(foldHtml)
  && /aria-expanded="false"/.test(foldHtml),
  "折叠按钮带 aria-controls / aria-expanded（读屏要知道它控制谁）"
);
check(/<details class="today-rest"/.test(todayCard) === false, "课程列表不再用 <details> 藏起来（改成露几行 + 虚化）");

const foldJs = read("js/deck-fold.js");
check(/FOLD_SHOW\s*=\s*3/.test(foldJs), "折叠按条数判断：露 3 条（第 3 条只露一条缝）");
check(/MutationObserver/.test(foldJs), "每分钟重绘后要重新判断（today-card.js 会重绘）");
check(/querySelectorAll\(pair\.rows\)\.length/.test(foldJs), "长度按条数量，不按像素高度（窄屏行高会变）");

const deckCss = read("css/style.css");
check(
  /\.fold-body\.is-folded \.today-item:nth-child\(n \+ 4\),\s*\n\s*\.fold-body\.is-folded \.deck-todo-item:nth-child\(n \+ 4\) \{ display: none; \}/.test(deckCss),
  "收起时第 4 条起不显示（今天 / 待办两个面同一套）"
);
check(
  /\.deck-todo-item \{[^}]*height: 38px/.test(deckCss),
  "待办行定高 38px，和课程行一致（两个面截止线才对得上）"
);
check(
  /\.fold-body\.is-folded \.today-item:nth-child\(3\),\s*\n\s*\.fold-body\.is-folded \.deck-todo-item:nth-child\(3\) \{[^}]*max-height: 22px/.test(deckCss),
  "第 3 条只露 22px：今天 / 待办同一条规则"
);
check(
  /\.fold-body\.is-folded::after \{[^}]*height: 16px;[^}]*linear-gradient\(to bottom, transparent, var\(--card\) 92%\)/.test(deckCss),
  "截止线上压一层 16px 渐隐（两个面同一段）"
);
check(/body\.classList\.toggle\("is-folded"/.test(foldJs), "展开/收起只切一个 class");
const foldPos = index.indexOf("js/deck-fold.js");
check(foldPos > cardPos, "deck-fold.js 在 today-card.js 之后加载（先有容器再挂观察器）");

/* ---------------- ③ 每日鸡汤：首屏按天固定，换一句接 AI ---------------- */
console.log("\n--- ③ 每日鸡汤 ---");
const q = read("js/daily-quote.js");
check(/dayIndexToday\s*\(/.test(q) && /86400000/.test(q), "首屏按「距 1970 的天数」取句，不是 Math.random");
// 先剥注释再查：文件头正好写着「Math.random」，直接 grep 会误判
const qCode = q.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|\s)\/\/[^\n]*/g, "$1");
// 口径：首屏是「每天固定一句」，「换一句」先取模型写的，
//   本地清单只在兜底时随机取（且必须跳过当前这句）。所以不查「文件里有没有
//   Math.random」—— 兜底本来就要用 —— 而是钉住这三件事。
check(/api\(`\/emotion\/quote/.test(qCode), "换一句走 /emotion/quote（接情绪陪伴的模型）");
check(/queue\.(shift|push)/.test(qCode), "模型给的句子排队用，不是每次点一下都请求");
check(/s === shown|=== shown/.test(qCode), "本地兜底随机取句时跳过当前这句（连点两次不会还是原句）");
check(/DAILY_QUOTES\s*=\s*\[/.test(q), "本地兜底句表留在文件里（接口挂了首页也有话）");

/* ---------------- ④ 情绪三页签 ---------------- */
console.log("\n--- ④ 情绪三页签 ---");
const PILLS = ["心情日历", "情绪陪伴", "情绪测评"];
for (const [file, active] of [["emotion-trend.html", "心情日历"], ["emotion-chat.html", "情绪陪伴"], ["emotion-quiz.html", "情绪测评"]]) {
  const html = read(file);
  const row = html.slice(html.indexOf('class="subnav-row"'), html.indexOf("</div>", html.indexOf('class="subnav-row"')));
  const labels = [...row.matchAll(/class="subnav-pill[^"]*"[^>]*>([^<]+)</g)].map((m) => m[1].trim());
  check(JSON.stringify(labels) === JSON.stringify(PILLS), `${file} 页签 = ${PILLS.join(" / ")}`);
  check(
    new RegExp(`class="subnav-pill active"[^>]*>${active}<`).test(row),
    `${file} 高亮「${active}」`
  );
}

/* ---------------- ⑤ 心情日历的页面结构 ---------------- */
console.log("\n--- ⑤ 心情日历（页面结构） ---");
const trend = read("emotion-trend.html");
check(trend.includes('id="tr-cal"'), "日历容器 #tr-cal 在页面上");
check(trend.includes('id="mood-cta"'), "底部有「记录今天的心情」按钮 #mood-cta");
check(trend.includes('id="mood-sheet"') && trend.includes('id="mood-opts"'), "选择面板 #mood-sheet / #mood-opts 在页面上");
check(
  trend.indexOf('id="mood-sheet"') > trend.indexOf("</main>"),
  "面板放在 </main> 之后（它是 fixed 遮罩，塞在卡片里会被父级的 overflow 裁掉）"
);
check(/js\/mood-data\.js/.test(trend) && /js\/mood-calendar\.js/.test(trend), "两个新脚本都挂上了");
const arch = read("js/emotion-archive.js");
check(!/function trCal\(/.test(arch), "emotion-archive.js 里没有「按分数涂格子」");
check(/loadMoods\(400\)/.test(arch), "档案页会拉 /emotion/moods（400 天一次取够）");

/* ---------------- ⑥ 全站「返回主页」 ---------------- */
console.log("\n--- ⑥ 返回主页 ---");
const common = read("js/common.js");
check(/function injectBackHome\(/.test(common), "common.js 定义了 injectBackHome()");
check(/injectBackHome\(\);/.test(common), "renderTopbar 末尾调了它（一处覆盖全站）");
check(/document\.querySelector\("\.back-home"\)\) return/.test(common), "幂等：顶栏刷新不会叠出第二个");
check(
  /page === "login\.html" \|\| page === "forgot\.html" \|\| onOwnHome/.test(common),
  "登录页 / 找回密码页 / 自己的主页不注入（前两页点「返回主页」会被门禁弹回登录）"
);
// 用户纠正两次后的口径：返回目标跟着**视角**走，不跟着身份走。
//   管理视角 -> admin-data.html；用户视角（管理员点了「进入用户视图」）-> 用户主页，
//   且必须带 ?view=user —— index.html 开头的 adminHome() 会把「管理员 + 无该参数」replace 回后台。
check(
  /inUserView \? "index\.html\?view=user"/.test(common),
  "管理员在用户视图里，返回目标是用户主页且带 ?view=user（不带会被弹回后台）"
);
check(
  /if \(isAdmin && !inUserView\) return;/.test(common) === false,
  "管理视角**不再跳过**注入（2026-11-18 用户：「管理员的都没有返回主页」）"
);
check(
  /isAdmin && !inUserView \? "admin-home\.html"/.test(common),
  "管理视角回**管理员主页** admin-home.html，不指回数据大屏"
);
check(
  /page === "admin-home\.html"/.test(common),
  "管理员主页自己不注入（那本来就是主页）"
);
check(
  /inUserView \? "index\.html\?view=user"/.test(common),
  "管理员在用户视图里，返回目标仍是用户主页且带 ?view=user"
);
check(
  /getItem\("adminView"\)/.test(common),
  "视角读 adminView（由 renderTopbar 在本函数之前写好），不靠 location.search"
);
check(
  /a\.textContent = "← 返回主页"/.test(common),
  "文案统一「← 返回主页」（管理视角已经不注入，不再分叉）"
);
// 全站只能有一处「返回主页」的实现，页面里不许再写死 index.html
// （account.html 页头若写死一个，不带 ?view=user，管理员点了会被弹回数据大屏）
const allPages = fs.readdirSync(FE).filter((f) => f.endsWith(".html"));
const hardCoded = allPages.filter((f) => /href="index\.html"[^>]*>\s*返回主页/.test(read(f)));
check(
  hardCoded.length === 0,
  `页面里没有写死的「返回主页 -> index.html」${hardCoded.length ? "：" + hardCoded.join(" / ") : ""}`
);
const used = allPages;
check(used.length >= 15, `页面总数 ${used.length}（≥15，说明扫的是真目录）`);

/* ---------------- ⑦ 手机端首屏：一整张轮播卡 ---------------- */
// 手机端首屏是一整张轮播卡：照片铺满整卡、文字压在**顶部**
// （地标都在图高 45% 以下，压不到），两张实景图各配一张 460 宽的手机裁图。
// 不拆成「上方窄图 + 下方文字」：切到第二三张时只剩一条窄照片，
// 看着不像轮播卡。
console.log("\n--- ⑦ 手机端首屏 ---");
const css = read("css/style.css");
const i860 = css.indexOf("@media (max-width: 860px)");
check(i860 > 0, "找到 ≤860px 的移动端媒体查询");
const mobileCss = i860 > 0 ? css.slice(i860) : "";
check(
  /\.hero-slides\s*\{\s*position[:]\s*absolute/.test(mobileCss),
  "手机端轮播层是 absolute 铺满整卡（不是卡片上方单独一条图）"
);
check(
  /\.hero\s*\{[^}]*min-height[:]\s*240px/.test(mobileCss),
  "手机端首屏有 240px 高度（没有高度，cover 出来的图会被压成一条；" +
  "也不能再矮 —— 240 是 460×300 裁图铺满且不横切石刻的临界值）"
);
check(
  /\.hero-slide--gate\s*\{[^}]*hero-gate-m\.jpg/.test(mobileCss),
  "校门用手机裁图 hero-gate-m.jpg（桌面 3:1 原图在 358 宽里只露得出 40%）"
);
check(
  /\.hero-slide--library\s*\{[^}]*hero-library-m\.jpg/.test(mobileCss),
  "图书馆用手机裁图 hero-library-m.jpg"
);
check(
  /-webkit-line-clamp[:]\s*2/.test(mobileCss),
  "描述句在手机上夹 2 行（文字块一高就会压到石刻）"
);

/** 读 JPEG 的宽高（SOF0/2 段），不引第三方库 */
function jpegSize(buf) {
  let i = 2;
  while (i < buf.length - 9) {
    if (buf[i] !== 0xff) { i++; continue; }
    const m = buf[i + 1];
    if (m >= 0xc0 && m <= 0xcf && m !== 0xc4 && m !== 0xc8 && m !== 0xcc) {
      return { h: buf.readUInt16BE(i + 5), w: buf.readUInt16BE(i + 7) };
    }
    i += 2 + buf.readUInt16BE(i + 2);
  }
  return null;
}
for (const f of ["img/hero-gate-m.jpg", "img/hero-library-m.jpg"]) {
  const full = path.join(FE, f);
  check(fs.existsSync(full), `${f} 存在`);
  const sz = fs.existsSync(full) ? jpegSize(fs.readFileSync(full)) : null;
  check(
    sz && sz.w === 460,
    `${f} 是 460 宽${sz ? `（实际 ${sz.w}×${sz.h}）` : "（读不到尺寸）"} —— 358 宽的容器铺满时正好不裁横向`
  );
}

/* ---------------- ⑧ 首屏大图延后加载（html.img-ready） ---------------- */
// 限速实测（1.6 Mbps / 4× CPU）：首页 LCP 3.9 秒，而 LCP 元素就是左下角那张
// 几乎看不见的装饰水印；两张实景照片（260 KB）藏在 opacity:0 的轮播层里，
// 默认那张还是纯渐变 —— 首屏为一个"点了才看得到"的东西付了 370 KB 带宽。
// 现在三张图统一挂在 html.img-ready 之后（load + 空闲），这条契约要钉住：
//   · 基础规则里不能再出现 background-image（有就会提前下载）；
//   · 图片只允许出现在带 html.img-ready 前缀的规则里，手机裁图也一样。
console.log("\n--- ⑧ 首屏大图延后加载 ---");
const ruleOf = (sel) => {
  const i = css.indexOf(sel + " {");
  if (i < 0) return "";
  return css.slice(i, css.indexOf("}", i) + 1);
};
check(!/background(-image)?\s*:/.test(ruleOf(".campus-deco")),
  "水印的基础规则里没有 background —— 不会提前下载");
check(/campus-hill-art\.webp/.test(ruleOf("html.img-ready .campus-deco")),
  "水印挂在 html.img-ready 之后");
check(/html\[data-theme="dark"\]\.img-ready \.campus-deco/.test(css)
  && /campus-hill-art-dark\.webp/.test(ruleOf("html[data-theme=\"dark\"].img-ready .campus-deco")),
  "深色水印同样等 img-ready（不能让暗色主题走预加载）");
check(!/background-image/.test(ruleOf(".hero-slide--gate"))
  && !/background-image/.test(ruleOf(".hero-slide--library")),
  "两张实景图的基础规则里没有 background-image");
check(/hero-gate\.jpg/.test(ruleOf("html.img-ready .hero-slide--gate")),
  "校门实景图挂在 img-ready 之后");
check(/hero-library\.jpg/.test(ruleOf("html.img-ready .hero-slide--library")),
  "图书馆实景图挂在 img-ready 之后");
check(/html\.img-ready \.hero-slide--gate\s*\{[^}]*hero-gate-m\.jpg/.test(mobileCss),
  "手机裁图同样等 img-ready（否则手机端又变回预加载）");
check(/html\.img-ready \.hero-slide--library\s*\{[^}]*hero-library-m\.jpg/.test(mobileCss),
  "图书馆手机裁图同样等 img-ready");

const commonJs = read("js/common.js");
check(/function scheduleHeavyArt/.test(commonJs), "common.js 里有 scheduleHeavyArt 调度函数");
check(/requestIdleCallback/.test(commonJs) && /classList\.add\("img-ready"\)/.test(commonJs),
  "调度走空闲回调，并且真的加上 img-ready");
check(/addEventListener\("load", idle/.test(commonJs),
  "等 load 之后再排（不跟 CSS / 首屏接口抢带宽）");
check(/pointerdown/.test(commonJs),
  "用户一交互就立即补图（点轮播时不会出现空图）");

console.log("\n" + "=".repeat(60));
console.log(`  结论: ${pass} 通过 / ${fail} 失败`);
console.log("=".repeat(60));
process.exit(fail ? 1 : 0);
