"""失物招领的图片落盘：校验文件头、生成不可猜的文件名、删启事时清文件。

## 为什么不用「上传目录 + 原文件名」
原文件名会带用户隐私（「学生证_张三.jpg」），也可能撞名 / 含路径分隔符。
这里一律用 `uuid4().hex` + 按真实类型定的扩展名，URL 本身不含任何个人信息。

## 为什么按文件头判断类型
浏览器给的 `Content-Type` 可以随便填。只信它的话，改个后缀就能把任意文件
传进来（再被静态服务器按 .jpg 发出去）。这里先看 magic bytes，认不出就拒。

## 为什么不接外链
发布接口只接受这个模块生成的 URL 形状。允许外链等于把公告板变成别人的图床，
还会让每个访问者去加载第三方图片（追踪像素）。
"""
from __future__ import annotations

import re
import uuid
from pathlib import Path

# backend/services/ -> backend/
BACKEND_DIR = Path(__file__).resolve().parent.parent
UPLOAD_DIR = BACKEND_DIR / "uploads" / "lostfound"
URL_PREFIX = "/uploads/lostfound/"

MAX_BYTES = 3 * 1024 * 1024          # 单张 3 MB
MAX_PER_ITEM = 3

# URL 形状：/uploads/lostfound/<32 位小写 hex>.<扩展名>
_URL_RE = re.compile(r"^/uploads/lostfound/[0-9a-f]{32}\.(?:jpg|png|gif|webp)$")


def _kind_of(data: bytes) -> tuple[str, str]:
    """按 magic bytes 判断图片类型，返回 (扩展名, 人话类型名)。认不出抛 ValueError。"""
    if data[:3] == b"\xff\xd8\xff":
        return "jpg", "JPEG"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png", "PNG"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif", "GIF"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "WebP"
    raise ValueError("只支持 jpg / png / gif / webp 图片")


def save(data: bytes) -> str:
    """把图片写进上传目录，返回相对 URL。

    Raises:
        ValueError: 不是支持的图片类型（调用方转成 400）。
    """
    ext, _name = _kind_of(data)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.{ext}"
    (UPLOAD_DIR / filename).write_bytes(data)
    return URL_PREFIX + filename


def normalize(urls: list) -> list[str]:
    """校验发布请求里的图片 URL 列表：最多 3 张、只认本模块生成的形状、去重。

    超过 3 张直接报 400（不是静默截断）：截断会让用户以为第 4 张传上去了。
    """
    if not isinstance(urls, list):
        return []
    out: list[str] = []
    for u in urls:
        if not isinstance(u, str):
            continue
        u = u.strip()
        if not _URL_RE.match(u):
            raise ValueError("图片地址不合法，请重新上传")
        if u not in out:
            out.append(u)
    if len(out) > MAX_PER_ITEM:
        raise ValueError(f"最多放 {MAX_PER_ITEM} 张图片")
    return out


def read(url: str) -> bytes:
    """按相对 URL 读回图片字节（识别用）。不合法 / 不存在抛 ValueError。

    只认本模块生成的 URL 形状，且最终路径必须落在 UPLOAD_DIR 里 ——
      两重判断是为了挡住 `../` 这类路径穿越。
    """
    if not _URL_RE.match(str(url or "")):
        raise ValueError("图片地址不合法")
    path = (UPLOAD_DIR / str(url).rsplit("/", 1)[-1]).resolve()
    if path.parent != UPLOAD_DIR.resolve():
        raise ValueError("图片地址不合法")
    try:
        data = path.read_bytes()
    except OSError:
        raise ValueError("图片已经不在了，请重新上传")
    if len(data) > MAX_BYTES:
        raise ValueError("图片太大了")
    return data


def delete_urls(urls: list[str]) -> tuple[int, int]:
    """删启事时清掉对应文件。只接受本模块的形状，`..` 之类一律不碰。

    返回 (删掉几个, 没删掉几个)。注销要用这两个数给用户一个交代：
    文件删失败时账号照样能注销，但结果页不该把「3 张图」写成「已全部删除」。
    """
    ok = failed = 0
    for u in urls or []:
        if not _URL_RE.match(str(u)):
            continue
        path = UPLOAD_DIR / str(u).rsplit("/", 1)[-1]
        try:
            path.unlink(missing_ok=True)
            ok += 1
        except OSError:
            # 文件已经不在了 / 被占用：删启事不该因此失败，留一个孤儿文件即可
            failed += 1
    return ok, failed


def cleanup_orphans(db, min_age_hours: int = 24) -> int:
    """删掉「传上来了，但没有任何启事引用」的图片，返回删了几个。

    为什么会有孤儿：
      上传和发布是两个请求（先 POST /images，再 POST /lostfound）。用户传完图
      改了主意、或者发布校验失败（标题太短、地点没填），文件就永久留在磁盘上：
      删除启事和注销账号都只按 `LostItem.images` 找文件，找不到这些。
      单账号每分钟能传 30MB，慢速堆也能把盘堆满，而且这些文件是公开可访问的。
    为什么留 24 小时：上传完立刻发布是正常流程，清理跑在启动时，
      不能把「刚刚传好、还没提交」的图删掉。1 天的余量足够覆盖慢慢填表的人。
    失败一律吞掉：这是维护动作，不该影响启动。
    """
    import json
    import time

    from models.orm import LostItem

    root = UPLOAD_DIR
    if not root.exists():
        return 0

    used: set[str] = set()
    try:
        for (raw,) in db.query(LostItem.images).all():
            try:
                arr = json.loads(raw or "[]")
            except (ValueError, TypeError):
                # 一条解析不了就整轮不清理：
                #   continue 会让这条启事的图被当成"没人引用"，24 小时后
                #   被物理删除 —— 公告板上直接裂图，而且恢复不了。
                #   与下面"查不到就当全都在用"同一个策略：优先少删。
                return 0
            if isinstance(arr, list):
                used.update(x for x in arr if isinstance(x, str))
    except Exception:                     # noqa: BLE001 —— 查不到就当"全都在用"，别误删
        return 0

    now = time.time()
    removed = 0
    for p in root.iterdir():
        try:
            if not p.is_file():
                continue
            # 只碰本模块自己生成的文件：上传目录里可能有
            #   .gitkeep、说明文件、别人手工放的图 —— 一律删掉太粗暴。
            if not _URL_RE.fullmatch(URL_PREFIX + p.name):
                continue
            if now - p.stat().st_mtime < min_age_hours * 3600:
                continue
            if URL_PREFIX + p.name in used:
                continue
            p.unlink()
            removed += 1
        except OSError:
            continue
    return removed
