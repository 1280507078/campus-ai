// @ts-check
/*
 * DISC 行为风格量表包含 28 组形容词，每组要求用户选择「最像我」和「最不像我」各一个。
 *
 * 采用形容词而非句子的原因：DISC 原本为迫选设计，用户需从四个词中选择最贴切和最不贴切的两个。若改为四级评分，可能导致四种风格得分同时升高，降低区分度。迫选设计能强化用户的选择倾向。
 *
 * 计分规则：选择「最像」加 2 分，选择「最不像」减 1 分，其他选项计 0 分。因此每维度的原始分范围是 −28 ~ +56。选择「最不像」扣分设计用于强调相对倾向，未选择某个特质比选择该特质更能反映真实风格。
 *
 * 结果呈现方式：仅显示四维得分和最突出的维度，不评价好坏。团队中每种风格均有其价值。
 */

/** 四个维度：D 支配 / I 影响 / S 稳健 / C 严谨 */
const DISC_DIMS = {
  D: { key: "D", name: "支配", en: "Dominance", line: "看重结果和效率，习惯直接推进、快速拍板。" },
  I: { key: "I", name: "影响", en: "Influence", line: "看重人和气氛，擅长表达、带动、把人连起来。" },
  S: { key: "S", name: "稳健", en: "Steadiness", line: "看重稳定和关系，习惯配合、支持、把事做久。" },
  C: { key: "C", name: "严谨", en: "Compliance", line: "看重准确和标准，习惯先核对、按规矩来。" },
};

/**
 * 28 组，每组四个词的**键**固定是 D / I / S / C（计分要按键取）。
 * 显示顺序不按这个来：见下面的 discShowOrder —— 如果 D 永远排第一个，
 * 人会养成「点第一个」的惯性，28 组下来 D 会被系统性高估。
 * @type {{words:{D:string,I:string,S:string,C:string}}[]}
 */
const DISC_SETS = [
  { words: { D: "果断", I: "热情", S: "耐心", C: "谨慎" } },
  { words: { D: "直接", I: "乐观", S: "稳重", C: "精确" } },
  { words: { D: "合作", I: "竞争", S: "交际", C: "分析" } },        // 位置已轮换
  { words: { D: "安静", I: "快速", S: "健谈", C: "细致" } },
  { words: { D: "目标导向", I: "鼓舞他人", S: "支持他人", C: "关注标准" } },
  { words: { D: "可靠", I: "敢于冒险", S: "活泼", C: "有条理" } },
  { words: { D: "温和", I: "强势", S: "有感染力", C: "严谨" } },
  { words: { D: "独立", I: "好奇", S: "谦虚", C: "克制" } },
  { words: { D: "结果第一", I: "关系第一", S: "稳定第一", C: "准确第一" } },
  { words: { D: "倾听", I: "幽默", S: "直言", C: "记录" } },
  { words: { D: "创意", I: "高效", S: "平和", C: "周全" } },
  { words: { D: "协助", I: "掌控", S: "检查", C: "表达" } },
  { words: { D: "挑战", I: "互动", S: "陪伴", C: "校对" } },
  { words: { D: "守规", I: "大胆", S: "开放", C: "忠诚" } },
  { words: { D: "说服力", I: "亲和力", S: "忍耐力", C: "专注力" } },
  { words: { D: "慢慢熟悉", I: "迅速决定", S: "广交朋友", C: "反复核对" } },
  { words: { D: "进攻性", I: "社交性", S: "稳定性", C: "精确性" } },
  { words: { D: "体贴", I: "生动", S: "果断", C: "保守" } },
  { words: { D: "主导", I: "分享", S: "协调", C: "审核" } },
  { words: { D: "掌声", I: "目标", S: "数据", C: "和谐" } },
  { words: { D: "避开冲突", I: "直面冲突", S: "化解气氛", C: "记录争议" } },
  { words: { D: "有魄力", I: "有热情", S: "有耐心", C: "有原则" } },
  { words: { D: "计划", I: "抢先", S: "鼓动", C: "跟随" } },
  { words: { D: "坚定", I: "热络", S: "随和", C: "严格" } },
  { words: { D: "持续投入", I: "快速推进", S: "愉快合作", C: "逐项确认" } },
  { words: { D: "挑战权威", I: "遵守流程", S: "维持秩序", C: "照顾他人" } },
  { words: { D: "社交", I: "冒险", S: "稳定", C: "谨慎" } },
  { words: { D: "我要认可", I: "我要结果", S: "我要正确", C: "我要安心" } },
];

/**
 * 第 i 组的**显示顺序**：按 4 种排列轮换（DISC / ISCD / SCDI / CDIS）。
 * 28 组 / 4 = 7，每个维度在每个位置正好出现 7 次，位置偏差被摊平。
 * @param {number} i
 * @returns {string[]}
 */
function discShowOrder(i) {
  const base = ["D", "I", "S", "C"];
  const k = ((i % 4) + 4) % 4;
  return base.slice(k).concat(base.slice(0, k));
}

/**
 * 计分。answers[i] = {most:"D", least:"C"}（可以只选一个，另一个留空）。
 * @param {{most?:string, least?:string}[]} answers
 */
function scoreDisc(answers) {
  const score = { D: 0, I: 0, S: 0, C: 0 };
  const mostCount = { D: 0, I: 0, S: 0, C: 0 };
  DISC_SETS.forEach((_, i) => {
    const a = answers[i] || {};
    if (a.most && score[a.most] !== undefined) { score[a.most] += 2; mostCount[a.most] += 1; }
    if (a.least && score[a.least] !== undefined) { score[a.least] -= 1; }
  });

  const order = ["D", "I", "S", "C"].slice().sort((x, y) => score[y] - score[x]);
  const top = order[0];
  // 当多个维度得分相同时，如实标注并列情况，不强行指定单一主导维度。
  const tie = order.filter((k) => score[k] === score[top]);
  const total = Object.values(score).reduce((s, v) => s + v, 0);
  // 展示用的百分比：四维先平移成正数再算占比（原始分可为负）
  const shift = 28;
  const denom = total + shift * 4;

  return {
    scale: "disc",
    kind: "disc",
    answers: answers.slice(),
    scores: score,
    mostCount,
    top,
    tie,
    mix: tie.length > 1 ? tie.join("") : top,
    pct: {
      D: Math.round(((score.D + shift) / denom) * 100),
      I: Math.round(((score.I + shift) / denom) * 100),
      S: Math.round(((score.S + shift) / denom) * 100),
      C: Math.round(((score.C + shift) / denom) * 100),
    },
    at: Date.now(),
  };
}
