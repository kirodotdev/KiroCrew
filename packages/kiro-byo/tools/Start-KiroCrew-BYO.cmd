@echo off
chcp 65001 >nul
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-KiroCrew-BYO.ps1"
if errorlevel 1 (
  echo.
  echo BYO 启动或安全切换未完成。请查看上方错误，不要强制结束 KiroCrew 进程。
  pause
  exit /b 1
)
endlocal
