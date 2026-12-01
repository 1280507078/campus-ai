"""Qdrant Cloud 封装：情绪陪伴的长期记忆（RAG）。

做什么：
  把用户说过的每句话向量化后存进 Qdrant，下次对话时按语义相似度
  检索出最相关的历史片段，作为上下文交给 GLM —— 使模型得以延续
  「用户上周说期末压力大」「用户提过家里的事」，而不是每轮都从零开始。

设计要点：
  1. **全程降级**：没装 qdrant-client、没填 URL/Key、网络不通、检索超时……
     任何一环出问题都只是「拿不到记忆」，绝不影响正常对话。
  2. **按用户隔离**：所有向量都带 payload.memory_scope（注册时生成的随机串），
     检索时强制按它过滤，保证 A 同学的情绪记录绝不会被 B 同学检索到。
     **不要退回按 users.id 隔离**：id 没有 AUTOINCREMENT，注销后会被新用户
     复用；一旦云端删除失败，新用户就会检索到前一个人的隐私（线上出过事故）。
     随机 scope 由数据库持久化，注销后不会再次出现，天然免疫 id 复用。
     注销账号时**必须**调 `delete_user_memory()`：scope 不重复只能保证
     「不串号」，删不掉的数据仍然留在库里，属于没有履行的删除承诺。
  3. **集合按需创建**：首次写入时自动建集合。维度由实际用的 embedding
     模型决定（embedding-3 = 2048 维，embedding-2 = 1024 维），
     建好后若维度不符会重建（开发期常见，避免卡住）。
  4. 客户端是**单例**，避免每次请求都新建连接。
"""
import asyncio
import logging
import re
import threading
import time
import uuid

from config import settings

logger = logging.getLogger(__name__)

COLLECTION = "emotion_memory"        # 用户情绪记忆：按 payload.user_id 隔离
DOCS_COLLECTION = "campus_docs"      # 校园公共文档：全库检索，不带 user_id

_client = None
_client_failed = False      # 连不上就别每次请求都重试，省点时间
# 每个集合分别记录「已确认的维度」。
# 不要退回成一个全局布尔量：两个集合的维度可能不同（换过 embedding 模型时），
#    共用一个结论会让后建的集合跳过真正的校验，检索时静默返回 0 条。
_dim_state: dict = {}
# 只记「探测过、确认存在」的集合名，不涉及维度。
# 为什么不直接用 `_dim_state`：它的值是向量维度，注销/注册路径并不知道维度，
#   往里面塞一个占位值会让 `_ensure_collection` 的判断失去意义。
#   这里只回答一个问题：「这个集合还在吗」—— 每次探测都是一个跨洲往返，值得记住。
_alive: set = set()


def is_configured() -> bool:
    """URL 和 Key 都填了才算配置好。"""
    return bool((settings.QDRANT_URL or "").strip()
                and (settings.QDRANT_API_KEY or "").strip())


def get_qdrant():
    """返回 Qdrant 客户端单例；不可用时返回 None。"""
    global _client, _client_failed
    if _client is not None:
        return _client
    if _client_failed or not is_configured():
        return None
    try:
        from qdrant_client import QdrantClient  # 延迟导入：可选依赖

        _client = QdrantClient(
            url=settings.QDRANT_URL.strip(),
            api_key=settings.QDRANT_API_KEY.strip(),
            timeout=15.0,
            check_compatibility=False,
        )
        logger.info("Qdrant 已连接：%s", settings.QDRANT_URL)
        return _client
    except ImportError:
        logger.warning(
            "未安装 qdrant-client，情绪记忆检索已降级（不影响其他功能）。"
            "如需启用：python -m pip install qdrant-client"
        )
        _client_failed = True
        return None
    except Exception as e:
        logger.warning("Qdrant 连接失败，记忆检索降级：%s: %s", type(e).__name__, e)
        _client_failed = True
        return None


def _ensure_collection(dim: int, collection: str = COLLECTION) -> bool:
    """确保集合存在且维度正确。返回是否可用。

    `collection` 默认是情绪记忆，**老调用点一律不用改**；
    校园文档走 `DOCS_COLLECTION`，它不需要 user_id 过滤，所以不建那个索引。

    **这是同步网络调用**（查集合 + 补建索引，实测首次 4~5 秒）。
    在 async 函数里要用 `_ensure_collection_async`，不要直接调。
    """
    client = get_qdrant()
    if client is None:
        return False

    if _dim_state.get(collection) == dim:
        return True

    try:
        from qdrant_client.models import Distance, VectorParams

        existing = None
        try:
            info = client.get_collection(collection)
            # 不同版本字段名略有差异，稳妥起见两种都试
            vec = getattr(info.config.params, "vectors", None)
            existing = getattr(vec, "size", None)
            if existing is None and isinstance(vec, dict):
                existing = next(iter(vec.values())).get("size")
        except Exception:
            existing = None      # 集合不存在

        if existing == dim:
            _dim_state[collection] = dim
            _alive.add(collection)
            if collection == COLLECTION:
                _ensure_user_index(client, collection)  # 老集合可能缺索引，补建
            return True

        if existing is not None and existing != dim:
            # 维度不匹配（换过 embedding 模型）：重建集合
            logger.warning("Qdrant 集合 %s 维度 %s 与当前 %s 不符，重建集合。",
                           collection, existing, dim)
            client.delete_collection(collection)
            # 换了 embedding 模型 = 换了一套语义空间，旧的检索结果缓存全部作废。
            reset_docs_cache()

        client.create_collection(
            collection_name=collection,
            vectors_config=VectorParams(size=dim, distance=Distance.COSINE),
        )
        logger.info("Qdrant 集合 %s 已就绪（维度 %s）。", collection, dim)
        _dim_state[collection] = dim
        _alive.add(collection)
        if collection == COLLECTION:
            _ensure_user_index(client, collection)
        return True
    except Exception as e:
        logger.warning("Qdrant 建集合失败（%s）：%s: %s", collection, type(e).__name__, e)
        return False


