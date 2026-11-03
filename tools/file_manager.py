"""
ARIA — File Manager Tool
Creates, reads, copies, moves, and lists files in the workspace.
"""

import os
import shutil
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from tools.registry import ToolResult
from safety.sandbox import Sandbox
from memory.logger import logger
from config import WORKSPACE_DIR


class FileManagerTool:
    """Manages files within the sandboxed workspace."""

    def __init__(self, sandbox: Sandbox):
        self.sandbox = sandbox

    def execute(self, params: dict) -> ToolResult:
        operation = params.get("operation", "create")

        dispatch = {
            "create": self._create,
            "write": self._create,  # alias
            "read": self._read,
            "copy": self._copy,
            "move": self._move,
            "list": self._list,
            "delete": self._delete,
            "mkdir": self._mkdir,
        }

        handler = dispatch.get(operation)
        if not handler:
            return ToolResult(success=False, error=f"Unknown file operation: {operation}")

        return handler(params)

    def _get_safe_path(self, filename: str, operation: str) -> Path | ToolResult:
        # Normalise and resolve the path
        raw_path = Path(filename).resolve() if Path(filename).is_absolute() else (WORKSPACE_DIR / filename).resolve()
        
        # Verify it stays within workspace
        is_valid, reason = self.sandbox.validate_path(str(raw_path), operation=operation)
        if not is_valid:
            return ToolResult(success=False, error=reason)
            
        return raw_path

    def _create(self, params: dict) -> ToolResult:
        filename = params.get("filename", "output.txt")
        content = params.get("content", "")

        path = self._get_safe_path(filename, "create")
        if isinstance(path, ToolResult): return path
        
        path.parent.mkdir(parents=True, exist_ok=True)

        try:
            path.write_text(content, encoding="utf-8")
            return ToolResult(
                success=True,
                output=f"Created file: {path.name} ({len(content)} chars)",
                data={"file_path": str(path), "filename": path.name},
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to create file: {e}")

    def _read(self, params: dict) -> ToolResult:
        filename = params.get("filename", "")
        path = self._get_safe_path(filename, "read")
        if isinstance(path, ToolResult): return path

        if not path.exists():
            return ToolResult(success=False, error=f"File not found: {filename}")

        try:
            content = path.read_text(encoding="utf-8")
            return ToolResult(
                success=True,
                output=content,
                data={"content": content, "file_path": str(path)},
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to read file: {e}")

    def _copy(self, params: dict) -> ToolResult:
        source = params.get("filename", "")
        dest = params.get("destination", "")

        src_path = self._get_safe_path(source, "copy (source)")
        if isinstance(src_path, ToolResult): return src_path
        
        dst_path = self._get_safe_path(dest, "copy (dest)")
        if isinstance(dst_path, ToolResult): return dst_path

        if not src_path.exists():
            return ToolResult(success=False, error=f"Source file not found: {source}")

        try:
            shutil.copy2(src_path, dst_path)
            return ToolResult(success=True, output=f"Copied {source} → {dest}")
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to copy: {e}")

    def _move(self, params: dict) -> ToolResult:
        source = params.get("filename", "")
        dest = params.get("destination", "")

        src_path = self._get_safe_path(source, "move (source)")
        if isinstance(src_path, ToolResult): return src_path
        
        dst_path = self._get_safe_path(dest, "move (dest)")
        if isinstance(dst_path, ToolResult): return dst_path

        if not src_path.exists():
            return ToolResult(success=False, error=f"Source file not found: {source}")

        try:
            shutil.move(str(src_path), str(dst_path))
            return ToolResult(success=True, output=f"Moved {source} → {dest}")
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to move: {e}")

    def _list(self, params: dict) -> ToolResult:
        subdir = params.get("directory", "")
        if subdir:
            path = self._get_safe_path(subdir, "list")
            if isinstance(path, ToolResult): return path
        else:
            path = WORKSPACE_DIR

        if not path.exists():
            return ToolResult(success=False, error=f"Directory not found: {subdir}")

        try:
            items = []
            for item in sorted(path.iterdir()):
                kind = "📁" if item.is_dir() else "📄"
                size = f" ({item.stat().st_size} bytes)" if item.is_file() else ""
                items.append(f"{kind} {item.name}{size}")

            output = "\n".join(items) if items else "(empty workspace)"
            return ToolResult(
                success=True,
                output=output,
                data={"files": [str(f) for f in path.iterdir()]},
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to list directory: {e}")

    def _delete(self, params: dict) -> ToolResult:
        if not params.get("_confirmed", False):
            return ToolResult(success=False, error="deletion requires confirmation")
            
        filename = params.get("filename", "")
        path = self._get_safe_path(filename, "delete")
        if isinstance(path, ToolResult): return path

        if not path.exists():
            return ToolResult(success=False, error=f"File not found: {filename}")

        try:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            return ToolResult(success=True, output=f"Deleted: {filename}")
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to delete: {e}")

    def _mkdir(self, params: dict) -> ToolResult:
        dirname = params.get("filename", params.get("directory", ""))
        path = self._get_safe_path(dirname, "mkdir")
        if isinstance(path, ToolResult): return path

        try:
            path.mkdir(parents=True, exist_ok=True)
            return ToolResult(success=True, output=f"Created directory: {dirname}")
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to create directory: {e}")
