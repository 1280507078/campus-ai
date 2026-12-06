"""Pydantic 请求/响应模型。"""
from pydantic import BaseModel, Field, field_validator
from typing import Optional, List, Any
from datetime import date as ddate


def norm_date(v: str) -> str:
    """把用户传来的日期规范成 "YYYY-MM-DD"；**不合法就返回空串**（= 没有日期）。

    为什么不抛异常：待办的截止日期是个**可空**字段，前端可以留空。
    为了一个填错的日期让整个请求 422，用户体验比"这个日期没存上"更差。
    空串在下游一律解释成「没有截止日期」，不会变成 0001-01-01 这种假日期。
    """
    s = str(v or "").strip()
    if not s:
        return ""
    parts = s.split("-")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return ""
    y, m, d = parts
    if len(y) != 4 or len(m) != 2 or len(d) != 2:
        return ""
    try:
        ddate(int(y), int(m), int(d))
    except ValueError:
        return ""
    return s


class UserCreate(BaseModel):
    """注册：只需要用户名 + 密码；昵称由后端按用户名生成（页面仍保留昵称展示位）。

    两次密码是否一致由前端校验，后端不做无意义的中转字段。
    """
    username: str = Field(..., min_length=2, max_length=32)
    password: str = Field(..., min_length=6, max_length=64)
    # 与 users.nickname（String(64)）对齐：注册接口不展示昵称输入框，
    # 但接口本身可被直接调用，超长昵称在 MySQL 上同样会 500。
    nickname: Optional[str] = Field("", max_length=64)


class UserLogin(BaseModel):
    username: str
    password: str


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class ProfileUpdate(BaseModel):
    """改昵称：用户名不可改，昵称可改，且要与全站显示名（用户名 + 昵称）不重复。"""
    nickname: str = Field(..., min_length=2, max_length=32)


class PasswordChange(BaseModel):
    """改密码：必须验证旧密码。"""
    old_password: str = Field(..., min_length=1, max_length=64)
    new_password: str = Field(..., min_length=6, max_length=64)


class EmailIn(BaseModel):
    """绑定邮箱 / 找回密码时填的邮箱。长度上限与 users.email 一致。"""
    email: str = Field("", max_length=128)


class EmailBindIn(EmailIn):
    """绑定 / 修改找回密码的邮箱：**要当前密码**。

    只凭邮箱即可修改会绕过「改密码要旧密码」这道门：拿到一枚 token 的人
      先绑自己的邮箱，再走「忘记密码」收码重设，全程不需要旧密码。
      邮箱是**账号的找回凭据**，改它必须与改密码同级：都要求证明是本人。
    """
    password: str = Field("", max_length=64)


class ResetPasswordIn(BaseModel):
    """凭邮箱验证码重设密码。两次新密码由前端比，后端只收一次。"""
    email: str = Field("", max_length=128)
    code: str = Field("", max_length=16)
    new_password: str = Field(..., min_length=6, max_length=64)


class AccountDelete(BaseModel):
    """注销账号：必须输入密码确认，删除后不可恢复。"""
    password: str = Field(..., min_length=1, max_length=64)


# ---- 扫码登录（演示级，实现见 services/scan_login.py）----

class ScanCreateOut(BaseModel):
    """申请二维码票据的返回。ticket 不含任何用户信息，可安全显示在二维码里。"""
    ticket: str
    expires_in: int                   # 有效秒数


class ScanStatusOut(BaseModel):
    """二维码状态：pending 待扫 / scanned 已扫待确认 / confirmed 已确认 / expired 已过期。"""
    status: str
    expires_in: int = 0
    scanned: bool = False             # 手机是否已经扫到（前端据此换文案）


class ScanConfirmIn(BaseModel):
    """手机端确认：带上二维码里的票据。"""
    ticket: str = Field(..., min_length=1, max_length=128)