async def _ensure_collection_async(dim: int, collection: str = COLLECTION) -> bool:
    """在线程里做集合自检。

    首次要 4~5 秒（查集合、缺索引还得补建）。直接写在 async 函数里会把
    **整个事件循环**按住：同一时间别人的对话、地图、课表全部排队。
    与 upsert / query_points 是同一个道理。

    它同时被 `MEMORY_TIMEOUT` 那一层 `wait_for` 包着 —— 放到线程里才真的可取消；
    同步调用卡在协程里时，超时只能等它自己跑完才生效。
    """
    return await asyncio.to_thread(_ensure_collection, dim, collection)


def clear_all_memory() -> dict:
    """**清空全部向量记忆**（把整个集合删掉，下次用到时自动重建）。

    什么时候需要它：
      · 演示/交付前要把环境恢复成"没有任何真实数据"；
      · 数据库被整体重建过（例如用 `CAMPUS_RESET_DB=1` 清库）——
        这种情况下**必须一起清向量库**：`users.id` 没有 AUTOINCREMENT，
        清库后第一个新用户会拿到 id=1，而 id=1 这个人的历史向量还在集合里躺着，
        新用户就会检索到**上一个人的隐私片段**。这正是 auth.py 注销账号时
        反复强调"必须调 delete_user_memory"的同一个理由，只是清库这条路更容易被忘掉。

    返回：
        {"ok": bool, "before": 向量条数或 None, "error": 可选}
        —— 未配置 Qdrant 时返回 {"ok": False, "skipped": True}，不抛异常。

    **只清 `emotion_memory`，不碰 `campus_docs`**。
    校园文档是「公共知识库」，不是任何人的隐私数据；清库/换包时把它删掉，
    学业规划立刻无法回答任何办事流程问题，而且下次启动不会自动重建（需要重新导入）。
    要重置文档库请显式调用 `clear_docs()`。
    """
    if not is_configured():
        logger.info("未配置 Qdrant，跳过清空向量记忆。")
        return {"ok": False, "skipped": True}
    try:
        client = get_qdrant()
        before = None
        try:
            before = getattr(client.get_collection(COLLECTION), "points_count", None)
        except Exception:
            pass                      # 集合本来就不存在，不算错
        client.delete_collection(COLLECTION)
        # 必须把「已确认存在」一起清掉，否则下面的 `_ensure_collection`
        #   会看到缓存的维度直接 return True —— 集合根本没被重建，
        #   之后每次记忆读写都 404，而且静默返回空（体验上就是"AI 突然记不住事了"）。
        _dim_state.pop(COLLECTION, None)
        _alive.discard(COLLECTION)
        logger.info("已清空 Qdrant 集合 %s（原有向量 %s 条）。", COLLECTION, before)
        # 立刻重建一个空集合，省得下一次对话时因为"集合不存在"报一次 warning
        _ensure_collection(settings.EMBED_DIM)
        return {"ok": True, "before": before}
    except Exception as e:
        logger.warning("清空 Qdrant 失败：%s: %s", type(e).__name__, e)
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def _ensure_user_index(client, collection: str = COLLECTION) -> None:
    """给 payload.user_id / memory_scope 建索引。

    Qdrant Cloud 有一条硬性要求：**只要检索时带 filter，被过滤的字段就必须先建索引**，
    否则查询直接返回 400（Index required but not found）。
    用户隔离按 memory_scope 过滤、注销清理还要按 user_id 兜底，两个索引都必需。
    """
    from qdrant_client.models import PayloadSchemaType

    # role 也要索引：情绪对话检索时只取「用户自己说过的」，见 search_memory(role=)。
    #   没有这个索引，云端会直接 400，表现为「记忆永远为空」—— 很难查。
    for field, schema in (("user_id", PayloadSchemaType.INTEGER),
                          ("memory_scope", PayloadSchemaType.KEYWORD),
                          ("role", PayloadSchemaType.KEYWORD)):
        try:
            client.create_payload_index(
                collection_name=collection,
                field_name=field,
                field_schema=schema,
            )
            logger.info("Qdrant payload 索引 %s 已就绪（%s）。", field, collection)
        except Exception as e:
            # 索引已存在时会抛错，这属于正常情况，不必升级为警告噪音
            logger.debug("创建 %s 索引时返回：%s: %s", field, type(e).__name__, e)


