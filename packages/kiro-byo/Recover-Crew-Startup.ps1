# Emergency recovery for a pre-0.4.11 BYO startup hook.
# This ONLY disables BYO's verified legacy .pth import; it does not modify
# KiroCrew source, models, sessions, user settings, or other Python hooks.
param([string]$SitePackages = "")
$ErrorActionPreference = "Stop"
if ([string]::IsNullOrWhiteSpace($SitePackages)) {
    Add-Type -AssemblyName System.Windows.Forms
    $dialog = New-Object System.Windows.Forms.OpenFileDialog
    $dialog.Title = "选择 KiroCrew Python 中的 kiro_byo_bootstrap.pth"
    $dialog.FileName = "kiro_byo_bootstrap.pth"
    $dialog.Filter = "Legacy BYO bootstrap (kiro_byo_bootstrap.pth)|kiro_byo_bootstrap.pth"
    if ($dialog.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { return }
    $target = $dialog.FileName
} else {
    $target = Join-Path $SitePackages "kiro_byo_bootstrap.pth"
}
if (-not (Test-Path -LiteralPath $target -PathType Leaf)) {
    throw "未发现旧版 BYO 启动钩子；没有修改任何文件：$target"
}
$file = Get-Item -LiteralPath $target -Force
if ($file.Name -cne "kiro_byo_bootstrap.pth" -or
    ($file.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
    throw "路径不是受支持的 BYO 钩子或存在符号链接；已拒绝修改。"
}
$content = [System.IO.File]::ReadAllText($file.FullName, [System.Text.Encoding]::ASCII).Replace("`r`n", "`n")
if ($content -cne "import kiro_byo.bootstrap_patch`n") {
    throw "钩子内容不属于 BYO 已知旧版本；已拒绝修改。"
}
$backupName = "kiro_byo_bootstrap.disabled." + (Get-Date -Format "yyyyMMddHHmmss")
Rename-Item -LiteralPath $file.FullName -NewName $backupName -ErrorAction Stop
Write-Host "已暂时禁用旧版 BYO 全局启动钩子。" -ForegroundColor Green
Write-Host "备份位置：$(Join-Path $file.DirectoryName $backupName)"
Write-Host "请彻底退出再启动 KiroCrew。若仍无法启动，可能存在其他问题；不要删除 Crew 数据目录。"
