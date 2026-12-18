# -*- coding: utf-8 -*-
"""
生成检索评测集 backend/eval/docs_cases.json。  

## 可答用例分类说明  

① **常问问法**：基于 48 篇语料的篇头内容，这些内容反映学生实际提问方式，且语料作者认为可被回答。此类用例贴近真实分布，但存在字面重合度高的问题，无法测试「改写提问」的检索能力。  

② **改写问法**：将同一事件用学生原创方式表述（例如「图书馆几点开门」→「图书馆开放时间」），不直接引用篇头内容。此类用例更接近线上实际场景。  

两类用例通过 `source` 字段进行区分。若合并统计总分，会导致直接引用篇头的高分被错误归因于改写问法。  

## 负样本定义  

检索系统需处理「文档中不存在答案」的情况。负样本必须确保语料库中无对应内容：  
「在读证明如何开具」「快递驿站位置」「宿舍水电费缴纳方式」「校医院开放时间」「图书馆是否允许携带饮品」  
上述五条在语料中均有答案（分别位于出国留学证明、快递收寄、校园服务电话、读者须知部分）。将其作为可答用例会导致拒答评测失效。因此，仅选取语料中完全不存在的话题作为负样本。  

工具使用方法：执行 python tools/build_docs_eval.py。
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
