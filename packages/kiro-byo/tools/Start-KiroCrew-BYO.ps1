<# 从安装目录运行 BYO 启动脚本：先 doctor，再正常关闭旧 Crew，最后进程级切换。 #>
[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
& (Join-Path $PSScriptRoot 'Switch-KiroCrew-Engine.ps1') -Target byo
if (-not $?) { throw 'BYO 启动失败。' }
