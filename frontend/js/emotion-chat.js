/* 情绪陪伴页：只有对话，不含测评。测评已拆到 emotion-quiz.html */
requireAuth();

/* ============================================================
   这一页只做一件事：让人愿意把话说出来
   ------------------------------------------------------------
   几处取舍都围绕「用户已经在难受了，别再让用户费劲」：

     · 输入框用可长高的 textarea —— 倾诉常常是三段话，不是一个词；
     · 中文输入法选词时按回车**不能**发出去。`isComposing` 这个判断是必须的：
       打「今天」时按回车选字，整句会带着没上屏的拼音直接发走，用户还以为自己
       手滑了。`<input onkeydown>` 也有该问题；
     · 开场给四句能直接点的话 —— 不知道从哪说起的人，最需要一句起头；
     · 新消息只追加、不整段重绘 —— 否则每发一句，整屏气泡都重播一次上浮动画；
     · 危机回应单独渲染一张求助卡（号码可点），不能只躺在正文里。

   对话正文一律走 `textContent`，不拼 HTML。模型说什么都不会变成标签。
   ============================================================
*/

const HISTORY_KEY = "emotion_history";
/** 本地只留最近 40 条：够回看，也不至于把 localStorage 撑爆。 */
const HISTORY_MAX = 40;
/** 单条上限，与后端 CHAT_MAX_CHARS 同量级（后端还会再截一次）。 */
const SEND_MAX = 800;
/** 只送最近 10 条给模型；更早的已经留在本地，不必每轮都背过去。 */
const API_HISTORY = 10;
/** 没发出去的草稿。倾诉常常是打了一半又删掉，刷新一下就白打了。 */
const DRAFT_KEY = "emotion_draft";

/** 开场可以点的四句话。都是「完整的一句话」，点一下等于自己打完发出去。 */
const STARTERS = [
  "今天有点累，但说不上来为什么",
  "我最近总睡不好",
  "有件事我一直没跟别人说过",
  "其实我今天还挺好的",
];

/** 后端没给 resources 时的兜底出口（号码与 backend/services/emotion_guard.py 一致）。 */
const DEFAULT_RESOURCES = [
  { label: "急救 120", tel: "120" },
  { label: "报警 110", tel: "110" },
  { label: "心理援助热线", tel: "4001619995" },
];

const CRISIS_TITLES = {
  high: "你现在可能处在危险里",
  ideation: "这些念头不用一个人扛",
  third_party: "如果你身边的人有危险",
};

function loadHistory() {
  try {
    const raw = JSON.parse(localStorage.getItem(HISTORY_KEY) || "[]");
    if (!Array.isArray(raw)) return [];
    return raw
      .filter(m => m && (m.role === "user" || m.role === "assistant")
        && typeof m.content === "string" && m.content.trim())
      .slice(-HISTORY_MAX)
      .map(m => ({
        role: m.role,
        content: m.content,
        // 时间戳只用来画「昨天 21:40」这种分隔线。老数据没有这个字段，
        //   读成 0 —— 不画分隔线，也不会假装知道那是几点。
        ...(Number(m.t) > 0 ? { t: Number(m.t) } : {}),
        ...(m.crisis ? { crisis: String(m.crisis), resources: m.resources } : {}),
      }));
  } catch (e) {
    return [];   // 隐私模式读不到 / 老数据坏了：当空白开始，不要让整页打不开
  }
}

let chatHistory = loadHistory();
let busy = false;

function saveHistory() {
  try {
    localStorage.setItem(HISTORY_KEY, JSON.stringify(chatHistory));
  } catch (e) { /* 存不下就只留内存里这一份，不影响对话 */ }
}

/* ------------------------------------------------------------
   排版：模型偶尔还是会带 ** 或列表符号出来
   ------------------------------------------------------------
   提示词里已经禁止了，但不能指望每次都对。这里只做「弄干净」，不改写内容：
   去掉强调符号、标题井号、行首的项目符号和序号。换行保留 —— 情绪的话
   分段本身就是节奏，塌成一段反而难读。
   ------------------------------------------------------------ */
