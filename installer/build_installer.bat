@echo off
title ARIA Installer Builder
echo ========================================================
echo  ARIA — Building Professional Windows Installer
echo ========================================================
echo.

:: ── Step 1: Check that dist/ARIA.exe exists ──────────────
if not exist "..\dist\ARIA.exe" (
    echo [!] ARIA.exe not found in dist folder.
    echo [*] Building ARIA.exe with PyInstaller first...
    cd ..
    pyinstaller --name "ARIA" --onefile --windowed ^
        --collect-all customtkinter ^
        --hidden-import pyautogui ^
        --hidden-import pygetwindow ^
        --hidden-import psutil ^
        --hidden-import colorama ^
        --hidden-import openai ^
        main.py -y
    cd installer
    echo.
)

:: ── Step 2: Check Inno Setup is installed ────────────────
set ISCC="C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if not exist %ISCC% (
    echo [ERROR] Inno Setup 6 is NOT installed!
    echo.
    echo  Please download and install it from:
    echo  https://jrsoftware.org/isdl.php
    echo.
    echo  After installing, run this script again.
    pause
    exit /b 1
)

:: ── Step 3: Build the installer ───────────────────────────
echo [*] Compiling installer with Inno Setup...
mkdir output 2>nul
%ISCC% ARIA_Setup.iss

if %errorlevel% == 0 (
    echo.
    echo ========================================================
    echo  SUCCESS! Installer created:
    echo  installer\output\ARIA_Setup_v1.0.0.exe
    echo ========================================================
    echo.
    echo  Share this single file with anyone.
    echo  They just double-click it to install ARIA like any app!
    echo.
    start "" "output"
) else (
    echo.
    echo [ERROR] Installer build failed.
    pause
)
