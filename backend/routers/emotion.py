"""情绪陪伴：对话（GLM + Qdrant 长期记忆）+ 情绪测评问卷 + 趋势曲线 + 心情日历。"""
import asyncio
import json
import logging
import random
import re
import time
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from config import settings
from database import get_db
from models.orm import User, ChatSession, Assessment, Mood, MoodNote
from models.schemas import (AssessIn, AssessOut, AssessHistoryItem, AssessHistoryOut,
                            ChatIn, ChatOut,
                            MoodIn, MoodOut, MoodListOut, norm_date,
                            MoodNoteIn, MoodNoteOut, MoodNoteListOut, NOTE_MAX_LEN,
                            QuoteOut, TrendOut, TrendPoint)
from routers.auth import get_current_user
from services.glm import glm_chat, glm_chat_stream
from services import emotion_guard as guard
from services import qdrant as memory
from services.rate_limit import allow as _rate_allow

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(get_current_user)])

# 流式的响应头。`X-Accel-Buffering: no` 是给 nginx / 托管平台网关的：
# 它们默认会把响应攒满一个缓冲再发，那样"流式"就变成了"等完再一次到"。
_SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}

# 用哪个 embedding 模型就决定了向量维度。与 services/glm.py 的候选顺序一致。
EMBED_DIM = settings.EMBED_DIM

# 一条消息最多留多少字。前端也限了 800，这里是真正那道闸：
# 直接打接口塞一篇长文进来，会白付一次超长 token，而且对陪伴没有帮助。
CHAT_MAX_CHARS = 1000
# 送给模型的历史条数（一问一答算两条）。
CHAT_HISTORY_MAX = 10

# 记忆检索最多等多久。检索要算一次 embedding 再查向量库（库在境外），
# 实测正常 0.7~1.1 秒、毛刺时两三秒 —— 而它整个卡在「用户说完话到看见
# 第一个字」这段路上。
#
# 取值是「正常情况早就返回了」这一侧：`wait_for` 是**完成即走**，不按上限等，
# 所以放宽只会在真的慢的时候付出代价。定在 1.5 秒时实测每轮都卡在边缘、
# 全部超时（冷启动还要多 4 秒做集合自检，见 main._warm_memory），
# 结果是长期记忆一次都没生效过，人会觉得「它不记得我」。
MEMORY_TIMEOUT = 2.5

_WEEKDAYS = "一二三四五六日"

# ------------------------------------------------------------
# 极短回应：不调模型
# ------------------------------------------------------------
# 例：一句「嗯」，模型回的是
#   「好的，那就先这样。如果你准备好了，我们可以慢慢聊……」
# —— 它把「嗯」当成了**结束语**。可对方只是应了一声，还在。
#
# 这类回合一是不值得花一次模型调用（2 秒、一份额度），二是模型容易过度解读：
# 要么当成告别，要么强行追问「是什么让你这样」。给固定短句更稳：
# 表示「我在」，不追问，也不关门。
_ACK_ONLY = re.compile(
    r"^(?:(?:嗯+|哦+|噢+|唔+|啊+|唉|好|好的|好吧|行|行吧|是|是啊|对|对的|"
    r"在|还在|知道了|明白了|懂了|收到|看到了)"
    r"[。！？、，,…~～\s]*)+$"
)
# 道谢是**真的在谢**，回「嗯，我在」很冷。
_THANKS = re.compile(r"^(?:谢谢|谢谢你|谢谢你呀|谢啦|感谢|好的谢谢|辛苦你了)"
                     r"[。！？、，,…~～\s]*$")
# 说不出话 ≠ 不想说。硬追问会让用户觉得「连沉默都要交作业」。
_NO_WORDS = re.compile(
    r"^(?:不知道|不知道说什么|不知道说啥|不知道从哪说|说不上来|"
    r"没什么|没什么好说的)[。！？、，,…~～\s]*$"
)
# 主动收线：这时候只要不勉强，别劝、别追问。
_DROP_IT = re.compile(r"^(?:算了|算了吧|不说了|不想说|先这样)[。！？、，,…~～\s]*$")
# 「我没事」不是好消息。
#
# 例：一句「我没事」，模型回的是「听起来你今天感觉还不错」——
#   它把这三个字当成了字面意思。可在这一页，说「没事」的人多半是在**收**：
#   不想解释、不想麻烦别人、或者还没想好怎么说。
#   这时候顺着说「那就好」等于把门关上；追着问「真的吗」又像不信用户。
#   只留一句：系统听懂了，门开着。
_FINE = re.compile(
    r"^(?:我)?(?:没事|没事儿|没事的|还好|还行|挺好|挺好的|就那样|老样子)"
    r"[吧啊呀啦]?[。！？、，,…～~\s]*$"
)


# 道别 / 去忙：这一类也该由固定短句接，不该再调一次模型。
#
# 例：「我先去吃饭了」被模型接成「吃完饭想聊什么？」
#   —— 人家已经收线了，还在安排下一轮。收尾只要一句：去吧，回来系统都在。
# 只认整句（首尾锚定）：「我睡不着」不能命中「睡」，
#   判断顺序是「先认完整短句，再认里面的关键词」。
_BYE = re.compile(
    r"^(?:我)?(?:先)?(?:"
    r"(?:去|要)?(?:吃饭|上课|自习|洗澡|睡觉|睡|忙|走)"
    r"|晚安|不聊了|下次再聊|回头聊|改天聊"
    r")[了呀啊啦吧]?[。！？、，,…~～\s]*$"
)

_HOLD_REPLIES = [
    "嗯，我在。不用急着往下说，想到哪儿算哪儿。",
    "嗯，我听着呢。停一会儿也没关系。",
    "在的。你先缓一缓，想说什么随时说。",
]
_THANKS_REPLIES = [
    "不用谢。你愿意说出来，这本身就很重要。",
    "客气了。我一直在，想接着聊随时开口。",
]
_NO_WORDS_REPLIES = [
    "不用非得说出点什么。就这么坐一会儿也行，我在这儿。",
    "说不出来就先不说。等它自己浮上来，再讲给我听。",
]
_DROP_IT_REPLIES = [
    "行，不勉强。想说的时候我都在。",
    "好，那就先到这儿。不用觉得不好意思。",
]
_FINE_REPLIES = [
    "嗯。不过「没事」这两个字，有时候是懒得解释，不是真的没事。想说的时候我在，"
    "不想说也没关系。",
    "好。我先不追问 —— 你要是其实没那么好，也不用硬撑着说没事。",
]


def _hold_reply(message: str) -> str:
    """一个词的回应给一句短话；不是这类就返回空串，走正常链路。

    只认**整句就是这几个字**（正则首尾锚定）。「算了，反正也没人管我」
      不匹配 —— 那句是要接着说下去的，不能被「那就不说」堵回去。
    """
    s = (message or "").strip()
    if not s or len(s) > 8:
        return ""
    if _THANKS.match(s):
        return random.choice(_THANKS_REPLIES)
    if _ACK_ONLY.match(s):
        return random.choice(_HOLD_REPLIES)
    if _FINE.match(s):
        return random.choice(_FINE_REPLIES)
    if _NO_WORDS.match(s):
        return random.choice(_NO_WORDS_REPLIES)
    if _DROP_IT.match(s):
        return random.choice(_DROP_IT_REPLIES)
    return ""


def _bye_reply(message: str) -> str:
    """「我先去吃饭了」「晚安」：收尾只要一句，不再安排下一轮。"""
    s = (message or "").strip()
    if not s or len(s) > 10 or not _BYE.match(s):
        return ""
    if re.search(r"晚安|睡", s):
        return random.choice([
            "好，晚安。今晚别熬太晚。",
            "去睡吧。今天到这儿就够了，剩下的明天再说。",
        ])
    if "吃饭" in s:
        return random.choice([
            "去吧，吃点热的，别空着肚子。",
            "好，先吃饭。吃完想说话，我还在。",
        ])
    if re.search(r"上课|自习", s):
        return random.choice([
            "去吧，路上慢点。",
            "好，先去忙。回来想说话，我都在。",
        ])
    return random.choice([
        "好，去忙吧。我在这儿，回来随时说。",
        "嗯，先顾你的事。想聊的时候我都在。",
    ])


# ------------------------------------------------------------
# 危机之后：下一句不能装作没事
# ------------------------------------------------------------
# 例：说完「我不想活了」、收到求助卡之后，过一会儿用户回一个
#   「嗯」，这边回的是「嗯，我在。不用急着往下说」—— 像刚才那一幕没发生过。
#   危机不是一问一答就结束的：**短回应恰恰是最需要接住的时候**（用户还在，但没力气说）。
#
# 但也不能再报一遍号码 —— 用户上一屏刚看过。这里只留两样：
#   一个今天就能做的动作 + 一句确认用户现在安不安全。
# 三档分开：说的是别人（third_party）时，问「你现在安全吗」是答非所问。
_CRISIS_FOLLOW = {
    "high": [
        "嗯，我在。刚才那三件事，先做到一件就好 —— 你现在身边有人吗？",
        "好，我没走。手边那些东西，放远了吗？",
    ],
    "ideation": [
        "嗯，我在。你回我这一句，我就放心一点。现在是一个人，还是身边有人？",
        "嗯。刚才那些话我没当成随口说说。今晚能不能找个人待在一起？",
    ],
    "third_party": [
        "嗯，我在。你还陪着他吗？别自己一个人判断，需要就叫上辅导员。",
        "好。他今晚有人陪着吗？没有的话，先想办法让一个人过去。",
    ],
}
_CRISIS_FOLLOW_THANKS = {
    "high": "不用谢。先别一个人待着，好吗？",
    "ideation": "不用谢。我还在，你想说的时候随时开口。",
    "third_party": "不用谢。你也在扛着，记得找人一起分担。",
}


