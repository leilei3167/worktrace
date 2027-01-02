# WorkTrace Windows Rust 实现

当前是隔离验证版本，不能替换已安装的 WorkTrace。它默认不启动采集器，不登记自启，不更新已安装版本。Rust 可执行文件内含现有 React 控制台和 SQLite。Python 只用来生成验收数据和运行对照，不参与 Rust 程序运行。

## 构建和复跑

使用 Node.js 24、Python 3.12 和 Rust 1.88 或更新版本。Windows 可用 MSVC 或匹配 Rust GNU 目标的 C 编译器。先在仓库根目录安装 Python 测试依赖；然后构建控制台和二进制。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_ui.ps1
cargo fmt --manifest-path native/Cargo.toml --check
cargo clippy --locked --manifest-path native/Cargo.toml --all-targets -- -D warnings
cargo test --locked --manifest-path native/Cargo.toml
cargo build --locked --release --manifest-path native/Cargo.toml
.\.venv\Scripts\python.exe -X utf8 -m scripts.smoke_native --exe native\target\release\WorkTrace.exe
```

安装 Playwright Chromium 后，在冒烟命令末尾加 `--browser`。它会点开原版 React 总览里的合成手工卡，验证实际渲染。

探针使用临时目录生成 [R01 旧版历史](rust-r01-baseline.md)，在另一工作目录启动 Rust 二进制。程序的 `--headless` 需要显式 `--data-dir` 和 `--port`，只允许回环访问。`--port 0` 让系统分配端口，程序把地址写入就绪消息。数据目录必须已有停写的旧库副本。即使数据库以只读模式打开，SQLite 仍可能在副本旁创建 `-wal` 和 `-shm` 文件。不要传入正在使用的旧版数据库。

模型上下文协议（MCP）的两种传输已接入旧版 11 项工具和 `daily_report`、`weekly_report` 两个动态提示词。`--headless` 提供 `/mcp`；`--mcp-stdio --data-dir <副本目录>` 提供标准输入输出。各查询用隔离历史副本与旧版对照；HTTP 采集状态只报告当前 Rust 进程的能力，不模拟尚未迁移的后台采集器。模型调用不属于此处的报告上下文与提示词功能。

`--init-copy --data-dir <已存在的空目录>` 可创建与旧版兼容的空 SQLite 数据库和隔离写入标记，不运行 Python 或服务器。它不接受已有内容的目录，也不会迁移或覆盖任何旧库。

`--clone-copy <停写的旧库副本目录> --data-dir <已存在的空目录>` 使用 SQLite 自带备份接口创建另一个可写的隔离副本。它只复制数据库和索引，为目标生成新的隔离写入标记，不复制配置、凭据或记忆文件。不能指向稳定版数据目录、已有内容的目标或硬链接数据库。`scripts.smoke_native_clone_copy` 对照克隆前后的历史，验证新副本能写、源文件与配置不变。它不执行安装切换或数据库版本升级。

`scripts.smoke_native_window` 用临时合成库检查 Windows 采集的启停边界。实验参数 `--capture-process` 只接受明确放行的可执行文件名。它要求隔离写入标记，尊重旧配置的窗口开关和进程拒采列表，不读取标题、按键或剪贴板。冒烟核对标记、并发写入拒绝、暂停和恢复。真正的前台应用切换仍需在隔离 Windows 会话验收。

隐私判断已迁移暂停、密码控件、程序、标题与域名拒采规则，以及内置和自定义脱敏。仅收集程序名的实验入口会在写库和检索索引之前丢弃命中脱敏规则的名称。这个入口仍不会读取标题、域名或密码控件状态。启用的正则不受 Rust 支持时会拒绝启动采集，不会跳过规则；例如旧配置的环视和反向引用需要调整后才能启用。

手工报告的月历可只读，创建、编辑和删除需要显式 `--write-copy` 和隔离写入标记。`scripts.smoke_native_reports` 用临时合成库验证这些操作，并用旧版读取器复查报告和检索索引。

`POST /api/report/generate-llm` 支持隔离副本的手动非流式生成。要求 `--write-copy`、有效隔离写入标记和 `llm.enabled`；默认只允许回环 HTTP（`127.0.0.1` 或 `[::1]`）。Windows 下额外指定 `--allow-remote-model`，可使用设置中明确配置的 HTTPS 服务。使用系统证书与主机名验证，不允许外部明文 HTTP，不读取代理设置，不跟随重定向。只发送脱敏、限长的汇总投影；`detailed` 也不发送原始屏幕、按键、剪贴板、消息正文、会话正文或完整路径。成功才写入报告和索引；失败不保存，`save_prompt: true` 须改用设置页面保存模板。`scripts.smoke_native_model_report` 在本机假服务上验证调用边界、请求内容、失败行为和旧版读取。

React 的 `POST /api/report/generate-llm-stream` 复用同一组限制和脱敏投影。正常情况下按完整行推送生成内容；出现可能跨行匹配的凭据标签或启用了自定义脱敏时，改为完整脱敏后推送。未完整结束的上游响应不会保存；浏览器停止生成时会关闭上游连接。`scripts.smoke_native_model_report_stream --browser` 用本机假服务验证正文先显示、之后才保存，也覆盖断流和取消。

设置页的 `POST /api/llm/test` 要求可写副本，并与报告生成使用同样的模型连接规则。探针只发送固定的 `Reply with OK.`，不读取或写入任何历史、报告或应用状态。仅回显确认语 `OK` 和配置地址的协议、主机和端口，不回显配置路径、上游正文或凭据。`scripts.smoke_native_model_connectivity --browser` 验证设置页；`scripts.smoke_native_model_https` 验证免改系统证书库的不可信证书拒绝行为，Rust 测试另用单个测试客户端的专用根证书实测握手成功。

Windows 自动日报需要显式启动 `WorkTrace.exe --headless --write-copy --auto-daily-report --data-dir <隔离副本> --port 0`，不能与采集参数同用。仅在 `llm.enabled` 和 `llm.auto_daily_report_enabled` 均启用、模型配置合法且当地时间到达 `auto_daily_report_time` 时尝试；默认回环 HTTP，HTTPS 需额外启用 `--allow-remote-model`。调度只看当天；无有效工作或已有任一日报就跳过。生成成功后，报告、检索索引和旧版 `auto_daily_report_last_date`、`auto_daily_report_last_at`、`auto_daily_report_last_id` 在同一事务提交。失败可重试；同日已保存的自动日报不会因重启而重复生成。停机可取消尚未完成的请求，不承诺模型端只收到一次请求。`scripts.smoke_native_auto_report` 用本机假服务验证这些边界。

历史库已接入 AI 会话及对话轮次、消息、Git 和工作区文件事件三个读接口。`scripts.smoke_native_library` 用同一份合成历史对照旧版响应、顺序和分页错误。详情抽屉使用的 `/api/item-detail` 与 MCP 详情工具共用查询，保留旧版来源别名。数据来源采集不属于这些读接口。

`/api/timeline` 支持合并会话和原始明细、日期与来源筛选，原始详情不截断。`scripts.smoke_native_timeline --browser` 与旧版进行完整 JSON 对照，并用真实 Chromium 验证切换和筛选。MCP 的 `get_timeline` 共用数据查询，将详情截断到 300 个 Unicode 字符，并提示通过 `get_record_detail` 获取完整内容。`scripts.smoke_native_mcp_timeline` 用两种传输验证查询和截断契约。

`scripts.smoke_native_settings` 对照旧版设置默认值，并验证设置和引导状态能由旧版读取。设置写入与引导更新要求显式 `--write-copy`、有效隔离写入标记且未启用采集。配置只保存到副本，不热重载、不改变监听地址、不应用 Windows 自启或启动模型。旧版保留的初始化状态仍可读取；只读模式不会弹出无法保存的引导对话框。AI 来源列表使用同一配置读取器查询内置、自定义和历史已出现的来源，不扫描目录；自动发现尚未接入。

工作时间轴可读取旧库工作卡片、按项目和分类筛选。`--write-copy` 和隔离写入标记同时存在时，可以从现有 React 手动记录或显式删除卡片，记录和搜索索引一同提交或回滚。写入先脱敏，不调用模型或启动自动生成。`scripts.smoke_native_work_cards --browser` 检查旧版对照、故障回滚及真实浏览器的手记流程。

设置页与首次引导可显示当前回环地址，设置页还可复制带显式隔离数据目录的标准输入输出配置。飞书片段只显示凭据占位符；候选不扫描或写入本机客户端配置。调用一键接入接口会被拒绝；Python 稳定版的原有行为不变。

`POST /api/memory/write` 使用同一隔离写入许可，将日汇总导出到 `memories/YYYY-MM-DD.md`。创建手记成功后也会刷新当天日记忆。导出拒绝链接文件和链接目录，不改历史库；`scripts.smoke_native_daily_memory` 对照旧版 Markdown，并验证合法覆盖与写入隔离。

MCP `get_work_summary` 从同一份只读数据库快照汇总跨日有效时长、应用与站点、工作卡片、AI 会话、消息、Git 和文件活动；原始明细只在显式要求时返回。`scripts.smoke_native_work_summary` 对照两种 MCP 传输和旧版 Python 汇总。它只统计已保存记录，不启动采集、实时计时或模型。

`GET /api/summary` 复用这套汇总逻辑，兼容旧版日期范围、原始明细选项及响应字段。候选版的 `live_duration` 是未启用实时计时的占位状态，并非实时记录。`scripts.smoke_native_summary` 用隔离数据库对照 Python 接口，并确认读取不改写数据库。

MCP `generate_report_context` 保留旧版的日历日期范围、周报参考与三级指令优先级；同一次 MCP 会话中，更新隔离副本的配置后会读取新模板。周报上下文优先使用周报模板，`weekly_report` 动态提示词保持读取日报模板的旧版行为。`scripts.smoke_native_report_context` 用 MCP SDK 对照两种传输和旧版输出，只在探针自己的临时目录修改测试配置以验证重读。

`GET /api/report` 复用同一只读报告上下文，支持日报、周报、明确范围及详细度。报告预览返回原有 Markdown 草稿和模板字段，并报告当前是否允许生成；这个 GET 不调用模型或写入隔离副本。`scripts.smoke_native_report_preview` 与旧版 REST 对照完整响应。

设置页可在显式 `--write-copy` 的隔离副本按日期删除和按保留期限清理。日期删除保留手工卡片；保留期清理只处理旧版定义的原始记录。记录和索引在同一事务中删除，不对稳定版数据运行。`scripts.smoke_native_data_maintenance` 验证旧版删除计数、索引、权限拒绝和回滚。

### Git 提交采集

`WorkTrace.exe --import-git <本地仓库根目录> --data-dir <停写的隔离副本> --write-copy` 通过系统 Git 一次性读取当前 `HEAD` 最近 50 条匹配的提交，不启动服务、不联网、不发现其他仓库。仓库必须有独立且位于本地的 `.git` 目录；不导入链接工作树、共享对象、包含外部配置或需要延迟下载对象的仓库。

副本须已有隔离写入标记，并在 `config.json` 中明确设置 `collectors.git_commits.author_filter`（逗号分隔的 Git 作者过滤规则，`"*"` 表示全部作者）。缺省或空白会拒绝导入，不读取全局 Git 用户名。脱敏发生在写入前；事件按提交哈希去重，与搜索索引一同提交或回滚。`scripts.smoke_native_git_import` 用临时仓库和临时副本与旧版采集器对照验证。后台 Git 采集与工作区文件监听仍未由此命令接入。

### 手动导入 Codex 对话

`WorkTrace.exe --import-codex-jsonl <本地 rollout.jsonl> --data-dir <停写的隔离副本> --write-copy` 只读取所指定的单个未压缩 Codex 会话日志，要求其中有带会话 ID 的 `session_meta`。不扫描目录，不启动 Codex 或其他 Agent，不联网；暂不支持 `history.jsonl`、压缩、链接文件或其他日志格式。输入须小于或等于 32 MiB、每行不超过 4 MiB、最多 4096 轮，输入损坏或超限时不写入。

只保留可识别的用户和助手文本；跳过工具输出、推理、图片和带阶段标记的非最终助手消息。先脱敏再截断。重复导入同一会话不会产生新行；只有不冲突的追加或补齐末轮空回复可以更新，陈旧或有冲突的内容不覆盖已有历史。会话、轮次和全文搜索索引在同一事务中提交或回滚。`scripts.smoke_native_codex_import` 使用临时合成日志与旧版对照并验证保护行为；后台 AI 日志采集尚未接入。

后台采集需要显式 `--headless --port 0 --data-dir <隔离副本> --write-copy --watch-git <本地仓库根目录>`。它沿用作者过滤和脱敏要求，只定期读取指定仓库，重启不会重复插入已知提交。Git 与窗口共用暂停状态；读取期间发生过暂停的批次不写库，即使恢复后才完成。采集期间不允许改写设置，也不与候选版自动日报同时启用。`scripts.smoke_native_git_watch` 使用临时仓库验证实际写入、重复启动和暂停状态。工作区文件监听是独立功能。

`POST /api/control/sync` 只在可写隔离副本运行。目前可立即同步已启用的 Git 采集，并刷新当天的 Markdown 日记忆。未配置的来源不会被启动；暂停时 Git 跳过读取，后台轮询与手动同步共用一个工作进程和去重规则。`scripts.smoke_native_sync` 验证写入许可、暂停、重复同步及索引回读。

### 只读托盘

Windows 可用 `WorkTrace.exe --tray --data-dir <隔离目录> --port 0`。菜单提供打开本地控制台和退出，不自动打开浏览器，不启用采集、写入、自启或升级。`scripts.smoke_native_tray` 需在可用的 Explorer 桌面上运行，验证图标注册、回环监听、候选菜单退出和副本不变。旧版冻结程序的 `--tray`/`--headless` 会修复当前用户的自启项，即使测试数据目录已隔离，也只应在隔离 Windows 账户或持续集成环境执行旧版托盘打包冒烟。

### 便携候选打包

在编译 Windows Release 后，用 `.\scripts\package_native.ps1 -Exe native/target/release/WorkTrace.exe -OutputZip <尚不存在的ZIP路径>` 生成原生便携候选，并输出 SHA-256 摘要。父目录必须已存在。包内只有 `WorkTrace.exe`、启动说明和许可证，不包含数据库或配置；脚本不安装、不覆盖文件。`scripts.smoke_native_portable` 检查 ZIP 内容、解压后运行程序和拒绝覆盖行为。

### 离线暂存更新包

`WorkTrace.exe --stage-update <本地ZIP> --stage-dir <尚不存在的本机临时子目录> --expected-sha256 <64位十六进制摘要>` 校验和解包本地候选。它拒绝链接、归档目录越界、Windows 路径冲突、资源超限和损坏的内容，只在完整提取后写入 `staged.json`。匹配给定摘要不代表发布者认证。此命令不启动候选、不修改安装或用户数据，不实现安装切换和回退。

窗口标题目前仅通过测试替身核验闸门和存储：没有启用标题的生产入口，不读取真实焦点或标题。替身必须在标题读取前后证明窗口和焦点身份一致、会话未锁定、未发生暂停且明确不是密码控件；否则整条样本不写入。标题先匹配拒采规则，再脱敏后写入事件和全文索引，失败时一同回滚。现有 `--capture-process` 仍只采集进程名。

#### Windows 密码属性验证边界

合成测试只接受明确且受支持的 `VT_BOOL`：`VARIANT_TRUE`（`-1`）表示密码控件，`VARIANT_FALSE`（`0`）表示非密码。属性不受支持、查询失败、类型不符或布尔值非法均为未知，不能授权读取标题。

真实验证须先证明测试子进程绑定到新建的非交互窗口站与私有桌面，且不回退到宿主桌面。随后只对该进程创建并保持不激活的空白普通、密码 Edit 控件，在线程不拥有窗口的 COM 多线程单元（MTA）上用 `ElementFromHandle` 和 `GetCurrentPropertyValueEx(IsPassword, TRUE)` 读取属性；不查当前焦点，不读控件文本，不切换桌面。当前宿主以仅创建新窗口站的方式试验时返回 Win32 183（已有同名站），因此在创建控件及初始化 UI Automation 之前退出，未读取宿主前台或焦点。未保留可运行的实机夹具或新增依赖；当前结果不足以启用生产标题采集。后续需在受控 Windows 会话证明隔离后再验证。

### 隔离升级演练

`--init-update-lab <新建临时实验根> --baseline-zip <旧Rust包> --expected-sha256 <摘要> --data-copy <停写SQLite副本目录>` 只为演练创建旧槽位和探针库。`--switch-update-lab <实验根> --candidate-zip <可信新Rust包> --expected-sha256 <摘要> --expected-version <版本>` 重新验证后只启动本次测试进程，回环只读探针通过才提交切换。`--recover-update-lab <实验根>` 撤回中断且未提交的切换，不启动程序。演练不写 Windows 自启，不接管已安装程序，也不对真实用户数据库执行迁移。

`scripts.smoke_native_update_lab` 可用 `--baseline`、`--candidate` 指定两份真实便携包，否则用同一编译产物构造两个合成归档供持续集成执行。它验证成功、版本不符、探针超时、控制器退出后的恢复及旧槽位仍可读；Windows 子进程管理仅用于清理测试，不是网络或文件沙箱。

## 进度和交付条件

| 阶段 | 已接入或待实现 | 通过条件 |
| --- | --- | --- |
| 原生只读入口 | 内嵌控制台、旧库总览、检索和历史报告 | 与已提交的 R01 快照一致；真实浏览器显示合成卡片；旧库主文件字节未改变 |
| Windows 采集与持久化 | 实验性进程名采集和暂停已接入；完整窗口隐私与其余采集器待实现 | 合成系统操作能写入旧版可读的库；拒采内容不出现在库、日志或模型请求中 |
| 全量查询与生成 | REST、MCP 双传输、配置、卡片、报告与调度 | 现有 React 不改接口；历史与生成动作逐项通过旧版契约；重启不重复调度 |
| 便携交付 | 托盘、自启、更新、回退及完整资源基线 | 干净 Windows 实跑完整便携包；隔离旧库升级后可读写、失败可回退；与同功能基线对比 |

只读探针成功不等于全功能通过。完整 Windows 候选通过之前不切换稳定版。macOS Preview 单独验收。