class CourseIn(BaseModel):
    """一条课程或活动。date 为真实日期（按日期区分），星期几由前端推导。

    ## 为什么经纬度要用「宽松解析」而不是直接 `Optional[float]`

    前端保存课表时，会把**从后端读回来的行**原样提交（用户可能只改了一格）。
    而从 SQLite 读出来的 `lng/lat` 是**字符串**（如 `"119.447887"`），
    教学楼被清空或选了没收录的楼时更会变成**空串 `""`**。

    这种 `""` 用 `Optional[float]` 直接解析会失败：
        float("") -> ValueError -> Pydantic 报 422
    而课表保存是**一批一起提交**的，只要有一条脏数据，
    **整批都存不进去** —— 表现为「保存失败 / 后端连不上」，
    实际只是某一格的教学楼没填。这种情况很隐蔽，所以在入口处就抹平掉。

    解析规则：能转数字就转；空串 / None / "null" / 非法值一律当 None（表示"没有坐标"）。
    坐标本来就是可选的（查不到楼就不给坐标，导航时才按楼名查表），
    所以这里**丢掉一个坏坐标比让整批保存失败要好得多**。
    """
    date: str = Field(..., description="YYYY-MM-DD")
    type: str = Field("course", max_length=8)   # course=课程 / activity=活动
    slot_order: Optional[int] = 0     # 对应 time_slots.order_no；活动可为 0
    start: str = Field("", max_length=8)        # "08:10"
    end: str = Field("", max_length=8)          # "08:55"
    # 这些 max_length 必须与 `models/orm.py:Course` 的列宽一致。
    #   SQLite 不校验 VARCHAR 长度，写 300 字的课名也能成功；换到 MySQL 就是
    #   `1406 Data too long for column 'name'` → 500，而且整批课表都存不进去。
    #   在入口挡住，两种库的行为才一致。
    name: str = Field(..., max_length=64)
    teacher: str = Field("", max_length=32)
    location: str = Field("", max_length=64)    # 教室，如 "博文楼-301"
    building: str = Field("", max_length=32)    # 教学楼，如 "博文楼"
    # 上课周次原始串（如 "2-3,6-8周(全部)"）。**空 = 每周都上**。
    # 与 ImportedCourse.weeks 同名同义，前端导入/保存时原样来回带。
    weeks: str = Field("", max_length=128)
    lng: Optional[float] = None       # 教学楼经度（由前端按教学楼自动带出）
    lat: Optional[float] = None       # 教学楼纬度

    @field_validator("date")
    @classmethod
    def _valid_date(cls, v):
        """上课日期必须是 YYYY-MM-DD。

        这一格必须校验：不校验时 `{"date": ""}` 也能存进库，前端
          `weekdayOf()` 会算出 NaN，那一条在页面上永不出现（等于课丢了）；
          「沿用上周」读它时 `date.fromisoformat` 抛 ValueError，整个接口 500。
          在入口挡住，错误才落在提交那一刻，并能指名是哪一条。
        """
        s = norm_date(v)
        if not s:
            raise ValueError("上课日期格式应为 YYYY-MM-DD")
        return s

    @field_validator("lng", "lat", mode="before")
    @classmethod
    def _tolerant_coord(cls, v):
        """把 ""/None/"null"/非法值统一归成 None，能转数字就转。"""
        if v is None:
            return None
        if isinstance(v, str):
            s = v.strip()
            if not s or s.lower() in ("null", "none", "undefined", "nan"):
                return None
            try:
                return float(s)
            except ValueError:
                return None          # 脏数据 -> 当没有坐标，别拖垮整批保存
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    @field_validator("slot_order", mode="before")
    @classmethod
    def _tolerant_slot(cls, v):
        """slot_order 同理：空串 / 非法值归成 0（活动就是 0）。"""
        if v is None:
            return 0
        if isinstance(v, str):
            s = v.strip()
            if not s or s.lower() in ("null", "none", "undefined"):
                return 0
            try:
                return int(float(s))
            except ValueError:
                return 0
        try:
            return int(v)
        except (TypeError, ValueError):
            return 0


class TimetableUpdate(BaseModel):
    """整表保存：`start`/`end` 是这次提交**覆盖**的日期区间。

    为什么不能只靠 courses 推区间：用户把某天最后一门课
      删掉之后，提交里就没有那天的日期了 —— 推出来的区间不含它，服务端不会删，
      刷新后那门课又回来了；把**整段都删空**时更直接：courses=[] → 一天都推不出来
      → 一个字节都不会删。前端本来就知道自己在看哪一段（整个学期），由它说清楚。
     不传时仍按老口径（用课程里最小/最大日期）兜底，老客户端不受影响。
    """
    courses: List[CourseIn] = []
    start: str = ""
    end: str = ""

    @field_validator("start", "end")
    @classmethod
    def _span(cls, v):
        return v if v is None else norm_date(v)


class ImportImageIn(BaseModel):
    """课表截图导入：前端把图片转成 dataURL 或纯 base64 传过来。

    image 允许带 `data:image/png;base64,` 前缀，后端会自动剥掉；
    参考周一是给模型做「周一=哪天」的锚点，让返回的 date 直接可用。
    """
    image: str = Field(..., description="base64 或 dataURL")
    monday: str = ""                  # 当前浏览周的周一 YYYY-MM-DD（可空）