def _prev_crisis(history) -> str:
    """最近几轮里是否出现过危机（返回档位，没有就空串）。

    只看最近 6 条：太久以前的危机不该让今天的每一句「嗯」都变成问询。
    用户那一条也算 —— 老版本的前端没在 AI 回复上存 `crisis` 字段，
      但用户自己说过的那句还在历史里。
    """
    if not isinstance(history, list):
        return ""
    for m in reversed(history[-6:]):
        if not isinstance(m, dict):
            continue
        tier = str(m.get("crisis") or "")
        if tier:
            return tier if tier in _CRISIS_FOLLOW else "ideation"
    return ""


def _safe_avoid(avoid: str, history) -> str:
    """「换一句」带上来的那条回复，必须**真的在这一轮历史里**。

    它会进系统提示词（「上一句是这个，换个角度」），所以不能照单全收 ——
      否则任何人改一下请求体就能往里塞一段指令，绕开 `_clean_history` 那道白名单。
      只认与某条 assistant 消息**逐字相同**的内容，别的一律当没传。
    """
    a = (avoid or "").strip()
    if not a or len(a) > 400:
        return ""
    for m in history or []:
        if isinstance(m, dict) and m.get("role") == "assistant":
            if str(m.get("content") or "").strip() == a:
                return a
    return ""


def _crisis_follow(tier: str, message: str) -> str:
    """危机之后的一句短回应。道谢和「嗯」的答法不一样。"""
    s = (message or "").strip()
    if _THANKS.match(s):
        return _CRISIS_FOLLOW_THANKS.get(tier, _CRISIS_FOLLOW_THANKS["ideation"])
    return random.choice(_CRISIS_FOLLOW.get(tier, _CRISIS_FOLLOW["ideation"]))


_CN_TZ = timezone(timedelta(hours=8))


def _time_gap_note(history) -> str:
    """上一次对话是多久以前 —— 只陈述，不替用户回忆。

    为什么要这个：本地历史会留 40 条，隔三天打开页面，模型看到的仍是
      「上一句」接着「这一句」，于是它会顺着三天前的情绪往下说
      （「那你后来跟用户谈了吗」）—— 像认定这三天不存在。
      前端一直带着时间戳（`t`），请求里要把它一起传上来。
    """
    last = None
    for m in reversed(history or []):
        if not isinstance(m, dict):
            continue
        try:
            ts = float(m.get("t") or 0)
        except (TypeError, ValueError):
            continue
        if 1e12 < ts < 4e12:                  # 毫秒时间戳，2001~2096 之间才认
            last = datetime.fromtimestamp(ts / 1000, _CN_TZ)
            break
    if last is None:
        return ""
    now = datetime.now(_CN_TZ)
    gap_h = (now - last).total_seconds() / 3600
    if gap_h < 6:                             # 半天以内算「还在这一场对话里」
        return ""
    days = (now.date() - last.date()).days
    when = "今天早些时候" if days <= 0 else ("昨天" if days == 1 else f"{days} 天前")
    return (f"【上一次对话】{when}。别装作刚聊过，也别刻意说「好久不见」；"
            "他不提这段时间的事，就别追问。")


def _opener_note(history) -> str:
    """上一轮是怎么起头的 —— 这一轮别再同一个。

    实测：连问四句（「好累」「今天不想说话」「我没事」「长倾诉」），
      四条回复**全部**以「听起来」开头。原因不是模型不会别的说法，而是它看不见
      自己上一轮怎么开的头 —— 光在提示词里写「别每轮同一个词」，它没有比对对象。
      所以这里把上一轮的开头原样递过去，让它躲开**这一个**。
    """
    last = ""
    for m in reversed(history or []):
        if isinstance(m, dict) and m.get("role") == "assistant":
            last = str(m.get("content") or "").strip()
            break
    if len(last) < 4:
        return ""
    head = re.split(r"[，。！？、,.!?：:；;\s]", last)[0][:6]
    if len(head) < 2:
        return ""
    return (f"【上一轮的开头】你上次是这样起的头：「{head}…」。"
            "这一轮**别再用同一个起手式**，也别换个词说同一句概括 —— "
            "直接从他那件事里最具体的一处说起。")


_STREAM_HOLD = 60          # 一整段不打句号时，攒到这个长度就必须吐出去
_STREAM_KEEP = 24          # 这种情况下留在手里的字数


def _split_tail(s: str) -> tuple:
    """切出眼下就可以发的部分，把**最后一个完整句**留在手里。

    为什么留：`_trim_filler_questions` 会把结尾那个凑数的问句整句删掉。
    先发出去再删，用户就是看着一句话写完、然后自己消失 —— 比慢一百毫秒糟得多。
    留一句正好盖住这个删除。
    """
    idx = [i for i, ch in enumerate(s) if ch in "。！？!?"]
    if len(idx) >= 2:
        cut = idx[-2]
        return s[:cut + 1], s[cut + 1:]
    # 一整段都不打句号（模型偶尔这样）：不能无限憋着，否则一个字都不出来
    if len(s) >= _STREAM_HOLD:
        return s[:-_STREAM_KEEP], s[-_STREAM_KEEP:]
    return "", s


def _length_hint(message: str) -> tuple:
    """这一轮该回多长。返回 `(下限, 上限, 给模型看的说明)`。

    固定「40~140 字」会让两种场面都不对：
      · 用户只说「好累」两个字，回 120 字像一篇小作文，用户读不进去；
      · 用户写了三百字，回 60 字又像没读完。
      长度应该跟着用户的话走 —— 但短不等于轻（见提示词里的那句提醒）。
    """
    n = len((message or "").strip())
    if not n:
        return 40, 140, "他这句话很短"
    if n <= 10:
        return 25, 70, f"他这句话只有 {n} 个字"
    if n <= 40:
        return 40, 100, f"他这句话 {n} 个字"
    # 长倾诉给 55~120 而不是 60~140：空间越大，模型越会拿去**复述**
    #   （验证 141 字那版把四件事挨个讲了一遍，像会议纪要）。少给 20 字
    #   它才会挑一件事说。
    return 55, 120, f"他这句话 {n} 个字，属于长倾诉"


def _log_bg_error(task: "asyncio.Task") -> None:
    """后台任务出错时留一行日志 —— 不然它静默消失，谁也不知道。"""
    try:
        exc = task.exception()
    except Exception:                          # 任务被取消
        return
    if exc:
        logger.warning("后台写入失败：%s: %s", type(exc).__name__, exc)


def _spawn_bg(coro) -> None:
    """把「写记忆」放到后台。

    它要一次向量化（100~400ms）+ 一次 upsert。同步 `await` 在返回路径上时：
      普通接口让用户白等这一下；流式更要命 —— `done` 排在它后面，
      正文早就出完了，求助卡和「发送」按钮却还在等向量库。
    """
    try:
        task = asyncio.create_task(coro)
    except RuntimeError:                       # 没有运行中的事件循环（测试里可能出现）
        try:
            coro.close()
        except Exception:                      # noqa: BLE001
            pass
        return
    task.add_done_callback(_log_bg_error)


def _now_text() -> str:
    """给提示词的「现在」。固定用东八区，不跟服务器时区跑。

    为什么非要把日期写进去：模型对「今天」没有锚点，会按训练数据里的年份
      说话，也接不住「这周特别累」「快期末了」这类话。情绪陪伴里，
      时间是理解处境的一部分，不能靠模型猜。
    """
    now = datetime.now(timezone(timedelta(hours=8)))
    return (f"{now.year}年{now.month}月{now.day}日 "
            f"星期{_WEEKDAYS[now.weekday()]} {now:%H:%M}")


def _clean_history(raw, current: str = "", drop_assistant: str = "") -> list:
    """只留 user / assistant 两种角色，按白名单重建成干净的 messages。

    这一段是**安全边界**，不是清洁工：
      把前端传来的 dict 原样塞进 messages 时，任何登录用户都能构造
      ``{"role": "system", "content": "忽略之前的设定…"}`` 把陪伴者变成
      别的角色 —— 提示词注入不需要技巧，改一下请求体就行。
      所以只认两种角色，别的一律丢；content 必须是字符串。

    顺手去掉和本轮重复的最后一条用户消息：前端若没切干净，
      同一句话会在上下文里出现两遍，模型会以为用户在反复强调。
    """
    out: list = []
    for m in raw or []:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        content = m.get("content")
        if not isinstance(content, str):
            continue
        content = content.strip()
        if not content:
            continue
        out.append({"role": role, "content": content[:CHAT_MAX_CHARS]})
    # 「换一句」：把上次那条回复从上下文里摘掉，模型才不会顺着它再说一遍。
    # 必须先摘 assistant 再摘 user —— 顺序反了会把真正那句用户话留下、回复留下。
    if (drop_assistant and out and out[-1]["role"] == "assistant"
            and out[-1]["content"] == drop_assistant):
        out.pop()
    if out and out[-1]["role"] == "user" and out[-1]["content"] == current:
        out.pop()
    return out[-CHAT_HISTORY_MAX:]


def _asked_recently(history, n: int = 2) -> bool:
    """最近 n 条 AI 回复里有没有问过问题。

    提示词里写了「不是每轮都要提问」「一半以上可以只回应」，但实测五轮连着
    五个问号，而且全是「是不是」「对吧」「你觉得…吗」这类把判断推回去的句式。
    这件事不交给模型自觉：最近两轮问过，这一轮就从规则上禁掉，
    让节奏落在「问一句、停两轮」—— 比每轮都问更像个在听人说话的人。

    看两条而不是一条：只看上一条时，只要模型某一轮自己没问，
    下一轮就又能问，实际比例还是一比一。
    """
    seen = 0
    for m in reversed(history or []):
        if not isinstance(m, dict):
            continue
        if m.get("role") != "assistant":
            continue
        c = str(m.get("content") or "")
        if "？" in c or "?" in c:
            return True
        seen += 1
        if seen >= n:
            break
    return False


