# Pulls the server's daily backups (scripts/server/backup.sh) to this PC, so a copy survives
# the loss of the server. Keeps the last 30 days locally.
# Run by hand or daily via Task Scheduler:
#   schtasks /Create /SC DAILY /ST 10:00 /TN "ai-office backup" /TR "pwsh -NoProfile -File C:\Users\User\Ai-office\scripts\server\pull_backup.ps1"
param(
    [string]$Server = $env:AIOFFICE_SERVER,          # e.g. ubuntu@1.2.3.4
    [string]$Key = "$HOME\.ssh\aioffice_vps",
    [string]$Dest = "$HOME\Backups\ai-office",
    [int]$KeepDays = 30
)
$ErrorActionPreference = "Stop"
if (-not $Server) { throw "set -Server ubuntu@<ip> or the AIOFFICE_SERVER environment variable" }
if ($Server -notmatch "@") { $Server = "ubuntu@$Server" }
New-Item -ItemType Directory -Force $Dest | Out-Null

# Newest db + files archive only (they are full copies, not increments).
$list = ssh -i $Key -o BatchMode=yes $Server "ls -1t ~/backups/db_*.sql.gz | head -1; ls -1t ~/backups/files_*.tar.gz | head -1"
foreach ($remote in $list) {
    $name = Split-Path $remote -Leaf
    if (Test-Path (Join-Path $Dest $name)) { continue }
    scp -i $Key -o BatchMode=yes "${Server}:$remote" (Join-Path $Dest $name)
    Write-Output "pulled $name"
}

Get-ChildItem $Dest -File | Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-$KeepDays) } | Remove-Item -Confirm:$false
$latest = Get-ChildItem $Dest -Filter "db_*.sql.gz" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $latest -or $latest.LastWriteTime -lt (Get-Date).AddDays(-2)) {
    Write-Warning "newest database backup is older than 2 days - check the server cron"
}
