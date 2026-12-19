# WorkTrace

[![Release](https://img.shields.io/github/v/release/leilei3167/worktrace?include_prereleases&sort=semver)](https://github.com/leilei3167/worktrace/releases)
[![CI](https://github.com/leilei3167/worktrace/actions/workflows/ci.yml/badge.svg)](https://github.com/leilei3167/worktrace/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6.svg)](#快速开始)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB.svg)](#方式二源码运行开发者)

本地优先、隐私保护的 Windows 工作活动记录与 MCP 服务工具，用于自动沉淀日常工作轨迹并辅助生成日报、周报与工作回顾。

---

## 快速开始

### 方式一：直接下载 Windows Release（免安装 Python，推荐）

1. 前往 [GitHub Releases](https://github.com/leilei3167/worktrace/releases) 下载最新便携压缩包 `WorkTrace-vX.Y.Z-windows-x64.zip`。
2. 解压到任意目录（例如 `D:\Tools\WorkTrace\`），目录内包含：
   - `WorkTrace.exe`：系统托盘主程序（内嵌 Web 配置控制台 + HTTP MCP 服务 + 采集器）
   - `WorkTrace-mcp.exe`：独立 stdio MCP 入口（供不支持 HTTP MCP 的客户端按需拉起，无需安装 Python）
3. 双击运行 `WorkTrace.exe`：
   - 首次启动会自动初始化配置并在默认浏览器打开 **Web 配置与查询控制台**（`http://127.0.0.1:18765/`）。
   - 右键系统托盘图标可随时打开控制台、切换「隐私模式（暂停 30 分钟）」、立即同步或开启「开机自动启动」。
4. 在 Web 控制台的 **MCP 接入向导** 中一键复制配置，接入你的 AI 客户端（`http://127.0.0.1:18765/mcp` 或 `WorkTrace-mcp.exe`）。

### 方式二：源码运行（开发者）

前提：Windows 10/11，已安装 Python 3.12+。

```powershell
git clone https://github.com/leilei3167/worktrace.git
cd worktrace
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

1. **托盘无黑框模式（推荐日常使用）**
   双击 `start_tray.vbs`，或命令行执行：
   ```powershell
   .venv\Scripts\pythonw.exe -m worktrace.main --tray
   ```
2. **控制台模式（调试与查看日志）**
   双击 `start.bat`（自动打开浏览器），或命令行执行：
   ```powershell
   .venv\Scripts\python.exe -m worktrace.main --headless --open-browser
   ```

---

## 核心功能

- **多维本地采集**：窗口时长与 AFK 检测、UIA 语义文本 + 内存态 RapidOCR 兜底、键盘输入缓冲、剪贴板、飞书本地上下文 / OpenAPI、IMAP 邮件、Git 提交与工作区文件变更、AI 编程助手会话（Antigravity / DSH / Codex / Claude Code）。
- **每日 Markdown 记忆**：自动按天汇总生成 `memories/YYYY-MM-DD.md`，支持工作卡片（LLM 可选）与结构化日报 / 周报上下文生成。
- **现代中文 Web 控制台**：内置工作总览、时间线、全文检索（支持中文）、隐私与配置热更新、数据清理及 MCP 接入向导。
- **双传输 MCP 服务**：同时支持 Streamable HTTP（`/mcp`）与标准 `stdio`（JSON-RPC 2.0），开箱即可接入主流 AI 客户端。
- **Windows 系统托盘**：右键菜单支持打开控制台、暂停/恢复采集、隐私模式（30 分钟）、立即同步、生成今日工作卡片、开机自启与优雅退出。

## 隐私与安全设计

- **100% 本地存储**：所有数据默认保存在 `%LOCALAPPDATA%\WorkTrace`（可通过 `WORKTRACE_DATA_DIR` 覆盖），不主动上传任何原始屏幕或输入内容。
- **密码与敏感窗口屏蔽**：自动识别密码框（`UIA IsPassword`）与密码管理器 / 网银 / 无痕窗口黑名单；支持自定义正则脱敏规则（`PrivacyGuard`）。
- **内存态 OCR**：屏幕截图仅在内存中完成 dHash 去重与 RapidOCR 提取，**绝不写入磁盘**。
- **一键隐私暂停与区间删除**：支持托盘或 Web 控制台一键暂停 30 分钟，并支持按时间范围清理历史记录。

---

## MCP 接入配置

WorkTrace 提供 `get_work_summary`、`generate_report_context`、`search_activities`、`get_timeline`、`get_ai_sessions`、`get_im_and_mail_records`、`get_collector_status` 共 7 个工具，以及 `daily_report`、`weekly_report` 2 个提示词模板。

### 1. Streamable HTTP（推荐，托盘或控制台运行中即可连接）

适用于 Antigravity (agy) / Codex / DSH / Claude Desktop 等支持 HTTP MCP 的客户端：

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

### 2. stdio 模式（按需拉起独立进程）

- **Release 便携版（免 Python）**：直接指向解压目录下的 `WorkTrace-mcp.exe`：

```json
{
  "mcpServers": {
    "worktrace": {
      "command": "D:\\Tools\\WorkTrace\\WorkTrace-mcp.exe",
      "args": [],
      "env": {
        "WORKTRACE_DATA_DIR": "C:\\Users\\<YourName>\\AppData\\Local\\WorkTrace"
      }
    }
  }
}
```

- **源码版**：通过 `.venv` 中的 Python 启动：

```json
{
  "mcpServers": {
    "worktrace": {
      "command": "C:\\path\\to\\worktrace\\.venv\\Scripts\\python.exe",
      "args": ["-m", "worktrace.mcp_server"],
      "env": {
        "WORKTRACE_DATA_DIR": "C:\\Users\\<YourName>\\AppData\\Local\\WorkTrace"
      }
    }
  }
}
```

### 3. 联合飞书官方 MCP（`@larksuiteoapi/lark-mcp`）

可在同一客户端中联合配置飞书官方 MCP，实现「本地工作轨迹 + 飞书实时云文档/消息/日历」协同：

```json
{
  "mcpServers": {
    "worktrace": {
      "type": "http",
      "url": "http://127.0.0.1:18765/mcp"
    },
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

## 架构概览

```text
worktrace/
├── main.py              # CLI 入口（--tray / --headless / --mcp-stdio）
├── mcp_entry.py         # WorkTrace-mcp.exe 独立 stdio 入口
├── tray.py              # Windows 系统托盘与首启引导
├── config.py            # Pydantic 配置管理（config.json 热更新）
├── privacy.py           # 密码框/敏感窗口过滤与正则脱敏
├── collectors/          # 窗口 / UIA / 内存OCR / 键盘 / 剪贴板 / 飞书 / 邮件 / Git / AI会话
├── storage/             # SQLite + FTS5 全文检索
├── services/            # 聚合汇总、每日 Markdown 记忆、可选 LLM 工作卡片
├── web/                 # FastAPI 后端 + 中文静态控制台 + /mcp 挂载
└── mcp_server.py        # 双传输 MCP 服务（7 Tools + 2 Prompts）
```

## 自行打包 Windows `.exe`

在 PowerShell 中执行：

```powershell
.\build_exe.ps1
```

脚本会自动检查并在 `.venv` 中安装 `pyinstaller`，使用 `worktrace.spec` 打包共享运行时的双可执行文件，并生成便携压缩包与校验文件：

- `dist\WorkTrace\WorkTrace.exe`（GUI 托盘主程序）
- `dist\WorkTrace\WorkTrace-mcp.exe`（stdio MCP 入口）
- `dist\WorkTrace-v<version>-windows-x64.zip`
- `dist\SHA256SUMS.txt`

## 运行测试

```powershell
.venv\Scripts\pytest.exe -v
```

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
