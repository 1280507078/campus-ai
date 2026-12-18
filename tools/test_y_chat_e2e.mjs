/*
 * 地图页小Y（js/y-chat.js）的行为测试包含意图矩阵、健壮性及语音桩测试。
 *
 * 测试执行方法：
 * 1. 启动后端服务
 *    ```
 *    cd backend && PORT=8011 python main.py
 *    ```
 * 2. 执行前端测试
 *    ```
 *    node tools/test_y_chat_e2e.mjs
 *    ```
 * 3. 配置测试环境
 *    ```
 *    CAMPUS_BASE=http://127.0.0.1:8013 node tools/test_y_chat_e2e.mjs
 *    ```
 * 4. 处理依赖问题
 *    ```
 *    NODE_PATH=C:/Users/z1280/node_modules node tools/test_y_chat_e2e.mjs
 *    ```
 *
 * 不纳入 run_all_tests.py 的原因：
 * 1. run_all_tests.py 需要三个测试环境不具备的条件：真实后端、地图SDK密钥、浏览器定位。
 * 2. 契约测试（test_y_chat_contract.py）为静态测试，可在任何机器上执行。
 * 3. 本测试脚本为动态执行测试，需手动调整参数后运行，不适合纳入CI流程。
 *
 * 测试内容：
 * ① 意图矩阵：验证同一语句的意图解析路径。
 *    - 复现问题：答错但看似正确的情况，如：
 *      - 语句「我现在去食堂怎么走」被解析为起点「我现在」。
 *      - 语句「图书馆几点关门」被解析为当前时间查询。
 *      - 清除路线后，「当前路线」仍显示有效路线。
 *    - 每个问题均有可复现的案例。
 * ② 健壮性：验证系统对异常输入的处理能力。
 *    - 测试内容：注入攻击、600字长文本、emoji、零宽字符、纯空格、连续输入、重复提问。
 *    - 测试目标：确保系统不会将异常字符识别为地名。
 * ③ 语音桩：使用可编程的模拟语音识别及合成模块。
 *    - 测试目的：
 *      - 验证语音中断处理：测试半句语音暂停两秒后的完整句识别。
 *      - 验证静音处理：测试12秒无语音输入后的系统行为。
 *    - 测试原因：真实麦克风无法在自动化测试中模拟上述场景。
 */
import { chromium } from 'playwright';

const BASE = process.env.CAMPUS_BASE
  || `http://127.0.0.1:${process.env.CAMPUS_API_PORT || '8011'}`;
const USER = process.env.CAMPUS_USER || 'demo';
const PASS = process.env.CAMPUS_PASS || 'demo123456';
/* 站在图书馆点上：所有「最近/我在哪」的期望值都以它为基准 */
const HERE = { latitude: 26.003678, longitude: 119.447093 };

let pass = 0, fail = 0;
const fails = [];
function chk(name, ok, extra) {
  if (ok) { pass++; return; }
  fail++;
  fails.push(name + (extra ? '  → ' + extra : ''));
}

const browser = await chromium.launch();

async function newPage(extra) {
  const ctx = await browser.newContext({
    viewport: { width: 1280, height: 880 },
    geolocation: HERE, permissions: ['geolocation'],
    ...(extra || {}),
  });
  const p = await ctx.newPage();
  p.on('pageerror', (e) => {
    if (/ViewTransition/.test(String(e))) return;
    fail++;
    fails.push('页面报错：' + String(e).slice(0, 120));
  });
  await p.goto(BASE + '/app/login.html', { waitUntil: 'domcontentloaded' });
  await p.fill('#login-username', USER);
  await p.fill('#login-password', PASS);
  await p.click('button[type=submit]');
  await p.waitForTimeout(1700);
  return { ctx, p };
}

/* 打开地图页并展开面板：地图 SDK 初始化要几秒，短了会拿不到点位 */
async function openPanel(p) {
  await p.goto(BASE + '/app/nav.html', { waitUntil: 'domcontentloaded' });
  await p.waitForTimeout(6000);
  await p.click('#y-fab');
  await p.waitForTimeout(350);
}

