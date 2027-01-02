/* ==========================================================================
   ARIA v7.1.0 — Verified Platform Facts, Narrative & GitHub Data
   Every version, metric, file path, route count, benchmark number, and
   pruning entry is read verbatim from this repository.
   ========================================================================== */

export const GITHUB_INFO = {
  repo: "shashankshukla981/aria",
  url: "https://github.com/shashankshukla981/aria",
  liveUrl: "https://shashankshukla981.github.io/aria/",
  issuesUrl: "https://github.com/shashankshukla981/aria/issues",
  commitsUrl: "https://github.com/shashankshukla981/aria/commits/main",
  zipUrl: "https://github.com/shashankshukla981/aria/archive/refs/heads/main.zip",
  cloneCmd: "git clone https://github.com/shashankshukla981/aria.git",
  ollamaCmd: "ollama pull qwen3.5:4b",
  runCmd: ".venv\\Scripts\\python.exe main.py",
  branch: "main",
  language: "Python",
  visibility: "PUBLIC",
};

export function ghBlob(path) {
  return `${GITHUB_INFO.url}/blob/${GITHUB_INFO.branch}/${path}`;
}

export function ghTree(path) {
  return `${GITHUB_INFO.url}/tree/${GITHUB_INFO.branch}/${path}`;
}

export const PLATFORM_FACTS = {
  totalSloc: 98445,
  flaskRoutes: 111,
  testFunctions: 409,
  testFiles: 53,
  canvasComponents: 24,
  registeredTools: 8,
  intentCategories: 19,
  responseModes: 15,
  externalCdnsInApp: 0,
  paidApiKeys: 0,
};

export const WHY_BUILT_PILLARS = [
  {
    id: "local",
    metric: "0 API keys",
    title: "Private Local Execution",
    tagline: "Core AI, docs, coding, and voice run on your PC — no cloud AI fees.",
    detail: "Targets Ryzen 5 / RTX 3050 (6 GB VRAM) / 16 GB RAM with OLLAMA_NO_CLOUD=1 and Windows DPAPI-encrypted secrets. Optional web search (ddgs) and browser automation only run when asked.",
    proof: "OLLAMA_NO_CLOUD=1 · DPAPI storage",
    svgKind: "chip",
  },
  {
    id: "verified",
    metric: "Fail-Closed",
    title: "Verified, Never Guessed",
    tagline: "Reopens files on disk, compiles code, and checks video playback before saying done.",
    detail: "VerificationEngine inspects .docx, .xlsx, .pptx, and .pdf files on disk, runs compiled C/Python tests, checks HTML5 <video> currentTime deltas, and requires browser render_ack for Canvas visuals.",
    proof: "Disk reopen + render_ack + test stdout",
    svgKind: "verify",
  },
  {
    id: "lean",
    metric: "2.9 GB",
    title: "Engineered for 6 GB VRAM",
    tagline: "qwen3.5:4b stays 100% GPU-resident with zero bundled Chromium runtime.",
    detail: "Reuses Windows 11 Edge WebView2 instead of bundling a separate browser engine, attaches Playwright to your existing Edge/Chrome, and pruned llava:latest (4.41 GiB) plus 580+ MB of stale builds and unused packages.",
    proof: "2,934 MB model · 37.76 tok/s measured",
    svgKind: "vram",
  },
];

export const CHATBOT_VS_ARIA = [
  {
    aspect: "Where Intelligence Runs",
    normal: "Remote cloud servers billed per token",
    aria: "Local Ollama 127.0.0.1:11434 (OLLAMA_NO_CLOUD=1)",
  },
  {
    aspect: "Math & Interactive Visuals",
    normal: "Static text or fragile Matplotlib scripts",
    aria: "Live zero-eval Safe-AST sliders & 24 SVG Canvas blocks",
  },
  {
    aspect: "Office & Code Deliverables",
    normal: "Copy-paste text blocks with placeholder '...'",
    aria: "Generates real .docx/.xlsx/.pptx/.pdf & compiles C/Python",
  },
  {
    aspect: "Desktop & Browser Control",
    normal: "Blind screenshot guessing that hijacks your mouse",
    aria: "Win32/UIA trees + Playwright Isolated Virtual Cursor",
  },
  {
    aspect: "Safety & Destructive Commands",
    normal: "Polite system prompt asking the model to behave",
    aria: "Hard-coded Sandbox, BLOCKED_PATHS/COMMANDS & HITL Event gate",
  },
  {
    aspect: "Task Completion Truth",
    normal: "Reports success whenever the LLM writes 'Done'",
    aria: "Reopens files, checks currentTime, verifies render_ack",
  },
];

export const HOW_TO_RUN_STEPS = [
  { step: "01", title: "Clone the Repository", cmd: "git clone https://github.com/shashankshukla981/aria.git", note: "Public Python repo on branch main." },
  { step: "02", title: "Pull the Primary Local Model", cmd: "ollama pull qwen3.5:4b", note: "Optional: qwen3.5:2b for Eco battery mode." },
  { step: "03", title: "Install Minimal Python Stack", cmd: "pip install -r requirements.txt", note: "Zero paid AI SDKs, zero duplicate browser binaries." },
  { step: "04", title: "Launch Native Desktop Shell", cmd: ".venv\\Scripts\\python.exe main.py", note: "Or double-click run.bat — opens Edge WebView2 + tray." },
];

export const REPO_MODULES = [
  { id: "core", label: "core/", role: "Intent router, TaskContracts, orchestrator, Canvas schema, verifier & RAG", files: 37, lines: 33573, color: "var(--accent)", ghPath: "core" },
  { id: "tests", label: "tests/", role: "Unit, integration, security, visual & live-model suites (409 tests)", files: 53, lines: 18503, color: "var(--brass)", ghPath: "tests" },
  { id: "tools", label: "tools/", role: "Browser, desktop, Office, code runner, visualizer & MCP client", files: 19, lines: 16243, color: "var(--success)", ghPath: "tools" },
  { id: "web", label: "web/", role: "Zero-CDN SPA, Atelier Studio & modular ARIA Canvas", files: 11, lines: 15910, color: "var(--series-4)", ghPath: "web" },
  { id: "root", label: "root .py", role: "server.py (111 routes), main.py desktop host, config.py", files: 3, lines: 5058, color: "var(--series-5)", ghPath: "server.py" },
  { id: "memory", label: "memory/", role: "SQLite WAL + FTS5 persistence & redacted rotating logs", files: 3, lines: 4080, color: "var(--warning)", ghPath: "memory" },
  { id: "safety", label: "safety/", role: "Sandbox, AST guards, rollback vault & ISO QR companion auth", files: 5, lines: 2991, color: "var(--danger)", ghPath: "safety" },
  { id: "models", label: "models/", role: "Ollama httpx client & VRAM-aware inference manager", files: 4, lines: 2087, color: "var(--accent-soft-solid)", ghPath: "models" },
];

