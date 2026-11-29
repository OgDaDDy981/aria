# ARIA — Initial Audit, Storage Inventory & Reengineering Proposal

**Date:** 2026-11-29  
**Git Checkpoint:** Branch `backup/pre-reengineering-baseline` (`43628a7`) | Active Branch: `reengineering/aria-flagship`  
**Audit Scope:** Full codebase, runtime dependencies, Ollama model footprint, hardware telemetry, baseline benchmarks, and security/reliability inspection.

---

## 1. Verified Target Hardware & System Environment

Measured directly on the host machine:

| Component | Measured Specification |
| :--- | :--- |
| **System** | LENOVO `83S0` (LOQ 15ARP10E), Windows 11 Home Single Language (`10.0.26300`) |
| **CPU** | AMD Ryzen 5 7535HS with Radeon Graphics (6 cores, 12 logical processors) |
| **Dedicated GPU** | NVIDIA GeForce RTX 3050 Laptop GPU — **6144 MiB VRAM**, 64W cap, Driver `582.05`, CUDA `13.0` |
| **Integrated GPU** | AMD Radeon(TM) 660M (`512 MB` adapter RAM) |
| **System RAM** | `15.19 GiB` (`15,929,888 KB` visible); `5.64 GiB` free during baseline check with user apps open |
| **Storage (`C:`)** | `162.54 GB` used / `311.99 GB` free |
| **Runtimes & Tools** | Python `3.12.10` (`.venv`), Node `v24.19.0`, Ollama `0.35.0`, MinGW64 `gcc`/`g++`, Microsoft Word (`Office16`), Edge WebView2 `158.0.4370.45`, Edge & Chrome installed. Inno Setup `ISCC.exe` not installed at default path. |

---

## 2. Baseline Measurements (Before Optimization)

| Metric | Measured Baseline | Notes |
| :--- | :--- | :--- |
| **Workspace Directory Size** | `441.52 MB` | Includes `.venv` (`369.10 MB`), `.git` (`71.43 MB`), `installer` (`19.06 MB`), code/logs/data (`~1.93 MB`) |
| **Ollama Model Storage (`~/.ollama`)** | `4.408 GB` (`4.8 GB` reported by `ollama ps`) | Single installed model: `llava:latest` (7B Q4_0 + 311.89M CLIP projector) |
| **Server Startup to `/api/status` 200** | `1.345 s` | Python `server.py` |
| **Server Idle RAM (RSS)** | `44.24 MB` | Python launcher (`4.23 MB`) + Flask server (`40.02 MB`); excludes user's browser tab + Ollama (`~131 MB` resident across `ollama.exe` + `ollama app`) |
| **Server Idle CPU** | `0.00%` | Frontend `#aurora-bg` canvas uses continuous `requestAnimationFrame` in the browser + `/api/status` polls every 5s |
| **GPU VRAM During `llava:latest` Inference** | `4,186 MiB used / 1,817 MiB free` (`25% CPU / 75% GPU` split) | **Overflows 6 GB VRAM**, causing CPU/GPU split and leaving <1.8 GB VRAM |
| **Historical Average Model Latency (`~/.aria/model_stats.json`)** | `42,560 ms` (`llava:latest`, 51 calls) / `30,940 ms` (`llava`, 6 calls) | `~13.2–15.4 tokens/sec` in Nov 3 logs |
| **Baseline Safe Tests (`tests/test_safety.py`, `test_local_ai.py`, `test_doc_generation_regression.py` C/D, `test_reliability.py` 1/2/6/7)** | `16 / 16` passing in `5.28 s` | Full `test_tools.py` ran 13/13 OK in `13.53 s`, **but `test_08` hijacked the desktop** by opening WhatsApp Web in Chrome! |
| **`POST /api/test_connection` Probe** | **FAIL (`NameError`)** | Returns `{"error": "name 'OllamaClient' is not defined", "success": false}` (`server.py:312`) |
| **ReAct Loop Probe (`Create a C program for insertion sort and test it.`)** | **False completion** | `llava:latest` returned `is_final_answer=True` with raw C++ markdown text in `~39s` without creating, compiling, or testing any file |