async function say(p, q) {
  const n0 = await p.locator('.y-msg').count();
  await p.fill('#y-input', q);
  await p.press('#y-input', 'Enter');
  await p.waitForFunction(
    (n) => !document.getElementById('y-input').disabled
      && document.querySelectorAll('.y-msg').length > n,
    n0, { timeout: 30000 });
  await p.waitForTimeout(120);
  const answer = await p.locator('.y-msg.ai .y-bubble').last().innerText();
  const state = await p.evaluate(() => ({
    from: (document.getElementById('origin') || {}).value || '',
    dest: (document.getElementById('dest') || {}).value || '',
    meta: document.querySelectorAll('#route-steps .route-meta').length,
    chips: document.querySelectorAll('.y-quick .y-q').length,
  }));
  return { answer, state };
}

/* ======================= 一、意图矩阵 ======================= */
console.log('\n=== ① 意图矩阵 ===');
{
  const { ctx, p } = await newPage();
  await openPanel(p);

  /* [分组, 说法, 回答要匹配, 额外要求] */
  const CASES = [
    ['路线', '从图书馆到东区餐厅怎么走', /画好了/, { dest: '东区餐厅' }],
    ['路线', '图书馆到东区餐厅', /画好了/, { dest: '东区餐厅' }],
    ['路线', '从图书馆走到东区餐厅', /画好了/, {}],
    ['路线', '我想从图书馆去游泳馆', /画好了/, { dest: '游泳馆' }],
    ['路线', '我要去图书馆', /画好了/, {}],
    ['路线', '图书馆', /画好了/, {}],
    ['路线', '咋去游泳馆', /画好了/, {}],
    ['路线', '图书馆到东区餐厅要多长时间', /画好了/, {}],
    ['路线', '我在图书馆，要去东区餐厅', /画好了/, {}],
    ['反问', '带我去食堂', /好几处|哪一处/, { chips: 1 }],
    ['反问', '我要回宿舍', /好几处|哪一处/, { chips: 1 }],
    ['位置', '图书馆在哪', /在这儿|移过去/, {}],
    ['位置', '游泳馆在什么地方', /在这儿|移过去/, {}],
    ['位置', '东区餐厅位置在哪', /在这儿|移过去/, {}],
    ['位置', '知行楼在哪', /在这儿|移过去/, {}],
    ['附近', '最近的食堂', /最近的食堂是/, { chips: 1 }],
    ['附近', '我附近有什么', /附近最近的三处/, {}],
    ['附近', '图书馆附近', /附近最近的三处|最近的/, {}],
    ['附近', '从图书馆到最近的食堂怎么走', /画好了/, {}],
    ['吃的', '想吃什么', /处吃处/, { chips: 1 }],
    ['吃的', '饿了', /处吃处|几处/, { chips: 1 }],
    ['吃的', '食堂在哪', /好几处|哪一处/, { chips: 1 }],
    ['天气', '今天天气怎么样', /度/, {}],
    ['天气', '明天要带伞吗', /要带|没雨|没下雨|没拿到|只有今天的实况/, {}],
    ['时间', '现在几点', /现在 \d+ 点/, {}],
    ['时间', '今天星期几', /今天周/, {}],
    ['寒暄', '你好', /要去哪儿|我在/, {}],
    ['寒暄', '谢谢你', /不客气|客气|不用谢/, {}],
    ['寒暄', '你是谁', /我是小Y/, {}],
    // 文案是「① 带路 / ② 找地方…」的分条清单（不是「我会四件事」）
    ['能力', '你会什么', /① 带路|能帮你这些/, { chips: 4 }],
    ['寒暄', '我迷路了', /定位到我|别急/, {}],
    ['寒暄', '我到了', /到了就好/, {}],
    ['课表', '我这周有几节课', /这周 (还有 |共 )?\d+ 节|这周没课|课表还是空的/, {}],
    ['拒答', '我最近压力好大', /答不了|不接|接不住|情绪/, {}],
    ['拒答', '休学怎么办', /答不了|不接|接不住|学业规划/, {}],
    ['拒答', '图书馆几点关门', /开放和营业时间/, {}],
    ['拒答', '帮我写论文', /没有资料|学业规划/, {}],
    ['校外', '去福州火车站', /在校外/, {}],
    ['未知', '从图书馆到火星怎么走', /没有「火星」/, {}],
    ['未知', '东区7号楼怎么走', /你是想去|没有「东区7号楼」/, { chips: 1 }],
    ['未知', '北门停车场在哪', /没在导航图上/, {}],
    ['脏输入', '从 图书馆 到 东区 餐厅 怎么走', /画好了/, {}],
    ['脏输入', '从图使馆到游泳管怎么走', /画好了/, {}],
    ['控制', '当前路线', /现在这条|还没画路线/, {}],
    ['控制', '这条路怎么走', /步|不用拐弯|还没画路线/, {}],
    ['控制', '再画一次', /画好了|还没画过路线/, {}],
    ['控制', '清除路线', /收起来|清掉/, { dest: '' }],
    ['控制', '当前路线（清完后）', /还没画路线/, {}],
    ['控制', '我在哪', /你在|你就在|没拿到/, {}],
    ['位置', '我在哪边', /你在|你就在|没拿到/, {}],
  ];

  for (const [group, q, re, want] of CASES) {
    const { answer, state } = await say(p, q);
    const bad = [];
    if (!re.test(answer)) bad.push('文案：' + answer.replace(/\n/g, ' ').slice(0, 70));
    if (want.dest !== undefined && state.dest !== want.dest) bad.push('终点=' + (state.dest || '(空)'));
    if (want.chips && state.chips < want.chips) bad.push('胶囊=' + state.chips);
    chk('[' + group + '] ' + q, bad.length === 0, bad.join(' / '));
  }
  console.log('  共 ' + CASES.length + ' 条');

  /* ---- 追问 / 清单 / 距离 / 视野 ----
     这些都要看上一句留下的状态，所以按顺序单独跑：矩阵末尾已经把路线清掉了，
     先重新画一条，否则「多远」问的是空。 */
  console.log('  —— 追问与清单 ——');
  await say(p, '从图书馆到东区餐厅怎么走');
  const MORE = [
    ['追问', '多远', /米|分钟|还没画路线/, {}],
    ['追问', '还要走多久', /分钟|还没画路线/, {}],
    ['追问', '这条路线怎么走', /步|不用拐弯/, {}],
    ['清单', '有几个食堂', /处：/, { chips: 1 }],
    ['清单', '食堂有哪些', /处：/, { chips: 1 }],
    ['清单', '那宿舍呢', /处：/, { chips: 1 }],
    ['清单', '学校有什么', /图上一共/, {}],
    ['追问', '换一家', /那就换|没别的|没有可换/, { chips: 1 }],
    ['距离', '图书馆离游泳馆多远', /直线约|就在旁边/, { chips: 1 }],
    ['距离', '我离图书馆多远', /你离|算不出/, {}],
    ['距离', '距离图书馆多远', /你离|算不出/, {}],
    ['附近', '图书馆旁边有什么', /附近最近的三处|最近的/, {}],
    ['地图', '放大一点', /放大了|已经放到最大|地图还没/, {}],
    ['地图', '看全图', /全图|地图还没/, {}],
    ['路线', '从图书馆到图书馆', /不用走/, {}],
    ['追问', '那图书馆呢', /在这儿|带你过去/, { chips: 1 }],
    ['追问', '没听清', /在这儿|带你过去/, {}],
    ['方位', '图书馆在操场的哪边', /的.*边，直线约/, {}],
    ['方位', '我往哪走能到游泳馆', /朝.*走/, {}],
    ['控制', '全部显示', /都放出来了/, {}],
    ['脏输入', '嗯嗯那个图书馆在哪', /在这儿|移过去/, {}],
    ['脏输入', '请问一下从图书馆到东区餐厅怎么走', /画好了/, {}],
    ['问答', '学校有游泳馆吗', /有，「游泳馆」/, { chips: 1 }],
    ['问答', '有没有食堂', /处：/, { chips: 1 }],
    ['问答', '算了', /先这样|我在这儿/, {}],
    /* 起点是「这」：要现定位，headless 偶尔拿不到 —— 两种结果都算对 */
    ['路线', '从这到最近的食堂怎么走', /画好了|没拿到你的位置|没能定位|没给我定位/, {}],
    ['路线', '最近的食堂怎么走', /画好了|没拿到你的位置|没能定位|没给我定位/, {}],
    ['路线', '去最近的食堂', /画好了|没拿到你的位置|没能定位|没给我定位/, {}],
    ['未知', '有没有快递', /快递/, {}],
    ['未知', '厕所在哪', /没收录|不敢|说不准/, {}],
    /*
 * 当起点为「我的位置」时，headless浏览器可能无法获取定位结果。
 * - 两种结果均视为有效：系统应避免无响应。
 */
    ['祈使', '带我去最近的食堂', /画好了|没拿到你的位置|没能定位|没给我定位/, {}],
    ['控制', '反过来走', /反过来得先知道终点|画好了/, {}],
    ['路线', '从图书馆到东区餐厅怎么走', /画好了/, { dest: '东区餐厅' }],
    ['控制', '反过来走', /画好了/, { dest: '图书馆' }],
    /* 某个点 / 两个点 / 远不远：问的是距离，不要答成「附近三处」或直接画线
*/
    ['距离', '最近的操场', /离「操场」|没拿到你的位置/, { chips: 1 }],
    ['距离', '最近的便利店', /7-ELEVEn|没拿到你的位置/, { chips: 1 }],
    ['比较', '图书馆和游泳馆哪个近', /更近|差不多|没拿到你的位置/, { chips: 1 }],
    ['比较', '食堂和图书馆哪个近', /好几处|哪一处/, { chips: 2 }],
    ['距离', '图书馆远不远', /你离|没拿到/, {}],
    ['路线', '从宿舍出发去东区餐厅', /好几处|画好了/, { chips: 1 }],
    ['问答', '食堂人多吗', /没有数据/, {}],
    ['路线', '我要去上课', /楼名|课表/, {}],
  ];
  for (const [group, q, re, want] of MORE) {
    const { answer, state } = await say(p, q);
    const bad = [];
    if (!re.test(answer)) bad.push('文案：' + answer.replace(/\n/g, ' ').slice(0, 70));
    if (want.chips && state.chips < want.chips) bad.push('胶囊=' + state.chips);
    if (want.dest !== undefined && state.dest !== want.dest) bad.push('终点=' + (state.dest || '(空)'));
    chk('[' + group + '] ' + q, bad.length === 0, bad.join(' / '));
  }
  console.log('  共 ' + MORE.length + ' 条');

  /* 对于报位置、回程、口头应答等指令，若未匹配特定处理流程，则进入兜底逻辑。 */
  console.log('  —— 报位置与回程 ——');
  /* 先画一条「从别处到图书馆」，再说「我在图书馆」：
     旧起点与上报的位置不一致，那条线就该被收掉。 */
  await say(p, '从东区餐厅到图书馆怎么走');
  {
    const { answer, state } = await say(p, '我在图书馆');
    chk('[位置] 我在图书馆 是报位置，不是要导航',
      /记下了，起点是/.test(answer), answer.replace(/\n/g, ' ').slice(0, 70));
    chk('[位置] 起点真的写进了输入框', state.from === '图书馆', state.from);
    chk('[位置] 从别处出发的旧路线收掉了（摘要与起点不打架）',
      state.meta === 0 && state.dest === '', JSON.stringify(state));
  }
  {
    const { answer, state } = await say(p, '去食堂');
    chk('[位置] 报完位置接着说去食堂，直接问哪一处',
      /好几处/.test(answer) && state.chips >= 5, answer.slice(0, 60) + ' / chips=' + state.chips);
  }
  /* 点第一颗胶囊：应当接着从「图书馆」出发，而不是回到系统的位置
*/
  await p.locator('.y-quick .y-q').first().click();
  await p.waitForTimeout(1600);
  const fromChip = await p.evaluate(() => ({
    from: (document.getElementById('origin') || {}).value || '',
    dest: (document.getElementById('dest') || {}).value || '',
  }));
  chk('[位置] 胶囊点下去，起点沿用刚报的图书馆',
    fromChip.from === '图书馆' && fromChip.dest !== '', JSON.stringify(fromChip));

  for (const [q, re] of [
    ['回去', /画好了/],
    ['怎么回去', /画好了/],
    ['去刚才那个', /画好了/],
    ['好', /路上小心|慢点走|我在/],
    ['嗯', /路上小心|慢点走|我在/],
    ['等等', /不急/],
    ['随便', /挑个近的|先问一句/],
    ['带我去吃早饭', /画好了|没拿到你的位置|没能定位|没给我定位/],
  ]) {
    const { answer } = await say(p, q);
    chk('[收线] ' + q, re.test(answer), answer.replace(/\n/g, ' ').slice(0, 70));
  }

  /* 对于「太远了」的反馈，系统需返回实际里程，而非简单应答「哦」。 */
  {
    await say(p, '从图书馆到东区餐厅怎么走');
    const { answer } = await say(p, '太远了');
    chk('[收线] 太远了（报真实里程）', /这段 \d+ 米|还没画路线/.test(answer),
      answer.replace(/\n/g, ' ').slice(0, 70));
  }

  /* ---- 走路途中：进度必须是「剩余」，不是「全程」 ---- */
  console.log('  —— 走路途中 ——');
  {
    const hasWalk = await p.evaluate(() => !!(typeof walkState !== 'undefined'
      && walkState && walkState.total));
    chk('[途中] 行走状态可用（进度来自 nav.js）', hasWalk);
    if (hasWalk) {
      /* 停掉 watchPosition 再注入进度：定位帧会把 walked 用投影重算回去，
         不停掉的话「120」可能被下一帧冲成 0，测试就成了看运气。 */
      await p.evaluate(() => {
        try { navigator.geolocation.clearWatch(meWatchId); } catch (e) { /* 没在跟踪就算了 */ }
      });
      await p.evaluate(() => { walkState.walked = 120; });
      const { answer } = await say(p, '还有多久到');
      chk('[途中] 还有多久到 报的是剩余', /还剩 1[0-9]{2} 米/.test(answer), answer);
      chk('[途中] 已经走了多少也说出来', /已经走了 120 米/.test(answer), answer);

      await p.evaluate(() => { walkState.walked = walkState.total - 8; });
      const near = await say(p, '快到了吗');
      chk('[途中] 剩余 < 15 米时说「快到了」', /快到了/.test(near.answer), near.answer);
      await p.evaluate(() => { walkState.walked = 0; });
    }
  }
  for (const [q, re] of [
    ['走反了', /掉头|蓝线/],
    ['走错路了', /蓝线|再画一次/],
    ['现在往哪走', /第一步|蓝线/],
    ['有近道吗', /最短的一条/],
    ['那东区餐厅呢', /在这儿|带你过去/],
    ['北门在哪', /校门|校内的点位/],
    ['我走了', /路上小心|慢点走/],
  ]) {
    const { answer } = await say(p, q);
    chk('[途中] ' + q, re.test(answer), answer.replace(/\n/g, ' ').slice(0, 70));
  }

  /* 重听：只该挂一条，挂多了会把气泡挤成按钮列 */
  const replay = await p.locator('.y-msg.ai .y-replay').count();
  chk('最后一条回答只有一个「再念一遍」', replay === 1, '实际 ' + replay);
  await p.locator('.y-msg.ai .y-replay').last().click();
  await p.waitForTimeout(300);
  chk('点「再念一遍」不报错、面板还在',
    await p.locator('#y-panel').isVisible());

  await ctx.close();
}

