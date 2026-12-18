/* 无障碍（a11y）审计：用 axe-core 把全站页面扫一遍，按 WCAG 2.1 A/AA 规则判。

   跑法（先起后端，本树前端挂在 /app）：
     cd backend && PORT=8011 python main.py
     node tools/audit_a11y.mjs # 默认扫 http://127.0.0.1:8011/app
     CAMPUS_BASE=http://127.0.0.1:8000 node tools/audit_a11y.mjs

   ## 为什么单独做一个审计脚本，而不是塞进 test_site_smoke.mjs

   smoke 判的是「页面有没有报错/白屏」，是**能跑**；axe 判的是「看不看得见、
   读屏读不读得出来」，是**能用**。两者失败的后果完全不同：
   白屏一眼就发现，而「浅灰字放在白底上」这种事，视力正常的人在好显示器上
   根本看不出来 —— `--ink-faint` 若用 #8b94a8，对比度只有 3.04:1，
   低于 WCAG AA 正文要求的 4.5:1；#646e85 才够。
   这种问题靠人眼看着改是改不干净的，必须有机器逐条算。

   ## 三轮扫描：浅色 + 护眼 + 黑夜

   主题是**令牌覆盖**实现的（同一个类名换个 CSS 变量），所以浅色跑通不代表
   另外两套也通：护眼是暖纸色底，黑夜是深底，同一种灰字在两套底上的对比度
   完全不同。护眼与黑夜各只挑三页：它们承载了全站 90% 的文字
   （登录 / 首页 / 学业规划），其余页面与它们共用令牌。

   ## 结果怎么读

   - `critical` / `serious`：必须修，**脚本会以非 0 退出**（CI 里能挡住回归）。
   - `moderate` / `minor`：打印出来但不判失败。典型是「表单缺少 autocomplete」
     这类，修了更好但不影响能不能用 —— 如果连它一起判死，这个脚本会长期飘红，
     然后所有人开始无视它（比不跑更糟）。
*/
import pw from 'playwright';
import { AxeBuilder } from '@axe-core/playwright';

const { chromium } = pw;

const API = process.env.CAMPUS_BASE
  || `http://127.0.0.1:${process.env.CAMPUS_API_PORT || '8011'}`;
const BASE = API + '/app';

/* 沙箱/离线机上的 Chromium 是预先下载的固定版本，playwright 包升过版会去找
   另一个 build 号，报 "Executable doesn't exist" —— 看着像页面坏了，是
   环境对不上。所以显式指定，找不到再退回让 playwright 自己找。
*/
const CHROME = process.env.CHROME_PATH || (() => {
  const p = `${process.env.LOCALAPPDATA || ''}\\ms-playwright\\chromium-1248\\chrome-win64\\chrome.exe`;
  return process.platform === 'win32' ? p : undefined;
})();

// 开发包比竞赛包多 3 页（待办 / 食堂档口 / 情绪趋势），必须一起扫，
//   否则「17 页全清」这句话只对 14 页成立。
//   nav.html（地图页）与竞赛树一样不扫：它整页是 canvas + 第三方地图控件，
//   axe 对 canvas 内部的判定没有意义，扫出来全是噪音。
const PAGES = [
  'index.html', 'plan.html', 'planner.html', 'reminder.html', 'account.html',
  'emotion-chat.html', 'emotion-quiz.html', 'emotion-result.html',
  'login.html', 'scan-confirm.html', 'feedback.html', 'forgot.html',
  'admin-data.html', 'admin-feedback.html',
  'todo.html', 'canteen.html', 'emotion-trend.html',
];
/* 护眼与黑夜各只扫这三页（承载全站绝大部分文字）。其余页面共用令牌。 */
const THEME_PAGES = ['login.html', 'index.html', 'planner.html'];
const DARK_PAGES = THEME_PAGES;
const EYE_PAGES = THEME_PAGES;

const RULE_TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'];

// ---------------------------------------------------------------- 拿一个 token
// 受保护页面在未登录时会重定向到登录页，扫到的就不是目标页面了。
const uname = 'ax' + Date.now().toString().slice(-8);
let token = '';
try {
  const r = await fetch(`${API}/api/auth/register`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: uname, password: 'test123456' }),
  });
  token = (await r.json()).access_token || '';
} catch (e) {
  console.warn(`[WARN] 注册临时账号失败，受保护页面可能被重定向：${String(e).slice(0, 80)}`);
}
console.log(token ? `临时账号 ${uname} 已就绪\n` : '');

const browser = await chromium.launch({
  executablePath: CHROME, args: ['--no-sandbox', '--disable-dev-shm-usage'],
});

const all = [];   // {page, theme, id, impact, help, nodes:[selector]}

