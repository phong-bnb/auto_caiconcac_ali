@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem Trinh duyet tren dien thoai: firefox (mac dinh), chrome, opera, brave, samsung
set "BROWSER=firefox"
rem Changer: OneChanger, MiChanger, none
set "CHANGER=OneChanger"
set "BROWSER_ARG="
if not "%BROWSER%"=="" set "BROWSER_ARG=--browser %BROWSER%"

where python >nul 2>&1
if errorlevel 1 (
  echo Chua cai Python. Tai tai https://www.python.org/downloads/ va tick "Add python.exe to PATH" khi cai.
  pause
  exit /b 1
)

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PATH=%USERPROFILE%\Downloads\platform-tools-latest-windows\platform-tools;%LOCALAPPDATA%\Android\Sdk\platform-tools;%PATH%"

where adb >nul 2>&1
if errorlevel 1 if "%ADB_PATH%"=="" (
  echo Canh bao: khong tim thay adb. Giai nen platform-tools vao thu muc Downloads hoac dat bien ADB_PATH.
  pause
)

:menu
cls
echo ==============================================================
echo      HE THONG ALIEXPRESS PHONE (FIREFOX + VIEW 2P + REG ACC)
echo ==============================================================
echo  0. Mo Giao Dien Desktop 3 Tab (GUI + scrcpy + DB)
echo  1. Chay ngay 1 luot (View 2p + Reg Acc, hien popup tu khoa)
echo  2. Chay tu dong lien tuc toi khi het Mail (Khong can nhap tay)
echo  3. Chi chay View 2 phut + Thich/Add Cart (Khong Reg Acc)
echo  4. Chay theo lich tu dong (--schedule)
echo  5. Kiem tra ket noi ADB va so luong Mail / Phone trong kho
echo  6. Thoat
echo ==============================================================
set /p choice="Nhap lua chon cua ban (0-6): "

if "%choice%"=="0" goto run_gui
if "%choice%"=="1" goto run_once
if "%choice%"=="2" goto run_auto_loop
if "%choice%"=="3" goto run_view_only
if "%choice%"=="4" goto run_schedule
if "%choice%"=="5" goto check_status
if "%choice%"=="6" exit /b 0
goto menu

:run_gui
cls
echo Dang mo giao dien Desktop 3 Tab...
python app_gui.py
echo.
pause
goto menu

:run_once
cls
echo Dang khoi chay 1 luot View 2p + Reg Acc (%BROWSER%, %CHANGER%)...
python main.py --minutes 2 %BROWSER_ARG% --changer "%CHANGER%"
echo.
pause
goto menu

:run_auto_loop
cls
echo Dang chay lien tuc View 2p + Reg Acc toi khi het kho data\mails.txt...
python main.py --minutes 2 --no-prompt --loops 999 %BROWSER_ARG% --changer "%CHANGER%"
echo.
pause
goto menu

:run_view_only
cls
echo Dang chay View AliExpress 2 phut (Khong Reg Acc, khong Reset)...
python main.py --minutes 2 --view-only --no-reset %BROWSER_ARG%
echo.
pause
goto menu

:run_schedule
cls
echo Dang chay che do lap lich tu dong (--schedule)...
python main.py --schedule --minutes 2 --no-prompt %BROWSER_ARG% --changer "%CHANGER%"
echo.
pause
goto menu

:check_status
cls
echo Danh sach thiet bi ADB dang ket noi:
echo -------------------------------------
adb devices
echo -------------------------------------
python -c "from core.account_pool import create_mail_pool, create_phone_pool, ensure_data_files_exist; ensure_data_files_exist(); print(f'Kho Mail (data/mails.txt): {create_mail_pool().remaining()} | Kho Phone (data/phones.txt): {create_phone_pool().remaining()}')"
echo.
pause
goto menu
