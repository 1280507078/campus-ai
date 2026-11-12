/* 情绪对话页：只有对话，不含测评。测评已拆到 emotion-quiz.html */
requireAuth();

/* ⚠️ 变量名不能叫 `history`：顶层 `let history` 会**遮蔽 `window.history`**，
   而本页需要使用 `history.replaceState` 清除地址栏中的 `?ask=`。
   否则会抛出 `history.replaceState is not a function`，页面外观正常，
   但刷新后同一句会再次出现在输入框。 */
let chatLog = JSON.parse(localStorage.getItem("emotion_history") || "[]");

function renderChat() {
  const box = document.getElementById("chat");
  if (!chatLog.length) {
    box.innerHTML =
      `<div class="msg ai"><div class="bubble">你好，我是你的情绪陪伴伙伴。<br>今天过得怎么样？有什么想说的，我都在听。</div></div>`;
    return;
  }
  box.innerHTML = chatLog.map(m =>
    `<div class="msg ${m.role === "user" ? "me" : "ai"}">
       <div class="bubble">${escapeHtml(m.content)}</div></div>`).join("");
  box.scrollTop = box.scrollHeight;
}

function addMsg(role, content) {
  chatLog.push({ role, content });
  localStorage.setItem("emotion_history", JSON.stringify(chatLog));
  renderChat();
}

/* ============================================================
   等待体验
   ------------------------------------------------------------
   等待期间不插入「……」占位气泡。三条要求：
     ① **不使用省略号** —— 连续点号近似卡死，也显得敷衍；
     ② 给出**预计剩余时间**；
     ③ 措辞保持**温度** —— 本页为情绪陪伴，不是进度指示器。

   实现：先给出自然的等待说明（"正在想怎么回你"），随后显示递减的秒数；
   超过预估时间改用安抚性文案（"还在写，别急"），不让页面静止。

   ⚠️ 预估值为动态：将上一轮实际耗时写入 localStorage 做平滑，适应机器快慢。
      首次使用 12 秒兜底（短回复通常在 10~15 秒）。
   ⚠️ 所有文案**不带省略号**，包括按钮文字。
   ============================================================ */

/** 最近若干次真实耗时的平滑值（毫秒），存在本地 */
const ETA_KEY = "emotion_reply_ms";
const ETA_DEFAULT = 12000;
/** 低于这个耗时就不记 —— 否则一次极快的回复会把预估拉得很低，
 *  下次真的慢下来时用户会觉得「说好的几秒呢」。 */
const ETA_MIN_RECORD = 3000;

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
function estimatedMs() {
  const v = Number(localStorage.getItem(ETA_KEY) || "");
  return (v >= ETA_MIN_RECORD && v <= 60000) ? v : ETA_DEFAULT;
}

/** 记下此处真实耗时，做指数平滑（新值占 4 成）。 */
function rememberMs(ms) {
  if (!(ms >= ETA_MIN_RECORD && ms <= 60000)) return;
  const prev = Number(localStorage.getItem(ETA_KEY) || "");
  const next = prev >= ETA_MIN_RECORD ? Math.round(prev * 0.6 + ms * 0.4) : Math.round(ms);
  localStorage.setItem(ETA_KEY, String(next));
}

/**
 * 在当前对话流末尾挂一个「正在写」的气泡，并每秒更新剩余时间。
 *
 * 这个气泡**不进 chatLog**（那会污染对话记录、还会被写进 localStorage）——
 * 它只是 DOM 上的临时节点，回复到了就摘掉。
 *
 * @param {number} estMs 预估耗时
 * @returns {{stop: () => void}}
 */
