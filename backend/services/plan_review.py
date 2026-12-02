"""计划出口质检：一份「七天同一套」的计划，等于没排。

## 这个文件在治什么

输入「期末数据结构冲 90 分，顺便把六级过了」，模型交回来的是：

```
（周一）：
- 09:45-11:45 数据结构：复习数据结构
- 14:00-16:00 英语六级：完成阅读理解题
（周二）：
- 08:00-10:00 英语六级：完成20道听力题
- 14:00-16:00 数据结构：复习数据结构
…
```

七天、每天两段、时间几乎一样、任务就是「复习数据结构」四个字。提示词里
「写明学哪一章、做哪类题」写得清清楚楚，模型仍然这么交 —— 因为**它没有
"这一份能不能照着做"的判断力**，只有"生成完了"的感觉。

`fix_class_conflicts` 这一层已经在管**算术**（不排进课堂、不超时长）。
但「七天一模一样」「写的是占位不是内容」这两件事，算术管不了、提示词也管不住，
所以放在出口做一次**结构检查**：查出问题就带着具体缺陷重排一次（见 planner.py）。
只重排一次，不管有没有改好都收手 —— 无限重试只会让人等更久。

## 为什么判据是「逐字重复」而不是「语义重复」

只有逐字一样才能断定它没在推进：模型偷懒时是**复制粘贴**，不是换个说法。
反过来，「复习数据结构（第 3 章）」和「（第 4 章）」看着像，其实是两天的不同内容，
绝不能算重复 —— 判宽了会把一份正常的计划打回去重排，白白多等二十秒。
"""

from __future__ import annotations

import re
import math
from datetime import date as _date, datetime

from .study_agent import _day_mark, _SLOT_ANY, _minutes, _hhmm, _norm_time_punct

# 占位式任务：排了位置，没写内容。
#
# 只收「完全没有信息量」的说法。像「复习错题」「整理笔记」这种是**具体动作**，
#    不在表里 —— 判宽了会逼模型把好好的计划改成另大量空话。
# 占位词**带尾巴也算占位**：「自由学习 - 复习六级」
#    「自由活动（休息或处理其他事务）」—— 占位词打头，后面拖什么都还是占位；
#    只认整行时，拖个尾巴就漏了。尾巴前必须是分隔符：免得误伤
#    「自主学习能力」这种正常搭配（"能"不是分隔符，不会命中）。
_PLACEHOLDER = re.compile(
    r"^(?:自由|自行|灵活|机动|自主)(?:学习|复习|安排|活动|时间|支配|调整|发挥)"
    r"(?:[\s，,。；;：:、\-–—（(].*)?$"
    r"|复习内容|学习内容|自由学习|自由活动|自行安排|灵活安排"
    r"|^机动(?:时间)?$|^自习$|^自习时间$|^学习时间$|^复习时间$"
    r"|^自由支配$|^按计划(?:学习|执行)?$|^继续学习$|^学习$|^复习$"
)

# 节奏表里的伪差异：「（第 2 轮：比上一轮难一档）」是 `_pace_note` 发给模型的
# 推进提示，模型把它原样抄进任务行 —— 两天的任务逐字相同，只差这个后缀。
# 判重复前必须剥掉，否则「七天同一套」披一层皮就过关。
_ROUND_SUFFIX = re.compile(r"[（(]\s*第\s*\d+\s*轮[：:][^）)]*[）)]\s*$")

# 占位头的**行内**形态：占位词 + 分隔符 + 真内容（「自由学习，复习操作系统」）。
_PH_HEAD = re.compile(
    r"(?:(?:自由|自行|灵活|机动|自主)(?:学习|复习|安排|活动|时间|支配|调整|发挥)"
    r"|复习内容|学习内容)"
    r"(?=[\s，,。；;：:、\-–—（(])")
# 占位词夹在**行中间**：「高数复习，自由复习，巩固本周所学内容」（
# 实测）、「高数复习，学习内容」（实测，一天 8 处）。行首那道（_PH_HEAD）
# 够不着它们 —— 前面有「高数复习，」挡着。
# 两边都必须是分隔符（或到行尾）：左边挡住「先自由复习」（那是正常叙述），
#   右边挡住「自主学习能力」（"能"不是分隔符，不会命中）。
_PH_INLINE = re.compile(
    r"(?<=[\s，,。；;：:、\-–—（(])"
    r"(?:(?:自由|自行|灵活|机动|自主)(?:学习|复习|安排|活动|时间|支配|调整|发挥)"
    r"|复习内容|学习内容)"
    r"(?=$|[\s，,。；;：:、\-–—（(）)])")
# 摘掉占位词后可能留下连续分隔符（「复习，巩固」「英语：背单词」）：
# 连续两个以上收成**最强**的那一个（冒号 > 句号 > 分号 > 原样取首个）。
_SEP_RUN = re.compile(r"[，,、；;：:]{2,}")
# 摘掉括号里的占位词后可能留下空壳：「英语（自由复习）」→「英语（）」
_EMPTY_PAREN = re.compile(r"[（(]\s*[）)]")


def _norm_seps(s: str) -> str:
    """把摘词后残留的分隔符串收成一个。"""
    def pick(m: "re.Match") -> str:
        run = m.group(0)
        if len(run) == 1:
            return run
        for ch in "：。；":
            if ch in run:
                return ch
        return run[0]
    return _SEP_RUN.sub(pick, s)
# 占位头后面拖的括号里只有休息类字眼 → 这行本来就是「休息」，不修剪
_PH_REST_TAIL = re.compile(
    r"^[（(]\s*(?:休息|放松|午休|小憩|处理其他事务|其他事务)"
    r"(?:[和与或、,，及]\s*(?:休息|放松|午休|处理其他事务|其他事务))*\s*[）)]$")

# 顿饭 / 睡觉只可能落在特定时段：「16:40-17:55 午餐及休息」
# 谁看了都知道是错的。带具体饭名的行，起始钟点落在窗口外就整行删掉；
# 泛泛的「休息 / 放松」任何时段都合理，不动。
_REST_WINDOW = (
    (re.compile(r"午餐|午饭|午休|午睡"), 10 * 60 + 30, 14 * 60 + 30),
    (re.compile(r"晚餐|晚饭"), 16 * 60 + 30, 20 * 60 + 30),
    (re.compile(r"早餐|早饭"), 5 * 60, 9 * 60 + 30),
    (re.compile(r"睡觉|洗漱"), 20 * 60 + 30, 26 * 60),
)


def _rest_out_of_place(text: str, start_min: int) -> bool:
    for pat, lo, hi in _REST_WINDOW:
        if pat.search(text):
            return not (lo <= start_min < hi)
    return False

# 吃饭 / 睡觉 / 休息：可以出现在计划里，但**不算今天的学习安排**。
# 「12:00-13:00 午餐和休息」每天照抄一遍，看着有两条，实际只排了一条。
_REST_ONLY = re.compile(
    r"^(?:自由)?(?:午餐|午饭|晚餐|晚饭|早餐|早饭|吃饭|午休|午睡|休息|小憩|洗漱|睡觉|"
    r"喝茶|散步|放松|洗澡)[和与、,，及]?(?:休息|放松|午休)?$"
)

# 「去上课」这类行：可以出现在计划里（提醒上课是有用的），但**不算学习安排**。
_CLASS_ONLY = re.compile(r"上课\s*$|去上课\s*$")

