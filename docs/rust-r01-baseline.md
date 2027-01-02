# Rust 迁移 R01 行为基线

## 复跑行为对照

基准是 `v0.3.1`，对应提交 `bd6a45a`。[参考快照](../tests/fixtures/r01-v0.3.1.json)来自实际运行，内容全部是合成数据。用 Python 3.12 在仓库根目录运行。先构建 React 控制台，再对照参考快照。输出路径必须不存在。

```powershell
New-Item -ItemType Directory -Path .scratch -Force | Out-Null
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_ui.ps1
.\.venv\Scripts\python.exe -X utf8 -m scripts.r01_contract --expect tests\fixtures\r01-v0.3.1.json --output .scratch\r01-source.json
```

从 [v0.3.1 发布页](https://github.com/leilei3167/worktrace/releases/tag/v0.3.1) 下载便携 ZIP 和 `SHA256SUMS.txt`。用 `Get-FileHash -Algorithm SHA256` 核对 ZIP，再解压到独立目录。下面的命令假设 `WorkTrace.exe` 在 `.scratch\r01-release` 下。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m scripts.r01_contract --exe .scratch\r01-release\WorkTrace.exe --expect tests\fixtures\r01-v0.3.1.json --output .scratch\r01-portable-stdio.json
```

`--exe` 只替换模型上下文协议（MCP）的标准输入输出进程。两次运行的 HTTP 都使用源码服务。工具创建临时数据库，使用两份合成数据副本。HTTP 服务只监听系统分配的回环端口，不启动采集器。不要把实际工作库作为探针输入。

快照保留固定日期的总览、查询结果和历史报告，并检查源码 HTTP 与标准输入输出的 MCP 工具列表和历史日报内容。数组按接口返回顺序比较。报告写入时刻不参与对照。服务关闭后重新打开 SQLite，运行 `PRAGMA quick_check` 并核对日报内容。报告流只覆盖未配置模型时的错误事件，未覆盖生成成功与部分流式输出。

## 已核对的发布包

在 Windows 11 64 位版本 26100 上核对了正式发布 ZIP。SHA-256 与发布清单一致。完整 ZIP 为 113,473,922 字节，解压后的文件总计 258,773,086 字节。两项都是完整便携包的体积，不代表相同功能下的 Rust 对比，也不是资源消耗数据。

## 尚未完成的 R01 验收

- 便携程序的控制台和 MCP HTTP 必须在隔离 Windows 账户复跑。`v0.3.1` 的 `--headless` 和 `--tray` 都可能修复当前账户的 WorkTrace 自启注册，即使另设了数据目录。验证机已有自启项，本次不启动这两种模式。
- 增加模拟本地模型的成功报告流，核对事件顺序、正文与保存，并检查脱敏后内容进入模型请求。
- 冻结完整资源基线。采集开关、采样周期、工作日数据、电源方案和预热方式固定后，记录空闲及活跃的原始数据。Windows 进程树内存使用私有工作集，不用私有提交量代替。没有有效采集结果的运行不计入基线。

这些项目没有通过前，R01 不算完成，不启动 R02 或 R03。