---

## 3. Storage & Dependency Audit

### 3.1 Workspace Storage Breakdown (`441.52 MB`)

| Path / Category | Measured Size | Classification | Findings |
| :--- | ---: | :--- | :--- |
| `.venv/` | `369.10 MB` | Partially bloated | Contains ~144 MB of unused/redundant libraries (see §3.2) |
| `.git/` | `71.43 MB` | Version history | Bloated from large binary commits (`innosetup_installer.exe`, `ARIA_Setup_v1.0.0.exe`) |
| `installer/innosetup_installer.exe` | `10.13 MB` | **Obsolete / External Tool** | Inno Setup installer binary checked into repo |
| `installer/output/ARIA_Setup_v1.0.0.exe` | `8.93 MB` | **Obsolete Build** | Old v1.0.0 installer build |
| `memory/logs/` (16 files) | `0.92 MB` | Active / Unbounded | No log rotation or max-size pruning implemented |
| `memory/logs/checkpoint.json` | `2.2 KB` | **Stale Debug Artifact** | Leftover June 2026 Instagram checkpoint referencing old path `C:\Users\shukl\...` |
| `tools/` | `0.39 MB` | Core | Contains bloated `vision_control.py` (`61.8 KB`) and `app_launcher.py` (`36.6 KB`) |
| `core/` | `0.27 MB` | Core (defective) | `executor.py` (`68.1 KB`) has 3 duplicate copies of `_check_react_tool_risk`; `task_templates.py` hijacks requests with brittle regexes |
| `ollama_output.log` | `0.22 MB` | **Stray Debug Log** | Unbounded log dump in repo root |
| `ui/` (7 files) | `0.18 MB` | **Dead Code** | Legacy CustomTkinter desktop UI; zero imports from `main.py` or `server.py` |
| `workspace/` | `0.16 MB` | Mixed | **Preserve** user study files (`Formula sheet.docx`, `Integration_Derivation_Formula_Sheet.docx`, `derivative_integral_formula_sheet.txt`, `calculus_formulae.md`, `superposition_notes.docx`). **Clean** stray test outputs (`react_test.txt`, `react_verify*.txt`, `final_test.txt`, `test_sample.txt`, `aria_script.py`, `document.docx`) |
| `tests/` | `0.11 MB` | Tests | Needs safe isolation (currently launches real Word/Excel/PowerPoint/WhatsApp and writes to `~/Documents`) |
| `web/` | `0.10 MB` | Core (redesign) | `index.html`, `app.js`, `style.css` — purple glassmorphism, infinite aurora animation, external CDN fonts/icons, broken voice handler `executePrompt()` |
| `models/` | `0.09 MB` | Core (optimize) | Uses redundant `openai` SDK wrapper before falling back to native HTTP |
| `safety/` | `0.04 MB` | Core + dead overlay | `overlay.py` spawns separate Tkinter neon subprocess; ReAct loop skips `_validate_step` |
| `test_math.py`, `test_results.txt`, `scratch/` | `~2 KB` | **Obsolete** | Legacy Gemini/CustomTkinter test artifacts |

### 3.2 `.venv` Python Package Audit (Top Consumers & Unused Bloat)

Verified via AST import scan across every `.py` file in the repository:

