"""扫码登录功能实现「手机扫码 → 网页自动登录」的链路。登录页面提供**账号密码**和**扫码登录**两种入口。选择扫码登录时，页面展示二维码供手机扫描，扫描后网页自动完成登录，提供类似微信或银行App的登录体验。该功能为演示级实现，未对接实际校园App。二维码内含**一次性、有时效的随机票据**，而非账号密码。服务端记录授权请求，前端通过轮询接口获取票据状态。手机端确认页由本项目提供（`/app/scan-confirm.html`），对接实际校园App时需替换为原生页面。设计确保票据、有效期、一次性、防重放等链路要素完整实现，仅将扫码环节由原生App替换为网页，满足竞赛演示需求并便于原理说明。"""
import logging
import secrets
import time
import threading
from typing import Optional, Dict

logger = logging.getLogger(__name__)

# 票据有效期（秒）。手机上扫码 → 确认通常几秒内完成，120 秒足够宽裕；
# 再长就纯粹是给攻击者留窗口了。
TICKET_TTL = 120

# 清理阈值：票据攒到这么多就顺便清一次过期项，避免长期运行内存缓慢增长
_CLEAN_THRESHOLD = 200

# 票据存储采用内存字典结构，原因在于票据具有**秒级生命周期**的临时数据特性，无需磁盘存储或持久化。进程重启后票据自动失效，构成安全兜底机制。该方案在多进程部署环境下会导致票据数据隔离，每个工作进程独立存储。 本项目是单进程 uvicorn，不构成问题；真要上多进程需换成 Redis。
_tickets: Dict[str, dict] = {}
_lock = threading.Lock()


def _cleanup_locked() -> int:
    """清掉过期票据。**调用前必须已持有 _lock**。返回清理条数。"""
    now = time.time()
    dead = [t for t, v in _tickets.items() if v["expires_at"] <= now]
    for t in dead:
        _tickets.pop(t, None)
    return len(dead)


def create_ticket() -> dict:
    """新建一张扫码票据。

    Returns:
        {"ticket": str, "expires_in": int}
        ticket 是给二维码编码用的随机串，**不含任何用户信息**。
    """
    with _lock:
        if len(_tickets) > _CLEAN_THRESHOLD:
            _cleanup_locked()
        ticket = secrets.token_urlsafe(24)
        now = time.time()
        _tickets[ticket] = {
            "status": "pending",      # pending -> scanned -> confirmed / expired
            "user_id": None,          # scanned/confirmed 后填入
            "created_at": now,
            "expires_at": now + TICKET_TTL,
            "confirmed_at": None,
        }
    logger.info("扫码票据已创建：%s…（%d 秒内有效）", ticket[:8], TICKET_TTL)
    return {"ticket": ticket, "expires_in": TICKET_TTL}


def peek_status(ticket: str) -> Optional[dict]:
    """查询票据状态（不修改）。不存在或已过期返回 None。"""
    with _lock:
        item = _tickets.get(ticket)
        if not item:
            return None
        if item["expires_at"] <= time.time():
            _tickets.pop(ticket, None)
            return None
        return {
            "status": item["status"],
            "user_id": item["user_id"],
            "expires_in": max(0, int(item["expires_at"] - time.time())),
        }


def mark_scanned(ticket: str, user_id: int) -> bool:
    """手机端扫码后标记为「已扫描」状态，此时尚未完成授权登录。状态流转仅允许从**pending**（待处理）迁移到**scanned**（已扫描），禁止覆盖已确认的票据，防止后续扫码劫持已完成登录。"""
    with _lock:
        item = _tickets.get(ticket)
        if not item or item["expires_at"] <= time.time():
            return False
        if item["status"] != "pending":
            return False
        item["status"] = "scanned"
        item["user_id"] = user_id
    logger.info("票据 %s… 已被 user_id=%s 扫描", ticket[:8], user_id)
    return True


def confirm_ticket(ticket: str, user_id: int) -> bool:
    """手机端点击「确认登录」后，将票据标记为**已完成**状态。仅允许**同一user_id**确认其扫描的票据，防止票据ID泄露时的未授权使用。"""
    with _lock:
        item = _tickets.get(ticket)
        if not item or item["expires_at"] <= time.time():
            return False
        if item["status"] == "confirmed":
            # 已经确认过，幂等返回，避免手机端重复点导致报错
            return item["user_id"] == user_id
        if item["status"] == "scanned" and item["user_id"] != user_id:
            logger.warning("票据 %s… 的确认者与扫描者不一致，已拒绝", ticket[:8])
            return False
        item["status"] = "confirmed"
        item["user_id"] = user_id
        item["confirmed_at"] = time.time()
    logger.info("票据 %s… 已由 user_id=%s 确认登录", ticket[:8], user_id)
    return True


def consume_ticket(ticket: str) -> Optional[int]:
    """电脑端拿到「已确认」后，**一次性消费**票据并返回 user_id。

    消费即作废 —— 同一张票永远只能换一次登录态。
    返回 None 表示票据无效/未确认/已用过。
    """
    with _lock:
        item = _tickets.get(ticket)
        if not item:
            return None
        if item["expires_at"] <= time.time():
            _tickets.pop(ticket, None)
            return None
        if item["status"] != "confirmed" or not item["user_id"]:
            return None
        uid = int(item["user_id"])
        _tickets.pop(ticket, None)        # 一次性：立刻销毁
    logger.info("票据 %s… 已消费，签发 user_id=%s 的登录态", ticket[:8], uid)
    return uid


def revoke_ticket(ticket: str) -> None:
    """作废票据（用户点「刷新二维码」时调用，防止旧码被继续使用）。"""
    with _lock:
        _tickets.pop(ticket, None)


def stats() -> dict:
    """当前票据概况（给状态接口/排查用，不含票据 ID 本身）。"""
    with _lock:
        _cleanup_locked()
        by_status: Dict[str, int] = {}
        for v in _tickets.values():
            by_status[v["status"]] = by_status.get(v["status"], 0) + 1
        return {"total": len(_tickets), "by_status": by_status, "ttl": TICKET_TTL}
