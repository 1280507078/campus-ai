"""失物招领：用户发布 / 查看「寻物」「拾获」，管理员审核。

## 为什么单独一条线，而不是塞进反馈或待办
反馈是「对产品说的话」，待办是「自己的事」，失物招领是**公共公告板**：
一个人发，所有人看，认领完就关掉。三件事的可见范围完全不同，
塞进任何一边都会让那边的权限口径变形（比如反馈只有本人和管理员能看）。

## 两条路由器
    router /api/lostfound 登录用户：看列表、发一条、看自己发过的
    admin_router /api/admin/lostfound 管理员：看全部（含联系方式）、审核、删
两条都**不是公开接口**：列表里有同学留的联系方式和丢失地点，
不登录不该能翻。管理员路由在 main.py 里单独挂，权限只由 get_admin_user 决定。

## 审核
「发布的会先到管理员那审核，通过后才会在公告里显示」。
所以：
  · 用户发的启事一律 `review_status="pending"`（未审核），**不进公共公告板**；
  · 公告板接口只返回 `approved`（已审核）；
  · 发布者能在 `/api/lostfound/mine` 看到自己的全部启事与状态；
状态只有两档（pending / approved）。不做「驳回」：管理员要拦一条，直接删掉即可，
多一个「未通过」只会让发布者反复来问「为什么没过」。

## 联系方式为什么默认不下发
`contact` 是失主/拾获人自己留的微信号或手机号。公共列表里恒为空，
只有**发布者本人**和**管理员**拿得到原文（见 `to_out`）。

## 联系方式怎么交接
文案写着「仅本人与管理员可见」，若「管理员牵线」没有实现、`place` 又只是
丢失地点而不是保管点，丢失的人就没有途径联系捡到的人。

所以走**认领申请单**（表 `lost_claims`）：
  1. 看到启事的人点「我要认领」，填一句线索 + **自己的**联系方式；
  2. 发布者在「我的发布」里看到申请，凭线索判断真假；
  3. 点「通过」→ 双方互见联系方式；点「婉拒」→ 申请人不能再申请。

方向是单向的（申请人先交），否则两个人都等着对方先给。
申请人的联系方式只给**这条启事的发布者**看，不会进公告板；
发布者的联系方式只在通过之后发给申请人 —— 见 `to_out(released=...)`。

## 图片
最多 3 张，先走 `POST /api/lostfound/images` 落盘（`backend/uploads/lostfound/`，
UUID 文件名），再把返回的相对 URL 放进发布请求。为什么分两步：
发布是 JSON、上传是 multipart，混成一个请求会让前端要在 `api()` 之外再写一套
错误处理；分开之后上传失败只影响那张图，正文不会跟着丢。
"""
import json
from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi import (APIRouter, Depends, File, HTTPException, Query, Response,
                     UploadFile)
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import get_db
from models.orm import LostClaim, LostItem, User
from models.schemas import (LostClaimIn, LostClaimOut, LostClaimStatusIn,
                            LostItemIn, LostItemOut, LostLookIn, LostLookOut,
                            LostMatchOut, LostRecognizeIn,
                            LostRecognizeOut, LostReviewIn, LostStatusIn)
from routers.auth import get_admin_user, get_current_user
from routers.feedback import iso_utc
from services import lostfound_images as images
from services import lostfound_match as matcher
from services import lostfound_vision
from services.rate_limit import allow as _rate_allow

router = APIRouter(dependencies=[Depends(get_current_user)])
admin_router = APIRouter(dependencies=[Depends(get_admin_user)])

# 两种启事的叫法。**只在这里定义**，前后端都读同一份（前端只做展示映射时
# 也从接口拿 kindLabel，不自己再写一遍中文）。
KINDS = {"lost": "寻物", "found": "拾获"}
REVIEWS = {"pending": "未审核", "approved": "已审核"}
# 认领申请的三种状态。同样只在这里定义：前端拿 statusLabel，不自己译。
CLAIMS = {"applied": "等待确认", "accepted": "已通过", "rejected": "已婉拒"}

TITLE_MIN, TITLE_MAX = 2, 40
DETAIL_MAX = 300
PLACE_MAX = 32
CONTACT_MAX = 64
LIST_MAX = 100
POST_PER_MIN = 6
# 匹配时最多比多少条已审核、还在找的启事。
#   **角标**只比最近 60 条：它是「这里可能有你要找的」的一句提示，
#     不是权威结果 —— 每次翻公告板都做两两比较，成本是平方级的
#     （200 条实测 133ms，60 条约 12ms）。
#   **详情页**（/{id}/matches）用满 200 条：用户点进去了，值得给一次完整结果。
MATCH_POOL = 200
BADGE_POOL = 60
UPLOAD_PER_MIN = 10
# 认领申请：一句话线索 + 自己的联系方式。
# 最少 4 个字 —— 「我的」「是的」这种两字申请让发布者没法判断真假，
# 与其让两边在站内猜，不如发布时就把线索写清楚。
CLAIM_MSG_MIN, CLAIM_MSG_MAX = 4, 200
CLAIM_PER_MIN = 6
CLAIM_MAX = 20          # 一条启事最多收 20 份申请，超过就让发布者先处理


def kind_label(kind: str) -> str:
    return KINDS.get(kind or "", KINDS["lost"])


def review_label(status: str) -> str:
    return REVIEWS.get(status or "", REVIEWS["pending"])


def _clean(text: str, limit: int) -> str:
    """去首尾空白 + 截断。F12 能改 maxlength，真正的边界只能在服务端。"""
    return (text or "").strip()[:limit]


