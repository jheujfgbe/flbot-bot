@echo off
setlocal
title flbot setup
cd /d "%~dp0"

rem Already inside the project folder: the installer sits right here.
if exist "%~dp0SETUP-PC.ps1" goto local

echo Downloading the flbot installer...
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { $ProgressPreference = 'SilentlyContinue'; Invoke-WebRequest -UseBasicParsing 'https://raw.githubusercontent.com/jheujfgbe/flbot-bot/main/SETUP-PC.ps1' -OutFile (Join-Path $env:TEMP 'flbot-setup.ps1') } catch { Write-Host 'Download failed. Check the internet connection and run this file again.'; exit 1 }"
if errorlevel 1 goto done
powershell -NoProfile -ExecutionPolicy Bypass -File "%TEMP%\flbot-setup.ps1" -Repo "jheujfgbe/flbot-bot"
goto done

:local
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0SETUP-PC.ps1"
goto done

:done
echo.
pause
