// @ts-check
/* 答题页：按 `?scale=` 渲染对应量表，提交后计分、存本地、跳结果页。
 *
 * ## 五种交互形态
 *   scale4（PHQ）  4 个横排选项，一题一行
 *   scl5（SCL-90） 5 个横排选项，从「从无」到「严重」，分值 1~5
 *   scale5（大五） 5 个横排选项（字更长，允许换行）
 *   binary（MBTI） 两段话上下排，整块可点 —— 二选一的选项是完整句子，
 *                  做成小胶囊会读不清
 *   disc（DISC）   每组 4 个词，每个词两个标记「最像 / 最不像」
 *
 * ## 一句提醒
 * 提交前必须**全部作答**，但 DISC 允许先只标「最像」——
 * 有些组四个词都不太像，硬逼人标「最不像」会得到假数据。
 * 所以 DISC 的完成条件是「每组至少有最像」，最不像可选。
 */

requireAuth();
renderTopbar("emotion");
hydrateIcons();

const runParams = new URLSearchParams(location.search);
const SCALE_ID = runParams.get("scale") || "phq-lite";
const SCALE = quizScale(SCALE_ID);

/* ⚠️ 变量声明必须在 boot() 之前：`let` 存在暂时性死区，
   在声明之前调用 boot() 会抛出「Cannot access 'plan' before initialization」，
   页面仅渲染骨架屏。 */
/** @type {any[]} */
let answers = [];
/** @type {any} */
let plan = null;
/** 提交是否在飞。★ 必须置位在第一个 await 之前：按钮 disabled 只挡鼠标，
 *  回车/连点仍会再进来一次，一次测评就写两条记录（看板的测评数和趋势都会翻倍）。 */
let submitting = false;

if (!SCALE) {
  document.getElementById("run-title").textContent = "没有这个测评";
  document.getElementById("run-sub").textContent = "链接里的测评名称不认识，回测评中心重新选一个。";
  document.getElementById("quiz").innerHTML =
    `<p class="muted" style="margin:0;">找不到「${escapeHtml(SCALE_ID)}」。</p>`;
  // 未知量表时把作答控件一起收掉：进度条会显示「0 / 0」，提交按钮点了也没反应，
  // 留着只会让人以为是页面坏了。
  for (const sel of [".quiz-progress", "#quiz-pager", "#quiz-disclaimer"]) {
    const node = document.querySelector(sel);
    if (node) /** @type {HTMLElement} */ (node).hidden = true;
  }
  const dead = document.getElementById("btn-submit");
  if (dead && dead.parentElement) /** @type {HTMLElement} */ (dead.parentElement).hidden = true;
}

function boot() {
  document.title = `${SCALE.name} · 答题 · 校园 AI 助手`;
  document.getElementById("run-title").textContent = SCALE.name;
  // ⚠️ sub 里本来就带「90 题 · 十项因子」，再拼一次「共 90 题」会变成
  //   「SCL-90 · 90 题 · 十项因子 · 共 90 题」—— 副标题里同一个数字出现两遍。
  const countPart = /\d+\s*题/.test(SCALE.sub) ? "" : ` · 共 ${SCALE.count} 题`;
  document.getElementById("run-sub").textContent =
    `${SCALE.sub}${countPart} · 约 ${SCALE.minutes} 分钟`;

  plan = quizPlan(SCALE_ID);
  answers = quizBlank(SCALE_ID);

  document.getElementById("quiz-total").textContent = String(plan.count);
  document.getElementById("quiz-tip").textContent = tipText(SCALE.kind);
  if (SCALE.note) document.getElementById("quiz-disclaimer").textContent = SCALE.note;

  renderAll();
  updateProgress();

  document.getElementById("btn-submit").addEventListener("click", submit);
  // 事件委托：题量大（93 题），不给每个选项单独绑
  document.getElementById("quiz").addEventListener("click", onPick);
  document.getElementById("quiz").addEventListener("keydown", onKey);
  // 翻页条（按钮是每次重渲染出来的，所以用委托）
  const pager = document.getElementById("quiz-pager");
  if (pager) {
    pager.addEventListener("click", (ev) => {
      const b = /** @type {HTMLButtonElement} */ (/** @type {HTMLElement} */ (ev.target)
        .closest("[data-pg]"));
      if (!b || b.disabled) return;
      goPage(b.getAttribute("data-pg") === "next" ? page + 1 : page - 1);
    });
  }
  // 未答清单里的题号：点一下跳到那一题
  const missBox = document.getElementById("quiz-missing");
  if (missBox) {
    missBox.addEventListener("click", (ev) => {
      const chip = /** @type {HTMLElement} */ (ev.target).closest("[data-no]");
      if (!chip) return;
      const no = Number(chip.getAttribute("data-no"));
      if (!no) return;
      goPage(Math.floor((no - 1) / PAGE_SIZE));
      markMissing(no);
    });
  }
}