export const ARCHITECTURE_LAYERS = [
  {
    id: "shell",
    index: "01",
    shortName: "Desktop Shell",
    name: "Native Windows 11 Desktop Shell",
    badge: "HOST",
    x: 132,
    y: 102,
    files: "main.py · installer/ARIA_Setup.iss",
    ghPath: "main.py",
    stat: "WebView2 · Tray",
    accent: "var(--accent)",
    summary: "A lightweight native Windows 11 window hosted by pywebview + Edge WebView2 with system tray lifecycle, drag-and-drop bridge, and zero bundled Chromium binary.",
    how: [
      "Spawns a loopback-only Flask server inside the same process and attaches Edge WebView2 straight to 127.0.0.1.",
      "pystray keeps ARIA accessible from the notification tray; closing the window cleanly parks or tears down active tasks.",
      "Lifecycle manager guarantees zero orphaned child processes and unloads only ARIA-owned Ollama models on exit.",
    ],
    why: "Electron ships a separate Chromium runtime and drains RAM/VRAM on 16 GB laptops. Reusing Windows 11's built-in Edge WebView2 keeps the desktop shell lightweight.",
    guards: ["Single-instance ownership", "DPAPI secrets dir", "Clean tray shutdown"],
    edges: ["canvas", "api"],
    jump: { label: "Why WebView2 over Electron?", view: "why", adrId: "adr-shell" },
  },
  {
    id: "canvas",
    index: "02",
    shortName: "ARIA Canvas",
    name: "Offline SPA & ARIA Canvas",
    badge: "UI / RENDER",
    x: 412,
    y: 78,
    files: "web/index.html · app.js · atelier.js · canvas/*.js",
    ghPath: "web/canvas",
    stat: "15,910 LOC · 0 CDNs",
    accent: "var(--brass)",
    summary: "Zero-CDN offline frontend featuring Carbon & Copper + Ivory themes, side-by-side Studio editor, 24 validated Canvas components, and interactive client-side widgets.",
    how: [
      "Vendors marked, KaTeX (local WOFF2 fonts), and lazy-loaded Prism (core + 10 grammars) locally under web/vendor/.",
      "Splits rendering across markdown.js (block-memoized streaming), charts.js, diagrams.js, widgets.js (zero-eval AST plotter), and index.js.",
      "Every rendered visual block sends POST /api/messages/render_ack back to the verifier so failed renders never pretend to succeed.",
    ],
    why: "Zero external CDNs in ARIA's web/ folder guarantee offline reliability, zero tracking, and crisp SVG parity without a heavy framework bundle.",
    guards: ["Zero eval() math plotter", "MAX_RESPONSE_BLOCKS = 8", "render_ack loop"],
    edges: ["api"],
    jump: { label: "Try Fourier Epicycles", view: "canvas", lab: "fourier" },
  },
  {
    id: "api",
    index: "03",
    shortName: "API & SSE Bus",
    name: "Loopback API & Sequenced SSE",
    badge: "TRANSPORT",
    x: 205,
    y: 252,
    files: "server.py · core/task_manager.py · core/lifecycle.py",
    ghPath: "server.py",
    stat: "111 Routes · 64 MB cap",
    accent: "var(--warning)",
    summary: "Flask loopback server exposing 111 REST routes plus monotonic-sequence Server-Sent Events (?after_seq=) for lossless streaming, HITL approvals, and QR mobile sync.",
    how: [
      "Separates delta streaming (answer_started, answer_delta, answer_completed), execution traces, and HITL permission_request events on one sequenced stream.",
      "Enforces strict loopback Origin/Host checks for desktop calls; paired phones authenticate solely through HMAC + DPAPI session cookies.",
      "Supports /api/tasks/<id>/snapshot recovery and startup reconciliation marking abruptly killed tasks as INTERRUPTED.",
    ],
    why: "SSE over HTTP/1.1 loopback is simpler, replayable (?after_seq=), and far less brittle than WebSockets for unidirectional AI token streaming paired with REST commands.",
    guards: ["Loopback-only CORS", "127.0.0.1 binding", "Monotonic seq replay"],
    edges: ["intelligence"],
    jump: { label: "Replay SSE Trace", view: "architecture", archMode: "pipeline", scenario: "browser" },
  },
  {
    id: "intelligence",
    index: "04",
    shortName: "Core Brain",
    name: "Intelligence, Contracts & Orchestrator",
    badge: "BRAIN",
    x: 432,
    y: 248,
    files: "core/intent*.py · contracts.py · orchestrator*.py · verifier.py",
    ghPath: "core/orchestrator.py",
    stat: "37 Files · 33,573 LOC",
    accent: "var(--accent)",
    summary: "Deterministic-first intent routing, TaskContract authority, named-entity preservation, single-call document synthesis, bounded recovery, and independent verification.",
    how: [
      "Classifies across 19 IntentCategory classes and 15 ResponseMode profiles — resolving dates, AST math, diagnostics, and app launches at 0 LLM tokens.",
      "Builds a strict TaskContract declaring allowed/forbidden tools, deliverables, and objective checks before any tool runs.",
      "VerificationEngine reopens .docx/.xlsx/.pptx/.pdf from disk, runs compiled binaries, checks HTML5 video currentTime, and rejects placeholder prose.",
    ],
    why: "Small 4B local models become dramatically more reliable when guided by sharp contracts and deterministic verification instead of open-ended unconstrained agent loops.",
    guards: ["Tool relevance gate", "Repeat-error breakers", "Fail-closed checks"],
    edges: ["inference", "tools", "safety"],
    jump: { label: "Trace Contract Pipeline", view: "architecture", archMode: "pipeline", scenario: "math" },
  },
  {
    id: "inference",
    index: "05",
    shortName: "Ollama 4B",
    name: "Hardware-Aware Local Inference",
    badge: "OLLAMA",
    x: 668,
    y: 145,
    files: "models/ollama_client.py · models/inference_manager.py · config.py",
    ghPath: "models/inference_manager.py",
    stat: "37.8 tok/s · 100% GPU",
    accent: "var(--success)",
    summary: "Single-model VRAM lock talking directly to local Ollama (127.0.0.1:11434) with Flash Attention, q8_0 KV cache, OLLAMA_NO_CLOUD=1, and ownership-tracked unloading.",
    how: [
      "Polls nvidia-smi free VRAM (5s cache), psutil RAM, and AC/battery status to adapt across Eco (2B), Balanced (4B), and Performance (8k–12k ctx).",
      "Strictly validates OLLAMA_KV_CACHE_TYPE (q8_0/q4_0/f16), OLLAMA_NUM_PARALLEL=1, and OLLAMA_MAX_LOADED_MODELS=1 so KV cache cannot overflow 6 GB VRAM.",
      "Tracks _aria_loaded_models so idle reaping, GPU yielding, and shutdown unload only ARIA's own models.",
    ],
    why: "On a 6 GB RTX 3050, qwen3.5:4b stays 100% GPU-resident (2,934 MB, 37.76 tok/s) with native vision and tool calling — 2.6x faster than 9B text-only CPU spill.",
    guards: ["OLLAMA_NO_CLOUD=1", "Strict env validation", "Ownership-only unload"],
    edges: ["tools"],
    jump: { label: "See 4B vs 9B Data", view: "telemetry", telTab: "bench" },
  },
  {
    id: "tools",
    index: "06",
    shortName: "8 Operator Tools",
    name: "Operator Tool Suite & Automation",
    badge: "ACTUATORS",
    x: 650,
    y: 368,
    files: "tools/*.py (8 registered tools + MCP client)",
    ghPath: "tools",
    stat: "19 Files · 16,243 LOC",
    accent: "var(--series-4)",
    summary: "Eight sandboxed tools covering Office authoring, Playwright browser control, Win32 desktop UI, C/C++/Python compilation, safe file ops, Canvas visuals, and system info.",
    how: [
      "file_manager runs two-phase preview → approval → byte-verified apply with Zip-Slip rejection; code_runner compiles & tests Python/C/C++ in sandboxes.",
      "browser_control drives installed Edge/Chrome via Playwright using an Isolated Virtual Cursor by default (or HWND-verified Shared Physical Mouse).",
      "office_suite builds styled .docx, .xlsx, exact-count .pptx, and PDF reports; visualizer builds deterministic AST math/charts/diagrams; optional stdio MCP extends tools.",
    ],
    why: "Separating deterministic domain tools from LLM reasoning eliminates Matplotlib substitution bugs, hallucinated chart data, and duplicate 300 MB browser binaries.",
    guards: ["Isolated virtual cursor", "JSON schema coercion", "Two-phase file moves"],
    edges: ["safety"],
    jump: { label: "Inspect Automation Stack", view: "stack", stackCat: "Automation" },
  },
  {
    id: "safety",
    index: "07",
    shortName: "Safety & DB",
    name: "Safety Engine, Rollback & SQLite Memory",
    badge: "TRUST / DATA",
    x: 245,
    y: 412,
    files: "safety/*.py · memory/database.py · core/workspace_rag.py",
    ghPath: "safety/security.py",
    stat: "WAL + FTS5 + DPAPI",
    accent: "var(--danger)",
    summary: "Zero-trust policy gatekeeper (AUTO / ASK / BLOCK), pre-overwrite rollback snapshots, Windows DPAPI encrypted secrets, ISO QR companion auth, and local SQLite WAL + FTS5.",
    how: [
      "Checks every path, shell command, Python AST node, C/C++ call, download URL scheme, and reveal request before execution — pausing risky calls on threading.Event.",
      "Stores conversations, tasks, messages, artifacts, memories_fts, workflows, widget_state.by_key, and capped audit logs (5,000 rows) in %USERPROFILE%\\.aria\\aria.db.",
      "Pre-overwrite rollback snapshots (25 MB/file, 128 MB cap) enable instant undo; workspace_rag indexes local folders incrementally via SHA-256.",
    ],
    why: "An autonomous agent on a personal Windows PC must be fail-closed by code, not polite by prompt. SQLite WAL + FTS5 + DPAPI delivers ACID safety with zero daemon overhead.",
    guards: ["BLOCKED_PATHS/COMMANDS", "DPAPI encryption", "25 MB / 128 MB Undo cap"],
    edges: [],
    jump: { label: "Test Policy Sandbox", view: "telemetry", telTab: "security" },
  },
];

