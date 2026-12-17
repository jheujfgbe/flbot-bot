@echo off
setlocal enabledelayedexpansion
title flbot - upload to GitHub
cd /d "%~dp0"

echo ================================================
echo   flbot: upload project to your GitHub repo
echo   Full steps: DEPLOY_TO_SERVER.md
echo ================================================
echo.

where git >nul 2>nul
if errorlevel 1 goto no_git

git config user.name >nul 2>nul
if errorlevel 1 git config user.name "flbot"
git config user.email >nul 2>nul
if errorlevel 1 git config user.email "flbot@local"

set "FIRST=0"
if exist .git goto already_init

echo First run: initializing repository...
git init
git branch -M main
set /p REPO_URL=Paste your repo URL like https://github.com/NICK/flbot-bot.git: 
if "!REPO_URL!"=="" goto bad_url
git remote add origin !REPO_URL!
set "FIRST=1"
goto after_init

:bad_url
echo [ERROR] Empty URL. Run again and paste the URL.
pause
exit /b 1

:no_git
echo [ERROR] git not found. Install Git for Windows: https://git-scm.com/download/win
pause
exit /b 1

:already_init
echo Repository already initialized.
:after_init

echo The repository is public: only the code goes there. The database, session files
echo and browser profiles never leave this computer.
echo.
echo Adding files...
git add .gitattributes .gitignore README.md DEPLOY_TO_SERVER.md flbot config probes tests .github requirements.txt pyproject.toml .env.example 2>nul
git add "*.bat" "*.ps1" "*.command" 2>nul

git commit -m "flbot update %date% %time%" >nul 2>nul
if errorlevel 1 echo Note: nothing new to commit, pushing current state.

if "!FIRST!"=="1" goto push

echo Taking the latest version from the server first...
git pull --rebase origin main >nul 2>nul
if errorlevel 1 goto diverged

:push
echo.
echo Pushing... If asked: login = your GitHub nick, password = token ghp_...
git push -u origin main
if errorlevel 1 goto push_fail

echo.
echo ================================================
echo   DONE. The server switches to the new version
echo   by itself within ~5 minutes - nothing to
echo   press on GitHub.
echo ================================================
pause
exit /b 0

:diverged
echo.
echo [ERROR] The server changed something that was also changed here. Nothing is lost.
echo         Paste the lines below to your assistant:
echo.
git status --short
pause
exit /b 1

:push_fail
echo.
echo [ERROR] Push failed. Check repo URL and token. Steps: DEPLOY_TO_SERVER.md
pause
exit /b 1
