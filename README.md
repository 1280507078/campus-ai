# 校园 AI 助手（Campus AI Assistant）

> 面向在校大学生的校园智能助手：**学业规划 · 学校事务问答 · 情绪陪伴 · 天气地图导航 · 失物招领**，收敛到同一浏览器入口；另附一套面向学校管理员的数据看板与审核后台。

<p>
  <img alt="CI" src="https://github.com/1280507078/campus-ai/actions/workflows/ci.yml/badge.svg?branch=main">
  <img alt="tests" src="https://img.shields.io/badge/tests-75%20suites-2EA043">
  <img alt="license" src="https://img.shields.io/badge/license-All%20Rights%20Reserved-6E7781">
  <img alt="build" src="https://img.shields.io/badge/build-2026--12--18--b-2563EB">
  <img alt="python" src="https://img.shields.io/badge/python-3.10%2B-3776AB">
  <img alt="frontend" src="https://img.shields.io/badge/frontend-zero--build-0EA5A4">
</p>

| 项目 | 内容 |
|------|------|
| 在线演示 | https://campus-ai-assistant-61569.app.workbuddy.host/app/login.html?sharecode=QBTGQZYLQX |
| 演示账号（学生） | `demo` / `demo123456` |
| 管理员账号 | `admin` / `zrc666` |
| 构建号 | 见登录页页脚（唯一来源 `backend/build.txt`；`tools/bump_build.py` 一处输入，23 个页面的 `?v=` 与页脚同步） |
| 运行形态 | 单端口 Web 应用；Windows 双击即用，也可 Docker |

---

## 一、项目介绍

大学生日常处理的信息高度碎片化：课表在教务系统、办事流程散落于各部门官网附件、校园地图按机动车路网计算、情绪困扰缺少低门槛出口、失物信息散落在班级群。单项需求并不复杂，但分散在四到五个系统中，各自需要独立登录与独立入口。

本项目将这些入口收敛为一个：

- **学业规划**——按周次渲染的时间表（空表可一键放示例体验）、Excel / CSV 导入（含解析预览）、清空本周 / 全部并可撤回、可调用工具读取真实数据的 AI 排程、带类型标签与筛选的待办清单、计划与待办互转；
- **学校事务问答**——将学校各部门公开的 48 篇办事指南、校历与校园生活说明（教务处 22、图书馆 11、后勤与信息化 5、学生工作处 7、校历作息食堂 3）构建为可检索知识库，回答时**标注原文出处**，未收录则明确说明；
- **情绪陪伴**——心情日历、低门槛对话（流式回复、长期记忆、危机识别）、五种测评（两种筛查量表 + 三种趣味量表）；这一页只做陪伴，食堂 / 失物 / 课表 / 排计划这类事务问题固定转介到对应页面；
- **天气地图导航**——高德底图叠加**自建校园步道路网**，给出校内实际步行路线与里程，附当日天气与实时行走；
- **失物招领**——发布寻物 / 招领、管理员审核、认领申请单，双方联系方式在通过后才互相可见；不确定东西叫什么可以先拍张照，识别的同时列出公告板上已有的相似启事；发布者改自己的启事时，内容变了要重新审核；也可以在学业规划里直接问「有没有人捡到我的伞」，只查**还没解决**的招领启事；
- **管理端**——管理首页、数据看板（12 张指标卡 + 7 张图表）、反馈处理、失物审核。

**需求来源**：2026 年 10 月面向本校学生发放匿名问卷（不收集姓名与账号），回收有效样本 53 份——**94.3%** 出门前需确认上课时间与楼栋，**81.1%** 需估算通行时长，**71.7%** 需查看天气；**49.1%** 曾因换课时间估算错误而迟到或险些迟到。

> 设计约束：**需要精确计算的环节一律由代码完成**（周次、节次、里程、时长、分值），大模型仅负责理解意图与组织语言。

---

## 二、功能一览

