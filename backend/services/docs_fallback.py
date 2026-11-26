"""向量检索为空时，按**语料文件名**兜底找一篇。

## 为什么需要它

问「校历在哪看」→ 向量检索 **0 命中**，系统回「学校公开的手册里没有写这一条」，
而语料里明明有一篇《阳光学院2026-2027学年校历》。同一句话换个说法
「什么时候放寒假」却能命中那篇（0.439）。

所以不是语料缺，是**短查询 + 专有名词**在向量空间里语义太弱：
「校历」两个字的信息量不足以把它拉到任何一篇附近。而学生问话里用的词，
往往**就是文件名里的词** —— 这种时候字面匹配比向量可靠。

## 三条纪律（改之前先读）

① **只在向量检索为空时启用**。有向量结果就信向量，不要两套结果混着排。
② **只匹配文件名与头部的「常问」**，不扫正文。扫正文的话「办理」这种通用词会命中一大片，
   等于把整批语料全塞给模型 —— 那比"说不知道"更糟。「常问」能用是因为它是
   **人工写的问题**（一篇三五条），不是正文里随便一句话。
③ **最多 1 篇、截断 1800 字**。兜底是为了"别答不知道"，不是为了塞满上下文。

## 误伤是怎么挡住的

· 通用词黑名单（指南 / 流程 / 办理 / 时间 …）：它们在几乎所有文件名里都有，
  命中它们等于没命中；
· 2 字片段必须是文件名的**结尾核心词**（「校历」「答疑」这种），
  否则「时间」「学生」会乱命中；
· 命中之后仍然要走 `_missing_actions()` 那层检查 —— 比如问「一卡通丢了怎么补办」
  会命中《校园一卡通线上充值指南》，但片段里没有「补办」这个动作，
  上层会照旧回答"这条流程没写"。兜底只负责**给出可读的材料**，不替它下结论。
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from services.docs_lexicon import ALIAS as _ALIAS

logger = logging.getLogger(__name__)

# 太长会把整篇塞进上下文；1800 字 ≈ 一份校历的关键日期段
MAX_CHARS = 1800

# 文件名里出现但对"是哪一篇"没有区分度的词
_GENERIC = {
    "指南", "流程", "办理", "管理", "使用", "办法", "须知", "方法", "时间",
    "问题", "答疑", "规定", "细则", "制度", "工作", "职责", "说明", "申请",
    "操作", "学生", "校园", "图书", "服务", "系统", "相关", "以上", "下列",
    "全体", "学子", "学年", "学院", "阳光",
    # 「报名」和「申请」同类：辅修、重修、转专业、微专业都报名，
    #   只看这两个字会把「微专业怎么报名」送回《辅修报名流程》——
    #   验证就是这么错配的（答了一段辅修的话，还标了辅修的出处）。
    "报名",
}


def _docs_dir() -> Path:
    """惰性导入，避免这个纯函数模块被 Qdrant / 向量服务连带初始化。"""
    from services.rag_docs import DOCS_DIR

    return DOCS_DIR


def name_key(title: str) -> str:
    """篇名归一：去掉序号前缀与【】前缀。

    ★ 只用来判断「两处叫法是不是同一篇」：向量检索的篇名带着文件名里的「9.」，
      文件名兜底给的是洗过的篇名 —— 不归一就会把同一篇列两遍
      （实测「查卷怎么申请」的出处：
        《学生查卷申请办理流程》《学生查卷申请办理流程》）。
    """
    n = re.sub(r"^\s*\d+\s*[.、]\s*", "", title or "")
    n = re.sub(r"^【[^】]*】\s*", "", n)
    return n.strip()


def doc_title(p: Path) -> str:
    """文件名 -> 文档标题（去掉开头序号与【】前缀，去扩展名）。"""
    return name_key(p.stem)


def _squash(s: str) -> str:
    return re.sub(r"[\s，。、？！?!：:；;（）()《》\"'“”‘’—\-~·|]+", "", s or "")


# 学生口语 -> 文件名用词。为什么必须有这一层：
#   「什么时候放寒假」里**没有**任何一个字出现在《…学年校历》这个文件名上，
#   但它问的就是校历里的事。纯字面匹配会把这类最常问的问题全漏掉。
#   表在 `docs_lexicon.py`（与检索的查询扩展共用一份，不要在这里另写一张）。


def _alias_hit(core: str, query: str) -> str:
    """按别名表再试一次：文件名核心词命中了某个别名组，就问句里有没有它的口语说法。"""
    q = _squash(query)
    if not q:
        return ""
    for key, words in _ALIAS.items():
        if key not in core:
            continue
        for w in words:
            if w in q and w not in _GENERIC:
                return w
    return ""


def _best_fragment(core: str, query: str, hi: int = 6) -> str:
    """文件名核心词里，**最长且不是通用词**、且出现在问句里的那一段。"""
    q = _squash(query)
    if not q:
        return ""
    for n in range(min(hi, len(core)), 1, -1):
        for i in range(len(core) - n + 1):
            frag = core[i:i + n]
            if frag in _GENERIC or frag not in q:
                continue
            return frag
    return ""


# 问句里的**壳子**：它们谁都在用，重合再多也说明不了问的是哪件事。
#   「辅修什么时候报名」和校历的「什么时候报到」能重合出 5 个字（什么时候报）——
#   不剥掉这层壳，兜底就会把辅修问成校历（验证出现过）。
_SHELL = re.compile(
    r"怎么|怎样|如何|什么时候|啥时候|什么时间|什么|哪些|哪个|哪一层|哪层|哪里|哪儿|"
    r"在哪|几点|多少|多久|多长|多远|要不要|能不能|可不可以|可以|需要|应该|"
    r"要|能|该|用|去|找谁|是谁|谁|我|你|呢|吗|吧|啊|的|了"
)


def _bare(s: str) -> str:
    """压掉标点与问句壳子，只留「问的是哪件事」的那几个字。"""
    return _SHELL.sub("", _squash(s))


def _longest_common(a: str, b: str) -> tuple:
    """两串的**最长连续公共子串**，返回 `(长度, 子串)`。"""
    if not a or not b:
        return 0, ""
    prev = [0] * (len(b) + 1)
    best, best_end = 0, 0
    for i, ca in enumerate(a, 1):
        cur = [0] * (len(b) + 1)
        for j, cb in enumerate(b, 1):
            if ca == cb:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best, best_end = cur[j], i
        prev = cur
    return best, a[best_end - best:best_end]


def _question_hit(query: str) -> tuple:
    """按每篇头部的「常问」问法找一篇，返回 `(重合字数, path)`；没有就 `(0, None)`。

    ## 为什么文件名不够

    问「微专业怎么报名」，文件名兜底给出的片段是「报名」——
    四篇都带「报名」，最后按文件顺序选中了《辅修报名流程》，
    于是学生收到一段辅修的话，还标着辅修的出处。
    问「图书馆研讨间怎么预约」，片段是「图书馆」——更糟，命中《图书馆开放时间》。

    语料每篇头部本来就写了一行「学生是这样问的」（`> 常问：…`），
    那是**人写的问题**，与问句的形态天然对得上：它比文件名里那几个公文词
    可靠得多。所以兜底先过一遍「常问」，找不到再退回文件名。

    ## 三条判据（缺一条就会错配）

    ① **剥掉问句壳子再比**：「辅修什么时候报名」和校历的「什么时候报到」
       能重合出 5 个字（什么时候报），不剥壳就会把辅修问成校历。
    ② **重合片段必须是某一方的开头**：「复学要什么证明」与休学的
       「因病休学要什么证明」会重合出「学证明」——看着 3 个字，其实是从
       「休学」中间劈开的半截词，一问就串到休学去了。
    ③ **同一段话不能在很多篇里都出现**：「图书馆」在十来篇的「常问」里都有，
       谁先谁赢；「研讨间」只在《空间使用》里有，它才说明问题。
    """
    from services.rag_docs import doc_questions

    qs = _bare(query)
    # 剥完壳只剩一两个字时（「书怎么借」→「书借」），壳子里**全是信息**
    #   再拿这两个字去比就什么也比不出来。这时改用原句整串比：
    #   「书怎么借」和借阅流程的「书怎么借」是同一个句子，一模一样。
    full = _squash(query)
    use_full = len(qs) < 3
    if use_full:
        if len(full) < 3:
            return 0, None
        qs = full

    cands = []          # (重合长度, 重合片段, path)
    for p in sorted(_docs_dir().glob("*.md")):
        try:
            text = p.read_text(encoding="utf-8")
        except OSError:
            continue
        for q in doc_questions(text):
            ph = _squash(q) if use_full else _bare(q)
            n, sub = _longest_common(qs, ph)
            if n < 3:
                continue
            if sub != qs[:n] and sub != ph[:n]:
                continue
            cands.append((n, sub, p))

    if not cands:
        return 0, None

    # ③ 这段重合在几篇的「常问」里出现过
    spread: dict[str, set] = {}
    for _, sub, p in cands:
        spread.setdefault(sub, set()).add(p)
    fine = [(n, p) for n, sub, p in cands if len(spread[sub]) <= 2]
    if not fine:
        return 0, None
    n, p = max(fine, key=lambda x: x[0])
    return n, p


def local_doc_hits(query: str, limit: int = 1) -> list:
    """给最像的 `limit` 篇；找不到就返回 `[]`。

    顺序：**先按「常问」锚点**（问法是照着学生的口吻写的，最贴）→
    再按文件名（含别名表）。

    Returns:
        与 `qdrant.search_docs()` 同构：`[{"text","source","section","score"}]`，
        `score` 固定 0.0（它是字面兜底，不该被当成向量相似度去比大小）。
    """
    d = _docs_dir()
    if not d.is_dir() or not (query or "").strip():
        return []

    qs = _squash(query)
    n_q, p_q = _question_hit(query)
    if p_q is not None:
        path, hit = p_q, "常问"
    else:
        best = None            # (命中长度, 是否别名, 覆盖率, path, 命中片段)
        for p in sorted(d.glob("*.md")):
            title = doc_title(p)
            # 去掉"…指南/流程/管理办法"这类尾巴，剩下的才是辨识度最高的部分
            core = re.sub(r"(指南|流程|办理|管理办法|办法|须知|说明|方案|细则|规范)$", "", title)
            alias = _alias_hit(core, query)
            frag = _best_fragment(core, query)
            hit = frag or alias
            if not hit:
                continue
            # 2 字片段不再要求"必须在文件名结尾"（那样「缓考」这种中间词永远进不来），
            #    改由 _GENERIC 黑名单兜底：「时间」「学生」「办理」这些照样进不来。
            # 覆盖率 = 文件名核心词里有多少个字出现在问句中，用来分同长度的两篇：
            #    「辅修怎么报名」-> 「辅修报名」(4/4) 胜过「学生…重修报名」(2/N)。
            cover = len(set(core) & set(qs))
            # 同长度时**别名优先于字面片段**：「补考怎么报名」里，「报名」命中
            #   《…重修报名》是字面巧合，而「补考」→《…缓考》是这张表明确认过的同义。
            #   不加这一档，长标题会靠字符覆盖把答案抢走。
            #
            # 再同长度时**看谁出现在问句更前面**：「复学要什么证明」里，
            #   「复学」在第 0 位、「证明」在第 4 位 —— 中文问句的第一个实词
            #   就是话题。原先只看字符覆盖率，标题长的《…在读及成绩均分证明》赢
            #   把复学问成了出国证明（验证）。位置在覆盖率之前判。
            pos = qs.find(hit)
            key = (len(hit), 1 if alias and not frag else 0,
                   -(pos if pos >= 0 else 999), cover)
            if best is None or key > best[0]:
                best = (key, p, hit)

        if not best:
            return []
        _, path, hit = best

    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        logger.warning("兜底读文档失败 %s：%s", path.name, e)
        return []

    # 语料每篇开头都有一小段维护者元信息（`> 来源：…`、`> 抓取日期：…`）。
    #   整篇丢给模型时它会把这些也念出来 —— 「校历在哪看」的答案是
    #   「…来源：《…校历》来源：阳光学院教务处 · 校历、来源：阳光学院教务处 · 校历」，
    #   同一句抄了三遍。学生要的是正文，元信息由 PROMPT 那边统一标一次出处。
    #
    #   但「一句话」要留下并提到最前面：兜底给的是整篇原文，模型需要一个
    #   能当结论的句子，否则它只能自己从正文里归纳（归纳就会走样）。
    from services.rag_docs import doc_summary

    summary = doc_summary(text)
    text = "\n".join(
        ln for ln in text.splitlines()
        if not ln.lstrip().startswith(">")
    ).strip()
    if summary:
        text = f"一句话：{summary}\n\n{text}"

    title = doc_title(path)
    why = "常问" if hit == "常问" else f"文件名「{hit}」"
    return [{
        "text": text[:MAX_CHARS],
        "source": title,
        # 这一行会出现在前端的「查看依据」里，是**给用户看的**。
        #   原先写的是「全文（向量检索没命中，按常问兜底）」—— 把实现细节
        #   暴露给学生，而且现在这条兜底也会在向量有结果时补位（见 ask_docs），
        #   "没命中"就不成立了。只说人话：整篇原文、按标题/常问找到的。
        "section": f"整篇原文（按{why}找到）",
        "score": 0.0,
    }][:max(1, limit)]
