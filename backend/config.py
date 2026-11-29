"""全局配置：所有第三方 Key 先留空，部署前在 .env 或环境变量中填入。"""
from pathlib import Path

from pydantic_settings import BaseSettings

# 项目 backend 目录的绝对路径。用它来定位 SQLite 文件与 .env，
# 这样无论从哪个工作目录启动（双击 bat / 别处 cmd / IDE），数据库
# 都落在同一个地方，不会出现「换个目录就找不到老数据」的问题。
BASE_DIR = Path(__file__).resolve().parent


class Settings(BaseSettings):
    # ===== 智谱 GLM（学业计划 / 情绪陪伴对话）=====
    GLM_API_KEY: str = ""                       # TODO: 填入智谱 API Key
    GLM_MODEL: str = "glm-4-flash"
    GLM_BASE_URL: str = "https://open.bigmodel.cn/api/paas/v4/"
    # 排学习计划单独使用的模型。**留空表示与 GLM_MODEL 一致（免费档）**。
    #
    # 保留该开关的原因：模型档位对计划的可用性影响明显。
    #   同一句「期末计算机网络和操作系统都要冲 85 分，排这周」，
    #   flash 生成的十余条多为「复习 X（完成本章习题）」；
    #   plus 可细化到「第三章 · 习题 1-10 题」「模拟卷限时 90 分钟」，速度也更快。
    #   但 plus 按量计费（单次约 0.34 元），因此**默认不开启**：
    #   需要提升计划质量时，仅在 `.env` 中填写该项，无需修改代码。
    PLAN_MODEL: str = ""
    # 课表截图识不要用的视觉模型。glm-4v-flash 免费，识别课表足够用；
    # 想要更准可在 .env 覆盖成 glm-4v / glm-4v-plus（按量计费）。
    GLM_VISION_MODEL: str = "glm-4v-flash"

    # ===== Embedding（向量化：文档检索 + 情绪长期记忆）=====
    # 为什么单独拎出来：对话可以一直用免费档（glm-4-flash），但**向量化没有免费档**，
    #   智谱的 embedding-2/3 按 token 计费，余额一归零，整条检索链路就哑了
    #   （日志刷 429 / 1113「余额不足或无可用资源包」），而对话完全正常，
    #   很容易被误判成"代码坏了"。所以这里允许整体换一家。
    #
    # 换服务商必须同时改 EMBED_DIM，并**重建 Qdrant 的两个集合**：
    #   集合的维度是建的时候定死的，旧集合与新模型对不上，写入会整批跳过
    #   （日志：文档块向量维度不符）。当前线上用的就是硅基流动 bge-m3（1024 维）。
    #
    # 三个都留空 = 保持老行为：走智谱，embedding-3（2048）失败再退 embedding-2（1024）。
    EMBED_BASE_URL: str = ""                    # 例：https://api.siliconflow.cn/v1/
    EMBED_API_KEY: str = ""                     # 留空 = 复用 GLM_API_KEY
    EMBED_MODEL: str = ""                       # 例：BAAI/bge-m3
    EMBED_DIM: int = 2048                       # 必须等于 EMBED_MODEL 的输出维度

    # ===== Qdrant Cloud（情绪陪伴长期记忆检索）=====
    QDRANT_URL: str = ""                        # TODO: 填入 Qdrant Cloud 地址
    QDRANT_API_KEY: str = ""                    # TODO: 填入 Qdrant Cloud Key

    # ===== 高德（天气用 Web 服务 Key，地图用 JS API Key）=====
    AMAP_WEB_KEY: str = ""                      # TODO: 高德 Web 服务 Key（后端天气/地理编码）
    AMAP_JS_KEY: str = ""                       # TODO: 高德 JS API Key（前端地图，写在前端 config.js）
    AMAP_SECURITY_CODE: str = ""                # TODO: 高德 JS API 安全密钥（前端用）

    # ===== 数据库 =====
    # 默认 SQLite：零配置，解压即可运行。数据库文件固定放在 backend/ 目录下
    # （绝对路径），不随启动时的工作目录变化。
    # 想改用 MySQL（Navicat 管理）时，在 backend/.env 里覆盖成下面这行即可：
    #   DATABASE_URL=mysql+pymysql://root:用户的密码@127.0.0.1:3306/campus_ai?charset=utf8mb4
    DATABASE_URL: str = ""

    # ===== 服务端口（供启动脚本读取，改端口时两边保持一致）=====
    API_PORT: int = 8000
    WEB_PORT: int = 5500

    # ===== 鉴权 =====
    # 注意：密钥长度建议 >= 32 字节，否则 PyJWT 会给出 InsecureKeyLengthWarning。
    # 部署前请在 .env 里改成自己的随机串，例如：
    #   python -c "import secrets; print(secrets.token_urlsafe(48))"
    SECRET_KEY: str = "campus-ai-assistant-dev-secret-key-change-me-in-production-2026"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 1 天

    # ===== 管理员账号（首次启动自动创建）=====
    # 只用来进 admin-data.html / /api/admin/*：看全站统计、看用户反馈。
    # 这是**默认值**，正式对外时请改 .env：
    #       ADMIN_USERNAME=...
    #       ADMIN_PASSWORD=...
    #   为什么不在页面上提供「注册成管理员」：那样任何人都能提权，
    #   统计页里的用户数据虽然不含隐私正文，但也不该对外开放。
    #   改 .env 里的密码**不会**覆盖已存在的管理员（见 seed.seed_admin），
    #   要换密码请走「我的 → 修改密码」。
    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str = "zrc666"

    # ===== 演示账号（seed.py 的 seed_demo 在启动时建号 + 写一份示例课表）=====
    # 与管理员同一套规则：只在**账号不存在**时创建，已存在就不动密码与课表。
    # 配空任意一个 = 不建演示账号（不留空口令账号）。
    # 想换口令就在 .env 里覆盖；要重建请先删掉该账号再重启。
    DEMO_USERNAME: str = "demo"
    DEMO_PASSWORD: str = "demo123456"

    # ===== 发信：找回密码的验证码 =====
    # 只有一条路：填了这四项就真发，没填就 503 明说没配。
    #   不提供「开发模式」（把验证码直接回给页面）：那种开关一旦在部署时忘了关，
    #   等于把任意账号的验证码公开发给任何能访问页面的人 —— 这个风险不该靠
    #   "记得关开关"来防。
    # QQ 邮箱举例（设置 → 账户 → 开启 SMTP → 生成授权码，不是登录密码）：
    #   SMTP_HOST=smtp.qq.com SMTP_PORT=465 SMTP_USER=you@qq.com SMTP_PASS=授权码
    # 163 邮箱：smtp.163.com，同样要授权码（不是网页登录密码）。
    SMTP_HOST: str = ""
    SMTP_PORT: int = 465
    SMTP_USER: str = ""
    SMTP_PASS: str = ""
    SMTP_FROM: str = "" # 留空 = 用 SMTP_USER
    SMTP_FROM_NAME: str = "小Y同学"
    EMAIL_CODE_TTL_MIN: int = 10 # 验证码有效期（分钟）

    # ===== 演示内容 =====
    # 全新库（第一次启动）要不要自动写一份示例数据：待办 / 心情 / 失物招领 /
    # 反馈 / 对话快照（见 seed.seed_demo_content）。课表不受这个开关影响 ——
    # demo 账号的 7 门课是 seed_demo 写的，一直都在。
    #
    # 为什么做成开关：交付包里设成 1 —— 解压启动就有东西可看（待办、心情、
    #   失物招领、反馈、对话），不用先自己造数据；开发机留 0，免得改界面时
    #   分不清是自己写的数据还是程序填的。
    # 为什么默认**关**：所有测试都用临时库，默认开会给每个测试库塞 6 条待办、
    #   5 条失物招领，于是「空列表」这类断言全红。要数据的交付包在 .env 里显式设 1。
    # 只在**全新库**上生效：已有数据之后再改成 1 也不会补写（否则用户删了
    #   自己的待办，重启又被塞回来）。
    SEED_DEMO_CONTENT: bool = False

    # 注销/换包前导出的审计文件保留天数（0 = 永不清理）。
    # 导出 JSON 里含完整对话原文，属于短期审计材料，不宜无限期留存在服务器上。
    EXPORT_RETENTION_DAYS: int = 30

    class Config:
        env_file = str(BASE_DIR / ".env")
        extra = "ignore"

    def resolved_database_url(self) -> str:
        """把空的 / 相对的 DATABASE_URL 解析成绝对路径的 SQLite 地址。"""
        url = (self.DATABASE_URL or "").strip()
        if not url:
            return "sqlite:///" + (BASE_DIR / "campus_ai.db").as_posix()
        # 相对 sqlite 路径 -> 基于 backend 目录展开，避免受工作目录影响
        prefix = "sqlite:///"
        if url.startswith(prefix):
            raw = url[len(prefix):]
            if raw and not raw.startswith("/") and ":" not in raw[:3]:
                return prefix + (BASE_DIR / raw).as_posix()
        return url