| 模块 | 能力 | 页面 |
|------|------|------|
| 学业规划 | 学期课表（按周渲染、周次条 1–20 周）、新增课程与活动、Excel / CSV / JSON 导入（先预览确认再写入）、空表放示例、按周 / 全部清空并可撤回、按教学楼切换南北区作息、AI 生成计划（流式进度）、待办类型标签与筛选、计划与待办互转 | `planner.html` `plan.html` `reminder.html` `todo.html` |
| 学校事务问答 | 48 篇语料的双通道检索（向量 + BM25）、三道反幻觉闸、答案带原文出处 | `plan.html`（对话内） |
| 情绪陪伴 | 心情日历（12 种心情）、情绪对话（流式、长期记忆、危机识别与求助卡）、五种测评（精简 16 题 / 完整 SCL-90 90 题 / MBTI / DISC / 大五）、结果分级与建议、趋势曲线 | `emotion-chat.html` `emotion-quiz.html` `emotion-quiz-run.html` `emotion-result.html` `emotion-trend.html` |
| 地图导航 | 校园点位、起终点步行路线（自建路网）、文字指引、实时行走与偏航提示；天气卡给出实况、出行建议与三天预报，建议带温度与穿着提示 | `nav.html` |
| 食堂档口 | 5 个食堂 / 73 个档口，楼层与品类筛选；点击档口打开小窗，查看照片、品类与十二个特点标签，标签计数全校共享、一人一票可取消 | `canteen.html` |
| 失物招领 | 发布寻物 / 招领（地点自由填写、可传图、识图辅助填表）、拍照认物（顺带列出相似启事）、关键词搜索与命中高亮、类型与「全部 / 我发布的」来源筛选、分页、发布者自己改启事、管理员审核、认领申请单 | `lostfound.html` |
| 账号 | 注册 / 登录 / 扫码登录、找回密码、改昵称、改密码、注销（级联删数据 + 清向量记忆）；口令加盐哈希存储 | `login.html` `account.html` `forgot.html` `scan-confirm.html` |
| 首次引导 | 新用户登录后 4 步聚光灯导览：指向页面真实控件、首步给动作（先导入时间表）、可跳过、看过时间记在服务端；管理员使用管理端步骤 | 全局（`js/common.js`） |
| 反馈 | 学生提交反馈、查看历史与回复 | `feedback.html` |
| 页内助手（小Y） | 每页右下角（管理端除外）：打字或按住说话；问课表 / 待办 / 本页操作 / 手册原文 / 失物公告板，答不了给可点的出口；语音输入先擦口语（口气词、语气词、咋 / 啥、同音字），朗读走本地神经语音，音量与语速可调，答完可续听 | 全局（`js/y-chat.js`） |
| 管理端 | 管理首页（六项运行指标 + 三入口 + 近 24 小时走势）、数据看板、反馈处理、失物审核 | `admin-home.html` `admin-data.html` `admin-feedback.html` `admin-lostfound.html` |

> 管理端四页统一按 `admin-*` 命名。数据页为 `admin-data.html`；`admin.html` 保留为一个跳板页，既有链接（含 `?sharecode=…`）会自动转到新地址。

首页 `index.html` 为轮播、今日卡牌（今天 / 待办 / 一句）与三张功能卡。「怎么过」与「待办」超过 3 条时按同一高度收口（2 条完整 + 第 3 条露缝虚化），点「显示完整」展开、再点收起；两面截止线一致，切换页签不跳。

### 界面预览

下图为本地运行截图（浅色主题）：

**首页：功能卡与今日一览**

![](docs/img/shot-home.jpg)

**学业规划：先出调用记录，再给结论**

![](docs/img/shot-agent.jpg)

**地图导航：自建路网、全程里程、分段指引**

![](docs/img/shot-nav.jpg)

**管理端：数据看板与反馈处理**

![](docs/img/shot-admin.jpg)

**时间表：周次切换与按周渲染**

![](docs/img/shot-timetable.jpg)

**失物招领：公告板与认领申请**

![](docs/img/shot-lostfound.jpg)

