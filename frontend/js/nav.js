/* 天气地图导航：高德 JS 地图、校园点位、起终点导航、天气提示。
   校园数据来自 campus.js（阳光学院福州校本部）。CAMPUS 在此引用。

   ─────────────────────────────────────────────────────────────
   地图点位：用 POIS（= CAMPUS_PLACES 去掉「关掉的类型」），不是 BUILDINGS
   ─────────────────────────────────────────────────────────────
   教学楼、宿舍、食堂、图书馆、游泳馆……**都能当导航目的地**
   （比如「导航到图书馆自习」）。所以这两个概念要分清：

     课表相关（存课、识别截图、判断上课地点）-> BUILDINGS，只有 10 栋楼
     地图展示 / 导航目的地 -> POIS，见下方定义

   POIS 会按 campus.js 里 PLACE_TYPES 的 `off: true` 过滤掉整类，
      当前关掉的是「院系场馆 / 停车场 / 校区 / 附属学校」——
      筛选按钮、地图标点、右侧点位列表三处一起消失。

   标记按类型分色（见 campus.js 的 PLACE_TYPES），并可按类型筛选显示，
   否则几十个点同时铺满地图会糊成一片。

   ─────────────────────────────────────────────────────────────
   导航方案：**校内走本地路网，校外交回高德**（AMap.Walking）
   ─────────────────────────────────────────────────────────────
   两端都在校内时，用 campus-graph.js 的步道图自己算最短路 ——
   高德的步行路线会把校内的人带出校门去走外面的马路。
   沿线画蓝色实线，起终点到路网的「接入段」画灰色虚线（与高德画法一致）。
   只要有一端在校外、或坐标离校园路网太远（判定不可信），就交回高德规划。
   两条路都收敛在 walkRoute 一个函数里，替换寻路算法只动它即可。

   起点留空时**先试「我的位置」，拿不到才回落校内默认出发点**（见 startNav）。
   ─────────────────────────────────────────────────────────────
   实时行走导航
   ─────────────────────────────────────────────────────────────
   校内路线画出来就进入跟踪：箭头跟着人走（朝向 = 行进方向）、走过的段变灰、
   面板报「已走多少 / 还剩多少」。几何全在 `frontend/js/walk-nav.js`
   （纯函数、Node 可单测），本文件只负责取点 / 画 / 说。

   坐标系（WGS-84 与 GCJ-02 差约 587 米）不靠猜 UA，靠几何：两个候选谁离
   当前路线近就用谁（walkPickCoord）。精度差于 200 米的点直接丢弃 ——
   优先承认「这条算不出来」，也不给错误的进度条。

   定位只在安全上下文（https / localhost）可用；手机走内网 http 时
      浏览器根本不给坐标，这时只提示原因，路线照常显示、照样能看着走。
*/

const CAMPUS_CENTER = CAMPUS.center;
/* 本页实际使用的点位 = CAMPUS_PLACES 里**没有关掉**的那些。
   关掉哪几类由 campus.js 的 PLACE_TYPES 上 `off: true` 决定（院系场馆 / 停车场 /
   校区 / 附属学校），改那一处即可，本文件不用动。
   过滤放在这里，是为了让下游（地图标点、筛选按钮、右侧点位列表、起终点解析、
   datalist 候选）全部**自动**跟着少掉这几类 —— 只在一处收敛，不会漏掉某一条路径。 */
const POIS = CAMPUS_PLACES.filter(p => !((PLACE_TYPES[p.type] || {}).off));

let map = null, walking = null, geocoder = null, routeDrawn = false;
let AMapLib = null;       // 全局保存 SDK 句柄，供各渲染函数使用
let lastFocusedField = "dest";   // 最近聚焦的输入框：点地图标记时填到它里面
let markersByType = {};   // { type: [AMap.Marker] } 便于按类型整批显示/隐藏
let visibleTypes = null;  // Set<type>：当前显示了哪些类型；null = 全显示
let markerPlace = new Map();  // AMap.Marker -> CampusPlace
let markerIndex = new Map();  // AMap.Marker -> 同类里的序号（决定标签挂上方还是下方，错开叠字）
let pinnedLabels = new Set(); // 被筛选逻辑「钉住」显示标签的标记（移开鼠标也不撤）
/* 当前因为「鼠标悬停」而临时挂上标签的非教学楼标记。
   和 pinnedLabels 是两回事，别混：
     pinnedLabels —— 筛选逻辑主动保留的，不该被清理动作误撤
     hoverShownLabels —— 纯粹跟着鼠标走的临时标签，鼠标一离开就该消失
   用它才能做到「清理悬停残留时，不误伤常驻/筛选标签」。 */
let hoverShownLabels = new Set();
/* 为什么用外面的 Map 存点位，而不是 marker.setExtData()：
   高德的 setExtData(v) 是**整体覆盖**一个值，取的时候 getExtData() 不带键，
   想存多个字段就得自己拼对象，很容易取错（拼错键会把标签渲染成 undefined）。
   挂在外面的 Map 里更直白，标记和点位的对应关系一眼可见。 */


/* 地图底图样式按当前主题取：黑夜 → 高德深色底图，其余（白天/护眼）→ 默认。
 data-theme 是应用主题的唯一入口（common.js applyTheme），读它即可。
 护眼不动底图 —— 护眼是米绿低蓝光纸面，默认浅色底图反而协调。
*/
function mapStyleForTheme() {
  return document.documentElement.getAttribute("data-theme") === "dark"
    ? "amap://styles/dark" : "amap://styles/normal";
}

/**
 * 主题**中途**切换时底图跟着换：手动切主题、跟随系统时系统深浅变化，
 * 最终都会落到 <html data-theme> 上（applyTheme 是唯一入口），
 * 所以盯这个属性的 MutationObserver 就覆盖了所有路径，不用逐个事件接。
 */
function watchMapTheme() {
  let cur = mapStyleForTheme();
  try {
    new MutationObserver(() => {
      const next = mapStyleForTheme();
      if (next === cur || !map) return;
      cur = next;
      try { map.setMapStyle(next); } catch (_) { /* 老 SDK 没有就保持原样 */ }
    }).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  } catch (_) { /* MutationObserver 不可用时底图保持加载时的样子 */ }
}

/* ---------- 初始化地图 ---------- */
async function initMap() {
  handlePlannerTarget();   // 先填目的地，别等地图（地图 Key 没配也要能看到终点）
  fillBuildingOptions();   // 点位联想候选：不依赖地图，先填好
  try {
    const AMap = await loadAMap();
    AMapLib = AMap;
    // zoom 17 + 校园中心：默认就落在校园上。
    // 不给太大范围（16 太远）是因为点位都在校园内，拉远了看不出楼与楼的关系。
    map = new AMap.Map("map", {
      zoom: 17, center: CAMPUS_CENTER,
      // 底图样式跟主题走（黑夜要深色地图）——
      //   黑夜模式下浅色底图会刺眼，而且和整页的深墨蓝完全不搭。
      mapStyle: mapStyleForTheme(),
    });
    // 步行路径规划插件：路线由它画在地图上（蓝色实线 + 转向箭头）
    walking = new AMap.Walking({ map, hideMarkers: false });
    geocoder = new AMap.Geocoder({ city: CAMPUS.city });
    // 首页「带我去」带过来的：地图和步行插件这会儿才建好，等首帧画完再算
    if (pendingDirectGo) {
      pendingDirectGo = false;
      setTimeout(() => { startNav(); }, 260);
    }
    maybeDrawGraphDebug();   // 路网校准图层（默认关闭，见函数注释）
    watchMapTheme();         // 主题中途切换（手动 / 跟随系统）时底图跟着换

    // 校园点位标记：按类型分色，可点击（点击后按「最近聚焦的输入框」填入名字）
    //
    // 标签策略（45 个点全带标签会糊成一片）：
    //   · 教学楼（10 个）—— **常驻**标签。用户最常去，光看圆点认不出哪栋是哪栋。
    //   · 其他类型 —— 平时只有圆点（颜色表类型），**鼠标移上去才显示名字**；
    //                     筛选后也一样（只保证圆点还在，标签仍然靠悬停）——
    //                     用户要的就是「地图上永远只有教学楼带字，别的别来挤」。
    markersByType = {};
    markerPlace = new Map();
    markerIndex = new Map();
    // 每个类型内部按纬度从北到南排一遍再建标记 ——
    // 这样同类里序号相邻的两个点，在地图上南北相邻，标签一上一下正好错开。
    const ordered = [...POIS].sort((a, b) => (b.lat - a.lat));
    const seqByType = {};
    ordered.forEach(p => {
      const conf = PLACE_TYPES[p.type] || { label: "其他", color: "#4a5568" };
      const isTeaching = p.type === "teaching";
      seqByType[p.type] = (seqByType[p.type] || 0) + 1;
      const idx = seqByType[p.type];
      const dir = idx % 2 === 0 ? "bottom" : "top";
      const marker = new AMap.Marker({
        position: [p.lng, p.lat], title: `${p.name}（${conf.label}）`, map,
        icon: makeDotIcon(conf.color, isTeaching ? 7 : 5.5),
        label: null,
        cursor: "pointer",
        zIndex: isTeaching ? 110 : 100,
      });
      // 标签方向记录在 index 里，applyLabel / hover 时用
      markerIndex.set(marker, idx);
      if (isTeaching) {
        // 教学楼：常驻标签（用同样的方向错开，南北相邻的楼不会叠字）。
        // 走自定义 HTML 而不是高德原生字符串标签，是为了和悬停标签字号一致。
        // 必须走 setHardenedLabel —— 它会顺便按死高德容器自带的纯蓝边框。
        setHardenedLabel(marker, teachingLabelHtml(p, dir), dir);
      } else {
        // 非教学楼：**只有鼠标悬停时才显示名字**，移开立刻收回。
        marker.on("mouseover", () => {
          if (!pinnedLabels.has(marker)) {
            setHardenedLabel(marker, placeLabelHtml(p, dir), dir);
            hoverShownLabels.add(marker);
          }
        });
        marker.on("mouseout", () => {
          if (!pinnedLabels.has(marker)) clearHardenedLabel(marker);
          hoverShownLabels.delete(marker);
        });
      }
      marker.on("click", () => pickPOI(p.name));
      markerPlace.set(marker, p);
      (markersByType[p.type] = markersByType[p.type] || []).push(marker);
    });
    // 清理「悬停残留」标签 —— 保证「鼠标不在这点上，名字就不该在」。
    //
    // 为什么非要这一层：
    //   非教学楼的标签靠 marker 的 "mouseover" / "mouseout" 开关。
    //   但高德的 marker 事件**在边界情况下靠不住**：悬停一个点之后
    //   把鼠标移到地图空白处，mouseout **根本没触发**，那个标签就永久
    //   留在地图上了（例如「外语系」）。之后再拖地图、滚轮缩放、
    //   切换筛选，它都赖着不走 —— 滚两下地图，广告牌似的堆一片。
    //
    // 做法：不再指望 marker 的 mouseout，改为在**容器原生 DOM 事件**上兜底。
    //   浏览器给的原生事件是可靠的，高德那套事件系统是它自己的封装。
    //     mousemove —— 指针在地图上移动时，检查它是否还在那个标记的 DOM 上，
    //                   不在就立刻收回。这是最直接、最可靠的一条。
    //     mouseleave —— 指针离开整个地图区域。
    //     movestart / zoomstart —— 拖动、缩放的瞬间（指针这时已经离开了那个点）。
    //
    // 只清 hoverShownLabels（悬停临时标签），绝不碰教学楼常驻标签和筛选钉标签。
    const sweepHoverLabels = () => {
      hoverShownLabels.forEach(m => {
        if (!pinnedLabels.has(m)) clearHardenedLabel(m);
      });
      hoverShownLabels.clear();
    };

    const mapEl = document.getElementById("map");
    if (mapEl) {
      // 指针在地图上移动：只要它离开了当前显示标签的那个标记，就收回标签。
      // 用 DOM 的 elementFromPoint 判定「指针此刻在谁身上」，比监听 marker
      // 的 mouseout 稳得多 —— 后者会漏事件，前者是浏览器直接算出来的。
      mapEl.addEventListener("mousemove", (ev) => {
        if (hoverShownLabels.size === 0) return;
        const top = document.elementFromPoint(ev.clientX, ev.clientY);
        hoverShownLabels.forEach(m => {
          const dom = m.dom;
          const stillOnIt = dom && top && (top === dom || dom.contains(top) || top.contains(dom));
          if (!stillOnIt && !pinnedLabels.has(m)) {
            clearHardenedLabel(m);
            hoverShownLabels.delete(m);
          }
        });
      });
      mapEl.addEventListener("mouseleave", sweepHoverLabels);
    }
    map.on("movestart", sweepHoverLabels);
    map.on("zoomstart", sweepHoverLabels);

    // 手动校正：进入「自己点位置」模式后，点地图任意处 = 我在这儿。
    //   只在模式里生效，平时点地图不会莫名多出一个箭头。
    //
    // 走**容器原生 click + containerToLngLat**，不用 `map.on("click")`。
    //   高德那个事件在"点击落在标记/标签上"时会被吞掉（marker 自己处理了），
    //   而手动校正恰恰最可能点在点位附近 —— 用原生事件再把像素转经纬度，
    //   命中率高得多，也不受高德内部事件系统的影响。
    if (mapEl) {
      mapEl.addEventListener("click", (ev) => {
        if (!pickMeMode) return;
        let ll = null;
        try {
          const rect = mapEl.getBoundingClientRect();
          const px = new AMapLib.Pixel(ev.clientX - rect.left, ev.clientY - rect.top);
          ll = map.containerToLngLat(px);
        } catch (_) { ll = null; }
        if (!ll) return;
        pickMeMode = false;
        setPickMeButtons(false);
        applyManualFix([ll.getLng(), ll.getLat()]);
      });
    }
    renderTypeFilter();   // 类型筛选按钮（依赖 markersByType，所以放在建完标记之后）
    // 初始视野框住全部点位（校园挺大，南北区跨度约 1 公里）
    fitMarkers(Object.keys(markersByType));
    toast(`地图已加载，共 ${POIS.length} 个校园点位，点击标记可快速填入起终点`, "ok");
    // 指南针尽早挂上：站着不动时箭头靠它转向（iOS 权限等用户点按钮时再申请）。
    attachCompass();
    // 进页面自动定位一次（自动吸附）：不等用户点「定位到我」，
    //   直接把箭头落到最近的校园点位上。失败/拒绝都静默，绝不弹错。
    maybeAutoLocate();
  } catch (e) {
    document.getElementById("map").innerHTML =
      `<div style="padding:30px;color:var(--ink-soft)">${e.message}<br>请在 <b>js/config.js</b> 填入高德 JS API Key 与安全密钥。</div>`;
  }
}

/* 造一个圆形小点当标记图标（内联 SVG，省一次图片请求）。
 用 data: URI 而不是图片文件，是为了让颜色能跟类型走。

 尺寸必须自洽（否则「标签和字大小不匹配、看着有留白」）：
       size = r * 2 + 6 —— 画布按「直径 2r + 6」算
       circle 的 r = r/2 —— 但圆只画了半径 r/2
    传 r=11 时画布 28px、圆半径却只有 5.5px，圆点只占画布的两成，
    剩下全是透明 —— 图标中心（AMap 按 size/2 对齐到坐标点）和视觉圆点
    差了半个画布，标签就「飘在旁边、和点对不上」。

 现在两边统一：圆半径就是 r，画布 = 直径 + 描边余量。

 @param {string} color 填充色，如 "#2b6cb0"
 @param {number} r 圆点半径（像素），与画布严格自洽
*/
function makeDotIcon(color, r) {
  const stroke = 2;                 // 白色描边宽度（也是下面 size 的余量来源）
  const size = r * 2 + stroke + 2;  // 直径 + 描边 + 1px 抗锯齿余量
  const c = size / 2;
  // 半径要减去半个描边，否则描边会溢出画布被裁掉一半，圆看着比预期小
  const rr = r - stroke / 2;
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}">`
    + `<circle cx="${c}" cy="${c}" r="${rr}" fill="${color}" stroke="#fff" stroke-width="${stroke}"/></svg>`;
  return new AMapLib.Icon({
    size: new AMapLib.Size(size, size),
    image: "data:image/svg+xml;base64," + btoa(svg),
    imageSize: new AMapLib.Size(size, size),
    // anchor 显式钉在画布正中心 —— 不写的话高德按默认规则算，
    // 在不同 size 下偏移量不一致，圆点和坐标会错开。
    anchor: new AMapLib.Pixel(size / 2, size / 2),
  });
}

/**
 * 渲染「类型筛选」按钮行。
 * 45 个点全铺在地图上会糊，所以给一排按钮，点一下切换某类的显示。
 */
function renderTypeFilter() {
  const box = document.getElementById("type-filter");
  if (!box) return;

  // 按 PLACE_TYPES 的顺序生成，只列真的有数据的类型
  const items = Object.keys(PLACE_TYPES).filter(t => markersByType[t] && markersByType[t].length);
  const chips = items.map(t => {
    const conf = PLACE_TYPES[t];
    const n = markersByType[t].length;
    return `<button class="type-chip" data-type="${t}" onclick="toggleType('${t}')">`
      + `<span class="dot" style="background:${conf.color}"></span>`
      + `${conf.label}<b>${n}</b></button>`;
  }).join("");

  box.innerHTML = `<button class="type-chip all" data-type="__all__" onclick="toggleType('__all__')">`
    + `全部<b>${POIS.length}</b></button>` + chips;
  syncTypeChips();
}