async def add_memory(user_id: int, text: str, role: str = "user", dim: int = settings.EMBED_DIM,
                     scope: str = "") -> bool:
    """把一条对话写入长期记忆。失败返回 False（不抛异常）。

    `scope` 是账号的随机记忆隔离键（users.memory_scope），必须由调用方传入。
      没有 scope 就**不写**：写进去也检索不到（检索端 fail-closed），
      不如直接跳过，省一次向量化调用。
    """
    text = (text or "").strip()
    scope = (scope or "").strip()
    if not text or not scope or not is_configured():
        return False
    client = get_qdrant()
    if client is None or not await _ensure_collection_async(dim):
        return False

    from services.glm import glm_embed

    try:
        vecs = await glm_embed([text])
        if not vecs:
            # 「没拿到向量」（余额不足 / 网络失败）与「维度不对」（模型降级）
            # 是两件事，日志必须分开：都报「维度不符」时，排查会被引到
            # embedding-2 降级上去，而真实原因是 429 余额不足。
            logger.info("记忆没写入：embedding 不可用，本轮跳过（对话不受影响）。")
            return False
        if len(vecs[0]) != dim:
            # 必须留日志：embedding-3 失败会自动退到
            #   embedding-2（1024 维），而集合是按 2048 建好的 —— 于是每条记忆
            #   都静默写不进去，用户只会觉得「AI 突然不记得我说过什么」，
            #   日志里一条线索都没有。优先吵一点，也要能查出是模型降级了。
            logger.warning(
                "记忆没写入：向量维度不符（期望 %s，实际 %s）。"
                "通常是 embedding-3 降级到了 embedding-2。",
                dim, len(vecs[0]),
            )
            return False
        from qdrant_client.models import PointStruct

        # 同步客户端不能在 async 函数里直接调：
        #   qdrant-client 是阻塞 IO，网络抖一下就是 0.8~15 秒，**整个事件循环**
        #   都停住 —— 同一时间其他人的对话、地图、课表请求全部排队。
        #   同文件的 delete_user_memory 早就用 to_thread 了，这两处漏了。
        await asyncio.to_thread(
            client.upsert,
            collection_name=COLLECTION,
            points=[PointStruct(
                id=str(uuid.uuid4()),
                vector=vecs[0],
                payload={
                    "user_id": int(user_id),        # 仅用于审计/导出，不作为隔离依据
                    "memory_scope": scope,          # 隔离键：随机、永不复用
                    "text": text[:500],
                    "role": role,
                    "ts": int(time.time()),
                },
            )],
        )
        return True
    except Exception as e:
        logger.warning("写入 Qdrant 失败：%s: %s", type(e).__name__, e)
        return False


async def search_memory(user_id: int, query: str, top_k: int = 3,
                        min_score: float = 0.35, dim: int = settings.EMBED_DIM,
                        scope: str = "", role: str = "") -> list:
    """按语义检索该用户的历史记忆。

    **fail-closed**：没有 `scope` 就返回空，绝不退回按 `user_id` 查。
       `users.id` 会被复用（没有 AUTOINCREMENT），按 id 检索正是
       「新账号继承旧记忆」那条事故路径；宁可这次没有记忆，也不能串号。

    `role="user"` 时只取**用户自己说过的话**。情绪对话必须这么用：
      连 AI 的回话一起检索，「记忆」里会混进 AI 自己的安慰句，
       模型拿到后会把那当成「用户说过的事」。回话不是关于用户的证据。

    Returns:
        相关片段文本列表（0~top_k 条）。任何异常都返回 []，不影响对话。
    """
    query = (query or "").strip()
    scope = (scope or "").strip()
    if not query or not scope or not is_configured():
        return []
    client = get_qdrant()
    if client is None or not await _ensure_collection_async(dim):
        return []

    from services.glm import glm_embed

    try:
        vecs = await glm_embed([query])
        if not vecs:
            # 与「维度不符」分开：这是 embedding 调用失败（常见于余额不足）。
            # 冷却期内每轮都会走到这里，所以用 info 不刷 warning。
            logger.info("记忆检索跳过：embedding 不可用，本轮无历史记忆。")
            return []
        if len(vecs[0]) != dim:
            logger.warning(
                "记忆检索跳过：向量维度不符（期望 %s，实际 %s）。"
                "通常是 embedding-3 降级到了 embedding-2。",
                dim, len(vecs[0]),
            )
            return []

        from qdrant_client.models import Filter, FieldCondition, MatchValue

        user_filter = Filter(must=[
            FieldCondition(key="memory_scope", match=MatchValue(value=scope))
        ])
        if role:
            user_filter.must.append(
                FieldCondition(key="role", match=MatchValue(value=role))
            )

        # 兼容不同版本的 qdrant-client：
        #   1.19+ 移除了 client.search()，改用 client.query_points()（返回 .points）。
        #   在历史版本上则回退到 search()。两条路都试，避免版本差异导致检索静默失效。
        hits = None
        if hasattr(client, "query_points"):
            # 同样要 to_thread：检索是每次情绪对话的必经之路，阻塞代价最大。
            resp = await asyncio.to_thread(
                client.query_points,
                collection_name=COLLECTION,
                query=vecs[0],
                limit=top_k,
                score_threshold=min_score,
                query_filter=user_filter,
            )
            hits = getattr(resp, "points", resp)
        else:  # pragma: no cover - 历史版本兼容
            hits = await asyncio.to_thread(
                client.search,
                collection_name=COLLECTION,
                query_vector=vecs[0],
                limit=top_k,
                score_threshold=min_score,
                query_filter=user_filter,
            )

        out = []
        for h in hits or []:
            t = (h.payload or {}).get("text", "").strip()
            if t and t not in out:
                out.append(t)
        return out
    except Exception as e:
        logger.warning("检索 Qdrant 失败，本次不带记忆：%s: %s", type(e).__name__, e)
        return []


