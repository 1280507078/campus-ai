/* 实时行走导航（已走变灰 / 系统在路线哪儿）契约测试（纯 Node）

 跑法：node tools/test_walk_nav.mjs

 ## 这个文件在钉什么

 1. **坐标转换的两种情形都要对。** 浏览器按规范给 WGS-84（差 ~500 米），
    但微信/QQ 内置浏览器直接给 GCJ-02（再转会再偏 500 米）。
    `walkPickCoord` 必须两种都能选对 —— 这是「定位不准」的主因，
    靠肉眼看地图是发现不了的（两种错法都只是「蓝点不在你身上」）。

 2. **里程是沿路线累计的。** 不是到起点的直线距离。路线一绕弯，
    两者能差几百米；画灰线的位置就全靠这个数。

 3. **切分处必须严丝合缝。** 灰线末点 === 蓝线首点，长度加起来 === 全程。
    差一点点在图上就是一道缝或者一段重叠。

 4. **进度单调。** GPS 抖一下灰线不准往回缩。

 5. **零件只有一份。** nav.js 不许自己再实现一遍吸附/切分/坐标转换。

 6. **箭头朝行进方向。** 方位角口径（0 = 正北、顺时针）、转向走最短路径、
    原地抖动不许把箭头转晕 —— 方向算错不报错也不影响进度，只是「看着别扭」，
    是最容易被人放过的一类，所以按真值钉住。
*/
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (p) => fs.readFileSync(path.join(ROOT, p), "utf8");