/** 把按钮的选中态与 visibleTypes 同步（选中的高亮） */
function syncTypeChips() {
  document.querySelectorAll("#type-filter .type-chip").forEach(el => {
    const t = el.dataset.type;
    const on = t === "__all__"
      ? visibleTypes === null                 // 「全部」只在真的全选时点亮
      : (visibleTypes === null || visibleTypes.has(t));
    el.classList.toggle("on", !!on);
  });
}

/**
 * 点类型按钮：**独立切换**该类型的显示 / 隐藏。
 *
 * ==================================================================
 * 语义是**标准多选**：每一个类型按钮都是独立的开 / 关。
 *     · 点某类：选中 -> 取消选中；没选中 -> 加入选中
 *     · 全部取消 = 回到全选（等价于点「全部」）—— 避免地图一片空白，
 *       这个兜底必须留着，否则用户能把自己点进「什么都看不见」的死角。
 *     · 点「全部」= 清空筛选，恢复全选。
 *
 * 不能做成「单选 / 全选」两态开关：从「只看教学楼」点食堂变成两类同看之后，
 * 再点教学楼想取消它，size===1 就会整个弹回全选 45 个 ——
 * 用户要的「取消这一个」变成「全部恢复」，用起来像「取消不了全选」。
 * ==================================================================
 * @param {string} type 点位类型，或 "__all__"
 */
function toggleType(type) {
  const all = Object.keys(markersByType).filter(t => markersByType[t].length);

  if (type === "__all__") {
    visibleTypes = null;                          // 「全部」：清空筛选
  } else if (visibleTypes === null) {
    // 当前是全选 -> 第一下点击理解为「只看这一类」（用户最常想要的）
    visibleTypes = new Set([type]);
  } else if (visibleTypes.has(type)) {
    visibleTypes.delete(type);                    // 取消这一类
    // 全取消光了就回到全选，不要让地图空着（用户会以为程序坏了）
    if (!visibleTypes.size) visibleTypes = null;
  } else {
    visibleTypes.add(type);                       // 再加一类（多选）
  }

  all.forEach(t => {
    const show = visibleTypes === null || visibleTypes.has(t);
    markersByType[t].forEach(m => {
      if (show) m.show(); else m.hide();
      applyLabel(m, t, show);
    });
  });
  syncTypeChips();

  // 视野跟着筛选走：只看食堂时缩到食堂范围，否则它们可能都在屏幕外。
  // fitMarkers() 会算剩下这些标记的外接矩形并框住它。
  fitMarkers(all.filter(t => visibleTypes === null || visibleTypes.has(t)));
}

/**
 * 决定一个标记要不要显示名字标签。
 *
 * 规则（验收口径）：
 *   · **默认状态**：只有教学楼常驻显示标签，其它类型一律只有圆点，
 *     鼠标悬停时才把名字亮出来 —— 避免几十个标签糊成一片。
 *   · **筛选到只剩少数几类时**（单选即显示该类的 POI）：
 *     把当前选中类型的标签**全部亮出来**。理由很直接 ——
 *     屏幕上本来就被过滤掉一大半，点少了不挤，这时候直接看到名字比
 *     一个个去悬停方便得多。这也是用户点筛选的本来目的。
 *
 * 判据 `visibleTypes !== null`：它非空就代表用户主动筛过（不是全选状态）。
 * 为了不让「点两类 = 十几个标签」又糊掉，再加一道数量闸：
 * 选中的点总数不超过 LABEL_AUTO_MAX 才全亮，超过就维持悬停显示。
 *
 * @param {AMap.Marker} m
 * @param {string} type
 * @param {boolean} visible 该标记当前是否可见
 */
const LABEL_AUTO_MAX = 14;   // 筛选后自动亮标签的上限（超过就还是悬停显示，防糊）

function applyLabel(m, type, visible) {
  const p = markerPlace.get(m);

  // 看不见的标记，标签必须一起清掉。
  //    高德 marker.hide() 只隐藏图标本身，label 是另一个 DOM 元素，不受影响 ——
  //    漏了这一步时，「只看教学楼」会食堂的点没了、
  //    但食堂的名字还挂在地图上，看着像数据没过滤干净。
  if (!visible) {
    pinnedLabels.delete(m);
    clearHardenedLabel(m);
    return;
  }

  // 教学楼：常驻标签（恢复显示时要挂回来）
  if (type === "teaching") {
    const dir = labelDirOf(m);
    if (p) setHardenedLabel(m, teachingLabelHtml(p, dir), dir);
    else clearHardenedLabel(m);
    return;
  }

  // 非教学楼：只在「筛选态 + 数量不多」时把标签亮出来并钉住，
  // 其余情况一律收起（名字留给悬停）。
  if (visibleTypes !== null && visibleTypes.has(type) && labelAutoCount() <= LABEL_AUTO_MAX) {
    const dir = labelDirOf(m);
    if (p) {
      setHardenedLabel(m, placeLabelHtml(p, dir), dir);
      pinnedLabels.add(m);       // 钉住：移开鼠标也不撤
      hoverShownLabels.delete(m);
    } else {
      clearHardenedLabel(m);
    }
    return;
  }

  // 常规情况：**收起标签**，名字只在悬停时出现。
  pinnedLabels.delete(m);
  clearHardenedLabel(m);
}

/** 当前筛选状态下可见的点位总数（用来判断「点够不够少、要不要全亮标签」） */
function labelAutoCount() {
  if (visibleTypes === null) return POIS.length;
  let n = 0;
  Object.keys(markersByType).forEach(t => {
    if (visibleTypes.has(t)) n += markersByType[t].length;
  });
  return n;
}

/**
 * 决定标签挂在标记的上方还是下方。
 *
 * 高德的标签不会自动防碰撞，同一条街上挨着的两栋楼标签会直接叠成一块，
 * 只看得见上面那个。这里按「在同类里按纬度排序的序号」奇偶交替上下，
 * 让南北相邻的点错开 —— 属于力所能及的缓解，不是彻底解法。
 */
function labelDirOf(m) {
  const idx = markerIndex.get(m) || 0;
  return idx % 2 === 0 ? "bottom" : "top";
}

/** 生成点位标签的 HTML（彩色小方块 + 名字），非教学楼用。
 *
 *  @param {CampusPlace} p
 *  @param {"top"|"bottom"|"right"} [dir] 为了错开相邻标签的叠字，由调用方交替传 top/bottom */
function placeLabelHtml(p, dir) {
  const conf = PLACE_TYPES[p.type] || { color: "#4a5568" };
  const offset = dir === "bottom" ? "margin-top:10px" : "margin-bottom:2px";
  return `<span class="poi-label" style="--poi-color:${conf.color};${offset}">`
    + `${escapeHtml(p.name)}</span>`;
}

/** 教学楼标签的 HTML —— 同样走 .poi-label，保证两者字号/内边距完全一致。
 *  @param {CampusPlace} p
 *  @param {"top"|"bottom"} dir */
function teachingLabelHtml(p, dir) {
  return `<span class="poi-label teaching" style="--poi-color:#2b6cb0;`
    + `${dir === "bottom" ? "margin-top:10px" : "margin-bottom:2px"}">`
    + `${escapeHtml(p.name)}</span>`;
}

/* ==================================================================
   标签容器的样式（含高德自带的纯蓝边框）—— 一律交给 style.css 处理
   ------------------------------------------------------------------
   ## 蓝框问题的来源：创四小镇外面那个蓝框
   高德注入的样式表里**写死**了：

       .amap-marker-label {
         position: absolute; z-index: 2;
         border: 1px solid rgb(0, 0, 255); <- 纯蓝，就是它
         background-color: rgb(255, 255, 255);
         padding: 3px; font-size: 12px; line-height: 14px;
       }

   ## 为什么不能逐元素改
   `marker.getLabel()` 返回的是 {content, direction} 纯数据对象，
   **没有 .dom / .domElement**，拿不到标签容器节点，行内样式写法对它无效。

   ## 统一做法
   全部收敛到 style.css 的 `.amap-marker-label` 规则里
   （border 为 0、pointer-events 为 none）。一处声明、随样式表一起加载，
   不存在「标签插入瞬间还没样式」的窗口。
   ==================================================================
*/

/*给某个 marker 挂标签，并把容器样式按死。

  @param {any} marker 高德 Marker
  @param {string} html 标签内容
  @param {"top"|"bottom"|"right"} dir 方向

 关于「怎么拿到标签的 DOM」：
   `marker.getLabel()` 返回的是 **{content, direction} 这种纯数据对象**，
   **没有 .dom / .domElement**。所以想通过它去改标签容器的样式是行不通的
   （dom 与 domElement 都是 false）。样式统一交给 style.css 的
   `.amap-marker-label` 规则处理，这里不再尝试逐元素改。
*/
function setHardenedLabel(marker, html, dir) {
  marker.setLabel({ content: html, direction: dir });
}

/* 撤掉标签（并把引用清干净）。

 用 `setLabel({ content: "" })`，不用 `setLabel(null)`：
 后者在本项目这版高德里是空操作 —— 标签 DOM 一点没动，会永远留在地图上，
 「悬停显示、移开就收」于是全部失效，鼠标划过一圈地图标签就糊成一片。
 也不移除 DOM 元素：那样看着干净了，marker 内部的 content 状态还在，
 下次再挂标签会错乱。

 @param {any} marker 高德 Marker
*/
function clearHardenedLabel(marker) {
  marker.setLabel({ content: "" });
}

/**
 * 把地图视野框到指定类型的标记上。
 * 只有一个点时不 setFitView（那会让地图缩到最大层级），改为居中。
 * @param {string[]} types 要纳入视野的类型
 */
function fitMarkers(types) {
  if (!map) return;
  const pts = [];
  types.forEach(t => (markersByType[t] || []).forEach(m => pts.push(m.getPosition())));
  if (!pts.length) return;
  try {
    if (pts.length === 1) {
      map.setZoomAndCenter(18, pts[0]);
      return;
    }
    // 自己算外接矩形，比 setFitView(传 Marker 数组) 干净 ——
    // 后者需要在图上放临时 Marker，会留下多余节点。
    //
    // 两个细节：
    //   1. padding 用地图尺寸的比例（而不是固定 60px）：地图窄的时候固定值不够，
    //      点位会贴到边缘上，看着像被裁掉了。
    //   2. bounds 强制一个**最小跨度**。只有两三个点挨得极近时（比如全在
    //      东区餐厅那一小片），外接矩形会小到一个点那么大，地图会缩到最大层级，
    //      周围什么都没有，反而看不出这些点在学校哪个位置。
    const el = document.getElementById("map");
    const w = (el && el.clientWidth) || 600, h = (el && el.clientHeight) || 500;
    const pad = [Math.round(h * 0.10), Math.round(w * 0.10),
                 Math.round(h * 0.10), Math.round(w * 0.10)];
    const lngs = pts.map(p => p.lng), lats = pts.map(p => p.lat);
    const MIN_LNG = 0.0035, MIN_LAT = 0.0022;   // 约 350m × 240m，够看出校园格局
    let wLng = Math.min(...lngs), eLng = Math.max(...lngs);
    let sLat = Math.min(...lats), nLat = Math.max(...lats);
    const padLng = Math.max(0, MIN_LNG - (eLng - wLng)) / 2;
    const padLat = Math.max(0, MIN_LAT - (nLat - sLat)) / 2;
    wLng -= padLng; eLng += padLng; sLat -= padLat; nLat += padLat;

    map.setBounds(new AMapLib.Bounds([wLng, sLat], [eLng, nLat]), false, pad);
  } catch (_) { /* 视野调整失败不影响功能，忽略 */ }
}

/* 记录「用户最后在哪个框里打字」，点地图标记时就知道该填起点还是终点 */
function bindFieldFocus() {
  [["origin", "origin"], ["dest", "dest"]].forEach(([id, key]) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener("focus", () => { lastFocusedField = key; highlightField(key); });
  });
  highlightField(lastFocusedField);
}

/* 给当前会被填入的那个输入框加高亮，让用户一眼知道点地图会填到哪 */
function highlightField(key) {
  ["origin", "dest"].forEach(k => {
    const el = document.getElementById(k);
    if (el) el.classList.toggle("field-target", k === key);
  });
}

/** 点击地图标记 / 常用楼按钮时调用：把楼名填进当前聚焦的框 */
function pickPOI(name) {
  const el = document.getElementById(lastFocusedField);
  if (!el) return;
  el.value = name;
  const which = lastFocusedField === "origin" ? "起点" : "终点";
  toast(`已把「${name}」填入${which}`, "ok");
  // 填完自动跳到另一个框，方便连续操作；若另一个框已有值则不跳
  const other = lastFocusedField === "origin" ? "dest" : "origin";
  const otherEl = document.getElementById(other);
  if (otherEl && !otherEl.value.trim()) {
    lastFocusedField = other;
    highlightField(other);
  }
}

/* ?to=<点位名>：planner 带课程所在的楼，食堂页带食堂名（两边共用同一入口）
   ?go=1：首页「带我去」用 —— 填好终点后直接开始算路线，不用再点一次按钮。
   （地图和步行插件还没就绪，所以先记个标记，等 walking 建好再算，见 initMap） */
let pendingDirectGo = false;

function handlePlannerTarget() {
  const q = new URLSearchParams(location.search);
  const to = q.get("to");

  // 只认楼名。用 ?lng=&lat= 回填一串「经度,纬度」会解析失败 ——
  // 经纬度输入已经去掉，所以这里：
  // 有楼名就直接用；只给了坐标（没楼名）就反查是哪个楼，查不到就不填。
  if (to) {
    document.getElementById("dest").value = to;
    // 首页「今天」卡带的是用户在卡上选的出发地（默认图书馆）。
    //   带上它就不用再定位一次：一键直达的路线和卡上写的步行时间才是一致的。
    const from = q.get("from");
    if (from) {
      const o = document.getElementById("origin");
      if (o && !o.value.trim()) o.value = from;
    }
    if (q.get("go") === "1") {
      pendingDirectGo = true;
      toast(`带你去「${to}」，正在算路线…`, "ok");
      return;
    }
    toast(`已带入终点「${to}」，点击「开始导航」`, "ok");
    return;
  }

  const lng = Number(q.get("lng")), lat = Number(q.get("lat"));
  if (lng && lat) {
    const hit = POIS.find(p => Math.abs(p.lng - lng) < 1e-5 && Math.abs(p.lat - lat) < 1e-5);
    if (hit) {
      document.getElementById("dest").value = hit.name;
      toast("已带入课程所在教学楼，点击「开始导航」", "ok");
    }
  }
}

/**
 * 校内默认出发点（图书馆 → 博文楼 → 商德楼，取第一个存在的点位）。
 *
 * ## 它在什么情况下用
 *
 * 只在**用户明确点了「改用图书馆出发」**时才用（见 useDefaultOrigin）。
 * 起点留空时走的是定位（startNav 的 else 分支），拿不到定位也**不自动**换它 ——
 * 悄悄替换起点会让人以为定位成功了。
 *
 * 选图书馆是因为它在校园中部，去哪个楼的路线都不会离谱。
 */
function defaultOrigin() {
  for (const n of ["图书馆", "博文楼", "商德楼"]) {
    const p = POIS.find(x => x.name === n);
    if (p) return p;
  }
  return POIS[0];   // 兜底：至少有一个点位（POIS 为空时上层另有提示）
}

/**
 * 定位没拿到时，把「改用图书馆出发」露出来（**由人点**，不替用户决定）。
 *
 * 为什么不做成自动回落：见 startNav 里的注释 —— 悄悄换起点会被当成定位成功。
 * 这里只负责显示，点了之后走 useDefaultOrigin()。
 *
 * @param {string} [reason] 定位失败的原因，原样给用户看（「权限被拒」「没在安全上下文」等）
 */
function showOriginFallback(reason) {
  const box = document.getElementById("origin-fallback");
  if (!box) return;
  const txt = document.getElementById("origin-fallback-text");
  if (txt) txt.textContent = reason ? `定位不可用：${reason}` : "定位不可用";
  box.hidden = false;
}

/** 收起「改用图书馆出发」那一行（定位成功 / 已选起点 / 已点过） */
function hideOriginFallback() {
  const box = document.getElementById("origin-fallback");
  if (box) box.hidden = true;
}

/**
 * 显式选择「用图书馆出发」：写进输入框后照常走 startNav（此时起点非空，
 * 不会再触发定位），所以拿到的就是用户**看见并同意**的那个起点。
 */
function useDefaultOrigin() {
  const fb = defaultOrigin();
  const el = document.getElementById("origin");
  if (!el || !fb) return toast("校内点位表没加载出来，刷新页面再试", "error");
  el.value = fb.name;
  hideOriginFallback();
  startNav();
}

/* ---------- 起终点解析 ---------- */

/** 精确匹配楼名 */
function resolveByPOI(str) {
  return POIS.find(p => p.name === str.trim());
}

