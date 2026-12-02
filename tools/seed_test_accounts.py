#!/usr/bin/env python3
"""给演示环境铺十个「测试账号」，每个账号带一点点自己的数据。

跑法（本地）：
    python tools/seed_test_accounts.py
跑法（线上，需带 sharecode）：
    python tools/seed_test_accounts.py --base https://campus-ai-assistant-61569.app.workbuddy.host \
        --sharecode QBTGQZYLQX

## 为什么不直接在库里 INSERT

线上是独立的沙箱，本地连不到它的 SQLite；能碰到的只有 HTTP 接口。
这个脚本因此**只走公开 API**，跟真人注册、点页面是同一条路 ——
顺带把注册 / 存课表 / 待办 / 心情 / 测评 / 反馈 / 失物这条链路又跑了一遍。

## 每次重新部署都要重跑

交付包**不带** `campus_ai.db`（`pack_zip` 会清掉库文件），部署到新沙箱就是空库。
这不是 bug，是「包里不能夹带用户数据」。代价是：**每次上线后测试账号会被清空**，
要演示就再跑一次这个脚本。脚本可以随便重跑：账号已存在就先注销再重建
（注销会连带删掉这个人的全部数据），跑第二次仍是每人一份，不会翻倍。

## 数据量

- 10 个账号：`测试账号01` ~ `测试账号10`（用户名与昵称同名，密码统一 test123456）
- 每人：4 节课（本周一到周五里挑四天）、2 条待办（单数号完成一条）、
  2 天心情 + 1 条心情文字、1 次 PHQ 测评 + 1 次其它量表（SCL-90 / MBTI / 大五 / DISC 轮着来）、
  1 屏情绪陪伴对话（真调一次模型，否则看板「已保存的会话」是 0）
- 失物里**留 1 条不审核**：管理页默认过滤「未审核」，全审完就是空页。
- 「用户反馈」「失物招领」**各只有 3 条**，不是每人 3 条：
  这两页是管理员视角的全站列表，10 个人各发 3 条就是 30 条，翻起来像刷屏。
"""
import argparse
import json
import random
import sys
from datetime import date, timedelta

import requests


# --------------------------------------------------------------------------
# 课程池：四天各一节，按账号错开取，十个账号的时间表互不相同
#
# 楼名必须取自 campus.js 的 CAMPUS_PLACES（博文楼 / 启智楼 / 操场…）：
#   演示账号是拿来给老师点的，课表里的楼名要能真的画出一条路。
#   写「信息楼」「体育馆」这种图上没有的名字时，首页「带我去」会直接
#   走到「终点不是校园里的点位」，演示第一步就断了。
# --------------------------------------------------------------------------
COURSES = [
    ("高等数学A", "李伟", "博文楼", "博文楼-301", 0, 3, "08:10", "08:55"),
    ("大学英语", "王敏", "博文楼", "博文楼-205", 1, 5, "10:05", "10:50"),
    ("数据结构", "陈晨", "启智楼", "启智楼-402", 2, 3, "08:10", "08:55"),
    ("大学物理", "刘洋", "博文楼", "博文楼-107", 3, 5, "10:05", "10:50"),
    ("体育（篮球）", "赵强", "操场", "操场-1号场", 4, 9, "14:00", "14:45"),
    ("马克思主义基本原理", "周静", "博文楼", "博文楼-402", 0, 9, "14:00", "14:45"),
    ("操作系统", "孙浩", "启智楼", "启智楼-305", 1, 3, "08:10", "08:55"),
    ("概率论与数理统计", "吴丹", "博文楼", "博文楼-210", 2, 9, "14:00", "14:45"),
    ("计算机网络", "郑凯", "启智楼", "启智楼-401", 3, 3, "08:10", "08:55"),
    ("软件工程", "何雪", "启智楼", "启智楼-208", 4, 5, "10:05", "10:50"),
]

MOODS = ["happy", "calm", "meh", "tired", "excited", "grateful",
         "bored", "anxious", "sad", "shy"]

# 16 题（PHQ-9 + GAD-7），0~3 分。按账号调一调，别十个人一模一样。
BASE_ANSWERS = [1, 1, 0, 1, 0, 1, 1, 0, 1, 0, 1, 0, 1, 0, 0, 1]

