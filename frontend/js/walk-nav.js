/* ==================================================================
   实时行走导航的**纯几何零件**（不含任何 DOM / 地图对象）
   ------------------------------------------------------------------
   ## 它解决什么

   导航页要能像高德那样：蓝点跟着人走、走过的路线变灰、随时看得出
   自己走在全程的第几米。这件事拆开就是四个纯数学问题：

     ① 坐标到底该不该转换（WGS-84 -> GCJ-02）
     ② 人在路线上的哪一点（折线吸附）
     ③ 已经走了多少米、还剩多少米（沿路线累计，不是直线距离）
     ④ 在哪里把路线切成「已走 / 未走」两段（给渲染层画灰线蓝线）
     ⑤ 箭头该朝哪个方向（行进方位角 + 最短路径转向）

   这五件事全部写在这里，**不碰 DOM、不碰 AMap**，所以
   `tools/test_walk_nav.mjs` 能在 Node 里直接跑真值断言。
   nav.js 只负责把结果画出来 —— 几何算错了测试会红，画错了截图会露。

   ## ① 为什么坐标转换必须**有条件**

   这是「定位不准」的主因，不能想当然：

     · 浏览器 `navigator.geolocation` 按规范返回 **WGS-84**；
     · 高德底图与 campus.js 里所有点位、campus-graph.js 的整张路网
       都是 **GCJ-02**（火星坐标）；
     · 在福州，两者差 **约 500 米**（经度 +0.0025° 上下）。

   所以拿 GPS 原始坐标直接画点，蓝点会稳稳落在校园外几百米。

   *但无条件转换同样是错的**：微信 / QQ / UC 这些国内内置浏览器
   本来就返回 GCJ-02，再转一次会朝同方向再偏 500 米 ——
   README 里记着这种情况：「转也错、不转也错」。

   解法（`walkPickCoord`）：**两个候选都算出来，谁离当前路线近就用谁。**
   人正在走的这条路线是标定过的真实坐标，它天然就是一把尺子 ——
   不依赖 UA 判断（UA 会变、会伪装），只用几何事实说话。
   首次判定足够有把握（一个 < 60 米、另一个 > 200 米）就**锁定**，
   避免几帧之间来回横跳（那会让蓝点在两个位置之间闪）。

   ## ② 吸附

   用等距圆柱近似（按 cos(lat) 缩放经度）把经纬度当平面算点到线段的
   投影，1 公里内误差可忽略（< 1 cm）。返回的 `walked` 是**沿折线累计**
   的里程，不是到起点的直线距离 —— 路线绕个弯，两者能差出几百米。

   ## ③ 进度必须单调

   本文件只算「这一帧走了多少」，**不做单调保证** ——
   单调（`walked` 只增不减）是导航层的状态职责，见 nav.js 的
   `walkKeepForward()`。放在这里会变成有状态的函数，不好测。

   ## ④ 切分

   `walkSplit` 在「已走里程」处插入一个精确的切割点，
   前段给灰线、后段给蓝线，交界处不会断开、也不会重叠。

   ## ⑤ 箭头方向

   地图上代表「我」的那个箭头必须**指向正在走的方向**，否则它只是个
   会移动的图标，看着像贴在图上而不是「我在走」。

   方向取值的优先级（`walkPickHeading`）：

     ① `coords.heading` —— 设备朝向。有就用（导航 App 都是这个行为：
        人停下转手机，箭头跟着转）。但**桌面浏览器基本拿不到**，
        而且无效时常见填充值是 0 / -1 / null，所以只认 `> 0`。
     ② 相邻两个定位点的方位角 —— 桌面与手机都能用，是最可靠的一路。
     ③ 都没有 —— 返回 `null`，**保持上一帧的方向不动**。
        这一条很重要：GPS 原地抖动时若每帧都重算，箭头会疯狂打转。

   两个刻意的设计：

   · **移动不足 5 米不更新方向**（`WALK_HEADING_MIN_M`）。走路 1 秒
     才 1.3 米，这点位移配上 5~15 米的 GPS 抖动，方位角完全不可信。
   · **转向走最短路径**（`walkTurnTo`）。350° → 10° 直接算差值会
     逆时针扫 340°，箭头要绕一大圈；归一化到 ±180° 后只转 +20°。
     CSS `transition: transform` 配合它，转弯才是「拐过去」而不是「甩一圈」。

   ## ⑥ 定位质量

   前面五条解决「坐标系错」和「飘到校外」，还剩下三件事：

     · `walkMedianFix` —— 连采几帧取**中位数**，不要拿单帧当真。
     · `walkSmooth` —— 物理上不可能的位移（站着不动却跳 200 米）丢掉。
     · `walkFixKind` —— 告诉用户这帧是卫星还是网络，不要让人猜为什么飘。

   另外两个纯函数给"没有路线"和"语义佐证"用：
     · `walkPickCoordByPlaces` —— 无路线时按**离最近点位**裁决坐标系（比 bbox 稳）。
     · `walkJudgeByAddress` —— 高德逆地理的结果只作**佐证**，不推翻几何判定。
   ==================================================================
*/

/** 地球半径（米）。与 campus-graph.js 的 EARTH_R 同值，别各写各的。 */
const WALK_EARTH_R = 6371000;

/** 剩余 ≤ 15 米就算「已到达」（GPS 本身就有 5~15 米抖动）。 */
const WALK_ARRIVE_M = 15;

/** 离路线 > 30 米算「偏离」。比人行道宽度大得多，不会因为走在路边误报。 */
const WALK_OFF_M = 30;

/** 精度（accuracy）差于 200 米的定位点直接丢弃 —— 那基本是基站/IP 反查。 */
const WALK_FIX_BAD_M = 200;

/** 精度好于这个值才有资格「锁定」坐标系的判定结果。 */
const WALK_LOCK_GOOD_M = 60;

/** 校内步行速度按 80 米/分钟折算（与 nav.js 路线时间的口径一致）。 */
const WALK_SPEED_MPM = 80;

/**
 * 两点间距离（米），球面 haversine。
 * @param {[number, number]} a [lng, lat]
 * @param {[number, number]} b [lng, lat]
 * @returns {number}
 */
function walkMeters(a, b) {
  const rad = Math.PI / 180;
  const dLat = (b[1] - a[1]) * rad;
  const dLng = (b[0] - a[0]) * rad;
  const h = Math.sin(dLat / 2) ** 2
    + Math.cos(a[1] * rad) * Math.cos(b[1] * rad) * Math.sin(dLng / 2) ** 2;
  return 2 * WALK_EARTH_R * Math.asin(Math.min(1, Math.sqrt(h)));
}

/* ---------- 方向（箭头朝向） ---------- */

/**
 * 移动不足这个距离就不更新箭头方向。
 *
 * 走路 1 秒才 1.3 米，而 GPS 精度常有 5~15 米 —— 两个相邻定位点之间
 * 那点位移里，抖动比真实位移还大，算出来的方位角会把箭头转得乱跳。
 * 5 米是「至少走出一个可信位移」的下限。
 */
