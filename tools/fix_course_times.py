"""按官方作息表校正课程时间（一次性数据修复，可重复跑）。

## 背景

早期版本的 `courses.slot_order` 存的是「当天第几节课」（1=第一节），
后来统一成 `time_slots.order_no`（3=第一节，因为前面还有 06:00、07:00 两个整点段）。
老数据没迁移，表现是：

    「高等数学」slot_order=1（=06:00 那行），但 start_time 是 08:10

时间表上这门课跑到 06:00 行里，时间列却是第一节的作息。

## 判定口径

- 只处理 `type='course'`（活动可能本来就是 19:00 这种自定义时段，不动）。
- 用 `start_time` 去 11 个上课节次里找**最近的**一个：与南区/北区开始时间
  差值都不超过 10 分钟才算命中。这样：

    · 10:20（北区第三节）能匹配到第三节（比南区 10:05 差 15 分钟，
      但比北区 10:20 差 0 分钟，取最小）；
    · 19:00 这种自定义活动时间匹配不上任何节次，原样保留。

- 命中后按「教学楼所在区」重算 start/end，并修正 slot_order。

跑法：`python tools/fix_course_times.py`（加 `--dry-run` 只看不改）。
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "backend" / "campus_ai.db"

NORTH = {"知行楼", "载德楼", "润知楼", "启智楼", "致远楼", "平远楼"}


def minutes(hhmm: str) -> int | None:
    try:
        h, m = str(hhmm)[:5].split(":")
        return int(h) * 60 + int(m)
    except Exception:
        return None


def region_of(building: str) -> str:
    b = (building or "").strip()
    if b in NORTH:
        return "north"
    return "south"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if not DB.exists():
        print(f"没有找到数据库：{DB}")
        return 1

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    slots = [dict(r) for r in conn.execute(
        "select * from time_slots where period_type='class' order by order_no")]

    def best_slot(start: str):
        m = minutes(start)
        if m is None:
            return None, 99
        best, diff = None, 99
        for s in slots:
            for k in ("start_time", "start_south", "start_north"):
                v = s.get(k)
                if not v:
                    continue
                d = abs(minutes(v) - m)
                if d < diff:
                    best, diff = s, d
        return best, diff

    fixed, skipped = [], []
    for c in conn.execute(
            "select id,user_id,name,slot_order,start_time,end_time,building,type "
            "from courses where type='course' order by user_id,id"):
        s, diff = best_slot(c["start_time"])
        if not s or diff > 10:
            skipped.append(c)
            continue
        reg = region_of(c["building"])
        if s["region"] == "split" and reg == "north":
            exp_s, exp_e = s["start_north"], s["end_north"]
        elif s["region"] == "split":
            exp_s, exp_e = s["start_south"], s["end_south"]
        else:
            exp_s, exp_e = s["start_time"], s["end_time"]
        exp_s, exp_e = str(exp_s)[:5], str(exp_e)[:5]
        if (c["slot_order"] == s["order_no"]
                and str(c["start_time"])[:5] == exp_s
                and str(c["end_time"])[:5] == exp_e):
            continue
        fixed.append((c, s, exp_s, exp_e))

    for c, s, exp_s, exp_e in fixed:
        print(f'  改 user{c["user_id"]:>4} #{c["id"]:>3} {c["name"][:12]:12} '
              f'第{c["slot_order"]}行({c["start_time"][:5]}-{c["end_time"][:5]}) '
              f'-> {s["label"]} {exp_s}-{exp_e}')
    for c in skipped:
        print(f'  跳过 user{c["user_id"]:>4} #{c["id"]:>3} {c["name"][:12]:12} '
              f'{c["start_time"][:5]}（不是标准节次时间）')

    if not args.dry_run and fixed:
        done = 0
        # 先把待改记录挪到 +1000 的临时行号再改目标值：
        #   同一批里两条课可能正好互换位置（A 从 1 去 3、B 从 3 去 5），
        #   直接逐条 update 会在中间态撞 uq_user_date_slot。
        tmp_ids = [c["id"] for c, _, _, _ in fixed]
        marks = ",".join("?" * len(tmp_ids))
        conn.execute(f"update courses set slot_order = slot_order + 1000 "
                     f"where id in ({marks})", tmp_ids)
        for c, s, exp_s, exp_e in fixed:
            try:
                conn.execute(
                    "update courses set slot_order=?, start_time=?, end_time=? where id=?",
                    (s["order_no"], exp_s, exp_e, c["id"]))
                done += 1
            except sqlite3.IntegrityError:
                # 真正的重复：同一天同一节次已经有另一条。不替用户删，只报告。
                conn.execute("update courses set slot_order = slot_order - 1000 where id=?",
                             (c["id"],))
                print(f'  ⚠ 冲突跳过 #{c["id"]} {c["name"]}：'
                      f'该用户当天已有第 {s["order_no"]} 行（{s["label"]}）的课')
        conn.commit()
        print(f"  写入 {done} 条")

    print(f"\n校正 {len(fixed)} 条，跳过 {len(skipped)} 条"
          + ("（dry-run，未写库）" if args.dry_run else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
