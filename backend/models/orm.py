"""ORM 模型：用户、时间槽、课程、情绪对话、测评结果。"""
from sqlalchemy import (Column, Integer, String, Text, ForeignKey, DateTime,
                        JSON, Time, Boolean, UniqueConstraint)
from sqlalchemy.orm import relationship
from datetime import datetime
from database import Base


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(64), unique=True, index=True, nullable=False)
    hashed_password = Column(String(128), nullable=False)
    nickname = Column(String(64), default="")
    # 管理员标记。**不是**「权限等级」那一套：只有 0/1，用来决定能不能进
    # /api/admin/* 与 admin-data.html。默认 False，普通注册永远是普通用户 ——
    # 页面上也没有任何「把自己变成管理员」的入口，只能由 seed_admin 在
    # 启动时按配置创建（否则谁都能提权）。
    is_admin = Column(Boolean, default=False, nullable=False, server_default="0")
    # 向量记忆的隔离键：注册时生成一次随机串，此后不变。
    # 不用 users.id 当隔离键 —— id 没有 AUTOINCREMENT，注销后会被下一个注册
    #   的人复用；一旦云端删除失败，新账号就会检索到前一个人的隐私。
    #   随机 scope 不复用，删除失败最多留一份「查不到」的孤儿数据，不会串号。
    # 空串 = 老库刚补列还没回填，启动时由 database._backfill_memory_scope() 补。
    memory_scope = Column(String(64), default="", server_default="")
    # 首次引导看过的时间。NULL = 还没看过。
    # 放服务端而不是只靠 localStorage：同一个账号换手机 / 清浏览器缓存后
    #   仍然是「看过」，不会把新手指引再放一遍。老库补列时把「已经有数据」
    #   的账号回填成看过（见 database._backfill_guide_seen）。
    guide_seen_at = Column(DateTime, nullable=True)
    # 找回密码用的邮箱。空串 = 没填 —— **没填就不能用验证码找回**（这是产品口径：
    # 页面「我的」里不填邮箱的账号，忘记密码只能靠扫码登录或管理员处理）。
    # 存小写、去空白；唯一性在接口里查（SQLite 的 ALTER TABLE 加不了唯一约束，
    # 空串也会撞唯一索引，所以不建 UNIQUE，改用代码里查重）。
    email = Column(String(128), default="", server_default="", index=True)
    # 登录 token 的版本号。改密码 / 重置密码时 +1，签发时写进 payload。
    # 没有它的话，「改密码」这个最自然的自救动作踢不掉已经拿到 token 的人 ——
    #   token 里只有 sub 和 exp，改完密码旧 token 还能用满 24 小时。
    token_version = Column(Integer, default=0, nullable=False, server_default="0")
    created_at = Column(DateTime, default=datetime.utcnow)

    courses = relationship("Course", back_populates="owner", cascade="all, delete-orphan")
    todos = relationship("Todo", back_populates="owner", cascade="all, delete-orphan",
                         passive_deletes=True)
    chat_sessions = relationship("ChatSession", cascade="all, delete-orphan",
                                 passive_deletes=True)
    assessments = relationship("Assessment", cascade="all, delete-orphan",
                               passive_deletes=True)


