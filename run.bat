@echo off
chcp 65001 >nul
setlocal
cd /d "c:\ebay_phone_automation"

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PATH=%USERPROFILE%\Downloads\platform-tools-latest-windows\platform-tools;%LOCALAPPDATA%\Android\Sdk\platform-tools;%PATH%"

:menu
cls
echo ======================================================
echo          HE THONG TU DONG HOA EBAY PHONE
echo ======================================================
echo  1. Chay ngay 1 phien (Hien popup nhap tu khoa)
echo  2. Chay theo lich tu dong ca ngay (--schedule)
echo  3. Chay phien ngan 4 phut (Thu nghiem)
echo  4. Kiem tra danh sach dien thoai ket noi (adb devices)
echo  5. Thoat
echo ======================================================
set /p choice="Nhap lua chon cua ban (1-5): "

if "%choice%"=="1" goto run_once
if "%choice%"=="2" goto run_schedule
if "%choice%"=="3" goto run_quick
if "%choice%"=="4" goto check_devices
if "%choice%"=="5" exit /b 0
goto menu

:run_once
cls
echo Dang khoi chay phien...
python main.py
echo.
pause
goto menu

:run_schedule
cls
echo Dang chay che do lap lich tu dong (3 phien/ngay)...
echo Luu y: Giu cua so nay mo va khong tat may de tool chay theo lich.
python main.py --schedule
echo.
pause
goto menu

:run_quick
cls
echo Dang chay phien ngan 4 phut...
python main.py --minutes 4
echo.
pause
goto menu

:check_devices
cls
echo Danh sach thiet bi ADB dang ket noi:
echo -------------------------------------
adb devices
echo -------------------------------------
echo.
pause
goto menu