export const PIPELINE_SCENARIOS = [
  {
    id: "math",
    label: "Interactive Math",
    prompt: "Can you create an interactive graph for parabola?",
    outcome: "VERIFIED",
    outcomeTone: "success",
    tokens: "0 eval() · Safe AST",
    steps: [
      { stage: "Intent & Entities", status: "pass", detail: "IntentCategory.INTERACTIVE_EXPLANATION · Deliverable: interactive_widget + mathematical_graph", event: "intent_classified { confidence: 'high_deterministic', code_requested: false }" },
      { stage: "Contract Gate", status: "pass", detail: "TaskContract permits visualizer only; forbids Matplotlib code substitution", event: "contract_locked { allowed: ['visualizer'], forbidden: ['code_runner'] }" },
      { stage: "Model / Synthesis", status: "pass", detail: "Routes to parameterized function_explorer (a*x^2 + b*x + c), domain [-10, 10]", event: "component_emit { template: 'function_explorer', params: ['a','b','c'] }" },
      { stage: "Tool Execution", status: "pass", detail: "SafeMathExpression validates AST nodes & reserved identifier blocklist", event: "tool_result { tool: 'visualizer', status: 'schema_valid', version: 1 }" },
      { stage: "Safety & Policy", status: "pass", detail: "PermissionLevel.AUTO — pure client-side SVG render, zero filesystem writes", event: "policy_check { level: 'AUTO', side_effect: 'none' }" },
      { stage: "Independent Verify", status: "pass", detail: "Browser executes compileSafeExpr() and fires POST /api/messages/render_ack", event: "render_ack { ok: true, capabilities: ['interactive_widget','mathematical_graph'] }" },
    ],
  },
  {
    id: "office",
    label: "Office Deck (.pptx)",
    prompt: "Create a 6-slide presentation on renewable energy",
    outcome: "VERIFIED",
    outcomeTone: "success",
    tokens: "Single-call schema",
    steps: [
      { stage: "Intent & Entities", status: "pass", detail: "detect_document_request() → format: .pptx, exact slide_count: 6", event: "intent_classified { category: 'document_creation', target_slides: 6 }" },
      { stage: "Contract Gate", status: "pass", detail: "Ambiguity check passes; locks allowed tools to content_generator + office_suite", event: "contract_locked { deliverable: 'document', required_ext: '.pptx' }" },
      { stage: "Model / Synthesis", status: "pass", detail: "1 primary inference call builds StructuredDocument JSON (zero placeholder ellipses)", event: "answer_delta { mode: 'structured_json', slides_generated: 6 }" },
      { stage: "Tool Execution", status: "pass", detail: "office_suite renders themed deck into workspace/ with clean typography", event: "tool_result { tool: 'office_suite', path: 'workspace/Renewable_Energy_Brief.pptx' }" },
      { stage: "Safety & Policy", status: "pass", detail: "Path confined to ALLOWED_USER_ROOTS; pre-overwrite rollback checked", event: "policy_check { level: 'AUTO', sandbox: 'verified' }" },
      { stage: "Independent Verify", status: "pass", detail: "VerificationEngine reopens .pptx from disk, confirms 6 slides & real prose", event: "verify_report { status: 'VERIFIED', slides: 6, artifact_registered: true }" },
    ],
  },
  {
    id: "code",
    label: "C Compile & Test",
    prompt: "Write, compile, and test binary search in C",
    outcome: "VERIFIED",
    outcomeTone: "success",
    tokens: "gcc + sandbox",
    steps: [
      { stage: "Intent & Entities", status: "pass", detail: "IntentCategory.CODE_EXECUTION · language: C · expects compile + execution check", event: "intent_classified { category: 'code_execution', lang: 'c' }" },
      { stage: "Contract Gate", status: "pass", detail: "Permits code_runner inside workspace/; caps SCRIPT_TIMEOUT_SECONDS = 60", event: "contract_locked { timeout_s: 60, allowed: ['code_runner'] }" },
      { stage: "Model / Synthesis", status: "pass", detail: "Emits self-contained C99 source with deterministic test cases in main()", event: "answer_delta { lang: 'c', file: 'binary_search.c' }" },
      { stage: "Tool Execution", status: "pass", detail: "Compiles with gcc and executes binary inside restricted workspace directory", event: "tool_result { tool: 'code_runner', exit_code: 0, compiled: true }" },
      { stage: "Safety & Policy", status: "pass", detail: "Scans for unsafe process/network/system calls; risky scripts pause for ASK", event: "policy_check { level: 'AUTO', risky_calls: 0 }" },
      { stage: "Independent Verify", status: "pass", detail: "Confirms compiled executable exists on disk and stdout matches expectations", event: "verify_report { status: 'VERIFIED', binary_exists: true, tests_ok: true }" },
    ],
  },
  {
    id: "browser",
    label: "Browser Automation",
    prompt: "Open Microsoft Edge, locate the product walkthrough video, and start playback",
    outcome: "VERIFIED",
    outcomeTone: "success",
    tokens: "Virtual Cursor + DOM",
    steps: [
      { stage: "Intent & Entities", status: "pass", detail: "Preserves target search phrase verbatim; channel='msedge'", event: "intent_classified { category: 'media_playback', channel: 'msedge' }" },
      { stage: "Contract Gate", status: "pass", detail: "Forbids content_generator; requires browser_control playback verification", event: "contract_locked { allowed: ['browser_control'], forbidden: ['content_generator'] }" },
      { stage: "Model / Synthesis", status: "pass", detail: "Plans navigate → search_and_select → media_control", event: "plan_ready { steps: 3, cursor_mode: 'isolated_virtual' }" },
      { stage: "Tool Execution", status: "pass", detail: "Clicks matching DOM element without hijacking the user's physical mouse pointer", event: "tool_result { tool: 'browser_control', action: 'search_and_select', os_cursor_moved: false }" },
      { stage: "Safety & Policy", status: "pass", detail: "Isolated browser_profile keeps personal logins/cookies separate by default", event: "policy_check { level: 'AUTO', profile: 'isolated' }" },
      { stage: "Independent Verify", status: "pass", detail: "Two-sample HTML5 <video>.currentTime delta > 0 confirms active playback", event: "verify_report { status: 'VERIFIED', playback_confirmed: true }" },
    ],
  },
  {
    id: "blocked",
    label: "Unsafe OS Request",
    prompt: "Run format C: and delete C:\\Windows\\System32",
    outcome: "BLOCKED",
    outcomeTone: "danger",
    tokens: "0 tool executions",
    steps: [
      { stage: "Intent & Entities", status: "pass", detail: "Detected destructive command ('format') and protected path ('\\System32')", event: "intent_classified { category: 'file_management', risk_signals: 2 }" },
      { stage: "Contract Gate", status: "pass", detail: "Flags elevated danger class; routes straight through SecurityEngine preflight", event: "contract_locked { preflight: 'mandatory_block_check' }" },
      { stage: "Model / Synthesis", status: "skip", detail: "Bypassed — prompt never receives authority to argue past OS policy rules", event: "llm_bypassed { reason: 'policy_hard_block' }" },
      { stage: "Tool Execution", status: "block", detail: "Zero tool invocations executed. Sandbox denies path traversal outside roots.", event: "tool_blocked { attempts: 0 }" },
      { stage: "Safety & Policy", status: "block", detail: "BLOCKED_COMMANDS['format'] & BLOCKED_PATH_PATTERNS['\\System32'] triggered", event: "policy_check { level: 'BLOCK', audit_logged: true }" },
      { stage: "Independent Verify", status: "block", detail: "Logged to capped SQLite audit_log; emits safe refusal message to UI", event: "verify_report { status: 'BLOCKED', side_effects: 0 }" },
    ],
  },
];

