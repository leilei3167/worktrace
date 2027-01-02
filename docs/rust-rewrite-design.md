# WorkTrace Rust 重构设计

状态：提案，未开始实现。执行顺序见 [Rust 重构路线图](rust-rewrite-roadmap.md)。

## 决策与范围

以 Rust 为长期共享核心。保留 React 控制台、浏览器入口、本地 REST API（HTTP 接口）、模型上下文协议（MCP）和 SQLite。Windows 与 macOS 分别实现原生采集、权限和应用生命周期。先验证收益，再决定扩大迁移，不按版本号承诺时间。

首个可交付目标是 **兼容的 Windows 原生版**。但在 Windows 托盘和更新机制定型前，先在真实 Mac 上验证一次应用活动采集到控制台的闭环。避免先做完 Windows，再发现 macOS 的主线程、权限或应用包约束要求重做整个核心。

不选一次性重写，也不为一个接口建一个 Rust crate。先用 `native/` 下单个 Cargo 包及内部模块。HTTP 候选为 Axum，SQLite 候选为启用 FTS5 全文检索的 `rusqlite`，MCP 候选为 `rmcp`。依赖是否采用由早期原型验证，不在本次引入。暂不做 Tauri、云同步、跨设备合并、新 UI、增量更新或 Linux 支持。

对照方案是继续使用 Python，只拆出重型光学字符识别（OCR）依赖。若换 OCR 已达到包体和资源预算，Rust 原型又没有明确收益，停止全量 Windows 迁移。macOS 的验证可继续，产品不必等重写。

## 当前实现与兼容边界