/* 把用户输入的**点位名**解析成坐标。

 点位不限于教学楼 —— 宿舍、食堂、图书馆、游泳馆都能作为目的地，
 全部来自 CAMPUS_PLACES（坐标是查证过的高德 POI 实际值）。

 只接受点位名，「经度,纬度」这种输入方式已经去掉，原因有三：
   1. 用户手里根本没有楼栋的经纬度，这个入口实际没人会用；
   2. 手填坐标很容易写成「纬度,经度」（反了），算出来在几千公里外，
      而且报错信息很难懂，不如直接不给这个入口；
   3. 点位名走 CAMPUS_PLACES 查表，坐标是真实值，不会错。

 输入含模糊成分时（多打了空格、写「博文」而全名是「博文楼」）做一次宽松匹配，
 免得因为差一个字就失败。**尤其要容忍楼名后的分区/教室号**：
 「知行楼A」「知行楼B203」「知行楼(北)」都解析到「知行楼」同一个坐标 ——
 一栋楼只有一个点，A 座 B 座都在里面，没必要（也没法）分开导。

 @returns {Promise<[number, number]|null>}
*/
async function resolvePoint(str) {
  const s = (str || "").trim();
  if (!s) return null;

  // 1) 精确匹配
  const exact = resolveByPOI(s);
  if (exact) return [exact.lng, exact.lat];

  // 2) 去掉尾巴上的分区/编号，再精确比一次
  //    「知行楼A」「知行楼B203」「知行楼301」「知行楼（北）」-> 「知行楼」
  const cleanTail = t => t
    .replace(/[（(【\[].*?[)）】\]]/g, "")
    .replace(/[A-Za-z]\d*$/g, "")
    .replace(/[0-9]+$/g, "")
    .replace(/[-\s·]+$/g, "")
    .trim();
  const ct = cleanTail(s);
  if (ct && ct !== s && ct.length >= 2) {
    const hit = POIS.find(p => p.name === ct || cleanTail(p.name) === ct);
    if (hit) return [hit.lng, hit.lat];
  }

  // 3) 宽松匹配：去掉「楼/栋」再比，或名字互相包含
  const strip = t => t.replace(/[楼栋\s]/g, "");
  const loose = POIS.find(p => strip(p.name) === strip(s) && strip(s).length >= 2)
             || POIS.find(p => p.name.includes(s) && s.length >= 2)
             // 必须加上「输入里包含点位名」这条（前缀匹配），
             //    否则「知行楼A」这种带分区的写法一条都匹配不上。
             //    长的名字优先，避免「博文」抢在「博文楼」前面。
             || [...POIS].sort((a, b) => b.name.length - a.name.length)
                  .find(p => s.includes(p.name) && p.name.length >= 2)
             || POIS.find(p => strip(p.name).includes(strip(s)) && strip(s).length >= 2);
  if (loose) return [loose.lng, loose.lat];

  return null;
}

/** 填充点位联想候选（原生 datalist，输入即筛选）。
 *  候选来自 CAMPUS_PLACES 全量点位 —— 教学楼、宿舍、食堂、图书馆都能选。 */
function fillBuildingOptions() {
  const el = document.getElementById("building-options");
  if (!el) return;
  el.innerHTML = POIS.map(p =>
    `<option value="${escapeHtml(p.name)}"></option>`).join("");
}

/* ==================================================================
   导航：校内本地路网 + 校外交回高德
   ------------------------------------------------------------------
   以后要换寻路算法，改这里即可 

   walkRoute() 是唯一的路线出口：给起点、终点两个坐标，让它把路线画出来。
   校内 → planCampusRoute()（campus-graph.js 的步道图 + Dijkstra）；
   任一端在校园路网覆盖不到的地方 → 回落 AMap.Walking。
   换算法只需改 planCampusRoute 或 walkRoute 的函数体，
   startNav() / clearRoute() / 分步指引都不用动。

   参数约定：
     origin, dest [lng, lat]
     labels {originLabel, destLabel} 用于分步指引的标题
   ==================================================================
*/
function walkRoute(origin, dest, labels) {
  labels = labels || {};

  // 起终点必须是 `[lng, lat]`，先拦一道。
  //   传 undefined 进来时：planCampusRoute 里 `from[0]` 抛错被它的
  //   try/catch 吞成"没路线"，接着回落高德 SDK，在那边报 `reading 'lng'` ——
  //   表现为「点开始导航没反应」，难以排查；原因应在入口处说明。
  const okPt = (p) => Array.isArray(p) && p.length >= 2
    && Number.isFinite(p[0]) && Number.isFinite(p[1]);
  if (!okPt(origin) || !okPt(dest)) {
    return toast("起点或终点没算出来（内部错误），刷新页面再试一次。", "error");
  }

  // ---- 校内优先：起终点都在校园范围内时，走自己的路网图 ----
  // 高德步行规划只认市政道路，校内小路它没有数据，会把人带出校门绕一大圈。
  // 校内路线用 CAMPUS_GRAPH（见 campus-graph.js）+ Dijkstra 自己算。
  let campus = null;
  try { campus = planCampusRoute(origin, dest); } catch (_) { /* 路网异常不挡高德兜底 */ }
  if (campus) {
    drawCampusRoute(campus, labels);
    return;
  }
  // ---- 校外/路网覆盖不到：回落高德（先清掉上一条校内自绘线）----
  clearCampusPolylines();
  walking.search(origin, dest, (status, result) => {
    if (status === "complete" && result && result.routes && result.routes.length) {
      const r = result.routes[0];
      routeDrawn = true;
      const meters = Math.round(Number(r.distance) || 0);
      const mins = Math.max(1, Math.round((Number(r.time) || 0) / 60));
      // 视野自动框住整条路线（Walking 插件已把线画在图上）
      try { map.setFitView(null, false, [70, 70, 70, 70]); } catch (_) { /* 忽略 */ }

      renderSteps(r, labels);
      toast(`步行约 ${meters} 米，约 ${mins} 分钟`
        + `${labels.originNote ? `；${labels.originNote}` : ""}`, "ok");
      return;
    }

    // 失败：把高德返回的真实原因说清楚，而不是笼统一句「失败」
    const raw = String(result || "");
    if (raw.includes("INVALID_USER_SCODE")) {
      toast("路线服务被高德拒绝：JS Key 的「安全密钥」无效。"
        + "请到高德控制台该 Key 详情页生成安全密钥，填进 js/config.js 的 AMAP_SECURITY_CODE。", "error");
    } else if (raw.includes("INVALID_USER_KEY") || raw.includes("USERKEY_PLAT_NOMATCH")) {
      toast("高德 Key 无效或类型不对：请确认用的是「Web端(JS API)」类型的 Key。", "error");
    } else if (raw.includes("DAILY_QUERY_OVER_LIMIT")) {
      toast("今天的调用次数用完了，明天再试或换一个 Key。", "error");
    } else if (raw.includes("NO_ROUTE") || raw.includes("no result")) {
      toast("这两点之间没有可步行的道路。换个起终点试试。", "error");
    } else {
      toast(`路线规划失败（${raw || "原因未知"}）。换个起终点试试。`, "error");
    }
  });
}

/**
 * 把高德返回的分步指引渲染到右侧面板，形成「怎么走」的文字说明。
 * @param {any} route 高德 route 对象（含 steps）
 * @param {{originLabel?:string, destLabel?:string}} labels
 * @param {{silent?:boolean}} [opts] silent：只重画、不滚动（天气晚到时补一行用）
 */
function renderSteps(route, labels, opts) {
  const box = document.getElementById("route-steps");
  if (!box) return;
  const steps = (route && route.steps) || [];
  if (!steps.length) { box.innerHTML = ""; return; }

  const meters = Math.round(Number(route.distance) || 0);
  const mins = Math.max(1, Math.round((Number(route.time) || 0) / 60));
  const from = labels.originLabel || "起点";
  const to = labels.destLabel || "终点";

  const head = `<div class="route-head">`
    + `<b>${escapeHtml(from)}</b> → <b>${escapeHtml(to)}</b>`
    + `<span class="route-meta">全程 ${meters} 米 · 约 ${mins} 分钟</span></div>`;

  // 天气晚到也要能补上这一行，所以把最后一次的路线记下来
  lastRoute = route;
  lastCampusRoute = null;
  lastRouteKind = "amap";
  lastRouteLabels = labels;

  const rows = steps.map((s, i) => {
    const d = Math.round(Number(s.distance) || 0);
    const road = s.road ? ` <span class="route-road">${escapeHtml(s.road)}</span>` : "";
    return `<li><i>${i + 1}</i><span>${escapeHtml(s.instruction || "继续前行")}${road}`
      + `<em>${d} 米</em></span></li>`;
  }).join("");

  box.innerHTML = head + routeOriginNoteHtml(labels) + routeWeatherHtml()
    + `<ol class="route-list">${rows}</ol>`;
  if (!opts || !opts.silent) box.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

/* 路线卡里的天气提醒：只在真会影响走路的天气下出现（下雨/下雪/很热）。
   晴天不写"注意防晒"这类凑数的话 —— 那行是提醒，不是播报。 */
let lastRoute = null;          // 高德路线（renderSteps 用）
let lastRouteKind = "";        // "amap" | "campus"
let lastRouteLabels = null;
let WX_NOW = null;

function routeWeatherHtml() {
  const live = WX_NOW;
  if (!live) return "";
  const v = typeof weatherVisual === "function" ? weatherVisual(live.weather) : null;
  const temp = Number(live.temperature);
  const wet = v && /rain|storm|snow/.test(v.name);
  if (wet) {
    const word = v.name === "storm" ? "有雷阵雨" : v.name === "snow" ? "可能下雪" : "有雨";
    return `<p class="route-wx">${icon("umbrella", 15)}${word}，这段路记得带伞`
      + `<span class="route-wx-t">${escapeHtml(live.weather || "")} ${escapeHtml(String(live.temperature))}℃</span></p>`;
  }
  if (temp >= 32) {
    return `<p class="route-wx">${icon("sun", 15)}外面 ${escapeHtml(String(live.temperature))}℃，`
      + `走这段记得补水<span class="route-wx-t">${escapeHtml(live.weather || "")}</span></p>`;
  }
  return "";
}

/* 路线抬头下面那行：起点不是脚下时必须**留在卡片上**。

   toast 几秒就收走，卡片却一直写着「我的位置」—— 用户回头对照地图，
   会以为那几百米是从自己站的地方量起的。所以校外、起点是估的这两种情况，
   除了 toast 还要在摘要里写一行。
   data-name 给语音用：它要照着说「从「X」附近出发」，不能再说「从现在的位置」。 */
function routeOriginNoteHtml(labels) {
  const text = (labels && labels.originWarn) || "";
  if (!text) return "";
  const name = (labels.originFar && labels.originFar.name) || "";
  const attr = name ? ` data-name="${escapeHtml(name)}"` : "";
  return `<p class="route-note"${attr}>${escapeHtml(text)}</p>`;
}

/* 实时行走导航的状态。
   全部集中在这里，是为了让 stopWalk() 能一处清干净 —— 定位这东西最怕
   「界面上没了、后台还在 watchPosition」，看起来关了，实际一直在耗电。
*/
let meWatchId = null;      // watchPosition 的句柄（null = 没在跟踪）
let meMarker = null;       // 「我」的箭头（我的位置）
let meCircle = null;       // 精度圈
let meCoordLock = null;    // "gcj" | "wgs"：坐标系一旦判准就锁住，避免箭头来回闪
let walkState = null;      // 当前行走状态（null = 不在行走导航里）
let walkPolys = [];        // 已走灰线 + 未走蓝线（只重画这一层，不动原路线）
/* 偏航复查定时器：进入偏航就开始计时，到点主动复查，不依赖新定位点。 */
let walkOffTimer = null;
/* 最后一次校内路线：「定位到我」时没有行进方向可算，顺它第一段指一下。 */
let lastCampusRoute = null;
/* 「定位到我」正在跑（防止连点堆出一串 watchPosition）。 */
let locateBusy = false;
/* 是否在「等你点地图」的模式里（手动校正）。 */
let pickMeMode = false;
/* 人最后一次动手校正的时刻（时间戳）。
   用途：**人动手了，在跑的定位就让位**。采样要 6 秒，用户完全可能在
   第 3 秒点选「你在哪」后，第 6 秒的采样又覆盖了用户刚选的位置，
   看着像"点了没用"。所以 settleFix 前要比一下时间戳，晚到的算过期。
*/
let manualFixAt = 0;

/* 人自己在地图上点出来的「我在哪」。
   只在**本次页面**有效（不落盘，刷新即忘，和「点选只当次生效」同一条口径）。
   它比 GPS 更可信：用户是明确指着地图说"我在这儿"。语音里的「去图书馆」
   「最近的食堂」「我在哪」都先看它，再看定位。
   15 分钟后失效：留着太久的点比定位更容易骗人（人已经走开了）。 */
let manualFix = null;
const MANUAL_FIX_TTL = 15 * 60 * 1000;

/** 可用的手动位置；过期返回 null。 */
function manualFixUsable() {
  if (!manualFix) return null;
  if (Date.now() - manualFix.at > MANUAL_FIX_TTL) return null;
  return manualFix;
}

/* 「已经走出校园」的判据：离最近的楼超过 250 米。

   不能拿 `inCampus()`（CAMPUS_BBOX）判 —— 那是路网节点的最小外接矩形
   再往外放 220 米，校门外的隧道、周边街区都落在矩形里。人站在校外几百米，
   框内依旧是 true，于是面板一直说「定位飘了」，还把「已离开校园」的话吞掉。

   250 米是按校内实测定的：路网里最偏的路口离最近的楼 195 米，
   再往外就没有「楼附近」这回事了。 */
const OFF_PLACE_M = 250;
/* 定位不能信的另一条线：精度差（±60 米以上），且离楼、离步道都超过这个距离。
   校门外的路段常常贴着步道（离楼 300 米、离路 40 米），只看楼会漏掉，
   只看步道又会把北边那段路误判成校内 —— 两个一起看才判得准。 */
const LOST_M = 120;

/** 能念出名字的点位：只取地图上真的画出来的那些。

   院系（会计系 / 经济系…）、停车场在 PLACE_TYPES 里是 off，图上没有点。
   用户听到一个在地图上找不到的名字，只会怀疑定位跑到别的地方去了。
   凡是「离最近的 X 约 N 米」这类话，都从这里取。 */
function speakPlaces() {
  const all = typeof CAMPUS_PLACES !== "undefined" ? CAMPUS_PLACES : [];
  return typeof walkSpeakPlaces === "function" ? walkSpeakPlaces(all) : all;
}

/** 这个点离校园有多远：{ place: 最近的楼/场馆, path: 最近的一段步道 }（米）。

    这里用**全量**点位，不滤掉院系/停车场：判「在不在校内」问的是离任何校园
    要素多远，院系也是校园里的房子。滤掉只会让边缘路段（离最近的可见楼 259 米、
    但就在校内步道上）被误判成已离校。名字要不要念，是另一回事。 */
function campusNearM(pos) {
  let place = Infinity, path = Infinity;
  const n = typeof walkNearestPlace === "function"
    ? walkNearestPlace(pos, typeof CAMPUS_PLACES !== "undefined" ? CAMPUS_PLACES : []) : null;
  if (n) place = n.dist;

  const hasGraph = typeof CAMPUS_GRAPH !== "undefined"
    && typeof edgePoints === "function" && typeof projectToSeg === "function";
  if (hasGraph) {
    (CAMPUS_GRAPH.edges || []).forEach((e) => {
      const pts = edgePoints(e);
      for (let i = 1; i < pts.length; i++) {
        const d = projectToSeg(pos[0], pos[1], pts[i - 1], pts[i]).d;
        if (d < path) path = d;
      }
    });
  }
  return { place, path };
}

/** 这个点是不是已经走出校园。 */
function meOffCampus(pos) {
  return campusNearM(pos).place > OFF_PLACE_M;
}

/* ---- 指南针----
   站着不动时箭头也要能随身体转向：位移算方向的口径要求一次走够 5 米，
   原地转身它永远不知道。手机指南针（deviceorientation）正好补上这块。
   指南针会受磁场干扰（电梯、钢筋楼），所以只作**兜底**：位移方向优先，
   见 walkHeadingFuse。
*/
let compassHdg = null;   // 最近一次朝向（0=北，顺时针）
let compassAt = 0;       // 本次读数的时间戳

function onCompass(ev) {
  const h = (typeof walkCompassHeading === "function") ? walkCompassHeading(ev) : null;
  if (h != null) { compassHdg = h; compassAt = Date.now(); }
}

let compassAttached = false;
/** 挂指南针监听。Android/桌面直接有事件；iOS 13+ 还要在用户手势里申请权限。 */
function attachCompass() {
  if (compassAttached) return;
  compassAttached = true;
  try {
    // absolute 优先（真北）；普通事件兜底（walkCompassHeading 会滤掉非 absolute 的）
    window.addEventListener("deviceorientationabsolute", onCompass, true);
    window.addEventListener("deviceorientation", onCompass, true);
  } catch (_) { /* 不支持就算了 */ }
}

/** iOS 必须在点击这类用户手势里申请。申请失败不影响别的功能。 */
function requestCompassPermission() {
  try {
    const D = window.DeviceOrientationEvent;
    if (D && typeof D.requestPermission === "function") {
      D.requestPermission().catch(() => {});
    }
  } catch (_) { /* 忽略 */ }
}


/* ==================================================================
   实时行走导航（箭头跟随 + 已走变灰 + 系统在路线第几米）
   ------------------------------------------------------------------
   目标：像正常导航一样 —— 人走过路线就变灰，能看到自己走在路线什么位置。

   拆成三件事，几何全在 `walk-nav.js`（纯函数、Node 可测），
   这里只负责「取点 / 画 / 说」：

     ① 取点：watchPosition 持续跟踪，精度差的点直接丢
     ② 画： 箭头 + 精度圈 + 已走灰线 / 未走蓝线
     ③ 说： 进度条、已走/剩余、走偏提示、到达提示

   ## 定位的前提
   手机走局域网 http 拿不到定位，那种场景要靠自签 https 通道兜
   （证书按 IP 签、换 WiFi 重签、手机还要点「继续访问」）。
   线上是 https 域名，浏览器直接给定位，这套基建不需要。
   剩下的坐标系问题在 walk-nav.js 里用「两个候选谁离路线近用谁」解决，
   不靠猜 UA（UA 会变、会伪装，几何事实不会）。

   ## 什么时候必须承认「不能用」
   不能假装在导航 —— 以下三种一律只提示，不画箭头：
     · 不安全上下文（内网 http）：浏览器根本不给定位 API
     · 权限被拒 / 系统定位关闭
     · 精度差于 200 米（基站或 IP 反查，偏几百米到几公里）
   优先让用户看到「这条算不出来」，不给错误的进度条。

   ## 几个刻意的取舍
   · **两条路线来源都支持进度，但折线必须来自同一个来源**：校内路线用
     `planCampusRoute` 的 points；校外路线用高德 `steps[].path` 拼出来 ——
     也就是**高德自己画的那条线**。绝不另找一份几何去对（README 里记过
     「循环论证」的结论：拿路线去比对路线，指标恒为满分）。
   · **行走中路线统一实线**：「接入段灰虚线」在行走时会和「已走灰线」
     混淆，分不清哪段是走过的、哪段是楼门口到马路的接入段。
     这一刻最该看清的是灰蓝分界，所以统一成实线，粗细不变。
   · **已走里程只增不减**（walkKeepForward）：GPS 抖一下灰线就缩一截，
     看着像坏了。允许 20 米以内的回退修正，真往回走才跟着退。
   ==================================================================
*/

/** 行走图层的 zIndex：压在普通路线之上（高德自己的路线线大约在 50 上下）。 */
const WALK_ZINDEX = 130;

/** 定位是否可用。reason 直接给用户看，所以要说人话。 */
function locateSupport() {
  if (typeof window === "undefined" || !navigator.geolocation) {
    return {
      ok: false,
      reason: "这个浏览器没有提供定位能力。请直接在「起点」里选校内点位。",
    };
  }
  // 只在安全上下文里浏览器才给坐标：https / localhost 可用，内网 http 不可用
  if (window.isSecureContext === false) {
    return {
      ok: false,
      reason: "当前地址不是安全上下文（内网 http），浏览器不给定位。"
        + "请用 https 打开的链接访问本页；或直接在「起点」里选校内点位。",
    };
  }
  return { ok: true, reason: "" };
}

/** 把浏览器的定位错误码翻成人话（默认文案「定位失败」最没用）。 */
function walkGeoErrorText(e) {
  const code = e && e.code;
  if (code === 1) return "定位权限被拒绝，可点地址栏的锁图标重新允许";
  if (code === 2) return "系统定位不可用（没开 GPS 或定位服务被关）";
  if (code === 3) return "定位超时（室内常见，走到窗边或楼外再试）";
  return "定位失败" + (e && e.message ? "：" + e.message : "");
}

/* 连采几帧定位，再取「最稳的那个点」—— 单帧定位不可信，这是本页定位的第一道工序。

 为什么非要连采：
   手机开热点、人在楼里时，浏览器给的是**网络定位**。它的误差不是"稳定地偏
   300 米"，而是"这一帧偏 80 米、下一帧偏 600 米"。只取一次 getCurrentPosition，
   等于抽签 —— 抽到差的那帧，用户看到的就是"我在校外"。
   连采 3~5 帧取中位数，最差也不会比"最好那一帧"差太多。

 收工条件（三个，谁先到算谁）：
   ① 采到 `want` 帧；② 已有 3 帧且最新帧精度 ≤ `best`；③ 到 `ms` 超时。
   ② 是为了不让"一进来就很好的 GPS"白等 6 秒 —— 真卫星定位第一帧就够用。

 @param {{ms?:number, want?:number, best?:number,
          onFix?:(f:{lng:number, lat:number, acc:number, kind:string, n:number})=>void}} [opt]
        onFix：**每帧**回调一次，给调用方"先落个点"用。
        没有它的话，用户点「定位到我」要对着「正在定位…」干等 6 秒 ——
        体感上等于按钮没反应。
 @returns {Promise<{ok:boolean, pos?:[number,number], acc?:number, n?:number,
                    spread?:number, dropped?:number, kind?:string,
                    fixes?:number, reason?:string}>}
*/
function locateSamples(opt) {
  const o = opt || {};
  const wait = Number.isFinite(o.ms) ? o.ms : 6000;
  const want = Number.isFinite(o.want) ? o.want : 5;
  const best = Number.isFinite(o.best) ? o.best : 60;

  return new Promise((resolve) => {
    const sup = locateSupport();
    if (!sup.ok) return resolve({ ok: false, reason: sup.reason });

    const fixes = [];
    let lastKind = "unknown";
    let watch = null, timer = null, done = false;
    let geoErr = "";
    let geoErrCode = null;       // 1 = 权限被拒（调用方据此不再自动请求）

    const finish = () => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      if (watch != null) {
        try { navigator.geolocation.clearWatch(watch); } catch (_) { /* 忽略 */ }
      }
      if (!fixes.length) {
        return resolve({ ok: false, reason: geoErr || "没拿到定位点", code: geoErrCode });
      }
      const m = walkMedianFix(fixes);
      if (!m) return resolve({ ok: false, reason: "拿到的定位点不可用" });
      resolve({
        ok: true, pos: m.pos, acc: m.acc, n: m.n,
        spread: m.spread, dropped: m.dropped, kind: lastKind, fixes: fixes.length,
      });
    };

    try {
      watch = navigator.geolocation.watchPosition(
        (p) => {
          const c = p.coords;
          lastKind = walkFixKind(c.accuracy, c);
          fixes.push({ lng: c.longitude, lat: c.latitude, acc: c.accuracy });
          if (typeof o.onFix === "function") {
            try {
              o.onFix({ lng: c.longitude, lat: c.latitude, acc: c.accuracy,
                kind: lastKind, n: fixes.length });
            } catch (_) { /* 回调出错不影响采样 */ }
          }
          if (fixes.length >= 3 && Number(c.accuracy) <= best) return finish();
          // 收敛早停：最近 3 帧已经挤在 30 米内，
          //   再采下去中位点也不会挪 —— 立刻收工，不要让用户干等满 6 秒。
          if (typeof walkConverged === "function" && walkConverged(fixes)) return finish();
          if (fixes.length >= want) return finish();
        },
        (e) => { geoErrCode = (e && e.code) || null; geoErr = walkGeoErrorText(e); finish(); },
        { enableHighAccuracy: true, timeout: wait, maximumAge: 0 }
      );
    } catch (e) {
      return resolve({ ok: false, reason: "定位调用失败：" + e.message });
    }
    timer = setTimeout(finish, wait);
  });
}

