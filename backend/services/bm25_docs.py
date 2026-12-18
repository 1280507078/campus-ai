"""
字面检索（BM25）作为向量通道的召回补齐与降级通道。

## 功能定位

`qdrant.search_docs` 的字面层仅负责两项任务：作为中等余弦相似度的开关条件，以及在向量候选结果内按字面覆盖度重排。此设计导致两种局限性：

1. 向量未召回的内容无法通过字面层获取，短查询、专有名词及学生口语（如「饭卡」vs「一卡通」）易因 embedding 分数低而被遗漏。
2. 当 `glm_embed` 服务不可用（额度不足/网络问题/模型降级）时，`search_docs` 返回空结果，系统退至基于文件名匹配的粗粒度兜底方案。

BM25 层通过中文二元组切分、英文数字按词切分的方式补充召回，无需分词依赖。索引在进程内构建（48 篇文档/几百块内容，耗时几十毫秒），查询为纯本地计算。

## 与向量层的关系

- **降级**：向量服务不可用时直接返回 BM25 结果，应用字面覆盖门槛（宁缺勿错）。
- **补齐**：向量服务可用时仅补充不足的 top_k 结果，不改变原有向量排序顺序。此设计基于向量排序已通过多轮实测调优的考虑，避免字面结果干扰相关性。

## 设计边界

- 不干预语义阈值：DOCS_STRONG_SCORE（0.40）仍仅基于余弦相似度判断。
- 不引入额外依赖：中文短文档采用二元组切分已足够，减少依赖项以提升部署稳定性。
"""
from __future__ import annotations

import math
import re
import threading

# BM25 标准参数：k1 控制词频饱和，b 控制文档长度归一。
# 中文二元组的重复率比英文单词高，k1 取小一点（1.2）让「图书馆」出现 3 次
# 不会比出现 1 次高太多分 —— 本项目要的是「这篇讲这件事」，不是词频统计。
_K1 = 1.2
_B = 0.75

# 字段权重（BM25F 的简化）：文件名 > 正文 > 篇头。
# · 文件名 3：「退学怎么办」必须落到《3.退学手续办理流程》，而不是
#   《新教务系统-学籍异动》里那节「休学、保留学籍、退学」；
#   —— 标题里带着这个词，才是"这一篇在讲它"；
# · 篇头 0.35：一句话/常问只用来**兜召回**（「几点开门」这种问法只在常问里），
#   但绝不能和正文同权 —— 篇头会附在每一块上，同权等于把整篇文档的块拉平。
_W_SRC = 3.0
_W_HEAD = 0.35
_BODY_BONUS = 1.5
# 标题命中另提供一份不饱和的加分。BM25 算法中词频存在饱和现象（tf 最大值为 idf*(k1+1)），因此将 _W_SRC 调至 6 无法显著提升「图书馆」的分数。而「图书馆几点开门」会被《食堂与档口一览》中的「不知道几点开门？」抢走，因为前者包含三个高 idf 值的词（几点/开门/点开），后者仅包含两个低 idf 值的词（图书/书馆）。   标题命中是对"主体是谁"的判断，不该跟正文词频挤同一个饱和函数。
_NAME_BONUS = 2.0

# 字面覆盖门槛按字计算，不按二元组计算。采用字面计算的原因是二元组会导致重复计数，例如「计算机」会被拆分为计算/算机/机的三块，造成虚高的覆盖比例。按字计算可如实反映实际覆盖情况。经测试，0.45 的阈值在 283 条可答用例中无损失，且能有效过滤负样本（如宿舍养宠物 0.416、报考驾照 0.408、熄灯后上网 0.41）。   或《四六级报名》去凑答案。检索层拒答 5/20 → 8/20。
MIN_COVER = 0.45

_lock = threading.Lock()
_cache: dict = {"built": False, "index": None}


def reset() -> None:
    """丢掉索引（语料重新导入后调用，见 `rag_docs.ingest`）。"""
    with _lock:
        _cache["built"] = False
        _cache["index"] = None


def _tokens(text: str) -> list:
    """切词：英文数字按词，中文按二元组。

    中文不做分词是**有意的**：`jieba` 会多一个依赖和一份词典，而本实现的
      查询都很短（「图书馆几点开门」），二元组召回已经够，且不会因为
      分词边界把「图书馆」切成「图书/馆几」之外的怪东西。
    """
    s = (text or "").lower()
    out = re.findall(r"[a-z0-9]{2,}", s)
    han = "".join(re.findall(r"[\u4e00-\u9fa5]", s))
    if len(han) == 1:
        out.append(han)
    else:
        out.extend(han[i:i + 2] for i in range(len(han) - 1))
    return out


