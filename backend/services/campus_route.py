"""校内步行路网：在对话里报出与「校园地图」页**同一个数**的米数。

为什么需要这个模块：
    高德步行规划只认市政道路，校内小路它绕得厉害（知行楼 → 致远楼实际
    200 米，它会给出 1.7 公里）。地图页之所以准，是因为它用的是自建路网
    （`frontend/js/campus-graph.js`：172 个路口节点 + 205 条带折线的边）。
    以前对话里只能回「去地图页看」，等于知道答案却不给。

    这里把那张图搬到后端重算一遍 —— 同一份坐标、同一套投影吸附、同一个
    Dijkstra，所以两边报的米数必然一致（`tools/test_campus_route.py`
    用 20 组起终点对拍前后端，差 1 米以上就失败）。

数据来源：
    `backend/data/campus_graph.json`，由 `tools/gen_campus_data.py` 从两个
    前端 JS 里抽取生成。**不要手改 JSON** —— 改了会被守卫生成覆盖。

对外只有三个函数：
    `resolve_place(name)`  地名 -> 点位（含别名与「知行楼B203」这类尾巴）
    `plan_route(from, to)`  两点 -> {meters, minutes, via, legs}
    `describe(...)`         把结果说成人话（在 study_agent 里调用）
"""
import json
import math
import re
from pathlib import Path
from typing import Optional

# 地球半径（米），与前端 campus-graph.js 的 EARTH_R 保持一致
EARTH_R = 6371000
LANDMARK_TOL = 45          # 路线离地标 45 米内算「途经」
MAX_SNAP = 120             # 起终点离最近道路超过这么多米就不认（路网覆盖不到）
WALK_M_PER_MIN = 75        # 步行速度 ≈ 4.5 km/h，校园里正常速度

_DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "campus_graph.json"
_cache: Optional[dict] = None
_adj_cache: Optional[dict] = None
_bbox_cache: Optional[tuple] = None


# ---------------------------------------------------------------------------
# 数据装载
# ---------------------------------------------------------------------------
def load() -> dict:
    """读取并缓存 campus_graph.json。文件缺失时抛错而不是静默返回空图。"""
    global _cache
    if _cache is None:
        with open(_DATA_PATH, encoding="utf-8") as f:
            _cache = json.load(f)
    return _cache


def available() -> bool:
    """路网数据在不在（打包漏了 json 时上层要能降级）。"""
    return _DATA_PATH.exists()


# ---------------------------------------------------------------------------
# 几何
# ---------------------------------------------------------------------------
def haversine(lng1: float, lat1: float, lng2: float, lat2: float) -> float:
    """两点球面距离（米）。公式与前端逐字一致。"""
    rad = math.pi / 180
    d_lat = (lat2 - lat1) * rad
    d_lng = (lng2 - lng1) * rad
    a = (math.sin(d_lat / 2) ** 2
         + math.cos(lat1 * rad) * math.cos(lat2 * rad) * math.sin(d_lng / 2) ** 2)
    return 2 * EARTH_R * math.asin(math.sqrt(a))


def _edge_points(e: list) -> list:
    """一条边的完整折线 [[lng,lat], ...]（两点边就是首尾）。"""
    nodes = load()["nodes"]
    a, b = nodes[e[0]], nodes[e[1]]
    via = [[p[0], p[1]] for p in (e[2] if len(e) > 2 else [])]
    return [[a[0], a[1]]] + via + [[b[0], b[1]]]


def _poly_len(pts: list) -> float:
    return sum(haversine(pts[i - 1][0], pts[i - 1][1], pts[i][0], pts[i][1])
               for i in range(1, len(pts)))


def _edge_length(e: list) -> float:
    return _poly_len(_edge_points(e))


def project_to_seg(px: float, py: float, a: list, b: list) -> dict:
    """把点投影到线段上（校园尺度按平面近似，经度乘 cos(lat) 修正）。"""
    kx = math.cos(py * math.pi / 180)
    ax, bx, px2 = a[0] * kx, b[0] * kx, px * kx
    dx, dy = bx - ax, b[1] - a[1]
    len2 = dx * dx + dy * dy
    t = ((px2 - ax) * dx + (py - a[1]) * dy) / len2 if len2 else 0.0
    t = max(0.0, min(1.0, t))
    pt = [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]
    return {"pt": pt, "d": haversine(px, py, pt[0], pt[1]), "t": t}


