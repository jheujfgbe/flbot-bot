@echo off
chcp 65001 >nul
title flbot - Telegram bot
cd /d "%~dp0"

echo Starting bot...
echo KEEP THIS WINDOW OPEN - the bot works while the window is open.
echo Stop: close this window or press Ctrl+C.
echo.
echo If the bot already runs on the server, this copy closes by itself.
echo To sign in to an exchange you do not need the bot: use the exchange login .bat file.
echo.
.venv\Scripts\python.exe -u -m flbot
echo.
echo Bot stopped.
pause
