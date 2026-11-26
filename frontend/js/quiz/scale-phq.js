// @ts-check
/* 常规测评题库：PHQ-9（抑郁 9 题）+ GAD-7（焦虑 7 题），共 16 题。

 ## 为什么两个量表合成一份
 学生来测「最近状态」，最关心的是「我是不是有点抑郁 / 有点焦虑」，
 分开做两次体验很差。这里按量表原顺序排：前 9 题抑郁、后 7 题焦虑，
 计分时各算各的（不合并成一个总分 —— 合并会丢掉「偏焦虑」和「偏抑郁」的区别）。

 ## 两个版本
   phq-lite：抑郁、焦虑各取前 4 题（共 8 题，满分各 12）
   phq-full：全部 16 题（抑郁满分 27、焦虑满分 21）
 精简版**沿用原先的三等分**（0-33%-66%-100%），因为老数据是这么分的；
 完整版用**量表原切点**（PHQ-9：5/10/15/20；GAD-7：5/10/15），见 gradePhq。

 ## PHQ-9 第 9 题
 涉及自伤念头。**不能当普通分数处理**：只要不是「完全没有」，结果页必须
 先给求助方式（见 quizAdvice 的 selfHarm 分支）。这不是过度反应 ——
 量表原本就规定这一题阳性要单独评估。
*/

/** 计分选项（0-3） */
const PHQ_OPTIONS = [
  { v: 0, t: "完全没有" },
  { v: 1, t: "有几天" },
  { v: 2, t: "一半以上时间" },
  { v: 3, t: "几乎每天" },
];

/**
 * 题目表。`d` 是维度：depression / anxiety。
 * `n` 是这一题在**原量表**里的题号（第 9 题要特殊处理）。
 */
const PHQ_ITEMS = [
  // ---- PHQ-9 ----
  { q: "做事时提不起劲或没有兴趣", d: "depression", n: 1 },
  { q: "感到心情低落、沮丧或绝望", d: "depression", n: 2 },
  { q: "入睡困难、睡不安稳或睡得过多", d: "depression", n: 3 },
  { q: "感到疲倦或没有活力", d: "depression", n: 4 },
  { q: "食欲不振，或吃得比平时多很多", d: "depression", n: 5 },
  { q: "觉得自己很糟，或觉得自己很失败，或让自己和家人失望", d: "depression", n: 6 },
  { q: "注意力难以集中，比如看书、看视频时总是走神", d: "depression", n: 7 },
  { q: "动作或说话慢到别人都察觉到了；或者反过来，烦躁、坐立不安、动来动去", d: "depression", n: 8 },
  { q: "有过「不如死掉」或「想伤害自己」的念头", d: "depression", n: 9 },
  // ---- GAD-7 ----
  { q: "感到紧张、焦虑或坐立不安", d: "anxiety", n: 1 },
  { q: "没办法停止或控制自己的担忧", d: "anxiety", n: 2 },
  { q: "对各种事情担忧过多", d: "anxiety", n: 3 },
  { q: "很难放松下来", d: "anxiety", n: 4 },
  { q: "因为不安而很难安静坐着", d: "anxiety", n: 5 },
  { q: "变得容易烦躁或发脾气", d: "anxiety", n: 6 },
  { q: "总觉得会有可怕的事情发生，因而感到害怕", d: "anxiety", n: 7 },
];

/** 精简版取前 4 题（两个维度各 4 题） */
const PHQ_LITE_ITEMS = PHQ_ITEMS.filter((it) => it.n <= 4);

/** 取某个量表的题目列表 */
function phqItems(scaleId) {
  return scaleId === "phq-full" ? PHQ_ITEMS : PHQ_LITE_ITEMS;
}

/** 维度满分：题数 × 3 */
function phqDimMax(scaleId) {
  const items = phqItems(scaleId);
  const dep = items.filter((i) => i.d === "depression").length;
  return { depression: dep * 3, anxiety: (items.length - dep) * 3 };
}

/**
 * 完整版按**量表原切点**分级（不是三等分）。
 * PHQ-9 的常用切点：5 / 10 / 15 / 20；GAD-7：5 / 10 / 15。
 * 精简版没有官方切点（只有 4 题），仍按三等分，保持与旧数据同一口径。
 */
function gradePhq(score, dim, scaleId) {
  if (scaleId !== "phq-full") {
    const max = dim === "depression" ? 12 : 12;
    const r = max > 0 ? score / max : 0;
    if (r >= 0.66) return { level: "偏高", tone: "high" };
    if (r >= 0.33) return { level: "中等", tone: "mid" };
    return { level: "较低", tone: "low" };
  }
  const cut = dim === "depression" ? [5, 10, 15, 20] : [5, 10, 15];
  const names = dim === "depression"
    ? ["无明显", "轻度", "中度", "中重度", "重度"]
    : ["无明显", "轻度", "中度", "重度"];
  let i = 0;
  while (i < cut.length && score >= cut[i]) i++;
  const tone = i === 0 ? "low" : (i >= 3 ? "high" : "mid");
  return { level: names[i], tone };
}

/**
 * 计分。返回的对象**保留旧字段**（depression / anxiety / overallScore / max），
 * 因为趋势接口和结果页都按这些字段读，改字段名会让历史数据读不出来。
 * @param {string} scaleId
 * @param {(number|null)[]} answers
 */
