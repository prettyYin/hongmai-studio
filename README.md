<div align="center">

<img src="docs/images/logo.svg" width="84" height="84" alt="HongMai Studio" />

# 红脉工坊 · HongMai Studio

**多平台短视频智能裂变剪辑工作台 & 信息流投放自动化运营平台**

*AI-Powered Multi-Platform Short-Video Remix Studio & Performance Ads Operations Platform*

<p>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-ff3b6b?style=flat-square" alt="License: MIT" /></a>
  <img src="https://img.shields.io/badge/Python-3.12+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/FastAPI-0.115+-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/React-19-61DAFB?style=flat-square&logo=react&logoColor=black" alt="React 19" />
  <img src="https://img.shields.io/badge/TypeScript-5.7-3178C6?style=flat-square&logo=typescript&logoColor=white" alt="TypeScript 5.7" />
  <img src="https://img.shields.io/badge/DB-MySQL%208.0%2F8.4-4479A1?style=flat-square&logo=mysql&logoColor=white" alt="MySQL 8.0 / 8.4" />
  <img src="https://img.shields.io/badge/Deploy-Docker%20Compose-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Docker Compose" />
</p>

<p>
  <a href="#-核心特性">核心特性</a> ·
  <a href="#-系统架构">系统架构</a> ·
  <a href="#-界面预览">界面预览</a> ·
  <a href="#-快速开始">快速开始</a> ·
  <a href="#-环境配置">环境配置</a> ·
  <a href="#-测试与构建">测试验证</a> ·
  <a href="#-开源协议">开源协议</a>
</p>

<br />

<img src="docs/images/08-clip-remix.png" alt="红脉工坊智能裂变工作台" width="100%" />

</div>

---

## ✨ 核心特性

### 🎬 智能拆片与结构化裂变（Clip Lab）
- **三层视频结构拆解**：自动将原片与原料拆分为 **`L3 运营框架` / `L2 镜头组` / `L1 物理镜头`**（`N段式口播`、`KOL/KOC推荐`、`一镜到底`、`街头采访`、`福利促销`、`微剧情`），统一原片库与原料库命名规范。
- **三维标准替换指纹 & SPU 意图词典**：按 `(功能 × 部位 × 标准意图)` 匹配跨成片语义一致的画面，支持通用口播自动放宽部位映射。
- **洁净去字幕静音原料库**：接入火山 **AI MediaKit** 自动擦除字幕并分离静音，形成可复用的洁净空镜资产；保留含原声整段框架用于结构互换。
- **重复度进度条与逐句改稿**：支持按目标重复度一键批量裂变，并可在编辑台逐句调整字幕并触发声线重配。
- **自定义预处理素材替换**：裂变工作台支持通过统一 `✎` 编辑弹窗为框架/镜头组/单镜上传本地替换素材，提供「原片声（0.8~1.2× 时长/裁剪适配）」与「素材原声」双模式、查重豁免及级联物理清理。
- **画面卫生与高精度音画对齐（v4）**：自动剔除原料库开头封面闪帧与两库切点黑帧（声画分治）；ASR 口播支持本机 `300Hz–3400Hz` 人声带通端点收缩（尾音滞后 `≤ 0.10s`）、说话人一致性锚定、跨切点粘连句声学谷值拆句、纯 BGM/孤立唱词过滤及视觉硬字幕漏句补全。

### 🛡️ 0-Token 视觉防重 & 双模态人物花名册
- **抗干扰视觉指纹（OpenCV ZNCC）**：提取镜头中心 ROI（自动避开顶部角标与底部烧录字幕）特征，兼容亮度/色偏调整、水平镜像与局部截取时间轴对齐。
- **分层去重策略**：
  - **单镜 / 镜头组**：同画面 `±15%` 近时长归并留最优 1 条，跨时长多版本保留，裂变时按血缘号（`vg_xxxx`）严防同源撞车。
  - **整段框架**：仅折叠 **零改动纯拷贝**（有序镜头 `vg` 序列 **100% 一致** + 时长差 **`≤ ±5%`** + 口播相似度 **`≥ 95%`**），换 1 个钩子镜或改 1~2 句口播一律保留。
  - **50% 视觉撞车硬拦截**：整段替换**不限制候选框架总秒数**，下钻到每个物理镜头与**整条原片**累计比对——撞车 **`≥ 50%`** 直接拦截；**`< 50%`** 放行并如实计入总重复度、排序靠后于 `0%` 候选。
  - **批量成片互异度下钻**：同一批次生成多条成片时，展开框架内每个物理镜头时长计算重叠率，避免挑中两个高度雷同的变体框架。