def _row_images(row: LostItem) -> list[str]:
    """把库里的 JSON 串还原成图片 URL 列表（坏数据按空处理，不 500）。"""
    try:
        arr = json.loads(row.images or "[]")
    except (ValueError, TypeError):
        return []
    return [x for x in arr if isinstance(x, str)][:3] if isinstance(arr, list) else []


def claim_label(status: str) -> str:
    return CLAIMS.get(status or "", CLAIMS["applied"])


def to_out(row: LostItem, viewer: User, username: str = "", admin_view: bool = False,
           released: bool = False, my_claim: str = "", my_claim_id: int = 0,
           claim_count: int = 0, handled_count: int = 0, accepted_count: int = 0,
           match_count: int = 0, match_score: float = 0.0) -> LostItemOut:
    """ORM -> 出参。所有入口共用，避免「本人看得到、管理员看不到」这种口径漂移。

    `released` 是**认领通过**：当前用户对这条启事有一份 accepted 的申请，
      这时候发布者的联系方式才放给用户。除本人与管理员外，只有认领通过的人
      拿得到联系方式，公告板才不是死胡同。

    `contactVisible` 是**给前端判断用的**，不是安全边界：
      真正的边界是这里的 `contact` 已经被清空了。
    """
    mine = bool(row.user_id) and int(row.user_id) == int(viewer.id)
    visible = bool(admin_view or mine or released)
    review = row.review_status or "pending"
    return LostItemOut(
        id=int(row.id),
        kind=row.kind or "lost",
        kindLabel=kind_label(row.kind or "lost"),
        title=row.title or "",
        detail=row.detail or "",
        place=row.place or "",
        contact=(row.contact or "") if visible else "",
        contactVisible=visible,
        status=row.status or "open",
        reviewStatus=review,
        reviewLabel=review_label(review),
        images=_row_images(row),
        mine=mine,
        byAdmin=bool(row.by_admin),
        username=username,
        createdAt=iso_utc(row.created_at),
        closedAt=iso_utc(row.closed_at) if row.closed_at else "",
        myClaim=my_claim or "",
        myClaimId=int(my_claim_id or 0),
        claimCount=int(claim_count or 0),
        handledCount=int(handled_count or 0),
        acceptedCount=int(accepted_count or 0),
        matchCount=int(match_count or 0),
        matchScore=round(float(match_score or 0.0), 3),
    )


def to_claim_out(claim: LostClaim, item: LostItem, viewer: User,
                 username: str = "", owner: bool = False,
                 admin: bool = False) -> LostClaimOut:
    """一条认领申请 -> 出参。

    三方的可见范围不一样，都在这里一次算清：

      · 申请人（mine）：看得到自己填的东西；`accepted` 之后额外拿到
        发布者的联系方式（`ownerContact`）。
      · 发布者（owner）：看得到申请人的留言和联系方式 —— 这是判断真假、
        决定放不放行的依据。
      · 管理员（admin）：同发布者，用于处理纠纷。

    `ownerContact` 只发给**申请人本人**，而且只在 accepted 之后：
      发布者自己不需要再看一遍自己的号，路人和别的申请人更不该看到。
    """
    uid = int(viewer.id)
    mine = bool(claim.user_id) and int(claim.user_id) == uid
    status = claim.status or "applied"
    # 联系方式（申请人的那一份）：发布者 / 管理员 / 申请人自己
    show_contact = bool(admin or owner or mine)
    return LostClaimOut(
        id=int(claim.id),
        itemId=int(claim.item_id),
        itemTitle=item.title or "",
        itemKind=item.kind or "lost",
        itemPlace=item.place or "",
        message=claim.message or "",
        contact=(claim.contact or "") if show_contact else "",
        status=status,
        statusLabel=claim_label(status),
        mine=mine,
        owner=bool(owner),
        username=(username or "") if (admin or owner) else "",
        ownerContact=(item.contact or "") if (status == "accepted" and mine) else "",
        createdAt=iso_utc(claim.created_at),
        handledAt=iso_utc(claim.handled_at) if claim.handled_at else "",
    )


def _claims_of(db: Session, item_ids: list[int], for_user: int | None = None) -> dict:
    """一次查完这批启事上的申请，避免列表里 N+1。

    返回 {item_id: ...}：
      · 传 `for_user` 时 -> {item_id: (status, claim_id)}，表示「这个人对这条的
        申请状态」；带上 id 是因为撤回要用，而列表里只有 item_id；
      · 不传时 -> {item_id: {"applied": 待确认数, "handled": 已处理数}}，
        给发布者的「N 人想认领 / 另有 M 份已处理」用。

    为什么要把 handled 也带出来：只数 applied 的话，
      发布者把唯一一份申请婉拒之后，角标归零、卡片上写「还没有人申请」——
      可那条记录还在库里，申请人那边显示「被婉拒」，双方对不上账。

    还要单独数 accepted：handled 是「通过 + 婉拒」的和，
      发布者刚点完通过，卡片上却写「已经处理过 1 份（被婉拒的不能再申请）」——
      把通过说成了婉拒。两种结局要分开说话。
    """
    ids = [int(i) for i in (item_ids or []) if i]
    if not ids:
        return {}
    if for_user is not None:
        rows = (db.query(LostClaim)
                  .filter(LostClaim.user_id == int(for_user),
                          LostClaim.item_id.in_(ids)).all())
        return {int(c.item_id): ((c.status or "applied"), int(c.id)) for c in rows}
    rows = (db.query(LostClaim.item_id, LostClaim.status,
                     func.count(LostClaim.id))
              .filter(LostClaim.item_id.in_(ids))
              .group_by(LostClaim.item_id, LostClaim.status).all())
    out: dict = {}
    for iid, st, n in rows:
        rec = out.setdefault(int(iid), {"applied": 0, "handled": 0, "accepted": 0})
        if (st or "applied") == "applied":
            rec["applied"] += int(n)
        else:
            rec["handled"] += int(n)
            if st == "accepted":
                rec["accepted"] += int(n)
    return out