class ImportedCourse(BaseModel):
    """识别出来的一条课程。uncertain 列出这行里没看清/对不上的字段名。"""
    date: str = ""
    weekday: Optional[int] = None     # 1=周一 ... 7=周日（模型给出，用于日期换算）
    slot_order: Optional[int] = None  # 第几节（从 1 数）
    start: str = ""
    end: str = ""
    name: str = ""
    teacher: str = ""
    building: str = ""
    location: str = ""
    # 上课周次原始串（教务表格里那一列，如 "1周(全部)" / "2-3,6-8周(全部)"）。
    # 后端**只透传不解析** —— 「第几周」的判断依赖前端当前浏览的是哪一周，
    # 后端解析了也用不上，反而多一层可能出错的地方。
    # 图片识别那条路不会给这个字段（模型读不出周次），默认空 = 每周都上。
    weeks: str = ""
    # 这门课**横跨几个小节**（连堂）。
    #
    # 为什么需要这个字段：教务表格的节次列写法有两种模板 ——
    #   ① 每行一个小节（数字 1..12 连续，每个数字都可能出现课）
    #      -> span = 1
    #   ② 「一大节两行」（课名行 + 教室行，课程单元格上下合并）
    #      -> 节次列的 1、2 是同一大节的两个小节，课实际占 2 格，span = 2
    #
    #   模板 ② 如果按 1 导入，课会落到第一、三、五…节上，表现为
    #   「每格只有一节、隔一格才有课」，与课表上「连堂两节」的观感不符。
    #   解析器（services/timetable_excel.py）已经判好并透传到这里。
    slot_span: int = 1
    uncertain: List[str] = []
    # 这一条的识别置信度（0.1~1.0）。由「存疑字段个数 + 两类严重项」算出，
    # 只用于前端排序/提示，不参与保存判断 —— 存不存仍由用户确认。
    confidence: float = 1.0


class ImportImageOut(BaseModel):
    ok: bool = True
    courses: List[ImportedCourse] = []
    warnings: List[str] = []          # 整体性问题（如「有 3 处课程名没认出来」）
    slots: List[int] = []             # 图片里出现的节次数（前端据此对号入座）
    model: str = ""                   # 实际命中的视觉模型，便于排查
    raw: str = ""                     # 模型原始输出，识别错时可对照


class ImportSheetIn(BaseModel):
    """课表表格导入：前端把 .xls / .xlsx 转成 base64 传过来。

    为什么不直接收 multipart 文件：
        前端是零构建环境，多传一个文件字段就要改 api() 封装；
        而课表表格本身很小（32KB），base64 后也才 43KB，
        走和其它接口一致的 JSON 通道最省事。

    name 只用来判断扩展名（.xls 用 xlrd、.xlsx 用 openpyxl），
    monday 是当前浏览周的周一，用于把「星期几」换算成具体日期。
    """
    data: str = Field(..., description="表格文件的 base64（可带 dataURL 前缀）")
    name: str = ""                    # 原始文件名，用于判断 xls / xlsx
    monday: str = ""


class ImportSheetOut(BaseModel):
    """表格解析结果。字段与 ImportImageOut 对齐，前端可复用同一套核对流程。"""
    ok: bool = True
    courses: List[ImportedCourse] = []
    warnings: List[str] = []          # 整体性问题（多 sheet、缺地点等）
    sheet: str = ""                   # 实际解析的工作表名
    slots: List[int] = []             # 表格里出现的节次数


class TimeSlotOut(BaseModel):
    order_no: int
    label: str
    start: str
    end: str
    period_type: str
    region: str = "both"
    start_south: str = ""             # 南区开始（空=同 start）
    end_south: str = ""
    start_north: str = ""             # 北区开始（空=同 start）
    end_north: str = ""


class PlanCourse(BaseModel):
    """前端传来的单条课表记录（只带生成计划需要的字段）。

    **planner.py 里读到的每个字段都必须在这里声明**。
      这条规则已经出现过两次，每次都是同一个形状：
        · 漏了 `weeks` → `_course_on_date` 读不到周次，
          「下周六有没有钢琴课」答错；
        · 漏了 `teacher` → `_quick_reply` 读 `c.teacher` 直接
          AttributeError → **500**（只要前端带上课程列表就必现）。
      根因是「Pydantic 模型不会因为多了个属性就报错，只会因为**少了**属性
      在你读它的时候炸」。所以加字段的标准只有一个：
      **planner.py 里出现过 `c.xxx` 就加一个 `xxx`**。
    """
    date: str = ""
    type: str = "course"
    start: str = ""
    end: str = ""
    name: str = ""
    # 任课教师：`quick_answer("course")` 答「谁教」要用。
    #   前端不带就是空串（答案是"课表里没登记任课教师"，属实）。
    teacher: str = ""
    building: str = ""
    location: str = ""
    # 周次：课「哪几周上」全在这一个字段里（date 只提供星期几）。
    #   前端不传不报错，但漏了它 `_course_on_date` 会把这条当成"每周都上"，
    #   问「下周六有没有钢琴课」就会答错。
    #   这个字段与 planner.py 里的 `c.weeks` 是**一对**：那边照读、这边不声明，
    #   只要前端带课表上来就 AttributeError → 500。
    weeks: str = ""


class PlanRequest(BaseModel):
    goal: str = ""
    days: int = 7
    # 学生画像：让计划贴合「大学生」而不是泛泛而谈
    major: str = ""          # 专业
    grade: str = ""          # 年级（大一/大二…）
    # 关键字段：前端**主动把课表传上来**，后端「传什么就用什么」，数据库只作兜底。
    #    只读 Course 表不够：「刚导入/刚编辑、还没点保存」或「只想临时生成一次」时，
    #    数据库里没有数据，AI 看到的是空课表，会回答「你还没有添加任何课程」。
    courses: List[PlanCourse] = []
    # 学业规划页是对话式，请求里要带历史对话。
    #   形如 `[{"role": "user", "content": "..."}, {"role": "assistant", "content": "..."}]`，
    #   由前端把**当前这条之前**的消息发上来（当前这条在 goal 里，别重复发）。
    #   后端只用其中的 **user 原文**（见 routers/planner.py 的说明）：
    #      计划正文动辄两三千字，把历史 assistant 全文回灌既贵又没用。
    history: List[dict] = []