- **人脸 + 声纹双模态花名册与唇动门禁**：支持手动维护合作明星/达人肖像与音频样本，采用 **`ArcFace` (`w600k_r50.onnx`) 人脸** + **`3D-Speaker ERes2NetV2` (`sherpa_onnx`) 声纹**联合识别并执行**花名册双向证伪**（废除口播提人名伪命中，未命中且低分时否决 VLM 猜名）；同时基于 YuNet + ArcFace `112×112` 对齐执行**本地多帧唇动检测**（`mar_std`/`lip_diff` 区分真实说话与静默露脸），接入 L1/L3 门禁防止静图脑补对口型。

### 🔐 多平台三层权限模型（Multi-Platform 3-Layer RBAC）
- 权限计算公式：`((角色基线 ∩ 平台能力上限 ∩ 品牌能力上限) ∪ 单用户 Allow) \ 单用户 Deny`（`super_admin` 跳过上限约束）。
- 内置 **快手、抖音、小红书、视频号、天猫** 5 大平台，支持同维度取并集、跨维度取交集与用户级细粒度 Allow/Deny 覆盖，方便剪辑工作台向多平台运营团队安全开放。

### 📦 投放素材包装与直播间监控闭环
- **磁力金牛台账与自动包装**：批量查短链入库、评论/点赞/收藏组合下单、标准 + 全站推广指标筛选、5~10s 防频串行队列、余额不足自动暂停及充值恢复续单、自动打标「已包装」与评论落地自动回评。
- **直播间开播监控**：公开/中转双模式轮询、防抖阈值控制、多飞书通知组统一卡片推送、账号登录态保活告警与全量审计日志。

---

## 🏗️ 系统架构

```mermaid
flowchart LR
  Web["React 19 + Vite SPA<br/>(红脉工坊工作台)"] --> API["FastAPI API Gateway<br/>(JWT · 3-Layer RBAC)"]

  API --> DB[("MySQL 8.0 / 8.4<br/>(SQLAlchemy 2 · Alembic)")]
  API --> Media[("Media Storage<br/>(CLIP_MEDIA_ROOT)")]

  API -.->|"任务队列"| Worker["Clip Worker<br/>(app.clip_worker)"]
  Worker --> CV["0-Token Local Vision & Audio<br/>FFmpeg · OpenCV ZNCC/ArcFace<br/>Sherpa-ONNX ERes2NetV2"]
  Worker --> Cloud["Multimodal Cloud AI<br/>火山方舟大模型 · AI MediaKit"]
  Worker --> DB
  Worker --> Media

  API --> Sched["APScheduler<br/>(直播监控 · 自动包装 · 保活)"]
  Sched --> Ext["外部生态<br/>磁力金牛 · 嗨创 · 飞书机器人"]
```

---

## 📸 界面预览

> 所有截图均为全脱敏合成演示数据，不包含真实公司、品牌、人员或视频素材。

| 原片库（方案 A 简洁卡片 · 多维度筛选） | 原料库（L3 整段框架 / L1 洁净单镜 · 人物花名册） |
| :---: | :---: |
| ![原片库](docs/images/07-clip-sources.png) | ![原料库](docs/images/09-clip-library.png) |

| 智能裂变工作台（重复度进度条 · L3/L2/L1 联动 · 逐句字幕） | 多平台三层权限策略（5 大内置平台 · 品牌上限） |
| :---: | :---: |
| ![智能裂变工作台](docs/images/08-clip-remix.png) | ![多平台权限策略](docs/images/10-multi-platform-rbac.png) |

<details>
<summary><b>展开查看：数据总览、投放台账、自动化包装与直播监控界面（6 张）</b></summary>

<br />

| 数据总览看板 | 素材短链与包装台账 |
| :---: | :---: |
| ![数据总览看板](docs/images/01-dashboard.png) | ![素材短链与包装台账](docs/images/02-materials-ledger.png) |

| 包装与订单中心 | 自动化包装规则 |
| :---: | :---: |
| ![包装与订单中心](docs/images/03-order-center.png) | ![自动化包装规则](docs/images/04-automation-rules.png) |

| 自动化试运行预览 | 直播间开播监控 |
| :---: | :---: |
| ![自动化试运行预览](docs/images/05-automation-dryrun.png) | ![直播间开播监控](docs/images/06-live-monitor.png) |

