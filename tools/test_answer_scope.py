# -*- coding: utf-8 -*-
"""口径守卫：回答的日期窗口、归纳方式、对象对不对。

这个文件守的是「答的是不是那一件事」，跟 test_weather_answer.py（天气怎么答）、
test_docs_fallback.py（检索怎么兜）不是同一层：

  · 日期窗口 —— 问「这周」答成了「今天起三天」，周一到周四的课整个漏掉
  · 归纳 —— 一句是非问句换来一张 14 行课表，用户还得自己扫
  · 动作缺失 —— 问「怎么请假」拿到休学/退学的流程（照着办就是去退学）
  · 对象张冠李戴 —— 问「食堂几点开门」拿到**图书馆**的开放时间
  · 时钟 —— 「现在几点」答成天气，「今天星期几」还去查了一次课表
  · 判据一致性 —— 同一个 quick 集合在 route_of 和 generate_plan 里写了两遍

跑法：

    python tools/test_answer_scope.py

全是**纯本地函数**，不连数据库、不调模型、不起服务 —— 刻意做成可以随时跑。
   需要真实模型参与的判断（比如「模型会不会照着流程编」）不放进来：
   那种事只能靠把判据搬到代码里，靠断言模型的行为是不可靠的。
"""
import os
import re
import sys
from datetime import date, timedelta

os.environ.setdefault("QDRANT_URL", "")          # 免得连真实向量库

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "backend"))

from services import study_agent as A          # noqa: E402
from services import refusals as R             # noqa: E402
from routers import planner as P               # noqa: E402

FAIL = 0
N = 0


def check(name, cond, detail=""):
    global FAIL, N
    N += 1
    if cond:
        print("  [PASS] " + name)
    else:
        FAIL += 1
        print("  [FAIL] " + name)
        if detail:
            print("         -> " + str(detail)[:260])


def show(text):
    """缩进打印一段多行回答。"""
    print("     " + str(text).replace("\n", "\n     "))


# 固定锚点：是**周五**。用真实 today 会让这个文件在别的星期几
# 悄悄测出不同的东西 —— 周五问「这周」和周三问「这周」根本不是同一个用例。
TODAY = date(2026, 10, 23)
MON = date(2026, 10, 19)          # 本周一
assert TODAY.weekday() == 4, "锚点必须落在周五"


def course(name, anchor, slot, start, end, place=""):
    """一条按周重复的课。date 只代表星期几，weeks 空 = 每周都上。"""
    return {"name": name, "date": anchor.isoformat(), "weeks": "",
            "slot_order": slot, "start": start, "end": end,
            "location": place, "teacher": ""}


# 本周：周一 2 节、周三 2 节、周四 1 节，周五六日没课 —— 共 5 节
COURSES = [
    course("高等数学", MON, 1, "08:10", "08:55", "启智楼 A301"),
    course("大学英语", MON, 3, "10:05", "10:50", "博文楼 B204"),
    course("数据结构", MON + timedelta(days=2), 2, "09:00", "09:45", "致远楼 C302"),
    course("计算机网络", MON + timedelta(days=2), 4, "14:00", "14:45", "知行楼 B105"),
    course("计算机组成原理", MON + timedelta(days=3), 1, "08:10", "08:55", "致远楼 C201"),
]

print("=" * 62)
print("① 日期窗口：「这周」在问课表时必须按整周")
print("=" * 62)

r = A.parse_date_range("这周有几节课", TODAY)
check("排计划口径的「这周」仍是「今天~周日」（没被顺手改坏）",
      r == (TODAY, 3), r)

r = A.parse_date_range("这周有几节课", TODAY, allow_past=True, whole_week=True)
check("问课表口径的「这周」= 本周一起 7 天", r == (MON, 7), r)

r = A.parse_date_range("上周有课吗", TODAY, allow_past=True, whole_week=True)
check("「上周」必须能认出（不能当成没点日期按今天答）",
      r == (MON - timedelta(days=7), 7), r)

r = A.parse_date_range("上周末有课吗", TODAY, allow_past=True)
check("「上周末」= 上周六起 2 天", r == (MON - timedelta(days=2), 2), r)

r = A.parse_date_range("上周三有课吗", TODAY, allow_past=True)
check("「上周三」落到上周的周三", r == (MON - timedelta(days=5), 1), r)

r = A.parse_date_range("下周三有课吗", TODAY, allow_past=True)
check("「下周三」没被「上」的新规则带偏", r == (MON + timedelta(days=9), 1), r)

print()
print("=" * 62)
print("② 课表回答：多天要给总数，是非问句要先给结论")
print("=" * 62)

txt, _tr = P._local_ask(COURSES, "这周有几节课", TODAY, force=True)
show(txt)
check("本周 7 天都算进去了（共 5 节，不是「剩下几天」）",
      "5 节" in txt, txt)
check("周一那两节课没被漏掉", "周一 2 节" in txt, txt)
check("归纳成一句，不再逐天铺 7 行", txt.count("\n") <= 1, txt)
check("没课的那几天也点出来（找空白时间用得上）", "没课的是" in txt, txt)

txt, _tr = P._local_ask(COURSES, "这周有课吗", TODAY, force=True)
show(txt)
check("「有课吗」先给「有」，不是先甩一张表",
      "有课" in txt[:26] and "5 节" in txt, txt)

txt, _tr = P._local_ask(COURSES, "下周有几节课", TODAY, force=True)
check("「下周有几节课」同样归纳", "5 节" in txt and "一共" in txt, txt)
check("下周的日期区间对（10-26 ~ 11-01）",
      "10-26" in txt and "11-01" in txt, txt)

txt, _tr = P._local_ask(COURSES, "这周哪天空", TODAY, force=True)
show(txt)
check("「哪天空」仍只数**剩下的**日子（和整周口径分开了）",
      "10-23" in txt and "10-19" not in txt, txt)

txt, _tr = P._local_ask(COURSES, "查课表", TODAY, force=True)
check("「查课表」给完整一周（这个要的就是表格，不该归纳成一句）",
      txt.count("\n") >= 5 and "10-19" in txt and "10-25" in txt, txt)

txt, _tr = P._local_ask(COURSES, "明天有课吗", TODAY, force=True)
check("单天的「明天几节课」没被多天归纳抢走（还带时间和课名）",
      "没有课" in txt, txt)

txt, _tr = P._local_ask([], "这周有几节课", TODAY, force=True)
check("没课表时说实话（不假装算出 0 节）", "时间表还是空的" in txt, txt)

# 现象：连堂课在库里是**两条记录**（一个节次一条）
#    但问的是「几门课」。门数直接用 len(hits) 时，一门课报成两门 ——
#    「明天有几门课」答「共 2 门课：08:10 操作系统、09:00 操作系统」。
_LIAN = [
    {"name": "操作系统", "date": "2026-10-20", "start": "08:10",
     "end": "08:55", "location": "致远楼 B105", "weeks": "1-16周"},
    {"name": "操作系统", "date": "2026-10-20", "start": "09:00",
     "end": "09:45", "location": "致远楼 B105", "weeks": "1-16周"},
]
_t, _ = P._local_ask(_LIAN, "明天有几门课", date(2026, 10, 19), force=True)
show(_t)
check("连堂课问「几门」不翻倍（1 门课，不是 2 门）",
      "1 门课" in _t and "2 节" in _t, _t)
check("同一门课不重复列两遍", _t.count("操作系统") == 1, _t)
_t, _ = P._local_ask(_LIAN, "明天几节课", date(2026, 10, 19), force=True)
show(_t)
check("问「几节」先报节数（共 2 节），不能只答 1 门",
      "共 2 节" in _t, _t)
_t, _ = P._local_ask(_LIAN, "查课表", date(2026, 10, 19), force=True)
check("查课表按「门」报、节数放括号里", "1 门课（2 节）" in _t, _t)

print()
print("=" * 62)
print("②b 同一件事的两种说法必须走同一条路")
print("=" * 62)

for q in ("这周哪天空", "这周哪些天没课", "这周哪几天没课", "哪些天有空", "什么时候空"):
    r = P.route_of(q, COURSES, TODAY, False)
    check("「" + q + "」走 local_ask（不是丢给模型）", r == "local_ask", r)
    check("「" + q + "」本地能答出来", P._local_ask_first(COURSES, q, TODAY) is not None)

check("「帮我排 3 天计划」仍走 plan（问空档的口径不能把「要排」也抢过来）",
      P.route_of("帮我排 3 天计划", COURSES, TODAY, False) == "plan",
      P.route_of("帮我排 3 天计划", COURSES, TODAY, False))

# 地点 + 学习动作 = 去那儿学（实测：「周六上午去图书馆复习英语」
#   被文档路接走，答成了「图书馆一楼总服务台有专座申请…申请时间每年 2-3 月」）。
check("「周六上午去图书馆复习英语」是排计划，不是查图书馆规定",
      P.route_of("周六上午去图书馆复习英语", COURSES, TODAY, False) == "plan",
      P.route_of("周六上午去图书馆复习英语", COURSES, TODAY, False))
check("同一句话里的地点没把「几点开门」抢走",
      P.route_of("图书馆几点开门", COURSES, TODAY, False) == "docs",
      P.route_of("图书馆几点开门", COURSES, TODAY, False))
check("「高数怎么复习」仍走 explain（问方法的不许被排成表）",
      P.route_of("高数怎么复习", COURSES, TODAY, False) == "explain",
      P.route_of("高数怎么复习", COURSES, TODAY, False))
# 「下周一交实验报告」：动作是"交"，不是"学"。`_STUDY_ACTIONS` 里没有「交」时
#   这句被判成"没看懂"，用户收到「这句我没看懂要做什么」。
for _q in ("下周一交实验报告", "周三交论文", "下周一交高数作业"):
    check("「" + _q + "」是排计划（有交付物 + 截止日）",
          P.route_of(_q, COURSES, TODAY, False) == "plan",
          P.route_of(_q, COURSES, TODAY, False))
check("「图书馆有自习室吗」仍走 docs（问设施，不是要排表）",
      P.route_of("图书馆有自习室吗", COURSES, TODAY, False) == "docs",
      P.route_of("图书馆有自习室吗", COURSES, TODAY, False))

# 语料兜底：把 48 篇手册的「常问」逐条喂给 route_of，
#   95 句没进文档路。「书怎么借」「能借几本书」「校医院电话」「快递在哪取」
#   被回成「这句我没看懂」，甚至排了一份计划；而手册里明确写着答案。
#   现在按「问句形态 + 语料能命中」兜底，同时不许抢排计划。
for q in ("校医院电话", "校医院电话是多少", "快递在哪取", "快递到哪取", "快递怎么取",
          "取快递", "快递地址怎么填", "菜鸟驿站几点开门", "书怎么借", "怎么还书",
          "能借几本书", "考试要带什么", "心理热线", "wifi 连不上"):
    r = P.route_of(q, COURSES, TODAY, False)
    check("「" + q + "」走 docs（手册里写着）", r == "docs", r)
for q in ("这周五考试帮我复习", "这周复习高数", "帮我排这周的计划",
          "每天晚上背单词一小时", "下周要考试了"):
    r = P.route_of(q, COURSES, TODAY, False)
    check("「" + q + "」仍是 plan（语料兜底不许抢排计划）", r == "plan", r)
check("「高数怎么复习」仍是 explain（兜底不许抢方法题）",
      P.route_of("高数怎么复习", COURSES, TODAY, False) == "explain",
      P.route_of("高数怎么复习", COURSES, TODAY, False))

# 全语料守卫：每篇自己写的「常问」都必须能进文档/直答路。
# 少一条就说明词表或兜底又漏了 —— 这正是那 95 条的来源。
_docs_dir = os.path.join(ROOT, "backend", "data", "campus_docs")
_bad_faq = []
_n_faq = 0
for _fn in sorted(os.listdir(_docs_dir)):
    if not _fn.endswith(".md"):
        continue
    with open(os.path.join(_docs_dir, _fn), encoding="utf-8") as _f:
        _mt = re.search(r"^>\s*常问[：:]\s*(.+)$", _f.read(), re.M)
    if not _mt:
        continue
    for _q in [x.strip() for x in re.split(r"[/／]", _mt.group(1)) if x.strip()]:
        _n_faq += 1
        if P.route_of(_q, COURSES, TODAY, False) not in ("docs", "quick", "local_ask"):
            _bad_faq.append((_fn, _q, P.route_of(_q, COURSES, TODAY, False)))
check("全语料「常问」%d 条都能进文档/直答路" % _n_faq,
      not _bad_faq, str(_bad_faq[:5]))