class EmailCode(Base):
    """找回密码的邮箱验证码（一次一用、十分钟过期、错五次作废）。

    只存**哈希**：库里是 ` sha256(盐 + 明文码)`。虽然 6 位数字离线穷举很快，
      但验证码十分钟就过期、且错了五次直接作废，真正的闸门在接口的试错计数上；
      存哈希的意义是「拿到库文件也读不出别人正在用的码」。
    带 user_id 因此注销会被 services/user_purge 自动扫到 —— 邮箱是个人信息，
      账号注销后不该在库里留一条孤儿。
    换邮箱 / 重新发码时把旧码 `used_at` 置上（作废），不做物理删除：
      出问题时能看出"这个账号在什么时候申请过几次码"。
    """
    __tablename__ = "email_codes"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                     index=True, nullable=False)
    email = Column(String(128), index=True, default="") # 发送时用的地址（留档）
    purpose = Column(String(16), default="reset") # reset（可扩展 register）
    code_hash = Column(String(64), nullable=False)
    salt = Column(String(32), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    tries = Column(Integer, default=0, nullable=False, server_default="0")
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class TimeSlot(Base):
    """
    空白时间表的时间槽（全局共用一套，6:00-23:00）。
    粒度 = 早晚整点 + 白天按阳光学院真实节次。
    order_no 决定在课表格子里的排列顺序。

    南北区作息差异（start_south/end_south/start_north/end_north）：同一节次在南区、
    北区的上下课时间可能不同。region="both" 表示两区一致，此时四列留空，前端用
    start_time/end_time 即可。
    """
    __tablename__ = "time_slots"
    id = Column(Integer, primary_key=True, index=True)
    order_no = Column(Integer, unique=True, nullable=False) # 排序序号 1..N
    label = Column(String(32), nullable=False) # 显示名，如 "第一节" / "07:00"
    start_time = Column(Time, nullable=False) # 基准开始时间（南区）
    end_time = Column(Time, nullable=False) # 基准结束时间（南区）
    period_type = Column(String(16), default="hour") # hour / class
    region = Column(String(8), default="both") # both / south / north（南北区作息不同）
    start_south = Column(String(8), default="") # 南区开始 "08:10"（空=同基准）
    end_south = Column(String(8), default="") # 南区结束
    start_north = Column(String(8), default="") # 北区开始（空=同基准）
    end_north = Column(String(8), default="") # 北区结束


class Course(Base):
    """用户课程 / 活动：按 user_id 关联账号，逐条存储。

    时间维度用真实日期 date（"YYYY-MM-DD"）而不是「星期几」，因为前端要同时浏览
    本周及后两周共三周，同一个「周三第三节」在三周里是三组不同的数据。
    type 区分「课程」（course，有节次/教学楼、可导航）与「活动」（activity，
    只记名称与时间点，不参与课程作息与导航）。
    """
    __tablename__ = "courses"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    date = Column(String(10), index=True, nullable=False) # ""
    type = Column(String(8), default="course") # course / activity
    slot_order = Column(Integer, index=True, default=0) # 对应 time_slots.order_no；活动可为 0
    start_time = Column(String(8), default="") # "08:10"
    end_time = Column(String(8), default="") # "08:55"
    name = Column(String(64), nullable=False)
    teacher = Column(String(32), default="")
    location = Column(String(64), default="") # 教室，如 "博文楼-301"
    building = Column(String(32), default="") # 教学楼，如 "博文楼"
    # 上课周次（**原始中文串**，如 "2-3,6-8周(全部) 19周(全部)"）。
    #
    # 为什么存原始串而不是解析后的数组：
    #   1. 空串天然等于「每周都上」—— 手动添加的课、已有数据都不用回填；
    #   2. 解析规则（各校写法五花八门）以后大概率还要改，存原始串才能改；
    #      存成数组就把「教务原文」永久丢了，解析错了无从追溯。
    #   3. 解析只在前端渲染时做一次（纯正则，几十分之一毫秒），不构成性能问题。
    # 长度 128 足够：最长的一条约 60 字符。
    weeks = Column(String(128), default="")
    # 经纬度保留（导航用），但表单不再让用户手填，由教学楼自动查表赋值
    lng = Column(String(24), default="")
    lat = Column(String(24), default="")
    day = Column(Integer, nullable=True) # 兼容字段：只为已有数据保留，写入路径不赋值
    created_at = Column(DateTime, default=datetime.utcnow)

    owner = relationship("User", back_populates="courses")

    # 同一用户、同一天、同一节次下**只能有一条**（课程或活动都算），
    # 即「一个时间点只放一个安排」；"沿用上周"也靠它判重。
    __table_args__ = (
        UniqueConstraint("user_id", "date", "slot_order", name="uq_user_date_slot"),
    )


class ChatSession(Base):
    __tablename__ = "chat_sessions"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    messages = Column(JSON, default=list)
    created_at = Column(DateTime, default=datetime.utcnow)


class Assessment(Base):
    __tablename__ = "assessments"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    result = Column(JSON, default=dict)
    created_at = Column(DateTime, default=datetime.utcnow)


class Mood(Base):
    """心情记录：用户在心情日历上**自己点的那一个心情**。

    和 Assessment（测评问卷）是**两件事**，不要合并：
       - Assessment 是 8 道题的分数（抑郁 / 焦虑两个维度），是量表；
       - Mood 只是一个心情标签（开心 / 平静 / 难过 …），是用户的主观选择。
    把两者塞一张表里，就会出现「没做问卷就没法记录心情」，
    而这页的核心恰恰是「随手点一下今天的心情」。

    `day` 存的是**本地日期**（前端算好 "YYYY-MM-DD" 传上来），不是 UTC 时间戳：
    心情是「哪一天过的」，不是「哪一刻点的」。用 UTC 存会让东八区晚上 8 点后
    记的心情算到第二天去。
    """
    __tablename__ = "moods"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    day = Column(String(10), nullable=False, index=True)
    mood = Column(String(16), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        # 一天一条：改心情是覆盖，不是再插一条（否则日历上同一天会出现两个脸）
        UniqueConstraint("user_id", "day", name="uq_mood_user_day"),
    )


class MoodNote(Base):
    """心情记录：某一天写下的一段话（"今天为什么这样、后来怎么变的"）。

    与 Mood 分开存，别合并成一张表：
      · Mood 是日历上的一个脸，一天一条、必须从固定集合里选；
      · MoodNote 是「想写就写」的补充，可以只写字不选脸。
    合成一张会出现「没点心情就不能写字」—— 而心情糟的时候，
    写两句往往比从十二个表情里挑一个更容易开始。

    一天一条（`uq_moodnote_user_day`）：再存一次是覆盖，不是追加 ——
    否则同一天会堆出好几段，读的人分不清哪段是最后的想法。
    `day` 与 Mood 一样是**本地日期**字符串，不是时间戳。
    """
    __tablename__ = "mood_notes"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    day = Column(String(10), nullable=False, index=True)
    text = Column(String(500), nullable=False, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "day", name="uq_moodnote_user_day"),
    )