function tidyReply(raw) {
  return String(raw || "")
    .replace(/\r\n?/g, "\n")
    .replace(/^\s{0,3}#{1,6}\s*/gm, "")
    .replace(/\*\*([^*\n]+)\*\*/g, "$1")
    .replace(/__([^_\n]+)__/g, "$1")
    .replace(/`([^`\n]+)`/g, "$1")
    .replace(/^\s*[-*•·]\s+/gm, "")
    .replace(/^\s*\d{1,2}[.、)]\s+/gm, "")
    .replace(/[ \t]+\n/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

/* ------------------------------------------------------------
   渲染：只追加，不重绘
   ------------------------------------------------------------ */

/**
 * 往对话流末尾放一条，返回节点。**不写 history、不存盘**。
 * @returns {{wrap: HTMLElement, bubble: HTMLElement}}
 */
function appendMsg(role, content, opts = {}) {
  const box = document.getElementById("chat");
  // 用户往上翻着看以前的话时，别因为新回复来了就把用户拽回底部。
  // 自己发的那条例外 —— 刚打完字，视线本来就该跟过去。
  const follow = role === "user" || nearBottom(box);

  const wrap = document.createElement("div");
  wrap.className = "msg " + (role === "user" ? "me" : "ai");

  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.textContent = role === "user" ? String(content || "") : tidyReply(content);
  wrap.appendChild(bubble);

  if (opts.crisis) {
    wrap.classList.add("is-crisis");
    wrap.appendChild(crisisCard(opts.crisis, opts.resources, !!opts.fresh));
  }
  if (role !== "user" && opts.suggest && opts.suggest.href) {
    const row = suggestRow(opts.suggest);
    if (row) wrap.appendChild(row);
  }
  box.appendChild(wrap);
  if (follow) box.scrollTop = box.scrollHeight;
  else if (role === "assistant") pendingNew = true;
  updateToBottom();
  return { wrap, bubble };
}

/* ------------------------------------------------------------
   回到最新
   ------------------------------------------------------------
   对话一长，人会往上翻着看以前说的话。这时新回复到了，屏幕上**什么都不动** ——
   用户只看得见自己停在的那一段，很容易以为对面没回。
   按钮只在离开底部时出现；真有新回复，才改口说「有新回复」。
   ------------------------------------------------------------ */
let pendingNew = false;

function updateToBottom() {
  const box = document.getElementById("chat");
  const btn = document.getElementById("to-bottom");
  if (!box || !btn) return;
  const away = !nearBottom(box);
  btn.hidden = !away;
  btn.textContent = pendingNew ? "有新回复 ↓" : "回到最新 ↓";
  // 渐变遮罩跟着按钮走：只在按钮出现时压一层，平时不挡正文
  const stage = btn.closest(".chat-stage");
  if (stage) stage.classList.toggle("is-away", away);
  if (!away) pendingNew = false;
}

function scrollToLatest() {
  const box = document.getElementById("chat");
  if (!box) return;
  pendingNew = false;
  const reduce = window.matchMedia
    && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (box.scrollTo) box.scrollTo({ top: box.scrollHeight, behavior: reduce ? "auto" : "smooth" });
  else box.scrollTop = box.scrollHeight;
  updateToBottom();
}

/* ------------------------------------------------------------
   时间分隔线
   ------------------------------------------------------------
   隔天再打开时，旧对话没有任何时间线索 —— 看起来像「刚才说的」，
   也让人分不清对面记不记得那是昨天。加一条线，只陈述时间，不猜内容。
   只在**间隔超过半小时**时画，否则每一句都顶着一条线，很吵。
   ------------------------------------------------------------ */
const SEP_GAP_MS = 30 * 60 * 1000;

/** @param {number} t 毫秒时间戳 */
function sepLabel(t) {
  const d = new Date(t);
  const now = new Date();
  const hm = String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
  if (d.toDateString() === now.toDateString()) return "今天 " + hm;
  const y = new Date(now.getTime());
  y.setDate(now.getDate() - 1);
  if (d.toDateString() === y.toDateString()) return "昨天 " + hm;
  return (d.getMonth() + 1) + " 月 " + d.getDate() + " 日 " + hm;
}

function sepNode(t) {
  const el = document.createElement("div");
  el.className = "day-sep";
  el.setAttribute("role", "separator");
  const span = document.createElement("span");
  span.textContent = sepLabel(t);
  el.appendChild(span);
  return el;
}

/** 离底不到 80px 就算「还在看最新的」——留一点余量，别为一行字争。 */
function nearBottom(box) {
  return box.scrollHeight - box.scrollTop - box.clientHeight < 80;
}

/** 「清空对话」只在真有对话时出现：空页面挂一颗按钮，点下去只会弹「还没有对话」。 */
function syncClearBtn() {
  const btn = document.getElementById("btn-clear");
  if (btn) btn.hidden = !chatHistory.length;
}

/** 只记进 history 并落盘，不碰 DOM —— 流式定稿那一侧也要用。 */
function recordMsg(role, content, opts = {}) {
  const entry = { role, content, t: Date.now() };
  if (opts.crisis) {
    entry.crisis = opts.crisis;
    entry.resources = opts.resources;
  }
  if (opts.suggest && opts.suggest.href) entry.suggest = opts.suggest;
  chatHistory.push(entry);
  if (chatHistory.length > HISTORY_MAX) chatHistory = chatHistory.slice(-HISTORY_MAX);
  saveHistory();
  syncClearBtn();
}

/** 追加一条并落盘（用户/AI 的正式消息都走这里）。 */
function addMsg(role, content, opts = {}) {
  // 上一次说话是半小时以前（页面挂着没关 / 隔天回来）：先画一条时间线
  const prevT = chatHistory.length
    ? (Number(chatHistory[chatHistory.length - 1].t) || 0) : 0;
  recordMsg(role, content, opts);

  const node = appendMsg(role, content, { ...opts, fresh: true });
  if (prevT && Date.now() - prevT > SEP_GAP_MS) node.wrap.before(sepNode(Date.now()));
  // 只给 AI 的新回复做「逐字晕开」（见 common.js 的 inkIn）。
  //   重开页面看历史时不晕 —— 那些字早就在那儿了，再晕一次像在重播。
  //   这里用 8ms/字而不是默认值：一段 120 字的回答若按 16ms 走，
  //      最后一颗字要等将近 2 秒才清晰，中间整段是糊的 —— 这一页最要紧的就是
  //      「用户说的我看得见」，动画不能挡在前面。
  if (role === "assistant") {
    try { inkIn(node.bubble, { per: 8 }); } catch (e) { /* 动画失败不影响读 */ }
  }
  return node;
}

/** 事务型问题的转介入口：气泡下方一个站内链接，点了去对应页面。 */
function suggestRow(link) {
  const row = document.createElement("div");
  row.className = "suggest-row";
  const href = String((link && link.href) || "");
  // 只认站内页面：服务端给的是常量，也不把任意值当跳转目标
  if (!/^[a-z0-9_-]+\.html$/i.test(href)) return null;
  const a = document.createElement("a");
  a.className = "btn ghost chip-sm";
  a.href = href;
  a.textContent = String((link && link.label) || "去对应页面");
  row.appendChild(a);
  return row;
}

/** 空对话时的开场：一段自我介绍 + 四句可点的话。 */function startersRow() {
  const row = document.createElement("div");
  row.className = "starters";
  STARTERS.forEach(text => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "starter";
    btn.textContent = text;
    btn.addEventListener("click", () => send(text));
    row.appendChild(btn);
  });
  return row;
}

function hideStarters() {
  document.querySelectorAll("#chat .starters").forEach(el => el.remove());
}

/** 按当前时间打个招呼：凌晨那句比「你好」更像有人在这儿。 */
function greetWord() {
  const h = new Date().getHours();
  if (h < 5) return "这么晚还醒着。";
  if (h < 11) return "早上好。";
  if (h < 14) return "中午好。";
  if (h < 18) return "下午好。";
  if (h < 23) return "晚上好。";
  return "这么晚还没睡。";
}

function renderChat() {
  const box = document.getElementById("chat");
  box.innerHTML = "";
  box.classList.toggle("is-chat", chatHistory.length > 0);
  syncClearBtn();
  if (!chatHistory.length) {
    const hi = appendMsg("assistant",
      greetWord() + "我是小Y。这儿不用组织语言，想到哪儿说到哪儿。\n"
      + "我不会给你打分，也不会劝你「想开点」。");
    hi.bubble.classList.add("greet");
    box.appendChild(startersRow());
    return;
  }
  let prevT = 0;
  chatHistory.forEach(m => {
    const t = Number(m.t) || 0;
    if (t && (!prevT ? Date.now() - t > SEP_GAP_MS : t - prevT > SEP_GAP_MS)) {
      box.appendChild(sepNode(t));
    }
    if (t) prevT = t;
    appendMsg(m.role, m.content, {
      crisis: m.crisis, resources: m.resources, suggest: m.suggest,
    });
  });
  box.scrollTop = box.scrollHeight;
}

/* ------------------------------------------------------------
   求助卡：号码必须是能点的
   ------------------------------------------------------------
   正文里写「请拨打 400-161-9995」是不够的 —— 人在慌的时候不会去复制号码。
   这张卡只在服务端判定危机时出现，标题分三档，动作都一样：打给能立刻接住用户的人。
   ------------------------------------------------------------ */
function crisisCard(tier, resources, fresh) {
  const card = document.createElement("div");
  card.className = "crisis-card";
  // 只有**刚到达**的那张才是 alert。重开页面时从本地历史重绘的旧卡
  //   不该再抢一次播报 —— 读屏用户会以为又出了一次事。
  if (fresh) card.setAttribute("role", "alert");

  const title = document.createElement("p");
  title.className = "crisis-title";
  title.textContent = CRISIS_TITLES[tier] || CRISIS_TITLES.ideation;
  card.appendChild(title);

  const acts = document.createElement("div");
  acts.className = "crisis-acts";
  const list = Array.isArray(resources) && resources.length ? resources : DEFAULT_RESOURCES;
  list.forEach(item => {
    const tel = String((item && item.tel) || "").replace(/[^\d+]/g, "");
    if (!tel) return;
    const a = document.createElement("a");
    a.className = "btn ghost crisis-call";
    a.href = "tel:" + tel;
    a.textContent = String((item && item.label) || ("打 " + tel));
    // 电脑上 `tel:` 往往什么都不发生（没有拨号程序），点一下像按坏了。
    //   所以顺手把号码复制到剪贴板并提示 —— 手机照常拨号，两边都不吃亏。
    a.addEventListener("click", () => {
      try {
        const p = navigator.clipboard && navigator.clipboard.writeText(tel);
        if (p && p.then) p.then(() => toast("号码已复制：" + tel, "ok")).catch(() => {});
      } catch (e) { /* 剪贴板不可用就只拨号 */ }
    });
    acts.appendChild(a);
  });
  card.appendChild(acts);

  const note = document.createElement("p");
  note.className = "crisis-note";
  // 备注**不能复述正文**：上面那条回复已经说了「把东西放远一点」，
  //   卡片里再说一遍就成了同一句话说两次，反而像模板。
  //   这里只补正文没说的一句：找个人来。
  note.textContent = tier === "third_party"
    ? "你不需要一个人判断这件事。跟辅导员说的时候，把他说过的话原样转述就行。"
    : "不用一个人待着 —— 这会儿能给谁打电话，就打给谁，让他过来陪你。";
  card.appendChild(note);
  return card;
}

/* ============================================================
   等待体验
   ------------------------------------------------------------
   三条要求：
     ① **不要省略号** —— 一串点点看着像卡死，也像敷衍；
     ② 要给出**大概还要多久**，让人心里有数；
     ③ 措辞要有**温度** —— 这是情绪陪伴页，不是下载进度条。

   做法：先说一句「人话」（我在认真想怎么回用户），再跟一个不断缩短的秒数；
   超过预估时间就换成「还在写，别急」这类安抚语，**绝不干等**。

   预估不写死：把上一轮的真实耗时记进 localStorage 做平滑，机器快慢自适应。
      首次用 8 秒兜底 —— 后端限了输出长度（max_tokens=420），实测 3~6 秒；
      优先多报一点，也别报少了让人盯着「还要 2 秒」等十秒。
   所有文案一律**不带省略号**，包括按钮上的字。
   ============================================================ */

/** 真实耗时的平滑值（毫秒），存在本地 */
const ETA_KEY = "emotion_reply_ms";
/** 首次 5 秒。实测 1.5~2.6 秒，但优先多报一点 —— 提前到是惊喜，报少了是失信。 */
const ETA_DEFAULT = 5000;
/** 低于这个耗时就不记 —— 否则一次极快的回复会把预估拉得很低，
 *  下次真的慢下来时用户会觉得「说好的几秒呢」。
 *  1800 而不是 3000：真实耗时大多在 2 秒出头，阈值卡在 3000 会让预估
 *    永远停在首次的 5 秒，报的数和实际差一倍。 */
const ETA_MIN_RECORD = 1800;

/** 等待开场白：随机挑一条，免得每轮都是同一句显得机械。 */
const WAIT_LINES = [
  "我在认真读你的话，想好好回你一句。",
  "你的话我收到了。给我一点点时间，我不想随便敷衍你。",
  "我在慢慢想怎么回应你，别急。",
  "先深呼吸一下，我在这里，正在组织想对你说的话。",
];

/** 超出预估之后的话：不报负数秒数，换成安抚。 */
const OVERRUN_LINES = [
  "还在写，不想草草收尾，再等我一会儿。",
  "我想说得再仔细一点，马上就好。",
  "就快好了，谢谢你愿意等我把话说完。",
];

/** @param {string[]} arr */
function pickOne(arr) {
  return arr[Math.floor(Math.random() * arr.length)];
}

/** 预估此处回复耗时（毫秒）。 */
function estimatedMs(text) {
  const v = Number(localStorage.getItem(ETA_KEY) || "");
  const base = (v >= ETA_MIN_RECORD && v <= 60000) ? v : ETA_DEFAULT;
  // 短句和三百字的倾诉不该报同一个数：按字数温和修正，但不夸张到失真。
  const n = String(text || "").length;
  const factor = n <= 12 ? 0.75 : (n >= 120 ? 1.25 : 1);
  return Math.max(4000, Math.round(base * factor));
}

/** 记下此处真实耗时，做指数平滑（新值占 4 成）。 */
function rememberMs(ms) {
  if (!(ms >= ETA_MIN_RECORD && ms <= 60000)) return;
  const prev = Number(localStorage.getItem(ETA_KEY) || "");
  const next = prev >= ETA_MIN_RECORD ? Math.round(prev * 0.6 + ms * 0.4) : Math.round(ms);
  try { localStorage.setItem(ETA_KEY, String(next)); } catch (e) { /* 存不下不影响 */ }
}

/**
 * 在当前对话流末尾挂一个「正在写」的气泡，并每秒更新剩余时间。
 *
 * 这个气泡**不进 history**（那会污染对话记录、还会被写进 localStorage）——
 * 它只是 DOM 上的临时节点，回复到了就摘掉。
 *
 * @param {number} estMs 预估耗时
 * @param {string} [headText] 指定开场白（「换一句」时用，不要再说「我在认真读你的话」）
 * @returns {{stop: () => void}}
 */
function showWaiting(estMs, headText) {
  const box = document.getElementById("chat");
  const wrap = document.createElement("div");
  wrap.className = "msg ai";
  // 这个气泡每秒改一次字数（「大概还要 7 秒」→ 6 秒…）。
  //   `#chat` 是 role="log" aria-live="polite"，不挡住的话读屏会**每秒念一次**，
  //   把用户正在听的上一条回复全冲掉。里面的数字只对眼睛有用，读屏另起一句
  //   「小Y 正在写」（见 send 里的 announce），说到就够。
  wrap.setAttribute("aria-hidden", "true");
  const bubble = document.createElement("div");
  bubble.className = "bubble wait-bubble";
  wrap.appendChild(bubble);
  box.appendChild(wrap);
  box.scrollTop = box.scrollHeight;

  const head = headText || pickOne(WAIT_LINES);
  const t0 = Date.now();

  const paint = () => {
    const elapsed = Date.now() - t0;
    const left = Math.ceil((estMs - elapsed) / 1000);
    // 三档，不是两档：
    //   · 还剩 2 秒以上 → 报数，让人心里有数；
    //   · 还剩 1 秒 → 「就快好了」，别报「还要 1 秒」然后 0.2 秒后到；
    //   · **真超过预估** → 才换安抚语。
    //   用 `left > 1 ? 报数 : 安抚` 时，2 秒的回复会在最后 0.3 秒
    //   闪一下「还在写，不想草草收尾」—— 像卡住了，反而更慌。
    let tail;
    if (elapsed > estMs) tail = pickOne(OVERRUN_LINES);
    else if (left > 1) tail = `大概还要 ${left} 秒。`;
    else tail = "就快好了。";
    bubble.innerHTML = `${escapeHtml(head)}`
      + `<span class="wait-eta">${escapeHtml(tail)}</span>`;
    box.scrollTop = box.scrollHeight;
  };
  paint();
  const timer = setInterval(paint, 1000);

  return {
    stop() { clearInterval(timer); if (wrap.parentNode) wrap.remove(); },
  };
}

