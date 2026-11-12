"""食堂档口 + 情绪测评中心：接口、数据与页面清单。

## 为什么把这两块钉在一起

两者均按竞赛包的交付范围裁剪：

  · 食堂：**保留档口**（地图功能的第二屏），竞赛包不含 todo 与实时行走；
  · 测评：**仅保留精简与完整两种量表**，不包含趣味测评（MBTI / DISC / 大五）
    与心情日历。上述排除项容易在后续改动中被重新引入，
    因此以静态断言固定：页面不得出现相关词。

跑法：python tools/test_canteen_quiz.py
"""
import os
import re
import sys
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="cq_")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_tmp, "cq.db")
os.environ["GLM_API_KEY"] = ""
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""
os.environ["AMAP_WEB_KEY"] = ""
os.environ["ADMIN_USERNAME"] = ""
os.environ["ADMIN_PASSWORD"] = ""
os.environ["DEMO_USERNAME"] = ""
os.environ["DEMO_PASSWORD"] = ""

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient        # noqa: E402
from main import app                             # noqa: E402

FE = ROOT / "frontend"
_pass = _fail = 0


def check(name, ok, detail=""):
    global _pass, _fail
    if ok:
        _pass += 1
        print(f"  [PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        _fail += 1
        print(f"  [FAIL] {name}  {detail}")


def read(p):
    return (FE / p).read_text(encoding="utf-8")


print("== 1. 食堂：数据、接口、图片 ==")
with TestClient(app) as c:
    r = c.get("/api/canteen/list")                     # 公开只读，不带 token
    check("清单接口不要求登录", r.status_code == 200, str(r.status_code))
    data = r.json()
    canteens = data.get("canteens") or []
    check("5 个食堂", len(canteens) == 5, str(len(canteens)))
    check("档口总数 63", sum(x["stallCount"] for x in canteens) == 63,
          str(sum(x["stallCount"] for x in canteens)))
    check("清单带封面与招牌名", bool(canteens[0]["covers"]) and bool(canteens[0]["top"]),
          str(canteens[0])[:120])

    r = c.get("/api/canteen/dongqu")
    check("东区详情 200", r.status_code == 200, str(r.status_code))
    d = r.json()
    check("东区 7 层", d["floors"] == 7, str(d.get("floors")))
    check("东区 36 个档口", len(d["stalls"]) == 36, str(len(d["stalls"])))
    check("按楼层排序（第一个在 2 楼）", d["stalls"][0]["floor"] == 2,
          str(d["stalls"][0]["floor"]))
    check("每个档口都有名字", all(s["name"] for s in d["stalls"]))

    r = c.get("/api/canteen/nope")
    check("不存在的食堂 404", r.status_code == 404, str(r.status_code))

    # 照片路径必须真的存在：写错一个字母页面就是一块灰底，接口不会报错
    missing = [s["photo"] for s in d["stalls"]
               if s["photo"] and not (FE / s["photo"]).exists()]
    check("档口照片文件都在", not missing, str(missing[:3]))

print("\n== 2. 测评：只认精简（16）与完整（90）==")
with TestClient(app) as c:
    c.post("/api/auth/register", json={"username": "cq", "password": "cq-pass-123"})
    tok = c.post("/api/auth/login",
                 json={"username": "cq", "password": "cq-pass-123"}).json()["access_token"]
    H = {"X-Campus-Token": tok}

    r = c.post("/api/emotion/assess", json={"scale": "phq-full", "answers": [1] * 16}, headers=H)
    j = r.json().get("result", {})
    check("精简 16 题 200", r.status_code == 200, str(r.status_code))
    check("精简出抑郁/焦虑两维", j.get("depression") == 9 and j.get("anxiety") == 7,
          f"{j.get('depression')}/{j.get('anxiety')}")
    check("精简带原切点分档", j.get("depressionLevel") == "轻度", str(j.get("depressionLevel")))

    r = c.post("/api/emotion/assess", json={"scale": "scl90", "answers": [2] * 90}, headers=H)
    j = r.json().get("result", {})
    check("完整 90 题 200", r.status_code == 200, str(r.status_code))
    check("完整只给 GSI", abs(float(j.get("gsi", 0)) - 2.0) < 1e-6, str(j.get("gsi")))
    check("完整不写 depression 字段", "depression" not in j, str(list(j))[:80])

    r = c.post("/api/emotion/assess", json={"scale": "phq-full", "answers": [1] * 8}, headers=H)
    check("题数不够就拒收", r.status_code == 400, str(r.status_code))
    check("拒收文案说清要几题", "16" in r.json().get("detail", ""), r.json().get("detail"))

    r = c.post("/api/emotion/assess", json={"answers": [3] * 8}, headers=H)
    check("老前端不传 scale 仍按 8 题版收下", r.status_code == 200, str(r.status_code))

    r = c.post("/api/emotion/assess", json={"scale": "scl90", "answers": [9] * 90}, headers=H)
    check("越界值夹到 1~5", r.json()["result"].get("gsi") == 5.0, str(r.json()["result"].get("gsi")))

print("\n== 3. 页面：页签与量表清单 ==")
nav = read("nav.html")
check("地图页有「地图导航｜食堂档口」", 'href="canteen.html"' in nav and "食堂档口" in nav)
canteen = read("canteen.html")
check("食堂页存在且有同一排页签",
      "地图导航" in canteen and "食堂档口" in canteen and "canteen.js" in canteen)

center = read("emotion-quiz.html")
check("测评中心由清单渲染（不写死量表）",
      center.count('<script src="js/quiz/quiz-center.js') == 1
      and 'id="scale-groups"' in center, "")
scales = read("js/quiz/scales.js")
visible = re.findall(r'id: "([a-z0-9-]+)",\s*\n\s*group', scales)
check("评测中心可见量表 = 精简 + 完整",
      [x for x in visible if x != "phq-lite"] == ["phq-full", "scl90"], str(visible))
check("趣味测评没有搬过来",
      not re.search(r'"mbti"|"disc"|"big5"', scales), "scales.js 仍有趣味量表")
check("没有趣味分组", '"fun"' not in scales, "scales.js 仍留着 fun 分组")

for page in ("emotion-chat.html", "emotion-quiz.html", "emotion-result.html",
             "emotion-quiz-run.html"):
    s = read(page)
    check(f"{page} 有情绪两页签",
          'href="emotion-chat.html"' in s and 'href="emotion-quiz.html"' in s)
    check(f"{page} 没有心情日历", "心情日历" not in s and "emotion-trend.html" not in s)

check("答题页按 ?scale= 取量表",
      "URLSearchParams" in read("js/quiz/quiz-run.js")
      and "scale" in read("js/quiz/quiz-run.js"))

print("\n== 4. 题库条数与页面上的数字对得上 ==")
scl_src = read("js/quiz/scale-scl90.js")
check("SCL-90 真的 90 题", len(re.findall(r"\{ n: \d+", scl_src)) == 90,
      str(len(re.findall(r"\{ n: \d+", scl_src))))
phq_src = read("js/quiz/scale-phq.js")
check("PHQ+GAD 真的 16 题", len(re.findall(r'q: "', phq_src)) == 16,
      str(len(re.findall(r'q: "', phq_src))))
check("卡片上的题数取自题库（不手写）",
      "s.count} 题" in read("js/quiz/quiz-center.js"), "题数写死了")

print("\n== 5. 后端不再给趣味量表留口子 ==")
emo = (ROOT / "backend" / "routers" / "emotion.py").read_text(encoding="utf-8")
check("SCALE_LEN 只有三种（含 8 题历史版）",
      set(re.findall(r'"(phq-lite|phq-full|scl90)": \d+', emo)) == {"phq-lite", "phq-full", "scl90"},
      str(re.findall(r'"(phq-lite|phq-full|scl90)": \d+', emo)))
check("没有 kind=fun 分支", '"fun"' not in emo)

print("\n== 6. 答题页：连点只交一次、未知量表不留死按钮 ==")
run = read("js/quiz/quiz-run.js")
check("提交有「在飞」标志（不是只靠按钮 disabled）",
      "let submitting = false" in run and "if (submitting) return" in run)
# 禁用按钮发生在 await 之后的话，等接口的那几百毫秒里还能再点一次 —— 一次测评写两条记录
check("标志置位早于提交请求",
      0 <= run.find("submitting = true") < run.find('await api("/emotion/assess"'),
      f"{run.find('submitting = true')} vs {run.find('await api(\"/emotion/assess\"')}")
check("未知量表收起进度与提交按钮",
      '".quiz-progress"' in run and "btn-submit" in run and "hidden = true" in run)

center_js = read("js/quiz/quiz-center.js")
check("只有一个分组时不重复渲染分组标题与徽章",
      "QUIZ_GROUPS.length > 1" in center_js
      and 'MULTI_GROUP ? `<div class="quiz-group-head">' in center_js
      and 'MULTI_GROUP ? `<span class="scale-badge' in center_js)
check("测评中心不再调用不存在的 loadHistory",
      "loadHistory" not in center_js)

css = read("css/style.css")
check("窄屏选项按列均分（不再 3+1 / 4+1）",
      ".quiz-item .opts.opts-5" in css and "grid-template-columns: repeat(2, minmax(0, 1fr))" in css)

can = read("js/canteen.js")
check("地址里是坏 key 时回列表并抹掉参数",
      "history.replaceState" in can)

print(f"\n合计：{_pass} 通过，{_fail} 失败")
sys.exit(1 if _fail else 0)