# =====================================================================
# 食堂与档口（**参考数据**，不属于任何用户）
# ---------------------------------------------------------------------
# 为什么单独建两张表：早前版本把「食堂 → 档口」硬塞进一层结构里表达不了两层归属，
# 档口数据只能删掉。食堂 → 档口 是真实存在的两层关系，所以这里就是两张表。
#
# 楼层：只有东区餐厅是多层（floors=7），其余餐厅 floors=1 —— 「层」对它们没有意义，
# 前端的楼层分组只在该食堂 floors > 1 时才出现。
# =====================================================================


class Canteen(Base):
    """食堂。key 是稳定标识（dongqu / xiqu / …），name 与地图点位名保持一致，
    这样前端拿到的是地图页认得的名字，需要时可直接算路线。"""
    __tablename__ = "canteens"
    id = Column(Integer, primary_key=True, index=True)
    key = Column(String(32), unique=True, index=True, nullable=False)
    name = Column(String(32), nullable=False)
    short = Column(String(16), default="") # 缩略名，如「东区」
    floors = Column(Integer, default=1) # 楼层数；1 = 不分层
    order_no = Column(Integer, default=0) # 展示顺序
    note = Column(String(128), default="")

    stalls = relationship("Stall", back_populates="canteen",
                          cascade="all, delete-orphan", passive_deletes=True)


class Stall(Base):
    """食堂档口：挂在「食堂 + 楼层」下。

    hours 为空 = 「营业时间还没采集」，页面按「时间未知」显示，
    **不要**当成"全天营业" —— 那会变成一个查不出错的假数据。
    photo 是静态相对路径；前端用 CSS 背景渲染，不做 <img>
    （全站约定：图片走 CSS 背景，见 tools/test_theme_guide.mjs 的反向守卫）。
    """
    __tablename__ = "stalls"
    id = Column(Integer, primary_key=True, index=True)
    canteen_id = Column(Integer, ForeignKey("canteens.id", ondelete="CASCADE"),
                        index=True, nullable=False)
    floor = Column(Integer, default=1)
    name = Column(String(64), nullable=False)
    hours = Column(String(64), default="") # "10:30-13:30,16:30-19:30"
    price = Column(Integer, nullable=True) # 人均（元）；None = 未采集
    signature = Column(String(64), default="") # 招牌菜，逗号分隔
    photo = Column(String(160), default="")
    note = Column(String(128), default="")
    order_no = Column(Integer, default=0)

    canteen = relationship("Canteen", back_populates="stalls")