class AgentStep(BaseModel):
    """Agent 的一次工具调用（用于在前端展示「它到底干了什么」）。

    Agent 和「黑盒问答」最直观的区别就在这里：调用过程对用户可见 ——
    「先查了你的课表 → 又算了这 7 天的空档 → 顺手看了下天气 → 才动笔」。
    """
    tool: str                       # 工具名，如 find_free_slots
    args: dict = {}                 # 模型传进来的参数
    ok: bool = True                 # 是否执行成功
    summary: str = ""               # 一句话结果摘要（给人看，不是原始 JSON）
    # 检索类工具专用：`ok` 说的是「跑通没有」，`hit` 说的是「有没有这一条」。
    # 两者必须分开 —— 查过但没收录也是成功执行，可它不该画成绿勾。
    hit: bool = True
    # 命中的原文片段（source / section / text），前端折进「查看依据」，
    # 让学生能核对答案出自哪一段，而不是只看一句「命中 2 篇」。
    #
    # 这里是白名单：往 trace 里塞的键必须在这声明，pydantic 会静默丢掉其余字段
    #    （`hit` 被静默丢掉时，前端画不出灰点，拒答和查到看起来一样）。
    snippets: List[dict] = []


class PlanResponse(BaseModel):
    plan: str
    # 默认空列表：AI 不可用、降级到本地规则计划时这里就是空的，
    #    前端据此决定要不要渲染「Agent 调用记录」那一段（空的不该显示一个空框）。
    trace: List[AgentStep] = []


class ChatIn(BaseModel):
    message: str
    history: List[dict] = []
    # 「换一句」时带上没接住的那条回复。**只在它确实出现在 history 里时才生效**
    # （见 emotion.py 的 _safe_avoid）—— 否则这就是一个能把任意文字塞进系统提示词的入口。
    avoid: str = ""


class ChatOut(BaseModel):
    reply: str
    # 危机档位（"" / high / ideation / third_party）。前端据此渲染求助卡，
    #   把热线做成可点的 tel: 按钮 —— 这类信息必须能被一眼看到，不能埋在正文里。
    #   这三个字段是白名单：不在这里声明，pydantic 会静默丢掉。
    crisis: str = ""
    resources: List[dict] = []
    # 事务型问题的转介入口，形如 {"label": "去地图导航", "href": "nav.html"}。
    #   情绪页不接工具，食堂/失物/课表/排计划答不准，固定回复里指到对应页面；
    #   前端把它渲染成气泡下方的一个站内链接。空 dict = 不转介。
    suggest: dict = {}


class AssessIn(BaseModel):
    """提交一次测评的答卷。

    只收 `scale` + `answers`，**不收前端算好的分数**：
       分数由后端按量表重新算，否则改一下请求体就能伪造「我很健康」。
    """
    scale: str = "phq-full"
    answers: List[int] = []          # 各题分值（DISC 的答案是"选哪两个词"，不入库）


class AssessOut(BaseModel):
    result: dict


# ---- 心情日历 --------------------------------------------------------
# 这份白名单是**前后端唯一口径**：前端 js/mood-data.js 的 MOOD_KEYS 必须一字不差。
# 为什么不让前端随便传字符串：心情是有限集合，自由文本会让「按月统计开心天数」
# 这类事做不了，而且前端一旦改了 key（比如 happy -> joy），老数据就读不出来了。
MOOD_KEYS = ("happy", "excited", "grateful", "calm", "meh", "bored",
             "tired", "shy", "confused", "sad", "anxious", "angry")


class MoodIn(BaseModel):
    """记录某一天的心情。day 是**本地日期**（前端算好），不是时间戳。"""
    day: str
    mood: str

    @field_validator("day")
    @classmethod
    def _day(cls, v: str) -> str:
        s = norm_date(v)
        if not s:
            raise ValueError("日期格式应为 YYYY-MM-DD")
        return s

    @field_validator("mood")
    @classmethod
    def _mood(cls, v: str) -> str:
        s = str(v or "").strip().lower()
        if s not in MOOD_KEYS:
            raise ValueError("未知的心情")
        return s


class MoodOut(BaseModel):
    day: str
    mood: str


class MoodListOut(BaseModel):
    days: int
    count: int
    items: List[MoodOut]


# ---- 心情记录（每天一段话） ------------------------------------------
# 上限 500 字：长于一屏就没人读了，而且这一栏的用法是"记两笔"，
# 不是写日记。前端 textarea 的 maxlength 与这里必须是同一个数。
NOTE_MAX_LEN = 500


