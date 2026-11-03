"""
ARIA — System Info & Diagnostics Tool (v3.0)
Retrieves CPU, RAM, Disk, and GPU usage metrics, plus running application diagnostics.
"""

import platform
import subprocess
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from tools.registry import ToolResult


class SystemInfoTool:
    """Retrieves system diagnostics and resource utilization."""

    def execute(self, params: dict) -> ToolResult:
        info_type = params.get("info_type", "all").lower()

        try:
            import psutil

            sections = []

            # ── CPU ──────────────────────────────────────────────────────────
            if info_type in ("cpu", "all"):
                cpu_percent = psutil.cpu_percent(interval=0.5)
                cpu_count = psutil.cpu_count(logical=True)
                cpu_freq = psutil.cpu_freq()
                freq_str = f"{cpu_freq.current:.0f} MHz" if cpu_freq else "N/A"
                sections.append(
                    f"🖥️ CPU: {cpu_percent}% usage | {cpu_count} threads | Clock: {freq_str}"
                )

            # ── Memory ───────────────────────────────────────────────────────
            if info_type in ("memory", "ram", "all"):
                mem = psutil.virtual_memory()
                total_gb = mem.total / (1024**3)
                used_gb = mem.used / (1024**3)
                avail_gb = mem.available / (1024**3)
                sections.append(
                    f"🧠 RAM: {used_gb:.1f} GB used / {total_gb:.1f} GB total ({mem.percent}%) | Free: {avail_gb:.1f} GB"
                )

            # ── GPU ──────────────────────────────────────────────────────────
            if info_type in ("gpu", "all"):
                gpu_info = self._get_gpu_info()
                if gpu_info:
                    sections.append(f"🎮 GPU: {gpu_info}")

            # ── Disk ─────────────────────────────────────────────────────────
            if info_type in ("disk", "storage", "all"):
                disk = psutil.disk_usage("C:\\")
                total_gb = disk.total / (1024**3)
                used_gb = disk.used / (1024**3)
                free_gb = disk.free / (1024**3)
                sections.append(
                    f"💾 Storage (C:): {used_gb:.1f} GB / {total_gb:.1f} GB ({disk.percent}% used | {free_gb:.1f} GB free)"
                )

            # ── System / Host ────────────────────────────────────────────────
            if info_type in ("os", "all"):
                sections.append(f"💻 OS: {platform.system()} {platform.release()} ({platform.version()})")
                sections.append(f"👤 Host: {platform.node()} | Architecture: {platform.machine()}")

            output = "\n".join(sections)
            return ToolResult(
                success=True,
                output=output,
                data={
                    "cpu_percent": psutil.cpu_percent(),
                    "ram_percent": psutil.virtual_memory().percent,
                    "disk_percent": psutil.disk_usage("C:\\").percent,
                }
            )

        except Exception as e:
            return ToolResult(success=False, error=f"Failed to query system info: {e}")

    def _get_gpu_info(self) -> str:
        """Query GPU details via nvidia-smi if available, with WMIC/PowerShell fallback."""
        try:
            cmd = "nvidia-smi --query-gpu=name,memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits"
            res = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=2)
            if res.returncode == 0 and res.stdout.strip():
                parts = [p.strip() for p in res.stdout.strip().split(",")]
                if len(parts) >= 4:
                    name, used, total, util = parts[0], parts[1], parts[2], parts[3]
                    return f"{name} ({util}% util) | VRAM: {used} MB / {total} MB"
                return res.stdout.strip()
        except Exception:
            pass

        # Fallback to PowerShell
        try:
            ps_cmd = 'powershell "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name"'
            res = subprocess.run(ps_cmd, shell=True, capture_output=True, text=True, timeout=2)
            if res.returncode == 0 and res.stdout.strip():
                gpus = [g.strip() for g in res.stdout.strip().split("\n") if g.strip()]
                return ", ".join(gpus)
        except Exception:
            pass

        return "Standard Windows Display Adapter"
