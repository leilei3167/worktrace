# 用 AI 迭代 WorkTrace 控制台

## 确认任务与数据

把下面的任务单交给实现者。每次只填写一条用户路径。

```text
用户在什么场景打开哪一页？
第一屏要看见什么？主操作成功后有什么证据？
哪些输入不能丢失？取消、重试、断网时各回到哪里？
列出真实 API 响应中的字段和空值。指出组件、路由和数据的唯一负责人。
先写一项失败的行为测试。给出失败原因，再改实现。不得改用真实用户资料。
```

先读 [设计规范](../DESIGN.md) 和 `frontend/src/shared.ts`。只在页面目录中实现业务逻辑。共享导航在 `Shell.tsx`，入口在 `main.tsx`。颜色在 `theme.css`。用本地 Lucide 图标和 Radix 交互组件。`ui/button.tsx` 按 shadcn/ui 的 New York 按钮适配项目样式。

## 预览真实布局

按 README 安装 Python 环境。用 PowerShell 在仓库根目录运行以下命令。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_ui.ps1
.\.venv\Scripts\python.exe scripts\preview_ui.py
```

打开 `http://127.0.0.1:18798/`。今天有模拟应用、长标题、手动卡片和历史报告。选 2020 年 1 月 1 日检查空态。加 `--onboarding` 检查首次引导。预览不启动采集器，拒绝写主机配置、同步和外部调用。用组件测试模拟模型流式输出和更新，不要填写真实凭据。

需要热更新时保留预览进程。在另一终端运行 `npm.cmd --prefix frontend run dev`。打开 Vite 输出的 `/static/ui/` 地址。它将 API 请求代理到 18798。完成后用 Ctrl+C 停止两个进程。

## 验证与交接

首次运行浏览器测试前安装 Chromium。

```powershell
Push-Location frontend
npx.cmd playwright install chromium
Pop-Location
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\check.ps1
```

完整检查会重新构建，执行组件测试、设计规则、后端回归和 Playwright。浏览器测试独占 18798 端口并校验隔离响应头。查看 `frontend/test-results/` 中两个尺寸的截图。测试失败时保留的 `trace.zip` 可在 `frontend/` 用 `npx.cmd playwright show-trace <路径>` 打开。

让另一位评审者按 DESIGN.md 的任务独立操作。不要把实现者的结论当作证据。记录问题、修复提交和复测结果，格式见 [决策记录](ui-decisions.tsv)。发现相同布局缺陷时增加几何断言。颜色与变量问题写进 `scripts/ui_guard.py`。浏览器检查不替代 EXE 冒烟测试。

## 复制到另一个仓库

保留任务单、两种窗口尺寸、独立评审与缺陷分级。替换设计规范中的产品任务、主题变量、模拟数据入口和可观察结果。先让新项目的测试拒绝连接生产服务，再开放写操作。不要复制 WorkTrace 的个人数据或数据库。