class StallTagVote(Base):
    """档口标签的「加一」：一个用户对一个档口的一个标签只能有一条。

    标签计数要**全校共享**，但一个人反复点不能刷数。学生端没有后台审核，
    所以去重靠数据库唯一约束 —— 应用层「先查再插」挡不住双击/并发
    （和失物认领是同一类坑）。注销账号时按 user_id 外键自动清理。
    """
    __tablename__ = "stall_tag_votes"
    __table_args__ = (
        UniqueConstraint("stall_id", "user_id", "tag", name="uq_stall_tag_user"),
    )
    id = Column(Integer, primary_key=True, index=True)
    stall_id = Column(Integer, ForeignKey("stalls.id", ondelete="CASCADE"),
                      index=True, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                     index=True, nullable=False)
    tag = Column(String(32), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class Todo(Base):
    """待办：**没有时间点的**一件事。

    与 courses 里 `activity` 的分工（本模块最重要的一条设计约束）：

        · activity（时间表里的活动）**必须占一个节次** —— 它回答的是
          「什么时候做什么」；
        · todo **没有节次** —— 它回答的是「有件事还没做」。

    两者不是两套并列的数据，而是**同一条链**：待办一旦定了时间，就
    「放进时间表」变成一条 activity，这里用 `course_id` 记住那次转化。

    **不要把待办做成另一套日程**（给它加节次、让它出现在课表网格里）。
    那样产品里就会出现两个「能放非课程安排」的地方，用户第一步就不知道该往哪放，
    而费力做的「放进时间表」也失去了意义。
    """
    __tablename__ = "todos"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                     index=True, nullable=False)
    title = Column(String(128), nullable=False)
    note = Column(String(500), default="")
    # 截止日期（可空）。只用于**显示和排序**，不做倒计时、不做逾期红字 ——
    # 那会和情绪陪伴的定位直接打架（一边说「没做完也别太怪自己」，
    # 一边把没做完的事标红）。见 tools/test_todo.mjs 的反向守卫。
    due_date = Column(String(10), default="") # ""，空 = 没有截止
    # 类型标签（作业 / 考试 / 社团 / 生活 / 学习），空 = 不分类。
    # 只用来「找」——按类筛一下、扫一眼知道这堆事都是什么；
    # 不用来统计，也不按类型排名（同 due_date 那条注释的道理）。
    tag = Column(String(8), default="")
    done = Column(Boolean, default=False, nullable=False)
    done_at = Column(DateTime, nullable=True)
    # 这条是谁建的："user"（手填）/"agent"（AI 从一句话里抽出来的）。
    # 保留它是为了区分「用户自己记的」与「Agent 自动建的」，
    # 也能事后核对 Agent 抽错的比例 —— 没有这个字段就只能靠感觉。
    source = Column(String(8), default="user")
    # 已经「放进时间表」时，指向那条 activity 的 id（空 = 还没安排时间）。
    # 时间表里那条被删掉时，这里会变成悬空引用 —— 读取时按「已删除」处理（见 routers/todo.py）。
    course_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    owner = relationship("User", back_populates="todos")