# 真正的休息 / 机动：整份计划里一处都没有，就是"排满七天"。
_HAS_REST = re.compile(r"休息|放松|散步|机动|留白|不安排|自由活动|运动|放空")

# 行首装饰（列表符号、引用符、加粗记号）
_LEAD = re.compile(r"^[\s>*#·•\-–—]+")

_LIST_MARK = re.compile(r"^\s*(?:[-·*•]|\d+[.、)])\s*")


# 「再次搭建知识框架」只是前一句加了个"再次"：判重前必须剥掉，否则复制粘贴
# 披一层皮就过关（和 `_ROUND_SUFFIX` 同一类问题，实测）。
_AGAIN_PREFIX = re.compile(r"^(?:再次|重新|又一次)\s*")

# 「高等数学课后，复习…」：时间标记，不是任务（实测上还常和课表对不上）。
# 判重前先剥掉，不然同一句任务只因为前缀不同就判不出来。与
# `study_agent._CLASS_MARKER` 同一口径，但这里只需要拿到正文。
_CLASS_MARK = re.compile(
    r"^(?:[\u4e00-\u9fa5A-Za-z]{0,8})课后\s*[，,]\s*")


def _clean_task(raw: str) -> str:
    """把一行里「几点到几点」和装饰符去掉，只留"做什么"。"""
    t = _SLOT_ANY.sub("", raw or "")
    t = _LIST_MARK.sub("", t)
    t = _LEAD.sub("", t)
    # 日期行本身：）不是任务
    t = re.sub(r"\d{4}\s*[-/年]\s*\d{1,2}\s*[-/月]\s*\d{1,2}\s*[日号]?", "", t)
    t = re.sub(r"^[（(]?周[一二三四五六日天][）)]?\s*[：:]?", "", t)
    # 节奏表的轮次后缀是提示词的回声，不是内容 —— 判重/判占位前先剥掉
    t = _ROUND_SUFFIX.sub("", t)
    t = _CLASS_MARK.sub("", t)
    t = _AGAIN_PREFIX.sub("", t)
    t = t.strip(" ：:，,。.、-—|")
    return t


def _collect(plan: str, base: _date) -> tuple[dict, int]:
    """按天收集任务，返回 ({iso: [(文本, 起始分钟, 结束分钟)]}, 识别到的天数)。

    `起始/结束分钟` 可能为 None（那一行没写时间），后面的"段数"统计会把它们算进来。
    """
    days: dict = {}
    cur = None
    last_hit: dict = {}
    order: list = []
    for raw in (plan or "").split("\n"):
        raw = _norm_time_punct(raw)
        d, wd = _day_mark(raw, base, last_hit)
        if d is not None:
            cur = d.isoformat()
            if wd is not None:
                last_hit[wd] = d
            if cur not in days:
                days[cur] = []
                order.append(cur)
            # 日期行自己也可能带一条任务（「（周一）：09:00-11:00 复习高数」），
            #   所以这里不 continue，继续往下取时段。
        if cur is None:
            continue
        m = _SLOT_ANY.search(raw)
        if not m:
            continue
        text = _clean_task(raw)
        if not text:
            continue
        s = int(m.group(1)) * 60 + int(m.group(2))
        e = int(m.group(3)) * 60 + int(m.group(4))
        days[cur].append((text, s, e))
    return days, len(order)


def _core_subject(name: str) -> str:
    """课名去掉括号里的修饰：「体育（羽毛球）」->「体育」。"""
    return re.sub(r"[（(][^）)]*[）)]", "", name or "").strip()


def repair_placeholder_heads(plan: str) -> str:
    """把「占位头 + 真内容」的条目就地剪成真内容。

    ## 为什么不交给重排

    「考研怎么准备」的最终输出里有 12 条「自由学习，复习操作系统」——
    逗号后面**本来就是任务**。这类行重排一次救不回来（弱模型重排还是这副
    样子，用户白等 40 秒），而剪掉占位头就是一行合格的条目，零成本。

    规则：
    · 只动**带时段的条目行**，正文一概不碰；
    · 剪掉占位头后还剩真内容（不是另一个占位、不是纯休息）才剪；
    · 拖的括号里只有休息类字眼（「自由活动（休息或处理其他事务）」）不剪 ——
      那行本来就留给占位判定去打回；
    · 剪完什么都不剩的纯占位行不动（周末留白合法，工作日的留给重排）；
    · 占位词夹在行中间（「高数复习，自由复习，巩固…」）只摘占位词本身 ——
      两边都是任务，重排一次不值当，摘掉中间那三个字就是干净的一行；
    · 顿饭/睡觉落在不可能的钟点（「16:40 午餐及休息」）整行删 ——
      它不在窗口里就不是那顿饭，留着只会让人当真。
    """
    out: list[str] = []
    for line in (plan or "").split("\n"):
        m = _SLOT_ANY.search(line or "")
        if not m:
            out.append(line)
            continue
        text = _clean_task(line)
        if not text:
            out.append(line)
            continue
        if _REST_ONLY.match(text):
            start_min = int(m.group(1)) * 60 + int(m.group(2))
            if _rest_out_of_place(text, start_min):
                continue                     # 错位的顿饭行，删掉
            out.append(line)
            continue
        orig = text
        # ① 行首占位头：剪掉，留下真内容
        if _PH_HEAD.match(text) and not _REST_ONLY.match(text):
            rest = _PH_HEAD.sub("", text, count=1).strip(" ：:，,。.、-—|")
            if _PH_REST_TAIL.match(rest):
                rest = ""                    # 拖的只是休息字眼 → 不修剪
            elif rest and _REST_ONLY.match(rest):
                # 「自由学习，午餐休息」→「午餐休息」：
                #   占位头后面跟的是饭点，整行本来就是休息，不是学习。
                #   留着「自由学习，午餐休息」既打不了卡也读不通。
                _start = int(m.group(1)) * 60 + int(m.group(2))
                if _rest_out_of_place(rest, _start):
                    continue                 # 16:45 的「晚餐」—— 错位，整行删
                text = rest
                rest = ""
            elif len(rest) >= 2 and rest[0] in "（(" and rest[-1] in "）)":
                rest = rest[1:-1].strip(" ：:，,。.、-—|")   # 「（复习高数）」
            if rest and not _PLACEHOLDER.match(rest) \
                    and not _REST_ONLY.match(rest) and len(rest) >= 2:
                text = rest
        # ② 行中 / 行尾占位词：摘词本身，剩下的就是正常条目。
        #    行首剪完的尾巴里可能还藏着一个（「自由学习，背单词，自由复习」），
        #    所以这里无条件再扫一遍；「拖的只是休息字眼」的整行是占位
        #    （留给占位判定打回），它被 _PLACEHOLDER 前缀锚定 —— 一起挡掉。
        if not _PLACEHOLDER.match(text) and not _REST_ONLY.match(text):
            trimmed = _norm_seps(_EMPTY_PAREN.sub("", _PH_INLINE.sub("", text)))
            trimmed = trimmed.strip(" ：:，,、-—|")
            if trimmed != orig and len(trimmed) >= 2 \
                    and not _PLACEHOLDER.match(trimmed) \
                    and not _REST_ONLY.match(trimmed) \
                    and trimmed[0] not in "（(":
                text = trimmed
        if text != orig:
            line = line[:m.end()].rstrip() + "：" + text
        out.append(line)
    return "\n".join(out)


