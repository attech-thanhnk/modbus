@echo off
title Stop Smart Shelter SCADA
echo ====================================================================
echo   Dang tat va thu hoi tien trinh Smart Shelter SCADA System...
echo ====================================================================
echo.

:: Tat cac tien trinh cua he thong bang cach tim Window Title
taskkill /FI "WINDOWTITLE eq Smart Shelter Edge Poller*" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq Smart Shelter Web HMI*" /T /F >nul 2>&1

:: Giai phong cong 8080 neu con bi ket ngam
for /f "tokens=5" %%a in ('netstat -aon ^| findstr :8080') do (
    taskkill /F /PID %%a >nul 2>&1
)

:: Giai phong cac tien trinh Python con giu ket noi toi PLC Modbus TCP 502
for /f "tokens=5" %%a in ('netstat -aon ^| findstr ":502 " ^| findstr "192.168."') do (
    taskkill /F /PID %%a >nul 2>&1
)

echo [ THANH CONG ] Tat ca tien trinh da duoc tat sach se.
echo.
timeout /t 2 >nul
exit
