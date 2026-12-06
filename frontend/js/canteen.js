// @ts-check
/* 食堂档口页：**一页两态**。
 *
 *   不带参数 -> 第一态：列出 5 个食堂（档口数、封面、招牌档口名）
 *   ?key=dongqu -> 第二态：这个食堂的档口，多层时先按楼层分组
 *
 * 为什么不分两个页面：「选食堂」和「看档口」是同一件事的两步，
 * 拆成两页会让「返回上一层」变成一次真实的页面跳转（白屏 + 重新拉接口）。
 * 用 URL 参数表达状态，浏览器后退键照样能用，还能把某一层的链接直接发给人。
 *
 * 楼层规则（**由后端数据决定，前端不写死**）：
 *   只有东区餐厅 floors > 1，其余 4 个食堂 floors = 1 ——
 *   「层」对它们是没意义的，所以楼层选择条**只在该食堂 floors > 1 时才出现**。
 *   多层食堂里也只列出**真有档口**的楼层：东区 1 楼没有档口，
 *   给它一个点进去全是空页的页签没有意义。
 *
 * 卡片上只有三样东西：门店照片、门店名、主营品类。
 *   **不显示价位**（数据不采集）、**不显示营业时间**（没逐档口采集营业时间，
 *   全填「待采集」等于一排黄色警告，反而盖住了真正要看的档口名）。
 *   这两个字段后端仍然保留，真要加回来改 stallCard 一处即可。
 */

/** 当前食堂清单（第一态） */
let LIST = [];
/** 当前食堂详情（第二态）；null = 在第一态 */
let CUR = null;
/** 多层食堂里选中的楼层 */
let curFloor = 0;
/** 品类筛选："" = 全部，"other" = 没匹配上任何品类的 */
let curCat = "";
/** 第一态的版式：row = 一行一个（带封面） / wall = 大卡 + 2×2 卡片墙 */
let listView = "row";
const VIEW_KEY = "canteenView";

/** @type {HTMLElement} */
const view = /** @type {any} */ (document.getElementById("canteen-view"));
const titleEl = document.getElementById("canteen-title");
const subEl = document.getElementById("canteen-sub");
const backEl = document.getElementById("back-link");
const switchEl = document.getElementById("view-switch");

/* ============================================================
   品类：用门头上写的主营品类归类（signature），**不按店名猜**
   ------------------------------------------------------------
   数据里只有 signature 这一个可靠字段，所以只认它。
   顺序就是优先级 —— 「卤肉饭」先命中「饭」，「烧腊饭」也是饭；
   「烧腊」没有饭字才落到卤味。写反了不会报错，只会把类别分得莫名其妙。
   「面」要排除「面包」：包子和面包是两回事。
   ============================================================
*/
const CATS = [
  { key: "hot", label: "麻辣烫", re: /麻辣烫|香锅|火锅|冒菜|猪肚鸡/ },
  { key: "burger", label: "汉堡炸鸡", re: /汉堡|炸鸡|鸡排/ },
  { key: "noodle", label: "粉面", re: /粉|米线|肠粉|拉面|面(?!包)/ },
  { key: "rice", label: "饭", re: /饭|套餐|快餐|简餐|小炒|石锅|铁板|木桶|盖浇|扒|煲/ },
  { key: "braised", label: "卤味烧腊", re: /卤|烧腊|叉烧|脆皮鸭/ },
  { key: "snack", label: "小吃早点", re: /包|早餐|馄饨|饺|生煎|沙县|小吃|汤|瓦罐|煎|饼|粥/ },
  { key: "drink", label: "饮品便利", re: /饮品|奶茶|咖啡|水果|便利|超市|冰/ },
];

/** 一个档口属于哪一类；认不出来归 other（仍然出现在「全部」里） */
function catOf(signature) {
  const t = String(signature || "");
  for (const c of CATS) if (c.re.test(t)) return c.key;
  return "other";
}

