"""失物招领的自动匹配：把「我丢了」和「有人捡到」对起来。

## 为什么要有它

公告板的默认形态是按时间倒序的一列 —— 丢伞的人得自己翻几十条，看哪条像自己
那把。真正有用的线索（同一类东西、同一片区域、相近时段）本来就在数据里，
只是没人去算。这里算出来，并且**说清为什么觉得像**：
只给一个分数，用户没法判断该不该点开。

## 三路信号，各自解决一种「两个人不会说同一句话」

  · **类别**：伞 / 杯 / 卡 …… 从文字里抽。同一把伞，两个人描述用词几乎不重合，
    但「伞」一定会出现。这是最稳的一路。
  · **文本**：字符二元组重合度。中文不做分词 —— 分词的误切会让「黑长柄伞」
    散成没有意义的碎片，而二字组对短句足够准。
  · **地点 / 时间**：同一片区域、相近时段的启事，比一周后另一个校区的更像。

## 图片在这里怎么参与

不直接比像素：同一件东西被两个人从不同角度、不同光线下各拍一张，
像素级几乎不相关，任何「图像相似度」都会给出随机数。

能做的是先用视觉模型认出**这是什么**（发布时自动填表那一步已经做了，
类别因此是图里来的，不是用户敲的），再补一路**主色**：取图片中心区域的平均色，
落到几个色名上。白平衡会偏，所以主色只给很小的权重，作用是「同色稍微更像」，
不足以单独把两条启事拉进结果。
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

# ------------------------------------------------------------
# 类别词表
# ------------------------------------------------------------
# 长词在前：先命中「保温杯」就不该再被「杯」抢走；「笔记本电脑」也一样。
# 顺序即优先级，不要按字母重排。
CATS: dict[str, tuple] = {
    "伞": ("雨伞", "遮阳伞", "折叠伞", "太阳伞", "伞"),
    "杯": ("保温杯", "水壶", "水杯", "杯子", "茶杯", "马克杯", "水瓶"),
    "手机": ("手机", "iphone", "苹果机", "安卓机"),
    "耳机": ("蓝牙耳机", "airpods", "耳机", "耳塞", "耳麦"),
    "钥匙": ("钥匙串", "车钥匙", "钥匙"),
    "卡": ("校园卡", "一卡通", "饭卡", "学生卡", "银行卡", "门禁卡", "公交卡", "身份证"),
    "包": ("双肩包", "书包", "背包", "帆布包", "手提包", "挎包", "钱包"),
    "眼镜": ("近视镜", "墨镜", "眼镜"),
    "充电宝": ("移动电源", "充电宝"),
    "数据线": ("数据线", "充电线", "充电器"),
    "电脑": ("笔记本电脑", "macbook", "laptop", "平板", "ipad", "电脑"),
    "手表": ("智能手表", "手表", "手环", "腕表"),
    # 「笔记本」「笔记」故意不在这里：前者既是纸本子也是笔记本电脑，
    #   后者是「笔记本」的子串 —— 两边都算会误判。认不出类别时交给文字重合度，
    #   比猜错方向好。
    "书": ("教材", "课本", "书"),
    "计算器": ("计算器",),
    "衣服": ("羽绒服", "外套", "卫衣", "围巾", "帽子", "衣服"),
    "球拍": ("羽毛球拍", "网球拍", "乒乓球拍", "球拍"),
    "车": ("自行车", "电动车", "平衡车", "单车"),
    "U盘": ("u盘", "优盘", "移动硬盘"),
    "化妆品": ("化妆包", "口红", "粉饼", "眼影"),
}

# (关键词, 类别)，按关键词长度降序 —— 长词先匹配
_KW: tuple = tuple(sorted(
    ((kw, cat) for cat, kws in CATS.items() for kw in kws),
    key=lambda x: -len(x[0]),
))

# 文本里没有信息量的二字组：全是「我的」「一个」这类，命中它们说明不了任何事
_STOP = {"我们", "你们", "他们", "我的", "你的", "他的", "她的", "一个", "这个", "那个",
         "今天", "昨天", "明天", "现在", "已经", "好像", "可能", "觉得", "东西", "请问",
         "有人", "谁见", "捡到", "丢了", "不见", "不见", "谢谢", "帮忙", "可以"}


def cat_of(*texts: str) -> str:
    """从标题 / 描述里认出物品类别；认不出返回空串。"""
    s = "".join(str(t or "") for t in texts).lower()
    if not s:
        return ""
    for kw, cat in _KW:
        if kw in s:
            return cat
    return ""


def _bigrams(text: str) -> set:
    s = re.sub(r"[\s\W_]+", "", str(text or "").lower())
    if len(s) < 2:
        return set()
    return {s[i:i + 2] for i in range(len(s) - 1)} - _STOP


# ------------------------------------------------------------
# 主色
# ------------------------------------------------------------
# 只认大色块。色名要短：它会出现在「颜色接近：黑色」这样的理由里。
_TONES = (
    ("黑", (32, 32, 36)), ("白", (238, 238, 236)), ("灰", (128, 128, 130)),
    ("红", (185, 55, 55)), ("橙", (216, 138, 58)), ("黄", (222, 198, 84)),
    ("绿", (76, 148, 92)), ("蓝", (66, 106, 186)), ("紫", (128, 88, 158)),
    ("粉", (228, 148, 168)), ("棕", (118, 88, 58)),
)


def tone_of_rgb(r: int, g: int, b: int) -> str:
    """RGB -> 色名。接近无彩色时按亮度分黑 / 灰 / 白。

    单独抽出来是因为**取色在前端做**：图片在那里本来就已经解码好了（缩略图），
    而服务端算色要 Pillow —— 它是可选依赖，装不上时这条信号就整条断掉。
    前端只送三个 0~255 的整数，怎么分档仍由这里决定，改色板不用动两份代码。
    """
    r, g, b = int(r), int(g), int(b)
    if max(r, g, b) - min(r, g, b) < 22:
        lum = (r * 299 + g * 587 + b * 114) // 1000
        return "黑" if lum < 70 else ("白" if lum > 190 else "灰")
    return min(_TONES, key=lambda t: (t[1][0] - r) ** 2 + (t[1][1] - g) ** 2
               + (t[1][2] - b) ** 2)[0]


def tone_of(images) -> str:
    """兜底：服务端自己从图里取色（需要 Pillow，装不上就返回空串）。

    取中心而不是整图：拍摄者通常把东西放中间，四周是桌面和背景 ——
    整图平均出来永远是「灰」。
    """
    urls = [u for u in (images or []) if u]
    if not urls:
        return ""
    try:
        from PIL import Image
        import io

        from services import lostfound_images as LFImg

        raw = LFImg.read(urls[0])
        if not raw:
            return ""
        im = Image.open(io.BytesIO(raw)).convert("RGB")
        w, h = im.size
        # 中心 50% 的方块
        im = im.crop((w // 4, h // 4, w - w // 4, h - h // 4)).resize((8, 8))
        px = list(im.getdata())
        return tone_of_rgb(sum(p[0] for p in px) // len(px),
                           sum(p[1] for p in px) // len(px),
                           sum(p[2] for p in px) // len(px))
    except Exception:            # noqa: BLE001 —— 可选信号，失败不影响匹配
        return ""


def parse_rgb(text: str) -> tuple:
    """前端送的 "20,20,22" -> (20, 20, 22)；不合法返回 ()。"""
    parts = [p.strip() for p in str(text or "").split(",")]
    if len(parts) != 3:
        return ()
    try:
        vals = tuple(int(p) for p in parts)
    except ValueError:
        return ()
    if all(0 <= v <= 255 for v in vals):
        return vals
    return ()


# ------------------------------------------------------------
# 地点
# ------------------------------------------------------------
# 「图书馆三楼」「图书馆 3 楼」「图书馆门口」在匹配上应该是同一个地方。
# 只保留地名主干，比较时看包含关系。
_PLACE_SUFFIX = re.compile(
    r"(?:[0-9一二三四五六七八九十]+楼|[0-9]+层|[0-9]+号|门口|外面|附近|旁边|旁边|"
    r"里面|内|外|门口|大厅|楼梯口|走廊|东侧|西侧|南侧|北侧|侧)$"
)


def place_core(place: str) -> str:
    s = re.sub(r"[\s（）()]+", "", str(place or ""))
    for _ in range(3):
        new = _PLACE_SUFFIX.sub("", s)
        if new == s:
            break
        s = new
    return s


# ------------------------------------------------------------
# 打分
# ------------------------------------------------------------
W_CAT = 0.34          # 类别相同：最稳的一路
W_TEXT = 0.50         # 文本重合度（乘以 0~1 的 Dice）
W_PLACE_EQ = 0.20
W_PLACE_IN = 0.12     # 一个包含另一个（「图书馆」vs「图书馆三楼」）
W_TONE = 0.05
W_TIME_DAY = 0.10     # 24 小时内
W_TIME_3DAY = 0.05

MIN_SCORE = 0.30      # 低于这个不给用户看：宁少一条，也别让人白点
TEXT_GATE = 0.12      # 没有类别、文字又几乎不重合 —— 光靠地点时间不算匹配


def _hours_between(a, b) -> float | None:
    """两个时间差多少小时；拿不到就 None（不猜）。"""
    if not a or not b:
        return None
    try:
        if a.tzinfo is None:
            a = a.replace(tzinfo=timezone.utc)
        if b.tzinfo is None:
            b = b.replace(tzinfo=timezone.utc)
        return abs((a - b).total_seconds()) / 3600.0
    except Exception:            # noqa: BLE001
        return None


def _lcs(a: str, b: str) -> str:
    """最长公共子串（连续），用来写「都提到了「黑伞」」这种理由。"""
    if not a or not b:
        return ""
    best, end, prev = 0, 0, [0] * (len(b) + 1)
    for i, ca in enumerate(a, 1):
        cur = [0]
        for j, cb in enumerate(b, 1):
            if ca == cb:
                cur.append(prev[j - 1] + 1)
                if cur[-1] > best:
                    best, end = cur[-1], i
            else:
                cur.append(0)
        prev = cur
    return a[end - best:end] if best else ""


def score(a, b, with_reason: bool = False) -> tuple:
    """两条启事（一条 lost、一条 found）有多像。返回 `(0~1, 理由列表)`。

    **类别相同 / 文字重合，至少要有一个**：地点和时间只是加分项。
      少了这道门，同一栋楼同一天丢的一把伞和一个保温杯会互相匹配
      （地点 0.20 + 时间 0.10 = 0.30，正好够阈值）—— 那正是「乱推」。
      现实里「同一个地方、同一天」每天都在发生，它不是证据。

    `with_reason=False` 时不写理由，也不做最长公共子串 —— 列表页要对
    几十条两两比一遍，那一步是这里最贵的。
    """
    reasons: list = []

    ca, cb = _cat(a), _cat(b)
    cat_same = bool(ca) and ca == cb

    # 文本：Dice 系数，对短句比 Jaccard 更宽容（一边多写两句话不该把分数拽到底）
    ga, gb = _grams_of(a), _grams_of(b)
    dice = 0.0
    inter = 0
    if ga and gb:
        inter = len(ga & gb)
        dice = 2.0 * inter / (len(ga) + len(gb))

    # 证据门：纯地点 + 时间不算匹配
    if not cat_same and dice < TEXT_GATE:
        return 0.0, []

    total = 0.0
    if cat_same:
        total += W_CAT
        if with_reason:
            reasons.append(f"都是「{ca}」")

    total += W_TEXT * dice
    if with_reason and inter >= 2:
        shared = _lcs(re.sub(r"\s+", "", (a.title or "") + (a.detail or "")),
                      re.sub(r"\s+", "", (b.title or "") + (b.detail or "")))
        if len(shared) >= 2:
            reasons.append(f"描述里都提到「{shared}」")

    # 地点
    pa, pb = _place_of(a), _place_of(b)
    if pa and pb:
        if pa == pb:
            total += W_PLACE_EQ
            if with_reason:
                reasons.append(f"同一地点：{a.place}")
        elif pa in pb or pb in pa:
            total += W_PLACE_IN
            if with_reason:
                reasons.append(f"地点相近：{a.place} / {b.place}")

    # 时间
    h = _hours_between(a.created_at, b.created_at)
    if h is not None:
        if h <= 24:
            total += W_TIME_DAY
            if with_reason:
                reasons.append("同一天")
        elif h <= 72:
            total += W_TIME_3DAY
            if with_reason:
                reasons.append("三天之内")

    # 主色（只有图片能给）
    if a.tone and a.tone == b.tone:
        total += W_TONE
        if with_reason:
            reasons.append(f"颜色接近：{a.tone}")

    return min(1.0, total), (reasons if with_reason else [])


def _cat(item) -> str:
    """这条启事的类别。列里没有就现算 —— 不回写实体。

    回写会让读路径把 ORM 对象标脏，一次列表查询顺手变成一堆 UPDATE。
    老数据（补列前发的）本来就是空串，这里现算一次也不贵。
    """
    return (getattr(item, "cat", "") or "") or cat_of(item.title, item.detail)


def _grams_of(item) -> set:
    g = getattr(item, "_m_grams", None)
    if g is None:
        g = _bigrams((item.title or "") + (item.detail or ""))
        try:
            item._m_grams = g
        except Exception:        # noqa: BLE001 —— 不允许挂属性也不影响正确性
            pass
    return g


def _place_of(item) -> str:
    """地名主干。整屏两两比较时这一步会被调上万次，所以缓存下来。"""
    p = getattr(item, "_m_place", None)
    if p is None:
        p = place_core(getattr(item, "place", ""))
        try:
            item._m_place = p
        except Exception:        # noqa: BLE001
            pass
    return p


def _prepare(item) -> None:
    """把这条启事的派生字段挂上去（二元组 / 地名），避免同一条被算很多遍。"""
    _cat(item)
    _grams_of(item)
    _place_of(item)


def find_matches(items: list, target, limit: int = 5,
                 min_score: float = MIN_SCORE) -> list:
    """在 `items` 里找与 `target` 像的，按分数降序返回 `[(item, score, reasons)]`。

    `items` 由调用方一次查出来（公告板本来就要这一屏的数据），
    这里不再打库 —— 一次比对几十条是纯字符串运算，比来回查库便宜得多。
    """
    _prepare(target)
    out = []
    for it in items:
        if it.id == target.id or it.kind == target.kind:
            continue
        _prepare(it)
        s, why = score(target, it, with_reason=True)
        if s >= min_score:
            out.append((it, s, why))
    out.sort(key=lambda x: (-x[1], -int(x[0].id)))
    return out[:limit]


def best_hits(items: list, limit: int = 3) -> dict:
    """整屏一起算：`{item_id: (最高分, 条数)}`，只对够像的返回。

    公告板卡片上的「可能匹配 N」就是它 —— 一次遍历一张表的两两组合，
    比「每张卡各发一个请求」省得多。上限 `limit` 是每条最多数几条，
    角标只显示数字，不需要全部。
    """
    for it in items:
        _prepare(it)
    hits: dict = {}
    n = len(items)
    for i in range(n):
        a = items[i]
        ca, ga, pa = _cat(a), _grams_of(a), _place_of(a)
        best, cnt = 0.0, 0
        for j in range(n):
            if i == j:
                continue
            b = items[j]
            if b.kind == a.kind:
                continue
            # 快速排除：类别不同、文字一个二字组都不重合、地名也不一样 ——
            #   剩下能拿到的只有时间(0.10) + 主色(0.05) + 地名包含(0.12)=0.27，
            #   够不到 MIN_SCORE(0.30)。整屏两两比较靠这一句把绝大多数配对挡掉。
            if (_cat(b) != ca and not (ga & _grams_of(b)) and _place_of(b) != pa):
                continue
            s, _ = score(a, b)
            if s >= MIN_SCORE:
                cnt += 1
                best = max(best, s)
        if cnt:
            hits[int(a.id)] = (round(best, 3), min(limit, cnt))
    return hits