const WALK_HEADING_MIN_M = 5;

/**
 * 从 a 指向 b 的方位角（度）。
 *
 * 口径与导航软件一致：**0 = 正北，90 = 正东，顺时针增加**，
 * 返回 0..360（不含 360）。用大圆方位角，校内几百米尺度与平面算一致。
 *
 * @param {[number, number]} a [lng, lat]
 * @param {[number, number]} b [lng, lat]
 * @returns {number}
 */
function walkBearing(a, b) {
  const rad = WALK_PI / 180;
  const dLng = (b[0] - a[0]) * rad;
  const y = Math.sin(dLng) * Math.cos(b[1] * rad);
  const x = Math.cos(a[1] * rad) * Math.sin(b[1] * rad)
    - Math.sin(a[1] * rad) * Math.cos(b[1] * rad) * Math.cos(dLng);
  const deg = Math.atan2(y, x) / rad;
  return (deg + 360) % 360;
}

/**
 * 把目标角度归一到「从 prev 出发转最近的那一边」。
 *
 * 350° → 10° 的真实转向是 +20°，但直接相减会得到 -340°，
 * 拿去做 CSS 过渡箭头会逆时针甩一大圈。这里把差值折进 ±180°，
 * 返回的是**累积角度**（可以超过 360 或为负），直接喂给 `rotate()`。
 *
 * @param {number} prev 当前累积角度
 * @param {number} next 目标角度（0..360）
 * @returns {number}
 */
function walkTurnTo(prev, next) {
  if (!Number.isFinite(next)) return prev;
  if (!Number.isFinite(prev)) return next;
  const d = ((next - prev) % 360 + 540) % 360 - 180;   // (-180, 180]
  return prev + d;
}

/**
 * 路线第 seg 段的走向（箭头「还没开始走」时的初始朝向）。
 *
 * 刚点「开始导航」、只拿到一个定位点时无处可算行进方向，
 * 让箭头顺着路线往前指，比随便指一个方向更像导航。
 *
 * @param {Array<[number, number]>} pts
 * @param {number} seg 段下标（越界自动夹到范围内）
 * @returns {number|null}
 */
function walkTangent(pts, seg) {
  if (!Array.isArray(pts) || pts.length < 2) return null;
  const i = Math.max(0, Math.min(pts.length - 2, Math.round(Number(seg) || 0)));
  return walkBearing(pts[i], pts[i + 1]);
}

/**
 * 这一帧箭头该朝哪。
 *
 * @param {number|null|undefined} deviceHeading `coords.heading`
 * @param {[number, number]|null} prevPos 上一个采用过的定位点
 * @param {[number, number]} curPos 这一帧的定位点
 * @param {{minM?:number}} [opt]
 * @returns {{heading:number|null, src:"device"|"move"|null}}
 *          heading 为 null = 没有可靠新方向，调用方应保持上一帧角度
 */
function walkPickHeading(deviceHeading, prevPos, curPos, opt) {
  // ① 设备朝向。只认 (0, 360]：无效值常见填充是 0 / -1 / null / NaN
  if (Number.isFinite(deviceHeading) && deviceHeading > 0 && deviceHeading <= 360) {
    return { heading: deviceHeading, src: "device" };
  }
  // ② 相邻两点的方位角，但位移必须够大
  if (prevPos && curPos) {
    const minM = (opt && Number.isFinite(opt.minM)) ? opt.minM : WALK_HEADING_MIN_M;
    if (walkMeters(prevPos, curPos) >= minM) {
      return { heading: walkBearing(prevPos, curPos), src: "move" };
    }
  }
  return { heading: null, src: null };
}

/* ---------- WGS-84 <-> GCJ-02 ----------
   标准实现（公开算法，与高德/腾讯各家 SDK 里的那份一致）。
   不用第三方库：只有 4 个函数、20 行，抄进来比引一个 CDN 更可控。 */

const WALK_PI = Math.PI;
const WALK_A = 6378245.0;                 // 克拉索夫斯基椭球长半轴
const WALK_EE = 0.00669342162296594323;   // 第一偏心率平方

/** 粗略判断是否在中国境外（境外不做偏移，算法本身只对国内有效）。 */
function walkOutOfChina(lng, lat) {
  return !(lng > 73.66 && lng < 135.05 && lat > 3.86 && lat < 53.55);
}

function walkTLat(x, y) {
  let r = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y
    + 0.2 * Math.sqrt(Math.abs(x));
  r += (20.0 * Math.sin(6.0 * x * WALK_PI) + 20.0 * Math.sin(2.0 * x * WALK_PI)) * 2.0 / 3.0;
  r += (20.0 * Math.sin(y * WALK_PI) + 40.0 * Math.sin(y / 3.0 * WALK_PI)) * 2.0 / 3.0;
  r += (160.0 * Math.sin(y / 12.0 * WALK_PI) + 320 * Math.sin(y * WALK_PI / 30.0)) * 2.0 / 3.0;
  return r;
}

function walkTLng(x, y) {
  let r = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y
    + 0.1 * Math.sqrt(Math.abs(x));
  r += (20.0 * Math.sin(6.0 * x * WALK_PI) + 20.0 * Math.sin(2.0 * x * WALK_PI)) * 2.0 / 3.0;
  r += (20.0 * Math.sin(x * WALK_PI) + 40.0 * Math.sin(x / 3.0 * WALK_PI)) * 2.0 / 3.0;
  r += (150.0 * Math.sin(x / 12.0 * WALK_PI) + 300.0 * Math.sin(x / 30.0 * WALK_PI)) * 2.0 / 3.0;
  return r;
}

/**
 * WGS-84（GPS 原始）-> GCJ-02（高德底图）。境外原样返回。
 * @param {number} lng
 * @param {number} lat
 * @returns {[number, number]}
 */
function wgs84ToGcj02(lng, lat) {
  if (walkOutOfChina(lng, lat)) return [lng, lat];
  let dLat = walkTLat(lng - 105.0, lat - 35.0);
  let dLng = walkTLng(lng - 105.0, lat - 35.0);
  const radLat = lat / 180.0 * WALK_PI;
  let magic = Math.sin(radLat);
  magic = 1 - WALK_EE * magic * magic;
  const sqrtMagic = Math.sqrt(magic);
  dLat = (dLat * 180.0) / ((WALK_A * (1 - WALK_EE)) / (magic * sqrtMagic) * WALK_PI);
  dLng = (dLng * 180.0) / (WALK_A / sqrtMagic * Math.cos(radLat) * WALK_PI);
  return [lng + dLng, lat + dLat];
}

/**
 * GCJ-02 -> WGS-84（近似逆）。
 *
 * 用「正算偏移量取反」的对称法，残差 < 1 米 —— 够用了：
 * 这个方向的转换只用于测试造数据（模拟浏览器返回 GCJ-02 的情况），
 * 不参与线上取点。
 * @param {number} lng
 * @param {number} lat
 * @returns {[number, number]}
 */