/* 坐标系裁决（**只做这一步，不动位置**）。

 从 `pickCoordNoRoute` 里拆出来的。
   "判坐标系"和"给路线起点吸附"搅在一个函数里时，**显示位置也被迫
   吃下那套宽口径吸附**（600 米）—— 人站在学生公寓，箭头却贴到
   190 米外的商德楼/会计系。这两件事的正确口径完全相反：
     - 路线起点：优先接进校内路网，允许略偏（宽，600 米起）；
     - 显示位置：优先保持不动（窄，误差圈内），不替用户换位置。
   所以裁决（两个候选选哪个）抽出来，两边共用；吸附各自管各自的。

 @param {number} lng
 @param {number} lat
 @returns {{pos:[number,number], converted:boolean, why:string}}
*/
function pickCoordAdjudge(lng, lat) {
  const conv = wgs84ToGcj02(lng, lat);
  const rawIn = inCampus(lng, lat);
  const convIn = inCampus(conv[0], conv[1]);

  // ① 先按"哪个候选落在校园里"选点（老逻辑：两种坐标系都能判对）
  if (rawIn && !convIn) return { pos: [lng, lat], converted: false, why: "raw-in-campus" };
  if (convIn && !rawIn) return { pos: conv, converted: true, why: "conv-in-campus" };

  // 两个候选**都在框内或都在框外**时，bbox 判不了 ——
  //   校园框有 220 米余量，差 500 米的两个候选完全可能同时落在里面。
  //   这时改用「离最近校园点位的距离」裁决：错的候选必然离所有点位都更远。
  //   （同一个人站在宿舍：raw 离宿舍 520 米、conv 离宿舍 30 米，一眼分得出。）
  const byPlace = (typeof walkPickCoordByPlaces === "function")
    ? walkPickCoordByPlaces(lng, lat,
        (typeof CAMPUS_PLACES !== "undefined" ? CAMPUS_PLACES : []))
    : null;
  if (byPlace && Number.isFinite(byPlace.rawD) && Number.isFinite(byPlace.convD)) {
    return { pos: byPlace.pos, converted: byPlace.converted, why: "place-" + byPlace.why };
  }
  return { pos: conv, converted: true, why: "default-gcj" };
}

/* 还没画路线时：坐标系裁决 + **路线起点**吸附。

 这里的吸附是**宽口径**（`walkSnapToCampus` 默认 600 米起步），
   目的是把起点接进校内路网，不是告诉用户"用户在哪栋楼"。
   显示位置**必须**走 `meDisplayFix`（窄口径），不再把这个结果直接画成箭头。

 @param {number} lng
 @param {number} lat
 @returns {{pos:[number,number], converted:boolean, why:string, snap?:Object, adjPos:[number,number]}}
*/
function pickCoordNoRoute(lng, lat, acc) {
  const adj = pickCoordAdjudge(lng, lat);
  const pos = adj.pos;

  // ② 再看这个点**离校园路网有多远**。
  //
  //   只判"在不在框内"不够。用户坐在**学生宿舍**里、
  //   连个人热点（网络定位），定位点偏西 400 米 —— 它仍落在校园框内（框有 220 米余量），
  //   但离最近路网 275 米，planCampusRoute 找不到起点，最后走了高德校外路线（2613 米），
  //   用户看到的就是"我在校外"。所以只要离路网 > farM（默认 250 米）就吸附到最近的
  //   校园点位/路网节点，并把"吸附过"这件事带回去（面板会说按哪个点算的）。
  const snap = (typeof walkSnapToCampus === "function")
    ? walkSnapToCampus(pos, acc, speakPlaces(),
                       (typeof CAMPUS_GRAPH !== "undefined" ? CAMPUS_GRAPH.nodes : {}),
                       { outside: !inCampus(pos[0], pos[1]) })
    : null;
  if (snap) return { pos: snap.pos, converted: true, why: "snapped", snap, adjPos: pos };
  return { pos, converted: adj.converted, why: adj.why, adjPos: pos };
}

/**
 * 行走图层配色 —— **和校内路线本身用同一套实色**。
 *
 * 未走段 = 路线蓝、已走段 = 接入段那个灰、箭头 = 品牌色。
 * 这里写死 hex 是合适的：底色是地图瓦片，不是主题面板，
 * 走主题令牌（深色主题会把它调浅）反而在瓦片上看不清。
 */
function walkColors() {
  return { ahead: "#0a7cff", passed: "#8a97a8", me: "#4f46e5" };
}

/* ---------- 面板 ---------- */

function showWalkPanel(on) {
  const p = document.getElementById("walk-panel");
  if (p) p.hidden = !on;
}

/** 面板顶部那行状态字（「正在定位…」「已到达」这类）。 */
function setWalkState(text, kind) {
  const el = document.getElementById("walk-state");
  if (!el) return;
  el.textContent = text || "";
  el.classList.toggle("is-warn", kind === "warn");
  el.classList.toggle("is-ok", kind === "ok");
}

/** 偏航提示条。只有人真的站在路线外才出，不是每帧都闪。 */
function showWalkWarn(offM) {
  const box = document.getElementById("walk-warn");
  if (!box) return;
  box.hidden = false;
  const t = document.getElementById("walk-warn-text");
  if (t) t.textContent = `你已偏离路线约 ${Math.round(offM)} 米`;
}

function hideWalkWarn() {
  const box = document.getElementById("walk-warn");
  if (box) box.hidden = true;
}

/**
 * 按这一帧的进度刷新面板数字。
 * 用的是**单调化之后**的 walked（不是 pr.walked），否则数字会跟着 GPS 抖。
 * @param {{walked:number,total:number,remain:number,ratio:number}} pr
 * @param {number} acc 本帧精度（米）
 */
/* 面板上那行「定位按哪个点算的」。

 吸附结果只在 toast 里闪一下就没了，所以固定写在面板上：吸附过就写
 「按 X 显示（原点偏 N 米）」，在校园外就直说「你在校园外」，
 两者都不占地方就不显示。

 两种不确定状态都要明说，不含糊：
   - `meta.offCampus`：人已经在校外，别再拿「定位不准」搪塞 —— 位置可能很准，
     只是校内的楼跟他没关系；
   - `meta.sure === false`：这次定位废了，连楼名都不敢报（离最近点位多少米）；
   - `meta.guessy`：圈里不止一栋楼，只能说「大概在附近」。
 吸附失败时若一个字都不说，用户只能以为"定位就是不准"。

 @param {Object|null} snap
 @param {number} acc
 @param {{sure?:boolean, near?:Object, radius?:number, guessy?:boolean,
          inCircle?:Object[], onRoute?:boolean, offCampus?:boolean}} [meta]
*/
function setWalkSrc(snap, acc, meta) {
  const el = document.getElementById("walk-src");
  if (!el) return;
  const m = meta || {};
  if (snap && snap.manual) {
    // 人自己在图上点的 / 在「你在哪」里选的：这时候任何算法都该让位，说清楚即可
    el.textContent = snap.picked
      ? `· 按你选的「${snap.name}」显示`
      : "· 按你在图上点的位置显示";
  } else if (snap && m.guessy) {
    // 猜的就要说猜的话：精度差或圈里不止一栋楼时，「最近的那个」是掷硬币。
    //   用「大概在…附近」而不是「已贴到」，并说清有第二候选 ——
    //   陈述句会把猜的结果说成事实。
    const alt = (m.inCircle || [])[1];
    el.textContent = `· 大概在「${snap.name}」附近（定位不太准`
      + (alt ? `，也可能是「${alt.name}」` : "") + "，错了点下面改）";
  } else if (snap) {
    // 「已贴到」比「按 X 显示」更明确：它直接说明点位已被吸附到这里。
    // 偏得很少（< 15 米）就不提米数 —— 那点差距没有辨认价值。
    el.textContent = snap.dist >= 15
      ? `· 已贴到「${snap.name}」（偏 ${Math.round(snap.dist)} 米）`
      : `· 已贴到「${snap.name}」`;
  } else if (m.offCampus) {
    // 人已经在校外：位置可能是准的，只是校内的楼跟他没关系 ——
    //   说「定位不准」会把人引去修权限，说「你在校园外」才是他要的信息。
    const nr = m.near;
    el.textContent = nr
      ? `· 你在校园外：离最近的「${nr.name}」约 ${Math.round(nr.dist)} 米`
      : "· 你在校园外（附近没有校园点位）";
  } else if (m.sure === false) {
    // 不报楼名。把"最近的点位有多远"写出来，用户才知道是定位飘了，不是系统坏了。
    const nr = m.near;
    el.textContent = nr
      ? `· 定位不准：离最近的点位「${nr.name}」约 ${Math.round(nr.dist)} 米，没贴到某栋楼`
      : "· 定位不准：这次没找到附近的校园点位";
  } else if (m.onRoute) {
    // 地图匹配生效：箭头画在路线折线上，不是定位的原始点。说一句，免得用户
    // 拿箭头位置去对路边的楼（它在线上，不在楼边）。
    el.textContent = "· 已贴到路线上";
  } else {
    el.textContent = "";
  }
}

/**
 * 面板上那格「精度 ±X 米 · 网络定位」。
 * 抽出来是因为两个地方都要写：跟踪时每帧刷（renderWalkProgress），
 * 「定位到我」单次定位完也要刷（否则那格还停在旧数字上）。
 *
 * @param {number} acc 精度（米），NaN = 只说定位源
 * @param {string} [kind] walkFixKind 的结果
 */
function setWalkAcc(acc, kind) {
  const a = document.getElementById("walk-acc");
  if (!a) return;
  const k = walkFixKindShort(kind);
  if (Number.isFinite(acc)) {
    a.textContent = `精度 ±${Math.round(acc)} 米${k ? " · " + k : ""}`;
  } else {
    a.textContent = k || "";
  }
}

