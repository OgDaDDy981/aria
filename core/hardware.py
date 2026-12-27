"""
ARIA — Runtime Hardware & Storage Telemetry
Detects actual CPU, RAM, GPU/VRAM, power state, installed compilers/Office/browsers,
and measures bounded application storage without high-frequency polling overhead.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import psutil

from config import (
    APP_DATA_DIR,
    ARTIFACTS_DIR,
    BROWSER_PROFILE_DIR,
    CACHE_DIR,
    LOGS_DIR,
    PROJECT_DIR,
    ROLLBACK_DIR,
    SCREENSHOT_TEMP_DIR,
    TEMP_DIR,
    WORKSPACE_DIR,
    get_ollama_runtime_status,
)


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    stack = [str(path)]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


class HardwareMonitor:
    """Thread-safe, cache-aware system hardware and storage monitor."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._gpu_probe_lock = threading.Lock()
        self._es_probe_lock = threading.Lock()
        self._static_info: dict[str, Any] | None = None
        self._last_gpu_snapshot: dict[str, Any] = {}
        self._last_gpu_ts: float = 0.0
        self._last_es_snapshot: tuple[str, bool, str] | None = None
        self._last_es_ts: float = 0.0
        self._last_storage_snapshot: dict[str, Any] = {}
        self._last_storage_ts: float = 0.0
        # Prime psutil cpu_percent non-blocking baseline
        try:
            psutil.cpu_percent(interval=None)
        except Exception:
            pass

    def get_static_capabilities(self) -> dict[str, Any]:
        """Detect host OS, CPU, installed compilers, Office apps, browsers, and WebView2."""
        with self._lock:
            if self._static_info is not None:
                return dict(self._static_info)

            cpu_name = platform.processor() or "Unknown CPU"
            try:
                if platform.system() == "Windows":
                    import winreg
                    with winreg.OpenKey(
                        winreg.HKEY_LOCAL_MACHINE,
                        r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
                    ) as key:
                        cpu_name = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
            except Exception:
                pass

            webview2_version = ""
            try:
                import winreg
                for hive, subkey in (
                    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
                    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
                    (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
                ):
                    try:
                        with winreg.OpenKey(hive, subkey) as k:
                            webview2_version = str(winreg.QueryValueEx(k, "pv")[0])
                            if webview2_version:
                                break
                    except OSError:
                        continue
            except Exception:
                pass

            edge_paths = [
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            ]
            chrome_paths = [
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            ]
            office_root = Path(r"C:\Program Files\Microsoft Office\root\Office16")
            office_x86 = Path(r"C:\Program Files (x86)\Microsoft Office\root\Office16")

            def _has_office(exe: str) -> bool:
                return (office_root / exe).exists() or (office_x86 / exe).exists() or bool(shutil.which(exe))

            mem = psutil.virtual_memory()
            info = {
                "os": f"{platform.system()} {platform.release()}",
                "os_version": platform.version(),
                "machine": platform.machine(),
                "hostname": platform.node(),
                "cpu_name": cpu_name,
                "cpu_cores": psutil.cpu_count(logical=False) or 0,
                "cpu_threads": psutil.cpu_count(logical=True) or 0,
                "ram_total_gb": round(mem.total / (1024**3), 2),
                "compilers": {
                    "gcc": shutil.which("gcc") or "",
                    "g++": shutil.which("g++") or "",
                    "python": shutil.which("python") or "",
                },
                "office": {
                    "word": _has_office("WINWORD.EXE"),
                    "excel": _has_office("EXCEL.EXE"),
                    "powerpoint": _has_office("POWERPNT.EXE"),
                },
                "browsers": {
                    "edge": next((p for p in edge_paths if os.path.exists(p)), ""),
                    "chrome": next((p for p in chrome_paths if os.path.exists(p)), ""),
                },
                "webview2_version": webview2_version,
                "ollama_exe": shutil.which("ollama") or os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"),
            }
            self._static_info = info
            return dict(info)

    def get_gpu_metrics(self, min_interval_s: float = 5.0) -> dict[str, Any]:
        """Query NVIDIA GPU via nvidia-smi with interval throttling to prevent idle overhead."""
        now = time.time()
        with self._lock:
            if self._last_gpu_snapshot and (now - self._last_gpu_ts < min_interval_s):
                return dict(self._last_gpu_snapshot)

        with self._gpu_probe_lock:
            now = time.time()
            with self._lock:
                if self._last_gpu_snapshot and (now - self._last_gpu_ts < min_interval_s):
                    return dict(self._last_gpu_snapshot)

            data: dict[str, Any] = {
                "available": False,
                "name": "Integrated / Standard Display",
                "vram_used_mb": 0,
                "vram_free_mb": 0,
                "vram_total_mb": 0,
                "gpu_util_pct": 0,
            }
            try:
                creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
                res = subprocess.run(
                    [
                        "nvidia-smi",
                        "--query-gpu=name,memory.used,memory.free,memory.total,utilization.gpu",
                        "--format=csv,noheader,nounits",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=3.5,
                    creationflags=creationflags,
                )
                if res.returncode == 0 and res.stdout.strip():
                    parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
                    if len(parts) >= 5:
                        data = {
                            "available": True,
                            "name": parts[0],
                            "vram_used_mb": int(float(parts[1])),
                            "vram_free_mb": int(float(parts[2])),
                            "vram_total_mb": int(float(parts[3])),
                            "gpu_util_pct": int(float(parts[4])),
                        }
            except Exception:
                pass

            with self._lock:
                self._last_gpu_snapshot = dict(data)
                self._last_gpu_ts = now
            return data

    def get_live_metrics(self, gpu_poll_interval_s: float = 8.0) -> dict[str, Any]:
        """Collect current system, ARIA process, power, and GPU metrics cleanly."""
        mem = psutil.virtual_memory()
        proc = psutil.Process(os.getpid())
        try:
            proc_rss_mb = round(proc.memory_info().rss / (1024 * 1024), 2)
        except Exception:
            proc_rss_mb = 0.0

        battery = None
        on_battery = False
        battery_pct = None
        try:
            battery = psutil.sensors_battery()
            if battery is not None:
                on_battery = not bool(battery.power_plugged)
                battery_pct = int(battery.percent)
        except Exception:
            pass

        drive_root = str(PROJECT_DIR.drive + "\\") if PROJECT_DIR.drive else "C:\\"
        disk_free_gb = 0.0
        disk_total_gb = 0.0
        try:
            disk = psutil.disk_usage(drive_root)
            disk_free_gb = round(disk.free / (1024**3), 2)
            disk_total_gb = round(disk.total / (1024**3), 2)
        except Exception:
            pass
        gpu = self.get_gpu_metrics(min_interval_s=gpu_poll_interval_s)

        return {
            "cpu_percent": round(psutil.cpu_percent(interval=None), 1),
            "ram_total_gb": round(mem.total / (1024**3), 2),
            "ram_used_gb": round(mem.used / (1024**3), 2),
            "ram_free_gb": round(mem.available / (1024**3), 2),
            "ram_percent": round(mem.percent, 1),
            "aria_rss_mb": proc_rss_mb,
            "disk_free_gb": disk_free_gb,
            "disk_total_gb": disk_total_gb,
            "on_battery": on_battery,
            "battery_percent": battery_pct,
            "gpu": gpu,
            "vram_headroom": {
                "available": bool(gpu.get("available")),
                "free_mb": int(gpu.get("vram_free_mb", 0) or 0),
                "total_mb": int(gpu.get("vram_total_mb", 0) or 0),
                "used_pct": round(
                    (float(gpu.get("vram_used_mb", 0) or 0) / max(1.0, float(gpu.get("vram_total_mb", 0) or 0))) * 100.0,
                    1,
                )
                if gpu.get("available") and gpu.get("vram_total_mb")
                else 0.0,
            },
            "ollama_env": get_ollama_runtime_status(),
            "timestamp": time.time(),
        }

    def get_storage_breakdown(self, force_refresh: bool = False) -> dict[str, Any]:
        """Measure actual disk usage across ARIA source, .venv, logs, caches, temp, and artifacts."""
        now = time.time()
        with self._lock:
            if not force_refresh and self._last_storage_snapshot and (now - self._last_storage_ts < 20.0):
                return dict(self._last_storage_snapshot)

        venv_bytes = _dir_size_bytes(PROJECT_DIR / ".venv")
        dist_build_bytes = _dir_size_bytes(PROJECT_DIR / "dist") + _dir_size_bytes(PROJECT_DIR / "build")
        # Single clean scan of repo source excluding .venv, dist, build, and .git
        app_code_bytes = 0
        pycache_bytes = 0
        _skip_roots = {".venv", "dist", "build", ".git"}
        _stack = [str(PROJECT_DIR)]
        while _stack:
            _cur = _stack.pop()
            try:
                with os.scandir(_cur) as it:
                    for entry in it:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                if entry.name in _skip_roots:
                                    continue
                                if entry.name == "__pycache__":
                                    sz = _dir_size_bytes(Path(entry.path))
                                    pycache_bytes += sz
                                    app_code_bytes += sz
                                else:
                                    _stack.append(entry.path)
                            else:
                                app_code_bytes += entry.stat(follow_symlinks=False).st_size
                        except OSError:
                            pass
            except OSError:
                pass
        browser_cache_roots = {
            os.path.normcase(os.path.normpath(str(d)))
            for d in (
                BROWSER_PROFILE_DIR / "Default" / "Cache",
                BROWSER_PROFILE_DIR / "Default" / "Code Cache",
                BROWSER_PROFILE_DIR / "Default" / "GPUCache",
                BROWSER_PROFILE_DIR / "GraphiteDawnCache",
                BROWSER_PROFILE_DIR / "GrShaderCache",
                BROWSER_PROFILE_DIR / "ShaderCache",
            )
        }
        norm_targets = {
            "logs": os.path.normcase(os.path.normpath(str(LOGS_DIR))),
            "cache": os.path.normcase(os.path.normpath(str(CACHE_DIR))),
            "temp": os.path.normcase(os.path.normpath(str(TEMP_DIR))),
            "screenshots": os.path.normcase(os.path.normpath(str(SCREENSHOT_TEMP_DIR))),
            "artifacts": os.path.normcase(os.path.normpath(str(ARTIFACTS_DIR))),
            "workspace": os.path.normcase(os.path.normpath(str(WORKSPACE_DIR))),
            "rollback": os.path.normcase(os.path.normpath(str(ROLLBACK_DIR))),
            "browser": os.path.normcase(os.path.normpath(str(BROWSER_PROFILE_DIR))),
        }
        sorted_targets = sorted(norm_targets.items(), key=lambda kv: len(kv[1]), reverse=True)
        app_sub_bytes = {k: 0 for k in norm_targets}
        browser_cache_bytes = 0
        app_data_bytes = 0
        app_data_root_norm = os.path.normcase(os.path.normpath(str(APP_DATA_DIR)))

        def _walk_app_tree(root_dir: Path, forced_bucket: str | None = None) -> int:
            if not root_dir.exists():
                return 0
            root_total = 0
            stack = [str(root_dir)]
            while stack:
                cur = stack.pop()
                cur_norm = os.path.normcase(os.path.normpath(cur))
                in_bcache = any(
                    cur_norm == r or cur_norm.startswith(r + os.sep) for r in browser_cache_roots
                )
                bucket = forced_bucket
                if bucket is None:
                    for b_name, b_root in sorted_targets:
                        if cur_norm == b_root or cur_norm.startswith(b_root + os.sep):
                            bucket = b_name
                            break
                try:
                    with os.scandir(cur) as it:
                        for entry in it:
                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    stack.append(entry.path)
                                else:
                                    sz = entry.stat(follow_symlinks=False).st_size
                                    root_total += sz
                                    if bucket:
                                        app_sub_bytes[bucket] += sz
                                    if in_bcache:
                                        nonlocal browser_cache_bytes
                                        browser_cache_bytes += sz
                            except OSError:
                                pass
                except OSError:
                    pass
            return root_total

        app_data_bytes = _walk_app_tree(APP_DATA_DIR)
        for _bname, _bpath in (
            ("logs", LOGS_DIR),
            ("cache", CACHE_DIR),
            ("temp", TEMP_DIR),
            ("screenshots", SCREENSHOT_TEMP_DIR),
            ("artifacts", ARTIFACTS_DIR),
            ("workspace", WORKSPACE_DIR),
            ("rollback", ROLLBACK_DIR),
            ("browser", BROWSER_PROFILE_DIR),
        ):
            _bnorm = os.path.normcase(os.path.normpath(str(_bpath)))
            if _bnorm != app_data_root_norm and not _bnorm.startswith(app_data_root_norm + os.sep):
                app_sub_bytes[_bname] += _walk_app_tree(_bpath, forced_bucket=_bname)

        logs_bytes = app_sub_bytes["logs"] + _dir_size_bytes(PROJECT_DIR / "memory" / "logs")
        cache_bytes = app_sub_bytes["cache"]
        temp_bytes = app_sub_bytes["temp"]
        screenshots_bytes = app_sub_bytes["screenshots"]
        artifacts_bytes = app_sub_bytes["artifacts"]
        workspace_bytes = app_sub_bytes["workspace"]
        rollback_bytes = app_sub_bytes["rollback"]
        browser_profile_bytes = app_sub_bytes["browser"]
        ollama_env_dir = os.environ.get("OLLAMA_MODELS", "").strip()
        ollama_dir = Path(ollama_env_dir) if ollama_env_dir else (Path.home() / ".ollama")
        ollama_bytes = _dir_size_bytes(ollama_dir)

        reclaimable_bytes = cache_bytes + temp_bytes + screenshots_bytes + browser_cache_bytes + pycache_bytes

        def _mb(b: int) -> float:
            return round(b / (1024 * 1024), 2)

        snapshot = {
            "app_code_mb": _mb(app_code_bytes),
            "dist_build_mb": _mb(dist_build_bytes),
            "venv_mb": _mb(venv_bytes),
            "logs_mb": _mb(logs_bytes),
            "cache_mb": _mb(cache_bytes),
            "browser_cache_mb": _mb(browser_cache_bytes),
            "browser_profile_mb": _mb(browser_profile_bytes),
            "pycache_mb": _mb(pycache_bytes),
            "temp_mb": _mb(temp_bytes),
            "screenshots_mb": _mb(screenshots_bytes),
            "artifacts_mb": _mb(artifacts_bytes),
            "workspace_mb": _mb(workspace_bytes),
            "rollback_mb": _mb(rollback_bytes),
            "ollama_models_gb": round(ollama_bytes / (1024**3), 3),
            "reclaimable_mb": _mb(reclaimable_bytes),
            "total_app_mb": _mb(app_code_bytes + dist_build_bytes + venv_bytes + app_data_bytes),
        }

        with self._lock:
            self._last_storage_snapshot = dict(snapshot)
            self._last_storage_ts = now
        return snapshot

    def get_accelerator_status(
        self,
        *,
        inference_diagnostics: dict[str, Any] | None = None,
        cdp_enabled: bool = False,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """
        ARIA Doctor: Inspect live local-first runtime availability for all 5 peak-efficiency
        accelerators (Persistent Playwright + System Chrome, `agent-desktop`, `trafilatura`, `es.exe`, `MAI-UI-2B`)
        and report active vs graceful fallback modes with one-line install commands.
        """
        import importlib.util
        import shutil
        import subprocess
        from tools.agent_desktop_driver import AgentDesktopDriver
        from tools.file_manager import FileManagerTool

        # 1. Persistent Playwright Browser (reusing System Chrome / Edge — zero duplicate Chromium download)
        pw_spec = importlib.util.find_spec("playwright")
        chrome_sys = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe").is_file() or bool(shutil.which("chrome"))
        edge_sys = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe").is_file() or bool(shutil.which("msedge"))
        pw_active = pw_spec is not None and (chrome_sys or edge_sys)
        pw_ch = "System Chrome" if chrome_sys else ("System Edge" if edge_sys else "No system browser")
        pw_ver = ""
        if pw_spec is not None:
            try:
                import importlib.metadata as _md
                pw_ver = _md.version("playwright")
            except Exception:
                pw_ver = "installed"

        # 2. Native Rust Desktop (`agent-desktop` -> pywinauto fallback)
        ad_drv = AgentDesktopDriver()
        ad_health = ad_drv.check_health(force_refresh=force_refresh)
        ad_active = bool(ad_health.get("installed") and ad_health.get("healthy"))

        # 3. Fast Zero-Browser Web Reader (`trafilatura` -> BS4 fallback)
        trafi_spec = importlib.util.find_spec("trafilatura")
        trafi_ver = ""
        if trafi_spec is not None:
            try:
                import trafilatura
                trafi_ver = str(getattr(trafilatura, "__version__", "installed") or "installed")
            except Exception:
                trafi_ver = "installed"

        # 4. Instant Everything NTFS File Search (`es.exe` -> os.scandir fallback)
        from core.lifecycle import lifecycle_manager
        es_bin = FileManagerTool._find_everything_es_binary()
        es_reachable = False
        if not lifecycle_manager.everything_enabled:
            es_note = "Disabled by user setting (pure Python os.scandir active; zero extra RAM)"
        else:
            with self._es_probe_lock:
                now_es = time.monotonic()
                with self._lock:
                    cached_es = self._last_es_snapshot if ((not force_refresh) and self._last_es_snapshot and (now_es - self._last_es_ts) < 15.0) else None
                if cached_es is not None:
                    es_bin, es_reachable, es_note = cached_es
                else:
                    es_note = "Not installed (Python os.scandir fallback active)"
                    if es_bin:
                        try:
                            proc = subprocess.run(
                                [es_bin, "-n", "1", "*.ini"],
                                capture_output=True,
                                text=True,
                                timeout=2.0,
                                shell=False,
                                creationflags=(0x08000000 if os.name == "nt" else 0),
                            )
                            es_reachable = proc.returncode == 0
                            if es_reachable:
                                es_note = f"Ready ({es_bin})"
                            elif lifecycle_manager.manage_everything_lifecycle and FileManagerTool._find_everything_gui_binary(es_bin):
                                es_note = f"Idle / On-Demand ({es_bin}; starts lazily on search)"
                            else:
                                es_note = f"Installed at {es_bin}, Everything service not reachable (os.scandir fallback active)"
                        except Exception as exc:
                            es_note = f"Installed at {es_bin}, IPC check error ({exc}); using os.scandir"
                    with self._lock:
                        self._last_es_snapshot = (es_bin or "", es_reachable, es_note)
                        self._last_es_ts = now_es

        # 5. On-demand 2B Visual GUI Grounding (`MAI-UI-2B`, keep_alive=0 -> Set-of-Mark fallback)
        mai_info = (inference_diagnostics or {}).get("mai_ui_2b") if isinstance(inference_diagnostics, dict) else None
        if not isinstance(mai_info, dict):
            mai_info = {"installed": False, "model": "ahmadwaqar/mai-ui:2b", "keep_alive": 0}
        mai_installed = bool(mai_info.get("installed"))

        engines = [
            {
                "id": "playwright-system-browser",
                "name": "Browser Engine",
                "installed": pw_spec is not None,
                "active": pw_active,
                "status_label": f"Active: Playwright ({pw_ch})" if pw_active else "Unavailable: install Playwright + Chrome/Edge",
                "detail": f"Persistent worker reusing {pw_ch} (isolated profile, zero CLI spawns, push-based overlay)" if pw_active else "Missing Playwright or system Chrome/Edge",
                "version": pw_ver,
                "auto_connect": bool(cdp_enabled),
                "install_cmd": "pip install playwright",
            },
            {
                "id": "agent-desktop",
                "name": "Windows Desktop Engine",
                "installed": bool(ad_health.get("installed")),
                "active": ad_active,
                "status_label": "Active: agent-desktop" if ad_active else "Fallback: pywinauto UIA",
                "detail": str(ad_health.get("status_summary") or "Ready"),
                "version": "",
                "install_cmd": "cargo install agent-desktop  # or add agent-desktop.exe to PATH",
            },
            {
                "id": "trafilatura",
                "name": "Fast Web Reader",
                "installed": trafi_spec is not None,
                "active": trafi_spec is not None,
                "status_label": "Active: trafilatura" if trafi_spec is not None else "Fallback: BeautifulSoup",
                "detail": f"v{trafi_ver} (fast=True Markdown, zero Chromium startup)" if trafi_spec is not None else "Not installed",
                "version": trafi_ver,
                "install_cmd": "pip install trafilatura",
            },
            {
                "id": "es.exe",
                "name": "Instant NTFS Search",
                "installed": bool(es_bin),
                "active": bool(lifecycle_manager.everything_enabled and es_bin and es_reachable),
                "ownership_status": (
                    "aria_owned"
                    if lifecycle_manager.is_owned_everything_alive()
                    else ("external_reused" if (es_bin and es_reachable) else "idle")
                ),
                "status_label": (
                    "Disabled (os.scandir mode)"
                    if not lifecycle_manager.everything_enabled
                    else ("Active: Everything es.exe" if (es_bin and es_reachable) else ("Idle (On-Demand)" if (es_bin and lifecycle_manager.manage_everything_lifecycle) else "Fallback: os.scandir"))
                ),
                "detail": es_note,
                "version": "",
                "install_cmd": "winget install voidtools.Everything.Cli",
            },
            {
                "id": "mai-ui-2b",
                "name": "On-Demand 2B Visual Grounder",
                "installed": mai_installed,
                "active": mai_installed,
                "status_label": f"Active: {mai_info.get('model')} (keep_alive=0)" if mai_installed else "Fallback: Annotated Set-of-Mark",
                "detail": "Triggered only when <3 labeled refs exist; strict keep_alive=0 VRAM eviction for qwen3.5:4b",
                "version": "",
                "keep_alive": 0,
                "install_cmd": "ollama pull ahmadwaqar/mai-ui:2b",
            },
        ]
        active_count = sum(1 for e in engines if e["active"])
        return {
            "engines": engines,
            "active_count": active_count,
            "total_count": len(engines),
            "vram_isolation_policy": "keep_alive=0 (<3 labeled refs gate; primary qwen3.5:4b stays VRAM resident)",
            "cdp_auto_connect": bool(cdp_enabled),
            "lifecycle": lifecycle_manager.get_managed_status(),
        }


hardware_monitor = HardwareMonitor()