function gcj02ToWgs84(lng, lat) {
  const g = wgs84ToGcj02(lng, lat);
  return [lng * 2 - g[0], lat * 2 - g[1]];
}

/**
 * 把一个定位点吸附到折线上，返回最近点与沿线的已走里程。
 *
 * @param {Array<[number, number]>} pts 折线（至少 2 个点）
 * @param {[number, number]} pos 定位点 [lng, lat]
 * @returns {{seg:number, t:number, point:[number,number], offM:number,
 *            walked:number, total:number}|null}
 *          offM = 离折线的垂直距离（米）
 *          walked = 从折线起点沿路走到该点的累计里程（米）
 */
function walkSnap(pts, pos) {
  if (!Array.isArray(pts) || pts.length < 2 || !pos) return null;
  let best = null;
  let acc = 0;
  for (let i = 0; i < pts.length - 1; i++) {
    const segLen = walkMeters(pts[i], pts[i + 1]);
    const pr = walkSegProject(pos[0], pos[1], pts[i], pts[i + 1]);
    if (!best || pr.meters < best.offM) {
      best = {
        seg: i, t: pr.t, point: pr.point, offM: pr.meters,
        walked: acc + segLen * pr.t,
      };
    }
    acc += segLen;
  }
  best.total = acc;
  return best;
}

/**
 * 点到线段的最近点（等距圆柱近似：经度按 cos(lat) 缩放成米）。
 *
 * 为什么不用球面公式：只在校内几百米的尺度上用，平面近似误差 < 1 cm，
 * 而球面投影会多出十几个三角函数，一帧调几十次没必要。
 *
 * @param {number} px
 * @param {number} py
 * @param {[number, number]} a
 * @param {[number, number]} b
 * @returns {{t:number, point:[number,number], meters:number}}
 */
function walkSegProject(px, py, a, b) {
  const k = Math.cos(py * WALK_PI / 180);
  const ax = a[0] * k, bx = b[0] * k;
  const dx = bx - ax, dy = b[1] - a[1];
  const len2 = dx * dx + dy * dy;
  let t = 0;
  if (len2 > 0) t = ((px * k - ax) * dx + (py - a[1]) * dy) / len2;
  t = Math.max(0, Math.min(1, t));
  const point = [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];
  return { t, point, meters: walkMeters([px, py], point) };
}

/**
 * 这一帧的进度。
 *
 * @param {Array<[number, number]>} pts
 * @param {[number, number]} pos
 * @param {{arriveM?:number}} [opt]
 * @returns {{walked:number, total:number, remain:number, ratio:number,
 *            offM:number, offRoute:boolean, arrived:boolean,
 *            snapped:[number,number], seg:number}|null}
 */
function walkProgress(pts, pos, opt) {
  const s = walkSnap(pts, pos);
  if (!s) return null;
  const arriveM = (opt && Number.isFinite(opt.arriveM)) ? opt.arriveM : WALK_ARRIVE_M;
  const remain = Math.max(0, s.total - s.walked);
  return {
    walked: s.walked,
    total: s.total,
    remain,
    ratio: s.total > 0 ? Math.min(1, s.walked / s.total) : 0,
    offM: s.offM,
    offRoute: s.offM > WALK_OFF_M,
    arrived: remain <= arriveM,
    snapped: s.point,
    seg: s.seg,
  };
}

/**
 * 在「已走 walked 米」处把折线切成两段，交界点精确插入。
 *
 * 切出来两段首尾相接（`passed` 末点 === `ahead` 首点），
 * 渲染成两条线时不会出现缝隙，也不会重叠一段。
 *
 * @param {Array<[number, number]>} pts
 * @param {number} walked 米
 * @returns {{passed: Array<[number, number]>, ahead: Array<[number, number]>}}
 */
function walkSplit(pts, walked) {
  const path = Array.isArray(pts) ? pts : [];
  if (path.length < 2) return { passed: [], ahead: path.slice() };
  const target = Math.max(0, Number(walked) || 0);

  const passed = [path[0]];
  let acc = 0;
  for (let i = 0; i < path.length - 1; i++) {
    const segLen = walkMeters(path[i], path[i + 1]);
    if (acc + segLen <= target) {          // 这一段整段走完了
      acc += segLen;
      passed.push(path[i + 1]);
      continue;
    }
    // 切割点落在这一段内部
    const t = segLen > 0 ? Math.max(0, Math.min(1, (target - acc) / segLen)) : 0;
    if (t <= 0) {
      // 恰好在这一段的起点：不要往 passed 里塞重复点
      return { passed, ahead: path.slice(i) };
    }
    const cut = [
      path[i][0] + (path[i + 1][0] - path[i][0]) * t,
      path[i][1] + (path[i + 1][1] - path[i][1]) * t,
    ];
    passed.push(cut);
    return { passed, ahead: [cut].concat(path.slice(i + 1)) };
  }
  // 全程都走完了
  return { passed, ahead: [] };
}

/**
 * 坐标自检：GPS 原始值（WGS-84）与转换值（GCJ-02）**哪个是真的**。
 *
 * 判据只有一条 —— 谁更贴近当前路线。路线是标定过的真实坐标，
 * 人就在路线上走，所以「更近的那个」几乎必然是正确坐标系。
 *
 * @param {number} lng
 * @param {number} lat
 * @param {Array<[number, number]>} refPts 参考折线（当前路线）
 * @param {{lock?: "gcj"|"wgs"|null}} [opt]
 *        lock 传上一帧的判定结果：锁定后不再重算，
 *        否则蓝点会在两个位置之间来回闪（每帧都重新裁决）。
 * @returns {{pos:[number,number], converted:boolean,
 *            rawOff:number|null, convOff:number|null, why:string}}
 */
function walkPickCoord(lng, lat, refPts, opt) {
  const raw = [lng, lat];
  const conv = wgs84ToGcj02(lng, lat);
  const lock = (opt && opt.lock) || null;

  if (lock === "gcj") {
    return { pos: conv, converted: true, rawOff: null, convOff: null, why: "locked-gcj" };
  }
  if (lock === "wgs") {
    return { pos: raw, converted: false, rawOff: null, convOff: null, why: "locked-wgs" };
  }

  const ref = (Array.isArray(refPts) && refPts.length >= 2) ? refPts : null;
  if (!ref) {
    // 没有路线可参照（还没点「开始导航」就来定位）：按规范默认转换。
    return { pos: conv, converted: true, rawOff: null, convOff: null, why: "no-ref" };
  }

  const a = walkSnap(ref, raw);
  const b = walkSnap(ref, conv);
  const rawOff = a ? a.offM : Infinity;
  const convOff = b ? b.offM : Infinity;
  if (convOff < rawOff) {
    return { pos: conv, converted: true, rawOff, convOff, why: "gcj-closer" };
  }
  return { pos: raw, converted: false, rawOff, convOff, why: "wgs-closer" };
}

