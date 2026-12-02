"""智谱 GLM 调用封装（OpenAI 兼容协议）。

设计要点：
  1. **未配置 key 时自动降级**：直接返回空串，由上层走占位文案。
     这样别人拿到项目不填 key 也能跑通全流程，不会一打开就报错。
  2. **所有异常都被吞掉并降级**：网络不通、key 失效、额度用尽……
     任何情况都不应该让页面白屏。出错时打印一行日志便于排查。
  3. **超时要给够**（见下方 TIMEOUT 说明）。这是注意点，别再调小。

关于模型：
  glm-4-flash 是官方承诺「永久免费、不限量」的对话模型，适合本项目。
  想换更强模型时改 .env 里的 GLM_MODEL 即可（如 glm-4-flashx / glm-4-plus）。

## 超时为什么是 180 秒

设 60 秒时，「生成计划」要 **69.6 秒**（生成 7 天、每天若干时段，
输出近 1900 字），正好卡在超时线上 —— 表现为每次都降级成本地占位计划，
日志里刷「GLM 请求超时（60s）」，用户看到的是「生成计划用不了」。

这里有个容易忽略的点：**超时不是「网络慢」，而是「输出长」**。
大模型是一个字一个字往外吐的，输出越长总耗时越长，跟网速关系不大。
7 天计划 ≈ 70 秒；用户如果把天数调到 14 天，就要 140 秒以上。

所以：
  - 默认超时从 60s 提到 **180s**，覆盖 14 天计划的量级；
  - httpx 的 timeout 用元组分别设置（连接 / 读取），
    让「连不上」能快速失败，而「在慢慢输出」不被打断。

注意 httpx 的 timeout 语义：它衡量的是**两次数据到达之间的间隔**，
不是整个请求的总时长。所以 read=180 表示「超过 180 秒没吐出新数据才算超时」，
只要模型在持续输出就不会误杀 —— 这正是要的行为。
"""
import asyncio
import json
import logging
import time
from collections import OrderedDict

import httpx

from config import settings

logger = logging.getLogger(__name__)

# 单次对话的超时上限（秒）。
# 连接阶段给 10 秒快速失败；读取阶段给 180 秒，容忍长文本生成。
DEFAULT_CONNECT_TIMEOUT = 10.0
DEFAULT_READ_TIMEOUT = 180.0


def is_configured() -> bool:
    """是否填了 GLM_API_KEY。"""
    return bool((settings.GLM_API_KEY or "").strip())


async def glm_chat(messages: list, temperature: float = 0.8,
                   timeout: float = DEFAULT_READ_TIMEOUT,
                   max_tokens: int | None = None,
                   model: str | None = None) -> str:
    """调用 GLM 对话接口，返回回复文本。

    Args:
        messages: OpenAI 格式的消息列表，如
                  [{"role": "system", "content": "..."}, {"role": "user", "content": "..."}]
        temperature: 采样温度。情绪陪伴建议 0.8（更有温度），学业规划建议 0.5（更稳）。
        timeout: 读取超时秒数（两次数据到达的间隔），默认 180 秒。
        max_tokens: 限制输出长度。生成计划时可给个上限，避免模型"刹不住"
                    导致又慢又啰嗦。

    Returns:
        模型回复的纯文本；**未配置 key 或调用失败时返回空串**，
        调用方据此走占位文案。
    """
    if not is_configured():
        logger.info("未配置 GLM_API_KEY，AI 对话降级为占位文案。")
        _note_degraded()
        return ""

    # base_url 结尾必须带斜杠，否则拼接会少一层路径
    base = settings.GLM_BASE_URL.rstrip("/") + "/"
    url = base + "chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.GLM_API_KEY}",
        "Content-Type": "application/json",
    }
    payload: dict = {
        "model": model or settings.GLM_MODEL,
        "messages": messages,
        "temperature": temperature,
        "stream": False,
    }
    if max_tokens:
        payload["max_tokens"] = max_tokens

    msg = await _post_chat(url, headers, payload, timeout)
    return (msg.get("content") or "").strip()


