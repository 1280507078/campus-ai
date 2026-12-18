"""
失物招领图片识别功能：识别图片中的物品，生成标题和外观描述。

功能设计原则：
- 该功能旨在帮助用户减少输入，而非进行判断。
- 模型识别结果（如“像一把黑色雨伞”）允许用户修改。其核心价值在于：
  - 很多用户发布的失物招领启事仅描述为“丢了个东西”。
  - 标题和地点字段是公告板中最有效的信息。

必须遵守的边界条件：
1. 不读取个人信息。校园卡、学生证、快递单等物品上常包含姓名、学号、手机号、地址等信息。
   - 提示词中明确禁止输出这些信息；输出内容会经过 `_scrub_pii` 处理（直接删除长数字串、“姓名：”、“学号：”等片段）。
   - OCR 脱敏并非完全可靠，因此提示词也要求“看不清不猜测”——优先描述为“一张校园卡”。
2. 不猜测品牌型号。错误猜测品牌型号比不写更糟糕（影响认领匹配）。
3. 失败时必须降级。未配置 Key、模型超时、图片中无明确物品时，返回 `{"ok": false, "reason": ...}` 而非 5xx 错误——用户可自行输入。

模型选择：
- 仅使用名称中包含 `flash` 的免费模型（如 `flash-glm`）。
- 付费模型（如 `glm-4v`/`glm-4v-plus`）禁止用于候选链。
- 免费模型性能较弱（如将绿色圆凳误识别为“黄色行李箱”），准确度通过以下方式弥补：
  - 使用封闭词表限制类别（仅允许校园常见失物类别），减少模型自由发挥空间。
  - 仅询问“最可能被登在失物招领里的那一件”，避免模型逐个列举墙上的书籍。
  - 对输入图片进行预处理：长边压缩至 1024，按 EXIF 方向转正。
    - 手机直出的照片常带有 EXIF 方向信息（如横拍但文件为 90° 旋转），不转正会导致模型处理歪图。
    - 4000px 长边图片会显著增加处理时间，压缩至合理尺寸后（1~2 秒内处理）可提升效率。
  - `Pillow` 库为可选依赖（非 `requirements` 中的必需项）：
    - 无 `Pillow` 时直接发送原图，识别仍可用，但速度较慢且可能产生歪图。
"""
from __future__ import annotations

import base64
import io
import logging
import re

from config import settings
from services import lostfound_images as images
from services.glm import glm_vision
from services.llm_json import extract_json

logger = logging.getLogger(__name__)

VISION_TIMEOUT = 25.0        # 交互场景，不能等 90 秒
MAX_TITLE = 40
MAX_DETAIL = 100
MAX_SIDE = 1024              # 送模型前的最长边；再大只会更慢、更容易看歪

# 免费视觉模型。只放 flash，别偷偷加 glm-4v / glm-4v-plus（付费）。
FREE_VISION_MODELS = ("glm-4v-flash",)

# 校园里真会丢的东西。给模型一个**封闭词表**，比让它自由命名稳得多：
# 验证同一张保温杯，自由命名会写成「不锈钢直饮杯」「水杯子」「保温瓶」三种
# 而有了词表就固定落到「保温杯」。表里没有的走「其他」。
KINDS = (
    "雨伞", "水杯", "保温杯", "校园卡", "学生证", "身份证", "银行卡", "钥匙",
    "耳机", "充电宝", "数据线", "充电器", "U盘", "手机", "平板", "电脑",
    "手表", "手环", "眼镜", "书包", "钱包", "教材", "笔记本", "计算器",
    "篮球", "球拍", "外套", "帽子", "围巾", "行李箱", "雨衣", "水壶",
    "文具", "自行车", "其他",
)