/**
 * 首次判定是否足够有把握，可以锁定坐标系。
 * 条件：赢家 ≤ 60 米，且输家 ≥ 200 米 —— 差距这么大不可能是巧合。
 * @param {{converted:boolean, rawOff:number|null, convOff:number|null}} pick
 * @returns {"gcj"|"wgs"|null}
 */
function walkLockOf(pick) {
  if (!pick || pick.rawOff == null || pick.convOff == null) return null;
  const win = pick.converted ? pick.convOff : pick.rawOff;
  const lose = pick.converted ? pick.rawOff : pick.convOff;
  if (!Number.isFinite(win) || !Number.isFinite(lose)) return null;
  if (win <= WALK_LOCK_GOOD_M && lose >= 200) return pick.converted ? "gcj" : "wgs";
  return null;
}

/**
 * 里程单调化：人不会倒着走，已走里程只许增。
 *
 * 为什么必须有：GPS 抖动会让「吸附点」在路线上前后跳几十厘米，
 * 不单调的话灰线会一缩一伸、百分比数字来回跳，看着像坏了。
 * 允许小幅回退（`back` 米内）是为了过马路绕一下这种真实情况的修正；
 * 超过就说明人真的往回走了，那时应该跟着回退。
 *
 * @param {number} prev 上一帧已走
 * @param {number} next 这一帧算出
 * @param {number} [back] 允许回退的米数
 * @returns {number}
 */
function walkKeepForward(prev, next, back) {
  const allowBack = Number.isFinite(back) ? back : 20;
  if (!Number.isFinite(prev)) return next;
  if (next >= prev) return next;
  return (prev - next) <= allowBack ? prev : next;
}

/**
 * 定位精度是否可用。
 * @param {number} acc accuracy（米）
 * @returns {boolean}
 */
/* 定位点**在校园框外**时，判断这是"人真在校外"还是"网络定位飘了"。

 用户在**学生宿舍**里、连的是个人热点，页面报"校外"。
   查下来宿舍坐标本身没问题（都在校园框内），问题在**定位点**：
   手机用热点时没有 WiFi/基站指纹，浏览器给的是网络定位 —— accuracy 可能只报
   几十上百米（所以 200 米那道门槛拦不住），但**坐标本身已经偏出去几百米**，
   于是两个候选（原始 / 转成高德坐标）全落在框外 → 判成"校外" → 走高德绕校门。

   这里给的解法不是"放宽校内判定"（那会把真在校外的人也骗进来），而是：
   框外 + 离校园**最近的点位**在容错半径内 -> 吸附到那个点位，并把话说明白。
   容错半径跟着精度走：`max(300, acc*1.5)`，上限 1200 米 ——
   再远就是真在校外，不该把人硬拽进校园。

 @param {number[]} pos [lng, lat]（已转成高德坐标系）
 @param {number} acc 定位精度（米），可能是 NaN
 @param {Array} places CAMPUS_PLACES（有名字，用来告诉用户"按哪个点定位"）
 @param {Object} nodes CAMPUS_GRAPH.nodes（路网节点，places 覆盖不到时的兜底）
 @returns {{pos:number[], name:string, dist:number}|null}
*/
function walkSnapToCampus(pos, acc, places, nodes, opt) {
  if (!Array.isArray(pos) || pos.length < 2) return null;
  const o = opt || {};
  // 离路网超过这个距离，就算"定位飘了"——哪怕人还在校园框内。
  // 宿舍偏西 400 米仍在框内（框有 220 米余量），但离路网 400 米，
  //   于是 planCampusRoute 找不到起点，最后走了高德校外路线（2613 米）。
  const farM = Number.isFinite(o.farM) ? o.farM : 250;
  // 容错半径：600 米起步（校门周围的校外商业区也常在这个量级），
  // accuracy 差就跟着放大（网络定位动辄 ±500 米），封顶 2000 米。
  // 为什么不设成"只吸精度差的"：有的网络定位 accuracy 只报 80 米，
  //   坐标却偏出去 400 米 —— 那道精度门槛拦不住，只能按距离兜。
  // `allow` 允许调用方覆盖。
  //   这个上限写死（600 米起、跟着 acc 放大）时，对"点在框外"够用；
  //   但「自动吸附」要的是**反向**的窄口径 —— 精 GPS 时只吸 50 米以内，
  //   传 { allow: 50 } 进来即可，不用再复制一份吸附逻辑。
  const allow = Number.isFinite(o.allow) ? o.allow
    : Math.min(2000, Math.max(600, (Number(acc) || 0) * 1.5));
  /* 候选打分：**距离 + 惩罚**。
     路网节点要加 60 米惩罚 —— 它是路口/路中，不是"某栋楼"。
     「你在西区 F 楼」比「你在校园内的位置」有用得多，所以优先用远 60 米的楼。 */
  let best = null;
  const consider = (pos2, nm, d, extra) => {
    const score = d + (extra || 0);
    if (!best) { best = { pos: pos2, name: nm, dist: d, score }; return; }
    if (score < best.score - 5) { best = { pos: pos2, name: nm, dist: d, score }; return; }
    // 分数几乎一样时（同一栋楼的两个别名，如「外语系 / 外国语与海外教育学院」），
    // 取**短的那个**名字 —— 提示里读起来不别扭。
    if (Math.abs(score - best.score) <= 5 && nm.length < best.name.length) {
      best = { pos: pos2, name: nm, dist: d, score };
    }
  };

  (places || []).forEach((p) => {
    if (!p || !Number.isFinite(p.lng) || !Number.isFinite(p.lat)) return;
    consider([p.lng, p.lat], p.name || "校园点位", walkMeters(pos, [p.lng, p.lat]), 0);
  });
  // 路网节点兜底：有些位置（路口、操场边）离 POI 远，但离路口很近
  Object.values(nodes || {}).forEach((n) => {
    if (!n || !Number.isFinite(n.lng) || !Number.isFinite(n.lat)) return;
    consider([n.lng, n.lat], n.name || "校园内的位置",
      walkMeters(pos, [n.lng, n.lat]), 60);
  });
  if (!best || best.dist > allow) return null;
  // 只有"确实离得远"才吸附：人就在路边（<= farM）时不要动用户的点
  if (!o.outside && best.dist <= farM) return null;
  return { pos: best.pos, name: best.name, dist: best.dist };
}

function walkFixUsable(acc) {
  if (!Number.isFinite(acc)) return true;   // 拿不到 accuracy 就别拦
  return acc <= WALK_FIX_BAD_M;
}

/**
 * 里程的好看写法："85 米" / "1.2 公里"。
 * @param {number} m
 * @returns {string}
 */
function walkFmtM(m) {
  const v = Math.max(0, Math.round(Number(m) || 0));
  return v >= 1000 ? (v / 1000).toFixed(1) + " 公里" : v + " 米";
}

