"""
ARIA — System Info & Diagnostics Tool (v5.0)
Reports verified CPU, RAM, GPU/VRAM, Disk, Power state, and ARIA storage metrics.
"""

from __future__ import annotations

from typing import Any

from config import PROJECT_DIR
from core.hardware import hardware_monitor
from tools.registry import ToolResult


class SystemInfoTool:
    DESCRIPTION = "Inspect real-time CPU, RAM, GPU/VRAM, Disk, battery, and installed toolchain diagnostics."
    CAPABILITIES = ["read_hardware_diagnostics", "read_storage_breakdown"]
    SIDE_EFFECTS = "read_only"
    VERIFICATION_CAPABILITIES = ["psutil_and_nvidia_smi"]
    SAFE_TO_RETRY = True
    PARAMETERS_SCHEMA = {
        "type": "object",
        "properties": {
            "info_type": {
                "type": "string",
                "enum": ["all", "cpu", "memory", "ram", "gpu", "disk", "storage", "capabilities"],
                "description": "Diagnostics category (default all).",
            },
        },
    }

    def execute(self, params: dict[str, Any]) -> ToolResult:
        info_type = str(params.get("info_type") or "all").lower()
        static = hardware_monitor.get_static_capabilities()
        live = hardware_monitor.get_live_metrics(gpu_poll_interval_s=1.0)
        storage = hardware_monitor.get_storage_breakdown() if info_type in ("all", "storage", "disk") else {}

        lines: list[str] = []
        if info_type in ("cpu", "all"):
            lines.append(f"CPU: {static['cpu_name']} | {live['cpu_percent']}% util ({static['cpu_cores']}C/{static['cpu_threads']}T)")
        if info_type in ("memory", "ram", "all"):
            lines.append(f"RAM: {live['ram_used_gb']:.2f} GB used / {live['ram_total_gb']:.2f} GB total ({live['ram_percent']}%) | Free: {live['ram_free_gb']:.2f} GB | ARIA RSS: {live['aria_rss_mb']:.1f} MB")
        if info_type in ("gpu", "all"):
            g = live.get("gpu", {})
            if g.get("available"):
                lines.append(f"GPU: {g['name']} | {g['gpu_util_pct']}% util | VRAM: {g['vram_used_mb']} MB / {g['vram_total_mb']} MB ({g['vram_free_mb']} MB free)")
            else:
                lines.append(f"GPU: {g.get('name', 'Standard Display')}")
        if info_type in ("disk", "storage", "all"):
            drive_label = str(PROJECT_DIR.drive or PROJECT_DIR.anchor or "Disk").rstrip("\\/")
            lines.append(f"Disk ({drive_label}): {live['disk_free_gb']:.2f} GB free / {live['disk_total_gb']:.2f} GB total")
            if storage:
                lines.append(f"ARIA Footprint: code {storage['app_code_mb']} MB | .venv {storage['venv_mb']} MB | logs {storage['logs_mb']} MB | Ollama models {storage['ollama_models_gb']} GB")
        if info_type in ("capabilities", "all"):
            batt_pct = live.get("battery_percent")
            power = f"Battery ({batt_pct}%)" if live.get("on_battery") and batt_pct is not None else ("Battery" if live.get("on_battery") else "AC Power")
            lines.append(f"Power: {power} | OS: {static['os']} ({static['os_version']})")
            lines.append(f"Toolchain: gcc={'yes' if static['compilers']['gcc'] else 'no'}, Word={'yes' if static['office']['word'] else 'no'}, WebView2={static['webview2_version'] or 'missing'}")

        return ToolResult(
            success=True,
            output="\n".join(lines),
            data={"static": static, "live": live, "storage": storage},
            verified=True,
        )