</details>

---

## 🧰 技术栈

| 层级 | 技术选型 |
| --- | --- |
| **后端服务** | Python 3.12 (`uv`) · FastAPI · SQLAlchemy 2.0 · Alembic · APScheduler · httpx · Playwright |
| **音视频与 AI** | FFmpeg · OpenCV (`ArcFace` DNN 人脸 + ZNCC 视觉指纹) · Sherpa-ONNX (`3D-Speaker ERes2NetV2` 声纹) · 火山引擎方舟大模型 / AI MediaKit |
| **前端界面** | React 19 · TypeScript 5.7 · Vite 6 · Tailwind CSS v4 · React Router · Framer Motion |
| **数据存储** | MySQL 8.0 / 8.4 (`utf8mb4`，SQLAlchemy 2 · Alembic；仅 `pytest` 离线单测使用临时 SQLite) |
| **部署编排** | Docker Compose (`mysql` + `backend` + `clip-worker` + `frontend`) / Windows 计划任务脚本 |

---

## 🚀 快速开始

### 1. 克隆仓库

```bash
git clone https://github.com/prettyYin/hongmai-studio.git
cd hongmai-studio
```

### 2. Docker Compose 一键部署（生产推荐）

```bash
cp .env.example .env
# 编辑 .env，务必修改 FERNET_KEY、JWT_SECRET_KEY、INITIAL_ADMIN_PASSWORD 与数据库密码

docker compose up -d --build
```

默认编排包含 `mysql`、`backend`、`clip-worker`、`frontend` 四个服务。访问入口为 `http://<host>:${APP_PORT:-80}`，健康检查端点为 `/api/v1/health`。

### 3. 一键初始化依赖与本地模型（推荐）

仓库内已维护模型清单 `backend/models.manifest.json`（含官方源、国内镜像与 SHA-256 校验）及下载脚本 `backend/scripts/setup_models.py`。

- **`core` 组（约 280 MB）**：人脸检测/识别（YuNet + InsightFace `w600k_r50`）、双声纹模型（3D-Speaker）、Silero VAD、YAMNet
- **`all` 组（约 600 MB，含 `core` + `media`）**：额外包含人声分离（Spleeter）、本地改稿配音（ZipVoice + Vocos）、字幕修复（MI-GAN）

**Windows 一键初始化（依赖 + 模型 + 数据库迁移 + 前端构建）：**

```powershell
# 联网下载（默认优先国内镜像）
.\deploy\windows\bootstrap.ps1 -Profile all

# 仅下载核心拆片模型
.\deploy\windows\bootstrap.ps1 -Profile core

# 内网/离线环境从已有模型目录导入
.\deploy\windows\bootstrap.ps1 -ModelsFromDir "D:\existing\clip-lab\models"
```

**Linux / macOS / 手动执行：**

```bash
cd backend
uv sync --python 3.12
uv run --no-sync --python 3.12 python scripts/setup_models.py --profile all --mirror
# 校验完整性
uv run --no-sync --python 3.12 python scripts/setup_models.py --check
```

### 4. 本地开发模式

