# flbot: установка на компьютер пользователя. Запускается из SETUP-PC.bat.
# Скачивает свежую версию проекта (если файл запущен не из папки самого проекта) и
# обновляет скачанную раньше копию, при необходимости ставит Python, затем библиотеки
# и браузер — и открывает окно входа на биржу.
# Секретов не требует: файл сессии шифруется открытым ключом бота из кода.
param(
    # Откуда качать проект, если этот сценарий запущен не из папки проекта.
    [string]$Repo = "jheujfgbe/flbot-bot"
)

$ErrorActionPreference = "Continue"
$ProgressPreference = "SilentlyContinue"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch {}

$MinVersion = [Version]"3.12"
$PythonUrl = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
$PythonExe = Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"

function Say($text) { Write-Host $text }
function Step($text) { Write-Host ""; Write-Host ">>> $text" -ForegroundColor Green }

function Python-Version($exe) {
    if (-not $exe -or -not (Test-Path $exe)) { return $null }
    try {
        $out = & $exe -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) { return [Version]("$out".Trim()) }
    } catch {}
    return $null
}

function Find-Python {
    foreach ($name in @("py", "python")) {
        $exe = $null
        if ($name -eq "py") {
            $out = & py -3 -c "import sys; print(sys.executable)" 2>$null
        } else {
            $out = & python -c "import sys; print(sys.executable)" 2>$null
        }
        if ($LASTEXITCODE -eq 0 -and $out) { $exe = "$out".Trim() }
        if ($exe -and (Python-Version $exe) -ge $MinVersion) { return $exe }
    }
    if ((Python-Version $PythonExe) -ge $MinVersion) { return $PythonExe }
    return $null
}

Say "===================================================="
Say "  flbot: установка на компьютер"
Say "  Нужен интернет. Займет 5-10 минут, потом все готово."
Say "===================================================="

# Файлы берём из папки, где лежит этот сценарий, если это сам проект (в нём есть .git),
# иначе — свежий архив с GitHub. Скачанная раньше копия обновляется при каждом запуске:
# иначе правки бота не доезжают до компьютера, где вход уже делали.
$Target = $PSScriptRoot
if (-not (Test-Path (Join-Path $Target ".git"))) {
    if (-not $Repo) { Say "Не знаю, откуда качать проект: запусти файл, который прислал бот."; exit 1 }
    if (-not (Test-Path (Join-Path $Target "flbot\login.py"))) {
        $Target = "C:\flbot"
        try {
            New-Item -ItemType Directory -Force -Path $Target | Out-Null
            $probe = Join-Path $Target "flbot-write-test.tmp"
            [IO.File]::WriteAllText($probe, "1")
            Remove-Item $probe -Force
        } catch {
            $Target = Join-Path $env:USERPROFILE "flbot"
            New-Item -ItemType Directory -Force -Path $Target | Out-Null
        }
    }
    Step "Скачиваю проект (свежую версию) в $Target ..."
    $zip = Join-Path $env:TEMP "flbot-setup.zip"
    $unpacked = Join-Path $env:TEMP "flbot-setup-unpacked"
    try {
        if (Test-Path $unpacked) { Remove-Item $unpacked -Recurse -Force }
        Invoke-WebRequest -UseBasicParsing "https://github.com/$Repo/archive/refs/heads/main.zip" -OutFile $zip
        Expand-Archive -Path $zip -DestinationPath $unpacked -Force
        $source = Get-ChildItem $unpacked -Directory | Select-Object -First 1
        Copy-Item -Path (Join-Path $source.FullName "*") -Destination $Target -Recurse -Force
    } catch {
        Say "Не получилось скачать проект: $($_.Exception.Message)"
        Say "Проверь интернет и запусти файл еще раз."
        exit 1
    }
}

$Python = Find-Python
if (-not $Python) {
    Step "Python не найден - ставлю с python.org (около минуты)..."
    $installer = Join-Path $env:TEMP "flbot-python-3.12.exe"
    try {
        Invoke-WebRequest -UseBasicParsing $PythonUrl -OutFile $installer
        Start-Process -FilePath $installer -ArgumentList "/quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1 Include_test=0 AssociateFiles=0 Shortcuts=0" -Wait
    } catch {
        Say "Установщик Python не запустился: $($_.Exception.Message)"
    }
    $Python = Find-Python
    if (-not $Python) {
        Say ""
        Say "Поставь Python сам - это пара кликов:"
        Say "  1. Открой https://www.python.org/downloads/"
        Say "  2. Скачай Python 3.12 или новее и запусти установщик."
        Say "  3. Отметь галочку Add python.exe to PATH и нажми Install Now."
        Say "  4. Запусти этот файл еще раз."
        exit 1
    }
}
Step "Python: $Python"

$Py = Join-Path $Target ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    Step "Готовлю окружение Python..."
    & $Python -m venv (Join-Path $Target ".venv")
    if (-not (Test-Path $Py)) { Say "Окружение не создалось. Запусти файл еще раз."; exit 1 }
}
Step "Ставлю библиотеки (2-4 минуты, только в первый раз)..."
& $Py -m pip install --disable-pip-version-check --quiet --retries 8 -r (Join-Path $Target "requirements.txt")
if ($LASTEXITCODE -ne 0) { Say "Библиотеки не поставились - скорее всего, сеть моргнула. Запусти файл еще раз."; exit 1 }

$HasBrowser = $false
foreach ($dir in @(${env:ProgramFiles(x86)}, $env:ProgramFiles, $env:LOCALAPPDATA)) {
    foreach ($rel in @("Microsoft\Edge\Application\msedge.exe", "Google\Chrome\Application\chrome.exe")) {
        if (Test-Path (Join-Path $dir $rel)) { $HasBrowser = $true }
    }
}
if (-not $HasBrowser) {
    Step "Ставлю браузер для входа (около 150 МБ, только в первый раз)..."
    & $Py -m playwright install chromium
    if ($LASTEXITCODE -ne 0) { Say "Браузер не скачался - проверь интернет и запусти файл еще раз."; exit 1 }
}

Say ""
Say "===================================================="
Say "  Установка готова. Папка бота: $Target"
Say "===================================================="
Set-Location $Target
& $Py -u -m flbot.login
