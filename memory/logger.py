"""
ARIA — Logging System
Structured logging for all agent actions, displayed in UI and saved to file.
"""

import logging
import datetime
from pathlib import Path
from collections import deque

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from config import LOGS_DIR


class AriaLogger:
    """Thread-safe logger that writes to file and keeps recent entries in memory for UI."""

    def __init__(self, max_memory_entries: int = 500):
        self._entries: deque = deque(maxlen=max_memory_entries)
        self._callbacks: list = []  # UI callbacks for live updates

        # File logger
        log_filename = datetime.datetime.now().strftime("aria_%Y%m%d.log")
        log_path = LOGS_DIR / log_filename

        self._file_logger = logging.getLogger("aria")
        self._file_logger.setLevel(logging.DEBUG)

        # Avoid duplicate handlers on re-init
        if not self._file_logger.handlers:
            file_handler = logging.FileHandler(log_path, encoding="utf-8")
            file_handler.setLevel(logging.DEBUG)
            formatter = logging.Formatter(
                "%(asctime)s | %(levelname)-7s | %(message)s",
                datefmt="%H:%M:%S",
            )
            file_handler.setFormatter(formatter)
            self._file_logger.addHandler(file_handler)

    def add_callback(self, callback):
        """Register a callback function that receives new log entries for UI display."""
        self._callbacks.append(callback)

    def remove_callback(self, callback):
        """Unregister a log subscriber callback."""
        try:
            if callback in self._callbacks:
                self._callbacks.remove(callback)
        except Exception:
            pass

    def _log(self, level: str, message: str, category: str = "SYSTEM"):
        """Internal logging method."""
        timestamp = datetime.datetime.now().strftime("%H:%M:%S")
        entry = {
            "timestamp": timestamp,
            "level": level,
            "category": category,
            "message": message,
        }
        self._entries.append(entry)

        # Write to file
        log_func = getattr(self._file_logger, level.lower(), self._file_logger.info)
        log_func(f"[{category}] {message}")

        # Notify UI callbacks (auto-prune dead ones)
        for i in range(len(self._callbacks) - 1, -1, -1):
            try:
                self._callbacks[i](entry)
            except Exception:
                self._callbacks.pop(i)

    def info(self, message: str, category: str = "SYSTEM"):
        self._log("INFO", message, category)

    def warning(self, message: str, category: str = "SYSTEM"):
        self._log("WARNING", message, category)

    def error(self, message: str, category: str = "SYSTEM"):
        self._log("ERROR", message, category)

    def success(self, message: str, category: str = "SYSTEM"):
        self._log("INFO", f"✅ {message}", category)

    def step(self, step_num: int, total: int, message: str):
        self._log("INFO", f"[Step {step_num}/{total}] {message}", "EXECUTOR")

    def tool(self, tool_name: str, message: str):
        self._log("INFO", message, f"TOOL:{tool_name}")

    def safety(self, message: str):
        self._log("WARNING", message, "SAFETY")

    def hitl(self, message: str):
        self._log("INFO", message, "HITL")

    def get_recent(self, count: int = 50) -> list[dict]:
        """Get the most recent log entries."""
        return list(self._entries)[-count:]

    def get_all(self) -> list[dict]:
        """Get all in-memory log entries."""
        return list(self._entries)

    def subscribe(self):
        """Returns (queue, unsubscribe_fn) that receives new log entries (for SSE)."""
        import queue
        q = queue.Queue(maxsize=100)
        
        def callback(entry):
            try:
                q.put_nowait(entry)
            except queue.Full:
                pass
                
        self.add_callback(callback)
        return q, lambda: self.remove_callback(callback)

# Global logger instance
logger = AriaLogger()