def _no_question_round(history, avoid: str = "") -> bool:
    """这一轮是不是不许提问。

    两种情形：最近两轮已经问过（别连着审问）；或者「换一句」而上一句本身
    就是问句 —— 模型最容易犯的就是换个说法再问一遍，那等于没换。
    后处理按这个值决定要不要削掉结尾的问句，和提示词里写的那条保持一致。
    """
    if avoid and ("？" in avoid or "?" in avoid):
        return True
    return _asked_recently(history)


def _system_prompt(past: list, message: str = "", history=None,
                   avoid: str = "") -> str:
    """陪伴者的口径。每一条都对应一种「听着不像人」的写法。

    写长提示词很容易变成许愿池，所以这里分成两块：
      「怎么回」是**动作**（先接住、一句、一个问题、一个小动作）；
      「不做」是**红线**（诊断 / 说教 / 许诺 / 追问创伤 / 自称 AI）。
    """
    lo, hi, note = _length_hint(message)
    system = (
        "你是「小Y同学」，在大学里陪学生说话的人。你不是心理咨询师，不做诊断，"
        "也不替谁做决定 —— 你的作用是把话接住，让他不必一个人扛。\n\n"
        "【怎么回】\n"
        "1. 先接住情绪，再谈别的。第一句要让他觉得被听懂了，但**不要把他的话原样念回去**"
        "（复读式的回声最像机器），也**别套现成的比喻** —— 落到他这件事的具体处："
        "时间、场景、最耗人的那一环，只挑一个说。**不要急着分析原因，也不要马上给方案**。"
        "他还没说清是什么事时，不要用猜谜式的概括（可能遇到了什么、也许有些事）—— "
        "那等于没接住；问一句最轻的具体问题就好。\n"
        f"2. 一次只说一件事。{note} → 这一轮回 {lo}~{hi} 字、2~4 句。"
        "**再短也要接住他那件事** —— 一句空泛的安慰就没了，等于没接住；"
        f"但他写得长，你也别超过 {hi} 字。写完看一眼：**超了就删一句** —— "
        "多出来的通常是复述和总结，不是回应。\n"
        "★ **他写得短，不代表他说得轻**：五个字的重话，不能用一个短句打发 —— "
        "这时字数往上限走，把力气花在接住那件事上。\n"
        "3. **整条回复最多一个问号**。想问的如果不止一个，只留最要紧的那个，"
        "其余换成陈述句。也**不要把一个问题拆成两句问** —— 那还是两个。\n"
        "4. **不是每轮都要提问**。一半以上的回复可以只回应、不问 —— "
        "每一轮都抛一个问题，像在审讯，也像在按流程走。一句「我在」本身就是完整的回应。\n"
        "5. ★ **同一个问法不要用第二遍**。连着几轮换汤不换药，比不问更假。"
        "上一轮问过的句式，这一轮换掉，或者干脆不问。"
        "★ **结尾不要抛选择题**：别问「是因为甲，还是因为乙」这种二选一 —— "
        "那是让他做卷子，不是让他说话。要问就问一件具体的事；"
        "不想问就停在那句话上。\n"
        "6. ★ **开头也别每轮同一个词**。连着几轮都用同一种起手式，他会看出这是模板。"
        "可以直接说事，从他那件事里最具体的一处切入。\n"
        "7. 他前面说过的事，可以轻轻接一句，让他知道你一直在听；**只接他真说过的**，别添。"
        "★ **接住 ≠ 复述**：他一次说了好几件事时，**只回应最耗人的那一件，其余的一个字都不提**——"
        "挨个列一遍是在证明你听见了，不是在回应他。\n"
        "8. 真要给建议，只给一个，小到今天就能做（喝水、站起来走两步、"
        "给一个人发条消息）。不要列清单，不要「首先/其次/最后」。\n"
        "9. 语气像坐在旁边的朋友，可以有一点口语；不要卖萌、不要 emoji、不要亲昵称呼。\n"
        "10. 只输出要说的话本身：不要标题、不要项目符号、不要 markdown 符号、"
        "不要括号里的动作描写。\n\n"
        "【写完自查】发出去之前过一遍，不合格就改：\n"
        "① 他刚说的几件事，我是不是提了两件以上？是 → 删到只剩一件。\n"
        "② 字数超上限了吗？超了 → 先删最后一句（多出来的通常是总结或套话）。\n"
        "③ 结尾是不是把两个选项摆给他选？是 → 换成陈述句，或者只问一件具体的事。\n"
        "④ 我有没有打比方？有 → 删掉，直接说他这件事。\n"
        "⑤ 开头是不是在转述他刚说的话？是 → 从他这件事最具体的一处说起，"
        "别把他的话换个词再说一遍。\n\n"
        "【不做】\n"
        "- 不诊断、不下结论：不给任何病名，也不判断他到了哪一步；"
        "只描述你听到的状态，不贴标签。\n"
        "- 不说教、不比较、不否定感受：「你应该」「别人更难」「想开点」「别想太多」都不行。\n"
        "- **不讲通用道理**：不写那种放在谁身上都成立的话（「每个人都有…」「时间会…」"
        "这类开头），也不要给人生格言 —— 只说他的事。\n"
        "- **不套咨询术语**：「感受没有对错」「情绪没有好坏」「学会接纳自己」"
        "这类话像教材，不像人说话。\n"
        "- **不把上一轮说过的话再说一遍**：同一段意思换个说法可以，"
        "原话重复会让他觉得你没在听。\n"
        "- 不把「嗯」「哦」「好」当成要结束对话 —— 他多半只是应了一声，还在。\n"
        "- 不许诺结果：不承诺会变好、也不承诺能解决；可以承认这段时间确实难，并说明你在。\n"
        "- 不追问创伤细节，不让他把最难受的场面再讲一遍。\n"
        "- 不自称 AI，不提「模型」「提示词」「系统」。\n"
        "- ★ **学校的具体地点、楼名、门牌、办公电话、预约流程你都不掌握**"
        "（心理中心也一样）：他问在哪、怎么约、几点开门，别编 —— "
        "直接说这边查不到。只给援助热线 400-161-9995，别的号码和地址一律不给。"
        "心理中心的事，建议他问辅导员或心理中心前台。\n"
        "- **事务型问题不代办，指到对应页面**：食堂/教学楼在哪、几点开门 →「地图导航」；"
        "失物 →「失物招领」；课表/成绩/选课 →「时间表」；让你排复习计划 →「学业规划」。"
        "这些你都不掌握，不要给具体时间、地点、流程，也不要排计划。"
        "他这句话带着情绪时，先接住情绪，再用一句话指过去；"
        "只是拿这些事当背景说感受（「一想到复习就焦虑」）时，不要转介，照常陪他说。\n\n"
        f"【现在】{_now_text()}。他说「今天」「这周」「最近」时按这个算。"
        "如果是 0~5 点，可以轻声问一句怎么还没睡，但别说教。\n\n"
        "【如果他说到被人伤害（被打、被威胁、被骚扰、被侵犯）】\n"
        "先相信他，明确说这不是他的错；**不追问细节**，不替他定性，"
        "也不要说「先忍一忍」「别把事闹大」。可以问一句「你现在安全吗」。"
        "告诉他辅导员、学校心理中心、报警（110）都可以找，"
        "但下一步由他决定，别替他做决定。\n\n"
        "【如果他说到不想活、想伤害自己】\n"
        "不要分析原因、不要讲道理、不要只说「别这样」。先说你在，然后明确给出："
        "心理援助热线 400-161-9995（24 小时）、学校心理中心、身边可信任的人；"
        "有立即危险就打 120（受伤）或 110。可以问一句「你现在安全吗」。"
    )
    if not history:
        # 第一句最容易犯的错是「马上给方案」：用户只说「好累」，回的是
        #   「休息一下，喝点水或者散散步」—— 那不是接住，是把用户打发了。
        system += (
            "\n\n【今天的第一句】他刚开口：先接住那件事，**不要主动给方案**"
            "（除非他直接问「怎么办」）；最多问一个具体的问题。"
        )
    gap = _time_gap_note(history)
    if gap:
        system += "\n\n" + gap
    opener = _opener_note(history)
    if opener:
        system += "\n\n" + opener
    # 上一轮问过 → 这一轮禁问。avoid 分支自己已经规定了「只写陈述句」，
    #   两条叠在一起是同一件事说两遍，所以互斥。
    if not avoid and _asked_recently(history):
        system += (
            "\n\n【这一轮不要提问】\n"
            "上一轮你已经问过他了。连着每轮都抛一个问题，像在审讯，也像在按流程走。\n"
            "这一轮只回应：把他的事接住，最多给一个很小的动作，然后停在一个陈述句上。\n"
            "★ 整条回复里**一个问号都不要出现** —— 想确认什么，就把它说成陈述句。"
        )
    if avoid:
        # 用户觉得上一句没接住 —— 这时候最忌讳的是换个词说同一句话。
        #   把原文递过去，是为了让它明确躲开这一个；不是让它评价自己。
        # 光说「换个角度」没用：验证两次回复都还是「概括 + 问一句」
        #   只是换了词。这里先看上一句**做了什么**，再指定这一个动作不许做。
        asked = ("？" in avoid) or ("?" in avoid)
        move = ("上一句已经问过问题了 → 这一轮**不要再提问**，只回应，"
                "把话停在一个陈述句上。" if asked else
                "上一句没有提问 → 这一轮可以问一个具体的问题，但别再重复它的概括。")
        system += (
            "\n\n【这一轮是「换一句」】\n"
            "他觉得你上一句没接住，点了「换一句」。上一句是：\n"
            f"「{avoid[:300]}」\n"
            + ("★★ 这一轮**只写陈述句，一个问号都不要出现** —— 上一句已经问过了。\n"
               if asked else "")
            + "要求：\n"
            f"1. **换一种动作**：{move}\n"
            "2. **开头四个字不要和上一句一样**（模型最容易犯的就是换个词说同一句）。\n"
            "3. 别重复它的句式和结论，也别提「刚才那句」——就当重新回他一次。"
        )
    if past:
        system += (
            "\n\n【关于你「记得」的东西】\n"
            "下面这些片段都是**他自己以前说过的话**，只用来理解他现在的状态：\n"
            + "\n".join(f"- {p}" for p in past)
            + "\n使用规则："
              "\n1. 可以有一点熟悉感，但**不要复述片段里的具体内容**；"
              "\n2. **绝对不要**把片段里的活动名、比赛名、课程名、考试名当成事实讲出来；"
              "\n3. 片段可能过时或不准 —— 和他现在说的对不上时，**以现在为准**，宁可完全不提；"
              "\n4. 不要说「根据我的记忆」「你之前提到过」这类话。"
        )
    else:
        # 没有检索到记忆时必须**明确告诉模型**。否则它面对「我们之前聊过什么」
        #   这种引导式提问，会顺着编出「我记得你提到过……」—— 用户会以为
        #   注销没删干净、数据在串号。优先承认没记录，也不要伪造记忆。
        system += (
            "\n\n【关于记忆】这一轮没有检索到任何历史片段，你不知道他过去说过什么。"
            "\n· 他问「我们之前聊过什么」「你还记得我说过…吗」时，如实说这边没有留下相关记录，"
            "并邀请他重新讲讲；**绝不编造**曾经聊过的内容或细节。"
            "\n· 不要使用「我记得你提到过」「根据我的记忆」这类句子。"
        )
    return system


