"""功能清单守卫：`_SMALL_TALK` 里那句「我大概能帮你办这些事」的**每一句示例**，
都必须真的跑得通。

为什么值得单独一个守卫：这份清单是唯一一处"当面承诺能做什么"的文案。
写错一句的代价不是难看，是用户照着抄一句、收到「手册里没有写这一条」，
之后就不再信这个页面了 —— 这比少列两条能力严重得多。

就是这么坏过一次：「下周三第几节、在哪」被 `quick_kind` 判成
`place`（撞上 `_WHERE_Q` 的「在哪」），拿整句去查楼名表，答
「校园教学楼表里没有『下周三第几节』」。而这句正是清单里写给用户抄的。

判据（全部离线，不调模型、不连 Qdrant）：
  ① 不能被判成 `unclear`（等于"没听懂"）；
  ② 不能命中 `_no_doc_topic`（会被答成"手册里没写"）；
  ③ 含「第 N 节」的不能判成 `place`（那是在问教室，不是问楼）；
  ④ 走 `local_ask` 的，`_local_ask` 必须真给出答案；
  ⑤ 走 `quick` 且 kind=course 的，`_period_reply` 或课表回答必须非空。

用法：python tools/test_capability_list.py
"""
import os
import re
import sys
from datetime import date as ddate

os.environ.setdefault("QDRANT_URL", "")          # 免得连真实向量库

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "backend"))

from routers import planner as P                      # noqa: E402
from services.study_agent import quick_kind            # noqa: E402
from database import get_session_factory               # noqa: E402

FAILS = []


def check(name, ok, detail=""):
    if ok:
        print(f"  ✓ {name}")
    else:
        print(f"  ❌ {name}" + (f" —— {detail}" if detail else ""))
        FAILS.append(name)


# 合成课表：周一到周五各一门，时间都落在真实节次上（08:10 / 10:05 / 14:00 …）
COURSES = [
    dict(date="2026-11-30", name="高等数学A", start="08:10", end="09:45",
         location="教三201", teacher="王建国", weeks="1-16周"),
    dict(date="2026-12-01", name="大学英语", start="10:05", end="11:40",
         location="外语楼305", teacher="Linda", weeks="1-16周"),
    dict(date="2026-12-02", name="数据结构", start="14:00", end="15:35",
         location="计算机楼402", teacher="陈敏", weeks="1-16周"),
    dict(date="2026-12-03", name="线性代数", start="08:10", end="09:45",
         location="教三105", teacher="刘洋", weeks="1-16周"),
    dict(date="2026-12-04", name="体育（篮球）", start="15:55", end="17:30",
         location="体育馆", teacher="赵强", weeks="1-14周"),
]
TODAY = ddate(2026, 11, 28)      # 周六：既不撞上课日，也让「明天」是周日（无课）


def capability_text() -> str:
    """从 `_SMALL_TALK` 里取出那段能力清单（按内容认，不按下标认）。"""
    for _pat, reply in P._SMALL_TALK:
        if isinstance(reply, str) and reply.startswith("我大概能帮你办这些事"):
            return reply
    raise SystemExit("找不到能力清单文案 —— 是不是改写了开头那句？改开头要同步改这个守卫。")


def examples(text: str) -> list:
    """抽示例句：只认**行首缩进后**跟着「」的那种行。

    不能把全文的「」都抽出来 —— 正文里的「想开点」「每天最多两小时」也是引号，
    那是句子的一部分（「我不劝你『想开点』」），不是给人抄的问法。
    清单的格式约定：示例一律写在**缩进的两个以上空格之后**，一行可能有多句。
    """
    out = []
    for line in text.split("\n"):
        if not re.match(r"^ {2,}「", line):
            continue
        out.extend(s.strip() for s in re.findall(r"「([^「」]+)」", line))
    return out


