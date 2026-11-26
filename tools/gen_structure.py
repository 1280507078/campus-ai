"""重建「包内结构.txt」（Windows 记事本可读）。

为什么要做成项目里的正式工具，而不是一次性脚本
--------------------------------------------
这份清单是**用户排查问题时的第一手资料**：它列了每个文件的大小、本包的构建号、
以及「改了代码没生效时该看哪里」。它必须随每次打包更新，否则会误导用户
（清单说构建 g、实际包是 h）。以前它是临时脚本 + 手工清单，容易漏。

用法：
    python tools/gen_structure.py            # 按文件系统实际内容重建清单

⚠️ 编码选择（出现过问题，别改回去）：
  最初用 UTF-8 + BOM（`utf-8-sig`）写这个文件，理由是「记事本需要 BOM」。
  但 tools/check_encoding.py 会**正确**地把它判为错误：
      .txt 这类会被 cmd / pip 等按系统 ANSI 编码（cp936）读取的文件里，
      UTF-8 的 BOM 字节 EF BB BF 不是合法的 GBK 序列，
      在中文 Windows 上会显示成开头的乱码方块。
  本项目里中文字符全部在 GBK 范围内（已校验），所以直接写 **GBK + 无 BOM**：
  记事本、type、findstr 都能正常读，也和项目其它 .txt 保持一致。

⚠️ 换行必须是 CRLF（记事本否则会显示成一大坨）。
"""

from __future__ import annotations

import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "包内结构.txt"

# 打包时排除的东西
EXCLUDE_DIRS = {
    ".git", ".codebuddy", "node_modules", "__pycache__", "screenshots",
    ".pytest_cache", ".mypy_cache", ".venv", "venv", "dist", "build",
    # backend/certs（自签证书）不再生成；该目录若仍留在工作区（含私钥），
    # 也不应被打进交付包。⚠️ 要和 gtest/pack_zip.py 保持一致。
    "certs",
    # 数据「输出」目录（services/data_export.py 写的 JSON）：里面是**真实用户数据**
    # （账号名、课表、情绪对话原文、向量统计）。打进交付包就是隐私事故。
    # 必须和 gtest/pack_zip.py 的 EXCLUDE_DIRS 保持一致。
    "data_export",
    # 评测报告（tools/eval_agent.py 写的 agent_eval_*.json）：本机跑出来的
    # 题目与回答，既不是交付物、也不是用户要的东西。pack_zip 早就排掉了，
    # 清单里却还列着 —— 打包时 verify_zip 报「清单多 12 条、zip 里没有」。
    # 两边的排除表是同一件事，改一处必须改另一处。
    "reports",
    # 用户上传的失物招领图片：真实用户内容，和 data_export 同理，
    # 不能打进交付包。⚠️ 必须和 gtest/pack_zip.py 的 EXCLUDE_DIRS 保持一致。
    "uploads",
}
EXCLUDE_NAMES = {".DS_Store", "Thumbs.db", "包内结构.txt", "campus-ai.zip"}
# .package_marker 也不打包：它由 database.py 在每次启动时用源码 mtime
#    **自动生成**，用来检测「换了新包」并清库。把一个本机生成的指纹打进包里，
#    反而可能让新机器首次启动就误判「换过包」而清掉用户数据。
#
# backend/.env **要**打包。
#    README 与「如何启动.md」一直承诺「压缩包里 backend/.env 已经填好全部 Key、
#    开箱即用」，所以它必须真的在包里 —— 排除它会让人找不到启动说明，
#    用户解压后就撞上「27 个接口全在、天气和 AI 却全是占位文案」。
#    代价：交付包带着真实 Key，**不要转发给别人、不要上传到公开仓库**。
#    （.gitignore 仍然排除 .env —— git 仓库里不该有 Key。两条规则各管一段，不冲突。）
#
# backend/campus_ai.db 不打包：它是 SQLite 里的**用户数据**，属于本机
#    运行时产物。开发机上跑过测试后它就存在了（几百个测试账号），清单若把它
#    列进「包内结构」，用户解压后对照清单反而找不到，白白怀疑"是不是少文件了"。
#    包里的数据靠**首次启动播种**（seed.seed_demo_content），库本身不带。
#
# 这张表必须和 gtest/pack_zip.py 的 EXCLUDE_REL **逐项相同**：
#    清单与包一旦分叉，用户就会看到「清单里有、包里没有」。历史上出过两次，
#    都是"只在一边加规则"造成的。docs 那两条是 审计补上的。
EXCLUDE_REL = {
    "backend/.package_marker",
    "backend/campus_ai.db",
    # 两份文档的「可读版」只随提交包（-ss）提供，正式包里只有 README.md
    # 与 docs/技术文档.pdf —— pack_zip 排掉的两个文件，这里必须一起排。
    "docs/README.pdf", "docs/技术文档.md",
    # 语料指纹（services/rag_docs.py 写的运行时产物）。它是**本机状态**，
    # 不属于「这个包里有什么」—— 列进去会让用户对照清单时找不到它。
    "backend/data/.docs_fingerprint",
}
# 还要按**前缀**排除：build q 起「换包」不再删库，而是把旧库另存成
#    backend/campus_ai.db.bak-<旧标识>。名字带后缀，上面那个精确匹配逮不住 ——
#    而那是**用户数据**（账号 / 课表 / 情绪记录），绝不能进包、也不该列进清单。
#    包里**不带库**：干净解压 → 启动时建库并播种演示数据（seed.seed_demo_content）。
#      所以这里原样保留，别为了让包"有数据"而放行。
#    `.env.bak-mail-*` 是 tools/setup_mail.py 改配置前留的备份 —— **同样含授权码**。
#      不挡的话包里会多出一个 `.env` 的同款副本：既重复又容易被人当成"示例配置"。
#    要和 gtest/pack_zip.py 的 EXCLUDE_REL_PREFIX 保持一致。
EXCLUDE_REL_PREFIX = ("backend/campus_ai.db", "backend/.env.bak")