# 同一短语紧邻重复：「基础题，做基础题」「基础题 - 只做基础题」。
# 模型把节奏词既当标题又写回正文，读起来像在凑字数。
#   允许前面带一段前缀（「数据结构，基础题 - 只做基础题」里的「数据结构，」）；
#   后半必须与前一个短语**逐字相同** —— 只有真的重复才动，判宽了会削坏好句子。
_ECHO_PAIR = re.compile(
    r"^(.*?)([^，,：:]{2,10})\s*(?:[，,]|[-–—])\s*"
    r"(?:只|继续|接着|再)?\s*(?:只\s*)?"
    r"(?:做|看|写|过|复习|刷|练)?\s*\2(?=[，,。；;]|$)"
)
# 整行只有这一组重复时，留后半截更完整（「基础题，继续做基础题」→「继续做基础题」）
_ECHO_ONLY = re.compile(
    r"^([^，,：:]{2,10})[，,]\s*((?:继续|接着|再)\s*"
    r"(?:做|看|写|过|复习|刷|练)\s*\1)$"
)


def _strip_echo_once(text: str) -> str:
    m = _ECHO_ONLY.match(text)
    if m:
        return m.group(2).strip(" ：:，,。.、-—|")
    return _ECHO_PAIR.sub(r"\1\2", text, count=1)


def strip_echo_phrases(plan: str) -> str:
    """删掉任务行里「A，做A」这种自我重复。

    一份七天计划里会出现「基础题，做基础题，补上前一天标出来的部分」、
    「重做错题，只重做错题」—— 节奏词被当成标题，又原样写回正文，
    读起来像在凑字数。这类句子质检的逐字判重抓不到（前后两截不一样），
    只能在这一层削掉。

    只动**同一短语紧邻重复**这一种：判宽了会误伤「复盘，合上讲义过一遍」
    这种完全正常的写法。两条替换都不补内容，只去掉多余的那一截。
    """
    out: list[str] = []
    for line in (plan or "").split("\n"):
        m = _SLOT_ANY.search(line or "")
        if not m:
            out.append(line)
            continue
        text = _clean_task(line)
        if not text:
            out.append(line)
            continue
        fixed = _strip_echo_once(text)
        if fixed != text and len(fixed) >= 2:
            out.append(line[:m.end()].rstrip() + "：" + fixed)
        else:
            out.append(line)
    return "\n".join(out)


def _subject_alias(names: list) -> dict:
    """课名 -> 这份计划里算作它的所有写法（全名 + 两字后缀）。

    为什么要后缀：「大学英语」这门课，模型写计划时一律写成「英语：做阅读」。
      只认全名的话这一行根本数不进来，跑题就漏了。
    后缀必须**独一份**才认：多门课共享的两字尾巴（同一学期两门「课程设计」）
      不认，否则一句话把两门课一起点亮，判据就失效了。
    """
    cores = {_core_subject(n) for n in (names or []) if len(_core_subject(n)) >= 2}
    alias: dict = {}
    for c in cores:
        keys = {c}
        if len(c) >= 4:
            tail = c[-2:]
            if sum(1 for x in cores if tail in x) == 1:
                keys.add(tail)
        alias[c] = keys
    return alias


def _subjects_in(text: str, alias: dict) -> set:
    """这一行里提到了哪几门课。

    只认**子串**，不用 `course_name_in` 那套子序列判据 ——
      那个是给整句问句用的，扫「09:00-11:00 计算机网络：第 2 章」这种短行太松，
      几乎每行都能和某门课对上，扫出来的"跑题"全是假的。
    """
    t = text or ""
    return {c for c, keys in alias.items() if any(k in t for k in keys)}


def _course_minutes(courses: list, day_iso: str) -> int:
    """当天已有的课占了多少分钟（只用来判断"这天到底有多少可排时间"）。"""
    total = 0
    for c in courses or []:
        if (c.get("date") or "") != day_iso:
            continue
        s, e = _minutes(c.get("start")), _minutes(c.get("end"))
        if 0 <= s < e:
            total += e - s
    return total


# 用户自己说了「简单点 / 只要大纲」时，不要拿「每天段数太少」去烦用户。
_WANT_LIGHT = re.compile(r"简单|精简|粗略|大纲|重点就|别太细|不要太细|一条就够|只列")

# 「这周 / 下周 / 这个月」是**范围**，不是天数：周五晚上说「这周」，
# 剩下的本来就只有两三天。天数不够的那种判据必须跳过这类目标，
# 否则会逼模型把安排排到下个月去。
_WEEK_SCOPE = re.compile(r"这周|本周|下周|这个?星期|下个?星期|周末|本月|这个月|下个月")
_DEADLINE_GOAL = re.compile(
    r"要交|还没写|没写|截止|deadline|ddl|交作业|赶|"
    # 「12月31号之前复习完」「下周一交实验报告」——都是**截止型**：
    #   从今天排到那一天（含当天），不是"从那天开始排一天"。
    #   不认这些说法时，这两句都被当成"某天有一件事"，计划只剩截止日一天。
    r"之前|以前|"
    # 「周五前交报告」「5 号前复习完」：只有"前"、没有"之前"。
    #   不认这个说法，计划会从周五当天开始排一天。
    #   只认"日期 + 前"：「考前」「饭前」这种没有日期的"前"不算。
    r"(?:\d{1,2}\s*[号日]|周[一二三四五六日天]|星期[一二三四五六日天]|"
    r"明天|后天|今天)\s*之?前|"
    r"交[\u4e00-\u9fa5]{0,4}(?:报告|论文|作业|材料|申请|表)"
)


