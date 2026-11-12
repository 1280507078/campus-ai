"""
空白时间表种子数据：6:00 - 23:00。

粒度 = 早晚整点 + 白天按阳光学院（福州校本部）真实节次。
- 06:00-08:00：每 1 小时（早间整点）
- 08:10-17:30：按阳光学院第一~第八节（南区/北区时间一致的部分）
- 18:30-20:55：按第九~第十一节
- 21:00-23:00：每 1 小时（晚间整点）

南北区作息：同一节次在南区、北区的上下课时间可能不同。下面用 start_south/
end_south/start_north/end_north 描述；两区一致的节次留空，前端回落到基准时间。

>>> 重要：下面标注 TODO 的南北区时间差为【示例数据】，非真实校历。<<<
>>> 请按学校实际的南北区作息表核对修改（改这里 + frontend/js/campus.js   <<<
>>> + vue-app/src/utils/campus.ts 三处，保持完全一致）。                      <<<

前端与数据库共用这份定义，保证两侧一致。
"""

# (order_no, label, start, end, period_type, region, start_south, end_south, start_north, end_north)
DEFAULT_TIME_SLOTS = [
    # ---- 早间（整点，南北区一致）----
    (1, "06:00", "06:00", "07:00", "hour", "both", "", "", "", ""),
    (2, "07:00", "07:00", "08:00", "hour", "both", "", "", "", ""),
    # ---- 上午（阳光学院节次；TODO 示例：北区比南区早 10 分钟）----
    (3, "第一节", "08:10", "08:55", "class", "split", "08:10", "08:55", "08:00", "08:45"),
    (4, "第二节", "09:00", "09:45", "class", "split", "09:00", "09:45", "08:50", "09:35"),
    (5, "第三节", "10:05", "10:50", "class", "split", "10:05", "10:50", "09:55", "10:40"),
    (6, "第四节", "10:55", "11:40", "class", "split", "10:55", "11:40", "10:45", "11:30"),
    # ---- 午间（整点，南北区一致）----
    (7, "12:00", "12:00", "13:00", "hour", "both", "", "", "", ""),
    (8, "13:00", "13:00", "14:00", "hour", "both", "", "", "", ""),
    # ---- 下午（TODO 示例：北区比南区早 5 分钟）----
    (9, "第五节", "14:00", "14:45", "class", "split", "14:00", "14:45", "13:55", "14:40"),
    (10, "第六节", "14:50", "15:35", "class", "split", "14:50", "15:35", "14:45", "15:30"),
    (11, "第七节", "15:55", "16:40", "class", "split", "15:55", "16:40", "15:50", "16:35"),
    (12, "第八节", "16:45", "17:30", "class", "split", "16:45", "17:30", "16:40", "17:25"),
    # ---- 傍晚（整点，南北区一致）----
    (13, "18:00", "18:00", "19:00", "hour", "both", "", "", "", ""),
    # ---- 晚上（TODO 示例：北区比南区早 5 分钟）----
    (14, "第九节", "18:30", "19:15", "class", "split", "18:30", "19:15", "18:25", "19:10"),
    (15, "第十节", "19:20", "20:05", "class", "split", "19:20", "20:05", "19:15", "20:00"),
    (16, "第十一节", "20:10", "20:55", "class", "split", "20:10", "20:55", "20:05", "20:50"),
    # ---- 深夜（整点，南北区一致）----
    (17, "21:00", "21:00", "22:00", "hour", "both", "", "", "", ""),
    (18, "22:00", "22:00", "23:00", "hour", "both", "", "", "", ""),
]


def seed_time_slots(db):
    """幂等地写入时间槽（已存在则跳过）。"""
    from datetime import time as dtime
    from models.orm import TimeSlot
    if db.query(TimeSlot).count() > 0:
        return 0
    for (order_no, label, start, end, ptype, region,
         s_south, e_south, s_north, e_north) in DEFAULT_TIME_SLOTS:
        db.add(TimeSlot(
            order_no=order_no, label=label,
            start_time=dtime.fromisoformat(start),   # "06:00" -> datetime.time
            end_time=dtime.fromisoformat(end),
            period_type=ptype, region=region,
            start_south=s_south, end_south=e_south,
            start_north=s_north, end_north=e_north))
    db.commit()
    return len(DEFAULT_TIME_SLOTS)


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