class PlanChat(Base):
    """学业规划的对话记录（一人一条，整体覆盖写）。

    为什么单独一张表，不复用 `ChatSession`：
      ChatSession 是**情绪陪伴**的会话（按会话分组、与向量记忆配套），
      这里存的是伴学页一屏聊天记录的**快照**，结构完全不同。
      混用会让「清空情绪对话」和「清空伴学对话」互相影响 ——
      而这两件事必须能分开清（情绪与伴学是两套记忆，不能混）。

    为什么是"一人一条、整体覆盖"，不按消息逐条存：
      对话是**有序的**。逐条存就要处理乱序到达、重复写入、中间删除，
      而这一页的诉求只是"换台设备还能接着看" —— 覆盖写是最省事也最不会错的做法。
      `messages` 里存 JSON 数组，结构与前端 `planMessages` 完全一致
      （role / content / trace），前端读到就能直接渲染。

    这是**个人数据**：注销账号必须删（routers/auth.py）、数据输出必须带上
      （services/data_export.py）。少一处就是隐私泄漏。
    """
    __tablename__ = "plan_chats"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                     unique=True, index=True, nullable=False)
    messages = Column(Text, default="[]") # JSON 数组字符串
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Feedback(Base):
    """意见反馈（用户提交，管理员在后台看）。

    设计上的三个刻意选择：

    1. **只收「类型 + 正文 + 联系方式」**，不做工单状态流转、不做回复线程。
       这是校赛作品里的一条反馈通道，不是客服系统；加上「已处理/处理中」
       就得有人天天维护，没人维护时那个状态比没有更误导。
    2. `content` 用 Text 且限制 1000 字（在 routers/feedback.py 里校验）——
       限制放接口层，库里不设长度，将来放宽不用改表。
    3. `page` 记「从哪个页面提交」（account / emotion / plan …）。
       为什么要它：输入里说「这个页面有问题」时，光看正文常常不知道是哪个页面。
       前端传的是**页面标识**而不是完整 URL，避免把域名、查询串（可能带 token）
       一起存进库。
    """
    __tablename__ = "feedback"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind = Column(String(16), default="suggest") # suggest / bug / ux / other
    content = Column(Text, nullable=False)
    contact = Column(String(64), default="") # 可选，用户自己留的邮箱/微信
    page = Column(String(32), default="") # 页面标识，不是完整 URL
    # 管理员回复。空串 = 还没回复（不用额外的 status 字段：有没有回复
    # 就是唯一的状态，多一个字段就多一个能对不上的地方）。
    reply = Column(Text, default="")
    replied_at = Column(DateTime, nullable=True)
    replied_by = Column(Integer, nullable=True) # 回复的管理员 user_id，便于追责
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class LostItem(Base):
    """失物招领（寻物 / 拾获）。

    设计上的四个选择：

    1. **两种启事共用一张表**，用 `kind` 分（lost = 我丢了东西在找，
       found = 我捡到东西等人认领）。它们的字段完全一样，拆两张表只会让
       「最近有什么失物消息」这种最常见的查询变成两个查询再合并。
    2. **不写「已读 / 处理中」**，只有 open / closed。这条线是学生自己用的公告板，
       不是工单系统；多一个状态就多一个没人维护的谎。
    3. `place` 存的是**校内点位名**（要和 `frontend/js/campus.js` 里的名字对得上），
       这样写「图书馆」还是「图书馆三楼」都行，前端原样显示成一枚地点胶囊。
    4. `contact` 不在公共列表里返回（见 routers/lostfound.py 的 `to_out`）：
       失物招领天然要留联系方式，但那是给认领人和管理员看的，不该被所有人翻。
    """
    __tablename__ = "lost_items"
    id = Column(Integer, primary_key=True, index=True)
    # 发布人。**允许为空**：管理员代发（比如保卫处送来一卡通）时没有发布人，
    # 而且注销账号时这一列会被 user_purge 自动带走，不留孤儿数据。
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind = Column(String(8), default="lost") # lost / found
    title = Column(String(80), nullable=False)
    detail = Column(Text, default="")
    place = Column(String(64), default="") # 地点（自由文本：图书馆 / 博文楼 201）
    contact = Column(String(64), default="") # 仅本人与管理员可见
    status = Column(String(8), default="open") # open / closed
    # 审核。
    #   pending = 未审核，只有发布者和管理员看得到
    #   approved = 已审核，出现在公告板
    # 老库补列时 server_default 用 approved：既有启事都是直接公开的，
    # 不能因为加审核就把它们从公告板上抹掉。
    review_status = Column(String(10), default="pending", nullable=False,
                           server_default="approved", index=True)
    reviewed_at = Column(DateTime, nullable=True)
    reviewed_by = Column(Integer, nullable=True) # 审核的管理员 id，便于追责
    # 图片：JSON 数组字符串（最多 3 个相对 URL，见 routers/lostfound.py 的校验）。
    # 不建单独的图片表：一条启事的图片就是它的一部分，没有「一张图属于多条启事」
    # 这种查询，拆表只会多一次 join。
    images = Column(Text, default="[]")
    by_admin = Column(Boolean, default=False, nullable=False, server_default="0")
    # 匹配用的两个派生字段（见 services/lostfound_match.py）：
    #   cat  —— 物品类别（伞 / 杯 / 卡 …），从标题和描述里抽。
    #           两个人描述同一把伞几乎不会用同一个词，但「伞」一定会出现，
    #           所以它是三路信号里最稳的一路，值得存下来。
    #   tone —— 主色（黑 / 灰 / 白 / 蓝 …），发布时从**图片**中心区域算。
    #           这是匹配里唯一真正来自图片的信号；白平衡会偏，权重给得很小。
    # 老数据补列后是空串，匹配时现算（不认图片，只认文字）。
    cat = Column(String(12), default="", server_default="")
    tone = Column(String(4), default="", server_default="")
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    closed_at = Column(DateTime, nullable=True)