/* ======================= 二、健壮性 ======================= */
console.log('\n=== ② 健壮性 ===');
{
  const { ctx, p } = await newPage();
  await openPanel(p);

  for (const payload of ['<img src=x onerror="window.__xss=1">', '<script>window.__xss=2</script>']) {
    const { answer } = await say(p, payload);
    const st = await p.evaluate(() => ({
      xss: window.__xss || 0,
      injected: document.querySelectorAll('.y-bubble img, .y-bubble svg, .y-bubble script').length,
    }));
    chk('注入不执行也不落地：' + payload.slice(0, 18), st.xss === 0 && st.injected === 0, JSON.stringify(st));
    chk('注入当文本回话：' + payload.slice(0, 18), answer.length > 0);
  }

  const long = '图书馆'.repeat(200);
  const t0 = Date.now();
  const r1 = await say(p, long);
  const cost = Date.now() - t0;
  chk('600 字不卡死（' + cost + 'ms）', cost < 15000, cost + 'ms');
  const over = await p.evaluate(() => {
    const body = document.getElementById('y-body');
    return {
      body: body.scrollWidth - body.clientWidth,
      page: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    };
  });
  chk('超长回答不横向溢出', over.body <= 2 && over.page <= 2, JSON.stringify(over));
  chk('超长输入有回答', r1.answer.length > 0);

  chk('emoji 被跳过、地名照认', /画好了|好几处/.test((await say(p, '😀 带我去 🏫 图书馆')).answer));
  chk('零宽字符被跳过（图​书​馆）', /画好了|在这儿/.test((await say(p, '图\u200b书\u200b馆怎么走')).answer));

  const n0 = await p.locator('.y-msg').count();
  await p.fill('#y-input', '   ');
  await p.press('#y-input', 'Enter');
  await p.waitForTimeout(600);
  chk('纯空格不产生气泡', (await p.locator('.y-msg').count()) === n0);

  chk('纯标点有兜底回答', (await say(p, '？？？')).answer.length > 0);

  /* 连发：第一条还在跑时再按一次回车，不能多发一条 */
  const n1 = await p.locator('.y-msg').count();
  await p.fill('#y-input', '从图书馆到东区餐厅怎么走');
  await p.press('#y-input', 'Enter');
  await p.waitForTimeout(60);
  await p.keyboard.press('Enter');
  await p.waitForFunction((n) => !document.getElementById('y-input').disabled
    && document.querySelectorAll('.y-msg').length > n, n1, { timeout: 30000 });
  await p.waitForTimeout(500);
  chk('忙时回车不重复发', (await p.locator('.y-msg').count()) - n1 === 2,
    '实际 ' + ((await p.locator('.y-msg').count()) - n1));

  for (let i = 0; i < 3; i++) await say(p, '食堂在哪');
  chk('重复提问只留一组胶囊', (await p.locator('.y-quick').count()) === 1);
  const answers = await p.locator('.y-msg.ai .y-bubble').allInnerTexts();
  chk('重复提问回答一致', answers[answers.length - 1] === answers[answers.length - 2]);
  await ctx.close();
}

