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
import sys
import threading
import traceback
from collections import deque
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Callable

from config import LOG_BACKUP_COUNT, LOG_MAX_BYTES, LOG_TOTAL_MAX_MB, LOGS_DIR

_VALID_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})

_REDACT_PATTERNS = [
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/]+=*", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"((?:api[_-]?key|token|secret|password)\s*[=:]\s*['\"]?)([^\s'\",;]{6,})", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"), "[REDACTED_KEY]"),
]


class _PruningRotatingFileHandler(RotatingFileHandler):
    """RotatingFileHandler that prunes old log files on rollover and tolerates Windows file locks."""

    def __init__(self, *args: Any, prune_fn: Callable[[], None] | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._prune_fn = prune_fn
        self._rollover_lock_warned = False

    def doRollover(self) -> None:
        try:
            super().doRollover()
            self._rollover_lock_warned = False
        except PermissionError as exc:
            if not self._rollover_lock_warned:
                self._rollover_lock_warned = True
                try:
                    sys.stderr.write(f"[ARIA-LOG] Log rollover skipped (file locked on Windows): {exc}\n")
                except Exception:
                    pass
            try:
                if self.stream is None or getattr(self.stream, "closed", False):
                    self.stream = self._open()
            except OSError:
                pass
        if self._prune_fn is not None:
            try:
                self._prune_fn()
            except Exception:
                pass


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
        self._owned_handler: logging.Handler | None = None

        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        self._prune_old_logs()

        log_path = LOGS_DIR / "aria.log"
        self._file_logger = logging.getLogger("aria_core")
        self._file_logger.setLevel(logging.DEBUG)
        self._file_logger.propagate = False

        if not self._file_logger.handlers:
            handler = _PruningRotatingFileHandler(
                log_path,
                maxBytes=LOG_MAX_BYTES,
                backupCount=LOG_BACKUP_COUNT,
                encoding="utf-8",
                prune_fn=self._prune_old_logs,
            )
            handler.setLevel(logging.DEBUG)
            handler.setFormatter(
                logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
            )
            self._file_logger.addHandler(handler)
            self._owned_handler = handler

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
        """Keep total ARIA diagnostic log files below LOG_TOTAL_MAX_MB without touching unrelated files."""
        try:
            max_bytes = LOG_TOTAL_MAX_MB * 1024 * 1024
            active_log = (LOGS_DIR / "aria.log").resolve()
            candidates: list[tuple[Path, int, float]] = []
            for p in LOGS_DIR.glob("*.log*"):
                if not p.is_file():
                    continue
                low_name = p.name.lower()
                is_aria_log = low_name.startswith("aria") and (low_name.endswith(".log") or ".log." in low_name)
                if not is_aria_log:
                    continue
                try:
                    st = p.stat()
                    candidates.append((p, st.st_size, st.st_mtime))
                except OSError:
                    continue

            # Delete oldest unlocked backups before ever attempting to remove the active log file.
            candidates.sort(key=lambda item: (item[0].resolve() == active_log, item[2]))
            total = sum(sz for _, sz, _ in candidates)
            for p, sz, _ in candidates:
                if total <= max_bytes:
                    break
                if p.resolve() == active_log:
                    continue
                try:
                    p.unlink(missing_ok=True)
                    total -= sz
                except OSError:
                    # Windows lock or sharing violation: skip this file and keep pruning other old backups.
                    continue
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
        norm_level = str(level or "INFO").strip().upper()
        if norm_level == "WARN":
            norm_level = "WARNING"
        if norm_level not in _VALID_LEVELS:
            norm_level = "INFO"
        safe_msg = redact_sensitive(message).replace("\r", " ").replace("\n", " ")
        safe_cat = redact_sensitive(category or "SYSTEM").replace("\r", " ").replace("\n", " ")[:48] or "SYSTEM"
        timestamp = datetime.datetime.now().strftime("%H:%M:%S")
        entry = {
            "timestamp": timestamp,
            "level": norm_level,
            "category": safe_cat,
            "message": safe_msg,
        }

        with self._lock:
            self._entries.append(entry)
            callbacks = list(self._callbacks)

        log_func = getattr(self._file_logger, norm_level.lower(), self._file_logger.info)
        try:
            log_func(f"[{safe_cat}] {safe_msg}")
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
        tb = traceback.format_exc()
        if tb and tb.strip() != "NoneType: None":
            message = f"{message} | {tb.strip()}"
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
        n = int(count)
        if n <= 0:
            return []
        with self._lock:
            return list(self._entries)[-n:]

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
        """Flush and close only the rotating file handler owned by this logger instance."""
        closed = 0
        with self._lock:
            h = self._owned_handler
            if h is not None:
                try:
                    h.flush()
                    h.close()
                    if h in self._file_logger.handlers:
                        self._file_logger.removeHandler(h)
                    closed = 1
                except Exception:
                    pass
                self._owned_handler = None
        return {"handlers_closed": closed}


logger = AriaLogger()