# 同一件事的不同问法：篇头的「常问」只写 20 句，学生嘴里远不止这些。
#   下面这些既不在「常问」里，也不含文件名里的「素质测评」，靠的是
#   对象词（班委/加分/二课…）与语料兜底两道路由 —— 少一个词就落 unclear，
#   回一句「这句我没看懂」，而分值就写在那三张表里。
for _q in ("综测加分怎么算的", "班委能加几分", "学生会干事加分吗", "献血加多少分",
           "大创结项能加分吗", "论文加分怎么算", "文明宿舍有加分吗",
           "素质测评怎么折算", "综测扣分有哪些", "二课学分不够会怎样",
           "综测的分数怎么来的", "评奖学金看综测吗"):
    _r = P.route_of(_q, COURSES, TODAY, False)
    check("「" + _q + "」走 docs（素质测评）", _r == "docs", _r)

# 只问一个分值、句子里既不提「综测」也不带「怎么」的说法。
#   这批句子只有「疑问形态 + 学校事务对象」一条路可走：
#   缺一个对象词（专利 / 六级 / 记过 / 校运会…）就落 plan，被排成一份学习计划。
for _q in ("六级过了加几分", "实用新型专利加多少", "数学建模省一等奖加几分",
           "学科竞赛国家级二等奖加几分", "校运会拿第一加多少",
           "记过扣多少分", "卫生检查被通报三次扣多少",
           "当两个干部能加两次吗", "同一件事拿了两个奖能加两次吗",
           "志愿汇时长算不算", "学院细则和学校细则不一样听谁的"):
    _r = P.route_of(_q, COURSES, TODAY, False)
    check("「" + _q + "」走 docs（问的是分值口径）", _r == "docs", _r)

print()
print("=" * 62)
print("②b-2 作息题（第几节几点）不能答成「没有这门课」")
print("=" * 62)
# 这组会被全判成 course：_COURSE_DETAIL_Q 的「几点上」把「上午几点上课」
# 当成了查某门课，quick 回「课表里没有这门课」。作息表在手册里，走 docs。
for q in ("上午几点上课", "课间休息多久", "早八几点", "作息时间表", "下午几点下课"):
    r = P.route_of(q, COURSES, TODAY, False)
    check("「" + q + "」走 docs（手册有官方作息表）", r == "docs", r)
for q in ("计组几点上", "高数什么时候上"):
    r = P.route_of(q, COURSES, TODAY, False)
    check("「" + q + "」仍走 quick（问的是某门课，不是全校作息）", r == "quick", r)

# 「几点下课」有两种问法，别一起归到作息表：
#   点了具体哪一天（明天 / 下周一）= 查课表，算得出最后一节几点放；
#   只给时段（下午几点下课）= 查全校作息，手册里那张表。
#   体检时「我明天几点下课」被答成「学校手册里没有写这一条」，就是这里缺了一刀。
for q in ("明天几点下课", "下周一最后一节", "今天课上到几点"):
    r = P.route_of(q, COURSES, TODAY, False)
    check("「" + q + "」走 local_ask（具体某天的放课时间，课表里算）",
          r == "local_ask", r)
_txt_end, _ = P._local_ask(COURSES, "下周一几点下课", TODAY, force=True)
check("「几点下课」答出具体时间", "下课" in _txt_end, _txt_end)

# 「下午有空吗」问的是空不空，只回一句「有 1 门课」等于让用户自己算。
_txt_gap, _ = P._local_ask(COURSES, "下周三下午有空吗", TODAY, force=True)
check("「下午有空吗」要答出空档窗口（不是只报有课）",
      "空着的是" in _txt_gap, _txt_gap)
_txt_all, _ = P._local_ask(COURSES, "下周一下午有空吗", TODAY, force=True)
check("整段没课时说清「整段都空着」", "整段都空着" in _txt_all, _txt_all)

# 「明天没有课」是半个答案 —— 问的人真正想知道的是下次什么时候有课。
_txt_nx, _ = P._local_ask(COURSES, "明天有几节课", TODAY, force=True)
check("没课的那天补一句「下一节」", "下一节是" in _txt_nx, _txt_nx)

# 指向导入入口时，页面在界面里叫「时间表」；后端文案不能再用「学习规划」——
#   顶栏叫「学业规划」，文案用别的名字，用户照着找会找不到。
_txt_empty, _ = P._local_ask([], "明天有几节课", TODAY, force=True)
check("课表为空时指向「时间表」页（不叫「学习规划」）",
      "时间表" in _txt_empty and "学习规划" not in _txt_empty, _txt_empty)

# 「哪几天有空」这个说法在文件里写了 5 遍，改一处会漏四处。
# 现在收拢成 _FREE_DAYS_PAT，这里守「不许再冒出新副本」。
_src2 = open(os.path.join(ROOT, "backend", "routers", "planner.py"),
             encoding="utf-8").read()
_body = "\n".join(ln for ln in _src2.splitlines() if not ln.strip().startswith("#"))
check("「哪天空」这类字面量只剩定义处一份（没有第五次手抄）",
      _body.count("哪天空") <= 1, "出现 %d 次" % _body.count("哪天空"))

print()
print("=" * 62)
print("②c 课表按周重复：按锚点日期过滤会漏课")
print("=" * 62)

# 课表的 date 只是「属于哪一周的星期几」。拿它跟查询区间比大小，
# 区间一旦不覆盖那一周就 0 条 —— 模型随即说"这几天没有课"。
_out, brief = A._tool_get_timetable(
    {"courses": COURSES, "window": ("", "")},
    {"date_from": "2026-10-26", "date_to": "2026-11-01"})
check("查下周时按「星期几 + 周次」兜底，不是 0 条",
      _out["count"] == 5 and "0 条" not in brief, brief)

_out, brief = A._tool_get_timetable(
    {"courses": COURSES, "window": ("", "")},
    {"date_from": "2026-11-09", "date_to": "2026-11-15"})
check("再往后两周也一样（按周重复，每周都上）", _out["count"] == 5, brief)

_out, brief = A._tool_get_timetable(
    {"courses": COURSES, "window": ("", "")},
    {"date_from": "", "date_to": ""})
check("不给日期时是全量，不受影响", _out["count"] == 5, brief)

# 兜底不能被用来「编出本来没有的课」：只查周末（五六日）时，
# 课在周一和周三，按周次筛也应该真的是 0 —— 这是正确结果，不是漏。
_out, brief = A._tool_get_timetable(
    {"courses": [c for c in COURSES if c["name"] in ("高等数学", "数据" + "结构")],
     "window": ("", "")},
    {"date_from": "2026-10-24", "date_to": "2026-10-25"})
check("确实没课的两天仍然是 0 条（兜底不许凭空造课）", _out["count"] == 0, brief)

print()
print("=" * 62)
print("③ 文档：问句的动作在片段里没有 -> 不许套别的流程")
print("=" * 62)

# 「请假」在 29 篇语料里一次都没有，但检索会命中休学/退学（都讲离校）
HITS_SUSPEND = [
    {"source": "2.休学手续办理流程",
     "text": "以报告形式附家长意见，携材料至二级学院领导审批，凭离校通知办理好离校手续后离校。"},
    {"source": "3.退学手续办理流程",
     "text": "学生申请退学，需家长签字，办理离校手续。"},
]
miss = A._missing_actions("怎么请假", HITS_SUSPEND)
check("「请假」被算成缺失动作（返回空会让检查形同虚设）",
      miss == ["请假"], miss)

ans = A._docs_no_procedure_answer(miss, HITS_SUSPEND)
show(ans)
check("答案是「手册里没写」，不是一套流程", "没有写" in ans, ans)
check("点名了问的是哪件事", "请假" in ans, ans)
check("明确警告命中的文档讲的是另一件事", "别照着办" in ans, ans)
check("给出可执行的下一步（问谁）", "教务处" in ans or "辅导员" in ans, ans)
check("不许出现「来源：」（片段跟问题无关，标出处等于把无关文档当依据）",
      "来源：" not in ans, ans)
check("文件名前的序号被洗掉（2.休学… -> 休学…）",
      "2." not in ans and "休学手续办理流程" in ans, ans)

for q, word in (("怎么请假", "请假"), ("补考怎么报名", "补考"),
                ("奖学金怎么申请", "奖学金"), ("免修怎么弄", "免修"),
                ("能转学吗", "转学"), ("能换宿舍吗", "换宿舍")):
    m = A._missing_actions(q, HITS_SUSPEND)
    check("「" + q + "」能抽出动作「" + word + "」", word in m, m)

HITS_CARD = [{"source": "校园一卡通线上充值指南",
              "text": "打开完美校园，选择充值，输入金额。"}]
check("「校园卡怎么充值」的动作用在了片段里 -> 不误判",
      A._missing_actions("校园卡怎么充值", HITS_CARD) == [],
      A._missing_actions("校园卡怎么充值", HITS_CARD))

print()
print("=" * 62)
print("③b 出处：答不上来就别标，同一篇别列两次")
print("=" * 62)

_ans_no = ("学校手册里没有写具体的考试安排，建议联系教务处（0591-83969194）。\n\n"
           "来源：《8.学生缓考办理流程》、《新教务系统操作指南》、"
           "《图书馆借阅流程》、《图书馆借阅流程》")
_clean = A._clean_sources(_ans_no)
show(_clean)
check("正文说没写 -> 出处整行删掉（不构成依据）", "来源：" not in _clean, _clean)
check("正文本身留着", "没有写" in _clean, _clean)

_ans_ok = ("图书馆开放时间为周一至周日8:00-22:00。\n\n来源：《图书馆开放时间》")
_clean = A._clean_sources(_ans_ok)
check("正常回答保留出处", "来源：《图书馆开放时间》" in _clean, _clean)

_ans_dup = ("2027年1月21日放寒假。\n\n来源：《阳光学院2026-2027学年校历》、"
            "《阳光学院2026-2027学年校历》")
_clean = A._clean_sources(_ans_dup)
check("同一篇列两次 -> 只留一次", _clean.count("《") == 1, _clean)

# 向量检索的篇名带文件名里的「9.」，文件名兜底给的是洗过的篇名 ——
# 先按原样去重就会把同一篇列两遍（「查卷怎么申请」验证）。
_ans_num = ("开学后第四周前交申请表。\n\n"
            "来源：《9.学生查卷申请办理流程》、《学生查卷申请办理流程》")
_clean = A._clean_sources(_ans_num)
check("带序号和不带序号算同一篇，只列一次",
      _clean.count("学生查卷申请办理流程") == 1, _clean)
check("序号前缀被洗掉（页面上不出现「9.」）", "9." not in _clean, _clean)

_ans_tick = ("考试安排可以在新教务系统中查看。路径：一站式服务平台→教务服务→考务服务。"
             "`来源：《新教务系统操作指南》`")
_clean = A._clean_sources(_ans_tick)
check("反引号包住的出处被清掉（提示词自己带的格式，模型照抄了）",
      "`" not in _clean, _clean)
check("行内出处被搬到独立一行（否则页面上挤在句尾）",
      "\n" in _clean and _clean.rstrip().endswith("《新教务系统操作指南》"), _clean)

_ans_num = "周一至周五 8:00 开门。\n\n来源：《2.图书馆开放时间》"
_clean = A._clean_sources(_ans_num)
check("出处里的序号前缀洗掉", "2." not in _clean and "图书馆开放时间" in _clean, _clean)

print()
print("=" * 62)
print("④ 文档：问的是食堂、命中讲的是图书馆 -> 张冠李戴")
print("=" * 62)

HITS_LIB = [{"source": "图书馆开放时间",
             "text": "图书馆校本部开放时间为周一至周日8:00-22:00。"}]
ents = A._entity_mismatch("食堂几点开门", HITS_LIB)
check("问食堂、命中图书馆 -> 判成张冠李戴", ents == ["食堂"], ents)

ans = A._docs_wrong_entity_answer(ents, HITS_LIB)
show(ans)
check("答案里说清不是食堂", "不是「食堂」" in ans, ans)
check("提醒「数套错了比不给更糟」", "套错" in ans, ans)
check("不调模型就不会编出时间", "8:00" not in ans and "22:00" not in ans, ans)

check("问图书馆、命中图书馆 -> 不判",
      A._entity_mismatch("图书馆几点开门", HITS_LIB) == [],
      A._entity_mismatch("图书馆几点开门", HITS_LIB))

# 误伤的回归：报修指南正文可能一次都不写「宿舍」，但动作对得上
HITS_REPAIR = [{"source": "校园报修系统使用指南",
                "text": "在系统中与维修师傅进行文字或电话交流，教学楼也可报修。"}]
