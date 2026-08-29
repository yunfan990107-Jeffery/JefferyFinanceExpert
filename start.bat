@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ===================================
echo   PrivateFinanceExpert
echo ===================================

echo Starting backend API...
start "API" /min cmd /c "cd /d %~dp0 && .venv\Scripts\python.exe -m uvicorn api.main:app --port 8000"

echo Starting frontend...
start "Web" /min cmd /c "cd /d %~dp0web && npx vite --port 3000"

echo Waiting for servers...
timeout /t 8 /nobreak >nul

echo Opening browser...
start http://localhost:3000

echo.
echo Backend:  http://localhost:8000
echo Frontend: http://localhost:3000
echo.
echo Close this window to stop both servers.
pause >nul