**食堂档口：楼层与品类筛选，点开看标签计数**

![](docs/img/shot-canteen.jpg)

**首次引导：聚光灯指向真实入口**

![](docs/img/shot-guide.jpg)

> 学业规划截图中的「Agent 调用记录」来自真实工具返回：模型先读取时间表，再作答。「下周三下午有课吗」这类可直接计算的问题由本地规则处理，**不调用模型**。

---

## 三、技术架构

### 3.1 分层

| 层 | 组成 | 说明 |
|----|------|------|
| 表现层 | 23 个静态页面（原生 HTML / CSS / JS） | 零构建、零依赖；一套设计令牌支持浅色 / 黑夜 / 护眼三主题 |
| 接口层 | FastAPI 10 组业务路由：`auth` `planner` `todo` `emotion` `map_weather` `canteen` `feedback` `lostfound` `admin` `tts`，另有 `system` / `ping` 两个辅助接口 | Pydantic 校验、令牌鉴权、按用户限流 |
| 服务层 | `study_agent`（8 工具 + 六类路由）、`rag_docs` + `bm25_docs`、`docs_lexicon`、`plan_review`、`emotion_guard`、`vision`、`timetable_excel`、`glm`、`qdrant`、`amap`、`lostfound_vision`、`user_purge` 等 | 外部服务全部可缺，缺则降级 |
| 数据层 | SQLite（可切 MySQL）+ Qdrant（可选） | 17 张表；两个向量集合：`campus_docs` / `emotion_memory` |

### 3.2 技术栈与选型理由

| 选择 | 理由 |
|------|------|
| FastAPI | 模型调用为长 IO，需要原生 async；`uvicorn` 单命令启动 |
| SQLite | 零安装、单文件可迁移；保留 `DATABASE_URL` 切 MySQL 的能力，并在 MySQL 8.0 上验证过建表与业务链路 |
| 原生多页面 | 无需安装 Node.js 或执行 `npm install`；源码可直接阅读 |
| 智谱 GLM-4-flash | 官方承诺永久免费不限量（零成本复现）；OpenAI 兼容，换模型改一行 `.env` |
| 手写 RAG（不引框架） | 流程只有四步，但检索后需插入三道自定义反幻觉闸；`rag_docs.py` 每处判据均可单独说明 |
| 双通道检索 | 向量通道管语义，BM25 字面通道管专有名词与短查询；向量不可用时直接降级到字面通道 |
| Qdrant | 托管有免费额度、可本机 Docker；payload 过滤方便；缺失只降级两个功能 |
| 高德地图 | 校园矢量底图可截取（自建路网的几何来源）；步行规划可作对照基准 |

### 3.3 目录结构

```
.
├── backend/                  # FastAPI 后端
│   ├── main.py               # 入口：路由注册 + 静态托管 + 启动初始化
│   ├── config.py             # 全部配置（.env 优先）
│   ├── database.py           # 引擎 / 建表 / 老库补列 / 启动初始化
│   ├── seed.py               # 时间槽种子 + 管理员 + 演示账号
│   ├── models/               # orm.py（17 张表）+ schemas.py（请求/响应模型）
│   ├── routers/              # auth / planner / todo / emotion / map_weather /
│   │                         #   canteen / feedback / lostfound / admin
│   ├── services/             # study_agent / rag_docs / bm25_docs / docs_lexicon /
│   │                         #   plan_review / emotion_guard / vision / timetable_excel /
│   │                         #   glm / qdrant / amap / lostfound_vision / user_purge
│   └── data/campus_docs/     # 48 篇校内文档语料（每篇带原文链接与抓取日期）
├── frontend/                 # 纯静态前端（零构建）
│   ├── *.html                # 23 个页面
│   ├── css/style.css         # 设计系统（令牌 + 三主题 + 响应式）
│   ├── js/                   # 页面逻辑 + 公共模块
│   │                         #   campus-graph.js：校园步道路网 + Dijkstra
│   └── js/vendor/            # 本地第三方（ECharts），不依赖 CDN
├── tools/                    # 83 个 test_* 脚本（Python 52 / Node 31）+ 构建与路网工具
├── Dockerfile                # 非 root 运行 + HEALTHCHECK
├── start-windows.bat         # Windows 一键启动（装依赖 + 挑局域网 IP + 自测）
└── docs/                     # 技术文档（md / pdf）、启动说明与配图
```

