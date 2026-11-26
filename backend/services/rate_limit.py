"""轻量限流（内存级固定窗口）。

给「烧钱 / 烧资源」的接口加一道闸：学业规划一次要调 1~3 次模型，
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

# key -> {"start": 窗口起始时间戳, "count": 计数, "win": 这个键自己的窗口长度}
# 必须记 "win"：不同接口的窗口差别很大（60 秒 / 10 分钟 / 24 小时），
#   清理时不能用「本次请求的窗口」去衡量别人（见 _prune）。
_windows: dict[str, dict] = {}

# 键数超过该值时清理过期窗口。否则每个访客会留下两三个键，
# 长期运行将导致内存持续增长。
_PRUNE_AT = 512


def _prune(now: float) -> None:
    """清掉**各自**已经过期的键。

    ★ 原来用调用方传进来的 `window_sec` 判断所有键。后果：任一 60 秒窗口的接口
      （失物招领、情绪对话）只要键数凑到 512，就会把「这个邮箱一天 10 封」
      「这个 IP 一小时 10 次」这类长窗口计数一起清空 —— 刷邮箱验证码的闸被绕开
      。现在按每个键自己的窗口算。
    """
    dead = [k for k, w in _windows.items()
            if now - w["start"] >= int(w.get("win") or 60)]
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
            _prune(now)
        _windows[key] = {"start": now, "count": 1, "win": int(window_sec)}
        return True
    if w["count"] >= limit:
        return False
    w["count"] += 1
    return True


def refund(key: str) -> None:
    """撤销一次计数：这次操作**最终没做成**（发信失败、上游报错），不该占额度。

    ★ 2026-11-20 审计：找回密码发信原来「先扣额度再发信」，于是邮件没发出去
      （SMTP 没配 / 网络不通）时，用户点三次就把当天的 10 条额度烧完了，
      再点得到的提示是「这个邮箱今天已经发了 10 条」—— 实际一封都没发出去。
      失败路径上把这一格退回来，提示才和事实一致。

    只退一格、且只退**当前窗口内**的键：窗口已经翻篇时旧的计数本就无效，
    退给它是给新窗口送额度（等于绕过限流）。计数不小于 0。
    """
    w = _windows.get(key)
    if w and int(w.get("count") or 0) > 0:
        w["count"] = int(w["count"]) - 1


def reset() -> None:
    """清空所有窗口。测试用：一个用例里的请求不该影响下一个。"""
    _windows.clear()


def forget_user(user_id: int, username: str = "") -> None:
    """账号注销时清掉这个人的限流窗口。

    ★ 为什么必须清：`users.id` **没有 AUTOINCREMENT**，注销后 id 会被下一个
      注册的人复用（与向量记忆那次是同一个根因）。限流键按 id 存，
      新账号于是继承前一位的计数 —— 实测「刚注册就提示反馈太频繁」。
      影响不大（窗口 60 秒），但账号是新的、提示却在说旧账，用户无法理解。

    ★ 只按 `:{id}` 结尾匹配：所有按用户的键都写成 `功能:{user.id}`，
      冒号能防止 `:12` 误伤 `:112`。登录键按用户名单独清 —— 同名重新注册后
      不该继续背上一轮的失败次数。
    """
    suffix = f":{int(user_id)}"
    name_key = f"login:{(username or '').strip().lower()}"
    dead = [k for k in _windows
            if k.endswith(suffix) or (username and k == name_key)]
    for k in dead:
        _windows.pop(k, None)
