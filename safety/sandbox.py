"""
ARIA — Sandbox Manager
Enforces workspace boundaries — the agent can only operate within allowed paths.
"""

import os
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from config import WORKSPACE_DIR, BLOCKED_PATHS, BLOCKED_PATH_PATTERNS
from memory.logger import logger


class Sandbox:
    """Manages allowed and blocked paths for file operations."""

    def __init__(self):
        self._allowed_paths: list[Path] = [WORKSPACE_DIR]
        self._ensure_workspace()

    def _ensure_workspace(self):
        """Create workspace directory if it doesn't exist."""
        WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)

    def add_allowed_path(self, path: str | Path):
        """Add an additional allowed path."""
        p = Path(path).resolve()
        if not self.is_blocked(str(p)):
            self._allowed_paths.append(p)
            logger.info(f"Added allowed path: {p}", "SANDBOX")

    def is_allowed(self, path: str) -> bool:
        """Check if a path is within allowed directories."""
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

    def is_blocked(self, path: str) -> bool:
        """Check if a path is in blocked directories."""
        try:
            resolved = str(Path(path).resolve())
            upper = resolved.upper()

            # Check blocked paths
            for blocked in BLOCKED_PATHS:
                if upper.startswith(blocked.upper()):
                    return True

            # Check blocked patterns
            for pattern in BLOCKED_PATH_PATTERNS:
                if pattern.upper() in upper:
                    return True

            return False
        except Exception:
            return True  # If we can't resolve it, block it

    def validate_path(self, path: str, operation: str = "access") -> tuple[bool, str]:
        """
        Validate a file path for an operation.
        Returns (is_valid, reason).
        """
        if self.is_blocked(path):
            reason = f"BLOCKED: '{path}' is in a protected system directory."
            logger.safety(f"Path blocked for {operation}: {path}")
            return False, reason

        if not self.is_allowed(path):
            reason = (
                f"Path '{path}' is outside the workspace. "
                f"Files must be in: {WORKSPACE_DIR}"
            )
            logger.safety(f"Path outside workspace for {operation}: {path}")
            return False, reason

        return True, "OK"

    def get_workspace_path(self, filename: str) -> Path:
        """Get the full path for a file in the workspace."""
        # Prevent directory traversal attacks
        safe_name = Path(filename).name
        return WORKSPACE_DIR / safe_name

    def get_workspace_subpath(self, relative_path: str) -> Path:
        """Get a path within the workspace, allowing subdirectories."""
        # Resolve and verify it stays within workspace
        target = (WORKSPACE_DIR / relative_path).resolve()
        try:
            target.relative_to(WORKSPACE_DIR.resolve())
            return target
        except ValueError:
            logger.safety(f"Directory traversal attempt blocked: {relative_path}")
            return WORKSPACE_DIR / Path(relative_path).name

    @property
    def workspace(self) -> Path:
        return WORKSPACE_DIR