function tipText(kind) {
  if (kind === "disc") return "每组选一个「最像你」的，再选一个「最不像你」的；两个不能是同一个词。";
  if (kind === "binary") return "两句话里选更像你的那一句，不用纠结，选第一反应。";
  if (kind === "scl5") return "按最近一周的实际情况选，五个档位从「从无」到「严重」，不用反复斟酌。";
  if (kind === "scale5") return "按平时的样子选，不要想「应该怎样」。";
  return "请按最近两周的实际情况作答。";
}

/* ---------------- 渲染（每 5 题一页） ----------------
 * 为什么要分页：SCL-90 是 90 题、MBTI 是 93 题，一屏一次性排下来等于让人
 * 滚一条几百屏的长表，答到一半就不知道自己在第几题、还剩多少。
 * 每页 5 题 + 「第 3 / 19 页」，一屏看得完，也知道尽头在哪。
 *
 * ⚠️ `data-i` 一律用**全局题号**，不是页内序号 —— 答案数组是按全局下标存的，
 *    用页内序号会让第二页的答案盖掉第一页。
 */
const PAGE_SIZE = 5;
let page = 0;

function pageCount() {
  return Math.max(1, Math.ceil((plan ? plan.count : 0) / PAGE_SIZE));
}

function renderAll() {
  const box = document.getElementById("quiz");
  const from = page * PAGE_SIZE;
  const items = plan.items.slice(from, from + PAGE_SIZE);
  if (SCALE.kind === "binary") box.innerHTML = renderBinary(items, from);
  else if (SCALE.kind === "disc") box.innerHTML = renderDisc(items, from);
  else box.innerHTML = renderScale4or5(items, from);

  paintSelected(from);       // 翻回上一页时把已经选过的重新点亮
  renderPager();
}

/** 每种「横向几档」的量表用自己的选项文案：PHQ 是 0~3，SCL-90 是 1~5 */
function scaleOpts() {
  if (SCALE.kind === "scl5") return SCL_OPTIONS;
  if (SCALE.kind === "scale5") return BIG5_OPTIONS;
  return PHQ_OPTIONS;
}

function renderScale4or5(items, from) {
  const opts = scaleOpts();
  return items.map((it, j) => {
    const i = from + j;
    return `
    <div class="field quiz-item">
      <div class="quiz-label" id="q-label-${i}">
        <span class="q-no">${i + 1}</span>${escapeHtml(it.q)}
      </div>
      <div class="opts opts-${opts.length}" role="radiogroup" aria-labelledby="q-label-${i}">
        ${opts.map((o) => `
          <span class="poi" role="radio" aria-checked="false" tabindex="0"
                data-i="${i}" data-v="${o.v}">${escapeHtml(o.t)}</span>`).join("")}
      </div>
    </div>`;
  }).join("");
}

function renderBinary(items, from) {
  return items.map((it, j) => {
    const i = from + j;
    return `
    <div class="field quiz-item">
      <div class="quiz-label" id="q-label-${i}"><span class="q-no">${i + 1}</span>${escapeHtml(it.q)}</div>
      <div class="opt2" role="radiogroup" aria-labelledby="q-label-${i}">
        <button type="button" class="opt2-btn" role="radio" aria-checked="false"
                data-i="${i}" data-v="${it.a.k}">
          <b>A</b><span>${escapeHtml(it.a.t)}</span>
        </button>
        <button type="button" class="opt2-btn" role="radio" aria-checked="false"
                data-i="${i}" data-v="${it.b.k}">
          <b>B</b><span>${escapeHtml(it.b.t)}</span>
        </button>
      </div>
    </div>`;
  }).join("");
}

function renderDisc(items, from) {
  return items.map((set, j) => {
    const i = from + j;
    const order = discShowOrder(i);
    return `
    <div class="field quiz-item disc-item" data-set="${i}">
      <div class="quiz-label" id="q-label-${i}">
        <span class="q-no">${i + 1}</span>选一个最像你的，再选一个最不像的
      </div>
      <div class="disc-grid" role="group" aria-labelledby="q-label-${i}">
        ${order.map((k) => `
          <div class="disc-word">
            <span class="disc-text">${escapeHtml(set.words[k])}</span>
            <span class="disc-tags">
              <button type="button" class="disc-tag" data-i="${i}" data-k="${k}" data-role="most"
                      aria-pressed="false">最像</button>
              <button type="button" class="disc-tag" data-i="${i}" data-k="${k}" data-role="least"
                      aria-pressed="false">最不像</button>
            </span>
          </div>`).join("")}
      </div>
    </div>`;
  }).join("");
}