async function runGroup(ctx, pages, theme) {
  for (const name of pages) {
    let page = await ctx.newPage();
    try {
      let resp;
      try {
        resp = await page.goto(`${BASE}/${name}`, { waitUntil: 'networkidle', timeout: 25000 });
      } catch (e) {
        // CI 上曾出现单页 25 秒内未达到 networkidle 的瞬时超时；换新页重试一次再判定
        if (!/Timeout/i.test(String(e))) throw e;
        await page.close();
        page = await ctx.newPage();
        resp = await page.goto(`${BASE}/${name}`, { waitUntil: 'networkidle', timeout: 45000 });
      }
      if (!resp || !resp.ok()) {
        console.log(`  [SKIP] ${name.padEnd(22)} HTTP ${resp ? resp.status() : '?'}`);
        continue;
      }
      await page.waitForTimeout(500);   // 让首屏动画/异步渲染落定，免得扫到半成品
      const res = await new AxeBuilder({ page }).withTags(RULE_TAGS).analyze();
      const v = res.violations || [];
      const bad = v.filter(x => x.impact === 'critical' || x.impact === 'serious');
      const mark = bad.length ? '[FAIL]' : (v.length ? '[WARN]' : '[PASS]');
      const label = { dark: '黑夜 ', eye: '护眼 ' }[theme] || '';
      console.log(`  ${mark} ${label + name}`.padEnd(34)
        + `严重=${bad.length} 全部=${v.length}`);
      for (const x of v) {
        const nodes = (x.nodes || []).map(n => n.target && n.target.join(' ')).filter(Boolean);
        all.push({ page: name, theme, id: x.id, impact: x.impact,
                   help: x.help, nodes: nodes.slice(0, 4), count: nodes.length });
        if (x.impact === 'critical' || x.impact === 'serious') {
          console.log(`         · ${x.id} (${x.impact}) ${x.help}`);
          // 对比度这类问题，**必须有具体数字才修得动**：axe 的 failureSummary 里带着
          // 「2.9:1，要求 4.5:1」这样的原文，只给选择器等于让人去猜。
          for (const n of (x.nodes || []).slice(0, 3)) {
            console.log(`           ${(n.target || []).join(' ')}`);
            const fs = String(n.failureSummary || '').replace(/\s+/g, ' ').trim();
            if (fs) console.log(`             ${fs.slice(0, 160)}`);
          }
        }
      }
    } catch (e) {
      console.log(`  [ERR ] ${name.padEnd(22)} ${String(e).slice(0, 70)}`);
      all.push({ page: name, theme, id: 'harness-error', impact: 'serious',
                 help: String(e).slice(0, 200), nodes: [], count: 0 });
    }
    await page.close();
  }
}

/* 时钟与时区固定：节次列里「当前这一段作息」的那几行（`.slot-times .on`）
   只在作息时间内的某几行出现 —— 同一份代码夜里扫就少一种状态、白天扫才看得见。
   固定到周一 09:00（学校所在时区），每次扫描的 DOM 完全一致，结果只取决于代码。
   只冻结 Date，不接管定时器：页面里的动画与异步渲染照常推进。 */
const FIXED_NOW = new Date('2026-11-23T09:00:00+08:00');
async function auditContext(extra = {}) {
  const c = await browser.newContext({
    viewport: { width: 1280, height: 900 },
    timezoneId: 'Asia/Shanghai',
    ...extra,
  });
  await c.clock.setFixedTime(FIXED_NOW);
  return c;
}

const ctx = await auditContext();
if (token) {
  await ctx.addInitScript((t) => { try { localStorage.setItem('token', t); } catch {} }, token);
}

console.log('--- 浅色主题 ---');
await runGroup(ctx, PAGES, 'light');

console.log('\n--- 护眼主题（暖纸底：同一套令牌，对比度要重算）---');
const eyeCtx = await auditContext();
await eyeCtx.addInitScript((t) => {
  try {
    localStorage.setItem('theme', 'eye');
    if (t) localStorage.setItem('token', t);
  } catch {}
}, token);
await runGroup(eyeCtx, EYE_PAGES, 'eye');

console.log('\n--- 黑夜主题（令牌覆盖后重新算对比度）---');
const darkCtx = await auditContext();
await darkCtx.addInitScript((t) => {
  try {
    localStorage.setItem('theme', 'dark');
    if (t) localStorage.setItem('token', t);
  } catch {}
}, token);
await runGroup(darkCtx, DARK_PAGES, 'dark');

/* ------------------------------------------------------------------ 键盘
   axe 只判"静态结构"，判不了「按下去会发生什么」。这一节真的敲键盘：
   纯键盘用户和读屏用户能不能进来、出去、知道自己在哪儿。

   这些点在改版时**不会报错、也不会白屏**：焦点停在 body、Esc 收不起菜单、
     焦点被留在已隐藏的元素里 —— 页面看着一切正常，只有不用鼠标的人才发现。
   所以放进审计里一起跑，跟对比度一样当硬指标。
*/
const kb = [];
const kchk = (title, cond, detail = '') => {
  kb.push({ title, ok: !!cond, detail });
  console.log(`  ${cond ? '[PASS]' : '[FAIL]'} ${title}${detail ? '  ' + detail : ''}`);
};