check("不误伤：「宿舍报修」动作词全部命中 -> 放行（这条出现过）",
      A._entity_mismatch("宿舍报修找谁", HITS_REPAIR) == [],
      A._entity_mismatch("宿舍报修找谁", HITS_REPAIR))

check("「医务室几点开门」命中图书馆 -> 照样判（没有动作词就没有豁免）",
      A._entity_mismatch("医务室几点开门", HITS_LIB) == ["医务室"],
      A._entity_mismatch("医务室几点开门", HITS_LIB))

# 豁免必须看**篇名**，不是正文：
#   「体育场馆怎么预约」拿《图书馆空间使用管理办法》答了
#   「新教务系统里有免听模块」—— 正文里"研讨间需预约"有个「预约」就绕过了实体校验。
HITS_SPACE = [{"source": "图书馆空间使用管理办法",
               "text": "研讨间需预约，一次两小时，凭校园卡进场。"}]
check("正文里有「预约」不算豁免：体育场馆问的是场馆，不是图书馆",
      A._entity_mismatch("体育场馆怎么预约", HITS_SPACE) == ["体育场馆"],
      A._entity_mismatch("体育场馆怎么预约", HITS_SPACE))
check("篇名里写着这个动作才豁免（报修那条仍放行）",
      A._entity_mismatch("宿舍报修找谁", HITS_REPAIR) == [])

# 签名守卫：`ask_docs` 调它时带第 3 个参数（原问句，用来判该问哪个部门）。
#   只改调用点、没改函数定义 -> 线上 500，而单测仍全绿。
_wrong = A._docs_wrong_entity_answer(["体育场馆"], [], "体育场馆怎么预约")
check("对象不符：能带原问句判部门（问场馆指后勤）",
      "后勤" in _wrong, _wrong[:80])

print()
print("=" * 62)
print("⑤ 时钟：几号 / 星期几 / 几点 直接算，不查任何东西")
print("=" * 62)

for q in ("今天几号", "今天星期几", "今天周几", "现在几点", "几点了",
          "今天是几月几号", "现在时间"):
    check("「" + q + "」走 clock 快路", A.quick_kind(q) == "clock",
          A.quick_kind(q))

for q, want in (("明天几点上课", "course"), ("几号楼上课", "place"),
                ("明天上课要带伞吗", "weather"), ("高数在哪上", "course")):
    check("「" + q + "」仍走 " + want + "（clock 判据不能太宽）",
          A.quick_kind(q) == want, A.quick_kind(q))

txt = A.quick_answer("clock", {}, "今天星期几")
check("「今天星期几」答的是星期几", "周" in txt, txt)
txt = A.quick_answer("clock", {}, "现在几点")
check("「现在几点」答的是时刻", re.search(r"\d{1,2}:\d{2}", txt) is not None, txt)
txt = A.quick_answer("clock", {}, "今天几号")
check("「今天几号」给完整年月日", re.search(r"\d{4}-\d{2}-\d{2}", txt) is not None, txt)

print()
print("=" * 62)
print("⑤b 问助手自己：能力清单和自我介绍")
print("=" * 62)

for q in ("你能做什么", "你会什么", "你都会啥", "你能帮我做什么"):
    r = P.small_talk(q)
    check("「" + q + "」有固定回答（不落模型）", bool(r), r)
    check("回答里列了真有的能力（时间表/计划/待办/天气）",
          bool(r) and all(w in r for w in ("时间表", "排计划", "待办", "天气")), r)

for q in ("你是谁", "你叫什么"):
    r = P.small_talk(q)
    check("「" + q + "」有自我介绍", bool(r) and "小Y同学" in r, r)

check("带任务的句子不能被当成自我介绍抢走",
      P.small_talk("你会做计划吗") is None, P.small_talk("你会做计划吗"))
check("「你好，帮我排个计划」仍走正常流程（带任务就不算寒暄）",
      P.small_talk("你好，帮我排个计划") is None, P.small_talk("你好，帮我排个计划"))

print()
print("=" * 62)
print("⑤c 对话页胶囊：每条都有确定落点，不靠模型猜")
print("=" * 62)

# 句子是从 plan.html 里**原样抄下来**的。改胶囊时必须同步这里 ——
# 否则会出「点了气泡，AI 反问一句」这种当面出错（用户看不出是判据没覆盖）。
_CHIPS = {
    "你有什么功能？": "meta",
    "这周哪几天有空档？": "local_ask",
    "我记的待办还有哪些？": "todo",
    "食堂随便推荐一家档口吧。": "canteen",
    "明天天气怎么样？": "weather",
    "什么时候放寒假？": "docs",
}
for q, want in _CHIPS.items():
    got = "meta" if P.small_talk(q) else (A.quick_kind(q) or P.route_of(q))
    check(f"「{q}」走 {want}", got == want, str(got))

# 能力清单必须和真有的快路一一对应：首屏就摆着「随机推荐一家档口」，
# 清单里却没有食堂 —— 用户问「你有什么功能」会以为这个不能问。
_cap = P.small_talk("你有什么功能？") or ""
check("能力清单里有食堂（首屏有这颗胶囊）", "食堂" in _cap, _cap[:24])
check("能力清单里有找路/距离", "找路" in _cap and "怎么走" in _cap, _cap[:24])

check("「帮我排 3 天…」仍走 plan（这条本来就该由模型排）",
      P.route_of("帮我排 3 天的复习计划，安排在空档里。") == "plan",
      P.route_of("帮我排 3 天的复习计划，安排在空档里。"))

print()
print("=" * 62)
print("⑥ 判据一致性：quick 集合只能有**一处**")
print("=" * 62)

# 判据只留一份：`route_of()` 里那一处集合是**唯一**来源，
# 同一个判据写两遍就一定有一遍会被忘记 —— 那时两处「一样」也不代表对，
# 只证明它们一起错（「现在几点」会被答成天气、「这学期有哪几门课」
# 会仍旧落到 plan 去查课表）。
# generate_plan 只看 `_route == "quick"` 转发。守的是：
#   ① 集合只许出现一次；
#   ② 分派处必须是 `_route == "quick"`；
#   ③ 不许再冒出手抄的 `_qk == "xxx"` 死分支。
_src = open(os.path.join(ROOT, "backend", "routers", "planner.py"),
            encoding="utf-8").read()
# 先把**注释行**剔掉再匹配：说明文字里会引用 `_qk in (...)` 这种写法，
#    不剔的话守卫会把注释当成代码、永远报"有两处"。守卫自己写错，
#    比没有守卫更误导人（`([^)]*)` 也会把注释吃进来）。
_code = "\n".join(ln for ln in _src.split("\n")
                  if not ln.lstrip().startswith("#"))
# 不维护 kind 清单，只看 `_qk` 有没有值：
#   清单抄一份就会漏一份 —— 加 `clinic` / `venue` 时忘了补，
#   这两类虽然 quick_kind 认得出，却仍旧往下走，最后排一份作息表。
#   断言的是"代码里没有这种集合字面量"，加了反而会失败。
_sets = re.findall(r'_qk in \(((?:\s*"[a-z_]+"\s*,?)+)\)', _code)
check("quick 分派只看 `_qk` 是否有值（不维护 kind 清单）",
      not _sets and re.search(r"(?m)^\s*if _qk:\s*$", _code) is not None, _sets)
check("分派处按 _route 转发，不手抄集合",
      'if _route == "quick":' in _code)
# 死分支：注释里可能引用 `if _qk == "course"` 作对照，所以只认真实代码行
check("没有残留的 `_qk == xxx` 死分支",
      not re.search(r'(?m)^\s*if _qk == "', _code),
      re.findall(r'(?m)^\s*if _qk == ".*', _code))

_routes = re.findall(r'return "(schedule_add|quick|docs|explain|local_ask|plan)"', _src)
check("route_of 仍是六分类（没被顺手加第七类）",
      set(_routes) == {"schedule_add", "quick", "docs", "explain", "local_ask", "plan"},
      sorted(set(_routes)))

print()
print("=" * 62)
print("⑦ 月份区间：一个月有 30 天，不能只算 7 天")
print("=" * 62)

# 问题：「我下个月有课吗」这里返回 None → 落 plan → 模型把 5 条模板课
# 自己展开成「11月1日（星期一）高数、11月2日（星期二）数据结构、11月3日计组」。
# 而 是**周日**，高数在周一、数据结构在周三：日期、星期、课名三样全错，
# 还只列了三天就说完了。它列的就是"每周的节奏"，只是被翻译成了一串错日期。
_r = A.parse_date_range("我下个月有课吗", TODAY, allow_past=True)
check("「下个月」= 11-01 起 30 天", _r == (date(2026, 11, 1), 30), _r)

_r = A.parse_date_range("11月有课吗", TODAY, allow_past=True)
check("「11 月」能认（不带日号的整月）", _r == (date(2026, 11, 1), 30), _r)

_r = A.parse_date_range("上个月有课吗", TODAY, allow_past=True)
check("「上个月」= 9-01 起 30 天", _r == (date(2026, 9, 1), 30), _r)

check("「11月5号」仍是单天（整月规则不抢日号规则）",
      A.parse_date_range("11月5号有课吗", TODAY, allow_past=True)
      == (date(2026, 11, 5), 1))
check("「12 个月」不会被当成 12 月",
      A.parse_date_range("12个月后有什么事", TODAY, allow_past=True) is None)
check("排计划口径下过去的月份翻到明年（不能排到去年）",
      A.parse_date_range("3月有什么安排", TODAY) == (date(2027, 3, 1), 31),
      A.parse_date_range("3月有什么安排", TODAY))

# 带日号的日期也要按**学期**判，不能无脑翻年：
#    11-20 说「从11月10日开始排三天」，若把日期翻到明年，
#    提示词会写成「请为 2027-11-10 到 2027-11-12 排计划」，
#    模型照排一份一年后的计划。
#    课表只覆盖本学期，所以判据是「哪个候选落在学期内」，而不是"一定在未来"。
_D20 = date(2026, 11, 20)
check("「11月10日」不翻年（11-20 说，指本学期刚过去的那天）",
      A.parse_date_range("11月10日有什么课", _D20, allow_past=True)
      == (date(2026, 11, 10), 1),
      A.parse_date_range("11月10日有什么课", _D20, allow_past=True))
check("「1月5日」仍翻到明年（那个日子才在学期内）",
      A.parse_date_range("1月5日有什么课", _D20, allow_past=True)
      == (date(2027, 1, 5), 1),
      A.parse_date_range("1月5日有什么课", _D20, allow_past=True))
check("学期外又都过去时照旧翻年（排计划不能排到去年）",
      A.parse_date_range("3月5日有什么安排", _D20) == (date(2027, 3, 5), 1),
      A.parse_date_range("3月5日有什么安排", _D20))
# 起点 + 时长要合起来用：「从11月10日开始复习三天」
#    只认起点时返回 (11-10, 1)，AI 和兜底都只排一天。
check("点名起点 + 点名时长 = 起点起 3 天",
      A.parse_date_range("从11月10日开始复习三天", _D20) == (date(2026, 11, 10), 3),
      A.parse_date_range("从11月10日开始复习三天", _D20))
check("「20 号开始坚持两周」= 20 号起 14 天",
      A.parse_date_range("从20号开始坚持两周", _D20) == (date(2026, 11, 20), 14),
      A.parse_date_range("从20号开始坚持两周", _D20))
# 整段都过去时：时长保留、起点换成今天（3 - 10 会被夹成 1 天）。
check("整段过去的窗口保留时长（3 天，不是夹成 1 天）",
      A._clamp_window(date(2026, 11, 10), 3, _D20, True) == (_D20, 3),
      str(A._clamp_window(date(2026, 11, 10), 3, _D20, True)))
check("  「这周」仍按剩余天数缩短（周一 + 7 天 → 周五起 3 天）",
      A._clamp_window(date(2026, 11, 16), 7, _D20, True) == (_D20, 3),
      str(A._clamp_window(date(2026, 11, 16), 7, _D20, True)))
# 起点落在过去 → 夹回今天，不要把计划排进已经过去的日子（AI 那条路只删"今天"已过的段）。
check("起点是过去的日子时夹回今天（不能排一份已经过去的计划）",
      P._plan_start_of("11月10日开始排三天", _D20) == _D20,
      str(P._plan_start_of("11月10日开始排三天", _D20)))
check("起点在未来时不动它（「11月25日开始」还是 11-25）",
      P._plan_start_of("11月25日开始复习三天", _D20) == date(2026, 11, 25),
      str(P._plan_start_of("11月25日开始复习三天", _D20)))
check("「明天要交作业」仍从今天排（截止日不是起点）",
      P._plan_start_of("明天要交作业，还没写", _D20) == _D20,
      str(P._plan_start_of("明天要交作业，还没写", _D20)))

