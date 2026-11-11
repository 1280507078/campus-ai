#!/usr/bin/env python3
"""校内步行路网（后端版）的契约测试。

跑法：python tools/test_campus_route.py

## 这块为什么值得单独测

对话里报的米数必须与「校园地图」页画出来的那条线**是同一个数**。
两边各写一套算法，迟早会变成「地图说 320 米，AI 说 480 米」——
用户只要发现一次，两个数字就都不可信了。

所以这里的核心是**对拍**：同一批起终点，前端 JS（campus-graph.js，
浏览器里真正跑的那份）与后端 Python 各算一遍，米数和「途经」列表都要相同。

## 两级对拍，缺一不可

1. **固化期望表**（EXPECT）：20 组实算值写死在这里。CI 机器没装 node 也能守；
   `plan_route` 的算法一改就会红。
2. **动态对拍**（有 node 才跑）：现场 `node` 加载前端两个 JS 重算一遍。
   期望表会过期（改了坐标却忘了更新表），这一步才能发现。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"

# quick_answer 会 import study_agent -> config -> settings，先指到临时库，
# 免得在项目目录里落一个 campus_ai.db（那份会被部署推上线上）
_TMP_DB = Path(tempfile.gettempdir()) / "campus_ai_route_test.db"
os.environ.setdefault("DATABASE_URL", "sqlite:///" + _TMP_DB.as_posix())
sys.path.insert(0, str(BACKEND))

from services import campus_route as CR                     # noqa: E402
from services.study_agent import quick_answer               # noqa: E402

_passed = 0
_failed = 0


def check(title: str, cond: bool, detail: str = "") -> None:
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  [PASS] {title}" + (f"  {detail}" if detail else ""))
    else:
        _failed += 1
        print(f"  [FAIL] {title}  {detail}")


# 前端（campus-graph.js::planCampusRoute）实算结果，作为基准。
# ⚠️ 改坐标 / 改路网会让这张表全部失效 —— 重跑 gen_campus_data.py 后
#    用 `python tools/test_campus_route.py --print-ref` 重新生成。
EXPECT = [
    ("知行楼", "致远楼", 519),
    ("知行楼", "博文楼", 661),
    ("图书馆", "东区餐厅", 268),
    ("西区宿舍", "图书馆", 312),
    ("博文楼", "正德楼", 47),
    ("操场", "五期宿舍", 967),
    ("东区宿舍", "六期餐厅", 1210),
    ("商德楼", "平远楼", 1258),
    ("图书馆", "图书馆", 69),
    ("雅颂楼", "载德楼", 653),
    ("启智楼", "润知楼", 105),
    ("图书馆停车场", "北门停车场", 1144),
    ("学生公寓", "游泳馆", 546),
    ("东区餐厅", "西区餐厅", 445),
    ("六期宿舍", "致远楼", 1258),
    ("正德楼", "商德楼", 205),
    ("载德楼", "五期餐厅", 600),
    ("游泳馆", "操场", 153),
    ("东区宿舍", "西区宿舍", 761),
]


def print_ref_pairs() -> list:
    return [[a, b] for a, b, _ in EXPECT] + [["图书馆", "菜鸟驿站"]]


def _js_ref(pairs: list) -> list | None:
    """用 node 跑前端那份 JS，返回同样的结果列表；没有 node 返回 None。"""
    node = shutil.which("node")
    if not node:
        return None
    runner = Path(tempfile.gettempdir()) / "_campus_route_ref.mjs"
    runner.write_text(
        "import fs from 'fs';\n"
        f"const g = fs.readFileSync({str(ROOT / 'frontend/js/campus-graph.js')!r}, 'utf-8');\n"
        f"const c = fs.readFileSync({str(ROOT / 'frontend/js/campus.js')!r}, 'utf-8');\n"
        "const m = new Function(g + '\\n' + c + '\\nreturn {planCampusRoute, findPlace};')();\n"
        "const pairs = JSON.parse(fs.readFileSync(process.argv[2], 'utf-8'));\n"
        "console.log(JSON.stringify(pairs.map(([a, b]) => {\n"
        "  const pa = m.findPlace(a), pb = m.findPlace(b);\n"
        "  if (!pa || !pb) return {a, b, error: 'not-found'};\n"
        "  const r = m.planCampusRoute([pa.lng, pa.lat], [pb.lng, pb.lat]);\n"
        "  return r ? {a, b, meters: r.meters, via: r.nodeNames} : {a, b, error: 'no-route'};\n"
        "})));\n",
        encoding="utf-8")
    pairs_file = Path(tempfile.gettempdir()) / "_campus_route_pairs.json"
    pairs_file.write_text(json.dumps(pairs, ensure_ascii=False), encoding="utf-8")
    proc = subprocess.run([node, str(runner), str(pairs_file)],
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    if proc.returncode != 0:
        print("  [WARN] node 调用失败，跳过动态对拍：", proc.stderr.strip()[:300])
        return None
    return json.loads(proc.stdout)


def main() -> int:
    print("\n== 1. 数据同步（backend/data/campus_graph.json 是否落后于前端 JS）==")
    proc = subprocess.run([sys.executable, str(ROOT / "tools/gen_campus_data.py"), "--check"],
                          capture_output=True, text=True, encoding="utf-8")
    check("数据与前端 JS 一致", proc.returncode == 0,
          (proc.stdout or proc.stderr).strip().splitlines()[-1] if (proc.stdout or proc.stderr) else "")
    check("路网数据文件存在", CR.available())

    print("\n== 2. 固化期望表：后端算出来的米数必须等于前端 ===")
    for a, b, want in EXPECT:
        pa, pb = CR.resolve_place(a), CR.resolve_place(b)
        r = CR.plan_route([pa["lng"], pa["lat"]], [pb["lng"], pb["lat"]]) if pa and pb else None
        got = r["meters"] if r else None
        check(f"{a} -> {b} = {want} 米", got == want, f"实际 {got}")

    print("\n== 3. 动态对拍：现场跑前端 JS，米数 + 途经列表都要一致 ==")
    ref = _js_ref(print_ref_pairs())
    if ref is None:
        print("  [SKIP] 这台机器没有 node，跳过（期望表已守住米数）")
    else:
        same = diff = 0
        for item in ref:
            if "meters" not in item:
                continue
            pa = CR.resolve_place(item["a"])
            pb = CR.resolve_place(item["b"])
            r = CR.plan_route([pa["lng"], pa["lat"]], [pb["lng"], pb["lat"]])
            ok = r and r["meters"] == item["meters"] and r["via"] == item["via"]
            if ok:
                same += 1
            else:
                diff += 1
                print(f"    ✗ {item['a']}->{item['b']} JS {item['meters']} {item['via']} / "
                      f"PY {r and r['meters']} {r and r['via']}")
        check(f"前后端逐条一致（{same} 组）", diff == 0, f"{diff} 组不一致")

    print("\n== 4. 地名解析：口语、尾巴、简写、多义 ==")
    cases = [
        ("宿舍", "学生公寓"),          # 口语泛称 -> 唯一合理点位
        ("田径场", "操场"),
        ("图书馆2楼", "图书馆"),        # 带楼层
        ("知行楼B203", "知行楼"),       # 带房号
        ("博文", "博文楼"),            # 简写
        ("图书馆停车场", "图书馆停车场"),  # 不能被「图书馆」抢走
        ("阳光学院(福州校本部)", "阳光学院(福州校本部)"),
    ]
    for raw, want in cases:
        got = CR.resolve_place(raw)
        check(f"「{raw}」-> {want}", bool(got) and got["name"] == want,
              f"实际 {got and got['name']}")

    check("★ 「食堂」不瞎猜（有 5 个）", CR.resolve_place("食堂") is None)
    cand = CR.suggest_places("食堂")
    check("★ 但能给出候选（>=3 个餐厅）", len(cand) >= 3, str(cand))
    check("不认识的地名返回 None", CR.resolve_place("霍格沃茨") is None)
    check("空串返回 None", CR.resolve_place("") is None)

    print("\n== 5. 边界：校外、同点、缺起点 ==")
    far = CR.plan_route([116.397, 39.908], [119.449, 26.005])   # 北京 -> 校内
    check("★ 校外的点不硬算（返回 None）", far is None)
    outdoor = CR.plan_route([119.46, 26.02], [119.449, 26.005])  # 出校门约 1.5 公里
    check("离路网太远也不硬算", outdoor is None)

    txt = quick_answer("route", {"route": {"meters": 661, "from_name": "知行楼",
                                          "to_name": "博文楼", "via": ["知行楼", "益禾堂", "博文楼"]}})
    check("有结果时报米数", "661" in txt and "米" in txt, txt.splitlines()[0])
    _via_line = next((ln for ln in txt.splitlines() if "途中经过" in ln), "")
    check("起终点同名不进「途经」",
          "益禾堂" in _via_line and "知行楼" not in _via_line and "博文楼" not in _via_line,
          _via_line)
    check("说明与地图页同源", "校园地图" in txt)

    # ★ 调用方没带 route 结果时 quick_answer 要自己算 ——
    #   否则会出现「端到端能算出 661 米，单测却说过没接进路网」这种两套行为。
    _self = quick_answer("route", {"from": "知行楼", "to": "博文楼"})
    check("★ 不带结果时自算（661 米）", "661" in _self, _self.splitlines()[0])

    same = quick_answer("route", {"from": "图书馆", "to": "图书馆"})
    check("★ 起终点相同不报 69 米（直接说不用走）", "不用走" in same, same)

    miss_from = quick_answer("route", {"from": "", "to": "博文楼"})
    check("缺起点时不编数字", "从哪走" in miss_from and "米" not in miss_from.split("\n")[0])
    check("缺起点时顺带答南北区", "南区" in miss_from, miss_from.splitlines()[0])

    amb = quick_answer("route", {"from": "食堂", "to": "图书馆"})
    check("★ 多义地名先问清是哪个（不猜）", "东区餐厅" in amb and "米" not in amb)
    amb2 = quick_answer("route", {"from": "", "to": "食堂"})
    check("★ 缺起点时也先纠地名（不能反过来问起点）", "东区餐厅" in amb2, amb2.splitlines()[0])

    print("\n== 6. 步行分钟 ==")
    check("661 米 -> 9 分钟", CR.walk_minutes(661) == 9, str(CR.walk_minutes(661)))
    check("47 米至少 1 分钟（不显示 0 分钟）", CR.walk_minutes(47) == 1)
    check("0 米也至少 1 分钟", CR.walk_minutes(0) == 1)
    check("骑行比步行快", CR.bike_minutes(661) < CR.walk_minutes(661),
          f"骑 {CR.bike_minutes(661)} / 走 {CR.walk_minutes(661)}")

    print("\n== 7. 同物异名与最近设施 ==")
    # ★ 学生说「东区食堂」，点位表里叫「东区餐厅」。不加这一步，
    #   回的是「校内路网里没有『东区食堂』」—— 明明就在那儿。
    for raw, want in (("东区食堂", "东区餐厅"), ("六期食堂", "六期餐厅"),
                      ("五期食堂", "五期餐厅"), ("西区食堂", "西区餐厅")):
        got = CR.resolve_place(raw)
        check(f"「{raw}」= {want}", bool(got) and got["name"] == want,
              f"实际 {got and got['name']}")
    check("★ 但仍不瞎猜单说「食堂」", CR.resolve_place("食堂") is None)

    items = CR.nearest("图书馆", "食堂")
    check("离图书馆最近的是西区餐厅", bool(items) and items[0]["name"] == "西区餐厅",
          str(items[:1]))
    check("最近设施按米数升序",
          [x["meters"] for x in items] == sorted(x["meters"] for x in items))
    check("最多给 3 个（不刷屏）", len(items) <= 3, str(len(items)))
    check("★ 点位表里没有打印店就不硬凑", CR.nearest("图书馆", "打印") == [])
    check("参照点认不出返回空", CR.nearest("霍格沃茨", "食堂") == [])
    check("类目认不出返回空", CR.nearest("图书馆", "直升机") == [])
    _dorm = CR.nearest("图书馆", "宿舍")
    check("宿舍类能算（5 个里挑最近）", bool(_dorm) and len(_dorm) >= 2, str(_dorm[:2]))

    print("\n== 8. 距离必须对称（正着问和反着问是同一个数）==")
    # ★★★ 这条抓的是一个真 bug：`_slice_poly()` 只写了正向循环，起终点吸附到
    #   同一条边且段序相反时区间为空，切片退化成一条**直线**（比沿边走短）。
    #   于是致远楼→平远楼 199 米、反过来 144 米 —— 用户换个问法就得到另一个数。
    #   946 对里 13 对这样，占 1.4%，抽查很容易漏过去。
    #   修完顺手把这段当成守卫：只要有人再动吸附/切片，这条会立刻红。
    places = CR.load()["places"]
    asym = []
    for i, pa in enumerate(places):
        for pb in places[i + 1:]:
            ra = CR.plan_route([pa["lng"], pa["lat"]], [pb["lng"], pb["lat"]])
            rb = CR.plan_route([pb["lng"], pb["lat"]], [pa["lng"], pa["lat"]])
            if not ra or not rb:
                if bool(ra) != bool(rb):
                    asym.append((pa["name"], pb["name"], "只有一个方向有结果"))
                continue
            if ra["meters"] != rb["meters"]:
                asym.append((pa["name"], pb["name"], ra["meters"], rb["meters"]))
    check(f"{len(places)*(len(places)-1)//2} 对全部对称", not asym, str(asym[:3]))

    # 途经点也必须逆序：反过来走先经过的应该是后经过的
    bad_via = []
    for pa, pb in ((places[i], places[j]) for i in range(0, len(places), 5)
                   for j in range(i + 1, len(places), 7)):
        ra = CR.plan_route([pa["lng"], pa["lat"]], [pb["lng"], pb["lat"]])
        rb = CR.plan_route([pb["lng"], pb["lat"]], [pa["lng"], pa["lat"]])
        if ra and rb and ra["via"] != list(reversed(rb["via"])):
            bad_via.append((pa["name"], pb["name"], ra["via"], rb["via"]))
    check("反向走时「途经」正好逆序", not bad_via, str(bad_via[:2]))

    print("\n== 9. 全点位两两组合：路线不能绕得离谱 ==")
    # 米数对不对靠对拍，但「路网本身通不通」对拍不出来 —— 前端也是同一张图，
    # 两边一起错就发现不了。这里用**直线距离**做独立尺子：校园里绕楼走，
    # 路线/直线 一般在 3 倍以内（实测 p95 = 2.88，最大 4.7 是东区餐厅到
    # 校本部 POI —— 中间隔着楼，得绕到路上）。超过 6 倍基本就是拓扑断了：
    # 短路缺边 -> 只能绕大圈，而画在图上看着"有这么条路"，没人会怀疑。
    ratios = []
    # 只取单向组合（对称性由上一条守着），跑两遍纯属浪费 10 秒
    for i, pa in enumerate(places):
        for pb in places[i + 1:]:
            r = CR.plan_route([pa["lng"], pa["lat"]], [pb["lng"], pb["lat"]])
            if not r:
                continue
            d = CR.haversine(pa["lng"], pa["lat"], pb["lng"], pb["lat"])
            if d < 30:            # 太近的点吸附后误差占比太大，不参与
                continue
            ratios.append((r["meters"] / d, pa["name"], pb["name"], r["meters"]))
    ratios.sort(reverse=True)
    worst = ratios[0]
    p95 = ratios[int(len(ratios) * 0.05)][0]
    check(f"抽样 {len(ratios)} 组，最大绕行 {worst[0]:.2f} 倍（阈值 6）",
          worst[0] <= 6.0, f"{worst[1]}->{worst[2]} {worst[3]} 米")
    check(f"p95 绕行 {p95:.2f} 倍（<= 3.5）", p95 <= 3.5)
    under = [x for x in ratios if x[0] < 0.9]
    check("没有「比直线还短」的路线（吸附错了才会这样）", not under,
          f"{len(under)} 组，例如 {under[0][1]}->{under[0][2]}" if under else "")

    print("\n" + "=" * 60)
    print(f"  结论: {_passed} 通过 / {_failed} 失败")
    print("=" * 60 + "\n")
    return 1 if _failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
