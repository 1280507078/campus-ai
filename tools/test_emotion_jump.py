"""情绪识别与「去情绪陪伴」跳转的判据测试。

跑法：python tools/test_emotion_jump.py

守三件事：
  ① **该接住的都接住** —— 一组口语情绪句，不许再落到 plan 去排作息表；
  ② **不该接住的不接** —— 丧假、心理健康课、图书馆几点关门这些是正经事务；
  ③ **跳转字段真的出得去** —— `PlanResponse` 是白名单，漏声明就静默丢掉，
     响应里看不见、也不报错（`AgentStep.snippets` 踩过一次）。
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("DATABASE_URL", "sqlite:///" + str(Path(os.environ.get("TEMP", "/tmp")) / "emotion_jump.db"))

from models.schemas import PlanResponse, PlanAction      # noqa: E402
from routers.planner import (                            # noqa: E402
    mood_reply, _MOOD_Q, _PSY_Q, _PSY_NOT, _CRISIS_Q, _emotion_action,
    _MOOD_REPLY, _PSY_REPLY, _CRISIS_REPLY,
)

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


print("== 1. 口语情绪句必须接住（这 8 句以前都去排计划了）==")
SHOULD_CATCH = [
    "我最近睡不好", "室友关系处不好", "挂科了很难受", "想找人聊聊",
    "失恋了", "最近好丧", "好孤独", "我压力好大",
    "晚上翻来覆去睡不着", "心情很差", "有点撑不住了", "一个人好孤单",
    "跟室友合不来", "想家了", "好迷茫", "心里堵得难受",
]
for q in SHOULD_CATCH:
    r = mood_reply(q)
    check(f"{q} -> 接住", bool(r), f"mood_reply 返回 None，会落到 plan 排计划")

print("\n== 2. 不该接住的（学校事务 / 正常问句）==")
SHOULD_NOT = [
    "丧假怎么请", "心理健康课在哪上", "图书馆几点关门", "明天有几节课",
    "帮我排这周的复习计划", "休学要准备什么材料", "知行楼在哪", "今天天气怎么样",
]
for q in SHOULD_NOT:
    check(f"{q} -> 不接", mood_reply(q) is None, f"被情绪文案接走了：{q}")

print("\n== 3. 带求解词的交给教练（不抢）==")
for q in ["焦虑怎么调整", "压力大怎么办", "三分钟热度，坚持不下来", "失眠有什么办法"]:
    check(f"{q} -> 交给教练", mood_reply(q) is None, "交给教练才能给方法，给一段安慰等于答非所问")

# ★「最近老是失眠」不含任何疑问词，但被 `_EXPLAIN_PAT` 当成"作息诊断"接走了 ——
#   这是**对的**：那种句子要的是"怎么调"，教练给方法，末尾同样挂情绪页按钮。
#   单说"睡不好"（无"失眠/熬夜/作息"这些诊断词）才走情绪接住那条。
check("「最近老是失眠」走教练不是漏接", mood_reply("最近老是失眠") is None)

print("\n== 4. 危机句不受求解词影响，且单独给文案 ==")
for q in ["我不想活了", "我想死", "活着没有意思", "真的想自杀怎么办"]:
    r = mood_reply(q)
    check(f"{q} -> 危机口径", bool(r) and r == _CRISIS_REPLY, "危机句必须走专用文案")
check("危机文案含 120 / 110", "120" in _CRISIS_REPLY and "110" in _CRISIS_REPLY)
check("危机文案不推 AI 陪伴", "情绪陪伴" not in _CRISIS_REPLY,
      "这一刻该推身边能立刻联系上的人，不是让机器陪他聊")

print("\n== 5. 心理服务类：手册里没有，就明说没有 ==")
for q in ["心理咨询怎么预约", "心理中心在哪", "学校有心理健康辅导吗", "想约咨询"]:
    check(f"{q} -> 心理口径", bool(_PSY_Q.search(q)) and not _PSY_NOT.search(q),
          "这类问题不归 plan，也不该编一个预约流程")
for q in ["心理健康课在哪上", "应用心理学专业怎么样", "心理学的作业什么时候交"]:
    check(f"{q} -> 不放心理口径",
          not (_PSY_Q.search(q) and not _PSY_NOT.search(q)),
          "撞上课程/专业名要放回去")
check("心理口径说清查不到", "查不到" in _PSY_REPLY and "编" in _PSY_REPLY)
check("心理口径给两条真路", "辅导员" in _PSY_REPLY and "情绪陪伴" in _PSY_REPLY)

print("\n== 6. 跳转字段（白名单守卫）==")
ACT = _emotion_action("我心情不太好")
check("有 label / href / hint", all(k in ACT for k in ("label", "href", "hint")), str(ACT))
check("href 指到情绪页", ACT["href"].startswith("emotion-chat.html"), ACT["href"])
check("原话进了 query 且已编码", "ask=%E6%88%91" in ACT["href"], ACT["href"])
check("hint 说明会带过去", "带过去" in ACT["hint"], ACT["hint"])
check("没有原话时不留空 ask", "?" not in _emotion_action("")["href"], _emotion_action("")["href"])
# ★ 最要紧的一条：schema 是白名单，字段没声明就会**静默丢掉**
_dump = PlanResponse(plan="x", action=PlanAction(**ACT)).model_dump()
check("★ PlanResponse 真的把 action 带出去了",
      bool(_dump.get("action")) and _dump["action"]["label"] == ACT["label"],
      "字段没在 schemas 里声明 —— 响应里会看不见，也不报错")
check("不带 action 时是 None，不是空对象",
      PlanResponse(plan="x").model_dump().get("action") is None)

print("\n== 7. 文案口径 ==")
check("情绪文案不再说「在这儿说」", "在这儿说" not in _MOOD_REPLY,
      "伴学页不该跟情绪页抢这活，说清去哪说就行")
check("情绪文案点了按钮这句会跟过去", "带过去" in _MOOD_REPLY)
check("情绪文案明确不排计划", "不给排计划" in _MOOD_REPLY)
check("情绪文案留了两周与辅导员出口", "两周" in _MOOD_REPLY and "辅导员" in _MOOD_REPLY)

print(f"\n结论：{ok} 通过 / {len(bad)} 失败")
if bad:
    for b in bad:
        print("  失败：", b)
    sys.exit(1)
