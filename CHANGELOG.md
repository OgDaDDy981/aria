# Changelog — ARIA Flagship Reengineering (v3.0.0)

## [3.0.0] — Complete Architecture, Model, UI & Reliability Reengineering

### Major Improvements & Fixes
- **Replaced Unreliable Inference Stack:** Upgraded from `llava:latest` (`4.41 GiB`, 25% CPU spill, `15.2 tok/s`, no native `tools`) to `qwen3.5:4b` (`3.10 GiB`, 100% GPU resident on RTX 3050, `37.7 tok/s`, native tool calling + multimodal vision) with `qwen3.5:2b` (`2.50 GiB`, `52.4 tok/s`) as hardware-adaptive `Eco` fallback. Disabled blocking `<think>` by default in `Eco`/`Balanced` modes (`52×` faster TTFT: `154 ms` vs `8011 ms`).
- **Unified Orchestrator & Verification Engine:** Replaced fragmented dual executors (`core/executor.py`, `core/interpreter.py`, `core/feedback.py`) with `core/orchestrator.py`, `core/verifier.py`, `core/recovery.py`, and `core/intent.py`. Fixed broken `/api/test_connection` (`NameError`) and eliminated `task_steps` SQLite FK failures during standalone orchestrator invocations.
- **Document & Code Verification Hardenings:** Reopens generated `.docx`, `.xlsx`, `.pptx`, and `.pdf` deliverables on disk; rejects ellipses/placeholders; enforces exact PowerPoint slide counts; clamps 0-indexed LLM Excel chart columns and excludes trailing formula Total rows from charts; coerces JSON-stringified tool arrays (`test_cases`, `rows`, `slides`) natively in `ToolRegistry`.
- **Two-Phase Safe Organization & Zip-Slip Protection:** Enforced `organize_preview` -> HITL approval -> byte-verified `organize_apply`, explicit zip-slip traversal rejection, and OS credential/system-folder blocks (`C:\Windows`, `.ssh`, `.aws`).
- **Complete Desktop UI Redesign:** Replaced glassmorphic CDN-dependent frontend with an offline-first (`0` external requests, `132 KB`) Edge WebView2 shell (`pywebview` + `pystray`) featuring Obsidian Dark & Warm Ivory Light themes, Execution Inspector with Pause/Resume/Takeover/Stop, Artifact Workspace, FTS5 Memory CRUD, Storage Dry-Run/Clean, Hardware Diagnostics, and `Ctrl+K` Command Palette.
- **Voice & Audio Hygiene:** Added lazy CPU INT8 `faster-whisper` push-to-talk with 120s idle unload, offline Whisper pack guard, and async interruptible Windows SAPI TTS (`stop_speaking() < 500 ms`).

### Debloating & Removals
- Removed `llava:latest` (`4.41 GiB` reclaimed), ~`144 MB` unused `.venv` packages (`matplotlib`, `customtkinter`, `openai`, `google-genai`, `cryptography`, `duckduckgo_search`), legacy `ui/` folder, `installer/*.exe` stale binaries (`19.06 MB`), 14 duplicate Python modules, and stale tests.
- Consolidated persistence from fragmented JSON files into SQLite WAL + FTS5 + Windows DPAPI (`memory/database.py`).