function scorePhq(scaleId, answers) {
  const items = phqItems(scaleId);
  const maxes = phqDimMax(scaleId);
  let depression = 0, anxiety = 0;
  let selfHarm = 0;                                  // 第 9 题得分（只有完整版有）
  const perDim = { depression: [], anxiety: [] };

  items.forEach((it, i) => {
    const v = Number(answers[i] || 0);
    if (it.d === "depression") {
      depression += v;
      perDim.depression.push(v);
      if (it.n === 9) selfHarm = v;
    } else {
      anxiety += v;
      perDim.anxiety.push(v);
    }
  });

  const depGrade = gradePhq(depression, "depression", scaleId);
  const anxGrade = gradePhq(anxiety, "anxiety", scaleId);
  const worst = depression / maxes.depression >= anxiety / maxes.anxiety ? depGrade : anxGrade;

  return {
    scale: scaleId,
    kind: "phq",
    answers: answers.slice(),
    depression,
    anxiety,
    selfHarm,
    depressionLevel: depGrade.level,
    anxietyLevel: anxGrade.level,
    depressionTone: depGrade.tone,
    anxietyTone: anxGrade.tone,
    overallLevel: worst.level,
    overallTone: worst.tone,
    overallScore: Math.max(depression, anxiety),
    max: Math.max(maxes.depression, maxes.anxiety),
    dimMax: maxes,
    at: Date.now(),
  };
}

/* ===========================================================================
  结果解释（原先在 js/quiz-data.js，随题库一起搬进来）
 ---------------------------------------------------------------------------
  这几段文案只服务 PHQ / GAD 这一套：分数越高负担越重，所以要给安慰与求助路径。
  趣味测评（MBTI / DISC / 大五）**不能复用这些句子** —— 那些分数没有高低好坏。
 ===========================================================================
*/

/** 总体结论：标题 + 正文 + 语气 */
function phqAdvice(r) {
  // 第 9 题阳性时优先说求助，不先说「你的分数偏高」——
  //   这一题问的是「不如死掉 / 想伤害自己」，按量表原本的要求要单独评估。
  if (r.selfHarm && r.selfHarm > 0) {
    return {
      headline: "你勾到了「有过伤害自己的念头」，这一条需要被认真对待",
      body:
        "会这样想，通常说明你已经撑了很久、很累了，而不是你不够坚强。" +
        "请尽快和信得过的人说一说，联系学校心理健康中心，或者拨打心理援助热线。" +
        "如果现在就有具体的念头或计划，请立刻联系辅导员、身边的人，或直接去就近的医院。",
      tone: "high",
      urgent: true,
    };
  }
  const high = r.overallTone === "high";
  const mid = r.overallTone === "mid";

  if (high) {
    return {
      headline: "你最近的情绪负荷有些重，这很需要被认真对待",
      body:
        "这不是你的错，也不是意志力的问题。情绪持续低落或紧张，本身就是身体在提醒你需要休息和支持。" +
        "请多关照自己，和信任的人聊聊你的感受，也建议联系学校心理健康中心，让专业的人陪你一起看看。",
      tone: "high",
    };
  }
  if (mid) {
    return {
      headline: "整体还算平稳，但有些信号值得留意",
      body:
        "你最近可能承受了一些压力，偶尔会感到低落或紧张——这属于常见的波动范围。" +
        "试着把节奏放慢一点，保证睡眠，留一点时间做让自己放松的事。如果这种状态持续超过两周，建议找专业老师聊一聊。",
      tone: "mid",
    };
  }
  return {
    headline: "整体状态不错，保持住就很好了",
    body:
      "你的情绪状态目前比较稳定。继续保持规律作息、适度运动和与人交流的习惯，" +
      "这些看起来平常的小事，正是让人稳住的底气。",
    tone: "low",
  };
}

/** 三个具体可执行的小建议（按维度高低挑） */
function phqActions(r) {
  const list = [];
  const depHigh = r.depressionTone !== "low";
  const anxHigh = r.anxietyTone !== "low";

  if (depHigh) {
    list.push("把今天要做的事只留下最重要的 1 件，完成后给自己一个明确的肯定。");
    list.push("出门走 15 分钟，晒到太阳。光照对情绪的改善比想象中明显。");
  } else {
    list.push("给这周定一个小目标，比如读完一章书、跑两次步，完成后记下来。");
  }

  if (anxHigh) {
    list.push("睡前 30 分钟放下手机，试试 4-7-8 呼吸法：吸气 4 秒、屏息 7 秒、呼气 8 秒。");
    list.push("把担心的事写在纸上，分成「能控制」和「控制不了」两栏，只处理前一栏。");
  } else {
    list.push("给朋友或家人发条消息，聊聊近况。连接感是很好的情绪缓冲。");
  }

  list.push("今晚尽量在 23:30 前睡，睡够 7 小时——睡眠是情绪的地基。");
  return list.slice(0, 3);
}

/** 是否需要给「去看专业的人」的提示 */
function phqNeedHelp(r) {
  return Boolean(r.selfHarm && r.selfHarm > 0)
    || r.overallTone === "high"
    || r.depressionTone === "high"
    || r.anxietyTone === "high";
}
