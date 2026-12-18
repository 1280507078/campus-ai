#!/usr/bin/env python3
"""小Y 手册速查（`GET /api/planner/docs/search`）的契约测试。

跑法：python tools/test_docs_search_api.py

## 这个文件在钉什么

**1. 只读、不调模型。**
   小Y 的面板挂在每一页上，它多一条会写数据或调模型的接口，代价是全局的。
   这里钉住：这条接口只读，路由里不出现 `/chat`，也不写库。

**2. 片段要是人话。**
   检索块是给模型看的：带 markdown 强调符、带表格竖线、开头还可能有
   「（官网原文此处是流程图，图片未收录）」这种维护者批注。直接念给用户
   就露馅了。这里逐条钉 `_snippet` 的输出。

**3. 查不到就是查不到。**
   向量库没配 / 检索异常时返回 `count: 0`，不能抛 500，更不能编一段。
   面板据此改走「去手册问答页问」。

全程用临时库，QDRANT 指向空 —— 不碰真实云实例，也不碰 backend/campus_ai.db。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"

_TMP_DB = Path(tempfile.gettempdir()) / f"campus_docs_search_{os.getpid()}.db"
if _TMP_DB.exists():
    _TMP_DB.unlink()
os.environ["DATABASE_URL"] = "sqlite:///" + _TMP_DB.as_posix()
# 真实 Qdrant 里是别的用户的记忆，测试一律断开。
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""

sys.path.insert(0, str(BACKEND))

passed = 0
failed: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    global passed
    if cond:
        passed += 1
        print(f"  [PASS] {name}" + (f"  {extra}" if extra else ""))
    else:
        failed.append(name)
        print(f"  [FAIL] {name}  {extra}")


print("\n--- ① 路由：只读、不调模型 ---")
planner_src = (BACKEND / "routers" / "planner.py").read_text(encoding="utf-8")
quick_src = (BACKEND / "services" / "docs_quick.py").read_text(encoding="utf-8")
check("路由已注册 /docs/search", '@router.get("/docs/search"' in planner_src)
check("走 docs_quick，不在这里自己拼检索", "from services import docs_quick" in planner_src)
check("服务层只调检索，不调模型", "glm_chat" not in quick_src and "search_docs" in quick_src)
check("服务层没有写库", "db.commit" not in quick_src and "session" not in quick_src)

print("\n--- ② 片段要能直接念 ---")
from services import docs_quick                                   # noqa: E402

s1 = docs_quick._snippet("**加粗**的`代码`  和   多余空格")
check("去掉 markdown 强调符与反引号", s1 == "加粗的代码 和 多余空格", repr(s1))

s2 = docs_quick._snippet("| 楼层 / 区域 | 开放时间 | 服务内容 | 备注 |\n| --- | --- | --- | --- |\n| 一楼 | 8:00-22:00 | 咨询 | — |\n| 二楼 | 8:00-21:40 | 借阅 | — |")
check("表格行变成「单元格，单元格」，分隔行丢掉",
      "一楼，8:00-22:00" in s2 and "---" not in s2, repr(s2))
# 三列以上的宽表**要保留表头**：评分细则里「项目 | 国家级 | 省级 | 院级」，
#   表头是后面那串数字唯一的列名；丢掉就成「演出，5，3，2，1」，看不出对应关系。
check("宽表（≥3 列）保留表头，数字才有列名", "楼层 / 区域" in s2, repr(s2))

s2b = docs_quick._snippet("| 项目 | 得分 |\n| --- | --- |\n| 全国大学英语四级 425 分及以上 | 2 |")
check("两列表头（全短词、无数字）仍然不念（数据行自带说明）",
      "项目" not in s2b and "425 分及以上，2" in s2b, repr(s2b))

s2c = docs_quick._snippet("| 项目 | 国家级 | 省级 | 市或校级 | 院级 |\n"
                          "|---|---|---|---|---|\n| 文明班级、文明宿舍 | — | — | 3 | 1 |")
check("宽表里的「—」保留占位，数字不会串到上一列的列名上",
      "文明班级、文明宿舍，—，—，3，1" in s2c, repr(s2c))

s3 = docs_quick._snippet("（官网原文此处是流程图，图片未收录；下面是文字说明。）1、申请路径：以报告形式。")
check("开头的维护者批注被摘掉", not s3.startswith("（"), repr(s3))

long = "第一句话在这里。" * 60
s4 = docs_quick._snippet(long)
check("超长片段被截断且在句号上断开",
      len(s4) <= docs_quick.MAX_SNIPPET and s4.endswith("。"), f"{len(s4)} 字")

print("\n--- ③ 查不到就返回空 ---")
import asyncio                                                     # noqa: E402

empty = asyncio.run(docs_quick.lookup("四六级怎么报名", limit=3))
check("Qdrant 未配置时返回 count=0（不抛异常）",
      empty == {"count": 0, "hits": []}, str(empty)[:80])
check("空问句也返回空", asyncio.run(docs_quick.lookup(""))["count"] == 0)

print("\n--- ④ 真接口：401 / 200 / 参数上限 ---")
from fastapi.testclient import TestClient                          # noqa: E402
from main import app                                               # noqa: E402

with TestClient(app) as c:
    r = c.get("/api/planner/docs/search", params={"q": "图书馆"})
    check("未登录取不到手册片段", r.status_code == 401, str(r.status_code))

    reg = c.post("/api/auth/register",
                 json={"username": "docs_quick_a", "password": "pass12345"})
    assert reg.status_code == 200, reg.text
    hdr = {"X-Campus-Token": reg.json()["access_token"]}

    r = c.get("/api/planner/docs/search", params={"q": "图书馆开放时间"}, headers=hdr)
    check("登录后 200，且形状是 {count, hits}", r.status_code == 200 and
          set(r.json()) == {"count", "hits"}, r.text[:80])
    check("检索不可用时 hits 为空，不编内容", r.json()["hits"] == [])

    r = c.get("/api/planner/docs/search", params={"q": "长" * 200}, headers=hdr)
    check("问句长度有上限（200 字 -> 422）", r.status_code == 422, str(r.status_code))

    r = c.get("/api/planner/docs/search", params={"q": "图书馆", "limit": 9}, headers=hdr)
    check("limit 有上限（9 -> 422）", r.status_code == 422, str(r.status_code))

print()
print(f"{passed} 通过，{failed} 失败")
print(f"[ OK ] {passed} 项全部通过" if not failed else "[FAIL] 见上面")
raise SystemExit(0 if not failed else 1)