class MoodNoteIn(BaseModel):
    """写某一天的心情记录。day 与 MoodIn 同口径（本地日期字符串）。"""
    day: str
    text: str

    @field_validator("day")
    @classmethod
    def _day(cls, v: str) -> str:
        s = norm_date(v)
        if not s:
            raise ValueError("日期格式应为 YYYY-MM-DD")
        return s

    @field_validator("text")
    @classmethod
    def _text(cls, v: str) -> str:
        s = str(v or "").strip()
        if not s:
            raise ValueError("内容不能为空")
        if len(s) > NOTE_MAX_LEN:
            raise ValueError(f"最多 {NOTE_MAX_LEN} 字")
        return s


class MoodNoteOut(BaseModel):
    day: str
    text: str
    updated_at: str = ""


class MoodNoteListOut(BaseModel):
    count: int
    items: List[MoodNoteOut]
    # 有记录的**所有日期**（升序，只有日期不带正文）。
    # 列表本身只给最近 N 条；但心情日历能翻到很久以前，点那一天时要能知道
    # 「这天写过没有」—— 否则旧记录一律显示成空白，用户会以为丢了。
    days: List[str] = []


class NavIn(BaseModel):
    origin: str                      # "lng,lat"
    destination: str                 # "lng,lat"


# ---- 食堂档口（参考数据，公开只读）----------------------------------

class StallOut(BaseModel):
    id: int
    floor: int = 1
    name: str
    hours: str = ""                  # 空 = 营业时间待采集，前端显示「时间未知」
    price: Optional[int] = None      # None = 未采集
    signature: str = ""
    photo: str = ""
    note: str = ""


class CanteenBrief(BaseModel):
    key: str
    name: str
    short: str = ""
    floors: int = 1
    note: str = ""
    stallCount: int = 0
    # 列表页要「一眼看出这个食堂有什么」，两样都从档口表里取，不做新采集：
    #   covers = 前三个档口照片（卡片版式拼一张封面；没有照片时是空列表）
    #   top = 前三个档口名（列表版式下面那行「馋小玥 · 水果超人 · …」）
    covers: List[str] = []
    top: List[str] = []


class CanteenListOut(BaseModel):
    canteens: List[CanteenBrief] = []


class CanteenDetailOut(BaseModel):
    key: str
    name: str
    short: str = ""
    floors: int = 1
    note: str = ""
    stalls: List[StallOut] = []


class TagVoteIn(BaseModel):
    """给某个档口的某个标签加一 / 取消。`on` 只能二选一，不提供「再加一次」。"""
    stall_id: int = Field(..., gt=0)
    tag: str = Field(..., min_length=1, max_length=32)
    on: bool



# ---- 情绪趋势 --------------------------------------------------------

class TrendPoint(BaseModel):
    at: str                          # ISO8601（UTC，带 Z；前端转本地时区显示）
    depression: int                  # 抑郁维度 0..12
    anxiety: int                     # 焦虑维度 0..12
    overall: int                     # = max(depression, anxiety)，与前端口径一致


class TrendOut(BaseModel):
    days: int
    maxScore: int = 12
    count: int = 0
    points: List[TrendPoint] = []


# ---- 测评记录（按量表取历史，SCL-90 用）----------------------------------
#
# 为什么不在 TrendPoint 上扩展：SCL-90 是 1~5 的均分 + 十项因子，和 PHQ 的
# 0~27 总分不是一把尺子，硬塞进同一条曲线只会误导。所以另给一个「纯记录」的口子：
# 只回每次测评自己那几个数（总分 / GSI / 阳性项目 / 等级），前端按量表分栏展示。

class AssessHistoryItem(BaseModel):
    at: str                          # ISO8601（UTC，带 Z）
    scale: str
    total: int = 0                   # SCL-90 总分 90~450
    gsi: float = 0                   # 总均分 1~5
    positive: int = 0                # 阳性项目数（≥2 分的题）
    level: str = ""                  # 平稳 / 轻度 / 中度 / 偏重
    max: int = 450


class AssessHistoryOut(BaseModel):
    scale: str
    days: int
    count: int = 0
    items: List[AssessHistoryItem] = []


# ---- 首页「一句」（AI 生成的短句）--------------------------------------
# 一次给几条、前端排队展示 —— 每点一次「换一句」就调一次模型太贵，
# 生成的这批用完了再取下一批。

class QuoteOut(BaseModel):
    quotes: List[str] = []
    source: str = "local"            # ai = 模型生成；local = 兜底文案


# ---- 待办 ------------------------------------------------------------
#
# 待办 = **没有时间点**的一件事。一旦定了日期 + 节次，它就「放进时间表」
# 变成一条 activity（见 routers/todo.py），这里用 placed / placed_label 回显那次转化。
# 刻意**没有** priority / 逾期 / 连续天数 这类字段 —— 那是待办 App 的标准套路，
#    但会把"没做完"变成压力源，和情绪陪伴的定位打架。