function renderWalkProgress(pr, acc, kind) {
  const walked = walkState ? walkState.walked : pr.walked;
  const remain = Math.max(0, pr.total - walked);
  const fill = document.getElementById("walk-fill");
  if (fill) {
    fill.style.width = (pr.total > 0 ? Math.min(100, walked / pr.total * 100) : 0).toFixed(1) + "%";
  }
  const w = document.getElementById("walk-walked");
  if (w) w.textContent = String(Math.round(walked));
  const r = document.getElementById("walk-remain");
  if (r) {
    r.textContent = remain <= WALK_ARRIVE_M
      ? "已到终点附近"
      : `剩余 ${walkFmtM(remain)} · 约 ${walkMinutes(remain)} 分钟`;
  }
  // 精度 + **定位源**：只报「±X 米」用户不知道为什么会飘，
  // 补一句「网络定位」用户就明白了（不是程序坏了，是没拿到卫星）。
  setWalkAcc(acc, kind);
}

/* ---------- 画 ---------- */

/* 「我」的箭头。

 为什么是**双层**结构（外层 .walk-me 套内层 .walk-me-arrow）：
 高德 Marker 的 content 会被它自己包一层容器并施加定位 transform，
 旋转如果加在最外层，就有被覆盖的风险。内层那层是系统自己的，随便转。

 图形用内联 SVG 而不是 CSS 三角：
   · `clip-path` 会把 box-shadow 一起裁掉，白边也做不出来；
   · SVG 的 `stroke` 能画出压边的白描边，在深色底图上才拉得开对比。
 路径是个「导航箭头」：顶点朝上（= 正北），底部两角 + 中间内凹，
 旋转 0° 时正好指北，和 `walkBearing` 的口径天然一致。
*/
const WALK_ME_HTML = '<div class="walk-me"><div class="walk-me-arrow">'
  + '<svg viewBox="0 0 24 24" width="26" height="26" aria-hidden="true">'
  + '<path d="M12 2.4 21 21 12 16.4 3 21Z" fill="currentColor" stroke-width="2" '
  + 'stroke-linejoin="round"/>'
  + '</svg></div></div>';

/* 让箭头转到 deg 度。

 首次设置**必须关掉过渡**：DOM 刚建出来时 transform 是从 none 开始，
   如果带着 .35s 过渡去设成 200°，用户会看到箭头凭空扫半圈。
   先 transition:none 直接摆正，下一帧再恢复过渡。

 @param {number} deg 累积角度（可为负、可超过 360）
*/
function setMeHeading(deg) {
  if (!Number.isFinite(deg)) return;
  const el = document.querySelector(".walk-me-arrow");
  if (!el) return;
  if (el.dataset.ready !== "1") {
    el.style.transition = "none";
    el.style.transform = `rotate(${deg}deg)`;
    void el.offsetWidth;          // 强制落一次样式，过渡才是最初始的
    el.style.transition = "";
    el.dataset.ready = "1";
    return;
  }
  el.style.transform = `rotate(${deg}deg)`;
}

/* 在地图上摆「我」的箭头和精度圈。

 精度圈必须 `map.add(circle)` —— 只在构造参数里传 `map` 不会真的加进去，
   对象建得出来、`getRadius()` 也对，但 `getMap()` 返回 null、地图上什么都没有，
   而且**不报错**。只在构造参数里传 `map` 就会得到这种「建得出来、
   却不在图上」的对象，README 里记着这一条。

 @param {[number, number]} pos
 @param {number} acc 精度（米）
 @param {number} [heading] 朝向角度（0 = 正北）。不传 = 保持上一次的角度
*/
/* 「我的位置」的**显示**要不要按校园点位走。

 真正的问题常是**口径用错了地方**，而不是半径宽窄：
 显示位置若拿 `pickCoordNoRoute` 的结果（那是**路线起点**的口径，
 600 米起步，优先接进路网，允许略偏），网络定位偏 300 多米时宽口径一吸
 就吸到南边那排教学楼，箭头落在 190 米外的商德楼并报出楼名 ——
 这已经不是"不准"，是**编**。

 现在的口径（就一句话）：**只有落在用户自己的误差圈里的楼，才配叫"用户在这栋楼"。
   acc ±10 米 → 半径 36 米（站在楼边上才算）
   acc ±87 米 → 半径 120 米（封顶，最长的楼也就这个尺度）
   acc ±400 米（纯网络） → 半径还是 120 米
 超出半径就**一个字都不说**，位置原样显示，并且把 `sure:false` 带出去，
 让上层弹出「你在哪？」让用户点一下 —— 人手点一下 1 秒，且一定对。

 返回：`{pos, snap, sure, radius, near}`
   - snap 能报楼名时才有，`{name, dist, pos}`
   - sure false = 这次定位不可信（离最近点位超过 180 米），别当它真的
   - near 最近的点位（含名字和距离），用来解释"为什么没贴"

 @param {[number, number]} pos
 @param {number} acc 精度（米）
*/
function meDisplayFix(pos, acc) {
  try {
    const r = walkFixPlace(pos, acc, CAMPUS_PLACES, {});
    // guessy = 这次吸附是**猜的**：精度差（≥60 米）或圈里不止一栋楼。
    //   猜的就要说猜的话（「大概在…附近」），并把「你在哪」摆出来 ——
    //   不许用陈述句把猜的结果说成事实（「已贴到西区餐厅」而人在宿舍，就是这么来的）。
    const guessy = (Number(acc) >= 60) || ((r.inCircle || []).length >= 2);
    if (r.snap) {
      return { pos: r.snap.pos, snap: r.snap, sure: true, radius: r.radius,
        near: r.near, inCircle: r.inCircle, guessy };
    }
    return { pos, snap: null, sure: r.sure, radius: r.radius,
      near: r.near, inCircle: r.inCircle, guessy: false };
  } catch (_) { return { pos, snap: null, sure: true, radius: 0, near: null, guessy: false }; }
}

function paintMe(pos, acc, heading) {
  if (!AMapLib || !map) return;
  const c = walkColors();
  if (!meMarker) {
    meMarker = new AMapLib.Marker({
      position: pos,
      anchor: "center",
      zIndex: WALK_ZINDEX + 10,
      content: WALK_ME_HTML,
      map: map,
    });
  } else {
    meMarker.setPosition(pos);
  }
  setMeHeading(Number.isFinite(heading) ? heading : 0);

  const radius = Math.max(6, Number(acc) || 0);
  if (!meCircle) {
    meCircle = new AMapLib.Circle({
      center: pos, radius: radius,
      strokeColor: c.me, strokeWeight: 1.5, strokeOpacity: 0.85,
      fillColor: c.me, fillOpacity: 0.12,
      strokeStyle: "dashed", strokeDasharray: [6, 5],
      zIndex: WALK_ZINDEX,
    });
    map.add(meCircle);   // 必须显式加，见上面注释
  } else {
    meCircle.setCenter(pos);
    meCircle.setRadius(radius);
    meCircle.setOptions({ strokeColor: c.me, fillColor: c.me });
  }

  // 走出视野才把地图挪过去。每帧 setCenter 会让地图一直跟着抖，很晕。
  try {
    const b = map.getBounds();
    if (!b || !b.contains(pos)) map.setCenter(pos);
  } catch (_) { /* 地图还没就绪就下一帧再说 */ }
}

/* 重画「已走灰 + 未走蓝」两段。

 只画自己这一层（walkPolys），不动基础的路线图层 —— 这样切主题、重算路线
 都不会和 paintCampusPolylines / 高德自己的线打架。
 两条线的 zIndex 都高于普通路线，所以能盖住底下那条蓝线。
*/
function paintWalk() {
  if (!AMapLib || !map || !walkState) return;
  walkPolys.forEach(p => { try { map.remove(p); } catch (_) { /* 忽略 */ } });
  walkPolys = [];

  const c = walkColors();
  const sp = walkSplit(walkState.points, walkState.walked);

  if (sp.passed.length >= 2) {
    walkPolys.push(new AMapLib.Polyline({
      path: sp.passed,
      strokeColor: c.passed, strokeWeight: 6, strokeOpacity: 0.95,
      lineJoin: "round", zIndex: WALK_ZINDEX + 2,   // 灰线压住底下的蓝线
    }));
  }
  if (sp.ahead.length >= 2) {
    walkPolys.push(new AMapLib.Polyline({
      path: sp.ahead,
      strokeColor: c.ahead, strokeWeight: 6, strokeOpacity: 0.95,
      lineJoin: "round", showDir: true, zIndex: WALK_ZINDEX + 1,
    }));
  }
  if (walkPolys.length) map.add(walkPolys);
}

/** 清掉箭头、精度圈和灰/蓝两段线。 */
function clearWalkLayers() {
  walkPolys.forEach(p => { try { map.remove(p); } catch (_) { /* 忽略 */ } });
  walkPolys = [];
  if (meMarker) { try { map.remove(meMarker); } catch (_) { /* 忽略 */ } meMarker = null; }
  if (meCircle) { try { map.remove(meCircle); } catch (_) { /* 忽略 */ } meCircle = null; }
}

/* ---------- 跟踪 ---------- */

/**
 * 开始实时跟踪。**只在校内路线上可用**（见本节头部「刻意的取舍」）。
 *
 * @param {Array<[number,number]>} points 路线折线（[起点, 路网节点…, 终点]）
 * @param {{destLabel?:string, silent?:boolean}} labels
 * @returns {boolean} 是否真的开始了跟踪
 */
/** 起点是不是「吸附」来的（网络定位飘出校园）。见 pickCoordNoRoute。 */
let originSnapped = false;

function startWalk(points, labels) {
  labels = labels || {};
  if (!Array.isArray(points) || points.length < 2) return false;

  const sup = locateSupport();
  if (!sup.ok) {
    // 不假装在导航：把原因说清楚，路线照常显示，用户照样能看着线走
    if (!labels.silent) toast(sup.reason, "info");
    return false;
  }

  stopWalk(true);   // 清掉上一条的残留（可能刚重算过路线）

  const snap = walkSnap(points, points[0]);
  walkState = {
    points: points,
    total: snap ? snap.total : 0,
    walked: 0,
    // 起点是否被吸附过（网络定位飘出校园）+ 第一次定位的投影读数（做基线用）
    snappedOrigin: !!originSnapped,
    walkedBase: null,
    destLabel: labels.destLabel || "终点",
    offSince: null,
    offM: 0,
    arrived: false,
    lastPos: null,
    /* 最近一个采用点的精度。小Y 的「最近的食堂 / 我在哪」会直接借这个点，
       拿不到精度就说不准方向（±100 米以上不给方位）。 */
    lastAcc: 0,
    /* 箭头这一帧的累积角度（没拿到定位点前先顺着路线第一段指，
       不要随便指北 —— 一进页面箭头冲向北方，看着像指错了路）。 */
    heading: walkTangent(points, 0),
    /* 上一个采用过的定位点，算行进方位用。与 lastPos 的区别：
       lastPos 在精度不合格时也会写（是"最近一次真实位置"），
       这个是"上一个用了的点"，只用来算方向，混用会让方位角跳。 */
    lastFixPos: null,
    /* 平滑用：shownPos 是"上一帧画出来的位置"，
       fixAt 是那一帧的时刻（算位移速度用），jumpN 数连续跳变了几次。
*/
    shownPos: null,
    fixAt: 0,
    jumpN: 0,
    fixKind: "",
  };
  meCoordLock = null;   // 新路线 = 新的尺子，坐标系重新判一次

  showWalkPanel(true);
  hideWalkWarn();
  setWalkState("正在定位…");
  renderWalkProgress({ walked: 0, total: walkState.total, remain: walkState.total, ratio: 0 }, NaN);

  try {
    meWatchId = navigator.geolocation.watchPosition(
      (p) => { try { onWalkFix(p); } catch (e) { console.warn("[walk] 处理定位点失败", e); } },
      (e) => {
        setWalkState(walkGeoErrorText(e), "warn");
        toast(walkGeoErrorText(e), "error");
      },
      { enableHighAccuracy: true, timeout: 15000, maximumAge: 2000 }
    );
  } catch (e) {
    setWalkState("定位启动失败：" + e.message, "warn");
    return false;
  }
  return true;
}

/**
 * 每收到一个定位点就走一遍这里。
 *
 * 顺序很讲究：
 *   ① 精度不合格 -> 只提示，**不动箭头也不算进度**（错的点会把灰线画飞）
 *   ② 坐标自检 -> 决定用原始值还是转换值，并锁定
 *   ③ 画箭头（位置 = 真实位置，人走偏了箭头就该在线外）
 *   ④ 算进度 -> 单调化 -> 重画灰蓝两段
 *   ⑤ 判偏航 / 到达
 *
 * @param {GeolocationPosition} p
 */
function onWalkFix(p) {
  if (!walkState || !p || !p.coords) return;
  const acc = p.coords.accuracy;
  const kind = walkFixKind(acc, p.coords);

  if (!walkFixUsable(acc)) {
    setWalkState(`定位精度太差（±${Math.round(acc)} 米），先不按它算进度`, "warn");
    return;
  }

  const pick = walkPickCoord(p.coords.longitude, p.coords.latitude, walkState.points, { lock: meCoordLock });
  if (!meCoordLock) {
    const lk = walkLockOf(pick);
    if (lk) meCoordLock = lk;
  }
  walkState.lastPos = pick.pos;
  walkState.lastAcc = acc;
  walkState.fixKind = kind;

  // ---- 平滑 + 跳变剔除----
  // 网络定位会在两个"可能的小区"之间来回蹦，一帧跳 200 米。
  // 物理上不可能（步速上限 3.2 m/s），直接丢这一帧，箭头按住不动。
  // 但**连续**跳 4 次就不能再丢了 —— 那说明是的基线错了
  //   （比如刚打开定位、或人真的从楼里走到了马路对面），
  //   这时以新点重建基线，否则会永远卡在旧位置上。
  const now = Date.now();
  const dt = walkState.fixAt ? now - walkState.fixAt : 1000;
  const sm = walkSmooth(walkState.shownPos, pick.pos, acc, dt);
  let fixPos = sm.pos;
  // 粒子滤波：在「平滑 + 跳变剔除」之上再压一层（PDR + 路线约束）。
  //   只用于画箭头；进度 / 偏航仍用原始点（见 onWalkFix 末尾的 walkProgress）。
  //   结果离平滑点超过 60 米视为跑飞，直接丢弃，保证不会比平滑前更差。
  if (typeof WalkFilter !== "undefined" && WalkFilter && WalkFilter.step) {
    const pf = WalkFilter.step(walkState.pf || null, fixPos, acc,
      walkState.heading || 0, dt / 1000, walkState.points);
    walkState.pf = pf.state;
    if (!pf.fallback && walkMeters(pf.pos, fixPos) <= 60) fixPos = pf.pos;
  }
  if (sm.jumped) {
    walkState.jumpN = (walkState.jumpN || 0) + 1;
    if (walkState.jumpN <= 3) {
      setWalkState(`定位跳了一下（${Math.round(sm.d)} 米），先按住不动`, "warn");
      return;
    }
    walkState.jumpN = 0;
    fixPos = pick.pos;
  } else {
    walkState.jumpN = 0;
  }
  walkState.shownPos = fixPos;
  walkState.fixAt = now;

  // ---- 静止冻结----
  // 站着不动时，网络定位也会在半径内画小圈，箭头看着像人在抖。
  // 速度读数（coords.speed）+ 位移两个证据都说"没动"才冻 ——
  // 只冻位置，不冻朝向：站着转身是真的，朝向由下面的指南针继续更新。
  const held = (typeof walkHoldStill === "function")
    && walkHoldStill(walkState.lastFixPos, fixPos, p.coords.speed);
  if (held) fixPos = walkState.shownPos = walkState.lastFixPos || fixPos;

  // ---- 方向：设备朝向 > 相邻点方位 > 指南针 > 保持上一帧 ----
  // 没拿到可靠方向时（原地抖动、位移不足 5 米）保持不动，
  // 否则箭头会在原地疯狂打转。指南针（walkHeadingFuse）兜底的场景
  // 正是「站着转身」：位移永远不够 5 米，但人确实换方向了。
  const hd = walkHeadingFuse(
    walkPickHeading(p.coords.heading, walkState.lastFixPos, fixPos),
    compassHdg, compassAt, now);
  if (hd.heading != null) {
    walkState.heading = walkTurnTo(walkState.heading, hd.heading);
  }
  walkState.lastFixPos = fixPos;

  const pr = walkProgress(walkState.points, fixPos);

  // ---- 地图匹配----
  // 离线够近（<= walkMatchM(acc)）就把箭头贴到路线折线上 ——
  // 定位点总是偏在线旁边几米，贴着线画才是导航软件看着舒服的原因。
  // 离线太远不贴：那可能是人真的抄近路/走岔了，硬拉回线上就是撒谎，
  //   偏航提示还指望这个 offM 呢。
  const match = pr && typeof walkMatchM === "function"
    && pr.offM <= walkMatchM(acc);

  // 先算成变量：既有静态守卫要求 paintMe 的每个调用都**直接**带方向参数，
  // 写成 paintMe(meDisplayFix(...).pos, ...) 会被守卫误判成"漏传方向"。
  const _fix = meDisplayFix(fixPos, acc);
  const mePos = match ? pr.snapped : _fix.pos;
  paintMe(mePos, acc, walkState.heading);
  const _off = meOffCampus(fixPos);
  setWalkSrc(_fix.snap, acc,
    { sure: _fix.sure, near: _fix.near, onRoute: match && !_fix.snap ? pr.offM : 0,
      guessy: !!(match ? false : _fix.guessy), inCircle: _fix.inCircle, offCampus: _off });

  if (!pr) return;

  // **烂帧不许算进度、不许判偏航**。
  //   网络定位偶尔蹦一个偏 300 米的点，拿它投影出来就是「已走 210 米」
  //   「偏离路线 300 米」—— 两个数都是假的，而人走得挺好。
  //   判据用三样一起（缺一个都会误伤）：这一帧不敢报楼名 + 精度本来就差 + 偏得离谱。
  //   不能只看 `sure`：站在操场中央离每栋楼都 200 多米，精度再好也会 sure=false，
  //   那时候走路是正常的，不该冻进度。
  if (!_fix.sure && Number(acc) >= 60 && pr.offM > 150) {
    clearTimeout(walkOffTimer);
    walkOffTimer = null;
    walkState.offSince = null;
    hideWalkWarn();
    setWalkState(meOffCampus(fixPos)
      ? "看起来已离开校园，进度先不更新"
      : `定位飘了（±${Math.round(acc)} 米），进度先按起点算`, "warn");
    return;
  }

  // 起点可能被**吸附**过（网络定位飘出校园，见 pickCoordNoRoute）。
  //   这时第一次定位点会离路线几百米，walkProgress 一投影就是「已走 300 米」——
  //   灰线一进场就出现，面板数字还跳一下。用第一次读数当基线，已走从 0 开始涨。
  if (walkState.snappedOrigin && walkState.walkedBase == null) {
    walkState.walkedBase = pr.walked;
  }
  walkState.walked = walkKeepForward(walkState.walked,
    Math.max(0, pr.walked - (walkState.walkedBase || 0)));
  paintWalk();
  renderWalkProgress(pr, acc, kind);

  const remain = Math.max(0, pr.total - walkState.walked);

  // ---- 偏航：要持续几秒才提示，路口短暂偏离不该弹 ----
  // 计时从「第一次发现偏离」开始，由一个定时器在到点时复查 ——
  // 不能只靠下一个定位点触发（见 walkOffTimer 的注释）。
  walkState.offM = pr.offM;
  if (pr.offRoute) {
    if (!walkState.offSince) {
      walkState.offSince = Date.now();
      clearTimeout(walkOffTimer);
      walkOffTimer = setTimeout(walkRecheckOff, 4200);
    }
  } else {
    walkState.offSince = null;
    clearTimeout(walkOffTimer);
    walkOffTimer = null;
    hideWalkWarn();
  }

  // ---- 到达 ----
  if (remain <= WALK_ARRIVE_M) {
    if (!walkState.arrived) {
      walkState.arrived = true;
      setWalkState("已到达", "ok");
      const fill = document.getElementById("walk-fill");
      if (fill) fill.style.width = "100%";
      const r = document.getElementById("walk-remain");
      if (r) r.textContent = "已到终点附近";
      toast(`已到达「${walkState.destLabel}」`, "ok");
    }
  } else {
    walkState.arrived = false;
    setWalkState(pr.offRoute ? "你不在路线上" : "正在前往 " + walkState.destLabel,
      pr.offRoute ? "warn" : "");
  }
}

