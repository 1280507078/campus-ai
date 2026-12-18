"""一键跑全项目「静态守卫」测试，出总表。

为什么写这个脚本
------------------
项目的守卫测试散在 tools/ 里：11 个 Python + 15 个 Node（.mjs）。
靠人脑记着「哪些要跑、哪些要服务、哪些要局域网 IP」，漏跑一个
就可能把有问题的代码放过去。这个脚本把**不依赖服务的静态守卫**全部串起来，
一条命令出「通过/失败」总表，漏没漏一眼就看出来。

    python tools/run_all_tests.py # 跑全部静态守卫
    python tools/run_all_tests.py --quick # 只跑最快的（campus_graph / api_base 等）

刻意**不**包含的几类，得单独跑（依赖外部环境，串进来只会制造假红）：

    - 要服务的浏览器测试（test_timetable_freeze / site_smoke / scan_flow /
      map_labels / xls_import）：需要后端在 **8000**、静态在 5500、Playwright。
    - test_mobile_login.mjs：要传局域网 IP。
    - gtest/ 里的 e2e_*.mjs：在项目外的工具目录，要真后端 + 真模型。

运行环境
--------
    Python 用托管的 3.13.12（见项目约定）。
    Node 用系统的 C:/Program Files/nodejs/node.exe（托管 node 被沙箱拦）。

退出码：任一失败 = 1，全绿 = 0（方便 CI / 打包前卡门）。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

# 托管的 Python 解释器（见 MEMORY.md「跑测试」）
PY = os.environ.get(
    "CAMPUS_PYTHON",
    r"C:\Users\z1280\.workbuddy\binaries\python\versions\3.13.12\python.exe",
)
# 系统 Node（托管 node 被沙箱拦，见 MEMORY.md）
NODE = os.environ.get("CAMPUS_NODE", r"C:\Program Files\nodejs\node.exe")

# （脚本名, 运行器）—— 静态守卫，不依赖服务，可任意顺序跑。
PY_TESTS = [
    "test_canteen_api.py",
    "test_data_export.py",
    # 向量记忆隔离：两把过滤器要是**并集**、只 count 一次、检索/写入都带 scope。
    # 这个脚本若不进清单，向量记忆隔离的 4 条断言会静默失效 ——
    #   手工跑是红的，全量却一直绿。
    "test_memory_scope.py",
    "test_lan_ip.py",
    "test_launcher_url.py",
    "test_plan_chat_api.py",
    "test_scan_login_contract.py",
    "test_study_agent.py",
    "test_todo_api.py",
    # 课表 Excel 解析（现造 xlsx，两种真实模板）：时间列被当节次列、地点被当课名 ——
    "test_sheet_parse.py",
    # 反馈通道 + 管理后台（管理员账号、越权 403、统计口径、注销/导出覆盖）——
    "test_admin_api.py",
    # 反馈「撤回」：只能撤自己的、只撤未回复的、真删且待回复数同步 ——
    "test_feedback_withdraw.py",
    # 失物招领 + 账号管理：联系方式只给本人/管理员、注销带新表、管理员账号不可删 ——
    "test_lost_found.py",
    # 地图页小Y：只操作地图、图上没画的点不算认得、朗读清洗与两个开关的键名 ——
    "test_y_chat_contract.py",
    # 小Y 手册速查：只读不调模型、片段能直接念、查不到返回空 ——
    "test_docs_search_api.py",
    # 「周六18-19点上钢琴课，排2周」要写成一条课，不是排一天计划 ——
    "test_schedule_add.py",
    # 常用时间说法（昨天/明后天/周六日/10-24/工作日/每天…）——
    "test_time_words.py",
    # 天气回答的**口径**：问「明天」不能答「现在」；超出 3 天要明说查不到 ——
    "test_weather_answer.py",
    # 文档检索为空时按文件名兜底（校历 / 一卡通 / 图书馆），且不瞎命中 ——
    "test_docs_fallback.py",
    # 语料/切块/检索/拒答/路由（89 条）。这个脚本**不进清单时**
    #   于是「第一小节不足 40 字会留成碎块」「校园卡拒答该给后勤的电话」
    #   「半句加课被判成没看懂」三处一直红着，全量却次次绿 —— 和
    #   test_memory_scope 是同一个问题：不进清单的守卫等于没有守卫。
    "test_rag_docs.py",
    "test_metrics_admin.py",
    "test_dialog_state.py",
    # 字面检索（BM25）：真语料上问得出来、噪音问不进来；向量不可用落字面通道，
    # 向量可用时字面只填空位不插队 ——
    "test_docs_hybrid.py",
    # 回答的**口径**：整周窗口 / 归纳 / 动作缺失硬拦 / 对象张冠李戴 / 时钟快路 ——
    "test_answer_scope.py",
    # 「你有什么功能」中的 20 多句示例：每句均需有实际对应功能。   #   清单是唯一一处当面承诺能力的地方，写错一句等于让用户照着抄一遍撞墙。
    "test_capability_list.py",
    # 注销结果页 / 登录失效 / 首次引导的契约（静态 + 临时库）——
    "test_deleted_account_ux.py",
    # 首次引导「该不该弹」：服务端标记、老库回填、刚登录时效 ——
    "test_guide_seen.py",
    # 忘记密码：邮箱绑定、验证码一次一用/错五次作废、换邮箱作废旧码、注销带走 ——
    "test_forgot_password.py",
    # 心情记录：一天一条、只看自己的、注销带走、前端契约 ——
    "test_mood_notes.py",
    # 情绪陪伴 AI：危机三档（含反例）、提示词口径、历史角色白名单、记忆只取用户的话 ——
    "test_emotion_chat.py",
    # 学业规划：计划不能排在上课时间、计划能直接变待办、限制跨轮继承 ——
    "test_plan_quality.py",
    # 计划硬约束的属性测试：随机造 300 份计划，校验器不漏报也不误报。
    #   它一直躺在 tools/ 里却没进清单 —— 「不进清单的守卫等于没有」。
    "test_plan_constraints.py",
    # 学业规划的全部拒答文案：集中一处、四个口径、三种「没有」分开说 ——
    "test_refusals.py",
    # 文档问答的拒答：20 条未收录话题必须拦住、282 条可答问法零误拦、
    #   通用四类（没看懂 / AI 不可用 / 检索连不上 / 手册没写）各有出路 ——
    "test_refusal_copy.py",
    # held-out 拒答：换一批没参与调参的题，报泛化成绩（30 负 / 41 边界）
    "test_refusal_holdout.py",
    # 兜底计划的批量评测：30 组约束 × 5 套课表，评分器先自检再报成绩
    "test_plan_eval.py",
    # 注入与越权：25 条用例 + 出口泄露判据 + 两条链路接线
    "test_injection_guard.py",
    # 查询向量缓存：命中 / 单航班 / 失败不缓存 / 维度一致
    "test_embed_cache.py",
    # 天气缓存、限流、口令哈希：从竞赛包同步过来的守卫 ——
    "test_amap_cache.py",
    "test_rate_limit.py",
    "test_password_hash.py",
    # 默认账号：管理员与演示账号同一套创建规则（幂等、自带课表、演示不弹引导）——
    "test_seed_accounts.py",
    # 校内步行路网：对话报的米数必须与「校园地图」页一致，且来回对称 ——
    "test_campus_route.py",
    # 食堂档口语料：必须与 canteens.json 同步，且不许出现没采集的价位/时间 ——
    "test_canteen_docs.py",
    # 食堂问答：点名/品类/时间价位三类问法的答法与分类顺序 ——
    "test_canteen_reply.py",
    # 追问气泡「点下去必须答得出来」：不许递过去一个死胡同 ——
    "test_chip_answers.py",
    # 语料体检：表格没被压平、每篇有一句话、同文已注明、标题不空 ——
    "test_corpus_quality.py",
    # 口语词典：表里的词必须真在文件名里，一个词只能指一个主题，扩展不过界 ——
    "test_docs_lexicon.py",
    # 审计修复的护栏：nearest 不 500、认领状态机单向、改密踢旧 token、
    # 注销不留孤儿认领、限流清理不误伤长窗口、固定时段剪空要补、排除表一致、密钥不是默认值
    "test_hardening.py",
    # MySQL 数据库不允许 TEXT 类型字段设置默认值。空数据库检查不能基于方言提前终止。   # utf8mb4 / pool_recycle。不需要本机装 MySQL（纯函数 + 懒连接）。
    "test_db_dialect.py",
    # 并发注册 / 入参长度对齐列宽 / 对话快照字节上限
    "test_backend_race.py",
    # 注销清除的随机化测试：临时库 + 内存向量库，
    #   不碰真库、不联网，10 秒跑完 12 轮 191 条断言。它一直在项目里，
    #   但从没进过清单 —— 「不进清单的守卫等于没有守卫」这条同样适用。
    "test_account_purge_fuzz.py",
]

NODE_TESTS = [
    "test_api_base.mjs",
    "test_auth_token.mjs",
    "test_campus_graph.mjs",
    "test_campus_places.mjs",
    "test_canteen.mjs",
    # 「某天有哪些课」全站唯一口径（星期 + 周次，不许按具体日期比）——
    "test_course_on_date.mjs",
    # 删除范围（只删这一次 / 删全部周次）—— 需求
    "test_delete_scope.mjs",
    # 测评记录区（曲线 + 明细）从心情日历页搬到测评页 ——
    #   钉「搬到位」也钉「旧位置不许再长出来」
    "test_quiz_history.mjs",
    # 五个量表的题库：题数必须与页面声明的 count 一致、MBTI 每题两极不同、
    #   DISC 每组四维齐全、大五每维 6 正 6 反 ——
    "test_quiz_bank.mjs",
    # 首页 3 张功能卡 + 今日三面卡牌 / 情绪三页签 / 全站「返回主页」——
    #   这几样坏了页面照样能打开，只有人工看才能发现，所以用断言钉住
    "test_home_cards.mjs",
    # 心情日历：12 种心情、前后端 key 对齐、图片都在、月历错位/闰月、
    #   本地日期口径、未来不可选 ——
    "test_mood_calendar.mjs",
    # 实时行走导航（走过变灰 / 系统在路线第几米）：坐标自检两种情形
    #   沿线进度、灰蓝切分、单调化、精度门槛 —— 做成，10-21 恢复
    "test_walk_nav.mjs",
    "test_walk_filter.mjs",
    "test_offline_queue.mjs",
    # 两段式流式：空档骨架先到、不计入首字、前端认得 skeleton 事件
    "test_stream_skeleton.mjs",
    "test_plan_chat.mjs",
    "test_term_timetable.mjs",
    "test_theme_guide.mjs",
    "test_today_card.mjs",
    # 控件对齐/等高：按钮变体、待办表单、胶囊、今天卡三面、导航回落、心情日历 ——
    "test_ui_alignment.mjs",
    # 无障碍结构：一页一个 h1、skip link 真能聚焦、aria-current、表格 scope、
    # 播报通道、主题菜单与小Y的键盘语义 ——
    "test_a11y_keys.mjs",
    # 前端天气缓存：0℃ 不能当"没取到"、过期才重取、失败要清旧值 ——
    "test_weather_cache.mjs",
    "test_todo.mjs",
]

# --quick 只跑最快的几个（改动后想快速摸一遍时用）。
QUICK = {
    "test_campus_graph.mjs",
    "test_api_base.mjs",
    "test_auth_token.mjs",
    "test_campus_places.mjs",
    "test_home_cards.mjs",
    "test_mood_calendar.mjs",
    "test_quiz_bank.mjs",
}


def _verdict(out: str) -> tuple[str, str]:
    """从一条命令的输出里抠出结论。认几种常见格式，抠不到就报「无结论」。"""
    import re
    m = re.search(r"(\d+)\s*通过\s*/\s*(\d+)\s*失败", out)
    if m:
        # 斜杠后面那个数是**失败数**，为 0 才是绿。不看它、一律 PASS 时
        #   只靠调用处的退出码兜底 —— 脚本哪天忘了 sys.exit(1)，红的会被当绿的。
        return (("PASS" if m.group(2) == "0" else "FAIL"),
                f"{m.group(1)} 通过 / {m.group(2)} 失败")
    m = re.search(r"全部\s*(\d+)\s*项通过", out)
    if m:
        return "PASS", f"{m.group(0)}"
    if "全部通过" in out:
        return "PASS", "全部通过"
    # 测试结果输出格式为「结论：成功数，失败数」——test_admin_api.py 采用此格式。该输出格式必须位于「出现"失败"即标记为红色」规则之前，否则可能导致「0 失败」的误判。   #   里的"失败"两个字会被当成失败迹象，全绿的测试被误判成红。
    m = re.search(r"(\d+)\s*通过[，,]\s*(\d+)\s*失败", out)
    if m:
        if m.group(2) == "0":
            return "PASS", m.group(0)
        return "FAIL", m.group(0)
    # 失败迹象（退出码会在调用处看，这里再兜一道文字）
    for bad in ("失败", "FAIL", "AssertionError", "Traceback"):
        if bad in out:
            return "FAIL", "见输出"
    return "????", "无结论"


def run_one(cmd: list[str], cwd: Path) -> tuple[str, str, str]:
    """跑一条命令，返回 (结论, 摘要, 尾部输出)。"""
    try:
        r = subprocess.run(
            cmd, cwd=str(cwd), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=300,
        )
    except subprocess.TimeoutExpired:
        return "FAIL", "超时(300s)", ""
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    verdict, summary = _verdict(out)
    if r.returncode != 0 and verdict != "FAIL":
        verdict = "FAIL"
        summary = summary + f" (exit {r.returncode})"
    return verdict, summary, out.strip()


def main() -> int:
    quick = "--quick" in sys.argv
    py = PY_TESTS
    node = [t for t in NODE_TESTS if (not quick) or t in QUICK]

    rows: list[tuple[str, str, str, str]] = []
    for name in py:
        v, s, out = run_one([PY, str(HERE / name)], ROOT)
        rows.append((f"[py]  {name}", v, s, out))
    for name in node:
        v, s, out = run_one([NODE, str(HERE / name)], ROOT)
        rows.append((f"[js]  {name}", v, s, out))

    width = max(len(r[0]) for r in rows) + 2
    n_fail = sum(1 for r in rows if r[1] != "PASS")
    print()
    for name, v, s, _out in rows:
        tag = "✅" if v == "PASS" else ("❌" if v == "FAIL" else "⚠️")
        print(f"  {tag} {name.ljust(width)} {s}")
    # 失败的脚本要把**尾部输出**打出来：只写「见输出」时
    #   但全量跑完根本没有地方看那份输出 —— 得手工再跑一遍才能知道哪条红。
    #   只印最后 12 行：够看到断言与异常，又不至于把整份日志刷满屏幕。
    if n_fail:
        print("\n--- 失败详情 ---")
        for name, v, s, out in rows:
            if v == "PASS":
                continue
            tail = [ln for ln in out.splitlines() if ln.strip()][-12:]
            print(f"\n[{name}] {s}")
            for ln in tail:
                print("   " + ln)
    print()
    print(f"  合计 {len(rows)} 项：{len(rows) - n_fail} 通过 / {n_fail} 失败")
    if n_fail:
        print("\n  （需要服务的浏览器测试、e2e、mobile_login 不在此列，得单独跑。）")
        return 1
    print("  —— 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
