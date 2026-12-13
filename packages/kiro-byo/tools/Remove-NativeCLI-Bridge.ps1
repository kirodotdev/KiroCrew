<#
.SYNOPSIS
  Opt-in removal of only BYO's native CLI path pointer (NOT BYO user data).
.DESCRIPTION
  Safe cleanup after closing KiroCrew. Does not touch Crew installation,
  provider credentials, model catalogues, Agent specs, or other BYO files.
#>
[CmdletBinding(SupportsShouldProcess=$true, ConfirmImpact='Medium')]
param()
$ErrorActionPreference='Stop'
if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required' }
$file = Join-Path $env:LOCALAPPDATA 'KiroBYO\native-cli.json'
if (Test-Path -LiteralPath $file -PathType Leaf) {
  if ($PSCmdlet.ShouldProcess($file, 'Remove path-only CLI pointer')) {
    Remove-Item -LiteralPath $file -Force
    Write-Host 'BYO native CLI pointer removed. User data and KiroCrew installation untouched.'
  }
} else {
  Write-Host 'No BYO native CLI pointer to remove.'
}
