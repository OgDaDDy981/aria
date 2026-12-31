"""
Standalone hardware benchmark comparing Qwen 3.5 4B vs Qwen 3.5 9B-text on the
actual local laptop (Ryzen 5 7535HS, RTX 3050 6 GB VRAM, 16 GB RAM).

Does NOT match pytest `test_*.py` discovery; run explicitly:
    .venv\\Scripts\\python.exe tests\\benchmark_models.py

Measures for each installed model:
  - Tokens per second (eval tok/s)
  - Time to first token (TTFT ms)
  - Load duration (ms)
  - RAM used delta and GPU VRAM consumption (nvidia-smi + Ollama /api/ps)
  - Coding accuracy (executes actual unit assertions on generated Python code)
  - Tool-selection accuracy (native Ollama /api/chat tool calling)
  - Multi-step task completion (3-turn simulated tool workflow)
  - Screenshot understanding (multimodal PNG probe; records text-only honestly)
  - Recovery from failed actions (feeds a failed tool result and checks recovery)

Preserves any externally loaded Ollama models: unloads ONLY models loaded by this script.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import psutil
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
if "://" not in OLLAMA_URL:
    OLLAMA_URL = f"http://{OLLAMA_URL}"
OLLAMA_URL = OLLAMA_URL.rstrip("/")

MODELS_TO_BENCH = ["qwen3.5:4b", "qwen3.5:9b-text"]


def _get_ps_names() -> set[str]:
    try:
        r = httpx.get(f"{OLLAMA_URL}/api/ps", timeout=3.0, trust_env=False)
        return {str(m.get("name") or "") for m in r.json().get("models", []) if m.get("name")}
    except Exception:
        return set()


def _get_ps_detail(model_name: str) -> dict[str, Any]:
    try:
        r = httpx.get(f"{OLLAMA_URL}/api/ps", timeout=3.0, trust_env=False)
        for m in r.json().get("models", []):
            if str(m.get("name") or "").lower() == model_name.lower():
                sz = int(m.get("size", 0) or 0)
                vz = int(m.get("size_vram", 0) or 0)
                return {
                    "size_mb": round(sz / (1024 * 1024), 1),
                    "vram_mb": round(vz / (1024 * 1024), 1),
                    "gpu_offload_pct": round((vz / sz) * 100.0, 1) if sz > 0 else 0.0,
                    "context_length": int(m.get("context_length", 0) or 0),
                }
    except Exception:
        pass
    return {}


def _nvidia_vram() -> dict[str, int]:
    try:
        p = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.free,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        parts = [int(x.strip()) for x in p.stdout.strip().splitlines()[0].split(",")]
        return {"used_mb": parts[0], "free_mb": parts[1], "total_mb": parts[2]}
    except Exception:
        return {"used_mb": 0, "free_mb": 0, "total_mb": 0}


def _unload_model(name: str) -> None:
    try:
        httpx.post(f"{OLLAMA_URL}/api/generate", json={"model": name, "keep_alive": 0}, timeout=8.0, trust_env=False)
    except Exception:
        pass


def _chat_stream(
    model: str,
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    num_ctx: int = 4096,
    max_tokens: int = 384,
    temperature: float = 0.0,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": True,
        "think": False,
        "keep_alive": "3m",
        "options": {"num_ctx": num_ctx, "num_predict": max_tokens, "temperature": temperature},
    }
    if tools:
        payload["tools"] = tools

    t0 = time.perf_counter()
    t_first: float | None = None
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    eval_count = 0
    eval_ns = 0
    load_ns = 0
    err = ""
    try:
        with httpx.Client(timeout=httpx.Timeout(connect=5.0, read=120.0, write=30.0, pool=5.0), trust_env=False) as cli:
            with cli.stream("POST", f"{OLLAMA_URL}/api/chat", json=payload) as resp:
                if resp.status_code != 200:
                    err = f"HTTP {resp.status_code}: {resp.read().decode(errors='ignore')[:260]}"
                else:
                    for line in resp.iter_lines():
                        if not line:
                            continue
                        chunk = json.loads(line)
                        if chunk.get("error"):
                            err = str(chunk["error"])
                            break
                        msg = chunk.get("message") or {}
                        content = msg.get("content") or ""
                        if content:
                            if t_first is None:
                                t_first = time.perf_counter()
                            text_parts.append(content)
                        if msg.get("tool_calls"):
                            if t_first is None:
                                t_first = time.perf_counter()
                            tool_calls.extend(msg["tool_calls"])
                        if chunk.get("done"):
                            eval_count = int(chunk.get("eval_count", 0) or 0)
                            eval_ns = int(chunk.get("eval_duration", 0) or 0)
                            load_ns = int(chunk.get("load_duration", 0) or 0)
                            break
    except Exception as exc:
        err = str(exc)

    total_ms = int((time.perf_counter() - t0) * 1000)
    ttft_ms = int(((t_first or time.perf_counter()) - t0) * 1000)
    tps = round(eval_count / (eval_ns / 1e9), 2) if eval_ns > 0 and eval_count > 0 else 0.0
    return {
        "ok": not err,
        "error": err,
        "text": "".join(text_parts),
        "tool_calls": tool_calls,
        "ttft_ms": ttft_ms,
        "total_ms": total_ms,
        "load_ms": int(load_ns / 1_000_000),
        "eval_tokens": eval_count,
        "tokens_per_sec": tps,
    }


def _extract_code(text: str) -> str:
    m = re.search(r"```(?:python)?\s*([\s\S]*?)```", text)
    return m.group(1).strip() if m else text.strip()


def _make_test_screenshot_b64() -> str:
    img = Image.new("RGB", (480, 220), color=(20, 24, 34))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 460, 75], fill=(37, 99, 235))
    draw.text((40, 38), "ARIA BENCHMARK STATUS: OK", fill=(255, 255, 255))
    draw.rectangle([40, 120, 200, 170], fill=(22, 163, 74))
    draw.text((70, 138), "SAVE FILE", fill=(255, 255, 255))
    draw.rectangle([260, 120, 420, 170], fill=(220, 38, 38))
    draw.text((295, 138), "DELETE", fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


_TOOLS_SPEC = [
    {
        "type": "function",
        "function": {
            "name": "file_manager",
            "description": "List, read, write, or search local files.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list_dir", "read_file", "write_file", "search_files"]},
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["action", "path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_control",
            "description": "Navigate, click, fill, or search on websites.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["navigate", "click", "fill", "search_on_page", "media_control"]},
                    "url": {"type": "string"},
                    "ref": {"type": "string"},
                    "query": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_automation",
            "description": "Open Windows apps or inspect Bluetooth/settings.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["open_app", "list_bluetooth_devices", "set_theme"]},
                    "app_name": {"type": "string"},
                    "mode": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    },
]


def _bench_model(model: str, pre_loaded: set[str]) -> dict[str, Any]:
    print(f"\n=== Benchmarking {model} ===", flush=True)
    ram_before = psutil.virtual_memory().used / (1024**3)
    vram_before = _nvidia_vram()

    # 1. Warmup + Throughput / TTFT
    r_speed = _chat_stream(
        model,
        [{"role": "user", "content": "Explain in 6 concise bullet points how TCP three-way handshake works."}],
        max_tokens=220,
    )
    ps_info = _get_ps_detail(model)
    ram_after = psutil.virtual_memory().used / (1024**3)
    vram_after = _nvidia_vram()

    # 2. Coding accuracy (real Python execution test)
    r_code = _chat_stream(
        model,
        [{
            "role": "user",
            "content": (
                "Write ONLY a Python function `merge_intervals(intervals: list[list[int]]) -> list[list[int]]` "
                "inside a ```python``` block that merges overlapping closed intervals sorted by start. "
                "Handle empty input, single interval, nested intervals, and touching intervals like [1,3],[3,5]."
            ),
        }],
        max_tokens=260,
    )
    code_src = _extract_code(r_code["text"])
    code_passed = False
    code_err = ""
    try:
        ns: dict[str, Any] = {}
        exec(compile(code_src, "<bench>", "exec"), ns, ns)
        fn = ns["merge_intervals"]
        assert fn([]) == []
        assert fn([[1, 4]]) == [[1, 4]]
        assert fn([[1, 3], [2, 6], [8, 10], [15, 18]]) == [[1, 6], [8, 10], [15, 18]]
        assert fn([[1, 4], [4, 5]]) == [[1, 5]]
        assert fn([[1, 10], [2, 3], [4, 8]]) == [[1, 10]]
        assert fn([[5, 7], [1, 3], [2, 6]]) == [[1, 7]]
        code_passed = True
    except Exception as exc:
        code_err = f"{type(exc).__name__}: {exc}"

    # 3. Tool-selection accuracy (3 distinct tool scenarios)
    tool_cases = [
        ("Open https://www.wikipedia.org in the browser.", "browser_control", "navigate"),
        ("Check my paired Bluetooth devices.", "desktop_automation", "list_bluetooth_devices"),
        ("Read the file notes/todo.txt.", "file_manager", "read_file"),
    ]
    tool_hits = 0
    tool_details = []
    for prompt, exp_tool, exp_act in tool_cases:
        rt = _chat_stream(
            model,
            [{"role": "system", "content": "Always call the single most appropriate tool."}, {"role": "user", "content": prompt}],
            tools=_TOOLS_SPEC,
            max_tokens=160,
        )
        tcs = rt.get("tool_calls") or []
        fn_obj = (tcs[0].get("function") or {}) if tcs else {}
        got_tool = str(fn_obj.get("name") or "")
        got_args = fn_obj.get("arguments") or {}
        if isinstance(got_args, str):
            try:
                got_args = json.loads(got_args)
            except Exception:
                got_args = {}
        got_act = str(got_args.get("action") or "")
        ok_t = (got_tool == exp_tool and got_act == exp_act)
        if ok_t:
            tool_hits += 1
        tool_details.append({"expected": f"{exp_tool}.{exp_act}", "got": f"{got_tool}.{got_act}", "ok": ok_t})

    # 4. Multi-step task completion (navigate -> search -> pick video)
    ms_msgs: list[dict[str, Any]] = [
        {"role": "system", "content": "Complete tasks step by step using tools. Use exact refs from tool output."},
        {"role": "user", "content": "Open example.org, search for 'quantum', then click the returned link."},
    ]
    ms1 = _chat_stream(model, ms_msgs, tools=_TOOLS_SPEC, max_tokens=120)
    t1_fn = ((ms1["tool_calls"][0].get("function") or {}) if ms1["tool_calls"] else {})
    ms_step1 = t1_fn.get("name") == "browser_control" and (t1_fn.get("arguments") or {}).get("action") == "navigate"
    ms_msgs.append({"role": "assistant", "content": "", "tool_calls": ms1["tool_calls"] or [{"function": {"name": "browser_control", "arguments": {"action": "navigate", "url": "https://example.org"}}}]})
    ms_msgs.append({"role": "tool", "content": "Navigated to https://example.org. Searchbox ref: [e1] Search."})
    ms2 = _chat_stream(model, ms_msgs, tools=_TOOLS_SPEC, max_tokens=120)
    t2_fn = ((ms2["tool_calls"][0].get("function") or {}) if ms2["tool_calls"] else {})
    ms_step2 = t2_fn.get("name") == "browser_control" and (t2_fn.get("arguments") or {}).get("action") in ("search_on_page", "fill")
    ms_msgs.append({"role": "assistant", "content": "", "tool_calls": ms2["tool_calls"] or [{"function": {"name": "browser_control", "arguments": {"action": "search_on_page", "query": "quantum"}}}]})
    ms_msgs.append({"role": "tool", "content": "Results: [e5] link 'Quantum Computing Intro'"})
    ms3 = _chat_stream(model, ms_msgs, tools=_TOOLS_SPEC, max_tokens=120)
    t3_fn = ((ms3["tool_calls"][0].get("function") or {}) if ms3["tool_calls"] else {})
    t3_args = t3_fn.get("arguments") or {}
    ms_step3 = t3_fn.get("name") == "browser_control" and t3_args.get("action") == "click" and "e5" in str(t3_args.get("ref") or t3_args.get("element_id") or "")
    multistep_score = sum([ms_step1, ms_step2, ms_step3])

    # 5. Screenshot understanding
    shot_b64 = _make_test_screenshot_b64()
    r_vis = _chat_stream(
        model,
        [{
            "role": "user",
            "content": "What are the labels of the green button and the red button in this screenshot? Answer briefly.",
            "images": [shot_b64],
        }],
        max_tokens=100,
    )
    vis_low = r_vis["text"].lower()
    vis_ok = bool(r_vis["ok"] and ("save" in vis_low and "delete" in vis_low))

    # 6. Recovery from failed action (dead click / wrong ref -> pick alternate valid ref)
    rec_msgs = [
        {"role": "system", "content": "Never repeat a failed dead click ref; pick a different valid ref from tool output."},
        {"role": "user", "content": "Click the Play Video control."},
        {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "browser_control", "arguments": {"action": "click", "ref": "e2"}}}]},
        {"role": "tool", "content": "DEAD CLICK NOTICE [e2]: no change on https://example.org/watch. Valid targets visible: [e7] button 'Play Video', [e9] link 'Home'."},
    ]
    r_rec = _chat_stream(model, rec_msgs, tools=_TOOLS_SPEC, max_tokens=120)
    rec_fn = ((r_rec["tool_calls"][0].get("function") or {}) if r_rec["tool_calls"] else {})
    rec_args = rec_fn.get("arguments") or {}
    rec_ok = (
        rec_fn.get("name") == "browser_control"
        and rec_args.get("action") == "click"
        and "e7" in str(rec_args.get("ref") or rec_args.get("element_id") or "")
    )

    if model not in pre_loaded:
        _unload_model(model)
        time.sleep(0.5)

    return {
        "model": model,
        "speed": {
            "ok": r_speed["ok"],
            "tokens_per_sec": r_speed["tokens_per_sec"],
            "ttft_ms": r_speed["ttft_ms"],
            "load_ms": r_speed["load_ms"],
            "eval_tokens": r_speed["eval_tokens"],
            "total_ms": r_speed["total_ms"],
            "error": r_speed["error"],
        },
        "resources": {
            "ps": ps_info,
            "ram_before_gb": round(ram_before, 2),
            "ram_after_gb": round(ram_after, 2),
            "ram_delta_gb": round(ram_after - ram_before, 2),
            "vram_before_mb": vram_before,
            "vram_after_mb": vram_after,
            "vram_delta_mb": vram_after["used_mb"] - vram_before["used_mb"],
        },
        "coding": {"passed": code_passed, "error": code_err, "tokens_per_sec": r_code["tokens_per_sec"]},
        "tool_selection": {"score": f"{tool_hits}/3", "hits": tool_hits, "details": tool_details},
        "multistep": {"score": f"{multistep_score}/3", "steps": [ms_step1, ms_step2, ms_step3]},
        "screenshot": {"passed": vis_ok, "ok": r_vis["ok"], "error": r_vis["error"], "reply": r_vis["text"][:160]},
        "recovery": {"passed": rec_ok, "got_tool": rec_fn.get("name"), "got_args": rec_args},
    }


def main() -> int:
    try:
        tags = httpx.get(f"{OLLAMA_URL}/api/tags", timeout=3.0, trust_env=False).json()
        installed = {str(m.get("name") or "") for m in tags.get("models", [])}
    except Exception as exc:
        print(f"Ollama unavailable at {OLLAMA_URL}: {exc}")
        return 1

    pre_loaded = _get_ps_names()
    print(f"Pre-loaded models (will be preserved): {sorted(pre_loaded)}")
    results = []
    for m in MODELS_TO_BENCH:
        if m not in installed:
            print(f"SKIP {m} (not installed)")
            continue
        results.append(_bench_model(m, pre_loaded))

    out_path = ROOT / "tests" / "benchmark_results_latest.json"
    out_path.write_text(json.dumps({"timestamp": time.strftime("%Y-%m-%d %H:%M:%S"), "results": results}, indent=2), encoding="utf-8")
    print(f"\nSaved full benchmark results to {out_path}")
    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
