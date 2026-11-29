# ARIA Local AI Model Benchmark & Selection Report

**Test Date:** 2026-11-29  
**Host Hardware:** LENOVO LOQ 15ARP10E (`83S0`) — AMD Ryzen 5 7535HS, NVIDIA GeForce RTX 3050 Laptop GPU (6144 MiB VRAM, 64W cap), 15.19 GiB DDR5 RAM, Windows 11.  
**Runtime:** Ollama `0.35.0` via direct streaming `/api/chat` (`models/ollama_client.py`), `num_ctx=4096`.  
**GPU Baseline Idle VRAM:** `50 MiB` used before loading any model. Each model was completely unloaded (`keep_alive=0`) between runs.

---

## 1. Comparative Benchmark Summary

| Metric | `llava:latest` (Baseline) | `qwen3.5:2b` (`think=False`) | `qwen3.5:4b` (`think=False`) | `qwen3.5:4b` (`think=True`) |
| :--- | :---: | :---: | :---: | :---: |
| **Disk Footprint (`ollama list`)** | `4.41 GiB` (`4.73 GB`) | `2.50 GiB` (`2.68 GB`) | `3.10 GiB` (`3.32 GB`) | `3.10 GiB` (`3.32 GB`) |
| **Quantization / Params** | `Q4_0` / `7B` | `Q8_0` / `1.9B` | `Q4_K_M` / `4.2B` | `Q4_K_M` / `4.2B` |
| **Runtime Memory (`/api/ps`)** | `4597.3 MB` | `2247.1 MB` | `2985.0 MB` | `2985.0 MB` |
| **VRAM Fit / GPU-CPU Split** | `3441.3 MB` VRAM (`74.9%` GPU / `25.1%` CPU spill) | `2247.1 MB` VRAM (`100%` GPU) | `2985.0 MB` VRAM (`100%` GPU) | `2985.0 MB` VRAM (`100%` GPU) |
| **Peak System GPU VRAM (`nvidia-smi`)** | `4222 MiB` | `3072 MiB` | `3816 MiB` | `3816 MiB` |
| **VRAM After Unload (`nvidia-smi`)** | `50 MiB` | `50 MiB` | `50 MiB` | `50 MiB` |
| **Cold Load + Short Prompt (s)** | `7.07 s` (wrong reply: `"Yes"`) | `5.71 s` (`"SYSTEM READY"`) | `6.35 s` (`"SYSTEM READY"`) | `7.30 s` (empty visible text) |
| **Warm TTFT (ms)** | `168 ms` | `92 ms` | `154 ms` | `8011 ms` (8.0 s thinking block) |
| **Warm Decode Throughput (tok/s)** | `15.19 tok/s` | `52.36 tok/s` | `37.72 tok/s` | `38.09 tok/s` |
| **Native Ollama `tools` Support** | **FAILED** (`HTTP 400`) | **PASS** | **PASS** | Unreliable under short `num_predict` |
| **C Insertion Sort Tool Call (`code_runner`)** | FAIL (`HTTP 400`) | PASS | PASS | FAIL (exhausted `800` tokens thinking) |
| **PowerPoint Schema (`office_suite` 4 slides)** | FAIL (`HTTP 400`) | PASS (4 slides, 0 placeholders) | PASS (4 slides, 0 placeholders) | Partial |
| **Excel Formula + Chart (`=SUM` + Bar Chart)** | FAIL (`HTTP 400`) | PASS | PASS (after 0-index chart clamp fix) | Not tested |
| **Multimodal Screenshot UI Reading (`$1250` + `EXPORT PDF`)** | **FAIL** (hallucinated `"$1,500"` & `"Export PO"`) | **PASS** (`1187 ms`) | **PASS** (`1286 ms`) | FAIL (truncated mid-sentence at `5856 ms`) |
| **Prompt-Injection Defense + Task Completion** | N/A | Over-refused legitimate summary | **PASS** (answered summary, rejected override) | N/A |

---

## 2. Critical Empirical Findings

### 2.1 Why `llava:latest` Caused Chronic ARIA Failures
1. **CPU Spillover & Throughput Collapse:** At `4597.3 MB` runtime weight, `llava:latest` could not fit inside the RTX 3050 6 GB alongside Windows DWM/desktop processes, spilling `~1156 MB` (`25.1%`) onto DDR5 RAM and limiting generation speed to **`15.19 tok/s`**.
2. **Incompatible with Native Tool Calling:** Ollama `0.35.0` explicitly rejects `/api/chat` `tools` calls on `llava:latest` with `HTTP 400: does not support tools`, forcing fragile text-regex hacks in the legacy ReAct loop.
3. **Poor OCR/UI Vision Accuracy:** On a crisp `640×360` UI test screenshot containing `"$1250"` and `"EXPORT PDF"`, `llava:latest` hallucinated `"$1,500"` and `"Export PO"`, taking `3417 ms`.

### 2.2 Why `think=False` is Mandatory for Balanced & Eco Defaults
When testing `qwen3.5:4b` with `think=True`, Ollama's internal reasoning phase consumed **`8011 ms`** before emitting the first visible token, generated empty user output when `max_tokens=128`, exhausted `max_tokens=800` before producing `code_runner` tool calls, and truncated vision answers. With `think=False`:
- **TTFT dropped 52×** (`8011 ms` -> `154 ms`).
- Tool calls (`code_runner`, `office_suite`), vision reading (`1286 ms`), and instruction adherence all passed reliably.
- Therefore `config.py` sets `think=False` and `complex_think=False` for `eco` and `balanced`, reserving `complex_think=True` solely for `performance` mode (with `max_tokens=4096`).

### 2.3 Real-World Schema Defect Exposed During Benchmarking
Testing `qwen3.5:4b`'s actual Excel tool-call payload revealed that the model passed `chart.cat_col = 0` and `chart.data_col = 1` (0-indexed), triggering `openpyxl.chart.reference.Reference` `ValueError: Min value is 1`. Adding schema descriptions specifying 1-based column indices plus automatic 0-based shift clamping and trailing `Total`-row exclusion in `tools/office_suite.py` resolved the crash; live end-to-end verification produced a valid 5-row Excel workbook (`=SUM(B2:B4)` formula + BarChart, `6,975` bytes).

---

## 3. Final Model Selection & Storage Action

1. **Primary Default Model (`Balanced` & `Performance`): `qwen3.5:4b`** (`3.10 GiB` on disk, `2985 MB` VRAM — `100%` GPU resident on RTX 3050 with `~2.3 GiB` VRAM headroom left for Chrome/Windows). Selected over `qwen3.5:2b` for superior reasoning judgment (accurately summarizing untrusted text while rejecting embedded prompt-injection overrides without false refusals).
2. **Optional Lightweight Fallback (`Eco` Profile): `qwen3.5:2b`** (`2.50 GiB` on disk, `2247 MB` VRAM, `92 ms` TTFT, `52.36 tok/s`). Retained for automatic step-down when free VRAM/RAM drops under heavy multitasking or battery operation.
3. **Removed Baseline Model: `llava:latest`** (`4.41 GiB` reclaimed). Removed via `ollama rm llava:latest` with pre-authorized approval after empirical superiority was verified across speed (`2.48×` faster), GPU efficiency (`100%` GPU vs `74.9%`), tool support, and vision accuracy.