/**
 * 偏航复查：进入偏航约 4 秒后由定时器调用**一次**。
 *
 * 复查用的是「最后一次已知偏差」，不要求此刻又收到新定位点。
 * 这正是它存在的理由：定位稀疏时（室内、省电、maximumAge 命中缓存），
 * 靠「等下一个定位点再判」会把提示无限推迟 —— 人已经走偏了，面板没动静。
 */
function walkRecheckOff() {
  walkOffTimer = null;
  if (!walkState || !walkState.offSince) return;
  if (!(walkState.offM > WALK_OFF_M)) {
    // 这期间已经回到路线上（onWalkFix 里会清 offSince 并隐藏提示）
    return;
  }
  showWalkWarn(walkState.offM);
  setWalkState("你不在路线上", "warn");
}

/**
 * 停止跟踪。
 * @param {boolean} [silent] 静默停（重算路线、清路线时用，不打扰用户）
 */
function stopWalk(silent) {
  if (meWatchId != null && typeof navigator !== "undefined" && navigator.geolocation) {
    try { navigator.geolocation.clearWatch(meWatchId); } catch (_) { /* 忽略 */ }
  }
  meWatchId = null;
  walkState = null;
  meCoordLock = null;
  clearTimeout(walkOffTimer);
  walkOffTimer = null;
  // 停跟踪时把「等你点地图」也一起收掉，否则十字准星会一直挂着
  pickMeMode = false;
  document.body.classList.remove("walk-picking");
  setPickMeButtons(false);
  clearWalkLayers();
  showWalkPanel(false);
  hideWalkWarn();
  if (!silent) toast("已停止实时跟踪（路线还在，重新点「开始导航」可以接着走）", "info");
}

/* ---------- 自动定位 / 自动吸附 ---------- */

/**
 * 「进页面就自动定位」的开关存在哪。
 * 用 localStorage 而不是每次问：用户关过一次，刷新后还得再关 —— 那叫没记住。
 */
const AUTO_LOCATE_KEY = "nav.autoLocate";

/** 自动定位开着吗（默认开）。 */
function autoLocateOn() {
  try { return localStorage.getItem(AUTO_LOCATE_KEY) !== "0"; } catch (_) { return true; }
}

/* 开/关自动定位，并同步那个勾选框。

 两处会自动把它关掉，都不是"用户关的"，但要尊重：
   ① 用户拒绝定位权限（code 1）—— 已经明确表态了，再问就是骚扰；
   ② 用户在内网 http 下打开（拿不到定位）—— 每次刷新都试一遍没意义。
 @param {boolean} on
*/
function setAutoLocate(on) {
  try { localStorage.setItem(AUTO_LOCATE_KEY, on ? "1" : "0"); } catch (_) { /* 隐私模式 */ }
  const cb = document.getElementById("auto-locate");
  if (cb) cb.checked = !!on;
}

/** 把 localStorage 里的开/关同步到勾选框（页面打开时调一次）。 */
function syncAutoLocateUI() {
  const cb = document.getElementById("auto-locate");
  if (cb) cb.checked = autoLocateOn();
}

/** 勾选框变了（用户手动开关）。 */
function onAutoLocateToggle() {
  const cb = document.getElementById("auto-locate");
  const on = !!(cb && cb.checked);
  setAutoLocate(on);
  if (on) {
    toast("已开启自动定位：下次打开本页会自动定位并吸附到最近的点位", "ok");
    if (!locateBusy) locateMe({ auto: true });
  } else {
    toast("已关闭自动定位（仍可手动点「定位到我」）", "info");
  }
}

/**
 * 进页面后自动定位一次。
 *
 * 三个"不做"的理由：
 *   · 地图没加载完不做（没有底图，箭头画不出来）；
 *   · 不是安全上下文（内网 http）不做 —— 浏览器根本不给坐标，试了也是白试；
 *   · 用户关过/拒绝过不做。
 *
 * 延迟 900ms：让地图和点位先渲染完，不与首屏争资源 —— 定位本身要几秒，
 * 一进页面就开始采帧，用户看到的仍是"空地图 + 一个箭头"。
 */
function maybeAutoLocate() {
  syncAutoLocateUI();
  if (!autoLocateOn()) return;
  const sup = locateSupport();
  if (!sup.ok) return;
  setTimeout(() => {
    if (!locateBusy && !walkState) locateMe({ auto: true });
  }, 900);
}

/* 拿高德的逆地理结果给这一帧做**佐证**：
 校内的地址/POI 里会出现「学院 / 宿舍 / 食堂 …」，正好补上纯几何判不出的那点。

 三条纪律：
   ① 只写文案，**不重新决定箭头位置**（几何优先级更高，不要让 POI 数据翻盘）。
   ② `walkJudgeByAddress` 返回 null（判不出来）就什么都不写，不猜。
   ③ 已经有吸附文案时不覆盖 —— 那行比地址更有信息量。

 @param {[number,number]} pos 高德坐标系（GCJ-02）的位置
*/
function probeAddress(pos) {
  if (!geocoder || !Array.isArray(pos)) return;
  try {
    geocoder.getAddress(pos, (status, result) => {
      if (status !== "complete" || !result) return;
      const j = walkJudgeByAddress(result);
      if (!j.ok) return;
      const el = document.getElementById("walk-src");
      if (!el || el.textContent) return;      // 吸附文案优先，不覆盖
      if (j.label) el.textContent = `· 高德识别为「${j.label}」`;
      else if (j.address) el.textContent = `· ${j.address}`;
    });
  } catch (_) { /* 地址只是佐证，失败就算了 */ }
}

/* ---------- 落地一次定位：显示位置 / 记住位置 / 用户在哪 ----------
*/

/* 定位飘了怎么办：**不猜楼名，让人点**。

 站在学生公寓（119.445657, 26.004298），±87 米的混合定位原始点落在校园外
 319 米，最近的点位是「会计系」（离商德楼 6 米，同一栋楼）。算法把点贴过去
 并报出楼名，箭头就出现在 190 米外的教学楼。

 所以默认行为是"不确定就闭嘴"，另留一个人工通道：
 「你在哪」直接列出宿舍和一排点位，点一下比在地图上找自己快得多。
 点选只对**当次**生效，不写入本地存储，下次仍按实时定位显示。
*/
/** pos 附近（maxM 内）的楼名，没有就空串 —— 用来给点选的位置起名。 */
function nameNearPlace(pos, maxM) {
  const n = (typeof walkNearestPlace === "function") ? walkNearestPlace(pos, speakPlaces()) : null;
  return (n && n.dist <= maxM) ? n.name : "";
}


/* 定位飘了 / 人已在校外时的那一条提示。

 只有「点一下你在哪：」+ 一颗「自己点位置」——不列任何楼名：
   楼名要求用户先知道自己站在哪一栋，反而比直接点地图慢；
   点一下地图 = 精确坐标，不用二次换算。

 @param {{weak?:boolean, guessy?:boolean, far?:boolean, at?:[number,number]}} o
   far = 人已经在校外（见 meOffCampus）。这时**哪怕定位本身
   很准**也要把这条摆出来：校外的坐标在校内路网里没有意义，起点只能估。
*/
function syncWherePick(o) {
  const box = document.getElementById("where-pick");
  const list = document.getElementById("where-pick-list");
  const t = document.getElementById("where-pick-t");
  if (!box || !list || !t) return;
  // weak = 完全不敢报楼名；guessy = 猜了一栋但可能错（精度差/圈里好几栋）；
  // far = 人在校外，箭头指的校内点位一定不是他站的地方。
  // 三种都只给一句提示：**让用户直接在地图上点自己所在的位置**，不再列一排楼名
  //   （楼名要用户先知道自己站在哪栋，反而更慢；点地图一步到位）。
  if (!(o && (o.weak || o.guessy || o.far))) return hideWherePick();

  // 整块只有一颗按钮：点它进入「自己点位置」模式，再点地图上任意处即定位。
  // 不列楼名 —— 用户不必先知道自己站在哪一栋，点地图一步到位。
  t.textContent = "点一下你在哪：";
  list.textContent = "";
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "where-chip";
  btn.textContent = "自己点位置";
  btn.onclick = () => { togglePickMe(); hideWherePick(); };
  list.appendChild(btn);
  list.hidden = false;
  box.hidden = false;
  box.classList.remove("is-tip");
  box.removeAttribute("role");
  box.removeAttribute("tabindex");
  box.onclick = null;
  box.onkeydown = null;
}

function hideWherePick() {
  const box = document.getElementById("where-pick");
  const list = document.getElementById("where-pick-list");
  if (box) {
    box.hidden = true;
    box.classList.remove("is-tip");
    box.onclick = null;
    box.onkeydown = null;
    box.removeAttribute("role");
    box.removeAttribute("tabindex");
  }
  // 那颗按钮是每次现建的，收起时一起清掉，别攒着
  if (list) { list.textContent = ""; list.hidden = false; }
}

/* 一个定位点 → 「该拿哪个坐标当我在哪」（**箭头和路线起点共用这一份**）。

 只有箭头走窄口径、起点走 `pickCoordNoRoute` 宽吸附时，会出现这样的分叉：
 箭头显示「学生公寓」，一点「开始导航」，路线却从南边教学楼起算。
 显示与起点必须是同一份结果。

 两级判据：
   ① `place` 误差圈够得着某栋楼 → 就那栋（±87 米时半径 120 米，最长的楼也就这个尺度）
   ② `raw` 够不着 → 原样返回，`sure:false`，不能当作"用户在这栋楼"

 `source` 就是给上层说人话用的：place 可以说"贴到 X"，raw 要说"不敢替用户选楼"。

 @param {[number,number]} adjPos 已裁决过坐标系的点
 @param {number} acc 精度（米）
 @returns {{fx:Object, fx0:Object, source:"place"|"raw", sure:boolean}}
*/
function resolveFix(adjPos, acc) {
  const fx0 = meDisplayFix(adjPos, acc);
  return { fx: fx0, fx0, source: fx0.sure ? "place" : "raw", sure: fx0.sure };
}

/* 把一次定位**落地**：算显示位置、刷箭头 / 面板、必要时弹「你在哪？」。

 两个调用点（第一帧先落点 / 采样收工后覆盖）共用这一份。两条路径各写一遍时，
 显示位置曾在一处吃掉路线起点的宽口径吸附，口径就此分叉。

 硬规矩：**显示位置只走 meDisplayFix（窄口径误差圈）**。
   `pickCoordNoRoute` 的结果是给"路线起点"用的，不许拿来画箭头。

 @param {number} lng 浏览器原始经度（WGS-84，可能已经是 GCJ，这里会裁决）
 @param {number} lat
 @param {number} acc 精度（米）
 @param {string} [kind] 定位源（gps/mixed/network/unknown）
 @returns {{fx:Object, fx0:Object, adj:Object, weak:boolean, guessy:boolean}}
*/
function settleFix(lng, lat, acc, kind) {
  // ① 坐标系裁决（两个候选里选一个）
  const adj = walkState
    ? walkPickCoord(lng, lat, walkState.points, { lock: meCoordLock })
    : pickCoordAdjudge(lng, lat);

  // ② 显示位置 = 窄口径（误差圈，共用 resolveFix）
  const r = resolveFix(adj.pos, acc);
  const fx0 = r.fx0;
  const fx = r.fx;

  const hdg = walkState && Number.isFinite(walkState.heading)
    ? walkState.heading
    : (lastCampusRoute && lastCampusRoute.points ? walkTangent(lastCampusRoute.points, 0)
      // 指南针兜底：没有路线可顺时，按身体朝向指（比随便指北像话）
      : (typeof walkHeadingFuse === "function"
          ? (walkHeadingFuse(null, compassHdg, compassAt, Date.now()).heading ?? 0)
          : 0));
  paintMe(fx.pos, acc, hdg);
  const guessy = !!fx0.snap && !!fx0.guessy;
  const near = campusNearM(fx.pos);
  const offCampus = near.place > OFF_PLACE_M;
  /* 该不该问「你在哪」：指不出是哪栋楼，或者精度很差、离楼离步道都远。
     两种情况下箭头画在哪儿都是猜的 —— 与其猜，不如让人点一下。 */
  const lost = !fx0.sure
    || (Number(acc) >= 60 && Math.min(near.place, near.path) > LOST_M);
  setWalkSrc(fx.snap, acc, {
    sure: fx0.sure, near: fx0.near, guessy, inCircle: fx0.inCircle, offCampus,
  });
  setWalkAcc(acc, kind);
  try { map.setZoomAndCenter(Math.max(map.getZoom() || 16, 17), fx.pos); }
  catch (_) { map.setCenter(fx.pos); }

  /* ④ 「点一下你在哪」在**指不出人在哪儿**时摆出来：
     校内箭头已经贴到楼、误差圈也画在图上，再压一条横在图上，
     等于把下半张图盖住 —— 而人这会儿最想看的正是地图。
     判定见上面的 lost：指不出楼，或精度差且离楼离步道都远（含校门口那段路）。
     人自己点过位置就尊重人的选择：manualFix 有效期内不再弹。
*/
  if (lost && !manualFixUsable()) {
    syncWherePick({ weak: lost, guessy, far: offCampus, at: adj.pos });
  } else {
    hideWherePick();
  }

  return { fx, fx0, adj, weak: !fx0.sure, guessy };
}

/** 「定位到我」正在跑（防止连点堆出一串 watch）。 */

