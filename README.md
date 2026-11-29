# ARIA — Autonomous Responsive Intelligent Agent (v3.0)

**Local-First Autonomous Windows 11 Desktop Intelligence** designed around laptop hardware limits (Ryzen 5 / RTX 3050 6 GB VRAM / 16 GB RAM). Runs completely offline for core reasoning, document authoring, coding/debugging, file orchestration, desktop control, and browser automation — with **zero paid API keys** and **zero cloud telemetry**.

## Core Capabilities
- **Autonomous Tool Loop (`core/orchestrator.py`):** Native Ollama streaming tool calls (`qwen3.5:4b` primary, `qwen3.5:2b` Eco fallback), lightweight preview plans, instant sub-second Emergency Stop (`Esc`), Pause / Resume / Take-Over controls, and bounded deterministic error recovery (`core/recovery.py`).
- **Verified Office & Document Generation (`tools/office_suite.py`):** Creates styled `.docx`, `.xlsx` (with formulas like `=SUM(...)` + Bar/Pie/Line charts), exact-count `.pptx` decks, and ReportLab `.pdf` reports — every file is reopened from disk and validated against placeholders/ellipses before completion.
- **Coding, Compilation & Testing (`tools/code_runner.py`):** Writes, compiles (`gcc` / `g++`), runs, and validates Python, C, and C++ programs against automated test cases inside sandboxed folders.
- **Two-Phase File Organization & Archives (`tools/file_manager.py`):** Inspects folders, detects SHA-256 duplicates, prevents Zip-Slip extraction attacks, previews organization plans, obtains explicit Human-in-the-Loop approval, and verifies byte conservation.
- **Desktop & Browser Automation (`tools/desktop_automation.py`, `tools/browser_control.py`):** Direct Win32/UIA control, on-demand cropped UI vision, DuckDuckGo search extraction (`ddgs`), untrusted prompt-injection boundaries, and Playwright automation via your existing Microsoft Edge/Chrome browser.
- **Native Desktop Shell (`main.py`, `web/`):** Fast Edge WebView2 (`pywebview`) + tray (`pystray`) interface (`132 KB`, zero CDNs), Obsidian & Warm Ivory themes, live Execution Inspector, Artifact Workspace, FTS5 Memory CRUD, Storage Cleanup, and Local Voice (`faster-whisper` + Piper/Windows SAPI).

## Quick Start
1. Ensure [Ollama](https://ollama.com) is installed and run: `ollama pull qwen3.5:4b` (optional Eco fallback: `ollama pull qwen3.5:2b`).
2. Activate `.venv` (`pip install -r requirements.txt`) and launch `run.bat` or `.venv\Scripts\python.exe main.py`.

## Documentation & Reports
- [Installation Guide](docs/INSTALLATION.md)
- [Architecture Specification](docs/ARCHITECTURE.md)
- [Model Benchmark Report](docs/MODEL_BENCHMARK_REPORT.md)
- [Performance Report](docs/PERFORMANCE_REPORT.md)
- [Debloating & Cleanup Report](docs/CLEANUP_REPORT.md)
- [Design System](DESIGN.md)
- [Changelog](CHANGELOG.md)
