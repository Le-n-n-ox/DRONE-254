@echo off
setlocal
title DRONE 254
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo Python 3.12 or newer is required.
  echo Download it from https://www.python.org/downloads/ and run this again.
  pause
  exit /b 1
)

where node >nul 2>nul
if errorlevel 1 (
  echo Node.js 20 or newer is required.
  echo Download it from https://nodejs.org/ and run this again.
  pause
  exit /b 1
)

rem If the server is already running, just open the game and quit.
curl -s -o nul -m 2 http://127.0.0.1:2540/api/status
if not errorlevel 1 (
  start "" http://127.0.0.1:2540
  exit /b 0
)

if not exist "backend\.venv\Scripts\python.exe" (
  echo Creating backend\.venv ...
  python -m venv backend\.venv
  if errorlevel 1 (
    echo Could not create the virtual environment.
    pause
    exit /b 1
  )
)

rem Install Python dependencies when backend\requirements.txt changes.
set "REQ=backend\requirements.txt"
set "STAMP=backend\.requirements.stamp"
set "HASH="
for /f "skip=1" %%h in ('certutil -hashfile "%REQ%" MD5 2^>nul') do if not defined HASH set "HASH=%%h"
set "OLD="
if exist "%STAMP%" for /f "usebackq delims=" %%o in ("%STAMP%") do set "OLD=%%o"
if not "%HASH%"=="%OLD%" (
  echo Installing Python dependencies ...
  "backend\.venv\Scripts\python.exe" -m pip --version >nul 2>nul
  if errorlevel 1 "backend\.venv\Scripts\python.exe" -m ensurepip --upgrade
  "backend\.venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r "%REQ%"
  if errorlevel 1 (
    echo pip install failed. Check your network and try again.
    pause
    exit /b 1
  )
 > "%STAMP%" echo %HASH%
)

rem Rebuild the frontend when its sources are newer than the build.
set "NEEDS_BUILD="
if not exist "frontend\dist\index.html" set "NEEDS_BUILD=1"
if not exist "frontend\dist\pay.html" set "NEEDS_BUILD=1"
if not defined NEEDS_BUILD (
  node -e "const fs=require('fs');const d=fs.statSync('frontend/dist/index.html').mtime;const walk=dir=>fs.readdirSync(dir,{withFileTypes:true}).flatMap(e=>e.isDirectory()?walk(dir+'/'+e.name):[dir+'/'+e.name]);const files=[...walk('frontend/src'),'frontend/vite.config.ts','frontend/package.json'];if(files.some(f=>fs.statSync(f).mtime>d))process.exit(1)"
  if errorlevel 1 set "NEEDS_BUILD=1"
)
if defined NEEDS_BUILD (
  echo Building the frontend ...
  pushd "frontend"
  if not exist "node_modules" (
    call npm install
    if errorlevel 1 (
      popd
      echo npm install failed.
      pause
      exit /b 1
    )
  )
  call npm run build
  if errorlevel 1 (
    popd
    echo Frontend build failed.
    pause
    exit /b 1
  )
  popd
)

echo Starting DRONE 254 on http://127.0.0.1:2540 ...
start "" /b cmd /c "timeout /t 2 /nobreak >nul & start "" http://127.0.0.1:2540"
pushd "backend"
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 2540
popd
pause