def _js_round(x: float) -> int:
    """JS 的 Math.round：.5 向正无穷。Python 的 round 是银行家舍入，会差 1。"""
    return int(x + 0.5) if x >= 0 else -int(-x + 0.5)


# ---------------------------------------------------------------------------
# 图
# ---------------------------------------------------------------------------
def _adjacency() -> dict:
    """邻接表：id -> [{to, edge, len, pts}]。边双向可用，pts 按出发方向排好。

    ★ 缓存：建表要算 205 条边的折线长度（几千次 haversine），实测单次 20ms；
      缓存后整条路线降到 2ms 以内。返回的 dict 只读 —— 调用方要改必须
      `dict(ADJ)` 复制一份（`_route_via_nodes` 就是这么做吸附点的）。
    """
    global _adj_cache
    if _adj_cache is not None:
        return _adj_cache
    nodes = load()["nodes"]
    adj = {nid: [] for nid in nodes}
    for e in load()["edges"]:
        a, b = e[0], e[1]
        pts = _edge_points(e)
        length = _poly_len(pts)
        adj[a].append({"to": b, "edge": e, "len": length, "pts": pts})
        adj[b].append({"to": a, "edge": e, "len": length, "pts": list(reversed(pts))})
    _adj_cache = adj
    return adj


def dijkstra(src: str, dst: str, adj: dict) -> Optional[dict]:
    """图上两节点最短路。返回 {node_path, edge_path, meters} 或 None。

    ★ 用线性扫描找最小而不是堆：节点只有 172 个，且前端也是这么写的 ——
      平局时的取舍顺序要一致，否则同一条路两边算出不同折线（米数一样但
      「途经」列表会变）。
    """
    if src not in adj or dst not in adj:
        return None
    order = list(adj.keys())
    dist = {nid: math.inf for nid in order}
    prev: dict = {}
    prev_edge: dict = {}
    visited: dict = {}
    dist[src] = 0.0

    while True:
        u, du = None, math.inf
        for nid in order:
            if not visited.get(nid) and dist[nid] < du:
                u, du = nid, dist[nid]
        if u is None or u == dst:
            break
        visited[u] = True
        for item in adj[u]:
            to = item["to"]
            if visited.get(to):
                continue
            nd = dist[u] + item["len"]
            if nd < dist[to]:
                dist[to] = nd
                prev[to] = u
                prev_edge[to] = item["edge"]

    if not math.isfinite(dist[dst]):
        return None

    node_path = [dst]
    edge_path = []
    cur = dst
    while cur != src:
        edge_path.insert(0, prev_edge[cur])
        node_path.insert(0, prev[cur])
        cur = prev[cur]
    return {"node_path": node_path, "edge_path": edge_path,
            "meters": _js_round(dist[dst])}


def _slice_poly(pts: list, f: dict, t: dict) -> list:
    """取折线一段：从 f 所在段上的投影点走到 t 所在段上的投影点。

    ★★★ **必须处理反向**（`t.seg_idx < f.seg_idx`）。原来只写了正向的
      `range(f.seg_idx, t.seg_idx)`，反向时区间为空，函数退化成
      「f 点 → t 点」一条**直线** —— 比沿边走短几十米。
      于是同一条路的正反两个方向各算一次，一个走沿边、一个走直线：
      致远楼→平远楼 199 米，反过来 144 米。946 对点位里有 13 对这样。
    """
    if t["seg_idx"] >= f["seg_idx"]:
        out = [f["pt"]]
        for i in range(f["seg_idx"], t["seg_idx"]):
            out.append(pts[i])
        out.append(t["pt"])
        return out
    out = [f["pt"]]
    for i in range(f["seg_idx"] - 1, t["seg_idx"] - 1, -1):
        out.append(pts[i])
    out.append(t["pt"])
    return out


def candidate_snaps(lng: float, lat: float, max_snap: float = MAX_SNAP) -> list:
    """可接受的若干条吸附路（离目标点最近的 3 条，彼此相差 20 米内）。

    为什么不是只取最近那条：楼本体常离两条路差不多远，最近的不一定总路线最短
    （正德楼西侧近 30 米、东侧 42 米，走东侧反而少绕 40 米）。
    """
    all_snaps = []
    for ei, e in enumerate(load()["edges"]):
        pts = _edge_points(e)
        best = None
        for i in range(1, len(pts)):
            pr = project_to_seg(lng, lat, pts[i - 1], pts[i])
            if best is None or pr["d"] < best["d"]:
                best = {"edge_idx": ei, "seg_idx": i, "pt": pr["pt"],
                        "d": pr["d"], "t": pr["t"]}
        if best:
            all_snaps.append(best)
    all_snaps.sort(key=lambda x: x["d"])
    if not all_snaps or all_snaps[0]["d"] > max_snap:
        return []
    cut = all_snaps[0]["d"] + 20
    return [x for x in all_snaps if x["d"] <= cut][:3]


