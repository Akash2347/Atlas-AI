@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
 echo Missing Python environment. Run setup_windows.bat first.
 pause
 exit /b 1
)
if not exist "frontend\node_modules\vite" (
 echo React dependencies missing. Run setup_windows.bat first.
 pause
 exit /b 1
)
echo Checking local Ollama service...
".venv\Scripts\python.exe" tools\ensure_ollama.py
if errorlevel 1 echo WARNING: Ollama unavailable; verified schema still works, AI descriptions and chat need Ollama.
echo Starting Atlas FastAPI (manages Rust Inference Engine lifecycle when ATLAS_INFERENCE_TRANSPORT=rust)...
start "Atlas FastAPI" cmd /k "cd /d ""%~dp0"" && .venv\Scripts\python.exe -m uvicorn web_api.server:app --host 127.0.0.1 --port 8000"
start "Atlas React" cmd /k "cd /d ""%~dp0frontend"" && npm run dev"
echo FastAPI: http://127.0.0.1:8000/api/health
echo React website: http://127.0.0.1:5173
pause