# 实测（周日晚间）：「帮我排这周的计划」→ 起点夹在今天
#   今天只剩 20 分钟排不出空档，7 天变 1 天，正文只有「今天没有可排的空档」。
#   晚上（今天排不出 45 分钟）且不是截止型 → 起点顺延明天；「这周」的天数按新起点算 7 天。
_EVE = 21 * 60 + 40
check("晚上 21:40 排「这周」→ 起点顺延到明天（今天已排不出 45 分钟）",
      P._plan_start_of("帮我排这周的计划", _D20, _EVE) == date(2026, 11, 21),
      str(P._plan_start_of("帮我排这周的计划", _D20, _EVE)))
check("  白天说「这周」仍从今天起（不无脑顺延）",
      P._plan_start_of("帮我排这周的计划", _D20, 10 * 60) == _D20,
      str(P._plan_start_of("帮我排这周的计划", _D20, 10 * 60)))
check("  截止型晚上也不顺延（今晚能写一行也是进度）",
      P._plan_start_of("明天要交作业，还没写", _D20, _EVE) == _D20,
      str(P._plan_start_of("明天要交作业，还没写", _D20, _EVE)))
check("起点顺延后，「这周」不能只剩 1 天（要按新起点起算 7 天）",
      P._plan_days_of("帮我排这周的计划", 7, _D20, _EVE) == 7,
      str(P._plan_days_of("帮我排这周的计划", 7, _D20, _EVE)))
check("  白天「这周」仍按本周剩余天数（周五 = 3 天）",
      P._plan_days_of("帮我排这周的计划", 7, _D20, 10 * 60) == 3,
      str(P._plan_days_of("帮我排这周的计划", 7, _D20, 10 * 60)))

# 学期外：`_course_on_date` 现在**不再**把每周重复的课搬到学期外，
# 问课表的 `_local_ask_span` 也会先说「不在学期内」——两层都不要让"开学前也有课"成立。
_span = P._local_ask_span(COURSES, "8月有课吗", date(2026, 8, 1), 31, TODAY)
show(_span[0])
check("学期外问课：明说不在学期内，不是算出一堆课",
      "不在学期内" in _span[0], _span[0])

print()
print("=" * 62)
print("⑧ 大范围问课：报节奏，不逐日铺开")
print("=" * 62)

_span = P._local_ask_span(COURSES, "下个月有课吗", date(2026, 11, 1), 30, TODAY)
show(_span[0])
check("大范围给总数", "一共" in _span[0], _span[0])
check("大范围给每周节奏", "每周的节奏" in _span[0], _span[0])
check("大范围**不**逐条列（没有一行一条的日期清单）",
      "\n·" not in _span[0], _span[0])
check("大范围点名了课（用户要知道是哪几门）",
      "高等数学" in _span[0] and "计算机组成原理" in _span[0], _span[0])

_span = P._local_ask_span(COURSES, "下个月高数有课吗", date(2026, 11, 1), 30, TODAY)
show(_span[0])
check("点名了课就只报那一门", "高等数学" in _span[0] and "数据结构" not in _span[0], _span[0])

print()
print("=" * 62)
print("⑨ 周次：答案是一个减法，不该去校历里检索")
print("=" * 62)

# 问题：「开学第几周了」落到**文档路**，模型从校历片段里抄了「第19周」
# （那是期末周），答成"目前是第19周"。真实是第 7 周。
check("「开学第几周了」认成时钟题", P.quick_kind("开学第几周了") == "clock")
check("「这周是第几周」同样", P.quick_kind("这周是第几周") == "clock")
check("「第几周上」不被抢（那问的是某门课上到第几周）",
      P.quick_kind("高数第几周上") == "course")
_wk = A._week_number(TODAY)
check("2026-10-23 是第 7 周（不是抄来的 19）", _wk == 7, _wk)
_ans = A.quick_answer("clock", {}, "开学第几周了")
# 期望值按**今天**算：写死「第 7 周」时，过了那一周就红，
#    而红的原因跟被测代码无关 —— 日期题本来就不该有写死的答案。
_want = f"第 {A._week_number(date.today())} 周"
check("周次回答里带了真实周次", _want in _ans, _ans)

print()
print("=" * 62)
print("⑩ 课程清单：课表在手上，别指用户去三个地方查")
print("=" * 62)

# 问题：「我这学期有哪几门课」落到文档路，答的是
# 「学生本学期课程信息无法直接从提供的文档中获取。建议您：1. 登录一站式服务平台…
#   2. 下载专区下载《课程表》…3. 前往行政楼 209 办公室咨询」。
# 课表就是用户自己导进来的 5 门，却被指去跑三个地方。
check("「这学期有哪几门课」认成课程清单", P.quick_kind("我这学期有哪几门课") == "courselist")
check("「我一共几门课」同样", P.quick_kind("我一共几门课") == "courselist")
check("「课表里有哪些课」同样", P.quick_kind("课表里有哪些课") == "courselist")
check("「明天有几门课」**不**进清单（那句问的是那一天）",
      P.quick_kind("明天有几门课") is None)
check("「这周有几节课」也不进（问的是周次节奏，不是课程名）",
      P.quick_kind("这周有几节课") is None)
_list = A.quick_answer("courselist", {"courses": COURSES}, "我这学期有哪几门课")
show(_list)
check("清单里 5 门课都在", all(c["name"] in _list for c in COURSES), _list)
check("清单里有时间地点", "启智楼 A301" in _list, _list)

print()
print("=" * 62)
print("⑪ 课程简称：课表写「计算机组成原理」，人打「计组」")
print("=" * 62)

# 问题：「计组老师是谁」答「你这学期的课表里没有『计组老师是谁』这门课」。
# 本地问课那条路按**子序列**比（认得简称），单工具直答那条路只做**子串**，
# 同一句话两条路两种答案 —— 比两边都答错更让人不敢相信它。
check("「计组」认得出计算机组成原理",
      P._course_in("计组老师是谁", COURSES) == "计算机组成原理",
      P._course_in("计组老师是谁", COURSES))
check("「高数」认得出高等数学", P._course_in("高数在哪上", COURSES) == "高等数学")
check("「计网」认得出计算机网络", P._course_in("计网几点上", COURSES) == "计算机网络")
_one = A.quick_answer("course", {"courses": COURSES}, "计组老师是谁")
show(_one)
check("简称也能答出周几和时间", "周四" in _one or "周四" in _one or "08:10" in _one, _one)
check("简称也能答出地点", "致远楼 C201" in _one, _one)
check("课程地点不再被「问路」抢走（不再判成 place）",
      P.quick_kind("高等数学在哪个教室") == "course")
check("课程题优先于文档路（答案在课表里，不在手册里）",
      P.route_of("高等数学在哪个教室", COURSES, TODAY) == "quick",
      P.route_of("高等数学在哪个教室", COURSES, TODAY))

# 现象：只答「周几 + 第一节时间 + 地点」有两处漏信息 ——
#   ① 连堂课只说了半节（08:10-08:55，实际到 09:45）；
#   ② 没说周次，第 12 周问「1-8 周的课在哪上」会让人白跑。
_LIAN2 = [
    {"name": "数据结构", "date": "2026-10-21", "start": "08:10",
     "end": "08:55", "location": "致远楼 C302", "weeks": "1-8周"},
    {"name": "数据结构", "date": "2026-10-21", "start": "09:00",
     "end": "09:45", "location": "致远楼 C302", "weeks": "1-8周"},
]
_li = A.quick_answer("course", {"courses": _LIAN2}, "数据结构在哪上课")
show(_li)
check("连堂课的时间合成一整段（08:10-09:45）", "08:10-09:45" in _li, _li)
check("单课信息带上周次（1-8周）", "1-8周" in _li, _li)
# 上午/下午分开上的同一门课不能合掉
_SPLIT = [
    {"name": "高等数学", "date": "2026-10-19", "start": "08:10",
     "end": "08:55", "location": "启智楼 A301", "weeks": "1-16周"},
    {"name": "高等数学", "date": "2026-10-19", "start": "14:00",
     "end": "14:45", "location": "启智楼 A301", "weeks": "1-16周"},
]
_sp = A.quick_answer("course", {"courses": _SPLIT}, "高等数学几点上课")
check("相隔一整个中午的同名课不合并（仍是 08:10-08:55）",
      "08:10-08:55" in _sp, _sp)

print()
print("=" * 62)
print("⑫ 两件事长得很像：查成绩 ≠ 查卷")
print("=" * 62)

# 问题：「成绩怎么查」答成「教务处网站→下载专区→下载《学生试卷查询申请表》…
# 一式两份，办公地点：行政楼 209」。学生只是想看自己考了多少分。
# 语料 29 篇里**没有一篇**讲成绩查询，所以正确答案是"手册没写"。
_hits = [{"source": "9.学生查卷申请办理流程.md", "section": "流程",
          "text": "如对课程成绩有疑义，可下载《学生试卷查询申请表》，提交一式两份。"}]
check("「成绩怎么查」被判成易混对",
      A._confusable_mismatch("成绩怎么查", _hits) is not None)
check("「成绩在哪查」同样", A._confusable_mismatch("成绩在哪查", _hits) is not None)
check("「成绩有疑义怎么办」**不**拦（那正是查卷流程该答的）",
      A._confusable_mismatch("成绩有疑义怎么办", _hits) is None)
check("「缓考怎么申请」不拦", A._confusable_mismatch("缓考怎么申请", _hits) is None)
check("「成绩单怎么打印」不拦（问的是打印，不是查询）",
      A._confusable_mismatch("成绩单怎么打印", _hits) is None)
_cf = A._confusable_mismatch("成绩怎么查", _hits)
_ctxt = A._confusable_answer(_cf, _hits)
show(_ctxt)
check("拒答里点明了「讲的是另一件事」", "另一件事" in _ctxt, _ctxt)
check("拒答里给了可行的替代（教务系统）", "教务系统" in _ctxt, _ctxt)

# 逐条判：同一批命中里另一篇写着「成绩单」，不该把查卷那篇的拦截关掉。
#   （线上就是「成绩怎么查」→ 查卷 + 四六级，四六级篇的"成绩单"把守卫点亮了。）
_hits_mixed = _hits + [{"source": "全国大学英语四六级考试报名.md", "section": "成绩与成绩单",
                        "text": "成绩发布 10 个工作日后可下载电子成绩报告单。"}]
check("别的篇提到「成绩单」不算豁免（逐条判，不拼整段）",
      A._confusable_mismatch("成绩怎么查", _hits_mixed) is not None)

# --- 校园卡 / 学生证：两张证，两个窗口 -----------------------------------
# 问题：「校园卡丢了怎么补」命中《学生证补办流程》，答出一整套学生证的补办步骤
#   （扫码、一寸照、10 元工本费）。动作词「补办」在学生证篇里出现，
#   把 `_entity_mismatch` 那条「动作全命中就放行」的例外点亮了。
_hits2 = [{"source": "学生证补办流程.md", "section": "办理步骤",
           "text": "学生证丢了到一站式服务中心补办，交一寸照，缴 10 元工本费。"}]
check("「校园卡丢了怎么补」被判成易混对（不是学生证那套流程）",
      A._confusable_mismatch("校园卡丢了怎么补", _hits2) is not None)
_check2 = A._confusable_answer(A._confusable_mismatch("校园卡丢了怎么补", _hits2), _hits2)
show(_check2)
check("校园卡拒答里点名「学生证」是另一件事", "学生证" in _check2, _check2)
check("校园卡拒答给的是后勤/一卡通窗口，不是教务处",
      "后勤" in _check2 or "一站式" in _check2, _check2)

# --- 差学分 / 旁听免听：不是同一件事 -------------------------------------
_hits3 = [{"source": "10.旁听与免听手续办理流程.md", "section": "免听条件",
           "text": "上一学期加权平均 80 分以上可申请免听，一学期不超过二门。"}]
check("「毕业学分不够怎么办」被判成易混对（不是去蹭课）",
      A._confusable_mismatch("毕业学分不够怎么办", _hits3) is not None)
_check3 = A._confusable_answer(A._confusable_mismatch("毕业学分不够怎么办", _hits3), _hits3)
check("差学分拒答指向教务/学院教务，不是「申请旁听」",
      "教务处" in _check3 or "学院教务" in _check3, _check3)
check("「免听怎么申请」不被误拦（那正是免听篇该答的）",
      A._confusable_mismatch("免听怎么申请", _hits3) is None)

print()
print("=" * 62)
print("⑬ 待办：问哪天就答哪天")
print("=" * 62)