def _is_missing_collection(e: Exception) -> bool:
    """这个异常是不是「集合不存在」。

    Qdrant 对不存在的集合返回 404，`qdrant_client` 抛 `UnexpectedResponse`
    并把状态码挂在 `status_code` 上；老版本只把 404 写进消息里，所以两条都认。
    """
    if getattr(e, "status_code", None) == 404:
        return True
    text = str(e).lower()
    return "not found" in text and "collection" in text


def delete_user_memory_sync(user_id: int, retries: int = 2, scope: str = "") -> bool:
    """删除某个用户的**全部**向量记忆（同步核心，可重试、删完验证）。

    为什么这个方法必须存在：
      SQLite 的 `users.id` 是自增主键，但**没有 AUTOINCREMENT**，删掉最大的一行后
      新插入会**复用同一个 id**。而 Qdrant 里所有向量靠 payload 关联用户，
      如果注销时只删 SQLite、不删 Qdrant：
          张三(id=1) 注销 -> 李四注册又拿到 id=1 -> 检索到张三的全部情绪记忆
      新用户会继承前一位用户的隐私记录。
      **"AI 没说出来" ≠ "数据不在"** —— 提示词约束只能限制输出，挡不住库，
      必须在存储层真删。

    两把过滤器（`memory_scope` + `user_id`）用 `should` 合成**一个**条件：
      · memory_scope 是当前隔离键，正常账号的向量都在它名下；
      · user_id 兜底早期（还没有 scope 字段时）写入的老向量。
      只删一把会留下另一把的残留，但**不代表要发两次请求** —— `should` 就是并集。
      一个往返 0.84 秒（跨洲，实测），注册按钮上原本等着 5 个：
        get_collection + 2×delete + 2×count ≈ 4~5 秒。合成后是 2 个 ≈ 1.9 秒。
      分开 count 再相加还有个数错了的问题：同一条向量 payload 里 scope 和
        user_id 都匹配，两遍都数到它 —— 「还剩 6 条」其实只有 3 条，
        而残留判定永远不通过，会白重试满 3 轮（那是 15 秒）。并集 count 才是真数。

    语义（调用方**必须**区分两种 False）：
      · 集合不存在 / 删后确认 0 条 -> True（清干净了）
      · 未配置 Qdrant / 连不上 -> False（调用方结合 is_configured() 判断）
      · 删了但**验证仍有残留** -> False（绝不能当作成功）

    为什么删完还要 count 一遍：Qdrant 的 delete 返回 acknowledged，
      只代表「收到了指令」，不代表「删完了」。线上实测出现过调用方以为
      清干净、实际向量还在的情况 —— 不验证就会把网络半途失败当成成功。

    Returns:
        True 表示确认清干净（可能本来 0 条也算成功）；False 表示未配置/失败。
    """
    if not is_configured():
        return False
    client = get_qdrant()
    if client is None:
        return False

    from qdrant_client.models import Filter, FieldCondition, MatchValue, FilterSelector

    scope = (scope or "").strip()
    conds = [FieldCondition(key="user_id", match=MatchValue(value=int(user_id)))]
    if scope:
        conds.insert(0, FieldCondition(key="memory_scope", match=MatchValue(value=scope)))
    # 只有一把时用 must（等价且更好读）；两把时 must 会成为「且」，必须用 should
    flt = Filter(should=conds) if len(conds) > 1 else Filter(must=conds)

    # 集合不存在 = 本来就干净，直接成功（否则下面的 count 会把「没集合」误判成失败）。
    # 已经确认过集合在线就跳过这次探测 —— 它同样是一个 0.84 秒的跨洲往返。
    # 注册路径只删不写，而 `_dim_state` 是检索/写入时才填的，所以那条路永远
    #   等不到它。必须自己记到 `_alive`，否则每次注册都多探一次（验证 2.4s → 1.8s）。
    if COLLECTION not in _alive and COLLECTION not in _dim_state:
        try:
            client.get_collection(COLLECTION)
            _alive.add(COLLECTION)
        except Exception:
            return True

    # 从这里开始计时：下面每一步都是**串行**的跨洲往返，也正好是调用方卡住的时间
    _t0 = time.monotonic()
    last_err = None
    for attempt in range(retries + 1):
        try:
            client.delete(
                collection_name=COLLECTION,
                points_selector=FilterSelector(filter=flt),
            )
        except Exception as e:
            if _is_missing_collection(e):
                _alive.discard(COLLECTION)
                return True      # 探测之后、删除之前集合被删掉了，同样算干净
            last_err = e
            logger.warning("删除 user_id=%s 的向量失败（第 %s 次）：%s: %s",
                           user_id, attempt + 1, type(e).__name__, e)
            continue
        try:
            res = client.count(collection_name=COLLECTION, count_filter=flt, exact=True)
            remaining = int(getattr(res, "count", 0) or 0)
            if remaining == 0:
                if attempt:
                    logger.info("user_id=%s 的向量已确认清空（第 %s 次尝试，%.1fs）。",
                                user_id, attempt + 1, time.monotonic() - _t0)
                return True
            last_err = RuntimeError("删除后仍有 %s 条残留" % remaining)
            logger.warning("user_id=%s 删除后仍有 %s 条残留（第 %s 次尝试）。",
                           user_id, remaining, attempt + 1)
        except Exception as e:
            if _is_missing_collection(e):
                _alive.discard(COLLECTION)
                return True
            last_err = e
            logger.warning("验证 user_id=%s 残留数失败（第 %s 次）：%s: %s",
                           user_id, attempt + 1, type(e).__name__, e)
    # 带上轮数与总耗时：这段是**同步**跑的，调用方（注册）就卡在这里等。
    #   只写「清理未确认」看不出慢在哪 —— 挂 15 秒和挂 3 秒长得一样，
    #   而排查时第一件想知道的就是「到底等了几轮、等了多久」。
    logger.warning("user_id=%s 的向量清理未确认（%s 轮，%.1fs）：%s",
                   user_id, retries + 1, time.monotonic() - _t0, last_err)
    return False


