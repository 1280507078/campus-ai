// @ts-check
/* 常规测评「完整版」：SCL-90 症状自评清单，90 题、10 个因子、1~5 级评分。
 *
 * ## 为什么加这一份
 * 精简版（PHQ-9 + GAD-7）只回答「抑郁、焦虑各有多重」两件事。
 * 用户说「我最近浑身不舒服、睡不着、跟人处不来」，两个维度装不下 ——
 * SCL-90 是 90 题的量表，把躯体化、强迫、人际敏感、抑郁、焦虑、敌对、
 * 恐怖、偏执、精神病性、睡眠饮食十块都量一遍，出的是**剖面图**而不是一个总分。
 *
 * ## 题目来源：按公开描述改编，不是官方量表
 * SCL-90 由 Derogatis 编制，中文版有版权方。这里的条目是**按各因子的
 * 公开描述改写**的校园场景自评题，因子归属与题数照原量表（12/10/9/13/10/6/7/6/10/7 = 90），
 * 但措辞不是原文。页面上必须写清楚「非官方、不用于诊断」。
 *
 * ## 分数怎么读
 *   - 因子分 = 该因子所有题之和；因子均分 = 因子分 / 题数（1~5）
 *   - 总分 GSI = 总分 / 90，也就是全量表均分
 *   - 阳性项目数 = 打了 2 分及以上的题数
 * 国内常用参考线：总分 ≥160、阳性项目数 >43、或任一因子均分 >2 → 需要留意。
 * 这三个门槛只是**筛查提示**，不是诊断线，文案里不能写成「你有问题」。
 *
 * ## 自伤条目单独处理
 * 「想到过结束自己的生命」这一条只要达到「中度」及以上，结果页就先给求助方式，
 * 和 PHQ-9 第 9 题同一个规矩（见 sclAdvice 的 crisis 分支）。
 */

/** 1~5 级选项：**注意与 PHQ 的 0~3 不同**，这里从 1 分起算 */
const SCL_OPTIONS = [
  { v: 1, t: "从无" },
  { v: 2, t: "轻度" },
  { v: 3, t: "中度" },
  { v: 4, t: "偏重" },
  { v: 5, t: "严重" },
];

/** 10 个因子。顺序照量表惯例：躯体化在最前，睡眠饮食放最后。 */
const SCL_FACTORS = [
  { key: "som", name: "躯体化", en: "Somatization" },
  { key: "obs", name: "强迫症状", en: "Obsessive-Compulsive" },
  { key: "inter", name: "人际关系敏感", en: "Interpersonal Sensitivity" },
  { key: "dep", name: "抑郁", en: "Depression" },
  { key: "anx", name: "焦虑", en: "Anxiety" },
  { key: "hos", name: "敌对", en: "Hostility" },
  { key: "pho", name: "恐怖", en: "Phobic Anxiety" },
  { key: "par", name: "偏执", en: "Paranoid Ideation" },
  { key: "psy", name: "精神病性", en: "Psychoticism" },
  { key: "add", name: "睡眠与饮食", en: "Sleep & Appetite" },
];

/**
 * 90 个条目。`n` 是题号（1~90，与原量表一致，方便和文献对照），
 * `f` 是因子，`crisis` 标出需要单独处理的那一条。
 * 题序按因子成段排（躯体化 1-12、强迫 13-22 …），和原量表的分块一致 ——
 * 打乱成随机序会让「连着几题都在问身体」这种节奏消失，作答更容易走神。
 */