console.log('\n--- 键盘与焦点 ---');
{
  const page = await ctx.newPage();
  await page.goto(`${BASE}/index.html`, { waitUntil: 'networkidle' });
  await page.waitForTimeout(400);

  await page.keyboard.press('Tab');
  const firstIsSkip = await page.evaluate(() =>
    document.activeElement?.classList.contains('skip-link'));
  kchk('第一次 Tab 落在「跳到主要内容」', firstIsSkip);

  await page.keyboard.press('Enter');
  await page.waitForTimeout(250);
  const inMain = await page.evaluate(() =>
    !!(document.activeElement && document.activeElement.closest('main')));
  kchk('按 Enter 后焦点进了 main（不是只改 hash）', inMain);

  const cur = await page.locator('body > .topbar nav [aria-current="page"]').count();
  kchk('当前页在导航里有 aria-current', cur === 1, `${cur} 个`);

  // 主题菜单：方向键能开、能在选项间走、Esc 收起并回焦
  await page.locator('.theme-btn').focus();
  await page.keyboard.press('ArrowDown');
  await page.waitForTimeout(150);
  const opened = await page.evaluate(() => !document.querySelector('.theme-menu').hidden);
  const onOption = await page.evaluate(() =>
    !!document.activeElement?.closest('.theme-menu'));
  kchk('主题菜单：方向键打开并把焦点送进选项', opened && onOption);

  const before = await page.evaluate(() => document.activeElement?.dataset?.themeId || '');
  await page.keyboard.press('ArrowDown');
  await page.waitForTimeout(100);
  const after = await page.evaluate(() => document.activeElement?.dataset?.themeId || '');
  kchk('主题菜单：再按方向键焦点移到下一项', !!after && after !== before, `${before} → ${after}`);

  await page.keyboard.press('Escape');
  await page.waitForTimeout(150);
  const closed = await page.evaluate(() => ({
    hidden: document.querySelector('.theme-menu').hidden,
    onBtn: document.activeElement?.classList.contains('theme-btn'),
  }));
  kchk('主题菜单：Esc 收起且焦点回到按钮', closed.hidden && closed.onBtn,
    JSON.stringify(closed));
  await page.close();
}

{
  const page = await ctx.newPage();
  await page.goto(`${BASE}/nav.html`, { waitUntil: 'networkidle' });
  await page.waitForTimeout(900);
  await page.locator('#y-fab').focus();
  await page.keyboard.press('Enter');
  await page.waitForTimeout(400);
  const inPanel = await page.evaluate(() =>
    !!document.activeElement?.closest('#y-panel'));
  kchk('小Y：打开后焦点进面板（不是留在悬浮球上）', inPanel);

  await page.keyboard.press('Escape');
  await page.waitForTimeout(300);
  const back = await page.evaluate(() => ({
    hidden: document.querySelector('#y-panel').hidden,
    onFab: document.activeElement?.id === 'y-fab',
  }));
  kchk('小Y：Esc 收起且焦点回到悬浮球', back.hidden && back.onFab, JSON.stringify(back));
  await page.close();
}

await browser.close();

// ------------------------------------------------------------------ 汇总
const bad = all.filter(x => x.impact === 'critical' || x.impact === 'serious');
console.log('\n' + '='.repeat(64));
console.log(`  规则集合: ${RULE_TAGS.join(' / ')}（WCAG 2.1 A + AA）`);
console.log(`  扫描页面: 浅色 ${PAGES.length} 页 + 护眼 ${EYE_PAGES.length} 页 + 黑夜 ${DARK_PAGES.length} 页`);
if (all.length) {
  const byRule = {};
  for (const x of all) {
    const k = `${x.id} (${x.impact})`;
    byRule[k] = byRule[k] || { n: 0, pages: new Set(), help: x.help };
    byRule[k].n += 1;
    byRule[k].pages.add(x.page);
  }
  console.log('\n  命中的规则:');
  for (const [k, v] of Object.entries(byRule).sort((a, b) => b[1].n - a[1].n)) {
    console.log(`    ${k}  出现 ${v.n} 次 / ${v.pages.size} 页  ${v.help}`);
  }
}
console.log('\n' + '='.repeat(64));
console.log(bad.length
  ? `  结论: ${bad.length} 处 serious/critical 违规，必须修`
  : '  结论: 无 serious/critical 违规（moderate/minor 见上）');
const kbFail = kb.filter(x => !x.ok);
console.log(kbFail.length
  ? `  键盘: ${kbFail.length} 项失败 —— ${kbFail.map(x => x.title).join('；')}`
  : `  键盘: ${kb.length} 项全通过`);
console.log('='.repeat(64) + '\n');

process.exit(bad.length || kbFail.length ? 1 : 0);