/* ============================================================
   流式接收
   ------------------------------------------------------------
   等 2~3 秒才「啪」地出现一整段，对着一个不动的气泡等，
   人会怀疑对面是不是没在读 —— 这是这一页最伤人的一段空白。
   所以一个字一个字地长出来，第一个字 0.5 秒左右就到。
   收不到流（网关缓冲 / 老浏览器 / 中途断）就退回一次性接口，
      界面表现不变，不会让谁打不出字。
   ============================================================ */

/**
 * 用 SSE 收一条回复。任何异常都往上抛，由调用方决定退回 REST。
 * @param {{message:string, history:Array}} body
 * @param {(partial:string)=>void} onDelta
 * @returns {Promise<{reply:string, crisis:string, resources:Array}>}
 */
async function streamReply(body, onDelta) {
  const base = await resolveApiBase();
  const headers = { "Content-Type": "application/json" };
  const token = getToken();
  if (token) {
    // 与 common.js 的 api() 同一套：两个头都发，绕开网关改写 Authorization
    headers["X-Campus-Token"] = token;
    headers["Authorization"] = "Bearer " + token;
  }

  const res = await fetch(base + "/emotion/chat/stream", {
    method: "POST", headers, body: JSON.stringify(body),
  });
  // 429 的那句本来就是人话，直接抛出去显示，不要再多打一次接口
  if (res.status === 429) {
    const d = await res.json().catch(() => ({}));
    const err = new Error(String((d && d.detail) || "说得有点快，歇一会儿再说。"));
    err.noRetry = true;
    throw err;
  }
  if (!res.ok || !res.body) throw new Error("stream-unavailable");

  const reader = res.body.getReader();
  const dec = new TextDecoder("utf-8");
  let buf = "", full = "", done = null;

  while (true) {
    const step = await reader.read();
    if (step.done) break;
    buf += dec.decode(step.value, { stream: true });
    let cut;
    while ((cut = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, cut);
      buf = buf.slice(cut + 2);
      for (const line of block.split("\n")) {
        if (!line.startsWith("data:")) continue;
        let ev;
        try { ev = JSON.parse(line.slice(5).trim()); } catch (e) { continue; }
        if (typeof ev.t === "string" && ev.t) {
          full += ev.t;
          onDelta(full);
        }
        if (ev.done) done = ev;
      }
    }
  }
  if (!done) throw new Error("stream-truncated");
  return {
    reply: String(done.reply || full || ""),
    crisis: String(done.crisis || ""),
    resources: Array.isArray(done.resources) ? done.resources : [],
    suggest: (done.suggest && typeof done.suggest === "object") ? done.suggest : {},
  };
}

