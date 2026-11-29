# ARIA Installation & Deployment Guide (Windows 11)

## 1. Prerequisites
- **Operating System:** Windows 11 / Windows 10 (64-bit) with built-in Microsoft Edge WebView2 Runtime (`v158+` verified on target).
- **Local AI Runtime:** [Ollama](https://ollama.com) installed natively (`http://127.0.0.1:11434`).
- **Optional Compilers (for C/C++ coding tasks):** MinGW-w64 (`gcc.exe` / `g++.exe`) available on `PATH`.
- **Optional Installer Builder:** Inno Setup 6 (`ISCC.exe`) if compiling `installer/ARIA_Setup.iss` into a single setup `.exe`.

---

## 2. Running from Source (Developer / Local Python `.venv`)

1. **Create & activate Python 3.12 virtual environment:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install --upgrade pip
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
2. **Pull verified local Ollama AI model(s):**
   ```powershell
   ollama pull qwen3.5:4b
   # Optional ultra-light Eco fallback (~2.5 GiB):
   ollama pull qwen3.5:2b
   ```
   *(ARIA uses the system Microsoft Edge or Chrome binary automatically via Playwright `channel="msedge"` — do **not** run `playwright install chromium` so you save ~450 MB of disk space.)*
3. **Launch ARIA:**
   Double-click `run.bat` or run:
   ```powershell
   .\.venv\Scripts\python.exe main.py
   ```
   *Headless API mode for automation/testing:*
   ```powershell
   .\.venv\Scripts\python.exe main.py --server-only --port 5050
   ```

---

## 3. Optional Local Voice Packs (Modular On-Demand Download)
Windows SAPI neural/system TTS (`win32com.client` `SAPI.SpVoice`) and Windows microphone capture work out of the box with zero extra downloads (`0 MB`). To enable **offline Whisper INT8 speech-to-text dictation** or **Piper neural TTS**:
1. Open **ARIA -> Settings -> Voice & Audio Packs**.
2. Click **Install Pack** for `Local Speech Recognition (Whisper Base INT8, ~145 MB)` and/or `Piper Neural Voice (~63 MB)`.
3. Downloaded voice weights reside cleanly under `%USERPROFILE%\.aria\voice_models\` and can be removed in one click from Settings.

---

## 4. Packaging Native Windows Bundle & Setup Installer
1. Install development packaging dependencies (`pip install -r requirements-dev.txt`).
2. Build the fast-startup Windows bundle:
   ```cmd
   pyinstaller --clean -y ARIA.spec
   ```
   Verify startup:
   ```cmd
   dist\ARIA\ARIA.exe --smoke-window
   ```
3. To compile the end-user Windows installer (`installer\output\ARIA_Setup_v3.0.0.exe`), install Inno Setup 6 and run `installer\build_installer.bat` (or `"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\ARIA_Setup.iss`).
