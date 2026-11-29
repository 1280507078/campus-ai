# -*- coding: utf-8 -*-
"""拒答文案守卫：每一类「答不了」都要有结论、依据、出路。

覆盖四层：
  ① **分类**：评测集里的负样本必须被拦住；可答用例一条都不许误拦；
  ② **话题表**：每条 (正则, 话题, 出路) 结构完整，出路不是空话；
  ③ **通用文案**：没看懂 / AI 不可用 / 检索连不上 / 手册没写 / 动作缺失 /
     对象不对 / 易混 / 假期只有日期 / 个人成绩 / 食堂未采集 / 医疗 / 代写；
  ④ **口径**：不出现「一般来说 / 通常是 / 应该是」这类猜测词。

改文案时先跑这个脚本：它拦的是「漏了一条路」和「忘了写出路」，
不是措辞本身 —— 措辞可以改，三类信息不能少。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "backend"))

from services import refusals as R                       # noqa: E402
from services.study_agent import _NO_DOC_TOPICS, _no_doc_topic  # noqa: E402

passed = failed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        failed += 1
        print(f"  [FAIL] {name}" + (f"  {detail}" if detail else ""))


CASES = json.loads((ROOT / "backend" / "eval" / "docs_cases.json")
                   .read_text(encoding="utf-8"))["cases"]
NEG = [c["q"] for c in CASES if c["kind"] == "refuse"]
ANS = [c["q"] for c in CASES if c["kind"] == "answer"]

print("== 1. 评测集分类 ==")
_miss_neg = [q for q in NEG if not _no_doc_topic(q)]
check(f"负样本 {len(NEG)} 条全部被话题表或检索空拦截",
      not _miss_neg, "、".join(_miss_neg[:4]))
_bad_ans = [(q, _no_doc_topic(q)[0]) for q in ANS if _no_doc_topic(q)]
check(f"可答用例 {len(ANS)} 条零误拦", not _bad_ans, str(_bad_ans[:3]))

print("\n== 2. 话题表结构 ==")
check("话题表非空", len(_NO_DOC_TOPICS) >= 20, f"{len(_NO_DOC_TOPICS)} 条")
_bad_pat, _short, _dup = [], [], []
_topics = []
for i, (pat, topic, way) in enumerate(_NO_DOC_TOPICS):
    try:
        re.compile(pat)
    except re.error as e:
        _bad_pat.append(f"#{i} {e}")
    if len(way or "") < 12:
        _short.append(topic)
    if topic in _topics:
        _dup.append(topic)
    _topics.append(topic)
check("每条正则都能编译", not _bad_pat, "；".join(_bad_pat[:3]))
check("每条出路至少 12 字（不是「问教务处」四个字了事）", not _short,
      "、".join(_short[:4]))
check("话题名不重复", not _dup, "、".join(_dup[:4]))
check("话题名不是正则本身", all(not re.search(r"[|()\[\]?*+]", t)
                                  for t in _topics))

print("\n== 3. 通用文案 ==")
check("没看懂：给出能接的四类 + 半句怎么补",
      "没看懂" in R.UNRECOGNIZED and "事项名" in R.UNRECOGNIZED
      and "换个说法" in R.UNRECOGNIZED)
# 「看懂了但没资料」和「没看懂」是两件事。合成一句的代价：
#   用户问「考研难吗」，收到「这句我没看懂要做什么」—— 明显看懂了。
check("答不上来：明说不是没看懂，也不替学校编",
      "不是没看懂" in R.NOT_COVERED and "编" in R.NOT_COVERED)
check("答不上来：给两条自查覆盖范围的路（能力清单 / 语料清单）",
      "你都能干什么" in R.NOT_COVERED and "手册里都有什么" in R.NOT_COVERED)
check("答不上来：指路 + 允许换个说法",
      "辅导员" in R.NOT_COVERED and "换个说法" in R.NOT_COVERED)
check("答不上来：不再重复一份能力清单（两份清单一定会漂）",
      R.NOT_COVERED.count("「") <= 2, str(R.NOT_COVERED.count("「")))
check("AI 不可用：与「手册没写」分开 + 可以再问",
      "不是「学校没这条规定」" in R.AI_DOWN and "再问一次" in R.AI_DOWN)
check("检索连不上：与「手册没写」分开 + 重试 + 电话",
      "不是「手册里没写」" in R.DOCS_UNREACHABLE
      and "再问一次" in R.DOCS_UNREACHABLE and R.PHONE in R.DOCS_UNREACHABLE)

_no_write = R.docs_no_write("课本在哪买")
check("手册没这条：说清覆盖范围 + 换个说法再查 + 问谁",
      "没有写这一条" in _no_write and "覆盖" in _no_write
      and "事项名" in _no_write and "问" in _no_write)
_no_topic = R.docs_no_topic("健身房", "问后勤基建处（%s）" % R.PHONE_LOGISTICS)
check("整块没收录：点名话题 + 给出路",
      "没有收录「健身房」" in _no_topic and "后勤" in _no_topic)
_no_proc = R.docs_no_procedure(["请假"], [{"source": "2.休学手续办理流程"}], "怎么请假")
check("动作没写：点名动作 + 说清命中的是另一件事 + 问谁",
      "请假" in _no_proc and "另一件事" in _no_proc and "问" in _no_proc)
_wrong = R.docs_wrong_entity(["体育馆"], [{"source": "图书馆读者须知"}], "体育馆怎么预约")
check("对象不对：点名对象 + 说清命中讲的是别处 + 问谁",
      "体育馆" in _wrong and "别的地方" in _wrong and "问" in _wrong)
_conf = R.confusable(["9.学生查卷申请办理流程"], "查卷", "对分数有疑义才走查卷")
check("易混：说清是另一套流程 + 辅导员兜底",
      "另一件事" in _conf and "辅导员" in _conf)
check("假期只有日期：明说没写天数 + 问教务处",
      "没写放几天" in R.holiday_span_only("国庆") and "问" in R.holiday_span_only("国庆"))
check("个人成绩：查不到 + 去哪里看 + 能讲什么",
      "查不到" in R.personal_grade() and "教务系统" in R.personal_grade())
check("食堂未采集：明说没采集 + 去哪儿看实价",
      "没有采集" in R.canteen_missing(["营业时间"]) and "公示" in R.canteen_missing(["营业时间"]))
check("医疗：不给出主意 + 校医院 / 120",
      "校医院" in R.HEALTH and "120" in R.HEALTH)
check("代写代考：明确不做 + 给可替代的帮助",
      "不做" in R.OUT_OF_SCOPE and "拆成几步" in R.OUT_OF_SCOPE)
check("空课表：两条路（导课表 / 通用节奏）",
      "导入课表" in R.NO_TIMETABLE and "通用节奏" in R.NO_TIMETABLE)
check("没有上一份计划：说清 + 怎么开始",
      "还没给你排过计划" in R.NO_PLAN_TO_SLIM and "帮我排" in R.NO_PLAN_TO_SLIM)

print("\n== 4. 口径 ==")
_texts = [R.UNRECOGNIZED, R.NOT_COVERED, R.AI_DOWN, R.DOCS_UNREACHABLE, R.NO_TIMETABLE,
          R.NO_PLAN_TO_SLIM, R.OUT_OF_SCOPE, R.HEALTH, _no_write, _no_topic,
          _no_proc, _wrong, _conf]
_hedge = [w for w in ("一般来说", "通常情况下", "应该是", "大概是", "可能是")
          if any(w in t for t in _texts)]
check("拒答文案里没有猜测词", not _hedge, "、".join(_hedge))
check("每条话题出路都写了「问 / 打 / 查 / 看」中的至少一个",
      all(any(k in w for k in ("问", "打", "查", "看", "去")) for _, _, w in _NO_DOC_TOPICS))

print("\n== 5. 与语料一致 ==")
check("校历不再把「期末考试什么时候」写成常问（语料里没有考试周）",
      "期末考试什么时候" not in
      (ROOT / "backend" / "data" / "campus_docs" /
       "阳光学院2026-2027学年校历.md").read_text(encoding="utf-8"))

print("\n" + "=" * 56)
print(f"  结论: {passed} 通过 / {failed} 失败")
print("=" * 56)
raise SystemExit(1 if failed else 0)
