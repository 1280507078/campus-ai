#!/usr/bin/env python3
"""天气缓存的契约测试（不联网）。

跑法：python tools/test_amap_cache.py

## 为什么天气要缓存，以及为什么必须测

高德实况天气本身 20~40 分钟才更新一次，而它按**每秒并发**（CUQPS）限流：
首页卡片和对话各打一次，冷启动时两路同时进来就是 4 个并发请求，
超过阈值直接返回 `infocode=10021` —— 用户看到「天气查不到」，
其实只是自己点得快了点。

缓存本身只有十几行，但有两个坑踩进去不会报错、只会静默变差：
  1. **把失败也缓存了** —— 接口抖一下，之后 10 分钟一直说查不到；
  2. **并发没合并** —— 两个请求同时冷启动，缓存写了两次，外部请求也打了两次。
这两条都在下面钉了断言。
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
_TMP_DB = Path(tempfile.gettempdir()) / "campus_ai_amap_test.db"
os.environ.setdefault("DATABASE_URL", "sqlite:///" + _TMP_DB.as_posix())
sys.path.insert(0, str(BACKEND))

from services import amap                                   # noqa: E402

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


async def main() -> int:
    # 打桩：不联网，只数调用次数
    calls = {"n": 0}
    payload = {"weather": "晴", "temperature": "21", "city": "福州", "forecast": []}

    async def fake_ok(adcode):
        calls["n"] += 1
        await asyncio.sleep(0.05)          # 模拟网络耗时，给并发合并留出窗口
        return dict(payload)

    amap._fetch_weather = fake_ok
    amap.WEATHER_TTL = 600.0
    amap.is_configured = lambda: True

    print("\n== 1. 命中缓存 ==")
    amap.clear_weather_cache()
    r1 = await amap.amap_weather("350100")
    r2 = await amap.amap_weather("350100")
    check("第一次返回数据", r1.get("weather") == "晴")
    check("第二次同城市不再请求外部", calls["n"] == 1, f"调用 {calls['n']} 次")
    check("两次内容一致", r1 == r2)
    r3 = await amap.amap_weather("110101")
    check("换个城市要单独请求", calls["n"] == 2, f"调用 {calls['n']} 次")

    print("\n== 2. 并发合并（single-flight）==")
    amap.clear_weather_cache()
    calls["n"] = 0
    got = await asyncio.gather(*[amap.amap_weather("350100") for _ in range(5)])
    check("5 个并发只打 1 次外部请求", calls["n"] == 1, f"调用 {calls['n']} 次")
    check("5 个都拿到数据", all(g.get("weather") == "晴" for g in got))

    print("\n== 3. 失败不缓存 ==")
    amap.clear_weather_cache()
    calls["n"] = 0

    async def fake_fail(adcode):
        calls["n"] += 1
        return {}

    amap._fetch_weather = fake_fail
    e1 = await amap.amap_weather("350100")
    e2 = await amap.amap_weather("350100")
    check("失败返回空 dict", e1 == {} and e2 == {})
    check("★ 失败不进缓存（第二次仍会重试）", calls["n"] == 2, f"调用 {calls['n']} 次")

    print("\n== 4. TTL 过期后重取 ==")
    amap.clear_weather_cache()
    calls["n"] = 0
    amap._fetch_weather = fake_ok
    amap.WEATHER_TTL = 0.2
    await amap.amap_weather("350100")
    check("首次请求", calls["n"] == 1, f"调用 {calls['n']} 次")
    time.sleep(0.25)
    await amap.amap_weather("350100")
    check("★ 过期后重新请求", calls["n"] == 2, f"调用 {calls['n']} 次")
    amap.WEATHER_TTL = 600.0

    print("\n== 5. 未配置 Key 时不请求 ==")
    amap.clear_weather_cache()
    calls["n"] = 0
    amap.is_configured = lambda: False
    r = await amap.amap_weather("350100")
    check("未配置返回空", r == {})
    check("未配置不发请求", calls["n"] == 0)

    print("\n" + "=" * 60)
    print(f"  结论: {_passed} 通过 / {_failed} 失败")
    print("=" * 60 + "\n")
    return 1 if _failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