# 问题：「我明天有什么待办」调了 `list_todos`，那条工具只认"未完成"、
# 不认日期，于是 5 条全列出来（今天到期的、10-25 的、10-28 的、没写日期的），
# 全塞进"明天"。用户问的是明天，得到的是总清单。
check("「我明天有什么待办」认成待办题", P.quick_kind("我明天有什么待办") == "todo")
check("「我记了哪些事」同样（胶囊里就是这句）", P.quick_kind("我记了哪些事") == "todo")
check("「明天要做什么」**不**抢（既可能是看待办也可能是排计划）",
      P.quick_kind("明天要做什么") is None)
check("「安排一下明天的学习」也不抢", P.quick_kind("安排一下明天的学习") is None)

print()
print("=" * 62)
print("⑭ 情绪：先接住人，别接住任务")
print("=" * 62)

# 反例：「我最近有点焦虑」若落到 plan，模型会调课表 + 空档，答成：
# 「今天是周五，用户的时间表显示今天没有课程安排…用户可以自由安排
#  这段时间，比如进行复习、完成作业…祝用户今天过得愉快！」
# 一个说"我焦虑"的人，收到的是"用户今天没课，可以自习"和一句祝福。
_m = P.mood_reply("我最近有点焦虑")
check("「我最近有点焦虑」有固定回应（不落模型）", bool(_m))
check("回应里指向情绪页", bool(_m) and "情绪陪伴" in _m, _m)
check("回应里提到可以找老师（不是硬扛）",
      bool(_m) and ("辅导员" in _m or "心理" in _m), _m)
check("「压力好大」同样", bool(P.mood_reply("压力好大")))
check("「我emo了」同样", bool(P.mood_reply("我emo了")))
check("「考砸了怎么办」不拦（他要的是方法，不是安慰）",
      P.mood_reply("考砸了怎么办") is None)
check("「焦虑怎么调整」不拦", P.mood_reply("焦虑怎么调整") is None)

print()
print("=" * 62)
print("⑮ 地点抽取：剥掉「在哪」后面那个动词")
print("=" * 62)

# 问题：「快递在哪取」切掉"在哪"剩「快递取」，拿这个去查楼名表，
# 答「校园教学楼表里没有『快递取』」。那个"取"是谓语，不是地名的一部分。
check("「快递在哪取」-> 快递", P._place_text("快递在哪取") == "快递",
      P._place_text("快递在哪取"))
check("「食堂在哪吃」-> 食堂", P._place_text("食堂在哪吃") == "食堂")
check("真楼名不受影响（都以「楼」结尾，不会被剥）",
      P._place_text("博文楼在哪") == "博文楼")
check("「知行楼B栋在哪儿」仍完整", P._place_text("知行楼B栋在哪儿") == "知行楼B栋")

print()
print("=" * 62)
print("⑯ 接口契约：planner 读的每个 c.xxx 都必须在 PlanCourse 里声明")
print("=" * 62)

# 这个问题出现过两次，两次都是 500，而且**只有前端带课表时才炸**——
#     后端单测和 curl 都不带 courses，本地怎么测都是好的。
#       · 漏 `weeks` → `_course_on_date` 读不到周次；
#       · 漏 `teacher` → 系统在 generate_plan 里加了 `c.teacher`
#         线上只要前端带上课程列表就 AttributeError → 500。
#     Pydantic 不会因为**多**一个属性报错，只会因为**少**了属性在用户读它时炸
#     所以只能静态对齐：planner 里出现的 `c.xxx` ⊆ PlanCourse 的字段。
_schemas = open(os.path.join(ROOT, "backend", "models", "schemas.py"),
                encoding="utf-8").read()
_m_pc = re.search(r"class PlanCourse\(BaseModel\):(.*?)\nclass ", _schemas, re.S)
_declared = set(re.findall(r"(?m)^\s{4}(\w+):", _m_pc.group(1) if _m_pc else ""))
check("PlanCourse 定义找得到", bool(_declared), sorted(_declared))

# 只取 `if req.courses:` 那一段（就是"前端带课表"那条分支）
_m_branch = re.search(r"if req\.courses:\s*\n(.*?)\n\s*else:", _code, re.S)
_used = set(re.findall(r'"[a-z_]+":\s*c\.(\w+)', _m_branch.group(1) if _m_branch else ""))
check("前端课表分支找得到", bool(_used), sorted(_used))
_missing = sorted(_used - _declared)
check("planner 读的字段都已声明（漏一个就是 500）",
      not _missing, "缺: " + "、".join(_missing))
check("teacher 在 PlanCourse 里（今天就是因为漏它炸的）", "teacher" in _declared)
check("weeks 也在（2026-10-20 那次）", "weeks" in _declared)

print()
print("=" * 62)
print("⑰ 端点：问「放到几号」答「开始放」= 答非所问")
print("=" * 62)

# 问题：「寒假放到几号」→「开始放寒假」，
# 「暑假放到几号」→「学期结束，开始放暑假」。
# 问的是**结束**，答的是**开始**，而且有日期有出处，用户很可能就信了 ——
# 拿着"1 月 21 日"去买票，买的是开学前一天。
#
# 只写进 DOCS_PROMPT（⑦）**不生效**：提示词能约束格式，
# 管不住"问的是哪个端点"这种理解。所以跟动作缺失一样搬进代码。
_CAL = [{"source": "阳光学院2026-2027学年校历.md", "section": "全文",
         "text": open(os.path.join(ROOT, "backend", "data", "campus_docs",
                                   "阳光学院2026-2027学年校历.md"),
                      encoding="utf-8").read()}]
_he = A._holiday_end_missing("寒假放到几号", _CAL)
check("「寒假放到几号」被判成结束端点缺失", _he is not None, _he)
if _he:
    _ans = A._holiday_end_answer(_he)
    show(_ans)
    check("答里点明「没写放到哪天」", "没写放到哪天" in _ans, _ans)
    check("答里给了下学期开学日（可推的那一半）",
          "2 月 22 日" in _ans and "2 月 21 日" in _ans, _ans)
    check("答里说明了是「推」的、以通知为准",
          "推" in _ans and "通知为准" in _ans, _ans)
_he2 = A._holiday_end_missing("暑假放到几号", _CAL)
check("「暑假放到几号」也判出来", _he2 is not None, _he2)
if _he2:
    _ans2 = A._holiday_end_answer(_he2)
    check("暑假找不到开学日时，明说没有依据（不编日子）",
          "没有依据" in _ans2 and "不替你猜" in _ans2, _ans2)
check("「寒假什么时候开始」**不**拦（问的就是开始，答得了）",
      A._holiday_end_missing("寒假什么时候开始", _CAL) is None)
check("「春节放几天」不拦（只处理寒暑假）",
      A._holiday_end_missing("春节放几天", _CAL) is None)

print()
print("=" * 62)
print("⑱ 节日名要能命中校历（学生不说「校历」两个字）")
print("=" * 62)

# 问题：「国庆放几天」向量 0 命中、文件名兜底也没命中（「国庆」不在文件名里），
# 答「学校公开的手册里没有写这一条」—— 而校历里写着「国庆节 周四」。
from services.docs_fallback import local_doc_hits  # noqa: E402

for _q in ("国庆放几天", "中秋放几天", "元旦放假吗"):
    _h = local_doc_hits(_q)
    check(f"「{_q}」兜底命中校历",
          bool(_h) and "校历" in (_h[0].get("source") or ""), _h[:1])

print()
print("=" * 62)
print("⑲ 有数据就说有：食堂 / 生活设施")
print("=" * 62)

# 问题一：「食堂有什么好吃的」走文档路，答「学校公开的手册里没有写这一条」——
#   学校手册当然不写哪个食堂好吃，那是**本系统自己的数据**（5 家餐厅 + 食堂页）。
check("「食堂有什么好吃的」认成食堂题", P.quick_kind("食堂有什么好吃的") == "canteen")
check("「哪个食堂好吃」同样", P.quick_kind("哪个食堂好吃") == "canteen")
check("「食堂几点开门」也进食堂（手册没写，但系统有清单）",
      P.quick_kind("食堂几点开门") == "canteen")
check("「食堂在哪」仍走 place（要给地图，不是给档口清单）",
      P.quick_kind("食堂在哪") == "place")
# 「怎么走」问的是路线（要起点、要米数），不是"在哪"。位置题答的是归属，
#   而问路的人已经知道它在哪、只想知道怎么过去。
check("「食堂怎么走」走路线题", P.quick_kind("食堂怎么走") == "route")

# 问题二：「图书馆在哪」「从宿舍到图书馆怎么走」→
#   「校园教学楼表里没有『图书馆』…它可能是宿舍、食堂这类生活设施」——
#   等于告诉一个问路的人"这个东西可能不存在"，而图书馆就在校园地图第一个点位。
_ph = A.quick_answer("place", {"input": "图书馆", "building": None}, "图书馆在哪")
show(_ph)
check("生活设施不再答「教学楼表里没有」", "教学楼表里没有" not in _ph, _ph)
check("生活设施指向校园地图的独立点位", "校园地图" in _ph and "点位" in _ph, _ph)
# 「老图书馆」不算反例 —— 它确实是图书馆（子串命中是合理的）。
# 拿一个真的对不上任何东西的楼名，验证原兜底还在。
check("真不认识的楼仍保留原兜底（不能一律说「地图上有」）",
      "教学楼表里没有" in A.quick_answer("place", {"input": "文科楼", "building": None},
                                  "文科楼在哪"))

print()
print("=" * 62)
print("⑳ 天气：穿衣与升降趋势")
print("=" * 62)

# 问题一：「今天要穿外套吗」没进天气路，落 plan 由模型自由作答，
#   它答「阴 26℃，建议您今天穿外套」—— 26℃ 让人穿外套，这个建议本身就不对。
check("「今天要穿外套吗」进天气路", P.quick_kind("今天要穿外套吗") == "weather")
check("「明天穿什么衣服」同样", P.quick_kind("明天穿什么衣服") == "weather")
check("「面试穿什么」不进（那是穿搭问题，不是天气）",
      P.quick_kind("面试穿什么") is None)

# 问题二：「明天会降温吗」答的是「要带伞：白天小雨…23~30℃」——
#   问趋势，给的是"要不要带伞"和两个数字，用户得自己判断。
#   预报里没有今天最高温，所以只能拿**后一天**做参照。
_dn = [{"date": "2026-10-24", "daytemp": "30"}, {"date": "2026-10-25", "daytemp": "25"}]
_up = [{"date": "2026-10-24", "daytemp": "25"}, {"date": "2026-10-25", "daytemp": "30"}]
_flat = [{"date": "2026-10-24", "daytemp": "28"}, {"date": "2026-10-25", "daytemp": "29"}]
_h = A._wx_trend_hint(_dn, date(2026, 10, 24), 1, "明天会降温吗")
check("问降温、确实降 -> 说会降温", "会降温" in _h and "不会" not in _h, _h)
_h = A._wx_trend_hint(_up, date(2026, 10, 24), 1, "明天会降温吗")
check("问降温、实际升 -> 说不会降温（不能只甩一句「是在升温」）",
      "不会降温" in _h, _h)
_h = A._wx_trend_hint(_dn, date(2026, 10, 24), 1, "明天会升温吗")
check("问升温、实际降 -> 说不会升温", "不会升温" in _h, _h)
_h = A._wx_trend_hint(_flat, date(2026, 10, 24), 1, "明天降温吗")
check("持平就说基本持平", "基本持平" in _h, _h)
check("没问趋势就不加这句（问带伞的不需要）",
      A._wx_trend_hint(_dn, date(2026, 10, 24), 1, "明天带伞吗") == "")

print()
print("=" * 62)
print("㉑ 缺失流程的文案：别复述「丢了」")
print("=" * 62)

# 问题：「校园卡丢了怎么补」→「没有写这一件事（「丢了」）」——
#   用户在问"怎么补"，回答复述了"丢了"。
_miss_ans = A._docs_no_procedure_answer(["丢了"], [])
show(_miss_ans)
check("现象词「丢了」在展示时换成「补办」", "「补办」" in _miss_ans, _miss_ans)
check("不再出现「「丢了」」", "「丢了」" not in _miss_ans, _miss_ans)

print()
print("=" * 62)
print("㉒ 问的维度文档里没有：放几天")
print("=" * 62)