/* ======================= 三、语音桩 ======================= */
console.log('\n=== ③ 语音桩 ===');
{
  /* 使用模拟语音识别器：通过手动触发中间结果/最终结果/错误回调，实现时间点控制。 */
  const voiceCtx = await browser.newContext({
    viewport: { width: 1200, height: 860 },
    geolocation: HERE, permissions: ['geolocation'],
  });
  await voiceCtx.addInitScript(() => {
    /*
 * 本阶段测试识别及朗读功能，需关闭「答完自动续听」功能。
 * - 原因：开启该功能会导致每次回答后麦克风自动激活，影响后续测试用例的执行。
 * - 后续阶段单独测试「答完自动续听」功能。
 */
    try { localStorage.setItem('yAutoListen', '0'); } catch (e) { /* 无痕模式 */ }
    window.__sr = { last: null };
    class FakeSR {
      constructor() {
        window.__sr.last = this;
        this.onresult = this.onend = this.onerror = null;
      }
      start() { this.running = true; }
      stop() { this.running = false; setTimeout(() => this.onend && this.onend(), 10); }
      abort() { this.running = false; }
      emit(text, isFinal) {
        this.onresult && this.onresult({
          resultIndex: 0,
          results: [{ 0: { transcript: text }, isFinal: !!isFinal, length: 1 }],
        });
      }
      fail(code) { this.onerror && this.onerror({ error: code }); }
    }
    window.SpeechRecognition = FakeSR;
    window.webkitSpeechRecognition = FakeSR;

    window.__spoken = [];
    const voices = [{ name: 'Microsoft Xiaoxiao Online (Natural) - Chinese (Mainland)', lang: 'zh-CN' }];
    const synth = {
      getVoices: () => voices,
      speak(u) {
        window.__spoken.push(u.text + '@' + u.rate);
        setTimeout(() => { u.onstart && u.onstart(); }, 3);
        window.__ttsTimer = setTimeout(() => { u.onend && u.onend(); }, 2500);
      },
      cancel() { clearTimeout(window.__ttsTimer); },
      addEventListener() {}, removeEventListener() {},
    };
    Object.defineProperty(window, 'speechSynthesis', { value: synth, configurable: true });
    window.SpeechSynthesisUtterance = function (t) { this.text = t; };
  });
  /* 后端合成这条路在这里**故意掐断**：本文件验的是 speechSynthesis 那套桩，
     而且它同时就是「后端没有语音模型时」现场 —— 掐断后仍要能出声，
     等于把回落路径一起测了。真实的后端合成在 test_hardening 里验。 */
  await voiceCtx.route("**/api/tts/**", (r) => r.abort());
  const p = await voiceCtx.newPage();
  await p.goto(BASE + '/app/login.html', { waitUntil: 'domcontentloaded' });
  await p.fill('#login-username', USER);
  await p.fill('#login-password', PASS);
  await p.click('button[type=submit]');
  await p.waitForTimeout(1700);
  await openPanel(p);

  const tip = () => p.locator('#y-voice-text').innerText().catch(() => '(无)');
  const msgs = () => p.locator('.y-msg').count();

  const n0 = await msgs();
  await p.click('#y-mic');
  await p.waitForTimeout(250);
  chk('点话筒进入听态', (await p.locator('#y-fab.is-listening').count()) === 1);
  chk('识别开了连续模式', await p.evaluate(() => window.__sr.last.continuous === true));

  await p.evaluate(() => window.__sr.last.emit('从图书馆', false));
  await p.waitForTimeout(150);
  chk('中间结果实时显示', /从图书馆/.test(await tip()), await tip());

  await p.evaluate(() => window.__sr.last.emit('从图书馆到东区餐厅怎么走', true));
  await p.waitForTimeout(300);
  chk('说完不立刻发（等停顿）', (await msgs()) === n0);
  await p.waitForTimeout(2300);
  chk('静音两秒自动发', (await msgs()) === n0 + 2, '消息 ' + (await msgs()));
  chk('发出去的是整句', /画好了/.test(await p.locator('.y-msg.ai .y-bubble').last().innerText()));

  const n1 = await msgs();
  await p.click('#y-mic');
  await p.waitForTimeout(12500);
  chk('12 秒没声音有专门文案', /没听到声音，这次就不答了/.test(await tip()), await tip());
  chk('超时后停听且不编答案',
    (await p.locator('#y-fab.is-listening').count()) === 0 && (await msgs()) === n1);

  /* 引擎只给临时结果、不给 final（说得短 / 说完立刻点停）：照样算听到 */
  const n2 = await msgs();
  await p.click('#y-mic');
  await p.waitForTimeout(200);
  await p.evaluate(() => window.__sr.last.emit('食堂在哪', false));
  await p.waitForTimeout(2500);
  chk('只有临时结果也发出去（整句不丢）', (await msgs()) === n2 + 2, '消息 ' + (await msgs()));

  /*
 * 测试用例：朗读过程中关闭面板。
 * - 系统行为：不应补发未完成内容，且面板关闭后不应继续发声。
 */
  const n3 = await msgs();
  await p.click('#y-mic');
  await p.waitForTimeout(200);
  await p.evaluate(() => window.__sr.last.emit('把起点改成图书馆', true));
  await p.waitForTimeout(200);
  await p.click('#y-close');
  await p.waitForTimeout(1600);
  chk('关面板后不再补发这句', (await msgs()) === n3, '消息 ' + (await msgs()));
  chk('关面板后话筒状态也收回来',
    (await p.locator('#y-fab.is-listening').count()) === 0);
  await openPanel(p);

  await p.fill('#y-input', '你会什么');
  await p.press('#y-input', 'Enter');
  await p.waitForTimeout(700);
  chk('回答后开始朗读', (await p.locator('#y-fab.is-speaking').count()) === 1);
  await p.locator('#y-input').click();
  await p.keyboard.type('图');
  await p.waitForTimeout(250);
  chk('打字即打断朗读', (await p.locator('#y-fab.is-speaking').count()) === 0);

  /* ---- 连续对话：用嘴问的，答完自己接着听 ----
     这条路径默认是开的，本文件前面为了不互相干扰把它关了，
     这里用指令打开 —— 一条用例同时验了「开」和「说完自动续听」。 */
  const n4 = await msgs();
  await p.click('#y-mic');
  await p.waitForTimeout(200);
  await p.evaluate(() => window.__sr.last.emit('继续听', true));
  /* 静两秒收尾 → 320ms 起答 → 朗读桩 2.5 秒 → 350ms 后开麦 */
  await p.waitForTimeout(5600);
  chk('「继续听」有回应', (await msgs()) === n4 + 2, '消息 ' + (await msgs()));
  chk('答完自己开麦（不用再点话筒）',
    (await p.locator('#y-fab.is-listening').count()) === 1);
  chk('续听时说明了不用点', /不用点话筒/.test(await tip()), await tip());

  /*
 * 测试用例：麦克风已激活时输入「不用听了」。
 * - 系统行为：应立即停止录音，不应重新激活麦克风。
 */
  const n5 = await msgs();
  await p.evaluate(() => window.__sr.last.emit('不用听了', true));
  await p.waitForTimeout(2700);
  chk('「不用听了」有回应', (await msgs()) === n5 + 2, '消息 ' + (await msgs()));
  await p.waitForTimeout(3200);
  chk('关掉后不再续听',
    (await p.locator('#y-fab.is-listening').count()) === 0);

  await p.click('#y-mic');
  await p.waitForTimeout(150);
  await p.evaluate(() => window.__sr.last.fail('network'));
  await p.waitForTimeout(400);
  chk('连不上服务时说清楚', /连不上服务/.test(await tip()), await tip());
  chk('连不上后收起话筒', (await p.locator('#y-mic').isVisible()) === false);

  /* 缩写与号码的读法：界面写 7-ELEVEn / 小Y / 120，念出来得是人话。
     改的只是 speakable，气泡文字不动 —— 所以「念的」和「写的」都要看。 */
  const spoken = async (q) => {
    await p.evaluate(() => { window.__spoken.length = 0; });
    const n = await msgs();
    await p.fill('#y-input', q);
    await p.press('#y-input', 'Enter');
    await p.waitForFunction((k) => !document.getElementById('y-input').disabled
      && document.querySelectorAll('.y-msg').length > k, n, { timeout: 30000 });
    await p.waitForTimeout(500);
    return {
      said: await p.evaluate(() => window.__spoken.join('|')),
      text: await p.locator('.y-msg.ai .y-bubble').last().innerText(),
    };
  };

  let sp = await spoken('图书馆旁边有什么');
  chk('7-ELEVEn 念「七幺幺」', /七幺幺/.test(sp.said), sp.said.slice(0, 90));
  chk('气泡里仍是官方名（和地图标记对得上）', /7-ELEVEn/.test(sp.text), sp.text.slice(0, 60));

  sp = await spoken('你是谁');
  chk('「小Y」念「小歪」', /小歪/.test(sp.said), sp.said.slice(0, 90));

  sp = await spoken('医务室在哪');
  chk('120 念「幺二零」，不念一百二十',
    /幺二零/.test(sp.said) && !/一百二十/.test(sp.said), sp.said.slice(0, 90));

  /*
 * 测试用例：「别念了」。
 * - 系统行为：
 *   - 屏幕应显示确认信息。
 *   - 确认信息不应朗读。
 */
  await p.evaluate(() => { window.__spoken.length = 0; });
  await p.fill('#y-input', '别念了');
  await p.press('#y-input', 'Enter');
  await p.waitForTimeout(800);
  chk('「别念了」这一条只上屏、不出声',
    (await p.evaluate(() => window.__spoken.length)) === 0,
    await p.evaluate(() => window.__spoken.join('|')));
  chk('「别念了」仍有一句回应',
    /不念了/.test(await p.locator('.y-msg.ai .y-bubble').last().innerText()));

  /* 关掉之后要能打开，否则这条就是死路 */
  await p.evaluate(() => { window.__spoken.length = 0; });
  await p.fill('#y-input', '念给我听');
  await p.press('#y-input', 'Enter');
  await p.waitForTimeout(800);
  chk('「念给我听」重新打开朗读',
    /接着念/.test(await p.evaluate(() => window.__spoken.join('|'))),
    await p.evaluate(() => window.__spoken.join('|')));

  /* 语速：改的必须是下一句的 rate，不是只回一句「好」 */
  await p.evaluate(() => { window.__spoken.length = 0; });
  await p.fill('#y-input', '说慢点');
  await p.press('#y-input', 'Enter');
  await p.waitForTimeout(800);
  const slowRate = await p.evaluate(() => {
    const m = window.__spoken.join('|').match(/@([\d.]+)/);
    return m ? Number(m[1]) : 1;
  });
  chk('「说慢点」之后真的念得慢', slowRate < 1, String(slowRate));

  await voiceCtx.close();
}

await browser.close();

console.log('\n小Y 行为测试：' + pass + ' 通过 / ' + fail + ' 失败');
if (fail) {
  fails.forEach((f) => console.log('  ✗ ' + f));
  process.exit(1);
}
console.log('[ OK ] 全部通过');