/**
 * 剩余里程折算分钟（校内步行 80 米/分钟，与路线概览同一口径）。
 * @param {number} remainM
 * @returns {number}
 */
function walkMinutes(remainM) {
  return Math.max(1, Math.round((Number(remainM) || 0) / WALK_SPEED_MPM));
}

/* ==================================================================
   ⑥ 定位质量三件套：**采样收敛 / 跳变剔除 / 定位源分级**
   ------------------------------------------------------------------
   ## 为什么还要这一层

   前面那套（坐标裁决 + 吸附）解决的是「坐标系错了」和「飘到校外了」。
   但手机热点、室内、基站切换这些场景还会给另外两类坏点：

     · **单帧不可信**：一次 getCurrentPosition 拿到的，可能正好是网络定位
       最差的那一帧（用户看到的「你离校园 600 米」就是这么来的）。
       → 连采几帧取**中位数**，比任何单帧都稳。
     · **跳变**：人站着不动，定位点在 200 米外的两个小区之间来回蹦，
       灰线一伸一缩、面板数字乱跳，看着像坏了。
       → 用「步行速度上限 + 精度」算一个物理上不可能的距离，超了就**丢这一帧**。

   ## 为什么阈值要跟着 accuracy 走

   固定阈值必然两头不讨好：松了（300 米）拦不住精度 400 米的坏点；
   紧了（50 米）在室内几乎每帧都被丢，箭头直接不动。
   所以全部写成 `acc` 的函数 —— 浏览器自己说「这帧误差 ±X 米」，
   按 X 定容差比本项目猜得准。

   ## 为什么用中位数而不是平均值

   平均值会被离群点拽走：三个点里混进一帧 ±800 米的，均值能偏出两三百米。
   中位数只认"排中间的那个"，离群点最多把自己那一票作废。
*/

/**
 * 定位源分级：给用户一句人话，说明「它为什么可能不准」。
 *
 * 判据不是只看 accuracy 的绝对值 —— 浏览器拿不到卫星时，
 * `altitude` / `altitudeAccuracy` 一律是 **null**（不是 0），这个信号更硬。
 *
 * @param {number} acc
 * @param {Object} [coords] GeolocationCoordinates
 * @returns {"gps"|"mixed"|"network"|"unknown"}
 */
function walkFixKind(acc, coords) {
  const a = Number(acc);
  if (!Number.isFinite(a)) return "unknown";
  const hasGps = !!(coords && (Number.isFinite(coords.altitude)
    || Number.isFinite(coords.altitudeAccuracy)));
  if (a <= 35) return hasGps ? "gps" : "mixed";
  if (a <= 120) return "mixed";
  return "network";
}

/** 面板上那行太窄，用短版（「网络定位（没有 GPS…）」放不下）。 */
function walkFixKindShort(kind) {
  if (kind === "gps") return "卫星";
  if (kind === "mixed") return "混合";
  if (kind === "network") return "网络定位";
  return "";
}

/**
 * 多点采样收敛：把一连串定位帧合成一个「最可能的当前位置」。
 *
 * 三步，每一步都在治一种具体的坏法：
 *   ① **按精度剔劣**：比最好那帧差 2.5 倍以上的全丢 —— 一帧 ±800 米混进来，
 *      中位数也可能被它带偏（点数少的时候）。
 *   ② **取中位数**：经纬度分别取中位，离群点拉不动它。
 *   ③ **离群复检**：离中心超过 2×最好精度（下限 80 米）的再剔一次，剔完重算 ——
 *      网络定位常见的「在两个小区之间横跳」靠这一步压住。
 *
 * @param {Array<{lng:number, lat:number, acc?:number}>} fixes 采样帧
 * @returns {{pos:[number,number], acc:number, n:number, spread:number,
 *            dropped:number, why:string}|null}
 *          acc = 采用点的精度中位数与离散度的**较大者**（离散度本身就是误差）
 *          spread = 各采用点到中心的 p90 距离（米）
 *          n = 真正参与计算的帧数
 */
function walkMedianFix(fixes) {
  const list = (Array.isArray(fixes) ? fixes : []).filter(
    (f) => f && Number.isFinite(f.lng) && Number.isFinite(f.lat));
  if (!list.length) return null;
  if (list.length === 1) {
    const f = list[0];
    return {
      pos: [f.lng, f.lat], acc: Number.isFinite(f.acc) ? f.acc : NaN,
      n: 1, spread: 0, dropped: 0, why: "single",
    };
  }

  const numAcc = (f) => (Number.isFinite(f.acc) ? f.acc : NaN);
  const accs = list.map(numAcc).filter(Number.isFinite);
  const bestAcc = accs.length ? Math.min(...accs) : NaN;

  // ① 按精度剔劣
  let kept = list;
  if (Number.isFinite(bestAcc) && bestAcc > 0) {
    const cut = bestAcc * 2.5;
    const k = list.filter((f) => !Number.isFinite(numAcc(f)) || numAcc(f) <= cut);
    if (k.length) kept = k;
  }

  const med = (arr) => {
    const s = arr.slice().sort((x, y) => x - y);
    const m = s.length >> 1;
    return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
  };

  let cx = med(kept.map((f) => f.lng));
  let cy = med(kept.map((f) => f.lat));

  // ③ 离群复检（2×最好精度，下限 80 米）
  const tol = Math.max(80, (Number.isFinite(bestAcc) ? bestAcc : 60) * 2);
  const near = kept.filter((f) => walkMeters([f.lng, f.lat], [cx, cy]) <= tol);
  const use = near.length ? near : kept;
  if (near.length) {
    cx = med(use.map((f) => f.lng));
    cy = med(use.map((f) => f.lat));
  }

  const dists = use.map((f) => walkMeters([f.lng, f.lat], [cx, cy])).sort((a, b) => a - b);
  const spread = dists.length
    ? dists[Math.min(dists.length - 1, Math.floor(dists.length * 0.9))] : 0;
  const useAcc = use.map(numAcc).filter(Number.isFinite).sort((a, b) => a - b);
  const acc = useAcc.length ? useAcc[Math.floor(useAcc.length / 2)] : NaN;

  return {
    pos: [cx, cy],
    acc: Number.isFinite(acc) ? Math.max(acc, spread) : spread,
    n: use.length,
    spread,
    dropped: list.length - use.length,
    why: "median",
  };
}

/**
 * 单帧平滑 + 跳变剔除。
 *
 * ① **跳变**：位移超过「步行上限 × 经过时间 + 2×精度」就是物理上不可能的，
 *    这一帧直接丢（返回上一帧的位置）。下限 60 米，免得站着不动时
 *    被 1 秒内的小抖动反复判成跳变。
 * ② **平滑**：精度越差，新点权重越小（alpha 从 0.75 降到 0.2）——
 *    ±200 米的时候还去追每一帧，箭头就会满地乱窜。
 *
 * @param {[number,number]|null} prev 上一帧采用的点
 * @param {[number,number]} next 这一帧的候选点
 * @param {number} acc 这一帧精度（米）
 * @param {number} dtMs 距上一帧的毫秒数
 * @param {{vmax?:number, minJump?:number, alpha?:number}} [opt]
 * @returns {{pos:[number,number], jumped:boolean, d:number, alpha:number}}
 */
