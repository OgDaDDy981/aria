# ARIA — Implementation Checklist & Architectural Decision Log

**Active Branch:** `reengineering/aria-flagship`  
**Backup Checkpoint:** `backup/pre-reengineering-baseline` (`43628a7`)

---

## Implementation Phases

- [x] **Phase 0 — Git Checkpoint & Hardware Verification**
  - Verified host hardware: Lenovo 83S0 (`LAPTOP-G43AF0FJ`), Ryzen 5 7535HS (6C/12T), RTX 3050 6GB (`6144 MiB`, 64W cap), `15.19 GiB` RAM, Windows 11 (`10.0.26300`), MinGW64 `gcc`/`g++`, Edge WebView2 `158.0.4370.45`, Ollama `0.35.0`.
  - Created safe Git snapshot branch `backup/pre-reengineering-baseline` (`43628a7`).
- [x] **Phase 1 — Audit & Safe Debloating**
  - Completed codebase, dependency, storage, and baseline performance audit (`docs/AUDIT_REPORT.md`).
  - Obtained explicit user approvals for dry-run cleanup, benchmark pull budget, `llava:latest` removal post-benchmark, and voice libraries.
  - Removed legacy `ui/`, stale installers (`19.06 MB`), 14 duplicate/superseded Python modules, temporary logs/artifacts, and ~`144 MB` unused `.venv` packages while preserving all 5 user academic files in `workspace/` (`docs/CLEANUP_REPORT.md`).
  - Replaced unsafe `test_08` (which launched live WhatsApp Web in Chrome) and dead legacy tests with isolated regression/acceptance tests.
- [x] **Phase 2 — Repair Core Functionality & Tool Reliability**
  - Consolidated execution onto unified `core/orchestrator.py`, `core/intent.py`, `server.py`, and WAL/FTS5/DPAPI `memory/database.py`; fixed `/api/test_connection` `NameError` and standalone `task_steps` FK crash.
  - Upgraded `tools/office_suite.py` (Word `.docx`, Excel `.xlsx` with `=SUM` formulas & charts including 0-indexed LLM chart clamp + Total row exclusion, PowerPoint `.pptx` exact `slide_count`, ReportLab `.pdf`) with disk reopen verification across all 4 formats.
  - Upgraded `tools/code_runner.py` (Python + C/C++ via `gcc`/`g++`, compiler stderr capture, normalized automated test-case verification, JSON-string array coercion).
  - Upgraded `tools/file_manager.py` (two-phase `organize_preview`/`organize_apply` with byte verification, SHA-256 duplicates, Zip-Slip path traversal protection).
  - Upgraded `tools/browser_control.py` (`ddgs`, readable HTTP extraction, Playwright `msedge` channel with `~/.aria/browser_profile/` isolation and zero duplicate Chromium download).
  - Upgraded `tools/desktop_automation.py` & `tools/system_info.py` (UIA priority, `psutil` process launch/verify/close without `shell=True`, on-demand screenshot cleanup).
- [x] **Phase 3 — Model Benchmarking & Hardware-Aware Inference**
  - Empirically benchmarked `llava:latest`, `qwen3.5:2b`, and `qwen3.5:4b` (`think=False` vs `think=True`) on live RTX 3050 hardware (`docs/MODEL_BENCHMARK_REPORT.md`).
  - Selected `qwen3.5:4b` as primary default (`100%` GPU resident `2985 MB`, `37.72 tok/s`, native `tools` + vision) and retained `qwen3.5:2b` (`2.50 GiB`, `52.36 tok/s`) for Eco fallback; removed `llava:latest` via `ollama rm llava:latest` (`4.41 GiB` reclaimed).
  - Built hardware-adaptive `InferenceManager` (`Eco`, `Balanced`, `Performance`, throttled `nvidia-smi`, 30s idle VRAM reaper, disabled default `think` starvation).
- [x] **Phase 4 — Reliable Autonomous Execution, Verification, Recovery & Security**
  - Added typed tool JSON coercion in `ToolRegistry`, `VerificationEngine` independent on-disk deliverable checking, and bounded `RecoveryEngine`.
  - Enforced OS/credential folder sandboxing, Python/C destructive command blocks, `wrap_untrusted_content()` prompt-injection isolation, DPAPI secret protection, and capped audit logging.
- [x] **Phase 5 — Complete UI/UX Redesign & Native Desktop Shell**
  - Authored `DESIGN.md`, custom SVG emblem (`web/aria_logo.svg`), and 7-size `web/aria_icon.ico`.
  - Built `pywebview` Edge WebView2 host (`main.py`, `--server-only`, `--smoke-window`, `pystray` tray, native drop/file-picker bridge) + completely rewritten zero-CDN `web/` (`132.01 KB`, Obsidian Dark + Warm Ivory Light themes, Execution Inspector, Pause/Resume/Takeover/Stop, Artifact Workspace, Memory CRUD, Storage Cleanup, Hardware Diagnostics, Onboarding Wizard, `Ctrl+K` Palette).
  - Verified visually via Playwright across `1280×800`, `1920×1080`, `950×680` viewports (`0` console errors, `0` external requests) and real WebView2 window launch (`WEBVIEW_SMOKE_OK`).
- [x] **Phase 6 — Local Voice & SQLite Persistent Memory**
  - Verified SQLite FTS5 add/search/update/delete/export lifecycle.
  - Verified microphone enumeration, offline SAPI speech waveform generation, async interruptible TTS (`stop_speaking()` in `402 ms`), CPU INT8 `faster-whisper` local pack guard, and `0` idle VRAM/RAM retention.
- [x] **Phase 7 — Hardening, Diagnostics & Before-and-After Benchmarks**
  - Authored `tests/test_acceptance_18.py`, `test_safety.py`, `test_tools.py`, `test_doc_generation_regression.py`, `test_local_ai.py`, `test_workflows.py`; verified `46/46` tests pass with zero failures or skips.
  - Authored `docs/PERFORMANCE_REPORT.md` measuring exact before/after metrics (`0.0%` idle CPU, `51.6 MB` idle RSS, `252 ms` cancellation, `2.48×` decode speedup).
- [x] **Phase 8 — Production Packaging & Final Documentation**
  - Updated `requirements.txt`, `requirements-dev.txt`, `run.bat`, `ARIA.spec`, `installer/ARIA_Setup.iss`, `installer/build_installer.bat`, `docs/INSTALLATION.md`, `docs/ARCHITECTURE.md`, `CHANGELOG.md`, and `README.md`.
  - Built standalone Windows bundle `dist/ARIA/ARIA.exe` (`414.74 MB`) and verified native Edge WebView2 + API startup cleanly (`SMOKE_EXIT: 0`, `EXE_API_OK: True`). *(Inno Setup `ISCC.exe` is not installed on this machine, so compiling `installer/ARIA_Setup.iss` into `ARIA_Setup_v3.0.0.exe` remains an optional step documented in `docs/INSTALLATION.md`.)*