/** 开一条「还在长」的气泡。不进 history、不晕开、不逐段播报。 */
function beginLive() {
  const box = document.getElementById("chat");
  const wrap = document.createElement("div");
  wrap.className = "msg ai";
  const bubble = document.createElement("div");
  bubble.className = "bubble streaming";
  wrap.appendChild(bubble);
  box.appendChild(wrap);
  // 流式时每来一段就改文字，读屏会跟着念碎句（「今天」「今天有」「今天有点」）。
  //   aria-busy 期间 live region 不播报，定稿后放开 —— 一条整句念一次。
  box.setAttribute("aria-busy", "true");
  box.scrollTop = box.scrollHeight;

  return {
    text() { return bubble.textContent; },
    update(t) {
      bubble.textContent = t;
      if (nearBottom(box)) box.scrollTop = box.scrollHeight;
      else pendingNew = true;
      updateToBottom();
    },
    discard() {
      wrap.remove();
      box.removeAttribute("aria-busy");
    },
    finish(full, crisis, resources, suggest) {
      bubble.classList.remove("streaming");
      bubble.textContent = tidyReply(full);
      if (crisis) {
        wrap.classList.add("is-crisis");
        wrap.appendChild(crisisCard(crisis, resources, true));
      }
      if (suggest && suggest.href) {
        const row = suggestRow(suggest);
        if (row) wrap.appendChild(row);
      }
      box.removeAttribute("aria-busy");
      const prevT = chatHistory.length
        ? (Number(chatHistory[chatHistory.length - 1].t) || 0) : 0;
      recordMsg("assistant", full, { crisis, resources, suggest });
      if (prevT && Date.now() - prevT > SEP_GAP_MS) wrap.before(sepNode(Date.now()));
      if (nearBottom(box)) box.scrollTop = box.scrollHeight;
      else pendingNew = true;
      updateToBottom();
      return { wrap, bubble };
    },
  };
}

