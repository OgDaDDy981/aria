# ARIA Architecture Specification (v7.1 Offline Adaptive Canvas)

## 1. System Overview
ARIA (**Autonomous Responsive Intelligent Agent**) integrates three cohesive responsibilities inside a single local-first Windows 11 desktop application powered by Ollama (`qwen3.5:4b` primary, `qwen3.5:9b-text` optional large text model, `qwen3.5:2b` Eco fallback) and hosted via **Edge WebView2 (`pywebview`) + Flask loopback (`127.0.0.1:5050`)**:

- **ARIA Intelligence:** Hybrid deterministic + compact JSON routing across `IntentCategory` classes, exact entity preservation (`NamedEntity`), contextual polysemy & anaphora resolution (`TaskContract`, `resolve_contextual_topic`), deliverable separation (`DeliverableSpec`), exact spreadsheet ingestion (`.xlsx`/`.csv`), capability-aware visual synthesis (`COMPONENT_REGISTRY`), and compact task-specific prompting (`core/prompts.py`).
- **ARIA Operator:** Contract-constrained Windows desktop automation, visible/headless Chrome & Edge `BrowserControlTool` with DOM search/selection and HTML5 `<video>`/`<audio>` `currentTime` playback verification, deterministic Office document creation (`python-docx`, `openpyxl`, `python-pptx`, `reportlab`), C/C++/Python sandboxed execution, and objective capability-aware outcome verification (`VerificationEngine`, synchronized with `POST /api/messages/render_ack`).
- **ARIA Canvas:** Zero-CDN offline rendering suite (`web/vendor/` + `web/canvas/`, `web/canvas/*.js < 120,000 B`) backed by `GET /api/canvas/registry`, providing block-memoized streamed GFM Markdown (`marked` + `streamBlockCache`), sandboxed offline `KaTeX` equations, lazy `Prism` syntax highlighting (`Copy`/`Save`/`Run`), AST-sampled deterministic SVG math plots & `donut_chart`/XY data charts, generalized safe-AST parameterized `function_explorer` interactive math/parabola plotting (`widgets.js`, zero `eval()`, zero LLM calls on slider edits), cycle-aware flowcharts & node-edge `graph`/`array`-highlight SVGs (`diagrams.js`), adaptive `comparison`/`metric_summary`/`timeline`/`image_gallery` (`/api/local_image`), deterministic zero-LLM `quiz`/`flashcards`, and persistent SQLite `widget_state.by_key`.

```
┌─────────────────────────────────────────────────────────────────────────┐
│               Windows 11 Native Desktop Shell (main.py)                 │
│   Edge WebView2 (pywebview) • Tray Icon (pystray) • Drag & Drop Bridge  │
├─────────────────────────────────────────────────────────────────────────┤
│   Offline Static SPA & ARIA Canvas (web/index.html, app.js, canvas/*)   │
│   Editorial Prose • KaTeX • Lazy Prism • Native SVG Charts/Diagrams     │
│   13 Interactive Widgets • Activity Accordion • Smart Artifacts         │
└───────────────────────────────┬─────────────────────────────────────────┘
                                │ Loopback HTTP / Sequenced SSE (?after_seq)
┌───────────────────────────────▼─────────────────────────────────────────┐
│            Local API, Task & State Layer (server.py + task_manager)     │
│  Intent & TaskContract • Activity/Delta/Component Channels • HITL Gate  │
├──────────────────┬─────────────────────────────┬────────────────────────┤
│  core/           │  models/                    │  safety/               │
│  • contracts     │  • ollama_client (httpx)    │  • Sandbox & Path Rules│
│  • intent        │  • inference_manager        │  • AST Python/C Guards │
│  • prompts       │     (Eco/Balanced/Perf +    │  • Canvas Allowlist &  │
│  • canvas_schema │     VRAM Idle Reaper)       │    SafeMathExpression  │
│  • orchestrator  │                             │                        │
│  • verifier      │  Ollama 127.0.0.1:11434     │  memory/               │
│  • recovery      │  • qwen3.5:4b (Primary 4B)  │  • database.py         │
│  • task_manager  │  • qwen3.5:2b (Eco 2B)      │    (SQLite WAL + FTS5  │
│  tools/          │                             │     + Widget State +   │
│  • browser_ctrl  │  desktop/office/code/files  │     Windows DPAPI)     │
└──────────────────┴─────────────────────────────┴────────────────────────┘
```

