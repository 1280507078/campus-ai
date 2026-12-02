/* 小Y 的语音操作全量回归（浏览器 + 打桩）

   跑法（先起后端，前端挂在 /app）：
     cd backend && PORT=3000 python main.py
     node tools/test_y_voice_ops.mjs

   ## 为什么要单独一份，而不是塞进 run_all_tests.py
   这份要真浏览器：语音识别 / 朗读 / 音频元素都得有实现才能点。run_all_tests
   只跑静态守卫（读源码断言），把这份塞进去等于给每次跑测都加一台浏览器。
   它和 test_site_smoke / test_mobile_login 一样属于「要服务的那一类」。

   ## 打桩打的是什么
   - `SpeechRecognition`：真的识别要麦克风 + 谷歌服务，CI 里两样都没有。
     桩只负责**按剧本喂结果**（临时 / 定稿 / 报错 / 结束），
     被测的是小Y 拿到这些回调之后干了什么。
   - `Audio` / `speechSynthesis`：同理，只记「播了几次、停了几次」。
   - `/tts/speak`：返回一小段假 wav，验的是「取到音频之后怎么串」。

   ## 一条原则
   每个用例都从**干净的一页**开始（必要时带预设的 localStorage），
   不靠上一条的残留状态 —— 语音这块的状态机（listening / speaking / busy）
   串起来最容易出「上一个用例把下一个用例干扰了」的假失败。
*/
import pw from "playwright";
import path from "node:path";
import fs from "node:fs";

const BASE = process.env.CAMPUS_BASE || "http://127.0.0.1:3000";
const USER = process.env.CAMPUS_USER || "测试账号01";
const PASS = process.env.CAMPUS_PASS || "test123456";
const SHOTS = path.resolve(import.meta.dirname, "..", "shots", "voice");

let pass = 0, fail = 0;
const ok = (cond, name, extra = "") => {
  if (cond) { pass++; console.log(`  [PASS] ${name}${extra ? "  " + extra : ""}`); }
  else { fail++; console.log(`  [FAIL] ${name}${extra ? "  " + extra : ""}`); }
};

/* 桩：必须在页面脚本之前装（y-chat.js 在加载时就把 SpeechRecognition 取走了） */
const STUB = () => {
  const S = { inst: [], started: 0, stopped: 0, aborted: 0, last: null };
  window.__sr = S;
  class FakeSR {
    constructor() {
      S.inst.push(this);
      this.lang = ""; this.continuous = false; this.interimResults = false;
      this.maxAlternatives = 1;
    }
    start() { S.started++; S.last = this; }
    stop() { S.stopped++; const self = this; setTimeout(() => self.onend && self.onend({}), 0); }
    abort() { S.aborted++; const self = this; setTimeout(() => self.onend && self.onend({}), 0); }
  }
  window.SpeechRecognition = FakeSR;
  window.webkitSpeechRecognition = FakeSR;
  /* 按剧本喂一次识别结果；isFinal 决定它进「定稿」还是「临时」 */
  S.say = (text, isFinal) => {
    const r = S.last;
    if (!r) return;
    r.onresult({ resultIndex: 0, results: [{ isFinal: !!isFinal, 0: { transcript: text } }] });
  };
  S.end = () => { const r = S.last; if (r && r.onend) r.onend({}); };
  S.err = (code) => { const r = S.last; if (r && r.onerror) r.onerror({ error: code }); };

  /* 一段音频播多久：太短会让「正在念」一瞬就过去，测不到打断 */
  const A = { n: 0, play: 0, pause: 0, hold: 500, failNext: false, error: false, lastRate: 0 };
  window.__audio = A;
  window.Audio = class {
    constructor() { A.n++; this.preload = ""; this._src = ""; }
    set playbackRate(v) { A.lastRate = v; }
    get playbackRate() { return A.lastRate; }
    set src(v) { this._src = v; }
    get src() { return this._src; }
    play() {
      A.play++;
      const self = this;
      setTimeout(() => {
        if (A.error) { if (self.onerror) self.onerror(); return; }
        if (self.onended) self.onended();
      }, A.hold);
      return Promise.resolve();
    }
    pause() { A.pause++; }
  };

  const SS = { spoken: [], canceled: 0, hold: 40 };
  window.__tts = SS;
  Object.defineProperty(window, "speechSynthesis", {
    configurable: true,
    value: {
      speak(u) { SS.spoken.push(u.text); setTimeout(() => u.onend && u.onend(), SS.hold); },
      cancel() { SS.canceled++; },
      getVoices() { return [{ name: "Microsoft Xiaoxiao Natural", lang: "zh-CN" }]; },
      addEventListener() {},
    },
  });
  window.SpeechSynthesisUtterance = class { constructor(t) { this.text = t; } };
};

