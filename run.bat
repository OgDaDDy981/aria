@echo off
setlocal enabledelayedexpansion
title ARIA - Offline Desktop AI Agent
chcp 65001 >nul

echo ========================================================
echo   ARIA - Local Autonomous AI Agent (100%% Offline)
echo ========================================================
echo.

:: 1. Ensure Ollama service is running (100% offline local operation)
set OLLAMA_NO_CLOUD=1
echo [*] Checking local Ollama engine (http://127.0.0.1:11434)...
curl -s --connect-timeout 2 http://127.0.0.1:11434/api/tags >nul 2>&1
if %errorlevel% neq 0 (
    echo [*] Starting Ollama local engine in background...
    if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" (
        start "Ollama Engine" /b "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" serve
    ) else (
        where ollama >nul 2>&1
        if !errorlevel! equ 0 (
            start "Ollama Engine" /b ollama serve
        ) else (
            echo [WARNING] Ollama executable not found. Make sure Ollama is installed.
        )
    )
    timeout /t 6 /nobreak >nul
) else (
    echo [OK] Ollama local engine is active and ready.
)

:: 2. Resolve Python environment
set "PYTHON_EXE="
if exist "%~dp0.venv\Scripts\python.exe" (
    set "PYTHON_EXE=%~dp0.venv\Scripts\python.exe"
) else (
    where python >nul 2>&1
    if !errorlevel! equ 0 (
        set "PYTHON_EXE=python"
    ) else (
        echo [ERROR] Python environment not found!
        echo Please ensure Python or .venv is installed.
        pause
        exit /b 1
    )
)

:: 3. Setup workspace directory
if not exist "%~dp0workspace" mkdir "%~dp0workspace"

:: 4. Launch ARIA (starts local server + opens browser automatically)
echo [*] Launching ARIA Agent on http://localhost:5000...
echo --------------------------------------------------------
cd /d "%~dp0"
"%PYTHON_EXE%" main.py

if %errorlevel% neq 0 (
    echo.
    echo [ERROR] ARIA stopped unexpectedly.
    pause
)