# 提示词里的例子会被模型照抄，但这里抄的是「类别名」这种短名词，
# 不是成品句；即使被抄也不会造成「七天同一套」那类问题。
#
# 为什么单独要一个 `item` 布尔：让模型**先把「这算不算一件失物」说清楚**，
#   再谈是什么。只靠 kind 判断会出两种错（验证）：
#   教室里它写 kind=其他、title 空（没错，但代码把「其他」当标题印出来）；
#   食堂里它认真写「红色塑料勺子」（确实是勺子，可没人会登失物招领找它）。
#   多一个布尔，拒绝就变成一个明确的判断，而不是从字符串里猜。
#
# 按 71 张网图测评改的三处（每一处都对着真实错例）：
#   ① 白底封面被拒 —— 模型把「书籍封面」这种**拍法**当成截图（教材 2/3 空）；
#      写明「白底商品图/封面立绘里的一件实物仍是那件东西」。
#   ② 成排的蓝色课桌椅被认成「蓝色书包」（教室组误报）—— 加了家具专门一段。
#   ③ 假聊天生成器的界面被认成「黑色智能手机」—— 屏幕内容单独一段，
#      并要求 scene 对截图写「截图…」，代码据此兜一道（见 _SCENE_SCREEN）。
PROMPT = """你是校园失物招领公告板的助手。看这张图，判断**最可能被登在失物招领里**的那件物品。

只输出一个 JSON 对象，不要解释，不要 markdown：
{"scene": "画面整体是什么", "item": true 或 false, "kind": "类别", "title": "物品名称", "detail": "外观描述"}

scene 先说清楚这是什么场合，20 字以内（如「教室」「食堂餐盘」「桌面上的东西」「街景」）。
如果画面主要是一张**屏幕内容**（聊天记录、网页、App 页面、软件对话框、按钮面板），
scene 就以「截图」开头（如「截图：微信聊天」）。

判定 item。**先看「这是不是一个场所 / 一排家具」，不是了再看「这是什么物品」**：
- false —— 下面这些都不是一件失物：
  · 场所与家具：教室、机房、自习室、办公室、食堂、宿舍、走廊、街道、风景、商店；
    场地里**成排或成套**的课桌、椅子、凳子、讲台、柜子、货架、门窗、床。
    它们有腿、有靠背、固定在地面，椅背上有提手一样的洞也拿不走。
    成排出现的一律 false —— 没人会去失物招领认领一把椅子。
  · 人（自拍、合影）。
  · **屏幕内容**：聊天记录、网页、App 页面、软件对话框、按钮面板。
    哪怕画面里有一个手机外框，只要主角是屏幕上的字和按钮，就是截图。
  · 餐食与餐具、商品海报。
- true：画面里**单独摆着**的一件能拿走的个人物品（伞、杯、卡、钥匙、耳机、包、
  眼镜、电子设备、书、衣服、球拍……）。自行车、电动车能骑走，也算。
  白底商品图、网店图、封面立绘里的那一件，仍然是那件东西，不是截图。

★ 纯色或白底上只摆着一件东西（商品图、样机图、书的封面、证件正面），
  那是这件东西本身 —— item=true，别因为「背景空、像展示图」就拒。
  只有纸面上印着广告语、价格、大段排版的宣传海报才算 false。

item 为 true 时再填这些：
- kind 必须从下面的词里原样选一个；确实是物品但表里没有，才写「其他」：
""" + "、".join(KINDS) + """
- title 按「数量 + 颜色/材质 + 物品」写 6~14 个字。
- detail 不超过 60 字：颜色、材质、明显标记（贴纸、挂件、磨损、刻字）。
  不写它放在哪、不写推测；没有别的好写就只写颜色和材质，不要写「无明显标记」。

其他要求：
- 只写画面里**占主要面积**的那一件。角落里的、被虚化的、只露出一角的东西不写；
  东西和它的配件、线、挂绳一起出现时，写那件东西本身（充电宝带着数据线就写充电宝）。
- 同类东西很多时（一墙的书、一排杯子、一排自行车），只写这一类，不要数数量。
- 书、教材、证件、包装盒的封面 / 正面都算物品：哪怕只有正面、看不到书脊和厚度，
  也是那本书；封面上印着一大片字也不影响。别当成海报或截图拒掉。
- 手机、平板本身算物品（能看到机身和边框）。只有把屏幕内容截下来的一张图
  （没有机身）才不算。
- **绝对不要**输出或转写任何姓名、学号、身份证号、手机号、卡号、二维码内容、
  宿舍地址、条形码数字。证件类只写类型名。
- 不猜品牌、型号、价格。看不清就写宽泛一点。
- item 为 false 时，kind、title、detail 都写空字符串。"""

