// @ts-check
/* 测评引擎：把两种量表抹平成同一套「取题 → 渲染 → 记答案 → 计分」。
 *
 * ## 为什么要有这一层
 * 两种量表的交互不同：PHQ 是 4 级单选、SCL-90 是 5 级。如果每个页面各写一套，
 * 加一种量表就要改三个文件。这里只做「统一形状」，具体长什么样交给渲染层按
 * `kind` 分支。
 *
 * ## 答案的两种形状
 *   普通量表：`answers[i] = 分值 / 选项 key`（number | string）
 *   DISC    ：`answers[i] = { most, least }`
 * 计分函数各自认自己的形状，引擎不管。
 */

/**
 * 取某个量表的题量与题目列表。
 * @param {string} scaleId
 * @returns {{items:any[], count:number, kind:string}|null}
 */
function quizPlan(scaleId) {
  const s = quizScale(scaleId);
  if (!s) return null;
  let items = [];
  if (scaleId === "phq-lite" || scaleId === "phq-full") items = phqItems(scaleId);
  else if (scaleId === "scl90") items = SCL_ITEMS;
  return { items, count: items.length, kind: s.kind };
}

/** 初始答案数组：DISC 是对象，其他是 null */
function quizBlank(scaleId) {
  const plan = quizPlan(scaleId);
  if (!plan) return [];
  if (plan.kind === "disc") {
    return Array.from({ length: plan.count }, () => ({ most: "", least: "" }));
  }
  return new Array(plan.count).fill(null);
}

/**
 * 进度：DISC 一组要选满两个才算完成，其余每题一个答案即完成。
 * @param {string} scaleId
 * @param {any[]} answers
 */
function quizProgress(scaleId, answers) {
  const plan = quizPlan(scaleId);
  if (!plan) return { done: 0, total: 0 };
  if (plan.kind === "disc") {
    const done = answers.filter((a) => a && a.most && a.least && a.most !== a.least).length;
    return { done, total: plan.count };
  }
  const done = answers.filter((a) => a !== null && a !== undefined && a !== "").length;
  return { done, total: plan.count };
}

/**
 * 计分分派。
 * @param {string} scaleId
 * @param {any[]} answers
 */
function quizScore(scaleId, answers) {
  if (scaleId === "phq-lite" || scaleId === "phq-full") return scorePhq(scaleId, answers);
  if (scaleId === "scl90") return scoreScl90(answers);
  throw new Error("未知的量表：" + scaleId);
}

/**
 * 存结果：**每个量表各存一份**，不使用单一 key 覆盖。
 * 否则完成完整版后再查看精简版，结果页只剩最后一次记录。
 * 键名沿用 emotion_assess_result，以保持「上次结果」可用。
 */
const QUIZ_STORE_PREFIX = "emotion_assess_result";

/** @param {any} result */
function saveQuizResult(result) {
  try {
    localStorage.setItem(QUIZ_STORE_PREFIX, JSON.stringify(result));   // 旧键：结果页默认读它
    localStorage.setItem(`${QUIZ_STORE_PREFIX}:${result.scale}`, JSON.stringify(result));
  } catch (e) { /* 隐私模式写不进去，不影响当前页 */ }
}

/** 读某一份结果；不传 scale 读「最近一次」 */
function loadQuizResult(scaleId) {
  try {
    const key = scaleId ? `${QUIZ_STORE_PREFIX}:${scaleId}` : QUIZ_STORE_PREFIX;
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

/** 各量表最近一次的结果（结果页做「换一个看看」用） */
function allQuizResults() {
  const out = [];
  for (const s of QUIZ_SCALES) {
    const r = loadQuizResult(s.id);
    if (r) out.push(r);
  }
  // 按时间倒序：最近做的排前面
  return out.sort((a, b) => (b.at || 0) - (a.at || 0));
}
