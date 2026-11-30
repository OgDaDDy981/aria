# ARIA Before vs. After Performance & Resource Optimization Report

**Target Machine (Runtime Verified):** LENOVO LOQ 15ARP10E (`83S0`), Windows 11 (`10.0.26300`), AMD Ryzen 5 7535HS (6C/12T), NVIDIA GeForce RTX 3050 Laptop GPU (`6144 MiB` VRAM, 64W cap), `15.19 GiB` DDR5 RAM, `1920×1080` display.

---

## 1. Comparative Metrics Overview

| Metric | Legacy Baseline (Before) | Reengineered Flagship ARIA (After) | Verified Delta / Impact |
| :--- | :--- | :--- | :--- |
| **Primary AI Model** | `llava:latest` (`4.41 GiB`, 7B `Q4_0`) | `qwen3.5:4b` (`3.10 GiB`, 4.2B `Q4_K_M`) + `qwen3.5:2b` Eco (`2.50 GiB`) | Native `tools`, vision, & toggleable `think` |
| **RTX 3050 VRAM Fit** | `3441.3 / 4597.3 MB` (**25.1% CPU spill**) | `2985.0 / 2985.0 MB` (**100% GPU resident**, ~2.3 GiB headroom) | Eliminates PCIe/CPU RAM thrashing |
| **Inference Speed (Warm)** | `15.19 tok/s` (historical avg `42,560 ms` / turn) | **`37.72 tok/s`** (`qwen3.5:4b`) / **`52.36 tok/s`** (`qwen3.5:2b`) | **2.48× to 3.45× faster generation** |
| **Warm Time-to-First-Token (TTFT)** | `168 ms` (`llava:latest`) | **`154 ms`** (`qwen3.5:4b`, `think=False`) / **`92 ms`** (`qwen3.5:2b`) | Instant streaming response |
| **Native Function Tool Calling** | Rejected (`Ollama HTTP 400`) | **Verified native `/api/chat` `tools`** + JSON-string coercion | Eliminates fragile regex ReAct failures |
| **Multimodal UI Vision Accuracy** | Hallucinated `"$1,500"` / `"Export PO"` (`3417 ms`) | Accurate `"$1250"` / `"EXPORT PDF"` (**`1286 ms`**) | **2.66× faster** + accurate UI reading |
| **Emergency Stop Cancellation Latency** | Delayed until step/LLM socket timeout | **`252 ms`** (`0.252 s` abort via socket close) | Instant user interruptibility |
| **Idle Server CPU Utilization** | `0.00%` | **`0.00%`** (8s–10s polling suspended when hidden) | Zero background battery drain |
| **Idle Backend RAM Footprint (RSS)** | `44.24 MB` (without desktop shell/voice) | **`44.96 MB`** (with v6 Canvas + Contracts + Flask + SQLite FTS5) | Minimal overhead inside 15.19 GiB laptop |
| **Idle Ollama VRAM After Reaper/Unload** | Held until default 5m Ollama timer | **`0 MiB` used / `6002 MiB` free** (warm `3737 MiB`, `/api/ps` empty cleanly) | Leaves full 6 GB VRAM free when idle |
| **Frontend Asset Weight (`web/`)** | `132.01 KB` (v5.1 basic SPA) | **`922.8 KB` (`944,963 B` total)**: `631.3 KB` offline KaTeX/Fonts/Marked/Prism + `97.9 KB` Canvas SVG/Widgets, **0 external requests** | Rich offline Canvas suite in `< 1 MB` |
| **Startup Latency (Headless Server)** | `1.345 s` (minimal) / `2.525 s` (v5.1) | **`0.936 s`** (`import server` + schema + hardware + Ollama check) | Full UI interactive under `1 s` |
| **Automated Test Coverage** | 29 mixed legacy tests / 60 v5.1 tests | **85 automated tests across 8 suites (all 60 baseline + 25 Next-Gen intelligence, media, Canvas & UI security tests)** | Empirically validates streaming, charts, widgets, and browser automation |

---

## 1c. v6.0 Next-Gen Runtime Benchmarks (Measured Live on Target Hardware)

| Benchmark | Observed Measurement | Notes |
| :--- | :--- | :--- |
| **Zero-LLM Fast-Path Latency (`250 * 16 + 75`)** | **`5.24 ms`** (`0` inference calls) | Deterministic AST math, time/date, and app launch |
| **Warm Token Streaming (`qwen3.5:4b`)** | **`357 ms` TTFT**, **`38.23 tok/s`** | `132` tokens over SSE `answer_delta` channel; cold load TTFT `5,259 ms` |
| **Active GPU VRAM Utilization (`qwen3.5:4b`)** | **`3,737 / 6,144 MiB`** (`93%` GPU util, `2,985 MiB` model weight) | Reclaimed cleanly to **`0 MiB`** used after `unload_idle_models()` |
| **Markdown + KaTeX + Code Render Time (Client)** | **`1.4 ms`** | Measured via `performance.now()` in Playwright Chromium |
| **Deterministic 360-Point SVG Math Graph Render** | **`1.8 ms`** | Server-sampled `SafeMathExpression` -> SVG polyline + axis ticks |
| **Educational BST SVG Diagram Render** | **`0.4 ms`** | Deterministic theme-aware SVG geometry |
| **Interactive Calculator Latency (Slider -> Result)** | **Instant (`< 1 ms`, `0` LLM calls)** | Pure JS deterministic math + debounced SQLite state save |
| **YouTube Channel Media Playback (`MJO` in Chrome)** | **Verified `currentTime` advance (`0.0s → 0.54s` live, `0.3s → 1.5s` fixture)** | Matches `@MakeJokeOf` (`Make Joke Of`) with `content_generator` blocked (`0` doc calls) |