async def delete_user_memory(user_id: int, scope: str = "") -> bool:
    """异步包装：注销接口（async def）里调用，实际删除走同步核心。"""
    import asyncio
    return await asyncio.to_thread(delete_user_memory_sync, user_id, 2, scope)


async def count_user_memory(user_id: int, scope: str = "") -> int | None:
    """数一下某个用户在向量库里还有多少条记忆（拿不到就返回 None）。

    给 `services/data_export.py` 用：注销账号前要把这个人的数据**输出**出来，
    只报 SQLite 那几张表是不够的，向量库存了什么同样是用户数据的一部分。

    与 `delete_user_memory` 用**同一批过滤字段**（memory_scope + user_id）：
      只数 user_id 会把「还没有 scope 时代写的老向量」算进去，
      只数 scope 又会漏掉老向量 —— 两把相加才是这个人的全部。
    """
    if not is_configured():
        return None
    client = get_qdrant()
    if client is None:
        return None
    try:
        from qdrant_client.models import Filter, FieldCondition, MatchValue

        by_id = Filter(must=[
            FieldCondition(key="user_id", match=MatchValue(value=int(user_id)))
        ])
        scope = (scope or "").strip()
        if scope:
            # 两把过滤器要合成**一次** count（should = 并集），不能分别数再相加
            #   新向量的 payload 同时带 user_id 和 memory_scope，
            #   两次 count 都会数到它，注销页的「已删除 N 条记忆」直接翻倍。
            #   delete_user_memory_sync 里用的就是 should，这里对齐。
            flt = Filter(should=[
                by_id,
                Filter(must=[
                    FieldCondition(key="memory_scope", match=MatchValue(value=scope))
                ]),
            ])
        else:
            flt = by_id
        res = await asyncio.to_thread(
            client.count,
            collection_name=COLLECTION,
            count_filter=flt,
            exact=True,
        )
        return int(getattr(res, "count", 0) or 0)
    except Exception as e:
        logger.warning("统计 user_id=%s 的向量条数失败：%s: %s", user_id, type(e).__name__, e)
        return None


def stats() -> dict:
    """给 /api/emotion/memory/stats 用的健康信息。"""
    info = {"configured": is_configured(), "reachable": False, "points": 0}
    if not is_configured():
        return info
    client = get_qdrant()
    if client is None:
        return info
    try:
        # 构造客户端不会真正联网，所以这里必须实际发一次请求，
        # 否则「地址填错/域名解析失败」也会被误报成 reachable。
        c = client.get_collection(COLLECTION)
        info["reachable"] = True
        info["points"] = int(getattr(c, "points_count", 0) or 0)
    except Exception as e:
        logger.debug("Qdrant 健康检查失败：%s: %s", type(e).__name__, e)
    return info


# ============================================================================
# 校园公共文档（RAG）—— 与情绪记忆**分集合存放**
# ============================================================================
# 为什么不塞进 emotion_memory：那一套按 payload.user_id 强制过滤，且清库时要整集合删除。
# 校园文档是「所有人共享的同一份知识」，既不该按人过滤，也不该被「清个人数据」波及。
# 两个集合各管一件事，代价只是多一次 API 调用，换来的是清库时不会误删知识库。

def docs_stats() -> dict:
    """文档库健康信息：配没配、通不通、有多少块。"""
    info = {"configured": is_configured(), "reachable": False, "points": 0}
    if not is_configured():
        return info
    client = get_qdrant()
    if client is None:
        return info
    try:
        c = client.get_collection(DOCS_COLLECTION)
        info["reachable"] = True
        info["points"] = int(getattr(c, "points_count", 0) or 0)
    except Exception as e:
        logger.debug("文档库健康检查失败：%s: %s", type(e).__name__, e)
    return info