function walkSmooth(prev, next, acc, dtMs, opt) {
  const o = opt || {};
  if (!Array.isArray(prev) || prev.length < 2) {
    return { pos: next, jumped: false, d: 0, alpha: 1 };
  }
  const a = Number.isFinite(Number(acc)) ? Number(acc) : 0;
  const dt = Number.isFinite(dtMs) && dtMs > 0 ? dtMs : 1000;
  const vmax = Number.isFinite(o.vmax) ? o.vmax : 3.2;      // m/s：比快走快一点
  const minJump = Number.isFinite(o.minJump) ? o.minJump : 60;
  const d = walkMeters(prev, next);
  const jumpM = Math.max(vmax * (dt / 1000) + 2 * a, minJump);
  if (d > jumpM) return { pos: prev.slice(), jumped: true, d, alpha: 0 };

  const alpha = Number.isFinite(o.alpha) ? o.alpha
    : Math.min(0.75, Math.max(0.2, 0.75 - a / 300));
  const pos = [
    prev[0] + (next[0] - prev[0]) * alpha,
    prev[1] + (next[1] - prev[1]) * alpha,
  ];
  return { pos, jumped: false, d, alpha };
}

/**
 * 没有路线可参照时的坐标裁决 —— **用离最近校园点位的距离**，而不是 bbox。
 *
 * bbox 有 220 米余量，两个候选（差约 500 米）可能都落在框内，
 * 那时 bbox 判不出来、只能默认转换。点位没有这个问题：
 * 错误的那一个必然离所有点位都更远。
 *
 * @param {number} lng
 * @param {number} lat
 * @param {Array<{lng:number, lat:number}>} places
 * @returns {{pos:[number,number], converted:boolean, rawD:number, convD:number, why:string}}
 */
function walkPickCoordByPlaces(lng, lat, places) {
  const raw = [lng, lat];
  const conv = wgs84ToGcj02(lng, lat);
  let rawD = Infinity, convD = Infinity;
  (Array.isArray(places) ? places : []).forEach((p) => {
    if (!p || !Number.isFinite(p.lng) || !Number.isFinite(p.lat)) return;
    const q = [p.lng, p.lat];
    const dr = walkMeters(raw, q);
    const dc = walkMeters(conv, q);
    if (dr < rawD) rawD = dr;
    if (dc < convD) convD = dc;
  });
  if (!Number.isFinite(rawD) && !Number.isFinite(convD)) {
    return { pos: conv, converted: true, rawD: NaN, convD: NaN, why: "no-places" };
  }
  if (convD <= rawD) return { pos: conv, converted: true, rawD, convD, why: "conv-nearer" };
  return { pos: raw, converted: false, rawD, convD, why: "raw-nearer" };
}

/* ---------- ⑦ 定位置信：这栋楼到底能不能算数 ---------- */

/* 「贴到某栋楼」的**硬上限**（米）。

   两级必须分开、上限写死：
     - 路线起点：宽（600 米起，跟着 acc 放大）—— 优先接偏也要接进路网；
     - 显示位置：窄（误差圈口径，最多挪 120 米）—— 绝不替用户搬家。
   两级共用一个宽口径时，`meDisplayFix` 拿到的是**已经吸过的点**，
   箭头会落在几百米外的教学楼还照报楼名。
   120 米差不多是校园里最长一栋楼的量级；超过这个数还说「用户在某栋楼」
   就是编。
*/
const WALK_PLACE_MAX_M = 120;

/* 吸附半径 —— **误差圈**口径，不是主观判断的固定值。

 逻辑很朴素：定位自己说「我可能差 ±87 米」，那么只有落在 87 米圈里的楼
 才配叫"用户在这栋楼"。落在 319 米外的楼，连误差圈都够不着，纯属猜。

 @param {number} acc 精度（米）
 @param {{capM?:number}} [opt]
 @returns {number} 半径（米），永远 <= WALK_PLACE_MAX_M
*/
function walkFixRadius(acc, opt) {
  const o = opt || {};
  const capM = Number.isFinite(o.capM) ? o.capM : WALK_PLACE_MAX_M;
  const a = Number(acc);
  // 没给精度（老浏览器 / 某些内置 WebView）：给 45 米，别当它精准也别当它瞎
  if (!Number.isFinite(a) || a <= 0) return Math.min(capM, 45);
  return Math.min(capM, Math.max(35, a * 1.15 + 25));
}

/* 离最近的**校园点位**有多远。

 只看点位，不看路网节点：节点是路口/路中，没有名字，说不清"用户在哪栋楼"。

 @param {[number,number]} pos
 @param {Array<{name?:string,lng:number,lat:number}>} places
 @returns {{pos:[number,number], name:string, dist:number, type:string}|null}
*/
/* 地图上不画的类型：与 campus.js 里 PLACE_TYPES 的 `off: true` 同一份口径。
   单列一份是为了不依赖加载顺序 —— 这份文件先跑也不能把院系名念出去。 */
const WALK_OFF_TYPES = { facility: 1, parking: 1, campus: 1, school: 1 };

/* 只有「地图上真的画得出来」的点位才配被念出名字。

   院系（会计系 / 经济系 / 商学系…）、停车场、校区、附属学校在 PLACE_TYPES
   里都是 off —— 图上没有这个点，用户听到名字也没法在地图上找到它，只会以为
   系统把他放到了别处。会计系离商德楼 12 米，本来是同一栋楼，报「商德楼」就够。

   吸附坐标可以继续用全量（都是真坐标，贴哪栋差别在几十米内）；
   但凡是要开口说的名字，一律过这一层。
*/
function walkSpeakPlaces(places) {
  const list = Array.isArray(places) ? places : [];
  const off = (t) => (typeof PLACE_TYPES !== "undefined"
    ? !!(PLACE_TYPES[t] || {}).off
    : !!WALK_OFF_TYPES[t]);
  return list.filter((p) => p && !off(p.type));
}

function walkNearestPlace(pos, places) {
  if (!Array.isArray(pos) || pos.length < 2) return null;
  let best = null;
  (Array.isArray(places) ? places : []).forEach((p) => {
    if (!p || !Number.isFinite(p.lng) || !Number.isFinite(p.lat)) return;
    const d = walkMeters(pos, [p.lng, p.lat]);
    if (!best || d < best.dist) {
      best = { pos: [p.lng, p.lat], name: p.name || "校园点位", dist: d, type: p.type || "" };
    }
  });
  return best;
}