def review_plan(plan: str, courses: list = None, days: int = 7,
                start: _date | None = None, goal: str = "",
                now_min: int | None = None) -> tuple[list[str], bool]:
    """检查一份计划，返回 `(问题清单, 是否必须重排)`。

    问题清单是**给人看的人话**（也是给模型看的）：不说"重复率 0.71"，
    说"『复习数据结构』在 7 天里出现了 6 天"。

    `必须重排` 只被两类硬伤触发 —— 占位、逐字重复。这两类说明"这份东西照着做不了"。
    「排太满」「某天太薄」只记进清单，不单独触发重排：它们更像是偏好，
    用户明说「松一点」比自己推断松紧程度更准。
    """
    issues: list[str] = []
    base = start or _date.today()
    per_day, n_days = _collect(plan, base)

    # 没有两天以上的日期行 -> 这多半不是"一份分天计划"（可能是反问、查询结果、
    # 或用户自己给了时间配方的一小段），不判。
    if n_days < 2 or not per_day:
        # 例外：要的是好几天、却只交了一天，而且交的**不是今天** —— 这是漏排。
        #   实测：「帮我排这周的计划」只给一天，今晚该动手的时间一个字没有。
        #   截止型目标（「明天要交…」）不在此列：就剩那一天，只排那天是对的
        #      （连试两轮模型都只写截止日，多余的重排只是白等二十秒）。
        if (per_day and days and days >= 2
                and base.isoformat() not in per_day
                and not re.search(r"要交|还没写|没写|截止|deadline|交作业",
                                  goal or "")):
            return (["只排了 1 天，要求的是 %d 天 —— 从**今天**开始逐日排，"
                     "今天哪怕只剩一小时也要排上。" % days], True)
        return [], False

    must_redo = False

    # ---- ⓪ 天数不够：要 3 天只交 2 天，缺的那天是漏排 ----
    # 实测：「帮我排接下来三天的复习计划」只交了 11-21、11-22 两天。
    #   旧判据只在**恰好一天**时触发（`n_days < 2`，见上面那段），两天就漏过去了。
    #   「这周」这类范围不判（见 `_WEEK_SCOPE`）：周五晚上问这周，剩两天是对的。
    #   只记一条，不要和后面"某天太薄"叠着罚 —— 用户看到的是同一件事。
    if (days and days >= 3 and n_days >= 2 and n_days < days
            and not _WEEK_SCOPE.search(goal or "")
            and not _DEADLINE_GOAL.search(goal or "")):
        must_redo = True
        issues.append("只排了 %d 天，要求的是 %d 天 —— 缺的那几天也要逐日排上。"
                      % (n_days, days))

    # ---- ① 占位：写了位置，没写内容 ----
    # 周末的「自由安排」不算占位：那是**故意留白**，一周排满七天才是问题。
    #   工作日写「自由安排」才是拿空话占位（那天本该有具体内容）。
    _FREEDOM = re.compile(r"^(?:自由|自行|灵活)(?:安排|活动|支配|时间|学习)?$")
    placeholders: list[str] = []
    for iso in per_day:
        try:
            weekend = _date.fromisoformat(iso).weekday() >= 5
        except ValueError:
            weekend = False
        for text, _s, _e in per_day[iso]:
            if weekend and _FREEDOM.match(text):
                continue
            if _PLACEHOLDER.match(text) and text not in placeholders:
                placeholders.append(text)
    if placeholders:
        must_redo = True
        shown = "、".join("「%s」" % t for t in placeholders[:3])
        issues.append(
            "有 %d 处是占位（%s），没写学什么、做什么 —— 这种条目照着做不了。"
            % (len(placeholders), shown))

    # ---- ② 逐字重复：同一条任务横跨多天 ----
    # 吃饭/休息行不进这个统计。「12:00-13:00 午餐和休息」每天都有是**正常**的，
    #    把它当成"每天同一套"会去重排一份本来说明得很清楚的计划。
    seen: dict = {}
    for iso in per_day:
        for text, _s, _e in per_day[iso]:
            if _REST_ONLY.match(text) or _PLACEHOLDER.match(text):
                continue
            # 习惯类（背单词 / 跑步 / 早睡）与极短条目**每天同一句是应该的**。
            #   `diversify_copied_days` 里有同样的豁免；这里不豁免的话，
            #   「每天背 50 个单词」会被判成「七天同一套」并白跑一轮重排
            #   。
            if _HABIT_TASK.search(text) or len(text) <= 8:
                continue
            seen.setdefault(text, set()).add(iso)
    if seen:
        text, day_set = max(seen.items(), key=lambda kv: len(kv[1]))
        span = len(day_set)
        # 七天里出现五天以上（不足七天时按 60% 取整，至少 3 天）就算"同一套"
        limit = max(3, math.ceil(n_days * 0.6)) if n_days <= 7 else max(3, math.ceil(n_days * 0.5))
        if span >= limit:
            must_redo = True
            issues.append(
                "「%s」这一条在 %d 天里出现了 %d 次 —— 每天都是同一套，"
                "看不出这几天在往前推进。" % (text, n_days, span))
        # 相邻两天的任务集合完全一样（换汤不换药也逃不掉：这里比的是原文）
        same_pairs = 0
        isos = list(per_day)
        for i in range(1, len(isos)):
            # 只比**真任务**：周末两天都写「自由安排」是留白，不是复制
            #   （占位另有专门判定，不要在这里重复罚）。
            a = {t for t, _s, _e in per_day[isos[i - 1]]
                 if not _REST_ONLY.match(t) and not _PLACEHOLDER.match(t)}
            b = {t for t, _s, _e in per_day[isos[i]]
                 if not _REST_ONLY.match(t) and not _PLACEHOLDER.match(t)}
            if a and a == b:
                same_pairs += 1
        # 门槛从「≥2 对」降到「≥3 天的计划里 1 对就够」：五份实测
        #   输出（过六级 / 高数期中 ×3 / 考研）全是**只有一对**相邻两天四段逐字
        #   相同 —— 两天的门槛一次都没拦住，用户拿到的就是复制粘贴。
        #   两天计划不在此列：「周末两天都复习高数」是用户自己那么说的，不该改。
        if (same_pairs >= 2 and span < limit) \
                or (same_pairs >= 1 and len(per_day) >= 3 and span < limit):
            must_redo = True
            issues.append(
                "有 %d 天的安排和前一天**逐字相同**，整份计划像是复制出来的。" % same_pairs)
        # 间歇复制：同一条任务隔了 ≥2 天又**逐字重现**（实测
        #   「帮我准备考研」七天里 11-23~25 把前三天整段搬来 —— 隔 4 天，
        #   相邻判定与「骨架复写 ≤2 种排法」都够不着）。
        #   天天都有的任务（出现天数够到上面那条的 limit）是日常循环，不算；
        #   「出现两天、中间空着几天再出现」才是复制。
        _day_idx = {iso: i for i, iso in enumerate(per_day)}
        _copy_dups: list[str] = []
        for _t, _ds in seen.items():
            _idxs = sorted(_day_idx[_d] for _d in _ds if _d in _day_idx)
            if len(_idxs) >= limit:
                continue
            if any(b - a >= 2 for a, b in zip(_idxs, _idxs[1:])):
                _copy_dups.append(_t)
        if _copy_dups:
            must_redo = True
            _shown = "、".join("「%s」" % t[:14] for t in _copy_dups[:3])
            issues.append(
                "%d 条任务隔了几天又**原样出现**（%s）—— 像是把前面的安排复制过来凑数，"
                "后一天应该接着前一天往前走。" % (len(_copy_dups), _shown))

    # ---- ②.3 骨架复写：整份计划是同一两天翻来覆去 ----
    # 实测，「过六级」七天四段：奇数天一套、偶数天另一套
    #   偶数天只是把同样的动作加上「（第 2 轮：比上一轮难一档）」。
    #   单条任务最多跨 3 天，够不到上面跨天门槛（≥5 天）；相邻两天的集合
    #   又不相同 —— 两条旧判据同时漏。轮次后缀剥掉后换成看**整体形状**：
    #   ≥4 天的计划，每天的真任务集合归一后只剩 ≤2 种不同的"一天"，
    #   就是一份模板在轮着抄 —— 没有任何推进。
    real_sets = []
    for iso in per_day:
        _ts = {t for t, _s, _e in per_day[iso]
               if not _REST_ONLY.match(t) and not _PLACEHOLDER.match(t)
               and not _CLASS_ONLY.search(t)}
        if _ts:
            real_sets.append(frozenset(_ts))
    if len(real_sets) >= 4 and len(set(real_sets)) <= 2:
        must_redo = True
        issues.append(
            "%d 天的计划翻来覆去只有 %d 种排法（换汤不换药），"
            "看不出这几天在往前推进。"
            % (len(real_sets), len(set(real_sets))))

    # ---- ②.5 同一天里同一条重复 ----
    # 上面那条看的是"七天一个样"，这条看的是"一天里凑数"：
    #   实测，一天四段里「数据结构综合题」写了三遍 —— 跨天去重完全看不出来
    #   （每天换的是别的条目），但用户一眼就知道是填数。
    #   判据仍用逐字相等（理由同文件头：模型偷懒是复制粘贴，不会换个说法偷懒）。
    # 门槛比跨天那条严：同一天里重复两次是**正常**的（早上整理一遍错题、晚上再过一遍），
    #   所以要么三次以上，要么一天总共两段还写成同一句（那就是整天只有一句话）。
    dup_same_day: list[str] = []
    for iso in per_day:
        real = [t for t, _s, _e in per_day[iso]
                if not _REST_ONLY.match(t) and not _PLACEHOLDER.match(t)
                and not _CLASS_ONLY.search(t)]
        if len(real) < 2:
            continue
        top, n = max(((t, real.count(t)) for t in set(real)), key=lambda kv: kv[1])
        if n >= 3 or (n >= 2 and n == len(real)):
            dup_same_day.append("%s 的「%s」写了 %d 遍" % (iso, top[:14], n))
    if dup_same_day:
        must_redo = True
        issues.append("同一天里同一条重复凑数：%s。一天之内也不许把一句话换着位置抄。"
                      % "；".join(dup_same_day[:2]))

    # ---- ②.7 跑题：点名一门课，却把别的课排了进来 ----
    # 实测：「期末数据结构冲 90 分」，七天里五天在复习计算机网络
    #   操作系统、高等数学、英语，数据结构只占三天 —— 等于没听懂目标。
    #   提示词写了"只排点名的那门"，模型仍会掺 1~2 条；掺到这个比例就是跑题。
    # 只在**能确定目标科目**时才判：句子里没点课名（「期末复习」「这周怎么安排」）
    #   就不该有目标科目，硬判会把正常的全面复习计划打回去白等一轮。
    # 「去上课」那几行不算：那门课是用户真的要上，不是计划跑题。
    alias = _subject_alias([(c or {}).get("name") for c in (courses or [])])
    goal_subjects = {c for c, keys in alias.items()
                     if any(k in (goal or "") for k in keys)}
    if goal_subjects:
        off: list[str] = []
        total = 0
        for iso in per_day:
            for text, _s, _e in per_day[iso]:
                if _REST_ONLY.match(text) or _PLACEHOLDER.match(text) \
                        or _CLASS_ONLY.search(text):
                    continue
                total += 1
                subs = _subjects_in(text, alias)
                if subs and not (subs & goal_subjects):
                    off.append(text)
        # 至少两段、且占到三分之一：一两段旁听性质的（顺便背个单词）不算跑题
        # 重排一次要等一分钟，不能为一条无关紧要的行去花。
        if total >= 3 and len(off) >= 2 and len(off) * 3 >= total:
            must_redo = True
            issues.append(
                "目标是「%s」，但有 %d/%d 段排的是别的课（%s）—— 跑题了。"
                % ("、".join(sorted(goal_subjects)), len(off), total,
                   "、".join(sorted({t[:12] for t in off})[:3])))

    # ---- ③ 每天有没有真任务 ----
    # 「只排一段」只在**那段还很短**时才算问题：周末只留一段 90 分钟的自测、
    #   剩下时间休息，是好事，不是偷懒。判宽了会把好计划打回去重排。
    thin_days: list[str] = []
    empty_days: list[str] = []
    light = bool(_WANT_LIGHT.search(goal or ""))
    for iso in per_day:
        real = [(t, s, e) for (t, s, e) in per_day[iso]
                if not _REST_ONLY.match(t) and not _PLACEHOLDER.match(t)
                and not _CLASS_ONLY.search(t)]
        free_min = max(0, 14 * 60 - _course_minutes(courses, iso))
        try:
            _wk = _date.fromisoformat(iso).weekday() >= 5
        except ValueError:
            _wk = False
        if not real:
            # 周末整天写着「自由安排」是**留白**，不是漏排（一周排满七天反而该劝）
            if _wk and any(_FREEDOM.match(t) or _REST_ONLY.match(t)
                           for t, _s, _e in per_day[iso]):
                continue
            empty_days.append(iso)
        elif (not light) and len(real) == 1 and free_min >= 4 * 60:
            mins = (real[0][2] - real[0][1]) if (real[0][2] and real[0][1]) else 0
            if mins < 60:
                thin_days.append("%s 只排了一段（%d 分钟）" % (iso, mins))
    if empty_days:
        for iso in empty_days[:2]:
            issues.append("%s 只有吃饭/休息，没有任何学习安排。" % iso)
    if thin_days:
        issues.append("有 %d 天排得太薄：%s —— 当天空档不止这些。"
                      % (len(thin_days), "；".join(thin_days[:2])))

    # ---- ③.5 一段排太长 / 排到已经过去的时段 ----
    # 这两类都是"照着做不了"，但成因不同：
    #   前者是模型把整块空档（四五小时）照抄成一段，后者是它不知道现在几点。
    #   空档形状已经在 `find_free_slots` 里切过了（每段 ≤2 小时），这里只是出口复核 ——
    #   提示词和数据形状都拦不住时，最后还有这一道。
    if now_min is None:
        _n = datetime.now()
        now_min = _n.hour * 60 + _n.minute
    today_iso = _date.today().isoformat()
    long_blocks: list[str] = []
    past_blocks: list[str] = []
    for iso in per_day:
        for text, s, e in per_day[iso]:
            if s is None or e is None or e <= s:
                continue
            if e - s > 180:
                long_blocks.append("%s %s-%s「%s」" % (iso, _hhmm(s), _hhmm(e), text[:12]))
            if iso == today_iso and s < now_min - 30:
                past_blocks.append("%s-%s「%s」" % (_hhmm(s), _hhmm(e), text[:12]))
    if long_blocks:
        # 单段超过 3 小时：不是"排得满"，是这一段根本无法执行 —— 必须重排。
        must_redo = True
        issues.append("有 %d 段一次排了超过 3 小时（%s），中间没有休息。"
                      % (len(long_blocks), "；".join(long_blocks[:2])))
    if past_blocks:
        # 只记问题、不单独触发重排：真正该做的是删掉这几行（模型重排也未必听话），
        # 但现在的输出里出现"今天早上八点"就是一条假计划。
        issues.append("今天已经过去的时间还被排了 %d 段（%s）。"
                      % (len(past_blocks), "；".join(past_blocks[:2])))

    # ---- ④ 排满七天，没有一天机动 ----
    if (not light) and n_days >= 5 and not _HAS_REST.search(plan or ""):
        issues.append("整份计划没有一处「休息 / 机动」，%d 天连着排 —— "
                      "这种计划通常执行不到第三天。" % n_days)

    return issues, must_redo


