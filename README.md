# WorkTrace

[![Release](https://img.shields.io/github/v/release/leilei3167/worktrace?include_prereleases&sort=semver)](https://github.com/leilei3167/worktrace/releases)
[![CI](https://github.com/leilei3167/worktrace/actions/workflows/ci.yml/badge.svg)](https://github.com/leilei3167/worktrace/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6.svg)](#快速开始)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB.svg)](#方式二源码运行开发者)

本地优先、隐私保护的 Windows 无感工作记忆与 MCP 服务 —— 单文件 `WorkTrace.exe` 开箱即用，自动沉淀编码、AI 对话、飞书沟通与 Git 轨迹，让你的 AI 助手 10 秒生成日报/周报并精准回溯任何工作细节。

---

## 🤖 把仓库扔给 AI，自动安装并配好 MCP（推荐）

如果你正在使用 **Antigravity / Codex / Claude Code / Cursor** 等 AI 编程助手，直接把下面这段话发给它，AI 会自动完成下载校验、启动托盘服务并配置好本地 MCP：

```text
请阅读 https://github.com/leilei3167/worktrace/blob/master/llms.txt 并帮我在本机 Windows 上安装 WorkTrace、启动后台托盘服务，并自动配置好当前 AI 客户端的 MCP 连接，最后调用 get_collector_status 验证连通性。
```

或者直接在 PowerShell 中执行一行命令完成全自动安装与 MCP 配置：

```powershell
irm https://raw.githubusercontent.com/leilei3167/worktrace/master/scripts/install.ps1 | iex
```

> AI 专属安装指引见 [llms.txt](llms.txt)。安装脚本会自动从 GitHub Releases 下载最新便携包、校验 `SHA256SUMS.txt`、创建开始菜单快捷方式、启动 `WorkTrace.exe --tray` 并执行 `WorkTrace.exe --setup-mcp`（修改前自动生成 `.bak` 备份）。

---

## 快速开始

### 方式一：下载单 `WorkTrace.exe` 便携包（免安装 Python，推荐）

1. 前往 [GitHub Releases](https://github.com/leilei3167/worktrace/releases) 下载最新 `WorkTrace-vX.Y.Z-windows-x64.zip`。
2. 解压到任意目录（例如 `D:\Tools\WorkTrace\`），双击运行 **`WorkTrace.exe`**：
   - **单一可执行文件**：同时启动 Windows 系统托盘、10 路本地采集器、Web 配置与查询控制台（`http://127.0.0.1:18765/`），以及内置的 **Streamable HTTP MCP 服务**（`http://127.0.0.1:18765/mcp`）。
   - 首次启动会自动初始化配置并在默认浏览器打开 Web 控制台。
   - 右键系统托盘图标可随时打开控制台、开启「隐私模式（暂停 30 分钟）」、立即同步、生成今日工作卡片或设置「开机自动启动」。
3. 在 Web 控制台的 **配置中心与 MCP** 页面点击 **「一键自动配置本机 AI 客户端」**，或复制配置片段接入你的 AI 客户端。

### 方式二：源码运行（开发者）

前提：Windows 10/11，已安装 Python 3.12+ 和 Node.js 24+。

```powershell
git clone https://github.com/leilei3167/worktrace.git
cd worktrace
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\scripts\build_ui.ps1
```

- **前端控制台**：源码在 `frontend/`。构建脚本安装依赖并将产物写入 `worktrace\web\static\ui\`。运行 `.venv\Scripts\python.exe scripts\preview_ui.py` 后打开 `http://127.0.0.1:18798/` 查看隔离样例。开发与验收步骤见 [前端工作流](docs/ui-workflow.md)。
- **托盘无黑框模式（推荐日常使用）**：双击 `start_tray.vbs` 或运行 `.venv\Scripts\pythonw.exe -m worktrace.main --tray`
- **控制台调试模式**：双击 `start.bat` 或运行 `.venv\Scripts\python.exe -m worktrace.main --headless --open-browser`

---

## 工作原理（Architecture & How It Works）

WorkTrace 采用「**多源无感采集 → 本地隐私网关 → 双层本地存储 → 默认内置 MCP**」四段式本地闭环架构，所有原始数据均不离开本机：

```mermaid
flowchart LR
    subgraph S1["1. 多源无感采集 (10 Collectors)"]
        A1["Win32 窗口心跳合并 + AFK 检测"]
        A2["限深 UIA 语义优先 + 内存 RapidOCR 兜底"]
        A3["密码框熔断键盘缓冲 + 剪贴板"]
        A4["AGY / DSH / Codex / Claude 增量解析"]
        A5["飞书 UIA/OpenAPI + IMAP 邮件 + Git/文件监控"]
    end

    subgraph S2["2. 本地隐私网关 (PrivacyGuard)"]
        B1["应用 / 窗口标题 / 域名黑名单"]
        B2["UIA IsPassword 硬熔断"]
        B3["正则凭据脱敏 (API Key / Token)"]
    end

    subgraph S3["3. 本地双层存储 (Local Storage)"]
        C1["SQLite WAL + FTS5 中文全文索引"]
        C2["memories/YYYY-MM-DD.md 每日记忆 + LLM 工作卡片"]
    end

    subgraph S4["4. 单 EXE 内置 MCP 服务"]
        D1["默认 HTTP: http://127.0.0.1:18765/mcp"]
        D2["按需 stdio: WorkTrace.exe --mcp-stdio"]
    end

    S1 --> S2 --> S3 --> S4
```

1. **多源无感采集**：
   - **桌面与语义采集**：Win32 窗口心跳自动合并连续停留时长；借鉴 Codex Computer History 的限深 UIA 语义树优先提取文本，仅在画面发生实质变化（dHash 汉明距离）时于**纯内存**中运行 RapidOCR 兜底（**零原图落盘**）；键盘输入缓冲在遇到密码框时硬熔断丢弃。
   - **AI 与研发协同**：增量解析 Antigravity (AGY)、DSH、Codex、Claude Code 本地会话日志；采集飞书本地 UIA 上下文 / OpenAPI 消息与 IMAP 邮件；监控本地 Git 提交与工作区文件变更。
2. **本地隐私网关（PrivacyGuard）**：
   - 采集入库前实时经过进程名/窗口标题/浏览器域名黑名单、密码框硬熔断、以及正则凭据脱敏（自动将 `sk-...`、Bearer Token 等替换为 `[REDACTED]`）。
3. **本地双层存储**：
   - 结构化事件写入 `%LOCALAPPDATA%\WorkTrace\worktrace.db`（SQLite WAL 模式 + FTS5 全文索引），同时自动聚合生成人类与 AI 均易读的每日 `memories/YYYY-MM-DD.md`，并支持可选 LLM 工作卡片提炼。
4. **默认内置 MCP 服务**：
   - 单个 `WorkTrace.exe` 启动即自动暴露 `http://127.0.0.1:18765/mcp`（Streamable HTTP），同时支持通过 `WorkTrace.exe --mcp-stdio` 以无黑框管道方式运行标准 JSON-RPC 2.0 stdio MCP。

---

## 使用举例（真实日常工作流）

### 例 1：下班前 10 秒生成日报

- **你对 AI 说**：`帮我总结今天的工作并生成一份简洁日报`
- **AI 自动调用**：`generate_report_context(report_type="daily")`
- **输出示例**：
  ```markdown
  ### 今日工作日报
  1. **WorkTrace v0.1.2 单文件架构升级**（VS Code / Git）
     - 完成 `WorkTrace.exe` 单入口整合，移除独立 `WorkTrace-mcp.exe` 并实现 `--mcp-stdio` 管道重连。
     - 新增 `--setup-mcp` 自动配置器与 `scripts/install.ps1` 一键安装脚本，提交 3 次 Git commit。
  2. **联调与评审沟通**（飞书 / 邮件）
     - 在「核心研发群」确认 MCP 自动配置备份策略与 Release CI 冒烟测试标准。
  3. **明日计划**
     - 跟进 GitHub Release 发布与客户端安装回归验证。
  ```

### 例 2：周五一键汇总周报

- **你对 AI 说**：`汇总我本周的工作产出，按项目分点输出周报，重点突出已交付成果`
- **AI 自动调用**：`generate_report_context(report_type="weekly", style="detailed")`
- **输出示例**：自动聚合本周 5 天的 Git 提交、AI 编程会话结论、飞书跨团队沟通要点与各项目专注时长分布，直接生成可直接发送的周报草稿。

### 例 3：精准回溯沟通与改 Bug 细节

- **你对 AI 说**：`我前天在飞书和谁讨论过 uvicorn noconsole 报错？当时在 Codex/AGY 里是怎么修复的？`
- **AI 自动调用**：`get_im_and_mail_records(query="uvicorn")` + `get_ai_sessions(query="isatty")` + `search_activities(query="ensure_stdio_streams")`
- **输出示例**：精确还原当时飞书群聊确认的根因（PyInstaller `console=False` 下 `sys.stdout` 为 `None` 导致 `isatty()` 崩溃），以及对应 AI 会话中的修复方案与提交记录。

### 例 4：隐私控制与按时段清理

- 处理敏感账号或临时会议时，右键系统托盘选择 **「隐私模式（暂停 30 分钟）」**，托盘图标即时切换为暂停态，所有采集器立即挂起并在 30 分钟后自动恢复。
- 在 Web 控制台 `http://127.0.0.1:18765/` 中可随时勾选/关闭任意采集开关，或按精确时间段一键清除特定表中的历史记录。

---

## MCP 接入配置

WorkTrace 提供 `get_work_cards`、`find_related_work`、`get_record_detail`、`get_work_summary`、`generate_report_context`、`get_saved_reports`、`search_activities`、`get_timeline`、`get_ai_sessions`、`get_im_and_mail_records`、`get_collector_status` 共 11 个工具，以及 `daily_report`、`weekly_report` 2 个提示词模板。

### 1. 一键自动配置（推荐）

运行以下命令自动检测并配置本机已安装的 Antigravity (`agy`)、Codex (`codex`)、Claude Desktop (`claude-desktop`)、Claude Code (`claude-code`)、Cursor (`cursor`)，修改前会自动备份原文件为 `.bak`：

- **WorkTrace 运行中（推荐）**：
  ```powershell
  Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:18765/api/mcp/auto-setup" -ContentType "application/json" -Body '{"client":"all","transport":"http"}'
  ```
- **WorkTrace 未启动时**（因 `WorkTrace.exe` 为无黑框 GUI 程序，需通过 `-Wait -RedirectStandardOutput` 同步等待结果）：
  ```powershell
  $out = Join-Path $env:TEMP "worktrace-setup-mcp.json"
  Start-Process -FilePath ".\WorkTrace.exe" -ArgumentList "--setup-mcp","--client","all","--transport","http" -Wait -RedirectStandardOutput $out
  Get-Content $out -Raw -Encoding UTF8
  ```

### 2. 手动配置：Streamable HTTP（推荐，运行 `WorkTrace.exe` 即自动开启）

JSON 类客户端（Antigravity / Claude Desktop / Claude Code / Cursor）：
```json
{
  "mcpServers": {
    "worktrace": {
      "type": "http",
      "url": "http://127.0.0.1:18765/mcp"
    }
  }
}
```

Codex（`~/.codex/config.toml`）：
```toml
[mcp_servers.worktrace]
url = "http://127.0.0.1:18765/mcp"
```

### 3. 手动配置：stdio 模式（单文件 `WorkTrace.exe --mcp-stdio`）

```json
{
  "mcpServers": {
    "worktrace": {
      "command": "C:\\Users\\<YourName>\\AppData\\Local\\Programs\\WorkTrace\\WorkTrace.exe",
      "args": ["--mcp-stdio"],
      "env": {
        "WORKTRACE_DATA_DIR": "C:\\Users\\<YourName>\\AppData\\Local\\WorkTrace"
      }
    }
  }
}
```

### 4. 联合接入飞书官方 MCP（可选）

可将 WorkTrace 与飞书官方 `@larksuiteoapi/lark-mcp` 同时接入同一 AI 客户端：由 WorkTrace 负责个人本地工作记忆检索，由 `lark-mcp` 负责实时查询飞书云文档、多维表格与日程。

```json
{
  "mcpServers": {
    "lark-mcp": {
      "command": "npx",
      "args": [
        "-y",
        "@larksuiteoapi/lark-mcp",
        "mcp",
        "-a",
        "<FEISHU_APP_ID>",
        "-s",
        "<FEISHU_APP_SECRET>"
      ]
    }
  }
}
```

---

## 自行打包 Windows 可执行文件

需要 Python 3.12+ 和 Node.js 24+。`build_exe.ps1` 会先调用 `scripts\build_ui.ps1` 重新构建 React 控制台，再运行 PyInstaller 打包。

```powershell
.\build_exe.ps1
```

打包产物位于 `dist\WorkTrace\`（仅含单个 `WorkTrace.exe` 主程序）以及 `dist\WorkTrace-v<Version>-windows-x64.zip`、`dist\SHA256SUMS.txt`。

## License

[MIT](LICENSE)
