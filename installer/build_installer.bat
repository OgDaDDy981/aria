@echo off
setlocal enabledelayedexpansion
title ARIA Production Package ^& Installer Builder
echo ========================================================
echo  ARIA v7.1.0 — Building Production Desktop Package
echo ========================================================
echo.

cd /d "%~dp0.."

set "PYINSTALLER_EXE="
if exist ".venv\Scripts\pyinstaller.exe" (
    set "PYINSTALLER_EXE=.venv\Scripts\pyinstaller.exe"
) else (
    where pyinstaller >nul 2>&1
    if !errorlevel! equ 0 set "PYINSTALLER_EXE=pyinstaller"
)
if not defined PYINSTALLER_EXE (
    echo [ERROR] PyInstaller is not installed. Run: pip install -r requirements-dev.txt
    pause
    exit /b 1
)

echo [*] Cleaning stale build/dist artifacts in %CD%...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

echo [*] Building fast-startup Windows bundle with ARIA.spec...
"%PYINSTALLER_EXE%" --clean -y ARIA.spec
if %errorlevel% neq 0 (
    echo [ERROR] PyInstaller build failed.
    pause
    exit /b 1
)

echo [OK] Bundle ready: dist\ARIA\ARIA.exe
cd /d "%~dp0"

set "ISCC="
where ISCC.exe >nul 2>&1
if !errorlevel! equ 0 (
    for /f "delims=" %%i in ('where ISCC.exe') do set "ISCC=%%i"
)
if not defined ISCC if exist "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" set "ISCC=C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "C:\Program Files\Inno Setup 6\ISCC.exe" set "ISCC=C:\Program Files\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"

if not defined ISCC (
    echo.
    echo [INFO] Inno Setup 6 (ISCC.exe^) is not installed on this machine.
    echo        The production bundle dist\ARIA\ARIA.exe built cleanly.
    echo        Install Inno Setup 6 from https://jrsoftware.org/isdl.php and re-run this script.
    endlocal
    exit /b 0
)

if not exist output mkdir output
"%ISCC%" ARIA_Setup.iss
if %errorlevel% == 0 (
    echo [OK] Installer built under installer\output\
) else (
    echo [ERROR] Inno Setup compilation failed.
    endlocal
    exit /b 1
)
endlocal