async def add_docs(chunks: list, dim: int = settings.EMBED_DIM, batch: int = 12) -> int:
    """把切好的文档块写入 campus_docs，返回实际写入条数。

    每块形如 `{"text": ..., "source": ..., "section": ..., "embed_text": ...}`。
    `text` 存进 payload（给模型/用户看），`embed_text` 只用来算向量 ——
    它带「《文档名》·小节 + 一句话结论」的上下文头，短查询靠它命中。

    点 id 用 **uuid5(source|section|text)** 而不是随机 uuid4：
      这样重复导入同一份语料是**覆盖**而不是叠加，不会越导越多、也不会
      因为一次失败重跑就把知识库灌成 3 份（检索时前 4 条全是同一段话）。
    """
    chunks = [c for c in (chunks or []) if (c.get("text") or "").strip()]
    if not chunks or not is_configured():
        return 0
    client = get_qdrant()
    if client is None or not await _ensure_collection_async(dim, DOCS_COLLECTION):
        return 0

    from services.glm import glm_embed
    from qdrant_client.models import PointStruct

    written = 0
    for i in range(0, len(chunks), batch):
        part = chunks[i:i + batch]
        try:
            vecs = await glm_embed([(c.get("embed_text") or c["text"]) for c in part])
        except Exception as e:
            logger.warning("文档块向量化失败（第 %s 批）：%s: %s", i // batch + 1, type(e).__name__, e)
            continue
        if not vecs or len(vecs) != len(part) or any(len(v) != dim for v in vecs):
            logger.warning("文档块向量维度不符（期望 %s），本批跳过。", dim)
            continue
        points = []
        for c, v in zip(part, vecs):
            key = "%s|%s|%s" % (c.get("source", ""), c.get("section", ""), c["text"])
            points.append(PointStruct(
                id=str(uuid.uuid5(uuid.NAMESPACE_URL, key)),
                vector=v,
                payload={
                    "text": c["text"][:1200],
                    "source": c.get("source", ""),
                    "section": c.get("section", ""),
                    "ts": int(time.time()),
                },
            ))
        try:
            client.upsert(collection_name=DOCS_COLLECTION, points=points)
            written += len(points)
        except Exception as e:
            logger.warning("写入文档块失败：%s: %s", type(e).__name__, e)
    if written:
        logger.info("校园文档已入库 %s 块。", written)
    return written


# 语义分数到这个值以上，视为「确实在讲同一件事」，不再要求字面重合
DOCS_STRONG_SCORE = 0.56

# 二字词里剔除虚词与**泛动作词**。
# 「申请」「办理」「流程」这类词几乎出现在每一篇办事指南里，
# 只靠它们匹配等于没匹配（问「怎么申请奖学金」会命中「缓考申请」）。
_LEX_STOP = {
    "怎么", "什么", "怎样", "如何", "请问", "可以", "需要", "一下", "我的", "我要",
    "想要", "哪些", "哪个", "哪里", "多少", "是不", "不是", "能不", "不能", "有没",
    "没有", "了吗", "了吧", "这个", "那个", "我们", "他们", "现在", "时候", "一个",
    "的话", "还是", "或者", "然后", "因为", "所以", "但是", "如果", "就是",
    "申请", "办理", "流程", "手续", "材料", "帮我", "帮忙", "知道", "告诉", "是否",
    "具体", "相关", "一些", "有关", "去到", "去哪", "在哪", "要带", "带上",
}


def _bigrams(text: str) -> set:
    """取中文二字词（去掉标点与虚词）。没有分词依赖，也不需要它。"""
    s = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text or "")
    return {s[i:i + 2] for i in range(len(s) - 1)} - _LEX_STOP


def _lex_anchored(query: str, text: str) -> bool:
    """问句与文档块之间有没有**字面**交集。

    只要有一处二字词重合就算锚定 —— 阈值定得松是故意的：
    这一步只是用来挡「语义上像、但根本不是同一件事」的假命中
    （校园卡补办 ↔ 毕业证明补办），不是为了做精确排序，排序仍由向量分数负责。
    """
    qb = _bigrams(query)
    return bool(qb and (qb & _bigrams(text)))


def _lex_cov(query: str, text: str) -> float:
    """问句的二字词有多大比例出现在这段文字里（0~1）。

    检索升级：字面锚点只当**开关**用（有/没有）时，命中的那几段仍然
      纯按向量分数排序。「寒假放到几号」查到的三段里，
      含「寒假」「放假」的段落和只沾「时间」二字的段落谁排前面全看余弦分，
      模型读到的前 4 段可能把最相关的那段挤掉。
      这里把覆盖度算成一个**分数**参与排序，字面越贴越靠前。
    """
    qb = _bigrams(query)
    if not qb:
        return 0.0
    return len(qb & _bigrams(text)) / len(qb)


# 混合排序权重：向量为主（语义），字面为辅（专有名词、办事名称）
DOCS_RANK_VEC = 0.72
DOCS_RANK_LEX = 0.28


def _bm25_hits(query: str, top_k: int, mode: str = "hybrid") -> list:
    """把 BM25 结果整成与向量命中同构的 dict（见 `services/bm25_docs.py`）。

    分数映射到同一量纲只是为了**展示与排序**的统一，不代表它等于余弦。
      哪一条能进候选仍由各自通道的门槛决定：向量看余弦，字面看覆盖度。
    """
    from services import bm25_docs

    out = []
    for r in bm25_docs.search(query, top_k=top_k):
        out.append({
            "text": r["text"],
            "source": r["source"],
            "section": r["section"],
            "score": round(DOCS_RANK_VEC * min(1.0, r["bm25"] / 12.0)
                           + DOCS_RANK_LEX * r["lex"], 4),
            "cos": 0.0,
            "lex": r["lex"],
            "bm25": r["bm25"],
            "mode": mode,
        })
    return out