async def glm_chat_stream(messages: list, temperature: float = 0.8,
                          timeout: float = DEFAULT_READ_TIMEOUT,
                          max_tokens: int | None = None,
                          model: str | None = None):
    """流式调用 GLM，**逐段 yield 文本**（async generator）。

    为什么单独开一条：情绪陪伴里那 2~3 秒的空白是最难熬的 ——
    人对着一个不动的气泡，很容易以为对面没在听。流式让第一个字
      在 0.4~0.8 秒就出现，剩下的字跟着往外走，等待感基本消失。

    与 `glm_chat` 的约定一致：
      · 未配置 key → 什么都不 yield（调用方走占位文案）；
      · 出错 → 打一行日志，**已吐出的部分保留**，不再抛异常。
        宁可给半句话，也别把已经显示出来的字抹掉。

    读取超时是「两次数据之间的间隔」，不是总时长 ——
       模型只要还在吐字就不会被误杀（与 `_post_chat` 同一个理由）。
    """
    if not is_configured():
        logger.info("未配置 GLM_API_KEY，流式对话降级为占位文案。")
        _note_degraded()
        return

    base = settings.GLM_BASE_URL.rstrip("/") + "/"
    url = base + "chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.GLM_API_KEY}",
        "Content-Type": "application/json",
    }
    payload: dict = {
        "model": model or settings.GLM_MODEL,
        "messages": messages,
        "temperature": temperature,
        "stream": True,
    }
    if max_tokens:
        payload["max_tokens"] = max_tokens

    to = httpx.Timeout(timeout, connect=DEFAULT_CONNECT_TIMEOUT)
    try:
        async with httpx.AsyncClient(timeout=to) as client:
            async with client.stream("POST", url, headers=headers, json=payload) as resp:
                if resp.status_code != 200:
                    body = (await resp.aread()).decode("utf-8", "replace")[:200]
                    logger.warning("GLM 流式返回 %s：%s", resp.status_code, body)
                    return
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue          # 空行、注释行、心跳，跳过
                    chunk = line[5:].strip()
                    if chunk == "[DONE]":
                        break
                    try:
                        obj = json.loads(chunk)
                    except ValueError:
                        continue          # 半行 JSON（极少见）：跳过，别中断整段
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    piece = (choices[0].get("delta") or {}).get("content")
                    if piece:
                        yield piece
    except httpx.TimeoutException:
        logger.warning("GLM 流式超时（%.0fs 无新数据），保留已输出部分。", timeout)
    except Exception as e:
        logger.warning("GLM 流式失败，保留已输出部分：%s: %s", type(e).__name__, e)
        _note_degraded()


def _note_degraded() -> None:
    """记一次「模型降级」。指标不可用绝不能反过来影响对话。"""
    try:
        from services import metrics
        metrics.bump("degraded")
    except Exception:                            # noqa: BLE001
        pass


async def _post_chat(url: str, headers: dict, payload: dict, timeout: float) -> dict:
    """POST 一次 chat/completions，返回 assistant 的 **message 字典**；失败返回 {}。

    为什么单独抽出来：`glm_chat` 只要 content 纯文本，而 **function calling 必须拿到
    完整的 message**（`tool_calls` 就挂在 message 上，只取 content 会把调用请求丢掉）。
    两边共用同一套超时与降级策略，避免"两条路径行为不一致"这种最难查的 bug。

    所有异常一律吞掉并返回 {}（与 glm_chat 的降级哲学一致：任何情况都不该让页面白屏）。
    """
    # 连接 10 秒快速失败，读取按传入值（长文本生成要等得起）
    to = httpx.Timeout(timeout, connect=DEFAULT_CONNECT_TIMEOUT)
    try:
        async with httpx.AsyncClient(timeout=to) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code != 200:
                logger.warning("GLM 返回 %s：%s", resp.status_code, resp.text[:200])
                _note_degraded()
                return {}
            data = resp.json()
            choices = data.get("choices") or []
            if not choices:
                logger.warning("GLM 返回体没有 choices：%s", str(data)[:200])
                _note_degraded()
                return {}
            return choices[0].get("message") or {}
    except httpx.TimeoutException:
        logger.warning("GLM 请求超时（读取 %.0fs 无新数据），降级为占位文案。", timeout)
        _note_degraded()
        return {}
    except Exception as e:
        logger.warning("GLM 调用失败，降级为占位文案：%s: %s", type(e).__name__, e)
        _note_degraded()
        return {}


