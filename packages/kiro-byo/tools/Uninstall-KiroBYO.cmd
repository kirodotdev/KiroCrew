@echo off
chcp 65001 >nul
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Uninstall-KiroBYO.ps1" %*
if errorlevel 1 (
  echo.
  echo BYO 启动桥卸载未完成。请查看上方错误提示。
  pause
  exit /b 1
)
echo.
echo BYO 启动桥清理完成，用户数据已保留。
pause