def main():
    text = capability_text()
    qs = examples(text)
    print(f"\n--- 功能清单：{len(qs)} 句示例 ---")
    check("清单里至少 12 句示例", len(qs) >= 12, f"只有 {len(qs)} 句")

    db = get_session_factory()()
    try:
        for q in qs:
            route = P.route_of(q, COURSES, TODAY)
            kind = quick_kind(q)
            nodoc = P._no_doc_topic(q)
            detail = f"route={route} kind={kind} no_doc={nodoc}"

            # 情绪句走的是 `route_of` **之前**的 `mood_reply`（见 routers/planner.py
            # 主入口的分流顺序），单独调 route_of 一定拿到 unclear —— 那是顺序使然，
            # 不是清单写错了。这里改判「情绪承接接得住」。
            # 语料清单那句同理：由 `small_talk` 里的 `_DOCS_LIST_Q` 先接住。
            if P._DOCS_LIST_Q.match(q):
                check(f"「{q}」由语料清单接住", bool(P.small_talk(q)), detail)
            elif P._MOOD_Q.search(q) and not P._MOOD_ASK.search(q):
                check(f"「{q}」由情绪承接接住", bool(P.mood_reply(q)), detail)
            else:
                check(f"「{q}」不是「没听懂」", route != "unclear", detail)
            check(f"「{q}」不会答成「手册里没写」", nodoc is None, detail)

            if P._CLASS_PERIOD_Q.search(q):
                check(f"「{q}」问的是第几节 → 不该查楼名表",
                      kind != "place", detail)
                got = P._period_reply(db, COURSES, q, "", TODAY)
                check(f"「{q}」本地算得出答案", bool(got and got[0].strip()), detail)

            if route == "local_ask":
                got = P._local_ask(COURSES, q, TODAY, force=True)
                check(f"「{q}」本地答得出", bool(got and got[0].strip()), detail)

        # 清单里点名的能力，必须在这份清单里真的有一句示例能问到 ——
        # 加能力时只改代码不改进文案，用户就永远不知道它能用。
        print("\n--- 新增能力是否写进了清单 ---")
        for word, why in [
            ("捡到", "失物招领检索"),
            ("摔了", "校医院 / 受伤指路"),
            ("几点", "时间 / 周次"),
            ("焦虑", "情绪承接"),
            ("挂科", "重修 / 补考"),
        ]:
            check(f"清单里能问到「{why}」", word in text, f"缺「{word}」这类示例")

        # 「你都收录了什么手册」——这是清单的另一面：用户想知道**覆盖到哪**。
        #   答不上来（或答成"你课表空着要不要排计划"）等于让人一件件试，
        #   试到第三件没写就不再问了。
        print("\n--- 语料清单 ---")
        n = len(list(P.DOCS_SRC_DIR.glob("*.md")))
        ov = P.docs_overview()
        check("报的篇数和语料目录一致", f"{n} 篇" in ov, ov[:80].replace("\n", " "))
        check("按主题分组了（不是一串文件名）",
              ov.count("· ") >= 3, "分组太少")
        for q in ("都收录了什么语料", "手册里都有什么", "你都知道哪些学校规定",
                  "收了哪些文档", "你们这个系统都收录了哪些语料"):
            check(f"「{q}」答语料清单", bool(P._DOCS_LIST_Q.match(q)), "没命中判据")
            check(f"「{q}」由 small_talk 接住（不进 plan）",
                  bool(P.small_talk(q)), "small_talk 没接住")
        # 反例：真的文档题不能被这条抢走 —— 抢走的代价是"问流程，答的是目录"。
        for q in ("手册里有图书馆的借阅流程吗", "缓考怎么申请", "休学要什么材料",
                  "图书馆有什么规定"):
            check(f"「{q}」仍是文档题", not P._DOCS_LIST_Q.match(q), "被语料清单接走了")
    finally:
        db.close()

    print(f"\n结论：{'全部通过' if not FAILS else str(len(FAILS)) + ' 项失败'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
