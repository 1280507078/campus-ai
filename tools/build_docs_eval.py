# -*- coding: utf-8 -*-
"""生成检索评测集 `backend/eval/docs_cases.json`。

## 为什么要有两类可答用例

① **常问问法**：47 篇语料的篇头本来就写着「常问」—— 那是学生真实的问法，
   也是语料作者认为「这篇应该能回答」的问题。它贴近真实分布，但有一个偏差：
   这些问法就写在索引里，字面重合度天然很高，测不出「换个说法还能不能找到」。

② **改写问法**：同一件事换学生自己的话（「图书馆几点开门」→「图书馆几点开门」、
   「快递驿站在哪」），不抄篇头。它才是线上真正会遇到的那一半。

两类分开统计（`source` 字段）：只报一个总分，会把「抄题」的高分算到改写头上。

## 负样本

「文档里没有这件事」同样是检索质量的一部分。负样本必须是**语料里确实没有**的：
早先把「在读证明怎么开」「快递驿站在哪」「宿舍水电费怎么交」「校医院几点开门」
「图书馆能带奶茶吗」当成负样本，其实这五条语料里都有答案（分别落在出国留学证明、
快递收寄、校园服务电话、读者须知里）。拿它们测拒答，等于把「答得出」判成「答错了」。
现在这五条改为可答用例，负样本只留**翻遍语料也没有**的话题。

用法：
    python tools/build_docs_eval.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "backend"))

from services import rag_docs                      # noqa: E402

OUT = ROOT / "backend" / "eval" / "docs_cases.json"

# 语料里确实没有的主题。每条都 `grep -rl <关键词> data/campus_docs/` 核过：
#   真正有答案的（在读证明、快递驿站、校医院、宿舍水电、图书馆带零食）
#   都在 PARAPHRASE 里，不算负样本。
NEGATIVE = [
    "校园卡丢了怎么补办",
    "学校有健身房吗",
    "宿舍能养宠物吗",
    # 「学校有没有游泳池」不在这里：起校园地图有「游泳馆」点位，
    #   由 quick 的 venue 直接答（有、在地图「其他」类、开放时间手册没写）。
    #   留在负样本里会逼着它在"能答"和"必须拒答"之间二选一。
    "怎么报考驾照",
    "打印店在哪里",
    "校车时刻表在哪看",
    "宿舍空调怎么开",
    "学校附近有什么好吃的",
    "怎么申请出国交换",
    "操场晚上几点关灯",
    "宿舍熄灯后还能上网吗",
    "怎么加入学生会",
    "社团招新在什么时候",
    "学校有洗衣房吗",
    "哪里可以修自行车",
    "怎么申请走读",
    "补考没过怎么办",
    "毕业典礼什么时候",
    "学校邮箱怎么申请",
]

# (学生自己的说法, gold 篇名关键词)。关键词必须能唯一定位一篇，
# 定位不到会在生成时直接报错 —— 不静默跳过，否则评测集会悄悄缺条。
PARAPHRASE = [
    ("图书馆几点开门", "图书馆开放时间"),
    ("借的书快到期了能续借吗", "图书馆借阅流程"),
    ("缓考怎么申请", "学生缓考办理流程"),
    ("想换专业要什么条件", "转专业申请流程"),
    ("宿舍漏水了找谁修", "校园报修系统使用指南"),
    ("医保报销怎么弄", "大学生医保参保与待遇"),
    ("奖学金什么时候评", "奖助学金与评优"),
    ("快递地址怎么填", "快递收寄指南"),
    ("普通教室怎么借", "教室借用"),
    ("补办学生证多少钱", "学生证补办流程"),
    ("休学要哪些材料", "休学手续办理流程"),
    ("复学手续怎么办", "复学手续办理流程"),
    ("四六级什么时候报名", "全国大学英语四六级考试报名"),
    ("图书馆一次能借几本", "图书馆借阅流程"),
    ("校历在哪查", "2026-2027学年校历"),
    ("寒假放到几号", "2026-2027学年校历"),
    ("上午几点上课", "上课作息时间"),
    ("在读证明怎么开", "出国留学用在读及成绩均分证明办理流程"),
    ("宿舍水电费去哪交", "校园服务电话与校医院"),
    ("快递驿站在哪", "快递收寄指南"),
    ("校医院几点开门", "校园服务电话与校医院"),
    ("图书馆能带奶茶吗", "图书馆读者须知"),
    ("一卡通怎么充值", "校园一卡通线上充值指南"),
    ("心理咨询怎么预约", "心理咨询预约"),
    ("宿舍报修打哪个电话", "校园服务电话与校医院"),
    ("借教室要提前多久", "教室借用"),
    ("转专业什么时候申请", "转专业申请流程"),
]


def _resolve(key: str, names: list[str]) -> str:
    hits = [n for n in names if key in n]
    if len(hits) != 1:
        raise SystemExit(f"gold 关键词「{key}」定位到 {len(hits)} 篇：{hits}")
    return hits[0]


def main() -> int:
    docs = rag_docs.load_docs()
    names = [d["name"] for d in docs]
    cases = []
    for i, doc in enumerate(docs):
        split = "dev" if i % 5 == 0 else "test"
        for q in rag_docs.doc_questions(doc["text"]):
            q = (q or "").strip()
            if len(q) < 4:
                continue
            cases.append({"q": q, "gold": doc["name"], "split": split,
                          "kind": "answer", "source": "question"})

    for i, (q, key) in enumerate(PARAPHRASE):
        cases.append({
            "q": q, "gold": _resolve(key, names),
            "split": "dev" if i % 3 == 0 else "test",
            "kind": "answer", "source": "paraphrase",
        })

    kept_neg = []
    for q in NEGATIVE:
        kept_neg.append({"q": q, "gold": None, "split": "test",
                         "kind": "refuse", "source": "negative"})

    payload = {
        "version": 2,
        "built_from_docs": len(docs),
        "n_answer": len(cases),
        "n_refuse": len(kept_neg),
        "note": "gold = 语料篇名（不含 .md）；refuse = 语料里没有、应拒答",
        "cases": cases + kept_neg,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    n_para = sum(1 for c in cases if c["source"] == "paraphrase")
    print(f"写入 {OUT}")
    print(f"  可答 {len(cases)} 条（常问 {len(cases) - n_para} / 改写 {n_para}）"
          f" + 负样本 {len(kept_neg)} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