# 场所 / 人物 / 截图类：模型偶尔会把「教室」当物品写出来，这里兜一道。
_NOT_ITEM = re.compile(
    r"教室|食堂|宿舍楼|图书馆|走廊|操场|街道|马路|风景|天空|建筑|"
    r"自拍|合影|人物|男生|女生|同学|截图|聊天|对话|文字|界面|菜单|"
    r"文档|表格|海报|广告|网页|二维码|课桌|书桌|椅子|凳子|柜子|书架|床铺")
# 一个「什么东西」的标题至少要有个量词或名词感：全是「图」「画面」的不算
_EMPTY_TITLE = {"", "无", "none", "null", "物品", "图片", "照片", "物品图片"}

# 模型自己说了「画面是屏幕内容」，那 item 就不该是 true。验证一例：
#   假聊天生成器的界面上画了个手机外框，它填 kind=手机、title=黑色智能手机，
#   而 scene 实际写着「微信聊天界面」。以 scene 为准 —— 一张真的手机照片
#   不会把「聊天界面」当成整个画面。
_SCENE_SCREEN = re.compile(r"截图|聊天|对话|网页|界面|弹窗|按钮|菜单")

# 家具类启事与高混淆类别的识别问题：成排的蓝色课桌椅被误识别为“蓝色书包”（发生两次）。   提示词已经在源头拦了，这里只兜「detail 自己招了」的那种。
_FURNITURE_CLUE = re.compile(r"靠背|椅背|椅腿|四条腿|四腿|扶手|椅面|桌腿|课桌|椅子|凳子|成排|一排排|连体")
_FURNITURE_CONFUSABLE = {"书包", "行李箱", "外套"}

# 「无明显标记」是废话：占字数、对认领毫无帮助，模型却爱写。
_DULL_TAIL = re.compile(r"[，,、。;；]?\s*(无|没有|未见|无明显)(任何)?(明显|特殊|可见|其他)?(标记|特征|图案|文字|装饰)")

_PII_PATTERNS = [
    re.compile(r"\d{6,}"),                       # 学号 / 卡号 / 手机号这类长数字
    re.compile(r"(姓名|学号|身份证号?|手机号?|卡号|宿舍|地址)\s*[:：]?\s*[^\s，。；;,]+"),
]
_WS = re.compile(r"\s+")


def _scrub_pii(text: str, limit: int) -> str:
    s = str(text or "").replace("\n", " ")
    for pat in _PII_PATTERNS:
        s = pat.sub("", s)
    s = _WS.sub(" ", s).strip(" \"'“”‘’·,，。;；")
    return s[:limit].strip()


def _vision_models() -> tuple[str, ...]:
    """
候选模型选择：
- 优先使用配置中名称包含 `flash` 的模型。
- 若不满足条件，则回退至免费模型。

模型选择逻辑：
- 用户明确要求禁止使用付费模型。因此，即使配置中指定 `glm-4v`，也会被 `"flash" in m` 条件拦截，最终使用免费模型。
"""
    preferred = (getattr(settings, "GLM_VISION_MODEL", "") or "").strip()
    chain = [preferred, *FREE_VISION_MODELS]
    return tuple(dict.fromkeys(m for m in chain if m and "flash" in m.lower()))


def _prepare(raw: bytes) -> bytes:
    """
模型输入前的图片预处理：
- 按 EXIF 方向转正。
- 将长边压缩至 `MAX_SIDE`。
- 去除元数据。

预处理目的：
- 手机直出照片常带有 EXIF 方向信息（如横拍但文件为 90° 旋转），不转正会导致模型处理歪图。
- 4000px 长边图片会显著增加处理时间，压缩后可提升效率。
- 压缩并重新编码为 JPEG（质量 85）—— 观感无差别，体积通常减少至十分之一。
- `Pillow` 库为可选依赖（非 `requirements` 中的必需项）：
  - 无 `Pillow` 时直接发送原图，识别仍可用，但速度较慢且可能产生歪图。
"""
    try:
        from PIL import Image, ImageOps
    except Exception:            # noqa: BLE001 - 缺 Pillow 不是错误，降级即可
        return raw
    try:
        im = Image.open(io.BytesIO(raw))
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            # 透明底直接转 RGB 会变成黑底，深色物品就糊成一团：
            # 先铺一张白纸再贴上去（公告板本来就是白底）。
            im = im.convert("RGBA")
            canvas = Image.new("RGB", im.size, (255, 255, 255))
            canvas.paste(im, mask=im.split()[-1])
            im = canvas
        elif im.mode != "RGB":
            im = im.convert("RGB")
        im.thumbnail((MAX_SIDE, MAX_SIDE))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=85, optimize=True)
        out = buf.getvalue()
        return out or raw
    except Exception as e:       # noqa: BLE001 - 图坏了就让模型自己去看
        logger.info("失物识图预处理跳过：%s: %s", type(e).__name__, e)
        return raw


