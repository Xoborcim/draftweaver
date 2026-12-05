@echo off
setlocal
cd /d "%~dp0"
echo.
echo  Draftweaver setup (one time; takes a few minutes)
echo  ------------------------------------------------
where py >nul 2>nul || (echo  Python 3.11 or newer is required: install it from https://www.python.org/downloads/ and run this again. & pause & exit /b 1)
where npm >nul 2>nul || (echo  Node.js 22 LTS or newer is required: install it from https://nodejs.org/ and run this again. & pause & exit /b 1)
if not exist ".venv\Scripts\python.exe" (
  echo  [1/4] Creating the Python environment...
  py -3 -m venv .venv || (echo  Could not create the Python environment. & pause & exit /b 1)
)
echo  [2/4] Installing Python components...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -e . || (echo  Could not install the Python components. & pause & exit /b 1)
cd riftlab
echo  [3/4] Installing desktop components...
call npm ci --no-audit --no-fund --loglevel=error || (echo  Could not install the desktop components. & pause & exit /b 1)
rem Newer npm versions may skip Electron's own download step; run it explicitly (checksums verified by Electron).
if not exist "node_modules\electron\dist\electron.exe" call node node_modules\electron\install.js || (echo  Could not download the Electron runtime. & pause & exit /b 1)
echo  [4/4] Preparing the app...
call npm run build >nul || (echo  Could not prepare the app. & pause & exit /b 1)
if not exist "node_modules\electron\dist\electron.exe" (echo  Setup is incomplete: the Electron runtime is missing. Run this again. & pause & exit /b 1)
if not exist "dist\main.cjs" (echo  Setup is incomplete: the app was not prepared. Run this again. & pause & exit /b 1)
if not defined DRAFTWEAVER_NO_SHORTCUT powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\Draftweaver.lnk'); $s.TargetPath='%~dp0riftlab\Launch Draftweaver.cmd'; $s.WorkingDirectory='%~dp0riftlab'; $s.WindowStyle=7; $s.Save()" >nul 2>nul
echo.
echo  Done. Start Draftweaver from the "Draftweaver" shortcut on your desktop.
echo  On first start, enter the server address you were given and choose "I have an invitation".
echo  The server address starts with https:// (ask your administrator if unsure).
echo.
pause
