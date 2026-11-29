# -*- coding: utf-8 -*-
"""「有没有人捡到 X」—— 在失物招领公告板上按物品名找**还没解决**的招领启事。

## 为什么单独一个模块

路由（`routers/planner.py`）只该决定「这句话归谁答」，不该关心 LIKE 怎么写。
把关键词抽取、同义词、已解决排除放在这里，好处是能**不起服务、不过模型**直接测，
改口径也只改一处。

## 三个口径（都在这里，别在路由里再写一份）

1. **只查 `kind="found"`（招领启事）**。别人发「我丢了 X」的寻物启事对找东西的人
   没有帮助 —— 他要知道的是「有没有人捡到」。
2. **只查 `status="open"`**。发布者关掉的那条 = 已经认领走了；列出来只会让人白跑
   一趟。用户明确要求「把已解决的排除掉」，这里就是那条线。
   同理只查 `review_status="approved"`：没过审的启事不在公告板上，查出来等于泄私。
3. **抽不出物品名时返回 None**（「有没有人捡到东西」）。宁可让调用方回原来的
   「怎么发启事」，也不要拿一个空词去 LIKE 全表 —— 那会把整个公告板倒出来。
"""
from __future__ import annotations

import re
from datetime import timedelta

from sqlalchemy import or_

from models.orm import LostItem
from services import refusals as R

# 句子里出现这些写法 = 要**查公告板**，不是问「失物招领页在哪」。
#   「捡到东西要交到哪」不含问句标记，不会进来 —— 那是入口/流程题。
ASK_Q = re.compile(
    r"(?:有没有|有无|有人|谁|哪个)"
    r"[^，。？?！!]{0,14}"
    r"(?:捡到|捡了|拾到|拾获|上交|看到|找到)"
    r"|(?:捡到|拾到|拾获|捡了)[^，。？?！!]{0,8}(?:吗|没|没有|嘛)"
)

# 物品词表：左边是给人看的规范名，右边是学生会在句子里说的写法。
#   单字要慎用：「书」会把「图书馆」也匹配进来（详情里全是这三个字），
#     所以只留了「伞」这种在公告板上几乎不会误伤的。卡也只收「校园卡/饭卡」，
#     不收裸「卡」—— 卡套、卡包、卡贴都会命中。
_ITEM_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("雨伞", ("遮阳伞", "太阳伞", "雨伞", "伞")),
    ("校园卡", ("校园卡", "一卡通", "学生卡", "饭卡")),
    ("身份证", ("身份证",)),
    ("学生证", ("学生证",)),
    ("手机", ("手机", "电话")),
    ("钱包", ("钱包", "皮夹", "卡包")),
    ("钥匙", ("钥匙",)),
    ("耳机", ("耳机", "耳塞", "AirPods")),
    ("充电宝", ("充电宝", "移动电源")),
    ("U盘", ("U盘", "优盘")),
    ("电脑", ("笔记本", "电脑", "平板", "iPad")),
    ("手表", ("手表", "手环")),
    ("眼镜", ("眼镜", "镜框")),
    ("水杯", ("保温杯", "水杯", "水壶", "杯子")),
    ("书包", ("双肩包", "书包", "背包")),
    ("衣物", ("外套", "卫衣", "围巾", "帽子", "衣服")),
    ("书本", ("课本", "教材", "笔记")),
    ("球拍", ("羽毛球拍", "网球拍", "球拍")),
    ("球", ("篮球", "足球", "排球")),
    ("数据线", ("数据线", "充电线")),
    ("饭盒", ("饭盒", "餐具")),
)

# 从动词后面抠物品名时，要去掉的修饰与句尾语气词。
_VERB = re.compile(r"(?:捡到|捡了|拾到|拾获|上交|看到|找到)")
_LEAD = re.compile(
    r"^(?:我的|我|一个|一把|一只|一张|一条|一台|一部|一副|一串|一本|一支|"
    r"个|把|只|张|条|台|部|副|串|本|支)+")
_COLOR = re.compile(
    r"^(?:黑色|白色|红色|蓝色|灰色|绿色|黄色|粉色|紫色|橙色|棕色|米色|"
    r"银色|金色|的)+")
_TAIL = re.compile(r"(?:吗|呢|么|嘛|没|没有|没有啊|啊|呀|了|的)+$")
_PUNCT = re.compile(r"[\s，。！？、,.!?~～：:；;\"'“”‘’]+")
# 「有没有人捡到东西」——没说是**什么**东西。抽不出物品就别搜全表，
#   让调用方回「怎么发启事」（那一句里已经说明了要写清物品）。
_VAGUE = {"东西", "物品", "物件", "玩意儿", "什么", "啥"}


def _dedup(xs) -> list[str]:
    out: list[str] = []
    for x in xs:
        if x and x not in out:
            out.append(x)
    return out


