# ARIA — Autonomous Responsive Intelligent Agent (v7.1.0)

**Local-First Autonomous Windows 11 Desktop Intelligence** designed around laptop hardware limits (Ryzen 5 / RTX 3050 6 GB VRAM / 16 GB RAM). Runs completely offline for core reasoning, document authoring, coding/debugging, file orchestration, desktop control, and browser automation — with **zero paid API keys** and **zero cloud telemetry**.

## Core Capabilities
- **Autonomous Tool Loop (`core/orchestrator.py`):** Native Ollama streaming tool calls (`qwen3.5:4b` balanced/vision default, `qwen3.5:9b-text` optional high-memory text model, `qwen3.5:2b` Eco fallback), lightweight preview plans, instant Emergency Stop (`Esc`), Pause / Resume / Take-Over controls, and bounded deterministic error recovery (`core/recovery.py`).
- **Verified Office & Document Generation (`tools/office_suite.py`):** Creates styled `.docx`, `.xlsx` (with safe formulas + Bar/Pie/Line charts), exact-count `.pptx` decks, and PDF reports — every file is reopened from disk and validated before completion.
- **Coding, Compilation & Testing (`tools/code_runner.py`):** Writes, compiles (`gcc` / `g++`), runs, and validates Python, C, and C++ programs inside sandboxed folders with confirmation gates for risky scripts.
- **Two-Phase File Organization, Rollback & Vault (`tools/file_manager.py`, `core/workspace_rag.py`):** Inspects folders, detects duplicates, prevents Zip-Slip/zip-bomb extraction attacks, tracks reversible operations in an Undo Journal, and indexes local documents for offline retrieval.
- **Studio, Companion & Productivity (`web/atelier.js`, `safety/companion_auth.py`, `core/scheduler.py`, `core/task_queue.py`, `tools/mcp_client.py`):** Side-by-side Studio editor, QR-paired mobile companion, background task queue, routine scheduler, and optional stdio MCP client.
- **Desktop & Browser Automation (`tools/desktop_automation.py`, `tools/browser_control.py`):** Direct Win32/UIA control, on-demand cropped UI vision, DuckDuckGo search extraction (`ddgs`), prompt-injection boundaries, and Playwright automation via your existing Microsoft Edge/Chrome browser.
- **Native Desktop Shell (`main.py`, `web/`):** Edge WebView2 (`pywebview`) + tray (`pystray`) interface (~1.25 MB total local `web/` assets including vendored KaTeX/Prism/Marked, zero CDNs), Obsidian & Warm Porcelain themes, Artifacts workspace, Library (Memories, Bookmarks, Vault, Tasks, Undo Journal), and Local Voice (`faster-whisper` + Piper/Windows SAPI).

## Quick Start
1. Ensure [Ollama](https://ollama.com) is installed and run: `ollama pull qwen3.5:4b` (optional alternatives: `ollama pull qwen3.5:2b` for low VRAM, `ollama pull qwen3.5:9b-text` for >6 GB VRAM).
2. Activate `.venv` (`pip install -r requirements.txt`) and launch `run.bat` or `.venv\Scripts\python.exe main.py`.

## Documentation
- [Installation Guide](docs/INSTALLATION.md)
- [Architecture Specification](docs/ARCHITECTURE.md)
- [Design System](DESIGN.md)
- [Changelog](CHANGELOG.md)
