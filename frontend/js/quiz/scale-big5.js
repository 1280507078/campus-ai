// @ts-check
/*
 * 大五人格量表包含 60 道题目，采用五级评分（非常不同意 → 非常同意）。
 *
 * 选择大五量表而非其他流行测试的原因：大五（OCEAN）框架在人格研究中应用最广泛，五个维度均有大量验证数据。该框架提供连续分数而非 MBTI 的分类结果，更符合实际人格分布特征。大多数人的人格特质呈连续分布而非绝对分类。
 *
 * 五个维度定义：
 * - O 开放性（Openness）：好奇心、想象力、接受新观点
 * - C 尽责性（Conscientiousness）：条理性、守承诺、坚持性
 * - E 外向性（Extraversion）：社交能量、活跃度、正情绪
 * - A 宜人性（Agreeableness）：体谅、合作性、信任度
 * - N 神经质（Neuroticism）：情绪波动、紧张度、易受影响（分数低表示情绪更稳定）
 *
 * 量表包含反向计分题目，每题带有 `r: true` 标识。反向题设计用于消除用户默认偏差，避免所有题目正向评分导致分数整体偏高。
 *
 * 结果仅描述人格倾向，不提供职业建议或纳入趋势曲线统计（趋势曲线仅统计 PHQ/GAD 量表）。
 */

/** 五级选项 */
const BIG5_OPTIONS = [
  { v: 1, t: "非常不同意", short: "很不同意" },
  { v: 2, t: "不同意", short: "不同意" },
  { v: 3, t: "说不好", short: "说不好" },
  { v: 4, t: "同意", short: "同意" },
  { v: 5, t: "非常同意", short: "很同意" },
];

/**
 * 题目表。`d` 维度，`r` 反向题。
 * 顺序**打散过**：同一维度的题不连着出，否则人会察觉「这几题在问同一件事」，
 * 然后开始顺着答（比如连点 5 个「同意」）。
 * @type {{q:string, d:string, r?:boolean}[]}
 */
const BIG5_ITEMS = [
  { q: "我经常感到紧张不安", d: "N" },
  { q: "我喜欢有很多人围着我", d: "E" },
  { q: "我对很多领域都好奇", d: "O" },
  { q: "我习惯先考虑别人的感受", d: "A" },
  { q: "我做事前习惯先列计划", d: "C" },

  { q: "我很少觉得孤单或忧郁", d: "N", r: true },
  { q: "我通常宁愿自己待着", d: "E", r: true },
  { q: "我不太喜欢抽象的理论", d: "O", r: true },
  { q: "我说话有时比较冲", d: "A", r: true },
  { q: "我常常拖到最后一刻", d: "C", r: true },

  { q: "事情不顺利时，我容易烦躁", d: "N" },
  { q: "我很容易和人聊起来", d: "E" },
  { q: "我喜欢尝试没做过的事", d: "O" },
  { q: "我愿意帮别人，即使对自己没好处", d: "A" },
  { q: "我答应的事一定会做到", d: "C" },

  { q: "我常常担心将来的事", d: "N" },
  { q: "我不太喜欢热闹的场合", d: "E", r: true },
  { q: "我对艺术和美不太敏感", d: "O", r: true },
  { q: "我容易和别人起争执", d: "A", r: true },
  { q: "我的东西常常乱放", d: "C", r: true },

  { q: "我很少感到害怕或焦虑", d: "N", r: true },
  { q: "我常常是发起活动的人", d: "E" },
  { q: "我常有很多天马行空的想法", d: "O" },
  { q: "我倾向相信别人是善意的", d: "A" },
  { q: "我做事比较有条理", d: "C" },

  { q: "遇到压力我容易慌", d: "N" },
  { q: "在人多的场合我会不自在", d: "E", r: true },
  { q: "我不太愿意改变自己的习惯", d: "O", r: true },
  { q: "我对别人的事不太感兴趣", d: "A", r: true },
  { q: "我容易被别的事分心", d: "C", r: true },

  { q: "我的情绪起伏比较大", d: "N" },
  { q: "我喜欢快节奏的生活", d: "E" },
  { q: "我喜欢想一些「大问题」", d: "O" },
  { q: "别人难过时我会跟着难受", d: "A" },
  { q: "我会把任务拆成小步骤完成", d: "C" },

  { q: "我大部分时候心情都很平稳", d: "N", r: true },
  { q: "我说话不多", d: "E", r: true },
  { q: "我觉得诗歌、音乐对我意义不大", d: "O", r: true },
  { q: "我觉得自己有点自我中心", d: "A", r: true },
  { q: "我不太能坚持长久的目标", d: "C", r: true },

  { q: "被批评时我会难受很久", d: "N" },
  { q: "我很容易交到新朋友", d: "E" },
  { q: "我愿意接受和自己不同的观点", d: "O" },
  { q: "我愿意让步来维持关系", d: "A" },
  { q: "我比较守时", d: "C" },

  { q: "我很少因为小事生气", d: "N", r: true },
  { q: "我更喜欢独处而不是社交", d: "E", r: true },
  { q: "我更喜欢熟悉的东西，而不是新奇的", d: "O", r: true },
  { q: "我常觉得别人在针对我", d: "A", r: true },
  { q: "我常常半途而废", d: "C", r: true },

  { q: "别人随口说的话，我很少放在心上", d: "N", r: true },
  { q: "我觉得自己挺有活力", d: "E" },
  { q: "我常常被新想法点燃", d: "O" },
  { q: "我容易原谅别人的过失", d: "A" },
  { q: "我会检查一遍再交出去", d: "C" },

  { q: "我睡得比较安稳，不太胡思乱想", d: "N", r: true },
  { q: "我不喜欢成为大家注意的焦点", d: "E", r: true },
  { q: "我不太喜欢讨论没有标准答案的话题", d: "O", r: true },
  { q: "我不太会照顾别人的情绪", d: "A", r: true },
  { q: "我不太在意细节", d: "C", r: true },
];