/**
 * 这次定位**能不能说「你在某栋楼」**，以及位置本身可不可信。
 *
 * 返回值里两个概念要分清，别混：
 *   - `snap` 能不能报楼名（= 最近点位落在误差圈里）。null = 不许报楼名。
 *   - `sure` 位置本身可不可信（离最近点位不超过 180 米）。false = 这次定位废了，
 *             该让用户自己点一下，而不是给用户一个"看着很像"的错位置。
 *
 * 为什么 `sure` 还要单独一个 180 米：有人站在操场上，离所有楼都不近，
 * 但位置是对的。这时候不该弹"定位不准"，只是不该说楼名而已。
 *
 * @param {[number,number]} pos
 * @param {number} acc
 * @param {Array} places
 * @param {Object} [nodes]
 * @param {{capM?:number, sureM?:number}} [opt]
 */
function walkFixPlace(pos, acc, places, nodes, opt) {
  const o = opt || {};
  const radius = walkFixRadius(acc, o);
  // 报楼名、报「离最近的 X 多远」都只用图上有的点位：否则会说出一栋
  //   用户在地图上找不到的楼（院系名），把「定位不准」说得更像系统出错了。
  const say = walkSpeakPlaces(places);
  const near = walkNearestPlace(pos, say);
  const snap = walkSnapToCampus(pos, acc, say, nodes || {},
    { outside: true, allow: radius });
  const sureM = Number.isFinite(o.sureM) ? o.sureM : Math.max(radius + 40, 180);
  const sure = near ? near.dist <= sureM : false;
  // 圈里**还有谁**（歧义检测）：网络定位的误差圈最大 120 米，
  //   宿舍楼和食堂常常同时在圈里（西区宿舍 ↔ 西区餐厅只隔 ~57 米）。
  //   这时候「最近的那个」只是掷硬币 —— 上层要知道这是猜的（guessy），
  //   文案写「大概在…附近」并把「你在哪」摆出来让人一键纠正。
  const inCircle = say
    .filter((p) => p && Number.isFinite(p.lng) && Number.isFinite(p.lat))
    .map((p) => ({ name: p.name, type: p.type || "", dist: walkMeters(pos, [p.lng, p.lat]) }))
    .filter((x) => x.dist <= radius)
    .sort((a, b) => a.dist - b.dist);
  return { snap: snap || null, near, radius, sure, sureM, inCircle };
}

/* 定位不准时给用户的**备选楼**（「你在哪？」那一排）。

 排序口径：宿舍优先（学生天天从宿舍出发），然后按离原始点的距离。
 为什么不用"最近的几栋"：用户站在宿舍、网络定位偏到南门，最近的几栋
   全是南边那排教学楼 —— 猜的全错。宿舍虽然远，但命中率高得多。

 `types` 用来过滤：只留**地图上真的会显示**的那几类。院系点位
   （会计系 / 经济系 / 商学系…）在 `PLACE_TYPES` 里是 `off` 的，地图上根本
   没有它们；而且它们和教学楼是同一栋楼（会计系离商德楼 6 米），
   摆出来只会让人更懵："我到底该点商德楼还是会计系？"

 @param {[number,number]} pos 原始点（可能是错的，只用来排序）
 @param {Array} places
 @param {{max?:number, types?:string[]}} [opt]
 @returns {Array<{name:string, pos:[number,number], dist:number, type:string}>}
*/
function walkWhereCandidates(pos, places, opt) {
  const o = opt || {};
  const max = Number.isFinite(o.max) ? o.max : 8;
  const allowTypes = Array.isArray(o.types) && o.types.length ? o.types : null;
  const list = (Array.isArray(places) ? places : [])
    .filter((p) => p && Number.isFinite(p.lng) && Number.isFinite(p.lat))
    .filter((p) => !allowTypes || !p.type || allowTypes.indexOf(p.type) >= 0)
    .map((p) => ({
      name: p.name, pos: [p.lng, p.lat], type: p.type || "",
      dist: Array.isArray(pos) && pos.length >= 2 ? walkMeters(pos, [p.lng, p.lat]) : 0,
    }));
  list.sort((a, b) => {
    const da = a.type === "dorm" ? 0 : 1;
    const db = b.type === "dorm" ? 0 : 1;
    if (da !== db) return da - db;
    return a.dist - b.dist;
  });
  return list.slice(0, max);
}

/* 地址里出现这些词，基本可以认定「在学校里」。
   不要把「路 / 街 / 号」加进来 —— 校门外那条市政路也能叫「学园路」。
*/
const WALK_CAMPUS_WORDS = [
  "学院", "大学", "校区", "校园", "学校",
  "教学楼", "宿舍", "公寓", "食堂", "图书馆", "操场", "体育馆",
];

/**
 * 逆地理编码佐证：高德说这个点在学校里吗？
 *
 * 这是**佐证**，不是判据 —— 判定优先级仍然是「几何（框内 / 离点位多远）」
 * 高于「语义（地址文本）」。原因：高德的 POI 对校内建筑有覆盖，
 * 但它也会把「学校旁边的某某小区」标成最近的 POI。
 *
 * @param {{regeocode?:{formattedAddress?:string, addressComponent?:Object, pois?:Array}}} regeo
 * @returns {{ok:boolean, inCampus:boolean|null, label:string, address:string}}
 *          inCampus = null 表示「判不出来」：调用方**不许**据此改判，只能拿它做文案
 */
function walkJudgeByAddress(regeo) {
  const rg = regeo && regeo.regeocode;
  if (!rg) return { ok: false, inCampus: null, label: "", address: "" };
  const ac = rg.addressComponent || {};
  const address = [ac.province, ac.city, ac.district, ac.township, ac.street]
    .filter(Boolean).join(" ") || (rg.formattedAddress || "");
  const pois = Array.isArray(rg.pois) ? rg.pois : [];

  let label = "";
  for (let i = 0; i < pois.length; i++) {
    const nm = (pois[i] && pois[i].name) || "";
    if (nm && WALK_CAMPUS_WORDS.some((w) => nm.includes(w))) { label = nm; break; }
  }
  const text = rg.formattedAddress || address;
  const inCampus = label ? true
    : (WALK_CAMPUS_WORDS.some((w) => text.includes(w)) ? true : null);
  return { ok: true, inCampus, label, address: rg.formattedAddress || address };
}

/* ---------- ⑧ 再叠四种办法 ----------
   前四条管的是「点在哪」，这四条管的是「点怎么动」：
     1. 指南针朝向 —— 站着不动时箭头也能随身体转向（只靠位移算方向时
        站住时箭头冻在上次的方向，转身它不知道）；
     2. 地图匹配 —— 走路时把箭头吸到路线折线上（定位点总是偏在线旁边几米，
        导航软件看着舒服就是因为贴线，不是它定位更准）；
     3. 静止冻结 —— 设备报的速度接近 0 且没位移时，箭头完全按住（网络定位
        站在原地也会在半径内画小圈，看着像人在抖）；
     4. 采样收敛早停 —— 连采时最近几帧已经挤在一起（≤30 米）就提前收工，
        不必干等 6 秒（定位快的时候 2 秒出结果，慢的时候保底 6 秒）。
*/

