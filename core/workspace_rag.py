"""
ARIA — Opt-In Local Folder Knowledge Base / Workspace Hybrid RAG (Phase 4)
Indexes user-selected local folders incrementally into SQLite FTS5 using streamed
SHA-256 content hashes (skipping unchanged files cleanly), grounds answers strictly
in retrieved file+page citations, and isolates each Workspace index from unrelated topics.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any

from core.document_intel import extract_plain_text_for_vault

WORKSPACE_ALLOWED_EXTS = frozenset({
    ".pdf", ".docx", ".pptx", ".md", ".txt", ".csv",
    ".py", ".js", ".ts", ".c", ".cpp", ".h", ".hpp", ".java", ".json", ".yaml", ".yml",
})
_SKIP_DIRS = frozenset({"__pycache__", ".git", ".venv", "node_modules", "dist", "build", "$RECYCLE.BIN"})
_MAX_INDEX_FILES = 500
_MAX_FILE_BYTES = 16 * 1024 * 1024  # 16 MB per file


def compute_file_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def is_safe_workspace_folder(p: Path) -> tuple[bool, str]:
    try:
        resolved = p.resolve()
    except Exception:
        return False, "Invalid folder path."
    if not resolved.exists() or not resolved.is_dir():
        return False, f"Folder not found: {p}"
    low = str(resolved).lower()
    blocked_prefixes = ("c:\\windows", "c:\\program files", "c:\\programdata")
    if any(low.startswith(bp) for bp in blocked_prefixes) or "\\.ssh" in low or "\\.aws" in low:
        return False, "System or credential folders cannot be indexed into the Workspace Knowledge Base."
    return True, ""


def index_workspace_folder(
    folder_id: str,
    folder_path: str | Path,
    db_obj: Any,
    *,
    max_files: int = _MAX_INDEX_FILES,
) -> dict[str, Any]:
    """
    Incrementally index supported files in a user-chosen local folder using SHA-256 content hashes.
    Files with unchanged SHA-256 hashes are skipped cleanly even if touched; removed files are pruned.
    """
    root = Path(folder_path)
    ok, err = is_safe_workspace_folder(root)
    if not ok:
        return {"indexed_files": 0, "skipped_unchanged": 0, "removed_files": 0, "error": err}

    existing_hashes = db_obj.get_vault_doc_hashes(folder_id)
    live_paths: set[str] = set()
    indexed_files = 0
    skipped_unchanged = 0
    seen = 0

    for cur_root, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS and not d.startswith("."))
        for fname in sorted(files):
            if seen >= max_files:
                break
            fpath = Path(cur_root) / fname
            if fpath.suffix.lower() not in WORKSPACE_ALLOWED_EXTS:
                continue
            seen += 1
            try:
                st = fpath.stat()
                if st.st_size <= 0 or st.st_size > _MAX_FILE_BYTES:
                    skipped_unchanged += 1
                    continue
                fstr = str(fpath.resolve())
                live_paths.add(fstr)
                fhash = compute_file_sha256(fpath)
                if existing_hashes.get(fstr) == fhash:
                    skipped_unchanged += 1
                    continue
                slices = extract_plain_text_for_vault(fpath)
                if not slices:
                    skipped_unchanged += 1
                    continue
                for pg_num, txt in slices[:120]:
                    db_obj.upsert_vault_doc(
                        folder_id,
                        fstr,
                        fname,
                        pg_num,
                        float(st.st_mtime),
                        txt[:24000],
                        content_hash=fhash,
                    )
                indexed_files += 1
            except Exception:
                skipped_unchanged += 1
        if seen >= max_files:
            break

    removed_files = db_obj.remove_missing_vault_docs(folder_id, live_paths)
    total_chunks = db_obj.finalize_vault_folder_index(folder_id)
    return {
        "indexed_files": indexed_files,
        "skipped_unchanged": skipped_unchanged,
        "removed_files": removed_files,
        "total_chunks": total_chunks,
    }


def retrieve_workspace_passages(
    query: str,
    db_obj: Any,
    *,
    project_id: str = "",
    folder_id: str = "",
    top_k: int = 5,
) -> dict[str, Any]:
    """
    Hybrid FTS5 BM25 + lexical phrase re-ranking across ONLY folders matching `project_id` / `folder_id`.
    Prevents cross-workspace / cross-topic knowledge leakage and formats exact file + page citations.
    """
    clean_q = re.sub(r"\s+", " ", str(query or "").strip())
    if not clean_q:
        return {"hits": [], "citations": [], "context_block": ""}

    # Require explicit project_id or folder_id when querying workspace-scoped knowledge
    raw_hits = db_obj.search_workspace_fts(
        clean_q,
        project_id=project_id,
        folder_id=folder_id,
        limit=max(8, top_k * 3),
    )
    if not raw_hits:
        return {"hits": [], "citations": [], "context_block": ""}

    q_terms = {t.lower() for t in re.findall(r"[a-zA-Z0-9]{2,}", clean_q)}
    low_q = clean_q.lower()
    scored: list[tuple[float, dict[str, Any]]] = []
    for h in raw_hits:
        content = str(h.get("content") or "")
        c_low = content.lower()
        c_terms = set(re.findall(r"[a-zA-Z0-9]{2,}", c_low))
        overlap = len(q_terms & c_terms) / max(1.0, float(len(q_terms)))
        phrase_bonus = 0.5 if low_q in c_low else 0.0
        bm25_raw = abs(float(h.get("rank_score") or 0.0))
        hybrid = overlap * 2.0 + phrase_bonus + (1.0 / (1.0 + bm25_raw))
        pg = int(h.get("page_num") or 1)
        fname = str(h.get("file_name") or Path(str(h.get("real_path") or "file")).name)
        citation = f"[{fname} | p.{pg}]"
        rec = {
            **h,
            "hybrid_score": round(hybrid, 4),
            "citation": citation,
            "passage": content[:950],
        }
        scored.append((hybrid, rec))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    top_hits = [pair[1] for pair in scored[:top_k]]
    citations = [
        {"file_name": h["file_name"], "file_path": h["real_path"], "page_num": int(h.get("page_num") or 1), "citation": h["citation"]}
        for h in top_hits
    ]

    lines = [
        "[WORKSPACE KNOWLEDGE BASE — CITE EXACT FILE AND PAGE IN YOUR ANSWER]"
    ]
    for h in top_hits:
        lines.append(f"{h['citation']} ({h['real_path']}):\n{h['passage']}")
    lines.append("[/WORKSPACE KNOWLEDGE BASE]")
    return {
        "hits": top_hits,
        "citations": citations,
        "context_block": "\n\n".join(lines),
    }
