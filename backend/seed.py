"""
空白时间表种子数据：6:00 - 23:00。

粒度 = 早晚整点 + 白天按阳光学院（福州校本部）真实节次。
- 06:00-08:00：每 1 小时（早间整点）
- 08:10-17:30：按 2026-2027 学年第一学期作息表（教务处 2026-08-27 发布）
- 18:30-20:55：按第九~第十一节
- 21:00-23:00：每 1 小时（晚间整点）

南北区作息：只有**第三、四节**不同（北区课间 35 分钟，第三节 10:20 才开始），
其余节次两区一致。来源：https://jwc.ygu.edu.cn/ggxx1/zxsj.htm
（语料《阳光学院2026-2027学年上课作息时间》是同一份表的转录，改这里要同步改那份。）

前端与数据库共用这份定义，保证两侧一致（前端在 frontend/js/campus.js）。
"""

# (order_no, label, start, end, period_type, region, start_south, end_south, start_north, end_north)
DEFAULT_TIME_SLOTS = [
    # ---- 早间（整点，南北区一致）----
    (1, "06:00", "06:00", "07:00", "hour", "both", "", "", "", ""),
    (2, "07:00", "07:00", "08:00", "hour", "both", "", "", "", ""),
    # ---- 上午（第一、二节南北区一致；第三、四节北区晚 15 分钟）----
    (3, "第一节", "08:10", "08:55", "class", "both", "", "", "", ""),
    (4, "第二节", "09:00", "09:45", "class", "both", "", "", "", ""),
    (5, "第三节", "10:05", "10:50", "class", "split", "10:05", "10:50", "10:20", "11:05"),
    (6, "第四节", "10:55", "11:40", "class", "split", "10:55", "11:40", "11:15", "12:00"),
    # ---- 午间（整点，南北区一致）----
    (7, "12:00", "12:00", "13:00", "hour", "both", "", "", "", ""),
    (8, "13:00", "13:00", "14:00", "hour", "both", "", "", "", ""),
    # ---- 下午（南北区一致）----
    (9, "第五节", "14:00", "14:45", "class", "both", "", "", "", ""),
    (10, "第六节", "14:50", "15:35", "class", "both", "", "", "", ""),
    (11, "第七节", "15:55", "16:40", "class", "both", "", "", "", ""),
    (12, "第八节", "16:45", "17:30", "class", "both", "", "", "", ""),
    # ---- 傍晚（整点，南北区一致）----
    (13, "18:00", "18:00", "19:00", "hour", "both", "", "", "", ""),
    # ---- 晚上（南北区一致）----
    (14, "第九节", "18:30", "19:15", "class", "both", "", "", "", ""),
    (15, "第十节", "19:20", "20:05", "class", "both", "", "", "", ""),
    (16, "第十一节", "20:10", "20:55", "class", "both", "", "", "", ""),
    # ---- 深夜（整点，南北区一致）----
    (17, "21:00", "21:00", "22:00", "hour", "both", "", "", "", ""),
    (18, "22:00", "22:00", "23:00", "hour", "both", "", "", "", ""),
]


def seed_time_slots(db):
    """写入/校正时间槽（幂等）。

    ★ 时间槽是**学校统一数据**，不是用户数据：早期版本里北区那套时间是
      标着 TODO 的示例值（北区比南区早 5~10 分钟），和 2026-2027 官方作息表
      对不上。已存在的库不能只靠「有数据就跳过」，否则「北区第三节几点」
      永远答旧值 —— 发现和种子不一致就改。
    """
    from datetime import time as dtime
    from models.orm import TimeSlot

    existing = {s.order_no: s for s in db.query(TimeSlot).all()}
    changed = 0
    for (order_no, label, start, end, ptype, region,
         s_south, e_south, s_north, e_north) in DEFAULT_TIME_SLOTS:
        vals = dict(
            label=label,
            start_time=dtime.fromisoformat(start),   # "06:00" -> datetime.time
            end_time=dtime.fromisoformat(end),
            period_type=ptype, region=region,
            start_south=s_south, end_south=e_south,
            start_north=s_north, end_north=e_north,
        )
        row = existing.get(order_no)
        if row is None:
            db.add(TimeSlot(order_no=order_no, **vals))
            changed += 1
            continue
        for k, v in vals.items():
            if getattr(row, k) != v:
                setattr(row, k, v)
                changed += 1
    if changed:
        db.commit()
    return changed