def _chars(text: str) -> set:
    """取「字」的集合（汉字单字 + 英文数字词），用于算覆盖度。

    覆盖度只看**字**，不看二元组：二元组会把一个词数成三遍（见 MIN_COVER）。
    """
    s = (text or "").lower()
    out = set(re.findall(r"[a-z0-9]{2,}", s))
    out.update(re.findall(r"[\u4e00-\u9fa5]", s))
    return out


def _query_tokens(query: str) -> list:
    """查询侧切词并去掉虚词/泛动作词。

    词表用 `qdrant._LEX_STOP`（函数内导入，避免与 qdrant 循环引用）：
      两层的「什么算噪音」必须是同一套，否则会出现「锚点层认为没重合、
      字面层认为高度重合」这种互相打架的结论。
    """
    try:
        from services.qdrant import _LEX_STOP
    except Exception:                       # noqa: BLE001 —— 极端情况下不影响检索
        _LEX_STOP = set()
    return [t for t in _tokens(query) if t not in _LEX_STOP]


def _build() -> dict:
    from services import rag_docs

    chunks = rag_docs.build_chunks()
    docs, df, total = [], {}, 0
    for c in chunks:
        # 索引的是 `embed_text`，不是 `text`。这一条是整个模块的关键：
        #   `text` 是**给用户看的正文**，像「1/21 起放寒假」这种结论只写在篇头的
        #   「一句话 / 常问」里，正文表格里只有 这种日期。
        #   只索引正文 → 「寒假放到几号」一个字都命中不了（例：返回 0 条）
        #   而向量通道索引的正是 `embed_text`，两层就在同一个语料面上。
        #   篇头里还有《文档名》与网友问法，等于顺便把文件名信号带进来了。
        body_emb = c.get("embed_text") or f"{c.get('section') or ''} {c.get('text') or ''}"
        txt = c.get("text") or ""
        # 篇头（《文档名》+ 一句话 + 常问）与正文**分开加权**。
        #   整段 embed_text 同权时，篇头那句话会附在**每一块**上：
        #   「寒假放到几号」在一篇 11 块的校历里，11 块都含「寒假」二字，
        #   BM25 只能靠长度归一决胜负 —— 结果把《节假日》那块顶到第一，
        #   模型据此答成「寒假从元旦开始」。
        #   正文里真正写着「起放寒假」的是《总体时间》那块，
        #   给正文满权、篇头 0.35 权，它才排得上来。
        if body_emb.endswith(txt) and txt:
            head = body_emb[:-len(txt)]
        else:                                   # 截断 / 空正文：整段都当篇头
            head = body_emb
        tf = {}
        for t in _tokens(txt):
            tf[t] = tf.get(t, 0) + 1.0
        # 小节名属于正文侧（「开馆时间」这种信息只在标题上）
        for t in _tokens(c.get("section") or ""):
            tf[t] = tf.get(t, 0) + 1.0
        for t in _tokens(head):
            tf[t] = tf.get(t, 0) + _W_HEAD
        # 文件名加权：同一句「退学怎么办」，正文里「退学」只出现在
        #   《3.退学手续办理流程》的一处，而《新教务系统-学籍异动》的小节名
        #   就叫「休学、保留学籍、退学」，纯 BM25 会把后者顶上来 —— 可学生要的
        #   是办事流程（家长意见、行政楼 209、凭离校通知离校），不是系统菜单。
        #   文件名是**这篇讲什么**的硬信号（`docs_fallback` 也一直这么用），
        #   这里给它 +2 的词频权重，相当于「标题里出现 = 多写了两遍」。
        name_set = set(_tokens(c.get("source") or ""))
        for t in name_set:
            tf[t] = tf.get(t, 0) + _W_SRC
        for t in tf:
            df[t] = df.get(t, 0) + 1
        dl = sum(tf.values())
        total += dl
        body_set = set(_tokens(txt)) | set(_tokens(c.get("section") or ""))
        docs.append({"chunk": c, "tf": tf, "dl": dl, "set": set(tf),
                     "body": body_set, "name": name_set,
                     "chars": _chars(body_emb)})
    n = len(docs) or 1
    avgdl = (total / n) if total else 1.0
    idf = {t: math.log(1 + (n - v + 0.5) / (v + 0.5)) for t, v in df.items()}
    # 单字的文档频率：用来给覆盖度**加权**。
    #   「的 / 是 / 在 / 几」几乎每块都有，沾到它们不算命中；
    #   「量 / 冷 / 历 / 校」只在少数块里出现，沾到一个才算真的沾边。
    char_df: dict = {}
    for d in docs:
        for ch in d["chars"]:
            char_df[ch] = char_df.get(ch, 0) + 1
    char_idf = {ch: math.log(1 + (n - v + 0.5) / (v + 0.5))
                for ch, v in char_df.items()}
    max_char_idf = math.log(1 + (n + 0.5) / 0.5)     # 语料里没有这个字
    return {"docs": docs, "idf": idf, "avgdl": avgdl or 1.0,
            "char_idf": char_idf, "max_char_idf": max_char_idf}