class LostClaim(Base):
    """认领申请：想去认领的人 → 发布者，一张单程票。

    ## 为什么必须有这张表

    `to_out` 把 contact 置空之后，浏览者看到「仅本人可见」就没有下一步；
    `place` 只是丢失地点，不是保管点，拾获人也不会守在那儿。

    这张表补的就是那一步：申请人把自己的联系方式**单向**交出去，
    发布者确认之后，才把自己的联系方式放回来。

    ## 三档状态，都是单向的

        applied 申请人填了线索，等发布者确认
        accepted 发布者确认「是我的」→ 双方互见联系方式
        rejected 发布者婉拒「不是我的」→ 申请人**不能再申请**（防骚扰）

    没有「已取消」：申请人想撤回就直接删行（DELETE），
    多一个状态只会让「这条到底算不算数」多一处判断。

    ## 为什么是申请人先交联系方式

    方向必须单向，否则两个人都等着对方先给。让想认领的人先交，是因为
    申请人主动提交，且联系方式只给**一个人**看（发布者），不是给全站。
    发布者要判断真假，靠的正是 detail + 图片 + 这句线索。
    """
    __tablename__ = "lost_claims"
    id = Column(Integer, primary_key=True, index=True)
    item_id = Column(Integer, ForeignKey("lost_items.id", ondelete="CASCADE"),
                     index=True, nullable=False)
    # 申请人。带 user_id 就会被 user_purge 自动发现，注销时整行一起清掉。
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    message = Column(String(200), default="") # 一句线索：什么特征、什么时候看到的
    contact = Column(String(64), default="") # 申请人留的，只给这条启事的发布者看
    status = Column(String(10), default="applied", nullable=False,
                    server_default="applied", index=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    handled_at = Column(DateTime, nullable=True)

    # 一个人对一条启事只能有一条申请。
    #   入口是「先查再插」，双击 / 并发会插出两条一样的（发布者看到两份、
    #   申请人撤回的可能不是当前那条）。应用层只能挡顺序请求，
    #   所以这里加唯一约束兜底；老库由 database._ensure_indexes() 补索引。
    __table_args__ = (
        UniqueConstraint("item_id", "user_id", name="uq_lost_claim_item_user"),
    )


class MetricMinute(Base):
    """运行质量的分钟快照（保留 24 小时）。

    只服务管理页的「运行质量」：请求量 / P95 / 首字 / 降级 / 空检索 / 质检失败。
    表里没有用户维度 —— 这是运维数据，不参与注销清理，也不含任何个人信息。
    """
    __tablename__ = "metric_minutes"
    id = Column(Integer, primary_key=True)
    # UTC 分钟键，形如 2026-11-27T00:05；唯一，重复写入走「查到就更新」
    minute = Column(String(16), unique=True, index=True, nullable=False)
    requests = Column(Integer, default=0, nullable=False, server_default="0")
    errors = Column(Integer, default=0, nullable=False, server_default="0")
    p95_ms = Column(Integer, default=0, nullable=False, server_default="0")
    ttft_ms = Column(Integer, default=0, nullable=False, server_default="0")
    degraded = Column(Integer, default=0, nullable=False, server_default="0")
    empty_retrieval = Column(Integer, default=0, nullable=False, server_default="0")
    qc_fail = Column(Integer, default=0, nullable=False, server_default="0")
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