/* 「定位到我」：**连采几帧 → 中位收敛 → 坐标裁决 → 吸附 → 画箭头**。

 走多点采样，不用单次 getCurrentPosition。
   单帧在网络定位下等于抽签：运气好偏 80 米，运气差偏 600 米。
   用户只会看到"我又在校外了"，不知道是运气问题。
*/
function locateMe(opts) {
  const o = opts || {};
  const auto = !!o.auto;          // 进页面自动定位：不弹"正在定位"，失败也不弹错
  const sup = locateSupport();
  if (!sup.ok) {
    if (auto) return;             // 自动模式静默（内网 http 很常见，别吓人）
    return toast(sup.reason, "error");
  }
  if (locateBusy) return auto ? undefined : toast("正在定位，稍等一下", "info");
  // 用户主动点「定位到我」= 明确要用实测位置：之前手动点的那个点作废。
  //   自动定位（进页面那一次）不清：它可能比点选更早，清了反而是把用户的点丢了。
  if (!auto) manualFix = null;
  locateBusy = true;
  if (!auto) toast("正在定位（连采几帧，取最稳的那个点）…", "info");
  // 指南针：站着不动时箭头靠它转向。用户点按钮这一刻是手势，iOS 权限在这申请。
  attachCompass();
  if (!auto) requestCompassPermission();

  // 起点时刻：用来判"此处结果是不是已经过期"（见 manualFixAt）
  const t0 = Date.now();

  // 第一帧就先把箭头落下去：采样要等 6 秒，干等等于按钮没反应。
  //   之后的中位结果会覆盖它，两者走**同一个** settleFix，口径不会打架。
  let firstPainted = false;
  const firstPaint = (f) => {
    if (firstPainted) return;
    firstPainted = true;
    if (manualFixAt >= t0) return;      // 人已经自己点了，别覆盖用户
    settleFix(f.lng, f.lat, f.acc, f.kind);
  };

  locateSamples({ ms: 6000, want: 5, onFix: firstPaint }).then((got) => {
    locateBusy = false;
    if (!got.ok) {
      // 权限被拒：**记住**，以后不再自动弹权限框（用户已经明确表态了）。
      if (got.code === 1) setAutoLocate(false);
      if (auto) return;           // 自动模式静默失败：用户没点按钮，不该收到报错
      return toast(`${got.reason}。也可以点「自己点位置」，在地图上点一下你站的地方。`, "error");
    }
    // 采样这 6 秒里人自己点过位置 → 此处结果作废。
    //   否则会出现"我点了「你在哪」，一秒后箭头又跳回错的楼"这种最伤人的情形。
    if (manualFixAt >= t0) return;

    const r = settleFix(got.pos[0], got.pos[1], got.acc, got.kind);
    const k = walkFixKindShort(got.kind);
    const base = `已定位：${got.n} 帧取中位，精度 ±${Math.round(got.acc)} 米`
      + `${k ? `（${k}）` : ""}${r.adj.converted ? "，已按高德坐标系校正" : ""}`;

    if (auto) {
      // 自动定位不抢注意力：一句话，说清"贴到哪儿了"。
      if (r.fx0.snap && r.guessy) toast(`已自动定位 · 大概在「${r.fx0.snap.name}」附近`, "info");
      else if (r.fx0.snap) toast(`已自动定位，贴到「${r.fx0.snap.name}」`, "info");
      // 都不准：不弹 toast —— 「你在哪？」那排已经摆出来了，够了
    } else if (r.fx0.snap && r.guessy) {
      // 猜的要说猜的话（和面板口径一致）
      const alt = (r.fx0.inCircle || [])[1];
      toast(`${base}；大概在「${r.fx0.snap.name}」附近（定位不太准`
        + (alt ? `，也可能是「${alt.name}」` : "") + "，错了点下面改）。", "info");
    } else if (r.fx0.snap) {
      toast(`${base}；已贴到「${r.fx0.snap.name}」`
        + `${r.fx0.snap.dist >= 15 ? `（偏 ${Math.round(r.fx0.snap.dist)} 米）` : ""}。`, "ok");
    } else {
      // 不报楼名。把"最近的点位还有多远"写出来，用户才知道是**定位飘了**，
      //   不是系统坏了。toast 保持两行以内 —— 它正压在「你在哪」上面，
      //   太长会挡住要点的那一排（详细数字面板上一直有）。
      const nr = r.fx0.near;
      toast(`${base}${nr ? `；离最近的点位「${nr.name}」还有 ${Math.round(nr.dist)} 米` : ""}`
        + "。没敢替你选楼，下面点一下你实际在哪。", "info");
    }
    probeAddress(r.fx.pos);
  });
}

/* ---------- 手动校正：定位飘了就自己点一下 ---------- */

/* 在图上点一下（或点「你在哪」里的一栋）= 把那个点当成「我在这儿」。

 为什么非要留这条人工通道：
   网络定位偏 500 米时，无论怎么吸附都是**猜**——猜最近的点位。
   用户站在宿舍，算法吸到了教学楼；用户点一下只要 1 秒，而且一定对。
   所以这条不是"兜底"，是和算法并列的正规入口。

 点选只对当次生效：不写本地存储，下次进页面仍按实时定位显示。

 @param {[number,number]} pos 高德坐标（地图上直接取的，无需转换）
 @param {string} [name] 楼名（从「你在哪」里点进来的就有；地图点选则由附近点位推）
*/
function applyManualFix(pos, name) {
  if (!Array.isArray(pos) || !AMapLib || !map) return;
  // 先记时刻：正在跑的那轮定位据此作废（见 manualFixAt 的注释）
  manualFixAt = Date.now();
  // 不管从哪儿调进来，模式都要退出（点完一次就结束，不留在"等点击"状态）
  pickMeMode = false;
  document.body.classList.remove("walk-picking");
  setPickMeButtons(false);

  const hdg = walkState && Number.isFinite(walkState.heading) ? walkState.heading : 0;
  paintMe(pos, 0, hdg);
  setWalkSrc({ name: name || "你点的位置", dist: 0, manual: true, picked: !!name }, NaN);

  if (walkState) {
    const pr = walkProgress(walkState.points, pos);
    if (pr) {
      // 人工校正 = 重新定基线：已走**直接重设**，不做单调保护。
      // （单调保护是给 GPS 抖动用的；人手点的位置比抖动的点可信得多。）
      walkState.walkedBase = null;
      walkState.walked = Math.max(0, pr.walked);
      walkState.lastPos = pos;
      walkState.shownPos = pos;
      walkState.fixAt = Date.now();
      walkState.jumpN = 0;
      paintWalk();
      renderWalkProgress(pr, NaN, "");
      setWalkState(pr.offRoute ? "你不在路线上" : "正在前往 " + walkState.destLabel,
        pr.offRoute ? "warn" : "");
    }
  }
  try { map.setZoomAndCenter(Math.max(map.getZoom() || 17, 17), pos); } catch (_) { /* 忽略 */ }

  // 只影响这一次显示：不落盘，下次定位仍以实测坐标为准。
  const nm = name || nameNearPlace(pos, 60);
  manualFix = { pos: [pos[0], pos[1]], name: nm || "", at: Date.now() };
  hideWherePick();
  // 「等你在地图上点一下位置」到这儿就作废了；不导航时也不该留着这句话
  if (!walkState) setWalkState("", "");

  /* 终点已经填好、又还没在走路：点完位置就接着导航。
     在校外被「先点一下你在哪」拦下来时尤其关键 —— 否则用户点完还得再按一次
     「开始导航」，那一步在手机上很别扭。 */
  const destEl = document.getElementById("dest");
  const destStr = destEl ? String(destEl.value || "").trim() : "";
  if (destStr && !walkState) {
    startNav();
    return;
  }

  toast(nm ? `已按你点的位置显示（「${nm}」）` : "已按你点的位置显示", "ok");
  probeAddress(pos);
}

/* 「自己点位置」的按下态。
 页面上有**两个**入口：地图下方那排（常驻，不导航时也能用）和行走面板里
 （导航时手边就有）。两处共用 data-pickme 标记，一起改，不要只改一个。
 @param {boolean} on
*/
function setPickMeButtons(on) {
  document.querySelectorAll("[data-pickme]").forEach((b) => {
    b.classList.toggle("is-on", on);
  });
}

/** 切换「自己点位置」模式：点完一次自动退出。 */
function togglePickMe() {
  if (!AMapLib || !map) return toast("地图还没加载好，稍等一下", "error");
  pickMeMode = !pickMeMode;
  setPickMeButtons(pickMeMode);
  document.body.classList.toggle("walk-picking", pickMeMode);
  if (pickMeMode) {
    toast("在地图上点一下你实际站的位置", "info");
    setWalkState("等你在地图上点一下位置", "");
  } else {
    setWalkState(walkState ? "正在前往 " + walkState.destLabel : "", "");
  }
}

/* 取一次定位（给「起点留空」用），带超时 —— 不能因为定位慢就让
 「开始导航」按钮一直转圈。

 内部改成**连采几帧**（`locateSamples`），但比「定位到我」
   更急一点（4 帧 / 7 秒）：用户已经点了「开始导航」，多等 6 秒会以为卡住。

 @param {number} [ms] 超时毫秒
 @returns {Promise<{ok:boolean, pos?:[number,number], acc?:number,
                    converted?:boolean, snapped?:boolean, snapName?:string,
                    snapDist?:number, kind?:string, n?:number, reason?:string}>}
*/
function locateOnce(ms) {
  const wait = ms || 7000;
  return locateSamples({ ms: wait, want: 4, best: 80 }).then((got) => {
    if (!got.ok) return { ok: false, reason: got.reason };

    // **起点和箭头必须同一套判据**（都走 resolveFix）。
    //   这里若直接 `pickCoordNoRoute`（600 米起步的宽吸附），箭头显示「学生公寓」，
    //   一点「开始导航」路线却从南边那排教学楼起算，两边就此分叉。
    //
    //   起点来源只有三种，全都要**说清**：
    //     place 误差圈够得着 → 那栋楼，可以直接说"贴到 X"
    //     guess 都没有 → 估一个能接进校内路网的起点，必须承认是估的
    const adj = walkState
      ? walkPickCoord(got.pos[0], got.pos[1], walkState.points, { lock: meCoordLock })
      : pickCoordAdjudge(got.pos[0], got.pos[1]);
    const r = resolveFix(adj.pos, got.acc);
    // 指不出「你在哪栋楼」（最近的楼超过 ~180 米）= 起点只能估。
    //   人走出校园必然落进这一类；反过来不成立（北边那段路离最近的楼 200 米，
    //   但人就走在校园步道上），所以这里只说「估」，不说「在校外」。
    //   这个判断就是 r.sure，不再另存一份（两者恒等，多一个字段迟早对不上）。
    // 人已经在校外：**绝不吸附**。校外的坐标在校内路网里没有意义，
    //   硬接一个起点等于替他搬家；这时该做的是让他点一下自己在哪。
    const outside = meOffCampus(adj.pos);

    // resolveFix 返回的坐标在 **fx.pos** 里。写成 r.pos 会拿到 undefined，
    //   一路传到 planCampusRoute 才炸（被它的 try/catch 吞掉 → 回落高德）。
    let pos = r.fx.pos, source = r.source;
    let snapName = r.fx.snap ? r.fx.snap.name : "";
    let snapDist = r.fx.snap ? r.fx.snap.dist : 0;
    if (source === "raw" && !outside) {
      // 校内但指不出是哪栋楼：只找一个能出发的路口，不是替人选楼。
      const pick = pickCoordNoRoute(got.pos[0], got.pos[1], got.acc);
      pos = pick.pos;
      source = "guess";
      snapName = pick.snap ? pick.snap.name : "";
      snapDist = pick.snap ? pick.snap.dist : 0;
    }

    return {
      ok: true, pos, acc: got.acc,
      source, sure: r.sure,
      // 起点不是"这一帧真实读到的位置"时，进度要从 0 起算（否则一进场就「已走 300 米」）
      snapped: source !== "place" || !!r.fx.snap,
      snapName, snapDist,
      outside,
    };
  });
}

/**
 * 「从当前位置重新规划」：把终点留住，起点换成现在站的地方。
 * 用户选的偏航处理方式是「提示 + 一键重算」，所以这里必须由人点，不自动改线。
 */
async function rerouteFromHere() {
  const destStr = (document.getElementById("dest").value || "").trim();
  const here = walkState && walkState.lastPos;
  if (!destStr) return toast("终点是空的，先在「终点」里选一个校内地名", "error");
  if (!here) return toast("还没拿到可用的定位点，等一下再点", "info");

  const dest = await resolvePoint(destStr);
  if (!dest) return toast(`终点「${destStr}」识别不了，先从右侧点位里点一个`, "error");

  stopWalk(true);
  clearRoute();
  walkRoute(here, [dest.lng, dest.lat], { originLabel: "我的位置", destLabel: destStr });
}

/* ---------- 导航入口 ---------- */
async function startNav() {
  if (!walking) {
    return toast("地图或路线服务未就绪。请刷新页面；若仍不行，"
      + "多半是高德 JS Key 的「安全密钥」没配好。", "error");
  }

  const originEl = document.getElementById("origin");
  /* 「我的位置」不是一个点位，是上一轮起点留空时**程序写回框里**的值（也可能是
     用户手打）。它必须按「留空」重新走一次定位，否则第二次点「开始导航」会被
     resolvePoint 当成校外地名，报「起点识别不了」—— 而「换个终点再走一次」
     恰恰是最高频的操作。 */
  const originRaw = (originEl && originEl.value || "").trim();
  const originStr = /^(我的位置|当前位置|我)$/.test(originRaw) ? "" : originRaw;
  const destStr = document.getElementById("dest").value.trim();
  if (!destStr) return toast("请填写终点（教学楼、宿舍、食堂等校内点位都行）", "error");

  const dest = await resolvePoint(destStr);
  if (!dest) {
    return toast(`终点「${destStr}」不是校园里的点位。`
      + "请从右侧「校内点位」里点一个，或在输入框里从候选列表里挑。", "error");
  }

  let origin = null, originLabel = "";
  let originNote = "";        // 起点是怎么来的（贴到哪 / 估的），拼进路线 toast
  let originWarn = "";        // 起点不是脚下时必须留在卡片上的那句（toast 会消失）
  let originFar = null;       // 指不出楼时：{ name, dist }，起点接进了哪个点位

  if (originStr) {
    originSnapped = false;                 // 起点是用户自己填的：不是吸附来的
    hideOriginFallback();                  // 人自己填了起点，上一轮的「定位不可用」提示该收了
    origin = await resolvePoint(originStr);
    if (!origin) {
      return toast(`起点「${originStr}」识别不了。请从右侧「校内点位」里选一个，`
        + "或清空起点的输入框，就会改用「我的位置」。", "error");
    }
    originLabel = originStr;
  } else {
    // 起点留空：先试「我的位置」，拿不到才给一个显式的回落入口。
    //
    // 定位有三层不可控（安全上下文 / 系统权限 / 网络推算精度），
    // 任何一层出问题都拿不到可用点，所以必须留一条退路。
    // 不管走哪条，**结果都写回输入框**并说明用的哪个，绝不静悄悄替换。

    // 旧路线若还在跟踪，先停掉它那条 watch 再取点 // 两个 watchPosition 同时挂着时，部分内核（微信 / QQ 内置浏览器）只喂
    //   第一个订阅：第二次点「开始导航」会白等到 7 秒超时，然后**悄悄回落到
    //   图书馆** —— 起点被同步换掉，而输入里只换了终点。
    //   旧路线随后就要被新路线替换，先停不影响任何东西。
    if (walkState) stopWalk(true);

    /* 人在地图上点过位置 → 那就是他明说的「我在这儿」。
       比再等一次定位更快，也比飘着的 GPS 更可信（点选本来就是定位不准时的
       补救手段，若还拿去问 GPS，这个功能等于没用）。
       手动点只管本次页面；点「定位到我」会把它清掉（见 locateMe）。 */
    const mf = manualFixUsable();
    const me = mf ? { ok: true, pos: mf.pos, manual: true, acc: 0 } : await locateOnce();
    if (me.ok) {
      /* 人在校外：**不画路线、也不把人吸进校内的某个点位**。
         校外的坐标接不进校内路网，硬接一个起点等于替他搬家 ——
         正确的下一步是让他点一下自己站的地方，再按那个点算路。 */
      if (me.outside && !mf) {
        clearRoute();            // 旧线不能留着，否则屏幕上还画着一条「从校内出发」的路
        syncWherePick({ weak: true, far: true, at: me.pos });
        setWalkState("你不在校内，先点一下你在哪", "warn");
        toast("你不在校内。先在图上点一下你在哪，我再按那条路带你走。", "info");
        return;
      }
      origin = me.pos;
      originLabel = mf
        ? (mf.name ? `你点的位置（${mf.name}附近）` : "你点的位置")
        : "我的位置";
      originSnapped = !!me.snapped;
      if (originEl) originEl.value = "我的位置";
      hideOriginFallback();          // 这次真拿到了，别留着上次的提示
      // 起点怎么来的，**必须说清**，而且**要跟路线一起说**。
      //   单独弹一条 toast 会被紧接着的「校内步行约 N 米」顶掉，
      //   所以拼进路线那条，一次说全：多远 + 起点是不是估的。
      if (mf) {
        originNote = "起点按你在图上点的位置算";
      } else if (!me.sure && me.snapName) {
        /* 指不出人在哪栋楼，起点只能接进最近的「X」：抬头不能写「我的位置」——
           那会让人以为路线从他脚下开始，实际还得先走几百米到那个点位。
           没接进任何点位时不改抬头：路线就是从真实位置起算的，说「估的」反而是假话。 */
        originFar = { name: me.snapName, dist: Math.round(me.snapDist || 0) };
        originLabel = `「${me.snapName}」附近`;
        originNote = `起点是按「${me.snapName}」估的`
          + (originFar.dist ? `（离你约 ${originFar.dist} 米）` : "");
        originWarn = originNote;
      } else if (me.snapName) {
        originNote = `起点已贴到「${me.snapName}」`;
      } else if (me.source === "guess") {
        /* 没接进任何点位：起点就是实测的那个点，路线从它起算，
           只是贴不到楼名。不要造成位置被挪过的印象。 */
        originNote = "定位没贴到楼，起点按你所在位置算";
      }
    } else {
      // 定位失败**不自动改用图书馆**。
      //   留空的语义就是「从我的位置出发」；悄悄换起点会造成定位成功的假象。
      //   这里如实说定位没拿到，并给一个**显式**的「改用图书馆出发」按钮。
      showOriginFallback(me.reason);
      return toast(`没能定位（${me.reason || "浏览器没给位置"}）。`
        + "允许定位后可以再点一次；也可以点输入框下方的「改用图书馆出发」。", "info");
    }
  }

  clearRoute();
  walkRoute(origin, dest, {
    originLabel, destLabel: destStr, originNote, originWarn, originFar,
  });
}