/** 五个维度的名字与说明 */
const BIG5_DIMS = {
  O: { key: "O", name: "开放性", en: "Openness", high: "好奇、爱尝新、愿意想抽象问题", low: "务实、喜欢确定和熟悉的方式" },
  C: { key: "C", name: "尽责性", en: "Conscientiousness", high: "有条理、守承诺、能坚持", low: "随性、弹性大、不太受计划约束" },
  E: { key: "E", name: "外向性", en: "Extraversion", high: "社交能量高、主动、喜欢热闹", low: "能量来自独处、慢热、话不多" },
  A: { key: "A", name: "宜人性", en: "Agreeableness", high: "体谅、合作、容易信任", low: "直接、有主见、不怕冲突" },
  N: { key: "N", name: "情绪敏感", en: "Neuroticism", high: "感受细腻、起伏较大、容易紧张", low: "情绪平稳、遇事不易被带跑" },
};

/**
 * 计分：反向题取 6−v。每维 12 题，范围 12~60。
 * 分级按三等分：≤27 偏低 / 28~43 中等 / ≥44 偏高。
 * @param {(number|null)[]} answers
 */
function scoreBig5(answers) {
  const raw = { O: 0, C: 0, E: 0, A: 0, N: 0 };
  const count = { O: 0, C: 0, E: 0, A: 0, N: 0 };

  BIG5_ITEMS.forEach((it, i) => {
    const v = Number(answers[i] || 0);
    if (!v) return;
    raw[it.d] += it.r ? 6 - v : v;
    count[it.d] += 1;
  });

  const dims = Object.keys(BIG5_DIMS).map((k) => {
    const score = raw[k];
    const level = score >= 44 ? "偏高" : (score >= 28 ? "中等" : "偏低");
    return {
      key: k,
      name: BIG5_DIMS[k].name,
      en: BIG5_DIMS[k].en,
      score,
      max: 60,
      min: 12,
      pct: Math.round(((score - 12) / 48) * 100),
      level,
      desc: level === "偏高" ? BIG5_DIMS[k].high : (level === "偏低" ? BIG5_DIMS[k].low : `${BIG5_DIMS[k].high}，也有${BIG5_DIMS[k].low}的一面`),
    };
  });

  return {
    scale: "big5",
    kind: "big5",
    answers: answers.slice(),
    dims,
    at: Date.now(),
  };
}