def _clean(obj: dict) -> dict:
    """把模型输出收成 (title, detail)。宁缺毋滥：拿不准就当没认出来。"""
    reject = {"ok": False, "reason": "图里没看出明显的物品，自己写一下也行"}
    flag = obj.get("item", None)
    scene = _scrub_pii(obj.get("scene", ""), 30)
    kind = _scrub_pii(obj.get("kind", ""), 20)
    title = _scrub_pii(obj.get("title", ""), MAX_TITLE)
    detail = _DULL_TAIL.sub("", _scrub_pii(obj.get("detail", ""), MAX_DETAIL)).strip("，,、 ")

    if kind not in KINDS:                 # 词表外的类别名不可信，丢掉
        kind = ""
    # ① 模型明确说了「这不是一件可以丢的东西」——直接认这个判断
    if flag is False or str(flag).strip().lower() in ("false", "否", "不是", "0"):
        return reject
    # ② 它自己说画面是屏幕内容（聊天、网页、软件界面），那 item 就不该是 true。
    #    例：假聊天生成器上画了个手机外框，它填了「黑色智能手机」。
    if _SCENE_SCREEN.search(scene):
        return {"ok": False, "reason": "这看着是一张截图或界面，自己写一句更快"}
    # ③ 兜一道：类别或标题是场所 / 人物 / 截图 / 家具，等于没认出物品
    if _NOT_ITEM.search(kind) or _NOT_ITEM.search(title):
        return reject
    # ④ 标题空时用类别名补位，但「其他」不是名字（印出来就是「其他」两个字）
    if title.lower() in _EMPTY_TITLE:
        if kind and kind != "其他":
            title = kind
        else:
            return reject
    if len(title) < 2:
        return reject
    # ⑤ 家具：类不要写着包 / 外套，detail 自己又说靠背、四条腿、成排 —— 那是椅子
    if kind in _FURNITURE_CONFUSABLE and _FURNITURE_CLUE.search(f"{title} {detail}"):
        return reject
    # 描述里把标题又抄一遍没有意义（「一把黑伞 / 一把黑伞，伞面是黑的」）
    if detail and title and (detail.startswith(title) or detail == title):
        detail = detail[len(title):].lstrip("，,。;；:： ")
    # kind 不进接口（schema 里没有，Pydantic 会丢掉），但保留给测试与
    # 「同类启事」使用 —— 标题可能只写书名（「大学物理(上)」），类别才是可比的。
    return {"ok": True, "title": title, "detail": detail, "kind": kind}


async def recognize(url: str) -> dict:
    """
识别已上传图片的功能。

返回值：
- 成功时返回 `{"ok": True, "title": ..., "detail": ...}`。
- 失败时返回 `{"ok": False, "reason": ...}`（直接向用户展示原因）。
"""
    try:
        raw = images.read(url)
    except ValueError as e:
        return {"ok": False, "reason": str(e)}
    return await recognize_bytes(raw)


async def recognize_bytes(raw: bytes) -> dict:
    """
识别上传后的图片字节（测试时直接输入文件字节调用此接口）。

返回值：
- 同 `recognize`。
"""
    if not raw:
        return {"ok": False, "reason": "这张图打不开，重新上传试试"}

    # 只把**图片本身**喂给模型：文件名是 UUID，不含原文件名里的个人信息。
    b64 = base64.b64encode(_prepare(raw)).decode("ascii")
    models = _vision_models()
    if not models:
        return {"ok": False, "reason": "AI 暂时没空，自己写一下也行"}
    text = await glm_vision(b64, PROMPT, timeout=VISION_TIMEOUT, max_tokens=400,
                            models=models, temperature=0.0)
    if not text:
        return {"ok": False, "reason": "AI 暂时没空，自己写一下也行"}

    obj, _truncated = extract_json(text)
    if not isinstance(obj, dict):
        logger.info("失物识图返回看不懂：%s", text[:120])
        return {"ok": False, "reason": "这张图没认出来，自己写一下也行"}

    return _clean(obj)
