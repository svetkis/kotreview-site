# kotreview-sync: TG -> сайт -> push -> VK (Windows Task Scheduler).
# Запуск:  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\sync-site-vk.ps1
$ErrorActionPreference = 'Continue'
Set-Location 'D:\Repos\kotreview-site'

$log = Join-Path $PSScriptRoot 'sync-site-vk.log'
if ((Test-Path $log) -and (Get-Item $log).Length -gt 1MB) { Move-Item -Force $log ($log + '.old') }
$env:PYTHONIOENCODING = "utf-8"
$OutputEncoding = [Text.Encoding]::UTF8

$pyVenv = 'D:\Repos\face-trader\.venv\Scripts\python.exe'
$pySys  = 'C:\Users\Svetlana\AppData\Local\Programs\Python\Python312\python.exe'
$git    = 'C:\Program Files\Git\cmd\git.exe'

function Run($exe, [string[]]$args_) {
  # Запуск exe и запись UTF-8 в лог (PS 5 читает поток в OEM-кодировке, поэтому пишем сами)
  $psi = New-Object System.Diagnostics.ProcessStartInfo
  $psi.FileName = $exe
  $psi.Arguments = ($args_ | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }) -join ' '
  $psi.UseShellExecute = $false
  $psi.RedirectStandardOutput = $true
  $psi.RedirectStandardError = $true
  $psi.StandardOutputEncoding = [Text.Encoding]::UTF8
  $psi.StandardErrorEncoding = [Text.Encoding]::UTF8
  $psi.WorkingDirectory = Split-Path $PSScriptRoot -Parent
  $p = [System.Diagnostics.Process]::Start($psi)
  $out = $p.StandardOutput.ReadToEnd()
  $err = $p.StandardError.ReadToEnd()
  $p.WaitForExit()
  $text = $out + $err
  if ($text.Trim()) { [IO.File]::AppendAllText($log, $text, [Text.Encoding]::UTF8) }
}

[IO.File]::AppendAllText($log, "===== $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') =====`r`n", [Text.Encoding]::UTF8)

# 1. Импорт новых постов из TG (Telethon-сессия, только чтение)
Run $pyVenv @('scripts\import-tg-posts.py')

# 2. Коммит и push, если появились новые посты или картинки
$changed = & $git status --porcelain -- src/content/posts public/images/posts
if ($changed) {
  Run $git @('add', 'src/content/posts', 'public/images/posts')
  Run $git @('commit', '-m', 'Auto-import from Telegram')
  Run $git @('push', 'origin', 'main')
}

# 3. Кросспост в VK (системный python: в venv нет requests)
Run $pySys @('scripts\post-to-vk.py', '--limit', '10')

[IO.File]::AppendAllText($log, "===== done =====`r`n", [Text.Encoding]::UTF8)
