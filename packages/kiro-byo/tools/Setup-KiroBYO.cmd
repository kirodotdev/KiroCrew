@echo off
chcp 65001 >nul
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Setup-KiroBYO.ps1" %*
if errorlevel 1 (
  echo.
  echo BYO 设置未完成。请查看上方的中文提示。
  pause
  exit /b 1
)
echo.
echo BYO 启动配置已完成，没有创建桌面图标；Windows RC1 实机验证仍待进行。
pause
