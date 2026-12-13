@echo off
chcp 65001 >nul
setlocal EnableExtensions
set "TARGET="
echo.
echo ===== KiroCrew 引擎切换（零补丁） =====
echo 1. 启动 BYO 引擎
echo 2. 启动官方 KiroCrew（不注入 BYO 环境）
echo 0. 取消
echo.
choice /C 120 /N /M "选择 1 / 2 / 0: "
if errorlevel 255 (
  echo 无法读取菜单选项，已取消。
  pause
  exit /b 1
)
if errorlevel 3 exit /b 0
if errorlevel 2 set "TARGET=official"
if errorlevel 1 if not defined TARGET set "TARGET=byo"
if not defined TARGET exit /b 1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Switch-KiroCrew-Engine.ps1" -Target %TARGET%
if errorlevel 1 (
  echo.
  echo 切换未完成。请查看上方提示；不会强制关闭 Crew 或 Gateway。
  pause
  exit /b 1
)
echo.
echo 已请求启动目标引擎；真实 ACP 会话仍需在 KiroCrew 中核实。
pause