# 待办的几个类型。按「这堆事是什么」分，不按紧急程度分 ——
#   「紧急 / 重要」那一套会把界面变成打分板，和本模块的定位冲突。
TODO_TAGS = ("作业", "考试", "社团", "生活", "学习")


class TodoIn(BaseModel):
    """新建待办。

    **没有 source 字段**：这个接口只服务前端，写进去的一律是 `source="user"`。
    `source="agent"` 由 学业规划的工具直接落库（见 services/study_agent.py）——
    让客户端自己声称「这条是 AI 建的」是在往数据里写谎话。
    """
    title: str = Field(..., max_length=128)
    note: str = Field("", max_length=500)
    due_date: str = ""              # "YYYY-MM-DD"，空 = 没有截止
    tag: str = Field("", max_length=8)   # 作业 / 考试 / 社团 / 生活 / 学习；空 = 不分类

    @field_validator("title")
    @classmethod
    def _title_not_blank(cls, v: str) -> str:
        s = (v or "").strip()
        if not s:
            raise ValueError("待办内容不能为空")
        return s

    @field_validator("due_date")
    @classmethod
    def _due(cls, v: str) -> str:
        return _due_or_raise(v)

    @field_validator("tag")
    @classmethod
    def _tag(cls, v: str) -> str:
        return _tag_or_raise(v)


def _tag_or_raise(v: str) -> str:
    """待办类型：空 = 不分类；写了就必须是这几个之一。

    不做「任意字符串都收」：标签会直接显示在卡片上，收下"The"、"作业 " 这类
    脏值，筛选条里就会出现选项点不中、或者两条其实是一类的分家。
    """
    s = str(v or "").strip()
    if not s:
        return ""
    if s not in TODO_TAGS:
        raise ValueError(f"待办类型只能是：{' / '.join(TODO_TAGS)}")
    return s


def _due_or_raise(v: str) -> str:
    """截止日期：空 = 没有截止；**填了但不真实** → 422，不再默默清空。

    `norm_date()` 对坏日期返回空串（那是对 Agent 的宽容：模型编日期不该让
    整轮对话失败）。但用户在页面上填了一个日期、后端却把它悄悄丢掉，
    表现就是「保存成功，截止日期没了」—— 这比报错更难理解。
    所以**接口层**把这条收紧：非空就必须是真实日期。
    """
    s = str(v or "").strip()
    if not s:
        return ""
    d = norm_date(s)
    if not d:
        raise ValueError("截止日期不存在，要 2026-05-20 这样的真实日期")
    return d


class TodoPatchIn(BaseModel):
    """局部更新：**只改传上来的字段**（None = 不动）。

    长度上限必须和 `TodoIn` 一致：只写 `Optional[str]` 时，
      POST 会被 422 挡住、PATCH 却能把 10 万字写进库；
       换成 MySQL 就是 `1406 Data too long` → 500。
    """
    title: Optional[str] = Field(None, max_length=128)
    note: Optional[str] = Field(None, max_length=500)
    due_date: Optional[str] = None
    tag: Optional[str] = Field(None, max_length=8)
    done: Optional[bool] = None

    @field_validator("title")
    @classmethod
    def _title_not_blank(cls, v):
        if v is None:
            return v
        s = v.strip()
        if not s:
            raise ValueError("待办内容不能为空")
        return s

    @field_validator("due_date")
    @classmethod
    def _due(cls, v):
        return v if v is None else _due_or_raise(v)

    @field_validator("tag")
    @classmethod
    def _tag(cls, v):
        return v if v is None else _tag_or_raise(v)


class TodoBatchIn(BaseModel):
    """批量操作：勾一批一起「标记完成 / 取消完成 / 删除」。

    为什么不在前端循环发 N 次 PATCH：那是 N 个事务、N 次失败可能，
    中途失败会留下「一半完成一半没完成」的状态，用户看不出到底改到哪一条。
    这里一次事务、一次回执，前端只要刷新一次列表。
    """
    ids: List[int] = Field(default_factory=list, max_length=100)
    action: str = ""                # done / open / delete

    @field_validator("action")
    @classmethod
    def _act(cls, v: str) -> str:
        s = (v or "").strip()
        if s not in ("done", "open", "delete"):
            raise ValueError("action 只能是 done / open / delete")
        return s


class TodoPlaceIn(BaseModel):
    """「放进时间表」：定了日期与节次，待办就变成时间表里的一条活动。"""
    date: str
    slot_order: int

    @field_validator("date")
    @classmethod
    def _d(cls, v: str) -> str:
        s = norm_date(v)
        if not s:
            raise ValueError("日期格式应为 YYYY-MM-DD")
        return s


class TodoOut(BaseModel):
    id: int
    title: str
    note: str = ""
    due_date: str = ""
    tag: str = ""
    done: bool = False
    done_at: str = ""
    source: str = "user"
    placed: bool = False            # 是否已放进时间表（时间表里那条被删了就回到 False）
    placed_label: str = ""          # 形如「10-20 第 3 节 08:10-08:55」
    created_at: str = ""


