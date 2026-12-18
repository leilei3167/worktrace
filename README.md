# WorkTrace

本地优先、隐私保护的 Windows 工作活动记录与 MCP 服务工具，用于自动沉淀日常工作轨迹并辅助生成日报、周报与工作回顾。

## 功能特性

- **多维本地采集**：支持窗口时长与 AFK 检测、UIA 语义文本 + 内存态 RapidOCR 兜底、键盘输入缓冲、剪贴板、飞书本地上下文 / OpenAPI、IMAP 邮件、Git 提交与工作区文件变更、AI 编程助手会话（Antigravity / DSH / Codex / Claude Code）。
- **每日 Markdown 记忆**：自动按天汇总生成 `memories/YYYY-MM-DD.md`，支持工作卡片（LLM 可选）与结构化日报 / 周报上下文生成。
- **现代中文 Web 控制台**：内置工作总览、时间线、全文检索（支持中文）、隐私与配置热更新、数据清理及 MCP 接入向导。
- **双传输 MCP 服务**：同时支持 Streamable HTTP（`/mcp`）与标准 `stdio`（JSON-RPC 2.0），开箱即可接入主流 AI 客户端。
- **Windows 系统托盘**：右键菜单支持打开控制台、暂停/恢复采集、隐私模式（30 分钟）、立即同步、生成今日工作卡片、开机自启与优雅退出。

## 隐私与安全设计

- **100% 本地存储**：所有数据默认保存在 `%LOCALAPPDATA%\WorkTrace`（或 `WORKTRACE_DATA_DIR`），不主动上传任何原始屏幕或输入内容。
- **密码与敏感窗口屏蔽**：自动识别密码框（`UIA IsPassword`）与密码管理器/网银/无痕窗口黑名单；支持自定义正则脱敏规则（`PrivacyGuard`）。
- **内存态 OCR**：屏幕截图仅在内存中完成 dHash 去重与 OCR 提取，**绝不写入磁盘**。
- **一键隐私暂停与区间删除**：支持托盘或 Web 控制台一键暂停 30 分钟，并支持按时间范围清理历史记录。

## 快速启动

前提：已创建 `worktrace\.venv` 并安装项目依赖。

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
3. **开机自动启动**
   在系统托盘右键菜单勾选「开机自动启动」，或通过 Web 控制台开启。默认访问地址为 `http://127.0.0.1:18765/`。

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

可直接调用 `run_mcp_stdio.bat`（严格保持 stdout 纯净，仅输出 JSON-RPC）：

```json
{
  "mcpServers": {
    "worktrace": {
      "command": "C:\\path\\to\\worktrace\\run_mcp_stdio.bat",
      "env": {
        "WORKTRACE_DATA_DIR": "C:\\Users\\<YourName>\\AppData\\Local\\WorkTrace"
      }
    }
  }
}
```

或直接通过 Python 启动：

```json
{
  "mcpServers": {
    "worktrace": {
      "command": "C:\\path\\to\\worktrace\\.venv\\Scripts\\python.exe",
      "args": ["-m", "worktrace.mcp_server"]
    }
  }
}
```

### 3. 联合飞书官方 MCP (`@larksuiteoapi/lark-mcp`)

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

## 打包独立 `.exe`

在 PowerShell 5.1 中执行：

```powershell
.\build_exe.ps1
```

脚本会自动检查并在 `.venv` 中安装 `pyinstaller`，最终生成 `dist\WorkTrace\WorkTrace.exe`。

## 运行测试

```powershell
.venv\Scripts\pytest.exe -v
```
