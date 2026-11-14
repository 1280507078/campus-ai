"""情绪陪伴：情绪对话（GLM + Qdrant 长期记忆）+ 情绪测评问卷。"""
import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from database import get_db
from models.orm import User, ChatSession, Assessment
from models.schemas import ChatIn, ChatOut, AssessIn, AssessOut
from routers.auth import get_current_user
from services.glm import glm_chat
from services import qdrant as memory
from services.rate_limit import allow as _rate_allow

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(get_current_user)])

# 用哪个 embedding 模型就决定了向量维度。与 services/glm.py 的候选顺序一致。
EMBED_DIM = 2048


@router.post("/chat", response_model=ChatOut)
async def chat(data: ChatIn, user: User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    # 每轮要算两次向量 + 一次对话，脚本重放会成倍消耗额度。
    # 情绪对话本来就该慢慢说，限得比学习问答松一点，但仍有上限。
    if not _rate_allow(f"emotion:{user.id}", limit=30, window_sec=60):
        raise HTTPException(
            status_code=429,
            detail="说得有点快，歇一会儿再说。我一直在这儿。",
        )

    # 1) 检索这个用户此前说过的相关片段，让 AI「记得」他
    past = await memory.search_memory(user.id, data.message, dim=EMBED_DIM,
                                     scope=user.memory_scope)

    system = (
        "你是温柔、耐心的情绪陪伴助手。请认真倾听用户，共情他们的感受，"
        "给予安慰与鼓励，不做诊断，必要时温和建议寻求专业帮助。"
        "\n\n⚠️ 关于「具体事件」的严格约束（请务必遵守）："
        "\n不要把用户没说过的具体事件、活动、比赛、课程名、考试名当成事实说出来。"
        "包括你「记得」的内容 —— 那是你从历史对话里检索到的一些片段，"
        "**可能不准确、可能已经过时、也可能根本不属于这位同学**。"
        "\n宁可只说感受层面的东西（「最近压力看起来不小」「听起来你很累」），"
        "也不要提任何具体的活动名。"
        "反例：❌「记得你之前提到的数学建模大赛」 ❌「你的高数考试快到了吧」"
        "正例：✅「听起来你手头的事情堆在一起，压力很大」"
    )
    if past:
        # 有记忆时，将片段作为「背景」附在 system 中，并要求自然使用、不得罗列。
        #
        # ⚠️ 必须**明确禁止复述具体活动名**。
        #    仅要求「别生硬罗列」时，模型可能输出「记得你之前提到的数学建模大赛」，
        #    而用户并未提及该内容。原因是历史记忆中残留其他话题的片段
        #    （或语义检索命中不相干片段），模型将其当作确定事实。
        #    对情绪陪伴而言，**编造用户经历**的代价高于「未记录」：
        #    用户会认为内容系虚构，陪伴的可信度随之丧失。因此宁可不提。
        system += (
            "\n\n下面是你检索到的历史片段，**只用于帮助你理解用户的情绪状态**：\n"
            + "\n".join(f"- {p}" for p in past)
            + "\n\n使用规则（重要）："
              "\n1. 可以体现「你大概知道他的状态」这种熟悉感，但**不要复述片段里的具体内容**；"
              "\n2. **绝对不要**把片段里的活动名、比赛名、课程名、考试名讲出来当事实；"
              "\n3. 片段可能不准 —— 如果和用户当前说的话对不上，**以用户当前说的为准**，"
              "宁可完全不提记忆；"
              "\n4. 不要说「根据我的记忆」「你之前提到过」这类话。"
        )

    else:
        # ★ 没有检索到任何记忆时，必须**明确告诉模型**「你什么都不知道」。
        #   否则模型面对「我们之前聊过什么」这种引导式提问，会顺着编出
        #   「我记得你提到过……」—— 用户会以为注销没删干净、数据在串号。
        #   实际只是模型在讨好性补全。宁可承认没记录，也不要伪造记忆。
        system += (
            "\n\n⚠️ 本轮**没有**检索到任何历史记忆，你不知道这位同学过去说过什么。"
            "\n· 他问「我们之前聊过什么」「你还记得我说过…吗」时，如实说明这边没有留下相关记录，"
            "并邀请他重新讲讲；**绝不编造**曾经聊过的内容或细节。"
            "\n· 不要使用「我记得你提到过」「根据我的记忆」这类句子。"
        )

    messages = [
        {"role": "system", "content": system},
        *data.history[-10:],
        {"role": "user", "content": data.message},
    ]
    reply = await glm_chat(messages)
    reply = reply or "我在听，慢慢说，我会一直陪着你。"

    # 2) 落库：后台的「情绪对话」KPI 与 7 日活跃口径都读这张表。
    #    只存这一轮的问答对，不存整段历史 —— 整段存会让「会话数」随轮次膨胀，
    #    而标签写的是「已保存的会话」，口径就说不清了。
    #    写入失败不能让用户丢回复：回滚后只记日志，照常返回 reply。
    try:
        db.add(ChatSession(user_id=user.id, messages=[
            {"role": "user", "content": data.message},
            {"role": "assistant", "content": reply},
        ]))
        db.commit()
    except Exception as e:
        db.rollback()
        logger.warning("写入情绪对话记录失败（不影响本次回复）：%s: %s", type(e).__name__, e)

    # 3) 把此处对话写回长期记忆（失败不影响返回结果）
    try:
        await memory.add_memory(user.id, data.message, role="user", dim=EMBED_DIM,
                                    scope=user.memory_scope)
        if reply:
            await memory.add_memory(user.id, reply, role="assistant", dim=EMBED_DIM,
                                    scope=user.memory_scope)
    except Exception as e:
        logger.warning("写入情绪记忆失败（不影响本次对话）：%s: %s", type(e).__name__, e)

    return ChatOut(reply=reply)


@router.get("/memory/stats")
async def memory_stats(user: User = Depends(get_current_user)):
    """记忆库健康状态（排查检索异常时看：集合是否存在、向量条数、维度）。"""
    return memory.stats()


# 量表 -> 题量。**只这两个**：测评中心只放精简与完整，
# 不提供趣味测评（MBTI/DISC/大五），因此也没有「同一量表只记一条」的分支。
# SCL-90 的十个因子，按题序分段（前端 `SCL_ITEMS` 就是按因子成段排的）。
# ⚠️ 段边界必须与前端一致：`tools/test_admin_stats.py` 会解析 scale-scl90.js
#    逐题核对，两边漂移就红。改题序时两处一起改。
SCL_FACTORS = [
    ("som", "躯体化", 0, 12),
    ("obs", "强迫症状", 12, 22),
    ("inter", "人际关系敏感", 22, 31),
    ("dep", "抑郁", 31, 44),
    ("anx", "焦虑", 44, 54),
    ("hos", "敌对", 54, 60),
    ("pho", "恐怖", 60, 67),
    ("par", "偏执", 67, 73),
    ("psy", "精神病性", 73, 83),
    ("add", "睡眠与饮食", 83, 90),
]

SCALE_LEN = {
    "phq-lite": 8,      # 历史 8 题版：既有结果仍需能提交/回看
    "phq-full": 16,     # 精简：PHQ-9 全 9 题 + GAD-7 全 7 题
    "scl90": 90,        # 完整：SCL-90
}


@router.post("/assess", response_model=AssessOut)
async def assess(data: AssessIn, user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    """记录一次测评，分数在**这里**算。

    ★ 为什么不信前端：改一下请求体就能伪造「我很健康」，而这份分数会进
      管理员统计与趋势。题量也在这里校验 —— 少答几题就拒收，不做静默补齐。
    """
    scale = data.scale if data.scale in SCALE_LEN else "phq-lite"
    expect = SCALE_LEN[scale]
    if len(data.answers) != expect:
        raise HTTPException(
            status_code=400,
            detail=f"「{scale}」需要 {expect} 道题的答案，收到 {len(data.answers)} 道",
        )

    if scale == "scl90":
        # SCL-90：只存「总量级」的几个数，**刻意不写 depression 字段** ——
        # 它的抑郁因子是 1~5 的均分，和 PHQ 的 0~27 不是一把尺子，
        # 写了就会被当成同一根曲线上的点。
        ans = [max(1, min(5, int(x))) for x in data.answers]
        total = sum(ans)
        gsi = total / len(ans)
        # 十项因子均分（1~5）。为什么要存：看板要能像精简版那样看「这张量表
        # 具体哪几项偏高」，只给一个 GSI 等于把 90 题的信息压成一个数。
        factors = {
            key: round(sum(ans[a:b]) / (b - a), 2)
            for key, _label, a, b in SCL_FACTORS
        }
        result = {
            "scale": scale,
            "kind": "scl90",
            "overallScore": total,
            "gsi": round(gsi, 2),
            "positive": sum(1 for v in ans if v >= 2),
            "factors": factors,
            "level": ("偏重" if gsi >= 2.5 else "中度" if gsi >= 2.0
                      else "轻度" if gsi >= 1.5 else "平稳"),
            "max": len(ans) * 5,
            "advice": ("这次自评的负荷偏重，建议尽快联系学校心理中心做进一步评估。"
                       if gsi >= 2.0 else
                       "整体在参考范围内，保持规律作息，隔一段时间再测一次。"),
        }
        db.add(Assessment(user_id=user.id, result=result))
        db.commit()
        return AssessOut(result=result)

    dep_n = 4 if scale == "phq-lite" else 9
    ans = [max(0, min(3, int(x))) for x in data.answers]      # 越界值夹到 0~3
    dep = sum(ans[:dep_n])
    anx = sum(ans[dep_n:])
    max_dep = dep_n * 3
    max_anx = (len(ans) - dep_n) * 3

    # 8 题版没有官方切点，沿用三等分；16 题版用 PHQ-9 / GAD-7 的原切点
    if scale == "phq-lite":
        grade = lambda s, mx: "偏高" if s >= mx * 0.66 else ("中等" if s >= mx * 0.33 else "较低")
        dep_level, anx_level = grade(dep, max_dep), grade(anx, max_anx)
        need_help = dep >= max_dep * 0.66 or anx >= max_anx * 0.66
    else:
        def grade_full(s, cuts, names):
            i = 0
            while i < len(cuts) and s >= cuts[i]:
                i += 1
            return names[i]
        dep_level = grade_full(dep, [5, 10, 15, 20], ["无明显", "轻度", "中度", "中重度", "重度"])
        anx_level = grade_full(anx, [5, 10, 15], ["无明显", "轻度", "中度", "重度"])
        need_help = dep >= 10 or anx >= 10

    result = {
        "scale": scale,
        "kind": "phq",
        "depression": dep, "anxiety": anx,
        "overallScore": max(dep, anx),
        "depressionLevel": dep_level, "anxietyLevel": anx_level,
        "max": max(max_dep, max_anx),
        "advice": ("你最近的情绪负荷有些重。请多关照自己，必要时和信任的人聊聊，"
                   "或联系学校心理中心获得专业支持。")
                  if need_help else
                  "整体状态还不错，继续保持规律作息与适度运动，照顾好自己。",
    }
    db.add(Assessment(user_id=user.id, result=result))
    db.commit()
    return AssessOut(result=result)