/* ============================================================
   发送
   ============================================================ */

/**
 * @param {string} [textArg] 传了就发这一句（开场胶囊、重试用）
 * @param {{retry?: boolean}} [opts]
 */
async function send(textArg, opts = {}) {
  const input = document.getElementById("msg");
  const btn = document.getElementById("btn-send");
  const text = String(textArg != null ? textArg : input.value).trim().slice(0, SEND_MAX);
  if (!text || busy) return;

  if (!opts.retry) {
    input.value = "";
    autoGrow(input);
    dropDraft();
    hideStarters();
    clearRedo();          // 新的一句来了，上一条的「换一句」就该收起来
    addMsg("user", text);
  }

  // 发送期间禁止重复点击，避免连点产生多轮请求
  busy = true;
  btn.disabled = true;
  btn.textContent = "正在写";              // 不带省略号

  const wait = showWaiting(estimatedMs(text));
  try { announce("小Y 正在写"); } catch (e) { /* 播报失败不影响对话 */ }
  const t0 = Date.now();
  let reply = "";
  let crisis = "";
  let resources = [];
  let suggest = {};
  let errMsg = "";
  let live = null;                    // 正在「长」的那条气泡
  // `slice(0, -1)` 去掉刚 push 进去的**这一条用户消息**：
  //    后端 `messages = [system, *history[-10:], {"role":"user","message": text}]`
  //    会自己再补一条，history 里带着就会把同一句话连说两遍。
  //    再 `.slice(-API_HISTORY)` 只送最近十条 —— 更早的留在本地就够。
  const body = { message: text, history: chatHistory.slice(0, -1).slice(-API_HISTORY) };

  try {
    const got = await streamReply(body, (partial) => {
      if (!live) { wait.stop(); live = beginLive(); }
      live.update(partial);
    });
    reply = String(got.reply || "").trim();
    crisis = String(got.crisis || "");
    resources = Array.isArray(got.resources) ? got.resources : [];
    suggest = (got.suggest && typeof got.suggest === "object") ? got.suggest : {};
  } catch (e) {
    // 流没接上（或中途断）：有半截就丢掉，退回一次性接口重新拿一份完整的。
    // 优先多花一次调用，也不要把半句话留在屏幕上 —— 那比慢更糟。
    if (live) { live.discard(); live = null; }
    if (e && e.noRetry) {
      errMsg = String(e.message || "");
    } else {
      // 流断了之后是纯等待 —— 原来的气泡已经撤了，再挂一个，
      // 否则屏幕上什么都不动，比之前更慌。
      const wait2 = showWaiting(estimatedMs(text));
      try {
        const data = await api("/emotion/chat", { method: "POST", body });
        reply = String(data.reply || "").trim();
        crisis = String(data.crisis || "");
        resources = Array.isArray(data.resources) ? data.resources : [];
        suggest = (data.suggest && typeof data.suggest === "object") ? data.suggest : {};
      } catch (e2) {
        errMsg = String((e2 && e2.message) || "");
      } finally {
        wait2.stop();
      }
    }
  } finally {
    rememberMs(Date.now() - t0);
    wait.stop();
    busy = false;
    btn.disabled = false;
    btn.textContent = "发送";
    // 说完一句通常还要接着说 —— 焦点留在输入框，不要让用户再去点一下
    if (input) { try { input.focus(); } catch (e) { /* 焦点失败不影响对话 */ } }
  }

  // 流式那条已经显示在屏幕上了：就地定稿（走 tidyReply、必要时挂求助卡、落盘）
  if (live) {
    const node = live.finish(reply || live.text(), crisis, resources, suggest);
    if (!crisis && !(suggest && suggest.href)) redoRow(node);
    return;
  }

  if (reply) {
    const node = addMsg("assistant", reply, { crisis, resources, suggest });
    if (!crisis && !(suggest && suggest.href)) redoRow(node);
    return;
  }

  // 429 的那句本来就是人话（「说得有点快，歇一会儿再说」），直接说出来，
  // 不要再盖一层兜底文案 —— 否则用户以为是自己说错了什么。
  if (/说得有点快|过于频繁|稍后再试/.test(errMsg)) {
    addMsg("assistant", errMsg);
    return;
  }

  // 真没拿到回复：先说一句暖的垫着，同时留一个「再发一次」——
  // 不能让人把刚才那段掏心窝的话再打一遍。
  const node = appendMsg("assistant", localComfort(text));
  node.bubble.classList.add("fallback");
  node.wrap.appendChild(retryRow(text, node));
}

