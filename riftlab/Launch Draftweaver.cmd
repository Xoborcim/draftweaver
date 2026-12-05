@echo off
setlocal
cd /d "%~dp0"
if not exist "node_modules\electron\dist\electron.exe" (
  echo Installing Draftweaver's desktop components ^(one time^)...
  call npm ci || (echo Could not install the desktop components. Is Node.js installed? & pause & exit /b 1)
  if not exist "node_modules\electron\dist\electron.exe" call node node_modules\electron\install.js
)
if not exist "dist\main.cjs" (
  echo Preparing Draftweaver ^(one time^)...
  call npm run build || (echo Could not prepare Draftweaver. & pause & exit /b 1)
)
start "" "node_modules\electron\dist\electron.exe" .