# 除 PHQ 之外再各做一份：看板的「测评类型分布」只有一种柱子会是空的。
# 题数由后端定死（SCL-90 90 题 / MBTI 93 / 大五 60 / DISC 不交答案），
# 长度不对会 400，所以这里只按账号分派，题量不写死在这儿。
EXTRA_SCALE = {1: "scl90", 2: "scl90", 3: "scl90",
               4: "mbti", 5: "mbti", 6: "mbti",
               7: "big5", 8: "big5", 9: "disc", 10: "disc"}
SCALE_LEN = {"scl90": 90, "mbti": 93, "big5": 60, "disc": 0}

CHAT_MSG = {
    1: "最近复习有点累，晚上老是睡不着",
    2: "今天和室友有点小摩擦，心里堵得慌",
    3: "下周有考试，有点焦虑",
    4: "心情还行，就是有点想家",
    5: "感觉最近做什么都提不起劲",
    6: "刚运动完，心情好多了",
    7: "有点担心期末考不好",
    8: "今天被老师表扬了，挺开心的",
    9: "晚上一个人在教学楼，有点孤单",
    10: "快放假了，有点期待",
}


def api(session, base, method, path, token=None, **kw):
    headers = kw.pop("headers", {})
    if token:
        headers["X-Campus-Token"] = token
    url = base.rstrip("/") + path
    r = session.request(method, url, headers=headers, timeout=30, **kw)
    return r


def ensure_account(s, base, idx, password):
    """确保这个账号是**空的**，返回 (token, 用户名)。

    先注册；已存在就先注销再重建 —— 注销会把这个人所有数据一起删掉
    （`services/user_purge` 自动发现表），于是重复跑出来的数据是「一份」，
    不是「两份」。只登录不注销的话，课表会被整段替换（还是不重复的），
    但待办、心情、反馈、失物都是追加，跑第二次就变成双份 ——
    演示时十个账号各有 4 条待办、看板「待办 40」全是这么来的。
    """
    name = "测试账号%02d" % idx
    payload = {"username": name, "password": password, "nickname": name}
    r = api(s, base, "POST", "/api/auth/register", json=payload)
    if r.status_code == 200:
        return r.json()["access_token"], name
    # 已存在 → 登录，再注销，最后重新注册
    r = api(s, base, "POST", "/api/auth/login",
            json={"username": name, "password": password})
    if r.status_code != 200:
        raise SystemExit("账号 %s 建档失败：%s %s" % (name, r.status_code, r.text[:200]))
    old = r.json()["access_token"]
    d = api(s, base, "DELETE", "/api/auth/account", old, json={"password": password})
    if d.status_code not in (200, 204):
        raise SystemExit("账号 %s 清理失败：%s %s" % (name, d.status_code, d.text[:200]))
    r = api(s, base, "POST", "/api/auth/register", json=payload)
    if r.status_code != 200:
        raise SystemExit("账号 %s 重建失败：%s %s" % (name, r.status_code, r.text[:200]))
    return r.json()["access_token"], name


def week_dates():
    today = date.today()
    monday = today - timedelta(days=today.weekday())
    return [monday + timedelta(days=i) for i in range(5)]