/** 失败气泡下面的「再发一次」。retry 不重复添加用户消息。 */
function retryRow(text, node) {
  const row = document.createElement("div");
  row.className = "retry-row";

  const hint = document.createElement("span");
  hint.className = "retry-hint";
  hint.textContent = "刚才没连上，这句是先垫的。";

  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "btn ghost chip-sm";
  btn.textContent = "再发一次";
  btn.addEventListener("click", () => {
    row.remove();
    node.wrap.remove();
    send(text, { retry: true });
  });

  row.appendChild(hint);
  row.appendChild(btn);
  return row;
}

/* ------------------------------------------------------------
   换一句
   ------------------------------------------------------------
   被误解的时候，最省力的不是"重新解释一遍"，是让它重说一次。
   只在**最后一条** AI 回复下面出现，也只换这一条：
     · 危机回复不挂这个按钮 —— 求助卡不是"没接住"，不能让人换掉；
     · 换的时候不重发用户消息（气泡不重复），旧回复留在屏幕上直到新的回来；
     · 后台会验明「要换的那句」真的在历史里，再把这条从上下文摘掉。
   ------------------------------------------------------------ */
function clearRedo() {
  document.querySelectorAll("#chat .redo-row").forEach(el => el.remove());
}

function redoRow(node) {
  clearRedo();
  if (!node || !node.wrap) return;
  const row = document.createElement("div");
  row.className = "retry-row redo-row";

  /* 只留一颗低调的胶囊：每句回复后面都跟一句「没接住？」，
     等于替用户先怀疑一次刚才那句话，读起来像在道歉。 */
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "btn ghost chip-sm";
  btn.textContent = "换一句";
  btn.addEventListener("click", () => retryLast(btn));

  row.appendChild(btn);
  node.wrap.appendChild(row);
}