环境前提：已安装 [`uv`](https://docs.astral.sh/uv/) 与 Node.js 22+（启用剪辑工作台需额外准备 `FFmpeg` 与模型权重）。

**Windows 一键启动**（自动生成密钥、执行迁移并启动前后端）：

```powershell
.\start_local.ps1
```

**手动分步启动**：

```powershell
Copy-Item .env.example .env

# 1) 启动后端 API
cd backend
uv sync --python 3.12
uv run --python 3.12 alembic upgrade head
uv run --python 3.12 uvicorn app.main:app --host 127.0.0.1 --port 8000

# 2) 启动后台剪辑 Worker（新开终端，启用剪辑工作台时必需）
cd backend
uv run --python 3.12 python -u -m app.clip_worker

# 3) 启动前端（新开终端）
cd ..\frontend
npm install
npm run dev -- --host 127.0.0.1 --port 5173
```

启动后访问 `http://127.0.0.1:5173`，OpenAPI 文档位于 `http://127.0.0.1:8000/docs`。

### 4. Windows 服务器计划任务

`deploy/windows/` 提供完整的守护脚本（`start-backend.ps1`、`start-frontend.ps1`、`start-clip-worker.ps1`），对应任务 `HongMaiStudio-Backend`、`HongMaiStudio-Frontend` 与 `HongMaiStudio-ClipWorker`，可通过 `install-tasks.ps1`、`restart-all.ps1`、`stop-all.ps1` 统一管理。

---

## ⚙️ 环境配置

以下两组外部凭据按需启用、互不阻塞：

| 变量名 | 必填 | 说明 |
| --- | :---: | --- |
| `FERNET_KEY` | ✅ | 用于加密库内所有 Token/Cookie/API Key，跨环境迁移务必保持一致 |
| `JWT_SECRET_KEY` | ✅ | 登录态 JWT 签名密钥 |
| `INITIAL_ADMIN_PASSWORD` | ✅ | 首次启动默认管理员密码（示例：`Admin@123456`，生产环境请立即修改） |
| `DATABASE_URL` | ✅ | MySQL 8 连接串，格式 `mysql+pymysql://user:pass@host:3306/hongmai_studio?charset=utf8mb4`；老库升级见 [迁移指南](docs/mysql-migration.md) |
| `CLIP_MEDIA_ROOT` | 剪辑 | 原片、原料、代理预览与裂变成片根目录（Docker 默认 `/app/clip-media`） |
| `CLIP_VOICE_MODELS` | 剪辑 | 本地 `ArcFace` (`w600k_r50.onnx`) / `ERes2NetV2` / `Silero VAD` 权重目录 |
| `CLIP_FFMPEG` | 可选 | 指定 `ffmpeg` 可执行文件路径（默认读取系统 `PATH`） |
| `SCHEDULER_ENABLED` | 可选 | 定时任务总开关；测试环境建议配合 `SCHEDULER_DISABLED_JOBS` 防止续期顶掉线上 Token |

> 火山方舟 API Key / 接入点与 AI MediaKit 凭据支持通过「系统与配置」在线录入（Fernet 加密落库），或通过本地未入库的 `ark_api_key.txt` / `endpoint.txt` / `ai_mediakit.txt` 读取。快手包装与直播监控所需的磁力金牛 OAuth、嗨创凭据、飞书 Webhook、SandBase 代理（[中转指南](docs/sandbase-overseas-relay.md)）同样在「系统与配置」中维护。

---

## 📁 目录结构

```text
hongmai-studio/
├── backend/
│   ├── alembic/             # MySQL 8 数据库迁移脚本
│   ├── app/
│   │   ├── api/v1/          # REST 接口（剪辑工作台 / 平台权限 / 包装 / 直播监控）
│   │   ├── core/            # 认证、三层 RBAC 引擎与安全工具
│   │   ├── models/          # SQLAlchemy ORM 模型
│   │   ├── services/        # 业务服务与 v1_engine 多模态拆解/视觉防重引擎
│   │   └── clip_worker.py   # 异步剪辑与素材入库 Worker
│   └── tests/               # pytest 自动化测试套件
├── frontend/                # React 19 + TypeScript + Vite 前端工程
├── deploy/                  # Dockerfile、Nginx 配置与 Windows 计划任务脚本
├── docs/                    # 迁移/代理文档与界面截图 (docs/images/)
├── docker-compose.yml       # 生产容器编排
├── LICENSE                  # MIT 开源协议
└── .env.example             # 环境变量模板
```

---

## 🧪 测试与构建

自动化测试已对外部付费与写操作接口做 Mock，不会消耗真实余额：

```powershell
# 后端测试
cd backend
uv run --python 3.12 pytest -q

# 前端类型检查与生产构建
cd ..\frontend
npm run typecheck
npm run build
```

---

## 🔐 安全与合规

> [!CAUTION]
> **严禁提交任何敏感信息**：`.env`、`*.db` / `*.sqlite`、`ark_api_key.txt`、`ai_mediakit.txt`、`endpoint.txt` 及真实 Token/Cookie/人脸素材均已加入 `.gitignore`，请勿强制入库。

> [!IMPORTANT]
> 自动化包装规则涉及真实账户扣费，启用前请务必使用「试运行预览」核对命中范围与预估费用，并配置余额不足告警。本项目仅限在合法授权的投放账号与业务范围内使用，请遵守各平台服务协议。

---

## 📄 开源协议

本项目基于 [MIT License](LICENSE) 开源，允许自由使用、修改与分发，保留原始版权声明即可。

<div align="center">
  <sub>Built with ❤️ by <a href="https://github.com/prettyYin">prettyYin</a> · <a href="https://github.com/prettyYin/hongmai-studio">hongmai-studio</a></sub>
</div>
