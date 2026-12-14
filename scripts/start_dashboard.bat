@echo off
rem Double-click (Windows): start the dashboard on 127.0.0.1 and open the Files page in the browser.
rem If the dashboard is already running on the port, it is reused (no second server).
setlocal
cd /d "%~dp0.."
if "%PORT%"=="" set PORT=8501
set BASE=http://127.0.0.1:%PORT%
set URL=%BASE%/

curl -fsS --max-time 2 %BASE%/_stcore/health >nul 2>&1
if %errorlevel%==0 (
  echo Dashboard already running at %BASE%; opening it.
  start "" "%URL%"
  exit /b 0
)
set PY=.venv\Scripts\python.exe
if not exist "%PY%" set PY=python
echo Starting the dashboard at %BASE% (close this window to stop it).
start "Alorica dashboard" /b "%PY%" -m streamlit run src\dashboard\app.py --server.address 127.0.0.1 --server.port %PORT% --server.headless true --browser.gatherUsageStats false
for /l %%i in (1,1,60) do (
  curl -fsS --max-time 2 %BASE%/_stcore/health >nul 2>&1 && (start "" "%URL%" & goto running)
  timeout /t 1 /nobreak >nul
)
echo The dashboard did not start.
exit /b 1
:running
echo Dashboard running. Close this window to stop it.
pause >nul
