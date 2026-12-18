/*
 * 鉴权 token 传递的契约测试。
 * 公网部署后出现登录失效问题，前端持续显示「登录状态已过期」提示。
 * 排查结论：托管平台网关会修改或注入 `Authorization` 头。证据：
 * - 客户端未发送任何 token 时，后端收到无法解析的 token；
 * - 客户端发送 `Authorization: Basic abcdef` 时，后端仍按「无法解析 token」处理，而按后端逻辑，Basic 格式应映射至「未登录」状态。
 * 两例均表明客户端实际未发送预期的 token。后果是所有登录接口返回 401，前端清除 token 后重登录仍失败，形成死循环。
 * 修复方案：新增 `X-Campus-Token` 头并优先处理，将 `Authorization` 头降级为后备方案（本机/局域网/第三方客户端维持原逻辑）。
 * 测试目的：验证该契约，核心是「坏 Authorization + 好自定义头」组合，可精确复现 token 过期导致的前端死循环场景。
 * 测试分为两部分：
 * A. 源码守卫：静态断言确保实现变更同步测试；
 * B. 活服务契约：通过真实请求验证两个头均能认证且优先级正确。
 * 使用方法：
 * node tools/test_auth_token.mjs
 * CAMPUS_BASE=http://127.0.0.1:8210 node tools/test_auth_token.mjs
 * B 段需直连后端，避免使用公网域名，因网关会修改 Authorization 头，导致部分测试必然失败。公网环境测试由 gtest/e2e_live_auth.mjs 负责，仅验证自定义头可用性。
 */
import fs from 'node:fs';
import path from 'node:path';

const ROOT = path.resolve(path.dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1')), '..');
const BASE = (process.env.CAMPUS_BASE || 'http://127.0.0.1:8000').replace(/\/+$/, '');

const results = [];
function check(name, cond, detail = '') {
  results.push({ name, ok: !!cond });
  console.log(`  ${cond ? '[PASS]' : '[FAIL]'} ${name}${detail ? '  ' + detail : ''}`);
}
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), 'utf8');

/* ============================================================
   A. 源码守卫
   ============================================================ */
console.log('\n--- A. 源码守卫（不需要服务） ---');

const authPy = read('backend/routers/auth.py');
check('后端鉴权读自定义头 x-campus-token', /x-campus-token/i.test(authPy));
check('后端仍然兼容标准 Authorization: Bearer（本机 / 第三方客户端别被砍掉）',
  /authorization/i.test(authPy) && /bearer/i.test(authPy));