def collect() -> list[tuple[str, int]]:
    """返回 [(相对路径, 字节数), ...]，按路径排序。"""
    items: list[tuple[str, int]] = []
    for p in sorted(ROOT.rglob("*")):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(ROOT).parts
        if any(part in EXCLUDE_DIRS for part in rel_parts):
            continue
        if p.name in EXCLUDE_NAMES:
            continue
        if p.relative_to(ROOT).as_posix() in EXCLUDE_REL:
            continue
        if p.relative_to(ROOT).as_posix().startswith(EXCLUDE_REL_PREFIX):
            continue
        if p.suffix == ".pyc":
            continue
        # backend 下**任何** SQLite 文件都不进清单 —— 与 pack_zip 的同名规则对称。
        # 只挡 campus_ai.db* 会漏掉本地验证时顺便建的临时库。
        if p.relative_to(ROOT).as_posix().startswith("backend/") and p.suffix == ".db":
            continue
        # 任何 .zip 都不进清单 —— 和 gtest/pack_zip.py 一致。交付包本身也是
        #    .zip，若有人把上一版包留在项目目录里，清单会把它当成「包内文件」列
        #    出来，用户对照清单自然找不到它。清单必须如实描述**打包的那一批**。
        if p.suffix == ".zip":
            continue
        items.append((p.relative_to(ROOT).as_posix(), p.stat().st_size))
    return items