def item_terms(goal: str) -> tuple[str, list[list[str]]]:
    """从一句话里抽出物品。

    Returns:
        `(展示用的物品名, 检索组)`；抽不出时 `("", [])`。

    检索组是**按顺序试**的：一组内是 OR（同义词），组与组之间是「前一组没结果
    才试下一组」。这样「折叠自行车」先按整段查，查不到再退到「自行车」，
    而不是把所有切片一起 OR —— 那会让「行车」这种切片把无关启事也捞进来。

    词表命中时只有一组：输入「伞」、启事写「雨伞」是常态，同义词必须一起搜。
    """
    s = _PUNCT.sub("", goal or "")
    if not s:
        return "", []
    low = s.lower()

    displays: list[str] = []
    terms: list[str] = []
    for _canon, group in _ITEM_GROUPS:
        hits = [w for w in group if w.lower() in low]
        if not hits:
            continue
        displays.append(max(hits, key=len))
        for w in sorted(group, key=len, reverse=True):
            if w not in terms:
                terms.append(w)
    if terms:
        return "、".join(_dedup(displays)), [terms]

    # 词表没命中：从最后一个动词后面把整段抠出来（「有没有人捡到黑色折叠自行车」）。
    cut = 0
    for m in _VERB.finditer(s):
        cut = m.end()
    tail = s[cut:]
    for _ in range(3):
        tail = _TAIL.sub("", tail)
        tail = _LEAD.sub("", tail)
        tail = _COLOR.sub("", tail)
    tail = _PUNCT.sub("", tail)
    if len(tail) < 2 or tail in _VAGUE:
        return "", []
    # 中文名词是「定语在前、中心词在后」：整段查不到时，退到末尾 3/2 个字
    #   （「折叠自行车」→「自行车」；「机械键盘」→「键盘」）。
    #   不取末尾 4 个字：「折叠自行车」会多出「叠自行车」这种没意义的切片。
    cand = [c for c in _dedup(
        [tail] + [tail[-n:] for n in (3, 2) if len(tail) >= n]) if len(c) >= 2]
    return "", [[c] for c in cand]


def _fmt_date(row: LostItem) -> str:
    """`created_at` 存的是 UTC（`datetime.utcnow`），展示按北京时间。"""
    if not row.created_at:
        return ""
    return (row.created_at + timedelta(hours=8)).strftime("%m-%d")


def search(db, goal: str, limit: int = 3) -> dict | None:
    """在公告板上找「还没解决」的招领启事。

    Returns:
        None —— 抽不出物品名（调用方走原入口文案）；
        否则 `{display, terms, total, rows, closed}`。
    """
    display, groups = item_terms(goal)
    # SQL LIKE 的通配符不能从用户输入里透进去（一个 `%` 就能把全表倒出来）。
    groups = [[t.replace("%", "").replace("_", "") for t in g] for g in groups]
    groups = [[t for t in g if t] for g in groups]
    groups = [g for g in groups if g]
    if not groups:
        return None

    base = db.query(LostItem).filter(
        LostItem.review_status == "approved",
        LostItem.kind == "found",
    )

    def cond_of(group):
        return or_(*[col.like(f"%{t}%") for t in group
                     for col in (LostItem.title, LostItem.detail)])

    # 按「具体 → 宽泛」试，第一组有未解决的就用它（这样「折叠自行车」不会
    #   被「行车」这种切片带偏）。都没有时，仍用最具体那组去数已解决的。
    chosen, total = None, 0
    for group in groups:
        n = base.filter(LostItem.status == "open", cond_of(group)).count()
        if n:
            chosen, total = group, n
            break
    group = chosen or groups[0]
    cond = cond_of(group)
    rows = ([] if not total else
            base.filter(LostItem.status == "open", cond)
            .order_by(LostItem.created_at.desc(), LostItem.id.desc())
            .limit(max(1, int(limit))).all())
    # 已解决的**只数不列**：用户要的是「现在能不能找到」，不是历史记录。
    closed = base.filter(LostItem.status == "closed", cond).count()
    if not total and not closed:
        for g in groups[1:]:
            closed = base.filter(LostItem.status == "closed", cond_of(g)).count()
            if closed:
                break

    items = [{"title": (r.title or "").strip(),
              "place": (r.place or "").strip(),
              "date": _fmt_date(r)} for r in rows]
    # 词表命中时用原文里的写法；退到短词时用真正查到的那个。
    shown = display or group[0]
    return {"display": shown, "terms": group, "total": total,
            "rows": items, "closed": closed}


def answer(db, goal: str, limit: int = 3) -> str | None:
    """给规划对话用的一句话答案。查不到物品名时返回 None。"""
    res = search(db, goal, limit=limit)
    if res is None:
        return None
    if not res["rows"]:
        return R.lost_none(res["display"], closed=res["closed"])
    return R.lost_matches(res["display"], res["rows"], res["total"],
                          closed=res["closed"])
