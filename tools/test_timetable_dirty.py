"""时间表入口的脏数据守卫。

## 为什么要测这个

`POST /planner/timetable` 不只接前端表单，也接**识别结果**（截图/Excel）。
识别出的日期一旦是 `2026-13-45`，以前会原样进库：时间表按真实日期区间
读取，这条课永远不显示 —— 用户看不到、也删不掉，统计里却多一条。

同一个入口还负责长度：SQLite 不校验 VARCHAR 长度，本机写 10KB 的课名
一点事没有；换 MySQL 就是整批保存失败。所以「本机测不出来」不等于没事。

跑法：python tools/test_timetable_dirty.py
"""
import os
import sys
import tempfile

_tmp = tempfile.mkdtemp(prefix="tt_clean_")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_tmp, "clean.db")
os.environ["GLM_API_KEY"] = ""
os.environ["QDRANT_URL"] = ""
os.environ["AMAP_WEB_KEY"] = ""
os.environ["ADMIN_USERNAME"] = ""
os.environ["ADMIN_PASSWORD"] = ""
os.environ["DEMO_USERNAME"] = ""
os.environ["DEMO_PASSWORD"] = ""

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from fastapi.testclient import TestClient      # noqa: E402
from main import app                           # noqa: E402

_pass = _fail = 0


def check(name, ok, detail=""):
    global _pass, _fail
    if ok:
        _pass += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        _fail += 1
        print(f"  [FAIL] {name}  {detail}")


def row(**kw):
    base = {"date": "2026-12-01", "type": "course", "slot_order": 3,
            "start": "08:10", "end": "08:55", "name": "高等数学",
            "teacher": "张老师", "location": "博文楼-301", "building": "博文楼"}
    base.update(kw)
    return base