async def glm_chat_tools(messages: list, tools: list,
                         temperature: float = 0.5,
                         timeout: float = DEFAULT_READ_TIMEOUT,
                         max_tokens: int | None = None,
                         tool_choice: str = "auto",
                         model: str | None = None) -> dict:
    """带**工具（function calling）**的一轮对话，返回 assistant 的 message 字典。

    这是「AI Agent」的基础能力：模型看到 `tools` 里有哪些函数可用后，可以**不直接回答**，
    而是回一个 `tool_calls` 请求（"我需要先调用 get_timetable 看看课表"），
    由上层执行完再把结果喂回去，多轮之后才给最终答案。

    Args:
        messages: OpenAI 格式消息列表。**回灌工具结果时必须是完整的 messages**
                  （含之前的 assistant.tool_calls 与随后的 role="tool" 消息），
                  否则模型会反复请求同一个工具。
        tools: OpenAI 格式的工具定义列表（type=function，含 name/description/parameters）。
        temperature: 规划类任务建议 0.5。
        timeout: 读取超时（两次数据到达之间的间隔），与 glm_chat 同口径。
        max_tokens: 输出上限。

    Returns:
        assistant 的 message 字典（可能只有 `tool_calls`、`content` 为 None）；
        未配置 key 或调用失败时返回 **{}**，调用方据此走降级。
    """
    if not is_configured():
        logger.info("未配置 GLM_API_KEY，Agent 降级为占位文案。")
        return {}

    base = settings.GLM_BASE_URL.rstrip("/") + "/"
    url = base + "chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.GLM_API_KEY}",
        "Content-Type": "application/json",
    }
    payload: dict = {
        "model": model or settings.GLM_MODEL,
        "messages": messages,
        "temperature": temperature,
        "stream": False,
        "tools": tools,
        # "auto" = 模型自己决定要不要调工具；
        # "none" = **只准作答、不许再调**。Agent 循环的最后一轮用它收口，
        #           否则模型可能一直"再查一次"，永远给不出最终计划。
        "tool_choice": tool_choice,
    }
    if max_tokens:
        payload["max_tokens"] = max_tokens
    return await _post_chat(url, headers, payload, timeout)


# ============================================================================
# Embedding 熔断
# ----------------------------------------------------------------------------
# 为什么必须熔断：embedding 是**付费资源**，余额不足时上游返回 429。
# 每条消息先试 embedding-3（约 1.5s）再试 embedding-2（约 1.5s）、
# 两次都 429 才放弃时，单次对话白等 3 秒。情绪页是流式接口，这 3 秒
# **正好卡在首字之前**（单路首字 9.9s，空载约 6s）。
# 8 路并发时同一秒能打出 6 次无效请求，还可能触发上游更严格的限速。
#
# 策略：失败后 60 秒内直接返回 []，不再打上游；期间每 8 秒只放一个请求探路
# （其余并发请求看到「探路中」也直接跳过），成功一次就自动清零。
# 记忆本身已经 fail-soft（检索/写入失败不影响对话），熔断只是止损。
# ============================================================================
_EMBED_BACKOFF = 60.0        # 失败后停多久
_EMBED_PROBE = 8.0           # 探测窗口：同一时刻只放一个请求去试
_embed_down_until = 0.0      # monotonic 时间戳：在此之前直接返回 []
_embed_probe_until = 0.0     # monotonic 时间戳：已有请求在探路


# ---------------------------------------------------------------------------
# 查询向量缓存：同一句话不必每次都打上游
# ---------------------------------------------------------------------------
# 文档问答每条问句都要先算一次 embedding（约 1.5 秒），而演示与联调里
#   **同一句会被反复问**（刷新、重试、评测重跑）。缓存命中时这一步是微秒级，
#   首字延迟直接少一截；并发问同一句时只放一个请求出去（单航班），
#   避免把上游限速打满。
_EMBED_TTL = 30 * 60          # 30 分钟：语料与模型都没变，向量就是确定的
_EMBED_MAX = 256              # 256 条 × 2048 维 ≈ 4 MB，够覆盖常见问法
_embed_cache: "OrderedDict[str, tuple[float, list]]" = OrderedDict()
_embed_locks: dict = {}


def _embed_key(text) -> str:
    return str(text or "").strip()


def _cache_get(key: str):
    row = _embed_cache.get(key)
    if not row:
        return None
    ts, vec = row
    if time.monotonic() - ts > _EMBED_TTL:
        _embed_cache.pop(key, None)
        return None
    _embed_cache.move_to_end(key)
    return vec


def _cache_put(key: str, vec: list) -> None:
    if not key or not vec:
        return
    _embed_cache[key] = (time.monotonic(), vec)
    _embed_cache.move_to_end(key)
    while len(_embed_cache) > _EMBED_MAX:
        _embed_cache.popitem(last=False)


def _lock_for(key: str) -> "asyncio.Lock":
    lk = _embed_locks.get(key)
    if lk is None:
        # 只在建新锁时清理：不能让字典无限长，也不能抢走正在用的锁
        if len(_embed_locks) > 512:
            _embed_locks.clear()
        lk = asyncio.Lock()
        _embed_locks[key] = lk
    return lk


