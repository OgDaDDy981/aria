@echo off
title ARIA Production Package & Installer Builder
echo ========================================================
echo  ARIA v3.0 — Building Production Desktop Package
echo ========================================================
echo.

cd ..
echo [*] Cleaning stale build/dist artifacts...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

echo [*] Building fast-startup Windows bundle with ARIA.spec...
pyinstaller --clean -y ARIA.spec
if %errorlevel% neq 0 (
    echo [ERROR] PyInstaller build failed.
    pause
    exit /b 1
)

echo [OK] Bundle ready: dist\ARIA\ARIA.exe
cd installer

set ISCC="C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if not exist %ISCC% (
    echo.
    echo [INFO] Inno Setup 6 (ISCC.exe) is not installed on this machine.
    echo        The production bundle dist\ARIA\ARIA.exe built cleanly.
    echo        Install Inno Setup 6 from https://jrsoftware.org/isdl.php and run:
    echo        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" ARIA_Setup.iss
    exit /b 0
)

mkdir output 2>nul
%ISCC% ARIA_Setup.iss
if %errorlevel% == 0 (
    echo [OK] Installer built at installer\output\ARIA_Setup_v3.0.0.exe
) else (
    echo [ERROR] Inno Setup compilation failed.
    exit /b 1
)