class TodoSuggestOut(BaseModel):
    """给「放进时间表」用的建议时段。

    `reason` 是给人看的一句话，说明为什么建议这个时段（**必须能解释**，
    不能只给一个数字 —— 用户凭什么信它）。
    """
    date: str = ""
    slot_order: int = 0
    slot_label: str = ""
    start: str = ""
    end: str = ""
    free_minutes: int = 0
    reason: str = ""
    free: List[dict] = []


class PlanChatIn(BaseModel):
    """学业规划对话的**整体覆盖写**。

    只收一屏对话的完整快照，不做逐条增删 —— 对话是有序的，
    逐条同步要处理乱序到达、重复写入、中间删除，成本远大于收益。

    元素类型写成 `Any` 而不是 `dict`：这份数据来自 localStorage，
       是可以被 F12 改坏的。写成 `dict` 的话，混进一个字符串就整单 422，
       而 `_clean_plan_messages()` 本来就会把不像样的条目逐条丢掉。
       与 `norm_date()` 同一个取舍：**脏条目丢掉，比整个请求失败友好**。
    """
    messages: List[Any] = []


class PlanChatOut(BaseModel):
    messages: List[dict] = []

# ---- 意见反馈 ---------------------------------------------------------
#
# 为什么 `content` 在 schema 里写 `max_length=1000`、同时在路由里再 strip 一次：
#   前端 textarea 的 maxlength 只是提示，F12 能改掉；真正的边界必须在后端。
#   留 1000 字：够写清一个问题，又不至于让人把整篇日记贴进来
#   （这是反馈通道，不是情绪记录的第二个入口）。
#
# 为什么 `kind` 不做 Literal 枚举：新增一个类型（比如「内容不适」）时，
#   Literal 会让老前端直接 422；路由里做白名单回落成 "other" 更宽容。

class FeedbackIn(BaseModel):
    # 长度必须与 orm.Feedback 的列宽一致（content 是 Text，其余是 VARCHAR）。
    #   `content` 的 1000 在注释里写了两轮、实现里一直没加：
    #   SQLite 收 10 万字没问题，MySQL 上是 `1406 Data too long` → 500。
    kind: str = Field("suggest", max_length=16)   # suggest / bug / ux / other
    content: str = Field("", max_length=1000)
    contact: str = Field("", max_length=64)       # 可选
    page: str = Field("", max_length=32)          # 页面标识，不传完整 URL


class FeedbackOut(BaseModel):
    id: int
    kind: str = "other"
    kindLabel: str = ""
    content: str = ""
    contact: str = ""
    page: str = ""
    createdAt: str = ""          # ISO8601（UTC，带 Z）
    username: str = ""           # 仅管理员列表里有值
    # 管理员回复：空串 = 还没回复。前端据此决定是否显示「已回复」标记 ——
    # 不额外传 status，避免"有回复但状态还是待处理"这种对不上的情况。
    reply: str = ""
    repliedAt: str = ""


class FeedbackReplyIn(BaseModel):
    """管理员回复。允许空串 = **撤回回复**（改回未回复状态）。"""
    reply: str = Field("", max_length=1000)


# ---- 失物招领 ---------------------------------------------------------
#
# 和反馈同一条取舍：`kind` 不用 Literal，未知值在路由里回落 —— 老前端
# 不会因为后端多了一个类型就 422。

class LostItemIn(BaseModel):
    kind: str = "lost"           # lost（寻物）/ found（拾获）
    title: str = ""
    detail: str = ""
    place: str = ""              # 地点（自由文本，「图书馆三楼」也收）
    contact: str = ""            # 可选；只在本人与管理员视角返回
    images: List[str] = []       # 上传接口返回的相对 URL，最多 3 个
    # 主色：「20,20,22」这样的 RGB 三数，由前端从缩略图画布上取中心平均色。
    #   为什么在前端取：图片在那里本来就解码好了，而服务端取色要 Pillow（可选依赖）。
    #   它只用于匹配时的一点加分，取值会被校验，非法值直接忽略。
    color: str = ""


class LostStatusIn(BaseModel):
    """0/1 两态：open = 还在找 / 还没被领走，closed = 已解决。"""
    status: str = "closed"


class LostRecognizeIn(BaseModel):
    """识别一张已上传的图片（只传相对 URL，不重复传图片本体）。"""
    url: str = ""


class LostRecognizeOut(BaseModel):
    ok: bool = False
    title: str = ""
    detail: str = ""
    reason: str = ""          # ok=false 时给用户看的原因（说人话）


class LostReviewIn(BaseModel):
    """管理员审核。approved = 通过并公开；pending = 撤回审核（重新藏起来）。"""
    review: str = "approved"


