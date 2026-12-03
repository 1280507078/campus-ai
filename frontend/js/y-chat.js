/* 地图页 · 小Y 悬浮语音对话
   ----------------------------------------------------------------------------
   为什么单独一个文件、而不是复用 学业规划页那套：

   `planner-plan.js` 里有 1000 多行是「计划编辑器」——周次、时段、课表同步、
   计划卡片、追问胶囊。地图页只需要「问一句、答一句」，把那些搬过来会连带
   初始化大量用不上的状态（还会和 nav.js 的 map 实例抢焦点）。

   ────────────────────────────────────────────────────────────────────────────
   语音走**浏览器原生**，不花一分钱：
     · 听 = SpeechRecognition（Edge 走微软后端，国内可用；Chrome 走 Google，
       到不了就报 network —— 这种情况自动退回打字，不假装在听）
     · 说 = speechSynthesis（读系统装的语音包，完全本地，不联网）
   为什么不用 GLM 的 ASR / TTS：按量计费，而且 TTS 在现有 Key 上直接 429。
   这个项目的定位是学生自己能用得起，所以优先音色普通也不挂收费接口。

     SpeechRecognition 只在 https 或 localhost 下可用（浏览器安全上下文），
        局域网 http://192.168.x.x 打开会没有麦克风按钮 —— 这是规范限制，不是 bug。
   ────────────────────────────────────────────────────────────────────────────

   对话**不落库**：不调 /planner/chat。学业规划那边的历史是用户自己攒的
     学习记录，地图页顺便问一句「图书馆怎么走」不该混进去。

   只读地图、只操作地图。能改的只有四样：起点终点两个输入框、可见点位、
     当前路线、地图视野（缩放/居中）。不写用户数据、不调写接口、不改 localStorage。
   ----------------------------------------------------------------------------
*/
(function () {
  "use strict";

  const fab = document.getElementById("y-fab");
  const panel = document.getElementById("y-panel");
  const body = document.getElementById("y-body");
  const form = document.getElementById("y-form");
  const input = document.getElementById("y-input");
  const sendBtn = document.getElementById("y-send");
  const closeBtn = document.getElementById("y-close");
  const hello = document.getElementById("y-fab-hello");
  const mic = document.getElementById("y-mic");
  const tip = document.getElementById("y-voice-tip");
  const tipText = document.getElementById("y-voice-text");
  const badge = document.getElementById("y-badge");
  const minBtn = document.getElementById("y-min");
  const stopSpeakBtn = document.getElementById("y-stop-speak");
  if (!fab || !panel || !body || !form) return;   // 别的页面引到这份脚本不该报错

  const HELLO_KEY = "yFabHelloSeen";
  const VOICE_KEY = "yVoiceOn";
  const RATE_KEY = "yVoiceRate";
  const VOL_KEY = "yVoiceVol";
  /* 说话方式由「我的 → 语音对话方式」决定，存本机（键名和 account.js 共用）。
     默认「点一下」：多轮追问时不用一直按着手指。 */
  const MODE = (function () {
    let m = "tap";
    try { m = localStorage.getItem("yVoiceMode") || "tap"; } catch (e) { m = "tap"; }
    return m === "hold" ? "hold" : "tap";
  })();

  let busy = false;
  let started = false;
  /* 这一轮用户问的原话。没有地图的页面上要把它原样带去 nav.html?q=…，
     所以不能只在 ask 的局部变量里待着。 */
  let curQ = "";
  /* 轮次只用来判断「第二个」指的是不是刚才那张清单：隔了两三轮还来接，
     接到的就不是用户心里的那个了。 */
  let turn = 0;
  /* 上一次真正执行过的导航。存下来是为了「再画一次」——
     人清掉路线、或者手滑说了别的，一句话就能回到刚才那条，不用重报起终点。 */
  let lastNav = null;
  /* 上一条回答的原文。「再说一遍 / 没听清」要能把它一字不差地重念一次 ——
     路上戴耳机没听清是常态，让人重新组织一遍问题是最不体贴的做法。 */
  let lastReply = "";
  /* 说了「别念了」之后，这一条回复只上屏、不出声。
     否则会变成：人嫌吵让它闭嘴，它先念一句「好，不念了」。
*/
  let muteNext = false;
  /* 朗读语速。0 = 还没定，跟着音色走（见 speechRate）；「说慢点 / 说快点」
     写进 localStorage —— 说慢点多半正是因为听不清，刷新一次就回原速等于白说。 */
  let voiceRate = 0;
  try { voiceRate = parseFloat(localStorage.getItem(RATE_KEY)) || 0; } catch (e) { voiceRate = 0; }
  function setRate(r) {
    voiceRate = r;
    try { localStorage.setItem(RATE_KEY, String(r)); } catch (e) { /* 隐私模式写不进，本次仍生效 */ }
  }
  /* 朗读音量同上：「大声点 / 小点声」在食堂、马路边最常调，
     和语速一起落盘，下次打开还是那一档。下限 0.25 —— 再小就等于关了，
     那种情况该说「别念了」，不该留一个听不见的音量让人以为坏了。 */
  let voiceVol = 1;
  try {
    const v = parseFloat(localStorage.getItem(VOL_KEY));
    if (v >= 0.25 && v <= 1) voiceVol = v;
  } catch (e) { voiceVol = 1; }
  function setVol(v) {
    voiceVol = Math.min(1, Math.max(0.25, Math.round(v * 100) / 100));
    try { localStorage.setItem(VOL_KEY, String(voiceVol)); } catch (e) { /* 本次仍生效 */ }
  }

  /* ======================= 一、渲染 ======================= */

  /* 极简 markdown：只认 `##` 标题、**粗体**、`代码`、行首短横线、换行。
     不引第三方库 —— 离线包要能跑，而且本项目的回答本来就只有这几种。
*/
  function mdLite(raw) {
    let s = escapeHtml(String(raw || "").replace(/\r\n/g, "\n").trim());
    s = s.replace(/^#{2,4}\s*(.+)$/gm, "<b>$1</b>");
    s = s.replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>");
    s = s.replace(/`([^`\n]+)`/g, "<code>$1</code>");
    s = s.replace(/^[ \t]*[-*][ \t]+/gm, "· ");
    return s.replace(/\n{3,}/g, "\n\n").replace(/\n/g, "<br>");
  }

  function push(role, html, extraClass) {
    const msg = document.createElement("div");
    msg.className = "y-msg " + role + (extraClass ? " " + extraClass : "");
    const bubble = document.createElement("div");
    bubble.className = "y-bubble";
    bubble.innerHTML = html;
    msg.appendChild(bubble);
    body.appendChild(msg);
    body.scrollTop = body.scrollHeight;
    return msg;
  }

  /* 状态条一出现，正文区就矮一截（它是下面独立的一条）。如果这时正贴着底，
     最后一行会被推到折线以下 —— 实测四颗候选胶囊只剩上半截。
     只在「本来就在底部附近」时才跟，不要把人正在看的历史消息拽走。 */
  function keepBottom() {
    if (!body) return;
    if (body.scrollHeight - body.scrollTop - body.clientHeight < 100) {
      body.scrollTop = body.scrollHeight;
    }
  }

  function pushTyping() {
    return push("ai", '<span class="y-typing"><i></i><i></i><i></i></span>', "pending");
  }

  /* 把「正在想」那三个点换成真正的回答：不新增气泡，避免一屏闪两下 */
  function fillTyping(msg, html) {
    const bubble = msg.querySelector(".y-bubble");
    if (!bubble) return;
    bubble.innerHTML = html;
    msg.classList.remove("pending");
    body.scrollTop = body.scrollHeight;
  }

  /* ======================= 二、语音（免费方案） ======================= */

  const SR = window.SpeechRecognition || window.webkitSpeechRecognition || null;
  const canTTS = typeof window.speechSynthesis !== "undefined"
    && typeof window.SpeechSynthesisUtterance !== "undefined";

  /* 安全上下文：https / localhost / 127.0.0.1。局域网 IP 走 http 时浏览器
     根本不给识别能力，按钮不该出现（点了也只会报错）。 */
  function secureContext() {
    const h = location.hostname;
    return location.protocol === "https:" || h === "localhost" || h === "127.0.0.1";
  }
  const canSTT = !!SR && secureContext();

  let listening = false;
  let rec = null;
  let listenTimer = 0;
  let settleTimer = 0;       // 「已经听到内容、静了两秒」的收尾定时器
  let timedOut = false;      // 这次是「等着等着没声音」自己收的，不是说完收的
  let voiceOn = true;
  try { voiceOn = localStorage.getItem(VOICE_KEY) !== "0"; } catch (e) { voiceOn = true; }

  /* 选声音：同样免费，但「哪个中文声音好听」差别很大。
     优先带 Natural / Online 的自然音（Edge 的晓晓、云希就在这一类），
     其次是 Google 的普通话，最后随便挑一个中文的。
     挑不到就不指定 —— 让浏览器用默认声音，也别硬塞一个英文的。 */
  const VOICE_PREF = [
    /Xiaoxiao|晓晓/i, /Xiaoyi|晓伊/i, /Yunxi|云希/i, /Yunyang|云扬/i,
    /Natural/i, /Google.*(普通话|Chinese|Mandarin)/i,
    /Tingting|婷婷/i, /Huihui|慧慧/i, /Yaoyao|瑶瑶/i
  ];

  /* 两类中文音色的底子完全不同：Edge 的「晓晓 / 云希」是神经网络音，说话有起伏；
     Windows 自带的「慧慧 / 康康 / 瑶瑶」是拼接音，快且平。同一套音高语速参数
     套在拼接音上会发飘、齿音更尖 —— 所以出口按音色分开设，而不是一个 1.04 走天下。 */
  function isNaturalVoice(v) {
    return !!v && /Natural|Online|Xiaoxiao|Xiaoyi|Yunxi|Yunyang|晓晓|晓伊|云希|云扬/i.test(v.name || "");
  }
  function speechRate(v) {
    if (voiceRate) return voiceRate;         // 用户自己说过「慢点 / 快点」，最优先
    return isNaturalVoice(v) ? 1 : 0.95;     // 拼接音偏快，降一档才听得清字
  }

  let zhVoice = null;
  let voiceLoaded = false;
  function pickZhVoice() {
    if (voiceLoaded) return zhVoice;
    const list = (canTTS && speechSynthesis.getVoices()) || [];
    if (!list.length) return null;            // 还没加载好，下次再说
    voiceLoaded = true;

    const zh = list.filter(v => /^zh/i.test(v.lang));
    if (!zh.length) { zhVoice = null; return null; }

    // 先按偏好名单挑（名单顺序 = 优先级），再退回「第一个 zh-CN」
    for (let i = 0; i < VOICE_PREF.length; i++) {
      const hit = zh.find(v => VOICE_PREF[i].test(v.name));
      if (hit) { zhVoice = hit; return zhVoice; }
    }
    zhVoice = zh.find(v => /^zh[-_]?CN/i.test(v.lang)) || zh[0];
    return zhVoice;
  }
  if (canTTS) {
    pickZhVoice();
    // Chrome 的 voices 是异步就绪的，第一次常常拿到空数组
    if (typeof speechSynthesis.addEventListener === "function") {
      speechSynthesis.addEventListener("voiceschanged", function () {
        voiceLoaded = false;
        pickZhVoice();
      });
    }
  }

  /* iOS 只允许在用户手势里开口：第一次从异步回调里 speak 会被静默丢掉，
     之后才放行。第一次碰面板时先丢一条音量 0 的空句做「解锁」——
     空句什么也不念，安卓与桌面浏览器没有副作用。 */
  let ttsUnlocked = false;
  function unlockTTS() {
    if (!canTTS || ttsUnlocked) return;
    ttsUnlocked = true;
    try {
      const u = new SpeechSynthesisUtterance(" ");
      u.volume = 0;
      speechSynthesis.speak(u);
    } catch (e) { /* 不支持就只剩文字，不影响对话 */ }
  }

  function showTip(text, quiet) {
    if (!tip) return;
    tip.hidden = false;
    /* 识别中的文字每几十毫秒刷一次。这条带了 aria-live，读屏会把每一版都念 ——
       那几秒里用户听到的是一串不断被打断的半句话，比不播报还乱。
       中间态（quiet）临时关掉播报，只留「在听 / 在说 / 没听清」这类真正的状态变化。 */
    tip.setAttribute("aria-live", quiet ? "off" : "polite");
    tipText.textContent = text;
    keepBottom();       // 状态条占掉一行，最后一条别被挤到折线以下
  }
  function hideTip() {
    if (!tip) return;
    tip.hidden = true;
  }

  function setState(name, on) {
    fab.classList.toggle(name, on);
    panel.classList.toggle(name, on);
  }

  /* 话筒按钮的按下态跟识别状态走：识别可能被浏览器自己结束（静音超时），
     这时按钮必须跟着弹回来，否则界面会一直显示「正在听」。 */
  function setMicOn(on) {
    if (!mic) return;
    mic.classList.toggle("is-on", !!on);
    /* 高亮是给眼睛的；读屏用户靠这个属性知道「这会儿正在听」 */
    mic.setAttribute("aria-pressed", on ? "true" : "false");
  }

  /* 缩写 / 号码 / 英文名的口语读法 —— 「写一套、念一套」：
     界面上仍是官方名（和地图标记对得上），念出来是大家平时嘴里说的那句。
       · 7-ELEVEn 照字母念会一个字母一个字母往外蹦；
                     「七幺幺便利店」又太正式，学生就说「七幺幺」
       · 小Y 中文里字母 Y 读「歪」，「小Y」念成「小歪」才像同学
       · 120/110/119 语音合成会念成「一百二十」，报警电话没人这么念
     号码必须卡 \b：不然「1200 米」会被念成「幺二零0 米」。
     以后遇到新的缩写，只往这里加一行。 */
  function spokenForm(s) {
    return String(s || "")
      .replace(/7-ELEVEn|7-11|711/gi, "七幺幺")
      .replace(/小\s*Y/gi, "小歪")
      /* 手机号逐位念：整串交给引擎，它会按数字大小读成「十三亿…」。
         11 位、以 1 开头，就是号码；不可能是距离或金额。 */
      .replace(/\b(1[3-9]\d{9})\b/g, function (m) { return m.split("").join(" "); })
      /* 报警号码只在「打 / 拨 / 急救」这类上下文里逐位念。
         原先无条件替换，「还有 120 米」也被念成「幺二零米」—— 那是距离。 */
      .replace(/(打|拨|拨打|叫|电话|急救|报警|火警|匪警)\s*(120|110|119|122)(?!\d)/g,
        function (m, pre, num) {
          const words = { "120": "幺二零", "110": "幺幺零", "119": "幺幺九", "122": "幺二二" };
          return pre + " " + (words[num] || num);
        });
  }

  /* 「08:10」念成「8 点 10 分」，不按字面念「零八，一零」。
     课表、截止时间、路线耗时里到处是这个格式；冒号换成逗号之后引擎会一个数字
     一个数字地蹦，听的人得在脑子里再拼一次。 */
  /* 百分比里的整数念中文：「百分之30」有的引擎会读「百分之三零」。 */
  function pctWords(n) {
    const v = Number(n);
    if (!Number.isFinite(v) || v !== Math.floor(v) || v < 0 || v > 100) return String(n);
    const d = "零一二三四五六七八九";
    if (v === 100) return "一百";
    if (v < 10) return d.charAt(v);
    if (v === 10) return "十";
    if (v < 20) return "十" + d.charAt(v - 10);
    const ten = Math.floor(v / 10);
    const one = v % 10;
    return d.charAt(ten) + "十" + (one ? d.charAt(one) : "");
  }

  function clockWords(h, m) {
    const hh = Number(h);
    const mm = Number(m);
    if (!(mm > 0)) return hh + " 点";
    return hh + " 点 " + (mm < 10 ? "零" + mm : mm) + " 分";
  }

  /* 把回答洗成「能念顺」的句子。
     直接念原文会念出「·」「——」「℃」这些符号，或者把「（校内路线）」
     这种备注也念进去，听感很机械。这里逐类换成人话：
       · 符号 -> 句读停顿
       · ℃ -> 摄氏度；% -> 百分之
       · 去掉「校内路线」这种只给眼睛看的备注
     缩写与号码的读法在 spokenForm 里，那一张表单独维护。 */
  function speakable(raw) {
    return spokenForm(String(raw || "")
      .replace(/```[\s\S]*?```/g, "")
      .replace(/^#{1,6}\s*/gm, "")
      .replace(/\*\*|__|`/g, "")
      .replace(/^[ \t]*[-*][ \t]+/gm, "")
      /* 时间段先处理：09:55–10:40 两头的冒号都要变成「点 / 分」，
         而且必须在下面「冒号换逗号」之前 —— 否则就成了「零九，五五」。 */
      .replace(/(\d{1,2}):(\d{2})\s*[–—\-~～至到]\s*(\d{1,2}):(\d{2})/g,
        function (m, h1, m1, h2, m2) {
          return clockWords(h1, m1) + " 到 " + clockWords(h2, m2);
        })
      .replace(/(\d{1,2}):(\d{2})/g, function (m, h, mi) {
        return clockWords(h, mi);
      })
      /* 固定电话 0591-83969815：不先摘掉横杠，下面的日期正则会从中间
         咬走「91-83」，念成「91 月 83 日」。摘成空格后引擎会逐位读。 */
      .replace(/(\d{3,4})-(\d{7,8})(?!\d)/g, function (m, a, b) {
        /* 后半段逐位读：整串当数字念会变成「八千三百九十六万…」。 */
        return a + " " + b.split("").join(" ");
      })
      /* 日期同理：回答里写的是「12-03 截止」，按字面念是「十二杠零三」。
         先认完整日期，再认 MM-DD（本项目两处都补零，所以卡两位）。 */
      .replace(/(\d{4})-(\d{1,2})-(\d{1,2})/g, function (m, y, mo, d) {
        return Number(y) + " 年 " + Number(mo) + " 月 " + Number(d) + " 日";
      })
      /* 「第 10-11 节」「第 3-4 周」长得也像 MM-DD，`10-11` 会被念成
         「10 月 11 日」。后面跟着「节 / 周 / 号」的，是范围不是日期。 */
      .replace(/(?<!\d)(\d{2})-(\d{2})(?!\d)(?!\s*(?:节|周|号|号楼|栋|层|楼))/g, function (m, mo, d) {
        return Number(mo) + " 月 " + Number(d) + " 日";
      })
      /* 「信息楼-402」中间那道杠，引擎会念成「杠」。断成两截更像人说话。 */
      .replace(/([\u4e00-\u9fa5])-(?=\d)/g, "$1 ")
      /* 「」不是删掉，是换成停顿：直接删会念成「说从图书馆到东区餐厅我把路线…」，
         一长串没有呼吸。换成逗号后「说，从图书馆到东区餐厅，我把路线…」才像人话。
         连着的逗号下面会合并。 */
      /* 但短名字要**去掉**引号而不是换成逗号：「从，图书馆，到，东区餐厅」
         念起来一顿一顿的，人不会这么说话。只有长引文才留停顿。
*/
      .replace(/「([^「」]{1,10})」/g, "$1")
      .replace(/[「」『』]/g, "，")
      .replace(/→/g, "到")
      .replace(/·/g, "，")
      .replace(/[：:]/g, "，")
      .replace(/——|—/g, "，")
      .replace(/…+/g, "，")
      .replace(/℃/g, "摄氏度")
      /* 圈码①②③④：语音合成会念成「圈一」或者直接跳过。
         换成「第一，」这种真能听懂的说法。
*/
      .replace(/[①-⑩]/g, function (m) {
        return "第" + ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十"][m.charCodeAt(0) - 0x2460] + "，";
      })
      .replace(/±/g, "正负")
      /* 百分号要连着数字一起换：先换成「百分之」再留给引擎，
         会念成「三十百分之」。中文习惯是「百分之三十」。 */
      .replace(/(\d+(?:\.\d+)?)\s*%/g, function (m, n) { return "百分之" + pctWords(n); })
      .replace(/%/g, "百分之")
      .replace(/[（(]\s*校内路线\s*[)）]/g, "")
      /* 括号里的插入语（「约 79 米」/「±100 米」）：语音引擎有的念「左括号」，
         有的直接吞字 —— 换逗号，「七幺幺，约七十九米」就顺了。
*/
      .replace(/[（(]/g, "，")
      .replace(/[）)]/g, "，")
      .replace(/\s+/g, " ")
      /* 「接不住 —— 我在…」把破折号换成逗号后会留下两侧空格，
         念出来是「接不住 ， 我在」，听着像断了两下。统一贴着标点。 */
      .replace(/\s*([，。！？；：、])\s*/g, "$1")
      /* 括号换逗号之后会留下「约 79 米，西区餐厅」这种叠标点，
         念出来是「米，西区」—— 连着的一律并成一个停顿。 */
      .replace(/[，、]{2,}/g, "，")
      .replace(/，([。！？；])/g, "$1")
      .replace(/^[，、。；\s]+/, "")
      .replace(/[，、；\s]+$/, "")
      .trim());
  }

  /* 按句切成 ≤max 字的小段，一句一段地念。
     为什么不整段丢进去：Chrome 对超长 utterance 会中途静音（已知问题），
     而且整段一开口就停不下来 —— 切成段以后，用户点一下就能停在句号处。 */
  function chunkText(text, max) {
    const parts = text.split(/([。！？；])/);
    const out = [];
    let buf = "";
    for (let i = 0; i < parts.length; i += 2) {
      const sentence = (parts[i] || "") + (parts[i + 1] || "");
      if (!sentence) continue;
      if ((buf + sentence).length <= max) {
        buf += sentence;
      } else {
        if (buf) out.push(buf);
        buf = sentence;
      }
    }
    if (buf) out.push(buf);
    return out;
  }

  let speakToken = 0;
  /* 语音对话本该是来回：这句是用嘴问的，答完就接着听，不用每句都点话筒。
     只有「上一轮是识别收尾发起的」才续 —— 打字、点胶囊、点「再念一遍」都不续，
     那些场景麦克风自己亮起来是打扰。
     状态记本机（键 yAutoListen），和「我的 → 连续对话」是同一个键。 */
  const AUTO_KEY = "yAutoListen";
  let autoListen = (function () {
    try { return localStorage.getItem(AUTO_KEY) !== "0"; } catch (e) { return true; }
  })();
  function setAuto(v) {
    autoListen = !!v;
    try { localStorage.setItem(AUTO_KEY, autoListen ? "1" : "0"); } catch (e) { /* 隐私模式：本次仍生效 */ }
  }
  /* 这一轮是识别收尾发起的（见 rec.onend）；ask 一开始就取走，别让它漏到下一轮 */
  let pendingVoiceAsk = false;

  /* 朗读走两条路：先问后端要 wav（音色固定，不受用户机器装没装语音包影响），
     拿不到就回落 speechSynthesis。
     降级不是一次性的：沙箱刚唤醒时第一个请求常常要等模型加载，超时一次
     就整页改用拼接音，等于让用户整个会话都在听「慧慧」。连错两次才认输，
     一分钟后再放一次试探。 */
  let serverVoice = true;
  let serverVoiceFails = 0;
  let serverVoiceRetryAt = 0;
  const SERVER_VOICE_COOL = 60000;
  let audioEl = null;
  let audioCtl = null;          // 正在取音频的 AbortController

  /* 回到「试后端」状态。冷却期内不动，避免每条回答都先白等一次超时。 */
  function maybeRetryServerVoice() {
    if (serverVoice || !serverVoiceRetryAt) return;
    if (Date.now() < serverVoiceRetryAt) return;
    serverVoice = true;
    serverVoiceFails = 0;
    serverVoiceRetryAt = 0;
  }

  function noteServerVoiceFail() {
    serverVoiceFails += 1;
    if (serverVoiceFails >= 2) {
      serverVoice = false;
      serverVoiceRetryAt = Date.now() + SERVER_VOICE_COOL;
    }
  }

  function releaseAudio() {
    if (audioCtl) {
      try { audioCtl.abort(); } catch (e) { /* 已经结束了 */ }
      audioCtl = null;
    }
    if (audioEl) {
      const a = audioEl;
      audioEl = null;
      try { a.pause(); } catch (e) { /* 还没开始播 */ }
      if (a.src) URL.revokeObjectURL(a.src);
    }
  }

  function ttsHeaders() {
    const h = { "Content-Type": "application/json" };
    const t = (typeof getToken === "function") ? getToken() : "";
    if (t) { h["X-Campus-Token"] = t; h["Authorization"] = "Bearer " + t; }
    return h;
  }

  /* 一句话一个请求：长回答按句切开，前端边播边取下一句，不用等整段合成完。 */
  async function fetchSpeak(piece) {
    const base = await resolveApiBase();
    const ctl = new AbortController();
    audioCtl = ctl;
    /* 合成本身 0.05 秒，等的是「后端在不在」：沙箱被回收后叫醒要几秒，
       这段时间里模型也正在加载。给 5 秒，比 4 秒多留一次冷启动的余地 ——
       但再久就没意义了，人站在路上不会对着手机等六秒。 */
    const timer = setTimeout(function () { try { ctl.abort(); } catch (e) { /* 已结束 */ } }, 5000);
    try {
      const res = await fetch(base + "/tts/speak", {
        method: "POST",
        headers: ttsHeaders(),
        body: JSON.stringify({
          text: piece,
          slow: voiceRate > 0 && voiceRate < 1,
        }),
        signal: ctl.signal,
      });
      if (!res.ok) throw new Error("tts " + res.status);
      const blob = await res.blob();
      if (!blob.size) throw new Error("tts empty");
      return URL.createObjectURL(blob);
    } finally {
      clearTimeout(timer);
      if (audioCtl === ctl) audioCtl = null;
    }
  }

  function finishSpeak(token, chain) {
    if (token !== speakToken) return;
    setState("is-speaking", false);
    if (tip) tip.classList.remove("is-stop");
    hideTip();
    /* 等 350ms 再开麦：朗读尾巴还没落干净就开，会把自己的最后半句
       当成用户说的话收进去。中途被打断（stopSpeak）不会走到这里，
       所以「点一下停」不会又把麦克风打开。
       四个前提缺一不可：人还开着面板（没收起、没最小化）、页面在前台、
       这台浏览器识别本身可用 —— 否则就是对着一个看不见的麦克风录环境音。 */
    if (!chain || !autoListen || panel.hidden) return;
    if (panel.classList.contains("is-min")) return;
    if (document.visibilityState !== "visible") return;
    if (!canSTT || (mic && mic.dataset.off === "1")) return;
    setTimeout(function () {
      if (listening || busy) return;
      if (panel.hidden || document.visibilityState !== "visible") return;
      if (panel.classList.contains("is-speaking")) return;
      startListen({ chained: true });
    }, 350);
  }

  /* 后端一次只收 300 字，而 chunkText 不切句子内部 ——
     一句就写超长的（模型偶尔一条四十多字不带句号），这里再按逗号收一刀。 */
  function splitLong(piece) {
    const out = [];
    let rest = piece;
    while (rest.length > 280) {
      let cut = -1;
      for (let k = 279; k > 60; k--) {
        if ("，、,；;：: ".indexOf(rest.charAt(k)) >= 0) { cut = k + 1; break; }
      }
      if (cut < 0) cut = 280;
      out.push(rest.slice(0, cut));
      rest = rest.slice(cut);
    }
    if (rest) out.push(rest);
    return out;
  }

  /* 第一片只放一句话，剩下的再按 200 字合并。
     合成时间跟字数走：200 字要 0.6 秒，第一句 20 字只要 50 毫秒。
     人最没耐心的位置是「刚说完、等它开口」那段，所以宁可多切一刀，
     让第一个字尽早出来 —— 后面的句子在第一句播放的空档里慢慢合成。 */
  function planPieces(text) {
    const m = text.match(/^[\s\S]*?[。！？；]/);
    if (!m) return splitLong(text);
    const out = splitLong(m[0]);
    const rest = text.slice(m[0].length);
    if (rest) {
      chunkText(rest, 200).forEach(function (p) {
        splitLong(p).forEach(function (x) { out.push(x); });
      });
    }
    return out;
  }

  function speakServer(text, token, chain) {
    const pieces = planPieces(text);
    let i = 0;
    /* 正在播（或正要播）的那一片的下标。半路降级要**从这里**接着念，
       不是回到开头 —— 前半段人已经听过了。 */
    let playIdx = 0;
    /* 同一次朗读只降级一次（play() 被拒与 onerror 会先后报到） */
    let fellBack = false;
    /* 预取：音频拿回来的同时就把 <audio> 建好、src 设上、preload 打开。
       等上一句播完再 new Audio() 的话，建元素 + 解码要几十毫秒，
       句与句之间会有一个能听出来的空档。拒绝要就地吃掉：否则浏览器把它记成
       「未处理的 Promise 拒绝」，控制台上看着像页面崩了一次，而这其实是正常打断。 */
    function prefetch(piece) {
      const pr = fetchSpeak(piece).then(function (url) {
        const a = new Audio();
        a.preload = "auto";
        // 变速不变调：语速只影响节奏，避免人声变成快进磁带
        if ("preservesPitch" in a) a.preservesPitch = true;
        a.playbackRate = voiceRate > 1 ? voiceRate : 1;   // 「慢」由服务端做
        a.volume = voiceVol;
        a.src = url;
        return { a: a, url: url };
      });
      pr.catch(function () {});
      return pr;
    }
    let pending = pieces.length ? prefetch(pieces[0]) : null;

    function drop(url) {
      if (url) URL.revokeObjectURL(url);
    }

    function fallback() {
      if (token !== speakToken) return;
      /* play() 被拒和 onerror 可能先后都报到，同一个失败只降级一次 ——
         否则同一条回答会用本机音色念两遍。 */
      if (fellBack) return;
      fellBack = true;
      /* 这一句先用本机音色念出来，别让人干等；后端还试不试由失败次数决定 */
      noteServerVoiceFail();
      releaseAudio();
      /* 预取到一半的下一片一起作废：降级之后不会再走 next()，
         它拿到的那块 blob 既没人播、也没人回收。 */
      if (pending) pending.then(function (o) { drop(o.url); }).catch(function () {});
      pending = null;
      const rest = pieces.slice(playIdx).join("");
      if (!rest) { finishSpeak(token, chain); return; }
      speakLocal(rest, token, chain);
    }

    function next() {
      if (token !== speakToken) {
        // 已经换了新的朗读：把预取到一半的那句作废，别占着 blob
        if (pending) pending.then(function (o) { drop(o.url); }).catch(function () {});
        return;
      }
      if (!pending) { finishSpeak(token, chain); return; }
      const cur = pending;
      playIdx = i;
      i += 1;
      pending = (i < pieces.length) ? prefetch(pieces[i]) : null;
      cur.then(function (o) {
        if (token !== speakToken) { drop(o.url); return; }
        const a = o.a;
        audioEl = a;
        a.onended = function () {
          drop(o.url);
          if (audioEl === a) audioEl = null;
          next();
        };
        a.onerror = function () {
          drop(o.url);
          if (audioEl === a) audioEl = null;
          fallback();
        };
        a.play().catch(fallback);
      }).catch(fallback);
    }
    next();
  }

  function speakLocal(text, token, chain) {
    const queue = chunkText(text, 72);
    function next() {
      if (token !== speakToken) return;      // 被新的朗读或「停止」顶掉了
      const piece = queue.shift();
      if (!piece) { finishSpeak(token, chain); return; }
      if (!canTTS) { finishSpeak(token, chain); return; }

      const u = new SpeechSynthesisUtterance(piece);
      const v = pickZhVoice();
      /* 音高只给自然音抬一点：拼接音做音高位移会有金属感，清晰度反而下降 */
      u.pitch = isNaturalVoice(v) ? 1.04 : 1;
      u.rate = speechRate(v);
      u.volume = voiceVol;
      u.lang = v ? (v.lang || "zh-CN") : "zh-CN";
      if (v) u.voice = v;
      u.onend = next;
      u.onerror = function () { finishSpeak(token, chain); };
      try { speechSynthesis.speak(u); } catch (e) { finishSpeak(token, chain); }
    }
    next();
  }

  function speak(raw, opt) {
    const chain = !!(opt && opt.chain);
    /* 「接着听」和「出不出声」是两件事。用户说过「别念了」之后 voiceOn 是关的，
       但对话还得能一句接一句地问下去 —— 在这里直接 return 的话，麦克风就再也
       不自己亮了，人对着屏幕等半天，以为语音坏了。所以先给这一轮收尾，
       静音只影响有没有声音。 */
    const text = speakable(raw);
    let silent = !voiceOn;
    if (muteNext) silent = true;    // 「别念了」那条命令的回复，只上屏
    muteNext = false;               // 只静这一条，下一句照常念
    maybeRetryServerVoice();        // 冷却期过了就再试一次后端音色
    stopSpeak();
    const token = ++speakToken;
    if (silent || (!serverVoice && !canTTS) || !text) {
      finishSpeak(token, chain);
      return;
    }

    setState("is-speaking", true);
    showTip("在说…（点一下停）");
    keepBottom();          // 状态条占掉一行，最后的候选别被挤出去
    if (tip) tip.classList.add("is-stop");

    if (serverVoice) speakServer(text, token, chain);
    else speakLocal(text, token, chain);
  }

  function stopSpeak() {
    speakToken++;            // 让还在排队的句子一起作废
    releaseAudio();
    if (canTTS) { try { speechSynthesis.cancel(); } catch (e) { /* 没在说就什么都不做 */ } }
    setState("is-speaking", false);
    if (tip) tip.classList.remove("is-stop");
  }

  /* 「再念一遍」：食堂门口、路上风大的时候第一遍本来就没听清。
     只给最后一条回答挂按钮 —— 每条都挂会把气泡挤成一列图标，而且真正
     想重听的永远是刚过去那句。按钮不打断正文，宽度也只占 24px。 */
  let replayBtn = null;

  function clearReplay() {
    if (replayBtn) { replayBtn.remove(); replayBtn = null; }
  }

  function addReplay(msg, text) {
    if (!voiceOn || !text) return;
    if (!serverVoice && !canTTS) return;      // 念不出来就别挂按钮
    clearReplay();
    const b = document.createElement("button");
    b.type = "button";
    b.className = "y-replay";
    b.title = "再念一遍";
    b.setAttribute("aria-label", "再念一遍这条回答");
    b.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" aria-hidden="true">'
      + '<path d="M4 8.5v5h5" stroke="currentColor" stroke-width="1.8"'
      + ' stroke-linecap="round" stroke-linejoin="round"/>'
      + '<path d="M5.5 13.2A7 7 0 1 1 7.2 17" stroke="currentColor" stroke-width="1.8"'
      + ' stroke-linecap="round"/></svg>';
    b.addEventListener("click", function (e) {
      e.stopPropagation();
      speak(text);
    });
    msg.appendChild(b);
    replayBtn = b;
  }

  /* 连着听的时候只提示第一次：同一句「直接说」每轮都弹，等于每轮都在教同一件事。
     后面只留「在听…」，让人知道话筒还开着就够了。 */
  let chainTipShown = false;

  function startListen(opt) {
    if (!canSTT || listening) return;
    /* 正在答上一条时按话筒：不能静默吞掉 —— 人以为自己按成功了，对着话筒
       说完一句，界面一点反应都没有，会以为是麦克风坏了。 */
    if (busy) {
      showTip("等我说完这句，再听你说。");
      setTimeout(hideTip, 1800);
      return;
    }
    stopSpeak();

    rec = new SR();
    rec.lang = "zh-CN";
    rec.interimResults = true;
    /* continuous：允许人停一下再接着说。设成 false 时，停顿约一秒浏览器就
       判「说完了」——「从图书馆……到东区餐厅怎么走」常被切成两半，只发前半句。
       代价是它不再自己收尾，所以下面用「静了两秒就收」补上。 */
    rec.continuous = true;
    rec.maxAlternatives = 1;

    let finalText = "";
    /* 引擎有时只把最后一截留在「临时结果」里就不再定稿：说得短、说完立刻点停、
       或者环境吵它判不准。临时结果同样是用户说过的话 —— 只让它在状态条上
       晃一下就丢掉，用户对着话筒说完，界面会回一句「没听清」。
    */
    let interimText = "";
    /* 定稿与临时结果可能是同一句的两种状态：拼接前先去掉重叠，
       否则「从图书馆」+「从图书馆到东区餐厅」会把前半句念两遍。 */
    const heard = function () {
      const a = finalText, b = interimText;
      if (!a) return b.trim();
      if (!b) return a.trim();
      if (a.indexOf(b) === 0 || a.endsWith(b)) return a.trim();
      if (b.indexOf(a) === 0) return b.trim();
      return (a + b).trim();
    };

    /* 有识别结果、且静下来 → 主动收尾，让 onend 把这句话发出去。
       停多久分两档：已经拿到定稿说明这一句说完了，1.2 秒就够；
       只有临时结果时引擎还没拿准，多给一点，别把人换气的停顿当成句号 ——
       「从图书馆……到东区餐厅」被切成两半，前半句会当成一个问题发出去。 */
    function armSettle() {
      clearTimeout(settleTimer);
      const wait = finalText ? 1200 : 2000;
      settleTimer = setTimeout(function () {
        if (!listening) return;
        if (heard()) stopListen();
      }, wait);
    }

    rec.onresult = function (ev) {
      let interim = "";
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const r = ev.results[i];
        const t = r[0] && r[0].transcript ? r[0].transcript : "";
        if (r.isFinal) finalText += t; else interim += t;
      }
      interimText = interim;
      showTip("在听… " + heard(), true);   // 中间态不播报，见 showTip
      armSettle();
    };

    rec.onerror = function (ev) {
      const code = (ev && ev.error) || "";
      clearTimeout(listenTimer);
      clearTimeout(settleTimer);
      listening = false;
      setState("is-listening", false);
      setMicOn(false);
      if (code === "not-allowed" || code === "service-not-allowed") {
        showTip("麦克风被拒绝了。地址栏左边可以重新允许，也可以直接打字。");
      } else if (code === "network") {
        /* Chrome 的识别要连 Google，国内基本到不了。这不是用户的错，
           说清楚 + 不再让用户反复试，直接把话筒收起来。 */
        showTip("这个浏览器的语音识别连不上服务，打字问一样的结果。");
        disableMic();
      } else if (code === "no-speech") {
        showTip("没听到声音，再" + (MODE === "hold" ? "按住" : "点一下") + "话筒说一次。");
      } else if (code !== "aborted") {
        showTip("语音出了点问题（" + code + "），先用打字吧。");
      }
      setTimeout(hideTip, 4200);
    };

    rec.onend = function () {
      const wasListening = listening;
      clearTimeout(listenTimer);
      clearTimeout(settleTimer);
      listening = false;
      setState("is-listening", false);
      setMicOn(false);
      const q = heard();
      /* wasListening 同时管两件事：正常收尾要发出去，用户关面板中止的不能发 */
      if (q && wasListening) {
        hideTip();
        pendingVoiceAsk = true;      // 这句是用嘴问的 —— 答完接着听（见 finishSpeak）
        ask(q);
      } else if (wasListening && !timedOut) {
        /* 说完了但一个字都没识别出来（声音太小 / 环境太吵）。
           按当前方式是「按住」还是「点一下」，把动作说对 —— 否则用户会去按一个
           根本不需要按的按钮。 */
        showTip(MODE === "hold"
          ? "没听清，按住话筒再说一次；也可以直接把问题打出来。"
          : "没听清，再点一下话筒说一次；也可以直接把问题打出来。");
        setTimeout(hideTip, 3600);
      }
      timedOut = false;
    };

    try {
      rec.start();
    } catch (e) {
      return;                                  // 上一轮还没结束时会抛，忽略即可
    }
    listening = true;
    setState("is-listening", true);
    setMicOn(true);
    if (opt && opt.chained && !chainTipShown) {
      chainTipShown = true;
      showTip("在听…直接说，不用点话筒");
    } else {
      showTip("在听…");
    }

    /* 兜底：一直没声音（麦克风没插、系统静音、或者识别服务连不上又不报错）
       就自己收，不要让界面永远停在「在听」。12 秒够说完一句话了。
       这里**不能猜一个答案**：没听到就是没听到，随便接一句比不答更糟。
*/
    timedOut = false;
    clearTimeout(listenTimer);
    listenTimer = setTimeout(function () {
      if (!listening) return;
      /* 已经听到内容了（continuous 下可能说了很久）：直接收尾去回答，
         不能报「没听到声音」—— 那是在否认用户刚说的话。临时结果也算听到。 */
      if (heard()) { stopListen(); return; }
      timedOut = true;
      showTip("没听到声音，这次就不答了。再" + (MODE === "hold" ? "按住" : "点一下")
        + "话筒，或者直接把问题打出来。");
      stopListen();
      setTimeout(hideTip, 5200);
    }, 12000);
  }

  function stopListen() {
    if (!listening || !rec) return;
    clearTimeout(listenTimer);
    clearTimeout(settleTimer);
    try { rec.stop(); } catch (e) { /* 已经停了 */ }
  }

  /* 关掉面板 = 这句不要了。中止前先把 listening 落成 false：
     onend 靠它判断「用户还在不在听」，否则半句识别结果会在面板关掉之后
     照样被发出去，答案还会出声念一遍。
*/
  function abortListen() {
    clearTimeout(listenTimer);
    clearTimeout(settleTimer);
    listening = false;
    setState("is-listening", false);
    setMicOn(false);
    if (!rec) return;
    try { rec.abort(); } catch (e) { /* 已经停了 */ }
  }

  /* 识别不可用：收起话筒并说明一次，不再反复打扰 */
  function disableMic() {
    if (!mic) return;
    mic.hidden = true;
    mic.dataset.off = "1";
  }

  /* ---------------- 语音输入擦洗 ----------------
     语音识别输出的是没有标点的口语：「嗯那个明天有啥课啊」。下面这些规则表
     写的却是「明天有什么课」—— 两个语气词加一个「啥」，整句就对不上，
     最后落「没听明白」。这里只擦不改变意思的部分：句首口气词、句尾语气词、
     口语词换书面词、少量高频同音错字。只用于匹配，气泡里显示的仍是原话。 */
  const V_HEAD = /^(?:(?:嗯|呃|额|啊|哦|噢|哎|唉|欸|诶|喂)+|那个|这个(?!页|月|星期|礼拜|学期|时候|点)|然后|就是|我说|我想问一下|我想问|想问一下|想问|请问一下|请问|麻烦你|麻烦了|麻烦|帮我一下|帮我|给我|你帮我|你能不能)+/;
  /* 「啦」不能当语气词抹掉：「到啦 / 走啦 / 吃啦」抹成「到 / 走 / 吃」，
     意思就变了 —— 「到啦」本来是报个到，洗完只剩一个「到」，
     会被当成「到某处」的路线请求。 */
  const V_TAIL = /(?:啊|呀|吧|呢|呗|嘛|哦|噢|哈|嘿|唉|欸|诶|咯|哒|滴|喔|哟|喽|谢谢|多谢|感谢|来着)+$/;
  /* 顺序即优先级：长的口语词先换，否则「咋样」会被「咋」拆成「怎么」+「样」。 */
  const V_WORDS = [
    [/咋样/g, "怎么样"], [/咋整|咋办|咋弄/g, "怎么办"], [/咋/g, "怎么"],
    [/啥时候/g, "什么时候"], [/干啥|弄啥|做啥|干吗/g, "干什么"],
    [/啥/g, "什么"], [/怎么弄/g, "怎么办"],
    [/咧/g, "了"], [/俺/g, "我"], [/甭/g, "不用"],
    /* 地名同音字不在这里列 —— 那一份在 ASR_FIX（地图解析用的同一张表），
       下面统一调 fixAsr，避免两份词表长期并存后出现遗漏。 */
    [/几节[可棵颗]/g, "几节课"], [/课标/g, "课表"],
    /* 「第二节」被听成「第二结 / 第二界」：节次问法的高频错字。
       只改带数字的「第N结/界」，不动「结果」「世界」这类日常词。 */
    [/第([一二三四五六七八九十两\d]{1,2})[结届界]/g, "第$1节"],
    [/[检拣]到/g, "捡到"], [/招邻/g, "招领"], [/一卡同/g, "一卡通"]
  ];
  function voiceTidy(s) {
    /* 地名同音字复用 ASR_FIX：「图使馆怎么走」在首页也要能纠正，
       不能只有地图页那条解析路径认得。 */
    let t = fixAsr(String(s || "").replace(/\s+/g, ""));
    if (!t) return "";
    /* 识别结果偶尔自带标点（「从图书馆，到东区餐厅？」）。句中那个逗号
       会让路线解析切错起点，规则表也没一条带标点 —— 统一去掉再匹配。 */
    t = t.replace(/[，。、；：？！,.;:?!]+/g, "");
    /* 句中连接词：一口气说的时候「那个就是」会夹在中间，
       句首那层只剥得到开头的。这两个词删掉不改意思。 */
    t = t.replace(/就是|然后/g, "");
    t = t.replace(V_HEAD, "");
    for (let i = 0; i < V_WORDS.length; i++) t = t.replace(V_WORDS[i][0], V_WORDS[i][1]);
    t = t.replace(V_TAIL, "");
    return t || String(s || "").trim();
  }

  /* ======================= 三、语气（让它像个人在说话） ======================= */

  /* 地图页的对话很短，重复问「去图书馆」的概率很高。
     同一句话反复用同一个开头，两轮就露馅了 —— 所以关键回应准备几个说法轮着来。
     轮换是**按顺序**的，不用随机：随机在测试里不可复现，也容易连着抽同一个。
*/
  let pickAt = 0;
  function pick(list) {
    if (!list || !list.length) return "";
    const s = list[pickAt % list.length];
    pickAt += 1;
    return s;
  }

  function hourNow() { return new Date().getHours(); }

  /* 时段只影响寒暄和「天黑了」这类关心，不参与任何判断 */
  function dayPart() {
    const h = hourNow();
    if (h < 5) return "night";
    if (h < 9) return "morning";
    if (h < 12) return "forenoon";
    if (h < 14) return "noon";
    if (h < 18) return "afternoon";
    if (h < 23) return "evening";
    return "night";
  }
  const GREET = {
    morning: "早啊",
    forenoon: "上午好",
    noon: "中午好",
    afternoon: "下午好",
    evening: "晚上好",
    night: "这么晚还没睡"
  };

  /* 路线的「一句人话」：先给结论，再给数字，最后一句关心。
     只挑一句 —— 三句关心叠在一起就成了客服话术。 */
  function routeTail(meters, mins) {
    /* 距离没解析出来时什么都不要提：meters 是 0 会命中「就在旁边」
       等于凭空说了一句「很近」。
*/
    if (!meters || !mins) return "";
    /* 只看天气字段，不看整张卡：卡里的出行建议本来就会写「带伞防雨」，
       拿整段匹配会把大晴天也说成下雨。
*/
    const w = weatherInfo();
    if (w && /雨|雪|雷|冰雹/.test(w.weather || "")) return "外面有雨，伞带上。";
    /* 当前天气是「阴」，但出行建议里写了「午后阵雨」——这种也要提醒，
       否则卡片上说实际写了有雨，嘴上却一句不提。 */
    if (w && /阵雨|雷雨|有雨|小雨|中雨/.test(w.tip || "")) return "预报说可能有雨，伞带上。";
    const h = hourNow();
    if (h >= 20 || h < 6) return "这会儿天黑了，走慢一点，注意脚下。";
    if (meters >= 900) return "路不算近，留点时间。";
    if (meters <= 220 || mins <= 2) return "就在旁边，拐个弯就到。";
    return "";
  }

  /* ---------- 候选：记下来给「第二个」用，也渲染成能点的胶囊 ----------
     say 是「点了之后真正要问的那句话」：起点候选必须说成「从 A 到 B」，
     只传点位名会变成「去 A」，方向就反了。 */
  let lastOpts = [];
  let lastOptTurn = -9;
  let pendingOptions = [];
  let optBox = null;

  function setOptions(opts) {
    lastOpts = opts || [];
    lastOptTurn = turn;
    pendingOptions = lastOpts.slice();
  }

  function cnNum(s) {
    const map = { "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
      "六": 6, "七": 7, "八": 8, "九": 9, "十": 10 };
    const t = String(s || "");
    if (/^\d+$/.test(t)) return Number(t);
    if (t === "十") return 10;
    if (t.length === 2 && t.charAt(0) === "十") return 10 + (map[t.charAt(1)] || 0);
    return map[t] || 0;
  }

  /* 「第二个 / 最后一家 / 就它了」：指代上一轮列出来的候选。
     只认两轮以内 —— 更早的清单已经从屏幕上滚走了，接它等于主观猜测。
*/
  function takeOrdinal(q) {
    if (!lastOpts.length || turn - lastOptTurn > 2) return null;
    const t = String(q || "").replace(/[\s。！!？?]/g, "");
    let idx = -1;
    if (/^(就)?(最后|末尾)(一)?(个|家|处|栋)?[吧呀啊]?$/.test(t)) {
      idx = lastOpts.length - 1;
    } else if (/^(就它了|就要它|就这个|这个吧|那个吧|就那个)$/.test(t)) {
      if (lastOpts.length === 1) idx = 0;
    } else {
      const m = t.match(/^(?:就|要|选|那就)?第([一二三四五六七八九十两\d]{1,2})(?:个|家|处|栋|座)?[吧呀啊]?$/);
      if (m) {
        const n = cnNum(m[1]);
        if (n >= 1 && n <= lastOpts.length) idx = n - 1;
      }
    }
    if (idx < 0) return null;
    const hit = lastOpts[idx];
    lastOpts = [];            // 用过就作废，免得下一句又指到同一个
    return hit;
  }

  function clearOptions() {
    if (!optBox) return;
    optBox.remove();
    optBox = null;
  }

  function pushOptions(opts) {
    if (!opts || !opts.length) return;
    clearOptions();
    const box = document.createElement("div");
    box.className = "y-quick";
    opts.slice(0, 6).forEach(function (o) {
      /* 带 href 的那颗是「换个页面继续」而不是「接着问」：
         非地图页上它把人送到地图页，并把原话一起带过去。 */
      const btn = document.createElement(o.href ? "a" : "button");
      btn.className = "y-q";
      btn.textContent = o.label;
      if (o.href) {
        btn.href = o.href;
        btn.addEventListener("click", clearOptions);
      } else {
        btn.type = "button";
        btn.addEventListener("click", function () {
          clearOptions();
          ask(o.say);
        });
      }
      box.appendChild(btn);
    });
    body.appendChild(box);
    optBox = box;
    body.scrollTop = body.scrollHeight;
  }

  /* ======================= 四、地图技能（本地解析，白名单操作） ======================= */

  /* 这一层解决「说一句话就能操作地图」，但**绝不让模型碰地图**：
     解析、校验、执行全在前端本地跑完，能执行的只有这几个入口 ——
       startNav() / clearRoute() / locateMe() / toggleType() / map.setZoomAndCenter()
       / 读写起点终点两个输入框。
     任何一步对不上就直说「没听懂 / 没这个点」，绝不替用户猜一个目的地。

     边界（用户明确要求「只能操作地图、只读地图页信息」）：
       不写任何用户数据、不调任何写接口、不改 localStorage、不碰课表与情绪。
*/

  /* 语音识别经常把地名写成同音字：「图书馆」→「图使馆」、「游泳馆」→「游泳管」、
     「餐厅」→「餐听」。这些字直接查表查不到，用户实际说了却回「没有这个地方」，
     像没听懂 —— 所以解析前先纠一遍。
     只纠**完整词**，不做单字替换：把所有的「管」换成「馆」会改坏正常句子。
*/
  const ASR_FIX = [
    [/图使馆|图书管|图书官|图术馆|土书馆/g, "图书馆"],
    [/游泳管|游泳官|游永馆|泳游馆/g, "游泳馆"],
    [/餐听|参厅|餐庭|餐仃/g, "餐厅"],
    [/宿社|素舍|塑舍|宿摄/g, "宿舍"],
    [/操厂|草场|操常/g, "操场"],
    [/食唐|食躺/g, "食堂"],
    [/教学搂|教学校/g, "教学楼"],
    [/执行楼|知兴楼|自行楼|知行搂/g, "知行楼"],
    [/尚德楼|商得楼|上德楼/g, "商德楼"],
    [/伯文楼|博文搂/g, "博文楼"],
    [/政德楼|正得楼/g, "正德楼"],
    [/在德楼|再德楼|载得楼/g, "载德楼"],
    [/润之楼|润知搂/g, "润知楼"],
    [/起智楼|启志楼|启智搂/g, "启智楼"],
    [/志远楼|致远搂/g, "致远楼"],
    [/雅松楼|雅诵楼/g, "雅颂楼"],
    [/平远楼|平原楼|平远搂/g, "平远楼"],
    /* 「创四小镇」不是常用词，识别最容易跑成「创世小镇」 */
    [/创四小镇|创世小镇|创四小阵|创寺小镇/g, "创四小镇"],
    [/学生公寓|学生公遇|学生公育/g, "学生公寓"],
    [/五七餐厅|午期餐厅/g, "五期餐厅"],
    [/六期餐厅|溜期餐厅/g, "六期餐厅"],
    [/七幺幺|七一一|柒幺幺/g, "7-ELEVEn"]
  ];

  /* 输入里常夹着看不见或不该参与判断的字符：
       · 零宽空格（复制粘贴、部分输入法）：`图\u200b书馆` 查不到，还会被当成「记错名字」
       · emoji：「😀😀😀 带我去 🏫 图书馆」会被切成起点「😀😀😀带我」这种假地名
     解析前先洗掉；气泡里显示的仍是需求原文。 */
  const NOISE_RE = /[\u200b-\u200f\u2060\ufeff\u00ad\ufe0e\ufe0f]|[\u{1F000}-\u{1FAFF}]|[\u{2600}-\u{27BF}]/gu;

  function cleanQuery(raw) {
    return String(raw || "").replace(NOISE_RE, "");
  }

  function fixAsr(s) {
    let t = String(s || "");
    for (let i = 0; i < ASR_FIX.length; i++) t = t.replace(ASR_FIX[i][0], ASR_FIX[i][1]);
    return t;
  }

  /* 口语 → 地图上**真实存在**的点位名。不硬造：这里出现的每个值，
     campus.js 的 CAMPUS_PLACES 里都要有对应项。 */
  const SPOT_ALIAS = {
    "便利店": "7-ELEVEn", "小卖部": "7-ELEVEn", "超市": "7-ELEVEn",
    "711": "7-ELEVEn", "7-11": "7-ELEVEn", "seven eleven": "7-ELEVEn",
    "田径场": "操场", "运动场": "操场", "大操场": "操场", "踢球": "操场",
    "自习室": "图书馆", "借书": "图书馆", "还书": "图书馆",
    "游泳": "游泳馆", "泳池": "游泳馆"
  };

  /* 泛称 → 点位类型。这类词对应多个点，**必须反问**，不能替用户挑一个。 */
  const TYPE_WORDS = {
    "食堂": "food", "餐厅": "food", "饭堂": "food", "吃的": "food",
    "吃饭": "food", "干饭": "food",
    "宿舍": "dorm", "寝室": "dorm", "公寓": "dorm",
    "教学楼": "teaching", "教室": "teaching", "上课的楼": "teaching",
    /* 停车场与院系在 PLACE_TYPES 里是 off（不进 POIS、不上图），
       所以这里不能收它们 —— 收了就会出现「说了显示、地图没反应」。 */
    "其他": "other", "场馆": "other"
  };

  /* 校内没有、一听就是校外的词。命中就别假装认识 —— 硬答一条路线比拒答糟得多。 */
  const OUTSIDE_WORDS = /火车站|动车站|高铁|机场|地铁|公交|汽车站|市区|大学城|万达|宝龙|东街口|三坊七巷|西湖|鼓楼|台江|仓山|晋安|长乐|闽侯|医院|银行|酒店|宾馆|影院|商场|广场|马尾区|站$/;

  /* 地名常见尾字：用来区分「像个地方」和「压根不是地名」（火星 / 大一） */
  const PLACE_HINT = /楼|馆|厅|场|舍|公寓|区|门|中心|学院|系|教室|餐厅|食堂|超市|驿站|停车场|操场/;

  function spots() {
    if (typeof POIS !== "undefined" && Array.isArray(POIS)) return POIS;
    /* 非地图页没有 nav.js，也就没有 POIS —— 但 campus.js 一直在。
       只认 POIS 时，首页问「今天吃什么」会拿到空列表，一路掉到「没听懂」。
       这里按同一套过滤口径从 CAMPUS_PLACES 推一份，与地图页看到的点位一致。 */
    if (typeof CAMPUS_PLACES !== "undefined" && Array.isArray(CAMPUS_PLACES)) {
      const types = (typeof PLACE_TYPES !== "undefined" && PLACE_TYPES) || {};
      return CAMPUS_PLACES.filter(function (p) {
        return !((types[p.type] || {}).off);
      });
    }
    return [];
  }

  /* findPlace 查的是 CAMPUS_PLACES（44 个），地图上画的却只有 POIS（24 个）：
     停车场、院系这类在 PLACE_TYPES 里标了 off，不在图上。
     直接信 findPlace 就会出现「说认识北门停车场、却画不出标记」——
     所以认出来的点必须再核一次「图上有没有」。
*/
  function onMap(name) {
    return spots().some(p => p.name === name);
  }

  /* 解析一个地点词。优先回 none / many，也不要「大概是这个吧」。 */
  function resolveSpot(raw) {
    const q = String(raw || "").trim().replace(/[，。？！?,.!~～\s]+$/, "");
    if (!q) return { kind: "empty" };

    // ① campus.js 的 findPlace：连「知行楼B203」「图书馆 2 楼」这种尾缀都认
    if (typeof findPlace === "function") {
      const p = findPlace(q);
      if (p) return onMap(p.name)
        ? { kind: "one", spot: p }
        : { kind: "offmap", name: p.name };
    }
    // ② 别名
    const alias = SPOT_ALIAS[q] || SPOT_ALIAS[q.toLowerCase()];
    if (alias && typeof findPlace === "function") {
      const a = findPlace(alias);
      if (a) return onMap(a.name)
        ? { kind: "one", spot: a }
        : { kind: "offmap", name: a.name };
    }
    // ③ 泛称：给同类清单让用户挑
    const tk = TYPE_WORDS[q];
    if (tk) {
      const list = spots().filter(p => p.type === tk);
      if (list.length === 1) return { kind: "one", spot: list[0] };
      if (list.length > 1) return { kind: "many", list: list, word: q };
    }
    // ④ 包含匹配兜底（「东区餐」→「东区餐厅」）
    const cands = spots().filter(p => p.name.includes(q) || q.includes(p.name));
    if (cands.length === 1) return { kind: "one", spot: cands[0] };
    if (cands.length > 1) return { kind: "many", list: cands, word: q };
    return { kind: "none" };
  }

  function spotNames(list) {
    return list.slice(0, 5).map(p => p.name).join("、")
      + (list.length > 5 ? " 等 " + list.length + " 个" : "");
  }

  /* 认不出来时给两个「长得像」的候选。
     为什么值得做：校内点位里有「东区宿舍 / 东区餐厅 / 东区停车场」这种同前缀的，
     输入「东区7号楼」时，直接甩一句「没有这个点」等于把活推回给用户。 */
  function suggestSpots(word) {
    const q = String(word || "").replace(/[号栋座期楼]/g, "");
    if (q.length < 2) return [];
    const chars = Array.from(new Set(q));
    return spots().map(function (p) {
      const common = chars.filter(ch => p.name.includes(ch)).length;
      const head = p.name.slice(0, 2) === q.slice(0, 2) ? 1 : 0;
      return { name: p.name, common: common, score: common / q.length + head * 0.2 };
    })
      .filter(x => x.common >= 2 && x.score >= 0.6)
      .sort((a, b) => b.score - a.score)
      .slice(0, 2)
      .map(x => x.name);
  }

  function poiCounts() {
    const c = {};
    spots().forEach(function (p) { c[p.type] = (c[p.type] || 0) + 1; });
    return c;
  }

  /* 认不出来时说的话。三种情况分开：
       ① 校外 —— 说清「算不了」+ 给一个校内能到的地方
       ② 校内但可能记错 —— 给两个候选让用户挑
       ③ 完全不着边 —— 报一下系统认识多少点，别装作有
*/

  /* 图上根本没收录、却一定会被问到的几类设施。
     不能答「地图上没有这个地方」—— 人听着像「学校里没有厕所」。
       更不能顺便编一个：厕所和快递点会搬，编错了比不答糟得多。
*/
  function notMappedAnswer(word) {
    const w = String(word || "");
    if (/厕所|洗手间|卫生间|茅房/.test(w)) {
      return "图上没收录厕所点位，我说不准最近的是哪一间 —— 问一下楼里的保安，"
        + "或者看楼层指引更靠谱。要去哪栋楼，我可以带你。";
    }
    if (/快递|菜鸟驿站|取件|快递柜/.test(w)) {
      return "快递点会搬，图上没有画，这个我不敢乱指。取快递问一下同学；"
        + "要去哪栋楼，我可以带你。";
    }
    if (/医务室|校医|诊所|药店/.test(w)) {
      /* 问「几点开 / 电话多少」不是问位置 —— 手册里有《校园服务电话与校医院》，
         在这里拦住会答成「图里没有」，等于把手里的资料藏起来。
         只讲图，不讲手册：手册那份该由手册速查自己答。 */
      if (/几点|时间|电话|值班|急诊|开(着|门)?|关门/.test(curQ || "")) return null;
      return "图上没有医务室点位，这个我不猜。真不舒服就直接打 120，"
        + "或者找辅导员。";
    }
    if (/打印|复印|文印/.test(w)) {
      /* 「成绩单怎么打印」问的是手续，不是找店。带文件名又没有「店 / 哪家」
         的，交给手册或转介 —— 答「图上没有打印店」等于把问题听错了。 */
      if (/成绩单|证明|论文|简历|材料|文件|表格|作业/.test(curQ || "")
        && !/打印店|复印店|哪家|哪个店/.test(curQ || "")) return null;
      return "图上没有打印店点位，这个我说不准。";
    }
    /* 校门：图上只有「北门停车场」，没有单独的门点位。
       直接说「地图上没有北门」听着像学校没这个门。 */
    if (/^(?:大|后|北|南|东|西|正|校)?门口?$/.test(w)) {
      return "校门本身没画在图上（图上放的是校内点位）。"
        + "要出校门得看校外的地图；校内去哪儿我都能带。";
    }
    return null;
  }
  /* 「驿站」也以「站」结尾，但它在校内 —— /站$/ 必须先放过这一类 */
  function isOutsidePlace(w) {
    if (/驿站$/.test(w)) return false;
    if (/^(我的?家|家)$/.test(w)) return true;   // 「从家到学校」不是校内点位
    return OUTSIDE_WORDS.test(w);
  }

  /* 认出来了，但图上没画这个点（停车场 / 院系这类被 off 掉的） */
  function offMapAnswer(name) {
    return "「" + name + "」没在导航图上 —— 图上只放常用的点位：教学楼、宿舍、"
      + "食堂、图书馆、游泳馆、操场这些。换个点试试？";
  }

  function unknownPlaceAnswer(word) {
    const w = String(word || "").trim();
    if (!w) return "你想去哪儿？说个校内的点位名就行。";

    /* 厕所 / 快递这类「图上没有但学校里肯定有」的，单独一套话术 */
    const special = notMappedAnswer(w);
    if (special) return special;

    if (isOutsidePlace(w)) {
      return "「" + w + "」在校外，我这张图只画了校内的路，校外的路线算不出来 —— "
        + "出校门得靠地图软件。校内去哪儿我都能带，说个点位名就行。";
    }

    const near = suggestSpots(w);
    const c = poiCounts();
    const scale = "我只认校内的点：" + (c.teaching || 0) + " 栋教学楼、"
      + (c.dorm || 0) + " 处宿舍、" + (c.food || 0) + " 个餐厅，"
      + "加上图书馆、游泳馆、操场这些。";

    if (near.length === 2) {
      setOptions(near.map(function (n) { return { label: n, say: "去" + n }; }));
      return "地图上没有「" + w + "」这个地方。你是想去「" + near[0] + "」还是「"
        + near[1] + "」？";
    }
    if (near.length === 1) {
      setOptions([{ label: near[0], say: "去" + near[0] }]);
      return "地图上没有「" + w + "」。是想去「" + near[0] + "」吗？";
    }
    return "地图上没有「" + w + "」这个地方。" + scale;
  }

  function looksLikePlace(word) {
    return PLACE_HINT.test(String(word || ""));
  }

  /* 读地图页自己的错误提示：startNav 失败只 toast，不抛异常 */
  function navError() {
    const t = document.querySelector(".toast");
    return (t && t.classList.contains("toast-error") && t.classList.contains("show"))
      ? t.textContent.replace(/^\s+|\s+$/g, "")
      : "";
  }

  /* 「我的位置」不是一个点位，是起点留空时 startNav 自己写回框里的值。
     这几种说法都当成「留空」。 */
  function isHere(word) {
    return /^(我的位置|当前位置|我|这里|这儿|这|我这儿|我现在这里)$/.test(String(word || "").trim());
  }

  /* 把地图移到某个点位。只改视野，不改任何数据 —— 也在「只读地图」的边界内。 */
  function focusSpot(spot) {
    if (!spot || typeof map === "undefined" || !map
      || typeof map.setZoomAndCenter !== "function") return false;
    try {
      map.setZoomAndCenter(18, [spot.lng, spot.lat]);
      return true;
    } catch (e) {
      return false;
    }
  }

  /* 放大 / 缩小 / 退回全图：只改视野，同样在「只读地图」的边界内。
     回读 getZoom 再算下一级 —— 手机上手捏过之后，内部状态和本项目记的不是一个数。
*/
  function zoomBy(dir) {
    if (typeof map === "undefined" || !map || typeof map.getZoom !== "function") {
      return "地图还没加载完，等它出来再说。";
    }
    const z0 = Number(map.getZoom()) || 16;
    const z = Math.max(3, Math.min(20, z0 + dir));
    if (z === z0) {
      return dir > 0 ? "已经放到最大了。" : "已经缩到最小了。";
    }
    try {
      if (typeof map.setZoom === "function") {
        map.setZoom(z);
      } else {
        const c = map.getCenter();
        map.setZoomAndCenter(z, [c.getLng(), c.getLat()]);
      }
    } catch (e) {
      return "地图这会儿没响应，稍等一下再试。";
    }
    /* 不说「放大到 18.5 级」—— 级别是给开发看的，人只关心图变没变 */
    return dir > 0 ? "放大了。还要再近就说「再放大」。" : "缩小了一点，视野更宽了。";
  }

  function zoomAll() {
    if (typeof map === "undefined" || !map || typeof map.setZoomAndCenter !== "function") {
      return "地图还没加载完，等它出来再说。";
    }
    const c = (typeof CAMPUS !== "undefined" && CAMPUS.center) || null;
    let center = c;
    if (!center && typeof map.getCenter === "function") {
      try { const g = map.getCenter(); center = [g.getLng(), g.getLat()]; } catch (e) { center = null; }
    }
    if (!center) return "地图还没加载完，等它出来再说。";
    try {
      map.setZoomAndCenter(15, center);
    } catch (e) {
      return "地图这会儿没响应，稍等一下再试。";
    }
    return "退回全图了，校内的点都在这一屏里。";
  }

  /* 真正画路线。返回一句话，不带情绪词也行 —— 但要有用。
     成败判定只看「路线摘要有没有画出来」，不看 toast（详见下面的注释）。 */
  async function doNavigate(fromName, toName, opts) {
    opts = opts || {};
    const oEl = document.getElementById("origin");
    const dEl = document.getElementById("dest");
    const stepsEl = document.getElementById("route-steps");
    if (!oEl || !dEl || !stepsEl || typeof startNav !== "function") {
      /* 不在地图页：压根没有起点/终点输入框，也不该让人等一个不会加载的地图 */
      return hasMap() ? "地图页还没加载完，等我一下再说一次。" : mapElsewhere();
    }

    /* 起点：显式给了就用；没给就沿用输入框里上一次的**具体点位**。
       沿用是有意的 —— 「从图书馆到东区餐厅」之后接一句「去游泳馆」，
       人想的就是接着从图书馆走。起点是「我的位置」时不沿用，重新定位。 */
    let from = String(fromName || "").trim();
    let inherited = "";
    /* opts.fromHere = 用户明说「从这 / 从我的位置」出发。
       这种情况绝不能再沿用上一轮的起点 —— 否则「从这到图书馆」会被解释成
       「从图书馆到图书馆」。
*/
    const _mf = typeof manualFixUsable === "function" ? manualFixUsable() : null;
    if (!from && !opts.fromHere && !_mf) {
      const cur = String(oEl.value || "").trim();
      /* 要去的正好就是上一轮的起点时不沿用：那会算出一条「图书馆 → 图书馆」，
         看着像程序错误。
*/
      if (cur && !isHere(cur) && cur !== toName) { from = cur; inherited = cur; }
    }

    /* 记下这次请求（不是「成功的那次」）：失败了也能一句「再试一次」重跑，
       不用重新报一遍起终点。 */
    lastNav = { from: from, to: toName };

    // 先把上一条提示收掉，否则会把上次的错误当成这次的结果
    const old = document.querySelector(".toast");
    if (old) old.classList.remove("show");

    const before = stepsEl.innerHTML;
    const beforeFrom = oEl.value;
    const beforeDest = dEl.value;
    stepsEl.innerHTML = "";          // 清空旧摘要，「这次到底画没画出来」才有确定答案

    oEl.value = from || "";
    dEl.value = toName;
    [oEl, dEl].forEach(function (el) {
      el.dispatchEvent(new Event("input", { bubbles: true }));
    });

    /* startNav 是 async，SDK 没加载完时它会 reject。不接住的话会一路冒到
       ask 的 catch，统一变成「刚才没处理过来」—— 那句话对用户毫无信息量。 */
    try {
      await startNav();
    } catch (e) {
      stepsEl.innerHTML = before;
      oEl.value = beforeFrom;
      dEl.value = beforeDest;
      return "地图这会儿没响应，可能是还没加载完。等两秒再说一次，或者刷新一下页面。";
    }
    /* 路线是异步画出来的，起点留空时 startNav 还要先定位 —— 验证在筛选/缩放
       之后固定等 240ms 经常不够，会把一条已经画好的路线说成「没走通」。
       改成轮询：摘要一出现立刻往下走，最多等 1.8 秒。
*/
    let meta = null;
    for (let i = 0; i < 18; i++) {
      await new Promise(function (r) { setTimeout(r, 100); });
      meta = stepsEl.querySelector(".route-meta");
      if (meta) break;
    }
    if (meta) {
      const text = meta.textContent.replace(/\s+/g, " ").trim();
      const m = text.match(/全程\s*(\d+)\s*米\s*·\s*约\s*(\d+)\s*分钟/);
      const meters = m ? Number(m[1]) : 0;
      const mins = m ? Number(m[2]) : 0;
      /* 起点是「我点的位置」时要说出来：说「从现在的位置」会让人以为是 GPS
         （点上一次之后它跟 GPS 是两回事，说清哪个起点才不会被骂"算错了"）。
         人在校外时卡片上会有一行 route-note：路线其实从最近的校门/点位起算，
         照说「从现在的位置」就是把估的起点说成脚下 —— 要按那行改口。 */
      const noteEl = stepsEl.querySelector(".route-note");
      const noteName = noteEl ? (noteEl.getAttribute("data-name") || "") : "";
      const od = inherited
        ? "接着从「" + inherited + "」出发，到「" + toName + "」"
        : from
          ? "从「" + from + "」到「" + toName + "」"
          : (_mf
            ? "从你点的位置" + (_mf.name ? "（" + _mf.name + "附近）" : "")
              + "到「" + toName + "」"
            : noteName
              ? "从「" + noteName + "」附近（起点是估的）到「" + toName + "」"
              : "从现在的位置到「" + toName + "」");
      const dist = m
        ? "，" + meters + " 米，走 " + mins + " 分钟"
        : "，" + text.replace(/[（(]校内路线[)）]/g, "").trim();
      noteRoute(meters, mins);
      return pick(["画好了", "路线画好了", "给你画好了"])
        + "：" + od + dist + "。" + routeTail(meters, mins);
    }

    /* 走到这里 = 没有画出路线摘要。
       成败只看摘要，不看 toast：startNav 末尾会进入实时行走，行走要定位；
         起点填了具体楼时路线已经算好，却会因没定位权限弹一条 error toast。
         按 toast 判会把一条画好的路线说成「没走通」。
       没画出来时，摘要、起点、终点**一起**还原：只还原摘要会出现
         「图上还是去餐厅的线，输入框却写着游泳馆」，一眼就能看出不对。
*/
    stepsEl.innerHTML = before;
    oEl.value = beforeFrom;
    dEl.value = beforeDest;

    const err = navError();
    const hintFrom = (toName === "图书馆") ? "游泳馆" : "图书馆";
    if (err) {
      if (/定位|位置|location/i.test(err)) {
        return "没拿到你的位置，所以这条路线起不来。"
          + "可以点起点下面的「改用图书馆出发」，或者直接说「从" + hintFrom
          + "到" + toName + "」。";
      }
      if (/未就绪|Key|密钥|刷新/.test(err)) {
        return "地图服务这会儿没起来 —— 刷新一下页面再叫我。";
      }
      if (/起点/.test(err)) {
        return "起点「" + from + "」我这儿没认出来，换个校内点位试试，"
          + "比如「从图书馆到" + toName + "」。";
      }
      if (/终点/.test(err)) {
        return "终点「" + toName + "」不在校园点位里。"
          + "可以说楼名（比如「博文楼」），或从右侧点位清单里选一个；"
          + "也可以说「从图书馆到东区餐厅」这样的整句。";
      }
      return "这条路线没算出来（地图服务没有返回）。"
        + "换一组起终点再试，或者刷新页面重新打开地图。";
    }

    /* 起点留空 = 用「我的位置」，这条路径必须要定位。没定位权限时
       startNav 不一定会弹 error toast（有时只是静默走不到），所以这里按
       「起点空 + 没画出来」兜底判成定位问题，不要让用户猜。
*/
    if (!from) {
      return "起点用的是「我的位置」，但这台设备没给我定位。"
        + "可以点起点下面的「改用图书馆出发」，或者直接说「从" + hintFrom
        + "到" + toName + "」。";
    }

    return "没算出到「" + toName + "」的路线，换个点位再试一次。";
  }

  /* 八方向。from 是参照点，to 是目标 —— 返回「目标在参照点的哪一边」。
     参数顺序写反会得到正好相反的方向（「东南」念成「西北」），所以调用处
       一律显式写成 bearingText([点位], 人)，念的是「你在点位的 X 边」。
*/
  function bearingText(from, to) {
    const D = Math.PI / 180;
    const dLng = (to[0] - from[0]) * Math.cos(((from[1] + to[1]) / 2) * D);
    const dLat = to[1] - from[1];
    const deg = (Math.atan2(dLng, dLat) / D + 360) % 360;
    return ["北", "东北", "东", "东南", "南", "西南", "西", "西北"][Math.round(deg / 45) % 8];
  }

  function metersBetween(a, b) {
    const R = 6378137, d = Math.PI / 180;
    const dLat = (b[1] - a[1]) * d;
    const dLng = (b[0] - a[0]) * d;
    const h = Math.pow(Math.sin(dLat / 2), 2)
      + Math.cos(a[1] * d) * Math.cos(b[1] * d) * Math.pow(Math.sin(dLng / 2), 2);
    return 2 * R * Math.asin(Math.sqrt(h));
  }

  function fmtDist(m) {
    /* 必须取整：实时剩余里程是浮点（268.16140938244143），
       直接拼出来会念成一长串小数。
*/
    const v = Math.round(Number(m) || 0);
    return v >= 1000 ? (v / 1000).toFixed(1) + " 公里" : v + " 米";
  }
  /* 两种说法分开：句子里用「直线约 139 米」，括号里用「约 139 米」。
     极近的时候换成「就在旁边」—— 写「约 0 米」像在报错。 */
  function distPhrase(m) { return m < 15 ? "就在旁边" : "直线约 " + fmtDist(m); }
  function distShort(m) { return m < 15 ? "就在旁边" : "约 " + fmtDist(m); }

  /* 一次浏览器定位（可吃 60 秒内的缓存）。只用于「你在哪」这类粗问答，
     不参与路线起算 —— 起算那套要中位点，走的是 nav.js 的 locateOnce。 */
  function quickPos(ms) {
    return new Promise(function (resolve) {
      if (!navigator.geolocation) return resolve(null);
      let done = false;
      const fin = function (v) { if (done) return; done = true; clearTimeout(to); resolve(v); };
      const to = setTimeout(function () { fin(null); }, ms || 5000);
      try {
        navigator.geolocation.getCurrentPosition(function (p) {
          fin({ pos: [p.coords.longitude, p.coords.latitude], acc: p.coords.accuracy || 0 });
        }, function () { fin(null); },
        { enableHighAccuracy: true, timeout: ms || 5000, maximumAge: 60000 });
      } catch (e) { fin(null); }
    });
  }

  /* 拿一个「够用」的当前位置：先吃浏览器缓存（快、几乎必成），
     拿不到再让 nav.js 连采几帧（准，但页面刚起时经常空手）。
     两个地方都要用：只写一份，避免只改一处、另一处仍出错。
*/
  /* 最近一次拿到的坐标。定位偶尔会抽风 —— 尤其是路线那边还挂着 watchPosition
     的时候，再开一个 getCurrentPosition 可能几秒都回不来。60 秒内拿不到新的
     就用上一次的：人不会在 60 秒里走出校园，但「最近的食堂」不该因此整句答不出。 */
  let lastFix = null;

  /* 正在走导航（或刚走完）时，nav.js 的 watchPosition 一直在喂点。
     直接借它，比本项目再开一个 getCurrentPosition 靠谱得多 —— 两个定位请求
       同时挂着时，部分内核只喂一个，另一个就超时（验证「带我去吃早饭」栽在这）。
       两分钟内的点还算数：人不会在两分钟里走出校园。
*/
  function liveFix() {
    try {
      if (typeof walkState === "undefined" || !walkState) return null;
      const p = walkState.lastPos;
      const at = Number(walkState.fixAt) || 0;
      if (!p || !at || Date.now() - at > 120000) return null;
      return { pos: [p[0], p[1]], acc: Number(walkState.lastAcc) || 0 };
    } catch (e) { return null; }
  }

  async function myPos() {
    /* 人自己在地图上点过位置：那是他明确指着地图说的「我在这儿」，
       优先于 GPS（点选本来就是定位不准/拿不到时的补救手段）。
       过期与「点定位到我后作废」都由 nav.js 的 manualFixUsable 管。 */
    if (typeof manualFixUsable === "function") {
      const mf = manualFixUsable();
      if (mf) return { pos: mf.pos, acc: 0, manual: true, name: mf.name };
    }
    const live = liveFix();
    if (live) {
      lastFix = { pos: live.pos, acc: live.acc, at: Date.now() };
      return live;
    }
    const fast = await quickPos(5000);
    if (fast) {
      lastFix = { pos: fast.pos, acc: fast.acc, at: Date.now() };
      return fast;
    }
    let slow = null;
    try { slow = await locateOnce(5000); } catch (e) { slow = null; }
    if (slow && slow.ok && slow.pos) {
      lastFix = { pos: slow.pos, acc: slow.acc, at: Date.now() };
      return { pos: slow.pos, acc: slow.acc };
    }
    if (lastFix && Date.now() - lastFix.at < 60000) {
      return { pos: lastFix.pos, acc: lastFix.acc };
    }
    return null;
  }

  /* 「A 离 B 多远」：两点之间报直线距离，不画线。
     不把直线距离换算成「走几分钟」—— 直线乘个系数就是在编步行时间。
       要准的步行时间得画路线（那条会算绕路），所以这里给一颗「画路线」的胶囊。
*/
  async function apartAnswer(aWord, bWord) {
    const a = isHere(aWord) ? { kind: "here" } : resolveSpot(aWord);
    const b = isHere(bWord) ? { kind: "here" } : resolveSpot(bWord);

    if (a.kind === "offmap") return offMapAnswer(a.name);
    if (b.kind === "offmap") return offMapAnswer(b.name);
    if (a.kind === "none" && b.kind === "none") return null;
    if (a.kind === "none") return unknownPlaceAnswer(aWord);
    if (b.kind === "none") return unknownPlaceAnswer(bWord);
    if (a.kind === "many" || b.kind === "many") {
      const m = a.kind === "many" ? a : b;
      setOptions(m.list.map(function (p) { return { label: p.name, say: "去" + p.name }; }));
      return "「" + m.word + "」有好几处：" + spotNames(m.list) + "。你说的是哪一处？";
    }
    if (a.kind === "here" && b.kind === "here") {
      return "两头都是你站着的地方 —— 说个点位名，我给你算。";
    }

    /* 一头是「我」：这跟「最近的食堂」不是一回事，问的是多远，直接报数 */
    if (a.kind === "here" || b.kind === "here") {
      const spot = a.kind === "one" ? a.spot : b.spot;
      const me = await myPos();
      if (!me || !me.pos) {
        return "没拿到你的位置，算不出你离「" + spot.name + "」多远。"
          + "点一下「定位到我」再问一次。";
      }
      const m = Math.round(metersBetween(me.pos, [spot.lng, spot.lat]));
      setOptions([{ label: "去" + spot.name, say: "去" + spot.name }]);
      return "你离「" + spot.name + "」" + distPhrase(m) + "。"
        + "要走过去就说一声，我把路线画出来。";
    }

    const n1 = a.spot.name, n2 = b.spot.name;
    const m = Math.round(metersBetween([a.spot.lng, a.spot.lat], [b.spot.lng, b.spot.lat]));
    setOptions([{ label: "画路线", say: "从" + n1 + "到" + n2 }]);
    return "「" + n1 + "」到「" + n2 + "」" + distPhrase(m) + "。"
      + "这是直线距离；要算上绕路的步行时间，我给你画条路线。";
  }

  /* 「东区餐厅和西区餐厅哪个近」：两个点的比较，不是「附近有什么」。
     都从用户当前位置量直线。差 20 米以内就说差不多 —— 差三米说「A 更近」
       没有意义，定位误差都比它大。
*/
  async function compareNear(aWord, bWord) {
    const a = isHere(aWord) ? { kind: "here" } : resolveSpot(aWord);
    const b = isHere(bWord) ? { kind: "here" } : resolveSpot(bWord);
    if (a.kind === "offmap") return offMapAnswer(a.name);
    if (b.kind === "offmap") return offMapAnswer(b.name);

    const many = a.kind === "many" ? a : b.kind === "many" ? b : null;
    if (many) {
      const otherWord = many === a ? bWord : aWord;
      setOptions(many.list.map(function (p) {
        return { label: p.name, say: p.name + "和" + otherWord + "哪个近" };
      }));
      return "「" + many.word + "」有好几处：" + spotNames(many.list) + "。你要拿哪一处比？";
    }
    if (a.kind !== "one" || b.kind !== "one") return null;

    const me = await myPos();
    if (!me || !me.pos) {
      return "比远近得先知道你在哪 —— 点一下「定位到我」，再问一次。";
    }
    const da = Math.round(metersBetween(me.pos, [a.spot.lng, a.spot.lat]));
    const db = Math.round(metersBetween(me.pos, [b.spot.lng, b.spot.lat]));
    const near = da <= db ? a.spot : b.spot;
    const far = da <= db ? b.spot : a.spot;
    const dn = Math.min(da, db), df = Math.max(da, db);
    setOptions([{ label: "去" + near.name, say: "去" + near.name }]);

    if (df - dn < 20) {
      return "两个差不多远：「" + a.spot.name + "」" + distPhrase(da)
        + "，「" + b.spot.name + "」" + distPhrase(db) + "。挑顺路的那个就行。";
    }
    return "「" + near.name + "」更近，" + distPhrase(dn)
      + "；「" + far.name + "」" + distPhrase(df) + "。要过去就说「去" + near.name + "」。";
  }

  /* 「X 在 Y 的哪边」/「图书馆在哪边」/「我在操场的哪边」。
     方位一定要连距离一起说：只说「在东边」，人还是不知道要走多远。
     参数顺序照旧是 bearingText(参照点, 目标) —— 写反会得到正相反的方位。
*/
  async function sideAnswer(aWord, bWord) {
    function spotOf(w) {
      const t = stripDestTail(w || "");
      if (!t || isHere(t)) return { kind: "here" };
      return resolveSpot(t);
    }
    const a = spotOf(aWord), b = spotOf(bWord);
    if (a.kind === "offmap") return offMapAnswer(a.name);
    if (b.kind === "offmap") return offMapAnswer(b.name);
    if (a.kind === "none") return unknownPlaceAnswer(stripDestTail(aWord || ""));
    if (b.kind === "none") return unknownPlaceAnswer(stripDestTail(bWord || ""));
    if (a.kind === "many" || b.kind === "many") {
      const m = a.kind === "many" ? a : b;
      setOptions(m.list.map(function (p) { return { label: p.name, say: p.name + "在哪边" }; }));
      return "「" + m.word + "」有好几处：" + spotNames(m.list) + "。你说的是哪一处？";
    }
    if (a.kind === "here" && b.kind === "here") {
      return "你就在这儿。说个点位名，我告诉你它在哪边。";
    }

    /* 参照点：优先 b（「X 在 Y 的哪边」）；b 是「我」时现定位。 */
    let fromPos, fromName;
    if (b.kind === "here") {
      const me = await myPos();
      if (!me || !me.pos) return "没拿到你的位置，说不清方位。点一下「定位到我」再问一次。";
      fromPos = me.pos; fromName = "你";
    } else {
      fromPos = [b.spot.lng, b.spot.lat]; fromName = "「" + b.spot.name + "」";
    }

    let toPos;
    if (a.kind === "here") {
      const me = await myPos();
      if (!me || !me.pos) return "没拿到你的位置，说不清方位。点一下「定位到我」再问一次。";
      toPos = me.pos;
    } else {
      toPos = [a.spot.lng, a.spot.lat];
    }

    const dir = bearingText(fromPos, toPos);
    const m = Math.round(metersBetween(fromPos, toPos));
    /* 站在同一个点上还硬报「直线约 0 米」像在报错 */
    if (m < 25) {
      if (a.kind === "here") return "你就在" + fromName + "这儿。";
      if (b.kind === "here") return "「" + a.spot.name + "」就在你站的地方。";
      return "「" + a.spot.name + "」和" + fromName + "几乎在同一个地方。";
    }
    if (a.kind === "here") {
      return "你在" + fromName + "的" + dir + "边，直线约 " + fmtDist(m) + "。";
    }
    if (b.kind === "here") {
      setOptions([{ label: "画路线", say: "去" + a.spot.name }]);
      return "「" + a.spot.name + "」在你的" + dir + "边，直线约 " + fmtDist(m) + "。";
    }
    setOptions([{ label: "画路线", say: "从" + b.spot.name + "到" + a.spot.name }]);
    return "「" + a.spot.name + "」在" + fromName + "的" + dir + "边，直线约 " + fmtDist(m) + "。";
  }

  /* 「我往哪走能到 X」：站在路上不知道往哪拐时问的。
     只给方向 + 直线距离，最后补一句「要按路走就画线」—— 直线穿楼是走不通的。 */
  async function goAnswer(word) {
    const w = stripDestTail(word || "");
    const sp = resolveSpot(w);
    if (sp.kind === "offmap") return offMapAnswer(sp.name);
    if (sp.kind === "none") return unknownPlaceAnswer(w);
    if (sp.kind === "many") {
      setOptions(sp.list.map(function (p) { return { label: p.name, say: p.name + "怎么走" }; }));
      return "「" + sp.word + "」有好几处：" + spotNames(sp.list) + "。你要去哪一个？";
    }
    const me = await myPos();
    if (!me || !me.pos) {
      return "没拿到你的位置，说不清往哪走。点一下「定位到我」；"
        + "或者直接说「从图书馆到" + sp.spot.name + "」，我按那条路算。";
    }
    const dir = bearingText(me.pos, [sp.spot.lng, sp.spot.lat]);
    const m = Math.round(metersBetween(me.pos, [sp.spot.lng, sp.spot.lat]));
    if (m < 25) return "你就在「" + sp.spot.name + "」这儿，不用再走了。";
    setOptions([{ label: "画路线", say: "去" + sp.spot.name }]);
    return "朝" + dir + "走，直线约 " + fmtDist(m) + "到「" + sp.spot.name + "」。"
      + "想按路走，我给你画条路线。";
  }

  /* 「我在哪 / 这是哪」。定位本身只给一个蓝点，说不出「你在哪」——
     人问这句要的是「我在哪个楼旁边」，所以拿定位坐标去找最近的点位，
     再补一个八方向：只说「图书馆附近」还不够，方向能让用户立刻转头看见。 */
  async function whereAmI() {
    if (typeof locateOnce !== "function") return "定位这块还没加载好，稍等一下再问。";
    const me = await myPos();
    if (!me || !me.pos) {
      return "没拿到你的位置，所以说不清你在哪。点一下页面上的「定位到我」，"
        + "或者在地址栏允许定位，我马上告诉你站在哪。";
    }
    const pos = me.pos;
    const ranked = spots()
      .map(function (p) { return { p: p, d: Math.round(metersBetween(pos, [p.lng, p.lat])) }; })
      .sort(function (a, b) { return a.d - b.d; });
    if (!ranked.length) return "定位拿到了，但点位还没铺上地图，等它出来再问一次。";

    const n = ranked[0];
    if (n.d > 3000) {
      return "你现在不在校内（离「" + n.p.name + "」直线约 " + fmtDist(n.d) + "），"
        + "校内的位置我判不了。回到学校再问我。";
    }
    if (n.d < 25) {
      return "你就在「" + n.p.name + "」这儿。要我带你进去，或者去别处，说一声就行。";
    }
    /* 精度差的时候方向会飘：±100 米的定位，说「你在东南边」等于主观猜测。
       所以只在精度够时给方向，不够就只报距离。
*/
    const acc = Number(me.acc) || 0;
    const dir = bearingText([n.p.lng, n.p.lat], pos);
    if (acc > 100) {
      return "你在「" + n.p.name + "」附近，直线约 " + fmtDist(n.d)
        + "（定位精度约 ±" + Math.round(acc) + " 米，方向就不猜了）。";
    }
    return "你在「" + n.p.name + "」的" + dir + "边，直线约 " + fmtDist(n.d) + "。"
      + "要去别处，说个点位名就行。";
  }

  /* 「最近的食堂」「我附近有什么」「图书馆附近」。
     算的是**直线距离**，不是步行距离，所以文案里写「直线」——
       写成「走过去 180 米」就是在编一个没算过的数。
     没说中心点就现定位一次（最多 7 秒）；拿不到定位就说拿不到，
       不拿地图中心点冒充「你现在的位置」。
*/
  async function nearbyAnswer(q) {
    if (!/最近|离我(最)?近|哪个近|离得近|附近|周边|周围|旁边|边上|跟前/.test(q)) return null;
    if (/(?:从|由).+(?:到|去)/.test(q)) return null;   // 「从 A 到 B」交给路线

    let tk = "", word = "";
    for (const w in TYPE_WORDS) {
      if (q.indexOf(w) >= 0) { tk = TYPE_WORDS[w]; word = w; break; }
    }
    /* 「最近怎么样」「最近好吗」不是在问距离。带「最近」但既没类目词、
       也没「附近」、也没提到某个场馆时，不接 —— 否则会莫名其妙算起路来。
*/
    const nearWord = /附近|周边|周围|旁边|边上|跟前|离我(最)?近|哪个近|离得近/.test(q);

    /* 「最近的操场 / 最近的便利店」说的是**某一个具体点**，不是在问「附近有什么」。
       若「最近的操场」答成「你附近最近的三处：图书馆、7-ELEVEn、西区餐厅」，
       答的是另一个问题；「最近的便利店」更直接掉兜底（「店」不在场馆字里）。
       只在**没点名类目**（食堂/宿舍…）也**不是 X 附近**时才这么解释。
*/
    const around = /附近|周边|周围|旁边|边上|跟前/.test(q);
    let target = null;
    let targetWord = "";
    if (!word && !around) {
      const t = q.replace(/[？?。！!，,、\s]+/g, "")
        .replace(/^(?:离我)?最近的?/, "")
        .replace(/(?:有|大概|大约)?(?:多远|多近|远不远|近不近)$/, "");
      if (t && t !== q) {
        const b = isHere(t) ? { kind: "here" } : resolveSpot(t);
        if (b.kind === "one" || b.kind === "many" || b.kind === "offmap") {
          target = b;
          targetWord = t;
        } else if (isOutsidePlace(t)) {
          return unknownPlaceAnswer(t);      // 「最近的银行 / 医院」在校外
        }
      }
    }
    if (!nearWord && !word && !target && !/[楼馆厅场舍]/.test(q)) return null;

    let center = null, centerName = "";
    const mSpot = q.match(/^(.{2,14}?)(?:附近|周边|周围|旁边|边上|跟前)/);
    if (mSpot) {
      const b = resolveSpot(stripDestTail(mSpot[1]));
      if (b.kind === "one") { center = [b.spot.lng, b.spot.lat]; centerName = b.spot.name; }
      else if (b.kind === "many") {
        setOptions(b.list.map(function (p) {
          return { label: p.name, say: p.name + "附近" };
        }));
        return "「" + b.word + "」有好几处：" + spotNames(b.list) + "。你想看哪一处附近？";
      }
      else if (b.kind === "offmap") return offMapAnswer(b.name);
    }

    if (!center && target) {
      if (target.kind === "offmap") return offMapAnswer(target.name);
      if (target.kind === "many") {
        setOptions(target.list.map(function (p) {
          return { label: p.name, say: p.name + "离我多远" };
        }));
        return "「" + targetWord + "」有好几处：" + spotNames(target.list)
          + "。你要问哪一处离你多远？";
      }
      const one = target.spot;
      const me = await myPos();
      if (!me || !me.pos) {
        return "没拿到你的位置，算不出「" + one.name + "」离你多远。"
          + "点一下「定位到我」再问一次。";
      }
      const d = Math.round(metersBetween(me.pos, [one.lng, one.lat]));
      setOptions([{ label: "去" + one.name, say: "去" + one.name }]);
      return "你离「" + one.name + "」" + distPhrase(d) + "。"
        + "要过去就说「去" + one.name + "」，或者点下面那颗按钮。";
    }

    if (!center) {
      /* 走 myPos（缓存优先），别直接用 locateOnce：那条路要连采 3 帧，
         页面刚起或正在行走导航时经常空手 —— 「最近的食堂」验证栽在这上面。
*/
      const me = await myPos();
      if (!me || !me.pos) {
        return "没拿到你的位置，说不出哪个最近。点一下「定位到我」，或者允许定位后再问一次。";
      }
      center = me.pos;
    }

    const ranked = spots()
      .filter(function (p) { return p.name !== centerName; })
      .map(function (p) {
        return { p: p, d: Math.round(metersBetween(center, [p.lng, p.lat])) };
      })
      .filter(function (x) { return !tk || x.p.type === tk; })
      .sort(function (a, b) { return a.d - b.d; });
    if (!ranked.length) return null;

    /* 人不在校内时，最近的食堂可能是「43 公里」。这个数是真的，
       但对「最近的食堂」这个问题毫无用处 —— 说清「你离得远」比报一个
       吓人的数更像人话。3 公里按校园尺度已经超出得离谱了。
*/
    const nearest = ranked[0];
    if (!centerName && nearest.d > 3000) {
      return "你离学校有点远（最近的「" + nearest.p.name + "」直线约 " + fmtDist(nearest.d)
        + "），校内的远近这会儿参考不了。回到学校再问我，"
        + "或者直接说「从图书馆到东区餐厅」这样的。";
    }

    setOptions(ranked.slice(0, 3).map(function (x) {
      return { label: x.p.name, say: "去" + x.p.name };
    }));

    const where = centerName ? "「" + centerName + "」附近" : "你附近";
    const one = ranked[0];
    if (word) {
      const second = ranked[1];
      /* 「带我去最近的食堂」是祈使句：问句报个名字就够，祈使句得真把线画出来，
         否则人还得再补一句「那就去」。起算点必须跟上面算最近时用的一致 ——
         用定位算的最近，就从定位出发，不能悄悄换成输入框里上一条留下的起点。 */
      if (/带我去|带我到|我要去|我这就去|直接去|现在就去|走一趟|怎么走|怎么去|咋走|^去|^到/.test(q)) {
        return await doNavigate(centerName, one.p.name, { fromHere: !centerName });
      }
      return where + "最近的" + word + "是「" + one.p.name + "」，" + distPhrase(one.d)
        + (second && second.d - one.d < 80 ? "，「" + second.p.name + "」也差不多近" : "")
        + "。要去就说「去" + one.p.name + "」。";
    }
    return where + "最近的三处：" + ranked.slice(0, 3).map(function (x) {
      return x.p.name + "（" + distShort(x.d) + "）";
    }).join("、") + "。想去哪儿？";
  }

  /* 地图是否已经铺好点位：没铺好时 toggleType 会中途抛错，
     不能假装「已经切好了」（chips 也不会跟着变）。 */
  function mapReady() {
    return typeof markersByType !== "undefined" && !!markersByType
      && Object.keys(markersByType).length > 0;
  }

  /* mode：only（只看这一类）/ show（确保能看到）/ hide（收起来）
     「只看」和「显示」不是一回事：全显示时说「显示食堂」，食堂本来就看得见，
       什么也不用做；但说「只看食堂」是要把别的都收起来。这两种混成一个
       布尔值，就会出现「说了只看、地图没变」。
*/
  function doFilter(word, mode) {
    const tk = TYPE_WORDS[word];
    if (!tk || typeof toggleType !== "function") return null;
    if (!mapReady()) return "地图还在加载，点位还没铺上去，等它出来再说一次。";
    /* 内部标签叫「食堂餐饮」，说出来别扭 —— 输入「食堂」就用「食堂」。
       只把多出来的后缀削掉，不另造名字。 */
    const label = String(word).replace(/餐饮$/, "");

    const isAll = (typeof visibleTypes === "undefined" || visibleTypes === null);
    const onNow = isAll ? true : visibleTypes.has(tk);

    if (mode === "only") {
      /* toggleType 只有「切换」没有「设为」，所以「只看」得走两步：
         先回全选，再切这一类（第二步在全选态下正好是「只看这一类」）。 */
      const alreadyOnly = !isAll && visibleTypes.size === 1 && visibleTypes.has(tk);
      if (!alreadyOnly) {
        if (!isAll) toggleType("__all__");
        toggleType(tk);
      }
    } else {
      const want = mode === "show";
      if (onNow !== want) toggleType(tk);
    }

    // 执行后回读：状态真变了才敢说「好了」
    const afterAll = (typeof visibleTypes === "undefined" || visibleTypes === null);
    const after = afterAll ? true : visibleTypes.has(tk);
    if (mode === "hide" ? after : !after) {
      return "筛选没生效，地图可能还没准备好，稍等一下再试。";
    }

    const n = spots().filter(p => p.type === tk).length;
    if (mode === "only") {
      return "好，现在只留" + label + "的 " + n + " 个点，其它先收起来了。"
        + "要恢复就说「显示宿舍」这样的。";
    }
    return mode === "show"
      ? label + "的 " + n + " 个点放出来了。"
      : label + "的 " + n + " 个点收起来了，需要再喊我。";
  }

  /* 图上现在真的有一条路线吗。看摘要而不是 lastNav：清掉之后 lastNav 还在
     （「再画一次」要用它），这时候说「路上小心」「这条路怎么走」都是空话。 */
  function routeOnMap() {
    const stepsEl = document.getElementById("route-steps");
    return !!(stepsEl && stepsEl.querySelector(".route-meta"));
  }

  function currentRoute() {
    const o = (document.getElementById("origin") || {}).value || "";
    const d = (document.getElementById("dest") || {}).value || "";
    const stepsEl = document.getElementById("route-steps");
    const meta = stepsEl ? stepsEl.querySelector(".route-meta") : null;
    /* 以「图上的摘要」为准：输入框可能被手动填了终点但根本没画线，
       只看 dest 有值就说「现在这条」是在编一条不存在的路线。
*/
    if (!d.trim() || !meta) {
      return "现在还没画路线。说「从图书馆到东区餐厅」这样的，我就给你画。";
    }
    let s = "现在这条：从「" + (o.trim() || "我的位置") + "」到「" + d.trim() + "」";
    if (meta) {
      const m = meta.textContent.match(/全程\s*(\d+)\s*米\s*·\s*约\s*(\d+)\s*分钟/);
      s += m ? "，" + m[1] + " 米，约 " + m[2] + " 分钟" : "";
    }
    return s + "。";
  }

  /* 正在走导航时，nav.js 的 walkState 里有真实进度（已走 / 剩余）。
     不要拿「全程」当「还剩多少」—— 人走了三分之二再问「还有多久到」
       答全程就是错的。这两个数就是页面上进度条每帧刷的那两个。
*/
  function walkProgress() {
    try {
      if (typeof walkState === "undefined" || !walkState) return null;
      const total = Number(walkState.total) || 0;
      if (!total) return null;
      const walked = Math.min(total, Math.max(0, Number(walkState.walked) || 0));
      const remain = Math.max(0, total - walked);
      const mins = (typeof walkMinutes === "function") ? walkMinutes(remain) : null;
      return { total: total, walked: walked, remain: remain, mins: mins };
    } catch (e) { return null; }
  }

  /* 「还有多久到 / 快到了吗」：有进度就说剩余，没有就退回图上那条的全程。 */
  function progressAnswer() {
    if (!routeOnMap()) return "现在还没画路线。说个地方，我先给你画一条。";
    const p = walkProgress();
    const d = String((document.getElementById("dest") || {}).value || "").trim();
    const to = d ? "「" + d + "」" : "终点";
    if (!p) return currentRoute();
    const arriveM = (typeof WALK_ARRIVE_M === "number") ? WALK_ARRIVE_M : 15;
    if (p.remain <= arriveM) {
      return "快到了 —— 剩下不到 " + arriveM + " 米，" + to + "就在前面。";
    }
    const mins = p.mins == null ? "" : "，大概还要 " + p.mins + " 分钟";
    return "还剩 " + fmtDist(p.remain) + mins + "，到" + to + "。"
      + (p.walked >= 5 ? "已经走了 " + fmtDist(p.walked) + "。" : "");
  }

  /* 「现在往哪走 / 下一步怎么走」：手上拎着东西、没空看屏幕时最常问的一句。
     只念第一步 —— 整段留给「这条路怎么走」。 */
  function nowStepAnswer() {
    if (!routeOnMap()) return "还没画路线呢。说个去哪儿，我画好再告诉你往哪走。";
    const stepsEl = document.getElementById("route-steps");
    const li = stepsEl ? stepsEl.querySelector("li") : null;
    if (!li) return currentRoute();
    const from = String((document.getElementById("origin") || {}).value || "").trim();
    const t = stepTextOf(li, from);
    if (!t) return currentRoute();
    const n = stepsEl.querySelectorAll("li").length;
    return "沿着图上那条蓝线走。第一步：" + t + "。"
      + (n > 1 ? "要看全程就说「这条路怎么走」。" : "一条道走到底，不用拐弯。");
  }

  /* 「走反了 / 走错了」：对脚下这条路的反馈，不是新目的地。
     走反了 → 掉头（蓝线是从起点往终点的方向）；走岔了 → 回到蓝线上，或重算。 */
  function wrongWayAnswer(q) {
    const reverse = /反|掉头/.test(q);
    if (!routeOnMap()) {
      return reverse
        ? "还没画路线呢，反不了。先说去哪儿，我给你画一条。"
        : "还没画路线呢。先说去哪儿，我画好再带你走。";
    }
    if (reverse) {
      setOptions([{ label: "这条路怎么走", say: "这条路怎么走" }]);
      return "那就掉头 —— 图上那条蓝线是从起点往终点的方向，逆着它走就是反了。"
        + "要我把分步指引再念一遍，点下面。";
    }
    setOptions([
      { label: "再画一次", say: "再画一次" },
      { label: "这条路怎么走", say: "这条路怎么走" }
    ]);
    return "走岔了不要紧 —— 先回到图上那条蓝线上，它会把你带到终点。"
      + "要重新算一条就说「再画一次」。";
  }

  /* 「这条路怎么走 / 经过哪些地方」：读页面上那份分步指引（renderCampusSteps 填的），
     把前 3 步念出来。只念页面上真实存在的东西 —— 自己编「先左转再右转」是另一回事，
     校内路线本来就没有转向指令。 */
  const ORD_CN = ["一", "二", "三", "四", "五", "六"];

  /* 把一条分步指引读成人话：去掉序号、给距离补个逗号、去掉和起点重复的「经 X 到」。
     「这条路怎么走」和「现在往哪走」都要用，不再各写一份。
*/
  function stepTextOf(li, from) {
    /* 直接 textContent 会粘成「…到东区餐厅268 米」（<em> 紧贴着 <strong>），
       而且前面还带着序号。克隆一份、去掉序号、给距离补个逗号再取文本。 */
    const c = li.cloneNode(true);
    Array.prototype.slice.call(c.querySelectorAll("i")).forEach(function (n) { n.remove(); });
    const em = c.querySelector("em");
    if (em) em.textContent = "，" + em.textContent;
    let t = c.textContent.replace(/\s+/g, " ").replace(/\s+([，。])/g, "$1").trim();
    /* 分段指引本来就写成「经 <起点> 到 X」，起点等于出发地时念出来是
       「从正德楼出发，沿步道经正德楼到…」—— 重复得像 bug。只在整段
       完全等于起点时削掉，不做模糊替换。 */
    if (from) t = t.replace("经 " + from + " 到", "到");
    return t;
  }

  function routeDetail() {
    const o = (document.getElementById("origin") || {}).value || "";
    const d = (document.getElementById("dest") || {}).value || "";
    if (!d.trim()) {
      return "现在还没画路线。说「从图书馆到东区餐厅」这样的，我画好再一步一步讲给你听。";
    }
    const stepsEl = document.getElementById("route-steps");
    const from = (o || "").trim();
    const items = stepsEl
      ? Array.prototype.slice.call(stepsEl.querySelectorAll("li"))
        .map(function (li) { return stepTextOf(li, from); })
        .filter(Boolean)
      : [];

    const head = "从「" + (o.trim() || "我的位置") + "」到「" + d.trim() + "」";
    const meta = stepsEl ? stepsEl.querySelector(".route-meta") : null;
    const mm = meta ? meta.textContent.match(/全程\s*(\d+)\s*米\s*·\s*约\s*(\d+)\s*分钟/) : null;
    const total = mm ? "全程 " + mm[1] + " 米，约 " + mm[2] + " 分钟。" : "";

    /* 只有一段 = 一条道走到底，说「一步一步」反而像在凑字数 */
    if (items.length <= 1) {
      return head + "：不用拐弯，跟着图上那条蓝线走就行。" + total;
    }
    const take = items.slice(0, 3);
    let out = head + "，一共 " + items.length + " 步："
      + take.map(function (t, i) { return "第" + ORD_CN[i] + "，" + t; }).join("；");
    if (items.length > take.length) {
      out += "；后面还有 " + (items.length - take.length) + " 步，图上都标着";
    }
    return out + "。" + total;
  }

  /* 两个端点怎么切出来。写法兼容到能听懂的程度，但不做语义猜测：
       「从 A 到 B」「A 到 B 怎么走」「我在 A，要去 B」「从这到 B」 */
  const PAIR_RES = [
    /^从\s*(.+?)\s*(?:到|去|往|走到|回|过去)\s*(.+?)$/,
    /^(?:我)?在\s*(.+?)\s*[，,]?\s*(?:要|想)?(?:去|到|往)\s*(.+?)$/,
    /^(.{2,14}?)\s*(?:到|去)\s*(.{2,14}?)(?:\s*(?:怎么走|怎么去|怎样走|咋走|如何走|多远|要多久|多久|几分钟))?$/
  ];

  function stripDestTail(s) {
    return String(s || "")
      .replace(/[，,。？！?~\s]+$/, "")
      .replace(/(怎么走|怎么去|怎样走|咋走|如何走|怎么过去|的路线|路线|有多远|多远|要多久|多长时间|多久|几分钟|吧|呀|啊)$/g, "")
      /* 「到最近的食堂」：修饰词不是名字的一部分，剥掉才查得到 */
      .replace(/^(离我)?最近的?/, "")
      .trim();
  }
  function stripFromHead(s) {
    return String(s || "")
      .replace(/[，,。？！?~\s]+$/, "")
      /* 只剥「我在…」「你从…」这种主语+介词：不能见「我」就剥，
         「我的位置」剥完就变成「的位置」，isHere 也认不出来了。 */
      .replace(/^[我你]\s*(?=在|从)/, "")
      .replace(/^在\s*/, "")
      /* 「我现在去食堂」被切成「我现在 / 食堂」时，前面这几个字不是起点 */
      .replace(/^(现在|目前|先|马上|这就)\s*/, "")
      /* 「从宿舍出发去东区餐厅」：「出发 / 动身」不是地名的一部分。
         不剥时会答「地图上没有『宿舍出发』这个地方」。
*/
      .replace(/(?:出发|动身|起身|走)$/, "")
      .replace(/[，,、\s]+$/, "")
      .trim();
  }

  /* 返回一段话 = 已经就地办完；返回 null = 不是地图指令，交给下一层 */
  async function runMapSkill(raw) {
    const q = fixAsr(cleanQuery(raw)
      /* 语音识别会把「从 图书馆 到 东区餐厅」逐词加空格，甚至一个字一个空格。
         中文不需要词间空格，先全删，后面的正则才切得动。 */
      .replace(/[\s\u3000]+/g, "")
      /* 语音里「嗯…那个…」经常连着一串，只剥一次会剩半截：
         「嗯嗯那个我想去图书馆」→「嗯那个我想去图书馆」，后面整句就对不上了。
         所以这里要能连续剥（末尾 + 号）。 */
      .replace(/^(?:(?:请问一下|请问|麻烦你?|帮我|帮忙|我想问一下|想问一下|问一下|我想问|一下|小y|诶|哎|那个|嗯|呃|唔)[，,、]*)+/i, "")
      /* 「我想从 A 到 B」：只剥掉主谓，不碰后面的「从」——剥过头会把起点吃掉 */
      .replace(/^(?:我想|我要|我打算)(?=从)/, "")
      .replace(/[。？！?!，,、~～]+$/, ""));
    if (!q) return null;

    // ① 清除路线
    if (/(清除|取消|清掉|删掉|关掉|收起|不要).{0,4}(路线|导航|线路)|不去了|不用导航了|别导航了/.test(q)) {
      if (typeof clearRoute !== "function") return null;
      clearRoute();
      if (badge) badge.hidden = true;      // 路线都没了，角标不能还挂着「268 米」
      /* clearRoute 只清线和摘要，两个输入框还留着上一次的起终点 ——
         于是下一句「当前路线」会说「现在这条：…到游泳馆」，图上却什么都没有。
         清就清干净；「再画一次」用的是 lastNav，不依赖输入框。 */
      ["origin", "dest"].forEach(function (id) {
        const el = document.getElementById(id);
        if (!el) return;
        el.value = "";
        el.dispatchEvent(new Event("input", { bubbles: true }));
      });
      return pick(["路线收起来了。要去别处随时说。", "清掉了。下一段路随时叫我。"]);
    }

    // ② 我在哪：要答「哪个楼旁边、哪个方向、多远」，不是只说「在定位了」
    if (/^(我在哪(儿|呢|边)?|我这是哪(儿|边)?|这是哪(儿)?|我在什么地方|我的位置在哪(儿)?|我现在在哪(儿)?)$/.test(q)) {
      return await whereAmI();
    }

    // ②.1 定位到我：只负责把蓝点放上地图
    if (/^(定位|帮我定位|定位我|定位一下|重新定位)$/.test(q)) {
      if (typeof locateMe !== "function") return null;
      locateMe();
      return "在定位了…图上那个蓝点就是你现在的位置。"
        + "想知道自己在哪栋楼旁边，问我「我在哪」。";
    }

    /* ②.4 「A 和 B 哪个近」：两个点的比较。必须排在「附近」之前 ——
       否则「图书馆和游泳馆哪个近」会被当成「附近有什么」，答大量无关的点。
*/
    const mCmp = q.match(/^(.{2,14}?)(?:和|跟|与|还是)(.{2,14}?)(?:哪个|哪一个|哪边|谁)(?:更|比较)?(?:近|远)/);
    if (mCmp) {
      const cmp = await compareNear(stripFromHead(mCmp[1]), stripDestTail(mCmp[2]));
      if (cmp) return cmp;
    }

    // ②.5 最近的 X / 附近有什么
    const near = await nearbyAnswer(q);
    if (near) return near;

    /* ②.6 「全部显示」：只看过食堂之后，人会说「都显示出来」。
       不认这句时直接掉兜底 —— 地图实际能一键恢复，嘴上却说不会。
*/
    if (/^(?:全部|全都|所有|都|全)(?:显示|打开|放出来|显出来|出来)$/.test(q)
      || /^(?:显示|打开|恢复|取消筛选)(?:全部|所有|全部点位|所有点位)$/.test(q)) {
      if (typeof toggleType !== "function") return null;
      if (!mapReady()) return "地图还在加载，点位还没铺上去，等它出来再说一次。";
      if (typeof visibleTypes !== "undefined" && visibleTypes !== null) toggleType("__all__");
      return "都放出来了，校内的点全在图上。";
    }


    // ③ 只看 / 显示 / 隐藏 某一类点位
    const mf = q.match(/^(只看|只显示|只留|只要看|只要|显示|打开|隐藏|关掉|别显示)\s*(.+?)(?:的点位|的点|点|标记)?$/);
    if (mf && TYPE_WORDS[mf[2].trim()]) {
      const mode = /^(只看|只显示|只留|只要看|只要)/.test(mf[1]) ? "only"
        : /^(隐藏|关掉|别显示)/.test(mf[1]) ? "hide" : "show";
      const r = doFilter(mf[2].trim(), mode);
      if (r) return r;
    }

    /* ③.5 「这条路怎么走」：讲图上的分步指引，不重新算路线。
       两个条件都要满足：必须**指着那条已有的路**（这条/那条/当前…），
         再加上「怎么走/经过/几步」这类问法。只看「现在…怎么走」会误伤
         「我现在去食堂怎么走」—— 那是在要一条新路线。
*/
    const aboutThisRoute = /(这条|那条|当前|刚才那条|现在的?)(的)?(路线|路)/.test(q);
    if ((aboutThisRoute && /怎么走|怎么过去|经过|途经|几步|几段|详细|讲讲|说说/.test(q))
      || /经过(哪些|哪几个|什么地方)|途经(哪里|哪些|哪儿)|分几步/.test(q)
      || /^(这条路|这条路线)$/.test(q)) {
      return routeDetail();
    }
    /* 「这条路多远」只要数字，把三步指引全念一遍反而盖住了答案 */
    if (aboutThisRoute && /多远|多久|几分钟|多长|多长时间/.test(q)) return currentRoute();

    // ③.6 再画一次：清掉过 / 说错了 / 想回到刚才那条
    if (/^(再|重新|重)(画|走|算|来|试)(一次|一遍|一下|下)?[吧呀啊]?$/.test(q)
      || /^(刚才|上一条|之前的?那)(条|个)?(路线?)?[，,]?(再|重)/.test(q)) {
      if (!lastNav) return "还没画过路线。说个地方，我现在就给你画。";
      return await doNavigate(lastNav.from, lastNav.to, { fromHere: !lastNav.from });
    }

    /* 「去刚才那个」：手上拎着东西、正在走的时候，人不愿意把地名再念一遍。
       记着上一次的目的地，一句就给回去 —— 不再问用户「哪个」。
*/
    if (/^(?:我)?(?:想|要)?(?:去|到|回)?(?:刚才|刚刚|上一个|前面)(?:说|提)?(?:的)?(?:那个|那家)?(?:地方|点|儿|那里|那儿)?[吧呀啊]?$/.test(q)) {
      if (!lastNav) return "还没说过要去哪儿。说个地方，我现在就给你画。";
      return await doNavigate(lastNav.from, lastNav.to, { fromHere: !lastNav.from });
    }

    /* ③.65 反过来走：查完去程常要原路回去，把起终点对调即可。
       「回去 / 往回走 / 怎么回去」是同一件事的三种口语说法 ——
       不认这三种说法时都会掉兜底（「我要回去」甚至被切成地名「去」）。
       起算点是「我的位置」时反不了 —— 反过来终点就没了，得让用户说清去哪。
*/
    if (/^(?:我)?(?:现在|这就|马上)?(?:要|想|得|该)?(?:先|就)?(?:怎么|如何)?(?:反过来|反着|倒过来|回程|原路返回|回去(?:一趟)?|往回走|返回(?:去)?|带我回去)(?:走|来|画|一趟|一遍)?[吧呀啊]?$/.test(q)) {
      if (!lastNav) return "还没画过路线，反过来也无从反起。说个地方先。";
      if (!lastNav.from) {
        return "刚才那条是从你现在的位置出发的，反过来得先知道终点 —— 说「从"
          + lastNav.to + "到哪儿」这样的，我照办。";
      }
      return await doNavigate(lastNav.to, lastNav.from, {});
    }

    /* ③.66 「走反了 / 走错了」：这两句会被 ⑤ 当成地名 ——
       复述成「地图上没有『反了』这个地方」。它们是**对脚下这条路的反馈**。
*/
    if (/^(?:我)?(?:好像|可能|感觉|是不是)?(?:走|拐)(?:反|错|岔)(?:方向|道|路)?(?:了|啦)?$|^(?:方向|路)(?:反|错)了$/.test(q)) {
      return wrongWayAnswer(q);
    }

    /* ③.67 「有近道吗」：路线是 campus-graph 上 Dijkstra 的最短路，
       如实说没有再近的，别装能抄近道。 */
    if (/^(?:有|有没有|能走)?(?:更近的?|近道|近路|小路|抄近道?)(?:吗|么|嘛)?$/.test(q)
      || /^(?:走)?哪(?:条|边)路?(?:更)?近$/.test(q)
      || /^(?:怎么|怎样|如何)走(?:才|比较|最)?近(?:呢|啊|呀)?$/.test(q)) {
      if (!routeOnMap()) return "还没画路线呢。说个地方，我先给你算一条最近的。";
      return "我给你画的就是校内步道里最短的一条 —— 没有更近的道了。"
        + "想核对可以问「这条路怎么走」，我把经过的地方念一遍。";
    }

    /* ③.7 「A 离 B 多远」：只报直线距离，不画线。
       放在「从 A 到 B」之前 —— 「离」和「到」是两种问法，混在一起会
         实际只想问个距离，却被画出一条路线。
*/
    const mApart = q.match(/^(.*?)(?:离|距)(.{1,14}?)(?:有|大概|大约)?(?:多远|多近|远不远|近不近|几分钟|多久|多长时间)$/);
    if (mApart) {
      /* 前半截可以是空的：「距离图书馆多远」这种没主语的问法，默认就是「我」 */
      const aWord = stripFromHead(mApart[1]) || "我";
      const apart = await apartAnswer(aWord, stripDestTail(mApart[2]));
      if (apart) return apart;
    }

    /* ③.75 「图书馆远不远 / 食堂近不近」：没有「离」字，但问的是距离。
       不认这类时它会走到 ⑨：这几个字里没有问句词（几/什么/怎么/哪/吗）
         被当成「只喊了地名」，于是把一句提问办成了一条路线。
*/
    const mFar = q.match(/^(.{2,14}?)(?:远不远|近不近|远吗|近吗)$/);
    if (mFar) {
      const w = stripDestTail(mFar[1]);
      const b = resolveSpot(w);
      if (b.kind === "one" || b.kind === "many" || b.kind === "offmap") {
        const far = await apartAnswer("我", w);
        if (far) return far;
      }
    }

    /* ③.8 方位：「X 在 Y 的哪边」「图书馆在哪边」「我往哪走能到 X」。
       纯几何，自己算得出来 —— 这种问法给方向和距离就够，不必画线。
       必须排在「从 A 到 B」前面：PAIR_RES 里的「…去…」会把
         「我往哪走能到游泳馆」切成起点「我往哪走能」+ 终点「游泳馆」。
*/
    const mSide = q.match(/^(.{1,14}?)在(.{1,14}?)的?(?:哪边|哪一面|哪一侧|哪个方向|什么方向|什么方位)$/)
      || q.match(/^(.{2,14}?)(?:在)?(?:哪边|哪一面|哪一侧|哪个方向|什么方向|什么方位)$/);
    if (mSide) return await sideAnswer(mSide[1], mSide[2] || "");

    const mGo = q.match(/^(?:我)?(?:现在|该|应该)?(?:往|朝|向)(?:哪边|哪个方向|哪|什么方向)(?:走|拐|去)?(?:才)?(?:能|可以)?(?:到|去)(.{2,14})$/)
      || q.match(/^(?:去)?(.{2,14}?)(?:该|应该)?(?:往|朝|向)(?:哪边|哪个方向|哪|什么方向)(?:走|拐|去)$/);
    /* 第二条会把主语碎片当成地名：「现在往哪走」→「现在」、「我该往哪走」→「我该」。
       剥掉这些再判，剩下空的就交给下面「现在往哪走」那一支（读第一步）。
*/
    if (mGo) {
      const goWord = String(mGo[1]).replace(/^(?:那)?(?:我|我们)?(?:现在|目前|接下来|下一步|然后)?(?:该|应该)?/, "");
      if (goWord) return await goAnswer(goWord);
    }

    /* 「现在往哪走 / 下一步怎么走」：没给目的地，问的是图上已有的那条。
       必须排在「我往哪走能到 X」之后 —— 那句要算方位，这句只要第一步。
*/
    if (/^(?:那)?(?:(?:我|我们)?(?:现在|接下来|下一步)?)(?:该|应该)?(?:往|朝|向)(?:哪|哪儿|哪里)(?:走|拐|去)?$/.test(q)
      || /^(?:下一步|接下来)(?:怎么走|往哪走|咋走)?$/.test(q)) {
      return nowStepAnswer();
    }

    /* ④.0 「我要去上课」：没说哪栋楼 —— 问楼名，别推去别的页面。
       必须排在「从 A 到 B」之前：「我要去上课」会被切成 起点「我要」+ 终点「上课」，
         两边都不像地名，配对那条直接 return null，后面的分支就没机会了。
*/
    const cls = goingToClassAnswer(q);
    if (cls) return cls;

    // ④ 从 X 到 Y
    for (let i = 0; i < PAIR_RES.length; i++) {
      const m = q.match(PAIR_RES[i]);
      if (!m) continue;

      const fromWord = stripFromHead(m[1]);
      const destWord = stripDestTail(m[2]);
      if (!destWord) continue;

      // 「从大一到大四」这种：两端都不像地名，别抢
      if (!looksLikePlace(fromWord) && !looksLikePlace(destWord)
        && resolveSpot(fromWord).kind === "none" && resolveSpot(destWord).kind === "none") {
        return null;
      }

      const wantNearest = /最近|离.{0,3}近/.test(m[2]);
      const a = isHere(fromWord) ? { kind: "here" } : resolveSpot(fromWord);
      const b = resolveSpot(destWord);

      /* 「我想去图书馆」也会命中「A 去 B」这条：切出来的起点是「我想」。
         主语碎片不是地名，不要在这儿硬答「地图上没有我想」——
         跳出去让单点分支按「我想去 Y」处理。
*/
      if (a.kind === "none" && /^(我|我们|你|你们|他|她|它|带我|帮我|领我|陪我|让我|我想|我要|我打算|我现在|我这就|我马上|我该|我该去|我们该|我应该|那我|那我该|现在|目前|先|马上)$/.test(fromWord)) {
        break;
      }

      if (a.kind === "none" && b.kind === "none") return null;
      if (a.kind === "offmap") return offMapAnswer(a.name);
      if (b.kind === "offmap") return offMapAnswer(b.name);
      /* 起终点是同一个点：真去算会得到一条 0 米的线，看着像 bug */
      if (a.kind === "one" && b.kind === "one" && a.spot.name === b.spot.name) {
        return "起点终点都是「" + b.spot.name + "」—— 这段不用走。要去别处说个名字。";
      }
      if (a.kind === "none") {
        const base = unknownPlaceAnswer(fromWord);
        if (isOutsidePlace(fromWord)) return base;
        return base + (b.kind === "one"
          ? "起点换个校内点位就行 —— 终点「" + b.spot.name + "」我认识。" : "");
      }
      if (b.kind === "none") {
        /* 「去上课来得及吗」会被切成「去 + 上课」，resolveSpot 认不出「上课」。
           先让课表问答接一次：它只认时间类问法（来得及 / 还有几节 / 几点上课），
           真问「去教学楼怎么走」仍会落回下面的转介与未知地点。 */
        const tt = await coursesAnswer(q);
        if (tt) return tt;
        // 先看是不是在问办事流程 / 课表 —— 那类问题该指向别的页面，不是「没有这个点」
        const off = await offTopicAnswer(q);
        if (off) return off;
        const food = await foodAnswer(q);
        if (food) return food;
        return unknownPlaceAnswer(destWord)
          + (a.kind === "one" ? "起点「" + a.spot.name + "」我认识，换个终点就行。" : "");
      }
      if (a.kind === "many") {
        /* 起点候选：点一下要问「从 X 到 Y」，不能只说 X —— 那会变成「去 X」 */
        if (b.kind === "one") {
          setOptions(a.list.map(function (p) {
            return { label: p.name, say: "从" + p.name + "到" + b.spot.name };
          }));
        }
        return "「" + a.word + "」有好几处：" + spotNames(a.list) + "。你要从哪一处出发？";
      }
      /* 「从图书馆到最近的食堂」：起点已知，直接按直线距离挑最近的，
         别反问「你要去哪一处」—— 用户已经说了「最近的」。 */
      if (b.kind === "many" && wantNearest && (a.kind === "one" || a.kind === "here")) {
        /* 起点是「这」时也要按定位挑最近 —— 只认具体点位时
           「从这到最近的食堂」会被反问「你要去哪一处」，等于没听懂「最近的」。
*/
        let fromPos = a.kind === "one" ? [a.spot.lng, a.spot.lat] : null;
        if (!fromPos) {
          const me = await myPos();
          if (!me || !me.pos) {
            return "没拿到你的位置，挑不出最近的那个。点一下「定位到我」再问一次；"
              + "或者说「从图书馆到最近的食堂」这样的。";
          }
          fromPos = me.pos;
        }
        const ranked = b.list.map(function (p) {
          return { p: p, d: metersBetween(fromPos, [p.lng, p.lat]) };
        }).sort(function (x, y) { return x.d - y.d; });
        return await doNavigate(a.kind === "one" ? a.spot.name : "", ranked[0].p.name,
          { fromHere: a.kind === "here" });
      }
      if (b.kind === "many") {
        const fromName = a.kind === "one" ? a.spot.name : (a.kind === "here" ? "这" : "");
        if (fromName) {
          setOptions(b.list.map(function (p) {
            return { label: p.name, say: "从" + fromName + "到" + p.name };
          }));
        }
        return "「" + b.word + "」有好几处：" + spotNames(b.list) + "。你要去哪一处？";
      }
      return await doNavigate(a.kind === "one" ? a.spot.name : "", b.spot.name,
        { fromHere: a.kind === "here" });
    }

    /* ④.5 「我在图书馆」单独一句：这不是要导航，是在报位置。
       不单独处理时它会画一条「从现在的位置到图书馆」—— 人实际已经站在那儿了。
       记成起点，下一句「去食堂」就能接着走，不用再报一次从哪儿出发。
       放在「从 A 到 B」之后：带逗号的长句（系统在图书馆，要去食堂）先归配对那条。
*/
    const mHere = q.match(/^(?:我)?(?:现在|就)?在(.{2,12}?)(?:了|[啊呀哦呢吧])?$/);
    /* 「我在图书馆借的书过期了」不是报位置：带「的 / 吗 / 怎么 / 几」的一律放过，
       否则 findPlace 的包含匹配会把整句里的地名抠出来，答成「记下了，起点是…」。 */
    if (mHere && !/(?:附近|周边|周围|旁边|边上|跟前|哪|的|吗|怎么|几|多少|什么)/.test(mHere[1])) {
      const w = stripDestTail(mHere[1]);
      if (w) {
        let b = isHere(w) ? { kind: "here" } : resolveSpot(w);
        /* 「我在食堂吃饭」「我在图书馆自习」：后半截是在干的事，不是地名 */
        if (b.kind === "none") {
          const w2 = w.replace(/(?:吃饭|上课|自习|等人|等你|排队|休息|看书|打球|洗澡|睡觉)$/, "");
          if (w2 && w2 !== w) b = isHere(w2) ? { kind: "here" } : resolveSpot(w2);
        }
        if (b.kind === "offmap") return offMapAnswer(b.name);
        if (b.kind === "one") {
          const oEl = document.getElementById("origin");
          const cur = String((oEl || {}).value || "").trim();
          if (oEl) {
            oEl.value = b.spot.name;
            oEl.dispatchEvent(new Event("input", { bubbles: true }));
          }
          /* 图上那条线是从别处出发的：新起点一填，它就自相矛盾了（摘要还写着
             「从东区餐厅到图书馆」）。收掉，并如实说是收掉了 ——
             但起点本来就等于这个点时不收，那还是同一条路。 */
          const stale = routeOnMap() && cur !== b.spot.name;
          if (stale) {
            if (typeof clearRoute === "function") clearRoute();
            if (badge) badge.hidden = true;
            const dEl = document.getElementById("dest");
            if (dEl) {
              dEl.value = "";
              dEl.dispatchEvent(new Event("input", { bubbles: true }));
            }
          }
          return "记下了，起点是「" + b.spot.name + "」。"
            + (stale ? "刚才那条路线我收起来了，接下来去哪儿？" : "要去哪儿？说个名字就行。");
        }
        if (b.kind === "many") {
          setOptions(b.list.map(function (p) { return { label: p.name, say: "我在" + p.name }; }));
          return "「" + b.word + "」有好几处：" + spotNames(b.list)
            + "。你在哪一处？点一下，我把它记成起点。";
        }
        if (b.kind === "here") return "好，你就在图上那个蓝点那儿。要去哪儿，说个名字。";
        /* 「我在北门 / 我在校门口」：图上没这个点，但不要答成「没有这个地方」
*/
        if (b.kind === "none") {
          const special = notMappedAnswer(w);
          if (special) return special;
        }
      }
    }

    /* 「走过去要多久」里的「过去」是方向词，不是地名 —— 落到 ⑤ 会答
       「地图上没有『过去』这个地方」。它问的是还剩多少路，和「还有多远」同一支。 */
    if (/^(?:我)?(?:现在)?(?:走过去|过去|到那儿|到那里|到那)(?:要|得|需要)?(?:走)?(?:多久|多长时间|几分钟|多远)/.test(q)) {
      return progressAnswer();
    }

    // ⑤ 单点：导航到 Y / 去 Y / Y 怎么走
    const mt = q.match(/^(?:导航到|导航|带我去|带我到|领我去|帮我到|我要去|我要|我想去|我想|我去|去|到|回|走|走去|前往)\s*(.+?)$/)
      || q.match(/^(.+?)\s*(?:怎么走|怎么去|怎样走|咋走|如何走|怎么过去|往哪走|往哪儿走|朝哪走)$/);
    if (mt) {
      let word = stripDestTail(mt[1]);
      /* 「我现在去食堂怎么走」会走到这条：前面还挂着「我现在去」。
         那串不是地名，剥掉再查 —— 否则会答「地图上没有「我现在去食堂」」。 */
      word = word.replace(/^(?:那)?(?:我|我们)?(?:现在|这就|马上|该|应该)?(?:要|想|打算|准备)?(?:去|到|往|回)/, "");
      if (word && !/^哪|什么/.test(word)) {
        const b = isHere(word) ? { kind: "here" } : resolveSpot(word);
        if (b.kind === "one") return await doNavigate("", b.spot.name);
        if (b.kind === "offmap") return offMapAnswer(b.name);
        if (b.kind === "many") {
          setOptions(b.list.map(function (p) { return { label: p.name, say: p.name }; }));
          return "「" + b.word + "」有好几处：" + spotNames(b.list) + "。你要去哪一处？";
        }
        if (b.kind === "here") return "你就在这儿。想去哪儿，说个点位名？";
        if (b.kind === "none") {
          const tt = await coursesAnswer(q);
          if (tt) return tt;
          const food = await foodAnswer(q);
          if (food) return food;
          const off = await offTopicAnswer(q);
          if (off) return off;
          return unknownPlaceAnswer(word);
        }
      }
    }

    // ⑥ 「X 在哪」：只把地图移过去，不画路线
    const mw = q.match(/^(.{2,14}?)\s*(?:在哪儿|在哪里|在什么地方|在哪个位置|位置在哪|在哪)$/);
    if (mw) {
      const word = stripDestTail(mw[1]);
      const b = resolveSpot(word);
      if (b.kind === "offmap") return offMapAnswer(b.name);
      if (b.kind === "one") {
        const moved = focusSpot(b.spot);
        return "「" + b.spot.name + "」" + (moved ? "在这儿，地图已经移过去了。" : "在这儿，我指了指地图。")
          + "要我带你走过去，就说「去" + b.spot.name + "」。";
      }
      if (b.kind === "many") {
        setOptions(b.list.map(function (p) { return { label: p.name, say: p.name }; }));
        return "「" + b.word + "」有好几处：" + spotNames(b.list) + "。你想找哪一处？";
      }
      if (b.kind === "none") return unknownPlaceAnswer(word);
    }

    /* ⑥.5 放大 / 缩小 / 全图：手上有东西、戴手套的时候，说一句比捏屏幕省事。
       只认这几个整句 —— 「放大一点」和「去放大的食堂」必须分得开。 */
    if (/^(?:再)?(?:放大|放大一点|放大一些|放大点儿)$/.test(q)) return zoomBy(1);
    if (/^(?:再)?(?:缩小|缩小一点|缩小一些|缩小点儿)$/.test(q)) return zoomBy(-1);
    if (/^(?:看|回到|显示|切到)?(?:全图|校园全图|整张图|整张地图)$/.test(q)) return zoomAll();

    /* ⑦ 当前路线 / 走到哪了 / 还有多久到
       「还有多久到」「快到了吗」这类要读**实时进度**（walkState.walked），
         不能拿全程当剩余 —— 人走了一半再问，答「268 米」等于没答。
       「还有多久下课」不是问路线：带课/考试的一律放过，交给拒答那条。
*/
    const askLeft = /走到哪(?:儿|里)?了|还有多远|还要走多久|还要多久|还剩多远|还有多久(?:才)?(?:能)?到|还要多久(?:才)?(?:能)?到|多久能到|走过去(?:要)?多久|过去要多久|快到了?(?:吗|没)|(?:我)?到(?:目的地|地方)?了?(?:吗|没)|到哪儿了/.test(q)
      && !/上课|下课|放假|开学|考试|几点/.test(q);
    if (askLeft) return progressAnswer();

    /* 「当前路线」问的是**哪条路**（起终点 + 全程），不是还剩多少 ——
       这两件事分开答，不要把「还剩 384 米」当成对「当前路线」的回答。
*/
    if (/(现在|当前).{0,2}(路线|起点|终点)|起点终点/.test(q)) return currentRoute();

    // ⑧ 清单类：「食堂」「那食堂呢」「有几个食堂」「学校有什么」
    const listed = listAnswer(q);
    if (listed) return listed;

    // ⑧.1 只报一个类名（「食堂」「宿舍」）：给清单，不画路线
    if (TYPE_WORDS[q]) {
      const r = typeListAnswer(q);
      if (r) return r;
    }

    /* ⑧.2 「学校有游泳馆吗」：这是在问有没有，不是让画路线。
       放在这里而不是前面：「有几个食堂」「学校有什么」得先被清单接住，
         而且这一支不匹配时要能落到兜底，不能把后面的分支全吃掉。
       这句会被 ⑨ 当成「去游泳馆」直接画一条线 —— 答非所问。
*/
    const mHave = q.match(/^(?:学校|校内)?(?:里面?)?(?:有没有|有木有|有)(?!几|多少|哪些|什么|啥|哪)(.{2,12}?)(?:吗|么|嘛)?$/);
    if (mHave) {
      const word = stripDestTail(mHave[1]);
      const b = resolveSpot(word);
      if (b.kind === "offmap") return offMapAnswer(b.name);
      if (b.kind === "one") {
        setOptions([{ label: "去" + b.spot.name, say: "去" + b.spot.name }]);
        return "有，「" + b.spot.name + "」在图上这儿。要我带你过去就说一声。";
      }
      if (b.kind === "many") {
        const r = typeListAnswer(b.word || word);
        if (r) return r;
      }
      /* 既不是地名、也不像地名（「有区别吗」）：别硬接，交给兜底 */
      if (looksLikePlace(word)) return unknownPlaceAnswer(word);
      return null;
    }

    /* ⑨ 只喊了一个点位名（「图书馆」「东区餐厅」）：当成「我要去这儿」。
       必须卡住问句词与长度：不然「图书馆几点关门」会被 findPlace 的包含匹配
         抓成目的地，把一句提问变成一次导航（错得很难看出来）。
*/
    if (q.length <= 8 && !/[几什么怎么哪吗呢多少]/.test(q)) {
      const bare = resolveSpot(q);
      if (bare.kind === "offmap") return offMapAnswer(bare.name);
      if (bare.kind === "one") return await doNavigate("", bare.spot.name);
    }

    return null;
  }

  /* ======================= 五、问答（全部本地，不调模型） ======================= */

  /* 这个面板的边界就是「地图」两个字：路线、食堂、天气。
     学习 / 课表 / 情绪 / 办事流程一律不接 —— 那些在别的页面有正经入口，
     在这儿用一句「这个我答不了」打发，比让模型硬答一段更像样。

     为什么直接不调模型：地图点位一共 40 多个，模型没见过这些名字，让它答
       只会编（「东区7号楼」这种不存在的点它也能一本正经排一条路线）。本地
       判断虽然朴素，但答得出就是真答得出，答不出就明确说答不出。
*/

  /* 手册速查：先在手册里找原话，找到就照着说一句并标出处，找不到才转介。
     这一步是「答不了」和「答得出」的分界 —— 47 篇语料就在后端，
     只回一句「去学业规划问」等于把已经有的东西藏起来。

     够不够贴用两个条件卡住：
       ① 分数过线（0.55）。只看分数时，「保研要什么条件」会命中
          《奖助学金与评优》（0.44）—— 语料里没有保研，硬答就是编。
       ② 问句里的**三字词**要出现在命中篇名里。用三字而不是两字：
          「校园卡」两字切出「校园」，会跟《校园一卡通充值指南》混上，
          而那一篇讲的是充值，不是补办。
     两条都过才答；否则返回 null，走转介那条老路（带 ?q= 去手册问答）。 */
  function docTerms(q) {
    const s = String(q || "").replace(/[^\u4e00-\u9fa5A-Za-z0-9]/g, "");
    const out = [];
    for (let i = 0; i + 3 <= s.length; i++) out.push(s.slice(i, i + 3));
    return out;
  }

  /* 问句开头的那个名词才是话题：「休学要什么材料」的话题是「休学」，
     不是「什么材料」。截到第一个虚词/动词为止 —— 拿整句去比篇名永远对不上，
     而只比任意三字词又会让「校园卡」跟《校园一卡通充值指南》混上。 */
  /* 停用字里带上评价词（难 / 累 / 值 / 贵）：语音里问完一件事常顺手加一句
     评价，「转专业难吗」的话题是「转专业」，不是「转专业难」——
     留着那个「难」字，篇名一辈子对不上，手里明明有《转专业申请流程》。 */
  const DOC_STOP = "怎么什么哪几多如何要想能可是的了在有去问说你我他她们和与或吗呢吧啊呀就还都也被把给让对从到用做弄搞查找时间材料流程手续规定丢掉没坏破该需电话号码地址位置费用价格条件标准难易累烦值贵";
  function docHead(q) {
    /* 动词开头的问法要先剥掉动词，否则「补办校园卡」的话题会变成「补办」，
       然后命中《学生证补办流程》—— 那是另一件事。 */
    const s = String(q || "").replace(/^(请问|我想问|想问一下|问一下|帮我|麻烦)/, "")
      /* 句首的人称要剥掉再取话题：「我校园卡丢了怎么办」的话题是「校园卡」，
         不剥的话第一个字就撞上停用字「我」，话题变空，退回三字词比对 ——
         而「校园」正好能把《学生证补办流程》蒙进来，答成另一件事。 */
      .replace(/^(?:我|俺|你|他|她)(?:的)?/, "")
      .replace(/^(补办|办理|报名|申请|查询|领取|缴纳|预约|借用)/, "")
      .replace(/[^\u4e00-\u9fa5A-Za-z0-9]/g, "");
    let i = 0;
    while (i < s.length && DOC_STOP.indexOf(s.charAt(i)) < 0) i++;
    return s.slice(0, i);
  }

  /* 叫法不同的同一个东西：学生说「医务室」，手册里写「校医院」；
     说「快递站」，手册里写「快递」。只在原文对不上时用别名 ——
     先认原词，否则「一卡通」会被换成「校园卡」，反而错过
     《校园一卡通充值指南》。 */
  const DOC_ALIAS = { "医务室": "校医院", "校医": "校医院", "卫生院": "校医院",
    "饭卡": "校园卡", "水卡": "校园卡", "快递站": "快递", "驿站": "快递", "菜鸟": "快递",
    /* 「挂科」在手册里的叫法是「重修」—— 语料没有一篇叫《挂科怎么办》，
       但《新教务系统-重修申请》就是这件事的答案。 */
    "挂科": "重修" };

  function clipDoc(t) {
    const s = String(t || "").replace(/\s+/g, " ").trim();
    if (s.length <= 116) return s;
    const cut = s.slice(0, 116);
    const i = Math.max(cut.lastIndexOf("。"), cut.lastIndexOf("；"));
    return i >= 50 ? cut.slice(0, i + 1) : cut + "…";
  }

  async function docsLookup(q) {
    if (typeof api !== "function") return null;
    let res = null;
    try {
      res = await api("/planner/docs/search?q=" + encodeURIComponent(q) + "&limit=3");
    } catch (e) {
      return null;
    }
    const hits = (res && res.hits) || [];
    if (!hits.length) return null;
    const terms = docTerms(q);
    const head = docHead(q);
    /* 问时间就要真给一个钟点：命中块里没有「8:00」这种，说明这一块不是开放时间表。 */
    const wantClock = /几点|时间|开门|关门|开放|营业|闭馆/.test(q);
    const wantWhen = /什么时候|几月|哪天|几号|哪周|多久|时间/.test(q);
    let best = null;
    for (let i = 0; i < hits.length; i++) {
      const h = hits[i];
      if (!h || !h.text) continue;
      if (Number(h.score) < 0.55) continue;
      /* 语料里有些篇目专门写「这一页没写什么」。那种段落答不了问题，
         换下一条 —— 直接把「我们没写清楚」念给用户，比不答还糟。 */
      if (/没写|未收录|没有写|这一页只给|没采集|没有采集|给不出数字/.test(h.text)) continue;
      /* 篇名 + 小节一起比：奖学金那篇的篇名是《奖助学金与评优》，
         里面根本没有「奖学金」三个字，但小节名「国家奖学金」有。 */
      const src = String(h.source || "") + " " + String(h.section || "");
      /* 有话题名词就以它为准（要求出现在篇名里）；没有才退回三字词。 */
      const alias = DOC_ALIAS[head] || "";
      let ok = head.length >= 2
        ? (src.indexOf(head) >= 0 || (!!alias && src.indexOf(alias) >= 0))
        : terms.some(function (t) { return src.indexOf(t) >= 0; });
      /* 问「什么时候」时再放一条窄路：篇名对不上、但正文里既有话题词又有日期，
         而且分数够高 —— 《奖助学金与评优》的「说明」小节就属于这种，
         它写了「9—10 月评审」，而小节名是「说明」。 */
      if (!ok && wantWhen && head.length >= 2 && Number(h.score) >= 0.6
        && h.text.indexOf(head) >= 0
        && /(\d+\s*月|\d+\s*日|\d{1,2}[:：]\d{2}|每年|学期)/.test(h.text)) {
        ok = true;
      }
      if (!ok) continue;
      if (wantClock && !/\d{1,2}[:：]\d{2}/.test(h.text)) continue;
      /* 问「能借几本」就要有数字：语料里没写数量的篇目，
         念一段《读者须知》的处罚条款不如直接说没查到。 */
      if (/几本|几册|多少本|借几/.test(q) && !/\d+\s*[本册]/.test(h.text)) continue;
      /* 问钱就要有金额：《图书馆读者须知》里通篇讲阅览规则，也有「超期」
         两个字，但一个数字都没有 —— 念一段行为规范顶账，不如说没查到。 */
      if (/多少钱|费用|罚款|收费|价格/.test(q)
        && !/\d+\s*(元|块|毛)|罚款|免费|不收费/.test(h.text)) continue;
      /* 「校园网怎么连」命中的是《密码找回》—— 篇名对得上，答的却是另一件事。
         问句里那个动作词（连 / 充值 / 报名…）必须出现在正文里。 */
      const act = (q.match(/怎么(连|上网|用|充|报|申请|办理|预约|借|查|找回|补办|报销)/) || [])[1];
      if (act && h.text.indexOf(act) < 0) continue;
      best = h;
      break;
    }
    if (!best) return null;
    const body = clipDoc(best.text);
    setOptions([{ label: "去学业规划看全文",
      href: "plan.html?q=" + encodeURIComponent(q) }]);
    return "《" + (best.source || "学校手册") + "》里写的：" + body
      + (body.length < String(best.text || "").length ? " 点下面这颗按钮能看全文。" : "");
  }

  /* topic 是「这是哪一类问题」，page 是「该去哪个页面」——
     两者分开写，否则会拼出「「学业规划」里的手册问答的问题」这种套娃。
     顺序按「人先想到哪一类」排：情绪在最前，否则「睡不着怎么办」会被
     「怎么办」三个字判成办事流程，把人送去手册页。 */
  const OFF_TOPIC = [
    { re: /情绪|心情|焦虑|难过|压力|抑郁|测评|心理|失眠|睡不好|睡不着|烦躁|孤独|崩溃|难受|想哭|不开心|emo|找人聊|倾诉|好累|太累|累死|心累|疲惫|撑不住|扛不住|想家|想爸妈|想妈妈|想爸爸|失恋|分手|吵架|闹矛盾|被骂|挨骂|考砸|考差|没考好|考崩/,
      topic: "情绪", page: "情绪陪伴" },
    /* 教务与学习：这些在手册里都有原文（学籍、考试、转专业、保研），
       判断题只有「手册里有没有」一条，答不了就带人去查，不编。 */
    { re: /课表|几节课|上课|下课|课程|考试|补考|重修|复习|作业|学分|绩点|选课|成绩|分数|论文|答辩|教材|老师|四六级|四级|六级|转专业|保研|考研|推免|学籍|学位|毕业|实习|竞赛|大创|空教室|自习|辅修|缓考|挂科|重修|休学|退学|复学|选修|选什么课|体育课|扣分|平时分|考勤|点名/,
      topic: "课表和学习", page: "学业规划" },
    { re: /手册|规定|流程|怎么办|办理|补办|挂失|请假|休学|复学|退学|报销|医保|保险|奖学金|助学金|贷款|缴费|学费|住宿费|证明|盖章|成绩单|在读证明|报到证|三方协议|申请|手续|户口|档案|处分|评优|资助|体检|疫苗|充值|校园卡|一卡通|水卡|电卡|银行卡/,
      topic: "学校规定和办事流程", page: "学业规划（手册问答）" },
    /* 开放/营业时间这类，地图页没有这份数据（食堂时间也不采集），
       不编一个数字，指到有手册的地方去。 */
    { re: /几点(开门|关门|闭馆|打烊|营业)|(开门|关门|开放|营业|闭馆)时间/,
      topic: "开放和营业时间", page: "学业规划（手册问答）" },
    /* 校历、宿舍作息这些在手册里有原文（47 篇里带校历与作息），
       小Y 手里没有这份数据，落兜底会变成「我没听明白」——
       那是把问题听错的意思，比指错路更糟。 */
    { re: /放假|开学|校历|报到|寒假|暑假|考试周|门禁|熄灯|热水|快递|驿站|校园网|宽带|网络|空调|电费|水费|宿舍|床位|换寝|走读|校车|打印|洗衣|洗澡|澡堂|浴室|开水房|吹风机|军训|体测|外卖|保卫处|辅导员|勤工|志愿|社团|借书|能借|借几本|续借|超期|罚款|讲座|招聘|班车|时刻表|还开着|开着吗|开了吗|关了吗|打烊|营业吗|校医院|医务室|校医|值班电话|联系电话|服务电话/,
      topic: "校历、作息和校园服务", page: "学业规划（手册问答）" }
  ];

  async function offTopicAnswer(q) {
    for (let i = 0; i < OFF_TOPIC.length; i++) {
      if (OFF_TOPIC[i].re.test(q)) {
        /* 光说「去学业规划看更准」，人还得自己找入口、再把问题打一遍。
           胶囊点一下就走，问题也一起带过去（学业规划页读 ?q= 预填）。 */
        const pageName = OFF_TOPIC[i].page.split("（")[0];
        const go = GO_PAGES.filter(function (g) { return g.name === pageName; })[0];
        const carry = !!go && go.href === "plan.html" && q.length <= 120;
        /* 先查手册：查得到就直接照原文答，查不到才转介。 */
        if (pageName === "学业规划") {
          const doc = await docsLookup(q);
          if (doc) return doc;
        }
        setOptions([go
          ? { label: carry ? "去学业规划问这句" : "去" + pageName,
              href: carry ? go.href + "?q=" + encodeURIComponent(q) : go.href }
          : { label: "去" + pageName, say: "去" + pageName }]);
        if (pageName === "情绪陪伴") {
          return "这类话我答不好，陪你聊还是「情绪陪伴」那边更合适 —— "
            + "那边能一直聊，也能记心情、做测评。";
        }
        return OFF_TOPIC[i].topic + "这类，我这儿没有资料，答了就是编 —— 去「"
          + pageName + "」问，"
          + (carry ? "这句话我替你带过去，点下面那颗按钮，再按发送就有答案。"
            : "手册原文和出处都在那边给。");
      }
    }
    return null;
  }

  /* 操作类问题问的是「在哪儿点」，答案既不在手册里，也不该推给模型。
     每条给一句最短路径 + 一颗去对应页的胶囊；没有对应页的（换主题在顶栏）
     就只说路径，不硬塞一颗点了也到不了的按钮。
     排在手势与地名之前：「怎么改密码」落到「不认识这个地名」最伤人。 */
  const HOW_TO = [
    /* 「帮我排一下今天的计划」是**要办事**，不是问怎么操作：
       排计划要读课表和空闲时段，只有学业规划页做得到 —— 把原话带过去。 */
    { re: /(帮我|给我|替我).{0,4}(排|安排|规划|计划)|排(一下|个)?.{0,4}(计划|安排)|(今天|明天|这周).{0,6}(怎么安排|安排一下|计划一下)/,
      page: "学业规划", href: "plan.html", carry: true,
      text: "这种要按你的课表和空闲时段排，得在「学业规划」里做 —— 这句话我替你带过去，点一下发送就出安排。" },
    { re: /(改|换|修改|重置|忘记).{0,3}密码|密码.{0,3}(忘了|怎么改|在哪改)/,
      page: "我的", href: "account.html",
      text: "改密码在「我的」：点「密码」，填原密码和两次新密码。原密码忘了，就在登录页点「忘记密码」，用邮箱验证码重设。" },
    { re: /退出登录|登出|切换账号|换个账号/,
      page: "我的", href: "account.html",
      text: "退出登录在「我的」页最下面，点「退出登录」。要换账号也是先退再登。" },
    { re: /反馈|意见反馈|提意见|提个?建议|写建议|投诉|报个?bug|报错/,
      page: "反馈", href: "feedback.html",
      text: "问题和建议在「反馈」页提，写完能看到处理进度；管理员回复后这里也会显示。" },
    { re: /换主题|换个?配色|主题模式|夜间模式|深色模式|黑暗模式|护眼模式|白天模式/,
      page: "", href: "",
      text: "换配色点顶栏右边那个圆形按钮，浅色 / 黑夜 / 护眼三档轮换。也可以直接跟我说「换成夜间模式」「护眼模式」。" },
    { re: /导入课表|课表导入|导入.{0,6}(excel|csv|表格|文件)/,
      page: "时间表", href: "planner.html",
      text: "导入在「时间表」页顶部的「导入」：选 Excel 或 CSV，先看解析预览，确认没问题再写进课表。" },
    { re: /(删|删除|取消|退).{0,4}(一?节|门)?课|把这节课?删了|课.{0,6}(删|取消)/,
      page: "时间表", href: "planner.html",
      text: "删课在「时间表」：点开那节课的卡片，上面有删除。删之前看清周次 —— 只删一节还是整门课都删，别把一学期的课一次清掉。" },
    { re: /(加|添加|新增|新建).{0,4}(一?节)?课|加一门课|手动加课/,
      page: "时间表", href: "planner.html",
      text: "加课点「时间表」里的空白格，填课名、周次和节次。图省事就直说「周三第五节加一门高等数学」。" },
    /* 闹钟不糊弄：本页设不了真闹钟，先说清楚，再给能落地的那条路。 */
    { re: /定个?闹钟|设个?闹钟|闹钟/,
      page: "待办", href: "todo.html",
      text: "真会响的闹钟得用手机自带的，我这边设不了。要记「几点该做什么」，就写进待办：点上截止时间，到点待办页会标出来。" },
    { re: /(删|删除|清空).{0,4}待办/,
      page: "待办", href: "todo.html",
      text: "待办页每条右边有删除：勾掉是「做完」，删除是「不要了」，删完 6 秒内还能撤销。" },
    { re: /(看|查|打开|翻|瞧瞧).{0,4}(我的)?待办|待办.{0,3}(在哪|怎么看|在哪看)/,
      page: "待办", href: "todo.html",
      text: "待办在「待办」页：首页右上角或底栏都能进。没做的列在上面，过期会标出来；点一行就能改。" },
    { re: /(记|加|添加|新增).{0,4}待办|提醒我|(帮我|给我)?记一下|记下来|记个事|记一件事|记一件|存一下/,
      page: "待办", href: "todo.html",
      text: "记待办去「待办」页点「新增」，填标题和截止日；在待办页里直接说「加一条待办：周五交实验报告」我也能替你填。" },
    { re: /绑(定)?邮箱|邮箱怎么(绑|设置|改)/,
      page: "我的", href: "account.html",
      text: "绑邮箱在「我的」：点「邮箱」，填地址收验证码。绑了才能用「忘记密码」自己重设。" },
    { re: /改昵称|昵称怎么改|改个?名字/,
      page: "我的", href: "account.html",
      text: "改昵称在「我的」：点「昵称」，两到十二个字，改完保存。" },
    { re: /注销账号|删除账号|销号|把账号删了/,
      page: "我的", href: "account.html",
      text: "注销在「我的」页最下面。注销会连课表、待办、情绪记录一起删掉，且不能恢复 —— 想清楚再点。" }
  ];

  function howToAnswer(q) {
    for (let i = 0; i < HOW_TO.length; i++) {
      const h = HOW_TO[i];
      if (!h.re.test(q)) continue;
      if (h.href) {
        /* carry：目标页读 ?q= 预填（目前只有学业规划），把原话捎过去，
           省掉「点进页面再把问题打一遍」这一步。 */
        const href = h.carry && q.length <= 120
          ? h.href + "?q=" + encodeURIComponent(q) : h.href;
        setOptions([{ label: h.carry ? "去学业规划排一下" : "去" + h.page, href: href }]);
      }
      return h.text;
    }
    return null;
  }

  /* 失物：公告板是真数据，问「有没有人捡到 X」不该只回一句「去失物招领」。
     只查**已审核 + 还在找**的拾获启事（和公告板默认口径一致）；
     词表外退中心词，认不出就请人补一个具体的词，不瞎搜。 */
  const LOST_WORDS = ["校园卡", "饭卡", "水卡", "学生证", "身份证", "银行卡", "钥匙",
    "手机", "耳机", "雨伞", "伞", "钱包", "书包", "电脑", "平板", "眼镜",
    "水杯", "充电宝", "手表", "外套", "教材", "书", "证件", "U盘"];

  async function lostAsk(q) {
    if (typeof api !== "function") return null;
    /* 失物招领那一页有自己的搜索框和发布动作，交给 pageSkill 更准。 */
    if (pageOf() === "lostfound") return null;
    const asks = /(有没有|有人|谁).{0,8}(捡|拾|找到)|(捡到|拾到).{0,6}(吗|么|没)/;
    const lost = /我.{0,5}(丢|不见|落|找不到)|丢了/;
    const found = /我(刚|今天|昨天)?(捡|拾)到/;
    if (!asks.test(q) && !lost.test(q) && !found.test(q)) return null;
    /* 「校园卡丢了怎么补办」问的是手续，不是公告板 —— 交给转介，
       否则会把一句办事咨询答成「没人捡到」。 */
    if (lost.test(q) && /补办|挂失|怎么|如何|流程|手续|办理/.test(q)) return null;

    /* 「我捡到一副耳机」是在说要发布，不是打听 —— 别把人推进搜索结果里。 */
    if (found.test(q) && !/有没有|有人|谁/.test(q)) {
      setOptions([{ label: "去发拾获启事", href: "lostfound.html" }]);
      return "捡到东西发一条拾获启事最快：写清捡到什么、在哪儿捡的，失主看到会来认领。";
    }

    let word = "";
    for (let i = 0; i < LOST_WORDS.length; i++) {
      if (q.indexOf(LOST_WORDS[i]) >= 0) { word = LOST_WORDS[i]; break; }
    }
    if (!word) {
      setOptions([{ label: "去失物招领", href: "lostfound.html" }]);
      return "丢了什么？说具体一点（校园卡 / 钥匙 / 耳机 / 伞），我去公告板上替你查。";
    }

    let items = null;
    try {
      items = await api("/lostfound?kind=found&status=open&q=" + encodeURIComponent(word));
    } catch (e) {
      items = null;
    }
    if (!Array.isArray(items)) {
      setOptions([{ label: "去失物招领", href: "lostfound.html" }]);
      return "公告板这会儿读不到（可能没登录或网络断了）—— 去「失物招领」页搜「" + word + "」更稳。";
    }
    if (!items.length) {
      setOptions([{ label: "去发寻物启事", href: "lostfound.html" }]);
      /* 打听「有没有人捡到」的人未必自己丢了东西（也可能是替室友问），
         措辞别替他认定「你丢了」。 */
      return "公告板上暂时没有「" + word + "」的拾获启事。"
        + (asks.test(q) && !lost.test(q)
          ? "还没人发的话，可以发一条寻物启事：写清什么、在哪丢的，捡到的人看到会联系你。"
          : "丢了就发一条寻物启事：写清什么、在哪丢的，捡到的人看到会联系你。");
    }
    const top = items.slice(0, 2).map(function (it) {
      const day = String(it.createdAt || "").slice(5, 10);
      return "「" + (it.title || word) + "」" + (it.place ? "（" + it.place + "）" : "")
        + (day ? "，" + day + " 发的" : "");
    });
    setOptions([{ label: "去失物招领", href: "lostfound.html" }]);
    return "公告板上 " + (items.length > 2 ? "有 " + items.length + " 条，前两条是" : "有一条")
      + top.join("；") + "。点开能看到怎么联系，认领先在公告板里申请。";
  }

  function rawWeather() {
    const el = document.getElementById("weather-text");
    let t = el ? el.textContent.replace(/\s+/g, " ").trim() : "";
    /* 只有地图页有 #weather-text；首页（以及任何挂「今天」卡的页）天气在
       `.today-wx` 这个 chip 上。小Y 每页都在，只认地图页那个 id 时，
       在首页问天气永远答「没取到」——而屏幕右上角正显示着「多云 17℃」。 */
    if (!t || /正在获取|正在取|暂时拿不到/.test(t)) {
      const chip = document.querySelector(".today-wx");
      const s = chip ? chip.textContent.replace(/\s+/g, " ").trim() : "";
      if (s) t = s;
    }
    /* 页面还没画出来（刚打开就问）时读 weather.js 的 5 分钟缓存：
       只读、不发请求，取不到就算了，由上层说「没取到」。 */
    if (!t || /正在获取|正在取|暂时拿不到/.test(t)) {
      if (typeof wxCacheGet === "function") {
        const code = (typeof CONFIG !== "undefined" && CONFIG.CITY_ADCODE) || "350100";
        let hit = null;
        try { hit = wxCacheGet(code); } catch (e) { hit = null; }
        const lv = hit && hit.live;
        if (lv && (lv.temperature || lv.weather)) {
          t = [lv.city || "", lv.weather || "",
            lv.temperature ? lv.temperature + "℃" : ""].filter(Boolean).join(" ");
        }
      }
    }
    return t;
  }

  /* 天气直接读页面上那张卡（同一个数据源，不重复请求）。
     卡片格式是「福州市 阴 20℃ · 建议…」，直接念很像播报，
     所以拆开重组成人话：地点 + 天气 + 度数 + 建议。

     用一条**整串必须完全匹配**的正则拆卡片时，
       拆不下来会返回 `temp: null` 并继续往下走，于是小Y 会念出
       「现在，null 度，没下雨」——页面上实际有温度，回答里却是 null。
       现在改成：**找不到「数字 + ℃」就当没取到**（返回 null，让上层说
       「天气这会儿没取到」），绝不带着 null 往下拼句子。
       顺带放宽了拆分方式：天气词缺一个（「福州市 22℃」）也能读。
*/
  function weatherInfo() {
    const raw = rawWeather();
    if (!raw || /正在获取|正在取/.test(raw)) return null;
    if (/暂时拿不到/.test(raw)) return null;
    const t = raw.match(/(-?\d+)\s*℃/);
    if (!t || t.index === undefined) return null;
    const head = raw.slice(0, t.index).trim();                 // 「福州市 阴」
    const tip = raw.slice(t.index + t[0].length).replace(/^[\s·]+/, "").trim();
    const parts = head.split(/\s+/).filter(Boolean);
    // 两段以上才敢认定第一段是城市；只有一段时当成天气词，不再主观猜测
    const city = parts.length > 1 ? parts[0] : "";
    const weather = parts.length > 1 ? parts.slice(1).join(" ") : (parts[0] || "");
    const temp = Number(t[1]);
    if (!isFinite(temp)) return null;
    return { raw: raw, city: city, weather: weather, temp: temp, tip: tip };
  }

  function pad2(n) { return (n < 10 ? "0" : "") + n; }

  /* 明天 / 后天的预报：weather.js 取的本来就是 3 天，只是地图页只画了今天。
     这里读它 5 分钟内的缓存（只读，不发请求）—— 取不到就说取不到，
     绝不拿「今天」的数据冒充明天。 */
  function forecastFor(offset) {
    if (typeof wxCacheGet !== "function") return null;
    const code = (typeof CONFIG !== "undefined" && CONFIG.CITY_ADCODE) || "350100";
    let hit = null;
    try { hit = wxCacheGet(code); } catch (e) { return null; }
    const fc = (hit && hit.live && Array.isArray(hit.live.forecast)) ? hit.live.forecast : null;
    if (!fc || !fc.length) return null;
    const d = new Date();
    d.setDate(d.getDate() + offset);
    const key = d.getFullYear() + "-" + pad2(d.getMonth() + 1) + "-" + pad2(d.getDate());
    for (let i = 0; i < fc.length; i++) {
      if (String(fc[i].date || "").slice(0, 10) === key) return fc[i];
    }
    return null;
  }

  function weatherAnswer(q) {
    if (!/天气|下雨|带伞|气温|冷不冷|热不热|多少度|几度|晒不晒|空气|闷不闷|潮不潮/.test(q)) return null;

    /* 明天 / 后天走预报那条路：卡片上只有实况，硬拿今天的天气答明天，
       是最容易被当场戳穿的一种错。 */
    const off = /后天/.test(q) ? 2 : /明天|明日/.test(q) ? 1 : 0;
    if (off) {
      const label = off === 2 ? "后天" : "明天";
      const f = forecastFor(off);
      if (!f) {
        const w = weatherInfo();
        return (w ? "我这儿只有今天的实况：" + (w.city || "") + w.weather + "，" + w.temp + " 度。"
          : "天气这会儿没取到。")
          + label + "的预报我这会儿没拿到，页面上那条天气只放了今天。";
      }
      const sky = f.dayweather || "多云";
      const lo = Math.round(Number(f.nighttemp));
      const hi = Math.round(Number(f.daytemp));
      const span = (isNaN(lo) || isNaN(hi)) ? ""
        : "，" + Math.min(lo, hi) + " 到 " + Math.max(lo, hi) + " 度";
      const wet = /雨|雪|雷|冰雹/.test(sky);
      if (/带伞|雨伞|下雨|淋/.test(q)) {
        return wet
          ? "要带。" + label + sky + span + "。"
          : label + sky + span + "，没雨，带不带都行。";
      }
      return label + sky + span + "。" + (wet ? "有雨，伞带上。" : "");
    }

    const w = weatherInfo();
    if (!w) return "天气这会儿没取到。抬头看看窗外，比我准。";
    const rain = /雨|雪|雷|冰雹/.test(w.weather);
    const askUmbrella = /带伞|下雨|雨伞/.test(q);

    if (askUmbrella) {
      return rain
        ? "要带。" + (w.city || "这会儿") + "正" + w.weather + "，" + w.temp + " 度，别淋着。"
        : "现在" + w.weather + "，" + w.temp + " 度，没下雨，带不带都行。";
    }
    /* 卡片上的建议前半句会把「今天阴天，气温 22℃」再重复一遍，念出来像播报稿。
       只留「建议」之后那半句 —— 事实部分本项目上面已经说过了。
*/
    const tip = String(w.tip || "").replace(/^[\s\S]*?建议/, "建议");
    return (w.city ? w.city + "这会儿" : "这会儿") + w.weather + "，" + w.temp + " 度。"
      + tip;
  }

  function foodSpots() {
    return spots().filter(p => p.type === "food");
  }

  /* 食堂页上「当前真有的东西」：进了某个食堂就是档口，没进就是食堂列表。
     从 DOM 读而不是调接口 —— 小Y 与页面看的是同一份数据，不会出现
     「页面说 7 家、我报 5 家」这种对不上的情况。 */
  function canteenItems() {
    const stalls = Array.prototype.slice.call(document.querySelectorAll(".stall"))
      .map(function (el) {
        const n = el.querySelector(".stall-name");
        const m = el.querySelector(".stall-meta");
        return {
          name: n ? (n.textContent || "").trim() : "",
          meta: m ? (m.textContent || "").trim() : "",
        };
      })
      .filter(function (x) { return x.name; });
    if (stalls.length) return { kind: "stall", items: stalls };

    const cards = Array.prototype.slice.call(
      document.querySelectorAll(".canteen-card, .cw-card, .cw-feature"));
    const list = cards.map(function (el) {
      const n = el.querySelector(".cc-name, .cw-name, .cw-card-name");
      const c = el.querySelector(".cc-count, .cw-card-count, .cw-meta");
      return {
        name: n ? (n.textContent || "").trim() : "",
        meta: c ? (c.textContent || "").replace(/\s+/g, " ").trim() : "",
        href: el.getAttribute("href") || "",
      };
    }).filter(function (x) { return x.name; });
    return { kind: "canteen", items: list };
  }

  /* 「帮我随便选一家吃的」不是没听懂 —— 是把选择交出来了。
     食堂页按当前这一层/这个食堂的档口挑；其它页交给 foodAnswer 按定位挑最近吃处。 */
  let canteenPickIdx = 0;
  function canteenPickAnswer(q) {
    const wantPick = /随便|你定|你选|你帮我(选|挑)|帮我(选|挑)|挑一家|选一家|来一家|推荐一家|哪家好|换一家|换一个|再换/.test(q);
    const wantList = /有什么|有哪些|都有啥|啥好吃|几(家|个|层)|看看/.test(q);
    if (!wantPick && !wantList) return null;
    const got = canteenItems();
    if (!got.items.length) return null;

    if (wantPick) {
      const i = canteenPickIdx % got.items.length;
      canteenPickIdx += 1;
      const one = got.items[i];
      const tail = got.kind === "stall"
        ? "点开卡片能看它在哪个窗口。不想吃这个就说「换一家」。"
        : "说「带我去" + one.name + "」，我给你画路线。";
      setOptions(got.kind === "stall"
        ? [{ label: "换一家", say: "换一家" }]
        : [{ label: "带我去" + one.name, say: "带我去" + one.name }]);
      return "就这家：「" + one.name + "」" + (one.meta && !/待补充/.test(one.meta) ? "（" + one.meta + "）" : "")
        + "。" + tail;
    }

    /* 点名了某一个（「东区餐厅有什么」）：别回一句「一共 5 个食堂」——
       人家问的就是那一家。报它的档口数，给一颗直接进去的胶囊。 */
    const named = got.items.filter(function (x) { return q.indexOf(x.name) >= 0; })[0];
    if (named) {
      setOptions([named.href
        ? { label: "进去看", href: named.href }
        : { label: "帮我选一家", say: "帮我随便选一家吃的" }]);
      return "「" + named.name + "」" + (named.meta ? "：" + named.meta : "")
        + (got.kind === "canteen" ? "。点「进去看」能看到具体窗口。" : "");
    }

    const names = got.items.map(function (x) { return x.name; });
    const head = got.kind === "stall"
      ? "这一层今天有 " + names.length + " 家："
      : "一共 " + names.length + " 个食堂：";
    const shown = names.slice(0, 8).join("、") + (names.length > 8 ? " 等" : "");
    setOptions([{ label: "帮我选一家", say: "帮我随便选一家吃的" }]);
    return head + shown + "。不知道吃哪家就说「帮我选一家」，我替你挑。";
  }

  /* 「想吃什么」这种不给具体店名的问法：报出所有吃处，让用户挑一家。
     「带我去吃早饭」是祈使句，不是让系统报菜名 —— 那种直接挑最近的画线；
       只有「早饭有什么」这类真在问清单的，才列五家。
*/
  let foodPickIdx = 0;
  async function foodAnswer(q) {
    const meal = /早饭|午饭|晚饭|夜宵|宵夜|早餐|午餐|晚餐|吃饭|干饭/.test(q);
    /* 「哪个食堂近」和「最近的食堂」是同一件事，只是语序不同：
       只认「最近的」时，前一句会掉到兜底去。 */
    const nearAsk = /(哪个|哪家).{0,4}(食堂|餐厅).{0,3}近|(食堂|餐厅).{0,4}(哪个|哪家).{0,2}近|最近的?(食堂|餐厅)/.test(q);
    /* 「帮我随便选一家吃的」把选择权交出来了，不是问「有哪些」。
       原先只认「吃什么 / 哪家」，这句会一路掉到兜底「没听懂」。 */
    const wantPick = /随便|你定|你选|帮我(选|挑)|挑一家|选一家|来一家|推荐一家|哪家好|换一家|换一个|再换|你建议|建议我/.test(q);
    if (!meal && !wantPick && !nearAsk
      && !/(想|要)?吃(点|些)?(什么|啥|点啥|饭|东西|哪家)|有什么?吃|吃啥|能吃什么|饿了|去哪吃|哪有好吃的|好吃的|好吃/.test(q)) return null;
    const list = foodSpots();
    if (!list.length) return null;

    if (wantPick) {
      const me = await myPos();
      const ranked = list.map(function (p) {
        return { p: p, d: me && me.pos ? Math.round(metersBetween(me.pos, [p.lng, p.lat])) : null };
      });
      if (me && me.pos) ranked.sort(function (a, b) { return a.d - b.d; });
      const one = ranked[foodPickIdx % ranked.length];
      foodPickIdx += 1;
      setOptions([{ label: "带我去" + one.p.name, say: "带我去" + one.p.name }]);
      return "就这家：「" + one.p.name + "」"
        + (one.d != null ? "，" + distPhrase(one.d) : "")
        + "。点一下就走；不想这个就说「换一家」。";
    }

    if ((meal || nearAsk) && (nearAsk || !/有什么|有哪些|啥|哪家|几个|几处/.test(q))) {
      const me = await myPos();
      if (me && me.pos) {
        const best = list.map(function (p) {
          return { p: p, d: metersBetween(me.pos, [p.lng, p.lat]) };
        }).sort(function (a, b) { return a.d - b.d; })[0];
        /* 走的是和「最近的食堂」同一条路：按定位挑，就从定位出发 */
        return await doNavigate("", best.p.name, { fromHere: true });
      }
      /* 定位拿不到：不编一个「最近的」，往下走清单，让用户自己挑 */
    }

    rememberList("food", list.map(function (p) { return p.name; }));
    setOptions(list.map(function (p) { return { label: p.name, say: "去" + p.name }; }));
    const head = /好吃|哪家好/.test(q)
      ? "口味我不敢替你做主，校内一共 " + list.length + " 处吃处："
      : "校内一共 " + list.length + " 处吃处：";
    return head + spotNames(list) + "。"
      + "点一个，或者说「去" + list[0].name + "」这样的，我直接给你画路线。";
  }

  /* 「我要去上课」：没说楼名，但这句话在导航页能办一半 —— 问一句楼名，
     比一句「去学业规划」把人推走有用；课表那边的课程卡片本来就能把终点带过来。 */
  function goingToClassAnswer(q) {
    if (!/^(?:我)?(?:现在|马上|这就|一会儿|等会儿|等下)?(?:要|该|得)?去上课(?:了|啦|啊)?$/.test(q)) return null;
    return "上课的楼我能带你 —— 说楼名就行（「知行楼」「正德楼」我都认得）。"
      + "也可以回课表点一下课程卡片，终点会直接带过来。";
  }

  /* 「食堂人多吗 / 要排队吗」：这份数据不采集，也不该编一句「现在人不多」。
     说清楚没有数据；食堂再给一条不冒险的常识（饭点人多），别的场所就只说实话。 */
  function queueAnswer(q) {
    if (!/排队|人多|拥挤|挤不挤|等多久|满不满/.test(q)) return null;
    const food = /食堂|餐厅|饭堂|打饭|吃饭/.test(q);
    if (food) {
      return "排队和人多人少，我这儿没有数据 —— 地图只看得到位置，看不到队有多长。"
        + "饭点前后人最多，早去十几分钟通常松快些。";
    }
    return "人多不多、要不要排队，我这儿没有数据，不乱猜。";
  }

  /* 「太远了」：不是新指令，是对刚画那条路的反馈。
     报出图上真实的里程，再给两条出路 —— 不要只回一句「哦」。
*/
  function tooFarAnswer(q) {
    if (!/^(?:太|好|有点|挺|真|怪)?远(?:了|啦|啊|吧|的)?$/.test(q)) return null;
    const meta = document.querySelector("#route-steps .route-meta");
    const m = meta && meta.textContent.match(/全程\s*(\d+)\s*米\s*·\s*约\s*(\d+)\s*分钟/);
    if (!m) {
      setOptions([{ label: "最近的食堂", say: "最近的食堂" }]);
      return "还没画路线呢。嫌远就说个类名，比如「最近的食堂」，我按你的位置挑个近的。";
    }
    setOptions([
      { label: "最近的食堂", say: "最近的食堂" },
      { label: "清除路线", say: "清除路线" }
    ]);
    return "这段 " + m[1] + " 米，走 " + m[2] + " 分钟 —— 是不算近。"
      + "要换近一点的就问「最近的食堂」；不想去了说「清除路线」。";
  }

  /* 「随便 / 不知道去哪」：不是没说话，是把选择交给用户了。
     回一句「这个我接不住」等于把球又踢回去 —— 挑一个最近的吃处，
     给一颗「就去这儿」的胶囊，人点一下就上路。
*/
  async function undecidedAnswer(q) {
    if (!/^(?:随便|都行|都可以|你定|你决定|你看着办|听你的|无所谓|不知道(?:去哪|去哪儿|去哪里))[吧呀啊]?$/.test(q)) return null;
    const list = foodSpots();
    if (!list.length) return null;
    const me = await myPos();
    if (!me || !me.pos) {
      setOptions([
        { label: "最近的食堂", say: "最近的食堂" },
        { label: "去图书馆", say: "去图书馆" }
      ]);
      return "那我先问一句：是去吃饭，还是去自习？点一个，或者直接说个地方。";
    }
    const one = list.map(function (p) {
      return { p: p, d: Math.round(metersBetween(me.pos, [p.lng, p.lat])) };
    }).sort(function (a, b) { return a.d - b.d; })[0];
    setOptions([{ label: "去" + one.p.name, say: "去" + one.p.name }]);
    return "那我替你挑个近的：「" + one.p.name + "」，" + distPhrase(one.d)
      + "。点一下就走；不想吃这个，就说「最近的食堂」。";
  }

  /* ---------- 清单类问法 ----------
     「有几个食堂」「食堂都有哪些」「那宿舍呢」：答案本来就在 spots() 里，
     不用模型也不用查手册。只认「食堂」两个字时，多一个字就掉到兜底
     答「这个我接不住」—— 而这恰恰是新生最常问的一句。
*/

  /* 上一轮报过的清单，用来接「换一家 / 还有别的吗」。
     只留最近一份、两轮内有效：更早的清单已经从屏幕上滚走了，接它等于主观猜测。
*/
  let lastList = null;      // { type, names, idx, turn }
  const TYPE_LABEL = { food: "食堂", dorm: "宿舍", teaching: "教学楼", other: "其他" };

  function rememberList(type, names) {
    const list = (names || []).filter(Boolean);
    if (!list.length) return;
    lastList = { type: type, names: list, idx: 0, turn: turn };
  }

  function nextOfList() {
    if (!lastList || turn - lastList.turn > 2) {
      return "我这儿没有可换的清单。先说「食堂有哪些」，我再一家一家报给你。";
    }
    if (lastList.names.length <= 1) {
      return "「" + (TYPE_LABEL[lastList.type] || "这") + "」就这一处，没别的可换了。";
    }
    lastList.idx = (lastList.idx + 1) % lastList.names.length;
    lastList.turn = turn;          // 续一轮，「再换一个」还能接着换
    const name = lastList.names[lastList.idx];
    setOptions([{ label: "去" + name, say: "去" + name }]);
    return "那就换「" + name + "」—— 点一下我带你去。";
  }

  function typeListAnswer(word) {
    const tk = TYPE_WORDS[word];
    if (!tk) return null;
    const list = spots().filter(function (p) { return p.type === tk; });
    if (!list.length) return "「" + word + "」这类点图上没有。";
    rememberList(tk, list.map(function (p) { return p.name; }));
    setOptions(list.map(function (p) { return { label: p.name, say: "去" + p.name }; }));
    /* 内部标签叫「食堂餐饮」，说出来别扭 —— 削掉多出来的后缀，不另造名字 */
    return "「" + String(word).replace(/餐饮$/, "") + "」有 " + list.length + " 处："
      + spotNames(list) + "。点一个，或者直接说名字，我带你走。";
  }

  /* 「学校有什么 / 都有哪些地方」：给一张图上总览。
     数字全部现算 —— 换点位数据不用回来改文案。
*/
  function overviewAnswer() {
    const total = spots().length;
    if (!total) return "点位还没铺上地图，等它出来再问我。";
    const c = poiCounts();
    const parts = [];
    if (c.teaching) parts.push(c.teaching + " 栋教学楼");
    if (c.dorm) parts.push(c.dorm + " 处宿舍");
    if (c.food) parts.push(c.food + " 个餐厅");
    const other = spots().filter(function (p) { return p.type === "other"; })
      .map(function (p) { return p.name; });
    let s = "图上一共 " + total + " 个点：" + parts.join("、");
    if (other.length) s += "，还有" + other.join("、");
    return s + "。想看哪一类说「食堂有哪些」，想去哪儿直接说名字。";
  }

  /* 一类清单的几种真实问法。必须整句锚定：
     「食堂在哪」是问位置、「食堂怎么走」是要路线，都不能掉进清单里。 */
  const LIST_RE = [
    /* 那食堂呢 / 宿舍呢 —— 承接上一句换一类 */
    /^(?:那|那么|还有|另外)?(食堂|餐厅|饭堂|吃的|宿舍|寝室|教学楼|教室)(?:呢|呐)$/,
    /* 食堂有哪些 / 食堂都有什么 / 食堂有几处 / 食堂有什么吃的 */
    /^(?:学校|校内)?(?:的)?(食堂|餐厅|饭堂|吃的|宿舍|寝室|教学楼|教室)(?:都有哪些|都有什么|有哪些|都有啥|有什么|有几处|有几个|一共有几个|有多少)(?:吃的|好吃的|饭菜)?$/,
    /* 有几个食堂 / 有多少处宿舍 / 几栋教学楼 */
    /^(?:学校|校内)?(?:一共|总共)?(?:有)?(几|多少)(?:个|处|栋|家|座)?(食堂|餐厅|饭堂|宿舍|寝室|教学楼|教室)$/,
    /* 学校有什么 / 校内都有哪些地方 */
    /^(?:学校|校内|咱们学校|我们学校)(?:里|内)?(?:都)?(?:有)?(?:什么|啥|哪些)(?:地方|设施)?$/
  ];

  function listAnswer(q) {
    const t = String(q || "").replace(/[？?。！!，,、\s]+/g, "");
    for (let i = 0; i < LIST_RE.length; i++) {
      const m = t.match(LIST_RE[i]);
      if (!m) continue;
      if (i === 3) return overviewAnswer();
      const word = (i === 2) ? m[2] : m[1];
      const r = typeListAnswer(word);
      if (r) return r;
    }
    return null;
  }

  /* 接上一轮的话。只处理三种**确实指向前一轮**的问法：
       ① 路线已经在图上，问距离/时长
       ② 换一家 / 还有别的吗
       ③ 那食堂呢 / 那图书馆呢
     判据要紧 —— 接错一句比不接更让人困惑。 */
  function contextAnswer(q) {
    const t = String(q || "").replace(/[？?。！!，,、\s]+/g, "").replace(/[呢呐]$/, "");

    /* ① 「多远 / 多久」：读图上的摘要，不重画。没画过就说没画过。 */
    if (/^(?:那|那么)?(?:一共|总共)?(?:有)?(?:多远了?|多远|多长|多久|多长时间|几分钟|远不远|近不近|要走多久|还要多久)$/.test(t)) {
      return currentRoute();
    }

    // ② 换一家：接上一轮那份清单
    if (/^(?:换一家|换一个|换一处|换家|再来一家|还有别的吗|还有其他的吗|别的呢|其他呢|还有吗)$/.test(t)) {
      return nextOfList();
    }

    /* ③ 「那东区餐厅呢 / 那操场呢」：指一下那个点。类目（那食堂呢）在清单那层
       就答掉了，走不到这儿。只写五个名字时，「那东区餐厅呢」直接掉兜底。
*/
    const ms = t.match(/^(?:那|那么|还有|另外)(.{2,14})$/);
    if (ms) {
      const w = stripDestTail(ms[1]);
      const one = resolveSpot(w);
      if (one.kind === "offmap") return offMapAnswer(one.name);
      if (one.kind === "one") {
        setOptions([{ label: "去" + one.spot.name, say: "去" + one.spot.name }]);
        return "「" + one.spot.name + "」在这儿。要我带你过去吗？";
      }
      if (one.kind === "many") {
        setOptions(one.list.map(function (p) { return { label: p.name, say: "去" + p.name }; }));
        return "「" + one.word + "」有好几处：" + spotNames(one.list) + "。你说的是哪一处？";
      }
    }
    return null;
  }

  /* 寒暄。地图页的寒暄只回一句就够，别扯成闲聊 —— 人的主任务是把路走对。 */
  /* 问「你能干什么」的回答。**单独一个函数**：这条文案被两条正则共用
     （「你能干什么」和「有什么功能」），写在数组里就要维护两份，
     改一处漏一处时，问候语和胶囊会对不上。 */
  function capabilityAnswer() {
    setOptions([
      { label: "去东区餐厅", say: "去东区餐厅" },
      { label: "我在哪", say: "我在哪" },
      { label: "最近的食堂", say: "最近的食堂" },
      { label: "今天天气", say: "今天天气怎么样" }
    ]);
    /* 能干什么按**用户想干的事**分类，每类给一句能照着说的例子：
       只念一句「我会四件事」，听完还是不知道开口该说什么。
       想更细的，下一句说「详细点」还有一份更全的（见 SMALL_TALK）。
       只列**真做得到**的：课表、成绩、心情在别的页面，这里得说清。
*/
    /* 有地图的页面上，九成的问题都是指路，按「想干的事」分类列全。
       没有地图的页面上不能这么答：人在主页问「你能干什么」，最想听的是
       「今天有几节课、有哪些待办」，先讲一堆路线等于答的是另一个页面。
       这一页先说自己，再一句把指路交代清楚（要点开地图页才画得出来）。 */
    if (!hasMap()) {
      const pg = pageOf();
      return "我在「" + (PAGE_NAME[pg] || "这一页") + "」能帮你两件事："
        + "一是这一页自己的事 —— " + (PAGE_CAN[pg] || "换到别的页、看天气") + "；"
        + "二是指路 —— 说「从图书馆到东区餐厅」，我把你送去地图页，"
        + "路线、多少米、几分钟都在那边给，找地方、路上怎么走、哪家食堂能去也在那边问。"
        + "想听这一页怎么用，说「这页能干什么」；下面也可以直接点一个试试。";
    }
    return "我在导航页能帮你这些："
      + "① 带路 —— 「从图书馆到东区餐厅」「带我去吃早饭」，路线直接画在图上，还报多少米、几分钟；"
      + "② 找地方 —— 「游泳馆在哪」「最近的操场」「图书馆和游泳馆哪个近」；"
      + "③ 路上 —— 「还有多久到」「走反了」「现在往哪走」；"
      + "④ 吃 —— 「食堂随便推荐一家」「食堂有什么好吃的」；"
      + "⑤ 天气和位置 —— 「今天天气怎么样」「我在哪」；"
      + "⑥ 手指一下也行 —— 在地图上点个位置，我就从那儿帮你算路"
      + "（不用站在那儿，也不用先定位）。"
      + "想听更细的就说「详细点」；下面也可以直接点一个试试。";
  }

  const SMALL_TALK = [
    { re: /^(你好|您好|hi|hello|嗨|哈喽|喂|喂喂|在吗|在不在|你在吗|你在不在|你在嘛|小Y在吗)[!！。~～\s]*$/i,
      r: () => GREET[dayPart()] + "。我在，要去哪儿？" },
    /* 「早上好」这类只打招呼、不问事的话，回一句同款问候就行；
       掉进兜底会变成「我没听明白」，而人只是问了个好。 */
    { re: /^(早上好|早安|早啊|中午好|下午好|晚上好)[!！。~～\s]*$/,
      r: () => GREET[dayPart()] + "。我在，有什么要办的？" },
    /* 点歌、点笑话：这类我确实不会，别装听不懂，也别硬编一个冷笑话。 */
    { re: /^(讲个?笑话|说个?笑话|来个?段子|唱首歌|唱一个|唱两句|好无聊|无聊死了?)[!！。~～\s]*$/,
      r: () => pick(["笑话我讲不好，容易冷场。问我点实在的 —— 今天几节课、附近哪能吃饭，我都答得上。",
        "唱歌就算了，怕你关面板。要不我陪你把今天的课和待办过一遍？"]) },
    { re: /谢谢|谢了|感谢|thx|thanks/i,
      r: () => pick(["不客气，路上慢点。", "客气啦，找不到再喊我。", "不用谢，认路这事交给我。"]) },
    /* 「你能听见我说话吗」：语音场景里最常见的自检句 —— 用户对着话筒说完一句、
       不确定是否被接收。这不是提问内容，答「听得见」比答「没听明白」有用；
       浏览器不支持语音时照实说明，避免用户对着一只不可用的麦克风反复尝试。 */
    { re: /能(听|听见|听到|听懂).{0,5}(我|说话|吗|么)|听见(了|我)?吗|听到了吗|听得见吗|听得清吗|听得到吗|麦克风.{0,5}(好用|能用|正常|开|没开)/,
      r: () => (canSTT
        ? "听得见。你说的话会先显示在状态条上，认错了直接在输入框里改字就行。"
        : "这个浏览器没给语音识别，我只能接文字 —— 打字问，答案一样。") },
    /* 没听清就重念一遍，用户不必重新组织问题。原文照旧，不改写 ——
       改写过的版本和刚才听的对不上，反而更让人怀疑。 */
    /* 「再来一遍」在地图页也可能是「重画路线」，所以只在上一条回答还在时
       接成重听；没有上一答就返回 null，让地图那支去解释。 */
    { re: /^(?:你)?再?来(?:一)?(?:遍|次)$/, r: () => lastReply },
    /* 一条正则收全「重听」的十来种说法：语音用户不会只用一个词。
       「刚才那句没听清」必须整句锚定 —— 只写 `没听清` 时，
       「听不清老师讲课」也会进来重念上一条。 */
    { ctl: 1, re: /^(?:(?:刚才|刚刚|上面|上一条|上一句|前面)(?:那个|那句|那条|这个|这句)?)?(?:你|帮我|给我)?(?:能|可以|麻烦)?(?:再)?(?:说|念|讲|读|重复)(?:一|一?遍|一次|一下)(?:刚才|上面|上一条的?)?(?:那个|那句|那条|这条|话)?(?:吗|么)?[吧啊呀]?[。！!~～\s]*$|^(?:你)?刚(?:才)?说(?:的)?(?:是什么|什么|啥)[？?。！!]*$|^(?:我)?(?:刚才|刚刚)?(?:那句|这个|这句|这条)?(?:话)?(?:没听清|听不清|没听见|没听明白|没听懂)(?:楚|白)?[吧啊呀]?[。！!~～\s]*$/,
      r: () => {
        /* 会问「没听清」的人是在听 —— 朗读被关掉时顺便打开
           否则「重念一遍」只会在屏幕上再写一遍，用户还是听不见。
*/
        if (lastReply) voiceOn = true;
        return lastReply
          || "还没说到可重念的一句。你问一句，我答完再念 —— 课表、待办、路线都行。";
      } },
    /* 「你刚说几点」：不是重听整段，只想知道刚才那个数字。
       上一条回答里往往有一串课表和待办，整段重念一遍，人还得自己找。 */
    { re: /^(?:你)?刚(?:才)?(?:说|念|讲)的?(?:是)?(?:几|什么)点(?:了|钟)?[？?。！!]*$|^(?:刚才|刚刚|上一条)(?:说|念)的?(?:是)?(?:几|什么)点/,
      r: () => {
        const m = String(lastReply || "").match(/(\d{1,2})[:：](\d{2})/);
        if (m) return "刚说的是 " + Number(m[1]) + " 点"
          + (Number(m[2]) ? " " + Number(m[2]) + " 分" : "") + "。";
        const m2 = String(lastReply || "").match(/(?:上午|早上|中午|下午|晚上|凌晨)?[零〇一二两三四五六七八九十\d]{1,3}\s*点\s*(?:半|一刻|三刻|[零〇一二两三四五六七八九十\d]{1,3}\s*分?)?/);
        if (m2) return "刚说的是 " + String(m2[0]).replace(/\s+/g, "") + "。";
        return "上一条里没报具体时间 —— 你是想问哪件事的时间？";
      } },
    /* 「算了 / 不用了」：人自己结束话题，别硬塞一个兜底问句 */
    { ctl: 1, re: /^(?:算了|没事了|不用了|不问了|就这些|就这样)(?:(?:算了|没事了|不用了|不问了|谢谢|谢了))*$/,
      r: () => pick(["行，那就先这样。要带路随时叫我。", "好，我在这儿，想起来再问。"]) },
    /* 「我走了 / 先回了」：收线，不再追问「要去哪儿」。
       必须整句锚定 —— 「我走了多久了」是在问时长，不能答拜拜。
*/
    { re: /^(?:那)?(?:我)?(?:先|就)?(?:走了|走啦|回去(?:了|啦)|回宿舍了)[啊呀哦。！!~～\s]*$/,
      r: () => pick(["好，路上小心。", "行，慢点走。有事再喊我。"]) },
    /* 一句「好 / 嗯 / 知道了」是应一声，不是在提问。
       这类若掉进兜底，回一句「这个我接不住 —— 我在导航页只认路…」
       人实际只是点了个头，却像被拒了一次。有路线时顺便把「回去」教给用户。
*/
    { re: /^(?:(?:好|行|嗯|恩|哦|噢|可以|收到|知道了|明白了|懂|了解|ok|okay)(?:的|嘞|哒|吧|啊|呀|了)?[。！!~～\s]*)+$/i,
      r: () => (routeOnMap()
        ? pick(["好，路上小心。想回来就说「回去」，我按原路给你画。",
          "嗯，慢点走。要回来喊我一声就行。"])
        : pick(["嗯，我在。说个地方就带你走。", "好，我在这儿。想去哪儿？"])) },
    /* 让人等一下：这时候不能追一句「要去哪儿」 */
    { ctl: 1, re: /^(?:等等|等一等|等一下|稍等一下|稍等|慢着|别急)[吧呀啊。！!~～\s]*$/,
      r: () => "好，不急，我在这儿。" },
    /* 嫌吵就让嘴闭上 —— 关掉本页朗读，这一句本身也不许念出来。
       只关这一次会话，不写 localStorage：那是「我的 → 语音朗读」的开关，
       一次口头命令不该把别的页面一起改掉。
*/
    { ctl: 1, re: /^(?:你)?(?:先)?(?:别|不用|不要|甭)(?:念|读|说)(?:了|啦)?[。！!~～\s]*$/,
      r: () => { voiceOn = false; muteNext = true; return "好，不念了。想听就说「念给我听」。"; } },
    /* 「停」是朗读时最先想起来的词。只停这一条，不动朗读开关 ——
       关掉之后下一条就哑了，人还得再说一次「念给我听」。 */
    { ctl: 1, re: /^(?:先)?(?:停|停一下|停一停|停止|安静|安静点|闭嘴)[吧啊呀。！!~～\s]*$/,
      r: () => { stopSpeak(); muteNext = true; return "好，停了。要听就说「念给我听」。"; } },
    /* 「停一下，我还有问题」：停是为了接着说，回一句「你说」并把麦打开。 */
    { ctl: 1, re: /^(?:先)?(?:停|停一下|等一?下)[，,、\s]*(?:我)?(?:还)?(?:有|要)(?:个|一个)?(?:问题|事|话说)/,
      /* 不在这里开麦：此刻 busy 还是 true，startListen 会被自己挡回来。
         这一句若是用嘴问的，答完 finishSpeak 会照常续听。 */
      r: () => { stopSpeak(); return "好，你说。"; } },
    { ctl: 1, re: /^(?:你)?(?:念给我听|读一下|读给我听|打开朗读|开始念|你念吧)[。！!~～\s]*$/,
      r: () => { voiceOn = true; return "好，我接着念。"; } },
    /* 连着听：答完自动开麦。嫌它一直亮着（在图书馆、旁边有人说话）就关掉，
       关掉之后每句仍要点一次话筒 —— 不是把语音功能一起关了。
       叫法有三种：连着听 / 连续听 / 连续对话（「我的」页那个开关叫「连续对话」），
       混着说的人不少（「关掉连续听」就是两种叫法的拼接），三个都收。 */
    { ctl: 1, re: /^(?:关(?:掉)?|别|不用|不要|不需要)(?:(?:连着|连续)?听|接听|连续对话)(?:了|啦)?[。！!~～\s]*$/,
      r: () => { setAuto(false); return "好，我答完就停。要接着听就说「继续听」。"; } },
    { ctl: 1, re: /^(?:(?:继续|接着)(?:听|连着听)|(?:打开|开启|恢复)(?:连续(?:对话|收听|听)|连着听))[。！!~～\s]*$/,
      r: () => { setAuto(true); return "好，答完我接着听。"; } },
    /* 语速：老人、风大的路上都嫌快。改的是下一句的 rate，不是这一句。 */
    { ctl: 1, re: /^(?:(?:你)?(?:再)?(?:说|念|讲)慢(?:一)?(?:点|点儿|些)|(?:再)?慢(?:一)?(?:点|点儿|些)(?:(?:说|念|讲)(?:话)?)?)[。！!~～\s]*$/,
      r: () => { setRate(0.86); return "好，我说慢点。"; } },
    /* 「快点」不收：那多半是催走路，不是催朗读；必须有「说 / 念 / 讲」。 */
    { ctl: 1, re: /^(?:(?:你)?(?:再)?(?:说|念|讲)快(?:一)?(?:点|点儿|些)|(?:再)?快(?:一)?(?:点|点儿|些)(?:说|念|讲)(?:话)?)[。！!~～\s]*$/,
      r: () => { setRate(1.12); return "好，我快一点。"; } },
    { ctl: 1, re: /^(?:把)?(?:语速|速度)(?:调|放)?慢(?:一)?(?:点|点儿|些)?[。！!~～\s]*$/,
      r: () => { setRate(0.86); return "好，我说慢点。"; } },
    { ctl: 1, re: /^(?:把)?(?:语速|速度)(?:调|放)?快(?:一)?(?:点|点儿|些)?[。！!~～\s]*$/,
      r: () => { setRate(1.12); return "好，我快一点。"; } },
    /* 恢复到跟音色走的那档：试过慢速之后想回去，不能只能靠刷新 */
    { ctl: 1, re: /^(?:恢复|回到)?(?:原来|默认)(?:的)?(?:语速|速度)[。！!~～\s]*$/,
      r: () => { setRate(0); return "好，用原来的速度。"; } },
    /* 音量：「大点声」和「慢点」是两个维度 —— 听不清可能是太小，也可能太快。
       两档各管各的，别把「大声点」实现成放慢。 */
    { ctl: 1, re: /^(?:你)?(?:声音|说|讲)?(?:再|稍微)?(?:大|响)(?:一)?(?:点|点儿|些)?(?:声|声音)?(?:一)?(?:点|点儿|些)?(?:说话|说)?[。！!~～\s]*$/,
      r: () => { setVol(voiceVol + 0.25); return "好，我大点声。"; } },
    { ctl: 1, re: /^(?:你)?(?:声音|说|讲)?(?:再|稍微)?小(?:一)?(?:点|点儿|些)?(?:声|声音)?(?:一)?(?:点|点儿|些)?(?:说话|说)?[。！!~～\s]*$/,
      r: () => { setVol(voiceVol - 0.25); return "好，我小点声。"; } },
    { ctl: 1, re: /^(?:你)?(?:声音|音量)?(?:太|有点)?(?:大|响)(?:了|啦)[。！!~～\s]*$/,
      r: () => { setVol(voiceVol - 0.25); return "好，我小点声。"; } },
    /* 「声音太小了 / 说话声太小」是抱怨听不见，要**调大**。
       和「太大了」方向相反，但都带「声音」，只看形容词会接错 —— 两条分开写。 */
    { ctl: 1, re: /^(?:你)?(?:说话|讲话)?(?:的)?(?:声音|嗓门|音量)?(?:太|有点|好|很)小(?:了|啦|点|点儿)[。！!~～\s]*$/,
      r: () => { setVol(voiceVol + 0.25); return "好，我大点声。"; } },
    /* 「语速太快了 / 说得太快」：说的是朗读速度，不是走路速度。
       必须带「语速 / 速度 / 说 / 念 / 讲」，光说「太快了」可能是催路。 */
    { ctl: 1, re: /^(?:你)?(?:说话|说|语速|速度|念|读)(?:得|的)?(?:太|有点|好|很)快(?:了|啦)[。！!~～\s]*$/,
      r: () => { setRate(0.86); return "好，我说慢点。"; } },
    { ctl: 1, re: /^(?:你)?(?:说话|说|语速|速度|念|读)(?:得|的)?(?:太|有点|好|很)慢(?:了|啦)[。！!~～\s]*$/,
      r: () => { setRate(1.12); return "好，我快一点。"; } },
    { ctl: 1, re: /^(?:你)?(?:恢复|回到)?(?:原来|默认)(?:的)?(?:音量|声音大小)[。！!~～\s]*$/,
      r: () => { setVol(1); return "好，音量回到最大。"; } },
    /* 「你说话呀 / 怎么不说话」：不是提问，是在等回应 —— 回一句「我在」比起
       重复能力清单更贴合当下。 */
    { ctl: 1, re: /^(?:你)?(?:说话|说|吭声|出声)(?:呀|啊|呢)?[。！!~～\s]*$|怎么不说话|你咋不(?:说话|出声)/,
      r: () => "我在。就是得等你问一句 —— 课表、待办、路线，想听哪个？" },
    /* 「怎么没声音」：多半是朗读被关（说过「别念了」或在「我的」里关了）。
       直接打开并说明，别让人以为音箱坏了。 */
    { ctl: 1, re: /怎么(?:没|不出)(?:声音|声)|听不到(?:你|声音)|(?:没|没有)声音了|你(?:哑|坏)了/,
      r: () => { voiceOn = true; return "现在有声音了 —— 刚才朗读是关着的。要一直出声就说「念给我听」。"; } },
    { re: /晚安|睡了|先这样|再见|拜拜|bye/i,
      r: () => pick(["晚安，早点休息。", "好，先这样。要带路随时叫我。", "拜拜，路上注意安全。"]) },
    { re: /你最近|最近怎么样|最近好吗|过得怎么样|在忙什么/,
      r: () => pick(["我挺好的，一直在这儿守着地图。你要去哪儿？",
        "一直候着呢。说个地方，我带你走。"]) },
    /* 「你会什么」：比自系统介绍有用 —— 顺便把四个入口做成胶囊
       人不用想「能问什么」。
*/
    /* 问能力按**结构**匹配，不按整句枚举：枚举只认「能干什么」「你会什么」，
       最常说的「你能干什么」「你能帮我做什么」一条都不中，直接掉兜底 ——
       问能力却收到「这句我没听明白」，比答得简略难看得多。
       认的是：[用户] + 能/会/可以 + [帮系统] + 做/干 + 什么/什么，
       以及「有什么功能 / 能力 / 用处」。
*/
    { re: /^(?:请问)?(?:你|您)?(?:都|到底|究竟)?(?:能|会|可以)(?:帮我|给我|为我)?(?:做|干|做点|干点|做些|干些)?(?:什么|啥|哪些事|些什么|点啥|点儿啥)?(?:呢|呀|啊|吗)?[？?！!。~～\s]*$/i,
      r: () => capabilityAnswer() },
    { re: /^(?:请问)?(?:你|您)?(?:有|有些|有哪些|有什么|有什么样的)?(?:什么|啥)?(?:功能|能力|用处|本事)[？?！!。~～\s]*$|^(?:帮助|help|怎么用|怎么使用|使用说明)[？?！!。~～\s]*$/i,
      r: () => capabilityAnswer() },
    /* 「详细点 / 还有呢」：把清单摊开到"每一类能怎么问、以及我不管什么"。
       为什么要单独一条：能力清单写太长，第一次问的人会被淹没；
       写太短又答不上"用户到底行不行"。所以短的先给，想细的再要一层。 */
    { re: /^(?:再)?(?:详细|具体|展开)(?:一?点|一些|说说|讲讲|说|讲)?[。！!~～\s]*$|^还有呢[？?]?$|^就这些[？?]?$/,
      r: () => {
        setOptions([
          { label: "从图书馆到东区餐厅", say: "从图书馆到东区餐厅怎么走" },
          { label: "最近的食堂", say: "最近的食堂" },
          { label: "还有多久到", say: "还有多久到" }
        ]);
        return "细一点说，我能办这些：\n"
          + "· 画路线：「从 A 到 B」「带我去北门」「再画一次」「反过来走」\n"
          + "· 找点位：「X 在哪」「最近的 X」「A 和 B 哪个近」「图书馆远不远」\n"
          + "· 走的过程中：「还有多久到」「走到哪了」「快到了吗」「走反了」「现在往哪走」「有近道吗」\n"
          + "· 报位置：「我在哪」「我在图书馆」（后者会把起点记成图书馆）；"
          + "也可以在地图上点一下某处，我就当你在那儿，从那儿开始算 —— 点错了就说「重新定位」\n"
          + "· 吃的：「食堂随便推荐一家」「有什么好吃的」「换一家」\n"
          + "· 别的：「今天天气怎么样」「这条路线怎么走」「清除路线」\n"
          + "· 说话：可以打字也可以按麦克风说；「别念了」「说慢点」「再念一遍」都听。\n"
          + "课表、成绩、心情这些不归我管 —— 在对应的页面里，别在这儿问，我怕答错。";
      } },
    { re: /你是谁|你叫什么|你是什么|介绍一下你自己|你是干什么的/,
      r: () => "我是小Y，跟着你走 —— 地图页画路线，别的页面能帮你看这一页的事、替你按几下。" },
    { re: /你真(厉害|棒|聪明)|不错啊|厉害了/,
      r: () => "过奖了。认路这活儿，我尽量不含糊。" },
    { re: /(我)?迷路|找不到(路|地方)|不知道在哪|不认识(路|道)|认不得路|找不着(路|北)/,
      r: () => "别急。点一下「定位到我」，图上会出个蓝点；或者告诉我你在哪栋楼旁边，我带你过去。" },
    /* 整句锚定：写成 `到了$` 时，「我手机找不到了」也以「到了」收尾，
       结果丢了手机的人听到一句「到了就好」。 */
    { re: /^(?:我)?(?:已经)?到(?:了|啦)(?:楼下|门口|宿舍|教室|食堂|图书馆|东区|西区)?[。！!~～\s]*$|^到(?:宿舍|教室|食堂|图书馆|楼下|门口|东区|西区)(?:了|啦)[。！!~～\s]*$/,
      /* 没画过路线时说「路线先留着」是句空话 —— 按实际状态说 */
      r: () => {
        const d = (document.getElementById("dest") || {}).value || "";
        return d.trim()
          ? "到了就好。路线先留着，要收起来说一声「清除路线」。"
          : "到了就好。要回去或者去别处，随时叫我。";
      } },
    { re: /无聊|没意思/,
      r: () => "那我陪你走一段？说个地方，我带你去。" },
    { re: /对不起|抱歉|不好意思/,
      r: () => "没事，接着说。" },
    { re: /你是(机器人|ai|AI)|是不是机器人/,
      r: () => "算是个住在页面里的助手吧。路我认得清，别的事不敢乱讲。" }
  ];

  /* 控制类回执（改语速、改音量、开关朗读）不算「一条回答」：
     它们不进 lastReply。否则说完「慢点」再问「再说一遍」，
     重念的会是「好，我说慢点」这句回执，而不是刚才那条真答案。 */
  let ctlTurn = false;
  /* 纠正类（「不是这个」「我说的是明天」）要更新 lastReply ——
     用户接着「再说一遍」时该重念纠正后的答案；但不能覆盖 lastQuestion，
     否则下一次纠正就指向「不是这个」本身了。 */
  let keepQuestion = false;

  function smallTalk(q) {
    for (let i = 0; i < SMALL_TALK.length; i++) {
      if (SMALL_TALK[i].re.test(q)) {
        if (SMALL_TALK[i].ctl) ctlTurn = true;
        return SMALL_TALK[i].r();
      }
    }
    return null;
  }

  /* 对着话筒说完一句「好烦」，收到「这句我没听明白」是最伤人的一次回答。
     地图页不做陪伴（那是情绪陪伴页的事），但可以先接住，再把路指对。
     只收**整句都是情绪**的短句：带「在哪 / 几点 / 怎么」的一律让给正事，
     否则「图书馆在哪，我好烦」会被答成一句安慰，路线反而没了。 */
  function moodAnswer(q) {
    const t = String(q || "").replace(/[，。！!？?、；;~～\s]/g, "");
    if (!t || t.length > 12) return null;
    if (/在哪|怎么|几点|多少|有没有|能不能|可不可以|吗$|么$|呢$/.test(t)) return null;
    if (!/(烦|累|难受|郁闷|焦虑|压力|不想|没劲|崩溃|心情|难过|不开心|孤独|想哭|睡不着|失眠|丧|emo|委屈|生气|害怕)/i.test(t)) return null;
    pendingOptions = [{ label: "去情绪陪伴", href: "emotion.html" }];
    if (/不想(上课|学习|学了|上了)/.test(t)) {
      return "偶尔这样很正常，不用跟自己较劲。「情绪陪伴」那边比我会接话；"
        + "要我带你去走走，或者看看今天还剩什么课，也随时说。";
    }
    return "听着今天不太轻松。想说说的话，「情绪陪伴」页有人接着；"
      + "要是想出去走走，说个地方，我陪你过去。";
  }

  /* 时间类：只回答「现在几点 / 今天几号」，不猜别的 */
  function dateAnswer(q) {
    const d = new Date();
    /* 必须整句匹配：不然「图书馆几点关门」会被当成「现在几点」，
       答一句「现在 9 点 34 分」—— 这是把提问答错了，比不答更糟。
*/
    /* 「帮我看看现在几点」「现在几点了」都收：语音里没人只说三个字，
       总带「帮我 / 看看 / 告诉我」这些壳。 */
    if (/^(?:帮我|帮忙|你|请)?(?:看看|看一下|看下|告诉我|说一下)?(?:现在)?(?:是)?(?:几点了?|现在时间|现在钟点)[？?。！!]*$/.test(q)) {
      const hh = d.getHours();
      const mm = d.getMinutes();
      return "现在 " + hh + " 点" + (mm ? " " + mm + " 分" : "") + "。";
    }
    /* 「几号」也得整句：「我几号放假」问的是校历，不是今天几号。 */
    /* 「今天初几」是农历问法，小Y 只按公历算 —— 直说，别装懂。 */
    if (/初几|农历几号|阴历几号/.test(q)) {
      return "农历我算不了，只认公历：今天是 " + (d.getMonth() + 1) + " 月 " + d.getDate() + " 日。";
    }
    /* 「这个月还剩几天」：月底那几天最常问。 */
    if (/(这个|本|这)月.{0,3}(还剩|还有|剩).{0,3}天/.test(q)) {
      const last = new Date(d.getFullYear(), d.getMonth() + 1, 0).getDate();
      return "这个月还剩 " + (last - d.getDate()) + " 天（到 " + (d.getMonth() + 1) + " 月 " + last + " 日）。";
    }
    if (/(这个|本|这)月.{0,4}(有|一共|总共).{0,3}天/.test(q)) {
      const last = new Date(d.getFullYear(), d.getMonth() + 1, 0).getDate();
      return "这个月 " + last + " 天。";
    }
    if (/^(今天|现在)?(是)?(几号|几月几号|几月几日|什么日子)[？?。！!]*$/.test(q)
      || /(今天|现在)(是)?(几|什么)(号|日)/.test(q)) {
      return "今天是 " + (d.getMonth() + 1) + " 月 " + d.getDate() + " 日，周"
        + "日一二三四五六".charAt(d.getDay()) + "。";
    }
    /* 「明天是周几」：语音里问日程时最常见的说法之一，
       原先只认「今天/现在」，整句就落到兜底。 */
    const wd = q.match(/^(今天|明天|后天|现在)?(是)?(星期几|周几)[？?。！!]*$/);
    if (wd) {
      const step = wd[1] === "明天" ? 1 : (wd[1] === "后天" ? 2 : 0);
      const d2 = new Date(d.getFullYear(), d.getMonth(), d.getDate() + step);
      const head = step === 1 ? "明天" : (step === 2 ? "后天" : "今天");
      return head + "周" + "日一二三四五六".charAt(d2.getDay()) + "。";
    }
    return null;
  }

  /* ---------------- 语音纠正 ----------------
     识别错一个字，用户不会把整句重打一遍，而是说「不对，我说的是东区」。
     听懂这类修正，比让他重问一次省事。只做两种替换 —— 日子和地点；
     其他纠正（「不是这个」）老实回读自己听到的那句，让人确认是哪几个字错了。 */
  let lastQuestion = "";

  async function correctAnswer(q) {
    if (/^(?:我)?(?:刚才|刚刚|上一条|上一个|上一句)(?:问的|说的)(?:是什么|啥|什么)[？?。！!]*$/.test(q)) {
      keepQuestion = true;   // 元问题不是新问题，别把「我刚才问的是什么」记成上一问
      return lastQuestion ? "你刚才问的是「" + lastQuestion + "」。" : "你还没问过呢。";
    }
    /* 「不对 / 你听错了」没有给出正确内容：把自己的识别结果念回去。
       语音场景里十次有九次是转写错了一个词，回读比再猜一次有用。 */
    if (/^(?:不是这个|不是那个|不是这个意思|不是我要的|不是我问的|不对|错了|你听错了|听错了)[。！!~～\s]*$/.test(q)) {
      keepQuestion = true;
      return lastQuestion
        ? "我听到的是「" + lastQuestion + "」，哪个词不对？再说一遍，或者打字改一下。"
        : "我可能听岔了，再说一遍？";
    }
    /* 允许「的是 X」：voiceTidy 会把句首的「我说」当口气词剥掉，
       等到这里只剩「的是东区」，按「说的?是」就一个也对不上。
       「不是我是说明天」也是同一个意思，只是「是」和「说」的顺序换了一下 ——
       只写「(?:说|问|要)?的?是」时，这里会切出「说明天」，后面全对不上。 */
    const m = q.match(/^(?:不对|不是|错了|哎|诶)?[，,、\s]*(?:(?:我)?(?:说|问|要)的?是|(?:我)?(?:就)?是(?:说|问|要))\s*(.+?)[。！!~～\s]*$/);
    if (!m || !lastQuestion) return null;
    /* 进了这一段就说明这是一句纠正，不是新问题：
       无论改得成改不成，都不能拿它覆盖「上一问」。 */
    keepQuestion = true;
    const what = m[1].trim();
    if (!what || what.length > 10) return null;

    const DAYS = "今天|明天|后天|大后天|今早|明早|今晚|明晚|这周|下周|周[一二三四五六日天]|星期[一二三四五六日天]|下周[一二三四五六日天]";
    if (new RegExp("^(?:" + DAYS + ")$").test(what)) {
      let nq = lastQuestion.replace(new RegExp(DAYS, "g"), what);
      if (nq === lastQuestion) nq = what + " " + lastQuestion;
      const again = await answerLocally(nq);
      return "按「" + what + "」——" + again;
    }
    /* 「不对，我问的是教室 / 几点 / 第几节」纠正的是**问的哪一面**，
       不是实体 —— 把上一问里的那一面换掉再问一次。
       「教室」在这里不是地名：按「去教室怎么走」重问会答出一句路线。 */
    if (/^(教室|地点|位置|哪里|哪儿|什么地方)$/.test(what)) {
      let nq = lastQuestion
        .replace(/几点|什么时候|什么时间|第几节/g, "在哪个教室")
        .replace(/在哪(儿|里)?|什么地方|哪个楼/g, "在哪个教室");
      if (!/教室/.test(nq)) nq = lastQuestion + " 在哪个教室";
      const again = await answerLocally(nq);
      return "按「教室」——" + again;
    }
    if (/^(时间|几点|什么时候|什么时间|钟点)$/.test(what)) {
      let nq = lastQuestion
        .replace(/在哪(儿|里)?|什么地方|哪个教室|哪间教室|哪个楼/g, "几点");
      if (!/几点|什么时候|时间/.test(nq)) nq = lastQuestion + " 几点";
      const again = await answerLocally(nq);
      return "按「时间」——" + again;
    }
    /* 地点：只要像个校内点位就按「去 X 怎么走」重问。
       不猜 X 到底是哪个楼 —— 猜错了比不答更远。 */
    if (what.length >= 2 && /(区|楼|馆|厅|场|门|舍|堂|中心|超市|餐厅|食堂|操场|宿舍|园)/.test(what)) {
      const again = await answerLocally("去" + what + "怎么走");
      return "按「" + what + "」——" + again;
    }
    return null;
  }

  /* ---------------- 课表 / 今天要做的事 ----------------

     小Y 挂在每一页，但课表数据在 `planner-core.js` 的模块作用域里
     （`let courses`），面板读不到；`planner-timetable.js` 也没有把课程表
     挂到 window。所以这里走一次**只读**接口，30 秒内复用 ——
     问「今天有课吗」不该每句都发请求，更不能读不到就编一节课出来。
  */
  let ttCache = { at: 0, list: [] };

  function isoOfDate(d) {
    return d.getFullYear() + "-" + pad2(d.getMonth() + 1) + "-" + pad2(d.getDate());
  }

  /** 这一周的周一（本地零点）。 */
  function weekMonday(d) {
    const x = new Date(d.getFullYear(), d.getMonth(), d.getDate());
    x.setDate(x.getDate() - ((x.getDay() + 6) % 7));
    return x;
  }

  /** 整学期课程（第 1 周 ~ 最后一周）；读不到返回 null。
     一次取整学期，是因为「这学期几门课」和「今天有课吗」用的是同一份数据 ——
     分两次取会出现「今天有课、学期 0 门」这种自相矛盾。 */
  async function timetableList() {
    if (Date.now() - ttCache.at < 30000) return ttCache.list;
    if (typeof api !== "function") return null;
    let start, end;
    if (typeof semRange === "function") {
      const sem = semRange();
      start = sem.start;
      end = sem.end;
    } else if (typeof semesterStart === "function") {
      /* 规划页之外没有 semRange（它跟 planner-core 一起加载）。
         这里按同一个锚点自己算：开学第 1 周周一 + 整学期周数。 */
      const mon = semesterStart();
      const weeks = (typeof SEM_WEEKS_AFTER === "number" ? SEM_WEEKS_AFTER + 1 : 20);
      const last = new Date(mon.getFullYear(), mon.getMonth(), mon.getDate() + weeks * 7 - 1);
      start = isoOfDate(mon);
      end = isoOfDate(last);
    } else {
      const mon = weekMonday(new Date());
      const last = new Date(mon.getFullYear(), mon.getMonth(), mon.getDate() + 13);
      start = isoOfDate(mon);
      end = isoOfDate(last);
    }
    try {
      const data = await api("/planner/timetable?start=" + start + "&end=" + end);
      ttCache = { at: Date.now(), list: (data && data.courses) || [] };
      return ttCache.list;
    } catch (e) {
      return null;
    }
  }

  /** 这句在问哪一天；没有日子词返回 null。「周三」在本周已过时说下周。 */
  function dayOfAsk(q) {
    const now = new Date();
    const base = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const shift = (n) => {
      const x = new Date(base);
      x.setDate(x.getDate() + n);
      return x;
    };
    if (/前天/.test(q)) return shift(-2);
    /* 「今早 / 今晚」是今天，「明早 / 明晚」是明天 —— 口语里比「明天早上」
       短得多，也是最常说的一档。不认这几个词，句子会当成没有日子。 */
    if (/明早|明晚|明儿早|明儿晚/.test(q)) return shift(1);
    if (/今早|今儿早|今晚|今儿晚/.test(q)) return base;
    if (/昨天|昨日/.test(q)) return shift(-1);
    if (/后天|后儿|后日/.test(q)) return shift(2);
    if (/明天|明日|明儿/.test(q)) return shift(1);
    if (/今天|今日|今儿/.test(q)) return base;

    /* 「下周」是**前缀**，不是和「周」并列的一整块：写成 (下周|…)?(?:周|…)
       之后「下周三」永远匹配不到那一组（下后面跟的是三，不是周），
       于是「下周三有课吗」被当成本周三 = 今天。 */
    const m = q.match(/(下|这|本|上)?(?:个)?(?:周|星期|礼拜)([一二三四五六日天1-7])/);
    if (!m) return null;
    const ch = m[2];
    /* 「周天」是周日：口语里天和日混着说，indexOf("天") 会返回 -1，
       算出来的日子能偏两天。 */
    const idx = /[1-7]/.test(ch) ? Number(ch) % 7
      : (ch === "天" ? 0 : "日一二三四五六".indexOf(ch));
    const x = weekMonday(base);
    x.setDate(x.getDate() + (idx === 0 ? 6 : idx - 1));
    if (m[1] === "下") x.setDate(x.getDate() + 7);
    else if (m[1] === "上") x.setDate(x.getDate() - 7);
    else if (!m[1] && x < base) x.setDate(x.getDate() + 7);
    return x;
  }

  /* 只换了日子的追问：「那明天呢」「那下周三呢」。返回「明天」「下周三」这类原词；
     别的「那X呢」（那东区餐厅呢）不算 —— 那是地点，交给 contextAnswer。 */
  function followUpDay(q) {
    const t = String(q || "").replace(/[？?。！!，,、\s]+/g, "").replace(/[呢呐]$/, "");
    const m = t.match(/^(?:那|那么)?((?:下|这|本|上)?(?:个)?(?:周|星期|礼拜)[一二三四五六日天1-7]|(?:这|本|下|上)(?:个)?(?:周|礼拜|星期)|明天|后天|昨天|今天)$/);
    return m ? m[1] : null;
  }

  function dayLabel(d) {
    const now = new Date();
    const base = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    /* 两边都归到当天 0 点再比。直接拿 `new Date()` 减 base 时，
       过了中午 12 点就是 0.5 天，Math.round 进位成 1 —— 整个下午和晚上，
       今天都会被念成「明天」。 */
    const day = new Date(d.getFullYear(), d.getMonth(), d.getDate());
    const diff = Math.round((day - base) / 86400000);
    if (diff === 0) return "今天";
    if (diff === 1) return "明天";
    if (diff === 2) return "后天";
    if (diff === -1) return "昨天";
    return "周" + "日一二三四五六".charAt(d.getDay())
      + "（" + (d.getMonth() + 1) + "月" + d.getDate() + "日）";
  }

  function hmMin(hm) {
    const m = String(hm || "").match(/^(\d{1,2}):(\d{2})$/);
    return m ? Number(m[1]) * 60 + Number(m[2]) : null;
  }

  function courseLine(c) {
    const t = c.start ? c.start + (c.end ? "–" + c.end : "") : "";
    /* 课表里 location 常常自己就带着楼名（「信息楼-402」），再接上 building
       就成了「信息楼 信息楼-402」—— 屏幕上重复一遍，念出来还要听两遍。 */
    const bd = String(c.building || "").trim();
    const loc = String(c.location || "").trim();
    const where = loc && bd && loc.indexOf(bd) === 0 ? loc : [bd, loc].filter(Boolean).join(" ");
    return (t ? t + " " : "") + (c.name || "一节课") + (where ? "（" + where + "）" : "");
  }

  /* ---------------- 按时刻问课 ----------------
     「八点有课吗」「九点半我在上什么课」是语音场景里最自然的一类问法：
     人抬头看时间，顺口就问。原先只认「现在」和「下午」，这些全掉兜底。 */
  const CN_DIGIT = { "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3,
    "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9 };

  /* 0–59 的中文读法，给「九点三十分」这类时刻用。 */
  function cnMinute(m) {
    const d = "零一二三四五六七八九";
    if (m < 10) return "零" + d.charAt(m);
    const ten = Math.floor(m / 10);
    const one = m % 10;
    return (ten === 1 ? "十" : d.charAt(ten) + "十") + (one ? d.charAt(one) : "");
  }

  function cnSmall(s) {
    if (!s) return null;
    if (/^\d+$/.test(s)) return Number(s);
    if (s === "十") return 10;
    if (s.length === 1) return CN_DIGIT[s] == null ? null : CN_DIGIT[s];
    const i = s.indexOf("十");
    if (i < 0) return null;
    const hi = i === 0 ? 1 : CN_DIGIT[s.charAt(0)];
    const lo = i === s.length - 1 ? 0 : CN_DIGIT[s.charAt(s.length - 1)];
    if (hi == null || lo == null) return null;
    return hi * 10 + lo;
  }

  /* 抽「几点几分」。只认独立成词的「X 点」，避免把「一点点」当成 1 点。 */
  function askClock(q) {
    const digital = q.match(/(\d{1,2})[:：](\d{2})/);
    if (digital) {
      const h0 = Number(digital[1]);
      const m0 = Number(digital[2]);
      if (h0 < 24 && m0 < 60) return { h: h0, m: m0 };
    }
    const m = q.match(/([零〇一二两三四五六七八九十]{1,3}|\d{1,2})\s*点\s*(半|一刻|三刻|([零〇一二两三四五六七八九十]{1,3}|\d{1,2})\s*分?)?/);
    if (!m) return null;
    const h = cnSmall(m[1]);
    if (h == null || h > 24) return null;
    let mi = 0;
    if (m[2] === "半") mi = 30;
    else if (m[2] === "一刻") mi = 15;
    else if (m[2] === "三刻") mi = 45;
    else if (m[3]) {
      const v = cnSmall(m[3]);
      if (v != null && v < 60) mi = v;
    }
    return { h: h % 24, m: mi };
  }

  /** 此刻正上着的那一节（开始 ≤ 现在 < 结束）；没有就返回 null。
   *  「现在有课吗」和「还有多久下课」都要它 —— 两处各写一遍，改一处忘一处。 */
  function runningNow(rows, nowMin) {
    return (rows || []).find((c) => {
      const s = hmMin(c.start);
      const e = hmMin(c.end);
      return s != null && e != null && s <= nowMin && nowMin < e;
    }) || null;
  }

  /* 口语里的课名简称 → 课名里出现的词。只收真正常用的几个，**不猜**：
     没命中就说那天没有这门课，不拿一个像的名字凑数。
     （「高数」按字面在「高等数学」里是找不到的，只能靠这张表。） */
  const COURSE_ALIAS = [
    ["高数", "高等数学"], ["线代", "线性代数"], ["大英", "大学英语"],
    ["计网", "计算机网络"], ["数构", "数据结构"], ["大物", "大学物理"],
    ["概统", "概率统计"], ["马原", "马克思主义"], ["思修", "思想道德"],
    /* 语音转写常把课名写成同音字。这几组只在「认课名」时用，
       不会改屏幕上显示的原话；「大雾」命中天气时根本走不到这里。 */
    ["高属", "高等数学"], ["高树", "高等数学"], ["线带", "线性代数"],
    ["大雾", "大学物理"], ["数居", "数据结构"], ["概桶", "概率统计"],
    ["思休", "思想道德"], ["马元", "马克思主义"]
  ];

  /** 课名有没有在这句话里被提到（全名 / 简称 / 名字里两字以上的词）。
   *  返回 true 才算「问的是某一门课」；「今天有课吗」一个都不命中。 */
  function nameHit(name, q) {
    const n = String(name || "").replace(/\s+/g, "");
    const s = String(q || "").replace(/\s+/g, "");
    if (!n || !s) return false;
    if (s.includes(n)) return true;
    for (let i = 0; i < COURSE_ALIAS.length; i++) {
      if (s.includes(COURSE_ALIAS[i][0]) && n.includes(COURSE_ALIAS[i][1])) return true;
    }
    /* 「英语」「篮球」这种：课名里连续两个字出现在问句里就算认出来了。
       只认两个字以上的片段，单字太容易撞（「课」「学」）。 */
    for (let i = 0; i + 2 <= n.length; i++) {
      if (s.includes(n.slice(i, i + 2))) return true;
    }
    return false;
  }

  /** 整学期课名里被问到的第一门课；一句里提到两门时只看第一门，不猜。 */
  function courseNamed(list, q) {
    for (let i = 0; i < (list || []).length; i++) {
      if (list[i] && list[i].name && nameHit(list[i].name, q)) return list[i];
    }
    return null;
  }

  /** 某门课最近的一节：今天有就今天，其次往后，最后取最后一条。
   *  「高数在哪个教室」要的是这门课的教室，不是今天随便哪节课的。 */
  function nearestOfCourse(list, name) {
    const rows = (list || []).filter(function (c) { return String(c.name || "") === name; });
    if (!rows.length) return null;
    const today = isoOfDate(new Date());
    const t0 = rows.filter(function (c) { return c.date === today; })[0];
    if (t0) return t0;
    const fut = rows.filter(function (c) { return c.date > today; })[0];
    return fut || rows[rows.length - 1];
  }

  /** 「今天/明天/周三有什么课」「这周几门课」「下一节是什么」 */
  const TT_ASK = /(有课|上课|几节课|几门课|什么课|哪些课|第几节|第一节课|课表|没课|课程|下一节|下节课|下课|放学|几点结束|早八|来得及|赶得上|赶不及|迟到了?|几点的课|几点有课|几点上(?:课)?|几点下(?:课)?|课上到|上到几点|还剩几节|还有几节|剩几节|剩下几节|待会|待会儿|一会|一会儿|过会|过会儿|等下|等会儿|几点开始|还有几分钟上课|还有多久上课|多久上课|课多不多|课多吗|一周.{0,4}(几|多少)(次|节)|每周.{0,4}(几|多少)(次|节)|带什么书|要带什么|几点(出门|出发)|什么时候(出门|出发)|有几天课|几天课|上几天课|(上午|早上|中午|下午|晚上|今晚)(有空|没空|空吗))/;

  /* 「带我去上课 / 去教室 / 怎么去上课」：问的是下一节的地点，不需要课名。
     一个课表词都不带，光看 TT_ASK 会整句漏掉；拎成常量是为了让
     answerLocally 的前置闸门和 coursesAnswer 用同一条口径。 */
  const GO_CLASS_ASK = /^(?:怎么|怎样|如何|带我|我要|我想|现在|马上)?(?:去|到|回)?(?:上|去上)?(?:课|上课|教室|早课|晚课)(?:怎么走|怎么去|咋走|怎么过去|吧|啊|呀)?$/;

  /* 「周三有高数吗」这种句子里根本没有「课」字 —— 光看 TT_ASK 会漏。
     但也不能见到「吗」就去拉一次课表（「你在吗」不该发请求），
     所以要求句子里带日子词：日子 + 有/上/没…吗，才当成在问某一门课。 */
  const COURSE_ASK_DAY = /(今天|明天|后天|昨天|周[一二三四五六日天1-7]|星期[一二三四五六日天1-7]|礼拜[一二三四五六日天1-7]|(?:这|本|下)(?:个)?(?:周|礼拜|星期))/;

  /* 学期进度：第几周 / 还剩几周。不依赖账号数据，全部从学期锚点算 ——
     「这周是第几周」在时间表、主页、日程页都会被问，答不上来很扎眼。 */
  function termAnswer(q) {
    if (!/(第几周|几周了|周次|还有几周|还剩几周|几周放假|学期几周|什么时候放假|离放假|多久放假|还有多久放)/.test(q)) {
      return null;
    }
    const wk = typeof weekNumberByDate === "function" ? weekNumberByDate(todayIso()) : null;
    const total = typeof SEM_WEEKS_AFTER === "number" ? SEM_WEEKS_AFTER + 1 : 20;
    if (!wk) {
      return "现在不在学期里 —— 这学期从 " + (typeof SEMESTER_START === "string" ? SEMESTER_START : "开学那周")
        + " 开始，共 " + total + " 周。";
    }
    if (/还有几周|还剩几周|几周放假|什么时候放假|离放假|多久放假|还有多久放|几号放假/.test(q)) {
      const left = total - wk;
      return left <= 0
        ? "已经是第 " + wk + " 周，这学期就到这周了。"
        : "现在是第 " + wk + " 周，这学期共 " + total + " 周，还剩 " + left + " 周。";
    }
    return "现在是第 " + wk + " 周（这学期共 " + total + " 周）。";
  }

  /* 上一轮答的是哪一类。只用来解「那明天呢」这种只换了日子的追问：
     接着说地点（那东区餐厅呢）时，这里不是 courses，追问答不会抢。 */
  let lastKind = "";

  async function coursesAnswer(q) {
    const r = await coursesAnswer0(q);
    if (r) lastKind = "courses";
    return r;
  }

  async function coursesAnswer0(q) {
    /* 「吗 / 嘛 / 有没有」才算问某门课在不在。不能收「么」——
       「今天有什么事要做」里的「什么」也带个么，会把总览那句抢过来。 */
    /* 「今天还有什么没做完的事情吗」也带日子、也带「没…吗」，但它问的是待办。
       课名认不出来时不算「问某门课」—— 这一支留给「周三有高数吗」。 */
    const named = COURSE_ASK_DAY.test(q) && /(有|上|没).{0,8}(吗|嘛|没有)/.test(q)
      && !/事|待办|任务|做完|没做|作业|安排/.test(q);
    /* 「这周哪天空 / 哪天有空」不含「课」字，也不含「有课吗」——
       光看 TT_ASK 会整句掉到兜底。它问的是一周里哪天没排课。 */
    const freeAsk = /(?:这|本|下)(?:个)?(?:周|礼拜|星期)/.test(q) && /(哪天|哪几天|周几)/.test(q)
      && /(空|没课)/.test(q);
    /* 「高数在哪个教室」「英语谁教」不含「课」字，光看 TT_ASK 会漏。 */
    const attrAsk = /(哪个?(教室|楼|教学楼|楼栋)|几号楼|哪栋楼|在哪(儿|里)?(上|上课)|课.{0,6}(?:在哪|在哪里|在哪儿)$|谁教|哪个老师|老师是谁|老师叫(?:啥|什么)|任课老师)/.test(q);
    /* 「第二节课在哪」「头两节有课吗」「最后一节几点下课」：语音里说节次
       比说钟点自然，但课表没有「第几节」字段，只能按当天开课顺序数。
       这一条也接住「下一节 / 下节课」——「下一节课在哪」的「在哪」会被地图
       先当成地名，必须在门口就交给课表。 */
    const nthAsk = /第\s*[零〇一二两三四五六七八九十\d]{1,3}\s*节|(?:头|前|后)\s*[一两二三四五六七八九十\d]{1,2}\s*节|最后一节|倒数第\s*[一两二三四五六七八九十\d]{1,2}\s*节|下一节|下节课|接下来.{0,3}课/.test(q);
    const goClassAsk = GO_CLASS_ASK.test(q);
    if (!TT_ASK.test(q) && !named && !freeAsk && !attrAsk && !nthAsk && !goClassAsk) return null;
    /* 「课表在哪 / 课表怎么走」是在问位置，不是问内容 —— 交给地图那支。 */
    if (/课表.{0,4}(在哪|怎么走|哪个页面)/.test(q)) return null;

    const list = await timetableList();
    if (!list) {
      return "课表这会儿读不到（可能没登录或网络断了）—— 去「时间表」页看一眼更稳。";
    }
    if (!list.length) {
      return "你的课表还是空的 —— 去「时间表」加几节，之后我就能直接说哪天有课。";
    }

    const todayRows = typeof coursesOnDate === "function"
      ? coursesOnDate(list, isoOfDate(new Date())) : [];
    const now = new Date();
    const nowMin = now.getHours() * 60 + now.getMinutes();
    const upcoming = todayRows.filter((c) => {
      const s = hmMin(c.start);
      return s != null && s > nowMin;
    });

    /* 「这周哪天有课 / 哪天没课」：一周里按天分两堆报。
       这句话问的是**排布**，不是某一天有几节，所以不能落到某个日子分支上。 */
    if ((freeAsk
      || (/(哪几天|哪天|周几).{0,4}(有课|没课)|(有课|没课).{0,4}(哪几天|哪天)/.test(q)
        && !/(这|本|下)周[一二三四五六日天]/.test(q)))) {
      const mon0 = weekMonday(new Date());
      const has = [];
      const none = [];
      for (let i = 0; i < 7; i++) {
        const d = new Date(mon0.getFullYear(), mon0.getMonth(), mon0.getDate() + i);
        const rows = typeof coursesOnDate === "function" ? coursesOnDate(list, isoOfDate(d)) : [];
        (rows.length ? has : none).push("周" + "一二三四五六日".charAt(i));
      }
      if (!has.length) return "这周都没课。";
      return "这周有课的是 " + has.join("、")
        + (none.length ? "；" + none.join("、") + " 没课。" : "，每天都有课。");
    }

    /* 「第二节课在哪」「头两节有课吗」「最后一节几点下课」：课表里没有
       「第几节」这个字段，只能按当天开课顺序数。语音里问节次比问钟点自然
       ——「第二节上什么」比「九点五十上什么」好说，也更容易被识别对。
       「后两节 / 倒数第二节」从后往前取；节数越界时说清一共几节，不硬凑。 */
    const nth = q.match(/第\s*([零〇一二两三四五六七八九十\d]{1,3})\s*节|(?:头|前)\s*([一两二三四五六七八九十\d]{1,2})\s*节|后\s*([一两二三四五六七八九十\d]{1,2})\s*节|倒数第\s*([一两二三四五六七八九十\d]{1,2})\s*节|最后一节/);
    if (nth && !/(第几节|几节课|第几周)/.test(q)) {
      const dN = dayOfAsk(q) || new Date();
      const rowsN = typeof coursesOnDate === "function" ? coursesOnDate(list, isoOfDate(dN)) : [];
      const sortedN = rowsN.slice().sort(function (a, b) {
        const x = hmMin(a.start);
        const y = hmMin(b.start);
        return (x == null ? 9999 : x) - (y == null ? 9999 : y);
      });
      const labelN = dayLabel(dN);
      if (!sortedN.length) return labelN + "没课。";
      const lineN = function (c) {
        const t0 = c.start ? c.start + (c.end ? "–" + c.end : "") : "";
        const loc = c.location || c.building || "";
        return (c.name || "一节课") + (t0 ? " " + t0 : "") + (loc ? "，在 " + loc : "");
      };
      if (/最后一节/.test(q)) {
        return labelN + "最后一节是 " + lineN(sortedN[sortedN.length - 1]) + "。";
      }
      /* 「头两节 / 前两节 / 后两节」问的是一段，不是第 N 节。 */
      if (nth[2] || nth[3]) {
        const n2 = cnSmall(nth[2] || nth[3]) || 2;
        const seg = nth[2]
          ? sortedN.slice(0, n2)
          : sortedN.slice(Math.max(0, sortedN.length - n2));
        const head = nth[2]
          ? (n2 === 1 ? "头一节" : "前 " + n2 + " 节")
          : "后 " + n2 + " 节";
        return labelN + head + "是：" + seg.map(lineN).join("；") + "。";
      }
      const back = !!nth[4];
      const n = back ? (cnSmall(nth[4]) || 1) : (cnSmall(nth[1]) || 0);
      if (!n) return null;
      const idx = back ? sortedN.length - n : n - 1;
      if (idx < 0 || idx >= sortedN.length) {
        return labelN + "只有 " + sortedN.length + " 节，没有第 " + n + " 节（"
          + sortedN.map(function (c) { return c.name || "一节课"; }).join("、") + "）。";
      }
      /* 「在哪 / 几点」在节次这一支里都要答同一条：那节课是什么、几点、在哪。
         分开写会让「第二节课几点」只报时间、把地点丢了 —— 人在路上问的
         多半是「我现在该去哪」。 */
      return labelN + (back ? "倒数第 " + n + " 节" : "第 " + n + " 节") + "是 "
        + lineN(sortedN[idx]) + "。";
    }

    /* 「明天要带什么书」：课表只有课名，没有教材 —— 说清能查到什么，
       别假装知道要带哪本书。 */
    if (/(带|拿).{0,3}(什么|哪些).{0,3}(书|教材|课本)|(书|教材|课本).{0,3}(要|需要).{0,3}带/.test(q)) {
      const dBook = dayOfAsk(q) || new Date();
      const rowsB = typeof coursesOnDate === "function" ? coursesOnDate(list, isoOfDate(dBook)) : [];
      if (!rowsB.length) return dayLabel(dBook) + "没课，不用带书。";
      return dayLabel(dBook) + "的课是：" + rowsB.map(function (c) { return c.name || "一节课"; }).join("、")
        + "。课表里不记教材，具体带哪本要听老师的。";
    }

    /* 「今天几点出门合适」：按下一节的开始时间往前推十分钟。
       路上要几分钟得看从哪儿走，那部分交给地图页。 */
    if (/几点(出门|出发)|什么时候(出门|出发)/.test(q)) {
      if (!upcoming.length) return todayRows.length ? "今天的课都上完了，不用再出门。" : "今天没课。";
      const nxB = upcoming[0];
      const stB = hmMin(nxB.start);
      const outB = Math.max(0, stB - 10);
      const hhB = Math.floor(outB / 60);
      const mmB = outB % 60;
      return "下一节 " + nxB.start + " 开始，提前十分钟出门的话 "
        + hhB + ":" + (mmB < 10 ? "0" + mmB : mmB) + " 走差不多。"
        + "要算路上几分钟，去地图页说「从宿舍到" + (nxB.building || "教室") + "」。";
    }

    /* 「待会儿有课吗」「一会儿有课吗」：问的是接下来那一节。
       人站在路口想的是「我现在去还来得及吗」，不是「今天一共几节」。 */
    if (/(待会|待会儿|一会|一会儿|过会|过会儿|等下|等会儿|接下来).{0,4}(有课|上课|什么课|干嘛|做什么)/.test(q)) {
      if (!upcoming.length) return todayRows.length ? "今天的课都上完了。" : "今天没课。";
      const nx = upcoming[0];
      const mins = hmMin(nx.start) - nowMin;
      const left = mins >= 60
        ? Math.floor(mins / 60) + " 小时" + (mins % 60 ? " " + (mins % 60) + " 分钟" : "")
        : mins + " 分钟";
      return "接下来是 " + courseLine(nx) + "，还有 " + left + "。";
    }

    /* 「这周末有课吗」：只答周六周日，别把整周五天都报一遍。 */
    if (/(这|本|下)?(个)?(周末|礼拜六|礼拜天|星期六|星期日|星期天)/.test(q)
      && /(有课|没课|上课|课多)/.test(q)) {
      const dSat = dayOfAsk(q) || (function () {
        const x = new Date();
        x.setDate(x.getDate() + ((6 - x.getDay() + 7) % 7));
        return x;
      })();
      const dSun = new Date(dSat.getFullYear(), dSat.getMonth(), dSat.getDate() + 1);
      const satRows = typeof coursesOnDate === "function" ? coursesOnDate(list, isoOfDate(dSat)) : [];
      const sunRows = typeof coursesOnDate === "function" ? coursesOnDate(list, isoOfDate(dSun)) : [];
      if (!satRows.length && !sunRows.length) return "周末没课。";
      const parts = [];
      if (satRows.length) parts.push("周六 " + satRows.length + " 节：" + satRows.map(courseLine).join("；"));
      if (sunRows.length) parts.push("周日 " + sunRows.length + " 节：" + sunRows.map(courseLine).join("；"));
      return parts.join("；") + "。";
    }

    /* 「这周有课吗」「下礼拜有课吗」：问整周有没有课，不是今天。
       带「有课吗」却既没具体日子、也没有「几节」的，以前整句掉兜底。 */
    /* 「一周上几天课」里的「一周」也是整周，不是「周一」。 */
    if ((/(?:这|本|下)(?:个)?(?:周|礼拜|星期)/.test(q) || /(?:一|每)周/.test(q))
      && /(有课|没课|上课|有几天课|几天课)/.test(q)
      && !/(几节|几门|多少|还有|还剩|哪天|哪几天)/.test(q)
      && !/(?:这|本|下)(?:个)?(?:周|礼拜|星期)[一二三四五六日天1-7]/.test(q)) {
      const nextWeek = /(?:下)(?:个)?(?:周|礼拜|星期)/.test(q);
      const mon = weekMonday(new Date());
      if (nextWeek) mon.setDate(mon.getDate() + 7);
      const per = [];
      for (let i = 0; i < 7; i++) {
        const d = new Date(mon.getFullYear(), mon.getMonth(), mon.getDate() + i);
        const rows = typeof coursesOnDate === "function" ? coursesOnDate(list, isoOfDate(d)) : [];
        if (rows.length) per.push("周" + "一二三四五六日".charAt(i) + " " + rows.length + " 节");
      }
      const when = nextWeek ? "下周" : "这周";
      if (!per.length) return when + "没课。";
      return when + "有 " + per.length + " 天课：" + per.join("、") + "。";
    }

    /* 「高数在哪个教室」「英语谁教」：问的是某一门课的属性。
       先认课名 —— 认出就报那一节；认不出且句子里有「课」，
       再退回今天的教室清单。两者都不是就交回去（问的可能是图书馆在哪）。 */
    if (attrAsk) {
      if (/下一节|下节课|接下来/.test(q) && upcoming.length) {
        const nx0 = upcoming[0];
        const at0 = nx0.location || nx0.building || "课表里没写教室";
        return "下一节 " + (nx0.start ? nx0.start + (nx0.end ? "–" + nx0.end : "") + " " : "")
          + (nx0.name || "一节课") + "，在 " + at0 + "。";
      }
      const nc = courseNamed(list, q);
      if (nc) {
        const nm = String(nc.name || "");
        const one = nearestOfCourse(list, nm);
        if (one) {
          if (/谁教|哪个老师|老师是谁|老师叫(?:啥|什么)|任课老师/.test(q)) {
            const dT = new Date(one.date + "T00:00:00");
            const wdT = "日一二三四五六".charAt(dT.getDay());
            const atT = one.location || one.building || "";
            return "「" + nm + "」是 " + (one.teacher || "老师没写在课表里") + " 教，周"
              + wdT + (one.start ? " " + one.start + "–" + (one.end || "") : "")
              + (atT ? "，在 " + atT : "") + "。";
          }
          const where = one.location || one.building || "课表里没写教室";
          const dOne = new Date(one.date + "T00:00:00");
          const wdOne = "日一二三四五六".charAt(dOne.getDay());
          const whenOne = one.start ? "周" + wdOne + " " + one.start
            + (one.end ? "–" + one.end : "") : "";
          return "「" + nm + "」在 " + where + (whenOne ? "，" + whenOne + " 上课" : "") + "。";
        }
      }
      /* 句子里给了日子（「周三的课在哪个教室」）就按那天答；
         没给日子才退回今天的清单。 */
      const dAttr = dayOfAsk(q);
      const rowsAttr = dAttr && typeof coursesOnDate === "function"
        ? coursesOnDate(list, isoOfDate(dAttr)) : todayRows;
      if (/课/.test(q) && rowsAttr.length) {
        return (dAttr ? dayLabel(dAttr) : "今天") + "：" + rowsAttr.map(function (c) {
          return (c.name || "一节课") + (c.location ? " 在 " + c.location : "");
        }).join("；") + "。";
      }
      if (/课/.test(q)) return (dAttr ? dayLabel(dAttr) : "今天") + "没课。";
      return null;
    }

    /* 「高数一周上几次」「英语一周几节」：按整学期的周次算平均，
       不是数本周有几条记录。 */
    if (/(一周|每周|一星期).{0,4}(几|多少)(次|节)/.test(q)) {
      const nc3 = courseNamed(list, q);
      if (nc3) {
        const nm3 = String(nc3.name || "");
        /* 课表里一门课只有一条「星期几 + 节次」的锚点记录，weeks 说明它在
           哪些周生效，所以「一周几次」要数本周七天里有几节，不能拿记录条数
           除以学期周数 —— 那样每周两次的课会被算成 0.1 次。 */
        const mon3 = weekMonday(new Date());
        let per = 0;
        for (let i = 0; i < 7; i++) {
          const d3 = new Date(mon3.getFullYear(), mon3.getMonth(), mon3.getDate() + i);
          const rr3 = typeof coursesOnDate === "function" ? coursesOnDate(list, isoOfDate(d3)) : [];
          per += rr3.filter(function (c) { return String(c.name || "") === nm3; }).length;
        }
        if (!per) {
          const rows3 = list.filter(function (c) { return String(c.name || "") === nm3; });
          return "「" + nm3 + "」这周没排课，学期里排了 " + rows3.length + " 次。";
        }
        return "「" + nm3 + "」这周 " + per + " 节。";
      }
    }

    /* 「现在有课吗 / 我正在上课吗」问的是**此刻**，不是今天一共几节。
       答这一句要带「还有几分钟下课」—— 决定了现在能不能走开。 */
    if (/现在.{0,3}(有课|上课|在上课)|正在(上|上课)|^(?:我)?(?:现在)?(?:在|上着)?(?:上课|课)(?:呢|啊|呀)?$|(这会儿|这个点|这个时候|现在这(个)?时(候|间)).{0,3}(有课|上课)/.test(q)) {
      const running = runningNow(todayRows, nowMin);
      if (running) {
        const left = hmMin(running.end) - nowMin;
        return "现在正在上 " + courseLine(running)
          + (left > 0 ? "，还有 " + left + " 分钟下课。" : "。");
      }
      if (upcoming.length) return "现在没课。下一节 " + courseLine(upcoming[0]) + "。";
      return todayRows.length ? "现在没课，今天的课都上完了。" : "今天没课。";
    }

    /* 「还有多久下课 / 离下课还有几分钟」——上着课就报剩余分钟；
       没在上课就说下一节几点下，别拿今天最后一节冒充。 */
    /* 「现在这节课上到几点」问的是正在上的那节，不是今天最后一节。 */
    if (/现在(这|那)?节课|正在上的?课/.test(q)) {
      const run0 = runningNow(todayRows, nowMin);
      if (run0) return "这节课上到 " + (run0.end || "没写") + "，还有 "
        + (hmMin(run0.end) - nowMin) + " 分钟。";
      return "现在没在上课。" + (upcoming.length
        ? "下一节 " + courseLine(upcoming[0]) + "。" : "今天的课都上完了。");
    }
    /* 「今天课上到几点」问的是最后一节，不是「现在这节课还有多久」。 */
    if (/课上到|上到几点|最晚.{0,3}(下课|到几点)/.test(q)) {
      const dEnd = dayOfAsk(q);
      const rowsEnd = dEnd && typeof coursesOnDate === "function"
        ? coursesOnDate(list, isoOfDate(dEnd)) : todayRows;
      const last = rowsEnd.filter((c) => hmMin(c.end) != null).pop();
      if (!last) return (dEnd ? dayLabel(dEnd) : "今天") + "没课。";
      return (dEnd ? dayLabel(dEnd) : "今天") + "最后一节 " + courseLine(last)
        + "，" + last.end + " 下课。";
    }
    if (/(还有|还剩)?\s*(多久|几分钟|多长时间).{0,3}(下课|放学)|离下课/.test(q)) {
      const running = runningNow(todayRows, nowMin);
      if (running) return "还有 " + (hmMin(running.end) - nowMin) + " 分钟下课（" + running.end + "）。";
      if (upcoming.length) {
        const nx = upcoming[0];
        return "现在没在上课。下一节 " + courseLine(nx)
          + (nx.end ? "，" + nx.end + " 下课。" : "，下课时间没写。");
      }
      return todayRows.length ? "今天的课都上完了。" : "今天没课。";
    }

    /* 「有早八吗」：早八 = 第一节在 8:30 之前。没说是哪天就是今天。 */
    if (/早八/.test(q)) {
      const d0 = dayOfAsk(q) || new Date();
      const rows0 = typeof coursesOnDate === "function" ? coursesOnDate(list, isoOfDate(d0)) : [];
      const label0 = dayLabel(d0);
      if (!rows0.length) return label0 + "没课。";
      const first0 = rows0.filter((c) => hmMin(c.start) != null)[0];
      if (!first0) return label0 + "的课没写开始时间。";
      return hmMin(first0.start) <= 8 * 60 + 30
        ? label0 + "有早八：" + courseLine(first0) + "。"
        : label0 + "没有早八，第一节 " + first0.start + " 开始。";
    }

    /* 「这周还有几节」= 今天还没上的 + 之后到周日；「这周几节课」= 整周总数。
       两句只差一个「还有」，答案差一截：都按「还有」算时，
       周中问「这周几节课」会少报已经上完的那几节。 */
    if ((/(?:这|本)(?:个)?(?:周|礼拜|星期)/.test(q) || /(?:一|每)周/.test(q))
      && /(还有|还剩|剩下|剩几|几节|几门|多少门|多少节)/.test(q)) {
      const base = new Date();
      base.setHours(0, 0, 0, 0);
      const mon = weekMonday(base);
      const onlyLeft = /还有|还剩|剩下|剩几/.test(q);
      let count = 0;
      const names = [];
      for (let i = 0; i < 7; i++) {
        const d = new Date(mon.getFullYear(), mon.getMonth(), mon.getDate() + i);
        if (onlyLeft && d < base) continue;
        const rows = typeof coursesOnDate === "function"
          ? coursesOnDate(list, isoOfDate(d)) : [];
        rows.forEach((c) => {
          if (onlyLeft && d.getTime() === base.getTime()) {
            const st = hmMin(c.start);
            if (st == null || st <= nowMin) return;
          }
          count += 1;
          if (c.name && names.indexOf(c.name) < 0) names.push(c.name);
        });
      }
      if (!count) return onlyLeft ? "这周的课都上完了。" : "这周没课。";
      if (!onlyLeft && /几门|多少门/.test(q)) {
        return "这周 " + names.length + " 门课：" + names.join("、") + "。";
      }
      return (onlyLeft ? "这周还有 " : "这周共 ") + count + " 节"
        + (names.length ? "（" + names.join("、") + "）" : "") + "。";
    }

    /* 「下周有几节课」：下周一整周的总数。带具体星期几（下周三）不算，
       那是在问那一天，交给下面的日子分支。 */
    if (/(?:下)(?:个)?(?:周|礼拜|星期)/.test(q)
      && !/(?:下)(?:个)?(?:周|礼拜|星期)[一二三四五六日天1-7]/.test(q)
      && /(几节|多少节|几门|什么课|哪些课|有课|课多)/.test(q)) {
      const mon = weekMonday(new Date());
      mon.setDate(mon.getDate() + 7);
      let count = 0;
      const names = [];
      for (let i = 0; i < 7; i++) {
        const d = new Date(mon.getFullYear(), mon.getMonth(), mon.getDate() + i);
        const rows = typeof coursesOnDate === "function"
          ? coursesOnDate(list, isoOfDate(d)) : [];
        count += rows.length;
        rows.forEach((c) => {
          if (c.name && names.indexOf(c.name) < 0) names.push(c.name);
        });
      }
      if (!count) return "下周没课。";
      if (/几门|多少门/.test(q)) return "下周 " + names.length + " 门课：" + names.join("、") + "。";
      return "下周 " + count + " 节" + (names.length ? "（" + names.join("、") + "）" : "") + "。";
    }

    /* 「今天还有几节」问的是**还没上的**，不是今天一共几节。 */
    if (/还有几节|还剩几节|剩下几节|今天还有课/.test(q)) {
      if (!upcoming.length) return todayRows.length ? "今天的课都上完了。" : "今天没课。";
      return "今天还有 " + upcoming.length + " 节：" + upcoming.map(courseLine).join("；") + "。";
    }

    /* 「上午 / 中午 / 下午 / 晚上有课吗」：问的是半天，不是某一天。
       只写「下午」时，上午和晚上这两句全掉兜底 —— 而它们是最常问的。
       带日子时按那一天算（「明天下午有课吗」不能报今天的课）。 */
    const halfWord = /(上午|早上|中午|下午|晚上|今晚|明早|明晚|今早)/;
    const half = /(上午|早上|中午|下午|晚上|今晚|明早|明晚|今早)(有课|的课|有安排|上课|没课|有空|没空)/.test(q)
      ? (q.match(halfWord) || [])[0] : "";
    if (half) {
      const dHalf = dayOfAsk(q);
      const rowsHalf = dHalf && typeof coursesOnDate === "function"
        ? coursesOnDate(list, isoOfDate(dHalf)) : todayRows;
      /* 「明早」「今晚」自己带日子，再加一个「明天」就成了「明天明早」。 */
      const dayInHalf = /明早|明晚|今早|今晚/.test(half);
      const prefix = dHalf && !dayInHalf ? dayLabel(dHalf) : "";
      const range = /上午|早上|明早|今早/.test(half) ? [0, 12]
        : half === "中午" ? [11, 14]
          : half === "下午" ? [12, 18] : [18, 24];
      const part = rowsHalf.filter((c) => {
        const s = hmMin(c.start);
        return s != null && s >= range[0] * 60 && s < range[1] * 60;
      });
      /* 「我下午没课吧」是在确认，不是在陈述：真有课时要先纠正
         「其实有」，否则「下午没课吧 → 下午 1 节」读起来像没答在点上。 */
      return part.length
        ? prefix + half + (/没课|没安排/.test(q) ? "其实有 " : " ")
          + part.length + " 节：" + part.map(courseLine).join("；") + "。"
        : prefix + half + "没课。";
    }

    /* 「八点有课吗」「九点半我在上什么课」：问的是某个时刻有没有课。
       没点明上午下午时，先按原样比一次；没命中再按 +12 小时比一次 ——
       「两点有课吗」问的是下午两点，凌晨两点没人上课。 */
    const clk = askClock(q);
    /* 「七点四十五到教室来得及吗」里的钟点是**到教室的时刻**，不是问
       「七点四十五有没有课」。这一句交给下面「来得及」那支，答下一节和剩余
       时间；留在这里会被答成「七点四十五没课」，把「来不来得及」丢了。 */
    if (clk && !/几点(上课|下课|开始|结束|放学)|什么时候(上课|下课)|来得及|赶得上|赶不及|迟到|到得了|能到/.test(q)) {
      const dClk = dayOfAsk(q);
      const rowsClk = dClk && typeof coursesOnDate === "function"
        ? coursesOnDate(list, isoOfDate(dClk)) : todayRows;
      const labelClk = dClk ? dayLabel(dClk) : "今天";
      const at = function (h, m) {
        const t0 = h * 60 + m;
        return rowsClk.filter(function (c) {
          const s = hmMin(c.start);
          const e = hmMin(c.end);
          return s != null && e != null && t0 >= s && t0 < e;
        })[0];
      };
      /* 用户说了「下午 / 晚上」，就按 12 小时制的那半边算：
         「下午三点一刻」是 15:15，不是凌晨 3:15。
         没说时先按原样比一次，没命中再试 +12（「两点有课吗」）。 */
      const pmHint = /下午|傍晚|晚上|今晚|夜里/.test(q);
      const amHint = /上午|早上|凌晨|明早|今早/.test(q);
      let hourUsed = (pmHint && clk.h < 12) ? clk.h + 12 : clk.h;
      let hit = at(hourUsed, clk.m);
      if (!hit && !pmHint && !amHint && clk.h < 12) {
        const pm = at(clk.h + 12, clk.m);
        if (pm) { hit = pm; hourUsed = clk.h + 12; }
      }
      /* 念「14 点」不如念「下午两点」—— 语音里没人说「十四点有课」。 */
      const period = hourUsed < 6 ? "凌晨" : hourUsed < 12 ? "上午"
        : hourUsed < 13 ? "中午" : hourUsed < 18 ? "下午" : "晚上";
      const h12 = hourUsed % 12 === 0 ? 12 : hourUsed % 12;
      /* 「下午 2 点」念得出来，但屏幕上「下午两点」才像中文。 */
      /* 两点不说「二点」；分钟也念中文，九点三十比九点30顺。 */
      const cnH = h12 === 2 ? "两"
        : h12 === 10 ? "十"
          : h12 < 10 ? "零一二三四五六七八九".charAt(h12)
            : (h12 === 11 ? "十一" : "十二");
      const clockText = period + cnH + "点" + (clk.m ? cnMinute(clk.m) + "分" : "");
      if (hit) {
        /* 「九点半上课在哪」问的是地点，不是「有没有课」。原先一律答
           「有课：某课（某楼）」，括号里的楼名念出来像附注；问在哪时要
           把它说成一句正经话，否则人还得再追问一次。 */
        if (/在哪|哪里|哪儿|哪个(教室|楼|教学楼|楼栋)|什么地方|几号楼/.test(q)) {
          const whereClk = hit.location || hit.building || "";
          return labelClk + clockText + "是 " + (hit.name || "一节课")
            + (whereClk ? "，在 " + whereClk : "，课表里没写教室") + "。";
        }
        const endMin = hmMin(hit.end);
        const where = hit.location ? "（" + hit.location + "）" : "";
        return labelClk + clockText + "有课：" + (hit.name || "一节课") + where
          + (endMin != null && endMin <= nowMin
            ? "，已经下课了。"
            : (hit.end ? "，" + hit.end + " 下课。" : "。"));
      }
      /* 那个时刻没课：给最近的一节，别只说「没课」再让人问一遍。 */
      const later = rowsClk.filter(function (c) {
        const s = hmMin(c.start);
        return s != null && s >= hourUsed * 60 + clk.m;
      })[0];
      return labelClk + clockText + "没课。"
        + (later ? "最近的一节是 " + courseLine(later) + "。" : "那天后面也没有课了。");
    }

    /* 「数据结构几点下课」「高数几点上课」：句子里点了课名，问的就是那门课。
       不先认课名，会被下面「下一节 / 今天最后一节」抢走，答成另一门。 */
    if (/(几点(上课|下课|开始|结束|完)|几点上(?:课)?|几点下(?:课)?|什么时候(上课|下课))/.test(q)) {
      const nc2 = courseNamed(list, q);
      if (nc2) {
        const nm2 = String(nc2.name || "");
        const one2 = nearestOfCourse(list, nm2);
        if (one2) {
          const d2 = new Date(one2.date + "T00:00:00");
          const wd2 = "日一二三四五六".charAt(d2.getDay());
          const at2 = one2.location || one2.building || "";
          return "「" + nm2 + "」是周" + wd2
            + (one2.start ? " " + one2.start + "–" + (one2.end || "") : "")
            + (at2 ? "，在 " + at2 : "")
            + (one2.end ? "，" + one2.end + " 下课。" : "。");
        }
      }
    }

    /* 「来得及吗 / 几点上课」：给下一节和剩余时间，不给一句「去学业规划」。
       「下节课几点**下课**」问的是结束时间，先让给下面那支；
       「**明天**几点上课」问的是那一天 —— 拿今天下一节顶上去就是答错了日子。 */
    const askDay0 = dayOfAsk(q);
    const aboutToday = !askDay0 || isoOfDate(askDay0) === isoOfDate(new Date());
    if (aboutToday
      && /来得及|赶得上|赶不及|几点上课|什么时候上课|下节课?几点|几点的课|几点有课|几点上(?:课)?|马上(?:就)?(?:要)?上课|快(?:要)?上课|马上(?:就)?(?:要)?迟到|要迟到了|来不及了|赶不上了|还有.{0,4}(分钟|小时|多久).{0,3}(上课|到课)|(多久|几分钟).{0,3}(上课|到课)/.test(q)
      && !/(下课|放学|结束)/.test(q)) {
      const nx = upcoming[0];
      if (!nx) return todayRows.length ? "今天的课都上完了。" : "今天没课。";
      const mins = hmMin(nx.start) - nowMin;
      const left = mins >= 60
        ? Math.floor(mins / 60) + " 小时" + (mins % 60 ? " " + (mins % 60) + " 分钟" : "")
        : mins + " 分钟";
      return "下一节 " + courseLine(nx) + "，"
        + (mins <= 10 ? "就剩 " + left + "，现在走正好。" : "还有 " + left + "。");
    }

    /* 「下一节」：只认今天还没开始的。今天没了就直说，别拿明天的顶上。
       句子里带「下课 / 结束」时补一句几点下课。 */
    if (/下一节|下节课|接下来.{0,3}课/.test(q)) {
      if (!upcoming.length) return todayRows.length ? "今天没课了。" : "今天没课。";
      const nx = upcoming[0];
      if (/(下课|放学|结束|上到)/.test(q)) {
        return "下一节 " + courseLine(nx) + (nx.end ? "，" + nx.end + " 下课。" : "，下课时间没写。");
      }
      return "下一节是 " + courseLine(nx) + "。";
    }

    /* 「我下课了」：语音里常用来报个到，接下来多半是回宿舍或去吃饭。
       回一句「辛苦了」再给下一节和两个出口，比推去「学业规划」像人话。 */
    if (/^(?:我)?(?:刚|刚刚)?(?:下课|放学)(?:了|啦)[。！!~～\s]*$/.test(q)) {
      return "辛苦了。" + (upcoming.length
        ? "下一节 " + courseLine(upcoming[0]) + "。"
        : (todayRows.length ? "今天的课都上完了。" : "今天没课。"))
        + "要回宿舍或者去吃饭，说一声就带你走。";
    }

    /* 「带我去上课 / 去教室 / 怎么去上课」：语音里最顺的一句。
       它不需要课名 —— 要的是**下一节在哪儿**。把这句推给「学业规划」，
       等于把人从去教室的路上赶回书桌，是这类问法里最糟的答法。 */
    if (goClassAsk) {
      if (!upcoming.length) {
        return todayRows.length ? "今天的课都上完了，不用再去教室。" : "今天没课，不用去教室。";
      }
      const nxC = upcoming[0];
      const locC = String(nxC.location || nxC.building || "").trim();
      const headC = "下一节 " + courseLine(nxC) + "。";
      if (locC && hasMap()) {
        const navC = await doNavigate("", locC, {});
        if (navC) return headC + navC;
      }
      return headC + (locC
        ? "到了就说「" + locC + "」，我把路线画出来。"
        : "课表里没写教室，去时间表看一眼。");
    }

    /* 「明天有英语课吗 / 周三有高数吗」：问的是**那门课**在不在那天。
       先看整学期课名里能不能认出这门课，认不出就不接 —— 否则「今天有课吗」
       也会被当成「问某一门课」。认出来了才按天（或按这周 / 下周）数。 */
    const asked = courseNamed(list, q);
    if (asked && /(有没有|有|上|没|是不是).{0,6}(课|吗|么|嘛)/.test(q)) {
      const name = String(asked.name || "");
      const same = (c) => String(c.name || "") === name;
      const weekOff = /(?:这|本)(?:个)?(?:周|礼拜|星期)/.test(q) ? 0
        : (/(?:下)(?:个)?(?:周|礼拜|星期)/.test(q) ? 1 : -1);
      if (weekOff >= 0) {
        const mon = weekMonday(new Date());
        mon.setDate(mon.getDate() + weekOff * 7);
        const hits = [];
        for (let i = 0; i < 7; i++) {
          const d = new Date(mon.getFullYear(), mon.getMonth(), mon.getDate() + i);
          const rows = typeof coursesOnDate === "function"
            ? coursesOnDate(list, isoOfDate(d)) : [];
          rows.filter(same).forEach((c) => {
            hits.push("周" + "一二三四五六日".charAt(i) + " " + courseLine(c));
          });
        }
        const when = weekOff === 0 ? "这周" : "下周";
        if (!hits.length) return when + "没有" + name + "。";
        return when + "有 " + hits.length + " 节" + name + "：" + hits.join("；") + "。";
      }
      const d1 = dayOfAsk(q) || new Date();
      const label1 = dayLabel(d1);
      const rows1 = typeof coursesOnDate === "function" ? coursesOnDate(list, isoOfDate(d1)) : [];
      const hit1 = rows1.filter(same);
      if (hit1.length) {
        return label1 + "有" + (hit1.length > 1 ? " " + hit1.length + " 节" : "")
          + name + "：" + hit1.map(courseLine).join("；") + "。";
      }
      return label1 + "没有" + name
        + (rows1.length ? "，那天的课是：" + rows1.map(courseLine).join("；") + "。" : "，那天没课。");
    }

    let day = dayOfAsk(q);
    if (!day) {
      /* 没说哪一天，但问的是「第一节 / 几点上课 / 几点下课」——
         默认就是今天。少了这一支，「第一节课几点」会整句掉兜底，
         而它恰恰是早八前最常问的一句。 */
      if (/(第|头)一?节课|最早.{0,3}课|几点(上课|下课|放学|结束)|什么时候(上课|下课)/.test(q)) {
        day = new Date();
      } else if (/几门|多少门/.test(q)) {
        const names = [];
        const isTerm = /这学期|整学期|一学期|全学期|学期.*几门/.test(q);
        if (isTerm) {
          list.forEach((c) => {
            if (c.name && names.indexOf(c.name) < 0) names.push(c.name);
          });
        } else {
          /* 没说「学期」就按本周算：一周里出现过的课名去重。 */
          const mon = weekMonday(new Date());
          for (let i = 0; i < 7; i++) {
            const d = new Date(mon.getFullYear(), mon.getMonth(), mon.getDate() + i);
            const rows = typeof coursesOnDate === "function"
              ? coursesOnDate(list, isoOfDate(d)) : [];
            rows.forEach((c) => {
              if (c.name && names.indexOf(c.name) < 0) names.push(c.name);
            });
          }
        }
        return (isTerm ? "这学期 " : "这周 ") + names.length + " 门课：" + names.join("、") + "。";
      }
      if (!day) return null;
    }

    const iso = isoOfDate(day);
    const rows = typeof coursesOnDate === "function" ? coursesOnDate(list, iso) : [];
    const label = dayLabel(day);
    if (!rows.length) return label + "没课。";
    /* 「第一节课几点」：问的是最早那一节，不是一天有几节。
       「明天几点上课」问的也是这个 —— 只是没点明「第一节」。 */
    if (/第一节|头一节|最早.{0,3}课|几点上课|什么时候上课/.test(q)) {
      const first = rows.filter((c) => c.start)[0];
      if (!first) return label + "的课没写开始时间。";
      return label + "第一节 " + first.start + " 开始：" + courseLine(first) + "。";
    }
    /* 「几点下课」问的是最后一节的结束时间，不是今天有几节。
       「这节课 / 下一节几点下课」问的却是眼前那一节 —— 按最后一节答会答错。 */
    if (/几点(下课|放学|结束)|什么时候(下课|放学)|下课时间/.test(q)) {
      if (/这节|下节|下一节/.test(q)) {
        const run = runningNow(todayRows, nowMin);
        const nx = run || upcoming[0];
        if (nx && nx.end) return (run ? "这节课 " : "下一节 ") + nx.end + " 下课。";
      }
      const last = rows.filter((c) => c.end).pop();
      if (!last) return label + "的课没写结束时间。";
      return label + "最后一节到 " + last.end + " 下课。";
    }
    return label + " " + rows.length + " 节：" + rows.map(courseLine).join("；") + "。";
  }

  async function openTodoList() {
    if (typeof api !== "function") return null;
    try {
      const r = await api("/todo/list?status=open");
      return (r && r.todos) || [];
    } catch (e) {
      return null;
    }
  }

  /** 「今天有什么要做 / 这周有什么要做」：课和待办各说一句，不猜。
     没有日期词时说今天 —— 「有什么要做」默认就是问眼前这一天。 */
  async function todayPlanAnswer(q) {
    const isWeek = /这周|本周|这一周/.test(q);
    const isToday = /今天|今日|今儿/.test(q);
    /* 有日子词还不够：得是问「要做什么」。「今天几点下课」「今天有课吗」
       都不是这一支的事，光看「今天」会把它们抢过来答成一天的总览。 */
    const wants = /(要做|做什么|干什么|干嘛|安排|任务|忙不忙|有什么|要交|交什么|交啥|截止|没做完|没做的|要做的事|还有啥事)/.test(q);
    if (!wants) return null;
    /* 「明天有什么安排 / 周五要做什么」也是同一件事，只是换了日子。
       只认「今天 / 这周」时，问明天就掉进兜底。 */
    const askDay = isToday ? null : dayOfAsk(q);
    if (!isWeek && !isToday && !askDay) return null;

    const list = await timetableList();

    /* 问「这周」就不能只报今天：一周 7 天加起来，待办只算本周到期的。 */
    if (isWeek && !isToday) {
      const todos = await openTodoList();
      if (!list && !todos) return null;
      const mon = weekMonday(new Date());
      const names = [];
      let count = 0;
      for (let i = 0; i < 7; i++) {
        const d = new Date(mon.getFullYear(), mon.getMonth(), mon.getDate() + i);
        const rows = typeof coursesOnDate === "function"
          ? coursesOnDate(list || [], isoOfDate(d)) : [];
        count += rows.length;
        rows.forEach((c) => {
          if (c.name && names.indexOf(c.name) < 0) names.push(c.name);
        });
      }
      const parts = [count
        ? "这周 " + count + " 节课（" + names.join("、") + "）"
        : "这周没课"];
      if (todos) {
        const monIso = isoOfDate(mon);
        const sunIso = isoOfDate(new Date(mon.getFullYear(), mon.getMonth(), mon.getDate() + 6));
        const due = todos.filter((t) => t.due_date && t.due_date >= monIso && t.due_date <= sunIso);
        parts.push(due.length ? "待办这周到期 " + due.length + " 条" : "这周没有到期的待办");
      }
      return parts.join("；") + "。";
    }

    /* 「明天要做什么」：那一天几节课 + 那天到期的待办。 */
    if (askDay && !isToday) {
      const todosD = await openTodoList();
      if (!list && !todosD) return null;
      const iso = isoOfDate(askDay);
      const label = dayLabel(askDay);
      const rows = typeof coursesOnDate === "function" && list ? coursesOnDate(list, iso) : [];
      const parts = [rows.length
        ? label + " " + rows.length + " 节课：" + rows.map(courseLine).join("；") + "。"
        : label + "没课。"];
      if (todosD) {
        const due = todosD.filter((t) => t.due_date === iso);
        if (due.length) {
          parts.push("那天到期 " + due.length + " 条待办：" + due.map((t) => "「" + t.title + "」").join("、") + "。");
        }
      }
      return parts.join("");
    }

    const todos = await openTodoList();
    if (!list && !todos) return null;

    const parts = [];
    if (list) {
      const rows = typeof coursesOnDate === "function"
        ? coursesOnDate(list, isoOfDate(new Date())) : [];
      parts.push(rows.length
        ? "今天 " + rows.length + " 节课：" + rows.map(courseLine).join("；") + "。"
        : "今天没课。");
    }
    if (todos) {
      if (!todos.length) parts.push("待办也清空了。");
      else {
        const sorted = todos.slice().sort((a, b) =>
          String(a.due_date || "9999").localeCompare(String(b.due_date || "9999")));
        const first = sorted[0];
        parts.push("待办还有 " + todos.length + " 条没做"
          + (first && first.title ? "，最近的一条是「" + first.title + "」"
            + (first.due_date ? "（" + String(first.due_date).slice(5) + "）" : "") : "")
          + "。");
      }
    }
    return parts.join("");
  }

  /* 「还有几条待办 / 最早到期的是哪条」：数数与最近一条。
     只报事实，不排优先级、不说「你该先做」—— 排序是人的事。 */
  async function todoAnswer(q) {
    const wantCount = /(几条|多少条|几件|多少个|还剩).{0,5}(待办|任务|事)|(待办|任务).{0,5}(几条|多少条|几件|还剩|剩几)|(?:有|还有|剩下?).{0,3}(?:啥|什么|哪些).{0,4}(?:没做完|没做|没完成|未完成|要做|要干|要办)/.test(q);
    const wantNear = /(最早|最近|最先).{0,4}(到期|待办|任务|一件|事)|(先做|先干|先弄).{0,3}(哪|什么)|哪个最急|最急的|最紧的|最着急|最要紧|最赶/.test(q);
    if (!wantCount && !wantNear) return null;
    const todos = await openTodoList();
    if (!todos) return null;
    const todayIso = isoOfDate(new Date());
    const sorted = todos.slice().sort((a, b) =>
      String(a.due_date || "9999").localeCompare(String(b.due_date || "9999")));
    if (wantNear) {
      if (!todos.length) return "待办清空了，没有要赶的。";
      const f = sorted[0];
      if (!f.due_date) return "最早的一条是「" + f.title + "」，没定截止日。";
      const d = String(f.due_date);
      return "最早到期的是「" + f.title + "」（" + d.slice(5) + "）"
        + (d < todayIso ? "，已经过期了。" : d === todayIso ? "，就是今天。" : "。");
    }
    if (!todos.length) return "待办清空了，一件没剩。";
    const overdue = todos.filter((t) => t.due_date && String(t.due_date) < todayIso).length;
    return "还有 " + todos.length + " 条待办没做"
      + (overdue ? "，其中 " + overdue + " 条过期了" : "")
      + "。要问先做哪条，就说「最早到期的是哪条」。";
  }

  /* 兜底 = 「没听明白」这一种。口径要和学业规划一致（refusals.UNRECOGNIZED）：
     先说没听懂、不猜，再说清认什么，最后给一句能照着说的例子。
     「这个我接不住」那种说法是在承认自己不行，不是帮用户想下一句。
*/
  /* 兜底要按「你正站在哪一页」说话：在待办页说「我只认路」，
     人只会觉得它不知道自己在哪。 */
  function fallbackText() {
    const pg = pageOf();
    return "这句我没听明白，就不猜了 —— 在" + (PAGE_NAME[pg] || "这一页")
      + "我能帮的是" + (PAGE_CAN[pg] || "换到别的页、看天气")
      + "。要问路就说一句「从图书馆到东区餐厅」这样的；"
      + "问「今天天气怎么样」也行。";
  }

  /* 兜底也得给下一步。它是一堵墙时：答不上来，屏幕上什么都没有，只能自己想。
     有路线时给这条路的三个追问，没路线时给三个最常用的入口。
*/
  function fallbackAnswer() {
    if (routeOnMap()) {
      setOptions([
        { label: "这条路怎么走", say: "这条路怎么走" },
        { label: "还有多远", say: "还有多远" },
        { label: "清除路线", say: "清除路线" }
      ]);
    } else {
      setOptions([
        { label: "最近的食堂", say: "最近的食堂" },
        { label: "我在哪", say: "我在哪" },
        { label: "今天天气", say: "今天天气怎么样" }
      ]);
    }
    return fallbackText();
  }

  /* 顺序有讲究：
       ① 地图技能先跑 —— 「上课的楼怎么走」这种含敏感词、但确实是路线问题的，
          必须让它先拿到手，否则会被后面的拒答误伤。
       ② 寒暄（「你好」不能被当成不认识的地名）
       ③ 吃的（没给店名时列清单）
       ④ 天气
       ⑤ 时间
       ⑥ 接上一轮（多远 / 换一家 / 那食堂呢）—— 放在具体问答之后
          免得「食堂有什么」被「食堂」两个字抢走
       ⑦ 才轮到拒答
       ⑧ 都不沾边 → 兜底，也是拒答，不送模型。
*/
  /* 这一页有没有能用的地图实例。
     小Y 现在挂在每一页上，但只有地图页有 map —— 其余页面答路线会答成
     「地图页还没加载完」，听起来像在等一个永远不会来的东西。 */
  function hasMap() {
    return typeof map !== "undefined" && !!map
      && typeof map.setZoomAndCenter === "function";
  }

  /* 需要地图才答得准的问法。没地图时一律带去地图页，不硬猜、不装作查过。 */
  const MAP_ASK = /怎么走|怎么去|怎么到|咋走|咋去|带我去|带我过去|导航|路线|线路|多远|走多久|几分钟能到|我在哪|这是哪|定位|在哪|哪里有|哪儿有|哪有|位置|地图|缩放|放大|缩小/;

  function mapElsewhere() {
    const q = curQ || "";
    pendingOptions = [{
      label: "去地图上问这句",
      href: "nav.html?q=" + encodeURIComponent(q),
    }];
    return "这句得对着地图说 —— 这一页没有地图，我画不出路线。"
      + "点下面那颗按钮，我把你这句话原样带过去。";
  }

  /* ============ 页面技能：知道自己在哪一页，能替用户办这一页的事 ============
     小Y 现在挂在每一页上。地图页那套是画路线；别的页面没有地图，但每个页面
     都有自己的按钮和函数 —— 这一层把它们接进来，让「加一条待办」
     「我要发布寻物」当场办掉，而不是回一句「我只认路」。

     只调页面**自己的**入口：页面怎么校验、怎么提示，就还怎么来。
     这里不自己拼请求，也不替页面改状态 —— 出了错还是页面自己那套说法。
  */
  const PAGE_NAME = {
    home: "主页", plan: "学业规划", timetable: "时间表", reminder: "日程提醒",
    todo: "待办", mood: "心情日历", emotion: "情绪陪伴", quiz: "情绪测评",
    lostfound: "失物招领", canteen: "食堂", account: "我的",
    feedback: "反馈", map: "地图",
  };

  /* 每页「小Y 真的能做到」的那几件事。兜底句直接读这张表 ——
     所有页面念同一句「指路、看天气、换页面」时，在待办页问一句
     得到的是地图页的能力清单，等于答另一页的问题。 */
  const PAGE_CAN = {
    home: "看今天有几节课、有哪些待办，换到别的页",
    plan: "把目标说清楚让我排计划、清空对话重来",
    timetable: "问哪天有课、点格子改课、复制到下一周",
    reminder: "看哪天有什么要做、把做完的勾掉",
    todo: "加一条待办、数还有几条没做完",
    mood: "点某天选中、补记那天的感受",
    emotion: "陪你聊，或者带你去测评",
    quiz: "带你去情绪测评、说说结果怎么看",
    lostfound: "发布寻物 / 拾物、切到公告板",
    canteen: "按窗口看今天有什么、看窗口在哪儿",
    account: "改昵称、密码、邮箱、换主题",
    feedback: "把光标放进反馈框",
    map: "画路线、找地方、看天气",
  };

  const PAGE_HELP = {
    home: "这一页是主页：上面是今天还剩哪些课，下面是四个入口。想去别的页，说一句「去待办」就行。",
    plan: "这一页是学业规划：把目标说清楚（比如「期末数据结构冲 90 分」），我查完课表和空档就给你排。上面三个页签是时间表、待办、日程提醒。",
    timetable: "这一页是时间表：点格子改课，整周的课可以一次复制到下一周。",
    reminder: "这一页是日程提醒：按天列着要做的事，做完勾掉。",
    todo: "这一页是待办：上面一行加一条，下面按「今天 / 本周 / 以后」分组。说「加一条待办 明天交实验报告」，我直接替你加。",
    mood: "这一页是心情日历：点某一天选中它，下面的按钮能补记那天的感受，再往下是这段时间的记录。",
    emotion: "这一页是情绪陪伴：想说什么直接说，我不打分，也不劝你「想开点」。",
    quiz: "这一页是情绪测评：按最近两周的真实感受选，没有标准答案。",
    lostfound: "这一页是失物招领：公告板上是别人发的，切到「发布」能发自己的。说「我要发布寻物」我把表单打开。",
    canteen: "这一页是食堂：按窗口看今天有什么，点开能看窗口在哪儿。",
    account: "这一页是我的：昵称、密码、邮箱、语音方式、主题都在这儿。说「改昵称」「换夜间模式」，我直接替你打开。",
    feedback: "这一页是反馈：写清楚遇到什么，管理员会看到。",
    map: "这一页是地图：说「从图书馆到东区餐厅」，我把路线画在图上，还报多少米、几分钟。",
  };

  function pageOf() {
    const m = /([a-z0-9-]+)\.html$/.exec(location.pathname);
    const f = m ? m[1] : "index";
    const map = {
      index: "home", plan: "plan", planner: "timetable", reminder: "reminder",
      todo: "todo", "emotion-trend": "mood", "emotion-chat": "emotion",
      "emotion-quiz": "quiz", "emotion-result": "quiz", lostfound: "lostfound",
      canteen: "canteen", account: "account", feedback: "feedback", nav: "map",
    };
    return map[f] || "home";
  }

  /* 调页面自己的顶层函数。这些脚本都是普通 script，顶层 function 就挂在 window 上；
     找不到（页面改过名、脚本没加载）就返回 false，让上层回一句实话。 */
  function pageCall(name) {
    const fn = window[name];
    if (typeof fn !== "function") return false;
    try {
      fn.apply(null, Array.prototype.slice.call(arguments, 1));
      return true;
    } catch (e) {
      return false;
    }
  }

  /* 「加一条待办 明天交实验报告」→ 标题 + 日期。
     日期只认「今天/明天/后天/大后天」：绝对日期（12 月 3 日）交给待办页
     自己的日期框，在这儿猜错一天比不猜更麻烦。 */
  function parseTodoText(q) {
    const s0 = String(q || "").trim();
    if (!/^(帮我|请|麻烦你?|我想|我要)?\s*(加|添加|添|记|新增)(一?条|一个)?\s*待办/.test(s0)
      && !/^提醒我/.test(s0)) return null;
    let s = s0.replace(/^(帮我|请|麻烦你?|我想|我要)?\s*(加|添加|添|记|新增)(一?条|一个)?\s*待办[：:，,\s]*/, "");
    s = s.replace(/^提醒我[：:，,\s]*/, "");
    const d = new Date();
    d.setHours(0, 0, 0, 0);
    const pad = (n) => (n < 10 ? "0" + n : String(n));
    const iso = (x) => x.getFullYear() + "-" + pad(x.getMonth() + 1) + "-" + pad(x.getDate());
    const shift = (n) => { const x = new Date(d); x.setDate(x.getDate() + n); return iso(x); };
    let due = "";
    if (/大后天/.test(s)) { due = shift(3); s = s.replace("大后天", ""); }
    else if (/后天/.test(s)) { due = shift(2); s = s.replace("后天", ""); }
    else if (/明天|明日/.test(s)) { due = shift(1); s = s.replace(/明天|明日/, ""); }
    else if (/今天|今日/.test(s)) { due = shift(0); s = s.replace(/今天|今日/, ""); }
    s = s.replace(/^[\s，,。.、:：]+/, "").trim();
    if (s.length < 2) return null;
    return { title: s.slice(0, 60), due: due };
  }

  const PAGE_ACTS = {
    account: [
      /* 「我换过密码吗」是在问，不是在改 —— 落到下面的 /密码/ 规则会直接
         弹出改密码窗口，像被按了什么键。 */
      { re: /换过?密码|密码.{0,4}(改|换)过|密码是什么/, run: () => {
        return "密码只存加密后的，我读不出来，也不知道你上次什么时候改的 —— 想换就说「改密码」。";
      } },
      /* 「我叫什么 / 我邮箱是什么」是在问，不是要改 —— 落到下面 /昵称/、/邮箱/
         那两条会直接弹窗，像被按了什么键。先按页面上显示的值答一句。 */
      { re: /我(叫|是)什么|我叫啥|我的?昵称(是|叫)|昵称是什么/, run: () => {
        const el = document.getElementById("acc-nick-value") || document.getElementById("acc-name");
        const v = el ? (el.textContent || "").trim() : "";
        return v && v !== "—" ? "你叫「" + v + "」。" : "这页还没显示昵称 —— 点「昵称」能改一个。";
      } },
      { re: /我.{0,3}邮箱(是|多少|什么)|邮箱(是|多少|什么)|绑的?邮箱/, run: () => {
        const el = document.getElementById("acc-email-value");
        const v = el ? (el.textContent || "").trim() : "";
        return v && v !== "未填写" ? "你绑的邮箱是 " + v + "。" : "还没绑邮箱 —— 点「邮箱」能绑一个。";
      } },
      { re: /昵称|改个?名字/, run: () => pageCall("openNick") ? "昵称的窗口打开了，改完点保存。" : null },
      { re: /改密码|换密码|修改密码|重设密码|忘记密码|密码忘了/, run: () => pageCall("openPassword") ? "改密码的窗口打开了，按提示填两次。" : null },
      { re: /邮箱/, run: () => pageCall("openEmail") ? "邮箱设置打开了。" : null },
      { re: /夜间|深色|黑暗模式/, run: () => pageCall("setTheme", "dark") ? "换成夜间模式了。" : null },
      { re: /护眼/, run: () => pageCall("setTheme", "eye") ? "换成护眼配色了。" : null },
      { re: /浅色|白天模式|亮色/, run: () => pageCall("setTheme", "light") ? "换回浅色了。" : null },
      { re: /跟随系统/, run: () => pageCall("setTheme", "auto") ? "改成跟随系统了。" : null },
    ],
    lostfound: [
      /* 先分清「问」还是「发」：「有没有人捡到伞」是在打听，不是要发布。
         「捡到」若直接命中发布规则，会把用户推进表单、类型还选成拾获 ——
         他手上的东西没丢，却替别人发了一条启事。 */
      { re: /有没有|有人.{0,3}(捡|拾)|谁(捡|拾)|找到没/, run: () => {
        const q = document.getElementById("lf-q");
        if (q) q.focus();
        return "在上面的搜索框里查最快 —— 打「伞」「耳机」这样的词，公告板里审核过的都会列出来。";
      } },
      { re: /(发布|发一条|发个|我要发|帮我发).{0,8}(寻物|丢)|我.{0,4}丢了|我东西(丢|没)/, run: () => {
        if (!pageCall("setTab", "post")) return null;
        const r = document.getElementById("lf-kind-lost");
        if (r) r.checked = true;
        return "发布寻物的表单开了：写清丢的是什么、在哪儿丢的，提交后我等管理员审。";
      } },
      { re: /(发布|发一条|发个|我要发|帮我发).{0,8}(拾物|捡)|我捡到/, run: () => {
        if (!pageCall("setTab", "post")) return null;
        const r = document.getElementById("lf-kind-found");
        if (r) r.checked = true;
        return "发布拾物的表单开了：写清捡到什么、在哪儿捡的，失主看到会来认领。";
      } },
      { re: /公告板|别人.{0,3}发|有哪些/, run: () => pageCall("setTab", "board") ? "切到公告板了。" : null },
    ],
    todo: [
      /* 「有几条逾期」也含「几条」，必须排在数总数之前 —— 否则会答成
         「列表里 2 条」，把「逾期」听成「一共」。 */
      { re: /逾期|过期|超期|拖了多久|拖了几天/, run: async () => {
        const todos = await openTodoList();
        if (!todos) return null;
        const today = todayIso();
        const late = todos.filter((t) => t.due_date && t.due_date < today);
        if (!late.length) return "没有逾期的 —— 到期的都处理完了。";
        const head = late.slice(0, 3).map((t) =>
          "「" + t.title + "」（" + String(t.due_date).slice(5) + "）").join("、");
        return "有 " + late.length + " 条逾期：" + head + (late.length > 3 ? " 等" : "") + "。";
      } },
      { re: /几条|多少条/, run: () => {
        const box = document.getElementById("todo-list");
        if (!box) return null;
        const all = box.querySelectorAll(".todo-item");
        if (!all.length) {
          return "这一列表现在是空的 —— 说「加一条待办 明天交实验报告」，我替你加。";
        }
        const done = box.querySelectorAll(".todo-item.is-done").length;
        return "现在列表里 " + all.length + " 条，其中 " + done + " 条已经勾掉了。";
      } },
      { re: /^(帮我|请|麻烦)?\s*(加|添加|添|记|新增)|^提醒我|待办.{0,4}(加|添加|记)/, run: async (q) => {
        const t = parseTodoText(q);
        if (!t) {
          return /^(加|添加|添|记|新增)/.test(q)
            ? "想加什么？说「加一条待办 明天交实验报告」这样的。" : null;
        }
        if (typeof window.addTodo !== "function") return null;
        await window.addTodo(t.title, t.due, "");
        return "加好了：「" + t.title + "」" + (t.due ? "，截止 " + t.due : "，没定日期") + "。";
      } },
      /* 「把第一条标成完成」：直接点那颗勾，让页面自己走完（含撤销、分组重排）。
         小Y 只负责找到「还没做完的第一条」，不去碰 todos 数组。 */
      { re: /(第一条|第一个|第一项|最上面|头一条).{0,6}(完成|勾|做掉|打勾)|把.{0,8}(标成|标记).{0,3}完成/, run: () => {
        const row = document.querySelector("#todo-list .todo-item:not(.is-done):not(.is-pick)");
        if (!row) return "列表里没有还没做完的待办了。";
        const btn = row.querySelector(".todo-check");
        if (!btn) return null;
        const label = (btn.getAttribute("aria-label") || "").replace(/^标记完成[:：]\s*/, "");
        btn.click();
        return "把「" + (label || "第一条") + "」勾掉了。";
      } },
    ],
    emotion: [
      /* 「我最近很累」在这一页不是问路、也不是考它认不认识这个词 ——
         人是站在情绪陪伴页上，犹豫要不要开口。落到兜底
         （「这句我没听明白」），等于把刚鼓起的一点劲推回去。 */
      { re: /累|难受|焦虑|难过|想哭|压力|失眠|委屈|崩溃|烦躁/, run: () => {
        const el = document.getElementById("msg");
        if (el) el.focus();
        return "这一页就是聊这个的 —— 直接说就行，不用先想好怎么讲。";
      } },
      { re: /清空(对话|聊天|记录)|从头开始(聊|说)/, run: () => pageCall("clearChat") ? "对话清空了。想说什么，重新开始就行。" : null },
      { re: /测评/, run: () => {
        setTimeout(function () { location.href = "emotion-quiz.html"; }, 420);
        return "好，去情绪测评 —— 按最近两周的真实感受选就行。";
      } },
    ],
    canteen: [
      /* 营业时间**没有采集**（canteens.json 里就没有这个字段，页面也不显示）。
         所以不能答「点一个能看营业时间」—— 点开根本没有，
         等于替页面许了一个它做不到的承诺。 */
      { re: /几点(关|开|营业|打烊)|营业时间|打烊|最晚|最早|开到|关到/, run: () => {
        return "档口的营业时间我没采集 —— 这页只列今天有什么、在哪个窗口，"
          + "不写几点开门几点关。具体时间问一下窗口，或者看食堂门口贴的那张。";
      } },
      /* 这一页本身就是食堂，「食堂有什么好吃的」是关于当前页的问题。
         落到 notMappedAnswer 会答「「食堂」这类点图上没有」——
         人站在食堂页，被告知食堂不在图上。 */
      /* 距离要对着地图和定位算，这一页两样都没有。
         不编「东区最近」——把原话带去地图页，那边按位置挑。 */
      { re: /哪个|哪家|最近|近不近|远不远/, run: (q) => {
        if (!/食堂|餐厅|吃|饭/.test(q)) return null;
        setOptions([{ label: "去地图上问", href: "nav.html?q=" + encodeURIComponent("最近的食堂") }]);
        return "哪个近得对着地图和你的位置算 —— 这一页没有地图。"
          + "点下面那颗按钮，到地图上我按你的位置挑最近的食堂。";
      } },
      { re: /随便|你定|你选|帮我(选|挑)|挑一家|选一家|来一家|推荐一家|哪家好|换一家|换一个|再换/, run: canteenPickAnswer },
      { re: /食堂|窗口|好吃|吃啥|吃什么|推荐|有什么|有哪些|都有啥/, run: canteenPickAnswer },
    ],
    plan: [
      { re: /清空(对话|聊天|记录)|重新开始(聊|说)/, run: () => pageCall("clearPlanChat") ? "计划对话清空了，重新说一遍目标就行。" : null },
    ],
    mood: [
      /* 这页本来就是他自己这段时间的记录。答「去情绪陪伴」等于把人从
         有数据的页推到还没开口的页 —— 先告诉他这页能看什么。 */
      { re: /心情|情绪|状态|记录|日历|坚持/, run: () => {
        return "这页的日历就是你最近这段时间的记录 —— 点某一天选中它，"
          + "下面的按钮能看 / 补记那天的心情。想接着说几句，去「情绪陪伴」，那边我陪你聊。";
      } },
    ],
    feedback: [
      { re: /反馈|意见|建议|说说|吐槽/, run: () => {
        const el = document.getElementById("fb-content");
        if (!el) return null;
        el.focus();
        return "光标放进反馈框了，写完点提交就发出去。";
      } },
    ],
  };

  /* 跨页跳转。只认「去 / 打开 / 回」开头的话 —— 「食堂有什么」不是要走，
     是要问，别把人从这一页拽走。 */
  const GO_PAGES = [
    { re: /待办/, href: "todo.html", name: "待办" },
    { re: /学业规划|规划页/, href: "plan.html", name: "学业规划" },
    { re: /时间表|课表页/, href: "planner.html", name: "时间表" },
    { re: /日程提醒|提醒页/, href: "reminder.html", name: "日程提醒" },
    { re: /心情日历|心情记录/, href: "emotion-trend.html", name: "心情日历" },
    { re: /情绪陪伴|情绪页/, href: "emotion-chat.html", name: "情绪陪伴" },
    { re: /情绪测评|测评/, href: "emotion-quiz.html", name: "情绪测评" },
    { re: /失物招领|失物/, href: "lostfound.html", name: "失物招领" },
    { re: /食堂/, href: "canteen.html", name: "食堂" },
    { re: /我的|账号|账户/, href: "account.html", name: "我的" },
    { re: /反馈|意见|建议/, href: "feedback.html", name: "反馈" },
    { re: /地图|导航页/, href: "nav.html", name: "地图" },
    { re: /主页|首页/, href: "index.html", name: "主页" },
  ];

  function goPageAnswer(q) {
    /* 「能打开待办页吗」「帮我打开待办」也是换页，不是问能力。 */
    if (!/^(去|到|打开|回到|返回|我要去|我想去|带我去|看看|看下|进|能|可以|帮我|我想|我要)/.test(q)) return null;
    for (let i = 0; i < GO_PAGES.length; i++) {
      const g = GO_PAGES[i];
      if (!g.re.test(q)) continue;
      const here = (location.pathname.split("/").pop() || "").toLowerCase();
      if (here === g.href) return "你就在" + g.name + "这一页。";
      setTimeout(function () { location.href = g.href; }, 420);
      return "好，去" + g.name + "。";
    }
    return null;
  }

  /* 返回 null = 这一页接不住，交回下面那几支常规问答 */
  async function pageSkill(q) {
    const pg = pageOf();

    /* ① 「这一页能干什么」：先说清这页是干什么的 */
    if (/((这|本)(一)?页|这个页面|当前页|页面上)/.test(q)
      && /(能|可以|怎么|干什么|做什么|干嘛|用|玩|有什么|有哪些|点哪|点哪里|下一步)/.test(q)) {
      return PAGE_HELP[pg] || PAGE_HELP.home;
    }

    /* 「我该点哪里」「下一步点哪」：不指具体按钮（每页不同），
       给这一页的说明，比一句「没听明白」有用。 */
    if (/(点哪|点哪里|该点|下一步|怎么操作)/.test(q)) {
      return PAGE_HELP[pg] || PAGE_HELP.home;
    }

    /* ② 这一页自己的操作 */
    const acts = PAGE_ACTS[pg] || [];
    for (let i = 0; i < acts.length; i++) {
      if (!acts[i].re.test(q)) continue;
      try {
        const msg = await acts[i].run(q);
        if (msg) return msg;
      } catch (e) {
        return "这一步没办成 —— 你手动点一下试试，我这边看不到它为什么失败。";
      }
    }

    /* ③ 换一页继续。地图页有自己的「去某处」技能（画路线），不跟它抢。 */
    if (!hasMap()) {
      const go = goPageAnswer(q);
      if (go) return go;
    }
    return null;
  }

  async function answerLocally(rawQ) {
    /* 「第二个 / 最后一家」在解析前展开成上一轮那句 say。
       气泡里显示的仍是需求原文，只有判断用展开后的句子 —— 和纠错同一个思路。 */
    const ord = takeOrdinal(rawQ);
    /* 口语先擦一遍再匹配：气泡里显示的仍是原话，只有判断用擦洗后的句子 ——
       和「第二个」的展开是同一个思路。 */
    const q = voiceTidy(ord ? ord.say : rawQ);
    /* 图上没收录的设施（厕所 / 快递 / 医务室）先接住：
       往后走就会被「附近」那套抢走 —— 「食堂附近有厕所吗」会答成
       「最近的食堂是…」，等于答了另一个问题。 */
    /* 先看是不是在说「这一页」的事：『去待办』『我要发布寻物』都会被
       下面那支当成图上没收录的地名，那句话本身没错，但答的不是一件事。 */
    const here0 = await pageSkill(q);
    if (here0) return here0;
    /* 操作类（改密码 / 导入课表 / 换主题）排在找地方之前：
       这些问题里常带一个像地名的词，落到「不认识这个地方」最伤人。 */
    const how = howToAnswer(q);
    if (how) return how;
    /* 寒暄排在「不认识这个地方」之前：「到啦」会被拆成「到 + 啦」，
       然后答一句「地图上没有『啦』这个地方」。这类整句锚定的窄规则
       不会抢「到图书馆」那种真路线请求，所以放在这里最安全。 */
    const talk = smallTalk(q);
    if (talk) return talk;
    /* 一句「好烦」也该有回应：先接住情绪，再把情绪陪伴页指给他。 */
    const mood = moodAnswer(q);
    if (mood) return mood;
    /* 语音纠正排在找地方之前：「我说的是东区」里有个像地名的东西，
       落到「不认识这个地方」会被答成一句没头没尾的点位介绍。 */
    const fix = await correctAnswer(q);
    if (fix) return fix;
    /* 「下节课在哪个教室」「明天第一节课在哪个楼」问的是课表里的地点，
       不是地图上的点位 —— 落到「不认识这个地方」就答错了。
       条件里要求带「课」：否则「图书馆在哪个楼」也会被抢走。
       第二段收节次和「下一节」：「第二节课在哪」「下一节课在哪」都含「在哪」，
       不在这里先交给课表，就会被地图当成一个叫「第二节课」的地名。
       第三段是「九点半上课在哪」：钟点 + 课，问的仍是课表；
       只收同时带钟点和课/教室的句子，「现在几点」「图书馆几点关门」不受影响。 */
    if (/((在|去)?哪(个|间)?(教室|楼|教学楼|楼栋))|在哪(儿|里)?上(课)?|课.{0,6}(?:在哪|在哪里|在哪儿)$|谁教|哪个老师|老师是谁|老师叫(?:啥|什么)|任课老师|第\s*[零〇一二两三四五六七八九十\d]{1,3}\s*节|(?:头|前|后)\s*[一两二三四五六七八九十\d]{1,2}\s*节|最后一节|下一节|下节课|接下来.{0,3}课/.test(q) || GO_CLASS_ASK.test(q)
      || (/[零〇一二两三四五六七八九十\d]{1,3}\s*点\s*(?:半|一刻|三刻|[零〇一二两三四五六七八九十\d]{1,3})?/.test(q)
        && /课|上课|教室|教学楼/.test(q)
        && /在哪|哪里|哪儿|什么课|有课|上什么|几个/.test(q))) {
      const ttl = await coursesAnswer(q);
      if (ttl) return ttl;
    }
    /* 问的是时间、电话、手续，而不是「在图上哪个位置」。
       图上没画快递点、打印店、医务室，被问「几点开」「电话多少」时
       答「图上没有」是把问题听错了 —— 这类先让手册看看有没有原文。 */
    if (/(几点|时间|电话|号码|联系方式|怎么办|怎么开|怎么预约|怎么申请|怎么报销|如何|流程|材料|手续)/.test(q)
      && /(快递|医务室|校医院|打印|洗衣|澡堂|浴室|开门|关门|营业)/.test(q)
      /* 「校医院怎么走」问的是路，不是电话 —— 这一条留给地图那支。 */
      && !/怎么走|怎么去|在哪|路线|导航|多远/.test(q)) {
      const offB = await offTopicAnswer(q);
      if (offB) return offB;
    }
    /* 「离放假还有多久」里的「放假还」也会被当地名，先交给学期进度。 */
    if (/离放假|多久放假|还有多久放|什么时候放假|几号放假/.test(q)) {
      const tm0 = termAnswer(q);
      if (tm0) return tm0;
    }
    /* 「离下课还有几分钟」里的「下课还」会被当成一个地名。
       带「下课 / 上课 + 还剩」的，先交给课表。 */
    if (/(离|还有|还剩|差).{0,4}(下课|上课)|(下课|上课).{0,4}(还有|还剩)/.test(q)) {
      const ce = await coursesAnswer(q);
      if (ce) return ce;
    }
    /* 「学籍证明在哪开」「档案在哪」里的「在哪」不是问路：这些是手续，
       答案在手册里。落到「得对着地图说」等于把问题答成了另一个。
       只在真有事务名词时才抢 —— 「图书馆在哪」这类不受影响。 */
    if (/(证明|档案|成绩单|学籍|在读|教材|课本|手续|流程|报销|缴费|补办|挂失|贷款|户口|体检|疫苗|选课|补考|缓考|休学|转专业|保研|四六级|论文|答辩|实习|毕业|报到证|三方)/.test(q)
      && /(在哪|哪里|怎么|如何|什么时候|几号|流程|材料|需要|要什么)/.test(q)) {
      const offA = await offTopicAnswer(q);
      if (offA) return offA;
    }
    const nm = notMappedAnswer(q);
    if (nm) return nm;
    /* 没有地图的页面上，路线/位置类问题在往下走之前先接住。
       排在 notMappedAnswer 之后：「厕所在哪」那种「图上根本没有」的回答
       比「去地图问」更有用，得让它先说完。 */
    /* 「图书馆开放时间」是名词短语，会被地图那支当成「去图书馆」，
       回一句「这句得对着地图说」—— 但它问的是几点关门，不是路。
       只有这两个词先交给手册/转介，别的还是地图优先。 */
    if (/(开放时间|营业时间)/.test(q)) {
      const off0 = await offTopicAnswer(q);
      if (off0) return off0;
    }
    if (!hasMap() && MAP_ASK.test(q)) return mapElsewhere();
    const nav = await runMapSkill(q);
    if (nav) return nav;
    /* 「图书馆在哪个楼」：图上有这个点，但点位只有经纬度、没有楼栋号。
       与其回一句「没听明白」，不如把它标出来，顺带给出下一句能说的话。 */
    const mb = q.match(/^(.{2,12}?)(?:在|是)哪(?:个|一)?(?:楼|栋|楼栋|教学楼|位置|地方)(?:啊|呢|呀)?$/);
    if (mb && hasMap()) {
      const one = resolveSpot(mb[1]);
      if (one.kind === "one") {
        focusSpot(one.spot);
        return "「" + one.spot.name + "」在图上标着呢，我把它放到屏幕中间了。"
          + "要过去就说「带我去" + one.spot.name + "」。";
      }
      if (one.kind === "offmap") return offMapAnswer(one.name);
      if (one.kind === "none") return unknownPlaceAnswer(mb[1]);
    }
    /* 没有地图的页面上，「去东区餐厅」这种没点名的地点问题，
       与其猜一个不认识的地名，不如带到地图页去说。
       这一步必须排在 smallTalk 之后：「到啦」「到宿舍了」也以「到」开头，
       先带走的话，人会收到「这句话得对着地图说」。 */
    if (!hasMap() && /^(去|到|带我)/.test(q)) return mapElsewhere();
    const food = await foodAnswer(q);
    if (food) return food;
    const queue = queueAnswer(q);
    if (queue) return queue;
    const picky = await undecidedAnswer(q);
    if (picky) return picky;
    const far = tooFarAnswer(q);
    if (far) return far;
    const wx = weatherAnswer(q);
    if (wx) { lastKind = "weather"; return wx; }
    const dt = dateAnswer(q);
    if (dt) { lastKind = "date"; return dt; }
    const term = termAnswer(q);
    if (term) return term;
    /* 课表和待办都放在转介之前：漏在转介后面时，「今天有课吗」会被
       OFF_TOPIC 归到「课表和学习」推去学业规划，而答案其实就在账号里。 */
    const tt = await coursesAnswer(q);
    if (tt) return tt;
    /* 「那明天呢」：上一轮答的是课表，这一句就只是换了日子。 */
    const fu = followUpDay(q);
    if (fu && lastKind === "courses") {
      /* 「那这周呢」问的是整周还剩几节，不是某一天有没有课。 */
      const again = await coursesAnswer(
        /^(?:这|本)(?:个)?(?:周|礼拜|星期)$/.test(fu) ? "这周还有几节课"
          : /^下(?:个)?(?:周|礼拜|星期)$/.test(fu) ? "下周有几节课"
            : fu + "有课吗");
      if (again) return again;
    }
    /* 同一句「那明天呢」接在天气/日期后面，问的是那份预报和那个星期几。
       不按上一轮分流的话，只能回一句「没听明白」—— 而这恰恰是语音里
       最省事的一种追问：不用重复整句，只换一个日子。 */
    if (fu && lastKind === "weather") {
      const wx2 = weatherAnswer(fu + "天气怎么样");
      if (wx2) return wx2;
    }
    if (fu && lastKind === "date") {
      const dt2 = dateAnswer(fu + "是星期几");
      if (dt2) return dt2;
    }
    const today = await todayPlanAnswer(q);
    if (today) return today;
    const todoN = await todoAnswer(q);
    if (todoN) return todoN;
    /* 失物排在转介之前：公告板里真有这条启事时，直接报出来比
       「去失物招领看更准」有用；查不到再退给转介/兜底。 */
    const lf = await lostAsk(q);
    if (lf) return lf;
    const ctx = contextAnswer(q);
    if (ctx) return ctx;
    const off = await offTopicAnswer(q);
    if (off) return off;
    return fallbackAnswer();
  }

  async function ask(rawText) {
    const q = String(rawText || "").trim();
    curQ = q;
    /* 这一轮是不是「用嘴问的」在这里取走：读晚了会被下一轮的问法串味，
       读早了（识别还没收尾）又拿不到。 */
    const byVoice = pendingVoiceAsk;
    pendingVoiceAsk = false;
    ctlTurn = false;
    if (!q || busy) return;
    /* 改用手打字 / 点胶囊 / 点常用入口 = 不用嘴了：正在开着的麦克风（连着听
       的那一轮）先收掉，否则答完它会把环境里的半句话当成下一问发上来。
       状态条上的「在听…」也要一起撤 —— 麦克风都关了还挂着，看起来像还在录。 */
    if (listening) abortListen();
    hideTip();

    busy = true;
    turn += 1;
    pendingOptions = [];
    clearOptions();          // 旧候选已经过期，留着会点错
    clearReplay();           // 上一次的重听按钮一起摘掉，屏幕上只留最新一条
    stopSpeak();
    fab.classList.add("is-busy");
    input.disabled = true;
    sendBtn.disabled = true;

    if (body) body.setAttribute("aria-busy", "true");
    push("me", mdLite(q));
    const wait = pushTyping();

    const t0 = Date.now();
    let reply = "";
    try {
      reply = await answerLocally(q);
    } catch (e) {
      /* 没有地图的页面上，抛错的多半是「要地图才答得了」的那几支
         （读点位、算距离）。与其说「没处理过来」，不如直接把人送去地图页。 */
      reply = hasMap()
        ? "刚才那句话没处理过来（不是你没说清）。再说一次，或者点下面的常用入口。"
        : mapElsewhere();
    }

    /* 本地回答是毫秒级的。直接替换会让「正在想」三点一闪而过，
       看起来像卡了一下 —— 补到 320ms，读起来才像「想了一下再回答」。 */
    const gap = Date.now() - t0;
    if (gap < 320) await new Promise(r => setTimeout(r, 320 - gap));

    fillTyping(wait, mdLite(reply));
    /* 朗读失败（没有语音包、被系统策略拦住）不该把对话卡死：
       后面还有 busy=false 要执行，抛在这儿输入框就再也解不开了。 */
    if (pendingOptions.length) {
      pushOptions(pendingOptions);
      pendingOptions = [];
    }
    /* 没听清想再听一遍：按钮挂在刚这条回答上，不用把问题重问一遍。
       控制回执不覆盖 lastReply，见 ctlTurn。 */
    if (!ctlTurn) {
      lastReply = reply;
      /* 「我刚才问的是什么」要用它。控制回执和纠正句都不算新问题。 */
      if (!keepQuestion) lastQuestion = q;
    }
    ctlTurn = false;
    keepQuestion = false;
    addReplay(wait, reply);
    /* 用嘴问的接回听：麦克风自己亮起来是有代价的（会录到环境音），
       所以只有这一种问法续，打字问完就停在那儿。
       声音和收尾是两件事：哑着的回答也要走这里，否则「别念了」之后
       连续对话就断了。 */
    try { speak(reply, { chain: byVoice }); } catch (e) { /* 静默降级成只看文字 */ }

    if (body) body.removeAttribute("aria-busy");
    busy = false;
    fab.classList.remove("is-busy");
    input.disabled = false;
    sendBtn.disabled = false;
    // 手机上不要抢焦点：openPanel / setMin 都特意判了
    //   `pointer: coarse`（软键盘一弹，面板上半截被顶出视口），这里也要判；
    //   否则每答一句键盘就弹回来盖住气泡。同一套判断，不再各写各的。
    if (!window.matchMedia("(pointer: coarse)").matches) {
      input.focus({ preventScroll: true });
    }
  }

  /* ======================= 六、面板 ======================= */

  function welcomeText() {
    const g = GREET[dayPart()];
    /* 没有语音识别的浏览器（Safari / Firefox）连话筒都不出现，
       开场白再教人「点一下话筒」，就是在指一个不存在的东西。 */
    let how = "打字问";
    if (canSTT) how = MODE === "hold" ? "按住话筒说一句" : "点一下话筒说一句";
    if (!hasMap()) {
      return g + "，我是小Y。你现在在「" + (PAGE_NAME[pageOf()] || "这一页") + "」，"
        + how + "「这页能干什么」，我把这一页的事说给你听；"
        + "想换地方就说「去待办」「去地图」；要问怎么走也行，我把你带到地图页去画。";
    }
    return g + "，我是小Y。"
      + how + "「从图书馆到东区餐厅」，我直接把路线画在图上；"
      + "食堂有几处、今天什么天气，也能问。课表和心情那些，得去对应页面问。";
  }

  function hideHello() {
    if (!hello || hello.hidden) return;
    hello.hidden = true;
    try { localStorage.setItem(HELLO_KEY, "1"); } catch (e) { /* 隐私模式：下次再冒一次，不算错 */ }
  }

  /* 收起/展开。收起只隐藏正文与输入区，对话内容留在 DOM 里 ——
     展开还是刚才那几条，不会因为看一眼地图就把上下文丢掉。 */
  function setMin(on) {
    panel.classList.toggle("is-min", !!on);
    if (minBtn) {
      minBtn.setAttribute("aria-expanded", on ? "false" : "true");
      minBtn.setAttribute("aria-label", on ? "展开对话"
        : (hasMap() ? "收起面板看地图" : "收起面板"));
    }
    if (!on && !window.matchMedia("(pointer: coarse)").matches) {
      setTimeout(function () { input.focus({ preventScroll: true }); }, 140);
    }
  }

  /* 画完路线之后：角标写距离（收起状态也看得见），窄屏自动收起让出地图。
     只收窄屏：桌面下面板本来就缩在右下角，收起来反而多一步。
*/
  function noteRoute(meters, mins) {
    if (badge) {
      badge.textContent = !meters ? "已画好"
        : meters >= 1000 ? (meters / 1000).toFixed(1) + " 公里" : meters + " 米";
      badge.hidden = false;
    }
    if (window.matchMedia("(pointer: coarse)").matches) {
      setTimeout(function () {
        if (!panel.hidden && !panel.classList.contains("is-min")) setMin(true);
      }, 1600);
    }
  }

  function openPanel() {
    if (!panel.hidden) return;
    panel.hidden = false;
    fab.setAttribute("aria-expanded", "true");
    hideHello();
    if (!started) {
      started = true;
      push("ai", mdLite(welcomeText()));
      /* 第一屏给三个例子：人第一次用不知道能问什么，打字和说话都有门槛。
         没有地图的页面上，「去东区餐厅」点下去只会被送到地图页，
         不如直接给这三颗 —— 它们在这一页当场就有结果。 */
      pushOptions(hasMap() ? [
        { label: "去东区餐厅", say: "去东区餐厅" },
        { label: "食堂在哪", say: "食堂在哪" },
        { label: "今天天气", say: "今天天气怎么样" }
      ] : [
        { label: "这页能干什么", say: "这页能干什么" },
        { label: "今天天气", say: "今天天气怎么样" },
        { label: "去地图", say: "去地图" }
      ]);
    }
    /* 手机上不自动聚焦：软键盘一弹，面板上半截会被顶出视口 */
    if (!window.matchMedia("(pointer: coarse)").matches) {
      setTimeout(function () { input.focus({ preventScroll: true }); }, 140);
    }
    explainNoVoice();
  }

  /* 没有话筒时说明一句为什么，否则人只会以为功能坏了。
     每个标签页只说一次（sessionStorage），别每次开面板都念一遍。 */
  function explainNoVoice() {
    if (canSTT) return;
    let seen = "";
    try { seen = sessionStorage.getItem("yNoVoiceNote") || ""; } catch (e) { seen = ""; }
    if (seen) return;
    try { sessionStorage.setItem("yNoVoiceNote", "1"); } catch (e) { /* 隐私模式：下次再说一遍 */ }
    showTip(SR
      ? "语音识别只在 https 或 localhost 下能用，打字问一样准。"
      : "这个浏览器没有语音识别（Chrome / Edge 有），打字问一样准。");
    setTimeout(hideTip, 6000);
  }

  function closePanel() {
    if (panel.hidden) return;
    abortListen();
    stopSpeak();
    hideTip();
    setMin(false);           // 下次打开是完整面板，不是上次收起的样子
    panel.hidden = true;
    fab.setAttribute("aria-expanded", "false");
    fab.focus({ preventScroll: true });
  }

  /* ======================= 六点五、显示开关 ======================= */

  /* 地图页「我的位置」那一排的滑块：小Y语音助手要不要出现。
     关掉 = 悬浮球和对话面板一起藏起来，并把正在念的语音停掉 ——
       只藏球不停嘴的话，页面上没人说话了却还有声音，比不关更怪。
     状态记本机：嫌它挡视线的人，下次进来不想再关一遍。
     和「我的」页那一行是**同一个键、同一个名字**（小Y语音助手）：
       一个管看不看得见，念不念出来仍由对话里的「别念了 / 念给我听」控制。
*/
  const FAB_KEY = "yFabOn";
  const fabToggle = document.getElementById("y-fab-toggle");
  const fabWrap = document.querySelector(".y-fab-wrap");

  function applyFabVisible(on) {
    if (fabWrap) fabWrap.hidden = !on;
    if (fabToggle) fabToggle.checked = on;
    if (on) return;
    hideHello();
    if (!panel.hidden) closePanel();
  }

  /* 关掉之后球就没了，页面上不留任何入口 —— 得当场说一句"去哪儿打开"，
     否则用户只会以为坏了。开关就在旁边，指回它自己就够了。 */
  function fabFeedback(on) {
    if (typeof announce === "function") {
      announce(on ? "小Y语音助手已显示" : "小Y语音助手已隐藏，用旁边这个开关可以再打开");
    }
    if (typeof toast === "function") {
      toast(on ? "小Y语音助手已显示，要去哪儿跟我说"
        : "已隐藏小Y语音助手 —— 旁边这个开关可以再打开", on ? "ok" : "info");
    }
  }

  if (fabToggle) {
    fabToggle.addEventListener("change", function () {
      applyFabVisible(fabToggle.checked);
      try {
        localStorage.setItem(FAB_KEY, fabToggle.checked ? "1" : "0");
      } catch (e) { /* 隐私模式：这次生效即可
*/ }
      // 关掉之后焦点留在开关上（closePanel 会把焦点给那颗已经隐藏的球）
      if (!fabToggle.checked) fabToggle.focus({ preventScroll: true });
      fabFeedback(fabToggle.checked);
    });
  }

  (function initFabVisible() {
    let on = true;
    try { on = localStorage.getItem(FAB_KEY) !== "0"; } catch (e) { on = true; }
    applyFabVisible(on);
  })();

  /* ======================= 七、事件 ======================= */

  fab.addEventListener("click", function () {
    /* 收起状态下点悬浮球 = 想回到对话，不是想关掉 —— 先展开。
       只有「完整面板」时再点它才是关闭。 */
    if (panel.hidden) openPanel();
    else if (panel.classList.contains("is-min")) setMin(false);
    else closePanel();
  });
  closeBtn.addEventListener("click", closePanel);
  if (minBtn) {
    minBtn.addEventListener("click", function () {
      setMin(!panel.classList.contains("is-min"));
    });
  }

  /* 一边念一边打字 = 想插话。停掉朗读，别跟人抢话；
     点话筒也一样（startListen 里会先 stopSpeak）。 */
  input.addEventListener("input", function () {
    if (panel.classList.contains("is-speaking")) { stopSpeak(); hideTip(); }
  });

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    const q = input.value;
    input.value = "";
    ask(q);
  });

  /* 「在说…（点一下停）」：念长回答时，人想插话就得能一键掐掉 */
  if (tip) {
    tip.addEventListener("click", function () {
      if (!tip.classList.contains("is-stop")) return;
      stopSpeak();
      hideTip();
    });
  }

  /* 小窗（收起看地图）里的那个「停」：状态条在小窗下是隐藏的，
     不给一个按钮就只能先展开再停。 */
  if (stopSpeakBtn) {
    stopSpeakBtn.addEventListener("click", function (e) {
      e.stopPropagation();
      stopSpeak();
      hideTip();
    });
  }

  /* 正在念的时候点这段回答 = 别念了。听到一半想让它停，人的第一反应是
     点那段文字，不是回上面找那行状态条。只认气泡本身：点候选胶囊、点输入框
     都不该停 —— 那些是「我要问下一句」，不是「别说了」。 */
  body.addEventListener("click", function (e) {
    if (!panel.classList.contains("is-speaking")) return;
    if (!e.target.closest || !e.target.closest(".y-bubble")) return;
    stopSpeak();
    hideTip();
  });

  /* 两种说话方式，由「我的 → 语音对话方式」切换：
       tap —— 点一下开始，再点一下结束（默认，适合连着问几句）
       hold —— 按住说、松开结束（适合一口气说长句）
     两种都靠浏览器识不要在停顿后自己收尾，所以 hold 松手只是「提前结束」。
*/
  if (mic && canSTT) {
    mic.hidden = false;
    if (MODE === "hold") {
      mic.setAttribute("aria-label", "按住说话，松开结束");
      mic.addEventListener("pointerdown", function (e) {
        e.preventDefault();
        try { mic.setPointerCapture(e.pointerId); } catch (err) { /* 老浏览器没有，不影响 */ }
        startListen();
      });
      mic.addEventListener("pointerup", function (e) { e.preventDefault(); stopListen(); });
      mic.addEventListener("pointercancel", stopListen);
      /* 按住时也会补一个 click，不要让它再 toggle 一次（否则松手立刻又开听）。
         但键盘激活（Enter / 空格）没有「按住」这回事：detail === 0 的 click
         一律走「按一下开、再按一下停」，否则键盘和读屏用户在这个模式下
         根本用不了语音 —— 按下去什么也不会发生。 */
      mic.addEventListener("click", function (e) {
        e.preventDefault();
        if (e.detail !== 0) return;
        if (listening) stopListen();
        else startListen();
      });
    } else {
      mic.setAttribute("aria-label", "点一下说话（再点一下结束）");
      mic.addEventListener("click", function (e) {
        e.preventDefault();
        if (listening) stopListen();
        else startListen();
      });
    }
  } else if (mic) {
    mic.hidden = true;
  }

  /* 面板里的点击不能冒到地图上：nav.js 全局监听点选，会把「点按钮」当成
     「在地图上选点」，顺便把起点改掉。
*/
  panel.addEventListener("pointerdown", function (e) { e.stopPropagation(); });
  panel.addEventListener("click", function (e) { e.stopPropagation(); });

  /* 第一次碰面板就解锁语音合成；键盘用户第一次按键同理 */
  panel.addEventListener("pointerdown", unlockTTS, { once: true });
  panel.addEventListener("keydown", unlockTTS, { once: true });

  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape" || panel.hidden) return;
    /* 收起状态按 Esc 先展开（人想回到对话），再按一次才关掉 */
    if (panel.classList.contains("is-min")) { setMin(false); return; }
    closePanel();
  });

  /* 离开页面时把还在念的语音掐掉，否则后台会一直读 */
  window.addEventListener("pagehide", function () { stopSpeak(); });

  /* 切到别的标签页、手机按 home：念的停掉，听的收掉。
     后台念是对着空气说话；后台开着麦克风会一直录环境音，还费电。
     回前台不自动恢复 —— 人已经不知道刚才念到哪了，重新问一句更清楚。 */
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState !== "hidden") return;
    stopSpeak();
    hideTip();
    abortListen();
  });

  /* 首次进站的一次性招呼：2.4 秒后冒出来，9 秒后自己收。
     不做成必读引导 —— 地图页的主任务是把人送到目的地，这个只是捎带。 */
  (function firstVisit() {
    let seen = "";
    try { seen = localStorage.getItem(HELLO_KEY) || ""; } catch (e) { seen = ""; }
    if (seen) return;
    setTimeout(function () { if (panel.hidden) hello.hidden = false; }, 2400);
    setTimeout(hideHello, 9000);
  })();

  /* 从别的页面带着问题过来：`nav.html?q=…` 打开面板并直接问。
     `?y=1` 只是把小Y叫出来，不带问题。
     等地图就绪再问 —— 地图是异步初始化的，抢在前面问会答成「还没加载完」。 */
  (function openByUrl() {
    let params = null;
    try { params = new URLSearchParams(location.search); } catch (e) { params = null; }
    if (!params) return;
    const q = String(params.get("q") || "").trim();
    const wantY = params.get("y") || "";
    if (!q && wantY !== "1" && wantY !== "chat") return;
    if (!fabWrap || fabWrap.hidden) return;      // 用户关过小Y，别硬掀开
    openPanel();
    if (!q) return;
    let tries = 0;
    (function waitMap() {
      if (hasMap() || tries++ > 40) { ask(q); return; }
      setTimeout(waitMap, 100);
    })();
  })();
})();
