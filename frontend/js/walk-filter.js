// @ts-check
/* 行走定位的粒子滤波（PDR + 路线约束）。
 *
 * 为什么需要它：单点定位在楼与楼之间会来回跳（±87 米的网络定位尤其明显），
 * 箭头看起来像「人在两个楼之间瞬移」。误差圈吸附只能决定「贴哪栋楼」，
 * 决定不了「这一秒到底往哪走」。
 *
 * 这里做的是最小可用版：
 *   预测：按上一步的朝向 + 步行速度推一步（步频未知，用 1.4 m/s 近似）；
 *   更新：粒子离本次定位越远权重越低（σ 取精度，最小 12 米）；
 *   约束：粒子离当前路线折线超过 45 米时降权（校园里人不会穿楼走）；
 *   输出：加权中心 + 加权半径；与原始点差得太远就回退原始点（防跑飞）。
 *
 * 只用于**画箭头**，不参与「已走多少米 / 是否偏航」的判定 —— 那些仍用原始点，
 * 否则滤波一旦收敛到错误位置，会把进度一起带偏。
 *
 * 同时导出到 window.WalkFilter 与 module.exports，方便 node 里做单测。
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.WalkFilter = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const N = 120;                 // 粒子数：120 在手机上约 0.3ms/步
  const SPEED = 1.4;             // m/s，成年人步行
  const MIN_SIGMA = 12;          // 米
  const LINE_SOFT_M = 45;        // 离路线超过这个距离开始降权
  const MAX_JUMP_M = 80;         // 输出与原始点差超过它 → 回退

  function _meters(a, b) {
    const lat = ((a[1] + b[1]) / 2) * Math.PI / 180;
    const dx = (b[0] - a[0]) * 111320 * Math.cos(lat);
    const dy = (b[1] - a[1]) * 110540;
    return Math.hypot(dx, dy);
  }

  function _offset(pos, north, east) {
    const lat = pos[1] + north / 110540;
    const lng = pos[0] + east / (111320 * Math.cos(pos[1] * Math.PI / 180) || 1);
    return [lng, lat];
  }

  function _gauss() {
    // Box-Muller：不依赖种子，单测用固定随机序列时可替换 Math.random
    let u = 0, v = 0;
    while (!u) u = Math.random();
    while (!v) v = Math.random();
    return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v);
  }

  function _distToLine(p, line) {
    if (!Array.isArray(line) || line.length < 2) return Infinity;
    let best = Infinity;
    for (let i = 1; i < line.length; i++) {
      const a = line[i - 1], b = line[i];
      const lat = ((a[1] + b[1]) / 2) * Math.PI / 180;
      const ax = 0, ay = 0;
      const bx = (b[0] - a[0]) * 111320 * Math.cos(lat);
      const by = (b[1] - a[1]) * 110540;
      const px = (p[0] - a[0]) * 111320 * Math.cos(lat);
      const py = (p[1] - a[1]) * 110540;
      const vx = bx - ax, vy = by - ay;
      const len2 = vx * vx + vy * vy || 1;
      let t = (px * vx + py * vy) / len2;
      t = Math.max(0, Math.min(1, t));
      const dx = px - vx * t, dy = py - vy * t;
      best = Math.min(best, Math.hypot(dx, dy));
    }
    return best;
  }

  function init(fix, acc) {
    const sigma = Math.max(MIN_SIGMA, acc || 0);
    const ps = [];
    for (let i = 0; i < N; i++) {
      ps.push({
        pos: _offset(fix, _gauss() * sigma, _gauss() * sigma),
        w: 1 / N,
      });
    }
    return { particles: ps, pos: fix.slice(), steps: 0, lastFix: fix.slice(), stillN: 0 };
  }

  /**
   * 走一步。
   * @param {any} state 上一次的返回值；null = 第一次
   * @param {[number,number]} fix 原始定位（高德坐标）
   * @param {number} acc 精度（米）
   * @param {number} headingDeg 朝向（度，0=北）
   * @param {number} dtSec 距上一步的秒数
   * @param {Array} [line] 当前路线折线，用于约束
   * @returns {{pos:[number,number], radius:number, state:any, fallback:boolean}}
   */
  function step(state, fix, acc, headingDeg, dtSec, line) {
    if (!Array.isArray(fix) || fix.length < 2) {
      return { pos: fix, radius: 0, state: state, fallback: true };
    }
    let st = state;
    if (!st || !st.particles || st.particles.length !== N) st = init(fix, acc);

    const sigma = Math.max(MIN_SIGMA, Number(acc) || 0);
    const dt = Math.max(0, Math.min(5, Number(dtSec) || 0));
    const hd = (Number(headingDeg) || 0) * Math.PI / 180;

    // 零速检测：连续两步的定位位移与精度同量级 → 人没动，预测步长归零。
    //   只靠「速度」分不出「站着」和「慢慢走」（1.4m/s 在 30 米噪声里看不见），
    //   但「连续两步都没拉开距离」已经足够说明没有持续位移。
    const moved = st.lastFix ? _meters(st.lastFix, fix) : Infinity;
    const near = moved < Math.max(6, sigma * 1.2);
    const still = near && (st.stillN || 0) >= 1;
    const dist = still ? 0 : SPEED * dt;
    const noise = Math.max(0.6, dist * 0.35);

    // ① 预测：每个粒子按自己的朝向走（整体朝向 ±15°），再加重叠噪声
    const ps = st.particles;
    for (let i = 0; i < ps.length; i++) {
      const h = hd + _gauss() * 0.26;
      const d = dist + _gauss() * noise;
      const north = Math.cos(h) * d;
      const east = Math.sin(h) * d;
      ps[i].pos = _offset(ps[i].pos, north, east);
    }

    // ② 更新：离定位越远权重越低
    let sum = 0;
    for (let i = 0; i < ps.length; i++) {
      const d = _meters(ps[i].pos, fix);
      let w = Math.exp(-(d * d) / (2 * sigma * sigma));
      if (line && line.length > 1 && _distToLine(ps[i].pos, line) > LINE_SOFT_M) {
        w *= 0.15;                  // 穿楼 / 穿操场的粒子直接压低
      }
      ps[i].w = w;
      sum += w;
    }

    // ③ 归一化；全灭（定位跳变）→ 以当前定位重新撒粒子
    if (!(sum > 0) || !isFinite(sum)) {
      st = init(fix, acc);
      return { pos: fix.slice(), radius: Math.max(sigma, 20), state: st, fallback: true };
    }
    for (let i = 0; i < ps.length; i++) ps[i].w /= sum;

    // ④ 系统重采样（低方差，保持粒子多样性）
    let r = Math.random() / N;
    let c = ps[0].w;
    let idx = 0;
    const next = [];
    for (let i = 0; i < N; i++) {
      const u = r + i / N;
      while (u > c && idx < N - 1) { idx++; c += ps[idx].w; }
      next.push({ pos: ps[idx].pos.slice(), w: 1 / N });
    }

    // ⑤ 加权中心与半径
    let sx = 0, sy = 0;
    for (let i = 0; i < next.length; i++) {
      sx += next[i].pos[0];
      sy += next[i].pos[1];
    }
    const center = [sx / N, sy / N];
    let varSum = 0;
    for (let i = 0; i < next.length; i++) {
      const d = _meters(next[i].pos, center);
      varSum += d * d;
    }
    const radius = Math.sqrt(varSum / N);

    // ⑥ 防跑飞：滤波结果离原始点太远就回退，并重新初始化
    if (_meters(center, fix) > Math.max(MAX_JUMP_M, sigma * 2)) {
      const fresh = init(fix, acc);
      return { pos: fix.slice(), radius: Math.max(sigma, 20), state: fresh, fallback: true };
    }

    return { pos: center, radius: Math.round(radius), state: {
      particles: next, pos: center, steps: (st.steps || 0) + 1,
      lastFix: fix.slice(), stillN: near ? (st.stillN || 0) + 1 : 0,
    }, fallback: false };
  }

  return { step: step, init: init, _meters: _meters, N: N };
});
