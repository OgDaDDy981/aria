"""
ARIA — Bounded Logging System (v5.0)
Thread-safe rotating file logging with sensitive-token redaction,
bounded disk storage enforcement, and SSE live log streaming.
"""

from __future__ import annotations

import datetime
import logging
import queue
import re
import threading
from collections import deque
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable

from config import LOG_BACKUP_COUNT, LOG_MAX_BYTES, LOG_TOTAL_MAX_MB, LOGS_DIR

_REDACT_PATTERNS = [
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{8,}", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"((?:api[_-]?key|token|secret|password)\s*[=:]\s*['\"]?)([^\s'\",;]{6,})", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9]{16,}\b"), "[REDACTED_KEY]"),
]


def redact_sensitive(text: str) -> str:
    """Redact credentials, tokens, and API keys before writing logs."""
    if not text:
        return ""
    out = str(text)
    for rx, repl in _REDACT_PATTERNS:
        out = rx.sub(repl, out)
    try:
        from safety.secrets import redact_secrets
        out = redact_secrets(out)
    except Exception:
        pass
    return out


class AriaLogger:
    """Thread-safe logger with rotating files, disk quota pruning, and SSE streaming."""

    def __init__(self, max_memory_entries: int = 500) -> None:
        self._lock = threading.Lock()
        self._entries: deque[dict] = deque(maxlen=max_memory_entries)
        self._callbacks: list[Callable[[dict], None]] = []

        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        self._prune_old_logs()

        log_path = LOGS_DIR / "aria.log"
        self._file_logger = logging.getLogger("aria_core")
        self._file_logger.setLevel(logging.DEBUG)
        self._file_logger.propagate = False

        if not self._file_logger.handlers:
            handler = RotatingFileHandler(
                log_path,
                maxBytes=LOG_MAX_BYTES,
                backupCount=LOG_BACKUP_COUNT,
                encoding="utf-8",
            )
            handler.setLevel(logging.DEBUG)
            handler.setFormatter(
                logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
            )
            self._file_logger.addHandler(handler)

        try:
            from core.lifecycle import lifecycle_manager
            lifecycle_manager.register_shutdown_hook(
                f"logger_flush:{id(self)}",
                self.close,
                priority=98,
                idle_reclaim=False,
            )
        except Exception:
            pass

    def _prune_old_logs(self) -> None:
        """Keep total diagnostic log directory below LOG_TOTAL_MAX_MB."""
        try:
            max_bytes = LOG_TOTAL_MAX_MB * 1024 * 1024
            files = sorted(
                (p for p in LOGS_DIR.glob("*") if p.is_file()),
                key=lambda p: p.stat().st_mtime,
            )
            total = sum(p.stat().st_size for p in files)
            while total > max_bytes and len(files) > 1:
                oldest = files.pop(0)
                sz = oldest.stat().st_size
                oldest.unlink(missing_ok=True)
                total -= sz
        except Exception:
            pass

    def add_callback(self, callback: Callable[[dict], None]) -> None:
        with self._lock:
            self._callbacks.append(callback)

    def remove_callback(self, callback: Callable[[dict], None]) -> None:
        with self._lock:
            if callback in self._callbacks:
                self._callbacks.remove(callback)

    def _log(self, level: str, message: str, category: str = "SYSTEM") -> None:
        safe_msg = redact_sensitive(message)
        timestamp = datetime.datetime.now().strftime("%H:%M:%S")
        entry = {
            "timestamp": timestamp,
            "level": level,
            "category": category,
            "message": safe_msg,
        }

        with self._lock:
            self._entries.append(entry)
            callbacks = list(self._callbacks)

        log_func = getattr(self._file_logger, level.lower(), self._file_logger.info)
        try:
            log_func(f"[{category}] {safe_msg}")
        except Exception:
            pass

        dead: list[Callable] = []
        for cb in callbacks:
            try:
                cb(entry)
            except Exception:
                dead.append(cb)
        if dead:
            with self._lock:
                for d in dead:
                    if d in self._callbacks:
                        self._callbacks.remove(d)

    def debug(self, message: str, category: str = "SYSTEM") -> None:
        self._log("DEBUG", message, category)

    def info(self, message: str, category: str = "SYSTEM") -> None:
        self._log("INFO", message, category)

    def warning(self, message: str, category: str = "SYSTEM") -> None:
        self._log("WARNING", message, category)

    def warn(self, message: str, category: str = "SYSTEM") -> None:
        self._log("WARNING", message, category)

    def error(self, message: str, category: str = "SYSTEM") -> None:
        self._log("ERROR", message, category)

    def critical(self, message: str, category: str = "SYSTEM") -> None:
        self._log("CRITICAL", message, category)

    def exception(self, message: str, category: str = "SYSTEM") -> None:
        self._log("ERROR", message, category)

    def success(self, message: str, category: str = "SYSTEM") -> None:
        self._log("INFO", f"[OK] {message}", category)

    def step(self, step_num: int, total: int, message: str) -> None:
        self._log("INFO", f"[Step {step_num}/{total}] {message}", "EXECUTOR")

    def tool(self, tool_name: str, message: str) -> None:
        self._log("INFO", message, f"TOOL:{tool_name}")

    def safety(self, message: str) -> None:
        self._log("WARNING", message, "SAFETY")

    def hitl(self, message: str) -> None:
        self._log("INFO", message, "HITL")

    def get_recent(self, count: int = 50) -> list[dict]:
        with self._lock:
            return list(self._entries)[-count:]

    def get_all(self) -> list[dict]:
        with self._lock:
            return list(self._entries)

    def subscribe(self):
        q: queue.Queue = queue.Queue(maxsize=150)

        def callback(entry: dict) -> None:
            try:
                q.put_nowait(entry)
            except queue.Full:
                pass

        self.add_callback(callback)
        return q, lambda: self.remove_callback(callback)

    def close(self) -> dict[str, Any]:
        """Flush and close rotating file handlers cleanly during application shutdown."""
        closed = 0
        with self._lock:
            for h in list(self._file_logger.handlers):
                try:
                    h.flush()
                    h.close()
                    self._file_logger.removeHandler(h)
                    closed += 1
                except Exception:
                    pass
        return {"handlers_closed": closed}


logger = AriaLogger()