def polish_slot_labels(db):
    """把老库里不带「第」字的节次名补成「第一节」这种写法（幂等）。

    显示名统一为「第一节」「第二节」…，这里负责把已经存在的旧库改过来，
    新库由 DEFAULT_TIME_SLOTS 直接写入正确值。
    只处理以「节」结尾且不以「第」开头的标签，避免重复加前缀。
    """
    from models.orm import TimeSlot
    n = 0
    for s in db.query(TimeSlot).filter(
        TimeSlot.label.like("%节"), ~TimeSlot.label.like("第%")
    ).all():
        s.label = "第" + s.label
        n += 1
    if n:
        db.commit()
    return n


def migrate_course_dates(db):
    """把旧的「day 星期几」课程数据补上 date 字段（本周对应的那一天）。

    早期版本用 day(1..7) 存星期，后来改成按真实日期存（date），以支持三周视图。
    这里把 date 为空的旧行按「本周对应星期几」回填，迁移完 day 置空即可。
    幂等：没有需要迁移的行时直接返回 0。
    """
    from datetime import date as ddate, timedelta
    from models.orm import Course

    stale = db.query(Course).filter((Course.date == None) | (Course.date == "")).all()  # noqa: E711
    if not stale:
        return 0
    today = ddate.today()
    monday = today - timedelta(days=today.weekday())   # 本周一
    for c in stale:
        d = c.day if c.day else 1                       # 1=周一
        c.date = (monday + timedelta(days=max(0, min(6, d - 1)))).isoformat()
        if not c.type:
            c.type = "course"
    db.commit()
    return len(stale)


# =====================================================================
# 食堂与档口
# ---------------------------------------------------------------------
# 参考数据（不属于任何用户），唯一来源是 backend/data/canteens.json。
# 与 DEFAULT_TIME_SLOTS 的分工：时间槽写死在 .py 里（它跟作息强绑定、很少改），
# 食堂档口放 JSON（它会**持续采集**，一次几十条，用 JSON 补数据最省事）。
# =====================================================================

CANTEEN_DATA_FILE = "data/canteens.json"


def load_canteen_data():
    """读 data/canteens.json。文件缺失或格式坏掉时返回空列表（不让启动失败）。"""
    import json
    import logging
    from pathlib import Path

    p = Path(__file__).resolve().parent / CANTEEN_DATA_FILE
    if not p.exists():
        logging.getLogger("campus.seed").warning("没有找到食堂数据文件：%s", p)
        return []
    try:
        with p.open("r", encoding="utf-8") as f:
            return (json.load(f) or {}).get("canteens") or []
    except Exception as e:                                  # noqa: BLE001
        logging.getLogger("campus.seed").warning("食堂数据解析失败（%s）：%s", p, e)
        return []


def _as_int(v, default=None):
    """把 JSON 里的数字/数字字符串转成 int，转不动就回默认值。

    采集时「价位」很容易写成 "12元" / "约15" 这种，这里统一兜住，
    免得一条脏数据把整个 seed 搞崩（原则同课表导入：一格脏数据不让整张表报废）。
    """
    s = str(v if v is not None else "").strip()
    return int(s) if s.isdigit() else default