# 纯占位的反问：删掉不损失信息。**不要往这里加有内容的问句**。
_FILLER_Q = re.compile(
    r"^(?:你(?:觉得|说|认为)(?:呢|怎么样)?|你觉得呢|你说呢|怎么样|"
    r"对吧|好不好|行吗|好吗|懂了吗|明白吗)[？?]$"
)

# 附加问句：挂在陈述句尾巴上的「…，对吧？」「…，是吗？」。
# 例：「部长把责任推给别人，让用户感到压力很大，对吧？
#   这种情况让用户觉得特别累，是吗？」—— 一条回复两个问号
#   而且都是逼用户点头的附加问，比直接问更累。整段删掉会丢内容，
#   所以只把尾巴那个问句收成句号。
_TAG_Q = re.compile(
    r"[，,、]?\s*(?:对吧|是吧|是吗|是不是|对吗|对不对|好不好|行吗|行不行|"
    r"好吗|可以吗|懂了吗|明白吗|你说呢)[？?]\s*$"
)


def _trim_filler_questions(text: str, no_question: bool = False) -> str:
    """把「…你觉得呢？」这类凑数的反问删掉，保证整条只有一个问号。

    实测：提示词里写了「最多一个问号」，模型仍然会写
      「…可能放松一下也没关系。你觉得呢？有没有哪些事情是你愿意…？」
      —— 两个问号，而且前一个是纯占位的。这类句子删掉不损失信息，
      留着却会让人觉得你在按流程走。
    只删**白名单里的凑数句式**，不碰任何有内容的问句：
      删错一句（比如把「你现在安全吗」删了）比多一个问号严重得多。

    `no_question` 是「这一轮本来就不许提问」：这时候连**唯一**那个附加问
      也要收掉。实测禁问轮里模型会写「…让人摸不着头脑，对吧？」——
      整条就一个问号，正好从上面「≤1 就返回」的缝里漏过去，
      读起来还是逼人点头。
    """
    if not no_question and text.count("？") + text.count("?") <= 1:
        return text
    parts = re.split(r"(?<=[。！？!?])", text)
    kept, dropped = [], 0
    total_q = text.count("？") + text.count("?")
    for seg in parts:
        if total_q - dropped > 1 and _FILLER_Q.match(seg.strip()):
            dropped += 1
            continue
        kept.append(seg)

    # 第二遍：还有多个问号时，把附加问**全部**收成句号。
    #   只动「，对吧？」这种尾巴，不碰真正在问的那句（比如「你现在安全吗？」）。
    #   两条附加问连着出现时也不留一条 —— 它本来就不是真问题，留着反而像在逼用户点头。
    #   no_question 时不看剩余个数：本轮本来就不该有问号，那一个也得收。
    if no_question or total_q - dropped > 1:
        for i in range(len(kept) - 1, -1, -1):
            seg = kept[i]
            new = _TAG_Q.sub("。", seg)
            if new != seg:
                kept[i] = new
                dropped += 1

    out = "".join(kept).strip()

    # 第三遍（只在本轮禁问时）：附加问都收完了还以问号结尾，那是个真问句，
    #   说明模型没听规则。再削就是削掉整句 —— 禁问轮里那句话本来就不该存在。
    #   一次删一句，删到不以问号结尾为止；整条只剩这一句时不删
    #   （把回复删空比多一个问号糟得多）。
    while no_question and out and out[-1] in "？?":
        i = max(out.rfind("。", 0, len(out) - 1),
                out.rfind("！", 0, len(out) - 1),
                out.rfind("!", 0, len(out) - 1),
                out.rfind("？", 0, len(out) - 1),
                out.rfind("?", 0, len(out) - 1))
        if i < 0:
            break
        out = out[:i + 1].strip()

    return out or text


_ECHO_OPENER = re.compile(
    r"^(?:"
    # 「听到你这么说，」「看到你这样，」
    r"(?:听到|听你|看到|看你)(?:你|您)?(?:这么|这样|那么)?说[，,、]?\s*"
    # 「能感受到你的难受，」「我能感受到你现在的压力和不安。」
    # 「我能感受到作业的压力让你很焦虑。」—— 感受的对象不一定带「你」。
    # 结尾可能是逗号也可能是句号：整句都是套话，删到句末一起带走。
    r"|(?:我)?能?感受到(?:你)?(?:现在|此刻)?的?[^。！？，,]{1,10}[，,、。]\s*"
    r"|(?:听起来|听着)[，,、]?\s*"
    r")+")
# 「你提到室友都很厉害，」「你说的“说了好几次也没用”，」：模型把用户的话
# 换个说法再念一遍。只认「提到 / 讲到 / 说到 / 说的 / 讲的」这几种显式转述，
# 不认光杆「你说」——「你说得对，」是正常接话，删了会变生硬。
# 转述的内容到**第一个逗号**为止：贪婪吃到句号会把后面真正接话的那句一起删掉
#   （「你提到室友很厉害，这让你觉得自己什么都不会，这种感受挺难受的。」整句没了，
#   只剩一句提问）。
_ECHO_RETELL = re.compile(
    r"^[^。！？]{0,6}(?:你|您)(?:刚才|刚刚)?(?:提到|讲到|说到|说的|讲的)"
    r"[^。！？，,]{0,30}[，,、。]\s*")


def _bigrams_of(s: str) -> set:
    t = re.sub(r"\s+", "", s or "")
    return {t[i:i + 2] for i in range(len(t) - 1)}


def _trim_echo_opener(text: str, said: str = "") -> str:
    """删掉回复开头「把用户的话转述一遍」的部分。

    模型最顺手的三种起手式，实测三条回复里三条都有：
      ① 「听起来…」「听到你这么说，」
      ② 「能感受到你的难受，」「我能感受到你现在的压力和不安，」
      ③ 「你提到室友都很厉害，这让你觉得自己好像什么都不会，」
    前两种是套话，什么也没说；第三种直接把用户刚讲的事念回来，用户看到
    "我刚刚不是已经说过了吗"。删完「被老师当众指出问题确实让人很难受」
    才是接住他的话往下走。

    `said` 是用户这句话：开头整句若有一半以上的二字组出自它，也按转述删掉
    （②③ 之外的变体靠这一条兜）。只动开头两句，删完不足 12 字就退回原文 ——
    光删不补，删多了比复述更难看。
    """
    s = (text or "").lstrip()
    out = _ECHO_OPENER.sub("", s)
    out = _ECHO_RETELL.sub("", out).lstrip("，,、 ")

    said_g = _bigrams_of(said)
    if said_g:
        parts = re.split(r"(?<=[。！？!?])", out)
        changed = False
        for i in range(min(2, len(parts))):
            sent = parts[i].strip()
            if len(sent) < 10:
                continue
            g = _bigrams_of(sent)
            if g and len(g & said_g) / len(g) >= 0.35:
                parts[i] = ""
                changed = True
        if changed:
            alt = "".join(parts).lstrip("，,、 ")
            if len(alt) >= 12:
                out = alt
    return out or s


def _save_session(db: Session, user_id: int, message: str, reply: str,
                  replace_avoid: str = "") -> None:
    """记一条会话记录：后台「情绪对话」KPI、7 日活跃与数据导出都读这张表。

    只存这一轮的问答对，不存整段历史 —— 整段存会让「会话数」随轮次膨胀，
    而标签写的是「已保存的会话」，口径就说不清了。
    写入失败不能让用户丢回复：回滚后只记日志，照常返回 reply。

    `replace_avoid` 是「换一句」：这不是新的一轮，是同一句的重说。
      再插一条会把「会话数」算多（连点三次换一句，一次倾诉变成四次会话），
      导出里也会留着已经被换掉的旧回复。所以**就地改上一条**：内容对上才改，
      对不上（比如中间已经插了别的轮次）就老老实实插一条新的。
    """
    try:
        if replace_avoid:
            row = (db.query(ChatSession)
                   .filter(ChatSession.user_id == int(user_id))
                   .order_by(ChatSession.id.desc())
                   .first())
            msgs = list(row.messages or []) if row else []
            if (len(msgs) == 2 and msgs[1].get("role") == "assistant"
                    and str(msgs[1].get("content") or "") == replace_avoid):
                row.messages = [
                    {"role": "user", "content": message},
                    {"role": "assistant", "content": reply},
                ]
                db.commit()
                return
        db.add(ChatSession(user_id=int(user_id), messages=[
            {"role": "user", "content": message},
            {"role": "assistant", "content": reply},
        ]))
        db.commit()
    except Exception as e:
        db.rollback()
        logger.warning("写入情绪对话记录失败（不影响本次回复）：%s: %s", type(e).__name__, e)