def seed_account(s, base, idx, password, days):
    token, name = ensure_account(s, base, idx, password)

    # ---- 课表：从课程池里错位取 4 门 ----
    picked = [COURSES[(idx - 1 + k * 2) % len(COURSES)] for k in range(4)]
    courses, seen = [], set()
    for cname, teacher, building, room, wd, slot, start, end in picked:
        if wd in seen:
            continue
        seen.add(wd)
        courses.append({
            "date": days[wd].isoformat(), "type": "course", "slot_order": slot,
            "start": start, "end": end, "name": cname, "teacher": teacher,
            "location": room, "building": building, "weeks": "1-16周",
        })
    r = api(s, base, "POST", "/api/planner/timetable", token,
            json={"courses": courses, "start": days[0].isoformat(),
                  "end": days[4].isoformat()})
    if r.status_code != 200:
        print("  ! 课表失败", r.status_code, r.text[:150])

    # ---- 待办：两条，单数号完成一条 ----
    for k, (title, note, plus) in enumerate([
        ("复习第三章课后题", "重点看 3.2 的例题", 3),
        ("交实验报告", "电子版发课程群", 5),
    ]):
        r = api(s, base, "POST", "/api/todo", token,
                json={"title": title, "note": note,
                      "due_date": (date.today() + timedelta(days=plus)).isoformat()})
        if r.status_code == 200 and idx % 2 == 1 and k == 0:
            tid = r.json().get("id")
            if tid:
                api(s, base, "PATCH", "/api/todo/%d" % tid, token, json={"done": True})

    # ---- 心情：前两天各一条 ----
    for back, mood in [(1, MOODS[(idx - 1) % len(MOODS)]),
                       (2, MOODS[(idx + 4) % len(MOODS)])]:
        api(s, base, "PUT", "/api/emotion/mood", token,
            json={"day": (date.today() - timedelta(days=back)).isoformat(),
                  "mood": mood})

    # ---- 心情文字：一天一条（只写字不点脸也能发，单独一项功能）----
    api(s, base, "PUT", "/api/emotion/note", token,
        json={"day": (date.today() - timedelta(days=1)).isoformat(),
              "text": "今天上了四节课，晚上把作业写完就早点睡。"})

    # ---- 测评：一份 16 题答卷，按账号微调 ----
    rnd = random.Random(1000 + idx)
    answers = [max(0, min(3, a + rnd.choice([-1, 0, 0, 1]))) for a in BASE_ANSWERS]
    r = api(s, base, "POST", "/api/emotion/assess", token,
            json={"scale": "phq-full", "answers": answers})
    if r.status_code != 200:
        print("  ! 测评失败", r.status_code, r.text[:150])

    # ---- 第二种量表：看板要看到五种柱子的分布 ----
    scale = EXTRA_SCALE.get(idx)
    if scale:
        n = SCALE_LEN[scale]
        rnd2 = random.Random(2000 + idx)
        ans2 = [] if n == 0 else [
            (1 if rnd2.random() < .62 else 2 if rnd2.random() < .82
             else rnd2.randint(2, 5)) for _ in range(n)]
        r = api(s, base, "POST", "/api/emotion/assess", token,
                json={"scale": scale, "answers": ans2})
        if r.status_code != 200:
            print("  ! %s 测评失败" % scale, r.status_code, r.text[:120])

    # ---- 情绪陪伴：只发一句，让「已保存的会话」不是 0 ----
    #   这一条**真的会调模型**（没有只写库的接口），所以放在最后、失败不致命。
    msg = CHAT_MSG.get(idx)
    if msg:
        try:
            r = api(s, base, "POST", "/api/emotion/chat", token,
                    json={"message": msg, "history": []})
            if r.status_code != 200:
                print("  ! 情绪对话失败", r.status_code, r.text[:120])
        except Exception as e:
            print("  ! 情绪对话超时/异常：%s" % type(e).__name__)

    # ---- 规划对话：前 4 个账号各留一屏，让「规划」不是 0 ----
    if idx <= 4:
        msgs = [
            {"role": "user", "content": "这周帮我排个复习计划，高数和英语各一小时"},
            {"role": "assistant", "content":
             "好，按你这周的课表排：周一晚 19:00 高数、周二晚 19:00 英语，"
             "各一小时；周三留空休息。要加别的科目跟我说。"},
        ]
        api(s, base, "PUT", "/api/planner/chat", token, json={"messages": msgs})

    print("  ✓ %s：课表 %d 门 / 待办 2 条 / 心情 2 天 / 测评 2 次（%s）"
          " / 情绪对话 1 屏%s"
          % (name, len(courses), EXTRA_SCALE.get(idx, "-"),
             " / 规划对话 1 屏" if idx <= 4 else ""))
    return token, name


FEEDBACK = [
    ("suggest", "希望时间表能导出成图片，截图发给同学更方便。", "planner"),
    ("bug", "晚上十一点后地图加载有点慢，要转十几秒才出来。", "map"),
    ("ux", "心情日历翻月份之后，希望能一键回到本月。", "emotion-chat"),
]

