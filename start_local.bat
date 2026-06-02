@echo off
title Smart Shelter HMI SCADA System
echo ====================================================================
echo             SMART SHELTER HMI SCADA GATEWAY SYSTEM
echo ====================================================================
echo.
echo [0/2] Dang don dep tien trinh cu neu con bi ket...
taskkill /FI "WINDOWTITLE eq Smart Shelter Edge Poller*" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq Smart Shelter Web HMI*" /T /F >nul 2>&1
for /f "tokens=5" %%a in ('netstat -aon ^| findstr :8080') do (
    taskkill /F /PID %%a >nul 2>&1
)
for /f "tokens=5" %%a in ('netstat -aon ^| findstr ":502 " ^| findstr "192.168."') do (
    taskkill /F /PID %%a >nul 2>&1
)
timeout /t 1 /nobreak >nul

echo [INFO] Bat dau chay che do KET NOI PHYSICAL PLC S7-1200...
echo [1/2] Dang khoi chay Bo dieu phoi bien (Edge Coordinator app.py)...
start "Smart Shelter Edge Poller" /min python src/app.py poll
timeout /t 2 /nobreak >nul

echo [2/2] Dang khoi chay FastAPI Web HMI SCADA Server tai cong 8080...
start "Smart Shelter Web HMI" /min python src/web/web_server.py
timeout /t 3 /nobreak >nul

echo.
echo ====================================================================
echo [THANH CONG] He thong SCADA dang chay o nen!
echo.
echo - Giao dien Web HMI SCADA: http://localhost:8080
echo.
echo - De DUNG he thong va dong tat ca cua so, hay chay file 'stop_local.bat'
echo ====================================================================
start http://localhost:8080
exit