settings = Settings()


# =====================================================================
# 密钥：默认值必须当场换掉
# ---------------------------------------------------------------------
# 审计发现的**账号接管级**问题：`SECRET_KEY` 的默认值是写在
# 代码里的常量，而 `.env` 里那一行是注释掉的 —— 于是每个解压包用的都是
# 同一把钥匙。任何拿到这份代码的人都能本地签一个 `sub=1`（种子管理员）
# 的 token，直接进 /api/admin/*，或者冒充任意用户读情绪记录与联系方式。
#
# 处理方式：导入时（早于任何签发/校验）检查一次，还是默认值就换成随机串
# **写回 .env**。只写一次，之后重启读到的都是它。
#
# 写不进去（只读盘 / 没有 .env）时退回**进程内随机**：本次运行照常，
#    重启后旧 token 全失效 —— 比继续用那把公开的钥匙安全得多。
_SECRET_DEFAULT = "campus-ai-assistant-dev-secret-key-change-me-in-production-2026"


def _ensure_secret_key() -> None:
    """默认/空密钥换成随机串；只改 .env 里 SECRET_KEY 这一行。"""
    cur = (settings.SECRET_KEY or "").strip()
    # 空串也要换：`SECRET_KEY=` 这种写法等于用空密钥签名，比默认值更糟。
    if cur and cur != _SECRET_DEFAULT:
        return

    import logging
    import re
    import secrets

    log = logging.getLogger(__name__)
    new_key = secrets.token_urlsafe(48)

    # 部署环境用 env 注入 SECRET_KEY（Docker / 云托管）时**不要写 .env**：
    #   环境变量优先级更高，写进去下次也读不到，于是每次启动都换一把钥匙 ——
    #   全员登录态一起失效，用户看到「登录状态已过期」反复重登。
    #   这种情况只能在进程内换钥匙，并明确告诉运维去设一个固定的值。
    import os
    if os.environ.get("SECRET_KEY") is not None:
        settings.SECRET_KEY = new_key
        log.warning(
            "SECRET_KEY 由环境变量提供但为空/是默认值：本次运行改用临时密钥，"
            "重启后旧登录会全部失效。请在部署环境显式设置一个固定的 SECRET_KEY。"
        )
        return

    env_path = BASE_DIR / ".env"
    try:
        text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
        if re.search(r"^#?\s*SECRET_KEY\s*=", text, flags=re.M):
            text = re.sub(r"^#?\s*SECRET_KEY\s*=.*$",
                          f"SECRET_KEY={new_key}", text, count=1, flags=re.M)
        else:
            tail = "" if text.endswith("\n") or not text else "\n"
            text = text + tail + "\n# 自动生成（2026-11-20）：默认值等于公开密钥，必须换掉\n" \
                                f"SECRET_KEY={new_key}\n"
        env_path.write_text(text, encoding="utf-8")
        # 多进程同时首启时，后写的那把才是文件里的最终值 —— 读回来用它，
        # 能避免「两个 worker 各认一把钥匙、互相不认对方的 token」。
        try:
            _fresh = env_path.read_text(encoding="utf-8")
            _m = re.search(r"^SECRET_KEY\s*=\s*(\S+)\s*$", _fresh, flags=re.M)
            if _m and _m.group(1):
                new_key = _m.group(1)
        except OSError:
            pass
        log.warning("SECRET_KEY 还是默认值，已生成随机密钥并写回 .env")
    except OSError as e: # 只读盘 / 权限不足
        log.warning("SECRET_KEY 是默认值且写不进 .env（%s），本次运行改用随机密钥；"
                    "重启后旧登录会失效", e)
    # 无论有没有写成功，本次进程都用这个值
    settings.SECRET_KEY = new_key


_ensure_secret_key()
