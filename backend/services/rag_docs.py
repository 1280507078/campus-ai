"""校园文档 RAG：把 `backend/data/campus_docs/*.md` 切块、向量化、写进 Qdrant。

与情绪记忆的区别（这是两套东西，别混）：

| | 情绪记忆（services/qdrant.py 的 emotion_memory） | 校园文档（campus_docs） |
|------------|-----------------------------------------------|------------------------|
| 内容 | 用户自己说过的话 | 学校公开的办事流程、校历 |
| 隔离 | 按 payload.user_id 强制过滤 | 全库共享，不过滤 |
| 谁写入 | 对话过程中自动写 | 由本模块一次性导入 |
| 清个人数据 | 整集合删除 | **不动**（见 clear_all_memory 的注释） |

语料来源：阳光学院教务处官网（jwc.ygu.edu.cn）公开的「学生办事指南」与「校历」，
抓取脚本见项目外 `gtest/scrape_jwc_docs.py`。每篇 Markdown 开头都带原文链接与抓取日期，
检索结果会把 `source` 一起返回，答案里能标出处 —— 这是「不编」的前提。

用法：
    # 导入（可重复执行，同内容覆盖，不会重复堆叠）
    cd backend && python -m services.rag_docs
    # 只看要切多少块、不写库
    cd backend && python -m services.rag_docs --dry-run
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import logging
import re
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

# backend/data/campus_docs（本文件在 backend/services/ 下）
DOCS_DIR = Path(__file__).resolve().parent.parent / "data" / "campus_docs"

CHUNK_SIZE = 400      # 单块目标字数。400 字 ≈ 一段流程说明，够回答一个具体问题
CHUNK_OVERLAP = 60    # 相邻块重叠。跨块的句子不会被切断后两边都读不懂
MIN_CHUNK = 40        # 太短的块（「流程图」这种独立成行的词）没有检索价值，丢掉

# 切块算法/入库字段的版本号。**改这里等于改语料指纹**：
#   块文本本身带上下文头、或入库字段变了，必须让线上重新导一遍。
#   不加版本号的话，指纹只按 *.md 内容算 —— 代码改了，库还是旧的，
#   表现是「改了检索却一点效果都没有」，而日志干干净净。
CHUNK_VERSION = "7"   # 7：全文第一小节若不足 MIN_CHUNK，并到下一块（否则留成碎块）


# 语料指纹存这里（运行时产物，不进包 —— 见 .dockerignore 与 tools/gen_structure.py）
FINGERPRINT_FILE = DOCS_DIR.parent / ".docs_fingerprint"


def fingerprint(docs_dir: Path | str | None = None) -> str:
    """语料指纹：文件名 + 大小 + 修改时间 的哈希。

    为什么需要它：
      启动自检若只判「集合是不是空的」，语料**改了**但集合非空时，
      的文档永远进不去库 —— 表现为「学生问图书馆几点开门，系统答
      '手册里没写'」，而手册里明明写了。这种错不报异常、日志也干净。
      所以判据升级成「集合为空 或 指纹变了」。
    """
    d = Path(docs_dir or DOCS_DIR)
    if not d.is_dir():
        return ""
    h = hashlib.sha1()
    # 版本号进指纹：切块口径变了要重导，否则线上库还是旧块（见 CHUNK_VERSION）。
    h.update(("chunk-v" + CHUNK_VERSION).encode())
    for p in sorted(d.glob("*.md")):
        if p.name.startswith("_"):
            continue
        try:
            # 只算内容，**不算 mtime**：mtime 会随拷贝、解压、git checkout 变化，
            #   同一份语料在开发机和服务器上会算出不同指纹 → 每次部署都白导一遍
            #   （91 块要调 8 次 embedding，白花钱白等待）。判据要的是「内容变没变」。
            h.update(p.name.encode())
            h.update(b"\0")
            h.update(p.read_bytes())
        except OSError:
            continue
    return h.hexdigest()[:16]


def read_fingerprint() -> str:
    try:
        return FINGERPRINT_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def write_fingerprint(fp: str) -> None:
    try:
        FINGERPRINT_FILE.write_text(fp, encoding="utf-8")
    except OSError as e:
        logger.warning("写语料指纹失败（不影响检索）：%s", e)


def load_docs(docs_dir: Path | str | None = None) -> list:
    """读目录下所有 .md，返回 `[{"name","text"}]`。

    跳过以 `_` 开头的文件：那是给人看的说明（如 `_语料说明.md`），
      不该被当成知识回答用户。
    """
    d = Path(docs_dir or DOCS_DIR)
    if not d.is_dir():
        logger.warning("校园文档目录不存在：%s", d)
        return []
    out = []
    for p in sorted(d.glob("*.md")):
        if p.name.startswith("_"):
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except Exception as e:
            logger.warning("读取 %s 失败：%s: %s", p.name, type(e).__name__, e)
            continue
        if text.strip():
            out.append({"name": p.stem, "text": text})
    return out


def _split_sections(md: str) -> list:
    """按二级标题切段，返回 `[(section_title, section_text)]`。

    文档的 `# 标题` 与开头那段 `> 来源 / 原文 / 抓取日期` 属于元信息，
    拼进每个块的正文里只会浪费检索额度 —— 来源单独作为 payload 存。
    """
    lines = md.splitlines()
    sections, cur_title, buf = [], "", []
    for ln in lines:
        if ln.startswith("> "):          # 元信息块，跳过
            continue
        if re.match(r"^#{1,3}\s+", ln):
            title = re.sub(r"^#{1,3}\s+", "", ln).strip()
            if re.match(r"^#\s", ln) and not cur_title:
                cur_title = title       # 一级标题当默认段名
                continue
            if buf:
                sections.append((cur_title, "\n".join(buf)))
            cur_title, buf = title, []
            continue
        buf.append(ln)
    if buf:
        sections.append((cur_title, "\n".join(buf)))
    return [(t, s) for t, s in sections if s.strip()]


def chunk_text(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list:
    """把一段文本切成 ~size 字的块，块间重叠 overlap。

    切分优先落在「句子边界」（。！？；换行），实在找不到才硬切 ——
    硬切出来的半句话，检索命中后模型也读不懂，等于白召回。
    """
    text = re.sub(r"\n{3,}", "\n\n", (text or "").strip())
    if not text:
        return []
    if len(text) <= size:
        return [text]

    out, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        at_row = False
        if end < len(text):
            window = text[start:end]
            cut = max(window.rfind("。"), window.rfind("！"), window.rfind("？"),
                      window.rfind("；"), window.rfind("\n"))
            # 优先在**空行**处切：表格与列表靠空行分块，按单换行切会把一张表
            #   拦腰截断（「5 楼有什么书」拿到的第一段从 2F 中间开始）。
            #   只要空行落在后半段就用它，优先这一块短一点，也别切开一张表。
            para = window.rfind("\n\n")
            if para >= size * 0.55:
                cut = para
            # 再优先在**表格行尾**切（`|` + 换行）。一整张 20 行的周次表
            #   没有空行，只能硬切；按行尾切，下一块至少从完整的一行开始 ——
            #   否则会出现「| （日） | | 第 8 周 |…」这种半行开头，
            #   模型读不出哪一列是哪一列。
            row = window.rfind("|\n")
            if row >= size * 0.45:
                cut = row + 1
                # 表格块**不吃重叠**：往后回退 60 字就又退回半行了，
                #   前面的行尾对齐等于白做。表头由 build_chunks 补。
                at_row = True
            if cut >= size * 0.55:          # 离末尾太近就不值当切（会切出极短块）
                end = start + cut + 1
        piece = text[start:end].strip()
        if len(piece) >= MIN_CHUNK:
            out.append(piece)
        if end >= len(text):
            break
        start = end if at_row else max(end - overlap, start + 1)
    return out


def _table_head(body: str) -> str:
    """段落开头若是 markdown 表格，返回它的两行表头（列名 + 分隔行）。

    一张表被切成两块之后，第二块只剩数据行「| 第 8 周 | | …」——
      没有列名，模型只能猜哪一列是"周次"。把表头补回去，每块都能自己读懂。
    """
    lines = (body or "").splitlines()
    for i, ln in enumerate(lines):
        if ln.strip().startswith("|"):
            if i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|$", lines[i + 1].strip()):
                return lines[i].rstrip() + "\n" + lines[i + 1].rstrip()
            return ""
    return ""


def doc_summary(md: str) -> str:
    """读头部那行 `> 一句话：…`。没有就返回空串。

    作用是给每块补一句「这篇讲什么」—— 见 `build_chunks` 的 `embed_text`。
    """
    for ln in (md or "").splitlines()[:12]:
        if ln.startswith(">") and "一句话：" in ln:
            return ln.split("一句话：", 1)[1].strip()
    return ""


def doc_questions(md: str) -> list:
    """读头部那行 `> 常问：问法一 / 问法二 / …`，返回问法列表。

    ## 为什么要有这一行

    「一句话」解决的是「这篇讲什么」，但学生开口是**问句**：
    「缓考要交什么材料」「图书馆几点关门」「饭卡怎么充钱」。
    这类短问句和公文正文的词面几乎不重合 —— 问「几点关门」，
    正文写的是「周一至周日 8:00-22:00」，一个「关门」都没有。

    把这几个真实问法拼进 `embed_text`，等于给每篇语料预置了
    「学生是这样问的」这份对照，短查询的召回明显不一样。

    只在向量里用，不进 payload：把它当正文展示给用户，会看到一串
      没头没尾的问句，反而像没答完。
    """
    for ln in (md or "").splitlines()[:12]:
        if not ln.startswith(">"):
            continue
        for key in ("常问：", "常问:"):
            if key in ln:
                raw = ln.split(key, 1)[1]
                return [q.strip() for q in re.split(r"\s*[/／]\s*", raw) if q.strip()]
    return []


def build_chunks(docs_dir: Path | str | None = None) -> list:
    """把整个语料目录切成 `[{"text","source","section","embed_text"}]`。

    `text` 是**给模型和用户看的正文**（不含元信息）；`embed_text` 是**拿去算向量**
    的那一份，前面加了「《文档名》·小节。一句话结论」的上下文头。

    为什么要分开：像「一楼总服务台 周一至周日 8:00-22:00」这样的块，正文里
      **没有「图书馆」也没有「开门」**，只把它丢进向量空间，问「图书馆几点开门」
      未必拉得到它。补上标题与一句话之后，短查询的命中率明显不一样。
      但这段头不该出现在「查看依据」里 —— 那边已经有出处了，重复一遍只是噪音。
    """
    chunks = []
    for doc in load_docs(docs_dir):
        summary = doc_summary(doc["text"])
        questions = doc_questions(doc["text"])
        # 极短的小节（「说明：法定节假日全馆闭馆。」）**并进上一块**，不单独成块：
        #   它单独入库只是一个 10 字的碎块，检索命中它反而答不出完整信息；
        #   直接丢掉又会丢掉一条事实（节假日闭馆）。拼接是唯一不丢也不脏的做法。
        parts: list[tuple[str, str]] = []
        for title, body in _split_sections(doc["text"]):
            head_row = _table_head(body)
            for i, piece in enumerate(chunk_text(body)):
                # 续块若是表格数据行，把列名补回去（见 `_table_head`）
                if i and head_row and piece.lstrip().startswith("|"):
                    piece = head_row + "\n" + piece
                if len(piece) < MIN_CHUNK and parts:
                    prev_title, prev_text = parts[-1]
                    parts[-1] = (prev_title, prev_text + "\n" + piece)
                else:
                    parts.append((title or doc["name"], piece))
        # 短块并到下一块：上面的合并只能往后并，**全文第一小节就短**时没有
        #   「上一块」，于是「一站式服务平台 → 旁听服务、免听服务。」这种 30 字的
        #   小节会单独入库 —— 它是一条真事实，丢了可惜，可单独成块又答不出完整信息。
        #   （扫校历、办事流程里这种"一节只有一行"的写法很多。）
        if len(parts) > 1 and len(parts[0][1]) < MIN_CHUNK:
            _t0, _p0 = parts.pop(0)
            parts[0] = (parts[0][0], _p0 + "\n" + parts[0][1])
        for title, piece in parts:
            head = f"《{doc['name']}》·{title}。"
            if summary:
                head += summary
            # 学生问法进向量、不进正文：短查询（「几点关门」）靠它命中，
            #   展示时它是噪音（一串问句看着像没答完）。
            if questions:
                head += "常问：" + " / ".join(questions) + "。"
            chunks.append({
                "text": piece,
                "source": doc["name"],
                "section": title,
                "embed_text": (head + "\n" + piece)[:1200],
            })
    return chunks


async def ingest(rebuild: bool = False, docs_dir: Path | str | None = None) -> dict:
    """导入语料。返回 `{ok, files, chunks, written, ...}`，不抛异常。

    `rebuild=True` 会先删掉整个 campus_docs 集合再重建 —— 只在「语料大改、
    想彻底清掉旧块」时用。日常增删单篇文档**不需要**它：
    点的 id 是内容哈希，同内容覆盖、删掉的文件才需要 rebuild 清理。
    """
    from services import qdrant as q

    chunks = build_chunks(docs_dir)
    files = len(load_docs(docs_dir))
    if not chunks:
        return {"ok": False, "files": files, "chunks": 0,
                "error": "语料为空（检查 backend/data/campus_docs/）"}
    if not q.is_configured():
        return {"ok": False, "files": files, "chunks": len(chunks),
                "error": "未配置 QDRANT_URL / QDRANT_API_KEY，文档库不可用"}

    if rebuild:
        q.clear_docs()

    written = await q.add_docs(chunks)
    stats = q.docs_stats()
    # 语料变了，字面索引（BM25）必须跟着重建，否则「向量答得出、字面答旧料」。
    #   放在写库成功之后：写失败时索引仍对应旧库，两边至少是一致的。
    if written > 0:
        try:
            from services import bm25_docs
            bm25_docs.reset()
        except Exception as e:                  # noqa: BLE001 —— 重建失败不影响导入
            logger.warning("字面索引重置失败（下次查询会自建）：%s", e)
        # 检索结果缓存也必须一起丢：它缓存的是「问了这句 → 命中这几块」，
        #   语料换了以后同一句话的答案就变了（见 qdrant.search_docs）。
        try:
            from services import qdrant as _q
            _q.reset_docs_cache()
        except Exception as e:                  # noqa: BLE001
            logger.warning("检索缓存重置失败（下次查询会自建）：%s", e)
    return {
        "ok": written > 0,
        "files": files,
        "chunks": len(chunks),
        "written": written,
        "points": stats.get("points"),
    }


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="导入校园文档语料到 Qdrant")
    ap.add_argument("--rebuild", action="store_true", help="先清空 campus_docs 再导入")
    ap.add_argument("--dry-run", action="store_true", help="只切块并打印统计，不写库")
    args = ap.parse_args(argv)

    if args.dry_run:
        files = load_docs()
        chunks = build_chunks()
        print(f"文件 {len(files)} 篇，切出 {len(chunks)} 块")
        for c in chunks[:3]:
            print("-" * 60)
            print(f"[{c['source']} / {c['section']}] {len(c['text'])} 字")
            print(c["text"][:120].replace("\n", " "))
        return 0

    res = asyncio.run(ingest(rebuild=args.rebuild))
    print(res)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
