"""全局配置：所有第三方 Key 先留空，部署前在 .env 或环境变量中填入。"""
from pathlib import Path

from pydantic_settings import BaseSettings

# 项目 backend 目录的绝对路径。用它来定位 SQLite 文件与 .env，
# 这样无论从哪个工作目录启动（双击 bat / 别处 cmd / IDE），数据库
# 都落在同一个地方，不会出现「换个目录就找不到老数据」的问题。
BASE_DIR = Path(__file__).resolve().parent


class Settings(BaseSettings):
    # ===== 智谱 GLM（学业计划 / 情绪陪伴对话）=====
    GLM_API_KEY: str = ""                       # 必填：智谱 API Key
    GLM_MODEL: str = "glm-4-flash"
    GLM_BASE_URL: str = "https://open.bigmodel.cn/api/paas/v4/"
    # 排学习计划单独使用的模型。**留空表示与 GLM_MODEL 一致（免费档）**。
    #
    # ★ 保留该开关的原因：模型档位对计划的可用性影响明显。
    #   同一句「期末计算机网络和操作系统都要冲 85 分，排这周」，
    #   flash 生成的十余条多为「复习 X（完成本章习题）」；
    #   plus 可细化到「第三章 · 习题 1-10 题」「模拟卷限时 90 分钟」，速度也更快。
    #   但 plus 按量计费（单次约 0.34 元），因此**默认不开启**：
    #   需要提升计划质量时，仅在 `.env` 中填写该项，无需修改代码。
    PLAN_MODEL: str = ""
    # 多模态模型名（图片理解）。glm-4v-flash 免费；
    # 想要更强的识图能力可在 .env 覆盖成 glm-4v / glm-4v-plus（按量计费）。
    GLM_VISION_MODEL: str = "glm-4v-flash"

    # ===== Qdrant Cloud（情绪陪伴长期记忆检索）=====
    QDRANT_URL: str = ""                        # 选填：Qdrant Cloud 地址（缺省时记忆功能降级）
    QDRANT_API_KEY: str = ""                    # 选填：Qdrant Cloud Key

    # ===== 高德（天气用 Web 服务 Key，地图用 JS API Key）=====
    AMAP_WEB_KEY: str = ""                      # 天气/地理编码：高德 Web 服务 Key
    AMAP_JS_KEY: str = ""                       # 前端地图：高德 JS API Key（写在 frontend/js/config.js）
    AMAP_SECURITY_CODE: str = ""                # 前端地图：高德 JS API 安全密钥

    # ===== 数据库 =====
    # 默认 SQLite：零配置，解压即可运行。数据库文件固定放在 backend/ 目录下
    # （绝对路径），不随启动时的工作目录变化。
    # 想改用 MySQL（Navicat 管理）时，在 backend/.env 里覆盖成下面这行即可：
    #   DATABASE_URL=mysql+pymysql://root:<password>@127.0.0.1:3306/campus_ai?charset=utf8mb4
    DATABASE_URL: str = ""

    # ===== 服务端口（供启动脚本读取，改端口时两边保持一致）=====
    API_PORT: int = 8000
    WEB_PORT: int = 5500

    # ===== 鉴权 =====
    # 注意：密钥长度建议 >= 32 字节，否则 PyJWT 会给出 InsecureKeyLengthWarning。
    # 部署前须在 .env 中替换为随机串，生成方式：
    #   python -c "import secrets; print(secrets.token_urlsafe(48))"
    SECRET_KEY: str = "campus-ai-assistant-dev-secret-key-change-me-in-production-2026"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 1 天

    # ---- 管理员账号（seed.py 的 seed_admin 在启动时按这两个值建号）----
    # 写入配置而非硬编码在 seed.py：修改口令只需改配置，无需改代码；
    # 不同部署环境可使用各自的口令。
    # 配空任意一个 = **不建管理员**（后台入口自动关掉），不会留下空口令账号。
    # 在 .env 里写：
    #       ADMIN_USERNAME=admin
    #       ADMIN_PASSWORD=<自定义口令>
    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str = "zrc666"

    # ---- 演示账号（seed.py 的 seed_demo 在启动时建号 + 写一份示例课表）----
    # 为什么单独建一个学生账号：新注册账号的课表是空的，
    # 「今天有课吗」「排一份复习计划」「导航去教学楼」都无从答起。
    # 配空任意一个 = 不建演示账号（不留空口令账号）。
    # 可在 .env 中覆盖为自定义值：
    #       DEMO_USERNAME=demo
    #       DEMO_PASSWORD=<自定义口令>
    DEMO_USERNAME: str = "demo"
    DEMO_PASSWORD: str = "demo123456"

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