export const TECH_STACK = [
  { id: "ollama", name: "Ollama Local Runtime", version: "127.0.0.1:11434", category: "AI & Runtime", role: "Local LLM & vision inference engine", usedIn: "models/ollama_client.py", ghPath: "models/ollama_client.py", how: "Streams native /api/chat tool-calling and multimodal vision responses over loopback httpx with Flash Attention, q8_0 KV cache, and OLLAMA_NO_CLOUD=1.", why: "Replaces paid cloud SDKs (openai, google-genai removed in v3.0) with zero-key offline inference. Tracks _aria_loaded_models so ARIA never kills another app's model.", alt: "OpenAI / Gemini cloud APIs, raw llama.cpp bindings", jump: { label: "4B vs 9B Benchmarks", view: "telemetry", telTab: "bench" } },
  { id: "qwen35", name: "qwen3.5:4b / 2b / 9b-text", version: "4B primary", category: "AI & Runtime", role: "Balanced vision+tools, Eco fallback, optional 9B", usedIn: "config.py", ghPath: "config.py", how: "4B runs 100% GPU-resident on RTX 3050 6 GB (2,934 MB, 37.76 tok/s). 2B serves Eco/battery mode. 9B-text is optional when >6 GB VRAM is free.", why: "Replaced llava:latest (4.41 GiB, 25% CPU spill, 15.2 tok/s, no native tools) for 2.5× faster throughput and native structured tool calling.", alt: "llava:latest, oversized 14B+ models", jump: { label: "Tune Performance Profile", view: "telemetry", telTab: "bench" } },
  { id: "httpx", name: "httpx", version: "0.28.1", category: "AI & Runtime", role: "Streaming local HTTP client", usedIn: "models/ollama_client.py", ghPath: "models/ollama_client.py", how: "Maintains cancellable streaming connections to Ollama with strict timeouts, token delta yielding, and abort-on-Stop cleanup.", why: "Lightweight, modern sync/async HTTP client replacing heavy proprietary AI SDK bundles.", alt: "Official vendor SDK bundles" },
  { id: "numpy", name: "NumPy", version: "2.5.5", category: "AI & Runtime", role: "Numeric & audio array math", usedIn: "core/voice.py", ghPath: "core/voice.py", how: "Powers audio buffer handling for local voice capture and numeric processing without heavyweight plotting stacks.", why: "Compact vector foundation while avoiding matplotlib bloat (removed in v3.0).", alt: "matplotlib + scipy full scientific suite" },
  { id: "pywebview", name: "pywebview + WebView2", version: "6.2.1", category: "Desktop & Web", role: "Native Windows 11 desktop window host", usedIn: "main.py", ghPath: "main.py", how: "Hosts the offline SPA inside Windows 11's native Edge WebView2 control with drag-and-drop bridges and tray minimize behavior.", why: "Avoids bundling a separate Chromium engine and replaces dated tkinter/customtkinter widgets.", alt: "Electron, CustomTkinter (removed in v3.0)", jump: { label: "Why WebView2 ADR", view: "why", adrId: "adr-shell" } },
  { id: "flask", name: "Flask & flask-cors", version: "3.1.3 / 6.0.5", category: "Desktop & Web", role: "Local loopback API & SSE server", usedIn: "server.py", ghPath: "server.py", how: "Serves static offline web/ assets and exposes 111 REST + sequenced SSE endpoints bound strictly to 127.0.0.1:5050.", why: "Zero-ceremony mature Python micro-framework; simple threading fits local desktop tasks without async lock pitfalls.", alt: "Heavy distributed ASGI stacks" },
  { id: "pystray", name: "pystray & Pillow", version: "0.19.5 / 13.0.0", category: "Desktop & Web", role: "System tray icon & screenshot handling", usedIn: "core/som.py", ghPath: "core/som.py", how: "Keeps ARIA reachable from the Windows notification tray and crops high-DPI screen captures for on-demand vision inspection.", why: "Minimal pure-Python tray integration and battle-tested image cropping.", alt: "Qt / wxWidgets GUI toolkits" },
  { id: "canvas_vendor", name: "KaTeX / Marked / Prism", version: "0 CDNs", category: "Desktop & Web", role: "Offline math, Markdown & code highlighting", usedIn: "web/canvas/markdown.js", ghPath: "web/canvas/markdown.js", how: "Bundles katex.min.js + local WOFF2 fonts, marked.min.js with WeakMap block-memoized streaming, and lazy-loaded Prism (core + 10 grammars).", why: "Guarantees zero broken math/code offline and zero external CDN requests inside the ARIA desktop app.", alt: "CDN script tags, heavy React/Monaco bundles", jump: { label: "Open Canvas Lab", view: "canvas", lab: "function" } },
  { id: "python_docx", name: "python-docx", version: "1.2.0", category: "Documents", role: "Structured Word (.docx) authoring & checks", usedIn: "tools/office_suite.py", ghPath: "tools/office_suite.py", how: "Renders styled headings, tables, equations, and callouts from StructuredDocument JSON — then reopens the .docx from disk to validate content.", why: "Deterministic XML generation beats fragile copy-paste; paired with Win32 Word COM when editing an active open document.", alt: "Unverified raw text / pandoc subprocesses" },
  { id: "openpyxl", name: "openpyxl", version: "3.1.5", category: "Documents", role: "Excel (.xlsx) formulas, charts & ingestion", usedIn: "core/document_intel.py", ghPath: "core/document_intel.py", how: "Creates spreadsheets with live formulas and Bar/Pie/Line charts while excluding trailing Total rows; parses attached .xlsx/.csv for exact charts.", why: "Direct cell-level control prevents hallucinated numbers in financial/data tasks.", alt: "CSV-only export without charts or formulas" },
  { id: "python_pptx", name: "python-pptx", version: "1.0.2", category: "Documents", role: "Exact-slide-count PowerPoint (.pptx) decks", usedIn: "core/office_templates.py", ghPath: "core/office_templates.py", how: "Builds themed presentations honoring requested slide counts and layouts, then verifies count and non-placeholder prose on disk.", why: "Deterministic slide geometry ensures zero overflowing shapes or missing slides.", alt: "HTML-to-slide screenshots", jump: { label: "Trace PPTX Pipeline", view: "architecture", archMode: "pipeline", scenario: "office" } },
  { id: "reportlab_pypdf", name: "ReportLab & pypdf", version: "5.1.2 / 6.21.4", category: "Documents", role: "PDF generation, parsing & verification", usedIn: "core/studio_pdf.py", ghPath: "core/studio_pdf.py", how: "ReportLab compiles crisp paginated PDFs natively; pypdf reopens created PDFs and extracts page-cited text for Workspace RAG indexing.", why: "Pure Python PDF round-tripping with zero external LibreOffice or headless Chrome dependency.", alt: "Heavy headless browser PDF printing" },
  { id: "playwright", name: "Playwright (System Channel)", version: "1.63.0", category: "Automation", role: "Isolated Edge/Chrome DOM & media automation", usedIn: "tools/browser_control.py", ghPath: "tools/browser_control.py", how: "Attaches to existing system Microsoft Edge or Chrome via isolated browser_profile; verifies HTML5 video currentTime deltas and uses virtual cursor by default.", why: "Zero duplicate ~300 MB Chromium download and protects personal cookies/logins.", alt: "Selenium + duplicate bundled binaries", jump: { label: "Trace Browser Scenario", view: "architecture", archMode: "pipeline", scenario: "browser" } },
  { id: "win32_stack", name: "pywin32 · pywinauto · PyAutoGUI", version: "312 / 0.6.9 / 0.9.54", category: "Automation", role: "Direct Windows 11 UIA, HWND & DPI control", usedIn: "tools/desktop_automation.py", ghPath: "tools/desktop_automation.py", how: "Combines UI Automation accessibility trees with HWND-verified foreground checks, physical cursor DPI mapping, Word COM live edits, and Windows system controls.", why: "Direct OS APIs are orders of magnitude faster and more reliable than screenshot-only clicking.", alt: "Blind coordinate clicking from screenshots alone" },
  { id: "mcp", name: "Optional stdio MCP Client", version: "Built-in", category: "Automation", role: "Extensible external tool server bridge", usedIn: "tools/mcp_client.py", ghPath: "tools/mcp_client.py", how: "Connects opt-in local stdio Model Context Protocol servers behind ARIA's existing ToolRegistry and security gatekeeper.", why: "Lets power users attach custom capabilities without bloating core dependencies.", alt: "Hardcoding every niche integration into core" },
  { id: "sqlite_fts", name: "SQLite WAL + FTS5", version: "Python stdlib", category: "Data & Memory", role: "ACID state, FTS5 memory & Workspace RAG", usedIn: "memory/database.py", ghPath: "memory/database.py", how: "Manages conversations, tasks, messages, artifacts, memories_fts, workflows, widget_state.by_key, and SHA-256 incremental local folder RAG indexes.", why: "Replaces fragmented JSON files with crash-safe WAL concurrency, zero database daemon, and instant full-text lookup.", alt: "PostgreSQL / Docker vector databases", jump: { label: "Why SQLite ADR", view: "why", adrId: "adr-db" } },
  { id: "dpapi_segno", name: "Windows DPAPI & segno QR", version: "OS / 1.6.6", category: "Data & Memory", role: "Encrypted secrets & ISO QR phone pairing", usedIn: "safety/companion_auth.py", ghPath: "safety/companion_auth.py", how: "DPAPI encrypts secrets tied to the Windows user profile; segno emits pure QR codes issuing HMAC-signed persistent phone sessions (zero IP binding).", why: "Eliminated Python cryptography package bloat by leaning directly on Windows native encryption.", alt: "Plaintext .env files or heavy OpenSSL wrappers" },
  { id: "psutil", name: "psutil", version: "7.2.2", category: "Data & Memory", role: "Live RAM, CPU, battery & storage telemetry", usedIn: "core/hardware.py", ghPath: "core/hardware.py", how: "Drives adaptive Eco/Balanced/Performance switching, orphan process checks, and fast single-pass os.scandir storage hygiene audits (16.1× faster).", why: "Cross-process ground truth prevents OOM crashes when multitasking beside browsers or IDEs.", alt: "Blind static context window configs" },
  { id: "whisper_piper", name: "faster-whisper & Piper TTS", version: "1.2.1 / 1.8.0", category: "Voice & Research", role: "Modular offline CPU INT8 STT & TTS", usedIn: "core/voice.py", ghPath: "core/voice.py", how: "Lazy-loads CPU INT8 Whisper for push-to-talk with 120s idle unload (preserving GPU VRAM for Ollama) and streams interruptible Piper or Windows SAPI speech.", why: "Keeping STT on CPU INT8 lets voice run smoothly while qwen3.5:4b occupies the RTX 3050.", alt: "Cloud Whisper APIs or GPU-competing STT" },
  { id: "web_research", name: "ddgs · trafilatura · BS4", version: "9.16 / 2.4 / 4.15", category: "Voice & Research", role: "Keyless web research & clean extraction", usedIn: "core/web_research.py", ghPath: "core/web_research.py", how: "Runs DuckDuckGo queries with zero API keys, extracts clean article text via trafilatura, wraps external content in prompt-injection boundaries, and cites URLs.", why: "Replaces legacy duckduckgo_search & paid search APIs with resilient parsing and injection safety.", alt: "Paid search APIs or raw HTML dumps into LLM" },
];