async def _embed_remote(texts: list, timeout: float) -> list:
    """真正打上游；失败返回 []。熔断状态在这一层维护。"""
    global _embed_down_until, _embed_probe_until

    now = time.monotonic()
    if now < _embed_down_until:
        return []
    # 探路窗口只用于**熔断恢复期**：这时候上游刚挂过，一次只放一个请求去试，
    #   免得一堆调用同时撞上去把限速打满。
    #   健康时不能拦 —— 拦的话，并发的第二个调用会静默拿到空向量，
    #   表现成「记忆一会儿有一会儿没有」：情绪陪伴每轮有两次调用
    #   （检索 + 写记忆），后一次常常正好落在前一次的时间窗里。
    if _embed_down_until and now < _embed_probe_until:
        return []
    _embed_probe_until = now + _EMBED_PROBE

    base = (settings.EMBED_BASE_URL or settings.GLM_BASE_URL).rstrip("/") + "/"
    url = base + "embeddings"
    headers = {
        "Authorization": f"Bearer {settings.EMBED_API_KEY or settings.GLM_API_KEY}",
        "Content-Type": "application/json",
    }

    # 配了 EMBED_MODEL 就只试这一家（换了服务商还拿智谱的模型名去撞必然失败）；
    # 没配则保持老行为：embedding-3（2048 维）失败再退 embedding-2（1024 维）。
    # 维度必须与 config.EMBED_DIM、Qdrant 集合一致，否则写入整批跳过。
    models = (settings.EMBED_MODEL,) if settings.EMBED_MODEL else ("embedding-3", "embedding-2")
    for model in models:
        payload = {"model": model, "input": list(texts)}
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(url, headers=headers, json=payload)
                if resp.status_code != 200:
                    logger.warning(
                        "Embedding(%s) 返回 %s：%s",
                        model, resp.status_code, resp.text[:200],
                    )
                    continue
                data = resp.json()
                items = data.get("data") or []
                if not items:
                    continue
                items = sorted(items, key=lambda x: x.get("index", 0))
                vecs = [it.get("embedding") or [] for it in items]
                if len(vecs) == len(texts) and all(vecs):
                    _embed_down_until = 0.0
                    _embed_probe_until = 0.0
                    return vecs
        except httpx.TimeoutException:
            logger.warning("Embedding(%s) 超时（%.0fs）。", model, timeout)
        except Exception as e:
            logger.warning("Embedding(%s) 失败：%s: %s", model, type(e).__name__, e)

    _embed_down_until = time.monotonic() + _EMBED_BACKOFF
    _embed_probe_until = 0.0
    logger.warning(
        "Embedding 连续失败，%.0f 秒内跳过向量化（长期记忆暂时不可用，"
        "对话不受影响）。请检查 embedding 服务商的余额 / 资源包 / 限速。", _EMBED_BACKOFF,
    )
    return []


async def _embed_one(key: str, timeout: float) -> list:
    """单条：缓存 → 单航班 → 上游。返回向量；失败返回 []。"""
    hit = _cache_get(key)
    if hit:
        return hit
    async with _lock_for(key):
        # 等锁期间可能已经有人填好了
        hit = _cache_get(key)
        if hit:
            return hit
        vecs = await _embed_remote([key], timeout)
        if vecs and vecs[0]:
            _cache_put(key, vecs[0])
            return vecs[0]
    return []


