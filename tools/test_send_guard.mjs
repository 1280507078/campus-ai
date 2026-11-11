/* 「发送」按钮的并发守卫：等回复时再按一次回车，不能再发一轮。

   跑法（先起后端；前端由后端挂在 /app）：
     CAMPUS_BASE=http://127.0.0.1:8015 node tools/test_send_guard.mjs

   ## 为什么用真实浏览器

   页面把回车写成内联 `onkeydown="sendPlan()"` / `onkeydown="send()"`，
   而 `btn.disabled = true` 只挡点击、**挡不住这个内联处理器**。
   这种"看起来防住了、其实没防住"的路径，静态检查读不出来，
   必须在页面里真的连按两次、数一数发了几次请求。

   错的时候：两次请求并发出行，模型额度翻倍；两条回复按返回先后插入，
   晚发的那句可能先显示，上下文（history）也会取到对方尚未落定的状态。

   注意：拦截接口后**不真的调模型**，所以这个用例不花钱。
*/
import pw from 'playwright';

const { chromium } = pw;
const BASE = (process.env.CAMPUS_BASE || 'http://127.0.0.1:8015').replace(/\/+$/, '');

let pass = 0, fail = 0;
function check(title, cond, detail = "") {
  if (cond) { pass++; console.log(`  [PASS] ${title}` + (detail ? `  ${detail}` : "")); }
  else { fail++; console.log(`  [FAIL] ${title}  ${detail}`); }
}

async function newUserToken() {
  const name = 'guard_' + Math.random().toString(36).slice(2, 10);
  const res = await fetch(`${BASE}/api/auth/register`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: name, password: 'guard-pass-123' }),
  });
  if (!res.ok) throw new Error(`注册失败 ${res.status}: ${await res.text()}`);
  return (await res.json()).access_token;
}

const token = await newUserToken();
const browser = await chromium.launch();
const ctx = await browser.newContext();
await ctx.addInitScript((t) => {
  localStorage.setItem('token', t);
}, token);
const page = await ctx.newPage();

let hits = 0;
await page.route('**/api/planner/plan', async (route) => {
  hits++;
  // 留出足够时间让第二次调用发生；真实模型要几秒，这里 600ms 够用
  await new Promise((r) => setTimeout(r, 600));
  await route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ plan: '【测试】收到了。', trace: [], usage: null, action: null }),
  });
});
let emoHits = 0;
await page.route('**/api/emotion/chat', async (route) => {
  emoHits++;
  await new Promise((r) => setTimeout(r, 600));
  await route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ reply: '我在听。' }),
  });
});

console.log('\n--- AI 伴学：连发两次只走一轮 ---');
await page.goto(`${BASE}/app/plan.html`, { waitUntil: 'networkidle' });
await page.fill('#plan-msg', '现在几点');
// ⚠️ 必须在**同一个同步块**里发两次：`page.evaluate(() => sendPlan())`
//    会等 Promise 落定，等于串行，测不到并发。
//    这里模拟「发出后输入框被清空 -> 用户又打一句 -> 再敲回车」。
await page.evaluate(() => {
  sendPlan();
  document.getElementById('plan-msg').value = '那明天呢';
  sendPlan();
});
await page.waitForTimeout(1400);
check('只发出一次 /planner/plan', hits === 1, `hits=${hits}`);
const toast1 = await page.textContent('.toast').catch(() => '');
check('给了「还在答」的提示', /还在答/.test(toast1 || ''), String(toast1).slice(0, 40));

// 这一轮结束后必须能正常再发 —— 守卫不能把输入框永久锁死
const before = hits;
await page.fill('#plan-msg', '现在几点');
await page.evaluate(() => sendPlan());
await page.waitForTimeout(900);
check('上一轮结束后能继续发', hits === before + 1, `hits=${hits}`);

console.log('\n--- 情绪陪伴：连发两次只走一轮 ---');
await page.goto(`${BASE}/app/emotion-chat.html`, { waitUntil: 'networkidle' });
await page.fill('#msg', '我有点累');
await page.evaluate(() => {
  send();
  document.getElementById('msg').value = '今天特别累';
  send();
});
await page.waitForTimeout(1400);
check('只发出一次 /emotion/chat', emoHits === 1, `hits=${emoHits}`);
const toast2 = await page.textContent('.toast').catch(() => '');
check('给了「还在写」的提示', /还在写/.test(toast2 || ''), String(toast2).slice(0, 40));

console.log('\n--- 脏课表：后端丢掉的行要当面说清楚 ---');
// 错的时候：接口返回 ok，页面只弹「时间表已保存」，用户以为全存上了；
// 刷新后那门课消失，却找不到任何提示。
await page.goto(`${BASE}/app/plan.html`, { waitUntil: 'networkidle' });
const skipped = await page.evaluate(async () => {
  courses = [{ date: '2026-13-45', name: '幽灵课', slot_order: 3, type: 'course' }];
  await saveTimetable({ quiet: true });
  const el = document.querySelector('.toast');
  return el ? el.textContent : '';
});
check('提示「没能保存」', /没能保存/.test(skipped || ''), String(skipped).slice(0, 60));
check('提示里带原因', /日期/.test(skipped || ''), String(skipped).slice(0, 60));

await browser.close();
console.log(`\n结论：${pass} 通过 / ${fail} 失败`);
process.exit(fail ? 1 : 0);