def build_tag() -> str:
    """构建号从 backend/build.txt 读 —— 唯一来源。"""
    try:
        return (ROOT / "backend" / "build.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return "UNKNOWN"


def main() -> int:
    items = collect()
    total = sum(sz for _, sz in items)
    tag = build_tag()

    # 按顶层目录分组，根目录文件放最后
    groups: dict[str, list[tuple[str, int]]] = {}
    order: list[str] = []
    for rel, sz in items:
        top = rel.split("/")[0] if "/" in rel else "（根目录）"
        if top not in groups:
            groups[top] = []
            order.append(top)
        groups[top].append((rel, sz))
    order = [g for g in order if g != "（根目录）"]
    if "（根目录）" in groups:
        order.append("（根目录）")

    L: list[str] = []
    L.append("Campus AI Assistant —— 包内结构")
    L.append("=" * 56)
    L.append("")
    L.append(f"共 {len(items)} 个文件，合计 {total:,} 字节")
    L.append(f"本包构建号：{tag}")
    L.append("")
    L.append("说明：本包零依赖即用，不需要 Node.js / npm / 构建。")
    L.append("      双击 start-windows.bat 即可（首次会自动装 Python 依赖）。")
    L.append("      详见 docs/如何启动.md。")
    L.append("")
    L.append("本版要点：")
    L.append("  · 学业规划：Agent 走 8 个真实工具，流式进度 + 本地规则兜底。")
    L.append("  · 情绪陪伴与测评：长期记忆、五种量表、心情日历。")
    L.append("  · 校园地图：自建路网、步行导航、食堂档口。")
    L.append("  · 失物招领：发布 / 审核 / 认领，图片识别辅助填表。")
    L.append("  · 校内文档检索：47 篇语料，字面 + 向量双通道。")
    L.append("")
    L.append("-" * 56)
    L.append("")

    for g in order:
        files = groups[g]
        L.append("【根目录】" if g == "（根目录）" else f"【{g}/】 （{len(files)} 个）")
        for rel, sz in files:
            L.append(f"    {rel:<52} {sz:>9,} 字节")
        L.append("")

    L.append("-" * 56)
    L.append("")
    L.append("换了新包之后，先确认「跑的是新包」（重要）：")
    L.append("  1) 启动时看横幅里的 Package build，应当等于本清单第 5 行的构建号。")
    L.append("     若不是（或弹出向上找目录的警告），说明启动脚本用的是旧文件夹：")
    L.append("     关掉所有窗口 -> 把旧文件夹整个删掉 -> 重新解压到全新的路径。")
    L.append("  2) 登录页页脚显示「后端构建 …」，应与上面的构建号一致。")
    L.append("  3) 浏览器打开 http://127.0.0.1:8000/api/ping 也能看到同一个号。")
    L.append("")
    L.append("放到服务器 / 云平台上跑（可选）：")
    L.append("  服务读 PORT 环境变量（顺序 CAMPUS_API_PORT -> PORT -> API_PORT），")
    L.append("  并监听 0.0.0.0，所以云平台直接 python backend/main.py 就能起；")
    L.append("  只有**一个**端口，前端由后端在 /app 下一起托管，不需要另外起静态服务。")
    L.append("  页面走 https 时前端会自动同源调用 /api（不会拼出 http:// 触发混合内容拦截）。")
    L.append("")
    L.append("装完先确认依赖齐全：")
    L.append("  双击 check-windows.bat，看第 5 项 Backend dependencies")
    L.append("  显示 ALL OK 就没问题；显示 MISSING 就重新双击 start-windows.bat")
    L.append("")
    L.append("导入课表只需要 xlrd + openpyxl，不需要 pandas。")
    L.append("")
    L.append("关键文件：")
    L.append("  backend/build.txt                     构建号唯一来源（接口/横幅都读它）")
    L.append("  backend/main.py                       FastAPI 入口（读 PORT，可公网部署）")
    L.append("  backend/requirements.txt              后端依赖（pandas 已标为可选）")
    L.append("  backend/services/timetable_excel.py   Excel 解析（自带无 pandas 降级路径）")
    L.append("  backend/services/study_agent.py       ★ 学业规划 Agent：8 个真实工具的 schema + 实现 + 调用循环")
    L.append("  backend/services/data_export.py       ★ 数据输出：删数据前把库/向量库数据打印并落 JSON（换包=全部，注销=个人）")
    L.append("  start-windows.bat                     启动脚本（含向上找目录的告警 + 手机连通性排查）")
    L.append("  tools/bump_build.py                   一处改构建号，全项目同步")
    L.append("  tools/sync_launcher.py                两份启动脚本整文件同步（要么一致要么报错）")
    L.append("  tools/check_bat.py                    启动脚本自检（含依赖清单一致性）")
    L.append("  frontend/js/campus-graph.js           校园路网（折线几何 + Dijkstra + 文字指引）")
    L.append("  frontend/js/nav.js                    导航交互（吸附、文字指引、起点兜底）")
    L.append("  tools/test_campus_graph.mjs           校园路网回归（81 项；核心=折线几何不许丢）")
    L.append("  tools/qa_campus_graph.py              ★ 贴路硬指标（把路网投到底图路像素上量距离）")
    L.append("  tools/refdata/campus_shot.png         上面那个脚本用的标定底图（高德干净底图）")
    L.append("  tools/test_scan_login_contract.py     扫码登录 + 起点兜底契约（27 项，含删定位负向守卫）")
    L.append("  tools/test_auth_token.mjs             鉴权 token 契约 + 扫码文案口径（21 项，含网关改写 Authorization 的复现）")
    L.append("  tools/test_timetable_freeze.mjs       课表冻结 + 按周显示回归")
    L.append("  tools/test_xls_import.mjs             Excel 导入回归（第8节测缺 pandas 降级）")
    L.append("  tools/test_campus_places.mjs          校园点位数据契约（27 项，纯 Node 秒级，无需浏览器）")
    L.append("  tools/test_plan_chat.mjs             ★ 学业规划对话框契约（55 项：旧表单不许回来 + 天数从话里认 + 发送必须带课表）")
    L.append("  tools/test_term_timetable.mjs        ★ 「时间表」术语契约（51 项：三页文案统一 + 旧词不许回来 + 内部名不许改）")
    L.append("  frontend/js/planner-plan.js          ★ 学业规划对话框逻辑（发消息 / 天数识别 / 等待提示 / 调用记录渲染）")
    L.append("  tools/test_study_agent.py             学业规划 Agent 契约（36 项：锚点日期 + 逐天星期清单 + 多轮 context + 防幻觉兜底）")
    L.append("  tools/test_data_export.py            数据输出契约（22 项：换包/注销两条路径 + 输出必须先于删除的顺序守卫）")
    L.append("")

    # GBK + 无 BOM（原因见文件顶部说明），换行 CRLF
    data = ("\r\n".join(L) + "\r\n").encode("gbk")
    OUT.write_bytes(data)

    print(f"已写入 {OUT.relative_to(ROOT)}（GBK 无 BOM，{len(data):,} 字节）")
    print(f"文件数 = {len(items)}，合计 {total:,} 字节，构建号 = {tag}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