let campusPolylines = [];    // 校内自绘路线（实线主路 + 两端虚线接入段）

/**
 * 让实线从起点「长」到终点（700ms）。
 *
 * 为什么值得做：整条线一下子出现时，看不出哪头是起点、往哪边走 ——
 * 而「先画哪一段」本身就是方向信息，等于把箭头没说完的话说了一遍。
 *
 * 为什么是逐帧 setPath 而不是 CSS：高德折线没有 stroke-dashoffset 可调，
 * 它只认一组坐标；校内路网的节点数是几十个，逐帧换 path 的代价可以接受。
 * 减少动效偏好下不画，直接给整条（线的信息一点不少）。
 */
const ROUTE_DRAW_MS = 700;
function growRoute(poly, pts) {
  if (!poly || !pts || pts.length < 3) return;
  if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

  /* 按**长度**推进，不按点数：一条 11 个节点的路线里，两段长路的长度能差十倍，
     按点数切会在长边上一次跳掉半条街。先累计每段长度，再在段内插值取端点。 */
  const seg = [];
  let total = 0;
  for (let i = 1; i < pts.length; i++) {
    seg.push(Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]));
    total += seg[seg.length - 1];
  }
  if (!total) return;

  const cut = (k) => {
    const want = total * k;
    let acc = 0;
    const out = [pts[0]];
    for (let i = 0; i < seg.length; i++) {
      if (acc + seg[i] <= want) { out.push(pts[i + 1]); acc += seg[i]; continue; }
      const t = (want - acc) / seg[i];
      if (t > 0.01) {
        out.push([pts[i][0] + (pts[i + 1][0] - pts[i][0]) * t,
                  pts[i][1] + (pts[i + 1][1] - pts[i][1]) * t]);
      }
      break;
    }
    return out;
  };

  const t0 = performance.now();
  /* 先露最短的一段：整条先画出来再缩回去，会闪一下 */
  try { poly.setPath(cut(0.02)); } catch (_) { return; }
  const step = (t) => {
    const k = Math.min(1, (t - t0) / ROUTE_DRAW_MS);
    /* 路线可能已经被「清除」掉：setPath 会抛，抛了就停手，别再排队 */
    try { poly.setPath(k < 1 ? cut(k) : pts); } catch (_) { return; }
    if (k < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

/** 清掉所有校内自绘线 */
function clearCampusPolylines() {
  campusPolylines.forEach(p => { try { map.remove(p); } catch (_) {} });
  campusPolylines = [];
}

/**
 * 把 planCampusRoute 的结果画到地图上并渲染文字指引。
 * 与高德 walking.clear() 对应，clearRoute 里也会清掉这条线。
 *
 * 画法跟高德一致：起终点到路网的「接入段」用灰色虚线，
 * 路网上的主路线用蓝色实线（带方向箭头）。
 */
function drawCampusRoute(route, labels) {
  if (!AMapLib || !map) return;
  routeDrawn = true;
  lastCampusRoute = route;       // 记下来：「定位到我」要顺着它指方向

  const pts = route.points;                 // [起点, 节点..., 节点, 终点]
  const solid = pts.length > 2 ? pts.slice(1, -1) : pts;
  const legIn  = pts.length > 2 ? [pts[0], pts[1]] : null;
  const legOut = pts.length > 2 ? [pts[pts.length - 2], pts[pts.length - 1]] : null;

  const dashedOpts = {
    strokeColor: "#8a97a8", strokeWeight: 5, strokeOpacity: 0.95,
    strokeStyle: "dashed", strokeDasharray: [8, 6], lineJoin: "round",
  };

  if (legIn)  campusPolylines.push(new AMapLib.Polyline({ path: legIn,  ...dashedOpts }));
  const solidLine = new AMapLib.Polyline({
    path: solid,
    strokeColor: "#0a7cff", strokeWeight: 6, strokeOpacity: 0.9,
    lineJoin: "round", showDir: true,      // 箭头，跟高德路线一个观感
  });
  campusPolylines.push(solidLine);
  if (legOut) campusPolylines.push(new AMapLib.Polyline({ path: legOut, ...dashedOpts }));
  map.add(campusPolylines);
  try { map.setFitView(campusPolylines, false, [70, 70, 70, 70]); } catch (_) { /* 忽略 */ }
  /* 先定视野，再让主路长出来：反过来的话镜头会跟着短线走，画完还要再跳一次。 */
  growRoute(solidLine, solid);

  const mins = Math.max(1, Math.round(route.meters / 80));   // 校内步行 ~80m/min
  renderCampusSteps(route, labels);
  toast(`校内步行约 ${route.meters} 米，约 ${mins} 分钟（校内路线）`
    + `${labels.originNote ? `；${labels.originNote}` : ""}`, "ok");

  // 路线画完就进入实时行走（用户要的「像正常导航」）。
  //   定位不可用时 startWalk 会自己说明原因并返回 false，路线照样留着。
  startWalk(route.points, labels);
}

/**
 * 校内路线的文字指引：按「地标 -> 地标」分段列出，比高德的转向指令更贴合校园。
 * 复用高德路线那套样式类（route-head / route-list），视觉上保持一致。
 *
 * route.nodeNames 是**途中经过的地标**（由 campus-graph.js 按「路线离地标多近」
 * 算出来的）。起点/终点本身就是地标时，首尾两行会自动省略，避免出现
 * 「从 正德楼 到达 正德楼」这种废话。
 */
function renderCampusSteps(route, labels, opts) {
  const box = document.getElementById("route-steps");
  if (!box) return;

  const from = labels.originLabel || "起点";
  const to = labels.destLabel || "终点";
  const mins = Math.max(1, Math.round(route.meters / 80));

  const head = `<div class="route-head">`
    + `<b>${escapeHtml(from)}</b> → <b>${escapeHtml(to)}</b>`
    + `<span class="route-meta">全程 ${route.meters} 米 · 约 ${mins} 分钟（校内路线）</span></div>`;

  const names = route.nodeNames || [];
  const legs = route.legs || [];
  const rows = [];
  let i = 1;

  if (!names.length) {
    // 全程没有经过任何地标（例如就走在同一条路上）：别硬编，如实说一句
    rows.push(`<li><i>${i++}</i><span>沿校内步道，从 ${escapeHtml(from)} 直达`
      + `<strong>${escapeHtml(to)}</strong><em>${route.meters} 米</em></span></li>`);
  } else {
    if (names[0] !== from) {
      rows.push(`<li><i>${i++}</i><span>从 ${escapeHtml(from)} 出发，前往`
        + `<strong>${escapeHtml(names[0])}</strong></span></li>`);
    }
    legs.forEach(l => {
      rows.push(`<li><i>${i++}</i><span>沿校内步道，经 ${escapeHtml(l.from)} 到`
        + `<strong>${escapeHtml(l.to)}</strong><em>${l.meters} 米</em></span></li>`);
    });
    const last = names[names.length - 1];
    if (last !== to) {
      rows.push(`<li><i>${i++}</i><span>从 ${escapeHtml(last)} 到达`
        + `<strong>${escapeHtml(to)}</strong></span></li>`);
    }
  }

  // 天气晚到时也要能补这一行（和 renderSteps 一样记下最后一次路线）
  lastRoute = null;
  lastRouteKind = "campus";
  lastRouteLabels = labels;
  box.innerHTML = head + routeOriginNoteHtml(labels) + routeWeatherHtml()
    + `<ol class="route-list">${rows.join("")}</ol>`
    + `<p style="margin:8px 0 0;font-size:12.5px;color:var(--ink-soft);">`
    + `已按校园内部步道规划，不会绕出校门；虚线是到楼门口的最后一段，具体走向看地图上的蓝线。</p>`;
  if (!opts || !opts.silent) box.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

/**
 * 路网调试：控制台执行 localStorage.setItem('campus_graph_debug','1')
 * 后刷新，把全部节点（绿点）和边（灰线）画出来，带名字的节点额外标名字
 * （现在只有地标最近的那个节点有名字，所以标签不会糊成一片）。
 */
function maybeDrawGraphDebug() {
  if (localStorage.getItem("campus_graph_debug") !== "1" || !AMapLib) return;
  const nodes = Object.entries(CAMPUS_GRAPH.nodes).map(([id, p]) =>
    new AMapLib.CircleMarker({
      center: [p.lng, p.lat], radius: 3,
      strokeColor: "#0a7", fillColor: "#0c8", fillOpacity: 1,
    }));
  const nodeLabels = Object.values(CAMPUS_GRAPH.nodes).filter(p => p.name).map(p =>
    new AMapLib.Marker({
      position: [p.lng, p.lat],
      content: `<span style="font-size:11px;color:#066;background:#fff8;padding:0 2px;">${p.name}</span>`,
    }));
  const edges = CAMPUS_GRAPH.edges.map(e =>
    new AMapLib.Polyline({
      path: edgePoints(e), strokeColor: "#999", strokeWeight: 2, strokeStyle: "dashed",
    }));
  map.add([...nodes, ...nodeLabels, ...edges]);
  console.info("[campus-graph] 调试图层已画。核对完执行 localStorage.removeItem('campus_graph_debug') 关闭。");
}

function clearRoute() {
  stopWalk(true);              // 路线没了就不再跟踪（静默：清路线不该弹提示）
  if (walking && routeDrawn) walking.clear();
  clearCampusPolylines();
  routeDrawn = false;
  lastCampusRoute = null;
  const box = document.getElementById("route-steps");
  if (box) box.innerHTML = "";
}

/* ---------- 天气提示 ----------

 取数分两级，**任何一级成功就能显示真实天气**：

   ① 后端 `/map/weather`：后端配了高德 Web 服务 Key 时数据最全，
      还能让 GLM 顺便写一句口语化出行建议。
   ② 浏览器直连 Open-Meteo：免费、免 Key、支持跨域。后端拿不到实况时走它。

 出现过：天气检测不到」，根因是 backend/.env 里的 AMAP_WEB_KEY
    默认是空的（config.py 里还是个 TODO），于是后端只能返回占位文案
    「暂时拿不到实时天气…」。加上第 ② 级兜底后，**不配任何 Key 也能出天气**。
*/
/** 逐日预报的小卡片：日期/温度都来自接口，不拿「明天」硬凑没有的那几天。 */
function renderWxDays(list, box) {
  if (!box || !Array.isArray(list)) return;
  box.innerHTML = list.map((d, i) => {
    const v = (typeof weatherVisual === "function" && typeof icon === "function")
      ? weatherVisual(String(d.dayweather || d.nightweather || "")) : null;
    const ico = v && v.name
      ? `<span class="wx-ico" style="color:${v.color}">${icon(v.name, 20)}</span>` : "";
    let label = "今天";
    if (i > 0) {
      const dt = new Date(String(d.date || "").slice(0, 10) + "T00:00:00");
      label = isNaN(dt.getTime()) ? `第 ${i + 1} 天`
        : "周" + "日一二三四五六"[dt.getDay()];
    }
    const hi = Number(d.daytemp), lo = Number(d.nighttemp);
    const span = Number.isFinite(hi) && Number.isFinite(lo)
      ? `${hi}° <span class="muted">${lo}°</span>` : "--";
    return `<div class="wx-day"><b>${label}</b><div class="wx-day-v">${ico}<span>${span}</span></div></div>`;
  }).join("");
}

async function loadWeather() {
  const card = document.getElementById("weather-tip");
  const el = document.getElementById("weather-text");
  if (!card || !el) return;
  const unavailable = (msg) => {
    card.classList.add("is-empty");
    el.textContent = msg || "暂时拿不到实时天气，出门前记得看一眼窗外，按需增减衣物。";
  };
  try {
    // 取数交给 weather.js（首页「今天怎么过」用的是同一份）
    const got = await loadWeatherLive(CONFIG.CITY_ADCODE);
    const live = got.live || {};
    // 0℃ 是合法温度：weather.js 的 wxHasTemp 专门处理过
    //   这件事（weather.js 的注释写着"不能写 !live.temperature"）；
    //   否则 0 度时整条天气被当成"没取到"，小Y 还会念出「null 度」。
    const hasTemp = typeof wxHasTemp === "function"
      ? wxHasTemp(live)
      : !(live.temperature === null || live.temperature === undefined || live.temperature === "");
    if (!hasTemp) { unavailable(got.tip); return; }
    card.classList.remove("is-empty");

    const fc = Array.isArray(live.forecast) ? live.forecast : [];
    const today = fc[0] || {};
    const hi = Number(today.daytemp), lo = Number(today.nighttemp);
    const tempEl = document.getElementById("wx-temp");
    const placeEl = document.getElementById("wx-place");
    if (tempEl) tempEl.textContent = `${live.temperature}°C`;
    if (placeEl) {
      const wd = "日一二三四五六"[new Date().getDay()];
      const range = Number.isFinite(hi) && Number.isFinite(lo) ? `  ${lo}~${hi}°` : "";
      placeEl.textContent = `${live.city || ""} · 周${wd}${range}`;
    }
    el.textContent = got.tip || "";

    WX_NOW = live;
    /* 路线可能比天气先算完：补画一次（不滚动，别把用户正在看的列表拽走） */
    if (lastRouteKind === "amap" && lastRoute) {
      renderSteps(lastRoute, lastRouteLabels, { silent: true });
    } else if (lastRouteKind === "campus" && lastCampusRoute) {
      renderCampusSteps(lastCampusRoute, lastRouteLabels, { silent: true });
    }
    /* 图标跟首页同一套口径：weatherVisual(实况文案) 决定图标与颜色 */
    const ico = document.getElementById("weather-ico");
    if (ico && typeof weatherVisual === "function" && typeof icon === "function") {
      const v = weatherVisual(live.weather);
      if (v) {
        ico.innerHTML = icon(v.name, 34);
        ico.style.color = v.color;
        ico.dataset.icon = v.name;   // 供其余逻辑识别，避免再被 hydrateIcons 覆盖
      }
    }

    // 只摆三天：更多天数需要展开一层，会把地图往下挤。
    renderWxDays(fc.slice(0, 3), document.getElementById("wx-days"));
  } catch (_) {
    unavailable();
  }
}

/* ----- Open-Meteo 兜底（免费、免 Key）----- */

;

/* ---------- 点位快捷列表 ---------- */
/**
 * 渲染「常用点位」快捷按钮，**按类型分组**显示。
 * 45 个点平铺成一长条失去可读性，所以按类型分块，每块前面加个小标题。
 */
function renderPOIs() {
  const box = document.getElementById("poi-list");
  if (!box) return;

  // 按 PLACE_TYPES 的顺序分组，只输出有数据的类型
  const html = Object.keys(PLACE_TYPES).map(type => {
    const conf = PLACE_TYPES[type];
    const items = POIS.filter(p => p.type === type);
    if (!items.length) return "";
    // 点位名不能拼进 onclick：现在 campus.js 里没有引号，
    //   但这是"数据一改就中招"的写法，而且 name 连 HTML 都没转义。
    //   所以用 data-poi + 事件委托（与 wherePick 同一写法）。
    const chips = items.map(p =>
      `<span class="poi" style="border-left:3px solid ${conf.color}" `
      + `role="button" tabindex="0" data-poi="${escapeHtml(p.name)}">`
      + `${escapeHtml(p.name)}</span>`).join("");
    return `<div class="poi-group">`
      + `<div class="poi-group-head"><span class="dot" style="background:${conf.color}"></span>`
      + `${conf.label}<b>${items.length}</b></div>`
      + `<div class="poi-chips">${chips}</div></div>`;
  }).join("");

  box.innerHTML = html;
}

/* 点位芯片：点击 / 回车都走同一个入口（不用内联 onclick，见上面的说明）
*/
(function bindPoiChips() {
  const box = document.getElementById("poi-list");
  if (!box) return;
  const fire = (el) => {
    const name = el && el.getAttribute && el.getAttribute("data-poi");
    if (name) pickPOI(name);
  };
  box.addEventListener("click", (ev) => {
    const el = /** @type {HTMLElement} */ (ev.target).closest("[data-poi]");
    if (el) fire(el);
  });
  box.addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter" && ev.key !== " ") return;
    const el = /** @type {HTMLElement} */ (ev.target).closest("[data-poi]");
    if (!el) return;
    ev.preventDefault();
    fire(el);
  });
})();

/* ---------- 启动 ---------- */
renderTopbar("map");

// 把 data-icon 占位换成内联 SVG（不依赖 emoji 字体）
hydrateIcons();
renderPOIs();
bindFieldFocus();
loadWeather();
initMap();