class LostItemOut(BaseModel):
    id: int
    kind: str = "lost"
    kindLabel: str = ""
    title: str = ""
    detail: str = ""
    place: str = ""
    # contact 只有「本人 + 管理员」看得到：公共列表里恒为空，
    # 前端据此显示「联系方式仅本人与管理员可见」。
    contact: str = ""
    contactVisible: bool = False
    status: str = "open"
    # 审核状态：pending 未审核 / approved 已审核（用户侧只在「我的发布」里有意义）
    reviewStatus: str = "approved"
    reviewLabel: str = "已审核"
    images: List[str] = []
    mine: bool = False
    byAdmin: bool = False
    username: str = ""           # 仅管理员列表里有值
    createdAt: str = ""          # ISO8601（UTC，带 Z）
    closedAt: str = ""
    # 「我对这条的认领申请到了哪一步」："" / applied / accepted / rejected。
    # 公告板卡片据此显示「已申请，等对方确认」「已通过，联系方式见下」。
    myClaim: str = ""
    # 系统那份申请的 id。撤回 / 在小窗里展示状态要用 —— 只有 itemId 的话
    # 前端还得再查一遍 /my-claims 才能拿到 claim_id。
    myClaimId: int = 0
    # 有几个人在等发布者确认。只有发布者与管理员看得到（别人恒为 0）。
    claimCount: int = 0
    # 已经处理过（通过/婉拒）的份数。角标只数待处理，但处理完的不能就此消失 ——
    # 否则发布者婉拒完会看到「还没有人申请」，申请人却显示「被婉拒」。
    handledCount: int = 0
    # 其中**通过**了几份。handledCount 是「通过 + 婉拒」的和，
    # 只说总数的话，刚点完通过的人会看到「已经处理过 1 份（被婉拒的不能再申请）」。
    acceptedCount: int = 0
    # 「公告板上还有 N 条可能相关的启事」（见 services/lostfound_match.py）。
    # 列表一次算完整屏，所以这两个字段是随列表一起给出的：
    #   卡片上直接挂一句「可能匹配 2」，人就不必一条条点开翻。
    matchCount: int = 0
    matchScore: float = 0.0


class LostMatchOut(LostItemOut):
    """一条「可能相关」的启事：内容照常，外加为什么觉得像。

    继承而不是嵌套 item：前端渲染用的是同一个卡片模板，
    多包一层 item 会让列表和匹配两处各写一份。
    """
    score: float = 0.0
    # 「都是「伞」」「同一地点：图书馆」「同一天」这类人话，直接显示在卡片上。
    # 只给分数的话，用户没法判断该不该点开。
    reasons: List[str] = []


class LostLookIn(BaseModel):
    """公告板上的「拍一张，看看是什么、有没有人捡到」。

    和 `/recognize` 同一个上传接口、同一档限流：这是同一种能力，
    只是入口在公告板，用户还没决定要发寻物还是拾获。
    """
    url: str = ""
    color: str = ""        # 同 LostItemIn.color：前端从缩略图中心取的 RGB


class LostLookOut(BaseModel):
    ok: bool = False
    title: str = ""
    detail: str = ""
    reason: str = ""
    # 公告板里已有的、两侧都算的启事（识别结果没有 kind，不能只比一侧）
    matches: List[LostMatchOut] = []


class LostClaimIn(BaseModel):
    """提交认领申请：一句线索 + 自己的联系方式。

    联系方式是**必填**的：这套机制的全部意义就是让发布者能找到申请人，
      不填等于发了一条「我想认领」却让人无法回复。
    """
    message: str = ""
    contact: str = ""


class LostClaimStatusIn(BaseModel):
    """发布者处理申请：accepted = 是我的 / rejected = 不是我的。"""
    status: str = ""


class LostClaimOut(BaseModel):
    """一条认领申请。

    contact / ownerContact 的可见性由路由决定，这里只是载体：
      · 申请人的 `contact`：发布者、管理员、申请人自己看得到；
      · 发布者的 `ownerContact`：只在 accepted 之后发给申请人。
    """
    id: int
    itemId: int
    itemTitle: str = ""
    itemKind: str = "lost"
    itemPlace: str = ""
    message: str = ""
    contact: str = ""
    status: str = "applied"
    statusLabel: str = ""
    mine: bool = False            # 这条申请是系统发出的
    owner: bool = False           # 系统是这条启事的发布者（前端据此显示 通过/婉拒）
    username: str = ""            # 申请人名字：只给发布者与管理员
    ownerContact: str = ""        # 发布者的联系方式：accepted 后才下发
    createdAt: str = ""
    handledAt: str = ""


# ---- 小Y 朗读 ----

class SpeakIn(BaseModel):
    """一次朗读请求：一句（前端按句切好），不是整条回答。"""
    text: str = Field(min_length=1, max_length=300)
    slow: bool = False


# ---- 小Y 手册速查（只读片段，不调模型） ----

class DocHitOut(BaseModel):
    """一条手册命中：给页内助手照着念的一句原文 + 出处。"""
    source: str = ""          # 篇名，例如《全国大学英语四六级考试报名》
    section: str = ""         # 小节名，可能是空
    text: str = ""            # 已压成一段的原文（表格行已剔除）
    score: float = 0.0        # 检索分，仅用于前端判断「这条够不够贴」


class DocSearchOut(BaseModel):
    count: int = 0
    hits: List[DocHitOut] = []