check('后端**不再**用 Header(None) 直接取 authorization（那正是被网关污染的入口）',
  !/authorization:\s*str\s*=\s*Header\(/.test(authPy) && !/Header\(None\).*authorization/.test(authPy));

const commonJs = read('frontend/js/common.js');
check('前端 api() 会带上 X-Campus-Token', /X-Campus-Token/.test(commonJs));
check('前端仍然同时带 Authorization（两个头都发，哪条通都能认证）',
  /headers\["Authorization"\]\s*=\s*"Bearer "/.test(commonJs));

const dbPy = read('backend/database.py');
check('包标识变化时不无条件删库（db_file.unlink() 只在显式开关下执行）',
  !/if old and old != cur:[\s\S]{0,200}?unlink\(\)/.test(dbPy));
check('包标识检测提供 CAMPUS_RESET_DB 显式开关', /CAMPUS_RESET_DB/.test(dbPy));
check('包标识变化时另存备份（不静默丢数据）', /campus_ai\.db\.bak-/.test(dbPy) && /copy2?\(/.test(dbPy));

const loginJs = read('frontend/js/login.js');

/*
 * 界面文案专项测试。
 * 不采用正则匹配源码中「微信/相机」等词，因注释中可能包含这些词汇。全源码断言会导致注释内容被误判为违规。测试仅针对实际界面字符串。同理，断言不应区分公网/本机形态，因两者已统一为单一话术集，双重断言会导致正确实现被误判为失败。
 */
const loginJsUi = loginJs
  .replace(/\/\*[\s\S]*?\*\//g, '')    // 块注释
  .replace(/^[ \t]*\/\/.*$/gm, '');    // 行注释

check('扫码提示语统一为「请用手机浏览器扫码打开」（本机 / 公网同一套）',
  /用手机浏览器扫码打开/.test(loginJsUi));
check('界面文案里不出现「微信 / 相机」（只说浏览器，不解释谁不行）',
  !/微信|相机/.test(loginJsUi));
check('底部扫码 App 只剩「浏览器」一个，且不再按部署形态分叉',
  !/SCAN_APPS_LOCAL|SCAN_APPS_PUBLIC/.test(loginJs) &&
  /const SCAN_APPS = \[\s*\{\s*name:\s*"浏览器"/.test(loginJs));

const loginHtml = read('frontend/login.html');
check('登录页 HTML 里也不出现「微信 / 相机」（静态兜底文案同样要干净）',
  !/微信|相机/.test(loginHtml));

/* ============================================================
   B. 活服务契约
   ============================================================ */
console.log('\n--- B. 活服务契约 ---');

let alive = false;
try {
  const r = await fetch(`${BASE}/api/ping`, { signal: AbortSignal.timeout(6000) });
  alive = r.ok;
} catch { alive = false; }

if (!alive) {
  console.log(`  [SKIP] ${BASE} 上没有后端在跑，跳过 B 段（A 段结论仍然有效）`);
} else {
  const uname = 'tk' + Date.now().toString().slice(-8);
  const reg = await fetch(`${BASE}/api/auth/register`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: uname, password: 'test123456' }),
  });
  const regBody = await reg.json().catch(() => ({}));
  const token = regBody.access_token || '';
  check('能注册并拿到 token', reg.status === 200 && !!token, `HTTP ${reg.status}`);

  const me = async (headers) => {
    const r = await fetch(`${BASE}/api/auth/me`, { headers });
    let body = {};
    try { body = await r.json(); } catch { /* 忽略 */ }
    return { status: r.status, detail: body.detail || '', username: body.username || '' };
  };

  const a = await me({ 'X-Campus-Token': token });
  check('X-Campus-Token 能认证（新的主路径）',
    a.status === 200 && a.username === uname, `HTTP ${a.status}`);

  const b = await me({ Authorization: 'Bearer ' + token });
  check('Authorization: Bearer 仍能认证（老路径没被砍）',
    b.status === 200 && b.username === uname, `HTTP ${b.status}`);

  const c = await me({ 'X-Campus-Token': token, Authorization: 'Bearer ' + token });
  check('两个头都带时能认证（前端实际行为）', c.status === 200, `HTTP ${c.status}`);

  /* 本文件的核心断言：精确复现 token 过期后前端死循环的场景 ——
*/
  const d = await me({ 'X-Campus-Token': token, Authorization: 'Bearer GATEWAY-INJECTED-GARBAGE' });
  check('坏 Authorization + 好 X-Campus-Token 仍然认证通过（线上死循环的复现与防线）',
    d.status === 200 && d.username === uname, `HTTP ${d.status} ${d.detail}`);

  const e = await me({ Authorization: 'Bearer GATEWAY-INJECTED-GARBAGE' });
  check('只有坏 token 时报「登录状态已过期」（而不是放行）',
    e.status === 401 && e.detail.includes('已过期'), `HTTP ${e.status} ${e.detail}`);

  const f = await me({});
  check('完全不带 token 时报「你还没有登录」（两种 401 语义不能混）',
    f.status === 401 && f.detail.includes('你还没有登录'), `HTTP ${f.status} ${f.detail}`);

  const g = await me({ Authorization: 'Basic abcdef' });
  check('Authorization 不是 Bearer 时报「你还没有登录」',
    g.status === 401 && g.detail.includes('你还没有登录'), `HTTP ${g.status} ${g.detail}`);

  /* 空的自定义头不能让请求"短路"掉 Authorization 回退 */
  const h = await me({ 'X-Campus-Token': '   ', Authorization: 'Bearer ' + token });
  check('自定义头是空白字符时回退到 Authorization（别把空串当有效值）',
    h.status === 200, `HTTP ${h.status} ${h.detail}`);
}

const pass = results.filter((r) => r.ok).length;
console.log('\n' + '='.repeat(60));
console.log(`  结论: ${pass} 通过 / ${results.length - pass} 失败`);
console.log('='.repeat(60));
process.exit(pass === results.length ? 0 : 1);
