# SQLite → MySQL 8.x 无损切换指南

本文档适用于将本机测试环境或线上 Windows / Linux 生产环境的 `SQLite (backend/data/app.db)` **100% 无损迁移**至 `MySQL 8.0 / 8.4 LTS`，全程保留全部主键值、软删除记录、JSON 结构以及 Fernet 加密凭据（快手 OAuth Token、嗨创/SandBase 凭据、飞书 Webhook 无需重新授权），并支持秒级回滚。

---

## 一、迁移前准备

1. **安装 MySQL 8.0 / 8.4 LTS**（字符集统一使用 `utf8mb4`、`utf8mb4_unicode_ci`）。
2. **创建空数据库与专属账号**（以库名 `hongmai_studio`、用户 `hongmai` 为例）：

```sql
CREATE DATABASE IF NOT EXISTS `hongmai_studio`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE USER IF NOT EXISTS 'hongmai'@'127.0.0.1' IDENTIFIED BY '<强密码>';
CREATE USER IF NOT EXISTS 'hongmai'@'localhost' IDENTIFIED BY '<强密码>';

GRANT ALL PRIVILEGES ON `hongmai_studio`.* TO 'hongmai'@'127.0.0.1';
GRANT ALL PRIVILEGES ON `hongmai_studio`.* TO 'hongmai'@'localhost';
FLUSH PRIVILEGES;
```

3. **切勿修改 `.env` 中的 `FERNET_KEY`**：`FERNET_KEY` 必须保持与原环境完全一致，否则已加密的 Token 与凭据无法解密。

---

## 二、线上环境无损切换步骤（以 Windows 服务器 `E:\Server\hongmai-studio` 为例）

### 1. 停止现有服务（防止迁移期间写入新数据）

```powershell
cd E:\Server\hongmai-studio
.\deploy\windows\stop-all.ps1
```

### 2. 完整备份原 SQLite 数据库

```powershell
$ts = Get-Date -Format "yyyyMMdd_HHmmss"
Copy-Item "E:\Server\hongmai-studio\backend\data\app.db" "E:\Server\hongmai-studio\backend\data\app.db.bak.$ts"
```

### 3. 拉取最新代码并执行一键无损迁移与强校验

```powershell
cd E:\Server\hongmai-studio
git pull origin main

cd E:\Server\hongmai-studio\backend
uv sync --python 3.12

uv run --python 3.12 python scripts/migrate_sqlite_to_mysql.py `
  --sqlite-path data/app.db `
  --mysql-url "mysql+pymysql://hongmai:<强密码>@127.0.0.1:3306/hongmai_studio?charset=utf8mb4" `
  --truncate-target
```

脚本会自动完成以下全部动作：
1. 对目标 MySQL 执行 `alembic upgrade head` 建好全部 33 张表结构；
2. 逐表保留原始主键 `id` 搬迁全量数据（兼容 JSON、布尔、高精度 Decimal、UTC 时间与软删除记录）；
3. 重置所有表的 `AUTO_INCREMENT` 为 `MAX(id) + 1`；
4. **逐表比对源/目标行数与最大主键 `id`**，并使用当前 `.env` 的 `FERNET_KEY` 实测解密全部加密凭据，出现任何差异立即报错退出。

确认终端输出 `[done] Lossless migration & verification PASSED across ... tables.` 后继续下一步。

### 4. 修改 `.env` 的 `DATABASE_URL` 并重启服务

编辑 `E:\Server\hongmai-studio\.env`，保留原有 `FERNET_KEY`、`JWT_SECRET_KEY` 等配置不变，仅注释原 SQLite 连接并写入 MySQL 连接：

```env
# DATABASE_URL=sqlite:///./data/app.db
DATABASE_URL=mysql+pymysql://hongmai:<强密码>@127.0.0.1:3306/hongmai_studio?charset=utf8mb4
```

重启服务并验证健康检查：

```powershell
cd E:\Server\hongmai-studio
.\deploy\windows\restart-all.ps1

Invoke-RestMethod http://127.0.0.1:8000/api/v1/health
```

确认返回 `status: ok` 且 `database.connected: true` 即可。

---

## 三、本机 15174 开发库（`clip-lab`）独立迁移步骤

本机 `15174` 开发环境与线上 `5173` 共用同一台 MySQL 8 实例时，**务必使用独立库名**（例如 `hongmai_studio_dev`）和专属账号，严禁指向线上业务库。

```sql
CREATE DATABASE IF NOT EXISTS `hongmai_studio_dev`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS 'hongmai_dev'@'127.0.0.1' IDENTIFIED BY '<开发库密码>';
GRANT ALL PRIVILEGES ON `hongmai_studio_dev`.* TO 'hongmai_dev'@'127.0.0.1';
FLUSH PRIVILEGES;
```

将连接串写入已加入 `.gitignore` 的 `backend/data/clip-lab/mysql.txt`（单行纯文本，不含引号）：

```text
mysql+pymysql://hongmai_dev:<开发库密码>@127.0.0.1:3306/hongmai_studio_dev?charset=utf8mb4
```

停止 `15174` 并备份 `backend/data/clip-lab/app.db` 后，执行无损迁移（使用 `--secrets-file` 自动读取原 `FERNET_KEY` 校验密文）：

```powershell
cd backend
.\.venv\Scripts\python.exe scripts\migrate_sqlite_to_mysql.py `
  --sqlite-path data\clip-lab\app.db `
  --mysql-url (Get-Content data\clip-lab\mysql.txt -Raw).Trim() `
  --secrets-file data\clip-lab\secrets.json `
  --truncate-target
```

---

## 四、秒级回滚方案

原 `backend/data/app.db` 在迁移过程中始终只读且已完整备份。如切换后发现任何异常需要回退：
1. 将 `.env` 中的 `DATABASE_URL` 改回 `sqlite:///./data/app.db`；
2. 执行 `.\deploy\windows\restart-all.ps1` 重启服务即可在 10 秒内恢复原 SQLite 运行状态。
