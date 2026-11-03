"""
ARIA — Sandbox Manager (v3.0)
Enforces workspace and file system boundaries.
Allows operations within authorized user directories (Workspace, Documents, Downloads, Desktop)
while strictly preventing access or modifications to Windows system roots.
"""

import os
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from config import (
    WORKSPACE_DIR, DOCUMENTS_DIR, DOWNLOADS_DIR, DESKTOP_DIR,
    BLOCKED_PATHS, BLOCKED_PATH_PATTERNS, ALLOWED_USER_ROOTS
)
from memory.logger import logger


class Sandbox:
    """Manages allowed user directories and blocks sensitive system directories."""

    def __init__(self):
        self._allowed_paths: list[Path] = [
            WORKSPACE_DIR.resolve(),
            DOCUMENTS_DIR.resolve(),
            DOWNLOADS_DIR.resolve(),
            DESKTOP_DIR.resolve(),
        ]
        self._ensure_directories()

    def _ensure_directories(self):
        for p in self._allowed_paths:
            try:
                p.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass

    def add_allowed_path(self, path: str | Path):
        """Add an additional allowed path if not blocked."""
        p = Path(path).resolve()
        if not self.is_blocked(str(p)):
            if p not in self._allowed_paths:
                self._allowed_paths.append(p)
                logger.info(f"Added authorized path: {p}", "SANDBOX")

    def is_blocked(self, path: str) -> bool:
        """Check if a path is in protected Windows system directories."""
        try:
            resolved = str(Path(path).resolve())
            upper = resolved.upper()

            # Check hard blocked roots
            for blocked in BLOCKED_PATHS:
                if upper.startswith(blocked.upper()):
                    return True

            # Check blocked patterns
            for pattern in BLOCKED_PATH_PATTERNS:
                if pattern.upper() in upper:
                    return True

            return False
        except Exception:
            return True

    def is_allowed(self, path: str) -> bool:
        """Check if a path is within authorized user directories."""
        try:
            resolved = Path(path).resolve()
            for allowed in self._allowed_paths:
                try:
                    resolved.relative_to(allowed)
                    return True
                except ValueError:
                    continue
            return False
        except Exception:
            return False

    def validate_path(self, path: str, operation: str = "access") -> tuple[bool, str]:
        """Validate a file path for an operation. Returns (is_valid, reason)."""
        if self.is_blocked(path):
            reason = f"BLOCKED: '{path}' is inside a protected system directory."
            logger.safety(f"System path blocked for {operation}: {path}")
            return False, reason

        if not self.is_allowed(path):
            reason = (
                f"Path '{path}' is outside authorized user folders. "
                f"Authorized locations include Workspace, Documents, Downloads, and Desktop."
            )
            logger.safety(f"Unauthorized path for {operation}: {path}")
            return False, reason

        return True, "OK"

    def resolve_safe_path(self, path_str: str, default_dir: Path | None = None) -> Path:
        """
        Intelligently resolves a user or agent-specified filename/path.
        - If absolute and allowed: returns resolved path.
        - If begins with Documents/Downloads/Desktop: maps to user folder.
        - Otherwise defaults to workspace or specified default_dir.
        """
        p = Path(path_str.strip('\'" '))

        # Handle user-friendly aliases
        parts = p.parts
        if parts:
            first = parts[0].lower()
            if first in ("documents", "my documents", "doc", "docs"):
                p = DOCUMENTS_DIR / Path(*parts[1:])
            elif first in ("downloads", "my downloads", "download"):
                p = DOWNLOADS_DIR / Path(*parts[1:])
            elif first in ("desktop", "my desktop"):
                p = DESKTOP_DIR / Path(*parts[1:])

        if not p.is_absolute():
            base = default_dir or WORKSPACE_DIR
            p = base / p

        resolved = p.resolve()

        # Prevent traversal outside allowed roots
        if self.is_blocked(str(resolved)) or not self.is_allowed(str(resolved)):
            # Safe fallback: force into workspace
            logger.warning(f"Path outside boundary redirected to workspace: {path_str}", "SANDBOX")
            return (WORKSPACE_DIR / Path(path_str).name).resolve()

        return resolved

    def get_workspace_path(self, filename: str) -> Path:
        """Get full path within workspace."""
        safe_name = Path(filename).name
        return WORKSPACE_DIR / safe_name

    def get_workspace_subpath(self, relative_path: str) -> Path:
        """Resolve path, defaulting to workspace unless explicitly targeting user folders."""
        return self.resolve_safe_path(relative_path)

    @property
    def workspace(self) -> Path:
        return WORKSPACE_DIR
