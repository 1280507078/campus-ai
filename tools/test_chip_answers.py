#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
追问气泡「点击后必须能回答」的验证。

执行方式：python tools/test_chip_answers.py

## 文件必要性

胶囊是**单次发送的一句话**。相比空白输入框，胶囊更易出错：用户点击前无法预知
结果，点击后收到「没有『大概要』这个点位」「得先知道从哪走」等错误回答，
比用户自行输入更糟糕，因为这是系统主动提供的无效路径。

实际发生案例：
  · 「大概要走多久？」—— 路线规划因找不到终点而返回「校内路网中无『大概要』这个点位」；
  · 「东区餐厅怎么走？」—— 因起点留空触发定位，定位失败后反问「得先知道从哪走」。

因此此处将**所有**胶囊问句抽取，逐条执行真实验证：
  · 落入 quick 路径的 -> 真实调用 `_quick_reply`，答案中不得出现"无法识别/反问"等表述；
  · 落入 plan / docs / local_ask 路径的 -> 记录下来（这些由模型或本地规则回答，无法离线测试）。

天气类不真实调用（需调用高德接口）：仅验证其落入 weather 快速路径。
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"

_TMP_DB = Path(tempfile.gettempdir()) / f"campus_chip_test_{os.getpid()}.db"
if _TMP_DB.exists():
    _TMP_DB.unlink()
os.environ["DATABASE_URL"] = "sqlite:///" + _TMP_DB.as_posix()
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""
sys.path.insert(0, str(ROOT / "backend"))

from database import init_db, get_db                      # noqa: E402
from routers import planner as P                          # noqa: E402
from services.study_agent import quick_kind               # noqa: E402

_passed = 0
_failed: list[str] = []


def check(cond, name, extra: str = "") -> None:
    global _passed
    if cond:
        _passed += 1
        print(f"  [PASS] {name}" + (f"  {extra}" if extra else ""))
    else:
        _failed.append(name)
        print(f"  [FAIL] {name}" + (f"  {extra}" if extra else ""))


# 「点了等于撞墙」的迹象：认不出点位 / 反问起点 / 空回答
_DEAD = (
    "对不上具体点位", "这个点位", "得先知道从哪走", "识别不了",
    "不是校园里的点位", "请从右侧", "换个说法再问",
)
# 这些快路要打外部接口，离线不真调
_SKIP_CALL = {"weather"}


def collect_asks() -> list[str]:
    """把首屏胶囊 + 追问候选池里的话都抽出来（模板里的 `${place}` 用东区餐厅代）。"""
    asks: list[str] = []
    html = (FRONTEND / "plan.html").read_text(encoding="utf-8")
    asks += re.findall(r'data-ask="([^"]+)"', html)

    js = (FRONTEND / "js" / "planner-plan.js").read_text(encoding="utf-8")
    for raw in re.findall(r'chipOf\("([^"]+)"\)', js):
        asks.append(raw)
    # 候选池是数组字面量再 `.map(chipOf)`（`.map` 常换行，`\s*` 必须留着）
    for block in re.findall(r"\[([^\[\]]*?)\]\s*\.map\(chipOf\)", js, re.S):
        asks += re.findall(r'"([^"]+)"', block)
    # 食堂那条是 `pool.push(...)` 动态拼的
    for block in re.findall(r"pool\.push\(([^;]*)\);", js, re.S):
        asks += re.findall(r'"([^"]+)"', block)
        asks += [t.replace("${place}", "东区餐厅")
                 for t in re.findall(r"`([^`]+)`", block)]
    # 其余模板串（`${place}有什么` 之类）
    for raw in re.findall(r"`([^`]*\$\{place\}[^`]*)`", js):
        asks.append(raw.replace("${place}", "东区餐厅"))
    # 去重，保持出现顺序（便于对照）
    seen, out = set(), []
    for a in asks:
        a = a.strip()
        if a and a not in seen:
            seen.add(a)
            out.append(a)
    return out


class _User:
    id = 1


async def main() -> int:
    init_db()
    db = next(get_db())
    asks = collect_asks()

    print(f"\n共抽到 {len(asks)} 条胶囊问句（首屏 + 追问候选池）\n")
    print("=" * 64)
    print("① 每条都要有落点，且快路答案不能是「认不出 / 反问」")
    print("=" * 64)

    quick_checked = 0
    for q in asks:
        kind = quick_kind(q)
        route = P.route_of(q)
        meta = P.small_talk(q)
        if meta:
            # 固定答复（能力清单 / 教务处电话…）：不调模型、不检索，永远答得出
            check(len(meta) > 10 and not any(m in meta for m in _DEAD),
                  f"「{q}」有固定答复（不调模型 / 不检索）", meta.splitlines()[0][:30])
            continue
        if kind and kind not in _SKIP_CALL:
            resp = await P._quick_reply(kind, q, db, _User(), [])
            text = str(getattr(resp, "plan", "") or "")
            dead = next((m for m in _DEAD if m in text), "")
            check(bool(text) and not dead,
                  f"「{q}」落 {kind} 快路，答得出来",
                  dead or text.splitlines()[0][:34])
            quick_checked += 1
        elif kind in _SKIP_CALL:
            check(route == "quick", f"「{q}」落 {kind} 快路（离线不真调）", route)
        else:
            check(route in ("plan", "docs", "local_ask", "explain", "schedule_add"),
                  f"「{q}」落 {route}（由模型 / 本地规则答）", route)

    print()
    print("=" * 64)
    print("② 通用规则：路线类胶囊必须自带起点")
    print("=" * 64)
    # 「X 怎么走」在起点留空时会走定位，拿不到就反问 —— 这条最容易复发
    for q in asks:
        if "怎么走" in q:
            check(q.startswith("从") or "到" in q.split("怎么走")[0],
                  f"「{q}」带了起终点", q)

    print()
    print("=" * 64)
    print(f"③ 覆盖情况：{quick_checked} 条真跑过快路，{len(asks)} 条全部有落点")
    print("=" * 64)
    check(len(asks) >= 20, "胶囊数量够覆盖（首屏 5 + 追问池若干）", str(len(asks)))

    print()
    db.close()
    if _failed:
        print(f"[ FAIL ] {_passed} 通过 / {len(_failed)} 失败")
        for n in _failed:
            print("   - " + n)
        return 1
    print(f"[ OK ] {_passed} 项全部通过")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    finally:
        try:
            _TMP_DB.unlink(missing_ok=True)
        except Exception:
            pass
