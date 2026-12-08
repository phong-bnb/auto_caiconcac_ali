@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

set "APP_NAME=AliExpressPhoneAutomation"

echo ============================================================================
echo   DONG GOI %APP_NAME%.exe (WINDOWS ONEFILE + ADB + FIREFOX + REG ACC)
echo ============================================================================
echo.

where python >nul 2>&1
if errorlevel 1 (
  echo [LOI] Khong tim thay Python tren may!
  pause
  exit /b 1
)

echo [1/3] Kiem tra va cai dat thu vien can thiet...
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
  echo [LOI] Khong cai duoc thu vien hoac PyInstaller.
  pause
  exit /b 1
)

echo.
echo [2/3] Dang dong goi file .exe bang PyInstaller...
if exist build rmdir /s /q build
if exist "%APP_NAME%.spec" del /f /q "%APP_NAME%.spec"

set "ICON_ARG="
if exist "Resources\app_icon.ico" set "ICON_ARG=--icon Resources\app_icon.ico"

set "RES_ARG="
if exist "Resources\adb.exe" set "RES_ARG=--add-data Resources;Resources"

python -m PyInstaller --noconfirm --clean --onefile --windowed --name "%APP_NAME%" %ICON_ARG% %RES_ARG% --collect-data uiautomator2 --collect-data adbutils --collect-data certifi --hidden-import core.gui_app --hidden-import core.db_panel --hidden-import core.database --hidden-import core.input_pool --hidden-import core.scrcpy_monitor --hidden-import core.u2_driver --hidden-import core.runtime_paths --hidden-import tkinter --hidden-import sqlite3 --hidden-import uiautomator2 --hidden-import adbutils --hidden-import lxml --hidden-import PIL --exclude-module torch --exclude-module torchvision --exclude-module torchaudio --exclude-module scipy --exclude-module numpy --exclude-module pandas --exclude-module matplotlib --exclude-module cv2 --exclude-module tensorflow --exclude-module sklearn --exclude-module IPython --exclude-module jupyter --exclude-module pytest --exclude-module PyQt5 --exclude-module PyQt6 --exclude-module PySide6 --exclude-module wx main.py
if errorlevel 1 (
  echo [LOI] Build .exe that bai!
  pause
  exit /b 1
)

echo.
echo [3/3] Chuan bi thu muc dist\...
if not exist "dist\data" mkdir "dist\data"
if not exist "dist\results" mkdir "dist\results"
if exist "data\*.example" copy /y "data\*.example" "dist\data\" >nul
if not exist "dist\data\mails.txt" type nul > "dist\data\mails.txt"
if not exist "dist\data\phones.txt" type nul > "dist\data\phones.txt"
if exist "HUONG_DAN_TEST.md" copy /y "HUONG_DAN_TEST.md" "dist\" >nul

echo.
echo ============================================================================
echo   THANH CONG! File .exe da san sang tai:
echo     "%~dp0dist\%APP_NAME%.exe"
echo ============================================================================
exit /b 0