/** 把当前页已经答过的题重新点亮（翻页、重渲染后都要走一次） */
function paintSelected(from) {
  const n = Math.min(PAGE_SIZE, plan.count - from);
  for (let j = 0; j < n; j++) {
    const i = from + j;
    if (SCALE.kind === "disc") { paintDisc(i); continue; }
    const v = answers[i];
    const has = v !== null && v !== undefined && v !== "";
    document.querySelectorAll(`[data-i="${i}"]`).forEach((el) => {
      const on = has && (SCALE.kind === "binary"
        ? el.getAttribute("data-v") === String(v)
        : Number(el.getAttribute("data-v")) === Number(v));
      el.classList.toggle("selected", on);
      el.setAttribute("aria-checked", on ? "true" : "false");
    });
  }
}

/** 底部翻页条 */
function renderPager() {
  const box = document.getElementById("quiz-pager");
  if (!box) return;
  const total = pageCount();
  const from = page * PAGE_SIZE + 1;
  const to = Math.min(plan.count, (page + 1) * PAGE_SIZE);
  box.innerHTML = `
    <button type="button" class="btn ghost sm" data-pg="prev"${page === 0 ? " disabled" : ""}>← 上一页</button>
    <span class="pager-info muted">第 <b>${page + 1}</b> / ${total} 页 · 第 ${from}–${to} 题</span>
    <button type="button" class="btn ghost sm" data-pg="next"${page >= total - 1 ? " disabled" : ""}>下一页 →</button>`;
}

/** 翻页并回到进度条位置（不然手机上还停在页底） */
function goPage(next) {
  const total = pageCount();
  page = Math.max(0, Math.min(total - 1, next));
  renderAll();
  const anchor = document.querySelector(".quiz-progress");
  if (anchor) anchor.scrollIntoView({ behavior: "smooth", block: "start" });
}

/* ---------------- 交互 ---------------- */
function onKey(ev) {
  if (ev.key !== "Enter" && ev.key !== " ") return;
  const el = /** @type {HTMLElement} */ (ev.target);
  if (!el.classList.contains("poi")) return;
  ev.preventDefault();
  el.click();
}

/** @param {MouseEvent} ev */
function onPick(ev) {
  const el = /** @type {HTMLElement} */ (ev.target);

  // 四级/五级单选
  const poi = el.closest(".poi");
  if (poi) {
    const i = Number(poi.getAttribute("data-i"));
    const v = Number(poi.getAttribute("data-v"));
    answers[i] = v;
    poi.parentElement.querySelectorAll(".poi").forEach((x) => {
      const on = x === poi;
      x.classList.toggle("selected", on);
      x.setAttribute("aria-checked", on ? "true" : "false");
    });
    updateProgress();
    return;
  }

  // 二选一
  const two = el.closest(".opt2-btn");
  if (two) {
    const i = Number(two.getAttribute("data-i"));
    const k = two.getAttribute("data-v") || "";
    answers[i] = k;
    two.parentElement.querySelectorAll(".opt2-btn").forEach((x) => {
      const on = x === two;
      x.classList.toggle("selected", on);
      x.setAttribute("aria-checked", on ? "true" : "false");
    });
    updateProgress();
    return;
  }

  // DISC：同一组的「最像 / 最不像」互斥
  const tag = el.closest(".disc-tag");
  if (tag) {
    const i = Number(tag.getAttribute("data-i"));
    const k = tag.getAttribute("data-k") || "";
    const role = tag.getAttribute("data-role") === "least" ? "least" : "most";
    const cur = answers[i] || { most: "", least: "" };

    // 再点一次 = 取消
    if (cur[role] === k) cur[role] = "";
    else cur[role] = k;

    // 同一个词不能既是「最像」又是「最不像」
    if (cur.most && cur.most === cur.least) {
      const other = role === "most" ? "least" : "most";
      cur[other] = "";
    }
    answers[i] = cur;
    paintDisc(i);
    updateProgress();
  }
}

/** 重画某一组的高亮（只改这一组，不动全部） */
function paintDisc(i) {
  const item = document.querySelector(`.disc-item[data-set="${i}"]`);
  if (!item) return;
  const cur = answers[i] || { most: "", least: "" };
  item.querySelectorAll(".disc-tag").forEach((btn) => {
    const k = btn.getAttribute("data-k");
    const role = btn.getAttribute("data-role");
    const on = (role === "most" ? cur.most : cur.least) === k;
    btn.classList.toggle("is-most", on && role === "most");
    btn.classList.toggle("is-least", on && role === "least");
    btn.setAttribute("aria-pressed", on ? "true" : "false");
  });
}

