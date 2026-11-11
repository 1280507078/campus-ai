#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""从两个前端 JS 文件抽取校园数据，生成后端用的 campus_graph.json。

为什么要抽一份给后端：
    后端要回答「从知行楼到博文楼多远」，但校内小路高德算不了（只认市政道路），
    真实米数在 `frontend/js/campus-graph.js` 的自建路网里。把它搬一份到后端，
    对话里报的米数就和地图页画的那条线**是同一个数**。

为什么是「生成」而不是手抄：
    坐标改一次就要同步两处，迟早对不上。这里以 JS 为唯一源，
    `backend/data/campus_graph.json` 只是派生物；`tools/test_campus_route.py`
    会重新解析一遍与它比对，不一致直接测试失败。

解析方式：纯正则（不跑 node）。两个文件的数据段都是规整的字面量，
认不出来会当场报错，不会静默生成半份数据 —— 交付包和环境里也不需要 node。

用法：
    python tools/gen_campus_data.py            # 重新生成
    python tools/gen_campus_data.py --check    # 只比对，不写（测试用）
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GRAPH_JS = ROOT / "frontend" / "js" / "campus-graph.js"
CAMPUS_JS = ROOT / "frontend" / "js" / "campus.js"
OUT = ROOT / "backend" / "data" / "campus_graph.json"


def _slice(text: str, start_marker: str, end_marker: str, what: str) -> str:
    """截取 [start_marker, end_marker) 之间的文本。找不到就报错，不猜。"""
    i = text.find(start_marker)
    if i < 0:
        raise SystemExit(f"解析失败：{what} 里找不到 {start_marker!r}")
    j = text.find(end_marker, i + len(start_marker))
    if j < 0:
        raise SystemExit(f"解析失败：{what} 里找不到结束标记 {end_marker!r}")
    return text[i:j]


RE_NODE = re.compile(
    r'(\w+)\s*:\s*\{\s*lng:\s*([\d.]+)\s*,\s*lat:\s*([\d.]+)'
    r'(?:\s*,\s*name:\s*"([^"]*)")?\s*\}')
RE_EDGE_ID = re.compile(r'"(\w+)"')
RE_POINT = re.compile(r'\[\s*([\d.]+)\s*,\s*([\d.]+)\s*\]')
RE_LANDMARK = re.compile(
    r'\{\s*name:\s*"([^"]*)"\s*,\s*lng:\s*([\d.]+)\s*,\s*lat:\s*([\d.]+)\s*\}')
RE_PLACE = re.compile(
    r'\{\s*name:\s*"([^"]*)"\s*,\s*type:\s*"([^"]*)"\s*,'
    r'\s*lng:\s*([\d.]+)\s*,\s*lat:\s*([\d.]+)\s*\}')
RE_BUILDING = re.compile(
    r'\{\s*name:\s*"([^"]*)"\s*,\s*region:\s*"([^"]*)"\s*,'
    r'\s*lng:\s*([\d.]+)\s*,\s*lat:\s*([\d.]+)\s*\}')