def _validate(data: LostItemIn) -> tuple[str, str, str, str, str, list[str]]:
    """校验并归一化；返回 (kind, title, detail, place, contact, images)。

    图片 URL 只认上传接口产生的形状（UUID 文件名），不接外链：
    外部 URL 会让公告板变成别人的图床，也可能在用户浏览器里执行跟踪像素。
    """
    kind = (data.kind or "").strip().lower()
    if kind not in KINDS:
        kind = "lost"                    # 未知值回落，不 422（与反馈同一条取舍）

    title = _clean(data.title, TITLE_MAX)
    if len(title) < TITLE_MIN:
        raise HTTPException(status_code=400, detail=f"写一下丢了/捡到了什么（至少 {TITLE_MIN} 个字）")

    detail = _clean(data.detail, DETAIL_MAX)
    place = _clean(data.place, PLACE_MAX)
    if not place:
        raise HTTPException(status_code=400, detail="写个地点，别人才能知道去哪儿找")
    contact = _clean(data.contact, CONTACT_MAX)
    try:
        imgs = images.normalize(data.images or [])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return kind, title, detail, place, contact, imgs


def _get(db: Session, item_id: int) -> LostItem:
    row = db.query(LostItem).get(item_id)
    if not row:
        raise HTTPException(status_code=404, detail="这条启事不存在，可能已经被删除了")
    return row


def _drop_images(row: LostItem) -> None:
    """删启事时把图片文件也删掉（库里只存 URL，文件在 uploads/ 下）。"""
    images.delete_urls(_row_images(row))


# ---------------- 用户侧 ----------------

@router.post("/images")
async def upload_image(file: UploadFile = File(...),
                       user: User = Depends(get_current_user)):
    """上传一张启事配图，返回相对 URL。

    限制：3 MB、只收 jpg/png/gif/webp、每人 10 张/分钟。
    不是「按 Content-Type 信」：浏览器给的 type 可以随便填，这里按文件头判断。
    """
    if not _rate_allow(f"lostfound-img:{user.id}", limit=UPLOAD_PER_MIN, window_sec=60):
        raise HTTPException(status_code=429, detail="图片传得太频繁了，歇一分钟再试")
    data = await file.read(images.MAX_BYTES + 1)
    if len(data) > images.MAX_BYTES:
        raise HTTPException(status_code=400, detail="图片太大了，单张请控制在 3 MB 以内")
    try:
        url = images.save(data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"url": url}


@router.post("/recognize", response_model=LostRecognizeOut)
async def recognize_image(data: LostRecognizeIn,
                          user: User = Depends(get_current_user),
                          db: Session = Depends(get_db)):
    """让视觉模型看图，给一个标题和一句外观描述（用于自动填表）。

    识别失败也返回 200 + `ok=false`：这是「帮用户省打字」的功能，
      失败不该让整张表单报错。限 8 次/分钟，和识图接口同一档。

    调模型之前把连接还回池子：识图单次最长 90 秒，
      8 个并发就是 8 条连接被攥住不放（QueuePool 5+10）。planner / emotion /
      课表导入都是这个做法，只有这里漏了 —— 它是唯一一个「要 db 只为鉴权」的端点，
      所以最容易漏。`db.close()` 之后 `get_db` 的 finally 再关一次是幂等的。
    """
    if not _rate_allow(f"lostfound-vision:{user.id}", limit=8, window_sec=60):
        raise HTTPException(status_code=429, detail="识别得太频繁了，歇一分钟再试")
    db.close()
    result = await lostfound_vision.recognize(data.url)
    return LostRecognizeOut(**result)


def _probe(kind: str, title: str, detail: str, color: str):
    """识别结果 -> 匹配用的轻量对象。

    不落库：用户可能只是来看看，没有要发。`find_matches` 只用
    title / detail / place / cat / tone / created_at / kind 这几个字段，
    够用就行；真发的时候再按同样口径算一遍。
    """
    rgb = matcher.parse_rgb(color)
    return SimpleNamespace(
        id=0, kind=kind, title=title, detail=detail, place="",
        created_at=datetime.now(timezone.utc),
        cat=matcher.cat_of(title, detail),
        tone=matcher.tone_of_rgb(*rgb) if rgb else "",
    )


