"""高德 Web 服务封装：天气、地理编码、路径规划。

设计要点：
  1. **未配置 key 时自动降级**：返回空结构，由上层走占位文案。
  2. **所有异常都被捕获并降级**：网络不通、key 无效、额度用尽……
     任何情况都不使页面空白。出错时打印日志便于排查。
  3. 高德返回值有个注意点：`status` 是**字符串** "1"/"0"，不是数字。
     且失败时 `info` 里才有原因（如 DAILY_QUERY_OVER_LIMIT）。

未配置 AMAP_WEB_KEY 时，前端地图仍可用（那是 JS API，走前端 config.js），
只是后端的「天气提示」和「路径规划」会走占位。
"""
import asyncio
import logging
import time
from typing import Optional

import httpx

from config import settings

logger = logging.getLogger(__name__)

BASE = "https://restapi.amap.com/v3"
TIMEOUT = 10.0

# 天气缓存：高德实况接口给的是「最近一次观测」，本身 20~40 分钟才更新一次，
# 每问一句「今天冷吗」都打两次外部请求既慢又白烧并发额度（CUQPS 是每秒并发，
# 超了直接返回 infocode=10021）。10 分钟足够新，也把重复提问压到 0 次请求。
WEATHER_TTL = 600.0
_weather_cache: dict = {}          # adcode -> (monotonic 时间戳, 结果 dict)
_weather_inflight: dict = {}       # adcode -> asyncio.Task，冷启动时合并并发请求


def is_configured() -> bool:
    """是否填了高德 Web 服务 Key。"""
    return bool((settings.AMAP_WEB_KEY or "").strip())


def _check(data: dict, api_name: str) -> bool:
    """高德接口的通用成功判断。status 是字符串 "1" 表示成功。"""
    if str(data.get("status")) == "1":
        return True
    logger.warning(
        "高德 %s 返回失败：info=%s infocode=%s",
        api_name, data.get("info"), data.get("infocode"),
    )
    return False


async def amap_weather(city_adcode: str) -> dict:
    """查询实况天气 + 未来预报（结果按 adcode 缓存 10 分钟）。

    Args:
        city_adcode: 城市 adcode，如福州 "350100"、北京 "110101"。

    Returns:
        实况天气 dict（含 weather/temperature/humidity/winddirection 等），
        外加一个 "forecast" 键放未来 3 天预报列表。
        未配置或失败时返回 {}。

    ★ 缓存只存**成功**结果：接口抖动一次就锁死 10 分钟空数据，
      用户会连问十遍都是「查不到」，比不缓存更糟。
    ★ 并发的第一次请求会合并（single-flight）：页面同时发天气与首页卡片时，
      两路合并后共 2 次请求，不随调用方数量翻倍。
    """
    if not is_configured():
        logger.info("未配置 AMAP_WEB_KEY，天气降级为占位。")
        return {}

    now = time.monotonic()
    hit = _weather_cache.get(city_adcode)
    if hit and now - hit[0] < WEATHER_TTL:
        return hit[1]

    # 已有同一城市的请求在飞：等它，不再打一次
    task = _weather_inflight.get(city_adcode)
    if task is not None:
        try:
            return await asyncio.shield(task)
        except Exception:                       # noqa: BLE001 —— 对方失败就自己重来一次
            pass

    task = asyncio.ensure_future(_fetch_weather(city_adcode))
    _weather_inflight[city_adcode] = task
    try:
        result = await task
    finally:
        _weather_inflight.pop(city_adcode, None)

    if result:
        _weather_cache[city_adcode] = (time.monotonic(), result)
    return result


def clear_weather_cache() -> None:
    """清空天气缓存。测试与「手动刷新」用。"""
    _weather_cache.clear()


async def _fetch_weather(city_adcode: str) -> dict:
    """真正打高德的两个接口。失败返回 {}，不写缓存。"""
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        live: dict = {}
        casts: list = []

        # 实况天气
        try:
            r = await client.get(f"{BASE}/weather/weatherInfo", params={
                "key": settings.AMAP_WEB_KEY,
                "city": city_adcode,
                "extensions": "base",
                "output": "JSON",
            })
            data = r.json()
            if _check(data, "weather(base)") and data.get("lives"):
                live = data["lives"][0]
        except Exception as e:
            logger.warning("高德实况天气调用失败：%s: %s", type(e).__name__, e)

        # 未来预报（失败不影响实况）
        try:
            r = await client.get(f"{BASE}/weather/weatherInfo", params={
                "key": settings.AMAP_WEB_KEY,
                "city": city_adcode,
                "extensions": "all",
                "output": "JSON",
            })
            data = r.json()
            if _check(data, "weather(all)") and data.get("forecasts"):
                casts = data["forecasts"][0].get("casts", []) or []
        except Exception as e:
            logger.warning("高德预报天气调用失败：%s: %s", type(e).__name__, e)

        if not live:
            return {}
        result = dict(live)
        result["forecast"] = casts
        return result


async def amap_geocode(address: str) -> Optional[dict]:
    """地理编码：地址/地标名称 -> 经纬度。

    Returns:
        {"lng": "119.29", "lat": "26.08", "formatted": "..."}；失败返回 None。
    """
    if not is_configured() or not (address or "").strip():
        return None
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            r = await client.get(f"{BASE}/geocode/geo", params={
                "key": settings.AMAP_WEB_KEY,
                "address": address.strip(),
                "output": "JSON",
            })
            data = r.json()
            if not _check(data, "geocode"):
                return None
            geocodes = data.get("geocodes") or []
            if not geocodes:
                logger.info("高德地理编码无结果：%s", address)
                return None
            g = geocodes[0]
            lng, lat = (g.get("location") or ",").split(",")[:2]
            return {"lng": lng, "lat": lat, "formatted": g.get("formatted_address", "")}
    except Exception as e:
        logger.warning("高德地理编码失败：%s: %s", type(e).__name__, e)
        return None


async def amap_walking_route(origin: str, destination: str,
                             city_adcode: str = "350100") -> dict:
    """步行路径规划。

    Args:
        origin: 起点，格式 "lng,lat"
        destination: 终点，格式 "lng,lat"
        city_adcode: 城市编码，高德要求传。

    Returns:
        {"distance": "320", "duration": "300", "steps": [...]}；
        未配置或失败时返回 {}。
    """
    if not is_configured():
        logger.info("未配置 AMAP_WEB_KEY，路径规划降级为占位。")
        return {}
    if not (origin or "").strip() or not (destination or "").strip():
        return {}

    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            r = await client.get(f"{BASE}/direction/walking", params={
                "key": settings.AMAP_WEB_KEY,
                "origin": origin.strip(),
                "destination": destination.strip(),
                "city": city_adcode,
                "output": "JSON",
            })
            data = r.json()
            if not _check(data, "walking"):
                return {}
            paths = data.get("route", {}).get("paths") or []
            if not paths:
                logger.info("高德步行规划无结果：%s -> %s", origin, destination)
                return {}
            p = paths[0]
            steps = [
                {
                    "instruction": s.get("instruction", ""),
                    "road": s.get("road", ""),
                    "distance": s.get("distance", "0"),
                    "duration": s.get("duration", "0"),
                }
                for s in (p.get("steps") or [])
            ]
            return {
                "distance": p.get("distance", "0"),   # 米
                "duration": p.get("duration", "0"),   # 秒
                "steps": steps,
            }
    except Exception as e:
        logger.warning("高德步行规划失败：%s: %s", type(e).__name__, e)
        return {}