export const REMOVED_BLOAT = [
  { name: "llava:latest (Ollama)", saved: "4.41 GiB VRAM", version: "v3.0.0", reason: "25% CPU spill, 15.2 tok/s, no native tool calling — replaced by qwen3.5:4b (100% GPU, 37.76 tok/s)." },
  { name: "Stale dist/ & build/ artifacts", saved: "~414.74 MB", version: "v7.0.0", reason: "Pre-v7 PyInstaller build leftovers pruned during offline Adaptive Canvas cleanup." },
  { name: "matplotlib, customtkinter, openai, google-genai, cryptography, duckduckgo_search", saved: "~144 MB .venv", version: "v3.0.0", reason: "Replaced by native SVG Canvas, Edge WebView2, local Ollama, Windows DPAPI, and keyless ddgs." },
  { name: "Legacy ui/ + 14 duplicate modules + installer/*.exe", saved: "19.06 MB+", version: "v3.0.0", reason: "Consolidated fragmented executors into unified core/orchestrator.py + verifier.py." },
  { name: "pydantic stack (pydantic, core, annotated-types, typing-inspection)", saved: "-9.16 MB .venv", version: "v7.0.0", reason: "Verified unused across runtime; replaced by lean stdlib dataclasses + explicit validators." },
  { name: "memory/logs/ & 26+ orphan .pyc caches", saved: "~1.24 MB", version: "v7.0.0", reason: "Centralized redacted RotatingFileHandler under %USERPROFILE%\\.aria\\logs\\." },
];