def _build_legs(points: list) -> dict:
    """把折线翻译成「途经哪些地标 + 两两之间多少米」。

    对每个地标求它到折线的最短距离与里程位置，45 米内算途经，按里程排序。
    不按路网节点名：节点大多是无名路口，地标本体都在路边几十米处。
    """
    cum = [0.0]
    for i in range(1, len(points)):
        cum.append(cum[i - 1] + haversine(points[i - 1][0], points[i - 1][1],
                                          points[i][0], points[i][1]))

    hits = []
    for lm in load()["landmarks"]:
        best, at = math.inf, 0.0
        for i in range(1, len(points)):
            pr = project_to_seg(lm["lng"], lm["lat"], points[i - 1], points[i])
            if pr["d"] < best:
                best = pr["d"]
                at = cum[i - 1] + haversine(points[i - 1][0], points[i - 1][1],
                                            pr["pt"][0], pr["pt"][1])
        if best <= LANDMARK_TOL:
            hits.append({"name": lm["name"], "at": at, "d": best})
    hits.sort(key=lambda h: h["at"])

    # 相邻地标挨得太近（同一处路口）只留更近的，避免「经 博文楼 到 正德楼」这种噪声
    kept = []
    for h in hits:
        if kept and h["at"] - kept[-1]["at"] < 25:
            if kept[-1]["d"] <= h["d"]:
                continue
            kept.pop()
        kept.append(h)

    legs = [{"from": kept[i - 1]["name"], "to": kept[i]["name"],
             "meters": _js_round(kept[i]["at"] - kept[i - 1]["at"])}
            for i in range(1, len(kept))]
    return {"names": [h["name"] for h in kept], "legs": legs}


def _pack(points: list, with_legs: bool = True) -> dict:
    """组装返回结构。

    ★ `with_legs=False` 只算米数：`plan_route` 要比较 9 组候选吸附，
      每组都算一遍「途经哪些地标」（18 个地标 × 全折线）是纯浪费 ——
      实测占整个路线计算的 3/4。最后只给最优的那条补 legs。
    """
    out = {"points": points, "meters": _js_round(_poly_len(points)), "via": [], "legs": []}
    if with_legs:
        legs = _build_legs(points)
        out["via"] = legs["names"]
        out["legs"] = legs["legs"]
    return out


def _route_via_nodes(from_pt: list, to_pt: list, f: dict, t: dict,
                     fe: list, te: list, base_adj: dict,
                     with_legs: bool = True) -> Optional[dict]:
    """经由所在边端点 + Dijkstra 的路线。"""
    a1, b1, a2, b2 = fe[0], fe[1], te[0], te[1]
    f_pts, t_pts = _edge_points(fe), _edge_points(te)

    f_to_a = [f["pt"]] + list(reversed(f_pts[:f["seg_idx"]]))
    f_to_b = [f["pt"]] + f_pts[f["seg_idx"]:]
    t_to_a = [t["pt"]] + list(reversed(t_pts[:t["seg_idx"]]))
    t_to_b = [t["pt"]] + t_pts[t["seg_idx"]:]

    adj = dict(base_adj)
    adj["F"] = [
        {"to": a1, "edge": fe, "len": _poly_len(f_to_a), "pts": f_to_a},
        {"to": b1, "edge": fe, "len": _poly_len(f_to_b), "pts": f_to_b},
    ]
    adj["T"] = [
        {"to": a2, "edge": te, "len": _poly_len(t_to_a), "pts": t_to_a},
        {"to": b2, "edge": te, "len": _poly_len(t_to_b), "pts": t_to_b},
    ]

    # ★★★ 虚拟边必须**累加**，不能一路 `adj[x] = [...]` 覆盖。
    #   起终点吸附到同一条边、或吸附到两条共端点的边时（实测 946 对里有 13 对），
    #   a1 与 a2 是同一个节点：先写 F 的边、再写 T 的边会把 F 那条整条冲掉。
    #   冲掉之后这一端只剩「走回虚拟节点」的路，绕不出来 —— 于是同一个距离
    #   正着问和反着问差几十米（致远楼→平远楼 199 米，反过来 144 米）。
    #   角色互换后覆盖顺序也反过来，所以两个方向各自错成不同的值。
    adj[a1] = [{"to": "F", "edge": fe, "len": _poly_len(f_to_a),
                "pts": list(reversed(f_to_a))}] + base_adj[a1]
    adj[b1] = [{"to": "F", "edge": fe, "len": _poly_len(f_to_b),
                "pts": list(reversed(f_to_b))}] + base_adj[b1]
    adj[a2] = [{"to": "T", "edge": te, "len": _poly_len(t_to_a),
                "pts": list(reversed(t_to_a))}] + base_adj[a2]
    adj[b2] = [{"to": "T", "edge": te, "len": _poly_len(t_to_b),
                "pts": list(reversed(t_to_b))}] + base_adj[b2]

    d = dijkstra("F", "T", adj)
    if not d:
        return None

    points = [[from_pt[0], from_pt[1]]]
    np_ = d["node_path"]
    for i in range(len(np_) - 1):
        u, v = np_[i], np_[i + 1]
        seg = next((x["pts"] for x in adj.get(u, []) if x["to"] == v), [])
        for pt in seg:
            last = points[-1]
            if pt[0] != last[0] or pt[1] != last[1]:
                points.append(pt)
    points.append([to_pt[0], to_pt[1]])
    return _pack(points, with_legs)