const SCL_ITEMS = [
  // ---- 躯体化 12 题 ----
  { n: 1, f: "som", q: "头痛、头昏，或者脑袋发沉" },
  { n: 2, f: "som", q: "心慌、心跳快，或者胸口发闷" },
  { n: 3, f: "som", q: "手脚发麻、发凉，或者有刺痛感" },
  { n: 4, f: "som", q: "腰背酸痛，肌肉紧绷" },
  { n: 5, f: "som", q: "恶心想吐，或者胃里不舒服" },
  { n: 6, f: "som", q: "呼吸不顺，觉得气不够用" },
  { n: 7, f: "som", q: "一阵阵发冷或发热，出汗" },
  { n: 8, f: "som", q: "身体某些部位有麻木或者异样的感觉" },
  { n: 9, f: "som", q: "喉咙像被什么卡住" },
  { n: 10, f: "som", q: "胳膊腿发软，使不上力气" },
  { n: 11, f: "som", q: "身上有说不清的疼痛（肩颈、四肢等）" },
  { n: 12, f: "som", q: "一阵阵头晕，像要晕倒" },

  // ---- 强迫症状 10 题 ----
  { n: 13, f: "obs", q: "脑子里反复冒出一些没必要的念头，赶不走" },
  { n: 14, f: "obs", q: "容易忘事，刚放下的东西就找不到" },
  { n: 15, f: "obs", q: "担心自己做得不够仔细，反复检查" },
  { n: 16, f: "obs", q: "做事很慢，因为总要反复确认" },
  { n: 17, f: "obs", q: "必须按固定的顺序做某些事，否则心里不安" },
  { n: 18, f: "obs", q: "脑子里会出现让自己不安的画面或念头" },
  { n: 19, f: "obs", q: "注意力难集中，做事总被打断" },
  { n: 20, f: "obs", q: "反复洗手、反复整理这类动作，停下来会不舒服" },
  { n: 21, f: "obs", q: "做一件事之前要反复想很久才能开始" },
  { n: 22, f: "obs", q: "觉得脑子里塞满了东西，转不动" },

  // ---- 人际关系敏感 9 题 ----
  { n: 23, f: "inter", q: "在别人面前容易紧张、不自在" },
  { n: 24, f: "inter", q: "觉得自己不如别人" },
  { n: 25, f: "inter", q: "别人一句无心的话，会让我难受很久" },
  { n: 26, f: "inter", q: "觉得别人在背后议论我" },
  { n: 27, f: "inter", q: "和人相处时担心自己说错话" },
  { n: 28, f: "inter", q: "在人多的场合放不开" },
  { n: 29, f: "inter", q: "很容易被别人的情绪影响" },
  { n: 30, f: "inter", q: "觉得自己不被理解" },
  { n: 31, f: "inter", q: "特别在意别人对我的评价" },

  // ---- 抑郁 13 题 ----
  { n: 32, f: "dep", q: "对平时喜欢的事提不起兴趣" },
  { n: 33, f: "dep", q: "觉得生活没什么意思" },
  { n: 34, f: "dep", q: "情绪低落，想哭" },
  { n: 35, f: "dep", q: "觉得自己没什么价值" },
  { n: 36, f: "dep", q: "容易自责，觉得都是自己的错" },
  { n: 37, f: "dep", q: "觉得未来没有希望" },
  { n: 38, f: "dep", q: "做事没有动力，什么都不想动" },
  { n: 39, f: "dep", q: "常常一个人待着，不想说话" },
  { n: 40, f: "dep", q: "觉得活着很累" },
  { n: 41, f: "dep", q: "觉得自己的问题没人能帮上忙" },
  { n: 42, f: "dep", q: "对谈恋爱、对亲近的人都没什么兴趣" },
  { n: 43, f: "dep", q: "想到过结束自己的生命", crisis: true },
  { n: 44, f: "dep", q: "觉得脑子反应变慢，做什么都费劲" },

  // ---- 焦虑 10 题 ----
  { n: 45, f: "anx", q: "心里紧张、发慌" },
  { n: 46, f: "anx", q: "无缘无故地害怕" },
  { n: 47, f: "anx", q: "突然感到恐慌" },
  { n: 48, f: "anx", q: "心里烦躁，坐不住" },
  { n: 49, f: "anx", q: "手脚发抖" },
  { n: 50, f: "anx", q: "总觉得要发生什么不好的事" },
  { n: 51, f: "anx", q: "心跳得很厉害" },
  { n: 52, f: "anx", q: "紧张到喘不上气" },
  { n: 53, f: "anx", q: "容易被吓一跳" },
  { n: 54, f: "anx", q: "心里总是悬着，放不下来" },

  // ---- 敌对 6 题 ----
  { n: 55, f: "hos", q: "容易发火，想摔东西" },
  { n: 56, f: "hos", q: "想和人争吵" },
  { n: 57, f: "hos", q: "控制不住地发脾气" },
  { n: 58, f: "hos", q: "有过想打人的冲动" },
  { n: 59, f: "hos", q: "看什么都不顺眼" },
  { n: 60, f: "hos", q: "别人惹到我，忍不住想回嘴" },

  // ---- 恐怖 7 题 ----
  { n: 61, f: "pho", q: "害怕一个人出门" },
  { n: 62, f: "pho", q: "害怕人多拥挤的地方" },
  { n: 63, f: "pho", q: "害怕电梯、公交这类封闭空间" },
  { n: 64, f: "pho", q: "害怕在人多的地方被人注视" },
  { n: 65, f: "pho", q: "因为害怕而回避某些场合" },
  { n: 66, f: "pho", q: "出门前反复担心会出事" },
  { n: 67, f: "pho", q: "害怕空旷、人少的地方" },

  // ---- 偏执 6 题 ----
  { n: 68, f: "par", q: "觉得别人不把我的努力当回事" },
  { n: 69, f: "par", q: "觉得身边的人不太可信" },
  { n: 70, f: "par", q: "觉得有人盯着我、议论我" },
  { n: 71, f: "par", q: "对别人的动机持怀疑态度" },
  { n: 72, f: "par", q: "容易觉得被人轻视" },
  { n: 73, f: "par", q: "觉得得防着别人" },

  // ---- 精神病性 10 题 ----
  { n: 74, f: "psy", q: "听到别人听不到的声音" },
  { n: 75, f: "psy", q: "觉得自己的想法会被别人知道" },
  { n: 76, f: "psy", q: "觉得有人在控制我的想法" },
  { n: 77, f: "psy", q: "即使和人在一起也觉得孤单" },
  { n: 78, f: "psy", q: "觉得周围的一切不太真实" },
  { n: 79, f: "psy", q: "有过别人很难理解的奇怪念头" },
  { n: 80, f: "psy", q: "觉得自己格格不入" },
  { n: 81, f: "psy", q: "有时觉得自己像是不存在" },
  { n: 82, f: "psy", q: "觉得身体里有不属于自己的东西" },
  { n: 83, f: "psy", q: "觉得有人在暗中针对我" },

  // ---- 睡眠与饮食 7 题 ----
  { n: 84, f: "add", q: "食欲变差，吃不下" },
  { n: 85, f: "add", q: "吃得比平时多很多" },
  { n: 86, f: "add", q: "很难入睡" },
  { n: 87, f: "add", q: "睡着后容易醒" },
  { n: 88, f: "add", q: "早醒，醒了就睡不着" },
  { n: 89, f: "add", q: "睡得不踏实，多梦" },
  { n: 90, f: "add", q: "睡醒了还是觉得累" },
];

