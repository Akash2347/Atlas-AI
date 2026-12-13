@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>&1
if errorlevel 1 (
  echo Python launcher "py" not found. Install Python first.
  pause
  exit /b 1
)
where npm >nul 2>&1
if errorlevel 1 (
  echo npm not found. Install Node.js LTS first.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  py -m venv .venv || exit /b 1
)
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (echo Python dependency installation failed & pause & exit /b 1)
pushd frontend
call npm install
if errorlevel 1 (popd & echo React package installation failed & pause & exit /b 1)
popd
if not exist "data\local_databases" mkdir "data\local_databases"
if not exist ".env" copy ".env.example" ".env" >nul
echo Setup complete. Edit .env if needed, then run start_website.bat
pause
