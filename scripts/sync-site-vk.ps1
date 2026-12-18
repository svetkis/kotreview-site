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

function Invoke-Quiet($exe, [string[]]$args_) {
  # Запуск exe, возврат UTF-8-текста вывода (PS 5 читал бы поток в OEM-кодировке — декодируем сами)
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
  return ($out + $err)
}

# Пустой прогон (ничего нового) — одна строка в лог; подробный вывод — только когда что-то произошло.
$detail = New-Object System.Text.StringBuilder
$logThisRun = $false
function Note([string]$text) {
  if ($text.Trim()) { [void]$script:detail.Append($text); $script:logThisRun = $true }
}

# 1. Импорт новых постов из TG (Telethon-сессия, только чтение)
$imp = Invoke-Quiet $pyVenv @('scripts\import-tg-posts.py')
if ($imp -match 'создано [1-9]' -or $imp -match 'Traceback' -or $imp -match '! ') { Note $imp }

# 2. Коммит и push, если появились новые посты или картинки
$changed = & $git status --porcelain -- src/content/posts public/images/posts
if ($changed) {
  Note (Invoke-Quiet $git @('add', 'src/content/posts', 'public/images/posts'))
  Note (Invoke-Quiet $git @('commit', '-m', 'Auto-import from Telegram'))
  Note (Invoke-Quiet $git @('push', 'origin', 'main'))
}

# 3. Кросспост в VK (системный python: в venv нет requests)
$vk = Invoke-Quiet $pySys @('scripts\post-to-vk.py', '--limit', '10')
if ($vk -match 'отправлено [1-9]' -or $vk -match 'Traceback' -or $vk -match '✗') { Note $vk }

$now = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
if ($logThisRun) {
  [IO.File]::AppendAllText($log, "===== $now =====`r`n$($detail.ToString())===== done =====`r`n", [Text.Encoding]::UTF8)
} else {
  [IO.File]::AppendAllText($log, "$now ok`r`n", [Text.Encoding]::UTF8)
}
