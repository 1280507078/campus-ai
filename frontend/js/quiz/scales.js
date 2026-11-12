// @ts-check
/* 测评量表清单：**一个地方**定义有哪些测评、多少题、大概多久。
 *
 * ## 只留「精简」和「完整」
 * 竞赛包只收两个筛查量表：
 *   · 精简 = PHQ-9 全 9 题 + GAD-7 全 7 题（16 题），出抑郁/焦虑两个维度；
 *   · 完整 = SCL-90（90 题），出十项因子的剖面，单独看。
 * 性格类（MBTI / DISC / 大五）没有临床含义，混在这张列表里会让人以为
 * 「性格分也能看趋势」，所以这棵树里一个都不放，也没有「趣味测评」分组。
 *
 * ## 题数与时长必须是真的
 * 页面上的「90 题 · 约 15 分钟」是照题库实际长度写的（`count` 与
 * `scale-*.js` 里数组长度由测试 `test_quiz_bank.mjs` 对齐）。
 * 时长按每题 6~9 秒估：4 级题快一点，5 级题慢一点。
 *
 * ## 版权与定位
 * PHQ / GAD / SCL-90 各有版权方。这里的题目是**按公开描述改编的自评题**，
 * 不是官方量表，页面上必须写清楚「非官方、仅供自我了解、不用于诊断」。
 */

/** @typedef {{id:string,group:"regular",name:string,sub:string,count:number,minutes:number,desc:string,kind:string,note?:string,retired?:boolean}} ScaleMeta */

/** @type {ScaleMeta[]} */
const QUIZ_SCALES = [
  /* ⚠️ `phq-lite` 为 8 题版（两个量表各取前 4 题），**不在测评中心展示**
   *    （retired），但必须保留：localStorage 中仍有该 id 的历史结果，
   *    删除后「上次结果」会读到未知量表，进入兜底分支。 */
  {
    id: "phq-lite",
    group: "regular",
    name: "情绪状态 · 精简（旧）",
    sub: "PHQ-9 / GAD-7 各取前 4 题",
    count: 8,
    minutes: 1,
    desc: "早期版本：抑郁、焦虑两个维度各 4 题。入口已下线，历史结果仍可查看。",
    kind: "scale4",
    retired: true,
  },
  {
    /* 名字还叫 phq-full，但对外称「精简」：16 题相对 90 题的 SCL-90 就是短的那份。
     * **id 不能跟着改** —— id 是数据库里 result.scale 的值，改了旧记录就读不出来。 */
    id: "phq-full",
    group: "regular",
    name: "情绪状态 · 精简",
    sub: "PHQ-9 全 9 题 + GAD-7 全 7 题",
    count: 16,
    minutes: 3,
    desc: "两个筛查量表的全部条目，3 分钟出两个维度的分，分档按量表原切点。",
    kind: "scale4",
    note: "PHQ-9 第 9 题涉及自伤念头。选了「有几天」及以上时，结果页会优先给出求助方式。",
  },
  {
    id: "scl90",
    group: "regular",
    name: "情绪状态 · 完整",
    sub: "SCL-90 · 90 题 · 十项因子",
    count: 90,
    minutes: 15,
    desc: "躯体化、强迫、人际敏感、抑郁、焦虑、敌对、恐怖、偏执、精神病性、睡眠饮食，十块各量一遍，出的是剖面图而不是一个总分。",
    kind: "scl5",
    note: "题目按各因子的公开描述改编，不是官方量表。第 43 题涉及自伤念头，选了「中度」及以上时结果页会优先给出求助方式。",
  },
];

/** 按 id 取量表；不认识返回 null（URL 里传错 id 要能优雅处理） */
function quizScale(id) {
  for (const s of QUIZ_SCALES) if (s.id === id) return s;
  return null;
}

/** 分组标题（页面直接拿去渲染） */
const QUIZ_GROUPS = [
  {
    key: "regular",
    title: "常规测评",
    lead: "两种筛查量表：精简（PHQ-9 + GAD-7，16 题）出抑郁/焦虑两个维度；"
      + "完整（SCL-90，90 题）出十项因子的剖面，单独看。按最近两周的实际情况作答。",
  },
];

/** 测评中心能看到的量表（retired 的只在历史结果里出现） */
function quizVisibleScales() {
  return QUIZ_SCALES.filter((s) => !s.retired);
}