def drop_empty_days(plan: str, start: _date | None = None) -> str:
    """只剩日期标题、底下一条任务都没有的那一天：标题也删掉。

    实测两处：①「每天半小时」被 `enforce_daily_cap` 压到 30 分钟后，
      11-20 只剩一个「**（周五）**」；②清理阶段把某天唯一的占位行删了，
      也留下同样的空标题。空标题看起来像"漏排了"，比不写更糟。

    日期行自己带任务（「：08:00-10:00 复习」）的不算空。
    """
    if not plan:
        return plan
    base = start or _date.today()
    lines = plan.split("\n")
    last_hit: dict = {}
    heads: list = []
    for i, ln in enumerate(lines):
        d, wd = _day_mark(ln, base, last_hit)
        if d is not None:
            if wd is not None:
                last_hit[wd] = d
            heads.append(i)
    if not heads:
        return plan
    drop: set = set()
    for k, i in enumerate(heads):
        end = heads[k + 1] if k + 1 < len(heads) else len(lines)
        rest = re.split(r"[：:]", lines[i], 1)
        # 冒号后面只剩 Markdown 记号时也算空（实测：模型写
        #   「**（周五）：**」，冒号后是「**」—— 非空字符串，
        #   于是这一天空标题留了下来，看起来像漏排了）。
        if len(rest) > 1 and rest[1].strip(" \t　*_#·").strip():
            continue                       # 日期行自己就是一条任务
        if any(ln.strip() for ln in lines[i + 1:end]):
            continue
        drop.add(i)
    if not drop:
        return plan
    return "\n".join(ln for i, ln in enumerate(lines) if i not in drop)