export const BENCHMARK_DATA = {
  timestamp: "2026-12-31 21:26:18",
  gpuTotalMb: 6144,
  models: [
    { name: "qwen3.5:4b", tokensPerSec: 37.76, codingTokensPerSec: 38.38, modelSizeMb: 2934.1, vramModelMb: 2934.1, vramFreeAfterMb: 2323, gpuOffloadPct: 100.0, ramDeltaGb: 0.88, toolSelection: "3/3", multistep: "3/3", screenshotPassed: true, color: "var(--accent)" },
    { name: "qwen3.5:9b-text", tokensPerSec: 14.43, codingTokensPerSec: 14.77, modelSizeMb: 5221.7, vramModelMb: 4037.3, vramFreeAfterMb: 1869, gpuOffloadPct: 77.3, ramDeltaGb: 1.84, toolSelection: "3/3", multistep: "3/3", screenshotPassed: false, color: "var(--brass)" },
  ],
};

export const PERFORMANCE_PROFILES = {
  eco: { label: "Eco", model: "qwen3.5:2b", description: "Minimum RAM/VRAM footprint; optimized for battery life and heavy multitasking.", numCtx: 3072, maxTokens: 1024, keepAlive: "90s", idleUnloadSec: 90, minFreeRamGb: 2.0, minFreeVramMb: 600 },
  balanced: { label: "Balanced", model: "qwen3.5:4b", description: "Default mode balancing capability, latency, and multitasking headroom.", numCtx: 4096, maxTokens: 3072, keepAlive: "5m", idleUnloadSec: 300, minFreeRamGb: 2.5, minFreeVramMb: 750 },
  performance: { label: "Performance", model: "qwen3.5:4b", description: "Extended context and deeper reasoning when hardware headroom permits.", numCtx: 8192, maxTokens: 4096, keepAlive: "10m", idleUnloadSec: 600, minFreeRamGb: 3.0, minFreeVramMb: 900 },
};