# ---------------------------------------------------------------------------
# 文档检索结果缓存
# ---------------------------------------------------------------------------
# 为什么值得缓存：检索一次文档要跨洲访问 Qdrant（本项目用的是
#   australia-southeast1 的免费实例），实测 `query_points` 单次 **413 ms**，
#   而向量本身命中 `glm_embed` 的 LRU 后是 0 ms。也就是说——**同一句话再问
#   一遍，仍然要花 400 多毫秒等一条完全一样的网络往返**，这 400ms 直接加在
#   AI 回答的首字前面，是学生能实实在在感觉到的那一段。
#
# 为什么不担心「答旧内容」：检索是 (问句, 语料, 模型) 的纯函数。语料只在
#   `rag_docs.ingest()` 时变，那里会调 `reset_docs_cache()`（以及 bm25 的
#   reset）；换 embedding 模型会重建集合，`_ensure_collection` 里也会清。
#   所以缓存的有效期只受 TTL 约束，不受数据变更影响。
#
# 为什么不缓存「降级结果」：向量不可用时返回的是字面检索的兜底结果，
#   那是**故障态**。缓存它等于把一次 429 变成十分钟的「只能查字面」，
#   恢复之后用户还在拿旧答案。只缓存走通向量通道的结果。
_DOCS_CACHE_TTL = 600.0        # 10 分钟
_DOCS_CACHE_MAX = 128          # 与 glm_embed 的 LRU 同量级
_docs_cache: "dict[str, tuple[float, list]]" = {}
_docs_cache_lock = threading.Lock()
_docs_cache_hit = 0
_docs_cache_miss = 0


def reset_docs_cache() -> None:
    """丢掉文档检索缓存（语料重新导入 / 集合重建后调用）。"""
    with _docs_cache_lock:
        _docs_cache.clear()


def docs_cache_stats() -> dict:
    """命中情况：管理页排查「为什么这次快了」时用得上。"""
    with _docs_cache_lock:
        return {"size": len(_docs_cache), "hit": _docs_cache_hit,
                "miss": _docs_cache_miss, "ttl": int(_DOCS_CACHE_TTL)}


def _docs_cache_get(key: str):
    global _docs_cache_hit, _docs_cache_miss
    now = time.monotonic()
    with _docs_cache_lock:
        item = _docs_cache.get(key)
        if item is None:
            _docs_cache_miss += 1
            return None
        at, hits = item
        if now - at > _DOCS_CACHE_TTL:
            _docs_cache.pop(key, None)
            _docs_cache_miss += 1
            return None
        _docs_cache_hit += 1
        # 交给调用方的是**副本**：下游（rerank / 提示词拼装）可能就地加字段，
        #   共享同一批 dict 会让第二次命中的结果带着上一次的改动。
        return [dict(h) for h in hits]


def _docs_cache_put(key: str, hits: list) -> None:
    with _docs_cache_lock:
        if len(_docs_cache) >= _DOCS_CACHE_MAX:
            # 先清过期的；都新鲜就丢最早写入的那条（不需要严格 LRU ——
            #   命中率差异可以忽略，而维护一个双向链表不值得）。
            now = time.monotonic()
            for k in [k for k, (at, _) in _docs_cache.items()
                      if now - at > _DOCS_CACHE_TTL]:
                _docs_cache.pop(k, None)
            if len(_docs_cache) >= _DOCS_CACHE_MAX:
                _docs_cache.pop(next(iter(_docs_cache)), None)
        _docs_cache[key] = (time.monotonic(), [dict(h) for h in hits])


