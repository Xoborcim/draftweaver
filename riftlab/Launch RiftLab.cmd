@echo off
setlocal
cd /d "%~dp0"
if not exist "dist\main.cjs" (
  echo Follow the one-time setup in RiftLab's README before launching.
  pause
  exit /b 1
)
if not exist "node_modules\electron\dist\electron.exe" (
  echo Install the desktop dependencies before launching.
  pause
  exit /b 1
)
start "" "node_modules\electron\dist\electron.exe" .
