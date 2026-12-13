<# 从安装目录运行官方启动脚本：不向 Crew 注入 BYO 环境；运行中提示正常关开。 #>
[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
& (Join-Path $PSScriptRoot 'Switch-KiroCrew-Engine.ps1') -Target official
if (-not $?) { throw '官方 KiroCrew 启动失败。' }
