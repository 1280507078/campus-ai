// @ts-check
/* 测评量表清单：**一个地方**定义有哪些测评、多少题、大概多久。

 ## 为什么分成「常规」和「趣味」两组
 常规测评（PHQ-9 / GAD-7 / SCL-90）是**筛查量表**，分数有临床含义；
 趣味测评（MBTI / DISC / 大五）是**自系统了解**，没有对错也没有诊断意义。
 两者混在一张列表里，用户会以为「MBTI 分数也能看趋势」。

 ## 只有「精简」进趋势曲线
 趋势曲线画的是 0~27 分的抑郁/焦虑两维；SCL-90 是 1~5 分的十维剖面，
 两把尺子混画必然读错，所以 /emotion/trend 只收有 depression 字段的记录。

 ## 题数与时长必须是真的
 页面上的「90 题 · 约 15 分钟」是照题库实际长度写的（`count` 与
 `scale-*.js` 里数组长度由测试 `test_quiz_bank.mjs` 对齐）。
 时长按每题 6~9 秒估：4 级/5 级题快一点，二选一慢一点（要读两段话）。

 ## 版权与定位
 MBTI 是商标，DISC / 大五 / PHQ / GAD / SCL-90 也各有版权方。这里的题目是
 **按公开描述改编的自评题**，不是官方量表，页面上必须写清楚「非官方、
 仅供自系统了解、不用于诊断或招聘」。
*/

/** @typedef {{id:string,group:"regular"|"fun",name:string,sub:string,count:number,minutes:number,desc:string,kind:string,note?:string,retired?:boolean}} ScaleMeta */

/** @type {ScaleMeta[]} */
const QUIZ_SCALES = [
  /* `phq-lite` 是 之前的 8 题版（两个量表各取前 4 题），
      现在**不再出现在测评中心**（retired），但必须留着：
      本机 localStorage 与数据库里还有这个 id 的历史结果，删掉的话
      「上次结果」「其他结果」会读到一个不认识的量表，页面直接掉进兜底分支。
      `quiz-center.js` 会过滤掉 retired 的那些。
*/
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
    /* 名字还叫 phq-full，但对外已经改称「精简」：16 题相对 90 题的 SCL-90
     * 就是短的那一份。**id 不能跟着改** —— id 是数据库里 result.scale 的值，
     * 改了会让之前所有记录读不出来。 */
    id: "phq-full",
    group: "regular",
    name: "情绪状态 · 精简",
    sub: "PHQ-9 全 9 题 + GAD-7 全 7 题",
    count: 16,
    minutes: 3,
    desc: "两个筛查量表的全部条目，3 分钟出两个维度的分，分档按量表原切点。结果会画进下面的趋势曲线。",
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
  {
    id: "mbti",
    group: "fun",
    name: "MBTI 性格倾向",
    sub: "二选一 · 93 题",
    count: 93,
    minutes: 12,
    desc: "四个维度（外向/内向、实感/直觉、思考/情感、判断/知觉）各 20 余题，分出 16 型之一。",
    kind: "binary",
    note: "MBTI 是商标，这里是按公开描述改编的自评题，不是官方测试。",
  },
  {
    id: "disc",
    group: "fun",
    name: "DISC 行为风格",
    sub: "28 组形容词 · 每组选最像 / 最不像",
    count: 28,
    minutes: 8,
    desc: "支配 D、影响 I、稳健 S、严谨 C 四种风格。看的是你在团队里习惯怎么做，不是能力强弱。",
    kind: "disc",
  },
  {
    id: "big5",
    group: "fun",
    name: "大五人格",
    sub: "五级评分 · 60 题",
    count: 60,
    minutes: 8,
    desc: "开放性、尽责性、外向性、宜人性、情绪稳定性五个维度，是目前学界最常用的人格框架。",
    kind: "scale5",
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
    // 题数/维度写在卡片里了，这里只说「怎么答、结果去哪」，否则同一句要说两遍
    lead: "两种筛查量表，按最近两周的实际情况作答；精简进下面的曲线，完整版单独看。",
  },
  {
    key: "fun",
    title: "趣味测评",
    lead: "认识自己的性格与风格，没有对错、没有诊断意义，也不会写进趋势曲线。",
  },
];

/** 测评中心能看到的量表（retired 的只在历史结果里出现） */
function quizVisibleScales() {
  return QUIZ_SCALES.filter((s) => !s.retired);
}
