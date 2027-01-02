# WorkTrace Windows Rust 隔离候选

这是原生试用包，不是全功能发布版。`WorkTrace.exe` 内置 React 控制台和 SQLite，不需要 Python 或 Node.js。本包不安装程序、不登记开机自启，也不替换现有稳定版。

在解压目录打开 PowerShell，为候选初始化一个全新的目录：

```powershell
$copy = Join-Path (Get-Location) 'isolated-worktrace-copy'
New-Item -ItemType Directory -Path $copy
.\WorkTrace.exe --init-copy --data-dir $copy
.\WorkTrace.exe --tray --data-dir $copy --port 0
```

在 `WorkTrace Rust (Isolated)` 托盘菜单中打开本地控制台或退出。也可以用 `--headless --data-dir $copy --port 0`，打开就绪消息中的 `listening` 地址，用 `Ctrl+C` 退出。不要传入稳定版正在使用的数据目录。

`--clone-copy <停写的旧库副本目录> --data-dir <已存在的空目录>` 仅克隆 SQLite，不复制配置、凭据或记忆文件。对带隔离标记的专用目录使用 `--headless --write-copy --data-dir $copy --port 0`，可保存手记、日记忆、报告和设置，或手动清理隔离历史。

- 模型上下文协议（MCP）支持本地 `/mcp` 和 `--mcp-stdio --data-dir <副本目录>`。候选提供接入片段，不改写 MCP 客户端配置。
- 手动报告、设置里的连通性检查和可选的 `--auto-daily-report` 默认只使用回环 HTTP 模型。显式加 `--allow-remote-model` 后可使用设置中的 HTTPS 服务，按 Windows 系统信任库验证证书。报告只发送经过脱敏和限长的内容；连通性检查不读取历史。
- `--import-git` 和 `--import-codex-jsonl` 只读取指定仓库或会话文件。`--watch-git <本地仓库>` 只轮询显式指定的仓库，要求配置 Git 作者筛选，不联网，不与自动日报同用。隔离写入模式可立即同步已启用的 Git 并刷新当日日记忆。
- `--stage-update` 和 `--init-update-lab`、`--switch-update-lab`、`--recover-update-lab` 只用于验证本地归档和演练切换回退，不修改实际安装。摘要校验不证明发布者身份。

完整 Windows 采集、真实供应商账号、真实开机自启和生产环境升级仍未验收。不要用这份候选包替换稳定版。