# 问题：「国庆放几天」→「国庆节放假时间为，共1天」。
# 校历原文只有「国庆节 周四」，**没有任何天数**。
# "共1天"是模型自己补的 —— 补得很像真的（有日期、有出处、有单位），
# 而国庆实际放几天要看国务院安排和学校调休通知，跟"节日是哪一天"是两回事。
#
# 这和「寒假放到几号」同族：问的是**端点/跨度**，文档只给了**一个日期**。
_sp = A._holiday_span_missing("国庆放几天", _CAL)
check("「国庆放几天」被判成天数缺失", _sp is not None, _sp)
if _sp:
    _sa = A._holiday_span_answer(_sp)
    show(_sa)
    check("答里点明「没写放几天」", "没写放几天" in _sa, _sa)
    check("答里带上了节日是哪一天", "2026-10-01" in _sa, _sa)
    check("不编天数（没有「共1天」这种）",
          "1天" not in _sa.replace("放几天", ""), _sa)
check("「中秋放几天」也判出来", A._holiday_span_missing("中秋放几天", _CAL) is not None)
check("「元旦是几号」**不**拦（问的是哪一天，文档有）",
      A._holiday_span_missing("元旦是几号", _CAL) is None)
check("片段真写了天数就不拦（不能把能答的也拦掉）",
      A._holiday_span_missing("国庆放几天", [{"text": "国庆节放假 7 天，10 月 1 日至 7 日调休。"}])
      is None)

print()
print("=" * 62)
print("㉓ 星期几要算，不能让模型心算")
print("=" * 62)

# 问题：「我下周有空吗」落 plan，模型调了工具后自己算星期 ——
# 它把「」写成**周六**（那天是周一），一连七天全错位一天：
#   10-26 周六 / 10-27 周日 / 10-28 周一 … / 11-01 周五。
# 用户照这个安排，会在周一以为自己没课。一天之差是最难自查的错 ——
# 用户得翻日历才发现。
check("「我下周有空吗」走本地（不进模型）",
      P.route_of("我下周有空吗", COURSES, TODAY) == "local_ask",
      P.route_of("我下周有空吗", COURSES, TODAY))
check("「这周有空吗」同样", P.route_of("这周有空吗", COURSES, TODAY) == "local_ask")
_txt, _ = P._local_ask(COURSES, "我下周有空吗", TODAY, force=True)
show(_txt)
check("10-26 标成周一（模型标的是周六）", "10-26（周一）" in _txt, _txt)
check("10-31 标成周六", "10-31（周六）" in _txt, _txt)
check("11-01 标成周日", "11-01（周日）" in _txt, _txt)

# 周五问「这周有空吗」时，逐天表从周一起列 —— 前四天已经过去了。
#   表照给（它证明星期几算对了），但末尾要有一句今天起的结论。
_txt2, _ = P._local_ask(COURSES, "我这周有空吗", TODAY, force=True)
_tail2 = _txt2.split("今天起还剩")[-1] if "今天起还剩" in _txt2 else ""
check("周五问「这周有空吗」→ 末尾补「今天起还剩…」",
      bool(_tail2), _txt2[-80:].replace("\n", " | "))
check("  结论里点出周六、周日", "周六" in _tail2 and "周日" in _tail2, _tail2)
check("「下周」不补这句（没有已过去的日子）",
      "今天起还剩" not in P._local_ask(COURSES, "我下周有空吗", TODAY, force=True)[0])

print()
print("=" * 62)
print("㉔ 教练提示词：别把提纲抄给用户")
print("=" * 62)

# 问题：「总是拖延怎么办」输出「① 拖延的原因可能在于…② 具体做法：…」——
# ①②③④ 是写在提示词里的提纲，模型原样抄给了学生。
# 去掉符号是第一道保险，这条守卫防的是"以后有人改回带序号的写法"。
# 先把「」里的示例剔掉 —— 禁止句本身要引用 ①②③ 才说得清"别输出这个"。
# 守卫要盯的是**提纲行首**的序号，不是这句话里提到的符号。
_nosym = re.sub(r"「[^」]*」", "", A.COACH_PROMPT)
check("教练提示词里没有可被照抄的 ①②③ 序号",
      not re.search(r"[①②③④⑤]", _nosym),
      [x for x in re.findall(r".{0,12}[①②③④⑤].{0,12}", _nosym)])
check("教练提示词里有一条禁止输出提纲序号",
      "提纲序号" in A.COACH_PROMPT, A.COACH_PROMPT[-160:])
check("教练提示词要求全中文（不夹英文单词）",
      "不要夹英文单词" in A.COACH_PROMPT)
check("教练提示词不许凭空假设专业",
      "不要凭空假设" in A.COACH_PROMPT)

print()
print("=" * 62)
print("㉕ 时段限定：「下午有课吗」不能把上午的课列出来")
print("=" * 62)

# 「周三下午有课吗」答出「09:00 数据结构、14:00 计算机网络」——
# 用户问下午，第一条是上午的课，读起来就是"下午 9 点有课"。
# 日期对、课名对、时间也对，只有那个"下午"被无声丢掉了。
_t = P._tod_of("周三下午有课吗")
check("「下午」解析成 12:00-18:00", _t is not None and _t[1] == 12 * 60, _t)
check("「早八」解析成 08:30 之前", P._tod_of("明天有早八吗")[2] == 8 * 60 + 30,
      P._tod_of("明天有早八吗"))
check("没写时段就不筛", P._tod_of("周三有课吗") is None)

r = P._local_ask_first(COURSES, "周三下午有课吗", TODAY)
show(r[0])
check("下午只列 14:00 的课，不列 09:00",
      "计算机网络" in r[0] and "数据结构" not in r[0], r[0])
r = P._local_ask_first(COURSES, "周三上午有课吗", TODAY)
check("上午只列 09:00 的课", "数据结构" in r[0] and "计算机网络" not in r[0], r[0])
r = P._local_ask_first(COURSES, "周三晚上有课吗", TODAY)
check("晚上没课要说「晚上没有课」（不能只说「没有课」）",
      "晚上没有课" in r[0], r[0])

print()
print("=" * 62)
print("㉖ 课表统计：数字必须自己数，不能交给模型")
print("=" * 62)

#
#   「哪天课最多」→「周一至周五每天都是 5 门课，每天的课表安排都是一样的」
#   「我有几天早八」→「本周共有 5 天早八」（实际 2 天，还跨了两周）
_STAT = P._timetable_stat
r = _STAT("哪天课最多", COURSES, TODAY)
show(r[0])
check("哪天课最多 = 周一/周三（不是「每天都一样」）",
      "周一" in r[0] and "周三" in r[0] and "每天" not in r[0], r[0])
check("报的是真实节数 2 节，不是 5 门", "2 节" in r[0], r[0])
check("没课的那几天要点出来", "周六" in r[0] and "周日" in r[0], r[0])

r = _STAT("哪天课最少", COURSES, TODAY)
check("问最少要答最少（不能答成最多）",
      "最少" in r[0] and "课最多" not in r[0], r[0])

r = _STAT("我有几天早八", COURSES, TODAY)
show(r[0])
check("早八 2 天（周一、周四），不是 5 天", "2 天" in r[0], r[0])
check("早八只算 08:30 前的课", "09:00" not in r[0], r[0])

r = _STAT("一周上几天课", COURSES, TODAY)
check("一周上 3 天课", "3 天" in r[0], r[0])

r = _STAT("最早的一节课几点", COURSES, TODAY)
check("问最早只答最早（别把最晚也塞进来）",
      "最早" in r[0] and "最晚" not in r[0], r[0])

r = _STAT("我明天要不要早起", COURSES, TODAY)
show(r[0])
check("明天周六没课 -> 不用早起", "不用早起" in r[0], r[0])
r = _STAT("我后天要不要早起", COURSES, TODAY)
check("后天周日也没课", "不用早起" in r[0], r[0])

check("普通问课不进统计这条路（别把「明天有课吗」抢走）",
      _STAT("明天有课吗", COURSES, TODAY) is None)

print()
print("=" * 62)
print("㉗ 「到哪拿 / 去哪取」和「在哪取」必须同一条路")
print("=" * 62)

# 「快递在哪取」能答（走地图点位），换一个字说「快递到哪拿」
# 就落到文档路，答「手册里没有写快递取件的具体位置」。
for g in ("快递到哪拿", "快递去哪取", "到哪领快递"):
    check("「%s」判成问路" % g, P.quick_kind(g) == "place", P.quick_kind(g))
    check("  抽出的地名是「快递」（不带动词/方向词）",
          P._place_text(g) == "快递", P._place_text(g))
for g in ("成绩到哪查", "报到去哪办", "成绩单到哪打印", "选课到哪选", "到哪个网站查成绩"):
    check("「%s」仍是文档题（不当地点）" % g, P.quick_kind(g) is None, P.quick_kind(g))
check("真楼名不受影响", P._place_text("博文楼在哪") == "博文楼")

print()
print("=" * 62)
print("㉘ 「这周天气」不是「这周日」")
print("=" * 62)

# 「这周天气怎么样」只答了周日一天：③ 的单天规则把「周天」读成星期日。
# 「下周天气」更离谱 —— 直接跳到下周日（11-01），把整周吞掉。
check("「这周天气」= 今天起 3 天（周五/六/日，不是只答周日）",
      A._parse_relative_dates("这周天气怎么样", TODAY) == (TODAY, 3),
      A._parse_relative_dates("这周天气怎么样", TODAY))
check("「下周天气」= 下周一 7 天",
      A._parse_relative_dates("下周天气怎么样", TODAY) == (MON + timedelta(days=7), 7),
      A._parse_relative_dates("下周天气怎么样", TODAY))
check("「周天有课吗」仍然认成周日（没被顺手改坏）",
      A._parse_relative_dates("周天有课吗", TODAY) == (MON + timedelta(days=6), 1),
      A._parse_relative_dates("周天有课吗", TODAY))
check("「周六天气」仍然是周六一天",
      A._parse_relative_dates("周六天气怎么样", TODAY) == (TODAY + timedelta(days=1), 1),
      A._parse_relative_dates("周六天气怎么样", TODAY))

print()
print("=" * 62)
print("㉙ 天气不能装作有逐小时预报")
print("=" * 62)

# 「明天几点下雨」答「明天不用带伞：多云」—— 问几点、答不下。
check("问「几点下雨」要先说清只到天级",
      "天级" in A._wx_hour_note("明天几点下雨"), A._wx_hour_note("明天几点下雨"))
check("问「什么时候下雨」同样", "天级" in A._wx_hour_note("明天什么时候下雨"))
check("问「雨几点停」同样", "天级" in A._wx_hour_note("雨几点停"))
check("没问时刻就不加这句（别每句天气都顶一段）",
      A._wx_hour_note("明天要带伞吗") == "")
check("问降温也不加", A._wx_hour_note("明天会降温吗") == "")

print()
print("=" * 62)
print("㉚ 「请病假」不能答成休学 / 离校流程")
print("=" * 62)

# 「怎么请病假」：字面里没有连续的「请假」二字（请-病-假），
# 动作词一个都没抽出来 -> 缺失检查形同虚设 -> 命中《休学手续办理流程》
# -> 模型答「附上家长意见…凭**离校通知**办理好离校手续后离校」。
# 学生照着办就是去办休学。判据写成固定词，就一定有下一个说法绕过去。
_XUEXIU = [{"text": "如因病申请休学，需要提供二级甲等以上医院的医疗诊断证明。"
                    "携带材料至二级学院领导审批。学生凭离校通知办理好离校手续后离校。"}]
for q in ("怎么请病假", "病假要什么材料", "事假怎么请", "请一天假怎么弄"):
    check("「%s」抽出请假类动作" % q, bool(A._DOC_ACTION.findall(q)),
          A._DOC_ACTION.findall(q))
    check("「%s」在休学片段里判为缺失（=> 不调模型，直接说没写）" % q,
          bool(A._missing_actions(q, _XUEXIU)), A._missing_actions(q, _XUEXIU))
check("问「休学怎么办」不误拦（手册里真有这篇）",
      A._missing_actions("休学怎么办", _XUEXIU) == [],
      A._missing_actions("休学怎么办", _XUEXIU))

# 篇名算「提到了」，但只对**事项名**（退学/缓考…）成立：
#   《3.退学手续办理流程》正文写的是「附家长意见」，通篇没有「退学」三个字，
#   只看正文会把「退学要家长同意吗」判成"手册没写退学"。
_DOC_TUIXUE = [{"source": "3.退学手续办理流程", "section": "",
                "text": "以报告形式附家长意见，经二级学院领导审批。"}]
check("「退学要家长同意吗」不误拦（篇名就是退学）",
      A._missing_actions("退学要家长同意吗", _DOC_TUIXUE) == [],
      A._missing_actions("退学要家长同意吗", _DOC_TUIXUE))
#   但「补办」这种真动作不能靠篇名放行：《学生证补办流程》篇名里有「补办」，
#   若因此给「校园卡怎么补办」放行，模型就会拿学生证流程答校园卡。
_DOC_STUDENT_CARD = [{"source": "学生证补办流程", "section": "",
                      "text": "到一站式服务中心交一寸照片，缴 10 元工本费。"}]