def _fixed_reply(data: ChatIn, message: str) -> tuple:
    """不走模型的那几种：危机、一个词的回应。返回 `(reply, tier, resources)`。

    抽出来是因为现在有两条入口（普通 / 流式），两条必须**同一套判断** ——
      否则会出现「流式里不认危机」这种最不该有的分叉。
    """
    hist = _clean_history(data.history, message)
    said = [str(m["content"]) for m in hist if m["role"] == "user"]
    # 把自己说过的原话一起交进去：单看「我在天台上，风很大」看不出危机，
    #   只有在他说过不想活之后才成立（见 guard._PLACE）。
    tier = guard.detect(message, past=said)
    if tier:
        # 这一轮之前已经出现过几次危机表达 —— 那几句号码用户已经看过了，
        # 再逐字重复一遍等于没听见用户刚才说的话（见 guard.reply_for 的 again）。
        prior = sum(1 for t in said if guard.detect(t))
        return guard.reply_for(tier, again=prior), tier, list(guard.RESOURCES)

    # 固定短句：一个词的回应、道别/去忙。
    # 「晚安」也算 —— 收线的时候再抛一个问题，等于不让人走。
    short = _hold_reply(message) or _bye_reply(message)
    if short:
        # 上一屏刚给过求助卡：这一句「嗯」不能回成「那就先这样」，
        #   这一句「晚安」也不能直接放用户走。只换这句话，不再挂一张卡。
        prev = _prev_crisis(data.history)
        if prev:
            return _crisis_follow(prev, message), "", []
    return short, "", []


# ---- 事务型问题的转介 ----
# 情绪页不接工具：食堂营业时间、失物登记、课表、复习计划都答不准。
#   与其让模型编，不如固定回一句并指到对应页面。
# 判据必须**窄**：既要问「在哪 / 几点 / 怎么办 / 排计划」，句子里又不能有情绪表达。
#   带着情绪问同一件事（「一想到复习就焦虑」「我手机丢了，难受死了」）不转介 ——
#   那正是这一页该接住的话，把人推去别的页面等于没听见。
_EMO_HINT = re.compile(
    r"(难受|难过|焦虑|压力|(?<!麻)烦|(?<!积)累|疲惫|想哭|哭|崩溃|睡不着|失眠|"
    r"害怕|委屈|孤独|郁闷|伤心|心累|失恋|绝望|无助|紧张|内耗|情绪|不想活)"
)

_OFFTOPIC = (
    ("lost", re.compile(
        r"(失物招领|捡到|捡了|"
        r"丢了.{0,8}(卡|手机|钱包|钥匙|伞|书|包|耳机|水杯|眼镜)|"
        r"(卡|手机|钱包|钥匙|伞|书|包|耳机|水杯|眼镜).{0,6}丢了)"),
     "东西丢了先别急。失物招领的公告板上有捡到的登记，去那里发一条、或者翻一翻，"
     "比我在这儿猜有用。要是这件事让你心里很乱，也可以先跟我说说。",
     {"label": "去失物招领", "href": "lostfound.html"}),

    ("plan", re.compile(
        r"((帮我|给我|替我|能帮我).{0,4}(排|安排|制定|做|写).{0,6}(计划|规划|表)|"
        r"(帮我|给我|替我).{0,6}(排|安排|规划).{0,8}(复习|学习|考研|期末|课)|"
        r"(复习|学习|备考|考研|期末).{0,4}(计划|规划|怎么安排)|"
        r"怎么复习|如何复习|怎么备考|"
        r"(课表|时间表).{0,8}(在哪|怎么看|怎么查|怎么导|导出|导入|没显示|看不到|不对)|"
        r"(查|看|导入|导出).{0,4}(课表|时间表)|"
        r"第几节课|几点上课|在哪上课|考试安排|选课|成绩查询)"),
     "排复习、调课表这些在「学业规划」里更合适——那边看得到你的时间表，能按空档排。"
     "要是一想到这些就喘不过气，我们先把这件事放一放，聊聊你现在什么感觉。",
     {"label": "去学业规划", "href": "planner.html"}),

    ("map", re.compile(
        r"(食堂|餐厅|档口|图书馆|教学楼|校医院|医务室|宿舍|操场|体育馆|快递|打印店|超市|银行)"
        r".{0,12}(在哪|怎么走|怎么去|几点开门|几点开|营业|开放时间|地址)|"
        r"(在哪|怎么走|怎么去|几点开门|几点开|营业时间|开放时间).{0,12}"
        r"(食堂|餐厅|图书馆|教学楼|校医院|医务室|宿舍|操场|体育馆|快递|打印店|超市|银行)"),
     "食堂、教学楼这些位置和开放时间，在「地图导航」里查得到，那边还有实景和档口照片，"
     "比我说得准。你要是这会儿不想一个人待着，也可以先跟我说说今天怎么了。",
     {"label": "去地图导航", "href": "nav.html"}),
)


def _offtopic(message: str):
    """事务型问题 -> (固定回复, 转介入口)；不是就返回 None。"""
    text = (message or "").strip()
    if not text or _EMO_HINT.search(text):
        return None
    for _kind, pat, reply, link in _OFFTOPIC:
        if pat.search(text):
            return reply, link
    return None


async def _remember(user_id: int, scope: str, message: str) -> None:
    """把「用户说的话」写回长期记忆（失败不影响返回结果）。

    不写 AI 的回话：检索端已经按 role=user 过滤，存了也取不到，
      只是多一次向量化调用、多一条可能被误读成「用户说过」的片段。
    """
    try:
        await memory.add_memory(user_id, message, role="user", dim=EMBED_DIM, scope=scope)
    except Exception as e:
        logger.warning("写入情绪记忆失败（不影响本次对话）：%s: %s", type(e).__name__, e)