@router.post("/look", response_model=LostLookOut)
async def look_at_image(data: LostLookIn,
                        user: User = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    """公告板上「拍一张」：认这是什么，顺带在公告板里找像的。

    识别与匹配一次返回：认完还要再点一下「找一找」，等于把一次等待变成两次。

    两侧都要比 —— 用户还没选「我是丢了还是捡到」，所以不能像
    `/{id}/matches` 那样只比对侧。评分本身是对称的，分两组各跑一遍即可。

    识别失败照样 200 + `ok=false`：这是省打字的功能，不是必经环节。
    """
    if not _rate_allow(f"lostfound-vision:{user.id}", limit=8, window_sec=60):
        raise HTTPException(status_code=429, detail="识别得太频繁了，歇一分钟再试")
    # 候选先查完再把连接还回池子：识别要 1~2 秒，这期间不该攥着一条连接。
    cands = (db.query(LostItem)
               .filter(LostItem.review_status == "approved",
                       LostItem.status == "open")
               .order_by(LostItem.created_at.desc(), LostItem.id.desc())
               .limit(MATCH_POOL).all())
    db.close()

    out = LostLookOut(**await lostfound_vision.recognize(data.url))
    if not out.ok:
        return out

    hits = (matcher.find_matches([x for x in cands if x.kind == "lost"],
                                 _probe("found", out.title, out.detail, data.color),
                                 limit=3)
            + matcher.find_matches([x for x in cands if x.kind != "lost"],
                                   _probe("lost", out.title, out.detail, data.color),
                                   limit=3))
    hits.sort(key=lambda x: (-x[1], -int(x[0].id)))
    hits = hits[:3]
    if not hits:
        return out

    mine_map = _claims_of(db, [it.id for it, _, _ in hits], for_user=int(user.id))
    for it, s, why in hits:
        st, cid = mine_map.get(int(it.id), ("", 0))
        base = to_out(it, user, my_claim=st, my_claim_id=cid, released=(st == "accepted"))
        out.matches.append(LostMatchOut(**base.model_dump(), score=round(s, 3),
                                        reasons=why))
    return out


@router.get("/mine", response_model=list[LostItemOut])
def my_items(limit: int = Query(30, ge=1, le=LIST_MAX),
             user: User = Depends(get_current_user),
             db: Session = Depends(get_db)):
    """我发过的启事（含未审核的），按时间倒序。

    这是发布者看得到「未审核」的唯一入口：公告板只给已审核的，
      不然「我刚发的怎么没了」会被当成丢数据。
    """
    rows = (db.query(LostItem)
              .filter(LostItem.user_id == int(user.id))
              .order_by(LostItem.created_at.desc(), LostItem.id.desc())
              .limit(limit).all())
    # 「N 人申请」角标：只数还在等确认的。已通过/已婉拒的不再催用户处理。
    counts = _claims_of(db, [r.id for r in rows])
    return [to_out(r, user,
                   claim_count=counts.get(int(r.id), {}).get("applied", 0),
                   handled_count=counts.get(int(r.id), {}).get("handled", 0),
                   accepted_count=counts.get(int(r.id), {}).get("accepted", 0))
            for r in rows]


@router.get("", response_model=list[LostItemOut])
def list_items(response: Response,
               kind: str = Query("", pattern="^(|lost|found)$"),
               mine: bool = Query(False),
               status: str = Query("open", pattern="^(open|closed|all)$"),
               q: str = Query("", max_length=32),
               page: int = Query(1, ge=1),
               limit: int = Query(50, ge=1, le=LIST_MAX),
               user: User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    """公告板列表（新的在前），**只含已审核的**。

    `status=open` 是默认：公告板最有用的形态是「还在找的」。
    已解决的仍能翻（`status=all` / `closed`），但不再占首屏。

    搜索（`q`）在**服务端**做：分页之后前端只拿到当前页，本地过滤等于
    只在 20 条里找。标题、描述、地点三列都参与，都是「包含即命中」——
    同学记不住启事原文，能想起的多半是「雨伞」「图书馆」这种词。

    空格分隔的多个词是**都要满足**（最多取 3 个）：搜「图书馆 伞」时，地点与
    物品同时对上才算命中。只按一个整串匹配的话，「图书馆 伞」会把两条分开的
    启事判成不匹配 —— 而人正是这么回忆的。

    **总数走响应头 `X-Total-Count`**，body 仍是纯数组：为了一个页码把返回
    改成 `{items,total}` 会牵动所有调用方（含离线缓存里存过的旧形状）。
    前端靠它画 1 2 3 4。
    """
    query = db.query(LostItem).filter(LostItem.review_status == "approved")
    if kind:
        query = query.filter(LostItem.kind == kind)
    if mine:
        # 「我发布的」是公告板的一个**视图**，不是另一个接口：
        #   同一份排序、搜索、已解决开关与分页都照旧，只是把范围缩到自己发的。
        query = query.filter(LostItem.user_id == user.id)
    if status != "all":
        query = query.filter(LostItem.status == status)
    terms = [t for t in q.split() if t][:3]
    for term in terms:
        # % 与 _ 按字面匹配：否则「100%」会被当成通配符，搜出全表
        esc = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{esc}%"
        query = query.filter(or_(
            LostItem.title.like(like, escape="\\"),
            LostItem.detail.like(like, escape="\\"),
            LostItem.place.like(like, escape="\\"),
        ))
    # 先数总数再取这一页：count() 不会改动 query 本身，链式取页照旧
    response.headers["X-Total-Count"] = str(int(query.count()))
    rows = (query.order_by(LostItem.created_at.desc(), LostItem.id.desc())
                 .offset((page - 1) * limit).limit(limit).all())

    # 发布人名字：只有管理员列表要显示。用户侧不显示「谁丢的」——
    # 公告板只需要内容与地点，挂上用户名等于把「谁在哪丢了什么」串成一个档案。
    #
    # 但要告诉当前用户「我对哪条申请过、到哪一步了」：一次批量查，
    # 不然卡片上永远是「我要认领」，点进去才发现自己早就申请过了。
    mine_map = _claims_of(db, [r.id for r in rows], for_user=int(user.id))
    # 自己的条目也要带「N 人申请」：前端 `lfFindRow` 先查公告板这份数据，
    #   只在 /mine 里给 count 的话，发布者从公告板点开自己的启事会看到
    #   「还没有人申请」—— 实际有人申请，文案与状态相反。
    counts = _claims_of(db, [r.id for r in rows])
    # 「可能匹配 N」：整屏一次算完（见 services/lostfound_match.best_hits）。
    #   候选池是「已审核 + 还在找」的全部启事，两种 kind 都要 —— 列表本身可能混着。
    pool = (db.query(LostItem)
              .filter(LostItem.review_status == "approved", LostItem.status == "open")
              .order_by(LostItem.created_at.desc(), LostItem.id.desc())
              .limit(BADGE_POOL).all())
    hits = matcher.best_hits(pool, limit=3) if len(pool) > 1 else {}
    out: list[LostItemOut] = []
    for r in rows:
        status, claim_id = mine_map.get(int(r.id), ("", 0))
        is_mine = bool(r.user_id) and int(r.user_id) == int(user.id)
        rec = counts.get(int(r.id), {}) if is_mine else {}
        best, hit_n = hits.get(int(r.id), (0.0, 0))
        out.append(to_out(r, user, my_claim=status, my_claim_id=claim_id,
                          released=(status == "accepted"),
                          claim_count=rec.get("applied", 0),
                          handled_count=rec.get("handled", 0),
                          accepted_count=rec.get("accepted", 0),
                          match_count=hit_n, match_score=best))
    return out


@router.get("/{item_id}/matches", response_model=list[LostMatchOut])
def item_matches(item_id: int,
                 limit: int = Query(5, ge=1, le=10),
                 user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    """和这条启事可能相关的「对侧」启事（丢了 ↔ 捡到），按像的程度排序。

    匹配只在**已审核 + 还在找**的启事里做：没审核的内容不该被匹配推给别人，
      已解决的也不必再引一次人来问。

    未审核的启事只有发布者能查自己的 —— 他刚发完就想看有没有人对上，
      这时候看不见会以为功能没做。
    """
    row = _get(db, item_id)
    approved = (row.review_status or "") == "approved"
    mine = bool(row.user_id) and int(row.user_id) == int(user.id)
    if not approved and not mine:
        raise HTTPException(status_code=404, detail="这条启事不存在，可能已经被删除了")

    cands = (db.query(LostItem)
               .filter(LostItem.review_status == "approved",
                       LostItem.status == "open",
                       LostItem.kind != (row.kind or "lost"),
                       LostItem.id != int(row.id))
               .order_by(LostItem.created_at.desc(), LostItem.id.desc())
               .limit(MATCH_POOL).all())
    found = matcher.find_matches(cands, row, limit=limit)
    if not found:
        return []
    mine_map = _claims_of(db, [it.id for it, _, _ in found], for_user=int(user.id))
    out: list[LostMatchOut] = []
    for it, s, why in found:
        st, cid = mine_map.get(int(it.id), ("", 0))
        base = to_out(it, user, my_claim=st, my_claim_id=cid, released=(st == "accepted"))
        out.append(LostMatchOut(**base.model_dump(), score=round(s, 3), reasons=why))
    return out


@router.post("", response_model=LostItemOut)
def create_item(data: LostItemIn,
                user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    """发一条启事（进入待审核）。限 6 条/分钟：这是公告板，不是聊天框。"""
    if not _rate_allow(f"lostfound:{user.id}", limit=POST_PER_MIN, window_sec=60):
        raise HTTPException(status_code=429, detail="发得太频繁了，歇一分钟再发")
    kind, title, detail, place, contact, imgs = _validate(data)
    # 类别与主色是**匹配用的派生字段**，发布时算一次存下来：
    #   类别从文字抽（两个人描述同一把伞不会用同一个词，但「伞」一定会出现）；
    #   主色优先用前端从缩略图取的那三个数，缺了再退回服务端自己读图。
    # 读图是同步 IO，但这个端点是 `def`，FastAPI 会丢到线程池里跑。
    rgb = matcher.parse_rgb(getattr(data, "color", ""))
    tone = matcher.tone_of_rgb(*rgb) if rgb else matcher.tone_of(imgs)
    row = LostItem(user_id=int(user.id), kind=kind, title=title, detail=detail,
                   place=place, contact=contact, status="open", by_admin=False,
                   review_status="pending", images=json.dumps(imgs, ensure_ascii=False),
                   cat=matcher.cat_of(title, detail), tone=tone)
    db.add(row)
    db.commit()
    db.refresh(row)
    return to_out(row, user)


@router.patch("/{item_id}", response_model=LostItemOut)
def set_status(item_id: int, data: LostStatusIn,
               user: User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    """关掉 / 重新打开一条启事。**只有发布者本人**（管理员走 admin_router）。"""
    row = _get(db, item_id)
    if not row.user_id or int(row.user_id) != int(user.id):
        raise HTTPException(status_code=403, detail="只能改自己发的启事")
    # 兼容 「closed / 已解决 / solved」几种写法：前端只发 open/closed，
    # 但直接调接口的人不该因为拼写被 422。
    want = (data.status or "").strip().lower()
    closed = want in ("closed", "close", "solved", "done", "已解决")
    row.status = "closed" if closed else "open"
    row.closed_at = datetime.utcnow() if closed else None
    db.commit()
    db.refresh(row)
    return to_out(row, user)


@router.put("/{item_id}", response_model=LostItemOut)
def edit_item(item_id: int, data: LostItemIn,
              user: User = Depends(get_current_user),
              db: Session = Depends(get_db)):
    """改自己发的启事内容（整条替换：标题、补充、地点、联系方式、图片）。

    内容改了就退回待审核：不然先发一条正经的过审、再改成广告，审核等于没有。
    只改联系方式**不**重审 —— 那是给自己看的，公告板上一个字都不变，
    为它把一条已经公开的启事撤下来，只会让人以为帖子出问题了。

    地点、图片一起去比：图片能绕过审核塞不合适的东西，换了图同样要再看一眼。
    """
    row = _get(db, item_id)
    if not row.user_id or int(row.user_id) != int(user.id):
        raise HTTPException(status_code=403, detail="只能改自己发的启事")
    kind, title, detail, place, contact, imgs = _validate(data)

    old_imgs = _row_images(row)
    content_changed = (kind != (row.kind or "")
                       or title != (row.title or "")
                       or detail != (row.detail or "")
                       or place != (row.place or "")
                       or imgs != old_imgs)

    row.kind = kind
    row.title = title
    row.detail = detail
    row.place = place
    row.contact = contact
    row.images = json.dumps(imgs, ensure_ascii=False)
    # 派生字段跟着内容重算：类别从文字抽，主色优先用前端新取的那三个数
    row.cat = matcher.cat_of(title, detail)
    rgb = matcher.parse_rgb(getattr(data, "color", ""))
    if rgb:
        row.tone = matcher.tone_of_rgb(*rgb)
    elif imgs != old_imgs:
        row.tone = matcher.tone_of(imgs)

    if content_changed:
        row.review_status = "pending"
        row.reviewed_at = None
        row.reviewed_by = None

    # 改完不再引用的图就地删掉。留着不会显示，但会一直占着磁盘，
    # 而这个目录没有任何人手工清理。
    gone = [u for u in old_imgs if u not in imgs]
    if gone:
        images.delete_urls(gone)

    db.commit()
    db.refresh(row)
    return to_out(row, user)


@router.delete("/{item_id}")
def delete_item(item_id: int,
                user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    """删掉自己发的。硬删：公告板上的东西留着「已删除」占位没有意义。

    认领申请一起删。SQLite 默认不开外键级联，不显式删就会留下
      「启事没了、申请还挂在 item_id 上」的孤儿行 —— 申请人会在
      「我发出的认领」里看到一条永远等不到确认的记录。
    """
    row = _get(db, item_id)
    if not row.user_id or int(row.user_id) != int(user.id):
        raise HTTPException(status_code=403, detail="只能删自己发的启事")
    _drop_images(row)
    db.query(LostClaim).filter(LostClaim.item_id == int(item_id)).delete()
    db.delete(row)
    db.commit()
    return {"ok": True}


# ---------------- 认领申请 ----------------
#
# 这里补的是「看到启事之后能做什么」。公告板只解决「看得到」，
# 真正把东西还回去要有一步「我想认领 → 对方确认」。

@router.post("/{item_id}/claims", response_model=LostClaimOut)
def create_claim(item_id: int, data: LostClaimIn,
                 user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    """提交一份认领申请：一句线索 + 自己的联系方式。

    几个拒绝条件都是**产品口径**，不是技术限制：
      · 自己发的不能申请（自己和自己在公告板上对话没有意义）；
      · 未审核的不能申请（还没公开，能看到的只有本人）；
      · 已解决的不能申请（东西已经还了）；
      · 婉拒过的不再接受第二次（同一条启事反复申请就是骚扰）。
    """
    if not _rate_allow(f"lostfound-claim:{user.id}", limit=CLAIM_PER_MIN, window_sec=60):
        raise HTTPException(status_code=429, detail="申请得太频繁了，歇一分钟再试")

    row = _get(db, item_id)
    uid = int(user.id)
    if row.user_id and int(row.user_id) == uid:
        raise HTTPException(status_code=400, detail="这条是你自己发的，不用申请")
    if (row.review_status or "pending") != "approved":
        raise HTTPException(status_code=400, detail="这条还在审核，通过之后才能认领")
    if (row.status or "open") != "open":
        raise HTTPException(status_code=400, detail="这条已经标记解决了，不用再申请")

    old = (db.query(LostClaim)
             .filter(LostClaim.item_id == int(item_id), LostClaim.user_id == uid)
             .first())
    if old:
        if (old.status or "") == "rejected":
            raise HTTPException(status_code=409, detail="对方已经婉拒过你的申请了")
        raise HTTPException(status_code=409, detail="你已经申请过了，等对方确认")

    message = _clean(data.message, CLAIM_MSG_MAX)
    if len(message) < CLAIM_MSG_MIN:
        raise HTTPException(status_code=400,
                            detail=f"写一句线索（至少 {CLAIM_MSG_MIN} 个字），对方才好判断是不是自己的")
    contact = _clean(data.contact, CONTACT_MAX)
    if not contact:
        raise HTTPException(status_code=400, detail="留个联系方式，对方确认后才能找到你")

    n = int(db.query(LostClaim).filter(LostClaim.item_id == int(item_id)).count())
    if n >= CLAIM_MAX:
        raise HTTPException(status_code=429, detail="这条的申请太多了，等发布者先处理")

    claim = LostClaim(item_id=int(item_id), user_id=uid, message=message,
                      contact=contact, status="applied")
    db.add(claim)
    try:
        db.commit()
    except IntegrityError:
        # 上面那次「先查再插」挡不住并发：双击发布按钮、或两个标签页同时点，
        #   两个请求都能通过旧记录检查。唯一索引 (item_id, user_id) 是最后一道闸，
        #   这里把它翻译成人话，不要让用户看到 500。
        db.rollback()
        raise HTTPException(status_code=409, detail="你已经申请过了，等对方确认")
    db.refresh(claim)
    return to_claim_out(claim, row, user, user.username)


@router.get("/my-claims", response_model=list[LostClaimOut])
def my_claims(limit: int = Query(30, ge=1, le=LIST_MAX),
              user: User = Depends(get_current_user),
              db: Session = Depends(get_db)):
    """我发出的认领申请（新的在前）。

    这是申请人知道「对方通过了没有」的唯一入口 —— 没有站内通知，
      所以列表里要把 `status` 和 `ownerContact` 一起带回去。
    """
    rows = (db.query(LostClaim, LostItem)
              .join(LostItem, LostItem.id == LostClaim.item_id)
              .filter(LostClaim.user_id == int(user.id))
              .order_by(LostClaim.created_at.desc(), LostClaim.id.desc())
              .limit(limit).all())
    return [to_claim_out(c, item, user) for c, item in rows]


@router.get("/{item_id}/claims", response_model=list[LostClaimOut])
def list_claims(item_id: int,
                user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    """这条启事收到的申请。**只有发布者能看** —— 这是别人留下的联系方式。

    管理员走 `admin_router` 的同名接口，不从这里开口子。
    """
    row = _get(db, item_id)
    owner = bool(row.user_id) and int(row.user_id) == int(user.id)
    if not owner:
        raise HTTPException(status_code=403, detail="只有发布者能看谁申请了")
    rows = (db.query(LostClaim, User.username)
              .outerjoin(User, User.id == LostClaim.user_id)
              .filter(LostClaim.item_id == int(item_id))
              .order_by(LostClaim.created_at.desc(), LostClaim.id.desc())
              .all())
    return [to_claim_out(c, row, user, uname or "", owner=True) for c, uname in rows]


@router.patch("/claims/{claim_id}", response_model=LostClaimOut)
def handle_claim(claim_id: int, data: LostClaimStatusIn,
                 user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    """发布者处理一份申请：通过 / 婉拒。

    只有这条启事的发布者能操作。通过之后申请人才能看到发布者的联系方式
      （在 `/my-claims` 里以 `ownerContact` 下发）。
    """
    claim = db.query(LostClaim).get(claim_id)
    if not claim:
        raise HTTPException(status_code=404, detail="这份申请不存在")
    item = _get(db, claim.item_id)
    if not item.user_id or int(item.user_id) != int(user.id):
        raise HTTPException(status_code=403, detail="只有发布者能处理这份申请")

    # 终态不可改。
    #   `applied → accepted|rejected` 是单向的：已经「通过、双方互见联系方式」的单子
    #   被改判成婉拒后，申请人手里的联系方式会凭空消失，像是记录被人抹了；
    #   反过来被婉拒的也能被反复改回通过。要更正就走「删启事重发」的显式路径。
    #
    # 判断必须落在**一条带条件的 UPDATE** 上，不能先读后写：
    #   发布者双击「通过」、或两个标签页一个点通过一个点婉拒，两个请求都能读到
    #   applied，后写的覆盖先写的 —— 申请人可能先拿到联系方式、记录又变成婉拒。
    #   这里用 `WHERE status='applied'` 让数据库来裁决，rowcount=0 就是"已经被处理过"。
    want = (data.status or "").strip().lower()
    if want in ("accepted", "accept", "ok", "pass", "通过"):
        target = "accepted"
    elif want in ("rejected", "reject", "no", "婉拒", "不是"):
        target = "rejected"
    else:
        raise HTTPException(status_code=400, detail="只能标记为 accepted 或 rejected")

    from sqlalchemy import or_ as _or, update as _update

    res = db.execute(
        _update(LostClaim)
        .where(LostClaim.id == int(claim_id),
               # 老库可能有 status 为空的行走默认值，一起算作待处理
               _or(LostClaim.status == "applied", LostClaim.status == ""))
        .values(status=target, handled_at=datetime.utcnow())
    )
    if not res.rowcount:
        db.rollback()
        raise HTTPException(status_code=409,
                            detail="这份申请已经处理过了，不能再改")
    db.commit()
    db.refresh(claim)
    uname = ""
    if claim.user_id:
        u = db.query(User).get(int(claim.user_id))
        uname = u.username if u else ""
    return to_claim_out(claim, item, user, uname, owner=True)


@router.delete("/claims/{claim_id}")
def withdraw_claim(claim_id: int,
                   user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    """申请人撤回自己的申请。硬删：撤回就是不想再被这条启事牵连。

    发布者已经通过（accepted）的不能撤回 —— 这时候双方已经互相看到
      联系方式，撤回只会让记录消失、把「谁答应过什么」抹掉。
    """
    claim = db.query(LostClaim).get(claim_id)
    if not claim:
        raise HTTPException(status_code=404, detail="这份申请不存在")
    if not claim.user_id or int(claim.user_id) != int(user.id):
        raise HTTPException(status_code=403, detail="只能撤回自己发的申请")
    if (claim.status or "") == "accepted":
        raise HTTPException(status_code=400, detail="对方已经通过了，不用撤回")
    # 婉拒的不能撤回。
    #   只挡 accepted 时，「申请 → 被婉拒 → 撤回 → 再申请」可以无限循环
    #   发布者每次都会重新收到一条带联系方式的新申请 —— 防骚扰规则等于没写。
    #   婉拒这一条留着当记录：申请人能看到「对方婉拒过」，也省得白等。
    if (claim.status or "") == "rejected":
        raise HTTPException(status_code=400,
                            detail="这条已经被婉拒了，记录留着，不用撤回")
    # 删除也带状态条件：否则「撤回」和发布者「通过」并发时，可能把刚 accepted
    #   的那行删掉 —— 双方刚互见联系方式、记录却没了。
    from sqlalchemy import or_ as _or

    res = db.query(LostClaim).filter(
        LostClaim.id == int(claim_id),
        _or(LostClaim.status == "applied", LostClaim.status == "")
    ).delete(synchronize_session=False)
    if not res:
        db.rollback()
        raise HTTPException(status_code=409,
                            detail="对方刚处理过这份申请，撤回不了了")
    db.commit()
    return {"ok": True}


# ---------------- 管理员侧（/api/admin/lostfound） ----------------

@admin_router.get("", response_model=list[LostItemOut])
def admin_list(status: str = Query("all", pattern="^(open|closed|all)$"),
               kind: str = Query("", pattern="^(|lost|found)$"),
               review: str = Query("all", pattern="^(pending|approved|all)$"),
               limit: int = Query(100, ge=1, le=200),
               admin: User = Depends(get_admin_user),
               db: Session = Depends(get_db)):
    """管理员列表：带发布人、带联系方式（认领时牵线要用）。

    `review=pending` 是管理员最常用的视图：只看还没审的。
    """
    q = db.query(LostItem, User.username).outerjoin(User, User.id == LostItem.user_id)
    if status != "all":
        q = q.filter(LostItem.status == status)
    if kind:
        q = q.filter(LostItem.kind == kind)
    if review != "all":
        q = q.filter(LostItem.review_status == review)
    rows = q.order_by(LostItem.created_at.desc(), LostItem.id.desc()).limit(limit).all()
    # 「N 人申请」：管理员看得到进度，才知道这条为什么一直没人领走
    #   `_claims_of` 不带 for_user 时返回的是 {"applied": n, "handled": m}，
    #     不能把整个 dict 直接丢给 `claim_count`：只要列表里有一条**有申请**
    #     的启事，`int(dict)` 就抛 TypeError → 整页 500。
    counts = _claims_of(db, [r.id for r, _ in rows])
    out: list[LostItemOut] = []
    for r, uname in rows:
        rec = counts.get(int(r.id)) or {}
        out.append(to_out(r, admin, uname or "", admin_view=True,
                          claim_count=rec.get("applied", 0),
                          handled_count=rec.get("handled", 0),
                          accepted_count=rec.get("accepted", 0)))
    return out


@admin_router.get("/{item_id}/claims", response_model=list[LostClaimOut])
def admin_claims(item_id: int,
                 admin: User = Depends(get_admin_user),
                 db: Session = Depends(get_db)):
    """看某条启事收到的认领申请（含申请人名字与联系方式）。

    只读。放不放行是**发布者**的判断：管理员能看到线索、能在学生来问
      「我申请了没人理」时查进度，但不替谁决定「这东西是谁的」。
    """
    item = _get(db, item_id)
    rows = (db.query(LostClaim, User.username)
              .outerjoin(User, User.id == LostClaim.user_id)
              .filter(LostClaim.item_id == int(item_id))
              .order_by(LostClaim.created_at.desc(), LostClaim.id.desc())
              .all())
    return [to_claim_out(c, item, admin, uname or "", owner=True, admin=True)
            for c, uname in rows]


@admin_router.patch("/{item_id}/review", response_model=LostItemOut)
def admin_review(item_id: int, data: LostReviewIn,
                 admin: User = Depends(get_admin_user),
                 db: Session = Depends(get_db)):
    """审核：approved = 通过并公开；pending = 撤回（重新藏起来）。

    不做「驳回通知」：发布者能在「我的发布」里看到状态，
      要问原因就通过反馈渠道 —— 这里没有站内私信，硬造一个只会没人看。
    """
    row = _get(db, item_id)
    want = (data.review or "").strip().lower()
    approved = want in ("approved", "approve", "pass", "ok", "通过", "已审核")
    row.review_status = "approved" if approved else "pending"
    row.reviewed_at = datetime.utcnow() if approved else None
    row.reviewed_by = int(admin.id) if approved else None
    db.commit()
    db.refresh(row)
    uname = ""
    if row.user_id:
        u = db.query(User).get(int(row.user_id))
        uname = u.username if u else ""
    return to_out(row, admin, uname, admin_view=True)


@admin_router.patch("/{item_id}", response_model=LostItemOut)
def admin_set_status(item_id: int, data: LostStatusIn,
                     admin: User = Depends(get_admin_user),
                     db: Session = Depends(get_db)):
    row = _get(db, item_id)
    want = (data.status or "").strip().lower()
    closed = want in ("closed", "close", "solved", "done", "已解决")
    row.status = "closed" if closed else "open"
    row.closed_at = datetime.utcnow() if closed else None
    db.commit()
    db.refresh(row)
    uname = ""
    if row.user_id:
        u = db.query(User).get(int(row.user_id))
        uname = u.username if u else ""
    return to_out(row, admin, uname, admin_view=True)


@admin_router.delete("/{item_id}")
def admin_delete(item_id: int,
                 admin: User = Depends(get_admin_user),
                 db: Session = Depends(get_db)):
    row = _get(db, item_id)
    _drop_images(row)
    db.query(LostClaim).filter(LostClaim.item_id == int(item_id)).delete()
    db.delete(row)
    db.commit()
    return {"ok": True}
