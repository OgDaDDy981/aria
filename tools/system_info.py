"""
ARIA — System Info Tool
Gets system information (CPU, RAM, disk usage).
"""

import platform
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from tools.registry import ToolResult


class SystemInfoTool:
    """Retrieves system information."""

    def execute(self, params: dict) -> ToolResult:
        info_type = params.get("info_type", "all")

        try:
            import psutil

            sections = []

            if info_type in ("cpu", "all"):
                cpu_percent = psutil.cpu_percent(interval=1)
                cpu_count = psutil.cpu_count()
                cpu_freq = psutil.cpu_freq()
                freq_str = f"{cpu_freq.current:.0f} MHz" if cpu_freq else "N/A"
                sections.append(
                    f"🖥️ CPU: {cpu_percent}% usage | {cpu_count} cores | {freq_str}"
                )

            if info_type in ("memory", "all"):
                mem = psutil.virtual_memory()
                total_gb = mem.total / (1024**3)
                used_gb = mem.used / (1024**3)
                sections.append(
                    f"🧠 RAM: {used_gb:.1f} GB / {total_gb:.1f} GB ({mem.percent}%)"
                )

            if info_type in ("disk", "all"):
                disk = psutil.disk_usage("C:\\")
                total_gb = disk.total / (1024**3)
                used_gb = disk.used / (1024**3)
                free_gb = disk.free / (1024**3)
                sections.append(
                    f"💾 Disk (C:): {used_gb:.1f} GB / {total_gb:.1f} GB "
                    f"({disk.percent}% used, {free_gb:.1f} GB free)"
                )

            if info_type == "all":
                sections.append(f"💻 OS: {platform.platform()}")
                sections.append(f"🐍 Python: {platform.python_version()}")
                sections.append(f"👤 User: {platform.node()}")

            output = "\n".join(sections)
            return ToolResult(success=True, output=output)

        except ImportError:
            # Fallback without psutil
            info = (
                f"💻 OS: {platform.platform()}\n"
                f"🐍 Python: {platform.python_version()}\n"
                f"👤 User: {platform.node()}\n"
                f"(Install 'psutil' for detailed CPU/RAM/disk info)"
            )
            return ToolResult(success=True, output=info)
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to get system info: {e}")
