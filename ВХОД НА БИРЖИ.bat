@echo off
chcp 65001 >nul
title flbot - exchange login
cd /d "%~dp0"

echo ================================================
echo   flbot: sign in to freelance exchanges
echo   Opens a browser window - sign in as usual.
echo   The bot itself does not need to run.
echo ================================================
echo.

if not exist .venv\Scripts\python.exe goto no_venv

.venv\Scripts\python.exe -u -m flbot.login %*
echo.
pause
exit /b 0

:no_venv
echo [ERROR] Python environment is not ready on this PC.
echo         Run SETUP-PC.bat first - it takes a few minutes.
pause
exit /b 1
