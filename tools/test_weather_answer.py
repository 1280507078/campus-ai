#!/usr/bin/env python3
"""天气回答的**口径**测试（不联网、不建库、不调模型）。

跑法：python tools/test_weather_answer.py

## 为什么要单独钉这一块

用户截图问「明天上课要带伞吗」，回答是

    福州马尾 现在 阴 26℃，西北风，湿度 59%。（数据时间 22:33:54）

**问的是明天，答的是现在**。根因不是模型胡说 —— quick 分支压根不调模型，
而是 `quick_answer("weather")` 只读了实况，把问句里的「明天」整个丢掉；
高德一起返回的 3 天预报（`forecast`）就挂在同一个结果里，一直没人读。

这类错很隐蔽：答案本身**每个字节都是真的**（现在确实是阴 26℃），
只是答的不是被问的那天。所以不能靠"看输出像不像"，必须把口径钉成断言：

  ① 点了日期 -> 按天报，第一句先说「要带伞 / 不用带伞」；
  ② 没点日期 -> 实况 + 今天夜间的结论；
  ③ 预报拿不到 / 超出 3 天 -> **明说拿不到**，绝不许拿实况冒充那一天
     （一个要出门的人按错数据带错伞，比"不知道"糟得多）。

## 两个实现约束，改代码时别破

· 日期解析复用 `_parse_relative_dates`，不另写一套正则 —— 两套迟早对不上；
· 预报按 `date` 字段（YYYY-MM-DD）对齐，不按下标 —— 高德的 casts 不保证
  从"今天"开始（偶尔会少一天，按下标取就会整体错位一天）。
"""
from __future__ import annotations

import os
import sys
from datetime import date as _date, timedelta
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
os.environ.setdefault("QDRANT_URL", "")
os.environ.setdefault("QDRANT_API_KEY", "")
sys.path.insert(0, str(BACKEND))

from services import study_agent as A                     # noqa: E402

_passed = 0
_failed = 0


def check(title: str, cond: bool, detail: str = "") -> None:
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  [PASS] {title}")
    else:
        _failed += 1
        print(f"  [FAIL] {title}" + (f"  -> {detail}" if detail else ""))


TODAY = _date.today()
D1, D2, D3 = TODAY + timedelta(days=1), TODAY + timedelta(days=2), TODAY + timedelta(days=3)


def cast(d, day, night, lo, hi, wind="东北", power="1-3"):
    return {"date": d.isoformat(), "dayweather": day, "nightweather": night,
            "daytemp": hi, "nighttemp": lo, "daywind": wind, "daypower": power}


# 一份典型的高德返回：实况 + 3 天预报（明天小雨、后天晴、大后天多云）
RES_RAIN = {
    "weather": "阴", "temperature": "26", "winddirection": "西北", "windpower": "3",
    "humidity": "59", "reporttime": "2026-10-23 22:33:54",
    "forecast": [cast(TODAY, "阴", "阴", "19", "26"),
                 cast(D1, "小雨", "阴", "19", "23"),
                 cast(D2, "晴", "晴", "18", "27"),
                 cast(D3, "多云", "阴", "20", "25")],
}
RES_DRY = dict(RES_RAIN)
RES_DRY["forecast"] = [cast(TODAY, "阴", "阴", "19", "26"),
                       cast(D1, "阴", "多云", "19", "26"),
                       cast(D2, "晴", "晴", "18", "27")]

print("--- ① 问句里点了哪几天 ---")
t = A._wx_targets("明天上课要带伞吗", TODAY)
check("「明天上课要带伞吗」-> 只报明天", [d for d, _ in t] == [D1], str(t))
check("「明天…」的 offset 是 1", [o for _, o in t] == [1], str(t))
check("「现在天气怎么样」-> 不按天报（问当下）", A._wx_targets("现在天气怎么样", TODAY) == [],
      str(A._wx_targets("现在天气怎么样", TODAY)))
check("「今天天气怎么样」-> 按今天报或问当下都行，但不能报成明天",
      all(o == 0 for _, o in A._wx_targets("今天天气怎么样", TODAY)),
      str(A._wx_targets("今天天气怎么样", TODAY)))
t2 = A._wx_targets("明后天有雨吗", TODAY)
check("「明后天」-> 两天", [o for _, o in t2] == [1, 2], str(t2))
check("「下周三冷不冷」-> 超出 3 天预报，不硬报（空）",
      A._wx_targets("下周三冷不冷", TODAY) == [], str(A._wx_targets("下周三冷不冷", TODAY)))
check("完全没提时间（「今天穿什么衣服」以外）-> 空",
      A._wx_targets("外面下雨了吗", TODAY) == [], str(A._wx_targets("外面下雨了吗", TODAY)))

print("\n--- ② 明天有雨：结论必须是「要带伞」 ---")
out = A.quick_answer("weather", RES_RAIN, "明天上课要带伞吗")
print("     " + out.replace("\n", "\n     "))
check("先给结论「要带伞」", "要带伞" in out, out)
check("说的是明天（不是现在）", "明天" in out and "现在" not in out, out)
check("带上了日期 10/24 这种可核对的信息", f"{D1.month}/{D1.day}" in out, out)
check("白天夜间分别说清", "白天小雨" in out and "夜间阴" in out, out)
check("有温度区间", "19~23℃" in out, out)
check("不再出现「数据时间」这种实况尾巴", "数据时间" not in out, out)

print("\n--- ③ 明天没雨：结论是「不用带伞」 ---")
out = A.quick_answer("weather", RES_DRY, "明天上课要带伞吗")
print("     " + out.replace("\n", "\n     "))
check("结论是「不用带伞」", "不用带伞" in out, out)
check("不说「要带伞」", "要带伞" not in out.replace("不用带伞", ""), out)

