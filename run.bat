@echo off
setlocal enabledelayedexpansion
title ARIA — Autonomous Responsive Intelligent Agent
chcp 65001 >nul

echo ========================================================
echo   ARIA v3.0 — Local Autonomous Windows Intelligence
echo ========================================================
echo.

:: 1. Ensure local Ollama engine is active (100% offline, q8_0 KV-cache & single resident model)
set OLLAMA_NO_CLOUD=1
set OLLAMA_FLASH_ATTENTION=1
set OLLAMA_KV_CACHE_TYPE=q8_0
set OLLAMA_NUM_PARALLEL=1
set OLLAMA_MAX_LOADED_MODELS=1
echo [*] Checking local Ollama engine (http://127.0.0.1:11434)...
curl -s --connect-timeout 2 http://127.0.0.1:11434/api/tags >nul 2>&1
if %errorlevel% neq 0 (
    echo [*] Starting local Ollama runtime...
    if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" (
        start "Ollama Engine" /b "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" serve
    ) else (
        where ollama >nul 2>&1
        if !errorlevel! equ 0 (
            start "Ollama Engine" /b ollama serve
        ) else (
            echo [WARNING] Ollama executable not found. Install Ollama from https://ollama.com
        )
    )
    timeout /t 4 /nobreak >nul
) else (
    echo [OK] Local Ollama runtime active.
)

:: 2. Resolve Python runtime (.venv preferred)
set "PYTHON_EXE="
if exist "%~dp0.venv\Scripts\python.exe" (
    set "PYTHON_EXE=%~dp0.venv\Scripts\python.exe"
) else (
    where python >nul 2>&1
    if !errorlevel! equ 0 (
        set "PYTHON_EXE=python"
    ) else (
        echo [ERROR] Python runtime not found. Create .venv and install requirements.txt.
        pause
        exit /b 1
    )
)

if not exist "%~dp0workspace" mkdir "%~dp0workspace"

echo [*] Launching ARIA Native Desktop Window (WebView2 on 127.0.0.1:5050)...
echo --------------------------------------------------------
cd /d "%~dp0"
"%PYTHON_EXE%" main.py

if %errorlevel% neq 0 (
    echo.
    echo [ERROR] ARIA exited with code %errorlevel%.
    pause
)
