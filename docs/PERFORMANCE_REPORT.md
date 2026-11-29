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
| **Idle Backend RAM Footprint (RSS)** | `44.24 MB` (without desktop shell/voice) | **`51.60 MB`** (with Flask + SQLite FTS5 + HW + Voice manager) | Minimal overhead inside 16 GB laptop |
| **Idle Ollama VRAM After Reaper/Unload** | Held until default 5m Ollama timer | **`50 MiB` system idle** (`/api/ps` empty cleanly) | Leaves full 6 GB VRAM free for gaming/CAD/IDE |
| **Frontend Asset Weight** | Unbundled assets + external CDN fonts & icons | **`132.01 KB`** total (`web/`), **0 external network requests** | Offline-first startup; zero font/CDN hangs |
| **Startup Latency (Headless Server)** | `1.345 s` (minimal) | `2.525 s` (with full SQLite schema + hardware detection) | Full UI interactive in `< 3 s` |
| **Automated Test Coverage** | 29 mixed legacy tests (stale `test_local_ai`, `test_workflows`, desktop-hijacking `test_08`) | **60 automated tests across 7 suites (`test_acceptance_18`, `test_comprehensive_audit_18`, unit, regression, safety, Playwright UI & live Office/Ollama E2E)** | Covers LaTeX/code validation, multi-chat UI, SSE replay & security |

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