LOST = [
    {"kind": "lost", "title": "校园卡丢了", "detail": "蓝色卡套，姓名张同学，学号尾号 0421。",
     "place": "图书馆三楼自习区", "contact": "微信 test01"},
    {"kind": "lost", "title": "黑色长柄雨伞", "detail": "伞柄有个小挂绳，昨天下午落在教室。",
     "place": "博文楼 301", "contact": "手机尾号 8832"},
    {"kind": "found", "title": "捡到白色耳机盒", "detail": "AirPods 白色充电盒，在靠窗那张桌子。",
     "place": "东区食堂二楼", "contact": "微信 test03"},
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:3000")
    ap.add_argument("--sharecode", default="")
    ap.add_argument("--count", type=int, default=10)
    ap.add_argument("--password", default="test123456")
    ap.add_argument("--admin-user", default="admin")
    ap.add_argument("--admin-password", default="zrc666")
    args = ap.parse_args()

    s = requests.Session()
    s.trust_env = False          # 本机代理会把请求拖慢 1s+，甚至直接拦掉

    # 分享码是挂在 cookie 上的，先访问一次首页再调接口
    if args.sharecode:
        s.get(args.base.rstrip("/") + "/?sharecode=" + args.sharecode, timeout=30)

    days = week_dates()
    print("本周：%s ~ %s" % (days[0], days[4]))
    tokens = []
    for i in range(1, args.count + 1):
        token, name = seed_account(s, args.base, i, args.password, days)
        tokens.append((token, name))

    # ---- 反馈：只要 3 条 ----
    for k, (kind, content, page) in enumerate(FEEDBACK):
        token, _ = tokens[k]
        r = api(s, args.base, "POST", "/api/feedback", token,
                json={"kind": kind, "content": content, "page": page})
        print("  %s 反馈 #%s" % ("✓" if r.status_code == 201 else "!", k + 1))
    r = api(s, args.base, "POST", "/api/auth/login",
            json={"username": args.admin_user, "password": args.admin_password})
    if r.status_code != 200:
        raise SystemExit("管理员登录失败：%s" % r.text[:200])
    admin = r.json()["access_token"]

    # 回两条，留一条「待处理」，管理员页两种状态都看得到
    r = api(s, args.base, "GET", "/api/admin/feedback", admin)
    items = r.json() if r.status_code == 200 else []
    replies = ["收到，导出图片这个需求记下了，下个版本排。",
               "已记录，晚上是备份时段，会看下能不能提前。"]
    for row, reply in zip(items[:2], replies):
        api(s, args.base, "PATCH", "/api/admin/feedback/%d" % row["id"], admin,
            json={"reply": reply})
    print("  ✓ 反馈 3 条（回复 %d 条）" % min(2, len(items)))

    # ---- 失物：只要 3 条，发完直接审核通过 ----
    found_id = None
    for k, item in enumerate(LOST):
        token, _ = tokens[3 + k]
        r = api(s, args.base, "POST", "/api/lostfound", token, json=item)
        # 这个接口没写 status_code=201，成功是 200 —— 按 201 判会静默跳过审核
        if r.status_code in (200, 201):
            iid = r.json().get("id")
            # 刻意留第 2 条（雨伞）不审：后台失物页默认停在「未审核」，
            #   三条全审完，管理员点进去又是一片空。
            if iid and k != 1:
                api(s, args.base, "PATCH", "/api/admin/lostfound/%d/review" % iid,
                    admin, json={"review": "approved"})
            if item["kind"] == "found":
                found_id = iid
            print("  ✓ 失物 #%d %s" % (k + 1, item["title"]))
        else:
            print("  ! 失物 #%d %s %s" % (k + 1, r.status_code, r.text[:120]))

    # 一条「待确认」的认领申请：看板上的「失物认领」不该永远是 0
    if found_id:
        token, _ = tokens[6]          # 测试账号07
        r = api(s, args.base, "POST", "/api/lostfound/%d/claims" % found_id,
                token, json={"message": "应该是我的，右耳那只当时还在包里。",
                             "contact": "微信 test07"})
        print("  %s 认领申请 1 条" % ("✓" if r.status_code in (200, 201) else "!"))

    # ---- 收尾：后台数字 ----
    r = api(s, args.base, "GET", "/api/admin/stats", admin)
    if r.status_code == 200:
        d = r.json()
        print("\n后台：用户 %s / 课 %s / 待办 %s / 心情 %s / 测评 %s / 反馈 %s / 规划 %s"
              % (d["users"]["total"], d["courses"]["total"], d["todos"]["total"],
                 d["moods"]["total"], d["emotion"]["assessments"],
                 d["feedback"]["total"], d["plans"]["chats"]))


if __name__ == "__main__":
    sys.exit(main())