### 3.4 五个关键设计

1. **能算的不调模型**——第几周、空档、里程、分值、楼栋数量均在本地计算，毫秒级返回，不受模型波动影响。
2. **工具边界清晰**——8 个 function calling 工具中 6 个只读，2 个面向待办（1 个写入、1 个查询）；排程不会污染真实课表。
3. **三道反幻觉闸**——手册问答在检索后插入确定性判据：分数不够不调模型、动作词缺失直接拦住、对象错配直接拦住。
4. **零 Key 可运行**——缺 GLM / Qdrant / 高德任一，只降级对应功能，页面不白屏。
5. **页内助手只读**——小Y 只发四条 GET（课表、待办、公告板、手册速查），不调模型、不写数据；课表与待办在本地算，只有手册事务才去检索，且片段要过分数与话题两道闸才念出来。

---

## 四、快速开始

### 方式一：Windows 一键

```text
解压 → 双击 start-windows.bat → 浏览器自动打开
```

脚本自动检测 Python、安装缺失依赖、选择可用局域网 IP，并执行一次自检。首次启动会建库、写时间槽、创建管理员与演示账号。

### 方式二：Docker

```bash
docker build -t campus-ai .
docker run --rm -p 3000:3000 --env-file backend/.env campus-ai
# 打开 http://127.0.0.1:3000/app/login.html
```

镜像基于 `python:3.13-slim`，以非 root 用户运行，自带 `HEALTHCHECK`（请求 `/api/ping`）。`.dockerignore` 已排除 `.env`、`campus_ai.db`、`data_export/`。

### 方式三：手动

```bash
python -m pip install -r backend/requirements.txt

# 后端（同时托管前端）
cd backend && PORT=3000 python main.py
# 打开 http://127.0.0.1:3000/app/

# 仅启动前端静态服务（需后端另起）
cd frontend && python serve_nocache.py 5500 --bind 0.0.0.0
```

### 首次启动做了什么

1. 建库（SQLite，`backend/campus_ai.db`）；
2. 写入 18 个时间槽（06:00–23:00，含南北区作息）；
3. 创建管理员 `admin` / `zrc666`（`is_admin=1`，登录后进入管理端）；
4. 创建演示账号 `demo` / `demo123456`；
5. 文档语料由启动自检自动入库：集合为空或语料指纹变化时，后台任务写入 48 篇语料，不阻塞启动与健康检查；未配置 Qdrant 时降级为「手册未收录」。

两个账号均为**幂等创建**：已存在则跳过，不重置密码，不覆盖已修改的课表。将 `ADMIN_USERNAME` 或 `DEMO_USERNAME` 置空即不创建对应账号。交付包默认不写入任何示例课程与示例启事（`SEED_DEMO_CONTENT=0`）。

---

## 五、环境配置

### 5.1 环境变量

完整模板见 `backend/.env.example`，复制为 `backend/.env` 后按需填写。**所有 Key 均可留空**，留空时对应功能自动降级为提示文案，项目仍可完整跑通。

```bash
copy backend\.env.example backend\.env      # Windows
cp backend/.env.example backend/.env        # Linux / macOS
```

