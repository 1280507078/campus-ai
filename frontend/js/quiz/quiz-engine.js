// @ts-check
/*
 * 测评引擎实现统一处理流程，包括取题、渲染、记答案、计分四个步骤。
 *
 * 五种量表交互差异显著：PHQ 采用四级单选，大五量表为五级评分，MBTI 为二选一，DISC 为每组选两个词。若为每种量表单独开发交互逻辑，新增一种量表需修改三个文件。当前实现仅统一交互形状，具体样式由渲染层根据 `kind` 参数分支处理。
 *
 * 答案数据结构分为两种形式：普通量表采用 `answers[i] = 分值 / 选项 key`（number | string）结构；DISC 采用 `answers[i] = { most, least }` 结构。计分函数根据自身需求解析答案数据，引擎不处理答案格式。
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
  if (scaleId === "phq-full") items = phqItems(scaleId);
  else if (scaleId === "scl90") items = SCL_ITEMS;
  else if (scaleId === "mbti") items = MBTI_ITEMS;
  else if (scaleId === "disc") items = DISC_SETS;
  else if (scaleId === "big5") items = BIG5_ITEMS;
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
  if (scaleId === "phq-full") return scorePhq(scaleId, answers);
  if (scaleId === "scl90") return scoreScl90(answers);
  if (scaleId === "mbti") return scoreMbti(answers);
  if (scaleId === "disc") return scoreDisc(answers);
  if (scaleId === "big5") return scoreBig5(answers);
  throw new Error("未知的量表：" + scaleId);
}

/** 结果数据为每个量表独立存储，避免单键覆盖。MBTI 测评完成后进行 PHQ 测评时，若使用单键存储，会导致历史结果被覆盖，用户误认为历史测评无效。键名沿用 emotion_assess_result，确保「上次结果」功能可用。 */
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