print("\n--- ④ 明后天：两天各一句 ---")
out = A.quick_answer("weather", RES_RAIN, "明后天要带伞吗")
print("     " + out.replace("\n", "\n     "))
check("两行（明天 + 后天）", out.count("\n") >= 1 and "明天" in out and "后天" in out, out)
check("明天有雨、后天没雨，两条结论都在", "要带伞" in out and "不用带伞" in out, out)

print("\n--- ⑤ 没点日期：实况 + 今天夜间结论 ---")
out = A.quick_answer("weather", RES_DRY, "现在天气怎么样")
print("     " + out.replace("\n", "\n     "))
check("报的是实况（现在 + 温度）", "现在" in out and "26℃" in out, out)
check("补了今天夜间的带伞结论", "今天夜间" in out and ("带伞" in out), out)
check("实况仍带数据时间", "数据时间" in out, out)

print("\n--- ⑥ 预报拿不到：明说拿不到，不拿实况冒充 ---")
res_nofc = {k: v for k, v in RES_RAIN.items() if k != "forecast"}
out = A.quick_answer("weather", res_nofc, "明天上课要带伞吗")
print("     " + out.replace("\n", "\n     "))
check("明确说「拿不到」", "拿不到" in out, out)
check("没有把实况当成明天的答案（不能出现「明天 26℃」这种）",
      "明天" in out and "现在" in out, out)
check("给了可执行的下一步（看一眼天气 App）", "App" in out, out)

print("\n--- ⑦ 错误与降级 ---")
out = A.quick_answer("weather", {"error": "未配置高德 Key，天气不可用"}, "明天要带伞吗")
check("没配 Key 时诚实说明，并指路天气 App",
      ("没取到" in out or "查不到" in out) and "App" in out, out)

out = A.quick_answer("weather", RES_RAIN, "明天要带伞吗")   # forecast 里没有"昨天"
check("问过去的日子（预报没有）不会崩", isinstance(out, str) and len(out) > 0, out)

print("\n--- ⑧ 口径守卫：预报按下标取会错位，这里必须是按日期对齐 ---")
offset_res = dict(RES_RAIN)
# 故意让第一项不是今天（模拟高德少给一天）
offset_res["forecast"] = [cast(D1, "小雨", "阴", "19", "23"),
                          cast(D2, "晴", "晴", "18", "27")]
out = A.quick_answer("weather", offset_res, "明天上课要带伞吗")
check("明天仍取到 D1 那条（小雨），没有顺移成后天", "小雨" in out, out)
out2 = A.quick_answer("weather", offset_res, "后天要带伞吗")
check("后天取到 D2 那条（晴，不用带伞）", "不用带伞" in out2, out2)

print("\n--- ⑨ 问「上课」时补一句课表（不多调工具）---")
# 锚点日期必须和「明天」同一个**星期**：课程按周重复（星期相同 + 周次包含），
#    拿"今天 - 7 天"当锚点，问明天（星期不同）就会被判成没课。
COURSES = [
    {"date": (D1 - timedelta(days=7)).isoformat(), "weeks": "", "slot_order": 1,
     "start_time": "08:10", "end_time": "08:55", "location": "启智楼 A301", "name": "高等数学"},
    {"date": (D1 - timedelta(days=7)).isoformat(), "weeks": "", "slot_order": 3,
     "start_time": "10:05", "end_time": "10:50", "location": "致远楼 C302", "name": "大学物理"},
]
note = A._weather_class_note("明天上课要带伞吗", COURSES)
print("     " + repr(note))
check("补了「明天你有 2 节课」", "明天你有 2 节课" in note, note)
check("给了第一节时间和地点（能直接照着走）", "08:10" in note and "启智楼" in note, note)
check("没问上课时不硬塞", A._weather_class_note("明天要带伞吗", COURSES) == "",
      A._weather_class_note("明天要带伞吗", COURSES))
check("没课表时不硬塞", A._weather_class_note("明天上课要带伞吗", []) == "",
      A._weather_class_note("明天上课要带伞吗", []))
note2 = A._weather_class_note("明天上课要带伞吗", [dict(COURSES[0], date=(D1 - timedelta(days=6)).isoformat())])
print("     " + repr(note2))
check("明天确实没课时就说「明天没有课」", "明天没有课" in note2, note2)

print("\n--- ⑩ 扩展口径：未来 N 天 / 太远的那天 / 体感 ---")
t = A._wx_targets_all("未来三天有雨吗", TODAY)
check("「未来三天」-> 今天起 3 天", [o for _, o in t] == [0, 1, 2], str(t))
out = A.quick_answer("weather", RES_RAIN, "未来三天有雨吗")
print("     " + out.replace("\n", "\n     "))
check("三天逐条报出来", out.count("\n") >= 2 and "今天" in out and "后天" in out, out)

out = A.quick_answer("weather", RES_RAIN, "下周三会下雨吗")
print("     " + out.replace("\n", "\n     "))
check("超出 3 天时**明说查不到**（不许退化成报现在）", "查不到" in out, out)
check("说清是几号/周几", ("周" in out) and ("/" in out), out)

out = A.quick_answer("weather", RES_RAIN, "明天冷不冷")
print("     " + out.replace("\n", "\n     "))
check("问冷热 -> 补体感建议", any(w in out for w in ("不冷不热", "有点热", "偏热", "有点凉", "偏冷")), out)
out = A.quick_answer("weather", RES_RAIN, "明天要带伞吗")
check("没问冷热 -> 不塞体感", not any(w in out for w in ("不冷不热", "有点凉", "偏冷")), out)

print("\n" + "=" * 56)
print(f"结论: {_passed} 通过 / {_failed} 失败")
sys.exit(1 if _failed else 0)