check("「校园卡怎么补办」仍要拦（篇名有「补办」也不能放行）",
      A._missing_actions("校园卡怎么补办", _DOC_STUDENT_CARD) == ["补办"],
      A._missing_actions("校园卡怎么补办", _DOC_STUDENT_CARD))
#   《快递收寄指南》写的是「包裹显示签收但找不到」，没有「丢」字。
_DOC_KUAIDI = [{"source": "快递收寄指南", "section": "服务与投诉",
                "text": "包裹显示签收但找不到，先查取件码是否进了别的驿站。"}]
check("「快递丢了找谁」不误拦（文档写的是找不到）",
      A._missing_actions("快递丢了找谁", _DOC_KUAIDI) == [],
      A._missing_actions("快递丢了找谁", _DOC_KUAIDI))
check("展示时把「请病假」说成「请假」",
      A._PHENOMENON.get("请病假") == "请假", A._PHENOMENON.get("请病假"))

# 真正的根因是**同一族词写在两张表里**：
#   `_DOCS_OBJECT` 决定进不进文档路，`_DOC_ACTION` 决定拦不拦。
#   「请假」写进了两张表，而「请病假」字面上没有连续的"请假"二字 —— 两张表同时漏，
#   于是「怎么请病假」走了 Agent 路，把《休学手续办理流程》念了一遍。
#   所以这里守的不是某一个词，而是**两表对同一族说法必须同时命中**。
for q in ("怎么请病假", "病假要什么材料", "事假怎么请", "请一天假怎么弄",
          "婚假怎么请", "产假多久"):
    check("「%s」两张表都命中（对象表决定进文档路，动作表决定拦不拦）" % q,
          bool(A._DOCS_OBJECT.search(q)) and bool(A._DOC_ACTION.search(q)),
          (bool(A._DOCS_OBJECT.search(q)), bool(A._DOC_ACTION.search(q))))
    check("  「%s」判成文档题" % q, A._is_docs_question(q) is True,
          A._is_docs_question(q))

print()
print("=" * 62)
print("⑥b 课表为空：先问科目，不补全（与竞赛包同一口径）")
print("=" * 62)
# 课表为空时最危险的不是"排不出来"，而是**排得太具体**：
#   Agent 会自己补出「复习高等数学，完成第 5 章习题」，课名和章节都没有来源。
for q, want in (
    ("帮我排个计划", False),
    ("帮我排 7 天的学习计划", False),
    ("帮我做个学习计划", False),          # 「学习」不是科目（`学` 后面排除「习」）
    ("帮我排这周复习高数和英语", True),
    ("运筹学怎么复习", True),             # 「XX 学」形态靠 _SUBJECT_SHAPE 兜住
    # 「专业课」故意**不算**点名：它是类目不是科目，放行后模型仍会补出
    # 「复习高等数学第 5 章」—— 那正是这道闸要挡的东西。优先反问一句。
    ("复习专业课准备期末", False),
    ("考研数学怎么安排", True),
    # 具体学习对象也算「知道要学什么」：实测里
    #   「每天背50个单词，坚持两周」被这句闸门拦掉，回了「你在上什么课」——
    #   可背单词根本不需要课表。只放具体名词，不放"学习/复习/计划"。
    ("每天背50个单词，坚持两周", True),
    ("这周把论文写完", True),
    ("刷题准备四级", True),
    ("帮我排一份复习计划", False),      # 「复习」本身不是对象
):
    check("「%s」%s科目" % (q, "点名了" if want else "没点名"),
          P._names_subject(q) is want, P._names_subject(q))

check("「先按通用节奏排」是出口（说了就不拦）",
      bool(P._GENERIC_OK.search("先按通用节奏排")), P._GENERIC_OK.search("先按通用节奏排"))
check("反问卷里给了两条路（导课表 / 要通用节奏）",
      "导入课表" in P._NO_SUBJECT_ANSWER and "通用节奏" in P._NO_SUBJECT_ANSWER)

# 位置也要对：这一道必须排在 `run_study_agent` **之前** ——
# 排在后面就等于"先让模型排完再问科目"，用户已经看到那份编的计划了。
_src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "backend", "routers", "planner.py"), encoding="utf-8").read()
_i_guard = _src.find("_NO_SUBJECT_ANSWER,\n            trace=")
_i_agent = _src.find("plan, trace = await run_study_agent(")
check("空课表反问在调 Agent 之前（否则编好的计划已经生成了）",
      0 < _i_guard < _i_agent, f"guard={_i_guard} agent={_i_agent}")

# 落到 plan **不等于**要排计划。
#   实测：「收了哪些文档」「你都知都哪些学校规定」被回成
#   「你的时间表里没有课……要不要先按通用节奏排」。原因是这两句含「哪些」，
#   被 `_ASK_PAT` 判成"意思很清楚"，于是不进 unclear、一路落到 plan，
#   再撞上下面那道空课表闸。问的是"你肚子里有什么"，答的是"你课表空着"。
for q in ("收了哪些文档", "你都知都哪些学校规定", "考研难吗", "辅导员是谁",
          "支持语音吗", "学校大吗", "校门口有地铁吗", "你能联网吗"):
    check("「%s」不是在要计划（不能被课表空着接走）" % q,
          P._wants_plan(q) is False, f"_wants_plan={P._wants_plan(q)}")
for q in ("帮我排个计划", "这周末复习高数", "每天背50个单词，坚持两周",
          "帮我调整作息，早睡早起", "先按通用节奏排"):
    check("「%s」确实在要计划" % q, P._wants_plan(q) is True,
          f"_wants_plan={P._wants_plan(q)}")
check("多轮里的短反应仍交给模型（「这个不行」）",
      P._wants_plan("这个不行", ["这周末复习高数"]) is True)
check("有历史也不把问句当短反应（「收了哪些文档」）",
      P._wants_plan("收了哪些文档", ["这周末复习高数"]) is False)

# 位置：这一道必须在空课表反问**之前**，否则问句还是会被那句接走。
_i_notcov = _src.find("R.NOT_COVERED")
check("「答不上来」在空课表反问之前", 0 < _i_notcov < _i_guard,
      f"not_covered={_i_notcov} guard={_i_guard}")

# ---------------------------------------------------------------------------
print("\n" + "-" * 62)
print("· 没收录的点位：不能让用户去地图里搜一个搜不到的东西")
print("-" * 62)
# 例：问「开水房在哪」，答「打开校园地图搜『开水房』，能直接定位」——
# 而 campus.js 的 44 个点位里没有开水房。指一个不存在的位置，比说"不知道"更糟。
for nm in ("开水房", "快递", "打印店", "健身房"):
    ans = P.quick_answer("place", {"building": "", "input": nm, "region": ""}, nm + "在哪")
    check(f"「{nm}」如实说地图没收录", "没有收录" in ans and "能直接定位" not in ans,
          show(ans))
# 「医务室」不是"没有"，它**就是**校医院 —— 地图上叫「校医院」。
_m = P.quick_answer("place", {"building": "", "input": "医务室", "region": ""}, "医务室在哪")
check("「医务室」按校医院答（指到地图点位，不说没收录）",
      "校医院" in _m and "能定位" in _m and "没有收录" not in _m, show(_m))
# 「游泳池」在地图上叫「游泳馆」，不能照原词让用户去搜一个搜不到的名字。
_p = P.quick_answer("place", {"building": "", "input": "游泳池", "region": "",
                              "venue": True}, "游泳池在哪")
check("「游泳池」按地图上的「游泳馆」答",
      "游泳馆" in _p and "能直接定位" in _p, show(_p))
for nm in ("图书馆", "食堂", "游泳馆", "操场"):
    ans = P.quick_answer("place", {"building": "", "input": nm, "region": ""}, nm + "在哪")
    check(f"「{nm}」仍然按地图点位答", "地图" in ans and "没有收录" not in ans, show(ans))

# ---------------------------------------------------------------------------
print("\n" + "-" * 62)
print("· 身体不适 / 场馆：能答就给答案，不许回「没看懂」")
print("-" * 62)
# 「我发烧了」若落到 unclear，会回一句「这句我没看懂」；校医院的 24 小时
#   值班号就在手册里，地图上也有点位 —— 这类句子必须是 quick。
for q in ("我发烧了", "不舒服", "感冒了", "头疼", "受伤了去哪", "吃东西过敏了",
          "生病了怎么办"):
    _k = P.quick_kind(q)
    check(f"「{q}」判成 clinic", _k == "clinic", str(_k))
    check(f"「{q}」走 quick（不是 unclear / plan）",
          P.route_of(q, COURSES, TODAY, False) == "quick",
          P.route_of(q, COURSES, TODAY, False))
_cl = P.quick_answer("clinic", {}, "我发烧了")
check("clinic 文案：校医院 + 24 小时值班号 + 急症 120",
      "校医院" in _cl and "24 小时" in _cl and "120" in _cl, show(_cl))
check("clinic 文案：指明地图上的点位怎么找", "校园地图" in _cl and "搜「校医院」" in _cl,
      show(_cl))

# 反向：拿身体词打比方、或情绪上的难受，不许判 clinic
for q in ("这道题让我头疼", "心里难过", "高数让我很焦虑", "最近压力大睡不着"):
    check(f"「{q}」不判 clinic（是学习/情绪，不是生病）", P.quick_kind(q) != "clinic",
          str(P.quick_kind(q)))

# 场馆：有 / 想去 / 开不开 —— 都指到地图，开放时间手册没写就说没写
for q in ("学校有游泳馆吗", "我想游泳", "能游泳吗", "游泳馆几点开门"):
    _k = P.quick_kind(q)
    check(f"「{q}」判成 venue", _k == "venue", str(_k))
    check(f"「{q}」走 quick", P.route_of(q, COURSES, TODAY, False) == "quick",
          P.route_of(q, COURSES, TODAY, False))
_vn = P.quick_answer("venue", {}, "学校有游泳馆吗")
check("venue 文案：说清有、在哪、怎么用", "游泳馆" in _vn and "校园地图" in _vn, show(_vn))
check("venue 文案：开放时间手册没写就明说（不编时间）",
      "没写" in _vn and not re.search(r"\d{1,2}[:：]\d{2}\s*[-~到]", _vn), show(_vn))
# 位置题和课名题不许被场馆抢走
check("「游泳馆在哪」仍是 place（地图点位直接指路）",
      P.quick_kind("游泳馆在哪") == "place", str(P.quick_kind("游泳馆在哪")))
check("「游泳课在哪上」仍是 course（问的是那门课）",
      P.quick_kind("游泳课在哪上") == "course", str(P.quick_kind("游泳课在哪上")))
check("「哪个游泳馆最近」仍走 nearest（比较题不被 venue 抢）",
      P.quick_kind("哪个游泳馆离图书馆最近") == "nearest",
      str(P.quick_kind("哪个游泳馆离图书馆最近")))

# 判据：这两张词表不能互相盖住，也不能把地图上真有的东西说成没有
check("没有点位表里不出现「图书馆/食堂」（否则真有的点被说成没有）",
      not A._NO_POI.search("图书馆") and not A._NO_POI.search("食堂"))
check("有保底：真·生活设施仍被认成点位",
      bool(A._LIFE_POI.search("图书馆")) and bool(A._LIFE_POI.search("东区餐厅")))

# ---------------------------------------------------------------------------
print("\n" + "-" * 62)
print("· 「到哪天」是日期，不是地点")
print("-" * 62)
# 例：「第20周上到哪天」被位置判据抓走，答「教学楼表里没有『第20周上天』」。
for q in ("第20周上到哪天", "寒假放到哪天", "军训到哪一天"):
    check(f"「{q}」不判成位置题", P.quick_kind(q) != "place", P.quick_kind(q))
for q in ("打印店在哪", "快递在哪取", "食堂在哪"):
    check(f"「{q}」仍然是位置题", P.quick_kind(q) == "place", P.quick_kind(q))

print()
print("=" * 62)
print("㊱ 动作的同义写法：语料换个词，不能判成「没写」")
print("=" * 62)
# 三句都验证被误拦过：答案就在语料里，只是文档写的是另一个词。
_HIT_CHAJUAN = [{"source": "9.学生查卷申请办理流程",
                 "text": "如对课程成绩有疑议，可于下个学期开学后第四周前提交"
                         "学生试卷查询申请表一式两份，交行政楼 209。"}]
_HIT_PRINT = [{"source": "5.出国留学用在读及成绩均分证明办理流程",
               "text": "成绩单由教务处开具，一般 3 个工作日，带上学生证。"}]
