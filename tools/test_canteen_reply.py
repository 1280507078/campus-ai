#!/usr/bin/env python3
"""
食堂问答契约测试（回答层，非语料层）。

执行方式：python tools/test_canteen_reply.py

## 文件用途

针对学生询问食堂的四种问法，确保四种回答均为**模板**（不调用模型）。模板在修改过程中可能退化，因此需逐条验证：

1. **点名一家** → 仅返回该家食堂信息，按楼层展示；档口数量必须与 JSON 一致，不得缺失；
2. **点名 + 品类** → 仅返回指定食堂中匹配的品类，不得混入其他食堂信息；
3. **只点品类** → 返回「食堂名称、楼层、品类名称」，至少包含两家食堂；
4. **点名但这家没有** → 指向实际存在的食堂（比简单回答"没有"更有用）；
5. **营业时间 / 价位 / 人流** → 如实表示未采集数据，且**不展示档口清单**
   （回答"几点开门"却返回档口名称属于答非所问）；
6. **同一回答中不得同时出现价格与时间信息** —— 因数据库中未采集这两项数据，同时出现即表示编造；
7. **分类正确**：「食堂在哪」归类为位置、「食堂怎么走」归类为路线、
   「有没有麻辣烫」归类为食堂 —— 分类错误会导致回答变成"楼名表中无麻辣烫"。

全程使用 %TEMP% 下的临时数据库，不操作 backend/campus_ai.db。
向量库必须断开：.env 中的 QDRANT_URL 指向真实云实例。
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"

# 档口数从 JSON 现算，不写死 —— 采集回来补几家，测试不该跟着红一次。
#   钉的是"回答里有这个数、没漏档口"，不是"永远是 36 家"。
_DATA = json.loads((BACKEND / "data" / "canteens.json").read_text(encoding="utf-8"))
_STALLS = {c["key"]: len(c.get("stalls") or []) for c in _DATA["canteens"]}


def n_stalls(key: str) -> int:
    return _STALLS[key]

_TMP_DB = Path(tempfile.gettempdir()) / f"campus_canteen_test_{os.getpid()}.db"
if _TMP_DB.exists():
    _TMP_DB.unlink()
os.environ["DATABASE_URL"] = "sqlite:///" + _TMP_DB.as_posix()
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""

sys.path.insert(0, str(BACKEND))

passed = 0
failed: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    global passed
    if cond:
        passed += 1
        print(f"  [PASS] {name}" + (f"  {extra}" if extra else ""))
    else:
        failed.append(name)
        print(f"  [FAIL] {name}" + (f"  {extra}" if extra else ""))


def main() -> int:
    from database import get_db, init_db
    from routers.planner import _canteen_reply, _nearest_args
    from services.study_agent import quick_kind, quick_answer

    init_db()
    db = next(get_db())

    def reply(q: str) -> str:
        return _canteen_reply(db, q)

    # ------------------------------------------------------------------
    print("\n① 点名一家：只报这一家，按楼层，档口数不能少")
    # ------------------------------------------------------------------
    a = reply("东区餐厅有什么档口")
    check(f"报了东区 {n_stalls('dongqu')} 个档口", f"{n_stalls('dongqu')} 个档口" in a,
          a.splitlines()[0][:40])
    check("按楼层分组（2 楼与 6 楼都在）", "2 楼：" in a and "6 楼：" in a)
    check("没有把别家混进来", "五期餐厅" not in a and "创四小镇" not in a)
    check("档口带门头品类", "塔斯汀中国汉堡（中国汉堡）" in a)
    check("指向食堂页（有实拍）", "食堂」页" in a)

    b = reply("创四小镇有什么吃")
    check(f"创四小镇 {n_stalls('chuangsi')} 个档口", f"{n_stalls('chuangsi')} 个档口" in b,
          b.splitlines()[0][:30])
    check("单层食堂不写「1 楼」", "1 楼" not in b)
    check("单层也带上档口名", "1點點" in b)

    # ------------------------------------------------------------------
    print("\n② 点名 + 品类：只在这一家里找")
    # ------------------------------------------------------------------
    c = reply("东区有没有汉堡")
    check("东区汉堡只报东区", "东区餐厅" in c and "五期餐厅" not in c)
    check("命中两个汉堡档口", "塔斯汀中国汉堡" in c and "风云汉堡" in c)
    check("回话用学生的说法（汉堡）", "做「汉堡」" in c, c.splitlines()[0][:30])

    d = reply("东区有没有麻辣烫")
    check("东区确实有麻辣烫（6 楼）", "6 楼" in d and "麻辣烫" in d)

    # ------------------------------------------------------------------
    print("\n③ 只点品类：报「哪家、几楼」")
    # ------------------------------------------------------------------
    e = reply("有没有麻辣烫")
    check("跨食堂给出三家", e.count("·") >= 3, str(e.count("·")))
    check("五期餐厅在里面", "五期餐厅" in e)
    check("东区 6 楼在里面", "东区餐厅 6 楼" in e)
    check("说了是按门头品类查的", "门头品类" in e)

    f = reply("想喝奶茶去哪")
    check("奶茶按学生的词回话", "做「奶茶」" in f, f.splitlines()[0][:24])
    check("奶茶至少给出三家", f.count("·") >= 3)

    # ------------------------------------------------------------------
    print("\n④ 这家没有，别家有的要指过去")
    # ------------------------------------------------------------------
    g = reply("西区有没有麻辣烫")
    check("先说西区没有", "西区餐厅的档口里没有「麻辣烫」" in g, g.splitlines()[0][:36])
    check("再指到有的那家", "五期餐厅" in g or "创四小镇" in g)

    # 词表里没有的品类（米其林 / 寿司）：要么明说查不到，要么退回"有几家食堂"，
    # 两条都不算错 —— 唯一不能做的是编一个档口出来。
    h = reply("有没有米其林")
    check("词表外的品类不编档口（明说没查到，或退回食堂清单）",
          "没查到" in h or "个吃饭的地方" in h, h.splitlines()[0][:36])
    check("不会凭空说出「有米其林」", "米其林" not in h)
    check("仍给出路（食堂页 / 按楼层看）", "食堂」页" in h or "东区餐厅有什么" in h)

    # ------------------------------------------------------------------
    print("\n⑤ 营业时间 / 价位 / 人流：如实说没采集，不铺清单")
    # ------------------------------------------------------------------
    for q, word in [("食堂几点开门", "营业时间"), ("吃饭多少钱", "价位"),
                    ("食堂人多吗", "实时人流"), ("食堂的麻辣烫热量高吗", "热量与营养"),
                    ("东区餐厅卫生吗", "卫生情况")]:
        ans = reply(q)
        check(f"「{q}」说明{word}没采集", f"{word}我这边没有采集" in ans, ans[:30])
        check(f"「{q}」不铺档口清单", "个档口：" not in ans)
        check(f"「{q}」仍给一条能走的路", "食堂」页" in ans)

    # ------------------------------------------------------------------
    print("\n⑥ 同一句话里不许出现价格与钟点（库里没采集）")
    # ------------------------------------------------------------------
    all_ans = [reply(q) for q in (
        "东区餐厅有什么档口", "有没有麻辣烫", "食堂有什么好吃的",
        "食堂几点开门", "吃饭多少钱", "食堂人多吗", "创四小镇有什么吃",
    )]
    joined = "\n".join(all_ans)
    check("没有「N 元」这种价格", not re.search(r"\d+\s*元", joined), str(re.search(r"\d+\s*元", joined)))
    check("没有「10:30」这种营业时间", not re.search(r"\d{1,2}:\d{2}", joined))
    check("没有「人均」", "人均" not in joined)

    # ------------------------------------------------------------------
    print("\n⑦ 未点名：报清单 + 每家代表品类")
    # ------------------------------------------------------------------
    k = reply("学校有几个食堂")
    check("5 家都在", all(n in k for n in ("东区餐厅", "西区餐厅", "五期餐厅", "六期餐厅", "创四小镇")))
    check("带楼层数", "7 层" in k)
    check("带档口数", f"{n_stalls('dongqu')} 个档口" in k)
    check("带代表品类", "中国汉堡" in k)
    check("教了怎么继续问", "东区餐厅有什么" in k and "有没有麻辣烫" in k)

    m = reply("我想吃饭")
    check("泛问「吃饭」走清单而不是逐档口", "个吃饭的地方" in m)

    # ------------------------------------------------------------------
    print("\n⑧ 分类顺序：食堂题与其他题不能互相抢")
    # ------------------------------------------------------------------
    check("「食堂在哪」仍是位置题", quick_kind("食堂在哪") == "place", str(quick_kind("食堂在哪")))
    check("「食堂怎么走」仍是路线题", quick_kind("食堂怎么走") == "route")
    check("「哪个食堂离图书馆最近」是比较题", quick_kind("哪个食堂离图书馆最近") == "nearest")
    check("「有没有麻辣烫」是食堂题", quick_kind("有没有麻辣烫") == "canteen")
    check("「食堂几点开门」是食堂题", quick_kind("食堂几点开门") == "canteen")
    check("「一顿饭多少钱」是食堂题", quick_kind("一顿饭多少钱") == "canteen")
    check("「明天要做什么」不受影响（仍交给模型）",
          quick_kind("明天要做什么") is None, str(quick_kind("明天要做什么")))
    # 医学 / 营养题不能被当成"今天吃哪家"：回一句麻辣烫就是误导
    for q in ("胃疼吃什么药", "感冒了喝什么", "吃什么能减肥", "晚上吃什么不容易胖"):
        check(f"「{q}」不是食堂题", quick_kind(q) != "canteen", str(quick_kind(q)))
    check("点名食堂时仍按食堂题（食堂有什么清淡的）",
          quick_kind("食堂有什么清淡的") == "canteen", str(quick_kind("食堂有什么清淡的")))
    check("点名食堂时营养题也仍按食堂题（按没采集答）",
          quick_kind("食堂的麻辣烫热量高吗") == "canteen",
          str(quick_kind("食堂的麻辣烫热量高吗")))

    # ------------------------------------------------------------------
    print("\n⑨ 「哪个食堂最近」要真算距离，不是报档口清单")
    # ------------------------------------------------------------------
    from services import campus_route as _cr

    if _cr.available():
        ref, cat = _nearest_args("哪个食堂离图书馆最近")
        items = _cr.nearest(ref, cat)
        ans = quick_answer("nearest", {"ref": ref, "cat": cat, "items": items})
        check("参照点认成图书馆", ref == "图书馆", ref)
        check("类目词是食堂", cat == "食堂", cat)
        check("算出至少两家食堂的距离", len(items) >= 2, str(len(items)))
        # 米数不写死：路网数据改了不该让这条红，要钉的是"有名字、有米数"
        check("回答带最近那家的名字", bool(items) and str(items[0]["name"]) in ans, ans[:32])
        check("回答带米数", "米" in ans)
        check("回答不是档口清单", "个档口" not in ans and "食堂」页" not in ans)

        # 没参照点就不许猜：拿学校中心当起点能算出"真数字"，但不是用户要的距离
        ref2, cat2 = _nearest_args("哪个食堂离我最近")
        ans2 = quick_answer("nearest", {"ref": ref2, "cat": cat2, "items": []})
        check("「离我最近」不当地名（后端没有实时定位）", ref2 == "" and cat2 == "食堂", ref2)
        check("反问从哪儿算，且不出现「离我最」", "从哪儿算" in ans2 and "离我最" not in ans2, ans2[:40])
    else:
        print("  [SKIP] 路网数据不可用（campus_graph.json 缺失），跳过距离段")

    # ------------------------------------------------------------------
    print("\n⑩ 「随便挑一家」：真的挑一家，而且挑的是能吃的")
    # ------------------------------------------------------------------
    check("「随便给我选一家店」是食堂题", quick_kind("随便给我选一家店") == "canteen")
    check("内置的「换一家」也认", quick_kind("换一家") == "canteen")
    check("「随便排个计划」不受影响", quick_kind("随便排个计划") is None,
          str(quick_kind("随便排个计划")))

    pick = reply("随便给我选一家店")
    check("挑出来的是真实食堂", any(n in pick for n in ("东区餐厅", "西区餐厅", "五期餐厅", "六期餐厅", "创四小镇")), pick[:30])
    check("说明了是随机挑的", "随机" in pick)
    check("教了怎么换（换一家）", "换一家" in pick)
    check("没把「超市」当餐馆", "超市" not in pick and "便利店" not in pick)

    outs = {reply("随便给我选一家店").splitlines()[0] for _ in range(12)}
    check("多问几次结果会变（不是写死的）", len(outs) >= 2, f"{len(outs)} 种")

    # 只点名的店：池子必须收在那一家
    dong = {reply("东区随便挑一家").splitlines()[0] for _ in range(8)}
    check("「东区随便挑一家」只出东区", all("东区餐厅" in x for x in dong), str(list(dong)[:2]))

    # 吃 / 喝要分开：说吃不要给饮品，说喝不要给馄饨
    food = [reply("随便吃点").splitlines()[0] for _ in range(10)]
    check("「随便吃点」不给纯饮品档口", all("饮品" not in x for x in food), str(food[:2]))
    drink = [reply("随便喝点什么").splitlines()[0] for _ in range(8)]
    # 饮品档，或者卖饮料的零食店（糖巢「零食·饮料」）—— 都算"能喝到东西"
    check("「随便喝点什么」只给饮品/饮料档",
          all(("饮品" in x or "饮料" in x) for x in drink), str(drink[:2]))
    cat = [reply("帮我选一家奶茶店").splitlines()[0] for _ in range(6)]
    check("点名品类（奶茶店）只出饮品", all("饮品" in x for x in cat), str(cat[:2]))

    # 商店类也要能按品类随机：水果店 / 零食店 各自只出对的那家
    fruit = {reply("随机推荐一家水果店").splitlines()[0] for _ in range(6)}
    check("「随机推荐一家水果店」只出水果超人", all("水果超人" in x for x in fruit), str(list(fruit)[:2]))
    snack = {reply("随机推荐一家零食店").splitlines()[0] for _ in range(6)}
    check("「随机推荐一家零食店」只出糖巢", all("糖巢" in x for x in snack), str(list(snack)[:2]))
    check("水果超人不再标成便利店", all("便利店" not in x for x in fruit), str(list(fruit)[:2]))
    check("糖巢的品类是零食·饮料", all("零食" in x for x in snack), str(list(snack)[:2]))

    # 泛问「喝点什么」给饮品/饮料档，不给饭
    drink2 = [reply("想喝点什么").splitlines()[0] for _ in range(8)]
    check("「想喝点什么」只给饮品/饮料", all(("饮品" in x or "饮料" in x) for x in drink2), str(drink2[:2]))

    # ------------------------------------------------------------------
    print("\n⑪ 回话用学生自己的词、长词优先、换一家真的换")
    # ------------------------------------------------------------------
    def head(q: str) -> str:
        return reply(q).splitlines()[0]

    def reply_ctx(q: str, avoid: str = "", prev_goal: str = "") -> str:
        return _canteen_reply(db, q, avoid, prev_goal)

    check("问「拉面」答拉面（不是宽泛的「面」）", "「拉面」" in head("有没有拉面"), head("有没有拉面"))
    check("问「咖啡」答咖啡（不是同组的「奶茶」）", "「咖啡」" in head("有咖啡吗"), head("有咖啡吗"))
    check("问「粥」答粥（不是同组的「包子」）", "「粥」" in head("有粥吗"), head("有粥吗"))
    check("问「水饺」答水饺（不是「饺子」）", "「水饺」" in head("想吃水饺"), head("想吃水饺"))
    check("问「炒菜」答炒菜（不是「小炒」）", "「炒菜」" in head("有炒菜吗"), head("有炒菜吗"))
    check("「面包」不同时命中宽泛的「面」",
          "面包、面" not in head("有面包吗") and "面、面包" not in head("有面包吗"),
          head("有面包吗"))
    check("「来碗粉」按粉找（不退回食堂清单）", "「粉」" in head("来碗粉"), head("来碗粉"))

    first = reply("随便推荐一家奶茶店")
    nm1 = first.split("**")[1] if "**" in first else ""
    second = reply_ctx("换一家", avoid=first, prev_goal="随便推荐一家奶茶店")
    nm2 = second.split("**")[1] if "**" in second else ""
    check("「换一家」不会又挑回同一家", bool(nm1) and bool(nm2) and nm1 != nm2, f"{nm1} / {nm2}")
    check("「换一家」仍留在奶茶（饮品）类", "饮品" in second, second.splitlines()[0])
    check("换成功时说的是「换一个」", second.startswith("换一个："), second.splitlines()[0])

    one = reply("随机推荐一家水果店")
    again = reply_ctx("换一家", avoid=one, prev_goal="随机推荐一家水果店")
    check("这一类只有一家时明说换不了", "只有" in again and "换不了" in again, again.splitlines()[0])

    listed = reply("想吃面")
    after_list = reply_ctx("换一家", avoid=listed, prev_goal="想吃面")
    check("上一条已经列了多家时，不说「只有一家」", "只有" not in after_list, after_list.splitlines()[0])

    # ------------------------------------------------------------------
    print("\n⑧ 按钟点挑：中午/晚上不会推荐「包子·早餐」")
    # ------------------------------------------------------------------
    # 需求原文：「如果在中午晚上问这个，推荐了包子店，怎么可能吃」。
    # 判据只看门头品类（营业时间没采集，猜就是编），并且**只在没点名品类时**生效。
    from datetime import datetime

    BF = re.compile(r"早餐|早点|包子|馒头|豆浆|油条|粥|煎饼|烧麦|肠粉|蒸饺")

    def draw_at(hh: int, q: str = "食堂随便推荐一家档口吧。") -> list:
        return [_canteen_reply(db, q, now=datetime(2026, 11, 16, hh, 30)).splitlines()[0]
                for _ in range(30)]

    lunch = draw_at(12)
    dinner = draw_at(19)
    late = draw_at(22)
    morning = draw_at(8)

    check("中午 30 次里没有一次是早餐档",
          all(not BF.search(x) for x in lunch), str(lunch[:2]))
    check("晚上 30 次里也没有早餐档",
          all(not BF.search(x) for x in dinner), str(dinner[:2]))
    check("夜里（22:30）同样排掉早餐档",
          all(not BF.search(x) for x in late), str(late[:2]))
    check("早上 8 点只给早餐档（正餐档这时候多半没开）",
          all(BF.search(x) for x in morning), str(morning[:2]))
    check("中午也没把「吃」弄丢（推荐里仍是正餐档）",
          all("那就" in x for x in lunch), str(lunch[:1]))
    check("夜宵不会拿一杯奶茶/饮料当饭",
          all("饮品" not in x and "饮料" not in x for x in late), str(late[:2]))

    # 原文里点了「早饭」时，按原文走，不受当前钟点影响
    ask_bf = _canteen_reply(db, "早饭随便吃点", now=datetime(2026, 11, 16, 12, 30)).splitlines()[0]
    check("中午问「早饭」仍按早餐挑", bool(BF.search(ask_bf)), ask_bf)

    # 点名品类（包子）不能被钟点过滤排掉：过滤只作用于「没点名」的随机挑店
    named = reply("有没有包子")
    check("点名「包子」时照常按品类给（不受中午过滤影响）",
          "包子" in named, named.splitlines()[0][:40])

    # ------------------------------------------------------------------
    print("\n⑨ 点名某家 + 问某一顿：只给这一顿的，别铺全清单")
    # ------------------------------------------------------------------
    # 「创四小镇早饭吃什么」若把整家食堂的档口全列出来 ——
    # 早上八点给一份麻辣烫清单，比不答还糟。
    hit_bf = _canteen_reply(db, "东区餐厅早饭吃什么",
                            now=datetime(2026, 11, 16, 8, 10))
    check("点名有早餐档的食堂 → 只列早餐档",
          "早饭" in hit_bf and "包子" in hit_bf, hit_bf.splitlines()[0][:40])
    check("点名某家问早饭时不铺全部档口",
          f"{n_stalls('dongqu')} 个档口" not in hit_bf)

    # 创四 补了「小糖沙拉煎饼」——有早饭档了，这条改用西区
    #   （门头全是烧腊/套餐/汉堡/拉面，没有早饭），断言的是"没有就如实说"。
    miss_bf = _canteen_reply(db, "西区餐厅早饭吃什么",
                             now=datetime(2026, 11, 16, 8, 10))
    check("点名没有早餐档的食堂 → 如实说门头上没写",
          "没有写" in miss_bf and "早饭" in miss_bf, miss_bf.splitlines()[0][:50])
    check("并指到有早饭的食堂（东区 / 六期）",
          "东区餐厅" in miss_bf and "六期餐厅" in miss_bf, miss_bf.splitlines()[0][:60])
    check("不把「这家没有」说成「全校没有」",
          "别的食堂也没查到" not in miss_bf)

    lunch_hit = _canteen_reply(db, "创四小镇中午吃什么",
                               now=datetime(2026, 11, 16, 12, 10))
    check("中午的清单里不出现饮品档（不能拿一杯奶茶当午饭）",
          "饮品" not in lunch_hit, lunch_hit.splitlines()[0][:40])

    plain = _canteen_reply(db, "东区餐厅有什么", now=datetime(2026, 11, 16, 12, 10))
    check("「东区餐厅有什么」仍是完整清单（不该被当前钟点裁掉）",
          f"{n_stalls('dongqu')} 个档口" in plain, plain.splitlines()[0][:40])
    check("「有什么吃的」也不裁（只认明确顿次词）",
          f"{n_stalls('dongqu')} 个档口" in _canteen_reply(db, "东区餐厅有什么吃的",
                                                           now=datetime(2026, 11, 16, 12, 10)))

    night = _canteen_reply(db, "六期餐厅夜宵吃什么",
                           now=datetime(2026, 11, 16, 22, 10))
    check("夜宵这颗说「夜宵」不说「晚饭」（说错时间等于答错题）",
          "夜宵" in night and "晚饭" not in night, night.splitlines()[0][:40])

    # ------------------------------------------------------------------
    print()
    if failed:
        print(f"[ FAIL ] {passed} 通过 / {len(failed)} 失败")
        for n in failed:
            print(f"   - {n}")
        return 1
    print(f"[ OK ] {passed} 项全部通过")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        try:
            _TMP_DB.unlink(missing_ok=True)
        except Exception:
            pass