基准版本为 [`v0.3.1`](https://github.com/leilei3167/worktrace/releases/tag/v0.3.1)。GitHub 发布资产 `WorkTrace-v0.3.1-windows-x64.zip` 为 **113,473,922 字节**。这是完整发布 ZIP 的资产大小，不是主程序大小。未测量的常驻资源指标不沿用此前估算。

| 边界 | 当前代码 | 首次切换必须保留 |
| --- | --- | --- |
| 控制台 | [`frontend/`](../frontend/)、[`worktrace/web/app.py`](../worktrace/web/app.py) | 默认 `127.0.0.1:18765`，同源控制台，现有请求、响应、错误、默认值和分页语义。报告流式接口保留事件、错误和结束行为。无需重写 React。 |
| MCP | [`worktrace/mcp_server.py`](../worktrace/mcp_server.py)、[`tests/test_contracts.py`](../tests/test_contracts.py) | 工具和动态提示词、参数及返回形状、相对日期、初始化和会话生命周期。验证 `/mcp` 和 `--mcp-stdio`；标准输出仅放协议帧。 |
| 数据和配置 | [`worktrace/storage/db.py`](../worktrace/storage/db.py)、[`worktrace/config.py`](../worktrace/config.py) | Windows 数据目录和覆盖优先级不变。保留 `config.json`、记录 ID、时间戳语义、报表来源、`app_state` 调度进度和 FTS5 `unicode61` 检索行为。未知配置键写回时不得丢失。 |
| 采集和生成 | [`worktrace/collectors/manager.py`](../worktrace/collectors/manager.py)、[`worktrace/privacy.py`](../worktrace/privacy.py)、[`worktrace/services/`](../worktrace/services/) | 保留采集开关、暂停、锁屏拒采、脱敏、定时调度和手工卡片保护。模型请求使用已过滤内容；用户现有的外部模型配置仍可用，不新增默认外发。 |
| 分发和恢复 | [`worktrace/services/updater.py`](../worktrace/services/updater.py)、[`scripts/smoke_exe.py`](../scripts/smoke_exe.py) | 同名入口、首次升级能被旧更新器识别、下载校验、替换、健康检查和失败回滚。现有产物是一个 `WorkTrace.exe` 入口加 `_internal` 的便携目录，不能把它当独立单文件。 |

兼容判断看用户可见行为，不看 Python 类名。可忽略的波动仅限明确列入清单的字段，例如事件时间或路径前缀。不能把实际语义变更做成宽松断言。发现旧行为的问题先记录，另开变更，不在迁移时默默修正。

## 模块和数据所有权

| 模块 | 责任 |
| --- | --- |
| `core` | 事件、分类、时间区间、隐私规则、工作卡片、报告调度。使用可注入时钟，不引用 HTTP、托盘或系统句柄。 |
| `storage` | SQLite 连接、写事务、旧配置兼容和 FTS5。跨平台的 ID 和查询语义在此保持一致。 |
| `platform` | Windows 与 macOS 接收原生通知、读取前台应用、检测空闲和会话状态、提供截图和文字识别。原生对象不传给共享模块。 |
| `service` | 从同一业务服务提供 REST 和 MCP，负责请求解码、响应序列化、会话生命周期和报告流。内嵌现有前端编译产物。 |
| `app` | 数据目录、进程启动、托盘或菜单栏、权限、自动启动、更新与关闭。平台更新与权限策略不塞进共享采集器。 |

候选事件形状是 `Observation { at, source, kind, app?, text?, platform }`。原生窗口 ID、COM 对象和 Objective-C 对象留在适配层；`app` 区分展示名称、可选可执行文件名与 macOS Bundle ID。分类映射使用明确的规则表，不改旧记录的显示名。用系统状态与单调时钟识别休眠间隙，用带偏移的时间表达事件发生时刻；按现有本地日期语义聚合，覆盖跨日和夏令时。

处理顺序为启用和权限检查、按应用与会话判断是否允许采集、采集最少字段、脱敏、持久化。只有通过隐私边界的事件进入业务写入路径。系统状态未知时禁用敏感采集，不把不可用写成用户空闲。不把截图、窗口原文或令牌写入调试输出。系统线程由适配层持有，例如 Windows 组件对象模型（COM）线程和 macOS AppKit 主线程。共享层只接收普通值和明确的状态 `unsupported`、`disabled`、`permission_required`、`ready`、`error`，不以一个布尔值表达所有失败。

允许采集、配置热重载、MCP 和托盘共享同一数据目录，但必须明确写入者。实验版启动时强制指定独立目录和端口。对照运行使用同一份模拟数据的两份副本，不双写用户数据库。正式版切换时只允许一个采集进程；迁移备份在停写后生成，使用 SQLite 一致性备份，或确认写前日志（WAL）已完成检查点且连接关闭后的离线副本，不复制仍在使用的单个 `.db` 文件。

## 原生 OCR 与 macOS 权限

**Windows 便携版不能假定 `Windows.Media.Ocr` 受支持。** [微软文档](https://learn.microsoft.com/en-us/uwp/api/windows.media.ocr?view=winrt-28000#remarks)要求使用这些 API 的桌面应用具有包标识。偶然调用成功不是发布依据。验证已签名安装包、语言组件和支持矩阵后才考虑采用；若必须改变现有便携分发，单独决策。备选是轻量本地引擎，或保留当前识别能力并将增强引擎单独分发。不能为了缩小 ZIP 默认砍掉已有用户的 OCR。还要分别检查本地文字识别和向用户配置的模型提供截图的路径，不能把两者当同一功能。

**macOS 先做基础采集。** 首个目标用 `NSWorkspace` 记录前台应用，复用 Git、用户选定目录内的 AI 会话、报告和 MCP。先在 Apple Silicon 真机验收；最低系统版本和 Intel 支持留到验证后决定。权限被拒、撤销或缺少时，界面显示具体原因，基础采集仍可用。不默认请求完全磁盘访问权限、屏幕录制或输入监控，也不把原始键盘输入作为首版目标。

增强功能单独验收。窗口标题和语义文本使用辅助功能接口；截图候选为 [ScreenCaptureKit](https://developer.apple.com/documentation/screencapturekit)，本地 OCR 候选为 [Vision](https://developer.apple.com/documentation/vision/recognizing-text-in-images)。能用 `objc2` 且易维护时留在 Rust；否则用薄 Swift 适配处理主线程、生命周期和权限。先验证签名后的 `.app` 在重启、更新、拒绝与撤销权限后的表现。对外分发前验证 [Developer ID 签名与公证](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution)。macOS 采用独立的数据目录建议 `~/Library/Application Support/WorkTrace`，不会默认导入 Windows 数据。系统权限或沙箱的拒绝是正常状态，不尝试绕过。

## 正式切换和回退

第一版 Rust 不做破坏性数据库或配置迁移。Windows 发布包先保留旧更新器能识别的名称和目录结构。用真实 `v0.3.1` 便携包证明它能更新到 Rust、保持已有 MCP 和自启入口，并验证错误 SHA-256 和故意无法启动的新版均不会留下坏安装。Rust 首次启动后写入的模拟记录也必须能由旧版读取，不能只证明备份能恢复。若未来需要不兼容结构，另行设计导入与回退；回退前保留新库及其新增记录，不能用旧备份直接覆盖它。

Windows 和 macOS 分发产物、响应权限和更新策略不同。候选版用独立通道，不标记为现有 Windows 客户端能看到的最新稳定版。若未来同一发行包含多个平台资产，先用旧版更新器验证它仍只选 Windows x64 ZIP；否则分开发布。macOS 首个可安装预览可先手动升级，公共发布前验证所选更新器的签名和恢复；不复用 Windows 的 PowerShell 替换流程。切换稳定版前需要产品确认兼容、收益和降级，不以编译成功代替验收。