async def glm_embed(texts: list, timeout: float = 30.0) -> list:
    """把一批文本向量化（智谱 Embedding 接口，OpenAI 兼容）。

    主要用于文档问答与情绪陪伴的长期记忆检索。

    Args:
        texts: 待向量化的文本列表。空列表直接返回 []。
        timeout: 请求超时秒数。

    Returns:
        与输入等长的向量列表；**未配置 key 或调用失败时返回 []**（长度不匹配也返回 []），
        调用方据此跳过记忆检索，不影响正常对话。

    缓存与合并：
        - 命中缓存的文本不再请求上游（30 分钟内同一句话只算一次）；
        - 并发问同一句话时只放一个请求出去，其余等结果（单航班）；
        - 批量里有部分命中时，只把没命中的那几条发出去。
    """
    if not texts:
        return []
    if not is_configured():
        return []

    keys = [_embed_key(t) for t in texts]
    out: list = [None] * len(texts)
    for i, k in enumerate(keys):
        if not k:
            return []                       # 空串没有向量，整批按失败处理
        hit = _cache_get(k)
        if hit:
            out[i] = hit

    misses = []
    for k in keys:
        if k not in misses and _cache_get(k) is None:
            misses.append(k)

    if misses:
        if len(misses) == 1:
            vec = await _embed_one(misses[0], timeout)
            if not vec:
                return []
            _cache_put(misses[0], vec)
        else:
            vecs = await _embed_remote(misses, timeout)
            if len(vecs) != len(misses) or any(not v for v in vecs):
                return []
            for k, v in zip(misses, vecs):
                _cache_put(k, v)
        for i, k in enumerate(keys):
            if out[i] is None:
                out[i] = _cache_get(k) or []

    if any(not v for v in out):
        return []
    # 维度必须一致：embedding-3 降级到 embedding-2 时，混着返回会让 Qdrant
    #   在写入时报"维度不符"。宁可整批失败，也不要把两种维度的向量交上去。
    if len({len(v) for v in out}) > 1:
        logger.warning("Embedding 维度不一致（模型降级？），本批丢弃并清空缓存。")
        _embed_cache.clear()
        return []
    return out


# 免费视觉模型白名单：只有 flash。
# 付费的 glm-4v / glm-4v-plus 不许出现在任何调用链里。
#   失物识图（lostfound_vision._vision_models）与本文件的默认链都以它为准。
FREE_VISION_MODELS = ("glm-4v-flash",)


async def glm_vision(image_b64: str, prompt: str, timeout: float = 90.0,
                     models: tuple | None = None, max_tokens: int = 0,
                     temperature: float = 0.1) -> str:
    """让视觉模型看图并返回文本（用于课表截图识别）。

    Args:
        image_b64: 图片的 base64（**不带** data:image/...;base64, 前缀）。
        prompt: 给模型的指令。
        timeout: 超时秒数。识别课表图比普通对话慢，默认放宽到 90 秒。
        models: 依次尝试的视觉模型。默认取 .env 的 GLM_VISION_MODEL，
                但只有名字带 flash 的会留下（付费模型一律挡掉）。
        max_tokens: 输出上限。**0 表示不传该参数、用服务端默认值**。
                    GLM 的视觉模型对上限卡得很死（glm-4v-flash 最多 1024、
                    其他最多 2048），传大了直接 400，所以这里保守地不传，
                    长课表改由「切图分两次识别」来解决（见 vision.py）。

    Returns:
        模型输出文本；未配置 key 或全部失败时返回空串。
    """
    if not image_b64:
        return ""
    if not is_configured():
        logger.info("未配置 GLM_API_KEY，图片识别不可用。")
        return ""

    # 只走免费视觉模型，不切付费模型。
    #   glm-4v / glm-4v-plus 是付费的，**不许**进候选链：候选链里放进它们时，
    #   flash 一失败（图太大、当日额度到顶）就会静默切到付费模型 ——
    #   课表识图这条路会直接产生账单。
    #   失物识图的 `_vision_models()` 用的是同一套挡法，两条路同源。
    #   代价：flash 全失败时返回空串，前端提示「识别失败，手动填一下」。
    if models is None:
        preferred = (getattr(settings, "GLM_VISION_MODEL", "") or "").strip()
        chain = [preferred, *FREE_VISION_MODELS]
        models = tuple(dict.fromkeys(m for m in chain if m and "flash" in m.lower()))

    base = settings.GLM_BASE_URL.rstrip("/") + "/"
    url = base + "chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.GLM_API_KEY}",
        "Content-Type": "application/json",
    }
    content = [
        {"type": "image_url", "image_url": {"url": image_b64}},
        {"type": "text", "text": prompt},
    ]

    for model in models:
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": content}],
            "temperature": temperature,   # 识别任务要稳定，别发挥
            "stream": False,
        }
        if max_tokens:
            payload["max_tokens"] = max_tokens
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(url, headers=headers, json=payload)
                if resp.status_code != 200:
                    logger.warning("GLM 视觉(%s) 返回 %s：%s",
                                   model, resp.status_code, resp.text[:200])
                    continue
                data = resp.json()
                choices = data.get("choices") or []
                if not choices:
                    continue
                txt = ((choices[0].get("message") or {}).get("content") or "").strip()
                if txt:
                    return txt
        except httpx.TimeoutException:
            logger.warning("GLM 视觉(%s) 超时（%.0fs）。", model, timeout)
        except Exception as e:
            logger.warning("GLM 视觉(%s) 失败：%s: %s", model, type(e).__name__, e)
    return ""