def _route_with_snaps(from_pt: list, to_pt: list, f: dict, t: dict,
                      base_adj: dict, with_legs: bool = True) -> Optional[dict]:
    fe = load()["edges"][f["edge_idx"]]
    te = load()["edges"][t["edge_idx"]]
    if f["edge_idx"] == t["edge_idx"]:
        f_pts = _edge_points(fe)
        direct = [[from_pt[0], from_pt[1]]] + _slice_poly(f_pts, f, t) + [[to_pt[0], to_pt[1]]]
        via_end = _route_via_nodes(from_pt, to_pt, f, t, fe, te, base_adj, with_legs)
        if not via_end or _poly_len(direct) <= via_end["meters"]:
            return _pack(direct, with_legs)
        return via_end
    return _route_via_nodes(from_pt, to_pt, f, t, fe, te, base_adj, with_legs)


def _in_campus(lng: float, lat: float) -> bool:
    """是否落在校园范围框内（路网节点包围盒 + 约 220 米余量）。"""
    global _bbox_cache
    if _bbox_cache is None:
        nodes = load()["nodes"]
        lngs = [p[0] for p in nodes.values()]
        lats = [p[1] for p in nodes.values()]
        pad = 0.002            # 约 220 米余量：紧邻校门的点位也算校内可达
        _bbox_cache = (min(lngs) - pad, max(lngs) + pad,
                       min(lats) - pad, max(lats) + pad)
    w, e, s, n = _bbox_cache
    return w <= lng <= e and s <= lat <= n


def plan_route(from_pt: list, to_pt: list, max_snap: float = MAX_SNAP) -> Optional[dict]:
    """校内路线规划主入口。[lng, lat] -> [lng, lat]。

    起终点先投影到最近道路段（不是最近节点），每端留几个候选路，两两组合取总里程最短。
    校园范围外、或离路网超过 max_snap 米（说明路网覆盖不到）返回 None。
    """
    if not _in_campus(from_pt[0], from_pt[1]) or not _in_campus(to_pt[0], to_pt[1]):
        return None
    F = candidate_snaps(from_pt[0], from_pt[1], max_snap)
    T = candidate_snaps(to_pt[0], to_pt[1], max_snap)
    if not F or not T:
        return None

    base_adj = _adjacency()
    best = None
    for f in F:
        for t in T:
            # 只比米数，不算途经 —— 9 组候选各算一遍地标距离占掉 3/4 的时间
            r = _route_with_snaps(from_pt, to_pt, f, t, base_adj, with_legs=False)
            if r and (not best or r["meters"] < best["meters"]):
                best = r
    if best:
        legs = _build_legs(best["points"])
        best["via"] = legs["names"]
        best["legs"] = legs["legs"]
    return best


# ---------------------------------------------------------------------------
# 地名 -> 点位
# ---------------------------------------------------------------------------
# 口语别名：学生这么叫，但表里的正式名不是这个。
# ★ 只收**没有歧义**的：「食堂」「餐厅」有 5 个，映射到任何一个都是瞎猜，
#   留给 resolve_place 返回 None，由上层问清是哪一个。
ALIAS = {
    "宿舍": "学生公寓",
    "寝室": "学生公寓",
    "学生宿舍": "学生公寓",
    "田径场": "操场",
    "足球场": "操场",
    "跑道": "操场",
    "自习室": "自习中心",
    "快递点": "菜鸟驿站",
}