| 变量 | 必填 | 作用 | 缺失时 |
|------|------|------|--------|
| `GLM_API_KEY` | 否 | 学业规划、情绪对话、文档问答 | 降级：本地规则计划 / 固定话术 |
| `GLM_MODEL` | 否 | 对话模型名，默认 `glm-4-flash` | — |
| `PLAN_MODEL` | 否 | 仅排学习计划使用的模型；留空跟随 `GLM_MODEL` | 与 `GLM_MODEL` 相同 |
| `GLM_BASE_URL` | 否 | 模型服务地址（OpenAI 兼容，换供应商只改这一行） | 使用内置默认值 |
| `GLM_VISION_MODEL` | 否 | 图片课表与失物识图的多模态模型，默认 `glm-4v-flash` | 使用默认值 |
| `EMBED_BASE_URL` / `EMBED_API_KEY` / `EMBED_MODEL` / `EMBED_DIM` | 否 | 向量化服务（可与对话不同厂商）。全留空 = 走智谱 `embedding-3`→`embedding-2` | 降级：检索转字面通道 |
| `QDRANT_URL` / `QDRANT_API_KEY` | 否 | 文档检索与情绪长期记忆 | 降级：无记忆；文档问答转字面通道 |
| `AMAP_WEB_KEY` | 否 | 后端天气与地理编码 | 降级：天气与地理编码不可用 |
| `DATABASE_URL` | 否 | 默认 SQLite；可填 MySQL | 使用 `backend/campus_ai.db` |
| `PORT` / `API_PORT` | 否 | 后端监听端口；查找顺序 `CAMPUS_API_PORT` → `PORT` → `API_PORT` → 8000 | 8000 |
| `WEB_PORT` | 否 | 仅「前端单独启动静态服务器」时使用 | 5500 |
| `SECRET_KEY` | 建议 | 登录令牌签名 | 使用内置默认值（仅演示用途可接受） |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | 否 | 管理员账号，默认 `admin` / `zrc666` | 置空 = 不创建 |
| `DEMO_USERNAME` / `DEMO_PASSWORD` | 否 | 演示账号，默认 `demo` / `demo123456` | 置空 = 不创建 |
| `SEED_DEMO_CONTENT` | 否 | 是否写入示例课程与示例启事，默认 `0` | 不写入 |

前端另有 `frontend/js/config.js`：`AMAP_JS_KEY`、`AMAP_SECURITY_CODE`、`CITY_ADCODE`。地图相关共三个 Key：后端 `AMAP_WEB_KEY` 一个，前端两个，两边分别填写。

### 5.2 依赖清单

`backend/requirements.txt`（完整注释见文件内）：

```
fastapi
uvicorn[standard]
sqlalchemy
PyJWT
python-multipart
pydantic-settings
httpx
xlrd
openpyxl
qdrant-client        # 可选，缺失只降级检索与记忆
piper-tts            # 可选，小Y 的本地神经语音（模型随包，缺失回落浏览器语音）
# pandas             # 可选，缺失时解析器走 xlrd/openpyxl 直读
```

前端零依赖：无 `package.json`、无构建步骤。

语音模型（`backend/tts_voice/`，63MB ONNX）随包分发，装了 `piper-tts` 就能用；换机器或误删后可用 `python tools/get_tts_model.py` 重新下载。

### 5.3 Key 申请入口

| 服务 | 地址 | 说明 |
|------|------|------|
| 智谱 GLM | https://open.bigmodel.cn | 实名后创建 API Key；`glm-4-flash` 免费 |
| 高德开放平台 | https://console.amap.com | 需要「Web 服务」Key（后端）与「JS API」Key（前端） |
| Qdrant | https://cloud.qdrant.io | 有免费额度；也可本机 `docker run -p 6333:6333 qdrant/qdrant` |

### 5.4 校园文档语料

语料位于 `backend/data/campus_docs/`（教务处 / 图书馆 / 后勤与信息化 / 学生工作处公开的办事指南、校历与生活说明，共 48 篇），每篇开头标注原文链接与抓取日期。

入库由启动自检完成：启动时检查集合是否为空、语料指纹是否变化，满足任一条件即后台写入 `campus_docs` 集合。该任务不阻塞启动，也不影响健康检查。未配置 Qdrant 时功能降级：检索转字面通道，仍带出处；没有可用命中时回答「手册未收录」。

需要强制重建（例如更换 embedding 模型后维度变化）时：

