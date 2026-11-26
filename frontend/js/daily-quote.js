// @ts-check
/* 首页「一句」：文案来自情绪陪伴那个模型，不再是固定清单里挑。

 ## 三条约束
   1. **首次进来是稳定的** —— 按「距 1970 的天数」取一句本地句，同一天刷新不变，
      免得「每日一句」变成「每刷新一次一句」。
   2. **点「换一句」才换**，而且换出来的必须是**新的**：优先用模型刚写的那批，
      本地兜底则随机取、且跳过当前这句（连点两次还是原句最像「按钮坏了」）。
   3. **接口挂了不影响页面** —— AI 拿不到就继续用本地清单，首页永远有一句话。

 ## 为什么不每次点一下都请求一次
 一次完整的模型往返要几百毫秒 + 一份 token，只为换一行字不划算。
 所以后端一次给 6 条（`GET /emotion/quote`），前端排队用；队列空了在后台悄悄补一批。
*/

/** @type {string[]} 本地兜底句：模型不可用、未登录、或队列空时顶上 */
const DAILY_QUOTES = [
  "今天也辛苦了，先喘口气。",
  "慢一点没关系，方向对就行。",
  "先把最小的一步做完，剩下的会自己接上。",
  "你不需要每天都很好，及格也算数。",
  "课表很满的时候，记得给自己留一个空格。",
  "做不完的事写下来，脑子就能空出来。",
  "状态不好的时候，先把饭吃好、把觉睡够。",
  "别人的进度条不是你的考卷。",
  "今天只赢一件事，也算赢。",
  "困了就睡，醒了再算账。",
  "比起一次做对，先做出来更重要。",
  "你不是效率低，是同时想做的事太多。",
  "允许自己有一个什么都不干的下午。",
  "会休息的人，才走得远。",
  "把「必须」换成「尽量」，肩膀会松一点。",
  "今天的天气、今天的饭、今天的课，先管好这三样。",
  "反复练的那几页，最后都会变成你的底气。",
  "不着急下结论，先把这一步走完。",
  "你已经比昨天的自己多知道一点了。",
  "实在撑不住就找人说说，这不叫软弱。",
  "把手机放远一点，专注 20 分钟试试。",
  "所有的准备，都在你看不见的地方攒着。",
];

/** 一次向模型要几条 */
const AI_BATCH = 6;

/** 距 1970-01-01 的整天数（按本地时区，不按 UTC —— 否则晚上 8 点后会跳到明天） */
function dayIndexToday() {
  const d = new Date();
  const local = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  return Math.floor(local.getTime() / 86400000);
}

/**
 * 渲染首页那张「一句」卡。
 * @param {string} [elId] 文案节点 id
 * @param {string} [btnId] 「换一句」按钮 id
 */
function initDailyQuote(elId = "quote-text", btnId = "quote-next") {
  const el = document.getElementById(elId);
  if (!el) return;

  /** 模型写好的那批，先进先出 */
  /** @type {string[]} */
  const queue = [];
  let pending = false;
  let shown = "";

  const paint = (text) => {
    if (!text || text === shown) return;
    shown = text;
    el.textContent = text;
  };

  /** 从本地清单随机取一句，跳过正在显示的那句 */
  const pickLocal = () => {
    if (DAILY_QUOTES.length < 2) return DAILY_QUOTES[0] || "";
    let s = DAILY_QUOTES[Math.floor(Math.random() * DAILY_QUOTES.length)];
    for (let guard = 0; s === shown && guard < 8; guard++) {
      s = DAILY_QUOTES[Math.floor(Math.random() * DAILY_QUOTES.length)];
    }
    return s;
  };

  /** 后台补货：失败就什么都不做，本地句照常用 */
  const refill = async () => {
    if (pending) return;
    if (typeof getToken === "function" && !getToken()) return;   // 未登录不打扰后端
    pending = true;
    try {
      const res = await api(`/emotion/quote?n=${AI_BATCH}`);
      const list = (res && res.quotes) || [];
      list.forEach((q) => {
        const s = String(q || "").trim();
        if (s && s !== shown && !queue.includes(s)) queue.push(s);
      });
    } catch { /* 静默：这是装饰文案，不该弹错误 */ }
    finally { pending = false; }
  };

  // 首屏：按天取一句本地句（稳定），随后悄悄从模型那里补一批
  const total = DAILY_QUOTES.length;
  paint(DAILY_QUOTES[((dayIndexToday() % total) + total) % total]);
  refill();

  const btn = document.getElementById(btnId);
  if (btn) {
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      // 队列里有模型句就直接用；空了先用本地顶上，同时后台再要一批
      if (queue.length) paint(/** @type {string} */ (queue.shift()));
      else {
        paint(pickLocal());
        refill();
      }
      if (queue.length <= 2) refill();          // 快用完时提前补，别等点了才等
    });
  }
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", () => initDailyQuote());
} else {
  initDailyQuote();
}
