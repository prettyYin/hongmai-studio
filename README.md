# 红脉工坊 (HongMai Studio)

多平台短视频智能裂变剪辑工作台、快手磁力金牛素材包装与直播间监控一体化运营系统（仓库：`prettyYin/hongmai-studio`）。

![Python](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)
![TypeScript](https://img.shields.io/badge/TypeScript-5.7-3178C6?logo=typescript&logoColor=white)
![Database](https://img.shields.io/badge/DB-SQLite%20%7C%20MySQL%208.0%20%2F%208.4-4479A1)

## 功能概览

| 模块 | 说明 |
| --- | --- |
| 剪辑工作台（原片库 / 原料库 / 裂变成片） | 多模态视频拆解（`L3 框架` / `L2 镜头组` / `L1 物理镜头`）、三维标准替换指纹与 SPU 意图词典；洁净去字幕静音原料库（AI MediaKit）、重复度进度条调控与逐句改稿声线重配 |
| 人物花名册（人脸 + 声纹） | 手动维护合作明星 / 达人肖像与音频样本，本地 `ArcFace` 人脸 + `3D-Speaker ERes2NetV2` 声纹联合识别，辅助框架归类与去重 |
| 0-Token 视觉指纹防重 | 本地 OpenCV 中心区域 ZNCC 视觉指纹：单镜/镜头组 `±15%` 近时长归并；**框架仅折叠零改动纯拷贝**（有序镜头 `vg` 序列 100% 一致 + 时长差 `≤ ±5%` + 口播相似度 `≥ 95%`）；整段替换**不限候选总秒数**，但与整条原片累计视觉撞车 `≥ 50%` 硬拦截（`< 50%` 放行并如实计重、排在 `0%` 候选之后）；批量成片互异度下钻到物理镜头级 |
| 直播间监控 | 轮询快手直播间开/下播状态，支持防抖阈值、监控时段及多飞书通知组卡片推送 |
| 素材台账与包装 | 批量查短链入库、评论/点赞/收藏组合下单、落地进度轮询、投放指标快照与磁力金牛自动打标「已包装」 |
| 内容库与自动回评 | 按品牌与归属商品（SPU）管理文案分组（按创建人隔离），支持评论落地后自动回复 |
| 自动化规则 | 结合磁力金牛标准+全站推广投放指标（消耗、GMV、ROI、3s/5s/完播率等）筛选素材，支持归属商品回填、5~10s 串行防频下单队列与余额恢复自动续单 |
| 视频可见性管理 | 扫码或 Cookie 绑定快手创作者账号，支持同步主页后批量删除作品及操作留痕 |
| 多平台三层权限与凭据管理 | `((角色基线 ∩ 平台能力上限 ∩ 品牌能力上限) ∪ Allow) \ Deny` 三层权限模型（覆盖抖音、快手、小红书、视频号、天猫等平台及单用户覆盖）、Fernet 加密凭据池、登录态保活告警与全量审计 |

## 适配平台

- **剪辑工作台**：全平台通用（抖音、快手、小红书、视频号、天猫等运营团队按平台与品牌权限隔离使用）
- **素材包装与直播间监控**：快手磁力金牛（标准/全站推广）、快手主站与直播间
- **外部生态**：火山引擎方舟多模态大模型 & AI MediaKit、嗨创（Yunyeka）下单接口、飞书群机器人、SandBase（可选短链兜底）
- **运行环境**：Windows / Linux (Docker) / macOS；数据库支持 SQLite 与 MySQL 8.0 / 8.4；现代桌面浏览器访问

## 前置条件

以下两组依赖按实际启用模块分别配置，互不阻塞：

- **剪辑工作台依赖**：
  - 本地 `FFmpeg` / `ffprobe` 可执行文件（用于切镜、抽帧、音轨提取与成片合成）。
  - 火山引擎方舟多模态大模型 API Key 与接入点（`ark_api_key.txt`、`endpoint.txt`）及火山 AI MediaKit 凭据（`ai_mediakit.txt`，用于云端语音转字幕/去字幕清洁），也可在「系统与配置」中录入。
  - 本地模型权重目录（`CLIP_VOICE_MODELS`）：`ArcFace` (`w600k_r50.onnx`)、`3D-Speaker ERes2NetV2`（`sherpa_onnx`）及 `Silero VAD`。
- **快手包装 / 直播监控依赖**：
  - **磁力金牛开放平台资质**：完成企业开发者认证并创建应用（`AppID` / `Secret`），开通视频库、标准/全站报表、打标及评论查评/回复权限，并获得目标广告主 OAuth 授权。
  - **嗨创 API 凭据与 IP 白名单**：获取 `TokenID` / `TokenKey`，并将后端服务器固定公网 IP 加入白名单。
  - **可选配置**：飞书群机器人 Webhook（开播/余额/登录态告警）、快手创作者登录态（批量删作品）、SandBase API Key（短链兜底，代理见 [docs/sandbase-overseas-relay.md](docs/sandbase-overseas-relay.md)）。
- **基础环境**：本地需 Python 3.12+（[`uv`](https://docs.astral.sh/uv/)）与 Node.js 22+；生产推荐 Docker Compose 或固定公网 IP 服务器 + MySQL 8.0 / 8.4。

## 界面预览

> 以下截图为演示数据，仅供参考。

### 1. 数据总览看板

集中展示在播直播间、台账素材总数、进行中包装单、嗨创账户余额以及直播间实时状态与最近包装订单。

![数据总览看板](docs/images/01-dashboard.png)

### 2. 素材短链与包装台账

支持批量查短链入库、从磁力金牛视频库挑选导入、多维度筛选（品牌/商品/包装状态/金牛打标状态）及投放指标快照查看。

![素材短链与包装台账](docs/images/02-materials-ledger.png)

### 3. 包装与订单中心

按素材聚合展示包装订单，清晰呈现「自动化」来源标签与对应规则、评论/点赞落地进度、自动回评进度及评论快照，支持按「下单来源（自动化 / 手动）」等更多条件筛选。

![包装与订单中心](docs/images/03-order-center.png)

### 4. 自动化包装引擎与试运行预览

- **规则列表**：支持绑定归属商品与磁力金牛账户、配置关键词与投放指标条件（消耗、GMV、ROI、订单数、完播率等）、查看排队下单与「今日已下」统计，并内置「局部遮罩加载」「日志逐笔订单明细」与「余额不足暂停/恢复自动续单」。

![自动化包装规则](docs/images/04-automation-rules.png)

- **试运行预览**：真实执行前可零扣费试运行扫描，直观核对命中素材、预估费用、当前余额及标准推广 + 全站推广聚合指标（含 3s 完播率、5s 完播率、完播率）。

![自动化试运行预览](docs/images/05-automation-dryrun.png)

### 5. 直播间开播监控

实时监控多品牌达人直播间状态，支持公开探测/中转探测、防抖阈值控制、批量启停及飞书群通知推送。

![直播间开播监控](docs/images/06-live-monitor.png)

## 技术栈

| 层级 | 选型 |
| --- | --- |
| 后端 | Python 3.12 (`uv`) · FastAPI · SQLAlchemy 2.0 · Alembic · APScheduler · httpx · Playwright |
| 多模态与音视频 | 火山引擎方舟 / AI MediaKit · FFmpeg · OpenCV (`ArcFace` DNN 人脸 + ZNCC 视觉指纹) · Sherpa-ONNX (`3D-Speaker ERes2NetV2` 声纹) |
| 前端 | React 19 · TypeScript · Vite · Tailwind CSS v4 · React Router · Framer Motion |
| 数据库 | SQLite (WAL，本地开发) / MySQL 8.0 / 8.4 (生产环境，通过 `DATABASE_URL` 切换) |
| 部署 | Docker Compose (MySQL + Backend + `clip-worker` + Frontend) / Windows 计划任务脚本 |

## 目录结构

```text
hongmai-studio/
├── backend/              # FastAPI 应用、剪辑工作台引擎 (v1_engine)、clip_worker、Alembic 迁移与 pytest 测试
├── frontend/             # React + Vite 前端工程
├── deploy/               # Dockerfile、Nginx 配置及 Windows 部署脚本（含 start-clip-worker.ps1）
├── docs/                 # MySQL 迁移指南、网络中转配置等文档及系统界面截图 (docs/images/)
├── docker-compose.yml    # 生产编排 (MySQL + Backend + clip-worker + Frontend)
├── start_local.ps1       # Windows 本地一键启动脚本
└── .env.example          # 环境变量模板
```

## 快速开始

### 克隆仓库

```bash
git clone https://github.com/prettyYin/hongmai-studio.git
cd hongmai-studio
```

### 本地开发

前提：已安装 [`uv`](https://docs.astral.sh/uv/) 与 Node.js 22+。

**Windows 一键启动**（自动生成本地密钥、执行数据库迁移并拉起前后端）：

```powershell
.\start_local.ps1
```

**手动启动**：

```powershell
Copy-Item .env.example .env

# 后端
cd backend
uv sync --python 3.12
uv run --python 3.12 alembic upgrade head
uv run --python 3.12 uvicorn app.main:app --host 127.0.0.1 --port 8000

# 后台剪辑 Worker（新开终端，启用剪辑工作台时必需）
cd backend
uv run --python 3.12 python -u -m app.clip_worker

# 前端（新开终端）
cd ..\frontend
npm install
npm run dev -- --host 127.0.0.1 --port 5173
```

启动后访问 `http://127.0.0.1:5173`，接口文档位于 `http://127.0.0.1:8000/docs`。

### Docker Compose 部署

```bash
cp .env.example .env
# 编辑 .env，修改 FERNET_KEY、JWT_SECRET_KEY、INITIAL_ADMIN_PASSWORD 与数据库密码

docker compose up -d --build
```

编排包含 `mysql`、`backend`、`clip-worker`、`frontend` 四个服务。默认入口为 `http://<host>:${APP_PORT:-80}`，健康检查接口为 `/api/v1/health`。

### Windows 服务器计划任务

`deploy/windows/` 提供 `start-backend.ps1`、`start-frontend.ps1` 与 `start-clip-worker.ps1`（对应后台任务 `HongMaiStudio-Backend`、`HongMaiStudio-Frontend`、`HongMaiStudio-ClipWorker`），可使用 `install-tasks.ps1`、`restart-all.ps1`、`stop-all.ps1` 统一管理。

## 配置说明

- **核心密钥**：在 `.env` 配置 `FERNET_KEY`、`JWT_SECRET_KEY` 与 `INITIAL_ADMIN_PASSWORD`（默认示例：`Admin@123456`，生产环境请务必修改，`start_local.ps1` 自动生成密钥）；`FERNET_KEY` 用于加密库内所有 Token/Cookie/密钥，迁移环境时务必保持一致。
- **数据库切换与迁移**：本地默认 SQLite，生产改 `DATABASE_URL` 即可切换 MySQL 8.0 / 8.4；SQLite 无损迁移指南见 [docs/mysql-migration.md](docs/mysql-migration.md)。
- **剪辑工作台环境变量**：
  - `CLIP_MEDIA_ROOT`：原片、原料、代理预览及裂变成片媒体根目录（Docker 默认 `/app/clip-media`）。
  - `CLIP_VOICE_MODELS`：本地 `ArcFace` / `ERes2NetV2` / `Silero VAD` 模型权重目录。
  - `CLIP_FFMPEG`：可选指定 `ffmpeg` 可执行文件路径（默认读取系统 `PATH`）。
- **多环境调度隔离**：通过 `SCHEDULER_ENABLED` 控制定时任务开关，测试环境复用线上 Token 时建议设置 `SCHEDULER_DISABLED_JOBS=kuaishou_token_refresh_job,account_session_keepalive_job`，防止本地续期顶掉线上 Token。
- **外部凭据**：磁力金牛 OAuth、创作者账号、SandBase 与嗨创凭据均在「系统与配置」录入，后端 Fernet 加密存储。
- **网络代理**：SandBase 如需代理，可在系统内配置 HTTP/SOCKS5 或中转节点，详见 [docs/sandbase-overseas-relay.md](docs/sandbase-overseas-relay.md)。

## 测试与构建

自动化测试已对外部付费与写操作接口做 Mock，不会消耗真实余额：

```powershell
# 后端测试
cd backend
uv run --python 3.12 pytest -v

# 前端类型检查与构建
cd ..\frontend
npm run typecheck
npm run build
```

## 注意事项

- 严禁提交 `.env`、`*.db`、`ark_api_key.txt`、`ai_mediakit.txt`、`endpoint.txt` 及真实 Token/Cookie 到仓库。
- 自动化规则涉及真实扣费，启用前请先使用「试运行预览」核验并配置余额告警。
- 仅限在合法授权的投放账号与业务范围内使用，请遵守相关平台服务协议。
