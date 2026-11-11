"""轻量限流（内存级固定窗口）。

给「烧钱 / 烧资源」的接口加一道闸：AI 伴学一次要调 1~3 次模型，
截图识别要调视觉模型。没有闸的话，一个循环脚本几分钟就能把额度刷完 ——
真实遇到过「配额怎么这么快超限」，大多是这种重复请求。

进程内 dict 实现，重启即清空。对单机部署够用，零依赖、不碰数据库。
多实例部署时每个实例各算一份，严格程度会打折，但不会失效。

用法：
    from services.rate_limit import allow

    if not allow(f"plan:{user.id}", limit=20, window_sec=60):
        raise HTTPException(status_code=429, detail="操作太频繁，请稍后再试")
"""
import time

# key -> {"start": 窗口起始时间戳, "count": 计数}
_windows: dict[str, dict] = {}

# 超过这个键数就顺手清一遍过期窗口。不清的话，每个访客都会留下
# 两三个键，长期运行会缓慢涨内存（演示站不明显，常驻几个月就看得见了）。
_PRUNE_AT = 512


def _prune(now: float, window_sec: int) -> None:
    dead = [k for k, w in _windows.items() if now - w["start"] >= window_sec]
    for k in dead:
        _windows.pop(k, None)


def allow(key: str, limit: int, window_sec: int) -> bool:
    """固定窗口限流：窗口内调用不超过 limit 次则放行并计数。

    Returns:
        True = 放行；False = 已达上限，调用方应返回 429。
    """
    now = time.time()
    w = _windows.get(key)
    if w is None or now - w["start"] >= window_sec:
        if len(_windows) >= _PRUNE_AT:
            _prune(now, window_sec)
        _windows[key] = {"start": now, "count": 1}
        return True
    if w["count"] >= limit:
        return False
    w["count"] += 1
    return True


def reset() -> None:
    """清空所有窗口。测试用：一个用例里的请求不该影响下一个。"""
    _windows.clear()