def _strip_suffix(raw: str) -> str:
    """剥掉括号注释、尾部字母/数字/房号（「知行楼B203」->「知行楼」）。"""
    t = re.sub(r"[（(【\[].*?[)）】\]]", "", raw)
    t = re.sub(r"[A-Za-z]\d*$", "", t)
    t = re.sub(r"[0-9]+$", "", t)
    t = re.sub(r"[-\s·]+$", "", t)
    return t.strip()


# 多义词的口语说法 -> 点位名里的用词。只用于「认不出时给候选」，不用于自动选择。
# ★ 「食堂」不能自动落到某一个：学校有 5 个吃饭的地方，猜错一个就指错路。
_SYNONYM = {"食堂": "餐厅", "快递": "菜鸟", "自习": "自习", "体育场": "操场"}

# 名称里的用词替换：学生说「东区食堂」，点位表里叫「东区餐厅」。
# ★ 只在**整名替换后能精确命中**时才认（「东区食堂」->「东区餐厅」），
#   不做模糊匹配 —— 否则「食堂」又会落回"猜一个"。
_RENAME = (("食堂", "餐厅"), ("宿舍楼", "宿舍"))


def _renamed(name: str, places: list) -> Optional[dict]:
    """按用词替换试一次精确匹配（食堂/餐厅这类同物异名）。"""
    for old, new in _RENAME:
        if old in name:
            hit = next((p for p in places if p["name"] == name.replace(old, new)), None)
            if hit:
                return hit
    return None


def suggest_places(word: str, limit: int = 4) -> list:
    """认不出的词，给几个可能是它想要的点位名。猜不到就返回空列表。

    用途：「食堂」不是任何一个点位的名字（它们叫「XX餐厅」），
    与其回一句「没有这个点位」，不如把 4 个餐厅摆出来让用户挑。
    """
    w = (word or "").strip()
    if len(w) < 2:
        return []
    w = _SYNONYM.get(w, w)
    names = [p["name"] for p in load()["places"]
             if w in p["name"] or (len(p["name"]) >= 2 and p["name"] in w)]
    # 去重保序，短的优先（「东区餐厅」排在「东区餐厅停车场」前面）
    seen, out = set(), []
    for n in sorted(names, key=len):
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out[:limit]


def _levenshtein(a: str, b: str) -> int:
    """编辑距离（只有两行滚动数组 —— 名字都是 3~6 个字，不需要更快的算法）。"""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1,            # 删
                           cur[j - 1] + 1,         # 增
                           prev[j - 1] + (ca != cb)))   # 改
        prev = cur
    return prev[-1]


def closest_place(name: str, max_dist: int = 1) -> str:
    """认不出的地名 -> 最像的那个点位名（差一个字以上就不猜）。

    ★ 为什么值得单做一步：「从知型楼到博文楼多远」原来只回「没有『知型楼』
      这个点位」，用户得自己回去找哪个字打错了。而打错一个字的场景
      （知型/知行、博闻/博文、载得/载德）比"凭空编一个楼名"常见得多。
    ★ 只在**唯一**最近时才给建议：两个候选一样近（比如改一个字同时能变成
      「东区餐厅」和「西区餐厅」）就宁可不猜 —— 猜错比不猜更让人困惑。
    """
    w = (name or "").strip()
    if len(w) < 2:
        return ""
    scored = []
    for p in load()["places"]:
        nm = p["name"]
        if abs(len(nm) - len(w)) > max_dist:
            continue
        scored.append((_levenshtein(w, nm), nm))
    if not scored:
        return ""
    scored.sort()
    best = scored[0]
    if best[0] > max_dist:
        return ""
    # 并列最优 -> 不猜
    if len(scored) > 1 and scored[1][0] == best[0]:
        return ""
    return best[1]