/** 让最后一条回复重说一次（不重复用户气泡）。 */
async function retryLast(btn) {
  if (busy) return;
  const last = chatHistory[chatHistory.length - 1];
  const prev = chatHistory[chatHistory.length - 2];
  if (!last || last.role !== "assistant" || !prev || prev.role !== "user") return;
  const text = String(prev.content || "").trim();
  if (!text) return;

  busy = true;
  btn.disabled = true;
  btn.textContent = "在换";
  // 换的期间也不要让用户再发一条 —— 两条回复会抢同一个位置
  const sendBtn = document.getElementById("btn-send");
  if (sendBtn) { sendBtn.disabled = true; sendBtn.textContent = "正在写"; }
  // 换一句时不要说「我在认真读你的话」—— 已经读过了，是重新说一次
  const wait = showWaiting(estimatedMs(text), "我换个说法，重新说一次。");
  const wrap = btn.closest(".msg");
  const bubble = wrap && wrap.querySelector(".bubble");
  // 流式会就地改写这条气泡。先把旧句子留一份：中途断了要原样放回去，
  //   留半句比慢更糟 —— 用户会以为那句才是新的。
  const oldText = bubble ? bubble.textContent : "";
  const t0 = Date.now();
  try {
    let streaming = false;
    const got = await streamReply(
      {
        message: text,
        // 整段历史都带上：后台要用它验明 avoid 真的存在，再把这条回复摘掉。
        //   只发前半段的话，avoid 会被当成"来路不明的文字"直接丢掉。
        history: chatHistory,
        avoid: last.content,
      },
      (partial) => {
        if (!bubble) return;
        // 第一个字到了就把「大概还要几秒」撤掉：屏幕上已经有东西在长了
        if (!streaming) { streaming = true; wait.stop(); bubble.classList.add("streaming"); }
        bubble.textContent = partial;
        if (nearBottom(document.getElementById("chat"))) {
          const box = document.getElementById("chat");
          box.scrollTop = box.scrollHeight;
        }
      });
    const reply = String((got && got.reply) || "").trim();
    if (!reply) throw new Error("empty");
    // 落盘的那一份也换掉，否则下次刷新又变回旧句子
    last.content = reply;
    last.t = Date.now();
    saveHistory();

    if (bubble) {
      bubble.classList.remove("streaming");
      bubble.textContent = tidyReply(reply);
      try { inkIn(bubble, { per: 8 }); } catch (e) { /* 动画失败不影响读 */ }
    }
    clearRedo();
    if (wrap && bubble) redoRow({ wrap, bubble });
    try { announce("换了一句"); } catch (e) { /* 播报失败不影响对话 */ }
  } catch (e) {
    // 把旧句子放回去，只告诉用户这次没换成
    if (bubble) {
      bubble.classList.remove("streaming");
      bubble.textContent = oldText;
    }
    const why = String((e && e.message) || "");
    toast(/说得有点快|过于频繁/.test(why) ? why : "这次没换成，刚才那句先留着", "ok");
    btn.disabled = false;
    btn.textContent = "换一句";
  } finally {
    rememberMs(Date.now() - t0);
    wait.stop();
    busy = false;
    if (sendBtn) { sendBtn.disabled = false; sendBtn.textContent = "发送"; }
  }
}