async def search_docs(query: str, top_k: int = 4, min_score: float = 0.40,
                     dim: int = settings.EMBED_DIM) -> list:
    """检索校园文档。

    Returns:
        `[{"text","source","section","score"}]`，按分数降序；0~top_k 条。
        任何异常都返回 []（不抛），调用方据此决定「说不知道」还是「照常回答」。

    这里**没有** user_id 过滤 —— 文档是公共知识。

    **为什么光靠向量分数不够**（遇到的）：
      问「校园卡丢了怎么补」，向量检索给出的最高分是 0.458 —— 命中的是
      「毕业、学位证明书办理流程」，因为两者都带「补办证件」的语义。
      语料里根本没有校园卡这件事，但分数足够高，模型就会照着毕业证明的流程回答。
      纯阈值也没法救：真正该命中的「什么时候放寒假」只有 0.440，
      比那条错命中还低 —— 把阈值提到 0.46，先被切掉的反而是正确答案。

      所以这里加一层**字面锚点**（hybrid）：把问句切成二字词（去掉「怎么/什么/
      可以」这类虚词），要求命中的文档块里至少出现过其中一个。
      · 语义强相关（≥0.56）→ 直接放行，不要求字面重合；
      · 语义中等（0.40~0.56）→ 必须有字面锚点，否则丢掉；
      · 语义低于 0.40 → 直接丢。
      这样「校园卡丢了」（与毕业证明零字面重合）被拦下，
      而「什么时候放寒假」（含「寒假」二字）即使只有 0.44 也能留下。
    """
    query = (query or "").strip()
    if not query or not is_configured():
        return []
    # 缓存键带上决定结果的三个参数：同一句话、不同 top_k 是两次不同的检索。
    #   问句做空白折叠（多个空格 -> 一个），大小写不折 —— 中文问句里的大小写
    #   只出现在英文缩写上（「MBTI」「SCL-90」），折了反而不该共用结果。
    _cache_key = f"{' '.join(query.split())}|{top_k}|{round(float(min_score), 3)}|{dim}"
    _cached = _docs_cache_get(_cache_key)
    if _cached is not None:
        return _cached
    client = get_qdrant()
    if client is None or not await _ensure_collection_async(dim, DOCS_COLLECTION):
        return []

    from services.glm import glm_embed
    # 口语词 -> 文档用词的查询扩展（只给检索用，判路由/展示仍用原句）。
    #   「饭卡没钱了怎么充」原句里没有「一卡通」，embedding 拉不到充值那篇；
    #   补上「一卡通」之后才落在同一片语义里。
    from services.docs_lexicon import expand_query

    _expanded = expand_query(query)

    try:
        vecs = await glm_embed([_expanded])
    except Exception as e:                    # noqa: BLE001 —— glm_embed 自己会吞，双层保险
        logger.warning("文档检索取向量失败：%s: %s", type(e).__name__, e)
        vecs = []
    if not vecs or len(vecs[0]) != dim:
        # 向量通道不可用（额度不足 / 网络 / 模型降级）时**不能返回 []**：
        #   47 篇语料全靠 embedding，等于「GLM 一停，校园问答全瘫」，只剩按
        #   文件名匹配的粗兜底。改走字面通道 —— 召回差一点，但答得出来。
        _lex_only = _bm25_hits(_expanded, top_k, mode="lexical")
        if _lex_only:
            logger.info("文档检索：向量不可用，改走字面检索（%d 条）", len(_lex_only))
        return _lex_only

    try:

        if hasattr(client, "query_points"):
            resp = client.query_points(
                collection_name=DOCS_COLLECTION,
                query=vecs[0],
                limit=max(top_k * 3, 8),      # 多取一些，给下面的字面校验留余量
                score_threshold=min_score,
            )
            hits = getattr(resp, "points", resp)
        else:  # pragma: no cover - 历史版本兼容
            hits = client.search(
                collection_name=DOCS_COLLECTION,
                query_vector=vecs[0],
                limit=max(top_k * 3, 8),
                score_threshold=min_score,
            )

        out, seen = [], set()
        for h in hits or []:
            p = h.payload or {}
            t = (p.get("text") or "").strip()
            if not t or t in seen:
                continue
            seen.add(t)
            cos = float(getattr(h, "score", 0.0) or 0.0)
            # 锚点用**扩展后**的句子，不是原句。
            #   用原句时：「考研教室有吗」经词表补出「专座」，向量分 0.53
            #   （落在 0.40~0.56 这段），而原句里没有「专座」二字 —— 命中的
            #   《图书馆专座管理办法》因为没有字面锚点被丢掉，最后取到
            #   《新教务系统操作指南》0.43，答成「教务系统里有教室借用模块」。
            #   扩展词本来就是**文档侧的用词**，拿它当锚点是这一层的原意；
            #   只有扩展后才可能锚定的情况，正是词表在起作用的那些句子。
            if cos < DOCS_STRONG_SCORE and not _lex_anchored(_expanded, t):
                logger.debug("丢弃无字面锚点的文档块（%.3f）：%s", cos, t[:30])
                continue
            # 门槛只看**余弦**（口径不变，答不出来的仍然答不出来），
            #   排序用「余弦 + 字面覆盖」的混合分：同一批候选里，字面更贴的上来。
            _sec = (p.get("section") or "").strip()
            lex = _lex_cov(_expanded, f"{_sec} {t}")
            out.append({
                "text": t,
                "source": (p.get("source") or "").strip(),
                "section": _sec,
                "score": round(DOCS_RANK_VEC * cos + DOCS_RANK_LEX * lex, 4),
                "cos": round(cos, 4),
                "lex": round(lex, 3),
                "mode": "vector",
            })
        out.sort(key=lambda x: x["score"], reverse=True)
        # 候选定下来后先做一次**融合重排**：评测集上 R@1 0.856→0.876、
        #   R@3 0.980→0.990（`tools/eval_docs.py --grid`）。重排只改顺序，
        #   不改门槛 —— 答不出来的仍然答不出来，这条边界不能被重排绕过。
        if out:
            from services import rerank_docs
            out = rerank_docs.rank(_expanded, out)
        # 向量没铺满 top_k 时用字面通道**填空位**（不改已有顺序）：
        #   短查询（「校历」「一卡通怎么充」）向量经常只给 1~2 条，空着的位置
        #   本来也浪费。只追加、不插队 —— 字面结果排在向量候选之后。
        if len(out) < top_k:
            _have = {h["text"] for h in out}
            for _r in _bm25_hits(_expanded, top_k):
                if _r["text"] in _have:
                    continue
                out.append(_r)
                _have.add(_r["text"])
                if len(out) >= top_k:
                    break
        out = out[:top_k]
        # 只在这一条返回路径上写缓存：上面的降级返回（字面兜底）与异常返回
        #   都是故障态，缓存它们等于把一次失败延长十分钟。
        _docs_cache_put(_cache_key, out)
        return out
    except Exception as e:
        logger.warning("检索校园文档失败：%s: %s", type(e).__name__, e)
        return []


def clear_docs() -> dict:
    """清空文档库（**只在显式要重建语料时调用**，不在清库流程里）。"""
    if not is_configured():
        return {"ok": False, "skipped": True}
    client = get_qdrant()
    if client is None:
        return {"ok": False, "skipped": True}
    try:
        before = None
        try:
            before = getattr(client.get_collection(DOCS_COLLECTION), "points_count", None)
        except Exception:
            pass
        client.delete_collection(DOCS_COLLECTION)
        _dim_state.pop(DOCS_COLLECTION, None)
        reset_docs_cache()
        logger.info("已清空文档库 %s（原有 %s 块）。", DOCS_COLLECTION, before)
        return {"ok": True, "before": before}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
