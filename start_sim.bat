@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ==================================================
echo   Daudin GFND-Series PROFINET IO Simulator
echo   Target PLC: Mitsubishi RJ71PN92
echo ==================================================
echo.
echo [1] Virtual Mode (configs\devices.yaml + Web GUI)
echo [2] Real NIC Mode for RJ71PN92 (Npcap L2 + Web GUI)
echo [3] Run Unit ^& Integration Tests
echo.
set "CHOICE="
set /p "CHOICE=Select mode (1/2/3, default=1): "
if "%CHOICE%"=="" set "CHOICE=1"

if "%CHOICE%"=="1" goto MODE_VIRTUAL
if "%CHOICE%"=="2" goto MODE_REAL
if "%CHOICE%"=="3" goto MODE_TEST

echo [ERROR] Invalid choice: %CHOICE%
pause
exit /b 1

:MODE_VIRTUAL
start "" /min cmd /c "timeout /t 2 /nobreak >nul & start http://127.0.0.1:8080/"
python main.py --config configs\devices.yaml --web-port 8080
pause
exit /b %errorlevel%

:MODE_REAL
echo.
echo Available Network Interfaces:
python -c "import psutil; nics=list(psutil.net_if_addrs().keys()); print(chr(10).join(f'  [{i}] {k}' for i, k in enumerate(nics, 1)))"
echo.
set "NIC_CHOICE="
set /p "NIC_CHOICE=Select NIC number (or enter name): "
if "%NIC_CHOICE%"=="" (
    echo [ERROR] NIC selection cannot be empty.
    pause
    exit /b 1
)
set "IFACE="
for /f "usebackq delims=" %%I in (`python -c "import psutil, sys; nics=list(psutil.net_if_addrs().keys()); s=sys.argv[1].strip(); print(nics[int(s)-1] if s.isdigit() and 1 <= int(s) <= len(nics) else (s if s in nics else ''))" "%NIC_CHOICE%"`) do set "IFACE=%%I"
if "%IFACE%"=="" (
    echo [ERROR] Invalid NIC selection: %NIC_CHOICE%
    pause
    exit /b 1
)
echo Selected NIC: %IFACE%
start "" /min cmd /c "timeout /t 2 /nobreak >nul & start http://127.0.0.1:8080/"
python main.py --config configs\devices.yaml --iface "%IFACE%" --web-port 8080
pause
exit /b %errorlevel%

:MODE_TEST
python -m unittest discover -s tests -v
pause
exit /b %errorlevel%