def seed_admin(db):
    """幂等地创建管理员账号（用户名 / 密码取 config.ADMIN_USERNAME / ADMIN_PASSWORD）。

    ★ 只在**账号不存在**时创建；已存在就只把 `is_admin` 补成 True，**不动密码**。
      为什么不动密码：管理员很可能已经把默认密码改掉了，如果每次启动都按
      config 重写一遍，等于「重启即重置密码」—— 那是漏洞，不是便利。

    ★ 为什么管理员只能这样产生、页面上没有「注册成管理员」：
      只要有一个提权入口，统计页里的全站数据就等于对外开放。
      想改密码走「我的 → 修改密码」；想换账号改 .env 里的 ADMIN_USERNAME，
      然后删掉旧管理员账号（或用新用户名重启一次）。

    @returns {int} 1 = 新建或升级成功；0 = 已就绪 / 配置为空；-1 = 同名冲突未提权
    """
    from config import settings
    from models.orm import User
    from routers.auth import hash_pwd, verify_pwd   # 懒导入：避免循环引用

    name = (getattr(settings, "ADMIN_USERNAME", "") or "").strip()
    pwd = (getattr(settings, "ADMIN_PASSWORD", "") or "").strip()
    if not name or not pwd:
        return 0                            # 配空 = 不建管理员（关掉后台入口）

    u = db.query(User).filter(User.username == name).first()
    if u:
        if bool(u.is_admin):
            return 0
        # ★ 绝不「见到同名账号就提权」：公网部署时，任何人都可能先注册一个
        #   叫 admin 的普通账号；升级后无条件提权，等于把后台送给抢注这个名字的人。
        #   所以**只有密码和配置一致时**才升级（也就是「这本来就是当初
        #   用默认密码建的那个管理员，只是老版本没有 is_admin 字段」）。
        if verify_pwd(u.hashed_password, pwd):
            u.is_admin = True               # 老库里的同名管理员升级
            db.commit()
            return 1
        print("[警告] 已存在名为 %s 的普通账号，且密码与 ADMIN_PASSWORD 不一致，"
              "**未**自动提权。要用它当管理员，请先在「我的」里改成配置里的密码，"
              "或删掉该账号后重启。" % name, flush=True)
        return -1
    db.add(User(username=name, hashed_password=hash_pwd(pwd),
                nickname="管理员", is_admin=True))
    db.commit()
    return 1


# ============================================================
# 评审演示账号：一份能立刻演示的课表
# ============================================================
# 为什么要预置课表，而不是只建一个空账号：
#   空账号登录后课表页是空的，「今天有课吗」「排一份复习计划」
#   「导航去教学楼」全都演示不了 —— 评审第一眼看到的就是空白。
# 楼名只取 campus.js 里真实存在的 10 栋教学楼（导航才能解析成坐标）；
# 周次留空 = 每周都上，所以**任何一天**打开都有课。
# day：0=周一 … 4=周五；第二个字段是 time_slots 的 order_no。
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
    """幂等地创建「评审演示账号」，**只在首次创建时**写一份示例课表。

    规则与 seed_admin 一致：已存在就什么都不做 —— 不重置密码、不覆盖课表。
    演示账号的课表可能已被评审改过，每次启动都重写等于白改。

    @returns {int} 1 = 新建（含课表）；0 = 已存在 / 配置为空
    """
    from config import settings
    from datetime import date as ddate, timedelta
    from models.orm import User, Course
    from routers.auth import hash_pwd      # 懒导入：避免循环引用

    name = (getattr(settings, "DEMO_USERNAME", "") or "").strip()
    pwd = (getattr(settings, "DEMO_PASSWORD", "") or "").strip()
    if not name or not pwd:
        return 0                            # 配空 = 不建演示账号

    if db.query(User).filter(User.username == name).first():
        return 0

    u = User(username=name, hashed_password=hash_pwd(pwd), nickname="演示同学")
    db.add(u)
    db.flush()                              # 先拿到 u.id，课程要挂上去

    # 课程按「本周那一天的日期 + 周次串」存；weeks 留空表示每周都上，
    # 所以评审哪天打开都能看到课，而不是「这周的课刚好没填」。
    today = ddate.today()
    monday = today - timedelta(days=today.weekday())
    slot_time = {s[0]: (s[2], s[3]) for s in DEFAULT_TIME_SLOTS}   # order_no -> (start, end)

    for day, order_no, cname, teacher, building, room in DEMO_COURSES:
        st, en = slot_time.get(order_no, ("", ""))
        db.add(Course(
            user_id=u.id,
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
    db.commit()
    print(f"[seed] 已创建评审演示账号 {name}（含 {len(DEMO_COURSES)} 条示例课程）", flush=True)
    return 1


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
            # ⚠️ 必须先把 name 一起传进来再 add：name 是 NOT NULL，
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
    # ⚠️ 档口必须**先显式删**：SQLite 默认不强制外键级联，只 delete 食堂会留下
    #    一堆孤儿档口行 —— 它们不再属于任何食堂，却仍然被 /api/canteen 的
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
