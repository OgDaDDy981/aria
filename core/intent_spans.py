"""ARIA — Intent Protected Spans, Math Safe-Eval & Normalization (Phase 1 Modular)."""

from __future__ import annotations

import ast
import csv
import datetime
import difflib
import operator
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from core.contracts import (
    DeliverableSpec,
    DeliverableType,
    IntentCategory,
    NamedEntity,
    OutcomeRequirement,
    PlanStepContract,
    ResponseMode,
    RouteConfidence,
    TaskContract,
    VISUAL_DELIVERABLE_TYPES,
    VisualizationFamily,
)

# Safe AST math operators (no eval)
_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def safe_eval_math(expr: str) -> float | int | None:
    """Evaluate a pure arithmetic expression safely using Python AST."""
    cleaned = expr.strip().replace("^", "**").replace("×", "*").replace("÷", "/")
    if not cleaned or len(cleaned) > 120:
        return None
    if not re.fullmatch(r"[0-9\s\+\-\*/%\(\)\.\*]+", cleaned):
        return None
    try:
        tree = ast.parse(cleaned, mode="eval")
    except SyntaxError:
        return None

    def _eval(node: ast.AST) -> float | int:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            return _UNARY_OPS[type(node.op)](_eval(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            if isinstance(node.op, ast.Pow):
                right = _eval(node.right)
                if abs(right) > 1000:
                    raise ValueError("Exponent too large")
            return _BIN_OPS[type(node.op)](_eval(node.left), _eval(node.right))
        raise ValueError("Unsupported expression")

    try:
        res = _eval(tree)
        if isinstance(res, float) and res.is_integer():
            return int(res)
        return round(res, 6) if isinstance(res, float) else res
    except Exception:
        return None


_COMMON_FILE_EXTENSIONS = frozenset({
    "py", "c", "cpp", "cc", "h", "hpp", "java", "js", "ts", "jsx", "tsx", "html", "htm", "css",
    "json", "md", "txt", "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "csv", "tsv",
    "png", "jpg", "jpeg", "webp", "gif", "svg", "bmp", "ico", "zip", "tar", "gz", "rar", "7z",
    "exe", "msi", "lnk", "bat", "ps1", "sh", "log", "yaml", "yml", "xml", "sql", "rs", "go",
})

_COMMON_DOMAIN_TLDS = frozenset({
    "com", "org", "net", "edu", "gov", "mil", "int", "io", "ai", "co", "dev", "app", "me", "tv",
    "gg", "ly", "to", "cc", "info", "biz", "tech", "xyz", "site", "online", "club", "live",
    "news", "blog", "shop", "store", "cloud", "space", "wiki", "so", "fm", "im", "sh", "is",
    "local", "internal", "test", "localhost", "example",
})

_PROTECTED_SPAN_RE = re.compile(
    r"(?P<code_block>```[\s\S]*?```)"
    r"|(?P<inline_code>`[^`\n]+`)"
    r"|(?P<url>(?:https?|file)://[^\s<>\"']+)"
    r"|(?P<double_quote>\"[^\"\n]{1,1000}\")"
    r"|(?P<single_quote>(?<![A-Za-z0-9_])'[^'\n]{1,1000}'(?![A-Za-z0-9_]))"
    r"|(?P<email>\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,12}\b)"
    r"|(?P<win_path>[A-Za-z]:\\[^\s\"'<>|?*]+|\\\\[^\s\"'<>|?*]+)"
    r"|(?P<rel_path>(?:~|\.{1,2})?/[^\s\"'<>|?*]+|\b(?:Documents|Downloads|Desktop|Workspace|Artifacts)[/\\][^\s\"'<>|?*]+)"
    r"|(?P<localhost>\blocalhost(?::\d{2,5})?(?:/[^\s<>\"']*)?)"
    r"|(?P<ipv4>\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{2,5})?(?:/[^\s<>\"']*)?)"
    r"|(?P<version>\bv?\d+(?:\.\d+){2,}[A-Za-z0-9._\-]*\b)"
    r"|(?P<dotted>\b[A-Za-z0-9](?:[A-Za-z0-9_\-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9_\-]{0,61}[A-Za-z0-9])?)+(?::\d{2,5})?(?:/[^\s<>\"']*)?)"
    r"|(?P<decimal>(?<![A-Za-z0-9_])\d+\.\d+(?![A-Za-z0-9_]))"
    r"|(?P<handle>(?<![A-Za-z0-9_])@[A-Za-z0-9_.\-]{2,64})",
    re.IGNORECASE,
)


def _classify_dotted_span(raw_val: str) -> str | None:
    """Distinguish filenames and domain/hostnames from accidental missing-space sentence periods."""
    base = raw_val.split("/", 1)[0].split(":", 1)[0]
    parts = base.split(".")
    if len(parts) < 2:
        return None
    last = parts[-1].lower()
    if last in _COMMON_FILE_EXTENSIONS and "/" not in raw_val and ":" not in raw_val:
        return "filename"
    if last in _COMMON_DOMAIN_TLDS or (len(last) == 2 and last.isalpha() and len(parts[0]) >= 2):
        # Reject obvious accidental lowercase sentence joins only if preceded by nothing? Domains have valid labels.
        return "domain"
    if len(parts) >= 3 and all(p and p.replace("-", "").isalnum() for p in parts) and last.isalpha() and 2 <= len(last) <= 10:
        return "domain"
    if "/" in raw_val or ":" in raw_val:
        return "domain"
    return None


def extract_protected_spans(text: str) -> list[dict[str, Any]]:
    """
    Identify non-overlapping spans that must remain verbatim during normalization and clause analysis:
    code blocks, URLs, quoted strings/payloads, emails, paths, domains, filenames, versions, decimals, handles.
    """
    s = text or ""
    if not s:
        return []
    spans: list[dict[str, Any]] = []
    for m in _PROTECTED_SPAN_RE.finditer(s):
        kind = m.lastgroup or "literal"
        raw_val = m.group(0)
        start, end = m.start(), m.end()
        if kind in ("url", "ipv4", "localhost", "dotted", "decimal", "handle"):
            while raw_val and raw_val[-1] in ".,;:!?":
                raw_val = raw_val[:-1]
                end -= 1
            if not raw_val:
                continue
        if kind in ("double_quote", "single_quote"):
            kind = "quoted_text"
        elif kind in ("win_path", "rel_path"):
            kind = "file_path"
        elif kind in ("localhost", "ipv4"):
            kind = "domain"
        elif kind == "dotted":
            sub_kind = _classify_dotted_span(raw_val)
            if sub_kind is None:
                continue
            kind = sub_kind
        spans.append({
            "kind": kind,
            "raw": raw_val,
            "inner": raw_val[1:-1] if kind == "quoted_text" and len(raw_val) >= 2 else raw_val,
            "start": start,
            "end": end,
        })
    return spans


def mask_protected_spans(text: str) -> tuple[str, list[dict[str, Any]]]:
    """Replace protected spans with collision-free sentinel tokens preserving exact offsets and originals."""
    s = text or ""
    spans = extract_protected_spans(s)
    if not spans:
        return s, []
    sentinel_prefix = "__ARIASPAN"
    while sentinel_prefix in s:
        sentinel_prefix += "X"
    out_parts: list[str] = []
    cursor = 0
    tokens_info: list[dict[str, Any]] = []
    for idx, sp in enumerate(spans):
        tok = f"{sentinel_prefix}_{idx}__"
        out_parts.append(s[cursor:sp["start"]])
        out_parts.append(tok)
        cursor = sp["end"]
        tokens_info.append({**sp, "token": tok})
    out_parts.append(s[cursor:])
    return "".join(out_parts), tokens_info


def restore_protected_spans(masked_text: str, spans: list[dict[str, Any]]) -> str:
    """Restore sentinel tokens back to exact original protected text."""
    out = masked_text or ""
    for sp in spans or []:
        tok = sp.get("token")
        if tok and tok in out:
            out = out.replace(tok, sp["raw"])
    return out


def normalize_informal_command(command: str) -> str:
    """Normalize clear conversational typos without mutating code spans, filenames, domains, URLs, quotes, or literals."""
    s = (command or "").strip()
    if not s:
        return s

    work, spans = mask_protected_spans(s)
    replacements = [
        (r"\bopne\b|\boepn\b|\bopn\b", "open"),
        (r"\blauch\b|\blaunc\b", "launch"),
        (r"\bcalcluate\b|\bcalclate\b|\bcalcualte\b", "calculate"),
        (r"\bwaht\b|\bwht\b", "what"),
        (r"\bpls\b|\bplz\b", "please"),
        (r"\bexlpain\b|\bexpln\b|\bexaplin\b|\bexplian\b", "explain"),
        (r"\btech\s+me\b", "teach me"),
        (r"\bteech\b", "teach"),
        (r"\balgoritm\b|\balgorihm\b", "algorithm"),
        (r"\bprogam\b|\bprogrm\b", "program"),
        (r"\bexmple\b|\bexmaple\b", "example"),
        (r"\bimplmentation\b|\bimplementaion\b", "implementation"),
        (r"\bslove\b", "solve"),
        (r"\bquestons\b|\bquestins\b", "questions"),
        (r"\bqueston\b|\bquestin\b", "question"),
        (r"\btutrial\b|\btutorail\b", "tutorial"),
        (r"\bformual\b|\bformla\b", "formula"),
        (r"\bmsg\b", "message"),
        (r"\bmsgs\b", "messages"),
        (r"\bms\s+word\b", "microsoft word"),
        (r"\bms\s+excel\b", "microsoft excel"),
        (r"\bms\s+powerpoint\b", "microsoft powerpoint"),
    ]
    out = work
    # Normalize clipped sentence/clause-initial 'pen <site/app>' -> 'open <site/app>' safely
    out = re.sub(
        r"(?:(?<=^)|(?<=\band\s)|(?<=\bthen\s)|(?<=,\s))pen(?=\s+(?:https?://|[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b|__ARIASPAN[X]*_\d+__|chrome\b|edge\b|youtube\b|spotify\b|notepad\b|calculator\b|word\b|excel\b|powerpoint\b|settings\b|explorer\b|terminal\b|firefox\b))",
        "open",
        out,
        flags=re.IGNORECASE,
    )
    for pat, repl in replacements:
        out = re.sub(rf"(?<!\.){pat}(?!\.)", repl, out, flags=re.IGNORECASE)

    out = normalize_visual_terms(out)
    return restore_protected_spans(out, spans)


_VISUAL_CANONICAL_VOCAB: tuple[str, ...] = (
    "diagrammatic",
    "diagrammatically",
    "diagram",
    "diagrams",
    "illustration",
    "illustrations",
    "illustrate",
    "illustrative",
    "schematic",
    "schematically",
    "pictorial",
    "visualize",
    "visualise",
    "visualization",
    "visualisation",
    "flowchart",
    "histogram",
    "timeline",
    "architecture",
)

_NON_VISUAL_LOOKALIKES: frozenset[str] = frozenset({
    "diagonal", "diagonals", "diagonally", "diameter", "diameters", "digital", "digitally",
    "dialogue", "dialogues", "dialysis", "diamond", "diamonds", "illusion", "illusions",
    "signal", "signals", "significant", "signature", "simulation", "simulations",
    "archive", "archives", "scheme", "schemes", "schedule", "scheduled", "scholar",
})

_CONDITIONAL_VISUAL_RE = re.compile(
    r"\b(?:if\s+possible|if\s+(?:helpful|useful|needed|appropriate)|when\s+(?:helpful|possible)|"
    r"optionally|preferably|try\s+to\s+(?:show|include|add|draw|illustrate)|can\s+also\s+(?:show|include|add))\b",
    re.IGNORECASE,
)


def normalize_visual_terms(masked_text: str) -> str:
    """
    Universally normalize morphological visual words and common spelling typos
    (e.g., diagramatic/digramatic -> diagrammatic, ilustration -> illustration,
    visulize -> visualize, schematik -> schematic) while keeping protected spans intact.
    """
    s = masked_text or ""
    if not s:
        return s

    def _fix_tok(m: re.Match[str]) -> str:
        tok = m.group(0)
        low = tok.lower()
        if len(low) < 6 or low in _NON_VISUAL_LOOKALIKES or low in _VISUAL_CANONICAL_VOCAB:
            return tok
        # Targeted morphological stem normalization for doubled/dropped characters
        if re.fullmatch(r"d[ia]+g+r+a*m+(?:a*t+i*c+(?:a*l+)?)?(?:l+y+)?", low):
            if "tic" in low or "at" in low:
                return "diagrammatically" if low.endswith("ly") else "diagrammatic"
            return "diagrams" if low.endswith("s") else "diagram"
        if re.fullmatch(r"i+l+u+s+t+r+a*t+(?:e|ed|es|ing|i*o*n*s*|i*v*e*)", low):
            if low.endswith("ive"):
                return "illustrative"
            if low.endswith("ions"):
                return "illustrations"
            if low.endswith("ion"):
                return "illustration"
            return "illustrate"
        if re.fullmatch(r"v+i+s+u*a+l+i+[sz]+(?:e|ed|ing|a+t+i+o+n*s*)", low):
            if "tion" in low:
                return "visualization"
            return "visualize"
        if re.fullmatch(r"s+c+h+e+m+a+t+i+[ck]+(?:a*l*l*y+)?", low):
            return "schematically" if low.endswith("ly") else "schematic"
        first = low[0]
        if first not in ("d", "i", "s", "p", "v", "f", "h", "t", "a"):
            return tok
        best = ""
        best_score = 0.0
        for cand in _VISUAL_CANONICAL_VOCAB:
            if cand[0] != first or abs(len(cand) - len(low)) > 2:
                continue
            ratio = difflib.SequenceMatcher(None, low, cand).ratio()
            if ratio >= 0.84 and ratio > best_score:
                best_score = ratio
                best = cand
        return best or tok

    return re.sub(r"\b[A-Za-z]{6,22}\b", _fix_tok, s)


def strip_visual_modifiers(text: str) -> str:
    """
    Remove conditional fillers and visual-delivery phrases cleanly from a prompt
    so the underlying conceptual or mathematical subject stays unpolluted.
    """
    masked, spans = mask_protected_spans(text or "")
    s = normalize_visual_terms(masked)
    s = _CONDITIONAL_VISUAL_RE.sub(" ", s)
    # Strip trailing or inline delivery clauses requesting diagrams/illustrations/figures/visuals
    s = re.sub(
        r"\b(?:(?:and\s+)?(?:also\s+)?(?:please\s+)?(?:show|include|add|give|draw|render|create|make|generate|provide|display)\s+)?"
        r"(?:with\s+|using\s+|via\s+|through\s+|as\s+|having\s+|showing\s+|the\s+|a\s+|an\s+)*"
        r"(?:neat|simple|clear|brief|helpful|basic|relevant|appropriate|clean|conceptual|mathematical)?\s*"
        r"(?:(?:diagrammatic|illustrative|pictorial|schematic|visual|graphic(?:al)?)\s+)*"
        r"(?:diagrams?|illustrations?|figures?|sketches?|schematics?|visuals?|visualizations?|visualisations?|aids?|representations?)"
        r"(?:\s+(?:too|as\s+well|for\s+it|here|please))*\b",
        " ",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(
        r"\b(?:diagrammatically|schematically|pictorially|visually)\b(?:\s+(?:too|as\s+well))?",
        " ",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(r"\b(?:too|as\s+well)\s*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip(" .,!?;:-")
    return restore_protected_spans(s, spans).strip(" .,!?;:-")


@dataclass
class IntentDecision:
    kind: str  # "deterministic_math" | "deterministic_time" | "deterministic_app" | "deterministic_sysinfo" | "chat" | "agentic"
    payload: dict[str, Any]


@dataclass
class DocumentRequestSpec:
    doc_type: str  # "docx" | "pdf" | "pptx" | "xlsx"
    topic: str
    style: str
    length: str
    open_app: bool
    edit_active_word: bool
    slide_count: Optional[int] = None
    filename_hint: str = ""
    wants_visuals: bool = False
    save_dir: str = ""  # "", "Desktop", "Downloads", "Documents", "Workspace"
    clean_title: str = ""
    short_header: str = ""
    filename_stem: str = ""
    page_count: Optional[int] = None
    speaker_count: Optional[int] = None
    duration_minutes: Optional[int] = None
    example_count: Optional[int] = None