def build() -> dict:
    gjs = GRAPH_JS.read_text(encoding="utf-8")
    cjs = CAMPUS_JS.read_text(encoding="utf-8")

    graph_src = _slice(gjs, "const CAMPUS_GRAPH = {", "const CAMPUS_LANDMARKS", "campus-graph.js")
    node_part = _slice(graph_src, "nodes: {", "edges: [", "CAMPUS_GRAPH")
    edge_part = graph_src[graph_src.index("edges: ["):]

    nodes, names = {}, {}
    for nid, lng, lat, name in RE_NODE.findall(node_part):
        nodes[nid] = [float(lng), float(lat)]
        if name:
            names[nid] = name
    if len(nodes) < 50:
        raise SystemExit(f"解析异常：只认出 {len(nodes)} 个路网节点，明显偏少")

    # 边是「一条一行」的：先按行切，再取每行前两个 id 与全部折线点。
    # ★ 不要用一个正则吞整条边 —— 折线点本身带方括号，非贪婪会在
    #   `[119.44, 26.00]` 的第一个 `]` 处截断，认出来的点永远少一个。
    edges = []
    edge_body = edge_part[edge_part.index("edges: [") + len("edges: ["):]
    for line in edge_body.splitlines():
        line = line.strip().rstrip(",")
        if not line.startswith("["):
            continue
        ids = RE_EDGE_ID.findall(line)
        if len(ids) < 2:
            raise SystemExit(f"解析异常：这一行认不出两个端点 —— {line[:60]}")
        a, b = ids[0], ids[1]
        if a not in nodes or b not in nodes:
            raise SystemExit(f"解析异常：边 {a}-{b} 的端点不在节点表里")
        item = [a, b]
        pts = [[float(x), float(y)] for x, y in RE_POINT.findall(line)]
        if pts:
            item.append(pts)
        edges.append(item)
    if len(edges) < 100:
        raise SystemExit(f"解析异常：只认出 {len(edges)} 条边，明显偏少")

    lm_src = _slice(gjs, "const CAMPUS_LANDMARKS = [", "const LANDMARK_TOL", "campus-graph.js")
    landmarks = [{"name": n, "lng": float(x), "lat": float(y)}
                 for n, x, y in RE_LANDMARK.findall(lm_src)]
    if len(landmarks) < 10:
        raise SystemExit(f"解析异常：只认出 {len(landmarks)} 个地标")

    places = []
    for n, _region, x, y in RE_BUILDING.findall(cjs):
        places.append({"name": n, "type": "teaching",
                       "lng": float(x), "lat": float(y)})
    places_src = _slice(cjs, "const CAMPUS_PLACES = [", "const PLACE_TYPES", "campus.js")
    seen = {p["name"] for p in places}
    for n, t, x, y in RE_PLACE.findall(places_src):
        if n in seen:
            continue
        seen.add(n)
        places.append({"name": n, "type": t, "lng": float(x), "lat": float(y)})
    if len(places) < 30:
        raise SystemExit(f"解析异常：只认出 {len(places)} 个点位")

    return {
        "_note": "由 tools/gen_campus_data.py 生成，勿手改；源在 frontend/js/campus-graph.js 与 campus.js",
        "nodes": nodes,
        "node_names": names,
        "edges": edges,
        "landmarks": landmarks,
        "places": places,
    }


def dumps(data: dict) -> str:
    """稳定的序列化格式：节点一行一个，边一行一条，方便 diff。"""
    lines = ["{"]
    lines.append(f'  "_note": {json.dumps(data["_note"], ensure_ascii=False)},')
    lines.append('  "nodes": {')
    ids = sorted(data["nodes"], key=lambda s: (len(s), s))
    for i, nid in enumerate(ids):
        lng, lat = data["nodes"][nid]
        comma = "," if i < len(ids) - 1 else ""
        lines.append(f'    "{nid}": [{lng}, {lat}]{comma}')
    lines.append("  },")
    lines.append('  "node_names": '
                 + json.dumps(data["node_names"], ensure_ascii=False) + ",")
    lines.append('  "edges": [')
    for i, e in enumerate(data["edges"]):
        comma = "," if i < len(data["edges"]) - 1 else ""
        lines.append("    " + json.dumps(e) + comma)
    lines.append("  ],")
    lines.append('  "landmarks": [')
    for i, lm in enumerate(data["landmarks"]):
        comma = "," if i < len(data["landmarks"]) - 1 else ""
        lines.append("    " + json.dumps(lm, ensure_ascii=False) + comma)
    lines.append("  ],")
    lines.append('  "places": [')
    for i, p in enumerate(data["places"]):
        comma = "," if i < len(data["places"]) - 1 else ""
        lines.append("    " + json.dumps(p, ensure_ascii=False) + comma)
    lines.append("  ]")
    lines.append("}")
    return "\n".join(lines) + "\n"


def main() -> int:
    data = build()
    text = dumps(data)
    check = "--check" in sys.argv

    if check:
        if not OUT.exists():
            print(f"[FAIL] 缺少 {OUT.relative_to(ROOT)}，先跑 python tools/gen_campus_data.py")
            return 1
        old = OUT.read_text(encoding="utf-8")
        if old != text:
            print("[FAIL] backend/data/campus_graph.json 与前端 JS 不一致，"
                  "跑 python tools/gen_campus_data.py 重新生成")
            return 1
        print(f"[ OK ] campus_graph.json 与前端一致"
              f"（{len(data['nodes'])} 节点 / {len(data['edges'])} 边 / "
              f"{len(data['places'])} 点位）")
        return 0

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(f"[ OK ] 写入 {OUT.relative_to(ROOT)}："
          f"{len(data['nodes'])} 节点 / {len(data['edges'])} 边 / "
          f"{len(data['landmarks'])} 地标 / {len(data['places'])} 点位")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