def index() -> dict:
    """取索引（首次调用时建，之后常驻）。"""
    with _lock:
        if _cache["built"] and _cache["index"]:
            return _cache["index"]
        idx = _build()
        _cache["index"] = idx
        _cache["built"] = True
        return idx


def search(query: str, top_k: int = 4, min_cover: float = MIN_COVER) -> list:
    """按字面相关度检索文档块。

    Returns:
        `[{"text","source","section","bm25","lex"}]`，按 bm25 降序；0~top_k 条。
        没通过覆盖门槛的一律丢掉 —— 这一层**宁可少给**：调用方在向量不可用时
        会直接拿它回答学生，给出一个「沾了一个字」的块比说「没收录」更糟。
    """
    query = (query or "").strip()
    if not query:
        return []
    qt = _query_tokens(query)
    if not qt:
        return []
    qset = set(qt)
    qchars = _chars(query)

    try:
        idx = index()
    except Exception:                       # noqa: BLE001 —— 建索引失败不能让问答挂掉
        return []

    idf, avgdl = idx["idf"], idx["avgdl"]
    c_idf, c_max = idx["char_idf"], idx["max_char_idf"]
    # 问句里每个字的权重（语料里没有的字按最高权重算 —— 问了一个不存在的
    # 概念时，分母被抬高，覆盖度自然掉下去）
    q_w = {ch: c_idf.get(ch, c_max) for ch in qchars}
    q_wsum = sum(q_w.values()) or 1.0
    scored = []
    for d in idx["docs"]:
        overlap = qset & d["set"]
        if not overlap:
            continue
        # 覆盖度 = **加权**命中比例（见 MIN_COVER 的注释）。
        hit_w = sum(w for ch, w in q_w.items() if ch in d["chars"])
        cover = hit_w / q_wsum
        if cover < min_cover:
            continue
        s = 0.0
        for t in overlap:
            tf = d["tf"].get(t, 0)
            if not tf:
                continue
            s += idf.get(t, 0.0) * (tf * (_K1 + 1)) / (
                tf + _K1 * (1 - _B + _B * d["dl"] / avgdl))
        if s <= 0:
            continue
        # 正文命中额外加权（BM25F 的简化版）。只靠 BM25 时，命中词相同的
        #   几块谁排前面由**长度**决定 —— 短的那块赢。于是「寒假放到几号」把
        #   《节假日》（元旦一条、107 字）顶到第一、《总体时间》
        #   （正文写着「起放寒假」，283 字）反而排后，
        #   模型据此答成「寒假从元旦开始」。
        #   正文里出现过查询词，才是"这一块在讲这件事"的硬证据。
        s += _BODY_BONUS * sum(idf.get(t, 0.0) for t in overlap if t in d["body"])
        s += _NAME_BONUS * sum(idf.get(t, 0.0) for t in overlap if t in d["name"])
        scored.append((s, cover, d["chunk"]))

    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    out, seen, per_src = [], set(), {}
    for s, cover, c in scored:
        text = (c.get("text") or "").strip()
        if not text or text in seen:
            continue
        src = (c.get("source") or "").strip()
        # 同一篇最多给 2 块：一篇长文档有 11 个块，纯按分数排会让 4 个位置
        #   全被同一篇占满 —— 问「校园卡怎么办」时其他候选一个都进不来。
        #   2 块足够覆盖「结论 + 步骤」两段，又不至于把候选面压成一篇。
        if per_src.get(src, 0) >= 2:
            continue
        seen.add(text)
        per_src[src] = per_src.get(src, 0) + 1
        out.append({
            "text": text,
            "source": src,
            "section": (c.get("section") or "").strip(),
            "bm25": round(s, 3),
            "lex": round(cover, 3),
        })
        if len(out) >= max(1, top_k):
            break
    if not out:
        # 字面通道 0 命中：管理页的「检索空结果率」就是它。异常路径不计，
        #   那些属于「索引坏了」，会走 error 指标。
        try:
            from services import metrics
            metrics.bump("empty_retrieval")
        except Exception:                    # noqa: BLE001
            pass
    return out
