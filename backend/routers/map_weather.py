"""天气地图导航：天气提示 + 路径规划。

天气提示的生成策略：
  1. 有高德数据 -> **规则**拼出一句出行建议（不再交给模型，见 `_rule_based_tip`）
  2. 没有高德数据 -> 返回固定占位文案，页面不空白

路径规划同理：配置了高德 Key 就返回真实步行路线，否则返回空结构。
"""
import logging
import re

from fastapi import APIRouter, HTTPException, Request

from models.schemas import NavIn
from services.amap import (
    amap_weather,
    amap_walking_route,
    is_configured as amap_ready,
)
from services.rate_limit import allow as _rate_allow

logger = logging.getLogger(__name__)
router = APIRouter()

PLACEHOLDER_TIP = "暂时拿不到实时天气，出门前记得看一眼窗外，按需增减衣物。"

# 需要提醒带伞的天气现象关键字
RAIN_WORDS = ("雨", "雪", "雷", "阵雨", "暴雨", "大雨", "中雨", "小雨", "冻雨", "冰雹")


def _client_ip(request: Request) -> str:
    """取调用方 IP。网关后取 X-Forwarded-For 的第一段，本机直连就用 client.host。

    ⚠️ 这两个接口是**公开的**（没挂登录依赖，天气条要能匿名显示），所以限流只能
       按 IP。XFF 可以伪造，但伪造的代价是「换一个 key 继续刷」——比完全不限流
       强得多，而且真正的高德额度闸在服务端缓存（同一个 adcode 5 分钟只打一次）。
    """
    xff = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if xff:
        return xff
    return request.client.host if request.client else "unknown"


def _rainy(text: str) -> bool:
    return any(w in (text or "") for w in RAIN_WORDS)


def _int_or_none(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _wear_line(high, low) -> str:
    """按今天的气温给一句穿衣建议；拿不到温度就不说。"""
    if high is not None and high >= 32:
        return "白天偏热，注意防晒补水。"
    if low is not None and low <= 5:
        return "气温低，注意保暖。"
    if high is not None and low is not None and high - low >= 9:
        return "早晚温差大，带件外套。"
    t = high if high is not None else low
    if t is None:
        return ""
    if t >= 26:
        return "白天暖和，穿短袖就行。"
    if t >= 18:
        return "穿轻薄长袖就行。"
    return "出门加件外套。"


def _rule_based_tip(live: dict) -> str:
    """把实况 + 今日预报拼成一句**不与实况矛盾**的建议。

    ★ 2026-11-17：这句话原来交给模型写，于是出现过
      「福州市 晴 22℃ · 今天阴天，带伞防小雨」——
      左边是**实况**（19:02 晴），右边是**今日预报**（白天阴、夜间小雨）。
      模型把预报当成「今天」直接说了出来，用户第一反应是「今天到底是阴是晴」。
      这里改成规则，守住一条：**说现在只用实况，说之后必带时间词**
      （「夜里」「晚归」），两句话永远不在同一个时间点上打架。
    """
    now_w = (live.get("weather") or "").strip()
    fc = live.get("forecast") or []
    today = fc[0] if fc else {}
    night_w = (today.get("nightweather") or "").strip()

    if _rainy(now_w):
        head = "正在下%s，出门记得带伞。" % ("雪" if "雪" in now_w else "雨")
    elif _rainy(night_w):
        # 实况没说时间，就必须把「夜里」写在句子里，否则读者会以为说的是此刻。
        # 也不再说「现在晴」：左边那颗 badge 已经写着「晴 22℃」，重复一遍是废话。
        head = "夜里转%s，晚归带把伞。" % night_w
    else:
        head = "今天不用带伞。"

    # 已经在说伞的那句里，不再追加穿衣建议 —— 一行字超过 34 个字在手机上是两行
    wear = "" if _rainy(now_w) or _rainy(night_w) else _wear_line(
        _int_or_none(today.get("daytemp")), _int_or_none(today.get("nighttemp"))
    )
    return head + wear


@router.get("/weather")
async def weather(request: Request, city_adcode: str = "350100"):
    """查询天气并给出一句出行提示。

    Args:
        city_adcode: 城市 adcode，默认福州（阳光学院所在地）。
    """
    # 公开接口必须限流：一次请求 = 两次高德调用，
    #   刷满当日额度后全校的天气都会退化成占位文案。
    if not _rate_allow(f"weather:{_client_ip(request)}", limit=30, window_sec=60):
        raise HTTPException(status_code=429, detail="查得太频繁了，一分钟后再试")
    if not re.fullmatch(r"\d{6}", (city_adcode or "").strip()):
        raise HTTPException(status_code=400,
                            detail="city_adcode 要 6 位数字，比如福州是 350100")
    live = await amap_weather(city_adcode)

    if not live:
        return {
            "raw": {},
            "tip": PLACEHOLDER_TIP,
            "source": "placeholder",
            "configured": amap_ready(),
        }

    return {
        "raw": live,
        "tip": _rule_based_tip(live),
        "source": "rule",
        "configured": True,
    }


@router.post("/route")
async def route(data: NavIn, request: Request):
    """步行路径规划。未配置高德 Key 时返回空结构。"""
    if not _rate_allow(f"route:{_client_ip(request)}", limit=30, window_sec=60):
        raise HTTPException(status_code=429, detail="查得太频繁了，一分钟后再试")
    raw = await amap_walking_route(data.origin, data.destination)
    return {"raw": raw, "configured": amap_ready()}