/** GLM 未接入 / 断网时的本地安抚兜底（保证演示可用，也接得住真实的话）。 */
function localComfort(text) {
  const t = String(text || "");
  if (/睡不着|失眠|睡不好|做噩梦|早醒/.test(t)) {
    return "睡不着的时候，脑子最容易把事放大。\n先别逼自己闭眼，起来喝口温水，把明天要做的事写在纸上，写完再躺回去。";
  }
  if (/孤独|没人|一个人|没朋友|不合群/.test(t)) {
    return "一个人待着的滋味确实不好受，尤其是周围看着都很热闹的时候。\n你不用马上变开朗，先找一个愿意听你说话的人，哪怕只说一句「我最近不太好」。";
  }
  if (/室友|舍友|吵架|闹矛盾|被排挤|孤立/.test(t)) {
    return "天天要见面的人闹得不愉快，回宿舍都像上刑。\n这次先别急着分对错，把你最在意的那一点写下来，等情绪落下去再谈。";
  }
  if (/爸妈|父母|家里|家人/.test(t)) {
    return "家里的事最难免让人又气又愧疚，那不是我该评判的。\n你现在能做的，是先照顾好自己的吃和睡，别把所有力气都耗在解释上。";
  }
  if (/考试|成绩|挂科|作业|论文|延毕|毕不了业|学不/.test(t)) {
    return "学业上的担心很常见，你已经很努力了。\n先别想整座山，挑最小的一件做完——哪怕只是打开文档写三行。";
  }
  if (/没用|废物|讨厌自己|我不行|很差|失败/.test(t)) {
    return "你这么说自己的时候，我不太认同，但我知道你是真的这么感觉。\n今天先不做评判，找一件你做成了的小事告诉我，哪怕是按时吃了饭。";
  }
  if (/累|疲|烦|压力|焦虑|撑不住|喘不过/.test(t)) {
    return "听起来你最近挺累的，而且是那种睡一觉也缓不过来的累。\n先别安排新的任务了，今晚给自己留半小时什么都不干。";
  }
  if (/难过|伤心|哭|委屈|失落/.test(t)) {
    return "抱抱你。难过的时候不用急着好起来，我陪着你。\n可以再多说一点，是什么让你这么难受？";
  }
  return "我在认真听。谢谢你愿意和我分享。\n可以再多和我说说吗，哪怕只是现在心里的一个感觉。";
}

/* ------------------------------------------------------------
   输入框：自动长高 + 中文输入法安全
   ------------------------------------------------------------ */
function autoGrow(el) {
  if (!el) return;
  el.style.height = "auto";
  // 最多长到 96px（约四行），再长就在框里滚 —— 否则输入框会把对话挤没
  el.style.height = Math.min(el.scrollHeight, 96) + "px";
}

/* ------------------------------------------------------------
   草稿：打了一半去接水、或误刷新，回来还在
   ------------------------------------------------------------
   这一页写的常常是不想被别人看见的话，草稿只存本机，发送/清空即删。
   只装在这一个用户的浏览器里；换设备不会有。
   ------------------------------------------------------------ */
let draftTimer = 0;

function saveDraft(v) {
  clearTimeout(draftTimer);
  draftTimer = setTimeout(() => {
    try {
      if (String(v || "").trim()) localStorage.setItem(DRAFT_KEY, v);
      else localStorage.removeItem(DRAFT_KEY);
    } catch (e) { /* 存不下不影响输入 */ }
  }, 300);
}

function dropDraft() {
  clearTimeout(draftTimer);
  try { localStorage.removeItem(DRAFT_KEY); } catch (e) { /* 同上 */ }
}

function loadDraft(input) {
  try {
    const d = localStorage.getItem(DRAFT_KEY);
    if (d) { input.value = d; autoGrow(input); }
  } catch (e) { /* 隐私模式读不到，按空白开始 */ }
}

function clearChat() {
  if (busy) {
    toast("等这句说完再清空", "ok");
    return;
  }
  if (!chatHistory.length) {
    toast("这页还没有对话", "ok");
    return;
  }
  // 说明白范围：只清本机显示。小Y 记住的内容、后台的会话统计都不受影响 ——
  //   不说清楚，用户会以为「清空 = 全部删掉了」。
  if (!confirm("清空这页对话？\n\n只清除这台设备上的显示，小Y 记住的内容不会删除。")) return;
  chatHistory = [];
  try { localStorage.removeItem(HISTORY_KEY); } catch (e) { /* 读不到就算了 */ }
  renderChat();
  toast("这页对话已清空（仅本机）", "ok");
  const input = document.getElementById("msg");
  if (input) input.focus();
}

/* ---------- 启动 ---------- */
renderTopbar("emotion");
hydrateIcons();
renderChat();
updateToBottom();          // 开局就在底部，按钮不该露出来

(function bindComposer() {
  const input = document.getElementById("msg");
  const btn = document.getElementById("btn-send");
  const box = document.getElementById("chat");
  const toBottom = document.getElementById("to-bottom");
  if (btn) btn.addEventListener("click", () => send());
  if (toBottom) toBottom.addEventListener("click", scrollToLatest);
  if (box) box.addEventListener("scroll", updateToBottom, { passive: true });
  // 手机键盘弹起来时视口会矮一截，最新那句常被顶出可视区。
  // 只在「本来就在底部」时跟着滚，不要把正在往上翻的人拽回来。
  if (box && window.visualViewport) {
    window.visualViewport.addEventListener("resize", () => {
      if (nearBottom(box)) box.scrollTop = box.scrollHeight;
    });
  }
  if (!input) return;
  loadDraft(input);
  autoGrow(input);
  input.addEventListener("input", () => {
    autoGrow(input);
    saveDraft(input.value);
  });
  input.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.shiftKey) return;
    // 输入法还在选词（拼音没上屏）时，回车是「确认候选」，不是「发送」。
    //   不判断这个，打「今天」按回车就会把半截拼音发出去。
    if (e.isComposing || e.keyCode === 229) return;
    e.preventDefault();
    send();
  });
})();
