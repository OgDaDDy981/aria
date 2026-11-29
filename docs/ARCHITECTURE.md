# ARIA Architecture Specification (v5.1 Flagship)

## 1. System Overview
ARIA (**Autonomous Responsive Intelligent Agent**) is a local-first, offline-capable Windows 11 desktop software automation platform powered by native Ollama streaming tool-calling and multimodal vision, hosted inside a lightweight **Edge WebView2 (`pywebview`) + Flask loopback (`127.0.0.1:5050`)** desktop shell.

```
┌─────────────────────────────────────────────────────────────────────────┐
│               Windows 11 Native Desktop Shell (main.py)                 │
│   Edge WebView2 (pywebview) • Tray Icon (pystray) • Drag & Drop Bridge  │
├─────────────────────────────────────────────────────────────────────────┤
│   Offline Static SPA (web/: index.html, style.css, app.js)              │
│   Conversations Sidebar • Active-Task Banner • Inspector • Ctrl+K       │
└───────────────────────────────┬─────────────────────────────────────────┘
                                │ Loopback HTTP / Sequenced SSE (?after_seq)
┌───────────────────────────────▼─────────────────────────────────────────┐
│            Local API, Task & State Layer (server.py + task_manager)     │
│  Intent Routing • Ambiguity Check • HITL Gate • Pause/Takeover/Stop     │
├──────────────────┬─────────────────────────────┬────────────────────────┤
│  core/           │  models/                    │  safety/               │
│  • orchestrator  │  • ollama_client (httpx)    │  • Sandbox & Path Rules│
│  • intent        │  • inference_manager        │  • AST Python/C Guards │
│  • document_schema (Eco/Balanced/Perf +        │  • Artifact Path Guard │
│  • verifier      │     VRAM Idle Reaper)       │                        │
│  • recovery      │                             │  memory/               │
│  • content_validator (context-aware masking)   │  • database.py         │
│  • task_manager  │  Ollama 127.0.0.1:11434     │    (SQLite WAL + FTS5  │
│                  │  • qwen3.5:4b (Primary 4B)  │     + Conversations +  │
│  tools/          │  • qwen3.5:2b (Eco 2B)      │     Windows DPAPI)     │
│  • file_manager  │                             │  • logger.py (75MB cap)│
│  • office_suite (python-docx + Win32 Word COM) │                        │
│  • code_runner   │                             │                        │
│  • browser_ctrl  │                             │                        │
│  • desktop_auto  │                             │                        │
│  • system_info   │                             │                        │
│  • content_gen (single-call + sectioned retry) │                             │
└──────────────────┴─────────────────────────────┴────────────────────────┘
```

---

## 2. Core Execution Pipeline
1. **Deterministic Intent & Ambiguity Router (`core/intent.py`):** Evaluates trivial time/date, typos/informal phrasings, AST-verified arithmetic (`safe_eval_math`), system diagnostics, and known app launches locally (`0` LLM tokens). For self-contained document creation (`detect_document_request`), checks `detect_domain_ambiguity()` against thread history, FTS5 memory, and attachments before routing cleanly into the Single-Call Document Pipeline.
2. **Hardware-Aware Single-Model Lock (`models/inference_manager.py`):** Monitors `nvidia-smi` free VRAM (5s cache), RAM (`psutil`), and AC/battery power; dynamically adapts between `Eco` (`qwen3.5:2b`, `3072` ctx), `Balanced` (`qwen3.5:4b`, `4096` ctx), and `Performance` (`8192` ctx); enforces one VRAM-resident model at a time and reaps idle models automatically.
3. **Security & Approval Gate (`safety/security.py`):** Independently validates every file path, destructive command, Python AST node, C/C++ call, download URL scheme, artifact open/reveal path, and directory organization move (`PermissionLevel.AUTO | ASK | BLOCK`). High-risk operations emit SSE `permission_request` and suspend execution safely via `threading.Event` until approved/denied in the UI.
4. **Structured Single-Call Document Pipeline & ReAct Loop (`core/orchestrator.py`, `core/document_schema.py`):** Generates standard Word/PDF documents in `1` primary inference call (or sectioned calls for very long documents without regenerating valid sections), validates via context-aware `ContentValidator`, and renders deterministically via `office_suite` (or Win32 Word COM for open documents). Multi-tool workflows run inside bounded ReAct iterations with per-tool circuit breakers and progress watchdogs.
5. **Independent Verification (`core/verifier.py`):** Never trusts LLM claims alone — reopens created `.docx`, `.xlsx`, `.pptx`, and `.pdf` files from disk, validates word counts, rejects placeholders/ellipses, verifies slide counts/formulas/charts, checks compiled C binaries/test outputs, and registers verified outputs into SQLite `artifacts` bound to `conversation_id`.
6. **Controlled Error Recovery & State Reconciliation (`core/recovery.py`, `core/task_manager.py`):** Classifies deterministic vs transient errors (`classify_failure`), halts repeated deterministic failures without AI repair churn, reconciles interrupted tasks at startup (`INTERRUPTED`), and supports loss-free SSE replay (`?after_seq=`) + `/api/tasks/<id>/snapshot`.

---

## 3. Data & Storage Hygiene (`%USERPROFILE%\.aria`)
- `aria.db`: SQLite WAL database containing `conversations`, `tasks`, `task_steps`, `messages` (bound via `conversation_id`), `artifacts`, `preferences`, DPAPI-encrypted `secrets`, `memories` (`memories_fts` FTS5), `workflows`, and `audit_log` (capped at `5,000` rows). Clearing personal memory never removes conversations or messages.
- `logs/`: `RotatingFileHandler` capped at `5 MB × 10` (`75 MB` hard purge limit) with automated token/secret redaction.
- `temp/`, `cache/`, `screenshots/`: Auto-purged on startup after `24 h` and inspectable/cleanable via UI dry-run.
- `browser_profile/`: Dedicated Playwright automation context using system Edge/Chrome (`channel="msedge"`), avoiding duplicate browser downloads.
