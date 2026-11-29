# ARIA Architecture Specification (v3.0 Flagship)

## 1. System Overview
ARIA (**Autonomous Responsive Intelligent Agent**) is a local-first, offline-capable Windows 11 desktop software automation platform powered by native Ollama streaming tool-calling and multimodal vision, hosted inside a lightweight **Edge WebView2 (`pywebview`) + Flask loopback (`127.0.0.1:5050`)** desktop shell.

```
┌─────────────────────────────────────────────────────────────────────────┐
│               Windows 11 Native Desktop Shell (main.py)                 │
│   Edge WebView2 (pywebview) • Tray Icon (pystray) • Drag & Drop Bridge  │
├─────────────────────────────────────────────────────────────────────────┤
│   Offline Static SPA (web/: index.html, style.css, app.js — 132 KB)     │
│   Zero CDN Dependencies • Obsidian/Ivory Themes • Ctrl+K Palette • SSE  │
└───────────────────────────────┬─────────────────────────────────────────┘
                                │ Loopback HTTP / SSE (127.0.0.1:5050)
┌───────────────────────────────▼─────────────────────────────────────────┐
│                    Local API & Control Layer (server.py)                 │
│  Intent Fast-Paths • HITL Permission Bridge • Pause/Takeover/Stop • Voice│
├──────────────────┬─────────────────────────────┬────────────────────────┤
│  core/           │  models/                    │  safety/               │
│  • orchestrator  │  • ollama_client (httpx)    │  • Sandbox & Path Rules│
│  • intent        │  • inference_manager        │  • AST Python/C Guards │
│  • verifier      │    (Eco/Balanced/Perf +     │  • Prompt-Injection    │
│  • recovery      │     30s VRAM Idle Reaper)   │    Untrusted Wrapping  │
│  • content_val   │                             │                        │
│  • hardware/voice│  Ollama 127.0.0.1:11434     │  memory/               │
│                  │  • qwen3.5:4b (Primary 4B)  │  • database.py         │
│  tools/          │  • qwen3.5:2b (Eco 2B)      │    (SQLite WAL + FTS5  │
│  • file_manager  │                             │     + Windows DPAPI)   │
│  • office_suite  │                             │  • logger.py (75MB cap)│
│  • code_runner   │                             │                        │
│  • browser_ctrl  │                             │                        │
│  • desktop_auto  │                             │                        │
│  • system_info   │                             │                        │
│  • content_gen   │                             │                        │
└──────────────────┴─────────────────────────────┴────────────────────────┘
```

---

## 2. Core Execution Pipeline
1. **Deterministic Intent Router (`core/intent.py`):** Evaluates trivial time/date, AST-verified arithmetic (`safe_eval_math`), system diagnostics, and known app launches locally (`0` LLM tokens) before touching Ollama.
2. **Hardware-Aware Single-Model Lock (`models/inference_manager.py`):** Monitors `nvidia-smi` free VRAM (5s cache), RAM (`psutil`), and AC/battery power; dynamically adapts between `Eco` (`qwen3.5:2b`, `3072` ctx), `Balanced` (`qwen3.5:4b`, `4096` ctx), and `Performance` (`8192` ctx); enforces one VRAM-resident model at a time and reaps idle models automatically.
3. **Security & Approval Gate (`safety/security.py`):** Independently validates every file path, destructive command, Python AST node, C/C++ call, form submission, and directory organization move (`PermissionLevel.AUTO | ASK | BLOCK`). High-risk operations emit SSE `permission_request` and suspend execution safely via `threading.Event` until approved/denied in the UI.
4. **Native Tool-Calling & JSON Coercion (`core/orchestrator.py` + `tools/registry.py`):** Streams native Ollama `/api/chat` tool calls with instant socket abort on Emergency Stop, pause/resume/takeover barriers, step deduplication, and defensive string-JSON array/object coercion.
5. **Independent Verification (`core/verifier.py`):** Never trusts LLM claims alone — reopens created `.docx`, `.xlsx`, `.pptx`, and `.pdf` files from disk, validates word counts, rejects placeholders/ellipses, verifies slide counts/formulas/charts, checks compiled C binaries/test outputs, and registers verified outputs into SQLite `artifacts`.
6. **Controlled Error Recovery (`core/recovery.py`):** Attempts deterministic recovery first (e.g., restarting Ollama, retrying locked Office files with `_v2` suffix, transient timeouts) cleanly capped at `MAX_RETRIES = 2`.

---

## 3. Data & Storage Hygiene (`%USERPROFILE%\.aria`)
- `aria.db`: SQLite WAL database containing `preferences`, DPAPI-encrypted `secrets`, `tasks`, `task_steps`, `messages`, `artifacts`, `memories` (`memories_fts` FTS5 virtual table), `workflows`, and `audit_log` (capped at `5,000` rows).
- `logs/`: `RotatingFileHandler` capped at `5 MB × 10` (`75 MB` hard purge limit) with automated token/secret redaction.
- `temp/`, `cache/`, `screenshots/`: Auto-purged on startup after `24 h` and inspectable/cleanable via UI dry-run.
- `browser_profile/`: Dedicated Playwright automation context using system Edge/Chrome (`channel="msedge"`), avoiding duplicate browser downloads.
