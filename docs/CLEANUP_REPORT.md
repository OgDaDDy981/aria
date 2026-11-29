# ARIA Debloating, Dependency & Storage Cleanup Report

**Audit Baseline Date:** 2026-11-29  
**Branch:** `reengineering/aria-flagship` (checkpointed from `backup/pre-reengineering-baseline` `43628a7`).

---

## 1. Source Code & Workspace Artifacts Removed

### 1.1 Superseded & Duplicate Python Modules Eliminated (15 Files)
- **Legacy Execution & AI Engines:** `core/executor.py`, `core/feedback.py`, `core/interpreter.py`, `core/task_templates.py`, `models/router.py` — consolidated into unified `core/orchestrator.py`, `core/verifier.py`, `core/recovery.py`, `core/intent.py`, `models/ollama_client.py`, and `models/inference_manager.py`.
- **Legacy Security & Memory Duplicates:** `safety/permissions.py`, `safety/sandbox.py`, `safety/validator.py`, `safety/overlay.py`, `memory/history.py`, `memory/key_store.py`, `memory/quota_tracker.py` — consolidated into `safety/security.py` and WAL/FTS5/DPAPI-backed `memory/database.py`.
- **Superseded Tool Wrappers & Legacy Desktop UI:** `tools/app_launcher.py`, `tools/smart_wait.py`, `tools/vision_control.py`, and entire legacy `ui/` folder (replaced by native WebView2 shell `main.py` + rewritten `web/`).
- **Obsolete Test Files Replaced:** `tests/test_reliability.py` merged cleanly into `tests/test_workflows.py` and `tests/test_acceptance_18.py`.

### 1.2 Old Build Outputs, Stray Test Files & Logs Cleaned
- Removed stale installer artifacts (`installer/innosetup_installer.exe`, `installer/output/ARIA_Setup_v1.0.0.exe` — ~`19.06 MB` reclaimed), `test_math.py`, `test_results.txt`, `ollama_output.log`, `memory/logs/checkpoint.json`, `scratch/`, and 8 leftover synthetic test artifacts in `workspace/`.
- **Preserved Intact:** User's 5 academic study documents in `workspace/` (`calculus_formulae.md`, `derivative_integral_formula_sheet.txt`, `Formula sheet.docx`, `Integration_Derivation_Formula_Sheet.docx`, `superposition_notes.docx`) remain completely untouched.

---

## 2. Python Environment (`.venv`) Audit & Optimization

### 2.1 Packages Removed (~144 MB Reclaimed)
- **Unnecessary Charting / Font / UI / Cloud Bloat Removed:** `matplotlib`, `fonttools`, `contourpy`, `cycler`, `kiwisolver`, `pyparsing`, `google-genai`, `google-auth`, `pyasn1`, `pyasn1_modules`, `customtkinter`, `darkdetect`, `cryptography` (replaced with native Windows `CryptProtectData` DPAPI), `openai`, and legacy `duckduckgo_search`.
- **Verified Production Dependency Correction:** Retained `XlsxWriter` cleanly after `pip check` flagged it as a required transitive dependency of `python-pptx`.

### 2.2 Functional Runtime Additions
- **Core Desktop, PDF & Search (`~256 MB` base runtime without optional voice):** Added `pywebview` (`pythonnet`, `clr_loader`), `pystray`, `reportlab`, and `ddgs`.
- **Local Offline Voice Runtime (`+301 MB` inside `.venv`):** Installed `faster-whisper` (`ctranslate2`, `av.libs`, `hf_xet`, `tokenizers`, `huggingface_hub`), `piper-tts` (`onnxruntime`, `piper`, `numpy`), and `sounddevice` per explicit user approval. Note: heavy model weight files (`voice-stt-base` ~`145 MB`, `voice-tts-piper` ~`63 MB`) remain **optional modular downloads** (`0 MB` pre-bundled) inside `~/.aria/voice_models/`.

---

## 3. AI Model & Browser Binary Cleanup

| Component | Baseline State | Post-Cleanup State | Savings / Notes |
| :--- | :--- | :--- | :--- |
| **Ollama `llava:latest`** | `4.41 GiB` (`4.73 GB`) | **Removed (`ollama rm llava:latest`)** | **4.41 GiB reclaimed** after comparative benchmark |
| **Ollama `qwen3.5:4b` (Primary)** | Not installed | `3.10 GiB` (`3.32 GB`) | Native tools + vision + 100% RTX 3050 VRAM fit |
| **Ollama `qwen3.5:2b` (Eco Fallback)** | Not installed | `2.50 GiB` (`2.68 GB`) | Lightweight Eco fallback (`52.4 tok/s`, `2.2 GB` VRAM) |
| **Total `~/.ollama` Footprint** | `4.408 GB` (1 slow model) | `5.595 GB` (primary + Eco fallback) | Or `~3.1 GB` if running single primary model only |
| **Playwright Browsers (`ms-playwright`)** | `0 MB` | **`0 MB` (uses system MS Edge / Chrome channel)** | Avoided `~450 MB` redundant Chromium binary |

---

## 4. Storage Accounting Breakdown (Measured Post-Reengineering)

| Category | Measured Size | Management Policy |
| :--- | :---: | :--- |
| Python `.venv` (incl. desktop + local voice libs) | `557.57 MB` | `pip check` verified (`0` broken requirements) |
| Git Repository (`.git`) | `71.50 MB` | Preserves checkpoint branch `backup/pre-reengineering-baseline` |
| ARIA Application Source + `web/` Assets | `2.41 MB` (`web/`: `132.01 KB`) | Zero CDN assets; zero `node_modules` |
| Application Data (`~/.aria/`: DB, logs, temp, cache) | `8.97 MB` | Bounded logs (`75 MB` ceiling), 24h auto-clean temp, dry-run/clean UI |
