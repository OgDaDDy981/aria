"""
ARIA — File Manager Tool (v3.0)
Creates, reads, copies, moves, lists, and searches files across authorized user folders.
Includes native PDF extraction support via pypdf.
"""

import os
import shutil
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from tools.registry import ToolResult
from safety.sandbox import Sandbox
from memory.logger import logger
from config import WORKSPACE_DIR, DOWNLOADS_DIR, DOCUMENTS_DIR, DESKTOP_DIR


class FileManagerTool:
    """Manages files within authorized user paths (Workspace, Documents, Downloads, Desktop)."""

    def __init__(self, sandbox: Sandbox):
        self.sandbox = sandbox

    def execute(self, params: dict) -> ToolResult:
        operation = params.get("operation", "create").lower()

        dispatch = {
            "create": self._create,
            "write": self._create,
            "read": self._read,
            "read_pdf": self._read_pdf,
            "copy": self._copy,
            "move": self._move,
            "list": self._list,
            "delete": self._delete,
            "mkdir": self._mkdir,
            "search": self._search,
            "find": self._search,
            "exists": self._exists,
        }

        handler = dispatch.get(operation)
        if not handler:
            return ToolResult(success=False, error=f"Unknown file operation: {operation}")

        return handler(params)

    def _get_safe_path(self, filename: str, operation: str) -> Path | ToolResult:
        if not filename:
            return ToolResult(success=False, error=f"No filename provided for {operation}")
        safe_path = self.sandbox.resolve_safe_path(filename)
        is_valid, reason = self.sandbox.validate_path(str(safe_path), operation=operation)
        if not is_valid:
            return ToolResult(success=False, error=reason)
        return safe_path

    def _create(self, params: dict) -> ToolResult:
        filename = params.get("filename", "output.txt")
        content = params.get("content", "")

        path = self._get_safe_path(filename, "create")
        if isinstance(path, ToolResult):
            return path

        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            return ToolResult(
                success=True,
                output=f"Created file: {path} ({len(content)} characters)",
                data={"file_path": str(path), "filename": path.name, "exists": True},
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to create file: {e}")

    def _read(self, params: dict) -> ToolResult:
        filename = params.get("filename", "")
        if not filename:
            return ToolResult(success=False, error="No filename provided to read")

        # Automatically route .pdf files to PDF reader
        if filename.lower().endswith(".pdf"):
            return self._read_pdf(params)

        path = self._get_safe_path(filename, "read")
        if isinstance(path, ToolResult):
            return path

        if not path.exists():
            return ToolResult(success=False, error=f"File not found: {filename} at {path}")

        try:
            content = path.read_text(encoding="utf-8", errors="replace")
            # Truncate if gigantic
            display_content = content
            if len(display_content) > 10000:
                display_content = display_content[:10000] + f"\n\n[... Truncated ({len(content)} chars total) ...]"
            return ToolResult(
                success=True,
                output=display_content,
                data={"content": content, "file_path": str(path), "size": path.stat().st_size},
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to read file: {e}")

    def _read_pdf(self, params: dict) -> ToolResult:
        """Extract plain text from a PDF file using pypdf."""
        filename = params.get("filename", "")
        path = self._get_safe_path(filename, "read_pdf")
        if isinstance(path, ToolResult):
            return path

        if not path.exists():
            return ToolResult(success=False, error=f"PDF file not found: {path}")

        try:
            import pypdf
            reader = pypdf.PdfReader(str(path))
            num_pages = len(reader.pages)
            text_parts = []
            for i, page in enumerate(reader.pages):
                page_text = page.extract_text() or ""
                if page_text.strip():
                    text_parts.append(f"--- Page {i+1} ---\n{page_text.strip()}")

            full_text = "\n\n".join(text_parts)
            if not full_text.strip():
                full_text = "(The PDF appears to be empty or contains scanned images without embedded text)"

            summary_preview = full_text[:8000] + (f"\n\n[... Truncated ({len(full_text)} chars total across {num_pages} pages) ...]" if len(full_text) > 8000 else "")

            return ToolResult(
                success=True,
                output=f"Extracted text from {path.name} ({num_pages} pages):\n\n{summary_preview}",
                data={"content": full_text, "pages": num_pages, "file_path": str(path)},
            )
        except ImportError:
            return ToolResult(success=False, error="pypdf is not installed. Run: pip install pypdf")
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to parse PDF: {e}")

    def _search(self, params: dict) -> ToolResult:
        """Search for a file matching pattern across user folders."""
        query = params.get("query", params.get("filename", "")).lower()
        directory = params.get("directory", "")

        search_roots = []
        if directory:
            p = self.sandbox.resolve_safe_path(directory)
            search_roots = [p] if p.exists() else []
        else:
            search_roots = [DOWNLOADS_DIR, DOCUMENTS_DIR, WORKSPACE_DIR, DESKTOP_DIR]

        found = []
        for root in search_roots:
            if not root.exists():
                continue
            try:
                for item in root.glob("**/*"):
                    if item.is_file() and query in item.name.lower():
                        found.append(str(item))
                        if len(found) >= 15:
                            break
            except Exception:
                continue

        if found:
            formatted = f"Found {len(found)} matching file(s):\n" + "\n".join(f"- {f}" for f in found)
            return ToolResult(
                success=True,
                output=formatted,
                data={"files": found, "first_match": found[0]},
            )
        else:
            return ToolResult(
                success=False,
                error=f"No files matching '{query}' found in {', '.join(r.name for r in search_roots)}",
            )

    def _exists(self, params: dict) -> ToolResult:
        filename = params.get("filename", "")
        path = self._get_safe_path(filename, "exists")
        if isinstance(path, ToolResult):
            return path
        exists = path.exists()
        return ToolResult(
            success=exists,
            output=f"File exists: {path}" if exists else f"File does not exist: {path}",
            data={"exists": exists, "file_path": str(path)},
        )

    def _copy(self, params: dict) -> ToolResult:
        source = params.get("filename", "")
        dest = params.get("destination", "")
        src_path = self._get_safe_path(source, "copy (source)")
        if isinstance(src_path, ToolResult): return src_path
        dst_path = self._get_safe_path(dest, "copy (dest)")
        if isinstance(dst_path, ToolResult): return dst_path

        if not src_path.exists():
            return ToolResult(success=False, error=f"Source not found: {source}")

        try:
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_path, dst_path)
            return ToolResult(success=True, output=f"Copied {source} → {dst_path}")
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
            return ToolResult(success=False, error=f"Source not found: {source}")

        try:
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src_path), str(dst_path))
            return ToolResult(success=True, output=f"Moved {source} → {dst_path}")
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to move: {e}")

    def _list(self, params: dict) -> ToolResult:
        subdir = params.get("directory", "")
        path = self.sandbox.resolve_safe_path(subdir) if subdir else WORKSPACE_DIR

        if not path.exists():
            return ToolResult(success=False, error=f"Directory not found: {subdir or path}")

        try:
            items = []
            for item in sorted(path.iterdir()):
                kind = "📁" if item.is_dir() else "📄"
                size = f" ({item.stat().st_size} bytes)" if item.is_file() else ""
                items.append(f"{kind} {item.name}{size}")

            output = "\n".join(items) if items else "(empty directory)"
            return ToolResult(
                success=True,
                output=output,
                data={"files": [str(f) for f in path.iterdir()]},
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to list directory: {e}")

    def _delete(self, params: dict) -> ToolResult:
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
            return ToolResult(success=True, output=f"Deleted: {path}")
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to delete: {e}")

    def _mkdir(self, params: dict) -> ToolResult:
        dirname = params.get("directory", params.get("filename", ""))
        path = self._get_safe_path(dirname, "mkdir")
        if isinstance(path, ToolResult): return path

        try:
            path.mkdir(parents=True, exist_ok=True)
            return ToolResult(success=True, output=f"Created directory: {path}")
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to create directory: {e}")
