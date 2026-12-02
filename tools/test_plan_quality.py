#!/usr/bin/env python3
"""学业规划的出口守卫：计划不能排在上课时间、计划能直接变成待办。

跑法：python tools/test_plan_quality.py

# # 这个文件在钉什么（全部来自实际运行输出）

1. **计划排进课堂**：输入「帮我排这周的复习计划」，返回
       `（周一）：09:00-11:00 复习高等数学`
   而高数 10:05-10:50 就在上课。模型看得到课表、也拿到了空档，
   仍然按整点对齐跨进教室 —— 所以出口必须有一道算术：
   能剪就剪、剪不动挪到最近空档、挪不动才删。
2. **「记成待办」是死胡同**：这句话含「待办」，被 quick 分支接走，
   回了「你还没有记待办」，而上一屏正摆着一份七天计划。
   现在直接从上一份计划里抽任务写库，不调模型。
3. **限制要跨轮记住**：上一轮说「每天最多一小时」，这一轮只说「周三别排」，
   上限不能丢 —— 否则会排出 08:55-22:00 这种 13 小时的块。

全程用 %TEMP% 下的临时库，不碰 backend/campus_ai.db。
向量库必须断掉：`.env` 里的 QDRANT_URL 指向真实云实例。
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"

_TMP_DB = Path(tempfile.gettempdir()) / f"campus_planq_test_{os.getpid()}.db"
if _TMP_DB.exists():
    _TMP_DB.unlink()
os.environ["DATABASE_URL"] = "sqlite:///" + _TMP_DB.as_posix()
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""

sys.path.insert(0, str(BACKEND))

passed = 0
failed: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    global passed
    if cond:
        passed += 1
        print(f"  [PASS] {name}" + (f"  {extra}" if extra else ""))
    else:
        failed.append(name)
        print(f"  [FAIL] {name}" + (f"  {extra}" if extra else ""))


def main() -> int:
    from services.study_agent import (fix_class_conflicts, parse_plan_tasks,
                                      quick_kind, _SLOT_ANY, COACH_PROMPT, _drop_dangling_step,
                                      _strip_disclaimer, _finish_plan, _pace_note,
                                      _strip_vague_parens, _tidy_line_tails)
    from services.study_agent import _minutes

    MON, WED, THU, FRI = "2026-11-16", "2026-11-18", "2026-11-19", "2026-11-20"
    COURSES = [
        {"name": "高等数学", "date": MON, "start": "10:05", "end": "10:50", "weeks": ""},
        {"name": "计算机网络", "date": WED, "start": "10:05", "end": "10:50", "weeks": ""},
        {"name": "操作系统", "date": THU, "start": "14:00", "end": "14:45", "weeks": ""},
        {"name": "体育（羽毛球）", "date": FRI, "start": "08:10", "end": "08:55", "weeks": ""},
    ]

    def slots(text: str) -> list:
        return [(int(m.group(1)) * 60 + int(m.group(2)),
                 int(m.group(3)) * 60 + int(m.group(4)))
                for m in _SLOT_ANY.finditer(text)]

    def no_overlap(text: str, day: str) -> bool:
        """这一天里每一段都不和当天的课重叠。"""
        busy = [(_minutes(c["start"]), _minutes(c["end"]))
                for c in COURSES if c["date"] == day]
        for s, e in slots(text):
            for bs, be in busy:
                if s < be and bs < e:
                    return False
        return True

    # ------------------------------------------------------------
    print("\n① 计划不能排在上课时间")
    # ------------------------------------------------------------
    # 跨进课堂：剪到上课前
    p1 = f"{MON}（周一）：\n- 09:00-11:00 复习高等数学\n"
    r1 = fix_class_conflicts(p1, COURSES)
    check("跨进课堂的时段被剪到上课前", any(s == 9 * 60 and e == 10 * 60 + 5 for s, e in slots(r1)),
          r1.replace("\n", " / "))
    check("剪完不与高数冲突", no_overlap(r1, MON))

    # 整段落在课里：挪到最近空档
    p2 = f"{WED}（周三）：\n- 10:05-10:45 复习计算机网络\n"
    r2 = fix_class_conflicts(p2, COURSES)
    check("整段在课里时挪到最近空档", any(s == 10 * 60 + 50 and e == 11 * 60 + 30 for s, e in slots(r2)),
          r2.replace("\n", " / "))
    check("挪完不与计网冲突", no_overlap(r2, WED))

    # 与课部分重叠、后半天还空着：剪到课后
    p3 = f"{THU}（周四）：\n- 14:00-16:00 复习操作系统\n"
    r3 = fix_class_conflicts(p3, COURSES)
    check("被课劈开时取较长的那一半", any(s == 14 * 60 + 45 and e == 16 * 60 for s, e in slots(r3)),
          r3.replace("\n", " / "))
    check("剪完不与操作系统课冲突", no_overlap(r3, THU))

    # 课程提醒不是冲突段：计划里写「14:00-14:45 操作系统（上课）」要原样留着
    p3b = f"{THU}（周四）：\n- 14:00-14:45 操作系统（上课）\n"
    check("课程提醒不被当成冲突段删掉", fix_class_conflicts(p3b, COURSES) == p3b,
          fix_class_conflicts(p3b, COURSES).replace("\n", " / "))

    # 本来就不冲突：一个字都不动
    p4 = f"{FRI}（周五）：\n- 09:00-11:00 复习人工智能导论\n"
    check("不冲突的计划原样返回", fix_class_conflicts(p4, COURSES) == p4)

    # 不是复习对象
    p5 = f"{FRI}（周五）：\n- 09:00-11:00 复习体育（羽毛球）\n"
    r5 = fix_class_conflicts(p5, COURSES)
    check("「复习体育」被删掉（体育不是复习对象）", "复习体育" not in r5, r5.replace("\n", " / "))
    check("删空的一天连日期标题一起去掉", FRI not in r5, r5.replace("\n", " / "))

    # 没有日期行 / 没有课表：不猜
    plain = "- 09:00-11:00 复习高等数学\n"
    check("没有日期行时原样返回（不猜哪天）", fix_class_conflicts(plain, COURSES) == plain)
    check("没有课表时原样返回", fix_class_conflicts(p1, []) == p1)

    # 一天多段：第二段不能和第一段挤在一起
    p6 = f"{WED}（周三）：\n- 09:00-10:00 背单词，10:05-10:45 复习计算机网络\n"
    r6 = fix_class_conflicts(p6, COURSES)
    check("同一天两段不会叠在一起", len(slots(r6)) == 2 and no_overlap(r6, WED),
          r6.replace("\n", " / "))

    # ------------------------------------------------------------
    print("\n② 从计划里抽任务（记成待办）")
    # ------------------------------------------------------------
    plan = (
        f"{MON}（周一）：\n"
        "- 09:00-11:00 复习高等数学：先看第 3 章\n"
        "- 12:00-13:00 午饭和午休\n"
        f"{WED}（周三）：\n"
        "- 10:50-11:30 复习计算机网络\n"
        "- 19:00-20:00 自由学习\n"
    )
    tasks = parse_plan_tasks(plan)
    titles = [t["title"] for t in tasks]
    check("抽出学习任务", "复习高等数学" in titles and "复习计算机网络" in titles, str(titles))
    check("休息/午饭不算任务", all("午饭" not in t for t in titles), str(titles))
    check("「自由学习」不算任务", all("自由学习" not in t for t in titles), str(titles))
    check("日期带上了（待办要按天）", tasks[0]["date"] == MON and tasks[-1]["date"] == WED,
          str([t["date"] for t in tasks]))
    check("冒号后的说明不写进标题", tasks[0]["title"] == "复习高等数学", tasks[0]["title"])
    check("limit 生效", len(parse_plan_tasks(plan, limit=1)) == 1)

    # 现象：模型在计划里写「12:00-14:00：午餐时间」
    #   而 `_NON_STUDY` 只有「午饭」→ 这句话被当成学习任务记进待办，
    #   待办页真的多了一条「午餐时间」（证据：/api/todo/list 里能查到）。
    #   三餐的书面说法都要挡，同一件事换个词就漏 = 表本身不够用。
    _meal_plan = (
        f"{MON}（周一）：\n"
        "- 08:00-10:00 复习高数\n"
        "- 12:00-14:00 午餐时间\n"
        "- 14:00-16:00 午餐及休息\n"
        "- 19:00-21:00 晚餐和散步\n"
    )
    _mt = [t["title"] for t in parse_plan_tasks(_meal_plan)]
    check("三餐的书面说法也不进待办（午餐 / 晚餐）", _mt == ["复习高数"], str(_mt))

    # ------------------------------------------------------------
    print("\n③ quick 分支不能把「记成待办」当成查清单")
    # ------------------------------------------------------------
    check("「把刚才那份计划记成待办」不判 todo",
          quick_kind("把刚才那份计划里的任务记成待办，最多 5 条") != "todo",
          str(quick_kind("把刚才那份计划里的任务记成待办，最多 5 条")))
    check("「我记了哪些事」仍然是 todo",
          quick_kind("我记了哪些事") == "todo", str(quick_kind("我记了哪些事")))

    # ------------------------------------------------------------
    print("\n③.5 教练不能替学生编一件「具体的事」")
    # ------------------------------------------------------------
    # 验证「高数怎么复习」答出「比如你最近要交的那份作业」—— 用户从没提过作业。
    # 根因不是模型乱编，是提示词里**举例教它这么说**（"例子就用最近要交的那份作业"）。
    check("提示词禁止替学生编具体事件", "也不要替他安一件具体的事" in COACH_PROMPT)
    check("提示词不再教它说「你最近要交的那份作业」",
          "例子就用「你手上那门课」" not in COACH_PROMPT)
    check("提示词要求最后一步写清做什么", "不要只写「今天的第一步」这几个字" in COACH_PROMPT)

    # 模型仍可能把标签抄出来：出口把那句空话删掉，不要让它挂在最后
    with_tail = "先合书重推一遍定理。\n今天 10 分钟内能动手的第一步。"
    check("结尾只有标签、没有内容时删掉",
          _drop_dangling_step(with_tail) == "先合书重推一遍定理。",
          _drop_dangling_step(with_tail))
    good_tail = "先合书重推一遍定理。\n今天先挑一个定理，合书推一次，10 分钟。"
    check("真的有内容时原样保留", _drop_dangling_step(good_tail) == good_tail)
    check("行首的「具体例子：」被摘掉",
          _drop_dangling_step("具体例子：现在翻开第 3 章。") == "现在翻开第 3 章。",
          _drop_dangling_step("具体例子：现在翻开第 3 章。"))

    # 同一类问题：提示词里写了成品句示例
    #   「现在翻开第 3 章，先做 5 道选择题」，模型逐字抄给用户 ——
    #   而用户根本没说过自己在学什么教材。提示词里不许再有可整句照抄的示例。
    check("COACH_PROMPT 里不再有可整句照抄的成品示例",
          "翻开第" not in COACH_PROMPT and "做 5 道选择题" not in COACH_PROMPT)

    # ------------------------------------------------------------
    print("\n③.6 计划出口的兜底清洗")
    # ------------------------------------------------------------
    # 结尾免责套话：实测两份计划都带了「请注意，以上计划…请根据
    # 实际情况调整」。计划是要照着做的，不是要免责的 —— 出口整段剥掉。
    _disc = ("2026-11-19（周四）：\n- 08:00-10:00 数据结构：过一遍排序算法\n\n"
             "请注意，以上计划根据您提供的时间表和空闲时段制定，"
             "具体学习内容请根据实际情况调整。")
    _clean = _strip_disclaimer(_disc)
    check("结尾的免责套话整段删掉",
          "请注意" not in _clean and "排序算法" in _clean, _clean[:60])
    _clean2 = _strip_disclaimer(_disc.replace("请注意", "正文提到请注意看附录"))
    check("中间出现「请注意」的正文不动", "请注意看附录" in _clean2)
    check("没有套话的计划原样返回",
          _strip_disclaimer("2026-11-19（周四）：\n- 08:00-10:00 做题")
          == "2026-11-19（周四）：\n- 08:00-10:00 做题")
    # 重排提示词的格式要求被抄进结尾（实测）—— 也是回声，一并剥
    check("「请注意，以上计划为紧凑清单…」的提示词回声被剥掉",
          _strip_disclaimer("2026-11-19（周四）：\n- 08:00-10:00 做题\n"
                            "请注意，以上计划为紧凑清单，每天最多3-4条，"
                            "只写时间段+具体做什么，单段不超过2小时。")
          == "2026-11-19（周四）：\n- 08:00-10:00 做题")
    # 「请注意，由于…所以…」的解释句：
    #   「由于当天没有课程安排，以上时间段均为空闲时间」「由于今天下午有一节
    #   操作系统课程，所以自由学习时间从 19:32 开始」—— 后一句本身还是错的。
    check("结尾「请注意，由于…」的解释句也剥掉",
          _strip_disclaimer("2026-11-19（周四）：\n- 08:00-10:00 做题\n"
                            "请注意，由于当天没有课程安排，以上时间段均为空闲时间。")
          == "2026-11-19（周四）：\n- 08:00-10:00 做题")

    # 空泛括号修饰：「完成实验报告（内容）」—— 括号里的词不提供信息
    check("「（内容）」「（部分）」这类空括号被抹掉",
          _strip_vague_parens("- 08:00-10:00 完成操作系统实验报告（内容）")
          == "- 08:00-10:00 完成操作系统实验报告"
          and _strip_vague_parens("复习相关知识点（部分）") == "复习相关知识点")
    check("真内容的括号不动（（第 3 章）/（二叉树））",
          _strip_vague_parens("数据结构（第 3 章）") == "数据结构（第 3 章）"
          and _strip_vague_parens("树（二叉树）") == "树（二叉树）")
    # 章节号被删掉后留下的半截话：
    #   「完成线代作业的第一版，写到。」「复习英语，完成到的内容。」
    check("句尾「，写到。」这种半截话收掉",
          _tidy_line_tails("- 19:58-21:58：完成线代作业的第一版，写到。")
          == "- 19:58-21:58：完成线代作业的第一版。")
    check("句尾「，完成到的内容。」也收掉",
          _tidy_line_tails("复习英语，完成到的内容。") == "复习英语。")
    check("本来就完整的句子不动",
          _tidy_line_tails("数据结构：做第3章习题，写到第5题。")
          == "数据结构：做第3章习题，写到第5题。")

    # 节奏表：校外统一考试有自己的口径，不许把它当成课表里某门课的期末
    # 。
    _pn7 = _pace_note(7)
    check("节奏表里校外统一考试有自己的口径",
          "校外统一考试" in _pn7 and "不要把它当成课表里某门课的期末复习" in _pn7)
    # 弱模型只说"围绕考试本身"不够（它还是抓课表里最顺眼的那门课），
    #   得把考试科目点出来。
    check("节奏表把考研/四六级的考试科目点了名",
          "英语、数学、政治" in _pn7 and "听力、阅读、写作与翻译" in _pn7)

    # 要交的东西按"做事"节奏排：一天的计划不许给它应试节奏
    # 。
    _pn_dead = _pace_note(1, "这周五要交操作系统实验报告，还没写")
    check("一天节奏对「要交的东西」换成做事口径",
          "要交的东西" in _pn_dead and "限时自测" not in _pn_dead, _pn_dead[:60])
    # 多天版同样走做事节奏（实测：「这周想把线代作业写完」七天排成
    #   「过一遍线代本周要考的范围」+「限时自测，按考试时间做一整套线代题」）。
    _pn_dead7 = _pace_note(7, "这周想把线代作业写完")
    check("多天的「要交的东西」也走做事节奏（不是考试七步）",
          "动手做" in _pn_dead7 and "限时自测" not in _pn_dead7
          and "考的范围" not in _pn_dead7, _pn_dead7[:120])
    check("  多天做事节奏每天都不同",
          len({ln.split("：", 1)[1][:8] for ln in _pn_dead7.split("\n")
               if ln.strip().startswith("·")}) >= 5, _pn_dead7[:160])
    check("一天节奏对普通复习仍是应试口径",
          "限时自测" in _pace_note(1, "复习高数"))
    # 校外统考把科目写进每天的节奏（例：「帮我准备考研」四天
    #   任务里只有「搭框架」「基础题」，一个科目都没出现 —— 科目让模型自己想
    #   它就不想了，直接点名它才抄得动）。
    _pn_ka = _pace_note(4, "帮我准备考研")
    check("考研节奏四天各点一个主攻科目",
          all(("主攻%s" % s) in _pn_ka for s in ("英语", "数学", "政治", "专业课")),
          _pn_ka[:120])
    check("六级节奏按听力/阅读/写作与翻译轮换",
          "主攻听力" in _pace_note(3, "过六级"))
    check("一天节奏对校外统考按科目分块",
          "各科目" in _pace_note(1, "帮我准备考研") and "限时自测" not in _pace_note(1, "帮我准备考研"))
    # 期末是课表里某门课的事，不许被强行套上统考科目
    check("期末复习不吃统考科目表",
          "主攻英语" not in _pace_note(3, "复习高数期中"))

    # ------------------------------------------------------------
    print("\n③.7 占位头就地修剪（不动模型、不重排）")
    # ------------------------------------------------------------
    from services.plan_review import repair_placeholder_heads as _rph
    check("「自由学习，复习操作系统」剪成「复习操作系统」",
          _rph("- 14:47-16:47：自由学习，复习操作系统")
          == "- 14:47-16:47：复习操作系统",
          _rph("- 14:47-16:47：自由学习，复习操作系统"))
    check("「自由学习（高数期中复习，搭框架）」剥壳留内容",
          _rph("- 14:45-15:30：自由学习（高数期中复习，搭框架）")
          == "- 14:45-15:30：高数期中复习，搭框架")
    check("拖的只是休息字眼时不修剪（留给占位判定打回）",
          _rph("- 12:55-14:55：自由活动（休息或处理其他事务）")
          == "- 12:55-14:55：自由活动（休息或处理其他事务）")
    check("纯占位行不动（周末留白合法）",
          _rph("- 08:00-10:00 自由学习") == "- 08:00-10:00 自由学习")
    check("正常条目原样返回",
          _rph("- 08:00-10:00 数据结构：过一遍排序算法")
          == "- 08:00-10:00 数据结构：过一遍排序算法")
    # 错位的顿饭行：实测把「午餐及休息」排在了 16:40 和 10:55
    check("落在不可能钟点的顿饭行被删掉",
          _rph("- 16:40-17:55：午餐及休息") == "",
          _rph("- 16:40-17:55：午餐及休息"))
    check("钟点合理的顿饭行保留",
          _rph("- 10:55-12:55：午餐及休息") == "- 10:55-12:55：午餐及休息")
    check("泛泛的「休息」任何时段都合理",
          _rph("- 16:00-16:20：休息一下") == "- 16:00-16:20：休息一下")
    # 行中/行尾占位词
    check("行中占位词只摘词本身，两边任务都保住",
          _rph("- 18:00-20:00：高数复习，自由复习，巩固本周所学内容")
          == "- 18:00-20:00：高数复习，巩固本周所学内容")
    check("行尾占位词摘掉不留悬空逗号",
          _rph("- 18:00-20:00：高数复习，自由复习") == "- 18:00-20:00：高数复习")
    check("「英语：自行安排，背单词」摘完收成冒号",
          _rph("- 10:00-12:00：英语：自行安排，背 50 个单词")
          == "- 10:00-12:00：英语：背 50 个单词")
    check("行首剪完尾巴里还藏着占位词也一并摘掉",
          _rph("- 14:47-16:47：自由学习，背单词，自由复习")
          == "- 14:47-16:47：背单词")
    check("「先自由复习」是正常叙述，不动",
          _rph("- 14:00-16:00 先自由复习，再做一套题")
          == "- 14:00-16:00 先自由复习，再做一套题")
    check("「自主学习能力」不受牵连",
          _rph("- 09:00-11:00 培养自主学习能力")
          == "- 09:00-11:00 培养自主学习能力")
    # 「学习内容/复习内容」也在行内摘除表里（实测：「高数复习，学习内容」
    #   一天 8 处，而 自由/自行/灵活/机动/自主 那一族只有一半）
    check("行尾的「学习内容」摘掉不留悬空逗号",
          _rph("- 08:00-10:00：高数复习，学习内容") == "- 08:00-10:00：高数复习")
    check("行首的「学习内容」剪头留任务",
          _rph("- 08:00-10:00 学习内容，背单词") == "- 08:00-10:00：背单词")
    check("「整理学习内容」是正常搭配，不动",
          _rph("- 08:00-10:00 整理学习内容") == "- 08:00-10:00 整理学习内容")
    # 占位头包着饭点
    check("「自由学习，午餐休息」改写成「午餐休息」",
          _rph("- 10:55-12:55：自由学习，午餐休息") == "- 10:55-12:55：午餐休息")
    check("错位的「自由学习，晚餐休息」整行删（12:55 吃晚饭）",
          _rph("- 12:55-14:55：自由学习，晚餐休息") == "")

    # 同一短语紧邻重复（「基础题，做基础题」）：逐字判重抓不到，只能文本层削
    from services.plan_review import strip_echo_phrases as _sep
    check("「基础题，做基础题，补上…」只留一份",
          _sep("- 08:00-10:00：基础题，做基础题，补上前一天标出来的部分")
          == "- 08:00-10:00：基础题，补上前一天标出来的部分",
          _sep("- 08:00-10:00：基础题，做基础题，补上前一天标出来的部分"))
    check("「基础题，继续做基础题」留「继续做基础题」",
          _sep("- 10:00-12:00：基础题，继续做基础题")
          == "- 10:00-12:00：继续做基础题",
          _sep("- 10:00-12:00：基础题，继续做基础题"))
    check("「重做错题，只重做错题」削成「重做错题」",
          _sep("- 08:00-10:00：重做错题，只重做错题") == "- 08:00-10:00：重做错题",
          _sep("- 08:00-10:00：重做错题，只重做错题"))
    check("「重做错题，继续只重做错题」也削（「继续只」这种叠词）",
          _sep("- 08:00-10:00：重做错题，继续只重做错题") == "- 08:00-10:00：重做错题",
          _sep("- 08:00-10:00：重做错题，继续只重做错题"))
    # 实测的另一版格式：「科目，动作 - 说明」，重复在破折号两侧
    check("「数据结构，基础题 - 只做基础题，补上…」只留一份",
          _sep("- 08:00-10:00：数据结构，基础题 - 只做基础题，把前一天标出来的补上")
          == "- 08:00-10:00：数据结构，基础题，把前一天标出来的补上",
          _sep("- 08:00-10:00：数据结构，基础题 - 只做基础题，把前一天标出来的补上"))
    check("破折号后只是接着做（不重复）时不动",
          _sep("- 10:50-12:50：数据结构，综合题 - 继续做跨章节的大题")
          == "- 10:50-12:50：数据结构，综合题 - 继续做跨章节的大题")
    check("动作词出现两次但不是重复短语也不动",
          _sep("- 08:00-10:00：数据结构，只重做错题 - 别开新题，专注于错题的复习")
          == "- 08:00-10:00：数据结构，只重做错题 - 别开新题，专注于错题的复习")
    check("正常写法一律不动（判宽了会把好句子削掉）",
          _sep("- 08:00-10:00：复盘，合上讲义过一遍，列出还不会的部分")
          == "- 08:00-10:00：复盘，合上讲义过一遍，列出还不会的部分")
    check("日期标题行不碰",
          _sep("**2026-12-01（周二）**") == "**2026-12-01（周二）**")

    # 「考试名 + 怎么准备」走方法路：实测两次把「考研怎么准备」
    # 排成课表里那几门课的期末轮着复习。纯目标「过六级」不受影响。
    from services.study_agent import intent_of
    check("「考研怎么准备」走方法路（弱模型排不好这张表）",
          intent_of("考研怎么准备") == "explain", intent_of("考研怎么准备"))
    check("「六级怎么备考」也走方法路", intent_of("六级怎么备考") == "explain")
    check("「过六级」仍然走计划路", intent_of("过六级") == "plan",
          intent_of("过六级"))
    check("「帮我排六级备考计划」仍然走计划路",
          intent_of("帮我排个六级备考计划") == "plan",
          intent_of("帮我排个六级备考计划"))

    # 标签泄漏：实测答出「今天10分钟内就能动手的具体第一步：翻开教材…」
    _leak = "今天10分钟内就能动手的具体第一步：翻开教材，标记第一个概念。"
    check("「今天 10 分钟内…第一步：」标签摘掉、内容留下",
          _drop_dangling_step(_leak) == "翻开教材，标记第一个概念。",
          _drop_dangling_step(_leak))

    # ------------------------------------------------------------
    print("\n③.8 阶段抬头与冲突标注")
    # ------------------------------------------------------------
    from services.study_agent import add_phase_marks

    def plan_days(n: int) -> str:
        rows = []
        for i in range(n):
            rows.append(f"**11月{16 + i}日（周{'一二三四五六日'[i % 7]}）：**")
            rows.append(f"- 19:00-20:00 复习第{i + 1}天")
        return "\n".join(rows)

    def marks(text: str) -> list:
        return [ln for ln in text.split("\n") if ln.startswith("【阶段】")]

    check("三天计划不分阶段", marks(add_phase_marks(plan_days(3))) == [])
    five = marks(add_phase_marks(plan_days(5)))
    check("五天计划切成两段", len(five) == 2, str(five))
    check("五天第一段标的是第 1–2 天", "第 1–2 天" in (five[0] if five else ""), str(five))
    check("五天第二段标的是第 3–5 天", "第 3–5 天" in (five[1] if len(five) > 1 else ""), str(five))
    seven = marks(add_phase_marks(plan_days(7)))
    check("七天计划切成三段", len(seven) == 3, str(seven))
    # 任务正文里写「复习第 3 天」不能当成新的一天（_PLAN_DAY 会中）
    check("「第 N 天」写在任务里不额外分段",
          len(marks(add_phase_marks(plan_days(5)))) == 2)

    moved = fix_class_conflicts(f"{WED}（周三）：\n- 10:05-10:45 复习计算机网络\n", COURSES)
    check("挪过的段写明清什么冲突", "原定 10:05" in moved and "计算机网络" in moved,
          moved.replace("\n", " / "))
    tasks = parse_plan_tasks(moved, base=__import__("datetime").date(2026, 11, 18))
    check("待办的标题里不带上这句括注",
          bool(tasks) and "原定" not in tasks[0]["title"], str(tasks[:1]))

    # ------------------------------------------------------------
    print("\n④ 接口：记待办真的写库、限制跨轮继承")
    # ------------------------------------------------------------
    from fastapi.testclient import TestClient
    import routers.planner as planner_router
    from main import app

    PLAN = (
        f"{MON}（周一）：\n"
        "- 09:00-10:00 复习高等数学\n"
        f"{WED}（周三）：\n"
        "- 10:50-11:30 复习计算机网络\n"
        "- 19:00-20:00 复习大学英语\n"
    )
    # 用来测「上一轮的上限这一轮还生效」：3 小时必须被压成 1 小时
    CAP_PLAN = f"{MON}（周一）：\n- 08:00-11:00 复习高等数学\n"
    calls: list = []

    async def fake_agent(**kw):
        calls.append(kw)
        return (CAP_PLAN if "周三" in str(kw.get("goal") or "") else PLAN), []

    real_agent = planner_router.run_study_agent
    planner_router.run_study_agent = fake_agent
    try:
        def reg(c, name: str) -> dict:
            c.post("/api/auth/register", json={"username": name, "password": "pw-planq"})
            tok = c.post("/api/auth/login",
                         json={"username": name, "password": "pw-planq"}).json()["access_token"]
            return {"X-Campus-Token": tok}

        with TestClient(app) as c:
            A = reg(c, "planq_a")

            first = c.post("/api/planner/plan", json={
                "goal": "帮我排这周的复习计划，复习高等数学", "days": 7,
                "courses": [], "history": [],
            }, headers=A)
            plan_text = first.json().get("plan", "")
            check("先拿到一份计划", "复习高等数学" in plan_text, plan_text[:60])

            hist = [{"role": "user", "content": "帮我排这周的复习计划，复习高等数学"},
                    {"role": "assistant", "content": plan_text}]
            r = c.post("/api/planner/plan", json={
                "goal": "把刚才那份计划里的任务记成待办，最多 2 条",
                "days": 7, "courses": [], "history": hist,
            }, headers=A)
            body = r.json().get("plan", "")
            check("回答是「记了几条」而不是「你还没有记待办」",
                  "记了 2 条待办" in body, body.replace("\n", " / "))
            check("待办条目带日期和时间", "11/16" in body and "09:00-10:00" in body,
                  body.replace("\n", " / "))

            todos = c.get("/api/todo/list?status=open", headers=A).json().get("todos", [])
            check("库里真的写了两条", len(todos) == 2, str([t["title"] for t in todos]))
            check("来源标成 agent", all(t.get("source") == "agent" for t in todos))
            check("截止日期来自计划", {t.get("due_date") for t in todos} <= {MON, WED},
                  str([t.get("due_date") for t in todos]))

            again = c.post("/api/planner/plan", json={
                "goal": "把刚才那份计划里的任务记成待办，最多 2 条",
                "days": 7, "courses": [], "history": hist,
            }, headers=A).json().get("plan", "")
            check("重复点击不会写第二遍", "都已经记过了" in again, again.replace("\n", " / "))
            check("库里仍然只有两条",
                  len(c.get("/api/todo/list?status=open", headers=A).json().get("todos", [])) == 2)

            # ---- 限制跨轮继承 ----
            calls.clear()
            cap_hist = [{"role": "user", "content": "每天最多一小时"},
                        {"role": "assistant", "content": "好，每天一小时。"}]
            r2 = c.post("/api/planner/plan", json={
                "goal": "周三别排，高数复习",
                "days": 7, "courses": [], "history": cap_hist,
            }, headers=A)
            got = r2.json().get("plan", "")
            seg = slots(got)
            check("上一轮说的「每天最多一小时」这一轮仍然生效",
                  bool(seg) and all(e - s <= 60 for s, e in seg) and "08:00-11:00" not in got,
                  f"{got.replace(chr(10), ' / ')}  →  {seg}")

            # ---- 少写几天：本地补上，而且补的那天不能被清理掉 ----
            # 现象：「排三天」只交两天，重排两次都卡在 GLM 超时。
            #   补天是在最后做的 —— 早一步补，「今天没时间」这种没有时段的行
            #   会被 `_fix_untimed_tasks` + `drop_empty_days` 一起清掉（出现过）。
            from datetime import timedelta as _td
            # 起点用 `_plan_start_of` 现算，不要写死今天：晚上 21:05 之后
            #    今天已排不出 45 分钟，起点会顺延到明天。
            _start3 = planner_router._plan_start_of("帮我排三天的高等数学复习计划")
            _t0, _t1, _t2 = (_start3 + _td(days=i) for i in range(3))

            async def short_agent(**kw):
                return (f"**{_t1.isoformat()}（周{'一二三四五六日'[_t1.weekday()]}）**\n"
                        "- 08:00-10:00：高数复习\n\n"
                        f"**{_t2.isoformat()}（周{'一二三四五六日'[_t2.weekday()]}）**\n"
                        "- 08:00-10:00：高数，接着往下做\n"), []

            planner_router.run_study_agent = short_agent
            r3 = c.post("/api/planner/plan", json={
                "goal": "帮我排三天的高等数学复习计划", "days": 3,
                "courses": [], "history": [],
            }, headers=A)
            txt3 = r3.json().get("plan", "")
            check("只交两天时本地补上第三天（补的天没被清理掉）",
                  all(x.isoformat() in txt3 for x in (_t0, _t1, _t2)),
                  txt3.replace("\n", " | ")[:120])

            # ---- 模型只写了考试当天：必须先删事件日、再补天 ----
            #   顺序反了的话，补天会先用本地模板把前几天铺满，删掉当天后
            #   交付的是一份**没有抬头、没有说明**的裸日程块 —— 同样几行字，
            #   用户看到的是"系统拼的"而不是一份完整计划。
            from datetime import date as _dt2
            _exam, _span = planner_router.parse_date_range("下周五考数据结构",
                                                          _dt2.today())
            check("先算出「下周五」是哪天（用例不写死日期）",
                  _exam is not None and _span == 1, f"{_exam} / {_span}")

            async def exam_only_agent(**kw):
                return (f"{_exam.isoformat()}（周{'一二三四五六日'[_exam.weekday()]}）：\n"
                        "- 09:00-11:00：数据结构，考前一天把错题过一遍\n"), []

            planner_router.run_study_agent = exam_only_agent
            r4 = c.post("/api/planner/plan", json={
                "goal": "下周五考数据结构，帮我排到考试前", "days": 7,
                "courses": [], "history": [],
            }, headers=A)
            txt4 = r4.json().get("plan", "")
            check("只写了考试当天：交付的是完整本地版（有抬头与怎么用）",
                  "【学习目标】" in txt4 and "【怎么用这份表】" in txt4,
                  txt4.replace("\n", " | ")[:110])
            check("考试当天不排复习（那一块被删掉，也不留空标题）",
                  _exam.isoformat() not in txt4,
                  txt4.replace("\n", " | ")[-140:])
            planner_router.run_study_agent = fake_agent
    finally:
        planner_router.run_study_agent = real_agent

    # ------------------------------------------------------------
    print("\n⑤ 出口质检：七天同一套 / 占位 / 假上课 / 推进节奏")
    # ------------------------------------------------------------
    from datetime import date as _D
    from services.plan_review import review_plan, fix_note
    from services.study_agent import drop_fake_class_lines, fix_class_conflicts

    BASE = _D(2026, 11, 16)

    SAME = "".join(
        f"{BASE.fromordinal(BASE.toordinal() + i).isoformat()}（周{'一二三四五六日'[i]}）：\n"
        "- 08:00-10:00 数据结构：复习数据结构\n"
        "- 14:00-16:00 英语：做阅读\n"
        for i in range(7))

    issues_same, hard_same = review_plan(SAME, [], 7, BASE, "期末数据结构冲 90 分")
    check("七天逐字同一套 → 打回重排", hard_same, " / ".join(issues_same)[:90])
    check("  说出来是哪一条在重复", any("复习数据结构" in s for s in issues_same),
          " / ".join(issues_same)[:90])

    PLACE = (f"{BASE.isoformat()}（周一）：\n- 08:00-10:00 自由学习\n- 14:00-16:00 复习内容\n"
             f"{BASE.fromordinal(BASE.toordinal() + 1).isoformat()}（周二）：\n"
             "- 08:00-10:00 自由学习\n- 14:00-16:00 做第 3 章习题\n")
    issues_ph, hard_ph = review_plan(PLACE, [], 2, BASE, "")
    check("占位（自由学习 / 复习内容）→ 打回重排", hard_ph, " / ".join(issues_ph)[:90])

    # 占位词带了尾巴也算占位：「自由学习 - 复习六级」
    #   「自由活动（休息或处理其他事务）」—— 只认整行时，拖个尾巴就漏了。
    PLACE_TAIL = (
        f"{BASE.isoformat()}（周一）：\n"
        "- 08:00-10:00 自由学习 - 复习六级\n"
        "- 14:00-16:00 综合题 - 做跨章节的大题\n"
        f"{BASE.fromordinal(BASE.toordinal() + 1).isoformat()}（周二）：\n"
        "- 08:00-10:00 自由活动（休息或处理其他事务）\n"
        "- 14:00-16:00 限时自测 - 按考试时间做一整套\n")
    issues_pt, hard_pt = review_plan(PLACE_TAIL, [], 2, BASE, "")
    check("占位带了尾巴也算占位（自由学习 - 复习六级 / 自由活动（…））",
          hard_pt and any("占位" in s for s in issues_pt),
          " / ".join(issues_pt)[:90])

    # 现象：「过六级」七天四段，奇数天一套、偶数天另一套
    #   偶数天只是把同样动作加上「（第 2 轮：比上一轮难一档）」。单条任务
    #   最多跨 3 天、相邻天集合又不相同 —— 跨天与相邻两条旧判据同时漏。
    #   新判据：≥4 天只剩 ≤2 种"一天" → 打回；轮次后缀剥掉才算数。
    _odd = ("- 08:00-10:00 搭框架 - 过六级范围，标出不会的部分\n"
            "- 18:00-20:00 综合题 - 做跨章节的大题\n")
    _even = ("- 08:00-10:00 限时自测 - 按考试时间做一整套\n"
             "- 18:00-20:00 复盘 - 合上讲义过一遍，列出还不会的\n")
    ALT = "".join(
        f"{BASE.fromordinal(BASE.toordinal() + i).isoformat()}（周{'一二三四五六日'[i]}）：\n"
        + (_odd if i % 2 == 0 else _even)
        for i in range(7))
    issues_alt, hard_alt = review_plan(ALT, [], 7, BASE, "过六级")
    check("两种「一天」轮着抄 7 天 → 打回重排（换汤不换药骗不过）",
          hard_alt and any("种排法" in s for s in issues_alt),
          " / ".join(issues_alt)[:90])

    # 相邻两天四段逐字相同：五份实测输出全是「只有一对」
    #   要 ≥2 对才打回时一次都没拦住。≥3 天的计划 1 对就够；
    #   两天计划不动（「周末两天都复习高数」是用户自己说的）。
    _same2 = ("- 08:00-10:00 数据结构：过第 1 章\n"
              "- 14:00-16:00 英语：背 30 个单词\n")
    _d1 = (f"{BASE.isoformat()}（周一）\n" + _same2)
    _d2 = (f"{BASE.fromordinal(BASE.toordinal() + 1).isoformat()}（周二）\n" + _same2)
    _d3 = (f"{BASE.fromordinal(BASE.toordinal() + 2).isoformat()}（周三）\n"
           "- 08:00-10:00 数据结构：做第 2 章习题\n")
    _iss_adj, _hard_adj = review_plan(_d1 + _d2 + _d3, [], 3, BASE, "期末数据结构",
                                      now_min=0)
    check("三天计划里两天逐字相同 → 打回（只比两对会漏）",
          _hard_adj and any("逐字相同" in s for s in _iss_adj),
          " / ".join(_iss_adj)[:90])
    _iss_2d, _hard_2d = review_plan(_d1 + _d2, [], 2, BASE, "期末数据结构", now_min=0)
    check("  两天计划都相同不打回（用户自己说两天一样的）", not _hard_2d,
          " / ".join(_iss_2d)[:90])

    # 要 3 天只交 2 天（实测：「帮我排接下来三天的复习计划」
    #    只交了 11-21、11-22）。旧判据只在**恰好一天**时触发（`n_days < 2`），
    #    两天就漏过去了 —— 用户拿到的计划少一天，模型也不会被要求补。
    _iss_short, _hard_short = review_plan(_d1 + _d2, [], 3, BASE, "接下来三天复习",
                                          now_min=0)
    check("要 3 天只交 2 天 → 打回，并说清缺几天",
          _hard_short and any("只排了 2 天" in s and "3 天" in s for s in _iss_short),
          " / ".join(_iss_short)[:90])
    # 「这周」是范围不是天数：周五晚上说这周，剩下的本来就只有两三天。
    _iss_wk, _hard_wk = review_plan(_d1 + _d2, [], 7, BASE, "这周复习高数", now_min=0)
    check("  「这周」不按请求天数判（范围由用户的话决定）",
          not any("只排了" in s for s in _iss_wk), " / ".join(_iss_wk)[:90])

    ALT_ECHO = "".join(
        f"{BASE.fromordinal(BASE.toordinal() + i).isoformat()}（周{'一二三四五六日'[i]}）：\n"
        + (_odd if i % 2 == 0 else
           "- 08:00-10:00 搭框架 - 过六级范围，标出不会的部分（第 2 轮：比上一轮难一档）\n"
           "- 18:00-20:00 综合题 - 做跨章节的大题（第 2 轮：比上一轮难一档）\n")
        for i in range(7))
    _, hard_echo = review_plan(ALT_ECHO, [], 7, BASE, "过六级")
    check("「（第 2 轮…）」伪差异要被剥掉再判（提示词的回声不是内容）", hard_echo)

    # 正常推进的计划不触发骨架判（每天集合都不同）
    _prog = ("- 08:00-10:00 数据结构：做第 {n} 章习题\n"
             "- 20:00-21:00 英语：背第 {n} 课单词\n")
    PROG = "".join(
        f"{BASE.fromordinal(BASE.toordinal() + i).isoformat()}（周{'一二三四五六日'[i]}）：\n"
        + _prog.format(n=i + 1)
        for i in range(5))
    issues_pg, hard_pg = review_plan(PROG, [], 5, BASE, "期末数据结构")
    check("  每天内容都在推进的正常计划不被打回", not hard_pg,
          " / ".join(issues_pg)[:90])

    # 间歇复制：同一条任务隔了 ≥2 天又逐字重现（实测
    #   「帮我准备考研」11-23~25 把 11-19~21 整段搬来 —— 隔 4 天，相邻判定
    #   和骨架判都够不着）。天天都出现的任务不算（那是日常循环）。
    _d1 = ("- 08:00-10:00 英语阅读理解练习（完成阅读）\n"
           "- 14:00-16:00 数学基础题练习（完成30题）\n")
    _d2 = "- 08:00-10:00 政治基础题练习（完成20题）\n"
    _d3 = "- 08:00-10:00 专业课基础知识复习\n"
    COPY = "".join(
        f"{BASE.fromordinal(BASE.toordinal() + i).isoformat()}（周{'一二三四五六日'[i]}）：\n"
        + (_d1 if i in (0, 4) else _d2 if i == 1 else _d3 if i == 2 else
           "- 08:00-10:00 英语写作练习（完成作文）\n")
        for i in range(5))
    issues_cp, hard_cp = review_plan(COPY, [], 5, BASE, "帮我准备考研")
    check("任务隔 4 天原样重现 → 打回（隔天复制凑数）",
          hard_cp and any("原样出现" in s for s in issues_cp),
          " / ".join(issues_cp)[:90])
    # 日常循环不误伤：每天都出现的任务不算复制
    # 日常任务的措辞要每天变（背第 n 课单词）—— 逐字同句出现 ≥limit 天
    #    是上面"每天都是同一套"那条的辖区，不归这条管。
    _dail = ("- 08:00-10:00 英语：背第 {n} 课单词\n"
             "- 14:00-16:00 数学：做第 {n} 章习题\n")
    DAILY = "".join(
        f"{BASE.fromordinal(BASE.toordinal() + i).isoformat()}（周{'一二三四五六日'[i]}）：\n"
        + _dail.format(n=i + 1) for i in range(5))
    issues_dl, hard_dl = review_plan(DAILY, [], 5, BASE, "")
    check("  天天都有的任务不算间歇复制", not hard_dl,
          " / ".join(issues_dl)[:90])

    GOOD = (f"{BASE.isoformat()}（周一）\n- 09:45-11:00 数据结构：手写第 6 章遍历代码\n"
            "- 14:00-15:30 英语：精读 1 篇真题\n"
            f"{BASE.fromordinal(BASE.toordinal() + 1).isoformat()}（周二）\n"
            "- 08:00-09:30 数据结构：重做昨天错的 3 道\n"
            "- 10:00-11:00 英语：听写 1 套短对话\n"
            "- 20:30-21:10 机动：补没做完的，或者彻底休息\n")
    issues_good, hard_good = review_plan(GOOD, [], 2, BASE, "")
    check("正常计划不被打回（误伤会让用户白等一轮）", not hard_good,
          " / ".join(issues_good)[:90])

    # 单段 4 小时：不是"排得满"，是这段根本无法执行（模型把整块空档照抄成一段）。
    #    now_min=0 是为了让断言与"现在几点"无关 —— 否则同一份夹具上午跑和晚上跑结论不同。
    LONG = (f"{BASE.isoformat()}（周一）\n- 08:00-12:00 数据结构：过一遍所有章节\n"
            f"{BASE.fromordinal(BASE.toordinal() + 1).isoformat()}（周二）\n"
            "- 08:30-10:30 英语：精读一篇真题\n")
    issues_long, hard_long = review_plan(LONG, [], 2, BASE, "", now_min=0)
    check("单段超过 3 小时 → 打回重排（这一段照着做不了）",
          hard_long and any("3 小时" in s for s in issues_long),
          " / ".join(issues_long)[:90])

    # 今天已经过去的时段：晚上八点生成的计划里还写着「08:00-09:00 做题」。
    # 这一条必须用**真的今天**：判断口径是 iso == today_iso（见 plan_review.py
    #    ③.5），夹具写死 BASE=时，过了这一天就永远命中不了 ——
    #    早上就是这么假红了一次。时间用 00:30 起，配 now_min=20:00，
    #    与「现在几点」无关。
    _today = _D.today()
    PAST = (f"{_today.isoformat()}（周{'一二三四五六日'[_today.weekday()]}）\n"
            "- 00:30-01:30 数据结构：做题\n"
            f"{_today.fromordinal(_today.toordinal() + 1).isoformat()}（周{'一二三四五六日'[(_today.weekday() + 1) % 7]}）\n"
            "- 20:00-21:00 英语：背词\n")
    issues_past, _ = review_plan(PAST, [], 2, _today, "", now_min=20 * 60)
    check("今天已经过去的时段会被指出来（不装看不见）",
          any("已经过去" in s for s in issues_past), " / ".join(issues_past)[:90])

    REST = "".join(
        f"{BASE.fromordinal(BASE.toordinal() + i).isoformat()}（周{'一二三四五六日'[i]}）：\n"
        f"- 08:00-0{8 + i % 2}:00 做第 {i + 1} 章的不同题\n"
        "- 12:00-13:00 午餐和休息\n"
        for i in range(7))
    _, hard_rest = review_plan(REST, [], 7, BASE, "")
    check("「午餐和休息」每天出现不算「同一套」", not hard_rest)

    THIN = (f"{BASE.isoformat()}（周一）\n- 08:00-08:40 数据结构：做第 3 章习题\n"
            f"{BASE.fromordinal(BASE.toordinal() + 1).isoformat()}（周二）\n"
            "- 08:00-08:40 英语：背 20 个词\n")
    _, hard_thin = review_plan(THIN, [], 2, BASE, "")
    check("每天只有一条、而且很短 -> 算「排得太薄」（会被写进提示，但不单独打回）",
          not hard_thin)
    _, light_issues = review_plan(THIN, [], 2, BASE, "")[:1] + (True,)
    light_only = review_plan(THIN, [], 2, BASE, "简单点，每天一条就行")[0]
    check("用户说「简单点」时不再数落「排得太薄」",
          not any("太薄" in x for x in light_only), " / ".join(light_only)[:80])

    WEEKEND = (f"2026-11-21（周六）\n- 08:00-11:00 自由安排\n"
               f"2026-11-22（周日）\n- 08:00-11:00 自由安排\n"
               f"{MON}（周一）\n- 08:00-10:00 数据结构：做第 3 章习题\n"
               "- 14:00-16:00 英语：背 20 个词\n")
    _, hard_weekend = review_plan(WEEKEND, [], 3, BASE, "")
    check("周末写「自由安排」是留白，不算占位（一周排满七天才是问题）",
          not hard_weekend)

    note = fix_note(["「复习数据结构」在 7 天里出现了 6 次"])
    check("重排要求里写明「不许逐字重复」", "逐字重复" in note)
    check("重排要求里写明「同一天内也不许重复」", "同一天之内" in note)
    check("重排要求里点名「只排点名的课」", "只排它" in note)
    check("重排要求里点名禁止占位词", "自由学习" in note and "占位" in note)
    check("重排要求里不许碰上课时间", "free 段" in note)

    # ------------------------------------------------------------
    print("\n⑤-2 同一天里同一条重复（跨天去重看不出来）")
    # ------------------------------------------------------------
    # 现象：一天四段里「数据结构综合题」写了三遍。跨天去重只比
    #   "同一条横跨几天"，每天换的是别的条目，所以这条一直到用户提才被发现。
    _CO = [{"name": n} for n in
           ["数据结构", "计算机网络", "操作系统", "高等数学", "大学英语",
            "人工智能导论", "体育（羽毛球）"]]
    NEXT = _D(2026, 11, 17).isoformat()
    DUP_DAY = (f"{BASE.isoformat()}（周一）\n"
               "- 08:00-10:00 数据结构：第 3 章 二叉树遍历\n"
               "- 10:00-12:00 数据结构综合题\n"
               "- 14:00-16:00 数据结构综合题\n"
               "- 16:00-18:00 数据结构综合题\n"
               f"{NEXT}（周二）\n"
               "- 08:00-10:00 数据结构：第 4 章 图\n")
    _iss_dup, _hard_dup = review_plan(DUP_DAY, _CO, 2, BASE, "", now_min=0)
    check("同一天里同一条写三遍 -> 打回重排", _hard_dup, " / ".join(_iss_dup)[:80])
    check("  说出来是哪一天哪一条", any("3 遍" in s for s in _iss_dup),
          " / ".join(_iss_dup)[:80])

    TWICE_OK = (f"{BASE.isoformat()}（周一）\n"
                "- 08:00-10:00 数据结构：第 3 章 二叉树遍历\n"
                "- 14:00-16:00 错题整理\n"
                "- 20:00-21:00 错题整理\n"
                f"{NEXT}（周二）\n"
                "- 08:00-10:00 数据结构：第 4 章 图\n")
    _, _hard_twice = review_plan(TWICE_OK, _CO, 2, BASE, "", now_min=0)
    check("一天里重复两次（早晚各一次错题）不算凑数", not _hard_twice)

    # 重排那一轮没拿到结果时（模型侧超时，验证约三分之一），至少要把它压掉：
    #   一次四行一字不差，既没信息量，又让人以为真排了四段。
    from services.plan_review import collapse_same_day_dups
    _fixed = collapse_same_day_dups(DUP_DAY, BASE)
    check("重排失败时把同一天的三行重复压成一行",
          _fixed.count("数据结构综合题") == 1,
          f"{_fixed.count('数据结构综合题')} 次")
    check("  别的行原样保留（不是整段删掉）",
          "第 3 章 二叉树遍历" in _fixed and "第 4 章 图" in _fixed)
    check("  两遍的（早/晚各一次错题）不动",
          collapse_same_day_dups(TWICE_OK, BASE).count("错题整理") == 2)
    # 与自检同口径：一天只有两段、两段还写同一句 —— 自检会打回，重排没救回来时
    #   这里必须也压掉。
    ONLY_TWO = (f"{BASE.isoformat()}（周一）\n"
                "- 08:00-10:00 高数复习，复盘，合上讲义过一遍\n"
                "- 10:00-12:00 高数复习，复盘，合上讲义过一遍\n")
    check("一天只有两段且写同一句 → 压成一段（与自检同口径）",
          collapse_same_day_dups(ONLY_TWO, BASE).count("复盘") == 1)
    TWO_PLUS_ONE = (ONLY_TWO +
                    "- 14:00-16:00 高数复习，做第 3 章习题\n")
    check("  两遍但旁边还有别的安排 → 不动（正常节奏）",
          collapse_same_day_dups(TWO_PLUS_ONE, BASE).count("复盘") == 2)

    # 纯占位行（工作日的「自由学习」）：质检会打回，重排又救不回来，
    #   出口直接删。
    from services.plan_review import drop_placeholder_lines as _dpl
    _wk = (f"{BASE.isoformat()}（周一）\n"
           "- 08:00-10:00 过一遍范围，标出不会的\n"
           "- 14:00-16:00 自由学习\n"
           f"{NEXT}（周二）\n"
           "- 08:00-10:00 做基础题\n")
    check("工作日的「自由学习」被删掉",
          "自由学习" not in _dpl(_wk, BASE) and "过一遍范围" in _dpl(_wk, BASE))
    _wkend = (f"{BASE.fromordinal(BASE.toordinal() + 5).isoformat()}（周六）\n"
              "- 08:00-10:00 自由安排\n")
    check("  周末的「自由安排」是留白，保留", "自由安排" in _dpl(_wkend, BASE))
    _allph = (f"{BASE.isoformat()}（周一）\n- 08:00-10:00 自由学习\n")
    check("  整天只有占位时留着（删完就空了）", "自由学习" in _dpl(_allph, BASE))
    _clean_plan = (f"{BASE.isoformat()}（周一）\n- 08:00-10:00 数据结构：第 3 章\n"
                   f"{NEXT}（周二）\n- 08:00-10:00 数据结构：第 4 章\n")
    check("  干净的计划一个字符都不动",
          collapse_same_day_dups(_clean_plan, BASE) == _clean_plan)

    # 同一天多段同一个开场：模型把第一段的任务名当模板，后面每段都复读它。
    #   实测一份七天计划里周三到周五每天四段都是「搭建数据结构框架，…」，
    #   只有后半截不同 —— 逐字不重复，所以前两道去重都够不着。
    from services.plan_review import dedupe_day_heads
    _heads = (f"{BASE.isoformat()}（周一）\n"
              "- 11:40-13:40：搭建数据结构框架，标出不会的部分\n"
              "- 13:40-15:40：搭建数据结构框架，换一类题型巩固\n"
              "- 15:40-17:40：搭建数据结构框架，整理今天的错题\n"
              "- 19:40-22:00：搭建数据结构框架，回顾当天内容\n")
    _hd = dedupe_day_heads(_heads, BASE)
    check("同一天四段同一开场 → 第 2 段起摘掉开场",
          _hd.count("搭建数据结构框架") == 1, f"{_hd.count('搭建数据结构框架')} 次")
    check("  各段的「做什么」原样保留",
          all(w in _hd for w in ("换一类题型巩固", "整理今天的错题", "回顾当天内容")))
    check("  时间没动", "13:40-15:40" in _hd and "19:40-22:00" in _hd)
    _two = (f"{BASE.isoformat()}（周一）\n"
            "- 08:00-10:00：数据结构，第 3 章习题\n"
            "- 19:00-21:00：数据结构，错题整理\n")
    check("  一天两段同科目不动（上午做、晚上再过一遍是正常节奏）",
          dedupe_day_heads(_two, BASE) == _two)
    _bare = (f"{BASE.isoformat()}（周一）\n"
             "- 08:00-10:00：搭建数据结构框架\n"
             "- 10:00-12:00：搭建数据结构框架\n"
             "- 14:00-16:00：搭建数据结构框架\n")
    check("  整句只有开场时保持原样（删了会剩一条空行）",
          dedupe_day_heads(_bare, BASE) == _bare)
    _review_src = (BACKEND / "services" / "plan_review.py").read_text(encoding="utf-8")
    check("跨天去重不会把同一门课补回每一段的开头",
          "total_subj.get(subj, 0) >= 3" in _review_src)

    # 整天被复制：重排一次也救不回来（弱模型交回同一份），本地换动作。
    from services.plan_review import diversify_copied_days
    _copy_plan = (
        "2026-11-19（周四）：\n- 14:45-16:45：大学物理复习，搭建知识框架\n\n"
        "2026-11-20（周五）：\n- 08:55-10:55：大学物理复习，搭建知识框架\n"
        "- 18:40-20:40：大学物理复习，专项突破\n\n"
        "2026-11-21（周六）：\n- 08:00-10:00：大学物理复习，限时自测\n\n"
        "2026-11-22（周日）：\n- 08:00-10:00：大学物理复习，搭建知识框架\n"
        "- 18:00-20:00：大学物理复习，专项突破")
    _dv = diversify_copied_days(
        _copy_plan, BASE,
        ("换一类题型巩固，做完立刻对答案", "整理今天的错题，写清错在哪一步"))
    check("被搬到别的日子的任务换动作，时间和科目一个都不动",
          _dv.count("搭建知识框架") == 1
          and "08:55-10:55：大学物理，换一类题型巩固" in _dv
          and "08:00-10:00：大学物理，整理今天的错题" in _dv
          and "14:45-16:45：大学物理复习，搭建知识框架" in _dv,
          _dv.replace("\n", " | ")[:200])
    # 滑动复制：前一天的晚上挪成后一天早上
    _slide = ("2026-11-20（周五）：\n- 09:00-11:00：大学物理 - 专项突破，集中攻克最弱点\n"
              "- 18:40-20:40：大学物理 - 限时自测，模拟考试时间完成一套题\n\n"
              "2026-11-21（周六）：\n- 08:00-10:00：大学物理 - 限时自测，模拟考试时间完成一套题\n"
              "- 18:00-20:00：大学物理 - 复盘，合上讲义过一遍\n\n"
              "2026-11-22（周日）：\n- 08:00-10:00：大学物理 - 复盘，合上讲义过一遍")
    _sd = diversify_copied_days(_slide, BASE, ("换一类题型巩固，做完立刻对答案",))
    check("滑动复制也换（前一晚的任务不能原样变成第二天早上）",
          _sd.count("限时自测") == 1 and _sd.count("复盘") == 1
          and "08:00-10:00：大学物理，换一类题型巩固" in _sd,
          _sd.replace("\n", " | ")[:200])
    _daily = "\n\n".join("2026-11-%d（周X）：\n- 21:00-22:00：背单词，过一遍这一组" % d
                         for d in range(16, 23))
    check("  每天都写的那一句不动（背单词 / 复盘是日常循环）",
          diversify_copied_days(_daily, BASE, ("换一类题型巩固",)) == _daily)
    # 3 天计划里三天同一条：这也是复制，不能因为"每天都有"就放过
    _all_same = "\n\n".join("%s（周X）：\n- 08:00-10:00：大学物理复习，过一遍这一章内容，标出不懂的部分"
                            % d for d in ("2026-11-20", "2026-11-21", "2026-11-22"))
    _as = diversify_copied_days(_all_same, BASE, ("换一类题型巩固，做完立刻对答案",
                                                 "整理今天的错题，写清错在哪一步"))
    check("三天都写同一条 → 后两天换动作（「每天都有」不是免死金牌）",
          _as.count("过一遍这一章内容") == 1
          and "换一类题型巩固" in _as and "整理今天的错题" in _as,
          _as.replace("\n", " | ")[:160])

    # 换动作时科目前缀要留着（括号里是"做什么"，不是科目）
    from services.plan_review import _task_subject
    check("从「大学物理复习（搭框架）」取科目叫「大学物理」，不取整个括号句",
          _task_subject("大学物理复习（搭框架）") == "大学物理"
          and _task_subject("接着往下做，把上一段没做完的收尾") == ""
          and _task_subject("限时自测，按考试时间做一整套") == "")
    _two_copy = ("2026-11-21（周六）：\n- 08:00-10:00：复习高数\n\n"
                 "2026-11-22（周日）：\n- 08:00-10:00：复习高数")
    check("两天的计划不误伤（「周末两天都复习高数」是用户自己要的）",
          diversify_copied_days(_two_copy, BASE, ("换一类题型巩固",)) == _two_copy)

    # 晚上十点提需求，第一行还是下午的安排
    from datetime import datetime as _dt
    from services.plan_review import strip_past_segments
    _past = ("2026-11-19（周四）：\n- 14:45-16:45：大学物理复习\n"
             "- 20:00-22:30：复习高数\n"
             "2026-11-20（周五）：\n- 08:00-10:00：复习高数")
    _pp = strip_past_segments(_past, _dt(2026, 11, 19).date(),
                              _dt(2026, 11, 19, 22, 2), _dt(2026, 11, 19).date())
    check("今天已经整段过去的安排删掉（还没结束的留着）",
          "14:45-16:45" not in _pp and "20:00-22:30" in _pp
          and "08:00-10:00" in _pp, _pp.replace("\n", " | "))
    check("计划从明天开始时一行都不动",
          strip_past_segments("2026-11-20（周五）：\n- 08:00-10:00：复习高数",
                              _dt(2026, 11, 19).date(), _dt(2026, 11, 19, 22, 2),
                              _dt(2026, 11, 19).date())
          == "2026-11-20（周五）：\n- 08:00-10:00：复习高数")

    # 降级计划（模型超时后的本地模板）**不许**再触发重排：
    #   模板天生"每天同一套、段落还长"，自检必判不过，于是一判就重排，
    #   再等一个同样的超时 —— 验证「这两周把六级过了」白等 92 秒，两次都是模板。
    _planner_src = (BACKEND / "routers" / "planner.py").read_text(encoding="utf-8")
    check("降级计划不再触发重排（否则白等一个超时）",
          "_degraded = not plan" in _planner_src
          and "not _degraded" in _planner_src)
    check("重排之后一定会压掉同一天的重复（重排成功也照样会留）",
          "collapse_same_day_dups(repair_placeholder_heads(plan)" in _planner_src)
    check("重排后的清洗链同样会删纯占位行",
          "drop_placeholder_lines(" in _planner_src)
    check("第一版与重排版都过一遍「A，做A」去重复",
          _planner_src.count("strip_echo_phrases(plan)") == 2,
          str(_planner_src.count("strip_echo_phrases(plan)")))
    # 重排会再走一遍工具（读课表、算空档），进度条看着像倒回去了 ——
    #   必须先说一句为什么，否则用户以为卡住
    check("重排前先告诉用户原因（那一段要等 40 秒）",
          "这一版有几处不合适，正在重排一次" in _planner_src)

    from routers.planner import _count_slots
    check("数得出计划里有几个时段",
          _count_slots("**2026-12-01（周二）**\n- 08:00-10:00：A\n- 10:00-12:00：B") == 2)
    check("日期标题行不算段", _count_slots("**2026-12-01（周二）**") == 0)
    check("重排版缩水到七成以下就留第一版（重排是为了修硬伤，不是重写）",
          "_n2 * 10 >= _n1 * 7" in _planner_src)

    # ------------------------------------------------------------
    print("\n⑤-3 跑题：点名一门课，却把别的课排进来")
    # ------------------------------------------------------------
    DRIFT = (f"{BASE.isoformat()}（周一）\n"
             "- 09:00-11:00 计算机网络：第 2 章 物理层\n"
             "- 14:00-16:00 操作系统：第 3 章 进程调度\n"
             f"{NEXT}（周二）\n"
             "- 09:00-11:00 高等数学：第 5 章 定积分\n"
             "- 14:00-16:00 数据结构：第 3 章 二叉树\n")
    _iss_d, _hard_d = review_plan(DRIFT, _CO, 2, BASE, "期末数据结构冲 90 分",
                                  now_min=0)
    check("点名数据结构却排了五天别的课 -> 打回重排", _hard_d,
          " / ".join(_iss_d)[:90])
    check("  说出来目标是哪门课", any("目标是" in s for s in _iss_d),
          " / ".join(_iss_d)[:90])

    _iss_n, _hard_n = review_plan(DRIFT, _CO, 2, BASE, "期末复习怎么安排", now_min=0)
    check("目标没点课名（「期末复习」）-> 不判跑题（会把好计划打回去白等一轮）",
          not _hard_n, " / ".join(_iss_n)[:90])

    ONE_SIDE = (f"{BASE.isoformat()}（周一）\n"
                "- 09:00-11:00 数据结构：第 3 章 二叉树\n"
                "- 14:00-16:00 数据结构：第 4 章 图\n"
                "- 19:00-20:00 大学英语：背 20 个词\n"
                f"{NEXT}（周二）\n"
                "- 09:00-11:00 数据结构：第 5 章 排序\n"
                "- 14:00-16:00 数据结构：第 6 章 查找\n")
    _, _hard_one = review_plan(ONE_SIDE, _CO, 2, BASE, "期末数据结构冲 90 分",
                               now_min=0)
    check("只掺一条（顺手背单词）不算跑题", not _hard_one)

    CLASS_OK = (f"{BASE.isoformat()}（周一）\n"
                "- 09:00-11:00 计算机网络：上课\n"
                "- 14:00-16:00 数据结构：第 3 章 二叉树\n"
                f"{NEXT}（周二）\n"
                "- 09:00-11:00 操作系统：上课\n"
                "- 14:00-16:00 数据结构：第 4 章 图\n")
    _, _hard_cls = review_plan(CLASS_OK, _CO, 2, BASE, "期末数据结构冲 90 分",
                               now_min=0)
    check("自己本来要上的课不算跑题", not _hard_cls)

    _no_courses, _ = review_plan(DRIFT, [], 2, BASE, "期末数据结构冲 90 分", now_min=0)
    check("没有课表时不瞎判跑题", not any("跑题" in s for s in _no_courses),
          " / ".join(_no_courses)[:80])

    # ------------------------------------------------------------
    print("\n⑤-4 兜底计划：不许排在课上 / 单段 ≤2 小时 / 每天重点不同")
    # ------------------------------------------------------------
    # 前的兜底是**写死的作息**：每天都是「上午 08:00-11:30 攻难点 /
    #   下午 14:00-17:00 刷题 / 晚间 19:30-21:30」。三个毛病叠一起：
    #   压在课上（10:50 有课照印不误）、单段 3~3.5 小时（和本项目要求 AI 的
    #   「不超过 2 小时」自相矛盾）、十四天一字不差。
    from routers.planner import _local_plan

    _CO2 = [{"name": "计算机网络", "date": MON, "start": "10:50", "end": "11:35"},
            {"name": "数据结构", "date": MON, "start": "14:45", "end": "15:30"}]
    _fb = _local_plan(_CO2, "这两周把六级过了", 5, start=_D(2026, 11, 16))
    _seg_re = re.compile(r"^\s+- (\d{2}:\d{2})-(\d{2}:\d{2})：(.+)$", re.M)

    def _m(t):
        h, mm = t.split(":")
        return int(h) * 60 + int(mm)

    _days_txt = re.split(r"^· 第 \d+ 天", _fb, flags=re.M)[1:]
    check("兜底计划排出了真实时段（不是空壳）", len(_days_txt) == 5, str(len(_days_txt)))
    _segs = [s for d in _days_txt for s in _seg_re.findall(d)]
    check("每天至少一段", len(_segs) >= 5, str(len(_segs)))

    _overlap = []
    for _a, _b, _t in _seg_re.findall(_days_txt[0]):
        for _bs, _be in (("10:50", "11:35"), ("14:45", "15:30")):
            if _m(_a) < _m(_be) and _m(_b) > _m(_bs):
                _overlap.append(f"{_a}-{_b}")
    check("兜底计划不许把自习排在课上（排在课上会与课表冲突）",
          not _overlap, " / ".join(_overlap))

    _long = [f"{a}-{b}" for a, b, _t in _segs if _m(b) - _m(a) > 120]
    check("每段都不超过 2 小时（超过会和提示词自相矛盾）",
          not _long, " / ".join(_long[:3]))

    _meal = [f"{a}-{b}" for a, b, _t in _segs
             if (_m(a) < 13 * 60 and _m(b) > 12 * 60)
             or (_m(a) < 19 * 60 and _m(b) > 17 * 60 + 30)]
    check("不排「11:35-13:35」这种跨饭点的段", not _meal, " / ".join(_meal[:3]))

    _firsts = []
    for d in _days_txt:
        got = _seg_re.findall(d)
        if got:
            _firsts.append(got[0][2])
    check("每天的第一段重点不同（十四天一字不差会被判重复）",
          len(set(_firsts)) == len(_firsts), f"{len(set(_firsts))}/{len(_firsts)}")

    _fb_empty = _local_plan([], "期末复习", 2, start=_D(2026, 11, 16))
    check("空课表也照样按 08:00-22:00 排出时段",
          len(_seg_re.findall(_fb_empty)) >= 4,
          str(len(_seg_re.findall(_fb_empty))))
    # 对话框里说「改成下周」、模型超时走兜底时，
    #   第一行会印成「【学习目标】改成下周」—— 指令被当成目标，用户看不出要学什么。
    #   认不出"学什么"的句子不照抄原文；认得出的照旧保留原文。
    _fb_cmd = _local_plan([], "改成下周", 3, start=_D(2026, 11, 16))
    check("兜底计划的「学习目标」不照抄指令句（改成下周）",
          "【学习目标】按你的要求排的安排" in _fb_cmd
          and "【学习目标】改成下周" not in _fb_cmd,
          _fb_cmd.split("\n")[0])
    _fb_cmd2 = _local_plan([], "你重新排一下", 3, start=_D(2026, 11, 16))
    check("同上（你重新排一下）",
          "【学习目标】按你的要求排的安排" in _fb_cmd2,
          _fb_cmd2.split("\n")[0])
    _fb_keep = _local_plan([], "这两周把六级过了", 3, start=_D(2026, 11, 16))
    check("认得出学什么的句子仍保留原话",
          "【学习目标】这两周把六级过了" in _fb_keep,
          _fb_keep.split("\n")[0])

    # 点名了科目、但课表里没有这门课：标题也要保留原文。
    #   否则标题印「按你的要求排的安排」、下面几段却写着「数据结构：…」——
    #   同一份计划里，标题说不知道学什么、正文又说得很具体。
    _fb_named = _local_plan(_CO2[:1], "这周复习数据结构", 1, start=_D(2026, 11, 16))
    check("标题与正文的科目一致（课表里没有这门课也不丢）",
          "【学习目标】这周复习数据结构" in _fb_named,
          _fb_named.split("\n")[0])

    # 现象：AI 超时走兜底时，「每天只学一小时」被排成
    #   6 天 40 分钟 + 1 天 90 分钟 —— 用户给的时间一个都不对。
    #   兜底必须和 AI 那条路共用 `parse_daily_hours` 的口径。
    def _daily_totals(plan_text):
        out = []
        for d in re.split(r"^· 第 \d+ 天", plan_text, flags=re.M)[1:]:
            got = _seg_re.findall(d)
            if got:
                out.append(sum(_m(b) - _m(a) for a, b, _t in got))
        return out

    _fb_1h = _local_plan([], "每天只学一小时", 3, start=_D(2026, 11, 16))
    _t1 = _daily_totals(_fb_1h)
    check("兜底按「每天一小时」排（每天合计 60 分钟）",
          bool(_t1) and all(x == 60 for x in _t1), str(_t1))
    check("说明里写清每天合计，而不只说每段上限",
          "每天合计约 1 小时" in _fb_1h, _fb_1h[:220])
    _fb_2h = _local_plan([], "每天只学两小时", 3, start=_D(2026, 11, 16))
    _t2 = _daily_totals(_fb_2h)
    check("兜底按「每天两小时」排（每天合计 120 分钟）",
          bool(_t2) and all(x == 120 for x in _t2), str(_t2))
    _t3 = _daily_totals(_local_plan([], "每天三小时", 3, start=_D(2026, 11, 16)))
    check("「每天三小时」拆成 2 段也不超总量",
          bool(_t3) and all(x == 180 for x in _t3), str(_t3))
    # 兜底计划必须带上用户点名的对象（实测：「数据结构期末」降级后
    #   十四天没有一个「数据结构」，「背 50 个单词」三十天没有「单词」）。
    _fb_sub = _local_plan(_CO2, "我要准备数据结构期末考试，还有两周", 3,
                          start=_D(2026, 11, 16))
    check("兜底计划带上点名的科目（数据结构：…）",
          "数据结构：" in _fb_sub.split("【执行建议】")[0],
          _fb_sub[-160:])
    _fb_dl = _local_plan(_CO2, "这周五要交操作系统实验报告，还没写", 2,
                         start=_D(2026, 11, 16))
    check("报告类兜底按做事节奏排（没写「限时自测」）",
          "操作系统实验报告" in _fb_dl and "限时自测" not in _fb_dl,
          _fb_dl[-160:])
    # 背单词有自己的动作表（不能印「背单词：做跨章节的大题」）
    _fb_wd = _local_plan([], "每天背50个单词，坚持一个月", 3, start=_D(2026, 11, 16))
    check("背单词的兜底用背记动作，不是应试动作",
          "背单词：" in _fb_wd and "跨章节" not in _fb_wd and "限时自测" not in _fb_wd,
          _fb_wd[-160:])
    _wd_segs = _seg_re.findall(_fb_wd.split("【执行建议】")[0])
    check("背单词按早晚各 1 小时排（不是连着 2 小时）",
          bool(_wd_segs) and int(_wd_segs[0][0][:2]) < 12
          and int(_wd_segs[-1][0][:2]) >= 18 and len(_wd_segs) <= 6,
          str(_wd_segs[:3]))
    check("背单词的说明讲「重复次数」，不套「上午难题 / 下午动手」",
          "重复次数" in _fb_wd and "下午做需要动手的" not in _fb_wd,
          _fb_wd[:300].replace("\n", " | "))

    # 「每天 + 时段」：兜底只排那一段（实测：「每天晚上复习两小时英语」
    #   七天里三天排到 08:00-10:00 / 10:50-12:50，时长照做、时段没照做）。
    from routers.planner import _goal_subject
    from services.plan_review import clamp_daily_window
    _fb_eve = _local_plan([], "每天晚上复习两小时英语", 3, start=_D(2026, 11, 16),
                          window=(18 * 60, 22 * 60))
    _eve_segs = _seg_re.findall(_fb_eve)
    check("只排晚上：兜底里没有白天时段",
          _eve_segs and all(int(h.split(":")[0]) >= 18 for h, _m2, _s in _eve_segs),
          str(_eve_segs[:6]))
    check("只排晚上时说清「只排这一小段」，不再讲上午/下午分工",
          "只排你点的那一段" in _fb_eve and "上午留给最难的内容" not in _fb_eve,
          _fb_eve[:200])
    # 有课表 + 点了时段：说明要说是按**你定的时段**排的，
    #   不能说是"按时间表空档"—— 后者会让人以为白天也能安排。
    _fb_eve_c = _local_plan(_CO2, "每天晚上复习两小时英语", 1,
                            start=_D(2026, 11, 16), window=(18 * 60, 22 * 60))
    check("有课表 + 点了时段：说「按你定的时段」，不说「按时间表空档」",
          "按你定的时段" in _fb_eve_c and "按你的时间表空档" not in _fb_eve_c,
          _fb_eve_c[:260].replace("\n", " | "))
    check("课表为空也认得出「英语」这个科目",
          _goal_subject("每天晚上复习两小时英语", []) == "英语",
          _goal_subject("每天晚上复习两小时英语", []))
    # 用户把窗口收得很窄（九点到十点）时，空档 19:00-22:00 要**裁**成 21:00-22:00，
    #   不能因为"整段不在窗口里"就判成没空档 —— 那样七天有六天印「留白就行」。
    _fb_nine = _local_plan([], "每天晚上九点到十点背单词", 3, start=_D(2026, 11, 16),
                           window=(21 * 60, 22 * 60))
    check("窄窗口：跨出窗口的段裁进来，不印「没有可排的空档」",
          "没有可排的空档" not in _fb_nine and "21:00-22:00" in _fb_nine,
          _fb_nine[-220:].replace("\n", " | "))

    # 用户没说每日总量时也要有默认上限：没有上限时一天最多 4 段 × 2 小时 = 8 小时，
    #   而同一份计划的执行建议里还写着「排太满的计划一定执行不下去」。
    _t_def = _daily_totals(_fb)
    check("没说每日总量时，兜底每天合计不超过 4 小时",
          bool(_t_def) and all(x <= 240 for x in _t_def), str(_t_def))
    check("说明里写出每天的总量（只说每段 2 小时，用户会以为一天能排 8 小时）",
          "每天合计不超过 4 小时" in _fb, _fb[:260].replace("\n", " | "))

    # 一天点了两门科目（「数据结构和英语」）：两门第一天都要有，
    #   不能 4 段全排一门、另一门等到第二天 —— 用户说的"都复习"当天只兑现一半。
    _fb_two = _local_plan(_CO2, "复习数据结构和英语", 2, start=_D(2026, 11, 16))
    _two_day1 = re.split(r"^· 第 \d+ 天", _fb_two, flags=re.M)[1]
    check("两门科目在第一天都排到（按段轮换，不是整天一门）",
          "数据结构" in _two_day1 and "英语" in _two_day1,
          _two_day1.replace("\n", " | ")[:160])

    # 当天条目按时间排：下午 14:00 的课不能印在上午 08:00 的自习前面。
    #   "已有安排"整块先印时，看到的第一条是下午的课。
    _fb_order = _local_plan(
        [{"name": "计算机网络", "date": MON, "start": "14:00", "end": "15:40"}],
        "这周复习数据结构", 1, start=_D(2026, 11, 16))
    _order_re = re.compile(r"^\s+- (?:已有安排：)?(\d{2}):(\d{2})-", re.M)
    _starts = [int(h) * 60 + int(mm) for h, mm in _order_re.findall(_fb_order)]
    check("当天条目按时间先后排（课与自习混在一起也不乱序）",
          len(_starts) >= 2 and _starts == sorted(_starts), str(_starts))

    # 口径：用户看到的说明里不写"模型"，并且给出**能照着说**的下一步。
    from routers.planner import MAX_PLAN_NOTE
    from services import refusals as R
    check("超 7 天的说明不暴露实现（不出现「模型」）",
          "模型" not in MAX_PLAN_NOTE, MAX_PLAN_NOTE)
    check("超 7 天的说明给出可直接照说的下一步（接着排下一周）",
          "接着排下一周" in MAX_PLAN_NOTE, MAX_PLAN_NOTE)
    check("空时间表的提示指向**真实页面名**（「时间表」页，不是「课表页」）",
          "「时间表」页" in R.NO_TIMETABLE and "课表页" not in R.NO_TIMETABLE,
          R.NO_TIMETABLE.replace("\n", " | ")[:160])
    check("破折号后有空格（「—— 硬排出来」），不粘成一句",
          "—— 硬排出来的计划" in R.NO_TIMETABLE,
          R.NO_TIMETABLE.split("\n")[0])

    # 出口按窗剪：白天那几段剪掉，被剪空的天用真实空档补一条
    _WIN_PLAN = (f"{MON}（周一）：\n- 19:30-21:30 英语：过一遍范围\n\n"
                 f"{FRI}（周五）：\n- 08:00-10:00 英语：做基础题\n")
    _win_out = clamp_daily_window(
        _WIN_PLAN, 18 * 60, 22 * 60, BASE,
        lambda iso: "- 19:00-21:00 英语：补一条（%s）" % iso)
    check("窗口外的白天段被剪掉",
          "08:00-10:00" not in _win_out and "19:30-21:30" in _win_out,
          _win_out.replace(chr(10), " | "))
    check("被剪空的那天补了一条（不留光标题）",
          "补一条（%s）" % FRI in _win_out, _win_out.replace(chr(10), " | "))
    check("全在窗内的计划原样返回",
          clamp_daily_window(f"{MON}（周一）：\n- 19:30-21:30 英语：过一遍范围",
                             18 * 60, 22 * 60, BASE) ==
          f"{MON}（周一）：\n- 19:30-21:30 英语：过一遍范围")

    # 没有时间的任务行（实测：「每天学习两小时」把节奏表抄成
    #   「基础题训练」「专项突破，挑最弱的一块集中攻」两行，判不了几点做）。
    #
    # 日期必须用**明天**，不能写死 FRI=：
    #   `free_slots` 对「今天」会剪掉已经过去的时间，22:00 之后整天没有空档，
    #   于是这条断言在 11-20 晚上跑必红 —— 同一份代码白天绿、晚上红。
    from datetime import date as _d0, timedelta as _td0
    _tom = _d0.today() + _td0(days=1)
    _tom_iso = _tom.isoformat()
    _tom_cn = "周一周二周三周四周五周六周日"[_tom.weekday() * 2:_tom.weekday() * 2 + 2]
    _tom_h = f"{_tom_iso}（{_tom_cn}）："
    from routers.planner import _fix_untimed_tasks
    _ut = _fix_untimed_tasks(
        f"{MON}（周一）：\n- 19:30-21:30 英语：过一遍范围\n\n"
        f"{_tom_h}\n基础题训练\n专项突破，挑最弱的一块集中攻\n", [], BASE)
    _ut_fri = _ut.split(_tom_h)[-1]
    check("那天一条带时间的都没有 → 接上空档（能看出几点做）",
          bool(_seg_re.search(_ut_fri)), _ut_fri.strip()[:80])
    check("  其余重复行删掉，只留一条", "专项突破" not in _ut_fri, _ut_fri.strip()[:80])
    check("  有带时间的段那天不动",
          _ut.split(_tom_h)[0].strip()
          == f"{MON}（周一）：\n- 19:30-21:30 英语：过一遍范围")
    _ut_tail = (f"{MON}（周一）：\n- 19:30-21:30 英语：过一遍范围\n\n"
                "【执行建议】\n1. 先做最难的\n2. 每 50 分钟歇 10 分钟\n")
    check("「【执行建议】」之后的文字不当成任务行",
          _fix_untimed_tasks(_ut_tail, [], BASE) == _ut_tail)

    # 「已有安排：10:05-10:50 计算机网络」是**课表事实**，不是任务。
    #   交给 `fix_class_conflicts` 会被当成"排在课上的任务"挪到下一段
    #   （10:05-10:50 → 10:50-11:35），兜底计划里印出的上课时间就是错的。
    _fact = (f"{MON}（周一）\n    - 已有安排：10:05-10:50 计算机网络\n"
             "- 13:00-15:00 数据结构：做第 3 章习题\n")
    _fact_out = fix_class_conflicts(
        _fact,
        [{"date": MON, "start": "10:05", "end": "10:50", "name": "计算机网络"}],
        start=BASE)
    check("「已有安排」不许被当成任务挪走（印错上课时间，用户照着去就错了）",
          "10:05-10:50" in _fact_out and "10:50-11:35" not in _fact_out,
          _fact_out.replace("\n", " | "))
    check("兜底计划不再走一遍「剪/挪」（它就是按空档拼的，再挪只会挪歪）",
          "if not _degraded:" in _planner_src)

    # 假上课行：写「上课」但时间不在课上 -> 删；真在课上 -> 留
    FAKE = (f"{WED}（周三）\n- 11:35-13:35 计算机网络：上课\n"
            "- 10:05-10:50 计算机网络：上课\n")
    FIXED = drop_fake_class_lines(FAKE, COURSES, BASE)
    check("「课下两小时还写着上课」的那行被删掉", "11:35-13:35" not in FIXED,
          FIXED.replace(chr(10), " / "))
    check("真在课上的提醒保留", "10:05-10:50 计算机网络：上课" in FIXED)

    # 体育/军训不排"限时自测"，
    #   限时自测，按考试时间做一整套」—— 给体育排一整套卷子是荒唐的）。
    _sport = fix_class_conflicts(
        f"{MON}（周一）：\n- 18:00-20:00：体育（羽毛球），限时自测\n",
        COURSES, start=BASE)
    check("体育不排「限时自测」那一行", "体育" not in _sport,
          _sport.replace("\n", " | "))

    pace7 = _pace_note(7)
    check("七天给七条推进节奏", pace7.count("第 ") >= 7, str(pace7.count("第 ")))
    check("节奏里每天的重点不同", "先搭框架" in pace7 and "复盘" in pace7)
    # 每一条节奏都必须是「动作类型」，不能是能直接抄进计划的成品句（本项目被抄过三次）
    _steps = [ln for ln in pace7.split("\n") if ln.strip().startswith("· 第")]
    check("节奏只给动作类型、不给成品句（防照抄）",
          len(_steps) == 7 and not any("。" in ln for ln in _steps), str(len(_steps)))
    check("只有一天时不硬套七天节奏", "只有一天" in _pace_note(1))

    # 降级路径：AI 超时时会用到这些名字，漏一个就是 500（不是空白，是 500）
    # 日期标题里的时段不是任务：
    #   「（周一）20:54-22:00的学习计划如下：」被当成一段 66 分钟的任务，
    #   于是紧跟着的「20:54-21:54 复习高数」被判冲突、挪到当天最早空档 14:45 ——
    #   问的是晚上，计划里是下午。
    _CH = [{"date": BASE.isoformat(), "start": "10:05", "end": "10:50",
            "name": "高等数学", "weeks": ""},
           {"date": BASE.isoformat(), "start": "14:00", "end": "14:45",
            "name": "大学英语", "weeks": ""}]
    _cplan = (f"{BASE.isoformat()}（周一）20:54-22:00的学习计划如下：\n"
              "- 20:54-21:54 复习高等数学（重点复习）")
    _fixed = fix_class_conflicts(_cplan, _CH, start=BASE)
    check("日期标题里的时段不算任务（否则首条任务被挪到下午）",
          "20:54-21:54" in _fixed and "14:45" not in _fixed,
          _fixed.replace("\n", " | "))
    _fixed_w = fix_class_conflicts(_cplan, _CH, start=BASE, window=("20:54", "22:00"))
    check("给了时段边界时，挪动不许越出这一段",
          "20:54-21:54" in _fixed_w and "14:45" not in _fixed_w,
          _fixed_w.replace("\n", " | "))

    check("降级路径用到的 parse_duration_days 真的 import 了",
          hasattr(planner_router, "parse_duration_days"))

    # AI 只写了两天、要求三天时，重排两次都卡在「GLM 请求超时」，
    #    用户白等二十多秒拿到的还是两天。补一天是算得出来的事，本地补。
    _mp = "**2026-11-17（周二）**\n- 08:00-10:00：高数复习\n"
    _mf = planner_router._fill_missing_days(_mp, [], "复习高数三天", BASE, 3)
    check("只写了中间一天 → 首尾都补上",
          "2026-11-16" in _mf and "2026-11-18" in _mf, _mf.replace("\n", " | ")[:130])
    check("  补进来的那天不用本地序号（不出现两个「第 1 天」）",
          "第 1 天" not in _mf, _mf.replace("\n", " | ")[:110])
    check("  补的内容不带本地那份的「执行建议」", "【执行建议】" not in _mf)
    _mid = ("2026-11-16（周一）\n- 08:00-10:00：A\n\n"
            "2026-11-18（周三）\n- 08:00-10:00：B\n")
    check("  中间缺一天不补（插进去会乱序）",
          planner_router._fill_missing_days(_mid, [], "复习三天", BASE, 3) == _mid)

    # 现象：「这周复习数据结构，周五有小测」只排周五 1 天、114 字。
    #    根因是「③ 单天」先把「周五」当成范围终点 → `_need_days=1` → 质检认为
    #    "要的就是 1 天"、补天又被 `_WEEK_SCOPE` 跳过。范围词与事件日期同时出现时，
    #    范围优先（事件不是终点）。
    _wk_need = planner_router._plan_days_of("这周复习数据结构，周五有小测", 3, BASE)
    check("「这周…周五小测」按整周算，不是周五一天", _wk_need >= 5, str(_wk_need))
    _wk_one = "2026-11-20（周五）\n- 08:00-10:00：复习数据结构\n"
    _wk_filled = planner_router._fill_missing_days(
        _wk_one, [], "这周复习数据结构", BASE, _wk_need)
    check("只排 1 天也会被本地补到整周",
          len(re.findall(r"\d{4}-\d{1,2}-\d{1,2}", _wk_filled)) >= 5,
          _wk_filled.replace("\n", " | ")[:130])

    # 现象：模型只写 3 天、用户又说「每天一小时」时
    #   补天若被整条跳过（怕本地 2 小时的段破上限），只会交 3 天。
    #   现在把每日总量传进去，补的那几天也按 1 小时排。
    _three = ("- 2026-11-16（周一）\n  - 20:00-21:00：高等数学 - 复习\n\n"
              "- 2026-11-17（周二）\n  - 20:00-21:00：高等数学 - 基础题\n\n"
              "- 2026-11-18（周三）\n  - 20:00-21:00：高等数学 - 综合题\n")
    _filled_1h = planner_router._fill_missing_days(
        _three, [], "太满了，改成每天一小时", BASE, 7, daily_min=60)
    _days_n = len(re.findall(r"\d{4}-\d{1,2}-\d{1,2}", _filled_1h))
    check("说了「每天一小时」也要补齐 7 天（不能再跳过补天）",
          _days_n == 7, str(_days_n))
    _filled_lens = [(_m(b) - _m(a)) for a, b in re.findall(
        r"(\d{1,2}:\d{2})-(\d{1,2}:\d{2})", _filled_1h)]
    check("补进来的那几天也按 1 小时排（不是本地默认的 2 小时）",
          _filled_lens and all(x <= 60 for x in _filled_lens), str(_filled_lens))

    # 用户口径：「某天要干什么」那天是**事件日**，不是排期起点。
    #    「这周五考试，帮我复习」若起点=周五、天数=1 —— 排的是考试当天，等于没复习。
    #    正确：从今天排到**那天前一天**。BASE 是周二，周五 → 3 天（24/25/26）。
    _ev_start = planner_router._plan_start_of("这周五考试，帮我复习", BASE, 19 * 60)
    _ev_days = planner_router._plan_days_of("这周五考试，帮我复习", 7, BASE, 19 * 60)
    check("「这周五考试」从今天开始排（不是周五当天）", _ev_start == BASE, str(_ev_start))
    # 期望值现算：BASE 是周日还是周五，天数完全不同（断言不许写死星期几）
    _fri = planner_router.parse_date_range("这周五考试", BASE)[0]
    check("「这周五考试」排到前一天", _ev_days == max(1, (_fri - _ev_start).days),
          f"days={_ev_days} 事件日={_fri} 起点={_ev_start}")
    _wed = planner_router.parse_date_range("下周三模考", BASE)[0]
    _ev2 = planner_router._plan_days_of("下周三模考", 7, BASE, 19 * 60)
    check("「下周三模考」按到考前一天的跨度算（上限 7）",
          _ev2 == min(planner_router.MAX_PLAN_DAYS, max(1, (_wed - BASE).days)),
          f"days={_ev2} 事件日={_wed}")
    _ev3 = planner_router._plan_days_of("明天要交高数作业，还没写", 7, BASE, 19 * 60)
    # 截止型与考试型差一天：截止当天「上午把作业交了」是正经一步，
    #   不能像考试当天那样剪掉。
    check("截止在明天 → 今天 + 明天（当天要交，不能剪）", _ev3 == 2, str(_ev3))
    _ev3b = planner_router._plan_days_of("明天考试", 7, BASE, 19 * 60)
    check("考试在明天 → 只有今天 1 天，不硬凑", _ev3b == 1, str(_ev3b))
    _ev4 = planner_router._plan_days_of("这周末想放松一下", 7, BASE, 19 * 60)
    check("「周末」不是事件日，起点仍是周六、2 天", _ev4 == 2, str(_ev4))
    _ev5 = planner_router._plan_days_of("这周复习数据结构，周五有小测", 3, BASE)
    check("范围词 + 事件：仍按整周（事件不抢范围）", _ev5 >= 5, str(_ev5))

    # 「下周」说的是**什么时候**，「三天」才是**排多久**。
    #   只看范围时，「下周」正好是 7 天，用户亲口报的 3 天被吃掉，
    #   交付的是七天的表 —— 用户要的是一份三天冲刺。
    _dur1 = planner_router._plan_days_of(
        "下周要考数据结构，帮我排三天的复习，每天两小时", 7, BASE)
    check("「下周…三天」按三天排（范围不是天数）", _dur1 == 3, str(_dur1))
    _dur2 = planner_router._plan_days_of("这周排三天", 7, BASE)
    check("「这周排三天」也按三天", _dur2 == 3, str(_dur2))
    _dur3 = planner_router._plan_days_of("下周一到周三复习", 7, BASE)
    check("范围里写了明确终点时仍按范围（3 天，没有天数可抢）",
          _dur3 == 3, str(_dur3))

    # 天数算对了还不够：模型仍会写一块「周五（考试当天）的学习计划」，
    #    补天只往前补、不删后面 → 交付里既有 24~26 又有 27，等于考完再复习
    #    。
    from datetime import timedelta as _td_ev
    _ev_day = _fri
    _ev_prev = _ev_day - _td_ev(days=1)
    _ev_plan = (f"· {_ev_prev.isoformat()}\n- 08:00-10:00：A\n\n"
                f"{_ev_day.year}年{_ev_day.month}月{_ev_day.day}日（周五）的学习计划如下：\n\n"
                "- 08:00-10:00：C\n")
    _ev_out = planner_router._drop_event_day(
        _ev_plan, "这周五考试，帮我复习", BASE, BASE)
    check("计划里删掉考试当天那一块",
          f"{_ev_day.month}月{_ev_day.day}日" not in _ev_out
          and _ev_day.isoformat() not in _ev_out,
          _ev_out.replace("\n", " | ")[:120])
    check("  前一天的复习内容原样保留",
          _ev_prev.isoformat() in _ev_out, _ev_out.replace("\n", " | ")[:120])
    check("截止型不删（「明天要交作业」当天要交作业）",
          f"{_ev_day.month}月{_ev_day.day}日" in planner_router._drop_event_day(
              _ev_plan, "这周五要交实验报告，还没写", BASE, BASE))
    check("区间型不删（说了「几号到几号」，最后一天也是复习日）",
          f"{_ev_day.month}月{_ev_day.day}日" in planner_router._drop_event_day(
              _ev_plan, "从11月16号到20号复习高数", BASE, BASE))
    # 正文里提到的日期不是「新的一天」：
    #   「整理错题（11月27日考试重点）」会被 `_day_mark` 读成 11-27 的标题，
    #   删事件日时从这行开始删 —— 前一天的正文被删了，真正的考试日块反而留下。
    _body_date_plan = (
        f"· {_ev_prev.isoformat()}\n"
        f"- 20:00-21:00：整理错题（{_ev_day.month}月{_ev_day.day}日考试重点）\n\n"
        f"· {_ev_day.isoformat()}\n- 08:00-10:00：考前过一遍\n")
    _body_out = planner_router._drop_event_day(
        _body_date_plan, "这周五考试，帮我复习", BASE, BASE)
    check("正文里提到考试日期的行不被当成标题（内容保留）",
          "整理错题" in _body_out, _body_out.replace("\n", " | ")[:140])
    check("真正的考试日块仍然删掉",
          _ev_day.isoformat() not in _body_out,
          _body_out.replace("\n", " | ")[:140])
    from services.study_agent import _day_mark as _dm, _is_day_head as _dh
    _bd = f"- 20:00-21:00：整理错题（{_ev_day.month}月{_ev_day.day}日考试重点）"
    check("带时段的正文 `_day_mark` 不认日期", _dm(_bd, BASE, {})[0] is None,
          str(_dm(_bd, BASE, {})))
    check("标题行的 `_is_day_head` 认得", _dh(f"· {_ev_day.isoformat()}（周五）"))
    check("带时段的正文 `_is_day_head` 不认", not _dh(_bd), _bd)
    # 截止型天数：交报告 /「X 号之前」= 今天 → 截止日（含当天）。
    #   不专门处理时这两类都只排 1 天，而且那天还是截止日。
    for _goal in ("下周一交实验报告", "12月31号之前复习完", "周五前交报告"):
        _rng = planner_router.parse_date_range(_goal, BASE)[0]
        _exp = min(planner_router.MAX_PLAN_DAYS, (_rng - BASE).days + 1)
        _got = planner_router._plan_days_of(_goal, 7, BASE, 19 * 60)
        check("「%s」从今天排到截止日（%d 天，上限 7）" % (_goal, _exp), _got == _exp, str(_got))
    # 一次最多 7 天：模型写一个月容易漏天、也容易撞上读取超时。
    check("计划天数硬上限 7（显式要 30 天也只排 7 天）",
          planner_router.MAX_PLAN_DAYS == 7
          and planner_router._plan_days_of("排一个月的复习计划", 30, BASE, 19 * 60) == 7,
          str(planner_router._plan_days_of("排一个月的复习计划", 30, BASE, 19 * 60)))
    check("超过 7 天有兜底说明（截断不静悄悄）",
          "最多排 7 天" in planner_router.MAX_PLAN_NOTE
          and "接着排" in planner_router.MAX_PLAN_NOTE
          and planner_router._plan_days_of("12月31号之前复习完", 30, BASE, 19 * 60,
                                           limit=999) > 7,
          planner_router.MAX_PLAN_NOTE[:24])
    # 只写了考试当天那一块时，裁完就是空串 —— 出口必须兜住，否则前端白卡。
    _only_ev = (f"{_ev_day.year}年{_ev_day.month}月{_ev_day.day}日的学习计划如下：\n\n"
                "- 08:00-10:00：复习\n")
    check("裁剪后可能为空串（这是必须兜底的原因）",
          planner_router._drop_event_day(
              _only_ev, "这周五考试，帮我复习", BASE, BASE) == "")
    import inspect as _inspect
    _src_impl = _inspect.getsource(planner_router._plan_impl)
    _at = _src_impl.find("_drop_event_day(plan")
    check("裁剪之后紧跟「空计划改本地空档版」的兜底",
          _at >= 0 and "_local_plan(" in _src_impl[_at:_at + 700],
          _src_impl[_at:_at + 120].replace("\n", " ") if _at >= 0 else "找不到调用")

    # 同一天写两遍不算「天天都写」：`len(isos)` 会翻倍（3 天 → 6 条），
    #    正好撞上 n_days 的豁免，整份重复原样交付（实测「复盘，继续复盘」）。
    #    按天去重后，除第一处外都要改写 —— 包括同一天的第二处。
    from services.plan_review import diversify_copied_days as _dv2
    _dup = ("2026-11-16（周一）\n- 08:00-10:00：A\n"
            "2026-11-17（周二）\n- 08:00-10:00：B\n"
            "2026-11-18（周三）\n- 08:00-10:00：C\n"
            "2026-11-19（周四）\n- 08:00-10:00：复盘，继续复盘，列出还不会的部分\n"
            "- 18:00-20:00：复盘，继续复盘，列出还不会的部分\n"
            "2026-11-20（周五）\n- 08:00-10:00：复盘，继续复盘，列出还不会的部分\n"
            "- 18:00-20:00：复盘，继续复盘，列出还不会的部分\n")
    _dv_out = _dv2(_dup, BASE, ("换一类题型巩固", "整理错题", "回顾当天内容"))
    # 现象：「11月28号到30号复习高数」的周六上午
    #    08:00 与 10:00 两段一字不差 —— 按天统计时同一天的第二处永远改不到。
    _dup_same_day = ("**2026-11-28（周六）**\n"
                     "- 08:00-10:00 高数：过一遍本周要考的范围，标出不会的部分\n"
                     "- 10:00-12:00 高数：过一遍本周要考的范围，标出不会的部分\n"
                     "- 18:00-20:00 高数：做跨章节的大题\n\n"
                     "**2026-11-29（周日）**\n"
                     "- 08:00-10:00 高数：只做基础题，把前一天标出来的补上\n\n"
                     "**2026-11-30（周一）**\n"
                     "- 08:00-10:00 高数：挑最弱的一块集中攻\n")
    _sd_out = planner_router.diversify_copied_days(
        _dup_same_day, BASE, ("换一类题型巩固", "整理错题", "回顾当天内容"))
    check("同一天里写两遍，第二处也要改写",
          _sd_out.count("过一遍本周要考的范围") == 1,
          _sd_out.replace("\n", " | ")[:150])
    check("同一天写两遍不算「每日习惯」，仍要改写",
          _dv_out.count("复盘，继续复盘") == 1,
          _dv_out.replace("\n", " | ")[:160])

    # 降级计划（AI 超时那条路）自己也不许重复：模板池 20 条 + 每天整块错开
    #    3 个槽位。用 `(k-1+i-1)` 时相邻两天重叠 2 条 —— 6 天里同句出现 3 次。
    _lp = planner_router._local_plan([], "复习数据结构", 6, start=BASE)
    _lp_tasks = [l.split("：", 1)[-1].strip() for l in _lp.split("\n")
                 if re.match(r"^\s*[-·*]\s*\d{1,2}:\d{2}", l)]
    check("降级计划 6 天不许出现重复任务",
          len(_lp_tasks) - len(set(_lp_tasks)) <= 1,
          f"{len(_lp_tasks)} 段 / {len(set(_lp_tasks))} 种")

    # ------------------------------------------------------------
    print("\n⑥ 出口补科目 / 句尾光杆动词 / 作息目标")
    # ------------------------------------------------------------
    from services.study_agent import _tidy_line_tails, is_habit_goal, intent_of

    # 实测「每天学习两小时」：第一天写了「学习操作系统」
    #   第二天只剩「基础题」—— 判不出科目时按**前后两天一致**补。
    _ep = ("**2026-11-19（周四）**\n- 20:14-22:00：学习操作系统，先搭框架\n\n"
           "**2026-11-20（周五）**\n- 08:55-10:55：基础题\n\n"
           "**2026-11-21（周六）**\n- 08:00-10:00：学习操作系统，综合题练习\n")
    _ep2 = planner_router._echo_subjects(_ep, "每天学习两小时", [], BASE)
    check("漏了科目的那天按前后两天补上",
          "08:55-10:55：操作系统，基础题" in _ep2, _ep2.replace("\n", " | ")[:110])
    check("已经有科目的行不重复补",
          _ep2.count("操作系统，综合题") == 1 and "学习操作系统，综合" in _ep2)

    _ep3 = "**2026-11-20（周五）**\n- 08:55-10:55：基础题\n"
    check("判不出科目时原样留着（宁可少补，不可乱补）",
          planner_router._echo_subjects(_ep3, "每天学习两小时", [], BASE) == _ep3)
    _ep4 = "**2026-11-20（周五）**\n- 12:00-13:00：午餐\n- 08:55-10:55：基础题\n"
    _ep5 = planner_router._echo_subjects(_ep4, "复习英语", [], BASE)
    check("午餐行不补科目，只补学习行", "午餐" in _ep5 and "英语，基础题" in _ep5,
          _ep5.replace("\n", " | ")[:110])
    # 弱模型常见：前三天写科目，尾巴几天全忘 —— 相邻规则救不到最后一天。
    _ep6 = ("**2026-11-19（周四）**\n- 20:00-21:00：学习操作系统，搭框架\n\n"
            "**2026-11-20（周五）**\n- 20:00-21:00：学习操作系统，做基础题\n\n"
            "**2026-11-21（周六）**\n- 20:00-21:00：学习操作系统，做综合题\n\n"
            "**2026-11-22（周日）**\n- 20:00-21:00：基础题\n\n"
            "**2026-11-23（周一）**\n- 20:00-21:00：综合题\n")
    _ep7 = planner_router._echo_subjects(_ep6, "每天学习两小时", [], BASE)
    check("尾巴几天全漏科目时，按整份计划的主科目补",
          "操作系统，基础题" in _ep7 and "操作系统，综合题" in _ep7,
          _ep7.replace("\n", " | ")[:150])
    # 课表里的课程名（「人工智能导论」不在固定词表里）也必须算科目，
    # 否则会被补上一个错的：「操作系统，学习人工智能导论」。
    _ep8 = ("**2026-11-19（周四）**\n- 20:00-21:00：学习操作系统，搭框架\n\n"
            "**2026-11-20（周五）**\n- 20:00-21:00：学习人工智能导论，重做错题\n")
    _ep9 = planner_router._echo_subjects(_ep8, "每天学习两小时",
                                         [{"name": "人工智能导论"}], BASE)
    check("课表里的课程名也算科目（不往前补一个错的）",
          "操作系统，学习人工智能" not in _ep9, _ep9.replace("\n", " | ")[:120])
    # 报告类目标里，「论文/报告」前面那截不一定科目：「这周要写一篇三千字论文」
    #   剥成「要写一篇三千字」当科目时，出口补出来是「要写一篇三千字，撰写论文第一版」。
    check("报告类目标的科目不能是动作/字数（这周要写一篇三千字论文 → 不取）",
          not planner_router._goal_subject("这周要写一篇三千字论文", [])
          and planner_router._goal_subject("这周五要交操作系统实验报告", [])
          == "操作系统实验报告")
    # 现象：「月底要交实验报告」的兜底计划印出
    #   「月底，动手做实验报告，完成这一章内容」—— 「月底」被当成了科目。
    #   时间范围词和日期数字都必须剥干净，剥空了退回「实验报告」。
    for _g, _want in (("月底要交实验报告", "实验报告"),
                      ("12月31号之前交论文", "论文"),
                      ("下周一交实验报告", "实验报告"),
                      ("这学期末交课程设计", "课程设计")):
        check(f"报告类目标的科目不带时间词（{_g} → {_want}）",
              planner_router._goal_subject(_g, []) == _want,
              repr(planner_router._goal_subject(_g, [])))
    _ep10 = "**2026-11-20（周五）**\n- 08:00-10:00：撰写论文第一版\n"
    check("写论文的目标不会给任务行补一个「要写一篇三千字」",
          planner_router._echo_subjects(_ep10, "这周要写一篇三千字论文", [], BASE) == _ep10)

    check("句尾光杆动词被剪掉（完成内容 / 检查和 / 完成的修改）",
          _tidy_line_tails("- 动手做线代作业，完成内容") == "- 动手做线代作业。"
          and _tidy_line_tails("- 修改线代作业，检查和") == "- 修改线代作业。"
          and _tidy_line_tails("- 继续修改线代作业，完成的修改") == "- 继续修改线代作业。")
    check("删掉编造的章节号后剩的「完成至的内容」也剪掉",
          _tidy_line_tails("- 08:00-10:00：复习英语，完成至的内容") == "- 08:00-10:00：复习英语。")
    check("真任务尾巴不动（背单词 / 整体复习）",
          _tidy_line_tails("- 复习英语，背单词") == "- 复习英语，背单词"
          and _tidy_line_tails("- 检查线代作业，整体复习") == "- 检查线代作业，整体复习")

    from services.study_agent import _drop_phase_echo
    check("光杆阶段名不重复写两遍（基础题，只做基础题 → 只做基础题）",
          _drop_phase_echo("英语复习，基础题，只做基础题，把前一天补上")
          == "英语复习，只做基础题，把前一天补上")
    check("带动作的阶段名保留（综合题练习 / 做综合题）",
          _drop_phase_echo("学习操作系统，综合题练习") == "学习操作系统，综合题练习"
          and _drop_phase_echo("英语复习，综合题，做跨章节的大题")
          == "英语复习，综合题，做跨章节的大题")
    check("「基础题练习，只做基础题」也去重（练习后缀也认）",
          _drop_phase_echo("基础题练习，只做基础题，补上前一天的部分")
          == "只做基础题，补上前一天的部分")

    from services.study_agent import _drop_non_study_parts
    _np = _drop_non_study_parts(
        "2026-11-23（周一）：\n"
        "- 08:00-10:05：学习高等数学，学习体育（羽毛球）。\n"
        "- 18:00-20:00：体育（羽毛球），限时自测\n"
        "- 已有安排：08:10-08:55 体育（羽毛球）\n")
    check("「学习体育（羽毛球）」这类段被剪掉，课表事实不动",
          "学习高等数学。" in _np and "限时自测" not in _np
          and "已有安排：08:10-08:55 体育（羽毛球）" in _np,
          _np.replace("\n", " | ")[:150])
    check("科目在前的「体育（羽毛球）复习」整行删（是词序变了，不是没认出来）",
          _drop_non_study_parts(
              "- 10:00-11:00：体育（羽毛球）复习，重点复习动作要领") == ""
          and _drop_non_study_parts("- 08:00-10:00：体育复习") == "")
    check("「体育（羽毛球）- 基础题练习」只剪科目，不留「- 基础题」",
          _drop_non_study_parts(
              "- 08:55-09:55：体育（羽毛球）- 基础题练习，补前一天标出的部分")
          == "- 08:55-09:55：基础题练习，补前一天标出的部分")
    from services.study_agent import _strip_vague_parens
    check("「（这一章内容）」这种空括号删掉，真任务（这一章的习题）不动",
          _strip_vague_parens("- 08:55-10:55：写高数作业（这一章内容）")
          == "- 08:55-10:55：写高数作业"
          and _strip_vague_parens("- 08:55-10:55：写高数作业（这一章的习题）")
          == "- 08:55-10:55：写高数作业（这一章的习题）")
    from services.study_agent import _drop_sport_skill
    check("「整理羽毛球技巧」串进来的体育内容剪掉，真运动目标不动",
          _drop_sport_skill("- 08:55-09:55：操作系统，课后复习，整理羽毛球技巧")
          == "- 08:55-09:55：操作系统，课后复习"
          and _drop_sport_skill("- 08:00-09:00：打羽毛球") == "- 08:00-09:00：打羽毛球")
    check("「体育（羽毛球）课后，基础题练习」剪完不留一个「课后，」",
          _drop_non_study_parts("- 09:00-10:00：体育（羽毛球）课后，基础题练习")
          == "- 09:00-10:00：基础题练习")
    from services.study_agent import _strip_slot_label
    check("「上午自由时段：」这种时段名删掉，时间范围已经写了",
          _strip_slot_label("- 08:55-10:55 上午自由时段：限时自测，做一套模拟题")
          == "- 08:55-10:55 限时自测，做一套模拟题"
          and _strip_slot_label("- 18:00-20:00：自由时段") == ""
          and _strip_slot_label("- 08:00-10:00：上午复习高数")
          == "- 08:00-10:00：上午复习高数")
    check("「体育（羽毛球）后，基础题复习」只留后半句（那是时间标记，不是任务）",
          _drop_non_study_parts(
              "- 08:55-10:25：体育（羽毛球）后，基础题复习")
          == "- 08:55-10:25：基础题复习",
          _drop_non_study_parts("- 08:55-10:25：体育（羽毛球）后，基础题复习"))

    check("目标里的第二件事也不丢（数据结构 + 六级）",
          planner_router._goal_subjects(
              "期末数据结构冲90分，顺便把六级过了", []) == ["数据结构", "英语"],
          str(planner_router._goal_subjects(
              "期末数据结构冲90分，顺便把六级过了", [])))
    check("「六级」写成「英语」、「单词 / 背单词」算同一门",
          planner_router._goal_subjects("每天背50个单词", []) == ["背单词"]
          and planner_router._goal_subjects("这周想把线代作业写完", []) == ["线性代数"],
          str(planner_router._goal_subjects("每天背50个单词", [])))
    _multi = planner_router._local_plan(
        [], "期末数据结构冲90分，顺便把六级过了", 6, start=BASE)
    check("兜底计划按天轮换科目（不再十四天全是数据结构）",
          "数据结构：" in _multi and "英语：" in _multi,
          _multi.replace("\n", " | ")[:140])

    from services.plan_review import review_plan as _review
    _one = _review("2026-11-17（周二）：\n- 08:00-10:00：完成高数作业",
                   [], days=3, start=BASE, goal="帮我排这周的学习计划")
    _two = _review("2026-11-16（周一）：\n- 20:00-21:00：今晚先做一半\n"
                   "2026-11-17（周二）：\n- 08:00-10:00：做完剩下的",
                   [], days=3, start=BASE, goal="帮我排这周的学习计划")
    _dl = _review("2026-11-17（周二）：\n- 08:00-10:00：完成高数作业",
                  [], days=3, start=BASE, goal="明天要交高数作业")
    check("要 3 天只交明天一天 → 打回重排（今晚不能一个字没有）",
          _one[1] and any("只排了 1 天" in x for x in _one[0]), str(_one[0])[:90])
    check("从今天开始排的两天不误伤", not _two[1], str(_two[0])[:90])
    check("截止型目标只排截止日不算漏排（不白等一轮重排）", not _dl[1])

    _ps = planner_router._plan_start_of("明天要交高数作业，还没写")
    check("截止日不是排计划起点：明天要交 → 从今天排", _ps == _D.today(), str(_ps))

    from services.study_agent import _strip_rest_minutes
    check("休息行不和时间段打架（10:00-10:30：休息10分钟 → 休息）",
          _strip_rest_minutes("- 10:00-10:30：休息10分钟") == "- 10:00-10:30：休息"
          and _strip_rest_minutes("- 22:00-22:10：洗漱") == "- 22:00-22:10：洗漱")

    # ⑦ 出口碎句 / 空天 / 时段钟点 / 目标回声
    from services.study_agent import enforce_daily_cap, parse_daily_window, _strip_goal_echo
    _cap_plan = ("2026-11-19（周四）：\n"
                 "- 20:00-22:00：过一遍范围 —— 先把范围过一遍，标出不会的部分\n"
                 "2026-11-20（周五）：\n"
                 "- 08:00-10:00：补基础 —— 只做基础题，把前一天补上\n"
                 "- 13:00-14:00：整理今天的错题，写清错在哪一步\n")
    _capped = enforce_daily_cap(_cap_plan, 0.5)
    _loose = [ln for ln in _capped.split("\n")
              if ln.strip() and not re.search(r"\d{1,2}:\d{2}", ln)]
    check("压每日上限时不把任务剪成半句（「写清错在哪一步」不单独成行）",
          all(ln.strip().endswith("：") for ln in _loose), _capped.replace("\n", " | "))
    check("预算只有半小时时保留那 30 分钟，不砍成白纸",
          "20:00-20:30" in _capped and "写清错在哪一步" not in _capped)

    # 现象：出口天花板对 ≤1 小时不能加半小时余量。
    #   「每天复习高数一小时」若按 1.5 小时封顶，模型会交回 90 分钟（20:15-21:45）。
    from routers.planner import _daily_cap_hours
    check("每天半小时不加余量（否则半小时变一小时）",
          _daily_cap_hours(0.5) == 0.5, str(_daily_cap_hours(0.5)))
    check("每天一小时也不加余量（否则一小时变 90 分钟）",
          _daily_cap_hours(1.0) == 1.0, str(_daily_cap_hours(1.0)))
    check("每天两小时仍给半小时余量（容忍对齐课间）",
          _daily_cap_hours(2.0) == 2.5, str(_daily_cap_hours(2.0)))
    _one_hour = enforce_daily_cap("2026-11-19（周四）：\n"
                                  "- 20:15-21:45：复习高数，搭框架\n", 1.0)
    check("一小时目标把 90 分钟的段压到 60 分钟",
          "20:15-21:15" in _one_hour and "21:45" not in _one_hour, _one_hour)

    from services.plan_review import drop_empty_days
    _empty = "2026-11-19（周四）：\n2026-11-20（周五）：\n- 08:00-10:00：复习高数"
    check("只有日期标题的空天，标题也删掉",
          drop_empty_days(_empty, BASE) == "2026-11-20（周五）：\n- 08:00-10:00：复习高数",
          drop_empty_days(_empty, BASE).replace("\n", " | "))
    check("日期行自带任务的不算空天",
          drop_empty_days("2026-11-19（周四）：08:00-10:00 复习高数", BASE)
          == "2026-11-19（周四）：08:00-10:00 复习高数")
    # 现象：模型把日期写成「**（周五）：**」
    #   冒号后是「**」—— 非空，于是空标题留了下来（用户看到一天什么都没有）。
    check("冒号后只剩 Markdown 记号也算空天",
          drop_empty_days("**2026-11-19（周四）：**\n**2026-11-20（周五）：**\n"
                          "- 08:00-10:00：复习高数", BASE)
          == "**2026-11-20（周五）：**\n- 08:00-10:00：复习高数",
          drop_empty_days("**2026-11-19（周四）：**\n**2026-11-20（周五）：**\n"
                          "- 08:00-10:00：复习高数", BASE).replace("\n", " | "))

    _dw_cn = parse_daily_window("每天晚上九点到十点背单词")
    _dw_pm = parse_daily_window("每天下午两点半到四点半做数学")
    check("用户写死的钟点优先（晚上九点到十点 → 21:00-22:00）",
          bool(_dw_cn) and _dw_cn["from"] == "21:00" and _dw_cn["to"] == "22:00",
          str(_dw_cn))
    check("下午两点半 → 14:30（中文数字 + 半）",
          bool(_dw_pm) and _dw_pm["from"] == "14:30" and _dw_pm["to"] == "16:30",
          str(_dw_pm))

    check("目标原句被抄成任务前缀时剪掉（要写一篇三千字，继续撰写论文）",
          _strip_goal_echo("- 08:00-10:00：要写一篇三千字，继续撰写论文。",
                           "这周要写一篇三千字论文")
          == "- 08:00-10:00：继续撰写论文。")
    check("含科目的话不剪（复习英语不能被当成目标回声）",
          _strip_goal_echo("- 08:00-10:00：复习英语，做阅读", "这周复习英语")
          == "- 08:00-10:00：复习英语，做阅读")

    check("「帮我调整作息，早睡早起」判成排计划，不再回没看懂",
          is_habit_goal("帮我调整作息，早睡早起")
          and intent_of("帮我调整作息，早睡早起") == "plan")
    check("「怎么调整作息」也给具体作息表，不再回没看懂",
          intent_of("怎么调整作息") == "plan" and is_habit_goal("怎么调整作息"))
    check("「上午几点上课」不是作息目标（问的是全校作息）",
          not is_habit_goal("上午几点上课"))

    _hp = planner_router._habit_plan("帮我调整作息，早睡早起", 7, BASE)
    check("作息表每天固定起床点，入睡时间逐段提前",
          _hp.count("06:50 起床") == 7 and "23:30 上床" in _hp and "23:00 上床" in _hp,
          "%d 行" % len(_hp.split("\n")))
    check("作息表不排学习内容", "复习" not in _hp and "高数" not in _hp)
    check("目标里写了钟点就按用户的来",
          planner_router._habit_targets("想 22:30 前睡，7 点起") == (22 * 60 + 30, 7 * 60))

    # ⑧ 课表事实行 / 章节残留 / 每日时长 / 运动表
    _cap_fact = ("2026-11-19（周四）：\n"
                 "- 已有安排：14:00-14:45 操作系统\n"
                 "- 20:00-22:00：复习高数\n")
    _cf = enforce_daily_cap(_cap_fact, 0.5)
    check("压每日上限不裁「已有安排」课表行（45 分钟的课不能被剪成 30 分钟）",
          "已有安排：14:00-14:45 操作系统" in _cf and "20:00-20:30" in _cf,
          _cf.replace("\n", " | "))

    from services.study_agent import (strip_fake_progress, parse_daily_hours,
                                      is_sport_goal, _strip_class_marker,
                                      _fix_weekday, _norm_time_display)
    check("「高等数学课后，」这种时间标记剪掉，只留任务",
          _strip_class_marker("- 09:00-10:00：高等数学课后，复习操作系统错题")
          == "- 09:00-10:00：复习操作系统错题"
          and _strip_class_marker("- 课后作业，写完第 3 章")
          == "- 课后作业，写完第 3 章")
    check("全角时间的「课后」也认（08：55-10：55：课后，…）",
          _strip_class_marker("- 08：55-10：55：课后，重点练习这一章基础题")
          == "- 08：55-10：55：重点练习这一章基础题")
    check("日期行星期几按真实日期重算（11-20 是周五，不是周日）",
          _fix_weekday("2026年11月20日（周日）：") == "2026年11月20日（周五）："
          and _fix_weekday("2026-11-22（周二）：") == "2026-11-22（周日）："
          and _fix_weekday("2026-11-20（周五）：") == "2026-11-20（周五）：")
    check("全角时间归一成半角（前端时间列只认半角）",
          _norm_time_display("- 08：55－10：55：复习高数")
          == "- 08:55-10:55：复习高数"
          and _norm_time_display("- 第 3 天：08:00 起") == "- 第 3 天：08:00 起")
    _sf1 = strip_fake_progress("- 继续写论文，完成第 1 章节。", "这周要写一篇三千字论文")
    _sf2 = strip_fake_progress("- 修改论文，重点关注引言和第 2 章节。", "这周要写一篇三千字论文")
    check("「第 1 章节」不留「完成节」：换成「这一章」，编号删掉",
          _sf1.endswith("完成这一章。") and "第" not in _sf1, _sf1)
    check("删完章节号不留悬空的「和」", _sf2.endswith("引言。") and "和" not in _sf2, _sf2)

    # 章节号换成「这一章」之后，「重点复习这一章内容」是一句空话：
    #   只说复习这一章、没给做法。换成能照着做的动作。
    _sf3 = strip_fake_progress("- 14:45-15:45：操作系统复习，重点复习这一章内容",
                               "帮我排个复习计划")
    check("章节空话换成动作（不留「重点复习这一章内容」）",
          "把这一章的内容过一遍" in _sf3 and "这一章内容" not in _sf3, _sf3)
    _sf4 = strip_fake_progress("- 14:45-15:45：重点复习这一章内容", "帮我排个复习计划")
    check("整行只剩这一句也要换成动作，不能留一个光时段",
          "把这一章的内容过一遍" in _sf4 and _sf4.rstrip().endswith("标出没懂的"),
          _sf4)

    check("「每天运动一小时」「每天跑四十分钟」都算每日时长",
          parse_daily_hours("每天运动一小时") == 1
          and parse_daily_hours("每天跑四十分钟") == 0.67,
          "%s / %s" % (parse_daily_hours("每天运动一小时"),
                       parse_daily_hours("每天跑四十分钟")))

    check("运动目标认得出，问方法的不抢",
          is_sport_goal("我想每天跑步半小时") and is_sport_goal("每天运动一小时")
          and not is_sport_goal("怎么跑步不伤膝盖")
          and not is_sport_goal("想减肥，顺便复习高数"))

    _sp = planner_router._sport_plan("我想每天跑步半小时", 3, BASE, [])
    check("运动表每天一段，且不排学习内容（不出现「综合题」「错题」）",
          _sp.count("20:00-20:30") == 3 and "综合题" not in _sp and "错题" not in _sp,
          _sp.replace("\n", " | ")[:140])
    check("说了「早上跑步四十分钟」就排 07:00-07:40",
          "07:00-07:40" in planner_router._sport_plan("每天早上跑步四十分钟", 1, BASE, []))
    check("背单词兜底动作 7 天内不重复（至少 7 条）",
          len(planner_router._FALLBACK_WORDS) >= 7,
          str(len(planner_router._FALLBACK_WORDS)))
    check("背单词目标排成应试卷（科目对、动作不对）也认得出",
          planner_router._words_plan_off(
              "- 21:00-22:00：背单词，搭框架，标出不会的部分\n"
              "- 21:00-22:00：背单词，基础题，补上不会的部分\n"
              "- 21:00-22:00：背单词，专项突破\n"
              "- 21:00-22:00：背单词，综合题，做跨章节的大题")
          and not planner_router._words_plan_off(
              "- 21:00-22:00：背单词：遮住中文抽查前面背过的，忘了的重新记"))

    print()
    if failed:
        print(f"[ FAIL ] {passed} 通过 / {len(failed)} 失败")
        for n in failed:
            print(f"   - {n}")
        return 1
    print(f"[ OK ] {passed} 项全部通过")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        try:
            _TMP_DB.unlink(missing_ok=True)
        except Exception:
            pass