/* 贴路线的最远容忍：精度差时放宽一点，但 35 米封顶 —— 再远就是真的不在路上。 */
const WALK_MATCH_MIN_M = 12;
const WALK_MATCH_MAX_M = 35;

/**
 * 贴路线容忍半径：跟着精度走，两端卡死。
 *   GPS（±10 米）→ 20 米；±30 米 → 35 米封顶；网络定位（±87 米）→ 35 米封顶。
 * @param {number} acc
 * @returns {number}
 */
function walkMatchM(acc) {
  const a = Number(acc);
  const m = Number.isFinite(a) ? a * 0.8 + 12 : 20;
  return Math.max(WALK_MATCH_MIN_M, Math.min(WALK_MATCH_MAX_M, m));
}

/* 地图匹配：这一帧该不该贴到路线折线上。

 只贴「离线够近」的帧：offM 超容忍说明人可能真的离开了路线
   （抄近路穿草坪、走岔了），那时把箭头硬拉回线上就是撒谎 ——
   偏航提示正是靠 offM 判的，不能一边判偏航一边把箭头吸回线上。

 @param {Array<[number,number]>} pts 路线折线
 @param {[number,number]} pos 这一帧位置（平滑后）
 @param {number} acc
 @returns {{pos:[number,number], offM:number, matched:boolean}|null}
          matched=true 时 pos 是线上的垂足；false 时 pos 原样返回
*/
function walkMatchRoute(pts, pos, acc) {
  const s = walkSnap(pts, pos);
  if (!s) return null;
  const matched = s.offM <= walkMatchM(acc);
  return { pos: matched ? s.point : pos, offM: s.offM, matched };
}

/* 静止判据：速度低于 0.6 m/s（正常人走路 1.2~1.5 m/s），位移不足 2.5 米。 */
const WALK_HOLD_SPEED = 0.6;
const WALK_HOLD_M = 2.5;

/* 这一帧是不是「站着没动」。

 两个证据**都要**（缺一个就可能是误判）：
   ① 位移 < 2.5 米 —— 定位原地抖动常有 1~2 米的漂移，不能算走路；
   ② 设备报的速度 < 0.6 m/s —— coords.speed 不是每个平台都有，
      拿不到（null/NaN）时退化成只看位移 + 更严的位移门槛（1.2 米）。

 站着时**只冻位置不冻朝向**：朝向由指南针继续更新（人站着转身是真的）。

 @param {[number,number]|null} prevPos 上一帧采用的位置
 @param {[number,number]} nextPos 这一帧平滑后的位置
 @param {number|null|undefined} speedMps `coords.speed`（米/秒）
 @returns {boolean}
*/
function walkHoldStill(prevPos, nextPos, speedMps) {
  if (!prevPos || !nextPos) return false;
  const moved = walkMeters(prevPos, nextPos);
  const sp = Number(speedMps);
  if (Number.isFinite(sp) && sp >= 0) {
    return sp < WALK_HOLD_SPEED && moved < WALK_HOLD_M;
  }
  // 没有速度读数的平台：只看位移，门槛收紧到 1.2 米（优先不冻，不要把走冻结了）
  return moved < 1.2;
}

/**
 * 采样收敛了吗：最近 n 帧两两之间最远不超过 m 米。
 *
 * 用于 locateSamples 提前收工：定位点已经挤成一团，再采下去中位点
 * 也不会挪多少，不如立刻把结果给用户（6 秒干等是这套定位里最像
 * 「坏了」的体验）。
 *
 * @param {Array<{lng:number, lat:number}>} fixes 已收到的帧（按时间序）
 * @param {{n?:number, m?:number}} [opt] n 默认 3，m 默认 30
 * @returns {boolean}
 */
function walkConverged(fixes, opt) {
  const o = opt || {};
  const n = Number.isFinite(o.n) ? o.n : 3;
  const m = Number.isFinite(o.m) ? o.m : 30;
  if (!Array.isArray(fixes) || fixes.length < n) return false;
  const tail = fixes.slice(fixes.length - n);
  for (let i = 0; i < tail.length; i++) {
    for (let j = i + 1; j < tail.length; j++) {
      if (walkMeters([tail[i].lng, tail[i].lat], [tail[j].lng, tail[j].lat]) > m) {
        return false;
      }
    }
  }
  return true;
}

/**
 * 从 DeviceOrientationEvent 里取指南针朝向（0 = 北，顺时针）。
 *
 * 两个平台两种字段：
 *   iOS Safari：`webkitCompassHeading` 直接就是朝向；
 *   Android Chrome：`deviceorientationabsolute` 事件的 `alpha`，
 *     是「绕 Z 轴逆时针转角」，朝向 = 360 - alpha；
 *   普通 `deviceorientation`（非 absolute）的 alpha 是**相对**开机方向的，
 *   不能当指南针用，返回 null。
 *
 * @param {DeviceOrientationEvent} ev
 * @returns {number|null}
 */
function walkCompassHeading(ev) {
  if (!ev) return null;
  const wch = Number(ev.webkitCompassHeading);
  if (Number.isFinite(wch)) return ((wch % 360) + 360) % 360;
  const alpha = Number(ev.alpha);
  if (ev.absolute === true && Number.isFinite(alpha)) {
    return ((360 - alpha) % 360 + 360) % 360;
  }
  return null;
}

/* 指南针读数超过 3 秒没更新就当没有（页面切后台后事件会停）。 */
const WALK_COMPASS_FRESH_MS = 3000;

/**
 * 朝向总裁决：本帧箭头朝哪。
 *
 * 优先级（从高到低）：
 *   ① 位移方位角（walkPickHeading 的结果，含设备 heading）—— 人在走，
 *      走路的方向比指南针准（手机在兜里指南针会乱）；
 *   ② 指南针 —— 站着不动时唯一的方向来源；
 *   ③ 都没有 → null，调用方保持上一帧角度。
 *
 * @param {{heading:number|null, src:string|null}} pick walkPickHeading 的结果
 * @param {number|null} compassHdg 最近一次指南针朝向
 * @param {number} compassAt 那次读数的时间戳（ms）
 * @param {number} now 当前时间戳（ms）
 * @returns {{heading:number|null, src:"device"|"move"|"compass"|null}}
 */
function walkHeadingFuse(pick, compassHdg, compassAt, now) {
  if (pick && Number.isFinite(pick.heading)) {
    return { heading: pick.heading, src: pick.src };
  }
  const h = Number(compassHdg);
  if (Number.isFinite(h) && Number.isFinite(compassAt)
      && Number.isFinite(now) && now - compassAt <= WALK_COMPASS_FRESH_MS) {
    return { heading: h, src: "compass" };
  }
  return { heading: null, src: null };
}