def drop_placeholder_lines(plan: str, start: _date | None = None) -> str:
    """删掉**纯占位**的条目行（只删工作日的，且那天还有真任务）。

    ## 为什么要在出口删掉，而不是留给重排

    「过六级」七天里每天一到三段「自由学习」/「自由学习时间」——质检会判"占位"
    并打回，但重排一次救不回来（弱模型回来还是这句），用户手上照样是这些行。
    它们不提供任何信息，却占着一个时段，看起来像"系统在凑数"。
    删掉之后，那一段就是空的 —— 比一句"自由学习"更诚实。

    ## 两条不删的边界

    · **周末**：周末写「自由安排」本来就是留白（用户要休息，计划不该硬塞）；
    · **整天只有占位**：删完那一天就什么都不剩了，留着至少是个"今天随便学"。

    与 `repair_placeholder_heads` 的分工：那边只修剪"占位头 + 真内容"（留着内容），
    这里删"整行都是占位"（没有内容可留）。
    """
    base = start or _date.today()
    lines = (plan or "").split("\n")

    def _info(raw: str):
        m = _SLOT_ANY.search(_norm_time_punct(raw))
        if not m:
            return None
        text = _clean_task(raw)
        if not text:
            return None
        return m, text

    # 第一遍：每天有几条真任务 / 哪些行是纯占位
    day_of: list = []                 # 每行的日期（iso）或 None
    cur = None
    last_hit: dict = {}
    for raw in lines:
        line = _norm_time_punct(raw)
        d, wd = _day_mark(line, base, last_hit)
        if d is not None:
            cur = d.isoformat()
            if wd is not None:
                last_hit[wd] = d
        day_of.append(cur)

    real_count: dict = {}
    ph_rows: list = []                # (索引, 日期)
    for i, raw in enumerate(lines):
        info = _info(raw)
        if not info:
            continue
        _m, text = info
        iso = day_of[i]
        if iso is None:
            continue
        if _PLACEHOLDER.match(text) and not _REST_ONLY.match(text):
            ph_rows.append((i, iso))
        else:
            real_count[iso] = real_count.get(iso, 0) + 1

    drop: set = set()
    for i, iso in ph_rows:
        try:
            wd = _date.fromisoformat(iso).weekday()
        except ValueError:
            continue
        if wd >= 5:                   # 周末留白
            continue
        if real_count.get(iso, 0) >= 1:
            drop.add(i)
    if not drop:
        return plan
    return "\n".join(ln for i, ln in enumerate(lines) if i not in drop)


def collapse_same_day_dups(plan: str, start: _date | None = None) -> str:
    """同一天里逐字相同的任务行，只留第一条。

    什么时候用：自检判了"必须重排"，但**重排那一轮没拿到结果**（模型侧超时，
      实测三分之一会这样）。这时候用户手上还是那份一次四行一字不差的计划。
      给用户看四遍同一句话，比只留一遍更糟 —— 那等于假装排了四段。
      所以这里不做"补内容"（补不了），只做**去掉没有信息量的重复**。
    门槛与自检一致：自检那条是「同句 ≥3 次，或这一天总共两段还写成同一句」
      （`dup_same_day`）—— 两处必须同一个口径，否则自检打回了、重排又没救回来，
      用户手上还是两行一字不差（「高数复习，复盘…」11-21/11-22
      各两遍，质检打了回、重排没改，collapse 只认 ≥3 就原样放出去了）。
    同一句一天两遍、旁边还有别的安排时不删：那是正常节奏
      （早上整理一遍错题、晚上再过一遍）。
    """
    base = start or _date.today()
    lines = (plan or "").split("\n")

    # 第一遍：算出每一天里每句话出现了几次，以及这一天总共几句真任务
    counts: dict = {}
    where: dict = {}
    day_total: dict = {}
    cur = None
    last_hit: dict = {}
    for i, raw in enumerate(lines):
        line = _norm_time_punct(raw)
        d, wd = _day_mark(line, base, last_hit)
        if d is not None:
            cur = d.isoformat()
            if wd is not None:
                last_hit[wd] = d
        if cur is None or not _SLOT_ANY.search(line):
            continue
        text = _clean_task(line)
        if not text:
            continue
        key = (cur, text)
        counts[key] = counts.get(key, 0) + 1
        where.setdefault(key, []).append(i)
        if not _REST_ONLY.match(text) and not _PLACEHOLDER.match(text) \
                and not _CLASS_ONLY.search(text):
            day_total[cur] = day_total.get(cur, 0) + 1

    drop: set = set()
    for key, n in counts.items():
        _day, _t = key
        if n >= 3 or (n >= 2 and n == day_total.get(_day, 0)):
            drop.update(where[key][1:])       # 留第一条，其余删掉

    if not drop:
        return plan
    return "\n".join(ln for i, ln in enumerate(lines) if i not in drop)


def strip_past_segments(plan: str, start: _date | None = None,
                        now: datetime | None = None,
                        today: _date | None = None) -> str:
    """今天**整段已经过去**的安排删掉（还没结束的留着 —— 那可能是正在做的）。

    实测：晚上 22:02 提需求，第一行还是「14:45-16:45 大学物理复习」。
      自检会判「今天已经过去的时间还被排了 1 段」，然后重排一次 —— 弱模型照样
      从下午开始写，用户白等二十秒，看到的还是下午的安排。本地删掉最快。
    只动**今天**：明天的 08:00 当然没过；计划从明天起排时一行都不动。
    """
    if not plan:
        return plan
    base = start or _date.today()
    now = now or datetime.now()
    today = (today or _date.today()).isoformat()
    now_min = now.hour * 60 + now.minute
    last_hit: dict = {}
    cur = None
    out: list = []
    dropped = 0
    for raw in plan.split("\n"):
        line = _norm_time_punct(raw)
        d, wd = _day_mark(line, base, last_hit)
        if d is not None:
            cur = d.isoformat()
            if wd is not None:
                last_hit[wd] = d
            out.append(raw)
            continue
        m = _SLOT_ANY.search(line)
        if m and cur == today:
            end = int(m.group(3)) * 60 + int(m.group(4))
            if end <= now_min:
                dropped += 1
                continue
        out.append(raw)
    return "\n".join(out) if dropped else plan


# 天天做也不奇怪的：背单词、复盘、运动。其它任务天天逐字一样就是复制。
_HABIT_TASK = re.compile(r"单词|词汇|听写|默写|跑步|锻炼|健身|运动|拉伸|早睡|早起|复盘")

_ACTION_SUFFIX = re.compile(
    r"(?:复习|学习|预习|练习|刷题|背诵|默写|复盘|自测|突破|整理|巩固|冲刺|训练|课程)$")

# 这些词打头说明那是**动作**，不是科目（「限时自测」→「限时」）。
_NON_SUBJ = re.compile(
    r"接着|继续|然后|先|再|把|做|看|写|读|背|练|刷|整理|完成|开始|"
    r"重点|限时|集中|针对|过一遍|基础|综合|专项|当天|今天|明天|课后")