---

## 2. Core Execution Pipeline
1. **Deterministic Intent & Ambiguity Router (`core/intent.py`):** Evaluates trivial time/date, typos/informal phrasings, AST-verified arithmetic (`safe_eval_math`), system diagnostics, and known app launches locally (`0` LLM tokens). For self-contained document creation (`detect_document_request`), checks `detect_domain_ambiguity()` against thread history, FTS5 memory, and attachments before routing cleanly into the Single-Call Document Pipeline.
2. **Hardware-Aware Single-Model Lock (`models/inference_manager.py`):** Monitors `nvidia-smi` free VRAM (5s cache), RAM (`psutil`), and AC/battery power; dynamically adapts between `Eco` (`qwen3.5:2b`, `3072` ctx), `Balanced` (`qwen3.5:4b`, `4096` ctx), and `Performance` (`8192` ctx); tracks exact ARIA-loaded model ownership (`_aria_loaded_models`) so model switching, idle reclamation, GPU pressure yielding, and shutdown unload **only** ARIA-owned models and preserve externally loaded Ollama models used by other applications.
3. **Security & Approval Gate (`safety/security.py`):** Independently validates every file path, destructive command, Python AST node, C/C++ call, download URL scheme, artifact open/reveal path, and directory organization move (`PermissionLevel.AUTO | ASK | BLOCK`). High-risk operations emit SSE `permission_request` and suspend execution safely via `threading.Event` until approved/denied in the UI.
4. **Structured Single-Call Document Pipeline & ReAct Loop (`core/orchestrator.py`, `core/document_schema.py`):** Generates standard Word/PDF documents in `1` primary inference call (or sectioned calls for very long documents without regenerating valid sections), validates via context-aware `ContentValidator`, and renders deterministically via `office_suite` (or Win32 Word COM for open documents). Multi-tool workflows run inside bounded ReAct iterations with per-tool circuit breakers and progress watchdogs.
5. **Independent Verification (`core/verifier.py`):** Never trusts LLM claims alone — reopens created `.docx`, `.xlsx`, `.pptx`, and `.pdf` files from disk, validates word counts, rejects placeholders/ellipses, verifies slide counts/formulas/charts, checks compiled C binaries/test outputs, and registers verified outputs into SQLite `artifacts` bound to `conversation_id`.
6. **Controlled Error Recovery & State Reconciliation (`core/recovery.py`, `core/task_manager.py`):** Classifies deterministic vs transient errors (`classify_failure`), halts repeated deterministic failures without AI repair churn, reconciles interrupted tasks at startup (`INTERRUPTED`), and supports loss-free SSE replay (`?after_seq=`) + `/api/tasks/<id>/snapshot`.

---

## 3. Data & Storage Hygiene (`%USERPROFILE%\.aria`)
- `aria.db`: SQLite WAL database containing `conversations`, `tasks`, `task_steps`, `messages` (bound via `conversation_id`), `artifacts`, `preferences`, DPAPI-encrypted `secrets`, `memories` (`memories_fts` FTS5), `workflows`, and `audit_log` (capped at `5,000` rows). Clearing personal memory never removes conversations or messages.
- `logs/`: `RotatingFileHandler` capped at `5 MB × 10` (`75 MB` hard purge limit) with automated token/secret redaction.
- `temp/`, `cache/`, `screenshots/`: Auto-purged on startup after `24 h` and inspectable/cleanable via UI dry-run.
- `browser_profile/`: Dedicated isolated Playwright automation context using system Edge/Chrome (`channel="msedge"`), avoiding duplicate browser downloads and keeping user logins/cookies/tabs separate by default. Optional loopback-only CDP handoff (`http://127.0.0.1:9222`) is available in Settings → Privacy & Sandbox.
- **Browser Interaction & Safety (`tools/browser_control.py`, `tools/win_pointer.py`):** Defaults to **Isolated Virtual Cursor** (does not move the real Windows pointer). In **Shared Physical Mouse** mode, ARIA verifies the target browser foreground HWND before moving/clicking, checks `click_os_cursor()` return status, separates actual coordinate movement (`moved`/`os_cursor_moved`) from arrival (`arrived`/`os_cursor_arrived`), and propagates task-specific Stop/Pause cancellation events through every movement step and immediately before clicking.