```bash
cd backend
python -m services.rag_docs --dry-run   # 先看切块数量，不写库
python -m services.rag_docs             # 重建 Qdrant 的 campus_docs 集合
```

### 5.5 安全说明

- `.env` 被 `.gitignore` 排除，仓库只提交 `.env.example`（各项留空）；
- 数据库 `campus_ai.db`、数据导出目录 `data_export/`、上传图片目录 `uploads/`、`__pycache__` 均不进仓库、不进镜像；
- 交付压缩包内的 `.env` 为演示配置，不对外转发；
- **口令不落明文**：注册即写入 PBKDF2-HMAC-SHA256（每人随机盐、12 万轮）。历史明文记录在本人下次登录成功时自动升级，不打断登录；
- **烧额度的接口有限流**：规划 20 次/分、识图 8 次/分、情绪对话 30 次/分、登录 10 次/分、失物发布 6 次/分、反馈 5 次/分（按用户或用户名计），超限返回 429；
- **入口数据先清洗**：课表保存在写库前统一日期格式、截断超长字段、丢弃非法日期与越界节次，并把丢弃原因回传页面；
- 响应头带 `X-Content-Type-Options: nosniff`、`X-Frame-Options: SAMEORIGIN`、`Referrer-Policy: no-referrer`；跨域不使用 Cookie，因此未开 `allow_credentials`；
- 注销走「清点（只留条数，不留正文）→ 删除全部向量并逐表复核 → 删记录 → 清本机缓存」；向量删除未确认时返回 503 并中止注销，本机的离线队列按账号隔离、注销时一并清除。

---

## 六、使用说明

### 学生端

| 目标 | 操作 |
|---------|--------|
| 查看本周时间表 | 顶栏「学业规划」→ 时间表视图，通过周次条切换周次 |
| 导入课表 | 时间表页「导入」→ 上传教务系统导出的 Excel（.xls / .xlsx）或 CSV，解析结果先在核对表里预览、确认后写入 |
| 询问「下周三下午有课吗」 | 顶栏「学业规划」→ 学业规划页直接提问；回答前展示工具轨迹 |
| 询问「休学需要准备哪些材料」 | 学业规划直接提问；答案含原文出处，未覆盖时明确说明「手册未收录」 |
| 生成复习计划 | 学业规划 → 说明目标与天数 → 计划按空档排布，避让上课时间 |
| 管理待办 | 学业规划顶部胶囊条进入「待办」，可按日查看、加说明、搜索、批量完成 / 删除（6 秒内可撤销），再「放进时间表」转为课程安排 |
| 查询路线 | 顶栏「地图导航」→ 起点留空则用当前位置；定位拿不到时给一个**显式**的「改用图书馆」入口，不会静默更换起点。也可以直接在地图上点一下某处，就以那儿为起点 |
| 记录心情 | 「情绪陪伴」→ 心情日历，每天选择一种心情并可写备注 |
| 情绪疏导 | 「情绪陪伴」→ AI 对话 或 情绪测评（五种量表） |
| 发布失物 | 「失物招领」→ 发布，上传图片可辅助填表，管理员审核后上公告板 |
| 提交反馈 | 首页或账号页进入「反馈」 |
| 用页内助手 | 每页右下角的悬浮球（管理端除外）：打字或点话筒说话，问课表、待办、本页操作、手册原文；答不了时给可点的下一步 |

### 管理端

使用 `admin` 登录后进入独立视角（顶栏只保留「数据 | 反馈」）：

- **管理首页**：近 1 小时请求、P95 响应、流式首字、模型降级、检索空结果、计划质检失败六项运行指标，附三个入口卡与近 24 小时三条迷你趋势；
- **数据看板**：12 张指标卡（注册用户、7 天活跃、有课表的人、学业规划对话、情绪测评、心情打卡、心情文字、情绪陪伴对话、待办、待回复反馈、失物招领、失物认领）+ 7 张图表（7 日走势、反馈类型、用户构成、待办完成率、失物招领状态、情绪状态、测评类型分布），每 10 秒轮询；
- **反馈**：按状态筛选、查看与处理；
- **失物审核**：通过、驳回、下架、删除；只审核，不代发。