def seed_canteens(db):
    """幂等写入食堂 + 档口。

    食堂按 key upsert（保留 id，否则档口的外键会断）；
    **档口整组重建** —— 档口是只读参考数据、没有用户编辑，以 JSON 为准最省事：
    采集回来补进 JSON、重启即生效，也不需要迁移脚本，还不会留下已下架的档口。

    返回写入的档口条数。
    """
    from models.orm import Canteen, Stall
    import logging

    data = load_canteen_data()
    if not data:
        return 0

    n = 0
    seen = set()
    for item in data:
        key = (item.get("key") or "").strip()
        if not key:
            continue
        seen.add(key)
        c = db.query(Canteen).filter(Canteen.key == key).one_or_none()
        if c is None:
            # 必须先把 name 一起传进来再 add：name 是 NOT NULL，
            #    只给 key 就 flush 会直接 IntegrityError 把启动搞崩。
            c = Canteen(key=key, name=(item.get("name") or key).strip())
            db.add(c)
        c.name = (item.get("name") or key).strip()
        c.short = (item.get("short") or "").strip()
        c.floors = max(1, _as_int(item.get("floors"), 1) or 1)
        c.order_no = _as_int(item.get("order"), 0) or 0
        c.note = (item.get("note") or "").strip()
        db.flush()                                          # 拿到 id 给下面的档口用

        db.query(Stall).filter(Stall.canteen_id == c.id).delete()
        for i, s in enumerate(item.get("stalls") or []):
            name = (s.get("name") or "").strip()
            if not name:
                continue                                    # 没名字的档口跳过，别造数据
            db.add(Stall(
                canteen_id=c.id,
                floor=max(1, _as_int(s.get("floor"), 1) or 1),
                name=name,
                hours=(s.get("hours") or "").strip(),
                price=_as_int(s.get("price")),
                signature=(s.get("signature") or "").strip(),
                photo=(s.get("photo") or "").strip(),
                note=(s.get("note") or "").strip(),
                order_no=_as_int(s.get("order"), i) or 0,
            ))
            n += 1

    # JSON 是唯一来源：**删掉已经不在 JSON 里的食堂**（连同它的档口）。
    # 不做这一步的话，以后改 key（或撤掉一个食堂）旧记录会一直留在页面上 ——
    # 不会报错，只会多出一个谁也说不清来历的食堂。
    # 档口必须**先显式删**：SQLite 默认不强制外键级联，只 delete 食堂会留下
    #    大量孤儿档口行 —— 它们不再属于任何食堂，却仍然被 /api/canteen 的
    #    group by 之外的查询数进去（数得出来、页面看不见，最难查）。
    for c in db.query(Canteen).all():
        if c.key not in seen:
            db.query(Stall).filter(Stall.canteen_id == c.id).delete()
            db.delete(c)

    try:
        db.commit()
    except Exception as e:                                  # noqa: BLE001
        # 食堂数据坏掉**不许把后端启动带崩**：回滚后照常跑，页面走空态。
        db.rollback()
        logging.getLogger("campus.seed").warning("食堂数据写入失败（不影响启动）：%s", e)
        return 0
    return n

def seed_admin(db):
    """幂等地创建管理员账号（用户名 / 密码取 config.ADMIN_USERNAME / ADMIN_PASSWORD）。

    ★ 只在**账号不存在**时创建；已存在就只把 `is_admin` 补成 True，**不动密码**。
      为什么不动密码：管理员很可能已经把默认密码改掉了，如果每次启动都按
      config 重写一遍，等于「重启即重置密码」—— 那是漏洞，不是便利。

    ★ 为什么管理员只能这样产生、页面上没有「注册成管理员」：
      只要有一个提权入口，统计页里的全站数据就等于对外开放。
      想改密码走「我的 → 修改密码」；想换账号改 .env 里的 ADMIN_USERNAME，
      然后删掉旧管理员账号（或用新用户名重启一次）。
    """
    from config import settings
    from models.orm import User
    from routers.auth import hash_pwd, verify_pwd   # 懒导入：避免 seed 与 routers 循环引用

    name = (getattr(settings, "ADMIN_USERNAME", "") or "").strip()
    pwd = (getattr(settings, "ADMIN_PASSWORD", "") or "").strip()
    if not name or not pwd:
        return 0                            # 配空 = 不建管理员（关掉后台入口）

    u = db.query(User).filter(User.username == name).first()
    if u:
        if bool(u.is_admin):
            return 0
        # 绝不「见到同名账号就提权」：这个项目原先部署在公网
        #   别人完全可能先注册了一个叫 admin 的普通账号。升级包之后
        #   如果无条件把它变成管理员，等于把后台送给注册了这个名字的人。
        #   所以**只有密码和配置一致时**才升级（也就是「这本来就是当初
        #   用默认密码建的那个管理员，只是老版本没有 is_admin 字段」）。
        if verify_pwd(u.hashed_password, pwd):
            u.is_admin = True               # 老库里的同名管理员升级
            db.commit()
            return 1
        print("[警告] 已存在名为 %s 的普通账号，且密码与 ADMIN_PASSWORD 不一致，"
              "**未**自动提权。要用它当管理员，请先在「我的」里改成配置里的密码，"
              "        或删掉该账号后重启。" % name, flush=True)
        return -1
    db.add(User(username=name, hashed_password=hash_pwd(pwd),
                nickname="管理员", is_admin=True))
    db.commit()
    return 1