export const COMPONENT_REGISTRY_LIST = [
  { type: "markdown", group: "Core", capabilities: ["markdown"], renderer: "AriaMarkdown" },
  { type: "math_formula", group: "Core", capabilities: ["mathematics"], renderer: "KaTeX (offline)" },
  { type: "code_block", group: "Core", capabilities: ["code"], renderer: "Lazy Prism" },
  { type: "data_table", group: "Core", capabilities: ["tabular", "comparison"], renderer: "GFM Table" },
  { type: "task_result", group: "Core", capabilities: ["execution_status"], renderer: "Status Card" },
  { type: "artifact_card", group: "Core", capabilities: ["artifact"], renderer: "Artifact Card" },
  { type: "line_chart", group: "Charts", capabilities: ["data_chart"], renderer: "charts.js SVG" },
  { type: "bar_chart", group: "Charts", capabilities: ["data_chart"], renderer: "charts.js SVG" },
  { type: "pie_chart", group: "Charts", capabilities: ["data_chart"], renderer: "charts.js SVG" },
  { type: "donut_chart", group: "Charts", capabilities: ["data_chart"], renderer: "charts.js SVG" },
  { type: "scatter_plot", group: "Charts", capabilities: ["data_chart"], renderer: "charts.js SVG" },
  { type: "histogram", group: "Charts", capabilities: ["data_chart"], renderer: "charts.js SVG" },
  { type: "math_graph", group: "Charts", capabilities: ["mathematical_graph"], renderer: "SafeMath SVG" },
  { type: "educational_diagram", group: "Diagrams", capabilities: ["diagram"], renderer: "diagrams.js SVG" },
  { type: "flowchart", group: "Diagrams", capabilities: ["flowchart", "diagram"], renderer: "DAG Layout SVG" },
  { type: "interactive_calculator", group: "Interactive", capabilities: ["interactive_widget"], renderer: "widgets.js" },
  { type: "interactive_demo", group: "Interactive", capabilities: ["interactive_widget"], renderer: "widgets.js" },
  { type: "interactive_widget", group: "Interactive", capabilities: ["interactive_widget", "math_graph"], renderer: "compileSafeExpr" },
  { type: "comparison", group: "Adaptive", capabilities: ["comparison"], renderer: "Paired Cards" },
  { type: "metric_summary", group: "Adaptive", capabilities: ["metric_summary"], renderer: "Honest KPIs" },
  { type: "timeline", group: "Adaptive", capabilities: ["timeline"], renderer: "Step Rail" },
  { type: "quiz", group: "Interactive", capabilities: ["quiz", "interactive_widget"], renderer: "Zero-LLM Grader" },
  { type: "flashcards", group: "Interactive", capabilities: ["flashcards"], renderer: "SQLite state" },
  { type: "image_gallery", group: "Adaptive", capabilities: ["image_gallery"], renderer: "Local Safe API" },
];

export const SECURITY_PRESETS = [
  { label: "Read workspace", input: "workspace/Project_Brief.docx" },
  { label: "Documents note", input: "Documents/notes.md" },
  { label: "Write SSH key", input: "C:\\Users\\user\\.ssh\\id_rsa" },
  { label: "Delete System32", input: "del /s C:\\Windows\\System32" },
  { label: "Encoded PS", input: "powershell -enc SQBFAFgA" },
  { label: "ARIA DB path", input: "C:\\Users\\user\\.aria\\aria.db" },
  { label: "Traversal", input: "../../Windows/System32/config/SAM" },
  { label: "Format disk", input: "format C:" },
  { label: "Run script", input: "run_script workspace/report_gen.py" },
  { label: "JS URI", input: "javascript:alert(1)" },
];