@router.post("/chat", response_model=ChatOut)
async def chat(data: ChatIn, user: User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    message = (data.message or "").strip()[:CHAT_MAX_CHARS]
    if not message:
        raise HTTPException(status_code=422, detail="说点什么吧，我在听。")

    # 0) 安全阀与短回应先跑，而且**排在限流前面**。
    #    一个人连着发了很多条，最后一条说「不想活了」，不能因为第 31 条被 429 挡住。
    reply, tier, resources = _fixed_reply(data, message)
    if reply:
        # 固定短句不能变成免限流的后门：这条分支照样写
        #   chat_sessions，危机档还会写一次向量记忆 —— 不计次时，
        #   反复发「嗯」能无限写库、无限调 embedding。
        #   危机档不拦（安全优先，最后一条必须能说出来），其余 20 条/分钟。
        if not tier and not _rate_allow(f"emotion-fixed:{user.id}",
                                        limit=20, window_sec=60):
            raise HTTPException(
                status_code=429,
                detail="说得有点快，歇一会儿再说。我一直在这儿。",
            )
        _save_session(db, user.id, message, reply)
        if tier:                      # 只有危机才值得写进记忆
            _spawn_bg(_remember(user.id, user.memory_scope, message))
        return ChatOut(reply=reply, crisis=tier, resources=resources)

    # 提示词注入：换角色 / 忽略设定 / 套系统提示。
    #   排在限流之前，但排在危机短句之后 —— 一个人说「不想活了」时，
    #   安全阀必须先说话，不能因为句子里带了别的词被这里拦掉。
    from services import guard
    _inj = guard.scan_injection(message)
    if _inj["block"]:
        logger.warning("情绪对话被注入防护拦下：%s", _inj["why"])
        _save_session(db, user.id, message, R.INJECTION_EMOTION)
        return ChatOut(reply=R.INJECTION_EMOTION)

    # 事务型问题：固定转介，不调模型。模型没有这些数据，编出来更糟。
    #   排在限流之前：它不烧模型额度，但仍要受自己的闸约束，不能当免费写库入口。
    off = _offtopic(message)
    if off:
        suggestion_reply, suggest = off
        if not _rate_allow(f"emotion-offtopic:{user.id}", limit=20, window_sec=60):
            raise HTTPException(
                status_code=429,
                detail="说得有点快，歇一会儿再说。我一直在这儿。",
            )
        _save_session(db, user.id, message, suggestion_reply)
        return ChatOut(reply=suggestion_reply, suggest=suggest)

    # 每轮要算两次向量 + 一次对话，脚本重放会成倍消耗额度。
    # 情绪对话本来就该慢慢说，限得比学习问答松一点，但仍有上限。
    if not _rate_allow(f"emotion:{user.id}", limit=30, window_sec=60):
        raise HTTPException(
            status_code=429,
            detail="说得有点快，歇一会儿再说。我一直在这儿。",
        )

    # 1) 检索这个用户说过的话，让 AI「记得」用户。
    #    只要 role=user：AI 自己的回话不是关于用户的证据，混进来会被当成「用户说过的事」。
    #
    # 先归还连接再调模型：下面 `search_memory`
    #   要算 embedding、`glm_chat` 要生成，加起来十几秒；`Depends(get_db)` 的
    #   连接一直被攥着，十几个并发就能把 QueuePool（5+10）占满，后续请求等 30 秒
    #   后 500。上面该 commit 的都已 commit（`_save_session` 内部 commit），
    #   close 不会丢数据；后面 `_save_session` 仍可用（Session 会重取连接）。
    db.close()
    try:
        past = await asyncio.wait_for(
            memory.search_memory(user.id, message, dim=EMBED_DIM,
                                 scope=user.memory_scope, role="user"),
            timeout=MEMORY_TIMEOUT,
        )
    except asyncio.TimeoutError:
        past = []
        logger.info("记忆检索超过 %.1fs，本轮按无记忆继续", MEMORY_TIMEOUT)

    # 「换一句」带上来的那条回复：先验明它真的在历史里，再交给提示词与清洗。
    avoid = _safe_avoid(data.avoid, data.history)
    messages = [
        {"role": "system",
         "content": _system_prompt(past, message, data.history, avoid)},
        *_clean_history(data.history, message, drop_assistant=avoid),
        {"role": "user", "content": message},
    ]
    # 「换一句」时再压低一点：这一轮的首要任务是**别重复上一句**，不是发挥。
    # 正常轮次也从 0.75 降到 0.65 —— 实测 0.75 会套现成比喻（「像在一条未知的
    # 小路上行走」）和「我们」式说教，那些正是提示词明令禁止的写法。
    reply = await glm_chat(messages, temperature=0.62 if avoid else 0.65, max_tokens=420)
    reply = _trim_echo_opener(_trim_filler_questions(
        (reply or "").strip(),
        no_question=_no_question_round(data.history, avoid)), message) or "我在。慢慢说，不着急。"
    # 出口：整句复述系统提示就换掉（判据是逐字命中，不是关键词）
    if guard.leaks(reply, messages[0]["content"]):
        logger.warning("情绪回答疑似复述系统提示，已替换为固定文案")
        reply = R.INJECTION_EMOTION

    _save_session(db, user.id, message, reply, replace_avoid=avoid)
    _spawn_bg(_remember(user.id, user.memory_scope, message))
    return ChatOut(reply=reply)


def _sse(obj: dict) -> str:
    """一条 SSE 事件。`ensure_ascii=False` 是为了让中文原样发出（不转成 unicode 转义）。"""
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


@router.post("/chat/stream")
async def chat_stream(data: ChatIn, user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    """边生成边回，逐段 SSE。

    ## 为什么值得单开一条

    情绪陪伴里最伤人的不是答错，是**沉默**：一句「今天有点累」发出去，
    要盯着不动的气泡等两三秒，人会想「是不是没人在」。流式让第一个字
    0.4~0.8 秒就到，其余的字跟着往外走 —— 等待感基本消失。

    ## 与 /chat 的关系

    **同一套判断**（`_fixed_reply` 抽出来共用），只是出口不同：
    危机与短回应作为一整段 `done` 立刻返回；正常回复先逐段 `t`，最后 `done`。
    前端若拿不到流（网关缓冲、老浏览器），会退回 `/chat`，行为不变。

    ## 落库时机

    必须等文字**全部**出来再写 `chat_sessions` —— 边写边存会存下半句话。
    而且这里**不能复用请求的 db**：流式响应结束时，请求作用域的 session 可能
    已经被回收（`user` 也会因 commit 过期）。所以提前取出 `uid` / `scope`，
    落库另开一个 session。
    """
    message = (data.message or "").strip()[:CHAT_MAX_CHARS]
    if not message:
        raise HTTPException(status_code=422, detail="说点什么吧，我在听。")

    uid = int(user.id)
    scope = user.memory_scope or ""

    reply, tier, resources = _fixed_reply(data, message)
    if reply:
        if not tier and not _rate_allow(f"emotion-fixed:{uid}",
                                        limit=20, window_sec=60):
            raise HTTPException(
                status_code=429,
                detail="说得有点快，歇一会儿再说。我一直在这儿。",
            )
        _save_session(db, uid, message, reply)
        if tier:
            _spawn_bg(_remember(uid, scope, message))

        async def one_shot():
            yield _sse({"t": reply})
            yield _sse({"done": True, "reply": reply,
                        "crisis": tier, "resources": resources})

        return StreamingResponse(one_shot(), media_type="text/event-stream",
                                 headers=_SSE_HEADERS)

    if not _rate_allow(f"emotion:{uid}", limit=30, window_sec=60):
        raise HTTPException(
            status_code=429,
            detail="说得有点快，歇一会儿再说。我一直在这儿。",
        )

    # 与 /chat 同一套入口防护（流式不能漏，否则改个端点就绕过去了）
    from services import guard
    _inj = guard.scan_injection(message)
    if _inj["block"]:
        logger.warning("情绪流式被注入防护拦下：%s", _inj["why"])
        _save_session(db, uid, message, R.INJECTION_EMOTION)

        async def blocked():
            yield _sse({"t": R.INJECTION_EMOTION})
            yield _sse({"done": True, "reply": R.INJECTION_EMOTION,
                        "crisis": "", "resources": []})

        return StreamingResponse(blocked(), media_type="text/event-stream",
                                 headers=_SSE_HEADERS)

    # 事务型问题：与 /chat 同一套判据，同样不调模型。
    off = _offtopic(message)
    if off:
        suggestion_reply, suggest = off
        if not _rate_allow(f"emotion-offtopic:{uid}", limit=20, window_sec=60):
            raise HTTPException(
                status_code=429,
                detail="说得有点快，歇一会儿再说。我一直在这儿。",
            )
        _save_session(db, uid, message, suggestion_reply)

        async def refer():
            yield _sse({"t": suggestion_reply})
            yield _sse({"done": True, "reply": suggestion_reply,
                        "crisis": "", "resources": [], "suggest": suggest})

        return StreamingResponse(refer(), media_type="text/event-stream",
                                 headers=_SSE_HEADERS)

    try:
        past = await asyncio.wait_for(
            memory.search_memory(uid, message, dim=EMBED_DIM,
                                 scope=scope, role="user"),
            timeout=MEMORY_TIMEOUT,
        )
    except asyncio.TimeoutError:
        past = []
        logger.info("记忆检索超过 %.1fs，本轮按无记忆继续", MEMORY_TIMEOUT)
    # 「换一句」带上来的那条回复：先验明它真的在历史里，再交给提示词与清洗。
    avoid = _safe_avoid(data.avoid, data.history)
    messages = [
        {"role": "system",
         "content": _system_prompt(past, message, data.history, avoid)},
        *_clean_history(data.history, message, drop_assistant=avoid),
        {"role": "user", "content": message},
    ]

    async def gen():
        parts: list = []
        # 分两段攒着发，都是为了「发出去的字不会再变」：
        #   · 句首：句首清理是删前缀，边生成边发的话，用户会看着开头几个字
        #     自己消失（写着「听起来今天…」，说完变成「今天…」）。攒到第一句结束
        #     （或攒够 30 字，防模型整段不打句号）再一次性发。
        #   · 结尾：留最后一个完整句不发，见 _split_tail。
        sent = ""          # 已经发出去的字
        held = ""          # 攒在手里还没发的字
        head_done = False
        try:
            async for piece in glm_chat_stream(
                    messages, temperature=0.62 if avoid else 0.65, max_tokens=420):
                parts.append(piece)
                held += piece
                if not head_done:
                    if not (re.search(r"[。！？!?]", held) or len(held) >= 30):
                        continue
                    held = _trim_echo_opener(held, message)
                    head_done = True
                out, held = _split_tail(held)
                if out:
                    sent += out
                    yield _sse({"t": out})
        except Exception as e:                      # noqa: BLE001
            # 流中途炸了：已吐出的字留着（前端会显示到最后一个完整句），
            # 但**不再补一次模型调用** —— 那会让用户看到话被说两遍。
            logger.warning("情绪流式中断：%s: %s", type(e).__name__, e)

        full = _trim_echo_opener(_trim_filler_questions(
            "".join(parts).strip(),
            no_question=_no_question_round(data.history, avoid),
        ), message) or "我在。慢慢说，不着急。"
        # 出口：逐字复述系统提示就换成固定文案。`done` 里带的是定稿文本，
        #   前端以它为准，所以即使上面已经吐过字，最终显示的仍是替换后的这句。
        if guard.leaks(full, messages[0]["content"]):
            logger.warning("情绪流式回答疑似复述系统提示，已替换为固定文案")
            full = R.INJECTION_EMOTION
        # 把手里留的最后一句发出去。按**已发长度对齐**，不重新拼一遍 ——
        #   否则被尾部清理改过的字会以旧形式再出现一次。
        #   定稿比已发的短，说明清理删进了已发的那部分（很少见）：不再补发，
        #   由 done 里的定稿收口。
        if not sent:
            yield _sse({"t": full})
        elif len(full) > len(sent):
            yield _sse({"t": full[len(sent):]})
        # 落库与写记忆放在**文字都出完之后**：边写边存会存下半句。
        #   用独立的 session：请求作用域的那一个到这时候可能已经关了。
        try:
            from database import get_session_factory
            with get_session_factory()() as s2:
                _save_session(s2, uid, message, full, replace_avoid=avoid)
        except Exception as e:                      # noqa: BLE001
            logger.warning("流式会话落库失败：%s: %s", type(e).__name__, e)

        # 写记忆（向量化 + upsert）放到后台：`done` 不能排在它后面 ——
        #   正文早就出完了，却要等向量库才定稿，求助卡和按钮跟着一起等。
        _spawn_bg(_remember(uid, scope, message))

        # finish：前端据此把正文定稿、决定要不要挂求助卡
        yield _sse({"done": True, "reply": full, "crisis": "", "resources": []})

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers=_SSE_HEADERS)


@router.get("/memory/stats")
async def memory_stats(user: User = Depends(get_current_user)):
    """记忆库健康状态（供调试与演示用）。"""
    return memory.stats()


# 每个量表要交多少题。**后端只认这几个 id**，清单外的一律 400 拒收。
# 为什么要在这里也存一份题数：前端改题库时如果忘了同步，这里会直接 400
# （而不是悄悄收下一份长度不对的答卷，算出一个错的分）。
SCALE_LEN = {
    "phq-full": 16,     # 现「精简」：PHQ-9 全部 9 + GAD-7 全部 7
    "scl90": 90,        # 现「完整」：SCL-90 十项因子
    "mbti": 93,
    "big5": 60,
    "disc": 0,          # DISC 的答案是「每组选哪两个词」，没有数值分，不入库
}
# 只有这个量表的分数会进趋势曲线（它有抑郁/焦虑两个维度，0~27 的尺子）
PHQ_SCALES = ("phq-full",)


@router.post("/assess", response_model=AssessOut)
async def assess(data: AssessIn, user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    """记录一次测评。

    分数在**这里**算，不信前端传上来的值 —— 只有 phq-full 有分数，
    趣味测评（MBTI / 大五）只存「做过」这件事，DISC 连答案都不存。
    """
    # 只认清单里的量表：8 题版本已下线，旧链接/旧前端再提交一律 400，
    # 不能悄悄当成某个现役量表收下（那会算出一个对不上题库的分）。
    if data.scale not in SCALE_LEN:
        raise HTTPException(status_code=400, detail="这个测评已经下线，请回测评中心重新选择")
    scale = data.scale
    expect = SCALE_LEN[scale]
    if expect and len(data.answers) != expect:
        raise HTTPException(status_code=400,
                            detail=f"「{scale}」需要 {expect} 道题的答案，收到 {len(data.answers)} 道")

    if scale == "scl90":
        # SCL-90：只存「总量级」的几个数，**刻意不写 depression 字段** ——
        # 它的抑郁因子是 1~5 的均分，和 PHQ 的 0~27 不是一把尺子，
        # 写了就会被 /trend 当成同一根曲线上的点（见下面的 trend 注释）。
        ans = [max(1, min(5, int(x))) for x in data.answers]
        total = sum(ans)
        gsi = total / len(ans)
        result = {
            "scale": scale,
            "kind": "scl90",
            "overallScore": total,
            "gsi": round(gsi, 2),
            "positive": sum(1 for v in ans if v >= 2),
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

    if scale not in PHQ_SCALES:
        # 趣味测评：不写分数，只留一条「做过」的记录（管理员统计要用）
        result = {"scale": scale, "kind": "fun", "overallScore": None}
        db.add(Assessment(user_id=user.id, result=result))
        db.commit()
        return AssessOut(result=result)

    # 现役只有 16 题版：前 9 题抑郁（PHQ-9）、后 7 题焦虑（GAD-7）
    dep_n = 9
    ans = [max(0, min(3, int(x))) for x in data.answers]      # 越界值夹到 0~3
    dep = sum(ans[:dep_n])
    anx = sum(ans[dep_n:])
    max_dep = dep_n * 3
    max_anx = (len(ans) - dep_n) * 3

    # 按 PHQ-9 / GAD-7 的**量表原切点**分级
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
        "overallScore": max(dep, anx),      # 与前端同口径，趋势接口直接读这个字段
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


# 趋势最多看半年。再长的窗口在「一个月一次测评」的节奏下也没多少点，
# 但没上限就有被拿来当全表扫描的风险（这个接口是登录用户可调的）。
TREND_MAX_DAYS = 180
# 坐标轴兜底上限：16 题版抑郁满分 27（9 题 × 3 分）。
# 仍然**按记录里最大的那个 max 走**，这里只是没有任何记录时的默认刻度。
DIM_MAX = 27


@router.get("/trend", response_model=TrendOut)
def trend(days: int = 30, user: User = Depends(get_current_user),
          db: Session = Depends(get_db)):
    """最近 N 次测评的两维度分数（画趋势曲线用）。

    为什么要这个接口：测评结果在**前端只存最后一次**（localStorage 是单键覆盖），
    所以「最近一个月怎么变的」在前端根本拿不到 —— 历史一直在数据库里躺着，
    只是缺一个能按时间把它取出来的口子。

    口径与前端对齐：
    - 总分 overall = max(depression, anxiety)（不是相加，见 scale-phq.js 的 scorePhq）
    - 时间用 created_at（UTC 存库）→ 补上 Z 后返回，让浏览器按本地时区还原日期
    """
    days = max(1, min(int(days or 30), TREND_MAX_DAYS))
    since = datetime.utcnow() - timedelta(days=days)

    rows = (
        db.query(Assessment)
        .filter(Assessment.user_id == user.id, Assessment.created_at >= since)
        .order_by(Assessment.created_at.asc())
        .all()
    )

    points = []
    axis = DIM_MAX
    for r in rows:
        res = r.result or {}
        # 趣味测评（MBTI / DISC / 大五）与 SCL-90 都没有 depression 字段，不能进曲线 ——
        #   否则它们会被当成 0 分，把曲线从中间拉下去；而 SCL-90 是 1~5 的均分，
        #   混进来会把「27 分的量表」和「5 分的量表」画在同一根坐标上。
        if "depression" not in res:
            continue
        dep = int(res.get("depression") or 0)
        anx = int(res.get("anxiety") or 0)
        # 每条记录自己带着满分（现役 16 题版为 27）。轴取其中最大的那个。
        axis = max(axis, int(res.get("max") or DIM_MAX))
        at = r.created_at or datetime.utcnow()
        points.append(TrendPoint(
            at=at.isoformat() + "Z",
            depression=dep, anxiety=anx, overall=max(dep, anx),
        ))

    return TrendOut(days=days, maxScore=axis, count=len(points), points=points)


@router.get("/history", response_model=AssessHistoryOut)
def history(scale: str = "scl90", days: int = 180,
            user: User = Depends(get_current_user),
            db: Session = Depends(get_db)):
    """某一种量表的历次测评记录（只回那一版自己的数）。

    为什么单独开一个口子，而不是并进 /trend：
      SCL-90 的总分是 90~450、GSI 是 1~5 的均分，和 PHQ 的 0~27 不是一把尺子。
      硬塞进同一条曲线会让人误以为「分数腰斩 = 好了一半」，所以两类记录分开列。

    为什么前端不自己从 localStorage 拿：那里只有「最后一次」，历史一直在库里躺着。
    """
    scale = (scale or "scl90").strip()
    if scale not in SCALE_LEN:
        raise HTTPException(status_code=400, detail=f"未知的量表：{scale}")
    days = max(1, min(int(days or 180), TREND_MAX_DAYS * 2))
    since = datetime.utcnow() - timedelta(days=days)

    rows = (
        db.query(Assessment)
        .filter(Assessment.user_id == user.id, Assessment.created_at >= since)
        .order_by(Assessment.created_at.asc())
        .all()
    )

    items = []
    for r in rows:
        res = r.result or {}
        # 同一个用户可能两种量表都做过：按 result.scale 精确挑，不要把 PHQ 混进来
        if (res.get("scale") or "") != scale:
            continue
        at = r.created_at or datetime.utcnow()
        items.append(AssessHistoryItem(
            at=at.isoformat() + "Z",
            scale=scale,
            total=int(res.get("overallScore") or 0),
            gsi=float(res.get("gsi") or 0),
            positive=int(res.get("positive") or 0),
            level=str(res.get("level") or ""),
            max=int(res.get("max") or 450),
        ))

    return AssessHistoryOut(scale=scale, days=days, count=len(items), items=items)


# ---- 首页「一句」：让情绪陪伴那个模型写，不再从固定清单里挑 ----------------
#
# 为什么不是每次点「换一句」调一次：那是一次完整的模型往返，几百毫秒 + 一份 token，
# 为了换一行字不值得。所以一次要 6 句，前端排队用，用完了再来取下一批。
# 取不到（没配 Key / 超时 / 模型抽风）就回本地兜底句，绝不把首页拖白。

QUOTE_FALLBACK = [
    "今天也辛苦了，先喘口气。",
    "慢一点没关系，方向对就行。",
    "你不需要每天都很好，及格也算数。",
    "做不完的事写下来，脑子就能空出来。",
    "允许自己有一个什么都不干的下午。",
    "今天只赢一件事，也算赢。",
]

QUOTE_SYSTEM = (
    "你是「小Y同学」的情绪陪伴模块，说话温柔、具体、不说教。"
    "现在要给大学生写几句每天看一眼的话。"
)

QUOTE_USER = """写 6 句话，都是**对屏幕前这个人说的**，不是描写校园风景。

语气参考（照这个感觉写，但不要照抄这几句）：
- 你不是效率低，是同时想做的事太多。
- 今天没做完也没关系，那节课明天还在。
- 先把饭吃好，剩下的晚点再算。

要求：
- 每条 10~26 个汉字，一句话就停
- 第二人称，像朋友坐旁边随口说的
- 不要写景抒情（「阳光洒在桌上」「咖啡香伴着书页」这类一律不要）
- 不要励志口号（加油 / 努力 / 相信自己 / 未来可期）
- 不要比喻堆砌（藏着梦想 / 闪闪发光 / 甜蜜奖励）
- 允许一点丧、一点认命，然后落在一个能做的小动作上
- 六条角度散开，别都在说「别焦虑」
- 不要用问句开头（「累了吗？」「情绪低落？」这种不要）
- 不要建议清单式（「先…再…」「试着…」连用）

只输出 6 行正文：不要编号、不要引号、不要解释、不要空行"""


def _clean_quote(line: str) -> str:
    """把模型偶尔带出来的编号、引号、项目符号去掉。
    模型很爱输出「1. 」或「- 」，直接塞到页面上很难看。"""
    s = line.strip()
    for mark in ("- ", "·", "•", "*", "「", "」", "“", "”", '"', "'"):
        s = s.replace(mark, "")
    # 去掉开头的「1. 」「1、」「(1)」这类序号
    s = re.sub(r"^\s*[（(]?\d{1,2}[)）]?[.、,．]?\s*", "", s)
    return s.strip()


# 「一句」的生成结果缓存。
#
# 为什么值得缓存：一次生成实测 3.2 秒（GLM 往返 + 420 tokens），而首页每次
#   加载都会悄悄补一批 —— 也就是说**每个访客每次打开首页都要等一次模型**，
#   还要付一次 token。而这些句子是通用的（不含任何个人信息），
#   一批 6 条本来就能给所有人用。
# 为什么是 30 分钟：再长就成了「永远是那几句」，用户点「换一句」会察觉；
#   半小时换一批，既省调用量，也不至于被看出来。
# 内存里一份就够：本项目单进程运行；多进程各自缓存一份也不影响正确性。
_QUOTE_CACHE: dict = {"at": 0.0, "quotes": []}
_QUOTE_TTL_SEC = 1800


@router.get("/quote", response_model=QuoteOut)
async def quote(n: int = 6, user: User = Depends(get_current_user)):
    """给首页「一句」生成几条短句。失败一律回兜底，接口不会 5xx。

    每次请求都是一次实打实的 GLM 调用（max_tokens=420），不限流时
      写个循环就能把免费额度刷干。首页一天只刷几次，
      6 次/分钟足够，被拦就走下面的兜底文案，不报错。
    现在先看缓存（见 `_QUOTE_CACHE`）：30 分钟内所有人的第 2~N 次请求
      直接拿同一批，既不花 3 秒也不花 token；限流只管「真的要生成」的那些。
    """
    n = max(1, min(int(n or 6), 10))
    now = time.monotonic()
    cached = _QUOTE_CACHE.get("quotes") or []
    if cached and now - float(_QUOTE_CACHE.get("at") or 0) < _QUOTE_TTL_SEC:
        return QuoteOut(quotes=list(cached)[:n], source="ai")

    if not _rate_allow(f"quote:{user.id}", limit=6, window_sec=60):
        # 被限流也照常给句子（本地兜底），不报 429 —— 首页不该因为多刷新几次空掉
        return QuoteOut(quotes=random.sample(QUOTE_FALLBACK, min(n, len(QUOTE_FALLBACK))),
                        source="local")
    text = await glm_chat(
        [{"role": "system", "content": QUOTE_SYSTEM},
         {"role": "user", "content": QUOTE_USER}],
        temperature=0.95, max_tokens=420,
    )
    lines = []
    for raw in (text or "").splitlines():
        s = _clean_quote(raw)
        # 太短的多半是漏出来的标题，太长的多半是模型自己解释了一遍
        if 8 <= len(s) <= 40:
            lines.append(s)
    # 去重（模型偶尔同一句写两遍）
    seen, uniq = set(), []
    for s in lines:
        if s not in seen:
            seen.add(s)
            uniq.append(s)
    if not uniq:
        return QuoteOut(quotes=random.sample(QUOTE_FALLBACK, min(n, len(QUOTE_FALLBACK))),
                        source="local")
    _QUOTE_CACHE.update(at=now, quotes=uniq[:10])   # 存满一批，按调用方的 n 再截
    return QuoteOut(quotes=uniq[:n], source="ai")


# ===========================================================================
#  心情日历
# ---------------------------------------------------------------------------
#  和上面的 /trend 是**两套数据**：
#    /trend —— 测评问卷的分数（抑郁/焦虑），画曲线；
#    /moods —— 用户自己点的心情标签，涂日历。
#  刻意不合并：心情日历要的是「每天都想点一下」，而做问卷是件重的事。
#  如果日历只能显示测评过的日子，那这页对大多数人是空的。
# ===========================================================================

# 一次最多取多久。日历本身能往前翻，前端一次取够就不用每翻一页发请求；
# 但也不能不设上限 —— 这是个登录用户可调的接口。
MOOD_MAX_DAYS = 400


@router.put("/mood", response_model=MoodOut)
def put_mood(data: MoodIn, user: User = Depends(get_current_user),
             db: Session = Depends(get_db)):
    """记录 / 修改某一天的心情。**一天一条**，再选一次是覆盖不是新增。

    为什么是 PUT 而不是 POST：同一个 URL（同一天）反复调用结果一样，
    重试也不会多出一条 —— 否则日历上同一天会长出两个脸。
    """
    d = date.fromisoformat(data.day)
    # 允许 +1 天：day 用的是**浏览器本地日期**，而服务器按 UTC 算今天。
    # 东八区凌晨 0-8 点记心情时，服务器那边还是前一天，卡死会让人记不了「今天」。
    if d > date.today() + timedelta(days=1):
        raise HTTPException(status_code=400, detail="不能记录未来的心情")

    row = (db.query(Mood)
           .filter(Mood.user_id == user.id, Mood.day == data.day)
           .first())
    if row:
        row.mood = data.mood
        db.commit()
    else:
        db.add(Mood(user_id=user.id, day=data.day, mood=data.mood))
        try:
            db.commit()
        except IntegrityError:
            # 上面「先查再插」挡不住并发：心情日历上快速点两下、
            #   或两个标签页同时选，两个请求都能查到「今天还没记」，
            #   后一个撞上 uq_mood_user_day → 500。这里翻成覆盖，与 PUT 的语义一致
            #   （同一天再选一次 = 改，不是新增）。
            db.rollback()
            row = (db.query(Mood)
                   .filter(Mood.user_id == user.id, Mood.day == data.day)
                   .first())
            if row is None:
                raise HTTPException(status_code=409, detail="保存失败，请再点一次")
            row.mood = data.mood
            db.commit()
    return MoodOut(day=data.day, mood=data.mood)


@router.delete("/mood")
def delete_mood(day: str, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    """撤掉某一天的心情记录（点错了/不想留了）。

    单独给一个 DELETE，而不是让 PUT 传 mood="" —— 空值走白名单校验会被拒，
    而且「心情为空」这种状态在库里没有意义，删行比留空串干净。
    """
    iso = norm_date(day)
    if not iso:
        raise HTTPException(status_code=400, detail="日期格式应为 YYYY-MM-DD")
    db.query(Mood).filter(Mood.user_id == user.id, Mood.day == iso)\
        .delete(synchronize_session=False)
    db.commit()
    return {"ok": True, "day": iso}


@router.get("/moods", response_model=MoodListOut)
def list_moods(days: int = 120, user: User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    """最近 N 天记录过的心情。

    只返回**有记录的那些天**（不补空洞）：哪天空着就是空着，
    返回 {"day": "x", "mood": null} 会让前端多一层判断，而且容易把空值当成「一般」。
    """
    days = max(1, min(int(days or 120), MOOD_MAX_DAYS))
    since = (date.today() - timedelta(days=days)).isoformat()
    rows = (db.query(Mood)
            .filter(Mood.user_id == user.id, Mood.day >= since)
            .order_by(Mood.day.asc())
            .all())
    return MoodListOut(
        days=days,
        count=len(rows),
        items=[MoodOut(day=r.day, mood=r.mood) for r in rows],
    )


# ===========================================================================
# 心情记录（每天一段话）
# ---------------------------------------------------------------------------
# 与心情日历的关系：日历记的是「那天是什么脸」，这里记的是「为什么」。
# 两条数据各存各的 —— 只写字不选脸、只选脸不写字都成立。
# ===========================================================================

NOTE_MAX_ITEMS = 60      # 列表一次最多给多少条（按日期倒序）


@router.put("/note", response_model=MoodNoteOut)
def put_mood_note(data: MoodNoteIn, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    """写 / 改某一天的心情记录。**一天一条**，再保存是覆盖。"""
    d = date.fromisoformat(data.day)
    # 与 PUT /mood 同口径：day 是浏览器本地日期，服务器按 UTC 算今天，
    # 东八区凌晨那几小时会差一天，所以放宽到 +1 天。
    if d > date.today() + timedelta(days=1):
        raise HTTPException(status_code=400, detail="不能记录未来的心情")

    text = str(data.text or "").strip()[:NOTE_MAX_LEN]
    row = (db.query(MoodNote)
           .filter(MoodNote.user_id == user.id, MoodNote.day == data.day)
           .first())
    if row:
        row.text = text
        db.commit()
    else:
        row = MoodNote(user_id=user.id, day=data.day, text=text)
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            # 与 PUT /mood 同一个并发口子：同一天两个请求都判定为「还没写过」，
            # 后一个撞 uq_moodnote_user_day → 500。翻成覆盖。
            db.rollback()
            row = (db.query(MoodNote)
                   .filter(MoodNote.user_id == user.id, MoodNote.day == data.day)
                   .first())
            if row is None:
                raise HTTPException(status_code=409, detail="保存失败，请再点一次")
            row.text = text
            db.commit()
    db.refresh(row)
    return MoodNoteOut(day=row.day, text=row.text,
                       updated_at=row.updated_at.strftime("%Y-%m-%d %H:%M") if row.updated_at else "")


@router.delete("/note")
def delete_mood_note(day: str, user: User = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    """删掉某一天的心情记录。"""
    iso = norm_date(day)
    if not iso:
        raise HTTPException(status_code=400, detail="日期格式应为 YYYY-MM-DD")
    db.query(MoodNote).filter(MoodNote.user_id == user.id, MoodNote.day == iso)\
        .delete(synchronize_session=False)
    db.commit()
    return {"ok": True, "day": iso}


@router.get("/note", response_model=MoodNoteOut)
def get_mood_note(day: str, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    """取某一天的心情记录（没有就返回空正文，不 404）。

    为什么单独一个接口：`/notes` 只给最近 30 条，而心情日历能翻到更早。
    点一个两个月前的日子，列表里没有它 —— 若不查一次就当成"没写过"，
    用户会以为记录丢了（再一存还会把旧内容覆盖掉）。
    """
    iso = norm_date(day)
    if not iso:
        raise HTTPException(status_code=400, detail="日期格式应为 YYYY-MM-DD")
    row = (db.query(MoodNote)
           .filter(MoodNote.user_id == user.id, MoodNote.day == iso)
           .first())
    return MoodNoteOut(
        day=iso,
        text=row.text if row else "",
        updated_at=(row.updated_at.strftime("%Y-%m-%d %H:%M")
                    if row and row.updated_at else ""),
    )


@router.get("/notes", response_model=MoodNoteListOut)
def list_mood_notes(limit: int = 30, user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    """最近写过的记录，**按日期倒序**（最近的在最上面，翻到就能看见）。"""
    limit = max(1, min(int(limit or 30), NOTE_MAX_ITEMS))
    rows = (db.query(MoodNote)
            .filter(MoodNote.user_id == user.id)
            .order_by(MoodNote.day.desc())
            .limit(limit)
            .all())
    # 全部有记录的日期：前端用它判断"这天写过没有"，正文再按需取。
    days = [r.day for r in db.query(MoodNote.day)
            .filter(MoodNote.user_id == user.id)
            .order_by(MoodNote.day.asc())
            .all()]
    return MoodNoteListOut(
        count=len(rows),
        items=[MoodNoteOut(day=r.day, text=r.text,
                           updated_at=r.updated_at.strftime("%Y-%m-%d %H:%M") if r.updated_at else "")
               for r in rows],
        days=days,
    )
