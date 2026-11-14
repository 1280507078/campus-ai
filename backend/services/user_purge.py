"""注销账号时的**全表**清除：把这个账号在所有表里的行删干净，并逐表复核。

## 为什么单独抽一个服务

手写「要删哪几张表」的清单不可靠：每加一张带 `user_id` 的表就多一个漏掉的机会，
而漏掉的表会留下隐私数据 —— 例如 `feedback` 的正文可能含学号、宿舍号，
账号注销后仍在库里、管理后台仍能看到。

因此按 ORM 注册表**自动发现**所有带 `user_id` 列的模型：
  · 新增表不用改注销代码，天然被覆盖；
  · 删完**逐表 count 复核**，任何一张表还有残留就整体回滚并抛错 ——
    宁可注销失败让用户重试，也不能留下「账号没了、数据还在」。

## 顺序

向量记忆（Qdrant）→ 各业务表 → users 行，全部成功后一次 commit。
向量删除失败时**不动 SQLite**：账号还在，用户可以稍后重试；反过来先删了
SQLite 就再也找不到该删哪批向量了（users.id 会被复用）。
"""
from __future__ import annotations

import logging

from database import Base
from models.orm import User

logger = logging.getLogger(__name__)


class PurgeIncomplete(RuntimeError):
    """清除未完成：left 里是仍残留的表名 -> 条数（`vectors` 表示向量库）。"""

    def __init__(self, left: dict, message: str = "账号数据未清理干净"):
        self.left = dict(left or {})
        super().__init__(message)


def user_models() -> list:
    """所有带 `user_id` 列的 ORM 模型（按表名排序，不含 User 自己）。

    ★ 用反射（`Base.registry.mappers`）而不是手写清单：新表自动纳入，
      不会再出现「加了表、忘了加注销」这种隐私漏洞。
    """
    out = []
    for mapper in Base.registry.mappers:
        cls = mapper.class_
        if cls is User:
            continue
        if getattr(cls, "user_id", None) is not None:
            out.append(cls)
    return sorted(out, key=lambda m: m.__tablename__)


def residue_report(db, user_id: int) -> dict:
    """这个账号在各表还剩多少行（0 = 干净）。给注销复核与测试用。"""
    uid = int(user_id)
    return {m.__tablename__: int(db.query(m).filter(m.user_id == uid).count())
            for m in user_models()}


def purge_account(db, user, vector_purge=None) -> dict:
    """清除一个账号的全部数据；失败则回滚，不做「删一半」。

    参数：
        db            SQLAlchemy Session
        user          已加载的 User 实例（调用方负责先做数据输出）
        vector_purge  可选，`callable(user_id, scope) -> bool`；
                      返回 False 视为向量未清理，直接抛 PurgeIncomplete，
                      **不碰** SQLite（账号仍可用，稍后可重试注销）。

    返回：
        {"uid": int, "deleted": {表名: 删除行数}}

    异常：
        PurgeIncomplete —— 向量未清 / 某表仍有残留（已回滚）
        其它异常       —— 已回滚后原样抛出
    """
    uid = int(user.id)
    scope = (getattr(user, "memory_scope", "") or "").strip()

    if vector_purge is not None:
        if not vector_purge(uid, scope):
            raise PurgeIncomplete({"vectors": -1}, "云端记忆未清理，账号未注销")

    deleted: dict = {}
    try:
        for model in user_models():
            n = (db.query(model)
                   .filter(model.user_id == uid)
                   .delete(synchronize_session=False))
            deleted[model.__tablename__] = int(n or 0)

        db.flush()
        left = {name: n for name, n in residue_report(db, uid).items() if n}
        if left:
            db.rollback()
            raise PurgeIncomplete(left, "账号数据仍有残留，已回滚")

        db.delete(user)
        db.commit()
    except PurgeIncomplete:
        raise
    except Exception:
        db.rollback()
        raise

    logger.info("账号 uid=%s 已清除：%s", uid, deleted)
    return {"uid": uid, "deleted": deleted}