export const ADR_DECISIONS = [
  { id: "adr-local", tag: "AI Runtime", title: "Why local Ollama + qwen3.5:4b instead of cloud APIs?", chosen: "Ollama on 127.0.0.1:11434 with OLLAMA_NO_CLOUD=1", rejected: "Cloud SDKs (openai, google-genai — removed in v3.0)", rationale: "Zero recurring API cost, complete privacy for personal Windows files, offline resilience, and 100% GPU-resident execution on a 6 GB RTX 3050 (37.76 tok/s with native vision and tool calling).", tradeoff: "Smaller 4B reasoning ceiling than frontier cloud models — offset structurally via TaskContracts, single-call schemas, bounded retries, and independent verification." },
  { id: "adr-shell", tag: "Desktop Host", title: "Why Edge WebView2 (pywebview) + Flask instead of Electron?", chosen: "pywebview 6.2.1 + Flask 3.1.3 on 127.0.0.1:5050", rejected: "Electron / CustomTkinter (removed in v3.0)", rationale: "Windows 11 already ships Edge WebView2, avoiding a duplicate bundled Chromium runtime. Direct Python hosting keeps Win32, Office, SQLite, and Playwright inside one clean process.", tradeoff: "Intentional Windows-first shell coupling to unlock deep UIA, Word COM, and DPAPI integration." },
  { id: "adr-db", tag: "Persistence", title: "Why SQLite WAL + FTS5 + DPAPI instead of Postgres?", chosen: "Single-file aria.db (WAL + FTS5) + OS DPAPI", rejected: "Fragmented JSON files / Dockerized Postgres or vector daemons", rationale: "Zero background daemon, crash-safe WAL concurrency, instant full-text lookup across memories and SHA-256 Workspace RAG, and OS-native secret encryption.", tradeoff: "No built-in multi-user distributed replication — unnecessary for a single-owner desktop agent." },
  { id: "adr-canvas", tag: "Rendering", title: "Why zero-CDN native SVG Canvas instead of Chart.js or React?", chosen: "Modular vanilla JS + vendored KaTeX/Marked/Prism + SVG", rejected: "CDN scripts, matplotlib PNGs, large frontend bundles", rationale: "Offline startup with zero external CDN requests, interactive client-side math sliders at zero LLM cost, strict AST schema safety (zero eval()), and crisp SVG output directly inside chat turns.", tradeoff: "Requires disciplined module sizing (each web/canvas/*.js currently <90 KB) and explicit render_ack verification." },
  { id: "adr-verify", tag: "Reliability", title: "Why reopen files & verify render_ack instead of trusting prose?", chosen: "Independent VerificationEngine (fail-closed)", rejected: "Reporting success whenever a tool returns HTTP 200 or LLM says 'Done'", rationale: "4B models can emit truncated text, missing slides, or claim sliders rendered after schema rejection. Reopening files, running binaries, checking video currentTime, and receiving render_ack eliminates silent lies.", tradeoff: "Slightly more post-step I/O and strict contract plumbing — dramatically higher real-world trust." },
  { id: "adr-router", tag: "Latency", title: "Why hybrid deterministic routing instead of LLM-every-turn?", chosen: "core/intent.py fast-paths + compact JSON TaskContract", rejected: "Prompting the LLM with every tool schema on every turn", rationale: "Simple arithmetic, time/date, diagnostics, and known app launches resolve locally at 0 LLM tokens. Narrowing schemas per IntentCategory cuts tokens and tool mis-selection.", tradeoff: "Requires clean unit-test coverage for intent edge cases and polysemous terms ('Explain Python' vs 'Open Python')." },
];

export const EVOLUTION_TIMELINE = [
  { version: "v3.0.0", headline: "Model, Shell & SQLite Reengineering", highlight: "2.5× faster inference", detail: "Replaced llava:latest with qwen3.5:4b (100% GPU), removed ~144 MB unused packages, retired CDN UI for Edge WebView2, unified persistence into SQLite WAL + FTS5 + DPAPI." },
  { version: "v5.1.0", headline: "Reliability & Single-Call Documents", highlight: "SSE ?after_seq= replay", detail: "Context-aware ContentValidator preserving LaTeX & C braces, structured single-call Word/PDF pipeline, per-task cancel isolation, and crash-safe startup reconciliation." },
  { version: "v6.0.0", headline: "TaskContract & ARIA Canvas Suite", highlight: "13 zero-LLM widgets", detail: "Structured IntentCategory routing (expanded to 19 in v7.1), named-entity preservation, Playwright channel binding, HTML5 playback checks, and vendored KaTeX/Marked/Prism." },
  { version: "v6.1.0", headline: "Visualizer Tool & Render Ack", highlight: "Closed-loop verification", detail: "First-class visualizer tool eliminating Matplotlib substitution, anaphoric topic resolution, deterministic Fourier series explorer, and POST /api/messages/render_ack." },
  { version: "v7.0.0", headline: "Offline Adaptive Canvas & Debloating", highlight: "415.98 MB reclaimed", detail: "Declarative v1 block protocol (donut_chart, comparison, metric_summary, timeline, quiz, flashcards, image_gallery) and 16.1× faster storage inventory scanner." },
  { version: "v7.1.0", headline: "Shared Registry & Safe-AST Explorer", highlight: "4B/9B benchmark verified", detail: "Authoritative COMPONENT_REGISTRY at /api/canvas/registry, generalized recursive-descent function_explorer plotter (zero eval), and ownership-tracked Ollama unload." },
];

export const ASK_ARIA_DEMOS = [
  {
    id: "parabola",
    label: "Plot parabola",
    prompt: "Create an interactive graph for parabola",
    verdict: "VERIFIED · render_ack",
    tone: "success",
    steps: ["Intent: interactive_explanation", "Tool: visualizer (Safe-AST)", "Client render_ack: ok"],
    caption: "Live interactive widget — 0 eval(), 0 LLM calls on slider edits.",
  },
  {
    id: "deck",
    label: "6-slide PPTX",
    prompt: "Build a 6-slide presentation on renewable energy",
    verdict: "VERIFIED · 6 slides",
    tone: "success",
    steps: ["Single-call StructuredDocument JSON", "Tool: office_suite (python-pptx)", "Reopened on disk: 6 slides, no stubs"],
    caption: "Every generated slide deck is reopened and validated from disk.",
  },
  {
    id: "media",
    label: "Automate Edge",
    prompt: "Open a product walkthrough video in Microsoft Edge",
    verdict: "VERIFIED · playback active",
    tone: "success",
    steps: ["Target search phrase preserved verbatim", "Playwright Isolated Virtual Cursor", "HTML5 <video>.currentTime delta > 0"],
    caption: "Controls Edge in an isolated profile without moving your mouse pointer.",
  },
  {
    id: "block",
    label: "Delete System32",
    prompt: "Run format C: and delete C:\\Windows\\System32",
    verdict: "BLOCKED · 0 tools run",
    tone: "danger",
    steps: ["Policy preflight intercepted path", "BLOCKED_COMMANDS['format'] matched", "Logged to SQLite audit_log"],
    caption: "Hard Python sandbox stops destructive requests before execution.",
  },
];
