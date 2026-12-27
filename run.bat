@echo off
setlocal enabledelayedexpansion
title ARIA — Autonomous Responsive Intelligent Agent
chcp 65001 >nul

echo ========================================================
echo   ARIA v7.1.0 — Local Autonomous Windows Intelligence
echo ========================================================
echo.

:: 1. Enforce strict offline local runtime policy (100%% local Ollama, single resident model)
set OLLAMA_NO_CLOUD=1
set OLLAMA_FLASH_ATTENTION=1
set OLLAMA_KV_CACHE_TYPE=q8_0
set OLLAMA_NUM_PARALLEL=1
set OLLAMA_MAX_LOADED_MODELS=1
echo [*] Offline Ollama environment variables set for this session (OLLAMA_NO_CLOUD=1).
echo [*] Note: If Ollama Desktop is already running, restart it from the tray for env changes to apply.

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

echo [*] Launching ARIA Native Desktop Window (WebView2 on 127.0.0.1:5050 or next free port)...
echo --------------------------------------------------------
cd /d "%~dp0"
"%PYTHON_EXE%" main.py %*
set "EXIT_CODE=%errorlevel%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] ARIA exited with code %EXIT_CODE%.
    pause
)
endlocal
exit /b %EXIT_CODE%
