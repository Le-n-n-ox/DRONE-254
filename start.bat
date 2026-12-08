@echo off
title DRONE 254
cd /d "%~dp0"

where node >nul 2>nul
if errorlevel 1 (
  echo Node.js is not installed. Download it from https://nodejs.org then run this again.
  pause
  exit /b
)

rem Already running? Just open the game and quit.
curl -s -o nul http://127.0.0.1:2540/api/status
if not errorlevel 1 (
  start "" http://127.0.0.1:2540
  exit /b
)

rem Open the game ONCE, after the server has had time to start.
start "" /b cmd /c "timeout /t 2 /nobreak >nul & start "" http://127.0.0.1:2540"

echo Starting DRONE 254... (keep this window open while you play)
echo Voices are pre-downloaded in the background on first run.
node server.js
pause