def resolve_place(name: str) -> Optional[dict]:
    """地名 -> 点位 dict（含 name/type/lng/lat）。认不出返回 None。

    匹配顺序与前端 `campus.js::findPlace` 一致：精确 -> 剥尾巴 -> 包含（长的优先）
    -> 简写还原（「博文」->「博文楼」）。**顺序不能换**：「图书馆停车场」必须
    先被精确命中，否则会被「图书馆」抢走。
    """
    raw = (name or "").strip()
    if not raw:
        return None
    places = load()["places"]

    alias = ALIAS.get(raw)
    if alias:
        hit = next((p for p in places if p["name"] == alias), None)
        if hit:
            return hit

    exact = next((p for p in places if p["name"] == raw), None)
    if exact:
        return exact

    # 「东区食堂」->「东区餐厅」：同物异名，整名替换后才认
    renamed = _renamed(raw, places)
    if renamed:
        return renamed

    stripped = _strip_suffix(raw)
    if stripped and stripped != raw:
        hit = next((p for p in places if p["name"] == stripped), None)
        if hit:
            return hit
        if stripped in ALIAS:
            hit = next((p for p in places if p["name"] == ALIAS[stripped]), None)
            if hit:
                return hit
        renamed = _renamed(stripped, places)
        if renamed:
            return renamed

    # 输入里包含点位名，长的优先（「从知行楼到博文楼」里两个都在时取更长的那个；
    # 这里是单地名场景，长度只是为了避免「图书馆」抢走「图书馆停车场」）
    for p in sorted(places, key=lambda x: -len(x["name"])):
        if p["name"] in raw and len(p["name"]) >= 2:
            return p

    # 反过来：输入是简写（「博文」->「博文楼」）
    if len(raw) >= 2:
        hit = next((p for p in places
                    if re.sub(r"[楼栋]$", "", p["name"]) == raw), None)
        if hit:
            return hit

    # 最后试地标表（菜鸟驿站 / 益禾堂这种只做「途经」的点，也能当起终点）
    lm = next((x for x in load()["landmarks"] if x["name"] == raw), None)
    if lm:
        return {"name": lm["name"], "type": "landmark",
                "lng": lm["lng"], "lat": lm["lat"]}
    return None


def walk_minutes(meters: float) -> int:
    """米 -> 步行分钟（向上取整，宁可说"约 4 分钟"也不说"3 分钟"让人迟到）。"""
    return max(1, math.ceil(meters / WALK_M_PER_MIN))


def bike_minutes(meters: float) -> int:
    """米 -> 骑行分钟（校园里 15 km/h，含上下车与绕行）。"""
    return max(1, math.ceil(meters / 250.0))


# ---------------------------------------------------------------------------
# 「哪个食堂离图书馆最近」：多目标比较
# ---------------------------------------------------------------------------
# ★ 这类问题原来落到文档路，回「学校手册里没有写哪个食堂离图书馆最近」——
#   最让人失望的一种回答：坐标就在手里，路网就在手里，算一下的事，
#   却说"手册没写"。
#
# 键是学生嘴里的说法，值是点位名（不按 type：食堂要含创四小镇，
# 但「食堂」又不该把 7-ELEVEn 算进去）。
CATEGORY = {
    "食堂": ["东区餐厅", "西区餐厅", "六期餐厅", "五期餐厅", "创四小镇"],
    "餐厅": ["东区餐厅", "西区餐厅", "六期餐厅", "五期餐厅", "创四小镇"],
    "吃饭": ["东区餐厅", "西区餐厅", "六期餐厅", "五期餐厅", "创四小镇"],
    "宿舍": ["学生公寓", "西区宿舍", "东区宿舍", "五期宿舍", "六期宿舍"],
    "自习": ["自习中心", "图书馆"],
    "打印": [],                      # 点位表里没有打印店，别硬凑
    "超市": ["7-ELEVEn"],
    "便利店": ["7-ELEVEn"],
    "快递": ["菜鸟驿站"],
    "停车": ["图书馆停车场", "北门停车场", "马尾校区停车场",
             "东区停车场", "西区停车场", "南区停车场"],
    "操场": ["操场"],
    "游泳": ["游泳馆"],
}


def nearest(ref_name: str, cat_word: str, limit: int = 3) -> list:
    """参照点 -> 某类设施里最近的几个（按校内步行米数排序）。

    Returns:
        [{"name", "meters", "minutes"}]；类目认不出或参照点认不出时返回 []。
    """
    names = CATEGORY.get(cat_word)
    if not names:
        return []
    ref = resolve_place(ref_name)
    if not ref:
        return []

    out = []
    for name in names:
        if name == ref["name"]:
            continue
        p = next((x for x in load()["places"] if x["name"] == name), None)
        if not p:
            continue
        r = plan_route([ref["lng"], ref["lat"]], [p["lng"], p["lat"]])
        if not r:
            continue
        out.append({"name": name, "meters": r["meters"],
                    "minutes": walk_minutes(r["meters"])})
    out.sort(key=lambda x: x["meters"])
    return out[:limit]