# ============================================================
# 演示账号：一份可直接演示的课表
# ============================================================
# 为什么不靠新注册账号演示：新账号的课表是空的，「今天有课吗」「排一份复习计划」
#   「导航去教学楼」全部无从答起，首屏就是一片空态。
# 楼名只取前端 campus.js 里真实存在的教学楼（导航才解析得出坐标）；
# 周次留空 = 每周都上，所以**任何一天**打开都有课，不用凑日子。
# 元组含义：(星期几 0=周一, time_slots.order_no, 课程, 教师, 教学楼, 教室)
DEMO_COURSES = [
    (0, 5,  "高等数学",       "陈老师", "博文楼", "301"),
    (0, 9,  "大学英语",       "林老师", "正德楼", "204"),
    (1, 3,  "数据结构",       "黄老师", "知行楼", "402"),
    (2, 5,  "计算机网络",     "吴老师", "商德楼", "301"),
    (3, 9,  "操作系统",       "郑老师", "载德楼", "208"),
    (4, 3,  "体育（羽毛球）", "李老师", "",       ""),
    (4, 11, "人工智能导论",   "王老师", "平远楼", "101"),
]


def seed_demo(db):
    """幂等地创建「演示账号」——**只建账号，不写任何数据**。

    以前这里顺手写 7 门示例课表，结果是交付包一装就带着一份测试数据，
    用户还得先删一遍才能开始用。现在账号与内容彻底分开：

    · 账号：`admin` / `demo`，永远只建一次（规则同 `seed_admin`：已存在就不动密码）；
    · 内容：只在 `SEED_DEMO_CONTENT=1` 时由 `seed_demo_content` 写（默认关）。

    @returns {int} 1 = 新建；0 = 已存在 / 配置为空
    """
    from config import settings
    from datetime import datetime
    from models.orm import User
    from routers.auth import hash_pwd      # 懒导入：避免 seed 与 routers 循环引用

    name = (getattr(settings, "DEMO_USERNAME", "") or "").strip()
    pwd = (getattr(settings, "DEMO_PASSWORD", "") or "").strip()
    if not name or not pwd:
        return 0                            # 配空 = 不建演示账号

    if db.query(User).filter(User.username == name).first():
        return 0

    # 演示账号不是「第一次进来」的新用户 —— 直接标记看过，
    # 否则一登录就盖一层引导，要演示的正事没法讲。
    db.add(User(username=name, hashed_password=hash_pwd(pwd), nickname="演示同学",
                guide_seen_at=datetime.utcnow()))
    db.commit()
    print(f"[seed] 已创建演示账号 {name}（空课表，示例内容由 SEED_DEMO_CONTENT 控制）",
          flush=True)
    return 1


# =====================================================================
# 演示内容
# ---------------------------------------------------------------------
# 用户要求「包里每个都填一些数据」。做法是**首次启动时播种**，不是把库打进包：
#   · 包里带库 = 开发机的东西跟着发出去（不可控），还要改 5 个打包/校验脚本；
#   · 启动时播种 = 包仍然是干净的，谁解压都得到同一份演示数据。
# 只在 `init_db` 判定「这是个全新的库」时调用；已有数据的老库一律不动 ——
# 否则用户删了自己的待办，重启又被塞回来。
#
# 不写图片：`backend/uploads/` 不进交付包，写了就是裂图。
# =====================================================================

