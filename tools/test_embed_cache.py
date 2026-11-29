# -*- coding: utf-8 -*-
"""查询向量缓存的守卫：同一句话不打两次上游，并发只放一个请求。

不需要网络：把 `_embed_remote` 换成一个计数桩，直接看它被调了几次。
覆盖：
  ① 命中缓存不再请求；
  ② 8 个并发问同一句 → 只请求一次（单航班）；
  ③ 批量里部分命中 → 只把没命中的发出去；
  ④ 失败不缓存（下次还会重试）；
  ⑤ 过期后重新请求；
  ⑥ 缓存有上限，不会无限长。
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "backend"))

from services import glm  # noqa: E402

passed = failed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        failed += 1
        print(f"  [FAIL] {name}" + (f"  {detail}" if detail else ""))


def _reset():
    glm._embed_cache.clear()
    glm._embed_locks.clear()
    glm._embed_down_until = 0.0
    glm._embed_probe_until = 0.0


def _stub(calls, dim=4, ret=None, delay=0.0):
    async def f(texts, timeout):
        calls.append(list(texts))
        if delay:
            await asyncio.sleep(delay)
        if ret is not None:
            return ret(texts)
        return [[0.1] * dim for _ in texts]
    return f


glm.is_configured = lambda: True       # 测试里不读 .env

print("[1] 命中缓存")
_reset()
_calls = []
glm._embed_remote = _stub(_calls)
_v1 = asyncio.run(glm.glm_embed(["图书馆几点开门"]))
_v2 = asyncio.run(glm.glm_embed(["图书馆几点开门"]))
check("第一次请求上游", len(_calls) == 1, str(len(_calls)))
check("第二次命中缓存，不再请求", len(_calls) == 1, str(len(_calls)))
check("两次结果一致", _v1 == _v2 and len(_v1[0]) == 4)

print("[2] 并发单航班")
_reset()
_calls = []
glm._embed_remote = _stub(_calls, delay=0.05)


async def _burst():
    return await asyncio.gather(*[glm.glm_embed(["同一句话"]) for _ in range(8)])


_res = asyncio.run(_burst())
check("8 个并发只请求一次", len(_calls) == 1, str(len(_calls)))
check("8 个都拿到结果", all(r and len(r[0]) == 4 for r in _res))

print("[3] 批量部分命中")
_reset()
_calls = []
glm._embed_remote = _stub(_calls)
asyncio.run(glm.glm_embed(["已缓存的一句"]))
_calls.clear()
_out = asyncio.run(glm.glm_embed(["已缓存的一句", "新的一句"]))
check("只把没命中的发出去", _calls and _calls[0] == ["新的一句"], str(_calls))
check("两条都返回", _out and all(len(v) == 4 for v in _out), str(len(_out or [])))

print("[4] 失败不缓存")
_reset()
_calls = []
glm._embed_remote = _stub(_calls, ret=lambda texts: [])
_r1 = asyncio.run(glm.glm_embed(["会失败的一句"]))
check("失败返回空", _r1 == [])
glm._embed_remote = _stub(_calls)
_r2 = asyncio.run(glm.glm_embed(["会失败的一句"]))
check("下一次仍会重试（失败没进缓存）", len(_calls) == 2 and _r2, str(len(_calls)))

print("[5] 过期与上限")
_reset()
glm._embed_cache["旧的一句"] = (time.monotonic() - glm._EMBED_TTL - 1, [0.2] * 4)
_calls = []
glm._embed_remote = _stub(_calls)
asyncio.run(glm.glm_embed(["旧的一句"]))
check("过期后重新请求", len(_calls) == 1, str(len(_calls)))

_reset()
_calls = []
glm._embed_remote = _stub(_calls)
asyncio.run(glm.glm_embed([f"第{i}句" for i in range(300)]))
check("缓存不超过上限", len(glm._embed_cache) <= glm._EMBED_MAX,
      f"{len(glm._embed_cache)}/{glm._EMBED_MAX}")

print("[6] 维度一致性")
_reset()
_calls = []
_seq = {"n": 0}


def _mixed(texts):
    _seq["n"] += 1
    return [[0.1] * (4 if _seq["n"] == 1 else 5) for _ in texts]


glm._embed_remote = _stub(_calls, ret=_mixed)
asyncio.run(glm.glm_embed(["第一句"]))
_out2 = asyncio.run(glm.glm_embed(["第一句", "第二句"]))
check("维度不一致时整批丢弃", _out2 == [], str(_out2)[:40])
check("并清空缓存（不把两种维度混着用）", len(glm._embed_cache) == 0,
      str(len(glm._embed_cache)))

print(f"\n结论：{passed} 通过，{failed} 失败")
sys.exit(0 if failed == 0 else 1)