/** 剥注释再断言（项目惯例：注释里会故意写反例） */
const stripJs = (s) => s
  .replace(/\/\*[\s\S]*?\*\//g, "")
  .replace(/(^|[^:"'\\])\/\/[^\n]*/g, "$1");

let pass = 0, fail = 0;
function check(title, cond, detail = "") {
  if (cond) { pass++; console.log(`  [PASS] ${title}${detail ? "  " + detail : ""}`); }
  else { fail++; console.log(`  [FAIL] ${title}  ${detail}`); }
}
const near = (a, b, tol) => Math.abs(a - b) <= tol;

/* ---------- 沙箱：只装纯零件（路网也装，用真实路线测） ---------- */
const sandbox = { Math, Number, String, Array, Object, JSON, console, isFinite, Infinity, NaN };
vm.createContext(sandbox);
vm.runInContext(read("frontend/js/walk-nav.js"), sandbox, { filename: "walk-nav.js" });
// 路网单独装一份进另一个上下文：它有自己的 EARTH_R / haversine，互不干扰
const gbox = { Math, Number, String, Array, Object, JSON, console, isFinite, Infinity, NaN };
vm.createContext(gbox);
vm.runInContext(read("frontend/js/campus-graph.js"), gbox, { filename: "campus-graph.js" });

const W = sandbox;   // walk-nav 的函数全集

/* ==================================================================
   0. 校园外的定位点：网络定位飘出去时，要能"吸"回校园
   ==================================================================
   用户坐在**学生宿舍**里、连着个人热点时，页面会报"校外"。
     宿舍坐标本身在校园框内，飘的是**定位点**（网络定位，没有 WiFi/基站指纹）。
*/
console.log("\n== 0. 框外吸附（walkSnapToCampus）==");
{
  const PLACES = [
    { name: "西区宿舍", lng: 119.446697, lat: 26.005108 },
    { name: "东区宿舍", lng: 119.450065, lat: 26.004041 },
    { name: "图书馆", lng: 119.4475, lat: 26.0055 },
  ];
  const NODES = { v0: { lng: 119.444497, lat: 26.000578 },
                  v1: { lng: 119.4524, lat: 26.009631 } };

  // 站在西区宿舍、定位点偏西 ~400 米（1 度经度 ≈ 111km*cos(26°) ≈ 100km）
  const off = [119.446697 - 0.0040, 26.005108];
  const s1 = W.walkSnapToCampus(off, 120, PLACES, NODES);
  check("宿舍被网络定位飘出 400 米 -> 吸回最近点位", !!s1, s1 ? s1.name : "null");
  check("  吸附点就是「西区宿舍」", !!s1 && s1.name === "西区宿舍", s1 && s1.name);
  check("  吸附点坐标 == 宿舍坐标（不是随便找个点）",
        !!s1 && near(s1.pos[0], 119.446697, 1e-6) && near(s1.pos[1], 26.005108, 1e-6));

  // 精度很差（±900 米）时，容错半径跟着放大
  const far = [119.446697 - 0.0100, 26.005108];      // ~1000 米
  const s2 = W.walkSnapToCampus(far, 900, PLACES, NODES);
  check("精度 ±900 米、偏 1 公里 -> 仍然吸回", !!s2, s2 ? s2.name : "null");

  // 真在校外（3 公里）：不许硬拽进校园
  const outside = [119.446697 - 0.0300, 26.005108];
  check("真在校外 3 公里 -> 不吸附（别把人骗进校园）",
        W.walkSnapToCampus(outside, 50, PLACES, NODES) === null);

  // 没有任何点位数据也不能崩
  check("  没有点位数据时返回 null，不抛异常",
        W.walkSnapToCampus(off, 120, [], {}) === null);
}

/* ==================================================================
   1. 坐标转换：量级要对，方向要对
   ================================================================== */
console.log("\n== 1. WGS-84 <-> GCJ-02 ==");
{
  // 校园中心（campus.js 里的 GCJ-02 值）
  const GLNG = 119.447887, GLAT = 26.005046;
  const wgs = W.gcj02ToWgs84(GLNG, GLAT);
  const back = W.wgs84ToGcj02(wgs[0], wgs[1]);
  const err = W.walkMeters(back, [GLNG, GLAT]);
  check("GCJ->WGS->GCJ 往返残差 < 1.5 米", err < 1.5, err.toFixed(3) + " m");

  // 偏移量：福州一带应当是 ~500 米，而不是 5 米、也不是 5 公里
  const off = W.walkMeters(wgs, [GLNG, GLAT]);
  check("福州一带 WGS/GCJ 偏移在 300~800 米之间", off > 300 && off < 800, off.toFixed(1) + " m");
  /* 偏移方向不能假设「都更大」：GCJ-02 的偏移量是按经纬度各自的多项式算的，
     方向随位置变化。实测福州是「偏东、偏南」（dLng +0.00487 / dLat -0.00295），
     和很多文章里「向东北偏移」的说法不同 —— 所以这里只断言量级和东西方向，
     不硬编码南北。 */
  check("偏移量级：经度偏东 > 200 米、纬度偏差 > 100 米",
    (GLNG - wgs[0]) * 111320 * Math.cos(GLAT * Math.PI / 180) > 200
    && Math.abs((GLAT - wgs[1]) * 110540) > 100,
    `dLng=${(GLNG - wgs[0]).toFixed(5)} dLat=${(GLAT - wgs[1]).toFixed(5)}`);

  // 境外不偏移
  const tokyo = W.wgs84ToGcj02(139.7671, 35.6812);
  check("境外坐标原样返回（不做偏移）",
    tokyo[0] === 139.7671 && tokyo[1] === 35.6812);
}

/* ==================================================================
   2. 用**真实路网**算一条真路线，后面全用它当尺子
   ================================================================== */
console.log("\n== 2. 真实路线（知行楼 -> 致远楼）==");
const ZHIXING = [119.449140, 26.005572];
const ZHIYUAN = [119.451285, 26.005003];
const route = gbox.planCampusRoute(ZHIXING, ZHIYUAN);
check("路网规划出路线", !!(route && route.points && route.points.length >= 3),
  route ? `${route.points.length} 个点 / ${route.meters} 米` : "null");

const PTS = route.points;
const TOTAL = W.walkSnap(PTS, PTS[0]).total;
check("沿折线累计里程与路线自报里程一致（±2 米）",
  near(TOTAL, route.meters, 2), `${TOTAL.toFixed(1)} vs ${route.meters}`);

/* ==================================================================
   3. 吸附：站在路线上 -> 偏差 0；站在路线旁 -> 偏差等于横向距离
   ================================================================== */
console.log("\n== 3. 折线吸附 ==");
{
  const s0 = W.walkSnap(PTS, PTS[0]);
  check("站在起点：已走 0 米、偏差 0", near(s0.walked, 0, 0.01) && near(s0.offM, 0, 0.01),
    `walked=${s0.walked.toFixed(2)} off=${s0.offM.toFixed(2)}`);

  const sEnd = W.walkSnap(PTS, PTS[PTS.length - 1]);
  check("站在终点：已走 = 全程、剩余 0",
    near(sEnd.walked, TOTAL, 2) && near(sEnd.total - sEnd.walked, 0, 2),
    `${sEnd.walked.toFixed(1)} / ${TOTAL.toFixed(1)}`);

  // 取路线上某一段，沿**该段的法线**挪 25 米 ——
  // 必须沿法线：沿正东挪的话，如果这段本身是斜的，投影点会顺着线滑一段，
  // 那是投影的固有行为（高德也一样），不是 bug，但会让断言测不到想测的东西。
  const half = Math.floor(PTS.length / 2);
  const i0 = Math.max(0, half - 1);
  const segA = PTS[i0], segB = PTS[Math.min(i0 + 1, PTS.length - 1)];
  // 基准点取**线段中点**（不是顶点）：从顶点往外挪时，最近点可能落到相邻那段上，
  // 那是折线在拐弯处的正常行为，会把断言测偏。
  const midPt = [(segA[0] + segB[0]) / 2, (segA[1] + segB[1]) / 2];
  const base = W.walkSnap(PTS, midPt);
  const side = W.walkSnap(PTS, offsetAlongNormal(midPt, segA, segB, 25));
  check("站在路线旁 25 米：偏差 ≈ 25 米（±5）", near(side.offM, 25, 5), side.offM.toFixed(1) + " m");
  /* 横向偏移会让吸附点沿折线滑一点 —— 这是投影的固有行为，高德也一样，
     不是 bug。真正该守住的是**滑多少**：
       · 走路时的正常抖动（1~2 米）必须几乎不动，否则灰线会一直抖；
       · 站在路边 25 米也不能滑出一大截（那样进度条会突然跳）。 */
  check("2 米抖动几乎不改变进度（< 1 米）",
    (() => {
      const s = W.walkSnap(PTS, offsetAlongNormal(midPt, segA, segB, 2));
      return Math.abs(s.walked - base.walked) < 1;
    })(),
    Math.abs(W.walkSnap(PTS, offsetAlongNormal(midPt, segA, segB, 2)).walked - base.walked).toFixed(2) + " m");
  check("站到路边 25 米，进度滑移不超过偏移量的 1/3（< 8 米）",
    Math.abs(side.walked - base.walked) < 8,
    `${side.walked.toFixed(1)} vs ${base.walked.toFixed(1)}`);
}

/** 在「等距圆柱近似」的米空间里，把 anchor 沿 a->b 的法线挪 off 米。 */
function offsetAlongNormal(anchor, a, b, off) {
  const k = Math.cos(anchor[1] * Math.PI / 180);   // 经度->米
  const MX = 111320, MY = 110540;
  const toM = (p) => [p[0] * k * MX, p[1] * MY];
  const [ax, ay] = toM(a);
  const [bx, by] = toM(b);
  const [cx, cy] = toM(anchor);
  const ux = bx - ax, uy = by - ay;
  const len = Math.hypot(ux, uy) || 1;
  const px = cx + (-uy / len) * off, py = cy + (ux / len) * off;
  return [px / (k * MX), py / MY];
}

/* ==================================================================
   4. 进度：沿路线走一圈，已走单调增、剩余单调减
   ================================================================== */
console.log("\n== 4. 进度（walkPoints 等距采样）==");
function walkPoints(pts, step) {
  const out = [];
  let acc = 0, next = 0;
  out.push(pts[0]);
  for (let i = 0; i < pts.length - 1; i++) {
    const segLen = W.walkMeters(pts[i], pts[i + 1]);
    while (acc + segLen >= next + step) {
      next += step;
      const t = segLen > 0 ? (next - acc) / segLen : 0;
      out.push([
        pts[i][0] + (pts[i + 1][0] - pts[i][0]) * t,
        pts[i][1] + (pts[i + 1][1] - pts[i][1]) * t,
      ]);
    }
    acc += segLen;
  }
  out.push(pts[pts.length - 1]);
  return out;
}
{
  const samples = walkPoints(PTS, 10);
  let prevWalked = -1, prevRemain = Infinity, mono = true, offMax = 0;
  let arrivedHit = false;
  for (const p of samples) {
    const pr = W.walkProgress(PTS, p);
    if (pr.walked < prevWalked - 0.5) mono = false;
    if (pr.remain > prevRemain + 0.5) mono = false;
    prevWalked = pr.walked; prevRemain = pr.remain;
    offMax = Math.max(offMax, pr.offM);
    if (pr.arrived) arrivedHit = true;
  }
  check(`沿路线走 ${samples.length} 个采样点：已走单调增、剩余单调减`, mono);
  check("沿路线走时偏差始终 < 1 米（采样点就在线上）", offMax < 1, offMax.toFixed(3) + " m");
  check("走到终点会判定「已到达」", arrivedHit);

  const pr0 = W.walkProgress(PTS, PTS[0]);
  check("起点进度 0%、未到达、未偏航",
    near(pr0.ratio, 0, 0.01) && !pr0.arrived && !pr0.offRoute,
    `ratio=${pr0.ratio.toFixed(3)}`);
  check("ratio 落在 0~1 之间", pr0.ratio >= 0 && pr0.ratio <= 1);
}

/* ==================================================================
   5. 切分：灰线末点 === 蓝线首点，两段长度加起来 === 全程
   ================================================================== */
console.log("\n== 5. 已走 / 未走切分 ==");
{
  let ok = true, joinOk = true, lenOk = true, worstLen = 0;
  for (const frac of [0, 0.01, 0.25, 0.5, 0.77, 0.99, 1]) {
    const walked = TOTAL * frac;
    const sp = W.walkSplit(PTS, walked);
    const totalBack = W.walkSnap(sp.ahead.concat([sp.passed[sp.passed.length - 1]]), sp.ahead[0]);
    // 用「长度」直接算，避免受折线方向影响
    const lp = polyLen(W, sp.passed);
    const la = polyLen(W, sp.ahead);
    if (!(Math.abs(lp - walked) <= Math.max(0.5, walked * 0.02))) { ok = false; }
    if (!(Math.abs(lp + la - TOTAL) <= 1)) { lenOk = false; }
    worstLen = Math.max(worstLen, Math.abs(lp + la - TOTAL));
    if (sp.ahead.length) {
      const a = sp.passed[sp.passed.length - 1], b = sp.ahead[0];
      if (W.walkMeters(a, b) > 0.01) joinOk = false;
    }
  }
  check("切出的已走段长度 == 请求的已走里程（±2% 或 ±0.5 米）", ok);
  check("已走 + 未走 == 全程（±1 米）", lenOk, "最大差 " + worstLen.toFixed(3) + " 米");
  check("交界处两段首尾相接（同一坐标）", joinOk);

  const at0 = W.walkSplit(PTS, 0);
  check("已走 0 米：灰线只有一个点，蓝线是整条", at0.passed.length === 1 && at0.ahead.length === PTS.length,
    `passed=${at0.passed.length} ahead=${at0.ahead.length}`);
  const atEnd = W.walkSplit(PTS, TOTAL + 50);
  check("已走超过全程：灰线是整条，蓝线为空", atEnd.passed.length === PTS.length && atEnd.ahead.length === 0,
    `passed=${atEnd.passed.length} ahead=${atEnd.ahead.length}`);
  const dup = W.walkSplit(PTS, 0);
  check("已走 0 米时灰线没有重复点（不会画出一段零长度线）",
    dup.passed.length === 1);
}

function polyLen(api, pts) {
  let s = 0;
  for (let i = 0; i < pts.length - 1; i++) s += api.walkMeters(pts[i], pts[i + 1]);
  return s;
}

/* ==================================================================
   6. 坐标自检：两种浏览器都要选对（这是容易出错的地方）
   ================================================================== */
console.log("\n== 6. 坐标自检（WGS-84 vs GCJ-02）==");
{
  const onRoute = PTS[Math.floor(PTS.length / 2)];   // 路线上的一点（GCJ-02）

  // 情形 A：浏览器按规范给 WGS-84
  const wgsInput = W.gcj02ToWgs84(onRoute[0], onRoute[1]);
  const pickA = W.walkPickCoord(wgsInput[0], wgsInput[1], PTS);
  const errA = W.walkMeters(pickA.pos, onRoute);
  check("WGS 原始值 -> 自动转成 GCJ-02（落回原位 3 米内）", pickA.converted && errA < 3,
    `converted=${pickA.converted} 误差 ${errA.toFixed(2)} m`);
  check("判定理由可追溯（gcj-closer）", pickA.why === "gcj-closer", pickA.why);
  check("两种情况的距离都记了下来，便于排查", Number.isFinite(pickA.rawOff) && Number.isFinite(pickA.convOff),
    `raw=${pickA.rawOff.toFixed(1)} conv=${pickA.convOff.toFixed(1)}`);

  // 情形 B：微信/QQ 内置浏览器直接给 GCJ-02
  const pickB = W.walkPickCoord(onRoute[0], onRoute[1], PTS);
  const errB = W.walkMeters(pickB.pos, onRoute);
  check("GCJ 原始值 -> 保持原样（不被二次偏移）", !pickB.converted && errB < 1,
    `converted=${pickB.converted} 误差 ${errB.toFixed(2)} m`);
  check("判定理由可追溯（wgs-closer）", pickB.why === "wgs-closer", pickB.why);

  // 对比：无条件转换会错多少（说明为什么必须自检）
  const blind = W.wgs84ToGcj02(onRoute[0], onRoute[1]);
  check("反向验证：无条件转换会把 GCJ 值再推远 300 米以上",
    W.walkMeters(blind, onRoute) > 300,
    W.walkMeters(blind, onRoute).toFixed(1) + " m");

  // 锁定：拿到把握足够大的一帧后，锁定值优先
  const lockA = W.walkLockOf(pickA);
  check("差距足够大时能锁定坐标系", lockA === "gcj", String(lockA));
  const locked = W.walkPickCoord(wgsInput[0], wgsInput[1], PTS, { lock: "gcj" });
  check("锁定后不再重算（why=locked-gcj）", locked.why === "locked-gcj" && locked.converted);
  const lockedW = W.walkPickCoord(onRoute[0], onRoute[1], PTS, { lock: "wgs" });
  check("锁定 wgs 后也生效", lockedW.why === "locked-wgs" && !lockedW.converted);

  // 没有路线可参照（还没开始导航就点定位）：按规范默认转换
  const noRef = W.walkPickCoord(onRoute[0], onRoute[1], null);
  check("没有参考路线时按规范默认转换（why=no-ref）",
    noRef.converted && noRef.why === "no-ref", noRef.why);

  // 站在离路线 15 米处，仍然要选对
  const dLng = 15 / (111320 * Math.cos(onRoute[1] * Math.PI / 180));
  const near15 = W.walkPickCoord(...W.gcj02ToWgs84(onRoute[0] + dLng, onRoute[1]), PTS);
  check("站在路线旁 15 米也能选对坐标系", near15.converted, near15.why);
}

/* ==================================================================
   7. 单调化 / 精度门槛 / 文案
   ================================================================== */
console.log("\n== 7. 单调、精度、文案 ==");
{
  check("往前走：采用新值", W.walkKeepForward(100, 130) === 130);
  check("GPS 抖 3 米回退：保持上一帧（灰线不缩）", W.walkKeepForward(100, 97) === 100);
  check("真往回走 50 米：跟着回退（不是死锁）", W.walkKeepForward(100, 50) === 50);
  check("首帧没有上一帧：直接用新值", W.walkKeepForward(NaN, 42) === 42);

  check("精度 12 米：可用", W.walkFixUsable(12));
  check("精度 500 米（基站反查）：丢弃", !W.walkFixUsable(500));
  check("拿不到 accuracy：不拦（不能因为缺字段就不导航）", W.walkFixUsable(undefined));

  check("85 米写成「85 米」", W.walkFmtM(85) === "85 米", W.walkFmtM(85));
  check("1234 米写成「1.2 公里」", W.walkFmtM(1234) === "1.2 公里", W.walkFmtM(1234));
  check("负数不写成负里程", W.walkFmtM(-30) === "0 米", W.walkFmtM(-30));
  check("80 米/分钟折算：240 米 = 3 分钟", W.walkMinutes(240) === 3, String(W.walkMinutes(240)));
  check("不足 1 分钟也显示 1 分钟", W.walkMinutes(10) === 1);
}

/* ==================================================================
   8. 箭头方向（箭头而非圆点）
   ------------------------------------------------------------------
   方向算错**不会报错、也不会让进度偏**，只是箭头指得不对劲 ——
   这类问题最容易被人放过。所以方位角按真值钉住：正北 0、正东 90、
   正南 180、正西 270（不是 -90）。
   ================================================================== */
console.log("\n== 8. 箭头方向 ==");
{
  const O = [119.447887, 26.005046];              // 校园中心
  const dLat = (m) => m / 111320;                 // 纬度 1 度 ≈ 111320 米
  const dLng = (m) => m / (111320 * Math.cos(O[1] * Math.PI / 180));

  const north = [O[0], O[1] + dLat(100)];
  const east = [O[0] + dLng(100), O[1]];
  const south = [O[0], O[1] - dLat(100)];
  const west = [O[0] - dLng(100), O[1]];

  check("正北 = 0°", near(W.walkBearing(O, north), 0, 0.5), W.walkBearing(O, north).toFixed(2));
  check("正东 = 90°", near(W.walkBearing(O, east), 90, 0.5), W.walkBearing(O, east).toFixed(2));
  check("正南 = 180°", near(W.walkBearing(O, south), 180, 0.5), W.walkBearing(O, south).toFixed(2));
  check("正西 = 270°（不是 -90°：口径必须是 0..360）",
    near(W.walkBearing(O, west), 270, 0.5), W.walkBearing(O, west).toFixed(2));
  check("东北 = 45°（不是 315°）",
    near(W.walkBearing(O, [O[0] + dLng(70), O[1] + dLat(70)]), 45, 1),
    W.walkBearing(O, [O[0] + dLng(70), O[1] + dLat(70)]).toFixed(1));
  check("方位角永远落在 [0, 360)",
    [north, east, south, west].every(p => {
      const b = W.walkBearing(O, p);
      return b >= 0 && b < 360;
    }));

  // ---- 最短路径转向（CSS 过渡才不会倒甩一圈）----
  check("350° -> 10° 转 +20°（不是 -340°）",
    near(W.walkTurnTo(350, 10), 370, 1e-9), W.walkTurnTo(350, 10).toFixed(1));
  check("10° -> 350° 转 -20°（不是 +340°）",
    near(W.walkTurnTo(10, 350), -10, 1e-9), W.walkTurnTo(10, 350).toFixed(1));
  check("目标等于当前：不产生累积", near(W.walkTurnTo(720, 0), 720, 1e-9));
  check("掉头 180°：|转向| 不超过 180°", Math.abs(W.walkTurnTo(0, 180)) <= 180.000001);
  check("prev 无效：直接用 next（首帧不许从 0 扫过去）", W.walkTurnTo(NaN, 42) === 42);
  check("next 无效：保持 prev（这帧没方向就别乱转）", W.walkTurnTo(42, NaN) === 42);
  check("真的绕一圈（90->180->270->0）累积到 360，不回绕成 0", (() => {
    let a = 0;
    for (const d of [90, 180, 270, 0]) a = W.walkTurnTo(a, d);
    return near(a, 360, 1e-9);
  })());
  check("目标角不变时不累积（站着不动箭头不许自己转）", (() => {
    let a = 0;
    for (const d of [90, 90, 90]) a = W.walkTurnTo(a, d);
    return near(a, 90, 1e-9);
  })());

  // ---- 路线切线（还没开始走时的初始朝向）----
  const pts = [[119.4470, 26.0050], [119.4480, 26.0050], [119.4480, 26.0060]];
  check("切线 seg=0 = 90°（这一段朝东）",
    near(W.walkTangent(pts, 0), 90, 0.5), W.walkTangent(pts, 0).toFixed(1));
  check("切线 seg=1 = 0°（这一段朝北）",
    near(W.walkTangent(pts, 1), 0, 0.5), W.walkTangent(pts, 1).toFixed(1));
  check("切线 seg 越界自动夹住（不会算出 NaN）",
    Number.isFinite(W.walkTangent(pts, 99)) && Number.isFinite(W.walkTangent(pts, -3)));
  check("只有一个点算不出切线", W.walkTangent([[119.4, 26.0]], 0) === null);

  // ---- 取方向的优先级 ----
  const a = [119.4470, 26.0050];
  const bE = [119.4470 + dLng(10), 26.0050];       // 往东 10 米
  const bE1 = [119.4470 + dLng(1.5), 26.0050];     // 往东 1.5 米（抖动级）

  let hd = W.walkPickHeading(123, a, bE);
  check("设备朝向有效时优先用它",
    hd.src === "device" && near(hd.heading, 123, 1e-9), `${hd.src}/${hd.heading}`);
  hd = W.walkPickHeading(null, a, bE);
  check("没有设备朝向时用相邻点方位（往东 = 90°）",
    hd.src === "move" && near(hd.heading, 90, 1), `${hd.src}/${hd.heading.toFixed(1)}`);
  hd = W.walkPickHeading(undefined, a, bE1);
  check("位移不足 5 米不更新方向（原地抖动不许把箭头转晕）",
    hd.heading === null && hd.src === null, `src=${hd.src}`);
  hd = W.walkPickHeading(null, null, bE);
  check("第一次定位（没有上一个点）不猜方向", hd.heading === null);
  hd = W.walkPickHeading(0, a, bE);
  check("设备朝向 = 0 视为无效（无效值的常见填充就是 0）", hd.src === "move");
  hd = W.walkPickHeading(-1, a, bE);
  check("设备朝向 = -1 视为无效（iOS 的无效值）", hd.src === "move");

  // ---- 静态契约：箭头是 SVG、会转、白边走令牌 ----
  const NAV_S = stripJs(read("frontend/js/nav.js"));
  const CSS = read("frontend/css/style.css");

  check("箭头用内联 SVG（clip-path 裁不出白描边）", /WALK_ME_HTML[\s\S]{0,400}<svg/.test(NAV_S));
  check("箭头填色走 currentColor（主题切换才跟着变）",
    /fill="currentColor"/.test(NAV_S));
  check("白描边走 var(--on-brand)（不写死 #fff）",
    /\.walk-me-arrow\s+path\s*\{[^}]*stroke:\s*var\(--on-brand\)/.test(CSS));
  check("箭头有 transition: transform（转弯是拐过去，不是瞬移）",
    /\.walk-me-arrow\s*\{[^}]*transition:\s*transform/.test(CSS));
  check("旋转只加在内层 .walk-me-arrow（不碰高德的定位层）",
    /\.walk-me-arrow\s*\{[^}]*transform-origin/.test(CSS)
    && !/\.walk-me\s*\{[^}]*transform:/.test(CSS));
  check("圆点样式已清掉（没有 border-radius: 50%）",
    !/\.walk-me\s*\{[^}]*border-radius:\s*50%/.test(CSS));
  check("逐帧朝向必须过 walkTurnTo（不许直接 rotate(heading)）",
    /walkTurnTo\s*\(/.test(NAV_S)
    && !/rotate\(\s*\$\{\s*(pick\.|p\.coords\.)?heading/.test(NAV_S));
  check("nav.js 不许自己算方位角（Math.atan2 只在 walk-nav.js 里）",
    !/Math\.atan2/.test(NAV_S) && /Math\.atan2/.test(stripJs(read("frontend/js/walk-nav.js"))));
  check("每一处 paintMe 都要传方向（漏传 = 箭头永远指北，不报错）",
    (NAV_S.match(/paintMe\([^)]*\)/g) || []).every(s => s.split(",").length >= 3),
    (NAV_S.match(/paintMe\([^)]*\)/g) || []).join(" | "));
  check("nav.html 的提示文案跟实现是一对（精度圈 + 自己点位置）",
    /箭头旁那个虚线圈/.test(read("frontend/nav.html"))
    && /自己点位置/.test(read("frontend/nav.html")));
}

/* ==================================================================
   9. 静态契约：零件不许有第二份，脚本顺序不许错
   ================================================================== */
console.log("\n== 9. 静态守卫 ==");
{
  const NAV = stripJs(read("frontend/js/nav.js"));
  const NAVHTML = read("frontend/nav.html");
  const WALKSRC = stripJs(read("frontend/js/walk-nav.js"));

  for (const fn of ["wgs84ToGcj02", "walkSnap", "walkSplit", "walkProgress", "walkPickCoord",
    "walkBearing", "walkTurnTo", "walkTangent", "walkPickHeading"]) {
    const re = new RegExp("function\\s+" + fn + "\\s*\\(");
    check(`nav.js 没有重写 ${fn}（零件只有一份）`, !re.test(NAV));
    check(`walk-nav.js 里定义了 ${fn}`, re.test(WALKSRC));
  }

  check("nav.js 用 watchPosition 持续跟踪（不是只取一次）",
    /watchPosition\s*\(/.test(NAV));
  check("nav.js 有 clearWatch（停止跟踪，别让定位常驻耗电）",
    /clearWatch\s*\(/.test(NAV));
  check("nav.html 先加载 walk-nav.js 再加载 nav.js",
    NAVHTML.indexOf("walk-nav.js") > 0
    && NAVHTML.indexOf("walk-nav.js") < NAVHTML.indexOf("js/nav.js"));
  check("精度圈必须显式 map.add（只传 map 选项不会真的画上去）",
    /map\.add\(\s*(meCircle|\[)/.test(NAV) || /add\(\s*meCircle/.test(NAV));
  check("进度面板有独立的 DOM 容器", /id="walk-panel"/.test(NAVHTML));
  /* 按钮文案在 HTML 里，处理函数在 nav.js 里 —— 两处都要在，
     只看一处会出现「按钮点下去没反应」（onclick 名字改了没同步）。 */
  check("偏航有「从当前位置重新规划」的入口（按钮文案 + 处理函数 + 绑定）",
    /从当前位置重新规划/.test(NAVHTML)
    && /function\s+rerouteFromHere\s*\(/.test(NAV)
    && /onclick="rerouteFromHere\(\)"/.test(NAVHTML));
  check("不写死颜色：进度条/面板颜色走 CSS 变量",
    !/walk-(bar|panel)[^;]*#[0-9a-f]{3,6}/i.test(NAVHTML));

  // 红线：不能顺手加第 5 个顶栏入口
  check("顶栏仍然只有 4 个入口（没加第 5 个）",
    (stripJs(read("frontend/js/common.js")).match(/NAV_ITEMS|TOPBAR_ITEMS/g) || []).length <= 4);
}

/* ==================================================================
   7. 定位质量：采样收敛 / 跳变剔除 / 定位源分级 / 无路线裁决 / 地址佐证
   ==================================================================
   用户连个人热点时定位飘，光靠"吸附"救不回来 ——
     因为**单帧本身就可能落在最差的那一帧上**。这一节钉的是吸附**之前**
     的几道工序（而且全是纯函数，不吃网络、不吃浏览器）。
*/
console.log("\n== 7. 定位质量 ==");
{
  const GLNG = 119.447887, GLAT = 26.005046;      // 校园中心（GCJ-02）
  const WGS = W.gcj02ToWgs84(GLNG, GLAT);         // 浏览器实际会给的原始坐标

  // ---- 7.1 多点采样（walkMedianFix）----
  const one = W.walkMedianFix([{ lng: GLNG, lat: GLAT, acc: 40 }]);
  check("单帧：原样返回", !!one && near(one.pos[0], GLNG, 1e-9) && one.n === 1);

  const m = W.walkMedianFix([
    { lng: GLNG, lat: GLAT, acc: 30 },
    { lng: GLNG + 0.00002, lat: GLAT + 0.00001, acc: 35 },
    { lng: GLNG - 0.003, lat: GLAT, acc: 800 },        // 偏 300 米、精度还差
  ]);
  const errM = W.walkMeters(m.pos, [GLNG, GLAT]);
  check("三帧混一帧离群 → 结果贴住好点（误差 < 20 米）", errM < 20, errM.toFixed(1) + " m");
  check("  离群帧确实被丢掉", m.dropped >= 1, "dropped=" + m.dropped);
  check("汇总精度不能比实测离散度更乐观", m.acc >= m.spread - 1e-6,
    `acc=${m.acc.toFixed(1)} spread=${m.spread.toFixed(1)}`);
  check("空输入返回 null", W.walkMedianFix([]) === null);
  check("全是坏数据也返回 null（不抛异常）", W.walkMedianFix([{ lng: NaN, lat: 1 }]) === null);

  // ---- 7.2 跳变剔除 + 平滑（walkSmooth）----
  const s0 = W.walkSmooth(null, [GLNG, GLAT], 30, 1000);
  check("首帧没有历史 → 原样采用", near(s0.pos[0], GLNG, 1e-9) && s0.jumped === false);

  const jump = W.walkSmooth([GLNG, GLAT], [GLNG - 0.003, GLAT], 30, 1000);   // 1 秒 300 米
  check("1 秒跳 300 米（物理不可能）→ 丢掉这一帧", jump.jumped === true);
  check("  丢掉时位置仍是上一帧（不是跳过去一半）", near(jump.pos[0], GLNG, 1e-9));

  const small = W.walkSmooth([GLNG, GLAT], [GLNG + 0.0002, GLAT], 15, 8000);  // 8 秒约 20 米
  check("正常步行（8 秒 20 米）→ 不丢", small.jumped === false);
  check("  平滑后落在两点之间（不是硬跳过去）",
    small.alpha > 0 && small.alpha < 1
    && small.pos[0] > GLNG && small.pos[0] < GLNG + 0.0002,
    "alpha=" + small.alpha.toFixed(2));

  const vBad = W.walkSmooth([GLNG, GLAT], [GLNG + 0.0002, GLAT], 300, 8000);
  const vGood = W.walkSmooth([GLNG, GLAT], [GLNG + 0.0002, GLAT], 10, 8000);
  check("精度越差越黏（网络定位 alpha 小于卫星）", vBad.alpha < vGood.alpha,
    `${vBad.alpha.toFixed(2)} < ${vGood.alpha.toFixed(2)}`);

  // ---- 7.3 定位源分级（walkFixKind）----
  check("acc 8 + 有海拔 → 卫星", W.walkFixKind(8, { altitude: 20, altitudeAccuracy: 5 }) === "gps");
  check("acc 8 + 无海拔 → 混合（可能只是缓存/网络）",
    W.walkFixKind(8, { altitude: null }) === "mixed");
  check("acc 400 → 网络定位", W.walkFixKind(400, {}) === "network");
  check("acc 缺失 → unknown（不硬判）", W.walkFixKind(NaN, null) === "unknown");

  // ---- 7.4 没有路线时的坐标裁决（walkPickCoordByPlaces）----
  const PLACES = [
    { name: "西区宿舍", lng: 119.446697, lat: 26.005108 },
    { name: "图书馆", lng: 119.4475, lat: 26.0055 },
  ];
  const pickA = W.walkPickCoordByPlaces(WGS[0], WGS[1], PLACES);
  check("浏览器给 WGS-84 → 选「转成高德坐标」的那个", pickA.converted === true, pickA.why);
  const nearestM = Math.min(...PLACES.map((pl) => W.walkMeters(pickA.pos, [pl.lng, pl.lat])));
  check("  选完离最近点位 < 80 米（残差来自 GCJ 逆算近似）", nearestM < 80,
    nearestM.toFixed(1) + " m");
  const pickB = W.walkPickCoordByPlaces(GLNG, GLAT, PLACES);   // 本来就是 GCJ
  check("本来就是高德坐标 → 不再多转一次（会再偏 500 米）", pickB.converted === false, pickB.why);

  // ---- 7.5 地址佐证（walkJudgeByAddress）----
  const inSchool = W.walkJudgeByAddress({
    regeocode: {
      formattedAddress: "福建省福州市闽侯县上街镇学园路2号",
      addressComponent: { province: "福建省", city: "福州市", district: "闽侯县" },
      pois: [{ name: "福州大学阳光学院图书馆" }],
    },
  });
  check("POI 里出现校园词 → 认定在校内",
    inSchool.inCampus === true && inSchool.label.includes("图书馆"), inSchool.label);

  const offCampus = W.walkJudgeByAddress({
    regeocode: {
      formattedAddress: "福建省福州市闽侯县上街镇国宾大道",
      addressComponent: { province: "福建省", city: "福州市", district: "闽侯县" },
      pois: [{ name: "国宾大道公交站" }],
    },
  });
  check("判不出来就返回 null（不许瞎表态）", offCampus.inCampus === null, offCampus.address);
  check("没有 regeocode 字段 → ok=false，不抛异常", W.walkJudgeByAddress(null).ok === false);

  // 这条是防复发：把「学园路」当校园词会把校外判成校内
  const roadOnly = W.walkJudgeByAddress({
    regeocode: { formattedAddress: "学园路 12 号", addressComponent: {}, pois: [] },
  });
  check("「学园路」不算校园词（校门外那条市政路同名）", roadOnly.inCampus === null);

  // ---- 7.6 接线检查：这些零件真的被用上了（不是写完就搁着）----
  const NAV = read("frontend/js/nav.js");
  const NAVHTML = read("frontend/nav.html");
  check("nav.js 用上多点采样（locateSamples）", /function\s+locateSamples\s*\(/.test(NAV));
  check("「定位到我」不再抽单帧", !/getCurrentPosition\s*\(/.test(NAV));
  check("跟踪里做了跳变剔除", /walkSmooth\s*\(/.test(NAV));
  check("面板要说定位源（卫星/混合/网络）", /walkFixKindShort\s*\(/.test(NAV));
  check("手动校正入口在（按钮 + 模式 + 落点应用）",
    /data-pickme/.test(NAVHTML) && /function\s+togglePickMe\s*\(/.test(NAV)
    && /function\s+applyManualFix\s*\(/.test(NAV) && /walk-picking/.test(NAV));
  check("地图点击只在「等点击」模式下生效（平时不乱加箭头）",
    /if\s*\(!pickMeMode[^)]*\)\s*return/.test(NAV));
  check("地址佐证不覆盖吸附文案", /if\s*\(!el\s*\|\|\s*el\.textContent\)\s*return/.test(NAV));
}

/* ==================================================================
   10. 定位置信：**这栋楼到底能不能报**
   ==================================================================
   （原句：「定位到商德楼了，我在学生宿舍」）。

   事实链：站在学生公寓，定位只有 ±87 米（混合），原始点落在校园外 319 米，
   最近的点位是「会计系」（离商德楼 6 米，同一栋楼）。把箭头贴到那儿
   **并且报了楼名** —— 箭头出现在 190 米外的教学楼。

   根因不是"半径调得不对"，而是**显示位置吃了路线起点的口径**：
   `pickCoordNoRoute` 为了把起点接进路网用的是 600 米起步的宽吸附，
   `meDisplayFix` 拿到的已经是吸过的点，再判一次当然什么都不改。
   这一节钉三件事：
     ① 半径是**误差圈**口径，且有 120 米硬上限（超了就一个字都不说）；
     ② 不可信时 `sure === false`（上层据此弹「你在哪」，而不是硬猜）；
     ③ 显示位置与路线起点**两条口径彻底分开**（静态守卫）。
*/
console.log("\n== 10. 定位置信（能报楼名吗）==");
{
  /* campus.js 里的**真实坐标**（不是随手编的）：
       学生公寓 119.445657, 26.004298
       商德楼 119.446323, 26.002632
       会计系 119.446216, 26.002577 ← 离商德楼 6 米，同一栋楼 */
  const PLACES = [
    { name: "学生公寓", type: "dorm", lng: 119.445657, lat: 26.004298 },
    { name: "商德楼", type: "teaching", lng: 119.446323, lat: 26.002632 },
    { name: "会计系", type: "facility", lng: 119.446216, lat: 26.002577 },
    { name: "图书馆", type: "other", lng: 119.447093, lat: 26.003678 },
  ];

  // ---- 10.1 半径 = 误差圈，且有硬上限 ----
  check("精 GPS（±12 米）→ 半径 38.8 米（站在楼边就贴上去）",
    Math.abs(W.walkFixRadius(12) - 38.8) < 0.01, W.walkFixRadius(12).toFixed(1));
  check("±87 米（混合）→ 半径封顶 120 米",
    W.walkFixRadius(87) === 120, String(W.walkFixRadius(87)));
  check("±450 米（纯网络）也不许超过 120 米（圈再大也猜不准是哪栋）",
    W.walkFixRadius(450) === 120, String(W.walkFixRadius(450)));
  const radii = [5, 20, 50, 87, 200, 450, 900].map((a) => W.walkFixRadius(a));
  check("任何精度下半径都 <= 120 米（这是「不许替用户搬家」的硬线）",
    radii.every((r) => r <= 120), radii.join("/"));

  // ---- 10.2 复现那个 bug：319 米外、±87 米 → 不许报楼名 ----
  const BAD = [119.446216, 26.002577 - 0.0029];    // 会计系正南 ~320 米
  const r1 = W.walkFixPlace(BAD, 87, PLACES, {});
  const dBad = W.walkMeters(BAD, [119.446216, 26.002577]);
  check("离最近点位 320 米、精度 ±87 → 一个楼名都不许报",
    r1.snap === null, r1.snap ? `报了「${r1.snap.name}」` : "没贴（对）");
  check("并且判为不可信（sure=false，上层会弹「你在哪」）",
    r1.sure === false, "sure=" + r1.sure);
  const said = r1.near && PLACES.find((p) => p.name === r1.near.name);
  check("但要说是哪栋楼、有多远，且只报图上有的楼（会计系 → 商德楼）",
    !!r1.near && r1.near.name === "商德楼" && !!said
    && Math.abs(r1.near.dist - W.walkMeters(BAD, [said.lng, said.lat])) < 1,
    r1.near ? `${r1.near.name} ${r1.near.dist.toFixed(0)}m` : "null");

  // ---- 10.3 人在宿舍、定位靠谱 → 必须报「学生公寓」 ----
  const HOME = [119.445657, 26.004298];
  const r2 = W.walkFixPlace(HOME, 12, PLACES, {});
  check("人在学生公寓、±12 米 → 贴到「学生公寓」",
    !!r2.snap && r2.snap.name === "学生公寓",
    r2.snap ? `${r2.snap.name} 偏 ${r2.snap.dist.toFixed(0)}m` : "null");
  check("可信的时候 sure=true", r2.sure === true);

  // 站在楼与楼之间的空地（离最近的楼 ~150 米，位置本身是对的）
  // → 不该说"定位不准"，只是不报楼名
  const FIELD = [119.447093, 26.005040];
  const r3 = W.walkFixPlace(FIELD, 15, PLACES, {});
  check("操场中央：不报楼名（snap=null）",
    r3.snap === null, r3.snap ? r3.snap.name : "没贴（对）");
  check("  但离点位 <= 180 米仍算可信（别把「站在操场」说成定位坏了）",
    r3.sure === true, `sure=${r3.sure} near=${r3.near ? r3.near.dist.toFixed(0) : "-"}`);

  // ---- 10.4 「你在哪」的备选：宿舍优先 ----
  const cands = W.walkWhereCandidates(BAD, PLACES, { max: 8 });
  check("备选里宿舍排第一（学生天天从宿舍出发，命中率最高）",
    cands.length > 0 && cands[0].type === "dorm" && cands[0].name === "学生公寓",
    cands.map((c) => c.name).join("/"));
  check("备选数量受 max 限制", cands.length <= 8, String(cands.length));

  // 院系点位要滤掉：它和教学楼是同一栋楼（会计系离商德楼 6 米），
  //   摆出来只会让人更懵「我该点商德楼还是会计系」
  const allowed = ["teaching", "dorm", "food", "other"];
  const cands2 = W.walkWhereCandidates(BAD, PLACES, { max: 8, types: allowed });
  check("传了 types 时院系点位不出现在备选里",
    !cands2.some((c) => c.type === "facility"),
    cands2.map((c) => c.name).join("/") || "(空)");
  check("不传 types 时不过滤（保留原能力，别把调用方写死）",
    cands.some((c) => c.type === "facility"), cands.map((c) => c.name).join("/"));

  // ---- 10.5 接线检查：显示口径与路线起点口径真的分开了 ----
  const NAV = read("frontend/js/nav.js");
  const NAVHTML = read("frontend/nav.html");
  const NAVJS = stripJs(NAV);
  check("坐标系裁决抽成独立函数（pickCoordAdjudge）",
    /function\s+pickCoordAdjudge\s*\(/.test(NAVJS));
  check("显示位置走 settleFix + meDisplayFix（没吃路线起点的宽吸附）",
    /function\s+settleFix\s*\(/.test(NAVJS) && /const\s+fx0\s*=\s*meDisplayFix\s*\(/.test(NAVJS));
  check("不再把 pickCoordNoRoute 的结果直接喂给 meDisplayFix（那个 bug 的根）",
    !/meDisplayFix\s*\(\s*(pick|pk)\.pos/.test(NAVJS));
  check("路线起点仍用宽口径（pickCoordNoRoute 还在，且返回 adjPos）",
    /function\s+pickCoordNoRoute\s*\(/.test(NAVJS) && /adjPos/.test(NAVJS));
  check("meDisplayFix 用误差圈判据（walkFixPlace），不再自己算 max(50, min(400…))",
    /walkFixPlace\s*\(/.test(NAVJS) && !/Math\.max\(50,\s*Math\.min\(400/.test(NAVJS));
  check("不再保存「上次标的位置」（localStorage 读写函数都已移除）",
    !/MY_SPOT_KEY/.test(NAVJS) && !/function\s+loadMySpot\s*\(/.test(NAVJS)
    && !/function\s+saveMySpot\s*\(/.test(NAVJS));
  check("手动校正只对当次生效（applyManualFix 不落盘）",
    /function\s+applyManualFix\s*\(/.test(NAVJS)
    && !/saveMySpot\s*\(/.test(NAVJS) && !/下次定位不准就用它/.test(NAVJS));
  check("手动点选的位置是本页共用的（manualFix + 过期口径）",
    /function\s+manualFixUsable\s*\(/.test(NAVJS)
    && /let\s+manualFix\s*=\s*null/.test(NAVJS)
    && /MANUAL_FIX_TTL/.test(NAVJS));
  check("起点留空时先用手动点选，不再干等定位（GPS 失败也能出发）",
    /const mf = manualFixUsable\(\);/.test(NAVJS)
    && /originLabel = mf/.test(NAVJS) && /起点按你在图上点的位置算/.test(NAVJS));
  check("点「定位到我」会把手动点选作废（明确要实测位置）",
    /if \(!auto\) manualFix = null;/.test(NAVJS));
  check("「你在哪」那排在页面里，且只给一颗「自己点位置」（不列楼名）",
    /id="where-pick"/.test(NAVHTML) && /id="where-pick-list"/.test(NAVHTML)
    && /function\s+syncWherePick\s*\(/.test(NAVJS) && !/function\s+pickWhere\s*\(/.test(NAVJS)
    && /自己点位置/.test(NAVJS));
  check("不可信时不报楼名：setWalkSrc 有 sure===false 这一支",
    /m\.sure\s*===\s*false/.test(NAVJS) && /定位不准/.test(NAVJS));
  check("人在校外时面板说「你在校园外」，不拿「定位不准」搪塞",
    /m\.offCampus/.test(NAVJS) && /你在校园外：离最近的/.test(NAVJS)
      && !/定位在校园外（未吸附）/.test(NAVJS));
  check("芯片样式在（只用令牌，没写死颜色）",
    /\.where-chip/.test(read("frontend/css/style.css")));
  check("「你在哪」浮在**地图上**（不排在按钮下方，否则要滚屏才看得见）",
    /\.map-wrap\s*\{[^}]*position:\s*relative/.test(read("frontend/css/style.css"))
    && /\.where-pick\s*\{[^}]*position:\s*absolute/.test(read("frontend/css/style.css"))
    && /class="map-wrap"/.test(NAVHTML));
  check("浮层不许盖住高德版权标识（bottom 要留出那一条）",
    /\.where-pick\s*\{[^}]*bottom:\s*(3[0-9]|[4-9][0-9])px/.test(read("frontend/css/style.css")));

  // ---- 10.7 箭头口径 == 起点口径----
  // 箭头显示「学生公寓」，一点开始导航，路线却从南边教学楼起算。
  // 根因是「显示」用窄口径、「起点」用宽吸附，两条口径各说各话。
  check("路线起点也走 resolveFix（不再直接拿 pickCoordNoRoute 当起点）",
    /function\s+resolveFix\s*\(/.test(NAVJS)
    && /const\s+r\s*=\s*resolveFix\(adj\.pos,\s*got\.acc/.test(NAVJS));
  check("起点来源两档文案都在（place / guess，不再有 spot）",
    /source\s*===\s*"guess"/.test(NAVJS) && !/source\s*===\s*"spot"/.test(NAVJS)
    && !/按你上次标的/.test(NAVJS) && /没敢替你选楼/.test(NAVJS));
  check("行走中烂帧不算进度（三样一起判，操场不误伤）",
    /!_fix\.sure\s*&&\s*Number\(acc\)\s*>=\s*60\s*&&\s*pr\.offM\s*>\s*150/.test(NAVJS));
}

/* ================================================================
   十一、再叠四种办法：指南针 / 地图匹配 / 静止冻结 / 收敛早停
   ================================================================ */
{
  console.log("\n== 11 指南针 / 地图匹配 / 静止冻结 / 收敛早停 ==");

  // ---- 11.1 walkMatchM：容忍半径跟着精度走，两端卡死 ----
  check("walkMatchM：GPS（±10）→ 20 米", Math.abs(W.walkMatchM(10) - 20) < 1e-9,
    String(W.walkMatchM(10)));
  check("walkMatchM：网络定位（±87）→ 35 米封顶", W.walkMatchM(87) === 35,
    String(W.walkMatchM(87)));
  check("walkMatchM：精度缺省 20 / 极小也不低过 13 米", W.walkMatchM(NaN) === 20 && W.walkMatchM(1) <= 13,
    `${W.walkMatchM(NaN)}/${W.walkMatchM(1)}`);

  // ---- 11.2 walkMatchRoute：离线近就贴，离线远不贴 ----
  const LINE = [[119.446000, 26.003000], [119.448000, 26.003000]]; // 东西向约 193 米
  const near = W.walkMatchRoute(LINE, [119.447000, 26.003090], 10); // 离线约 10 米
  check("离线 10 米（容忍 20）→ 贴上，落点是垂足",
    near && near.matched === true && Math.abs(near.pos[1] - 26.003000) < 1e-6,
    near ? `${near.matched} offM=${near.offM.toFixed(1)}` : "null");
  const far = W.walkMatchRoute(LINE, [119.447000, 26.004000], 10);  // 离线约 110 米
  check("离线 110 米（人可能真走岔了）→ 不贴，原样返回",
    far && far.matched === false && far.pos[1] === 26.004000,
    far ? `${far.matched} offM=${far.offM.toFixed(1)}` : "null");
  check("空路线不炸（返回 null）", W.walkMatchRoute([], [119.447, 26.003], 10) === null);

  // ---- 11.3 walkHoldStill：两个证据都说没动才冻 ----
  const P1 = [119.446000, 26.003000];
  const P2 = [119.446010, 26.003005];   // 约 1.1 米外
  const P3 = [119.446300, 26.003000];   // 约 29 米外
  check("速度 0.2 m/s + 位移 1.1 米 → 冻", W.walkHoldStill(P1, P2, 0.2) === true);
  check("速度 1.5 m/s（正常走路）→ 不冻，哪怕位移小", W.walkHoldStill(P1, P2, 1.5) === false);
  check("位移 29 米 → 不冻，哪怕速度报 0", W.walkHoldStill(P1, P3, 0.2) === false);
  check("没有速度读数（null）时收紧到 1.2 米：1.1 米冻 / 29 米不冻",
    W.walkHoldStill(P1, P2, null) === true && W.walkHoldStill(P1, P3, null) === false);
  check("上一帧为空 → 不冻（第一帧没参照）", W.walkHoldStill(null, P2, 0) === false);

  // ---- 11.4 walkConverged：最近 3 帧挤在 30 米内 ----
  const tight = [
    { lng: 119.446000, lat: 26.003000 },
    { lng: 119.446050, lat: 26.003050 },
    { lng: 119.446080, lat: 26.003020 },
  ];
  const loose = tight.concat([{ lng: 119.447000, lat: 26.003500 }]); // 第 4 帧跑 100 米外
  check("三帧挤在 10 米内 → 收敛", W.walkConverged(tight) === true);
  check("不足 3 帧 → 不算收敛（继续采）", W.walkConverged(tight.slice(0, 2)) === false);
  check("最新三帧里有一帧跑 100 米外 → 不收敛", W.walkConverged(loose) === false);
  check("只看最近 n 帧：前面的烂帧不拖后腿",
    W.walkConverged([{ lng: 119.44, lat: 26.00 }].concat(tight)) === true);

  // ---- 11.5 walkCompassHeading：两个平台两种字段 ----
  check("iOS：webkitCompassHeading 直接用", W.walkCompassHeading({ webkitCompassHeading: 95 }) === 95);
  check("Android：absolute + alpha → 360-alpha",
    W.walkCompassHeading({ absolute: true, alpha: 90 }) === 270);
  check("非 absolute 的 alpha 是相对的，**不许**当指南针",
    W.walkCompassHeading({ absolute: false, alpha: 90 }) === null
    && W.walkCompassHeading({ alpha: 90 }) === null);
  check("空事件不炸", W.walkCompassHeading(null) === null);

  // ---- 11.6 walkHeadingFuse：位移 > 指南针 > 保持 ----
  const NOW = 100000;
  check("位移方向优先于指南针（走路时手机在兜里，指南针会乱）",
    W.walkHeadingFuse({ heading: 30, src: "move" }, 200, NOW - 100, NOW).heading === 30);
  check("没位移时用指南针（站着转身的唯一来源）",
    W.walkHeadingFuse({ heading: null, src: null }, 200, NOW - 100, NOW).heading === 200);
  check("指南针超过 3 秒没更新 → 不用（页面切后台事件会停）",
    W.walkHeadingFuse({ heading: null, src: null }, 200, NOW - 5000, NOW).heading === null);
  check("都没有 → null（调用方保持上一帧角度）",
    W.walkHeadingFuse(null, null, 0, NOW).heading === null);

  // ---- 11.7 接线检查 ----
  const NAVJS = stripJs(read("frontend/js/nav.js"));
  check("指南针监听挂了两个事件（absolute 优先 + 普通兜底）",
    /addEventListener\("deviceorientationabsolute"/.test(NAVJS)
    && /addEventListener\("deviceorientation"/.test(NAVJS));
  check("iOS 权限在用户手势里申请（requestPermission 只在点击路径上）",
    /requestPermission/.test(NAVJS) && /function\s+requestCompassPermission/.test(NAVJS));
  check("行走朝向走 walkHeadingFuse（指南针兜底），不再只走 walkPickHeading",
    /walkHeadingFuse\(\s*walkPickHeading/.test(NAVJS));
  check("行走时贴路线：offM <= walkMatchM(acc) 才贴",
    /pr\.offM\s*<=\s*walkMatchM\(acc\)/.test(NAVJS) && /pr\.snapped/.test(NAVJS));
  check("静止冻结接在平滑之后（只冻位置不冻朝向）",
    /walkHoldStill\(walkState\.lastFixPos,\s*fixPos,\s*p\.coords\.speed\)/.test(NAVJS));
  check("采样收敛早停接在 locateSamples 里",
    /walkConverged\(fixes\)/.test(NAVJS));
  check("「已贴到路线上」文案在（setWalkSrc 的 onRoute 分支）",
    /m\.onRoute/.test(NAVJS) && /已贴到路线上/.test(NAVJS));
  check("settleFix 朝向有指南针兜底",
    /walkHeadingFuse\(null,\s*compassHdg/.test(NAVJS));

  // ---- 11.8 只念图上画得出来的名字 ----
  check("报楼名过 walkSpeakPlaces（院系 / 停车场在图上没有，念出来像跑错地方）",
    /function walkSpeakPlaces\(places\)/.test(stripJs(read("frontend/js/walk-nav.js")))
    && /const say = walkSpeakPlaces\(places\);/.test(stripJs(read("frontend/js/walk-nav.js")))
    && /walkNearestPlace\(pos, say\)/.test(stripJs(read("frontend/js/walk-nav.js")))
    && /walkNearestPlace\(pos, speakPlaces\(\)\)/.test(NAVJS)
    && /walkSnapToCampus\(pos, acc, speakPlaces\(\)/.test(NAVJS));
  const CAMPUSJS = stripJs(read("frontend/js/campus.js"));
  const WALKJS = stripJs(read("frontend/js/walk-nav.js"));
  const offTypes = [...CAMPUSJS.matchAll(/(\w+):\s*\{[^}]*off:\s*true/g)]
    .map((m) => m[1]).sort();
  const walkOffBody = (WALKJS.match(/const WALK_OFF_TYPES = \{([^}]*)\}/) || [])[1] || "";
  const walkOffKeys = [...walkOffBody.matchAll(/(\w+):\s*1/g)]
    .map((m) => m[1]).sort();
  check("两份「图上不画的类型」清单一致（漂了就会念出地图上没有的楼）",
    offTypes.length > 0 && offTypes.join(",") === walkOffKeys.join(","),
    `campus: ${offTypes.join("/")} · walk: ${walkOffKeys.join("/")}`);
  const WITH_FAC = [
    { name: "商德楼", type: "teaching", lng: 119.446274, lat: 26.002600 },
    { name: "会计系", type: "facility", lng: 119.446216, lat: 26.002577 },
  ];
  const rF = W.walkFixPlace([119.446216, 26.002577], 20, WITH_FAC, {});
  check("最近点位跳过图上没有的院系（会计系 → 商德楼）",
    !!rF.near && rF.near.name === "商德楼"
      && (!rF.snap || rF.snap.name !== "会计系"),
    rF.near && rF.near.name);
}

/* ================================================================
   12. 歧义检测（误差圈里有几栋楼）
   ================================================================ */
{
  console.log("\n== 12. 歧义检测（inCircle） ==");
  const NAVJS2 = stripJs(read("frontend/js/nav.js"));
  // 真实坐标：西区宿舍与西区餐厅只隔 ~57 米，120 米误差圈里必然同时出现
  const DORM_W = [119.446697, 26.005108];   // 西区宿舍
  const CANTEEN_W = [119.446313, 26.004715]; // 西区餐厅
  const WEST = [
    { name: "西区宿舍", type: "dorm", lng: DORM_W[0], lat: DORM_W[1] },
    { name: "西区餐厅", type: "food", lng: CANTEEN_W[0], lat: CANTEEN_W[1] },
    { name: "图书馆", type: "library", lng: 119.447093, lat: 26.003678 },
  ];
  // 点落在餐厅正上（acc=87 的情形）：半径 120 米
  const rW = W.walkFixPlace(CANTEEN_W, 87, WEST, {});
  check("圈里有几栋楼要能被看见（inCircle 两个都在）",
    rW.inCircle.length >= 2
      && rW.inCircle.some((x) => x.name === "西区餐厅")
      && rW.inCircle.some((x) => x.name === "西区宿舍"),
    rW.inCircle.map((x) => `${x.name}@${x.dist.toFixed(0)}`).join("/"));
  check("inCircle 按距离排序（最近的在前）",
    rW.inCircle[0].name === "西区餐厅", rW.inCircle[0] && rW.inCircle[0].name);
  // GPS 精度好、楼距又远时：圈里只有一栋 → 不算猜
  const rGood = W.walkFixPlace(DORM_W, 10, WEST, {});
  check("精度好（±10 米）时圈里只有一栋（不算歧义）",
    rGood.inCircle.length === 1 && rGood.inCircle[0].name === "西区宿舍",
    rGood.inCircle.map((x) => x.name).join("/"));

  // ---- 接线检查（nav.js 是带 DOM 的，只能文本断言）----
  check("不沿用上次标的位置（无 localStorage 记忆，箭头只按实时定位）",
    !/MY_SPOT_KEY/.test(NAVJS2) && !/function\s+loadMySpot\s*\(/.test(NAVJS2)
      && !/source:\s*"spot"/.test(NAVJS2));
  check("guessy 判据 = 精度差（>=60 米）或圈里不止一栋",
    /Number\(acc\) >= 60\)\s*\|\|\s*\(\(r\.inCircle \|\| \[\]\)\.length >= 2/.test(NAVJS2));
  check("猜的要说猜的话：「大概在…附近」+ 第二候选",
    /大概在「/.test(NAVJS2) && /也可能是「/.test(NAVJS2));
  check("「你在哪」在指不出楼 / 精度差且远离校园时摆出来（外接矩形把校门外也算校内，人站在校外几百米也不问）",
    /const lost = !fx0\.sure/.test(NAVJS2)
      && /if \(lost && !manualFixUsable\(\)\)/.test(NAVJS2)
      && /o\.weak \|\| o\.guessy \|\| o\.far/.test(NAVJS2)
      && /点一下你在哪/.test(NAVJS2));
  check("「已走出校园」按离最近的楼判（>250 米），不看外接矩形",
    /const OFF_PLACE_M = 250;/.test(NAVJS2) && /const LOST_M = 120;/.test(NAVJS2)
      && /function meOffCampus\(pos\)/.test(NAVJS2)
      && /campusNearM\(pos\)\.place > OFF_PLACE_M/.test(NAVJS2));
  check("指不出楼时路线抬头不许写「我的位置」（起点其实是估的）",
    /originFar = \{ name: me\.snapName/.test(NAVJS2)
      && /起点是按「/.test(NAVJS2)
      && /routeOriginNoteHtml\(labels\)/.test(NAVJS2));
  check("浮层标题有 id（JS 要换文案）",
    /id="where-pick-t"/.test(read("frontend/nav.html")));
  check("guessy 只由算法吸附的歧义决定（不再沿用点选位置）",
    /const guessy = !!fx0\.snap && !!fx0\.guessy;/.test(NAVJS2));

  // ---- 移动端版式 ----
  const CSS = read("frontend/css/style.css");
  check("按钮排允许换行（white-space:nowrap 曾把整页顶出横向滚动）",
    /\.map-actions \{ flex-wrap: wrap/.test(CSS));
  check("手机地图别撑满一屏（52vh / 340px 封顶）",
    /min\(52vh, 340px\)/.test(CSS));
  check("手机按钮改小（padding/font-size 都降）",
    /\.map-actions \.btn \{[\s\S]*?padding: 7px 11px/.test(CSS));
  check("类型筛选手机横滑（不换行堆成一长块）",
    /\.type-filter \{[\s\S]*?flex-wrap: nowrap; overflow-x: auto/.test(CSS));
  check("「你在哪」浮层手机版改小并可滚",
    /\.where-pick-list \{ max-height: 96px; overflow-y: auto; \}/.test(CSS));
  check("按钮排带 map-actions 类",
    /class="row map-actions"/.test(read("frontend/nav.html")));

  /* 行走面板也曾被顶出卡片：状态字 + 精度 + 「离最近点位多远」三格挤在一行，
     每行只剩两三个字；三颗按钮 nowrap 又把「停止跟踪」推到底框外。
     两处都靠换行解决，不要再把 flex-wrap 删掉。 */
  check("行走面板的状态行允许换行（不换行就压成一竖条）",
    /\.walk-head \{[\s\S]*?flex-wrap: wrap/.test(CSS));
  check("「没贴到某栋楼」那句独占一行（挤在旁边会把状态字压成竖列）",
    /#walk-src \{ flex: 1 0 100%/.test(CSS));
  check("行走面板的按钮排允许换行（停止跟踪曾被顶出卡片右边）",
    /\.walk-actions \{ flex-wrap: wrap/.test(CSS));
  check("行走面板按钮排带 walk-actions 类",
    /class="row walk-actions"/.test(read("frontend/nav.html")));
}

/* ---------- 路线「长出来」 ---------- */
/* 一条线整块出现时看不出方向；生长动画本身就是「哪头是起点」的说明。
   这几条钉的是实现口径，不是样式 —— 改坏了页面照样能用，只有盯着看才发现。 */
{
  const NAVJS = stripJs(read("frontend/js/nav.js"));
  check("主路从起点长到终点（growRoute）", /function growRoute\(/.test(NAVJS));
  check("先定视野再生长 —— 反过来的话镜头会跟着短线走，画完再跳一次",
    /setFitView\(campusPolylines[\s\S]{0,120}growRoute\(solidLine, solid\)/.test(NAVJS));
  /* 11 个节点的路线里两段长路能差十倍：按 slice(0, n) 推进会一次跳掉半条街，
     必须累计长度 + 段内插值。 */
  check("按长度推进而不是按点数切（长边不跳段）",
    /Math\.hypot\(pts\[i\]\[0\] - pts\[i - 1\]\[0\]/.test(NAVJS) && /const cut = \(k\) =>/.test(NAVJS));
  check("减少动效时直接给整条（线的信息不少）",
    /prefers-reduced-motion: reduce[\s\S]{0,60}return;/.test(NAVJS));
}

console.log(`\n结论：${pass} 通过，${fail} 失败`);
process.exit(fail ? 1 : 0);
