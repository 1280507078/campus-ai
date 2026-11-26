#!/usr/bin/env python3
"""课表 Excel 解析（services/timetable_excel.py）的回归测试。

跑法：python tools/test_sheet_parse.py

## 为什么单独一个文件

`/planner/import-sheet` 是**用户上传文件**的入口，而它的解析器有 800 多行
「看表格长相做判断」的启发式 —— 这类代码最容易在改别的模板时静默改坏：
没有异常、没有日志，只是导入进来的课**错位**或**多出几条**。
浏览器那条 e2e（test_xls_import.mjs）依赖一份真实样例、Linux 专用，平时跑不了，
所以这里用 openpyxl **现造**表格，把两类真实模板都钉住：

  ① 地点写在课名同一个格子里（没有单独的「教室」行）；
  ② 教务导出那种「课名行 / 空行 / 教室行」两行一组的模板。

⚠️ 只依赖 openpyxl（requirements 里已有）。没装时**跳过**而不是失败。
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

passed = failed = 0


def check(name: str, ok: bool, extra: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  [PASS] {name}" + (f"  {extra}" if extra else ""))
    else:
        failed += 1
        print(f"  [FAIL] {name}" + (f"  {extra}" if extra else ""))


def main() -> int:
    try:
        from openpyxl import Workbook
    except ImportError:
        print("  [SKIP] 没装 openpyxl，跳过（不影响其他测试）")
        return 0

    from services.timetable_excel import parse_period, parse_timetable_excel

    print("\n① parse_period：时间不是节次")
    check("★ 「08:10-08:55」不是节次（时间列会被当成节次列）",
          parse_period("08:10-08:55") is None, str(parse_period("08:10-08:55")))
    check("★ 「8:10:00」不是节次（openpyxl 的时间格）",
          parse_period("8:10:00") is None, str(parse_period("8:10:00")))
    check("「第1节（08:10）」仍按 1 解析（带时间的节次标签不能误伤）",
          parse_period("第1节（08:10）") == 1, str(parse_period("第1节（08:10）")))
    check("「3-4」取首节 3", parse_period("3-4") == 3)
    check("「上午1」→ 1", parse_period("上午1") == 1)

    print("\n② 地点写在课名格子里（三行一格的常见模板）")
    wb = Workbook()
    ws = wb.active
    ws.title = "课表"
    ws["A2"], ws["B2"] = "节次", "时间"
    for i, d in enumerate("一二三四五六日"):
        ws.cell(row=2, column=3 + i, value=f"星期{d}")
    rows = [("第一节", "08:10-08:55"), ("第二节", "09:00-09:45"),
            ("第三节", "10:05-10:50"), ("第四节", "10:55-11:40")]
    for r, (n, t) in enumerate(rows, start=3):
        ws.cell(row=r, column=1, value=n)
        ws.cell(row=r, column=2, value=t)
    # 周一：1-2 节合并
    ws.cell(row=3, column=3, value="高等数学\n1-16周(全部)\n博文楼-301")
    ws.merge_cells(start_row=3, start_column=3, end_row=4, end_column=3)
    # 周二：3-4 节合并
    ws.cell(row=5, column=4, value="数据结构\n1-8周(全部)\n知行楼-402")
    ws.merge_cells(start_row=5, start_column=4, end_row=6, end_column=4)
    # 周三：只有第 3 节
    ws.cell(row=5, column=5, value="大学英语\n2-16周(全部)\n正德楼-204")
    # 周五：地点是不带门牌号的场地
    ws.cell(row=3, column=7, value="体育（羽毛球）\n1-16周(全部)\n南区操场")
    # 周六：课名里带「馆」，不能被当成地点
    ws.cell(row=6, column=8, value="图书馆学概论\n1-16周(全部)")
    buf = io.BytesIO()
    wb.save(buf)
    out = parse_timetable_excel(buf.getvalue(), "课表.xlsx")
    got = {(c["weekday"], c["name"]): c for c in out["courses"]}

    check("★ 节次按节次列算（不是时间列的 8/10 点）",
          sorted(c["slot_order"] for c in out["courses"]) == [1, 1, 3, 3, 4],
          str(sorted(c["slot_order"] for c in out["courses"])))
    check("★ 「博文楼-301」不再被当成第二门课",
          (1, "博文楼-301") not in got and len(out["courses"]) == 5,
          str(sorted(n for _, n in got)))
    check("地点贴回那门课", got[(1, "高等数学")]["location"] == "博文楼-301",
          got[(1, "高等数学")]["location"])
    check("不带门牌号的「南区操场」也认成地点",
          got[(5, "体育（羽毛球）")]["location"] == "南区操场")
    check("★ 课名里带「馆」不被误判（图书馆学概论）",
          (6, "图书馆学概论") in got)
    check("周次备注没丢", got[(1, "高等数学")]["weeks"].startswith("1-16周"))

    print("\n③ 教务模板：课名行 / 空行 / 教室行 两行一组")
    wb2 = Workbook()
    w = wb2.active
    w["A1"] = "2026-2027学年第一学期课表"
    w.merge_cells("A1:H1")
    w["A2"] = "课程名称"
    for i, d in enumerate("一二三四五六日"):
        w.cell(row=2, column=2 + i, value=f"星期{d}")
    # 行3 第1节 课名；行4 第2节 空；行5 教室行（属于第1节）
    w.cell(row=3, column=1, value="1")
    w.cell(row=3, column=3, value="数据库原理与应用\n14-15周(全部)")
    w.cell(row=4, column=1, value="2")
    w.cell(row=5, column=1, value="教室")
    w.cell(row=5, column=3, value="软件工程实验室二(启智楼306)")
    w.cell(row=6, column=1, value="3")
    w.cell(row=6, column=4, value="计算机网络\n2-3周(全部)")
    w.cell(row=7, column=1, value="4")
    w.cell(row=8, column=1, value="教室")
    w.cell(row=8, column=4, value="知行楼B-302")
    buf2 = io.BytesIO()
    wb2.save(buf2)
    o2 = parse_timetable_excel(buf2.getvalue(), "教务导出.xlsx")
    names = {c["name"]: c for c in o2["courses"]}
    check("读到两门课（教室行不是课）", set(names) == {"数据库原理与应用", "计算机网络"},
          str(sorted(names)))
    check("地点从「教室」行来（不是被当成课名）",
          names.get("数据库原理与应用", {}).get("location") == "软件工程实验室二(启智楼306)",
          str(names.get("数据库原理与应用", {}).get("location")))
    check("第二门课的地点也对",
          names.get("计算机网络", {}).get("location") == "知行楼B-302",
          str(names.get("计算机网络", {}).get("location")))

    print("\n④ 没有星期表头 → 明确报错，不是静默空表")
    wb3 = Workbook()
    wb3.active["A1"] = "随便一张表"
    buf3 = io.BytesIO()
    wb3.save(buf3)
    try:
        parse_timetable_excel(buf3.getvalue(), "x.xlsx")
        check("应该抛 ValueError", False, "没抛")
    except ValueError as e:
        check("★ 报错里说明要找「星期一~日」", "星期" in str(e), str(e)[:40])

    print("\n" + "=" * 58)
    print(f"  结论: {passed} 通过 / {failed} 失败")
    print("=" * 58)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
