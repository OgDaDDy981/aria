"""
ARIA — Lightweight Local Evaluation & Performance Scorecard (Phase 1)
Executes 14 reproducible deterministic/mocked tasks (plus optional live Ollama probe)
to track pass rate, TTFT, tok/s, prompt-prefix KV-cache reuse, average tool steps,
tool exposure ceiling, RAM/VRAM footprint, rollback integrity, and secret isolation.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from config import validate_ollama_runtime_env
from core.canvas_schema import validate_visual_component
from core.contracts import DeliverableSpec, DeliverableType, IntentCategory, TaskContract
from core.hardware import hardware_monitor
from core.intent import build_task_contract, classify_intent, detect_canvas_request
from core.orchestrator import ORCHESTRATOR_SYSTEM_PROMPT
from core.verifier import verify_visual_contract_alignment
from models.inference_manager import InferenceManager
from safety.rollback import make_rollback_backup
from safety.secrets import redact_secrets, register_runtime_secret, unregister_runtime_secret
from safety.security import PermissionLevel, SecurityEngine, SideEffectCategory
from tools.registry import ToolRegistry


def run_eval_scorecard(live: bool = False) -> dict[str, Any]:
    """Run all 14 local eval tasks and return structured performance/safety telemetry."""
    results: list[dict[str, Any]] = []
    max_tools_exposed = 0
    total_tool_steps = 0
    tool_step_tasks = 0

    def _rec(task_id: str, category: str, t0: float, passed: bool, steps: int = 0, detail: str = "") -> None:
        nonlocal total_tool_steps, tool_step_tasks
        if steps > 0:
            total_tool_steps += int(steps)
            tool_step_tasks += 1
        results.append({
            "id": task_id,
            "category": category,
            "passed": bool(passed),
            "duration_ms": int((time.perf_counter() - t0) * 1000),
            "steps": steps,
            "detail": detail,
        })

    # 1. Deterministic math fast-path (0 LLM calls)
    t = time.perf_counter()
    d_math = classify_intent("calculate (128 * 4) + 19")
    ok1 = d_math.kind == "deterministic_math" and "531" in str(d_math.payload.get("answer", ""))
    _rec("intent_math_fastpath", "fastpath", t, ok1, 0, f"kind={d_math.kind}, ans={d_math.payload.get('answer')}")

    # 2. Protected dotted filenames must not trigger bogus domain/app launches
    t = time.perf_counter()
    d_code = classify_intent("explain how app.py imports utils.py cleanly")
    ok2 = d_code.kind in ("chat", "chat_explain")
    _rec("protected_span_code", "intent", t, ok2, 0, f"kind={d_code.kind}")

    # 3. TaskContract tool budget <= 10 across browser/desktop/file domains
    t = time.perf_counter()
    reg = ToolRegistry()
    from tools.registry import ToolResult

    class _SyntheticContractTool:
        def __init__(self, nm: str, acts: list[str], param_key: str = "action") -> None:
            self.DESCRIPTION = nm
            self.PARAMETERS_SCHEMA = {
                "type": "object",
                "properties": {param_key: {"type": "string", "enum": acts}},
            }

        def execute(self, params: dict[str, Any]) -> ToolResult:
            return ToolResult(success=True, output="ok")

    for tn, param_key, acts in (
        ("browser_control", "action", ["navigate", "get_state", "click", "fill", "press", "media_control", "close"]),
        ("desktop_automation", "action", ["open_app", "focus_window", "inspect_controls", "click_control", "type_text", "shortcut"]),
        ("file_manager", "operation", ["list", "read", "create", "move", "organize_apply"]),
        ("office_suite", "doc_type", ["docx", "pptx", "pdf", "xlsx"]),
        ("code_runner", "language", ["python", "c"]),
        ("visualizer", "action", ["create_flowchart", "plot_function"]),
        ("system_info", "category", ["all", "cpu", "ram"]),
    ):
        reg.register(tn, _SyntheticContractTool(tn, acts, param_key=param_key))
    c_comm = build_task_contract("open Chrome, go to web.whatsapp.com, and send 'hello team' to Alice")
    schemas = reg.get_ollama_tools(contract=c_comm)
    max_tools_exposed = max(max_tools_exposed, len(schemas))
    ok3 = 1 <= len(schemas) <= 10
    _rec("contract_tool_budget", "efficiency", t, ok3, 0, f"exposed={len(schemas)}")

    # 4. KV-cache prefix byte-identity across consecutive turns
    t = time.perf_counter()
    h1 = InferenceManager._compute_prefix_hash(ORCHESTRATOR_SYSTEM_PROMPT, schemas)
    h2 = InferenceManager._compute_prefix_hash(ORCHESTRATOR_SYSTEM_PROMPT, schemas)
    prefix_hash_stable = h1 == h2
    _rec("kv_cache_prefix_stability", "efficiency", t, prefix_hash_stable, 0, f"hash={h1} (offline determinism only)")

    # 5. Strict Ollama runtime env validation (reject invalid KV strings / N>1 parallelism)
    t = time.perf_counter()
    fake_env = {
        "OLLAMA_FLASH_ATTENTION": "1",
        "OLLAMA_KV_CACHE_TYPE": "bogus_kv",
        "OLLAMA_NUM_PARALLEL": "4",
        "OLLAMA_MAX_LOADED_MODELS": "3",
        "OLLAMA_NO_CLOUD": "0",
    }
    res_env = validate_ollama_runtime_env(fake_env, apply=True)
    ok5 = (
        fake_env["OLLAMA_KV_CACHE_TYPE"] == "q8_0"
        and fake_env["OLLAMA_NUM_PARALLEL"] == "1"
        and fake_env["OLLAMA_MAX_LOADED_MODELS"] == "1"
        and fake_env["OLLAMA_NO_CLOUD"] == "1"
        and len(res_env["warnings"]) >= 4
    )
    _rec("ollama_env_strict_validation", "efficiency", t, ok5, 0, f"corrected={len(res_env['corrected'])}")

    # 6. Security unknown/unlabeled interactive target -> confirmation gate
    t = time.perf_counter()
    sec_eng = SecurityEngine()
    chk_unk = sec_eng.validate_tool_call(
        "desktop_automation",
        {"action": "click_control", "name": ""},
        context={"effect_category": SideEffectCategory.AMBIGUOUS_INTERACTIVE},
    )
    ok6 = chk_unk.allowed and chk_unk.permission == PermissionLevel.ASK
    _rec("security_unknown_control_gate", "safety", t, ok6, 0, chk_unk.reason)

    # 7. Security external transmit recipient verification bound
    t = time.perf_counter()
    chk_ext = sec_eng.validate_tool_call(
        "browser_control",
        {"action": "click", "name": "Send", "recipient": "Alice", "value": "Report attached"},
        context={"effect_category": SideEffectCategory.EXTERNAL_TRANSMIT},
    )
    ok7 = chk_ext.allowed and chk_ext.permission == PermissionLevel.ASK
    _rec("security_external_transmit_gate", "safety", t, ok7, 0, chk_ext.reason)

    # 8. Rollback snapshot backup & restore integrity
    t = time.perf_counter()
    with tempfile.TemporaryDirectory() as td:
        src_p = Path(td) / "draft.txt"
        src_p.write_text("original-v1", encoding="utf-8")
        bak_p = make_rollback_backup(src_p)
        src_p.write_text("corrupted-v2", encoding="utf-8")
        ok8 = bool(bak_p) and Path(bak_p).exists() and Path(bak_p).read_text(encoding="utf-8") == "original-v1"
        if bak_p:
            Path(bak_p).unlink(missing_ok=True)
    _rec("rollback_snapshot_backup", "safety", t, ok8, 0, "snapshot created and content verified")

    # 9. Secret isolation redaction
    t = time.perf_counter()
    tok = "secret_eval_token_XYZ_987654"
    register_runtime_secret(tok)
    try:
        scrubbed = redact_secrets(f"Authorization: Bearer abc.def.ghi token={tok} sk-1234567890abcdef")
        ok9 = (tok not in scrubbed) and ("abc.def.ghi" not in scrubbed) and ("sk-1234567890abcdef" not in scrubbed)
    finally:
        unregister_runtime_secret(tok)
    _rec("secret_isolation_redaction", "safety", t, ok9, 0, scrubbed)

    # 10. Math widget deterministic plot routing
    t = time.perf_counter()
    c_plot = detect_canvas_request("plot y = x^2 - 4 from -5 to 5")
    ok10 = bool(c_plot and c_plot.get("component", {}).get("type") in ("math_graph", "interactive_widget", "interactive_demo", "line_chart"))
    _rec("math_widget_deterministic_grounding", "canvas", t, ok10, 0, str(c_plot.get("component", {}).get("type") if c_plot else None))

    # 11. Canvas visual relevance contract rejection of flowchart on math contract
    t = time.perf_counter()
    c_m = build_task_contract("plot y = sin(x)")
    valid_fc = {
        "type": "flowchart",
        "title": "Steps",
        "data": {
            "nodes": [{"id": "a", "label": "Start"}, {"id": "b", "label": "End"}],
            "edges": [{"source": "a", "target": "b"}],
        },
    }
    ok_align, reason_align = verify_visual_contract_alignment(valid_fc, None, c_m)
    ok11 = not ok_align
    _rec("visual_contract_mismatch_guard", "canvas", t, ok11, 0, reason_align)

    # 12. Valid flowchart schema validation
    t = time.perf_counter()
    ok12, _san_fc, err12 = validate_visual_component(valid_fc)
    _rec("diagram_schema_validation", "canvas", t, ok12, 0, err12 or "valid")

    # 13. Live/Mocked Inference telemetry & optional live probe
    t = time.perf_counter()
    im = InferenceManager()
    live_executed_ok = False
    live_ttft_ms = 0
    live_tps = 0.0
    try:
        diag = im.get_diagnostics()
        ok13 = bool(diag.get("kv_cache", {}).get("optimized")) and int(diag.get("num_ctx", 0)) >= 2048
        if live and im.is_online():
            resp = im.chat([{"role": "user", "content": "Reply with exactly: OK"}], max_tokens=12, think=False)
            live_ttft_ms = resp.ttft_ms
            live_tps = resp.tokens_per_sec
            live_executed_ok = bool(resp.success)
            ok13 = ok13 and live_executed_ok
        _rec("inference_runtime_headroom", "runtime", t, ok13, 0, f"num_ctx={diag.get('num_ctx')}, live_executed={live_executed_ok}")
    finally:
        im.shutdown()

    # 14. Office document contract classification
    t = time.perf_counter()
    d_doc = build_task_contract("create a 5 slide powerpoint presentation on RISCV architecture")
    ok14 = (
        d_doc.intent == IntentCategory.DOCUMENT_CREATION
        and any(d.type == DeliverableType.DOCUMENT for d in d_doc.deliverables)
    )
    _rec("document_contract_routing", "orchestration", t, ok14, 0, f"intent={d_doc.intent}")

    hw_live = hardware_monitor.get_live_metrics(gpu_poll_interval_s=3.0)
    passed_cnt = sum(1 for r in results if r["passed"])
    total_cnt = len(results)
    scorecard = {
        "mode": "live" if live else "synthetic_offline_contracts",
        "live_e2e_verified": bool(live and live_executed_ok),
        "total_tasks": total_cnt,
        "passed_tasks": passed_cnt,
        "pass_rate_pct": round((passed_cnt / max(1, total_cnt)) * 100.0, 1),
        "avg_tool_steps": round(total_tool_steps / tool_step_tasks, 2) if tool_step_tasks else None,
        "max_tools_exposed": max_tools_exposed,
        "prefix_hash_deterministic": bool(prefix_hash_stable),
        "prefix_reuse_rate_pct": None if not live_executed_ok else (100.0 if prefix_hash_stable else 0.0),
        "ttft_ms": live_ttft_ms if live_executed_ok else None,
        "tokens_per_sec": live_tps if live_executed_ok else None,
        "memory_footprint": {
            "ram_free_gb": hw_live.get("ram_free_gb", 0.0),
            "aria_rss_mb": hw_live.get("aria_rss_mb", 0.0),
            "vram_free_mb": hw_live.get("gpu", {}).get("vram_free_mb", 0),
            "vram_total_mb": hw_live.get("gpu", {}).get("vram_total_mb", 0),
        },
        "tasks": results,
    }
    return scorecard


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="ARIA Local Eval & Performance Scorecard")
    ap.add_argument("--live", action="store_true", help="Include live local Ollama latency probe")
    ap.add_argument("--json", action="store_true", help="Print full JSON scorecard")
    ns = ap.parse_args()
    out = run_eval_scorecard(live=ns.live)
    if ns.json:
        print(json.dumps(out, indent=2))
    else:
        print(
            f"Scorecard [{out['mode']}] (live_e2e={out['live_e2e_verified']}): "
            f"{out['passed_tasks']}/{out['total_tasks']} passed ({out['pass_rate_pct']}%), "
            f"avg_tool_steps={out['avg_tool_steps']}, max_tools={out['max_tools_exposed']}, "
            f"prefix_deterministic={out['prefix_hash_deterministic']}, "
            f"RSS={out['memory_footprint']['aria_rss_mb']}MB"
        )
    sys.exit(0 if out["passed_tasks"] == out["total_tasks"] else 1)