_HIT_LOSE = [{"source": "阳光学院图书馆管理办法",
              "text": "第十六条 借阅图书遗失赔偿规则：复本只有一本的，按原书价 10 倍赔偿。"}]
check("「查卷怎么申请」不再判成缺失（文档写的是「试卷查询」）",
      A._missing_actions("查卷怎么申请", _HIT_CHAJUAN) == [],
      A._missing_actions("查卷怎么申请", _HIT_CHAJUAN))
check("「成绩单怎么打印」不再判成缺失（文档写的是「开具」）",
      A._missing_actions("成绩单怎么打印", _HIT_PRINT) == [],
      A._missing_actions("成绩单怎么打印", _HIT_PRINT))
check("「图书馆书丢了怎么赔」不再判成缺失（文档写的是「遗失赔偿」）",
      A._missing_actions("图书馆书丢了怎么赔", _HIT_LOSE) == [],
      A._missing_actions("图书馆书丢了怎么赔", _HIT_LOSE))
# 反向：同义表是**逐条对应**的，不能变成"什么词都算出现过"
check("同义表没有把该拦的也放过去（「请假」在学分认定里仍是缺失）",
      A._missing_actions("怎么请假", [{"text": "学分认定、置换与奖励成绩。"}]) == ["请假"],
      A._missing_actions("怎么请假", [{"text": "学分认定、置换与奖励成绩。"}]))

print()
print("=" * 62)
print("㊲ 场地：地图上有这个点，手册里没有这套规定")
print("=" * 62)
_HIT_COUNSEL = [{"source": "心理咨询预约", "text": "在心理中心公众号预约。"}]
_HIT_LIBHOURS = [{"source": "图书馆开放时间", "text": "周一至周日 8:00-22:00。"}]
check("「体育馆怎么预约」判成无依据（不能因篇名含「预约」就放行）",
      A._venue_without_doc("体育馆怎么预约", _HIT_COUNSEL) == ["体育馆"],
      A._venue_without_doc("体育馆怎么预约", _HIT_COUNSEL))
check("「操场几点开门」判成无依据（不能答成图书馆开放时间）",
      A._venue_without_doc("操场几点开门", _HIT_LIBHOURS) == ["操场"],
      A._venue_without_doc("操场几点开门", _HIT_LIBHOURS))
check("问图书馆不误伤", A._venue_without_doc("图书馆几点开门", _HIT_LIBHOURS) == [])
check("句子里带「场馆」但同时点了图书馆 -> 不误伤（问的是研讨间）",
      A._venue_without_doc("图书馆的场馆怎么预约",
                           [{"source": "图书馆空间使用管理办法",
                             "text": "研讨间需在系统里预约。"}]) == [])
check("真加了场馆语料就放行（判据是篇名）",
      A._venue_without_doc("体育馆怎么预约",
                           [{"source": "体育馆使用管理办法", "text": "……"}]) == [])

# 「校园地图在哪」问的是本应用的一页：这句若判成 plan，会回一份学习计划
for q in ("校园地图在哪看", "地图怎么打开", "校园平面图在哪", "地图入口在哪"):
    check("「%s」判成本应用入口" % q, bool(P._MAP_ENTRY_Q.search(q)), q)
for q in ("地图上图书馆在哪", "图书馆在哪", "地图上最近的食堂"):
    check("「%s」仍是位置题，不被入口判据接走" % q,
          not P._MAP_ENTRY_Q.search(q), q)
check("入口答案指向首页那张卡（不写 nav.html 这种文件名）",
      "天气地图导航" in R.MAP_ENTRY and ".html" not in R.MAP_ENTRY)

# 「我手机丢了」→ 失物招领页（若落 unclear，会回「这句我没看懂」）
for q in ("我手机丢了", "我钱包不见了", "捡到一个钱包", "我钥匙找不到了"):
    check("「%s」接到失物招领" % q,
          bool(P._LOST_Q.search(q)) and not P._LOST_NOT.search(q), q)
for q in ("学生证丢了怎么补办", "校园卡丢了怎么补", "我找不到教室"):
    check("「%s」不接失物招领（补办走文档路 / 不是丢东西）" % q,
          P._LOST_NOT.search(q) or not P._LOST_Q.search(q), q)
check("失物答案说清了两种启事与审核",
      "寻物启事" in R.LOST_FOUND and "招领启事" in R.LOST_FOUND
      and "审核" in R.LOST_FOUND)

# 「有没有人捡到我的伞」→ 去公告板查（不是「失物招领页在哪」）。
#   这两句都含「捡到」，顺序写反就永远查不到库 —— 所以判据本身也要钉住。
for q in ("有没有人捡到我的伞", "有人捡到校园卡吗", "我的耳机有人拾获吗",
          "谁捡到我的钥匙了", "捡到我的手环了吗"):
    check("「%s」走公告板查询" % q, bool(P._LOST_ASK.search(q)), q)
for q in ("捡到东西要交到哪", "我手机丢了", "失物招领在哪",
          "校园卡丢了怎么补办", "我捡到一个钱包"):
    check("「%s」不查公告板（入口 / 流程 / 我是捡到的人）" % q,
          not P._LOST_ASK.search(q), q)

# 绩点 / 挂科 / 骨折：若不作专门处理都会是 unclear（回「这句我没看懂」）
check("「绩点怎么算」进文档路（手册没写，也要说得出没写）",
      A._is_docs_question("绩点怎么算"))
check("「挂科了怎么办」进文档路", A._is_docs_question("挂科了怎么办"))
check("「我挂了高数」进文档路（陈述句，没有疑问词）",
      A._is_docs_question("我挂了高数"))
check("「我腿断了」「骨折了怎么办」判成校医院",
      A.quick_kind("我腿断了") == "clinic"
      and A.quick_kind("骨折了怎么办") == "clinic")
check("「网断了」不算骨科（那是报修）",
      A.quick_kind("网断了怎么办") != "clinic")
check("「手机摔了」「杯子摔了」也不算骨科（那是维修 / 换新）",
      A.quick_kind("手机摔了") != "clinic"
      and A.quick_kind("杯子摔了") != "clinic")
check("「我摔了一跤」「腿断了」仍按校医院答",
      A.quick_kind("我摔了一跤") == "clinic"
      and A.quick_kind("腿断了") == "clinic")
check("「保研要什么条件」按无资料话题答（不能落进排计划）",
      bool(P._FACT_ASK.search("保研要什么条件"))
      and not P._FACT_ASK.search("军训期间怎么挤时间复习"))

print()
print("=" * 62)
print("㊴ 追问：同族流程、课表碎片、食堂区域、第 N 节")
print("=" * 62)
# 问「休学」，检索里夹着《复学手续办理流程》—— 模型会照着复学材料答。
_hit_family = [
    {"source": "2.休学手续办理流程", "text": "以报告形式附家长意见。"},
    {"source": "4.复学手续办理流程", "text": "复学申请书、无犯罪记录证明。"},
    {"source": "新教务系统-学籍异动", "text": "休学、复学、退学都在这里申请。"},
]
_kept = A._drop_sibling_processes("休学要什么材料 还要带什么", _hit_family)
check("问休学时把《复学手续办理流程》剔掉（别答成复学材料）",
      [h["source"] for h in _kept] == ["2.休学手续办理流程", "新教务系统-学籍异动"],
      [h["source"] for h in _kept])
check("问复学时留下复学那一篇",
      [h["source"] for h in A._drop_sibling_processes("复学要什么材料", _hit_family)]
      == ["4.复学手续办理流程", "新教务系统-学籍异动"])
check("同时点名两件（在比较）就一篇都不删",
      len(A._drop_sibling_processes("休学和复学有什么区别", _hit_family)) == 3)
check("「学籍异动」这种正文里都写到的篇不删（篇名没有族内词）",
      any("学籍异动" in h["source"] for h in _kept))

# 课表碎句：「明天有课吗」→「周四下午呢」
for q in ("周四下午呢", "那明天呢", "下午呢", "周四呢"):
    check("「%s」判成课表追问的碎片句" % q,
          bool(P._DAY_FRAG_Q.search(q)) and bool(P._DAY_WORDS.search(q)), q)
for q in ("这周复习数据结构，各 1 小时", "明天要带伞吗", "周四下午有课吗"):
    check("「%s」不是碎片句（别被拼成查课）" % q, not P._DAY_FRAG_Q.search(q), q)
check("上一轮「明天有课吗」算问课表",
      P._was_timetable_ask("明天有课吗", []))
check("上一轮「这周复习数据结构」不算问课表",
      not P._was_timetable_ask("这周复习数据结构", []))

# 食堂区域追问：「食堂有什么好吃的」→「北区呢」
check("「北区呢」判成食堂区域追问", bool(P._REGION_FRAG_Q.match("北区呢")))
check("上一轮是食堂问题", P._was_canteen_ask("食堂有什么好吃的"))
check("上一轮不是食堂问题", not P._was_canteen_ask("明天有课吗"))

# 第 N 节：「第二节在哪上」不是课名
check("「第二节在哪上」抽出节次", bool(P._CLASS_PERIOD_Q.search("第二节在哪上")))
check("「第三节在哪上」也是节次题", bool(P._CLASS_PERIOD_Q.search("第三节在哪上")))
_ask = A.quick_answer("course",
                      {"courses": [{"name": "高等数学", "date": "2026-11-16",
                                    "start": "10:05", "end": "10:50",
                                    "location": "博文楼-301"}]},
                      "在哪个教室")
check("没点课名时反问课名，而不是说「没有这门课」",
      "哪门课" in _ask, _ask)
check("反问里给了例子（高数/计组）", "高数" in _ask, _ask)

print()
print("=" * 62)
print("㊳ 整块话题没收录：不许拿最近的一篇凑")
print("=" * 62)
for q, topic in (("保研条件", "推免"), ("军训多久", "军训"),
                 ("体测什么时候", "体测"), ("毕业要多少学分", "毕业学分"),
                 ("学位证要求", "学位授予"), ("校园网多少钱一个月", "资费"),
                 ("学校有几个学院", "学院")):
    got = A._no_doc_topic(q)
    check("「%s」判成没收录（%s）" % (q, topic), bool(got) and topic in got[0],
          got)
# 反向：语料里真有的，一条都不能被这块拦掉
for q in ("奖学金怎么申请", "国家励志奖学金条件", "学分认定怎么弄",
          "校园网密码忘了", "学位证丢了怎么办", "毕业证明书怎么补",
          "图书馆书丢了怎么赔", "转专业怎么申请"):
    check("「%s」不误拦" % q, A._no_doc_topic(q) is None, A._no_doc_topic(q))
# 同一句话里带「军训」，但问的是**排计划** —— 话题拦截要放行给它排。
#   判据是 `intent_of`（和路由同一套），不是另写一条正则。
check("「军训期间怎么挤时间复习」是排计划，不是问军训安排",
      A.intent_of("军训期间怎么挤时间复习") == "plan",
      A.intent_of("军训期间怎么挤时间复习"))
check("「军训多久」仍判成问事实", A.intent_of("军训多久") != "plan",
      A.intent_of("军训多久"))

# ===========================================================================
print("\n--- ㊳ 「能不能带进某个场所」问的是规定，不是哪里有卖 ---")
# 现象：「图书馆能带奶茶进去吗」判成食堂题，答了一份
#   「做奶茶的档口：东区蜜雪冰城 / 古茗 / 冰雪时光 / 1點點」。
#   问的是图书馆让不让带，答的是哪里有卖 —— 答非所问，而且看起来很像答案。
#   对照：「图书馆允许喝饮料吗」「图书馆能带吃的吗」都答对了（那两个词不在品类表里），
#   可见是**品类词抢走了场所规定题**，不是文档路不行。
for _q in ("图书馆能带奶茶进去吗", "能带奶茶进图书馆吗", "自习室能带咖啡吗",
           "宿舍能做饭吗", "教室能吃东西吗", "食堂能带外食吗"):
    check("「" + _q + "」不进食堂快路（问的是规定）",
          A.quick_kind(_q) != "canteen", A.quick_kind(_q))
# 反过来：真在问哪里有卖的，仍要答档口 —— 别为了躲上面那条把正常问法也挡掉
for _q in ("奶茶多少钱", "哪里有奶茶", "东区有奶茶吗", "汉堡在哪", "奶茶店几点关门"):
    check("「" + _q + "」仍走食堂快路（真在问卖的地方）",
          A.quick_kind(_q) == "canteen", A.quick_kind(_q))

print()
print("=" * 62)
print("结论: %d 通过 / %d 失败" % (N - FAIL, FAIL))
print("=" * 62)
sys.exit(1 if FAIL else 0)
