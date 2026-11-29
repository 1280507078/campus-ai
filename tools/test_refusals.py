#!/usr/bin/env python3
"""学业规划「拒答文案」的守卫：一处集中、四个口径、逐条可核。

跑法：python tools/test_refusals.py

## 为什么值得单独测

拒答是用户**最容易记住**的那几句：
他问了一件事，我们答不上来 —— 这一句说得好不好，决定他下次还问不问。

这一类文案最容易犯三种错，而且都看不出来：

1. **语气散了**：同一个事实（手册没写），三处三种说法，像三个人在答。
2. **只拒不给路**：说了"不知道"就没了。用户被挡在门外，还得自己想下一步。
3. **开始编**：为了"显得有用"，补一句"一般来说需要……"。这句最危险 ——
   学生是真的会照着去办的。

所以这里不测"文案好不好看"（那没法测），只测**结构性的事实**：
有没有结论、有没有出路、有没有把三种"没有"分开、有没有偷偷编。

文案集中在 `backend/services/refusals.py`；这里同时钉住"别处不许另写一套"——
   改了那里的字，这里的断言会提醒你哪条口径也跟着变了。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"

# 本文件只 import 文案，不碰数据库；但 study_agent 在导入时会读 config，
# 所以把 DATABASE_URL 指到临时库，避免顺便建出 backend/campus_ai.db。
import tempfile
_TMP_DB = Path(tempfile.gettempdir()) / "campus_ai_refusal_test.db"
os.environ.setdefault("DATABASE_URL", "sqlite:///" + _TMP_DB.as_posix())
os.environ["QDRANT_URL"] = ""

sys.path.insert(0, str(BACKEND))

from services import refusals as R          # noqa: E402

_passed = 0
_failed = 0


def check(title: str, cond: bool, detail: str = "") -> None:
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  [PASS] {title}" + (f"  {detail}" if detail else ""))
    else:
        _failed += 1
        print(f"  [FAIL] {title}  {detail}")


# 所有"成段的话"。加新的一条就加进来 —— 少加一条，它就不受下面四条口径约束。
TEXTS = {
    "NO_TIMETABLE": R.NO_TIMETABLE,
    "NO_PLAN_TO_SLIM": R.NO_PLAN_TO_SLIM,
    "AI_DOWN": R.AI_DOWN,
    "DOCS_UNREACHABLE": R.DOCS_UNREACHABLE,
    "docs_no_write": R.docs_no_write(),
    "docs_no_procedure": R.docs_no_procedure(["请假"], [{"source": "2.休学手续办理流程.md"}]),
    "docs_wrong_entity": R.docs_wrong_entity(["图书馆"], [{"source": "1.食堂.md"}]),
    "confusable": R.confusable(["3.查卷申请"], "对成绩有疑义时怎么申请复核",
                               "成绩在教务系统（学生端 → 成绩查询）看。"),
    "holiday_span_only": R.holiday_span_only("「国庆 2026-10-01」"),
    "OUT_OF_SCOPE": R.OUT_OF_SCOPE,
    "personal_grade": R.personal_grade("成绩"),
    "focus_expired": R.focus_expired("23:10", "今晚 20:00-22:00"),
    "canteen_missing": R.canteen_missing(["营业时间", "价位"]),
    "HEALTH": R.HEALTH,
    "UNRECOGNIZED": R.UNRECOGNIZED,
    "NOT_COVERED": R.NOT_COVERED,
}

print("\n--- ① 十六条都在，且互不重复 ---")
check("拒答文案共 16 条（少一条就有一段路径在裸奔）", len(TEXTS) == 16, str(len(TEXTS)))
for k, v in TEXTS.items():
    check(f"{k} 非空", bool((v or "").strip()))
check("没有两条完全相同（复制粘贴会让两种场景说同一句话）",
      len({v.strip() for v in TEXTS.values()}) == len(TEXTS))

print("\n--- ② 口径一：先给结论，不铺垫、不道歉 ---")
# 「抱歉/很遗憾」不是礼貌问题：它把一句 20 字的实话拖成 80 字的情绪劳动，
# 而用户要的是"到底有没有"。这条口径在情绪陪伴里正好相反，别串。
_APOLOGY = ("抱歉", "对不起", "很遗憾", "不好意思", "烦请您", "敬请谅解")
for k, v in TEXTS.items():
    hit = [w for w in _APOLOGY if w in v]
    check(f"{k} 不道歉", not hit, "、".join(hit))

print("\n--- ③ 口径二：绝不编（不写「一般来说」「通常」） ---")
# 这几个词是"开始编"的信号：后面跟着的通常是模型自己补的流程或数字。
_HEDGE = ("一般来说", "通常来说", "一般情况下", "应该是", "大概是", "可能是", "据说")
for k, v in TEXTS.items():
    hit = [w for w in _HEDGE if w in v]
    check(f"{k} 不给自己留编的余地", not hit, "、".join(hit))

print("\n--- ④ 口径三：每条都要给出路 ---")
# 出路可以是一句"去哪儿问"，也可以是"换个说法我就能办"。
_NEXT = ("问", "看", "查", "说", "试", "去", "回一句", "告诉")
for k, v in TEXTS.items():
    check(f"{k} 有下一步", any(w in v for w in _NEXT))

print("\n--- ⑤ 口径四：三种「没有」必须分开说 ---")
# 学生分不清"手册没写""服务没连上""用户没说清楚"，但这三件事的下一步完全不同：
# 前者找人问、中者重试、后者补一句话。混成一句就是把人往错的方向推。
check("检索失败 ≠ 手册没写（第一句就否掉）",
      "不是「手册里没写」" in R.DOCS_UNREACHABLE)
check("AI 超时说明的是服务，不是学校规定",
      "服务" in R.AI_DOWN and "没写" not in R.AI_DOWN)
check("手册没写 → 指去教务处", "教务处" in R.docs_no_write())

print("\n--- ⑤b 部门指对门（不是一律教务处） ---")
# 电话逐条对过官网「联系我们」；后勤那条若写教务处号码，对方只能再转一次。
for q, want, phone in (
        ("宿舍空调坏了", "后勤", "0591-83969174"),
        ("怎么换宿舍", "后勤", "0591-83969174"),
        ("请假怎么请", "学生工作处", "0591-83969124"),
        ("三方协议怎么签", "就业指导处", "0591-83969197"),
        ("半夜发烧去哪", "校医院", "0591-87308971"),
        ("借的书丢了怎么赔", "图书馆", "0591-83969291"),
        ("休学要什么材料", "教务处", "0591-83969194")):
    who = R.who_to_ask(q)
    check(f"「{q}」→ {want}", want in who and phone in who, who)
check("一条都不沾的落到教务处（默认不瞎指）",
      R.who_to_ask("在读证明怎么开").startswith("辅导员或教务处"))
check("拒答正文用的也是这个指向（宿舍 → 后勤，不是教务处）",
      "后勤" in R.docs_no_write("宿舍空调坏了"),
      R.docs_no_write("宿舍空调坏了"))
check("课表空 → 两条具体出口（导课表 / 通用节奏）",
      "导入课表" in R.NO_TIMETABLE and "通用节奏" in R.NO_TIMETABLE)
check("没排过计划 → 告诉他怎么让我排",
      "排过计划" in R.NO_PLAN_TO_SLIM and "帮我排" in R.NO_PLAN_TO_SLIM)

print("\n--- ⑥ 文档类三条：说清「命中的是别的事」 ---")
_dp = R.docs_no_procedure(["请假"], [{"source": "2.休学手续办理流程.md"}])
check("动作缺失：点名问的那件事（请假）", "「请假」" in _dp, _dp[:60])
check("动作缺失：点出命中的那篇是别的事，并警告别照办",
      "休学手续办理流程" in _dp and "别照着办" in _dp)
check("动作缺失：文件名去掉了排序前缀与扩展名",
      "2." not in _dp and ".md" not in _dp)
_de = R.docs_wrong_entity(["图书馆"], [{"source": "1.食堂.md"}])
check("对象不符：点名问的对象（图书馆）", "「图书馆」" in _de)
check("对象不符：指出套用时间/地点比不给更糟", "套错了比不给更糟" in _de)
check("对象不符：给的是对口部门，而不是三个部门让人自己猜",
      "图书馆" in R.docs_wrong_entity(["图书馆"], [{"source": "1.食堂.md"}])
      and "后勤 / 教务处" not in R.docs_wrong_entity(["图书馆"], [{"source": "1.食堂.md"}]))
check("对象不符：问场馆指后勤（不是一律教务处）",
      "后勤" in R.docs_wrong_entity(["体育场馆"], [], "体育场馆怎么预约"),
      R.docs_wrong_entity(["体育场馆"], [], "体育场馆怎么预约"))
_cf = R.confusable(["3.查卷申请"], "对成绩有疑义时怎么申请复核", "成绩在教务系统看。")
check("易混：先划清「同名不同事」，再给真正要办的那件事",
      "另一件事" in _cf and "成绩在教务系统看" in _cf)
check("易混：收尾给的是「问辅导员」，不是「再查一次」",
      "辅导员" in _cf and "再查" not in _cf)

print("\n--- ⑦ 不做 / 查不到：态度直，但给出路 ---")
check("代写代考：明说「不做」，且不训人", "我不做" in R.OUT_OF_SCOPE)
check("代写代考：立刻给能帮的三件事（拆题 / 思路 / 看稿）",
      "拆成几步" in R.OUT_OF_SCOPE and "思路" in R.OUT_OF_SCOPE)
check("个人成绩：明说查不到的原因（没有教务系统权限）",
      "教务系统" in R.personal_grade("成绩") and "查不到" in R.personal_grade("成绩"))
check("个人成绩：同时告诉他哪里能看到，以及我能讲什么",
      "成绩查询" in R.personal_grade("成绩") and "绩点怎么算" in R.personal_grade("成绩"))

print("\n--- ⑦.5 食堂：没采集的就说没采集，医疗问题不接 ---")
_cm = R.canteen_missing(["营业时间", "价位"])
check("食堂未采集：点名是哪几项，而不是笼统说「没有」",
      "营业时间" in _cm and "价位" in _cm, _cm[:40])
check("食堂未采集：给出可核对的地方（门头标价 / 公示 / 食堂页）",
      "门头标价" in _cm and "食堂」页" in _cm)
check("食堂未采集：结尾给一个能答的问法", "东区餐厅有什么" in _cm)
check("食堂未采集：不出现编出来的数字（人均 / 元 / 点开门）",
      not any(w in _cm for w in ("人均", "元", "开门", "分钟")))
check("健康问题：不给医疗建议，先说自己不懂", "我不懂" in R.HEALTH)
check("健康问题：指向校医院，而不是自己支招",
      "校医院" in R.HEALTH and "听医生的" in R.HEALTH)
check("健康问题：不点名任何药品（点名就等于开药）",
      not any(d in R.HEALTH for d in ("布洛芬", "阿莫西林", "感冒灵", "蒙脱石", "奥美拉唑")))
check("健康问题：仍然把「食堂能帮什么」说清楚（不是一句甩开）",
      "清淡" in R.HEALTH)

print("\n--- ⑦.6 没看懂：不猜、给例子、别掉进计划 ---")
_u = R.UNRECOGNIZED
check("第一句就说没看懂，不猜", "没看懂" in _u and "不猜" in _u)
check("给出四类能接的事（各自带一句能照着说的例子）",
      all(w in _u for w in ("排计划", "问时间表", "查手册", "问方法")),
      _u[:60])
check("例子都带冒号引号（是能直接抄的问法，不是类目名）",
      _u.count("「") >= 6, str(_u.count("「")))
check("不说「我不明白你的意思」这类空话（要说是哪一步）",
      "不明白你的意思" not in _u)
check("不道歉、不甩锅（没有「抱歉」「对不起」）",
      "抱歉" not in _u and "对不起" not in _u)

print("\n--- ⑧ 联系方式只有一处（改号不会漏） ---")
check("教务处电话集中在 PHONE", R.PHONE == "0591-83969194", R.PHONE)
check("每个部门常量都带号码（不是空壳）",
      all("0591-" in t for t in (R.ACADEMIC, R.LOGISTICS, R.STUDENT_AFFAIRS,
                                 R.CAREER, R.CLINIC, R.LIBRARY)))
# 改之前 LOGISTICS 也写 PHONE（教务处号）—— 问宿舍的人打过去只会被转回来。
check("后勤用的是后勤基建处的号，不是教务处号",
      R.PHONE_LOGISTICS != R.PHONE and R.PHONE_LOGISTICS in R.LOGISTICS,
      R.LOGISTICS)
check("默认拒答带教务处号码", R.PHONE in R.docs_no_write())

print("\n--- ⑨ 别处不许另写一套（改文案只改 refusals.py） ---")
import routers.planner as P                  # noqa: E402
import services.study_agent as A             # noqa: E402
_src = (BACKEND / "services" / "study_agent.py").read_text(encoding="utf-8")
_psrc = (BACKEND / "routers" / "planner.py").read_text(encoding="utf-8")

check("planner 的「课表空」直接引用集中文案", P._NO_SUBJECT_ANSWER is R.NO_TIMETABLE)
check("planner 的「AI 没响应」直接引用集中文案", P._LOCAL_ASK_MISS == R.AI_DOWN)
check("study_agent 的动作缺失走集中文案",
      A._docs_no_procedure_answer(["请假"], []) == R.docs_no_procedure(["请假"], []))
check("study_agent 的对象不符走集中文案",
      A._docs_wrong_entity_answer(["图书馆"], []) == R.docs_wrong_entity(["图书馆"], []))
check("食堂未采集的整句不在 planner 里另写一份",
      "我这边没有采集，给不了准数" not in _psrc)
check("study_agent 的假期天数走集中文案",
      A._holiday_span_answer(("国庆", "2026-10-01"))
      == R.holiday_span_only("「国庆 2026-10-01」"))
check("study_agent 里不再自己拼「手册里没有写」的整句",
      "学校公开的手册里没有写这一条，我不替你编流程" not in _src)
check("planner 里不再自己拼「AI 没响应」的整句",
      "这段时间 AI 服务没有响应" not in _psrc)

print("\n" + "=" * 60)
print(f"  结论: {_passed} 通过 / {_failed} 失败")
print("=" * 60 + "\n")
sys.exit(1 if _failed else 0)