/** 因子 → 题数（由题库算出来，不手写，避免和上面那张表对不上） */
function sclCounts() {
  /** @type {Record<string, number>} */
  const m = {};
  for (const it of SCL_ITEMS) m[it.f] = (m[it.f] || 0) + 1;
  return m;
}

/** 自伤那条在答案数组里的下标（0 起） */
const SCL_CRISIS_INDEX = SCL_ITEMS.findIndex((it) => it.crisis);

/** 总分 / GSI 的分级。门槛按国内常用的参考线，只作筛查提示。 */
function sclGrade(gsi) {
  if (gsi >= 2.5) return { level: "偏重", tone: "high" };
  if (gsi >= 2.0) return { level: "中度", tone: "mid" };
  if (gsi >= 1.5) return { level: "轻度", tone: "mid" };
  return { level: "平稳", tone: "low" };
}

/**
 * 计分。
 * @param {(number|null)[]} answers 每题 1~5
 */
function scoreScl90(answers) {
  const counts = sclCounts();
  const sums = {};
  for (const f of SCL_FACTORS) sums[f.key] = 0;

  const ans = SCL_ITEMS.map((_, i) => {
    const v = Math.round(Number(answers[i] || 1));
    return Math.max(1, Math.min(5, v));
  });

  SCL_ITEMS.forEach((it, i) => { sums[it.f] += ans[i]; });

  const total = ans.reduce((a, b) => a + b, 0);
  const gsi = total / SCL_ITEMS.length;
  const positive = ans.filter((v) => v >= 2).length;
  const grade = sclGrade(gsi);

  const factors = SCL_FACTORS.map((f) => {
    const count = counts[f.key] || 1;
    const mean = sums[f.key] / count;
    return {
      key: f.key, name: f.name, en: f.en,
      score: sums[f.key], count, mean: Math.round(mean * 100) / 100,
      pct: Math.round(((mean - 1) / 4) * 100),        // 1~5 映射到 0~100%
      over: mean > 2,                                  // 常用参考线：任一因子均分 >2
    };
  });

  // 最突出的一维：均分最高的那个（并列时取题数多的，减少偶然性）
  const worst = factors.slice().sort((a, b) =>
    (b.mean - a.mean) || (b.count - a.count))[0];

  return {
    scale: "scl90",
    kind: "scl90",
    answers: ans,
    total,
    max: SCL_ITEMS.length * 5,          // 450
    gsi: Math.round(gsi * 100) / 100,
    positive,
    factors,
    worst: worst.key,
    overallLevel: grade.level,
    overallTone: grade.tone,
    // 对外那句「总分」沿用 overallScore 字段：结果页与「其他结果」按钮都读它
    overallScore: total,
    crisis: ans[SCL_CRISIS_INDEX] >= 3,
    at: Date.now(),
  };
}

