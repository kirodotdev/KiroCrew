# Windows side of the trial. Made-up files only.
$ErrorActionPreference = "Continue"
$PSNativeCommandUseErrorActionPreference = $false
$name = Split-Path $env:USERPROFILE -Leaf
$win = "/mnt/c/Users/$name"
function Box($code) {
  wsl -d $env:DISTRO -e env "PYTHONPATH=/home/tester/${code}:/home/tester/deps" python3 /mnt/c/trial/box.py $code $win @args 2>&1
}
python C:\trial\files.py $env:USERPROFILE
Get-ChildItem C:\Users -Force | Select-Object Name, LinkType | Out-String

"=== A. tiers"
Box base tiers
Box head tiers

"=== B. start time"
$crew = "$env:USERPROFILE\.kiro\crew"
Rename-Item "$env:USERPROFILE\.kiro" .kiro-aside
foreach ($i in 1, 2) { Box base time "no Crew data home"; Box head time "no Crew data home" }
"Crew data home made by a start: " + (Test-Path "$env:USERPROFILE\.kiro")
Get-ChildItem C:\Users -Force | ForEach-Object { "  " + $_.Name + " has .kiro: " + (Test-Path "$($_.FullName)\.kiro") }
Rename-Item "$env:USERPROFILE\.kiro-aside" .kiro
foreach ($i in 1, 2) { Box base time "a few Crew files"; Box head time "a few Crew files" }
$made = @()
foreach ($leaf in (python C:\trial\leaves.py)) {
  if (-not (Test-Path "$crew\$leaf")) { "{}" | Set-Content "$crew\$leaf"; $made += $leaf }
}
"files added for the full case: $($made.Count)"
foreach ($i in 1, 2) { Box base time "every Crew settings file"; Box head time "every Crew settings file" }
foreach ($leaf in $made) { Remove-Item -Force "$crew\$leaf" }

"=== D. Windows saves meanwhile"
python C:\trial\hold.py $env:DISTRO $name base 2>&1
python C:\trial\hold.py $env:DISTRO $name head 2>&1

"=== E. absent at the start"
Box base absent
Box head absent
$env:PYTHONPATH = "C:\trial\head\src"
$env:KIROCREW_HOME = "C:\trial\home-missing"
New-Item -ItemType Directory -Force $env:KIROCREW_HOME | Out-Null
python C:\trial\reads.py "no file" 2>&1
$env:KIROCREW_HOME = "C:\trial\home-created"
New-Item -ItemType Directory -Force $env:KIROCREW_HOME | Out-Null
Copy-Item "$crew\denied_commands.json" $env:KIROCREW_HOME
python C:\trial\reads.py "the created file" 2>&1
$env:PYTHONPATH = ""; $env:KIROCREW_HOME = ""
Get-ChildItem "$env:USERPROFILE\.kiro\crew" -Force | Select-Object Name, Length | Out-String

"=== F. daily use"
foreach ($leaf in ".aws\config", ".ssh\config", ".ssh\known_hosts", ".ssh\id_rsa") {
  Remove-Item -Force "$env:USERPROFILE\$leaf"
}
python C:\trial\files.py $env:USERPROFILE
wsl -d $env:DISTRO -e sh /mnt/c/trial/links.sh on $win
Box base daily
Box head daily
wsl -d $env:DISTRO -e sh /mnt/c/trial/links.sh off $win

"=== G. a profile that cannot be read, then no drive"
New-Item -ItemType Directory C:\Users\locked\.azure | Out-Null
icacls C:\Users\locked /deny "$($env:USERNAME):(OI)(CI)F" | Out-Null
wsl -d $env:DISTRO -e ls /mnt/c/Users/locked 2>&1
Box head start "an unreadable profile"
wsl -d $env:DISTRO -e cp /mnt/c/trial/box.py /mnt/c/trial/nodrive.sh /home/tester/
wsl -d $env:DISTRO -u root -e sh /home/tester/nodrive.sh $win 2>&1
exit 0