---

## 七、测试与评测

| 目标 | 命令 | 说明 |
|------|------|------|
| 全量回归 | `python tools/run_all_tests.py` | 75 项，输出「N 通过 / M 失败」与退出码 |
| 后端契约 | `python tools/test_study_agent.py` 等 | 52 个 Python 脚本，覆盖 Agent、RAG、鉴权、限流、导入、看板口径 |
| 故障注入 | `python tools/test_hardening.py` | 本地假模型返回 429 / 500 / 坏 JSON / 空 choices，断言接口仍 200 且有降级文案 |
| 并发与入参 | `python tools/test_backend_race.py` / `test_db_dialect.py` | 同名并发注册、`max_length` 与列宽一致、MySQL 方言边界 |
| 前端纯逻辑 | `node tools/test_term_timetable.mjs` 等 | 31 个 Node 脚本，多数不起服务、不开浏览器 |
| 全站 e2e | `node tools/test_site_smoke.mjs` | 逐页打开，断言无控制台错误、无白屏 |
| 无障碍 | `node tools/audit_a11y.mjs` | axe-core 扫 WCAG 2.1 A/AA，浅色 / 护眼 / 黑夜三轮 |
| 路网质量 | `python tools/qa_campus_graph.py` | 将路线投到底图道路像素上量距离；需 `numpy scipy pillow` |
| Agent 路由评测 | `python tools/eval_agent.py` | 离线只跑路由函数；`--live` 走真实接口 |
| 检索泛化 | `python tools/eval_docs_holdout.py` | 30 条 held-out 负样本 + 41 条边界问法；报拒答率与误拒率 |
| 计划批量 | `python tools/eval_plan.py` | 5 套课表 × 30 组约束，核硬约束、天数、每日总量 |

共 83 个 `test_*` 脚本（Python 52、Node 31），其中 75 项进入全量清单。CI 配置在 `.github/workflows/ci.yml`：后端契约与覆盖率、前端静态守卫、e2e 与无障碍、镜像构建与冒烟。

---

## 八、工程规范

- **构建号唯一来源**：`backend/build.txt`，由 `tools/bump_build.py` 一处输入、全站同步（23 个页面的 `?v=` 与页脚），`--check` 校验一致性；同日多版按 `YYYY-MM-DD-x2` 续号；
- **提交粒度**：每次提交对应一个可运行的构建号，构建号与包内容一一对应；
- **CI**：任何推送均执行后端契约、前端守卫、端到端与无障碍；被新提交取消的轮次标记为 cancelled，不计为失败；
- **文档**：`docs/技术文档.pdf`（八章，含 AI 技术方案与创新点），源文件为同目录的 `技术文档.md`；启动与排查见本文「四、快速开始」与「五、环境配置」。

---

## 九、团队信息

<!-- TEAM:BEGIN 公开仓库不展示成员个人信息；发布时替换本段 -->
| 项 | 内容 |
|----|------|
| 学校 / 学院 | 阳光学院 |
| 团队名称 | 铁人队 |
| 项目负责人 | 见提交材料 |
| 成员 | 见提交材料 |
| 指导教师 | 见提交材料 |
| 联系方式 | 见提交材料 |
<!-- TEAM:END -->

---

## 十、说明

- 本项目为团队作品，**保留所有权利**：代码与文档的使用范围见 `LICENSE`；
- 校内点位坐标、路网几何来自公开地图数据的标定；文档语料来自学校各部门公开页面（每篇标注原文链接与抓取日期）；
- 情绪测评是筛查与自我了解工具，不构成医学诊断；趣味量表（MBTI / DISC / 大五）的题目按公开描述改编，非官方量表；
- 南北区作息时间以学校实际安排为准，示例值集中在 `backend/seed.py` 与 `frontend/js/campus.js`，可按学校作息替换。