def seed_demo_content(db) -> int:
    """给演示账号写一份示例数据。返回写入条数（0 = 跳过）。

    覆盖：示例课表（7 门）/ 待办 / 心情日历 / 心情记录 / 测评 / 伴学对话 / 情绪对话 /
    失物招领（含一条待审核 + 一份别人的认领申请）/ 反馈（含一条已回复）。
    账号本身不在这里 —— `seed_demo` 只建账号，不写内容。

    ★ 幂等判据是「demo 有没有待办」：`init_db` 那边已经用 was_empty 卡了一道，
      这里再挡一道，防「库是空的但 demo 已存在」这种半吊子状态。
    """
    from datetime import date as _date, datetime, timedelta
    import json
    from config import settings
    from models.orm import (Assessment, ChatSession, Feedback, LostClaim,
                            LostItem, Mood, MoodNote, PlanChat, Todo, User)
    from routers.auth import hash_pwd

    name = (getattr(settings, "DEMO_USERNAME", "") or "demo").strip()
    demo = db.query(User).filter(User.username == name).first()
    if not demo:
        return 0
    if db.query(Todo).filter(Todo.user_id == demo.id).first():
        return 0

    today = _date.today()
    def iso(n: int) -> str:
        return (today + timedelta(days=n)).isoformat()

    n = 0

    # ---- 课表：7 门示例课 ----
    #   起账号与内容分家：`seed_demo` 只建账号（空课表），
    #     示例课表挪到这里，跟着 SEED_DEMO_CONTENT 走。交付包默认关，
    #     所以装完只有两个账号，没有任何测试数据。
    from models.orm import Course
    if not db.query(Course).filter(Course.user_id == demo.id).first():
        monday = today - timedelta(days=today.weekday())
        slot_time = {s[0]: (s[2], s[3]) for s in DEFAULT_TIME_SLOTS}
        for day, order_no, cname, teacher, building, room in DEMO_COURSES:
            st, en = slot_time.get(order_no, ("", ""))
            db.add(Course(
                user_id=demo.id,
                date=(monday + timedelta(days=day)).isoformat(),
                type="course",
                slot_order=order_no,
                start_time=st,
                end_time=en,
                name=cname,
                teacher=teacher,
                building=building,
                location=(f"{building}-{room}" if building and room else ""),
                weeks="",
            ))
            n += 1

    # ---- 待办：4 条未完成 + 2 条已完成 ----
    # 文案要像真的会在校园里写下来的事，不要写成「示例待办 1」。
    todos = [
        ("交大学物理实验报告", "还差数据处理那部分，老师说下周三前交", iso(2), False),
        ("背六级词汇 Unit 5", "每天 40 个，已经背到 Unit 4 了", "", False),
        ("还图书馆借的《数据结构》", "到期前还掉，不然要罚钱", iso(1), False),
        ("预约校医院体检", "体检表在班级群里，记得先填", iso(5), False),
        ("取快递", "", "", True),
        ("整理高数错题本", "把第三章的积分题补进去", "", True),
    ]
    for title, note, due, done in todos:
        db.add(Todo(user_id=demo.id, title=title, note=note, due_date=due,
                    done=done, done_at=datetime.utcnow() if done else None,
                    source="user"))
        n += 1

    # ---- 心情日历：最近 14 天，挑得杂一点，日历上才看得出颜色层次 ----
    moods = ["calm", "happy", "meh", "tired", "anxious", "calm", "happy",
             "meh", "tired", "sad", "calm", "happy", "meh", "calm"]
    for i, m in enumerate(moods):
        db.add(Mood(user_id=demo.id, day=iso(-i), mood=m))
        n += 1

    # ---- 心情记录：3 段 ----
    notes = [
        (iso(0), "今天高数随堂测比上次好，虽然还是错了一道积分。晚上去食堂吃了碗面，人不多。"),
        (iso(-3), "在图书馆坐到闭馆，效率一般。明天早点去，别又拖到下午。"),
        (iso(-6), "和室友聊了会儿，心情好多了。她说她也在愁实习的事。"),
    ]
    for day, text in notes:
        db.add(MoodNote(user_id=demo.id, day=day, text=text))
        n += 1

    # ---- 情绪测评：1 份 phq-full（16 题，分数偏低）----
    # 结构必须和 routers/emotion.py 的 assess 写出来的一致，否则趋势页读不到。
    answers = [1, 0, 1, 0, 0, 1, 0, 0, 0, 1, 0, 0, 1, 0, 0, 0]
    dep, anx = sum(answers[:9]), sum(answers[9:])
    db.add(Assessment(user_id=demo.id, result={
        "scale": "phq-full", "kind": "phq",
        "depression": dep, "anxiety": anx,
        "overallScore": max(dep, anx),
        "depressionLevel": "无明显", "anxietyLevel": "无明显",
        "max": 27,
        "advice": "整体状态还不错，继续保持规律作息与适度运动，照顾好自己。",
    }))
    n += 1

    # ---- 伴学对话：一屏计划对话的快照（结构同前端 planMessages）----
    db.add(PlanChat(user_id=demo.id, messages=json.dumps([
        {"role": "user", "content": "这周要交物理实验报告，还要背六级词汇，帮我排一下"},
        {"role": "assistant", "content":
            "这周的重点是实验报告，我按「先做要紧的、再补积累」来排：\n\n"
            "**周二 19:00-21:00** 写实验报告的数据处理部分\n"
            "**周三 19:00-20:00** 把报告的结论和图补完，当天交掉\n"
            "**周四 20:00-20:40** 背六级 Unit 5（40 个）\n"
            "**周五 20:00-20:40** 复习 Unit 5，错的挑出来再背一遍\n\n"
            "报告别拖到周三晚上才开始，数据处理最容易卡住。"},
    ], ensure_ascii=False)))
    n += 1

    # ---- 情绪对话：一段会话（messages 是 JSON 列）----
    db.add(ChatSession(user_id=demo.id, messages=[
        {"role": "user", "content": "今天有点累，课好多，感觉什么都没学进去"},
        {"role": "assistant", "content":
            "课排得满的时候，一天下来人是会空的。这不代表你没学进去 —— "
            "连续上四节课本来就没多少能留下来的。\n\n"
            "今晚要不先别安排复习，吃点热的、早点洗个澡。明天早上脑子清楚的时候"
            "再看一眼今天讲的东西，能想起来多少算多少。"},
        {"role": "user", "content": "嗯，可能确实该早点睡"},
        {"role": "assistant", "content": "那就早点睡。明天要是还觉得提不起劲，随时来跟我说。"},
    ]))
    n += 1

    # ---- 失物招领：4 条已审核 + 1 条待审核 ----
    # contact 是发布者留的，只在「本人 / 管理员 / 认领通过的人」眼里出现。
    items = [
        ("found", "捡到一张校园卡", "在图书馆三楼自习区捡到的，卡套是深蓝色的，背面贴了张小熊贴纸。",
         "图书馆三楼", "微信 xiaoyi_help", True),
        ("found", "捡到一个黑色耳机盒", "食堂二楼靠窗那排，白色耳机盒，盒盖内侧写了两个字母。",
         "食堂二楼", "微信 xiaoyi_help", True),
        ("lost", "丢了一把黑色雨伞", "长柄的，伞骨有一根修过，昨天下午在 A 座 302 上完课忘了拿。",
         "教学楼 A 座", "电话 138****6621", True),
        ("lost", "丢了一个保温杯", "银色 500ml，杯身贴了一张校运会贴纸，可能在操场看台。",
         "操场看台", "微信 xiaoyi_help", True),
        ("lost", "丢了一副黑框眼镜", "度数比较高，镜腿内侧有名字缩写，博文楼 201 自习时落下的。",
         "博文楼 201", "电话 138****6621", False),
    ]
    lost_ids = []
    for kind, title, detail, place, contact, approved in items:
        row = LostItem(user_id=demo.id, kind=kind, title=title, detail=detail,
                       place=place, contact=contact, status="open",
                       review_status="approved" if approved else "pending",
                       reviewed_at=datetime.utcnow() if approved else None,
                       reviewed_by=1 if approved else None, images="[]",
                       by_admin=False)
        db.add(row)
        db.flush()                     # 拿 id 给下面的认领申请用
        lost_ids.append(row.id)
        n += 1

    # ---- 另一个人 + 一份认领申请：让「1 人想认领」有东西可点 ----
    # 没有第二个人的话，发布者永远看不到申请列表是什么样。
    if db.query(User).filter(User.username == "xuezhang").first() is None:
        other = User(username="xuezhang", hashed_password=hash_pwd("xuezhang123"),
                     nickname="学长")
        db.add(other)
        db.flush()
        db.add(LostClaim(item_id=lost_ids[0], user_id=other.id,
                         message="卡套深蓝色，背面小熊贴纸是我贴的，学号尾号 27",
                         contact="微信 xz_27", status="applied",
                         created_at=datetime.utcnow() - timedelta(hours=3)))
        n += 1

    # ---- 反馈：2 条，1 条管理员已回复 ----
    db.add(Feedback(user_id=demo.id, kind="suggest", page="canteen",
                    content="食堂页面的档口能不能按楼层筛选一下？东区餐厅七层，"
                            "现在要翻很久才能找到想吃的。"))
    db.add(Feedback(user_id=demo.id, kind="ux", page="timetable",
                    content="课表导入 Excel 之后，周次显示成「第1-16周」，读起来有点挤，"
                            "能改成 1-16 周吗？",
                    reply="收到，周次那列下一版会去掉「第」字，统一成 1-16 周这种写法。",
                    replied_at=datetime.utcnow(), replied_by=1))
    n += 2

    db.commit()
    print(f"[seed] 已写入演示数据 {n} 条（待办/心情/测评/对话/失物招领/反馈）", flush=True)
    return n
