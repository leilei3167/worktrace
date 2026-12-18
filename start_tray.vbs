Option Explicit

Dim fso, shell, scriptDir, pythonwExe, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
pythonwExe = fso.BuildPath(scriptDir, ".venv\Scripts\pythonw.exe")

If Not fso.FileExists(pythonwExe) Then
    MsgBox "未找到 .venv\Scripts\pythonw.exe，请先创建虚拟环境并安装依赖。", vbExclamation, "WorkTrace"
    WScript.Quit 1
End If

shell.CurrentDirectory = scriptDir
cmd = """" & pythonwExe & """ -m worktrace.main --tray"
shell.Run cmd, 0, False
