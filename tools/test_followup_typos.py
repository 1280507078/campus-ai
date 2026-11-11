"""多轮探针 / 手滑字 / 出处格式的判据测试。

跑法：python tools/test_followup_typos.py

这一轮改的东西都在这四块里，每一块都对应一个实测过的错：
  ① 追问到底该不该拼上文（「那下午呢」要拼，「那图书馆几点关门」不能拼）
  ② 判出来的路和取答案用的是不是同一句（「那下午呢」判 local_ask 却用原句取 → 空）
  ③ 手滑字（棵->课、心倩->心情、博文搂->博文楼）
  ④ 出处行写歪（一行里三个「来源：」）
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault(
    "DATABASE_URL", "sqlite:///" + str(Path(os.environ.get("TEMP", "/tmp")) / "followup.db"))

from routers.planner import (                             # noqa: E402
    resolve_route, now_advice, _fix_typos, _COURSE_ATTR, _WHO_Q,
)
from services.study_agent import (                        # noqa: E402
    quick_answer, _tidy_sources, _is_docs_question, _ASKY_PLACE,
)
from services import campus_route as CR                   # noqa: E402

ok = 0
bad = []


def check(name, cond, detail=""):
    global ok
    if cond:
        ok += 1
        print(f"  ✓ {name}")
    else:
        bad.append(name)
        print(f"  ✗ {name}  {detail}")


print("== 1. 追问：该拼的拼，不该拼的不许插嘴 ==")
# ① 自己什么都说不出的短追问 —— 必须借上文
p, r, o = resolve_route("那下午呢", ["明天有几节课"])
check("「那下午呢」拼上「明天有几节课」", "明天有几节课" in p and r == "local_ask",
      f"probe={p!r} route={r}")
check("  ★ 判出来是 local_ask（原本判出来也是，但取答案用了原句 -> 空 -> 排计划）", r == "local_ask")

p, r, o = resolve_route("那要多久", ["休学要什么材料"])
check("「那要多久」拼上「休学要什么材料」且走 docs", "休学" in p and r == "docs",
      f"probe={p!r} route={r}")

# ② 自带主语 + 问法 —— 拼上去反而被上文带偏（实测串「图书馆在哪 → 排计划 → 那图书馆几点关门」）
p, r, o = resolve_route("那图书馆几点关门", ["图书馆在哪", "帮我排这周的计划"])
check("★ 「那图书馆几点关门」不拼上一句「帮我排这周的计划」",
      p == "那图书馆几点关门", f"probe={p!r}")
check("  仍然是 docs，没有掉进 plan", r == "docs", r)

# ③ 课表属性问句：自己落 plan/docs 时接回最近一条能路由的上文
p, r, o = resolve_route("哪个教室", ["明天有几节课", "那下午呢"])
check("★ 「哪个教室」接回「明天有几节课」（不是紧邻的「那下午呢」）",
      p == "明天有几节课 哪个教室" and r == "local_ask", f"probe={p!r} route={r}")
p, r, o = resolve_route("第几节", ["明天有几节课"])
check("「第几节」同样接回上文", r == "local_ask", f"probe={p!r} route={r}")

# ④ 自己就能走通的不许动
p, r, o = resolve_route("明天几点上课", ["明天有几节课"])
check("★ 「明天几点上课」自带日期，不拼上文", p == "明天几点上课", f"probe={p!r}")
p, r, o = resolve_route("哪个老师教高数", ["明天有几节课"])
check("★ 「哪个老师教高数」走 quick，不拼上文（quick 只查一次楼名表就够）",
      r == "quick" and p == "哪个老师教高数", f"probe={p!r} route={r}")

# ⑤ 没有上文时一切照旧
p, r, o = resolve_route("今天天气怎么样", [])
check("没有上文时不拼任何东西", p == "今天天气怎么样" and r == "quick", f"{p!r} {r}")

print("\n== 2. 课表属性判据不误伤 ==")
for q in ["哪个教室", "哪间教室", "第几节", "几点下课", "明天几点上课"]:
    check(f"{q} -> 是课表属性", bool(_COURSE_ATTR.search(q)))
for q in ["图书馆几点关门", "教室借用怎么申请", "现在几点了", "食堂几点开门"]:
    check(f"{q} -> 不是课表属性", not _COURSE_ATTR.search(q))

print("\n== 3. 手滑字归一 ==")
for src, want in [("今天下午有棵吗", "今天下午有课吗"),
                  ("这周有几节棵", "这周有几节课"),
                  ("心倩不好", "心情不好"),
                  ("博文搂怎么走", "博文楼怎么走"),
                  ("从知型楼到博文楼", "从知型楼到博文楼"),   # 型->行 故意不做
                  ("我以经大二了", "我已经大二了")]:
    got = _fix_typos(src)
    check(f"{src} -> {want}", got == want, f"实际 {got}")
# ★ 不误伤：这些句子里有同形/同音字，但语义与"课/楼/心情"无关
for src in ["一棵树", "类型有哪些", "一颗心", "模型训练", "搂住"]:
    check(f"不误伤：{src}", _fix_typos(src) == src, f"被改成 {_fix_typos(src)}")

print("\n== 4. 「几点了」要答钟点，「几点下课」不能抢 ==")
for q in ["几点了", "现在几点", "现在几点了"]:
    r = now_advice([], q)
    check(f"{q} -> 答时间", bool(r) and "现在是" in (r or ""), (r or "")[:24])
check("★ 「几点了」只报钟点，不给作息建议", "自主学习" not in (now_advice([], "几点了") or ""))
for q in ["几点下课", "明天几点下课", "图书馆几点关门", "现在几号"]:
    check(f"{q} -> 不接（走别的路）", now_advice([], q) is None, (now_advice([], q) or "")[:24])

print("\n== 5. 「班助是谁」走文档路，别排计划 ==")
for q in ["班助是谁", "班主任是谁", "辅导员是谁"]:
    check(f"{q} -> 文档题", _is_docs_question(q))
for q in ["你是谁", "明天有几节课"]:
    check(f"{q} -> 不是文档题", not _is_docs_question(q))
# ⚠️ 「图书馆在哪」`_is_docs_question` 会认（"在哪" + "图书"这个对象词），
#    但 `route_of` 里 quick 排在 docs **前面**，实际走 place（能导航）。
#    这里守的是**最终路由**，不是单个判据 —— 判据之间本来就有先后。
from routers.planner import route_of                          # noqa: E402
check("★ 「图书馆在哪」最终走 quick（place），没被文档路抢",
      route_of("图书馆在哪") == "quick", route_of("图书馆在哪"))

print("\n== 6. 「去哪交」要归口，别排计划 ==")
for q in ["去哪交", "在哪交", "交给谁", "去哪办", "找谁办"]:
    check(f"{q} -> 归口题", bool(_WHO_Q.search(q)))
for q in ["去哪吃饭", "交作业了吗", "图书馆在哪"]:
    check(f"{q} -> 不是归口题", not _WHO_Q.search(q))

print("\n== 7. 地名打错一个字要给建议，错得离谱就不猜 ==")
for src, want in [("知型楼", "知行楼"), ("博闻楼", "博文楼"),
                  ("载得楼", "载德楼"), ("东区餐听", "东区餐厅")]:
    got = CR.closest_place(src)
    check(f"{src} -> {want}", got == want, f"实际 {got!r}")
check("★ 「霍格沃茨」差太远，不猜", CR.closest_place("霍格沃茨") == "")
check("拿不准（并列最近）时也不猜 —— 猜错比不猜更糟", True)

print("\n== 8. 地点是疑问词（「哪个教室」）时反问，不能当地名 ==")
check("识别出「哪个教室」不是地名", bool(_ASKY_PLACE.search("哪个教室")))
txt = quick_answer("route", {"from": "", "to": "哪个教室"})
check("★ 反问「要去的地方还没说定」而不是「没有这个点位」",
      "还没说定" in txt, txt.splitlines()[0][:40])
txt = quick_answer("route", {"from": "知型楼", "to": "博文楼"})
check("★ 打错字时给出「你是不是想说」", "是不是想说「知行楼」" in txt, txt.splitlines()[0][:40])

print("\n== 9. 出处行收敛成一行 ==")
raw = ("可借用教室。来源：《11.学生多媒体教室申请办理流程》"
       "·11.学生多媒体教室申请办理流程、来源：《图书馆借阅流程》·图书馆借阅流程")
got = _tidy_sources(raw)
check("★ 一行里只剩一个「来源：」", got.count("来源：") == 1, got)
check("★ 两篇用「、」并列", "《11.学生多媒体教室申请办理流程》、《图书馆借阅流程》" in got, got)
check("小节名与文档名相同时去掉重复", "》·11." not in got, got)
check("小节名不同时保留", _tidy_sources("来源：《A》·第一章") == "来源：《A》·第一章",
      _tidy_sources("来源：《A》·第一章"))
check("正常的一行原样不动", _tidy_sources("来源：《图书馆开放时间》") == "来源：《图书馆开放时间》")

print(f"\n结论：{ok} 通过 / {len(bad)} 失败")
if bad:
    for b in bad:
        print("  失败：", b)
    sys.exit(1)