---

## 1b. v5.1 Reliability & Pipeline Benchmarks (Observed on Target Laptop)

| Scenario | Pre-Fix Failure / Baseline | v5.1 Verified Result |
| :--- | :--- | :--- |
| **Superposition Word Document (Reported Failure)** | `> 442 s`, repeated failed inference/recovery calls, failed on `{1}`, `{2}`, `{N}`, `{H}` | Clarified ambiguous topic in 1 turn -> **1 inference call**, `~50–71 s` (including live Word launch), `794–1020 words` verified `.docx` |
| **Context-Resolved Superposition Quantum Notes** | False-positive template rejection + ReAct loop retries | **1 inference call**, `~38–43 s`, `712–787 words`, `$...$` equations preserved & verified on disk |
| **Simple Deterministic Commands (`calclate`, `opne`)** | Misrouted typos to slow ReAct LLM calls | **`0` inference calls**, `< 500 ms` execution via typo normalization + deterministic router |
| **Live RTX 3050 GPU Inference (`qwen3.5:4b`)** | Cold/untracked VRAM loading | Idle RSS `48.5 MB`, Warm TTFT **`124 ms`**, Speed **`37.72 tok/s`**, GPU VRAM `3737 / 6144 MiB` (`2266 MiB` free), `0 MiB` after unload (`unload_idle_models`) |

---

## 2. Key Architectural Bottlenecks Eliminated

1. **Removed `llava:latest` VRAM Spillover:** Fitting completely inside `6144 MiB` VRAM (`2985 MB` for `4b` Q4_K_M and `2247 MB` for `2b` Q8_0) doubled/tripled token generation speed while preserving GPU memory for browser tabs and coding IDEs.
2. **Eliminated Blocking `<think>` Starvation:** Empirical benchmarking showed `qwen3.5:4b` with `think=True` burned `8011 ms` before emitting a first token and truncated tool calls under normal output limits. Explicitly disabling `think` in `Eco` and `Balanced` modes restored `154 ms` TTFT and 100% tool execution reliability.
3. **Zero-LLM Deterministic Fast-Paths:** Time/date, AST-verified arithmetic (`safe_eval_math`), system diagnostics, and known app launches bypass Ollama completely in `< 20 ms`.
4. **Adaptive Multitasking Profiles:** `InferenceManager` monitors live free VRAM (`nvidia-smi` throttled every 5s–8s), free RAM (`psutil`), and AC/battery status, automatically stepping down to `Eco` (`qwen3.5:2b`, `num_ctx=3072`, 90s VRAM unload) under constrained load.
5. **Removed Background Render & Polling Waste:** Eliminated the continuous `requestAnimationFrame` canvas aurora background loop and external Google Fonts/unpkg script loads from `web/`, plus paused JS diagnostics polling whenever `document.hidden` is true.

---

## 3. v7.0 Adaptive UI & Debloat Before/After Verification (2026-11-29)

| Metric | Pre-v7.0 Baseline (Checked out `8b46950`) | Post-v7.0 Upgrade (`upgrade/aria-v7-adaptive-ui`) | Observed Delta |
| :--- | :---: | :---: | :--- |
| **Total Tracked Footprint (`total_app_mb`)** | `1,094.40 MB` | **`669.53 MB`** | **`-424.87 MB`** (`415.98 MB` safe cleanup + `-9.16 MB` `.venv`) |
| **Application Folder (`app_code_mb` incl. stale `dist`)** | `419.02 MB` | **`3.22 MB`** | Stale pre-v7 `dist/`/`build/` (`414.74 MB`) removed; fresh packaging requires dev tools |
| **Python `.venv` Footprint (`venv_mb`)** | `563.20 MB` | **`554.04 MB`** | `-9.16 MB` (`pydantic` family pruned, `pip check` 0 errors) |
| **Storage Breakdown API (`get_storage_breakdown`)** | `2.098 s` (3× `os.walk`/`rglob`) | **`0.130 s`** (single-pass `os.scandir`) | **16.1× faster** Settings Storage scan |
| **Headless Startup (`import server`)** | `1.045 s` | **`1.045 s`** | Zero startup regression despite v7 composition modules |
| **Idle Backend RSS (`aria_rss_mb`)** | `45.16 MB` | **`46.95 MB`** | Within `+1.8 MB` for full v7 declarative schema & CSV/XLSX parser |
| **Warm `qwen3.5:4b` Inference (`think=False`)** | `154 ms` TTFT, `37.72 tok/s` | **`148.1 ms` TTFT**, **`37.61 tok/s`** | Sub-150 ms warm first token maintained |
| **RTX 3050 VRAM (`unload_idle_models()`)** | `3,737 MiB` active → `0 MiB` idle | `3,741 MiB` active → **`0 MiB` idle** (`6,002 MiB` free) | Full VRAM reclamation preserved |
| **Frontend Static Assets (`web/`)** | `966.5 KB` total | **`955.77 KB`** (`978,708 B`), `web/canvas/*.js` **`119,911 B`** | 6 new adaptive UI modules added while reducing total `web/` weight |
| **External Network Requests (`Playwright`)** | `0` external URLs | **`0` aborted remote requests** (`page.route` strict offline enforcement) | 100% self-contained localhost execution |