function showWaiting(estMs) {
  const box = document.getElementById("chat");
  const wrap = document.createElement("div");
  wrap.className = "msg ai";
  const bubble = document.createElement("div");
  bubble.className = "bubble wait-bubble";
  wrap.appendChild(bubble);
  box.appendChild(wrap);
  box.scrollTop = box.scrollHeight;

  const head = pickOne(WAIT_LINES);
  const t0 = Date.now();

  const paint = () => {
    const left = Math.ceil((estMs - (Date.now() - t0)) / 1000);
    // 还有 1 秒以上就报数；否则换成安抚语 —— 报「还要 -3 秒」比不报更伤信任
    const tail = left > 1 ? `大概还要 ${left} 秒。` : pickOne(OVERRUN_LINES);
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

// 有没有一轮还在等回复。
// 输入框是内联 `onkeydown="send()"`，按钮 disabled 拦不住回车；
// 等待期间再敲一次回车会并发两轮，回复次序会乱，向量与对话也各写两份。
let sending = false;

async function send() {
  const input = document.getElementById("msg");
  const btn = document.getElementById("btn-send");
  const text = input.value.trim();
  if (!text) return;
  if (sending) { toast("上一条还在写，等它出来再说", "info"); return; }

  sending = true;
  input.value = "";
  addMsg("user", text);

  // 发送期间禁止重复点击，避免连点产生多轮请求
  btn.disabled = true;
  btn.textContent = "正在写";              // ★ 不带省略号

  const wait = showWaiting(estimatedMs());
  const t0 = Date.now();
  let reply;
  try {
    const data = await api("/emotion/chat", {
      method: "POST",
      // ⚠️ `slice(0, -1)` 去掉刚 push 进去的**这一条用户消息**：
      //    后端 `messages = [system, *chatLog[-10:], {"role":"user","message": text}]`
      //    会自己再补一条，chatLog 里带着就会把同一句话连说两遍。
      //    （若在这里切掉的是占位气泡，用户消息会留在 chatLog 里，同一句话被说两遍。）
      body: { message: text, history: chatLog.slice(0, -1) },
    });
    reply = data.reply || localComfort(text);
  } catch {
    // 后端 / GLM 未接入时的本地温柔兜底
    reply = localComfort(text);
  } finally {
    rememberMs(Date.now() - t0);
    wait.stop();
    sending = false;
    btn.disabled = false;
    btn.textContent = "发送";
  }

  addMsg("assistant", reply);
}

/** GLM 未接入时的本地安抚兜底（保证功能可用） */
function localComfort(text) {
  if (/累|疲|烦|压力|焦虑/.test(text)) return "听起来你最近挺累的。先深呼吸一下，你的感受是真实且合理的，我们可以一起慢慢梳理。";
  if (/难过|伤心|哭|委屈/.test(text)) return "抱抱你。难过的时候不用急着好起来，我陪着你，你可以多说说发生了什么。";
  if (/考试|成绩|挂科|学不|作业/.test(text)) return "学业上的担心很常见，你已经很努力了。要不要我们一起把任务拆小一点，一步一步来？";
  return "我在认真听。谢谢你愿意和我分享，可以再多和我说说你的感受吗？";
}

function clearChat() {
  // 清空是**不可撤销**的：这里存的是用户说过的心里话，
  // 误点一次就没了，所以先问一句。
  if (!confirm("清空后这段对话就找不回来了，确定清空吗？")) return;
  chatLog = [];
  localStorage.removeItem("emotion_history");
  renderChat();
  toast("对话已清空", "ok");
}

/* ============================================================
   从「学业规划」带过来的一句话
   ------------------------------------------------------------
   伴学页里问「我最近睡不好」，回答下面有个「去情绪陪伴」的按钮，
   地址里带着原话（`?ask=...`）。到这里**只预填、不自动发**：
     · 自动发等于替他把话又说了一遍，可能他只想先看看这个页面；
     · 预填后他能改个说法（「睡不好」改成「被室友吵得睡不着」）再发。
   预填完把 query 从地址栏抹掉 —— 刷新时不该再冒出来一次。

   ⚠️ 原话一律用 textContent 写进去：它是用户输入，放 innerHTML 就是一个 XSS 口。
   ============================================================ */
function carryFromPlanner() {
  let ask = "";
  try {
    ask = (new URLSearchParams(location.search).get("ask") || "").trim();
  } catch (e) {
    return;                 // 老浏览器没有 URLSearchParams，当作没带
  }
  if (!ask) return;
  if (ask.length > 200) ask = ask.slice(0, 200);

  const input = document.getElementById("msg");
  const box = document.getElementById("chat");
  if (!input || !box) return;
  input.value = ask;
  try { input.setSelectionRange(ask.length, ask.length); } catch (e) { /* 忽略 */ }

  const bar = document.createElement("div");
  bar.className = "ask-carry";
  const text = document.createElement("span");
  text.append("刚从「学业规划」带过来一句：");
  const quote = document.createElement("b");
  quote.textContent = ask;
  text.append(quote);
  const drop = document.createElement("button");
  drop.type = "button";
  drop.className = "btn ghost";
  drop.textContent = "不用了";
  drop.onclick = () => { input.value = ""; bar.remove(); input.focus(); };
  bar.append(text, drop);
  box.parentNode.insertBefore(bar, box);

  try { window.history.replaceState(null, "", location.pathname + location.hash); }
  catch (e) { /* 忽略 */ }
  input.focus();
}

/* ---------- 启动 ---------- */
renderTopbar("emotion");
hydrateIcons();
renderChat();
carryFromPlanner();