def _task_subject(text: str) -> str:
    """从一条任务里取"科目前缀"（「大学物理复习（搭框架）」→「大学物理」）。

    括号里是"这一段做什么"，不是科目，先摘掉；再取第一个分隔符之前那一小截，
      剥掉结尾的动作词。剥不出来 / 剩下的是动作（限时、接着、综合…）就当没有科目，
      由 `diversify_copied_days` 用整份计划里最常出现的那个补。
    """
    raw = re.sub(r"[（(][^）)]*[）)]\s*$", "", (text or "").strip()).strip()
    head = re.split(r"[，,、：:—–\-]", raw)[0].strip()
    bare = _ACTION_SUFFIX.sub("", head).strip()
    if not bare or _NON_SUBJ.search(bare):
        return ""
    if not (2 <= len(bare) <= 12):
        return ""
    return bare


# 任务行的时间前缀：「- 13:40-15:40：」「**13:40–15:40** 」
_TIME_HEAD = re.compile(
    r"^[\s>*#·•\-–—]*\**\s*\d{1,2}\s*[:：]\s*\d{2}\s*[-–—~至到]\s*"
    r"\d{1,2}\s*[:：]\s*\d{2}\s*\**\s*[：:，,、\-–—\s]*")
# 任务正文里「开场那句」的分界
_HEAD_SPLIT = re.compile(r"[，,、：:；;]|——")
# 太短的开头（「复习」「做题」）摘了等于没摘，太长的已经不是"同一句"
_HEAD_MIN, _HEAD_MAX = 4, 14


def _day_head_of(text: str) -> str:
    """一条任务的开场短语（第一个逗号/冒号之前）。"""
    head = _HEAD_SPLIT.split((text or "").strip(), maxsplit=1)[0].strip()
    return head if _HEAD_MIN <= len(head) <= _HEAD_MAX else ""


def dedupe_day_heads(plan: str, start: _date | None = None) -> str:
    """同一天里三段以上都以同一句开场时，第二段起把这个开场摘掉。

    实测一份七天计划：周三到周五每天四段都写「搭建数据结构框架，…」，后半截
    各不相同。逐字不重复，所以既躲过 `collapse_same_day_dups`，也躲过
    `diversify_copied_days` 的整条比对 —— 但用户看到的是"一天四段都在做同一件事"。
    质检不判这个：判宽了会把正常计划打回去重排，白等二十秒还得不到更好的。

    所以这里**只删不加**：留着那一段「做什么」，去掉复读的开场。删完不足两个字
    （整句本来就是那个开场）就保持原样 —— 宁可留一句重复，也不留一条空行。
    两段同一句不动，那是正常节奏（早上整理一遍错题、晚上再过一遍）。
    """
    if not plan:
        return plan
    base = start or _date.today()
    lines = plan.split("\n")
    last_hit: dict = {}
    cur = None
    per_day: dict = {}
    order: list = []
    for i, raw in enumerate(lines):
        line = _norm_time_punct(raw)
        d, wd = _day_mark(line, base, last_hit)
        if d is not None:
            cur = d.isoformat()
            if wd is not None:
                last_hit[wd] = d
            if cur not in per_day:
                per_day[cur] = []
                order.append(cur)
            continue
        if cur is None or not _SLOT_ANY.search(line):
            continue
        text = _clean_task(line)
        if not text or _REST_ONLY.match(text) or _PLACEHOLDER.match(text) \
                or _CLASS_ONLY.search(text):
            continue
        head = _day_head_of(text)
        if head:
            per_day[cur].append((i, head))

    drop: dict = {}
    for iso in order:
        rows = per_day[iso]
        if len(rows) < 3:
            continue
        total: dict = {}
        for _i, head in rows:
            total[head] = total.get(head, 0) + 1
        seen: dict = {}
        for i, head in rows:
            seen[head] = seen.get(head, 0) + 1
            if total[head] >= 3 and seen[head] >= 2:
                drop[i] = head

    if not drop:
        return plan

    out = list(lines)
    for i, head in drop.items():
        raw = lines[i]
        m = _TIME_HEAD.match(raw)
        if not m:
            continue
        rest = raw[m.end():]
        if not rest.startswith(head):
            continue
        tail = re.sub(r"^[，,、：:；;\s]+", "", rest[len(head):])
        if len(tail.strip()) < 2:
            continue
        out[i] = raw[:m.end()] + tail
    return "\n".join(out)


def diversify_copied_days(plan: str, start: _date | None = None,
                          fills=None) -> str:
    """同一条任务被搬到别的日子时，换成能往下走的动作（时间与科目不动）。

    两种形态都见过：
      ① **整天复制**：第 4 天两段和第 2 天一字不差，只差时段；
      ② **滑动复制**：第 2 天的第 2 段变成第 3 天的第 1 段，一路往后挪
         （「限时自测」20 日晚 → 21 日早，「复盘」21 日晚 → 22 日早）。
    两种都是"没往前推进"。自检能判出来就重排，但弱模型重排一次还是交回同一份 ——
    所以出口再兜一层：**保留时间与科目**（那是模型按课表算的），只换"做什么"。
    天天都写的那一句不算复制（背单词、复盘）：出现在 ≥60% 的天里且 ≥3 天，
      那是日常循环，动了反而错。
    两天以内的计划不动：输入「周末两天都复习高数」，那是用户自己要的。
    """
    fills = list(fills or ())
    if not plan or not fills:
        return plan
    base = start or _date.today()
    lines = plan.split("\n")
    last_hit: dict = {}
    cur = None
    per_day: dict = {}
    order: list = []
    for i, raw in enumerate(lines):
        line = _norm_time_punct(raw)
        d, wd = _day_mark(line, base, last_hit)
        if d is not None:
            cur = d.isoformat()
            if wd is not None:
                last_hit[wd] = d
            if cur not in per_day:
                per_day[cur] = []
                order.append(cur)
            continue
        if cur is None or not _SLOT_ANY.search(line):
            continue
        per_day[cur].append(i)

    n_days = len(order)
    if n_days < 3:
        return plan

    texts: dict = {}                 # iso -> [(行号, 正文, 科目前缀)]
    for iso in order:
        items = []
        for i in per_day[iso]:
            t = _clean_task(_norm_time_punct(lines[i]))
            if not t or _REST_ONLY.match(t) or _PLACEHOLDER.match(t) \
                    or _CLASS_ONLY.search(t):
                continue
            items.append((i, t, _task_subject(t)))
        texts[iso] = items

    # 整份计划里最常出现的科目前缀 —— 某一行自己看不出来时用它
    # （「限时自测，模拟考试时间完成一套题」这一行没有科目，但同一天别处写着
    #  「大学物理」）。
    _heads = [s for iso in order for _i, _t, s in texts[iso] if s]
    global_subj = ""
    if _heads:
        global_subj = max(set(_heads), key=lambda x: (_heads.count(x),
                                                      -_heads.index(x)))

    # 按**出现次数**统计，而不是按天：
    #   ① 按天去重是为了不让同一天写两遍把天数翻倍（否则撞上「天天都写」豁免）；
    #   ② 但只按天统计，**同一天里的第二处就永远改不到** —— 实测：
    #      「11月28号到30号复习高数」的周六，08:00 和 10:00 两段一字不差
    #      （都是「过一遍本周要考的范围，标出不会的部分」），交出去就是
    #      "上午干同一件事两遍"。两件事要同时满足：天数按天算、改写按出现次数算。
    occ: dict = {}
    for iso in order:
        for i, t, subj in texts[iso]:
            occ.setdefault(t, []).append((iso, i, subj))

    rewrite: dict = {}
    for t, rows in occ.items():
        if len(rows) < 2:
            continue                  # 只出现一次，不算复制
        days = {iso for iso, _i, _s in rows}
        # 天天都写的那一句：只有**习惯类**（背单词 / 复盘 / 运动）和很短的口头语
        # 才放过。别一律放过 —— 3 天计划里三天同一条「大学物理复习，过一遍这一章
        # 内容」就是复制，之前"每天都有就不动"直接漏掉了。
        if len(days) >= n_days and (_HABIT_TASK.search(t) or len(t) <= 8):
            continue
        # 只保留**第一处**，其余全换（含同一天的第二处）。
        for _iso, i, subj in rows[1:]:
            rewrite[i] = subj
    if not rewrite:
        return plan

    cursor = 0
    for iso in order:
        used = {t for _i, t, _s in texts[iso]}
        # 当天同一门课排了几段。第三段起**不再用它开头**：
        #   只换"做什么"的话，交出去是「搭建数据结构框架，做题 / 复盘 / 自测」
        #   四连——后半截不一样，用户看到的仍是"一天四段都在干同一件事"。
        #   当天只有这一门课时没有别的科目可换，就让动作本身当开头。
        total_subj: dict = {}
        for _i, _t, s in texts[iso]:
            if s:
                total_subj[s] = total_subj.get(s, 0) + 1
        seen_subj: dict = {}
        for i, _t, subj in texts[iso]:
            if i not in rewrite:
                continue
            fill = ""
            for _ in range(len(fills)):
                cand = fills[cursor % len(fills)]
                cursor += 1
                if cand not in used:
                    fill = cand
                    break
            if not fill:
                fill = fills[cursor % len(fills)]
            used.add(fill)
            m = _SLOT_ANY.search(_norm_time_punct(lines[i]))
            if not m:
                continue
            subj = subj or global_subj
            if subj:
                seen_subj[subj] = seen_subj.get(subj, 0) + 1
                if total_subj.get(subj, 0) >= 3 and seen_subj[subj] >= 3:
                    subj = ""
            lines[i] = lines[i][:m.end()].rstrip() + "：" + (
                ("%s，%s" % (subj, fill)) if subj else fill)
    return "\n".join(lines)


