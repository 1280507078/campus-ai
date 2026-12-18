"""单请求追踪：把一次请求的日志串起来。

## 为什么不用 OpenTelemetry
交付包是解压即用的单机服务，装不了采集端（见 `services/metrics.py` 同一段理由）。
这里只需要一件事：**拿着响应头里的 id，能在日志里找到这条请求的全部输出**。
一个 contextvar + 一个日志过滤器就够了，零依赖。

## 约定
- id 由网关或客户端传 `X-Request-Id`，没有就本地生成 12 位十六进制；
- 只接受 6~32 位的字母数字与 `-`/`_`，其余一律重新生成（防止把换行塞进日志）；
- 响应头一律回写 `X-Request-Id`，前端报障时可以直接带上；
- 流式响应在开始推流时就带这个头，正文里的日志仍属于同一个上下文。
"""
from __future__ import annotations

import contextvars
import re
import uuid

_rid: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")

_OK = re.compile(r"^[A-Za-z0-9_-]{6,32}$")


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def accept(raw: str | None) -> str:
    """校验外部传入的 id；不合格就换一个新的。"""
    s = (raw or "").strip()
    return s if _OK.match(s) else new_id()


def set_id(rid: str):
    return _rid.set(rid)


def reset(token) -> None:
    try:
        _rid.reset(token)
    except Exception:                       # noqa: BLE001 —— 上下文已销毁时忽略
        pass


def get_id() -> str:
    return _rid.get() or "-"


class LogFilter:
    """把当前请求 id 塞进日志记录，Formatter 用 `%(rid)s` 取。"""

    def filter(self, record) -> bool:       # noqa: A003 —— logging 的接口名
        record.rid = get_id()
        return True