function updateProgress() {
  const { done, total } = quizProgress(SCALE_ID, answers);
  document.getElementById("quiz-count").textContent = String(done);
  document.getElementById("quiz-bar").style.width = (total ? (done / total) * 100 : 0) + "%";
  // ★ 不再禁用提交按钮：禁用只是「点了没反应」，用户不知道还差几题、
  //   也不知道差在哪。现在按钮一直可点，点了没答完就弹提示并自动翻到那一页。
  const btn = document.getElementById("btn-submit");
  if (btn) btn.classList.toggle("is-ready", done >= total);
  // 全答完了，未答清单自动收掉
  if (done >= total) renderMissing(false);
}

/** 还没答的题号（1 起）。DISC 的口径要和 quizProgress 一致：most + least 都标了才算完成。 */
function missingIndexes() {
  const out = [];
  for (let i = 0; i < plan.count; i++) {
    const v = answers[i];
    const ok = SCALE.kind === "disc"
      ? !!(v && v.most && v.least && v.most !== v.least)
      : (v !== null && v !== undefined && v !== "");
    if (!ok) out.push(i + 1);
  }
  return out;
}

/** 把某道没答的题框一下，让人一眼看到是哪一题 */
function markMissing(no) {
  const label = document.getElementById(`q-label-${no - 1}`);
  const item = label && label.closest(".quiz-item");
  if (!item) return;
  item.classList.add("is-missing");
  item.scrollIntoView({ behavior: "smooth", block: "center" });
  setTimeout(() => item.classList.remove("is-missing"), 2600);
}

/* 未答清单：把**所有**没做的题号列出来，点一下就跳过去。
 * 为什么不做成 toast 一句话：90 题的 SCL-90 漏 20 题时，"还有 20 题没答"
 * 等于没说 —— 用户还是得自己一页页找。列成按钮既能看全，也能直接点。 */
function renderMissing(show) {
  const box = document.getElementById("quiz-missing");
  if (!box) return;
  const miss = missingIndexes();
  if (!show || !miss.length) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  box.hidden = false;
  box.innerHTML = `
    <div class="qm-head">
      <span class="h-ico" data-icon="alert" data-icon-size="16"></span>
      <b>还有 ${miss.length} 题没做</b>
      <span class="muted">点题号可以直接跳过去</span>
    </div>
    <div class="qm-list">
      ${miss.map((n) => `<button type="button" class="qm-chip" data-no="${n}"
        aria-label="第 ${n} 题还没做，点击跳过去">${n}</button>`).join("")}
    </div>`;
  if (typeof hydrateIcons === "function") hydrateIcons();
}

/* ---------------- 提交 ---------------- */
async function submit() {
  if (submitting) return;                 // 第二次点击直接丢掉，别写第二条记录

  const { done, total } = quizProgress(SCALE_ID, answers);
  if (done < total) {
    // 没答完：列出全部缺题 + 翻到第一道 + 框出来
    const miss = missingIndexes();
    const first = miss[0];
    renderMissing(true);
    goPage(Math.floor((first - 1) / PAGE_SIZE));
    markMissing(first);
    const box = document.getElementById("quiz-missing");
    if (box) box.scrollIntoView({ behavior: "smooth", block: "center" });
    toast(`还有 ${miss.length} 题没做，题号列在上方了`, "error");
    return;
  }

  // ★ 确认态要在请求**之前**落地：先 await 再禁用，等待的这几百毫秒里按钮
  //   还是可点的，连点两次就是两条记录。
  submitting = true;
  const btn = document.getElementById("btn-submit");
  if (btn) { btn.disabled = true; btn.textContent = "正在生成结果…"; }

  try {
    const result = quizScore(SCALE_ID, answers);
    saveQuizResult(result);

    // 后端记一笔（失败不影响看结果）。只传 scale + answers，分数由后端自己算，
    // 不接受前端传上来的分数 —— 否则趋势可以被人为伪造。
    try {
      await api("/emotion/assess", {
        method: "POST",
        body: { scale: SCALE_ID, answers: normalizeAnswers() },
      });
    } catch (e) { /* 静默：本地结果已经存好了 */ }

    toast("提交成功，正在为你生成结果", "ok");
    setTimeout(() => { location.href = `emotion-result.html?scale=${encodeURIComponent(SCALE_ID)}`; }, 700);
  } catch (e) {
    // 计分本身出错（题库与量表 id 对不上）：退回可提交状态，别留一个死按钮
    submitting = false;
    if (btn) { btn.disabled = false; btn.textContent = "提交并查看结果"; }
    toast(/** @type {Error} */ (e).message || "提交失败，请再试一次", "error");
  }
}

/** DISC 的答案是对象，后端只收数字数组 → 转成「每题 chosen 数」没有意义，
 *  所以 DISC 干脆不上传（它本来也不进趋势曲线）。 */
function normalizeAnswers() {
  if (SCALE.kind === "disc") return [];
  return answers.map((v) => Number(v) || 0);
}

/* 启动放在最后：上面所有函数与变量都已经声明好了 */
if (SCALE) boot();
