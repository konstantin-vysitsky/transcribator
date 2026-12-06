# Запуск или перезапуск транскрибатора (диктовка в трее, клавиша F7).
# Вызывается ярлыком с рабочего стола. Если диктовка уже запущена — старая копия
# закрывается и поднимается новая, поэтому «нажал ярлык» всегда даёт живой трей.
chcp 65001 > $null
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}

$root = Split-Path -Parent $PSCommandPath
$pyw  = Join-Path $root '.venv\Scripts\pythonw.exe'
$spawn = Join-Path $root 'spawn_tray.py'

function Get-DictationProcess {
    Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine -match 'dictation\.main' }
}

Write-Host ''
Write-Host '  Транскрибатор (диктовка, F7)' -ForegroundColor Cyan

if (-not (Test-Path $pyw))   { Write-Host '  ОШИБКА: нет .venv\Scripts\pythonw.exe' -ForegroundColor Red; Start-Sleep 8; exit 1 }
if (-not (Test-Path $spawn))  { Write-Host '  ОШИБКА: нет spawn_tray.py' -ForegroundColor Red; Start-Sleep 8; exit 1 }

$old = @(Get-DictationProcess)
if ($old.Count -gt 0) {
    Write-Host "  Останавливаю прежний экземпляр (pid $($old.ProcessId -join ', '))..." -ForegroundColor DarkGray
    $old | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    $deadline = (Get-Date).AddSeconds(15)
    while ((Get-DictationProcess) -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 300 }
}

Start-Process -FilePath $pyw -ArgumentList ('"' + $spawn + '"') -WorkingDirectory $root -WindowStyle Hidden

# Запуск не мгновенный: spawn_tray поднимает python -m dictation.main и грузит
# модель. Ждём появления процесса, а не «нажал и поверил».
$new = @()
$deadline = (Get-Date).AddSeconds(45)
while ((Get-Date) -lt $deadline) {
    $new = @(Get-DictationProcess)
    if ($new.Count -gt 0) { break }
    Start-Sleep -Milliseconds 500
}

Write-Host ''
if ($new.Count -eq 0) {
    Write-Host '  НЕ ЗАПУСТИЛСЯ. Смотри журнал: dictation.log и dictation-stderr.log' -ForegroundColor Red
    Start-Sleep 12
    exit 1
}

Write-Host "  Работает, pid $($new.ProcessId -join ', ')." -ForegroundColor Green
Write-Host '  Модель грузится ~15 секунд, после этого клавиша F7 снова диктует.' -ForegroundColor DarkGray
Write-Host ''
Write-Host '  Окно закроется через 5 секунд.' -ForegroundColor DarkGray
Start-Sleep -Seconds 5