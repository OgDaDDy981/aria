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

---

## 5. v7.0 Offline Adaptive Upgrade & Debloat Addendum (2026-11-29)

**Branch:** `upgrade/aria-v7-adaptive-ui` (branched off verified v6.1 baseline checkpoint `8b46950`, tag `checkpoint-pre-v7`).

### 5.1 Pre-vs-Post Debloat Storage Audit (Measured)
- **Removed Unused Runtime Packages (`pip check` -> 0 errors):** Uninstalled `pydantic`, `pydantic-core`, `annotated-types`, `typing-inspection` (0 reverse dependencies via `importlib.metadata`, 0 repo imports). `.venv` dropped from `563.20 MB` -> **`554.04 MB`** (`-9.16 MB`).
- **Preserved Transitive / Core Dependencies:** Kept `XlsxWriter` (`python-pptx`), `bottle` (`pywebview`), `httpx2` (`huggingface_hub`), and `numpy` (`ctranslate2`, `onnxruntime`, `sounddevice`, `huggingface_hub`).
- **Removed Stale Artifacts & Duplicate Rendering:** Deleted stale pre-v7 `dist/` + `build/` (`~414.74 MB`), legacy `memory/logs/` (`0.96 MB`), obsolete `design_plan.md` (`1.1 KB`), `26+` orphan `.pyc` files, and duplicate `.msg-body` rules in `web/style.css` + redundant stepper/SVG helpers across `web/canvas/`. Immediately reclaimed **`415.98 MB`** (`SAFE_CLEANUP_RECLAIMED_MB`).
- **Streamdown Decision (Evaluated & Rejected):** Declined adding React 18+ / `unified` / `rehype` / JSX build dependencies (`Streamdown`) because ARIA's offline SPA (`955.83 KB` total `web/`) runs zero-build vanilla JS; upgraded native `web/canvas/markdown.js` directly with `WeakMap` block-memoized streaming (`streamBlockCache`).
- **Ollama Shared Models Preserved:** Both configured local models (`qwen3.5:4b` `3.3 GB`, `qwen3.5:2b` `2.7 GB`, total `5.595 GB`) kept intact.
- **Post-v7.0 Footprint (`hardware_monitor.get_storage_breakdown`):** `app_code_mb=3.22 MB`, `dist_build_mb=0.0 MB`, `venv_mb=554.04 MB`, `browser_profile_mb=110.95 MB` (`browser_cache_mb=11.74 MB` reclaimable), `pycache_mb=1.17 MB`, `logs_mb=0.35 MB`, `reclaimable_mb=12.92 MB`, `total_app_mb=669.53 MB` (down from `1,094.40 MB` pre-cleanup).
- **Packaging Tooling Note:** `ARIA.spec` excludes unused dev/pydantic modules; runtime `.venv` omits `pyinstaller` (`requirements-dev.txt`) and Inno Setup 6 (`ISCC.exe`) is not installed on the host, so installer compilation remains a separate host build step.

---

## 6. v7.1 Canvas Consolidation & Database Hygiene Addendum
- **Consolidated Interactive Math Plotters (`web/canvas/`):** Replaced legacy duplicated `wave_explorer` / `exponential_explorer` / `normal_explorer` / stub `function_explorer` rendering paths in `web/canvas/widgets.js` with one generalized AST-safe `renderFunctionExplorer()` + `compileSafeExpr()` engine, factored shared SVG axis/box/label helpers (`svgAxesGrid`, `svgTxt`, `svgLn`, `sLn`, `sTx`, `btn`) across `widgets.js`, `diagrams.js`, `charts.js`, and `index.js` cleanly keeping `web/canvas/*.js` below `120,000 B`.
- **SQLite Leak Remediation (`aria.db`):** Fixed case-sensitive Playwright test cleanup in `tests/test_comprehensive_audit_18.py` and deleted 6 previously leaked synthetic `Ui_wave_notes` / `Ui_stopped_doc` test conversations while preserving user conversations (`Understanding Fourier Series` and `Open word and then a blanked document and inside…`).