/** 十维图里用同一套颜色：不给「抑郁」单独上红，避免暗示哪一维「更严重」 */
const SCL_BAR_COLOR = "var(--planner)";

/** 每个因子一句「可以怎么做」，结果页取最高的一两维给建议 */
const SCL_TIPS = {
  som: "身体的不舒服是真的，压力大时身体先扛不住。先从睡眠和吃饭稳住，别硬撑。",
  obs: "反复检查、反复想，是焦虑在借动作发泄。给自己定「检查一遍就够」，然后去做下一件事。",
  inter: "在意别人的看法很常见，但你猜到的评价往往比真实的更严厉。试着和一个人说实话。",
  dep: "情绪低落时，把目标缩小到「今天只做一件小事」，完成就记下来，别用整周的计划压自己。",
  anx: "紧张时试试 4-7-8 呼吸：吸气 4 秒、屏住 7 秒、呼气 8 秒，重复四轮。",
  hos: "火气上来时先离开现场十分钟，走路、洗脸都行，等身体降下来再说话。",
  pho: "回避会让害怕变大。从最小的那一步开始（先在门口站一会儿），一点点来。",
  par: "防着别人很耗力气。找一个具体的人、一件具体的事去验证，而不是靠感觉推断。",
  psy: "觉得自己格格不入的时候，先别急着下结论 —— 这类体验在压力大时很常见，说出来会轻一些。",
  add: "把睡觉当成正事：固定时间上床，睡前 30 分钟不看手机，比补觉有用。",
};

/* ===========================================================================
 *  结果解释
 * ---------------------------------------------------------------------------
 *  SCL-90 的分是「症状负荷」，越高越重，所以和 PHQ 一样要配安慰与求助路径。
 *  但**不能给每一维都下判断**：10 个因子全说一遍，读起来像诊断书。
 *  正文只点 2~3 个最突出的维度，其余交给剖面图自己看。
 * =========================================================================== */

/** @param {any} r */
function sclAdvice(r) {
  if (r.crisis) {
    return {
      headline: "你勾到了「想到过结束自己的生命」，这一条需要被认真对待",
      body:
        "会这样想，通常说明你已经撑了很久、很累了，而不是你不够坚强。" +
        "请尽快和信得过的人说一说，联系学校心理健康中心，或者拨打心理援助热线。" +
        "如果现在就有具体的念头或计划，请立刻联系辅导员、身边的人，或直接去就近的医院。",
      tone: "high",
      urgent: true,
    };
  }
  const worst = r.factors.find((f) => f.key === r.worst) || r.factors[0];
  if (r.overallTone === "high") {
    return {
      headline: "这十项里有好几项都偏重，一个人扛着太吃力了",
      body:
        "你最近不只是「有点累」：身体、情绪、睡眠同时在报警，这说明负荷已经超过能自己消化的量。" +
        `其中「${worst.name}」这一维最突出。这不是你的错，也不代表你不够努力 —— ` +
        "建议尽快联系学校心理健康中心，让专业的人陪你一起看看。",
      tone: "high",
    };
  }
  if (r.overallTone === "mid") {
    return {
      headline: `整体在中间地带，最需要照顾的是「${worst.name}」`,
      body:
        "有若干项已经超出「偶尔这样」的程度，但还没到全面吃紧。" +
        "这个阶段最值得做的是把具体的那一两件事调回来 —— 睡眠、节奏、和一个能说话的人。" +
        "如果两周后还是这样，建议找专业老师聊一聊。",
      tone: "mid",
    };
  }
  return {
    headline: "十项都在比较平稳的范围内，保持住就好",
    body:
      "躯体、情绪、睡眠这些方面目前都没亮红灯。" +
      "继续保持规律作息、适度运动，以及和人来往的习惯 —— 这些平常的小事，正是让人稳住的底气。",
    tone: "low",
  };
}

/** 三条具体建议：取最突出的两维，加一条通用的作息建议 */
function sclActions(r) {
  const top = r.factors.slice().sort((a, b) => b.mean - a.mean).filter((f) => f.mean >= 1.5).slice(0, 2);
  const list = top.map((f) => SCL_TIPS[f.key] || "");
  list.push("今晚尽量在 23:30 前睡，睡够 7 小时 —— 睡眠是情绪的地基。");
  return list.filter(Boolean).slice(0, 3);
}

/** 是否需要给「去看专业的人」的提示 */
function sclNeedHelp(r) {
  return Boolean(r.crisis)
    || r.overallTone === "high"
    || r.factors.some((f) => f.mean >= 3);
}