def clamp_daily_window(plan: str, lo: int, hi: int, start: _date | None = None,
                       fill=None) -> str:
    """只留每天 `lo`~`hi` 分钟之间的条目；被剪空了的那天用 `fill(iso)` 补一条。

    治的是「每天晚上复习两小时英语」排到白天：七天里三天落在
      08:00-10:00 / 10:50-12:50 —— 时长它照做了，**时段完全没照做**，而且计划写得很
      漂亮，不核对时间根本看不出来。时段是确定的，剪一下就对，不必再问模型。
    剪空的天要补：否则那天只剩一个日期标题，用户以为漏排了。补的内容由调用方给
      （它才知道课表空档），这里只管插在日期行后面。
    一条都不剩时：**只有没有 fill 才原样返回**。有 fill 说明调用方知道课表空档、
      能把这天补回来 —— 早退的话补位永远跑不到（审计：输入「每天晚上
      九点到十点背单词」，模型七天全排在白天，剪完一条不剩，结果原样交付了白天的计划）。
    """
    base = start or _date.today()
    today_iso = _date.today().isoformat()
    _now = datetime.now()
    now_m = (_now.hour * 60 + _now.minute + 4) // 5 * 5      # 取整到 5 分钟
    out: list[str] = []
    last_hit: dict = {}
    cur = None
    kept: dict = {}
    dropped = False
    for raw in (plan or "").split("\n"):
        d, wd = _day_mark(raw, base, last_hit)
        if d is not None:
            cur = d.isoformat()
            if wd is not None:
                last_hit[wd] = d
            kept.setdefault(cur, 0)
            out.append(raw)
            continue
        m = _SLOT_ANY.search(_norm_time_punct(raw))
        if m:
            s = int(m.group(1)) * 60 + int(m.group(2))
            e = int(m.group(3)) * 60 + int(m.group(4))
            # 「今天」已经过去的那一截不排：计划是按 21:00-22:00 写的，可用户
            #   21:26 才提的需求 —— 印出来就是一段已经过去的安排。
            #   从此刻往后剪，剩下的不够 20 分钟就整段不要。
            if cur == today_iso and e <= now_m + 5:
                dropped = True
                continue
            if cur == today_iso and s < now_m:
                if e - now_m < 20:
                    dropped = True
                    continue
                actual = _norm_time_punct(raw)
                am = _SLOT_ANY.search(actual)
                raw = (raw[:am.start()] + "%s-%s" % (_hhmm(now_m), _hhmm(e))
                       + raw[am.end():])
                s = now_m
                dropped = True
            if e <= s or s < lo or e > hi:
                dropped = True
                continue                  # 不在这一小段里：剪掉
            if cur:
                kept[cur] = kept.get(cur, 0) + 1
        out.append(raw)
    if not dropped:
        return plan
    _all_empty = (not any(n for n in kept.values())
                  and not any(_SLOT_ANY.search(_norm_time_punct(x)) for x in out))
    if _all_empty and not fill:
        return plan                       # 没有补位能力，剪到空白不如原样交回
    if fill:
        empty = {d for d, n in kept.items() if n == 0}
        if not empty and _all_empty:
            # 整份都剪掉了、又没有日期行（单天计划的写法）：直接补一条，
            # 否则返回的会是一份只有标题的计划。
            _txt = fill(today_iso)
            if _txt:
                out.append(_txt)
        if empty:
            res: list[str] = []
            last_hit = {}
            for raw in out:
                res.append(raw)
                d, wd = _day_mark(raw, base, last_hit)
                if d is None:
                    continue
                if wd is not None:
                    last_hit[wd] = d
                if d.isoformat() in empty:
                    txt = fill(d.isoformat())
                    if txt:
                        res.append(txt)
            out = res
    text = "\n".join(out)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip()


def fix_note(issues: list[str]) -> str:
    """把问题清单变成「重排要求」，拼到用户消息末尾。

    写法上只给**动作**，不给成品例子。这个项目已经出现过三次
      「提示词里的举例被逐字抄进回复」，所以这里一句示范都不写。
    """
    if not issues:
        return ""
    body = "\n".join("%d. %s" % (i + 1, s) for i, s in enumerate(issues))
    return (
        "\n\n★★ **上一版没通过自检，这一版必须重排（不是修补）**。上一版的问题是：\n"
        + body + "\n"
        "重排时逐条做到：\n"
        "· 每一段都写清**这一天的具体动作和对象**（看哪一部分、做哪类题、整理哪块错题、"
        "自测哪一块），七天之间不许逐字重复同一句，**同一天之内也不许把一句换位置抄两遍**；\n"
        "· 用户点名了哪门课/哪个考试，就**只排它**（用户本来要上的课照常写进去）；"
        "不要因为别的科目也快考试了就顺手掺进来；\n"
        "· 不许出现「自由学习」「复习内容」「自行安排」「自习」这类占位条目 —— "
        "写不出具体内容就少排一段，不要拿空话占位；\n"
        "· 每天至少两段真任务（当天课多可以少，但要说明），并且**至少留半天或一晚不排**；\n"
        "· 时间仍然只能落在 find_free_slots 返回的 free 段里，不要碰上课时间。\n"
    )