print("== 0. 准备账号 ==")
with TestClient(app) as client:
    r = client.post("/api/auth/register", json={"username": "clean_user", "password": "clean-pass-123"})
    tok = r.json()["access_token"]
    H = {"Authorization": "Bearer " + tok, "X-Campus-Token": tok}

    def save(rows):
        return client.post("/api/planner/timetable", json={"courses": rows}, headers=H)

    def load():
        return client.get("/api/planner/timetable", headers=H).json()["courses"]

    print("\n== 1. 坏日期不能进库 ==")
    # 错的时候：接口返回 ok，库里多一条 date='2026-13-45' 的记录；
    # 页面永远不显示它，用户想删都找不到入口。
    r = save([row(date="2026-13-45", name="幽灵课"),
              row(date="2026-02-30", name="假日期"),
              row(date="", name="空日期"),
              row(date="2026-12-01", name="正常课")])
    data = r.json()
    check("接口仍是 200", r.status_code == 200, str(r.status_code))
    check("只写入合法那条", data.get("count") == 1, str(data))
    check("回传丢掉条数", data.get("skipped") == 3, str(data))
    check("回传原因是人话", any("日期" in s for s in data.get("skippedReasons", [])), str(data))
    got = load()
    check("库里没有幽灵行", all(c["date"] == "2026-12-01" for c in got), str([c["date"] for c in got]))

    print("\n== 2. 分隔符可以宽容，顺序不猜 ==")
    r = save([row(date="2026/12/08", name="斜杠日期"),
              row(date="2026.12.09", name="点号日期"),
              row(date="2026-12-10", name="单位数月日")])
    dates = sorted(c["date"] for c in load())
    check("2026/12/08 归一成短横", "2026-12-08" in dates, str(dates))
    check("2026.12.09 归一成短横", "2026-12-09" in dates, str(dates))
    # 识别结果常写 2026-1-1；不补零会整条丢掉，比显示错更难发现
    save([row(date="2026-1-1", name="单位数月日")])
    dates2 = sorted(c["date"] for c in load())
    check("2026-1-1 补零成 2026-01-01", "2026-01-01" in dates2, str(dates2))

    print("\n== 3. 节次越界不能装进去 ==")
    # 错的时候：slot_order=999999 写进库，网格里没有这一行 -> 又一条看不见的课。
    r = save([row(date="2026-12-10", slot_order=999999, name="越界课"),
              row(date="2026-12-10", slot_order=-3, name="负节次"),
              row(date="2026-12-10", slot_order=0, type="activity", name="社团活动")])
    data = r.json()
    check("越界与负值被拦", data.get("count") == 1, str(data))
    left = [c for c in load() if c["date"] == "2026-12-10"]
    check("留下的是活动(slot=0)", len(left) == 1 and left[0]["slot_order"] == 0, str(left))

    print("\n== 4. 名字：空的丢掉、长的截断、换行压平 ==")
    r = save([row(date="2026-12-11", name="   "),
              row(date="2026-12-11", slot_order=4, name="课\n名\t带空白"),
              row(date="2026-12-11", slot_order=5, name="长" * 5000)])
    data = r.json()
    check("空名被拦", data.get("count") == 2, str(data))
    rows = {c["slot_order"]: c for c in load() if c["date"] == "2026-12-11"}
    check("换行被压成空格", rows.get(4, {}).get("name") == "课 名 带空白", str(rows.get(4)))
    check("超长名截到 64 字", len(rows.get(5, {}).get("name", "")) == 64,
          str(len(rows.get(5, {}).get("name", ""))))

    print("\n== 5. 时间：单位数补零、非法清空、倒挂清空 ==")
    r = save([row(date="2026-12-12", start="8:10", end="8:55"),
              row(date="2026-12-12", slot_order=4, start="25:99", end="26:00"),
              row(date="2026-12-12", slot_order=5, start="10:00", end="09:00")])
    check("三条都进来了（时间只是显示属性）", r.json().get("count") == 3, r.text[:120])
    rows = {c["slot_order"]: c for c in load() if c["date"] == "2026-12-12"}
    check("8:10 补成 08:10", rows.get(3, {}).get("start") == "08:10", str(rows.get(3)))
    check("25:99 清空", rows.get(4, {}).get("start") == "", str(rows.get(4)))
    check("结束早于开始则清空结束", rows.get(5, {}).get("end") == "", str(rows.get(5)))

    print("\n== 6. 脏数据不能把删除区间撑大 ==")
    # 错的时候：先存了 12-01 的课，再提交一条 date='2027-13-31' 的脏行，
    # 后端按 min/max 删区间，会把整学期的课全删掉。
    save([row(date="2026-12-01", name="该活下来的课")])
    r = save([row(date="2026-12-20", name="新的一周"),
              row(date="2027-13-31", name="脏行")])
    names = [c["name"] for c in load()]
    check("12-01 的课还在", "该活下来的课" in names, str(names))
    check("脏行没进库", "脏行" not in names, str(names))
    check("脏行原因有回传", r.json().get("skipped") == 1, r.text[:100])

    print("\n== 7. 坐标：非法与境外一律当没有 ==")
    save([row(date="2026-12-13", lng="abc", lat=""),
          row(date="2026-12-13", slot_order=4, lng="0.0", lat="0.0"),
          row(date="2026-12-13", slot_order=5, lng="119.447887", lat="26.012345")])
    rows = {c["slot_order"]: c for c in load() if c["date"] == "2026-12-13"}
    check("abc 被清空", rows.get(3, {}).get("lng") == "", str(rows.get(3)))
    check("0,0 被清空", rows.get(4, {}).get("lng") == "", str(rows.get(4)))
    check("校内坐标保留", rows.get(5, {}).get("lng") == "119.447887", str(rows.get(5)))

    print("\n== 8. 正常课表原样往返 ==")
    # 清洗不能把好数据改坏：字段一一对上，才算「只拦脏的」。
    save([row(date="2026-12-14", name="计算机网络", teacher="李老师",
              location="致远楼-402", building="致远楼", weeks="2-3,6-8周(全部)")])
    c = [x for x in load() if x["date"] == "2026-12-14"][0]
    check("课程名不变", c["name"] == "计算机网络", str(c))
    check("教师不变", c["teacher"] == "李老师", str(c))
    check("周次不变", c["weeks"] == "2-3,6-8周(全部)", str(c))
    check("类型仍是课程", c["type"] == "course", str(c))

print(f"\n合计：{_pass} 通过，{_fail} 失败")
sys.exit(1 if _fail else 0)