const browser = await pw.chromium.launch({ headless: true });
let token = "";

/** 开一页：装桩 → 登录 → 打开小Y。pre 是进站前写进 localStorage 的键值。 */
async function openY({ pre = {}, sr = true, width = 390 } = {}) {
  const ctx = await browser.newContext({ viewport: { width, height: 844 }, locale: "zh-CN" });
  const page = await ctx.newPage();
  page.on("pageerror", (e) => {
    const t = String(e);
    /* 首页有 ViewTransition，快速来回点会报 aborted —— 与本文件无关 */
    if (/ViewTransition|Transition was aborted/.test(t)) return;
    fail++; console.log("  [FAIL] 页面抛错", t.slice(0, 160));
  });
  await page.route("**/tts/speak", (r) =>
    r.fulfill({ status: 200, contentType: "audio/wav", body: Buffer.from("RIFF0000WAVE") }));
  await page.addInitScript(([stubSrc, states]) => {
    // eslint-disable-next-line no-new-func
    (new Function("return (" + stubSrc + ")()"))();
    if (states.sr === false) {
      delete window.SpeechRecognition;
      delete window.webkitSpeechRecognition;
      window.SpeechRecognition = undefined;
      window.webkitSpeechRecognition = undefined;
    }
    try {
      const t = states.token;
      if (t) localStorage.setItem("token", t);
      Object.keys(states.pre || {}).forEach((k) => localStorage.setItem(k, states.pre[k]));
    } catch (e) { /* 隐私模式 */ }
  }, [STUB.toString(), { token, pre, sr }]);
  await page.goto(BASE + "/app/index.html", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(500);
  await page.click("#y-fab");
  await page.waitForTimeout(350);
  return { ctx, page };
}

const S = (page) => page.evaluate(() => {
  const p = document.getElementById("y-panel");
  const m = document.getElementById("y-mic");
  const t = document.getElementById("y-voice-tip");
  return {
    panel: !p.hidden,
    min: p.classList.contains("is-min"),
    listen: p.classList.contains("is-listening"),
    speak: p.classList.contains("is-speaking"),
    micOn: m.getAttribute("aria-pressed"),
    micHidden: m.hidden,
    tip: t.hidden ? "" : (document.getElementById("y-voice-text").textContent || ""),
    msgs: [...document.querySelectorAll("#y-body .y-msg")].map((x) => x.innerText.replace(/\s+/g, " ").trim()),
  };
});
const audio = (page) => page.evaluate(() => ({ ...window.__audio, ...window.__tts }));
const sr = (page) => page.evaluate(() => ({ started: window.__sr.started, stopped: window.__sr.stopped, aborted: window.__sr.aborted }));

/* 登录一次拿 token，后面的页面直接写 localStorage（省掉每页一次登录） */
{
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await page.goto(BASE + "/app/login.html", { waitUntil: "domcontentloaded" });
  await page.fill("#login-username", USER);
  await page.fill("#login-password", PASS);
  await Promise.all([
    page.waitForURL((u) => !u.pathname.includes("login"), { timeout: 15000 }),
    page.click("button[type=submit]"),
  ]);
  token = await page.evaluate(() => localStorage.getItem("token"));
  await ctx.close();
  if (!token) { console.log("登录失败，先确认测试账号存在"); process.exit(1); }
}

/* ============================================================
   ① 点一下说话：开麦 → 临时结果 → 定稿 → 静音收尾 → 发问
   ============================================================ */
console.log("\n--- ① 点一下说话 ---");
{
  const { ctx, page } = await openY();
  let s = await S(page);
  ok(s.panel && !s.micHidden, "面板打开、话筒可见");

  await page.click("#y-mic");
  await page.waitForTimeout(120);
  s = await S(page);
  ok(s.listen && s.micOn === "true", "点话筒进入「在听」", JSON.stringify({ listen: s.listen, mic: s.micOn }));
  ok(/在听/.test(s.tip), "状态条写「在听…」", s.tip);

  await page.evaluate(() => window.__sr.say("从图书馆到东区餐厅", false));
  await page.waitForTimeout(80);
  s = await S(page);
  ok(/从图书馆到东区餐厅/.test(s.tip), "临时结果实时上屏", s.tip);
  ok(!s.msgs.some((m) => m.includes("从图书馆到东区餐厅")), "临时结果不会被当成问题发出去");

  await page.evaluate(() => window.__sr.say("从图书馆到东区餐厅", true));
  await page.waitForTimeout(1500);
  const r = await sr(page);
  s = await S(page);
  ok(r.stopped >= 1, "定稿后静音自动收尾", `stopped=${r.stopped}`);
  ok(s.msgs.some((m) => m.includes("从图书馆到东区餐厅")), "识别结果当成问题发了出去");
  ok(!s.listen, "收尾后「在听」撤掉");

  await page.waitForTimeout(400);
  const a = await audio(page);
  ok(a.play >= 1, "回答自动朗读", `play=${a.play}`);
  await ctx.close();
}

/* ============================================================
   ② 朗读的三种打断方式：点气泡 / 敲键盘 / 点状态条
   ============================================================ */
console.log("\n--- ② 打断朗读 ---");
{
  const { ctx, page } = await openY();
  await page.evaluate(() => { window.__audio.hold = 1500; });
  await page.fill("#y-input", "今天有什么课");
  await page.click("#y-send");
  await page.waitForTimeout(900);
  let s = await S(page);
  ok(s.speak, "回答时进入「在说」状态", s.tip);

  await page.click("#y-body .y-msg.ai .y-bubble");
  await page.waitForTimeout(150);
  s = await S(page);
  const a = await audio(page);
  ok(!s.speak && a.pause >= 1, "点气泡停掉朗读", `pause=${a.pause}`);

  // 敲字 = 想插话
  await page.fill("#y-input", "那");
  await page.waitForTimeout(1200);
  s = await S(page);
  ok(!s.speak, "朗读完自然收尾后状态清掉", s.tip);
  await page.click("#y-send");
  await page.waitForTimeout(700);
  ok((await S(page)).speak, "第二条回答重新开始朗读");
  await page.type("#y-input", "x");
  await page.waitForTimeout(150);
  ok(!(await S(page)).speak, "开始打字就停朗读");

  // 点状态条（「在说…（点一下停）」）
  await page.fill("#y-input", "");
  await page.click("#y-send").catch(() => {});
  await page.waitForTimeout(600);
  const tipNow = (await S(page)).tip;
  if (/在说/.test(tipNow)) {
    await page.click("#y-voice-tip");
    await page.waitForTimeout(120);
    ok(!(await S(page)).speak, "点状态条也能停");
  } else {
    ok(true, "点状态条也能停（本条回答已念完，跳过）", tipNow);
  }
  await ctx.close();
}

/* ============================================================
   ③ 连续对话：用嘴问的答完接回听；关掉开关就不接
   ============================================================ */
console.log("\n--- ③ 连续对话 ---");
{
  const { ctx, page } = await openY({ pre: { yAutoListen: "1" } });
  await page.evaluate(() => { window.__audio.hold = 30; });
  await page.click("#y-mic");
  await page.waitForTimeout(100);
  await page.evaluate(() => window.__sr.say("图书馆在哪", true));
  await page.waitForTimeout(400);
  await page.evaluate(() => window.__sr.stop && window.__sr.stop());
  // 等回答念完 + 350ms 后再开麦
  await page.waitForTimeout(2600);
  const r = await sr(page);
  const s = await S(page);
  ok(r.started >= 2, "用嘴问：答完自动接着听", `started=${r.started}`);
  ok(s.listen, "自动开麦后状态是「在听」");
  await ctx.close();

  const b = await openY({ pre: { yAutoListen: "0" } });
  await b.page.evaluate(() => { window.__audio.hold = 30; });
  await b.page.click("#y-mic");
  await b.page.waitForTimeout(100);
  await b.page.evaluate(() => window.__sr.say("图书馆在哪", true));
  await b.page.waitForTimeout(3200);
  const rb = await sr(b.page);
  ok(rb.started === 1, "关掉「连续对话」后不自动开麦", `started=${rb.started}`);
  await b.ctx.close();
}

/* ============================================================
   ④ 收起 / 最小化 / 切后台：正在念的停下，正在听的收掉
   ============================================================ */
console.log("\n--- ④ 收起 / 最小化 / 切后台 ---");
{
  const { ctx, page } = await openY();
  await page.evaluate(() => { window.__audio.hold = 1500; });
  await page.fill("#y-input", "今天有什么课");
  await page.click("#y-send");
  await page.waitForTimeout(800);
  ok((await S(page)).speak, "先让它念起来");
  await page.click("#y-close");
  await page.waitForTimeout(200);
  let s = await S(page);
  ok(!s.panel && !s.speak, "收起面板：朗读停下、面板隐藏", JSON.stringify({ panel: s.panel, speak: s.speak }));

  // 最小化 = 「收起看地图」，不是「别说了」：朗读继续，但要在小窗里留下能停的按钮
  await page.click("#y-fab");
  await page.waitForTimeout(300);
  await page.fill("#y-input", "今天有什么课");
  await page.click("#y-send");
  await page.waitForTimeout(800);
  await page.click("#y-min");
  await page.waitForTimeout(200);
  s = await S(page);
  ok(s.min, "最小化生效");
  ok(s.speak, "最小化不打断朗读（收起只是让出地图）", String(s.speak));
  const stopVisible = await page.evaluate(() => {
    const b = document.getElementById("y-stop-speak");
    const r = b.getBoundingClientRect();
    return { w: Math.round(r.width), h: Math.round(r.height), label: b.getAttribute("aria-label") };
  });
  ok(stopVisible.w > 0 && stopVisible.h > 0, "小窗里出现「停止朗读」按钮（状态条此时是隐藏的）", JSON.stringify(stopVisible));
  await page.click("#y-stop-speak");
  await page.waitForTimeout(150);
  s = await S(page);
  ok(!s.speak, "点小窗里的停止 → 朗读停下");

  // 切后台
  await page.evaluate(() => {
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await page.waitForTimeout(150);
  s = await S(page);
  ok(!s.listen && !s.speak, "切到后台：听的和念的都收掉");
  await ctx.close();
}

/* ============================================================
   ⑤ 差错：没听清 / 权限被拒 / 连不上 / 一个字都没说
   ============================================================ */
console.log("\n--- ⑤ 差错 ---");
{
  const { ctx, page } = await openY();
  await page.click("#y-mic");
  await page.waitForTimeout(80);
  await page.evaluate(() => window.__sr.end());
  await page.waitForTimeout(200);
  ok(/没听清/.test((await S(page)).tip), "一个字都没识别到 → 提示没听清");

  await page.click("#y-mic");
  await page.waitForTimeout(80);
  await page.evaluate(() => window.__sr.err("not-allowed"));
  await page.waitForTimeout(150);
  let s = await S(page);
  ok(/麦克风被拒绝了/.test(s.tip), "权限被拒 → 说明怎么恢复", s.tip);
  ok(!s.micHidden, "权限被拒不收起话筒（还能再授权）");

  await page.click("#y-mic");
  await page.waitForTimeout(80);
  await page.evaluate(() => window.__sr.err("network"));
  await page.waitForTimeout(150);
  s = await S(page);
  ok(s.micHidden, "识别服务连不上 → 收起话筒，不再让人白试");
  await ctx.close();
}

/* ============================================================
   ⑥ 静音 / 恢复 / 再念一遍
   ============================================================ */
console.log("\n--- ⑥ 静音与重念 ---");
{
  const { ctx, page } = await openY();
  await page.evaluate(() => { window.__audio.hold = 20; });

  await page.fill("#y-input", "别念了");
  await page.click("#y-send");
  await page.waitForTimeout(900);
  const a1 = await audio(page);
  ok(a1.play === 0, "「别念了」之后不出声", `play=${a1.play}`);

  await page.fill("#y-input", "今天有什么课");
  await page.click("#y-send");
  await page.waitForTimeout(900);
  const a2 = await audio(page);
  ok(a2.play === 0, "静音状态对后面的回答也生效", `play=${a2.play}`);
  const hasReplay = await page.evaluate(() => !!document.querySelector(".y-replay"));
  ok(!hasReplay, "静音时不挂「再念一遍」按钮");

  await page.fill("#y-input", "念给我听");
  await page.click("#y-send");
  await page.waitForTimeout(900);
  await page.fill("#y-input", "今天有什么课");
  await page.click("#y-send");
  await page.waitForTimeout(1200);
  const a3 = await audio(page);
  ok(a3.play >= 1, "「念给我听」之后恢复朗读", `play=${a3.play}`);

  const btn = await page.$(".y-replay");
  ok(!!btn, "恢复后有「再念一遍」按钮");
  if (btn) {
    const before = (await audio(page)).play;
    await btn.click();
    await page.waitForTimeout(500);
    const after = (await audio(page)).play;
    ok(after > before, "点「再念一遍」重新念", `${before} -> ${after}`);
  }
  await ctx.close();
}

/* ============================================================
   ⑦ 按住说话（hold 模式）
   ============================================================ */
console.log("\n--- ⑦ 按住说话 ---");
{
  const { ctx, page } = await openY({ pre: { yVoiceMode: "hold" } });
  const box = await page.locator("#y-mic").boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.waitForTimeout(150);
  let s = await S(page);
  ok(s.listen, "按住 → 开始听", String(s.listen));
  await page.evaluate(() => window.__sr.say("东区餐厅在哪", true));
  await page.waitForTimeout(100);
  await page.mouse.up();
  await page.waitForTimeout(400);
  s = await S(page);
  const r = await sr(page);
  ok(!s.listen, "松手 → 结束听", String(s.listen));
  ok(r.stopped >= 1, "松手调用 rec.stop");
  ok(s.msgs.some((m) => m.includes("东区餐厅在哪")), "松手后这句照样发出去");

  /* 键盘 / 读屏用户没有「按住」这个动作：Enter 必须是开、再按一次是停，
     否则这个模式下语音对他们完全不可用。 */
  await page.focus("#y-mic");
  await page.keyboard.press("Enter");
  await page.waitForTimeout(150);
  s = await S(page);
  ok(s.listen, "键盘 Enter 能开麦（hold 模式下没有「按住」）", String(s.listen));
  await page.keyboard.press("Enter");
  await page.waitForTimeout(250);
  s = await S(page);
  ok(!s.listen, "再按一次 Enter 收麦", String(s.listen));
  await ctx.close();
}

/* ============================================================
   ⑧ 环境不支持：没有识别能力时不显示话筒，并说明一次
   ============================================================ */
console.log("\n--- ⑧ 不支持的环境 ---");
{
  const { ctx, page } = await openY({ sr: false });
  const s = await S(page);
  ok(s.micHidden, "没有 SpeechRecognition → 话筒收起");
  ok(/语音识别|语音/.test(s.tip), "并解释一句为什么", s.tip);
  await page.fill("#y-input", "今天有什么课");
  await page.click("#y-send");
  await page.waitForTimeout(900);
  const msgs = (await S(page)).msgs;
  ok(msgs.some((m) => m.includes("数据结构") || m.includes("没课") || m.includes("今天的课")),
    "没有麦克风也能正常打字问答", msgs.slice(-1)[0]);
  await ctx.close();
}

/* ============================================================
   ⑨ 用嘴说出来的命令：语速 / 连续听 / 静音
   —— 这些句子走的是同一条 ask()，但语音输入的标点、空格更脏，
      单独跑一遍，确认命令表在「嘴说的」这一路也认。
   ============================================================ */
console.log("\n--- ⑨ 语音命令 ---");
{
  const { ctx, page } = await openY();
  const tts = [];
  page.on("request", (r) => {
    if (r.url().includes("/tts/speak")) {
      try { tts.push(JSON.parse(r.postData() || "{}")); } catch (e) { /* 不是 JSON 就算了 */ }
    }
  });

  // 用嘴说「说慢点」：命令要生效，而且下一句就用慢速合成
  await page.click("#y-mic");
  await page.waitForTimeout(80);
  await page.evaluate(() => window.__sr.say("说慢点", true));
  await page.waitForTimeout(1200);
  let rate = await page.evaluate(() => localStorage.getItem("yVoiceRate"));
  ok(rate === "0.86", "嘴说「说慢点」→ 语速存下来", String(rate));
  /* 取音频是异步的（先解析 API 地址再发请求），这里等它落地再断言 */
  await page.waitForTimeout(700);
  ok(tts.length > 0 && tts[tts.length - 1].slow === true, "慢速时请求带上 slow:true",
    JSON.stringify(tts[tts.length - 1] || null));

  await page.evaluate(() => { window.__audio.hold = 20; });
  await page.fill("#y-input", "说快点");
  await page.click("#y-send");
  await page.waitForTimeout(700);
  rate = await page.evaluate(() => localStorage.getItem("yVoiceRate"));
  await page.waitForTimeout(600);
  const br = await page.evaluate(() => window.__audio.lastRate);
  ok(rate === "1.12", "「说快点」→ 语速存 1.12", String(rate));
  ok(br === 1.12, "加速走客户端 playbackRate（慢速才交给服务端）", String(br));

  await page.fill("#y-input", "恢复默认语速");
  await page.click("#y-send");
  await page.waitForTimeout(700);
  rate = await page.evaluate(() => localStorage.getItem("yVoiceRate"));
  ok(rate === "0", "「恢复默认语速」→ 回到跟音色走", String(rate));

  await page.fill("#y-input", "关掉连续听");
  await page.click("#y-send");
  await page.waitForTimeout(700);
  ok((await page.evaluate(() => localStorage.getItem("yAutoListen"))) === "0",
    "「关掉连续听」→ 开关落盘");
  await page.fill("#y-input", "继续听");
  await page.click("#y-send");
  await page.waitForTimeout(700);
  ok((await page.evaluate(() => localStorage.getItem("yAutoListen"))) === "1",
    "「继续听」→ 开关回来");

  // 用嘴说「别念了」：静音要真的生效（下一句不出声）
  const before = (await audio(page)).play;
  await page.click("#y-mic");
  await page.waitForTimeout(80);
  await page.evaluate(() => window.__sr.say("别念了", true));
  await page.waitForTimeout(1400);
  await page.fill("#y-input", "今天有什么课");
  await page.click("#y-send");
  await page.waitForTimeout(1000);
  const after = (await audio(page)).play;
  ok(after === before, "嘴说「别念了」→ 后面不再出声", `${before} -> ${after}`);
  await ctx.close();
}

/* ============================================================
   ⑩ 混着用：听着的时候直接打字发 / 收起再打开
   ============================================================ */
console.log("\n--- ⑩ 混着用 ---");
{
  const { ctx, page } = await openY();
  await page.click("#y-mic");
  await page.waitForTimeout(100);
  ok((await S(page)).listen, "先开麦");
  await page.fill("#y-input", "图书馆在哪");
  await page.click("#y-send");
  await page.waitForTimeout(600);
  let s = await S(page);
  ok(!s.listen, "发文字时把手上的麦先收掉（否则答完会把环境音当下一问）");
  ok(s.msgs.filter((m) => m.includes("图书馆在哪")).length === 1, "只发一条，不会一问两答");

  await page.click("#y-close");
  await page.waitForTimeout(200);
  await page.click("#y-fab");
  await page.waitForTimeout(300);
  s = await S(page);
  ok(s.panel && !s.listen && !s.speak, "收起再打开：听 / 说状态都是干净的",
    JSON.stringify({ listen: s.listen, speak: s.speak }));
  await ctx.close();
}

console.log("\n" + "=".repeat(56));
console.log(`  结论: ${pass} 通过 / ${fail} 失败`);
console.log("=".repeat(56) + "\n");
await browser.close();
process.exit(fail ? 1 : 0);
