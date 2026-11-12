"""食堂档口（参考数据，公开只读）。

为什么接口**不需要登录**：食堂有什么档口是公开信息，和 /api/map 的天气、步行路径一样，
两个接口都不挂登录依赖。⚠️ 注意区分：**页面**是要登录的 —— common.js 里有个全站门禁
（guardGate），除登录页/扫码确认页外的所有页面都要求 token。所以「接口公开」不等于
「未登录能看页面」，这里只是不给只读参考数据再加一道接口级门槛。

数据结构是两层的 —— **食堂 → 档口**。楼层只对东区餐厅有意义（floors=7），
其余餐厅 floors=1，前端的楼层分组只在该食堂 floors > 1 时才出现。

数据来源：backend/data/canteens.json，由 seed.seed_canteens() 在启动时写入
canteens / stalls 两张表（改 JSON → 重启 → 生效）。
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from database import get_db
from models.orm import Canteen, Stall
from models.schemas import CanteenBrief, CanteenDetailOut, CanteenListOut, StallOut

router = APIRouter()


@router.get("/list", response_model=CanteenListOut)
def list_canteens(db: Session = Depends(get_db)):
    """食堂清单 + 各自的档口数（页面第一屏的「选食堂」用）。"""
    rows = db.query(Canteen).order_by(Canteen.order_no, Canteen.id).all()
    # 档口数一次性 group by 拿回来，不在循环里逐个 count（N+1 查询）
    counts = dict(
        db.query(Stall.canteen_id, func.count(Stall.id))
        .group_by(Stall.canteen_id).all()
    )
    # 封面与前三个档口名：按同一套排序（楼层 → 自定义序 → id）取前三条，
    # 保证列表上看到的照片就是「进去第一眼看到的那几家」。
    covers: dict = {}
    top: dict = {}
    for cid, name, photo in (
        db.query(Stall.canteen_id, Stall.name, Stall.photo)
        .order_by(Stall.canteen_id, Stall.floor, Stall.order_no, Stall.id)
        .all()
    ):
        if photo and len(covers.get(cid, [])) < 3:
            covers.setdefault(cid, []).append(photo)
        names = top.setdefault(cid, [])
        if len(names) < 3:
            names.append(name)

    return CanteenListOut(canteens=[
        CanteenBrief(
            key=c.key, name=c.name, short=c.short or "",
            floors=c.floors or 1, note=c.note or "",
            stallCount=int(counts.get(c.id, 0)),
            covers=covers.get(c.id, []),
            top=top.get(c.id, []),
        )
        for c in rows
    ])


@router.get("/{key}", response_model=CanteenDetailOut)
def canteen_detail(key: str, db: Session = Depends(get_db)):
    """某个食堂的档口列表（扁平返回，按 楼层 → 自定义序 → id 排好序）。

    排序在后端做：前端只负责「floors > 1 时按 floor 分组」，
    这样分组逻辑与排序规则各待一处，不会两边各排一遍还排得不一样。
    """
    c = db.query(Canteen).filter(Canteen.key == key).one_or_none()
    if c is None:
        raise HTTPException(status_code=404, detail="没有这个食堂")
    stalls = (
        db.query(Stall)
        .filter(Stall.canteen_id == c.id)
        .order_by(Stall.floor, Stall.order_no, Stall.id)
        .all()
    )
    return CanteenDetailOut(
        key=c.key, name=c.name, short=c.short or "",
        floors=c.floors or 1, note=c.note or "",
        stalls=[
            StallOut(id=s.id, floor=s.floor or 1, name=s.name, hours=s.hours or "",
                     price=s.price, signature=s.signature or "",
                     photo=s.photo or "", note=s.note or "")
            for s in stalls
        ],
    )