| Package | Measured Size | Status | Usage in Active App |
| :--- | ---: | :--- | :--- |
| `playwright` | `107.37 MB` | **Keep (use system Edge/Chrome)** | Browser automation; no Chromium binary downloaded (`0 MB` in `ms-playwright`) — can drive pre-installed Edge/Chrome with 0 extra browser download |
| `numpy` | `51.61 MB` | **UNUSED (remove)** | Only pulled by `matplotlib` |
| `matplotlib` | `32.20 MB` | **UNUSED (remove)** | Only imported by dead `ui/math_renderer.py` |
| `fonttools` | `16.68 MB` | **UNUSED (remove)** | Transitive dependency of `matplotlib` |
| `pillow` | `15.40 MB` | Keep | Screenshots / tray / image handling |
| `primp` | `14.83 MB` | Dep of `duckduckgo_search` | Replace `duckduckgo_search` (deprecated) with `ddgs` or direct HTTP |
| `openai` | `14.02 MB` | **Redundant (remove after refactor)** | Only wraps `http://127.0.0.1:11434/v1`; native Ollama `/api/chat` via `httpx` is faster, supports `tools`/`think`/`keep_alive`, and eliminates double fallback |
| `cryptography` | `10.53 MB` | **UNUSED (remove)** | Zero imports in codebase; Windows DPAPI via `ctypes` covers credential encryption |
| `google-genai` | `10.37 MB` | **UNUSED (remove)** | Leftover cloud Gemini dependency |
| `lxml` | `8.86 MB` | Keep | Required by `python-docx` / `python-pptx` |
| `google-auth` + `pyasn1*` | `~4.15 MB` | **UNUSED (remove)** | Leftover cloud Gemini dependency |
| `pywin32`, `comtypes`, `pywinauto`, `PyAutoGUI`, `PyGetWindow`, `pyperclip` | `~26 MB` | Keep (consolidate) | Windows automation + Office COM if needed |
| `python-docx`, `python-pptx`, `openpyxl`, `pypdf` | `~10.2 MB` | Keep | Document creation & PDF reading (add lightweight `reportlab` for PDF generation) |
| `xlsxwriter` | `1.60 MB` | **UNUSED (remove)** | Redundant with `openpyxl` (zero imports) |
| `customtkinter` + `darkdetect` | `~1.6 MB` | **UNUSED (remove)** | Only imported by dead `ui/` |
| `httpx2` / `httpcore2` | `~1.5 MB` | **UNUSED (remove)** | Pulled by `google-genai` |

---

## 4. Root Causes of Observed Failures & Architectural Defects

1. **Wrong Local Model (`llava:latest`)**: 7B Q4_0 overflows 6 GB VRAM (25% CPU / 75% GPU), averages 31–43s per request, lacks native tool-calling templates, and fails multi-step coding/file/agentic tasks.
2. **Brittle Regex Templates Masking Broken Agent Intelligence (`core/task_templates.py`)**:
   - Hardcodes demo prompts ("Rahul", "Maharashtra colleges", `Downloads/report.pdf`, `"10-slide outline"` even when user asked for 8 slides!).
   - In `memory/logs/aria_20261103.log:1090-1106`, `"Find the PDF report in my Downloads folder, summarize it, create a Word document... prepare a PowerPoint..."` matched `WORKFLOW_A_WORD_DOC` with topic `"highlighting its key findings"` and wrote an essay about **WAI-ARIA web accessibility** instead of reading the PDF, then reported `Created Word document 'Highlighting_Its_Key_Findings_Notes.docx'`.
   - `WORKFLOW_E_MULTI_APP` hardcoded `Downloads/report.pdf` ignoring step 1 search results and converted an empty PDF notice into a `.docx` + `.pptx` claiming success.
3. **Word Ellipsis & Unverified Outputs**:
   - `llava` emitted `"content": "..."` directly into `office_suite`. Even with `ContentValidator` added on Nov 3, Excel and PowerPoint outputs have **no post-save disk reopen verification**, no formula/chart generation in Excel, no slide count verification against user request, and no verification for coding (`gcc` compilation + test run) or file organization.
