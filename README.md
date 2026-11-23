# Expense Bot

Telegram bot：用自然语言记账（LLM 解析）、查询、提醒。账目目前存在 Google Sheets，设定和提醒存在 Postgres。

## 文件结构

```
main.py                启动入口：登记指令、排定时任务（只有这个文件被 `python main.py` 直接执行）
config.py              读取设定（.env 或 .env.test）

bot/                   所有"和 Telegram 打交道"的代码：指令、按钮、定时任务
  common.py            共用的东西：门卫 @approved_only / @admin_only、session、统计、logging
  admin.py             /start /users /approve /reject /setsheet /model /status
  expenses.py          记账聊天、按钮（保存/删除/冲突）、/undo
  reminders.py         /remind /addweekly 等 + 每天 9am 的提醒任务
  recurring.py         每月订阅自动记账
  guide.py             /guide 说明
  formatting.py        回复文字的排版

core/                  数据和逻辑，完全不知道 Telegram 的存在
  database.py          连接 Postgres、建表
  users.py             用户与审批
  recurring.py         订阅项目（数据）
  reminders/           新提醒引擎：schedule.py（算时间）· service.py（增删查，Telegram 和将来的网站共用）· engine.py（每分钟检查、发送、重试）
  expense_store.py     账目的"窗口"：bot 只通过它读写账目（现在后面接 Google Sheets，以后换 Postgres）
  sheets.py            Google Sheets 读写
  llm.py               OpenRouter（把一句话解析成账目）

migrations/            数据库升级文件（001_baseline、002 新提醒表、003 搬旧数据），bot 启动时自动执行
tests/                 自动测试（见下）
docker-compose.test.yml  本机测试用的 Postgres（5433 端口）+ Adminer 网页（8081 端口）

Dockerfile             把 bot 打包成镜像（服务器用）
docker-compose.prod.yml  服务器上的完整组合：Postgres + bot，不对外开放任何端口
.env.prod.example      服务器设定范本（复制成 .env.prod 填写，不会被提交）
scripts/               backup.sh 每日备份 · restore_drill.sh 还原演练
DEPLOY.md              部署到 Tencent 的完整步骤（照着做）
```

## 部署
见 `DEPLOY.md`。

## 本机测试（永远用测试 bot + 本机测试库）

1. `docker compose -f docker-compose.test.yml up -d`
2. 复制 `.env.test.example` 为 `.env.test`，填入**测试 bot** 的 token 等（这个文件不会被提交到 git）
3. PowerShell：
   ```
   $env:ENV_FILE = ".env.test"
   .\.venv\Scripts\python.exe main.py
   ```
   没设 `ENV_FILE` 就会读 `.env`（可能是正式 bot 的 token！），会把正式 bot 踢下线。
   测试模式下，数据库不是本机的话程序会拒绝启动。

## 跑测试（在项目根目录）

```
$env:PYTHONUTF8 = "1"
.\.venv\Scripts\python.exe -m unittest discover -s tests -t . -v
```
不需要额外安装任何东西。测试用的是假的 Telegram 和假的 Google Sheets，数据库只连本机测试库。

不要运行 `test_sheets.py`：它会真的去 Google Drive 建表格。