/* ============================================================
   渲染
   ============================================================ */

function setHead(title, sub, showBack) {
  titleEl.textContent = title;
  subEl.textContent = sub;
  backEl.hidden = !showBack;
}

/** 版式切换只属于第一态：进了某个食堂就没有「列表还是卡片」可言 */
function syncViewSwitch(show) {
  if (!switchEl) return;
  switchEl.hidden = !show;
  if (!show) return;
  switchEl.querySelectorAll("[data-view]").forEach((b) => {
    const on = b.getAttribute("data-view") === listView;
    b.classList.toggle("is-on", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
}

/** 骨架屏：接口没回来之前不空白。形状跟真实的一行一样（图标块 + 一条名字） */
function skeletonHtml() {
  const row = `<div class="card canteen-card">
    <span class="skel-ico" aria-hidden="true"></span>
    <span class="skel-line w40"></span>
  </div>`;
  return `<div class="canteen-list">${row.repeat(5)}</div>`;
}

/*拼进 CSS `url('...')` 的地址。

 只在 HTML 层转义是不够的：`escapeHtml` 把 ' 变成 &#39;，
   而浏览器解析属性时会**先解码实体**，交给 CSS 的仍然是单引号 —— 足以提前
   闭合 `url('`。所以这里再把引号和括号百分号编码（URL 里本来就该编码）。
   现在的值来自静态 canteens.json 没有引号，但这是"数据一改就中招"的写法。
*/
function cssUrl(u) {
  return escapeHtml(String(u || ""))
    .replace(/'/g, "%27").replace(/"/g, "%22")
    .replace(/\(/g, "%28").replace(/\)/g, "%29");
}

/** 一行用的封面（没有照片时退回同尺寸图标块，两种占位一样高，列表不会错位） */
function coverHtml(c, cls) {
  const covers = Array.isArray(c.covers) ? c.covers : [];
  if (covers.length) {
    return `<span class="${cls}" style="background-image:url('${cssUrl(covers[0])}')"
      role="img" aria-label="${escapeHtml(c.name)}档口照片"></span>`;
  }
  return `<span class="cc-ico" aria-hidden="true">${icon("food", 20)}</span>`;
}

/** 第一态 · 版式 A：一行一个（带封面与招牌档口名）
 *
 * 为什么不做成卡片墙：5 个食堂排 2 列就是 2+2+1，最后一行右边空一大块。
 * 一行一个永远排满，宽度靠封面和那行档口名填，不靠收窄版心。
 *
 * **不渲染 note 字段**。那些句子（「多层餐厅，一楼至七楼都有档口」
 *    /「单层餐厅」）对用户是废话：层数已经用徽章说了。
 */
function rowHtml() {
  return `<div class="canteen-list">${LIST.map((c) => {
    const floors = Number(c.floors) || 1;
    const n = Number(c.stallCount) || 0;
    const top = Array.isArray(c.top) ? c.top.filter(Boolean) : [];
    const more = n > top.length ? " …" : "";
    const sub = top.length
      ? `<span class="cc-sub">${escapeHtml(top.join(" · ") + more)}</span>`
      : `<span class="cc-sub muted">档口待采集</span>`;
    return `<a class="card canteen-card" href="canteen.html?key=${encodeURIComponent(c.key)}">
      ${coverHtml(c, "cc-cover")}
      <span class="cc-main">
        <span class="cc-top">
          <span class="cc-name">${escapeHtml(c.name)}</span>
          ${floors > 1 ? `<span class="cc-floor">${floors} 层</span>` : ""}
        </span>
        ${sub}
      </span>
      <span class="cc-count">${n > 0 ? `<b>${n}</b> 个档口` : `<span class="muted">待采集</span>`}</span>
      <span class="cc-arrow" aria-hidden="true">${icon("arrow", 16)}</span>
    </a>`;
  }).join("")}</div>`;
}

/** 第一态 · 版式 B：档口最多的做整行大卡，其余 2×2
 *
 * 5 个食堂正好铺满 3 行，一个洞都没有；大卡用三张档口照片拼封面，
 * 顺带表达「这个食堂最大、最值得逛」。
 */
function wallHtml() {
  const sorted = LIST.slice().sort((a, b) => (Number(b.stallCount) || 0) - (Number(a.stallCount) || 0));
  const feat = sorted[0];
  const rest = LIST.filter((c) => c !== feat);
  const covers = (Array.isArray(feat.covers) ? feat.covers : []).slice(0, 3);
  const shots = covers.length
    ? covers.map((src) => `<span class="cw-shot" style="background-image:url('${cssUrl(src)}')"></span>`).join("")
    : `<span class="cw-shot cw-shot-empty" aria-hidden="true">${icon("food", 28)}</span>`;
  const top = (Array.isArray(feat.top) ? feat.top : []).filter(Boolean);
  const fn = Number(feat.stallCount) || 0;

  const feature = `<a class="card cw-feature" href="canteen.html?key=${encodeURIComponent(feat.key)}">
    <span class="cw-art" aria-hidden="true">${shots}</span>
    <span class="cw-body">
      <span class="cw-kicker">档口最多</span>
      <span class="cw-name">${escapeHtml(feat.name)}</span>
      <span class="cw-meta"><b>${fn}</b> 个档口${Number(feat.floors) > 1 ? ` · ${Number(feat.floors)} 层` : ""}</span>
      ${top.length ? `<span class="cw-sub">${escapeHtml(top.join(" · "))} …</span>` : ""}
      <span class="cw-go">进去看看 ${icon("arrow", 15)}</span>
    </span>
  </a>`;

  const cards = rest.map((c) => {
    const n = Number(c.stallCount) || 0;
    return `<a class="card cw-card" href="canteen.html?key=${encodeURIComponent(c.key)}">
      ${coverHtml(c, "cw-cover")}
      <span class="cw-info">
        <span class="cw-card-name">${escapeHtml(c.name)}</span>
        <span class="cw-card-count">${n > 0 ? `<b>${n}</b> 个档口` : "待采集"}</span>
      </span>
    </a>`;
  }).join("");

  return `<div class="canteen-wall">${feature}<div class="cw-grid">${cards}</div></div>`;
}

function renderList() {
  setHead("食堂档口", "先选一个食堂，进去看有哪些档口。", false);
  syncViewSwitch(true);
  view.innerHTML = listView === "wall" ? wallHtml() : rowHtml();
}

/* ------------------------------------------------------------------
   档口标签的全校点击计数
   ------------------------------------------------------------------
   真值在后端 stall_tag_votes：按档口 + 账号 + 标签唯一约束去重，
     点一下 = 加 1，再点 = 取消，反复点只在这两态之间切换（不叠加）。
   本机只缓存一份计数和已点集合用来渲染得快，刷新后从接口重新拉。
*/
/* 通用标签：所有档口共用同一套，不写「现烤」「皮脆」这种只对某家成立的词 ——
   标签是给人快速点一下的，不是档口介绍。按品类分出来的差异由「档口品类」那行说。 */
const REVIEW_TAGS = [
  "出餐快", "分量足", "味道好", "价格实惠", "适合打包", "环境干净",
  "选择多", "位置便利", "口味稳定", "服务好", "热乎", "排队短",
];
/* 标签计数：**全校共享**，来自后端 stall_tag_votes。
   一个人一个标签只有一条记录（数据库唯一约束），所以本机状态只用来渲染得快一点；
   真值在接口里，刷新页面会重新拉。
*/
let tagCounts = {};                 // { stallId: { tag: n } }
let tagMine = new Set();            // 当前用户点过的 `${stallId}<SEP>${tag}`
const TAG_SEP = "\u0001";

async function loadTagVotes() {
  try {
    const got = await api("/canteen/tag-votes");
    tagCounts = got && got.counts && typeof got.counts === "object" ? got.counts : {};
    tagMine = new Set(Array.isArray(got && got.mine) ? got.mine : []);
  } catch (e) {
    tagCounts = {};
    tagMine = new Set();
  }
}

/** 一个标签按钮：数字是全校计数；已点过的账号上色，再点就取消 */
function tagButton(s, tag, cls) {
  const sid = Number(s.id) || 0;
  const on = tagMine.has(`${sid}${TAG_SEP}${tag}`);
  const n = Number((tagCounts[String(sid)] || {})[tag] || 0);
  return `<button type="button" class="${cls}${on ? " is-on" : ""}"
    data-stall-id="${sid}" data-tag="${escapeHtml(tag)}"
    aria-pressed="${on}" aria-label="${escapeHtml(tag)}，${n} 人觉得，${on ? "已加，点一下取消" : "点一下加 1"}">
    ${escapeHtml(tag)} <i>${n}</i></button>`;
}

/** 档口卡：整卡可点，开小窗看标签计数与品类 */
function stallCard(s) {
  // 照片走 CSS 背景，**不做 <img>**：全站约定（图片都是装饰性背景，
  //    没有 <img> 就没有 alt 的适用场景，见 test_theme_guide.mjs 的反向守卫）
  const photo = s.photo
    ? `<span class="stall-photo" style="background-image:url('${cssUrl(s.photo)}')" role="img" aria-label="${escapeHtml(s.name)}门店照片"></span>`
    : `<span class="stall-photo is-empty" aria-hidden="true">${icon("food", 22)}</span>`;
  const signature = s.signature ? String(s.signature) : "主营品类待补充";

  // 外面保持线上原样：只有照片 + 店名 + 品类。不摆标签/分数/按钮，
  // 免得卡片从「一张档口卡」变成「一堆控件」。整卡仍可点开小窗。
  return `<div role="button" tabindex="0" class="card stall stall-open"
    data-stall="${escapeHtml(s.name)}" aria-haspopup="dialog">
    ${photo}
    <span class="stall-body">
      <span class="stall-name">${escapeHtml(s.name)}</span>
      <span class="stall-meta muted">${escapeHtml(signature)}</span>
    </span>
  </div>`;
}

/** 品类筛选条：只列**这一层真有**的品类，带数量 */
function chipsHtml(floorStalls) {
  const counts = {};
  for (const s of floorStalls) {
    const k = catOf(s.signature);
    counts[k] = (counts[k] || 0) + 1;
  }
  const items = [{ key: "", label: "全部", n: floorStalls.length }];
  for (const c of CATS) if (counts[c.key]) items.push({ key: c.key, label: c.label, n: counts[c.key] });
  if (counts.other) items.push({ key: "other", label: "其他", n: counts.other });

  return `<div class="cat-chips" role="group" aria-label="按品类筛选">` +
    items.map((i) => `<button type="button" class="cat-chip${i.key === curCat ? " is-on" : ""}"
      aria-pressed="${i.key === curCat}" onclick="pickCat('${i.key}')">${escapeHtml(i.label)}<i>${i.n}</i></button>`).join("") +
    `</div>`;
}

/** 第二态：某个食堂的档口 */
function renderDetail() {
  const c = CUR;
  const floors = Number(c.floors) || 1;
  const multi = floors > 1;
  const all = c.stalls || [];

  // 楼层条只列**真有档口**的楼层（数据里出现过的 floor 去重排序）。
  // 不要用 Array.from({length: floors}) 生成 1..N：东区 1 楼没有档口，
  //    那样会多出一个点进去全是空页的页签，「共 7 层」也会和 6 个页签对不上。
  const floorList = [...new Set(all.map((s) => Number(s.floor) || 1))].sort((a, b) => a - b);
  if (!curFloor || floorList.indexOf(curFloor) < 0) curFloor = floorList[0] || 1;

  setHead(c.name, multi ? "点楼层看该层的档口" : "这个食堂的档口", true);
  syncViewSwitch(false);

  const tabs = multi && floorList.length
    ? `<div class="floor-tabs" role="tablist" aria-label="选择楼层">` +
      floorList.map((f) => {
        const n = all.filter((s) => (Number(s.floor) || 1) === f).length;
        return `<button class="floor-tab${f === curFloor ? " is-on" : ""}" role="tab"
          aria-selected="${f === curFloor}" onclick="pickFloor(${f})">${f} 楼${n ? `<i>${n}</i>` : ""}</button>`;
      }).join("") + `</div>`
    : "";

  const floorStalls = multi ? all.filter((s) => (Number(s.floor) || 1) === curFloor) : all;
  // 换了楼层后，原来选的品类可能在新楼层一个都没有 —— 静默回到「全部」，
  // 否则用户会看到一个空页面，还找不到是哪个筛选在生效。
  if (curCat && !floorStalls.some((s) => catOf(s.signature) === curCat)) curCat = "";

  const shown = curCat ? floorStalls.filter((s) => catOf(s.signature) === curCat) : floorStalls;
  const list = shown.length
    ? `${chipsHtml(floorStalls)}<div class="stall-list">${shown.map(stallCard).join("")}</div>`
    : `<div class="empty">
         <div class="e-ico">${icon("food", 40)}</div>
         <p>${multi ? `这一层（${curFloor} 楼）还没有档口记录。` : "这个食堂还没有档口记录。"}</p>
         <p class="muted">档口正在逐个采集：拍到门店、确认了店名，就会出现在这里。</p>
       </div>`;

  view.innerHTML = `
    <div class="card canteen-info">
      <div class="ci-main">
        <div class="ci-title">${icon("food", 18)}<b>${escapeHtml(c.name)}</b>${
          multi ? `<span class="cc-floor">${floors} 层</span>` : ""}</div>
        <!-- 这里**不显示食堂的说明字段**：「几层」已由徽章和上面的副标题说了 -->
        <div class="muted">已记录 <b>${all.length}</b> 个档口${all.length ? "" : "（待采集）"}。</div>
      </div>
      <!-- 复用地图页的 ?to= 深链：食堂名与地图点位名一致，点一下就能算步行路线 -->
      <a class="btn" href="nav.html?to=${encodeURIComponent(c.name)}">去这里</a>
    </div>
    ${tabs}
    ${list}`;

  // 网格的列数只有排完版才知道，所以下一帧再决定「末行补什么」
  requestAnimationFrame(fillLastRow);
}

/** 切换楼层（行内 onclick 调，必须挂在全局） */
function pickFloor(f) {
  curFloor = Number(f) || 1;
  curCat = "";
  if (CUR) renderDetail();
}

/** 切换品类（行内 onclick 调，必须挂在全局） */
function pickCat(k) {
  curCat = String(k || "");
  if (CUR) renderDetail();
}

/* ============================================================
   末行补位
   ------------------------------------------------------------
   档口数除以列数很少正好整除：4 列排 11 个是 4+4+3，右下空一格；
   3 个档口的楼层更惨，只有 3 张卡，右边像没加载完。

   做法：算出**差几张**，补一张「去别的楼层 / 别的食堂」的引导卡，
   并用 grid-column: span 把它拉满剩下的宽度 —— 洞变成入口，
   也不会因为它自己多出一个新洞。
   ============================================================ */
function guideTarget() {
  const all = (CUR && CUR.stalls) || [];
  const multi = (Number(CUR && CUR.floors) || 1) > 1;
  const floors = [...new Set(all.map((s) => Number(s.floor) || 1))].sort((a, b) => a - b);
  if (multi && floors.length > 1) {
    const i = floors.indexOf(curFloor);
    const next = floors[(i + 1) % floors.length];
    if (next !== curFloor) {
      const onNext = all.filter((s) => (Number(s.floor) || 1) === next);
      const shot = onNext.find((s) => s.photo);
      return {
        kind: "floor", floor: next,
        title: `去 ${next} 楼看看`,
        sub: `那边有 ${onNext.length} 个档口`,
        photo: shot ? shot.photo : "",
      };
    }
  }
  const others = LIST.length ? LIST.length - 1 : 0;
  const other = LIST.find((c) => c.key !== (CUR && CUR.key) && c.covers && c.covers.length);
  return {
    kind: "list",
    title: "看看其他食堂",
    sub: others > 0 ? `还有 ${others} 个食堂没逛` : "回到食堂列表",
    photo: other ? other.covers[0] : "",
  };
}

function fillLastRow() {
  const list = view.querySelector(".stall-list");
  if (!list) return;
  const old = list.querySelector(".stall-guide");
  if (old) old.remove();

  const n = list.querySelectorAll(".stall").length;
  if (!n) return;
  const cols = (getComputedStyle(list).gridTemplateColumns || "").trim().split(/\s+/).filter(Boolean).length;
  if (cols < 2) return;
  const rest = n % cols;
  if (!rest) {
    // 排满整行时不**硬凑一张补位卡**（那张卡是填空用的），但楼层之间还要能走：
    //   8 个档口刚好两行时，卡片会整个消失，用户会问「怎么没有去 5 楼了」。
    //   这里只补一条**文字**入口，不占卡片的位置。
    const g = guideTarget();
    if (g.kind === "floor") {
      const next = document.createElement("button");
      next.type = "button";
      next.className = "stall-next";
      next.innerHTML = `去 ${g.floor} 楼看看 ${icon("arrow", 14)}`;
      next.addEventListener("click", () => pickFloor(g.floor));
      list.appendChild(next);
    }
    return;
  }

  const span = cols - rest;
  const g = guideTarget();
  const el = document.createElement(g.kind === "floor" ? "button" : "a");
  el.className = "card stall-guide" + (span >= 2 ? " is-wide" : "") + (g.photo ? "" : " is-plain");
  el.style.gridColumn = `span ${span}`;
  if (g.kind === "floor") {
    /** @type {HTMLButtonElement} */ (el).type = "button";
    el.addEventListener("click", () => pickFloor(g.floor));
  } else {
    /** @type {HTMLAnchorElement} */ (el).href = "canteen.html";
  }
  // 有照片就拿它当底：空位越大越不能放一块白板，照片 + 压暗渐变能把
  // 「1 张卡 + 3 格空白」变成一个像样的入口。
  el.innerHTML = `${g.photo
    ? `<span class="sg-bg" style="background-image:url('${cssUrl(g.photo)}')" aria-hidden="true"></span>`
    : ""}<span class="sg-body">
      <span class="sg-t">${escapeHtml(g.title)} ${icon("arrow", 15)}</span>
      <span class="sg-s">${escapeHtml(g.sub)}</span>
    </span>`;
  list.appendChild(el);
}

/* ============================================================
   数据
   ============================================================ */

async function showList() {
  CUR = null;
  curFloor = 0;
  curCat = "";
  view.innerHTML = skeletonHtml();
  const res = await api("/canteen/list");
  LIST = (res && res.canteens) || [];
  if (!LIST.length) {
    setHead("食堂档口", "还没拿到食堂清单。", false);
    syncViewSwitch(false);
    view.innerHTML = `<div class="empty">
        <div class="e-ico">${icon("food", 40)}</div>
        <p>暂时没有食堂数据。</p>
        <p class="muted">食堂清单暂时没加载出来，刷新一次试试。</p>
      </div>`;
    return;
  }
  renderList();
}

async function showDetail(key) {
  view.innerHTML = skeletonHtml();
  let res;
  try {
    res = await api("/canteen/" + encodeURIComponent(key));
  } catch (e) {
    // 最常见的就是地址里手改了一个不存在的 key：别停在空白页，回列表并说明原因
    toast(/** @type {Error} */ (e).message || "没有这个食堂", "error");
    await showList();
    // 顺手把地址里那个坏 key 抹掉：不然每次刷新都会再弹一次同样的报错
    try { history.replaceState(null, "", "canteen.html"); } catch (err) { /* 隐私模式下可能不让改 */ }
    return;
  }
  CUR = res || {};
  CUR.stalls = CUR.stalls || [];
  curFloor = 0;
  curCat = "";
  // 计数与详情一起拉：小窗打开时数字已经就位，不会再跳一下
  await loadTagVotes();
  renderDetail();
}

async function boot() {
  renderTopbar("map");            // 顶栏仍然高亮「地图导航」——食堂是地图这条线里的页面
  try {
    listView = localStorage.getItem(VIEW_KEY) === "wall" ? "wall" : "row";
  } catch (e) { /* 隐私模式读不到，按列表走 */ }

  if (switchEl) {
    switchEl.addEventListener("click", (e) => {
      const btn = /** @type {HTMLElement} */ (e.target).closest("[data-view]");
      if (!btn) return;
      const v = btn.getAttribute("data-view") === "wall" ? "wall" : "row";
      if (v === listView) return;
      listView = v;
      try { localStorage.setItem(VIEW_KEY, v); } catch (err) { /* 存不下不影响本次 */ }
      if (!CUR) renderList();
    });
  }
  // 窗口宽度变了 → 列数变了 → 末行差几张也变了，重新补一次
  let raf = 0;
  window.addEventListener("resize", () => {
    cancelAnimationFrame(raf);
    raf = requestAnimationFrame(() => { if (CUR) fillLastRow(); });
  });

  const key = (new URLSearchParams(location.search).get("key") || "").trim();
  try {
    if (key) {
      await showDetail(key);
    } else {
      await showList();
    }
  } catch (e) {
    view.innerHTML = `<div class="alert error">${escapeHtml(/** @type {Error} */ (e).message || "加载失败，请稍后重试")}</div>`;
  }
}

/* ---------- 档口小窗 ----------
   用原生 <dialog>：Esc 关闭、焦点限制、遮罩都自带，比手写一层 div 少出错。
   关窗后焦点回到刚才那张档口卡 —— 键盘用户不会「关完窗不知道自己在哪」。 */
let lastStallBtn = null;

function openStallDialog(name) {
  const dlg = document.getElementById("stall-dlg");
  if (!dlg) return;
  const s = (CUR.stalls || []).find((x) => String(x.name) === name);
  if (!s) return;
  const tags = REVIEW_TAGS;
  const canteenName = CUR.name || "";

  const body = dlg.querySelector(".sd-body");
  if (body) {
    // 小窗里也放档口照片：没有照片时用同尺寸占位（跟列表卡同一套，不空一块）
    const hero = s.photo
      ? `<div class="sd-photo" style="background-image:url('${cssUrl(s.photo)}')"
           role="img" aria-label="${escapeHtml(s.name)}门店照片"></div>`
      : `<div class="sd-photo sd-photo-empty" aria-hidden="true">${icon("food", 36)}</div>`;
    body.innerHTML = `
      ${hero}
      <p class="sd-disclaimer muted">
        数字是全校同学点过的次数：点一下加 1，再点取消；同一账号一个标签只算一次。
        想反馈可从顶栏的「反馈」入口提交。
      </p>
      <div class="sd-tags" role="group" aria-label="档口特点标签">
        ${tags.map((t) => tagButton(s, t, "sd-tag")).join("")}
      </div>
      <div class="sd-note">
        <b>关于这家</b>
        <p><span class="sd-k">档口品类</span>${escapeHtml(String(s.signature || "待补充"))}</p>
        <p><span class="sd-k">所在食堂</span>${escapeHtml(canteenName)}</p>
        <p><span class="sd-k">位置</span>${Number(s.floor) || 1} 楼 · 以现场为准</p>
      </div>`;
  }
  const title = dlg.querySelector("#sd-title");
  if (title) title.textContent = s.name;
  const go = dlg.querySelector("#sd-go");
  if (go) go.href = `nav.html?to=${encodeURIComponent(String(s.name))}`;
  if (typeof dlg.showModal === "function") dlg.showModal();
  else dlg.setAttribute("open", "");
}

/** 标签点击：加/取消由后端唯一约束兜底，一个人不会叠出第二条 */
async function toggleTagFrom(el) {
  const sid = Number(el.getAttribute("data-stall-id") || 0);
  const tag = el.getAttribute("data-tag") || "";
  const key = `${sid}${TAG_SEP}${tag}`;
  const wasOn = tagMine.has(key);
  // 先乐观更新：点下去立刻有反应，请求失败再回滚
  if (wasOn) { tagMine.delete(key); } else { tagMine.add(key); }
  const bucket = tagCounts[String(sid)] || (tagCounts[String(sid)] = {});
  bucket[tag] = Math.max(0, Number(bucket[tag] || 0) + (wasOn ? -1 : 1));
  syncTagButtons(sid, tag);
  try {
    await api("/canteen/tag-vote", {
      method: "PUT",
      body: JSON.stringify({ stall_id: sid, tag, on: !wasOn }),
    });
  } catch (e) {
    // 失败回滚：不能让页面显示一个后端没记上的数
    if (wasOn) { tagMine.add(key); } else { tagMine.delete(key); }
    bucket[tag] = Math.max(0, Number(bucket[tag] || 0) + (wasOn ? 1 : -1));
    syncTagButtons(sid, tag);
    if (typeof toast === "function") toast("没记上，请再试一下", "error");
  }
}

/** 同一个标签在小窗里可能只有一份，但仍按 stallId+tag 同步，避免漏改 */
function syncTagButtons(sid, tag) {
  const key = `${sid}${TAG_SEP}${tag}`;
  const on = tagMine.has(key);
  const n = Number((tagCounts[String(sid)] || {})[tag] || 0);
  document.querySelectorAll(`[data-tag="${CSS.escape(tag)}"]`).forEach((b) => {
    if (Number(b.getAttribute("data-stall-id")) !== sid) return;
    b.classList.toggle("is-on", on);
    b.setAttribute("aria-pressed", String(on));
    b.setAttribute("aria-label", `${tag}，${n} 人觉得，${on ? "已加，点一下取消" : "点一下加 1"}`);
    const i = b.querySelector("i");
    if (i) i.textContent = String(n);
  });
}

/** 档口卡点击 / 键盘 Enter、空格都开小窗（按钮自带 Enter/空格，这里只管委托） */
function bindStallDialog() {
  view.addEventListener("click", (e) => {
    // 点卡片上/小窗里的标签：只加/取消计数，不开（或关）小窗
    const tag = e.target instanceof Element ? e.target.closest("[data-tag]") : null;
    if (tag) { e.preventDefault(); toggleTagFrom(tag); return; }
    const btn = e.target instanceof Element ? e.target.closest(".stall-open") : null;
    if (!btn) return;
    lastStallBtn = /** @type {HTMLElement} */ (btn);
    openStallDialog(btn.getAttribute("data-stall") || "");
  });
  const dlg = document.getElementById("stall-dlg");
  if (!dlg) return;
  dlg.addEventListener("close", () => {
    if (lastStallBtn && document.contains(lastStallBtn)) lastStallBtn.focus();
    lastStallBtn = null;
  });
  // 点遮罩关闭：dialog 的点击目标是它自己时才算点在遮罩上
  dlg.addEventListener("click", (e) => {
    const tag = e.target instanceof Element ? e.target.closest("[data-tag]") : null;
    if (tag) { toggleTagFrom(tag); return; }
    if (e.target === dlg) dlg.close();
  });
  dlg.querySelectorAll("[data-sd-close]").forEach((b) => {
    b.addEventListener("click", () => dlg.close());
  });
}

bindStallDialog();
boot();