4. **Structural Bugs in `core/executor.py`, `server.py`, `web/app.js`**:
   - `core/executor.py:953` accidentally pastes `_check_react_tool_risk` inside `resume_plan()`, making lines 984–1019 unreachable dead code, and defines `_check_react_tool_risk` **three times**.
   - `server.py:312` references undefined `OllamaClient` (`NameError`).
   - `web/app.js:1034` calls undefined `executePrompt()` when voice dictation stops (`ReferenceError`).
   - Settings UI (`setting-safe-mode`, `setting-sandbox`, `setting-max-retries`, `setting-replan`) are **decorative controls** not wired to `/api/settings` or backend execution.
   - `core/interpreter.py` `_is_simple_chat` routes `"write a program..."` to pure chat without tools, and `react_step()` does not use Ollama's native `tools` schema or `think`/`keep_alive`/`num_ctx` controls.
5. **Security & Isolation Gaps**:
   - ReAct loop skips `Sandbox` / `SafetyValidator` checks on several tools; `SafetyValidator.validate_script_execution` uses naive substring checks (`from os import system` bypasses `"os.system("`).
   - `app_launcher.py` uses `shell=True` in `_close_app` (`taskkill`) and `powershell -Command` in `_resolve_shortcut` with unescaped path/app strings.
   - `/api/settings` exposes default `"aria-token-1234"`.
   - External web/PDF text is injected into prompts with no untrusted-content boundary or prompt-injection guard.
6. **Heavy/Off-Brand UI & Missing Native Desktop Shell**:
   - Purple-violet glassmorphism, neon cyan, continuous `#aurora-bg` canvas animation loop, external Google Fonts/Feather CDN requests (breaks offline), `"J.A.R.V.I.S."` branding instead of ARIA, and browser-tab hosting instead of a lightweight Edge WebView2 (`pywebview`) desktop window with system tray, global shortcut, file drag-and-drop, artifact workspace, storage manager, and hardware diagnostics.

---

## 5. Proposed Approvals Required Before Destructive Actions & Downloads

1. **Temporary Benchmark Model Downloads (Storage Budget: ~8–10 GB temporary on `C:` which has `311.99 GB` free)**:
   - Pull `qwen3.5:4b` (~3.4 GB) and `qwen3.5:2b` (~2.7 GB), plus optionally `qwen3-vl:2b` (~1.9 GB) for comparative RTX 3050 (6 GB VRAM) benchmarking across tool calling, document generation, coding, and screenshot understanding.
   - After benchmarking, prune losing candidates so only **1 primary model** (and optionally **1 lightweight Eco fallback** if benchmarks justify it) remains installed.
2. **Post-Benchmark `llava:latest` Removal (`4.41 GB`)**:
   - Confirm whether `llava:latest` is shared with any other local software; remove via `ollama rm llava:latest` **only after** benchmark evidence confirms the selected model outperforms it.
3. **Dry-Run Destructive Cleanup**:
   - Delete obsolete repo binaries/artifacts (`installer/innosetup_installer.exe` `10.13 MB`, `installer/output/ARIA_Setup_v1.0.0.exe` `8.93 MB`, dead `ui/` `0.18 MB`, `safety/overlay.py`, `test_math.py`, `test_results.txt`, `ollama_output.log` `0.22 MB`, `scratch/`, `memory/logs/checkpoint.json`, and stray test files in `workspace/` while **preserving** the user's 5 calculus/superposition files).
   - Uninstall ~144 MB of confirmed unused/redundant `.venv` packages (`numpy`, `matplotlib`, `fonttools`, `contourpy`, `cycler`, `kiwisolver`, `pyparsing`, `google-genai`, `google-auth`, `pyasn1`, `pyasn1_modules`, `customtkinter`, `darkdetect`, `cryptography`, `xlsxwriter`, `httpx2`, `httpcore2`, and `openai` after switching to native Ollama HTTP via `httpx`).
4. **Core & Optional Lightweight Additions**:
   - Core desktop/PDF/search: `pywebview`, `pystray`, `reportlab`, `ddgs`.
   - Optional local voice pack (Phase 6, CPU INT8, loaded on demand): `faster-whisper`, `piper-tts`, `sounddevice` (approx. 150–250 MB total with Whisper `tiny`/`base` + Piper voice).
