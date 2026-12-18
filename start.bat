@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ==================================================
echo   WorkTrace 本地工作记录与 MCP 服务（控制台模式）
echo   Web 控制台与 /mcp 端点即将启动...
echo ==================================================

if not exist ".venv\Scripts\python.exe" (
    echo [错误] 未找到 .venv\Scripts\python.exe，请先创建虚拟环境并安装依赖。
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -m worktrace.main --headless --open-browser %*
endlocal
