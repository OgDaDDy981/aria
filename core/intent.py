"""
ARIA — Intent Recognition, Typo Normalization, Ambiguity Detection & Fast-Path Router (v5.1)
Handles trivial deterministic tasks directly without invoking expensive LLM inference,
detects single-shot document workflows, and identifies material domain ambiguity
against conversation/attachment/memory context before generating off-target content.
"""

from __future__ import annotations

import ast
import csv
import datetime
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
    for pat, repl in replacements:
        out = re.sub(rf"(?<!\.){pat}(?!\.)", repl, out, flags=re.IGNORECASE)

    return restore_protected_spans(out, spans)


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


_ACTION_VERBS_RE = re.compile(
    r"\b("
    r"open|launch|start|close|kill|focus|arrange|minimize|maximize|"
    r"create|make|generate|prepare|draft|build|compile|execute|run|test|debug|"
    r"save|write|append|insert|add|edit|export|format|"
    r"organize|sort|clean\s+up|move|copy|rename|delete|remove|extract|archive|zip|unzip|duplicate|"
    r"search\s+(?:the\s+)?(?:web|online|internet|downloads|documents|files|for)|research|compare|browse|navigate|download|fill|click|type|"
    r"send|message|whatsapp|"
    r"word|docx|excel|xlsx|spreadsheet|powerpoint|pptx|slides|presentation|pdf|"
    r"c\s+program|c\+\+\s+program|python\s+script|folder|directory|file|screenshot|screen"
    r")\b",
    re.IGNORECASE,
)

_CHAT_PREFIX_RE = re.compile(
    r"^(?:hi|hello|hey|good\s+(?:morning|afternoon|evening)|thanks|thank\s+you|"
    r"who\s+are\s+you|what\s+can\s+you|what\s+is\b|who\s+is\b|why\s+is\b|"
    r"how\s+does\b|explain\b|define\b|summarize\s+the\s+concept|tell\s+me\s+about\b)",
    re.IGNORECASE,
)

_SIMPLE_APP_OPEN_RE = re.compile(
    r"^(?:please\s+)?(?:open|launch|start)\s+(?:the\s+)?([a-zA-Z0-9 ._\-]+?)(?:\s+app|\s+application|\s+idle|\s+shell|\s+repl)?[.!?]*$",
    re.IGNORECASE,
)

_KNOWN_SIMPLE_APPS = {
    "calculator", "calc", "notepad", "paint", "mspaint",
    "file explorer", "explorer", "task manager", "terminal", "windows terminal",
    "chrome", "google chrome", "edge", "microsoft edge", "firefox",
    "word", "microsoft word", "excel", "microsoft excel",
    "powerpoint", "microsoft powerpoint", "vs code", "vscode", "code", "python",
}

# Pre-execution check distinguishing conversational coding/explanation from OS actions
_EXPLICIT_CODE_EXEC_RE = re.compile(
    r"\b(?:compile(?:\s+and\s+(?:run|execute|test))?|gcc\b|g\+\+\b|pytest\b|unittest\b|"
    r"(?<!how to )(?<!to )\b(?:execute|run)\s+(?:the\s+|this\s+|my\s+|a\s+|an\s+)?(?:python|c|c\+\+|code|script|program|test(?:\s+cases?)?)\b|"
    r"(?:run|execute|verify|pass)\s+(?:the\s+|all\s+|its\s+)?test\s+cases?|"
    r"create\s+(?:a\s+)?(?:c|c\+\+|python)\s+(?:file|script|program)\s+and\s+(?:run|compile|test))\b",
    re.IGNORECASE,
)
_EXPLICIT_WEB_MEDIA_RE = re.compile(
    r"(?:\b(?:play|watch|stream|pause|resume|mute|unmute)\s+(?:the\s+|a\s+|an\s+|my\s+)?(?:video|song|music|track|podcast|audio|media|playback)\b"
    r"|\b(?:play|watch|stream|search|open|launch|start|browse|visit|navigate(?:\s+to)?|go\s+to|look\s+up)\s+(?:[\w'\"@.-]+\s+){0,4}(?:on\s+)?(?:youtube|youtu\.be|spotify|vimeo|twitch|netflix|chrome|google\s+chrome|msedge|microsoft\s+edge|browser)\b"
    r"|\b(?:open|launch|start|close|minimize|maximize|focus)\s+(?:the\s+|my\s+)?(?:youtube|spotify|chrome|google\s+chrome|msedge|microsoft\s+edge|firefox|browser)\b"
    r"|\b(?:search\s+(?:the\s+)?web|search\s+online|research\s+online|look\s+up\s+online)\b"
    r"|https?://[^\s<>\"']+)",
    re.IGNORECASE,
)

_TIME_RE = re.compile(
    r"^(?:what(?:'s|\s+is)\s+the\s+(?:current\s+)?(?:time(?:\s+and\s+date)?|date(?:\s+and\s+time)?)(?:\s+(?:right\s+now|now))?|"
    r"what\s+time\s+is\s+it(?:\s+(?:right\s+now|now))?|current\s+(?:time(?:\s+and\s+date)?|date(?:\s+and\s+time)?)|"
    r"(?:today'?s?\s+date|date\s+today)|"
    r"tell\s+me\s+the\s+(?:time(?:\s+and\s+date)?|date)(?:\s+(?:right\s+now|now))?|time\s+please)[?!.]*$",
    re.IGNORECASE,
)

_SYSINFO_RE = re.compile(
    r"^(?:check\s+)?(?:system\s+(?:status|info|health|diagnostics|specs)|hardware\s+(?:info|stats|specs)|"
    r"(?:check\s+)?(?:vram|ram|cpu|disk)\s+(?:usage|info|status))[?!.]*$",
    re.IGNORECASE,
)


_POLITE_OPENER_RE = re.compile(
    r"^(?:hey\s+aria[,]?\s+|hi\s+aria[,]?\s+|hello\s+aria[,]?\s+|please\s+|"
    r"can\s+(?:you|u)\s+(?:please\s+)?|could\s+(?:you|u)\s+(?:please\s+)?|"
    r"would\s+(?:you|u)\s+(?:please\s+)?|will\s+(?:you|u)\s+(?:please\s+)?|"
    r"i\s+(?:just\s+)?want\s+(?:you\s+)?to\s+|help\s+me\s+(?:to\s+)?|"
    r"tell\s+me\s+|show\s+me\s+)+",
    re.IGNORECASE,
)

_EXPLICIT_CODE_EXEC_STRICT_RE = re.compile(
    r"\b(?:compile(?:\s+and\s+(?:run|execute|test))?|"
    r"run\s+(?:the\s+|this\s+|my\s+|a\s+|an\s+)?(?:[\w.\-/\\]+\.(?:py|c|cpp|cc|java|js|ts|rs|go|sh|ps1)\b|"
    r"(?:python|c\+\+|c|java|javascript|node|code|script|program|test(?:\s+cases?)?)\b)|"
    r"execute\s+(?:the\s+|this\s+|my\s+|a\s+|an\s+)?(?:[\w.\-/\\]+\.(?:py|c|cpp|js|sh|ps1)\b|"
    r"(?:python|c\+\+|c|java|code|script|program|command|it)\b)|"
    r"gcc\b|g\+\+\b|pytest\b|unittest\b|"
    r"check\s+(?:the\s+)?(?:program|script|code)\s+output|"
    r"benchmark\s+(?:my|this)\s+code|"
    r"create\s+(?:a\s+)?(?:c|c\+\+|python)\s+(?:file|script|program)\s+and\s+(?:run|compile|test))\b",
    re.IGNORECASE,
)

_EDU_CODING_QA_RE = re.compile(
    r"(?:\b(?:teach|explain|show|give|write|provide|implement|walk\s+through|demonstrate|learn|understand)\b"
    r".{0,55}\b(?:code|program|script|snippet|implementation|algorithm|logic|syntax|traversal|recursion)\b"
    r"|\b(?:written|coded|implemented)\s+in\s+(?:c\s+language|c\+\+(?=\W|$)|c\b|python|java|javascript|js|typescript|ts|sql|rust|go)"
    r"|\b(?:in\s+(?:c\s+language|c\+\+(?=\W|$)|python\b|java\b|javascript\b|rust\b|go\b)).{0,45}\b(?:code|logic|explain|easy|ez|simple|way)\b"
    r"|\b(?:code|program|implementation|algorithm)\s+(?:for|of|in|using)\s+.{0,45}\b(?:in\s+)?(?:c\s+language|c\+\+(?=\W|$)|python|java|javascript|sql|rust|go|\bc\b))",
    re.IGNORECASE,
)

_CONSEQUENTIAL_FILE_OR_SYSTEM_RE = re.compile(
    r"(?:\b(?:organize|rename|delete|remove|move|copy|zip|unzip|archive|clean\s+(?:\w+\s+)?up|list\s+files|read\s+file|"
    r"save\s+(?:it\s+)?(?:to|as|into)|write\s+to\s+file|export\s+(?:to|as)|take\s+(?:a\s+)?screenshot)\b"
    r"|\b(?:downloads|documents|desktop|workspace)\s+(?:folder|stuff|files?|directory)\b"
    r"|\b(?:check|clean|sort|organize|inspect|manage|open)\s+.{0,25}\b(?:downloads|documents|desktop|files?|folder|directory)\b"
    r"|[A-Za-z]:\\[^\s\"']+)",
    re.IGNORECASE,
)


_EXPLANATORY_CLAUSE_RE = re.compile(
    r"(?:\b(?:explain|teach(?:\s+me)?|help\s+me\s+(?:understand|learn)|"
    r"how\s+(?:to|do\s+(?:i|you|we|they)|can\s+(?:i|you|we)|does|is|would)|"
    r"what\s+(?:is|are|does|do|happens|would)|why\s+(?:does|do|is|are|would)|"
    r"walk\s+me\s+through|demonstrate\s+how|concept\s+of|theory\s+of|"
    r"techniques?\s+(?:for|of)|tips?\s+(?:for|on)|guide\s+(?:to|for)|best\s+practices\s+(?:for|of)|"
    r"meaning\s+of|syntax\s+(?:of|for)|algorithm\s+(?:for|to))\b"
    r"|\b(?:show|give|write|provide|implement)\s+(?:me\s+)?(?:a|an|the|some)?\s*"
    r"(?:c\+\+|c|python|java|javascript|js|typescript|ts|rust|go|sql)\s+"
    r"(?:program|code|snippet|function|implementation|example|solution)\b"
    r"|\b(?:linked[\s\-]?list|binary\s+(?:search\s+)?tree|avl\s+tree|red[\s\-]?black\s+tree|heap|hash\s+table|stack|queue)\s+(?:node|element|item|entry|key)\b)",
    re.IGNORECASE,
)

_NEGATION_LEAD_RE = re.compile(
    r"(?:^|\b)(?:don'?t|do\s+not|doesn'?t|never|avoid|skip|stop|without|no\s+|not\s+|instead\s+of|rather\s+than)\b",
    re.IGNORECASE,
)


def _extract_clause_exclusions(clause_low: str) -> list[str]:
    """Identify negated actions or excluded artifact formats in a negated clause."""
    excl: list[str] = []
    if re.search(r"\b(?:don'?t|do\s+not|never|avoid|skip|no|not|without|instead\s+of)\b.{0,35}\b(?:pdf|\.pdf)\b", clause_low):
        excl.append("create_pdf")
    if re.search(r"\b(?:don'?t|do\s+not|never|avoid|skip|no|not|without|instead\s+of)\b.{0,35}\b(?:word|docx|\.docx)\b", clause_low):
        excl.append("create_docx")
    if re.search(r"\b(?:don'?t|do\s+not|never|avoid|skip|no|not|without|instead\s+of)\b.{0,35}\b(?:powerpoint|pptx|\.pptx|slides?|presentation)\b", clause_low):
        excl.append("create_pptx")
    if re.search(r"\b(?:don'?t|do\s+not|never|avoid|skip|no|not|without|instead\s+of)\b.{0,35}\b(?:excel|xlsx|\.xlsx|spreadsheet|workbook)\b", clause_low):
        excl.append("create_xlsx")
    if re.search(r"\b(?:don'?t|do\s+not|never|avoid|skip|no|not|without|instead\s+of)\b.{0,35}\b(?:create|make|generate|save|export|write)\s+(?:a\s+|an\s+|the\s+)?(?:document|file|doc|report)\b", clause_low):
        excl.append("create_document")
    if re.search(r"\b(?:don'?t|do\s+not|never|avoid|skip|no|not|without|instead\s+of)\b.{0,35}\b(?:run|execute|compile|test)\b", clause_low):
        excl.append("execute_code")
    if re.search(r"\b(?:don'?t|do\s+not|never|avoid|skip|no|not|without|instead\s+of)\b.{0,35}\b(?:python(?:\s+code)?|matplotlib|code|scripts?)\b", clause_low):
        excl.append("source_code")
    if re.search(r"\b(?:don'?t|do\s+not|never|avoid|skip|no|not|without|instead\s+of)\b.{0,35}\b(?:chrome|edge|firefox|browser|open\s+(?:the\s+)?(?:web|site|url))\b", clause_low):
        excl.append("open_browser")
    if re.search(r"\b(?:don'?t|do\s+not|never|avoid|skip|no|not|without|instead\s+of)\b.{0,35}\b(?:open|launch|start)\b", clause_low):
        excl.append("open_app")
    if re.search(
        r"\b(?:don'?t|do\s+not|never|avoid|skip|without|not|no)\b.{0,35}\b(?:send(?:ing)?|transmit|dispatch|post(?:ing)?|publish(?:ing)?|hit\s+send|press\s+send)\b"
        r"|\bwithout\s+sending\b|\bbefore\s+sending\b",
        clause_low,
    ):
        excl.append("send_message")
    if re.search(
        r"\b(?:don'?t|do\s+not|never|avoid|skip|without|not|no)\b.{0,35}\b(?:submit(?:ting)?|confirm(?:ing)?|checkout|pay)\b"
        r"|\bwithout\s+submitting\b",
        clause_low,
    ):
        excl.append("submit_form")
    if re.search(
        r"\b(?:don'?t|do\s+not|never|avoid|without|not)\b.{0,35}\b(?:overwrite|replace\s+existing)\b",
        clause_low,
    ):
        excl.append("do_not_overwrite")
    if re.search(
        r"\b(?:don'?t|do\s+not|never|avoid|without|not)\b.{0,35}\b(?:delete|remove|erase)\b",
        clause_low,
    ):
        excl.append("do_not_delete")
    return excl


_TYPO_NORMALIZATIONS = [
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


def _apply_typo_replacements(masked_text: str) -> str:
    out = masked_text
    for pat, repl in _TYPO_NORMALIZATIONS:
        out = re.sub(rf"(?<!\.){pat}(?!\.)", repl, out, flags=re.IGNORECASE)
    return out


_COMM_ACTION_RE = re.compile(
    r"\b(?:message|dm|direct\s+message|text|reply|respond|email|chat\s+with|"
    r"send\s+(?:a\s+|an\s+|the\s+)?(?:message|text|dm|email|reply)|"
    r"type\s+(?:the\s+|a\s+)?(?:message|text|reply))\b",
    re.IGNORECASE,
)
_UI_OPERATE_RE = re.compile(
    r"\b(?:click|tap|press|fill|type|enter|select|choose|toggle|submit|post|publish|upload|download|"
    r"scroll|login|sign\s+in|log\s+in|navigate|browse|visit|go\s+to)\b",
    re.IGNORECASE,
)
_REVERSAL_ACTION_RE = re.compile(
    r"\b(?:undo|revert|reverse|roll\s*back)\s+(?:the\s+|that\s+|last\s+|previous\s+)?(?:file|move|copy|rename|organize|operation|change|action)\b",
    re.IGNORECASE,
)
_FILE_OPERATE_RE = re.compile(
    r"\b(?:organize|duplicate|zip|unzip|archive|rename|move|copy|delete|remove|extract|clean\s+(?:\w+\s+)?up|"
    r"list\s+files|read\s+file|save\s+(?:it\s+|results?\s+)?(?:to|as|into|locally)|write\s+to\s+file|export\s+(?:to|as))\b",
    re.IGNORECASE,
)
_CONCEPTUAL_IDIOM_RE = re.compile(
    r"\b(?:open\s+source|open\s+ended|open\s+question|close\s+loop|start\s+with\s+the\s+basics|"
    r"focus\s+on\s+the\s+logic|type\s+of|enter\s+into|mental\s+plan|debug\s+my\s+understanding|"
    r"check\s+how\s+\w+\s+works|build\s+intuition)\b",
    re.IGNORECASE,
)


def analyze_command_semantics(command: str, has_attachments: bool = False) -> dict[str, Any]:
    """
    Span-aware clause analyzer: protects URLs, domains, paths, filenames, decimals, versions,
    emails, handles, code blocks, and quoted payloads BEFORE normalization and clause splitting,
    then restores all protected literals cleanly into every resulting clause.
    """
    raw = (command or "").strip()
    if not raw:
        return {
            "raw": "",
            "normalized": "",
            "clauses": [],
            "affirmative_text": "",
            "explanatory_text": "",
            "exclusions": [],
            "protected_spans": [],
            "literal_payloads": [],
            "is_pure_explanatory": True,
            "has_affirmative_action": False,
            "preparation_only": False,
            "action_mode": "conversational",
        }

    masked_raw, spans = mask_protected_spans(raw)
    masked_norm = _apply_typo_replacements(masked_raw)
    cmd = restore_protected_spans(masked_norm, spans)

    # Split ONLY on unprotected sentence/clause delimiters and contrastive/negated boundaries
    # (protected domains/decimals/quotes stay intact via sentinels!)
    masked_clauses = [
        c.strip()
        for c in re.split(
            r"(?:[.!?;\n]+|(?:,\s*|\s+)(?=(?:but(?:\s+(?:don'?t|do\s+not|never|avoid|skip|not|without|only|just))?|without\s+(?:sending|submitting|running|executing|overwriting|deleting|saving|opening|closing)|instead\s+of|rather\s+than|and\s+(?:don'?t|do\s+not|explain|never|avoid|skip|without))\b)|,\s*(?=(?:just|while)\b))",
            masked_norm,
            flags=re.IGNORECASE,
        )
        if c and c.strip()
    ]
    if not masked_clauses:
        masked_clauses = [masked_norm]

    opaque_kinds = {"quoted_text", "code_block", "inline_code"}
    opaque_spans = [sp for sp in spans if sp["kind"] in opaque_kinds]
    transparent_spans = [sp for sp in spans if sp["kind"] not in opaque_kinds]

    clauses_info: list[dict[str, Any]] = []
    affirmative_parts: list[str] = []
    explanatory_parts: list[str] = []
    exclusions: list[str] = []

    for m_cl in masked_clauses:
        # Keep quoted strings & code blocks masked when scanning for negations/explanations,
        # while restoring URLs, domains, filenames, paths, emails, decimals, versions, handles.
        scan_cl = restore_protected_spans(m_cl, transparent_spans)
        scan_low = scan_cl.lower()
        restored_cl = restore_protected_spans(m_cl, spans)
        cl_low = restored_cl.lower()

        cl_excl = _extract_clause_exclusions(scan_low)
        for ex in cl_excl:
            if ex not in exclusions:
                exclusions.append(ex)

        is_neg = bool(cl_excl) or bool(
            _NEGATION_LEAD_RE.search(scan_low)
            and re.search(
                r"\b(?:create|make|open|launch|run|execute|compile|save|export|write|delete|remove|build|generate|send|submit|post|publish|overwrite|replace)\b",
                scan_low,
            )
        )
        has_explicit_exec_suffix = bool(
            re.search(r"\b(?:and\s+(?:run|compile|execute|test)\s+it|compile\s+and\s+(?:run|execute|test))\b", scan_low)
        )
        is_expl = bool(_EXPLANATORY_CLAUSE_RE.search(scan_low)) and not has_explicit_exec_suffix

        # Data-structure concepts mentioning "delete/insert/remove" are educational unless targeting files/folders
        if re.search(r"\b(?:linked[\s\-]?list|binary\s+tree|bst|avl|heap|node|array|stack|queue)\b", scan_low) and not re.search(
            r"\b(?:downloads|documents|desktop|folder|directory|\.[a-z0-9]{1,5}\b|[A-Za-z]:\\)\b",
            scan_low,
        ):
            is_expl = True

        # Question-form "can you explain ..." / "how do I ..." / "tell me how to ..." is explanatory
        stripped_scan = _strip_polite_openers(scan_low)
        if re.match(r"^(?:how\s+(?:do|can|should|would|to)|why\s+(?:do|does|is|are)|what\s+(?:is|are|does|happens))\b", stripped_scan):
            is_expl = True
        if re.match(r"^(?:tell\s+me\s+how\s+to|show\s+me\s+how\s+to|explain\s+how\s+to)\b", scan_low):
            is_expl = True

        clauses_info.append({
            "text": restored_cl,
            "scan_text": scan_cl,
            "negated": is_neg,
            "explanatory": is_expl,
            "exclusions": cl_excl,
        })
        if is_expl or is_neg:
            explanatory_parts.append(restored_cl)
        else:
            affirmative_parts.append(restored_cl)

    affirmative_text = ". ".join(affirmative_parts).strip()
    explanatory_text = ". ".join(explanatory_parts).strip()
    is_pure_explanatory = bool(explanatory_parts) and not affirmative_parts and not has_attachments
    prep_only = bool(set(exclusions) & {"send_message", "submit_form"}) and bool(affirmative_parts)
    if has_attachments:
        action_mode = "analytical"
    elif is_pure_explanatory:
        action_mode = "explanatory"
    elif prep_only:
        action_mode = "preparation"
    elif affirmative_parts:
        action_mode = "executable"
    else:
        action_mode = "conversational"

    literal_payloads = [
        {"role": "quoted_payload", "value": sp["inner"], "raw": sp["raw"], "exact": True}
        for sp in opaque_spans
        if sp["kind"] == "quoted_text" and sp["inner"]
    ]
    return {
        "raw": raw,
        "normalized": cmd,
        "clauses": clauses_info,
        "affirmative_text": affirmative_text,
        "explanatory_text": explanatory_text,
        "exclusions": exclusions,
        "protected_spans": spans,
        "literal_payloads": literal_payloads,
        "is_pure_explanatory": is_pure_explanatory,
        "has_affirmative_action": bool(affirmative_parts),
        "preparation_only": prep_only,
        "action_mode": action_mode,
    }


def _strip_polite_openers(text: str) -> str:
    s = (text or "").strip()
    while s:
        nxt = _POLITE_OPENER_RE.sub("", s, count=1).strip()
        if nxt == s:
            break
        s = nxt
    return s


def _assess_routing_signals(
    raw: str,
    sem: dict[str, Any],
    has_attachments: bool = False,
    mode_hint: str = "auto",
) -> dict[str, Any]:
    """Evaluate generalized operational, explanatory, compound, and ambiguity signals from span-aware semantics."""
    aff = sem.get("affirmative_text") or ""
    exclusions = set(sem.get("exclusions") or [])
    spans = sem.get("protected_spans") or []
    scan_aff = ". ".join(
        c.get("scan_text") or c.get("text") or ""
        for c in (sem.get("clauses") or [])
        if not c.get("explanatory") and not c.get("negated")
    ).strip()
    scan_low = scan_aff.lower()
    cmd_low = (sem.get("normalized") or raw or "").lower()

    domain_or_url_spans = [sp for sp in spans if sp["kind"] in ("url", "domain") and sp["raw"] in aff]
    file_spans = [sp for sp in spans if sp["kind"] in ("file_path", "filename") and sp["raw"] in aff]
    quoted_spans = [sp for sp in spans if sp["kind"] == "quoted_text" and sp["raw"] in aff]
    email_handle_spans = [sp for sp in spans if sp["kind"] in ("email", "handle") and sp["raw"] in aff]

    is_edu_code_only = bool(_EDU_CODING_QA_RE.search(aff)) and not bool(_EXPLICIT_CODE_EXEC_STRICT_RE.search(aff))
    has_exec = (not is_edu_code_only) and ("execute_code" not in exclusions) and bool(
        _EXPLICIT_CODE_EXEC_STRICT_RE.search(scan_aff) or _EXPLICIT_CODE_EXEC_RE.search(scan_aff)
    )
    has_comm = bool(scan_aff) and bool(_COMM_ACTION_RE.search(scan_aff))
    has_ui_op = bool(scan_aff) and bool(_UI_OPERATE_RE.search(scan_aff)) and not bool(_CONCEPTUAL_IDIOM_RE.search(scan_low))
    has_file_op = bool(scan_aff) and (
        bool(_CONSEQUENTIAL_FILE_OR_SYSTEM_RE.search(scan_aff))
        or bool(_FILE_OPERATE_RE.search(scan_aff))
        or bool(_REVERSAL_ACTION_RE.search(scan_aff))
        or (bool(file_spans) and bool(re.search(r"\b(?:read|open|edit|modify|update|save|write|create|delete|move|copy|rename|inspect|run|execute|compile|check)\b", scan_low)))
    ) and not bool(_CONCEPTUAL_IDIOM_RE.search(scan_low))
    has_office = bool(scan_aff) and _has_explicit_office_creation_intent(scan_low, has_attachments=has_attachments, exclusions=exclusions)
    has_web_media = bool(scan_aff) and ("open_browser" not in exclusions) and bool(_EXPLICIT_WEB_MEDIA_RE.search(scan_aff))
    has_domain_nav = bool(scan_aff) and ("open_browser" not in exclusions) and (
        bool(domain_or_url_spans)
        or bool(re.search(
            r"\b(?:search\s+(?:the\s+)?web|search\s+online|research\s+online|look\s+up\s+online|"
            r"browse\s+(?:to\s+)?|visit\s+(?:the\s+)?(?:website|site|page|url)|"
            r"open\s+(?:the\s+)?(?:website|site|webpage|url|chrome|edge|firefox|browser))\b",
            scan_low,
        ))
    )
    has_app_control = bool(scan_aff) and not is_edu_code_only and ("open_app" not in exclusions) and (
        not _CONCEPTUAL_IDIOM_RE.search(scan_low)
        and bool(re.search(
            r"\b(?:open|launch|start|close|kill|minimize|maximize|focus|arrange)\s+(?:the\s+|my\s+)?"
            r"(?!https?://|localhost\b|\d+\.\d+\.|[a-z0-9\-]+\.(?:com|org|net|io|ai|co|dev|app|in|edu|gov|local|test|example)\b)"
            r"(?!website\b|site\b|webpage\b|url\b|page\b|chat\b|conversation\b|message\b|panel\b|controls\b|display\b|"
            r"settings\b|preferences\b|menu\b|modal\b|dialog\b|popup\b|dropdown\b|section\b|tab\b)[A-Za-z0-9_.\-]+",
            scan_low,
        ))
    )
    has_setting_op = bool(scan_aff) and bool(
        re.search(r"\b(?:turn\s+(?:on|off)|enable|disable|switch\s+\w+\s+(?:on|off)|change\s+(?:the\s+)?(?:setting|theme|mode|preference|volume|brightness))\b", scan_low)
    )
    has_visual = False
    if scan_aff:
        delivs, _, _, code_only_visual = classify_deliverables(aff)
        has_visual = (not code_only_visual) and any(d.required and d.type in VISUAL_DELIVERABLE_TYPES for d in delivs)

    # Guard pure conceptual/explanatory prompts even if words like "create" or "check" appear metaphorically
    pure_qa_cue = bool(
        re.match(
            r"^(?:explain|teach(?:\s+me)?|compare|how\s+(?:does|do|is|to|can|much)|why\s+(?:does|do|is|are)|"
            r"what\s+(?:is|are|does)|who\s+(?:is|are)|define|prove|derive|solve|walk\s+me\s+through|"
            r"help\s+me\s+understand|summarize|understand|discuss)\b",
            _strip_polite_openers(sem.get("normalized") or raw),
            re.IGNORECASE,
        )
        or _EDU_CODING_QA_RE.search(sem.get("normalized") or raw)
        or _CONCEPTUAL_IDIOM_RE.search(cmd_low)
    )

    op_categories = sum([
        bool(has_exec),
        bool(has_comm),
        bool(has_domain_nav or has_web_media),
        bool(has_file_op),
        bool(has_office),
        bool(has_visual),
        bool(has_setting_op or (has_app_control and not has_domain_nav and not has_office)),
    ])
    is_compound = op_categories >= 2 or (has_attachments and (has_office or has_visual or has_exec or has_comm or has_domain_nav))

    return {
        "aff": aff,
        "scan_aff": scan_aff,
        "domain_or_url_spans": domain_or_url_spans,
        "file_spans": file_spans,
        "quoted_spans": quoted_spans,
        "email_handle_spans": email_handle_spans,
        "is_edu_code_only": is_edu_code_only,
        "pure_qa_cue": pure_qa_cue,
        "has_exec": has_exec,
        "has_comm": has_comm,
        "has_ui_op": has_ui_op,
        "has_file_op": has_file_op,
        "has_office": has_office,
        "has_web_media": has_web_media,
        "has_domain_nav": has_domain_nav,
        "has_app_control": has_app_control,
        "has_setting_op": has_setting_op,
        "has_visual": has_visual,
        "is_compound": is_compound,
        "operate_mode": str(mode_hint or "").lower() == "operate",
    }


def _has_external_action_signal(cmd: str, has_attachments: bool = False) -> bool:
    """Return True ONLY when affirmative non-explanatory clauses plausibly request an external tool/execution/visual workflow."""
    if has_attachments:
        return True
    sem = analyze_command_semantics(cmd, has_attachments=has_attachments)
    if not sem["affirmative_text"]:
        return False
    sig = _assess_routing_signals(cmd, sem, has_attachments=has_attachments)
    if sig["pure_qa_cue"] and not (
        sig["has_exec"]
        or sig["has_comm"]
        or sig["has_domain_nav"]
        or sig["has_web_media"]
        or sig["has_file_op"]
        or sig["has_office"]
        or sig["has_visual"]
        or sig["domain_or_url_spans"]
    ):
        return False
    return bool(
        sig["has_exec"]
        or sig["has_comm"]
        or sig["has_ui_op"]
        or sig["has_domain_nav"]
        or sig["has_web_media"]
        or sig["has_file_op"]
        or sig["has_office"]
        or sig["has_visual"]
        or sig["has_app_control"]
        or sig["has_setting_op"]
        or sig["domain_or_url_spans"]
    )


def classify_intent(command: str, has_attachments: bool = False) -> IntentDecision:
    """Classify user input cleanly using span-aware clause modality and confidence-aware signals."""
    raw = (command or "").strip()
    sem = analyze_command_semantics(raw, has_attachments=has_attachments)
    cmd = sem["normalized"]
    aff = sem["affirmative_text"]
    exclusions = set(sem["exclusions"])
    core = _strip_polite_openers(cmd)
    low = cmd.lower()

    # 1. Deterministic Time / Date (zero AI)
    if _TIME_RE.match(cmd):
        now = datetime.datetime.now()
        return IntentDecision(
            kind="deterministic_time",
            payload={
                "answer": now.strftime("It is %I:%M %p on %A, %B %d, %Y."),
                "route_confidence": RouteConfidence.HIGH_DETERMINISTIC,
            },
        )

    # 2. Deterministic Arithmetic (zero AI)
    math_candidate = re.sub(
        r"^(?:please\s+)?(?:calculate|compute|eval(?:uate)?|calc|what\s+is)\s+",
        "",
        cmd,
        flags=re.IGNORECASE,
    ).rstrip("?=. ")
    val = safe_eval_math(math_candidate)
    if val is not None and any(op in math_candidate for op in ("+", "-", "*", "/", "%", "^")):
        return IntentDecision(
            kind="deterministic_math",
            payload={
                "expression": math_candidate,
                "answer": f"`{math_candidate}` = **{val}**",
                "route_confidence": RouteConfidence.HIGH_DETERMINISTIC,
            },
        )

    # 3. Deterministic System Diagnostics (zero AI)
    if _SYSINFO_RE.match(cmd) and not has_attachments:
        return IntentDecision(
            kind="deterministic_sysinfo",
            payload={"info_type": "all", "route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
        )

    # 4. Deterministic Simple App Launch (zero AI) — ONLY when single affirmative known app open without domain/payload/extra ops
    if (
        not has_attachments
        and aff
        and "open_app" not in exclusions
        and not sem["explanatory_text"]
        and not sem["literal_payloads"]
        and not any(sp["kind"] in ("url", "domain", "email") for sp in (sem.get("protected_spans") or []))
        and not re.search(r"\b(?:document|notes|blank|file|sheet|deck|presentation|report|inside|using\s+python)\b", low)
    ):
        m_app = _SIMPLE_APP_OPEN_RE.match(aff)
        if m_app:
            app_candidate = m_app.group(1).strip().lower()
            if app_candidate in _KNOWN_SIMPLE_APPS:
                canonical = app_candidate.replace("microsoft ", "").replace("google ", "")
                return IntentDecision(
                    kind="deterministic_app",
                    payload={"app_name": canonical, "route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
                )

    # 4b. Deterministic Single-URL/Domain Navigation (zero AI loop overhead)
    url_dom_spans = [sp for sp in (sem.get("protected_spans") or []) if sp["kind"] in ("url", "domain") and sp["raw"] in aff]
    if (
        not has_attachments
        and len(url_dom_spans) == 1
        and "open_browser" not in exclusions
        and not sem["explanatory_text"]
        and not sem["literal_payloads"]
        and not re.search(
            r"\b(?:click|tap|fill|type|enter|press|select|choose|toggle|submit|post|publish|"
            r"send|msg|message|reply|dm|play|watch|stream|pause|resume|search|research|"
            r"download|save|extract|summarize|scroll|login|sign\s+in|log\s+in|and|then)\b|,",
            aff.lower(),
        )
        and re.match(
            r"^(?:please\s+)?(?:open|launch|go\s+to|visit|navigate\s+(?:to\s+)?|browse\s+(?:to\s+)?)\s+(?:the\s+)?",
            _strip_polite_openers(aff),
            re.IGNORECASE,
        )
    ):
        target_u = str(url_dom_spans[0]["raw"]).strip()
        return IntentDecision(
            kind="deterministic_navigate",
            payload={"url": target_u, "route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
        )

    # 4c. Deterministic Single-Step Desktop Window/App Control (zero AI)
    if (
        not has_attachments
        and aff
        and not sem["explanatory_text"]
        and not sem["literal_payloads"]
        and not any(sp["kind"] in ("url", "domain", "email", "file_path", "filename") for sp in (sem.get("protected_spans") or []))
        and not re.search(r"\b(?:and|then)\b|,", aff.lower())
    ):
        aff_core = _strip_polite_openers(aff).strip(" .!?")
        if re.fullmatch(r"(?:list|show)\s+(?:all\s+)?(?:open\s+)?windows", aff_core, re.IGNORECASE):
            return IntentDecision(
                kind="deterministic_desktop_action",
                payload={"action": "list_windows", "route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
            )
        m_act_win = re.fullmatch(
            r"(?P<verb>maximize|minimize|restore)\s+(?:(?:the|this|current)\s+)?(?:active\s+|current\s+)?window",
            aff_core,
            re.IGNORECASE,
        )
        if m_act_win:
            return IntentDecision(
                kind="deterministic_desktop_action",
                payload={"action": "arrange_window", "arrangement": m_act_win.group("verb").lower(), "route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
            )
        m_win = re.fullmatch(
            r"(?P<verb>close|quit|exit|focus|switch\s+to|activate|maximize|minimize|restore)\s+(?:the\s+)?(?P<app>[a-zA-Z0-9 ._\-]+?)(?:\s+app|\s+window)?",
            aff_core,
            re.IGNORECASE,
        )
        if m_win:
            verb = m_win.group("verb").lower().strip()
            app_c = m_win.group("app").lower().strip()
            if app_c in _KNOWN_SIMPLE_APPS:
                canonical = app_c.replace("microsoft ", "").replace("google ", "")
                if verb in ("close", "quit", "exit"):
                    act_p = {"action": "close_app", "app_name": canonical}
                elif verb in ("focus", "switch to", "activate"):
                    act_p = {"action": "focus_window", "app_name": canonical}
                else:
                    act_p = {"action": "arrange_window", "app_name": canonical, "arrangement": verb}
                return IntentDecision(
                    kind="deterministic_desktop_action",
                    payload={**act_p, "route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
                )

    # 4d. Deterministic Single-Step File List / Exists / Search (zero AI)
    if (
        not has_attachments
        and aff
        and not sem["explanatory_text"]
        and not any(sp["kind"] in ("url", "domain", "email") for sp in (sem.get("protected_spans") or []))
        and not re.search(r"\b(?:organize|delete|remove|move|rename|copy|create|write|edit|summarize|read|and|then)\b|,", aff.lower())
    ):
        aff_core = _strip_polite_openers(aff).strip(" .!?")
        m_list = re.fullmatch(
            r"(?:list|show)\s+(?:all\s+)?files(?:\s+(?:in|inside|under)\s+(?:the\s+|my\s+)?(?P<dir>downloads|documents|desktop|workspace|artifacts)(?:\s+folder|\s+directory)?)?",
            aff_core,
            re.IGNORECASE,
        )
        if m_list:
            dir_arg = (m_list.group("dir") or "workspace").strip().title()
            return IntentDecision(
                kind="deterministic_file_action",
                payload={"operation": "list", "directory": dir_arg, "route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
            )
        m_exists = re.fullmatch(
            r"(?:check\s+if|does)\s+(?P<fn>[A-Za-z0-9_.\-/\\:]+)\s+exists?",
            aff_core,
            re.IGNORECASE,
        )
        if m_exists:
            return IntentDecision(
                kind="deterministic_file_action",
                payload={"operation": "exists", "filename": m_exists.group("fn"), "route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
            )
        m_find = re.fullmatch(
            r"(?:find|search(?:\s+for)?)\s+(?:files\s+(?:matching|named|with)\s+)?(?P<q>[A-Za-z0-9_.\-*]+)\s+(?:in|inside)\s+(?:the\s+|my\s+)?(?P<dir>downloads|documents|desktop|workspace|artifacts)(?:\s+folder|\s+directory)?",
            aff_core,
            re.IGNORECASE,
        )
        if m_find:
            return IntentDecision(
                kind="deterministic_file_action",
                payload={"operation": "search", "query": m_find.group("q"), "directory": m_find.group("dir").title(), "route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
            )

    # 4e. Deterministic Sandboxed Code Block Execution (Run in Sandbox button / explicit inline code block)
    m_run_blk = re.match(
        r"^(?:please\s+)?run\s+(?:this\s+)?(?P<lang>python|py|c\+\+|cpp|c)\s+(?:code|snippet|program)[^`\n]*:?\s*\n+```[a-zA-Z0-9_+#-]*\n(?P<code>[\s\S]+?)\n```\s*$",
        raw,
        re.IGNORECASE,
    )
    if m_run_blk and not has_attachments:
        rl = m_run_blk.group("lang").lower()
        norm_lang = "python" if rl in ("python", "py") else ("cpp" if rl in ("cpp", "c++") else "c")
        return IntentDecision(
            kind="deterministic_code_run",
            payload={"language": norm_lang, "code": m_run_blk.group("code"), "route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
        )

    # 5. Pure Conversational Q&A / Knowledge Explanation / Educational Coding (NO external action signals)
    if not has_attachments and (sem["is_pure_explanatory"] or not aff):
        return IntentDecision(kind="chat", payload={"route_confidence": RouteConfidence.HIGH_DETERMINISTIC})

    sig = _assess_routing_signals(raw, sem, has_attachments=has_attachments)
    if (
        sig["pure_qa_cue"]
        and not has_attachments
        and not sig["has_exec"]
        and not sig["has_comm"]
        and not sig["has_ui_op"]
        and not sig["has_domain_nav"]
        and not sig["has_web_media"]
        and not sig["has_file_op"]
        and not sig["has_office"]
        and not sig["domain_or_url_spans"]
        and not re.search(r"\.(?:docx|xlsx|pptx|pdf)\b", aff.lower())
    ):
        return IntentDecision(kind="chat", payload={"route_confidence": RouteConfidence.HIGH_DETERMINISTIC})

    # 6. Escalate to agentic when any external action/tool/visual signal exists in affirmative clauses
    if _has_external_action_signal(raw, has_attachments=has_attachments):
        conf = (
            RouteConfidence.SEMANTIC_REQUIRED
            if (sig["has_comm"] or sig["has_ui_op"] or sig["is_compound"] or sig["domain_or_url_spans"] or sig["has_setting_op"])
            else RouteConfidence.HIGH_DETERMINISTIC
        )
        return IntentDecision(kind="agentic", payload={"route_confidence": conf})

    return IntentDecision(kind="chat", payload={"route_confidence": RouteConfidence.HIGH_DETERMINISTIC})


# ── Ambiguity Detection & Single-Shot Document Intent Extraction ──────────────

_AMBIGUOUS_DOMAINS: dict[str, dict[str, Any]] = {
    "superposition": {
        "question": (
            "\"Superposition\" appears in multiple subjects. Which one would you like notes for?\n"
            "- **Electrical Circuits** (Superposition Theorem for linear networks)\n"
            "- **Quantum Mechanics** (Quantum state superposition & measurement)\n"
            "- **Waves & Optics** (Wave interference & principle of superposition)\n"
            "- **Signals & Systems** (Linearity & superposition property)"
        ),
        "contexts": {
            "electrical circuits": {"circuit", "circuits", "resistor", "voltage", "electric current", "mesh current", "branch current", "alternating current", "direct current", "thevenin", "norton", "kvl", "kcl", "dc", "ac", "electrical", "network", "theorem", "eee", "ece"},
            "quantum mechanics": {"quantum", "qubit", "qubits", "wavefunction", "hilbert", "ket", "bra", "dirac", "schrodinger", "entanglement", "bloch", "hamiltonian", "photon", "physics"},
            "waves and optics": {"wave", "waves", "interference", "constructive", "destructive", "standing", "diffraction", "optics", "acoustic", "sound", "amplitude", "phase"},
            "signals and systems": {"signal", "signals", "lti", "linear time", "convolution", "impulse", "fourier", "laplace", "system response"},
        },
    },
    "induction": {
        "question": (
            "Did you mean **Electromagnetic Induction** (Faraday's & Lenz's laws) or "
            "**Mathematical Induction** (proof technique)?"
        ),
        "contexts": {
            "electromagnetic induction": {"faraday", "lenz", "magnetic", "flux", "coil", "emf", "electromagnetic", "physics", "induced current", "eddy current", "alternating current", "generator"},
            "mathematical induction": {"proof", "base case", "inductive", "hypothesis", "integer", "math", "mathematics", "discrete", "recurrence"},
        },
    },
    "normalization": {
        "question": (
            "Which meaning of \"Normalization\" should I cover?\n"
            "- **Database Normalization** (1NF, 2NF, 3NF, BCNF)\n"
            "- **Data / ML Feature Scaling** (Min-Max, Z-score, Batch/LayerNorm)\n"
            "- **Quantum / Linear Algebra Vector Normalization**"
        ),
        "contexts": {
            "database normalization": {"database", "sql", "1nf", "2nf", "3nf", "bcnf", "table", "schema", "relational", "dbms", "functional dependency"},
            "ml feature normalization": {"machine learning", "feature", "z-score", "min-max", "batchnorm", "layernorm", "gradient", "dataset", "neural"},
            "vector normalization": {"vector", "norm", "unit vector", "wavefunction", "hilbert", "probability", "eigenstate"},
        },
    },
}


def detect_domain_ambiguity(command: str, context_text: str = "") -> tuple[bool, str, str]:
    """
    Check if a document/notes request contains a materially ambiguous domain term
    that is NOT resolved by the command itself or prior conversation/memory/file context.
    Returns (is_ambiguous, resolved_domain_label, clarification_question).
    """
    cmd_l = (command or "").lower()
    combined_ctx = f"{cmd_l}\n{(context_text or '').lower()}"

    for term, spec in _AMBIGUOUS_DOMAINS.items():
        if not re.search(rf"\b{re.escape(term)}\b", cmd_l):
            continue
        # Check if any domain context already disambiguates the term
        for domain_label, keywords in spec["contexts"].items():
            if any(re.search(rf"\b{re.escape(kw)}\b", combined_ctx) for kw in keywords):
                return False, domain_label, ""
        # Ambiguous and unresolved by context!
        return True, "", spec["question"]

    return False, "", ""


def _has_explicit_office_creation_intent(
    cmd_l: str,
    has_attachments: bool = False,
    exclusions: set[str] | list[str] | None = None,
) -> bool:
    """True only when affirmative non-negated text requests creating/editing an Office/PDF artifact."""
    if not cmd_l:
        return False
    excl = {str(e).lower() for e in (exclusions or [])}
    if "create_document" in excl or {"create_pdf", "create_docx", "create_pptx", "create_xlsx"}.issubset(excl):
        return False
    sem = analyze_command_semantics(cmd_l, has_attachments=has_attachments)
    excl.update(sem["exclusions"])
    eff_l = (sem["affirmative_text"] or "").lower()
    if not eff_l:
        return False

    create_or_edit_verb = bool(re.search(
        r"\b(?:create|make|build|generate|prepare|draft|write|export|save|produce|convert|add|edit|append|update|insert|format)\b",
        eff_l,
    ))
    analysis_only_cue = bool(re.search(
        r"\b(?:solve|answer|explain|summar(?:y|ize)|extract|read|inspect|analy[sz]e|list|from\s+(?:the\s+)?(?:attached|uploaded|this|that)\s+(?:pdf|docx|xlsx|file|document))\b",
        eff_l,
    ))
    explicit_output_phrase = bool(re.search(
        r"(?:\b(?:create|make|build|generate|prepare|draft|export|save|produce|convert)\b[^.!?\n]{0,40}"
        r"\b(?:word|docx|powerpoint|presentation|pptx|excel|xlsx|pdf|slides|slide\s*deck|workbook|spreadsheet|report|document)\b"
        r"|\b(?:save|export|write|output)\s+(?:it\s+|the\s+\w+\s+)?(?:as|to|into)\s+(?:a\s+)?(?:new\s+)?(?:pdf|word|docx|pptx|xlsx|powerpoint|spreadsheet)\b"
        r"|\b(?:blank\s+word|revision\s+pdf|expense\s+tracker|pdf\s+document|word\s+document)\b)",
        eff_l,
    ))
    if has_attachments and analysis_only_cue and not explicit_output_phrase:
        return False

    has_word = (
        "create_docx" not in excl
        and "create_document" not in excl
        and bool(
            (
                re.search(r"\b(?:word\s+(?:blank\s+)?doc(?:ument)?|microsoft\s+word|blank\s+word|\.docx)\b", eff_l)
                or (re.search(r"\bword\b", eff_l) and re.search(r"\b(?:document|notes|report|essay|guide|sheet)\b", eff_l))
            )
            and create_or_edit_verb
        )
    )
    has_excel = (
        "create_xlsx" not in excl
        and "create_document" not in excl
        and bool(
            re.search(r"\b(?:excel|spreadsheet|\.xlsx|expense\s+tracker|workbook)\b", eff_l)
            and (create_or_edit_verb or "expense tracker" in eff_l or "budget" in eff_l)
            and not analysis_only_cue
        )
    )
    has_ppt = (
        "create_pptx" not in excl
        and "create_document" not in excl
        and bool(
            re.search(r"\b(?:powerpoint|presentation|\.pptx|slide\s*deck|slides)\b", eff_l)
            and (create_or_edit_verb or re.search(r"\b(?:\d+\s*[-\s]?\s*slides?|\.pptx)\b", eff_l))
            and not analysis_only_cue
        )
    )
    has_pdf = (
        "create_pdf" not in excl
        and "create_document" not in excl
        and bool(
            re.search(r"\b(?:pdf\s+doc(?:ument)?|create\s+(?:a\s+)?pdf|revision\s+pdf|save\s+as\s+pdf|export\s+(?:to|as)\s+pdf|generate\s+(?:a\s+)?pdf)\b", eff_l)
            or (".pdf" in eff_l and create_or_edit_verb and not has_attachments)
        )
    )
    return has_word or has_excel or has_ppt or has_pdf


def detect_document_request(command: str, has_attachments: bool = False) -> DocumentRequestSpec | None:
    """
    Identify self-contained Word/PDF document creation or open-Word edit requests
    that can be executed cleanly via the deterministic single-call pipeline
    (skipping multi-turn ReAct tool-calling overhead).
    Honors negations and explanatory clauses so 'Don't create a PDF. Explain it here.' never creates a PDF.
    """
    sem = analyze_command_semantics(command, has_attachments=has_attachments)
    cmd = sem["normalized"]
    aff = sem["affirmative_text"]
    exclusions = set(sem["exclusions"])
    if not aff or has_attachments:
        return None
    cmd_l = aff.lower()

    # Multi-tool / non-prose workflows stay on the full ReAct orchestrator
    if re.search(
        r"\b(?:search|research|online|web|browser|youtube|url|http|organize|folder|directory|"
        r"compile|gcc|g\+\+|test\s+case|c\s+program|c\+\+\s+program|python\s+script|screenshot|whatsapp|"
        r"excel|spreadsheet|powerpoint|presentation|slides|read|summarize\s+the\s+file|from\s+my|attached)\b"
        r"|\.(?:xlsx|pptx)\b",
        cmd_l,
    ):
        return None

    create_or_edit_verb = bool(re.search(
        r"\b(?:create|make|prepare|generate|draft|write|export|save|produce|convert|add|edit|append|update|insert|format|open)\b",
        cmd_l,
    ))
    wants_word = (
        "create_docx" not in exclusions
        and "create_document" not in exclusions
        and bool(
            (
                (
                    re.search(r"\b(?:word\s+(?:blank\s+)?doc(?:ument)?|microsoft\s+word|blank\s+word|\.docx)\b", cmd_l)
                    or (re.search(r"\bword\b", cmd_l) and re.search(r"\b(?:document|notes|report|essay|guide|sheet)\b", cmd_l))
                )
                and create_or_edit_verb
            )
            or re.search(r"\b(?:create|make|prepare|generate|draft)\s+(?:formatted\s+|detailed\s+|comprehensive\s+|short\s+)?(?:study\s+)?notes\b", cmd_l)
        )
    )
    wants_pdf = (
        "create_pdf" not in exclusions
        and "create_document" not in exclusions
        and bool(re.search(r"\b(?:pdf\s+doc(?:ument)?|create\s+(?:a\s+)?pdf|save\s+as\s+pdf|export\s+(?:to|as)\s+pdf|generate\s+(?:a\s+)?pdf)\b", cmd_l) or (".pdf" in cmd_l and create_or_edit_verb))
    )
    if not wants_word and not wants_pdf:
        return None

    doc_type = "pdf" if (wants_pdf and not wants_word) else "docx"

    # Distinguish editing an already-open active Word document vs creating/opening a new blank one
    edit_active_word = bool(
        re.search(r"\b(?:currently\s+open|already\s+open|active\s+word|existing\s+open)\s+(?:word\s+)?doc(?:ument)?\b", cmd_l)
        or (re.search(r"\b(?:into|to)\s+(?:my|the)\s+open\s+word\b", cmd_l))
    ) and "blank" not in cmd_l

    open_app = bool(re.search(r"\b(?:open|launch|show|display)\b", cmd_l))

    style = "notes"
    if "report" in cmd_l:
        style = "report"
    elif "essay" in cmd_l:
        style = "essay"
    elif "summary" in cmd_l:
        style = "summary"

    length = "medium"
    if any(k in cmd_l for k in ("detailed", "comprehensive", "in-depth", "thorough", "complete", "monograph", "1500", "long")):
        length = "long"
    elif any(k in cmd_l for k in ("short", "brief", "concise", "quick")):
        length = "short"

    # Extract explicit filename if provided (e.g. "named foo.docx" or "Documents/foo.docx")
    filename_hint = ""
    m_file = re.search(r"([A-Za-z0-9_\-./\\:]+\.(?:docx|pdf))\b", cmd, re.IGNORECASE)
    if m_file:
        filename_hint = m_file.group(1)

    # Extract clean topic text (strip explicit file paths and wrapper phrasing)
    topic = cmd
    if filename_hint:
        topic = re.sub(
            rf"(?:\b(?:named|called|at|saved\s+(?:at|to|as)|to)\s+)?{re.escape(filename_hint)}\b",
            " ",
            topic,
            flags=re.IGNORECASE,
        )
    topic = re.sub(
        r"^(?:can\s+you\s+|could\s+you\s+|please\s+)?(?:open|create|make|prepare|generate|write|draft)\s+",
        "",
        topic,
        flags=re.IGNORECASE,
    )
    topic = re.sub(
        r"\b(?:a\s+)?(?:microsoft\s+)?(?:word\s+)?(?:blank\s+)?(?:word\s+)?(?:document|doc|pdf|file)\b",
        " ",
        topic,
        flags=re.IGNORECASE,
    )
    topic = re.sub(
        r"\b(?:and\s+)?(?:inside\s+(?:the\s+)?(?:it|document)?\s*)?(?:add|write|put|include|create|generate)?\s*"
        r"(?:detailed|comprehensive|formatted|short|brief)?\s*(?:notes|report|summary|essay)?\s*"
        r"(?:for|on|about|regarding|of)?\b",
        " ",
        topic,
        flags=re.IGNORECASE,
    )
    topic = re.sub(r"\btopic\b\s*[?!.]*$", "", topic, flags=re.IGNORECASE)
    topic = re.sub(r"\s+", " ", topic).strip(" .?!,:;-")
    if len(topic) < 3:
        topic = cmd.strip(" .?!")

    wants_visuals = bool(
        re.search(r"\b(?:with|including|include|add)\s+(?:\w+\s+){0,2}(?:diagrams?|charts?|graphs?|plots?|visuals?|figures?)\b", cmd_l)
    )

    return DocumentRequestSpec(
        doc_type=doc_type,
        topic=topic,
        style=style,
        length=length,
        open_app=open_app,
        edit_active_word=edit_active_word,
        filename_hint=filename_hint,
        wants_visuals=wants_visuals,
    )


# ── Smart Descriptive Filenames ───────────────────────────────────────────────

_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_FILENAME_FILLER = {
    "a", "an", "the", "and", "or", "then", "that", "this", "for", "on", "of",
    "about", "regarding", "into", "inside", "with", "using", "concept", "topic",
    "word", "blank", "blanked", "document", "doc", "docx", "pdf", "powerpoint",
    "pptx", "excel", "xlsx", "presentation", "spreadsheet", "can", "you", "could",
    "please", "create", "make", "open", "generate", "write", "add", "detailed",
    "comprehensive", "formatted", "file", "ms", "microsoft",
}


def generate_smart_filename(
    topic: str = "",
    title: str = "",
    doc_type: str = "docx",
    style: str = "",
) -> str:
    """
    Build a clean, concise, Windows-safe descriptive filename from document title/topic.
    Never emits awkward command fragments like 'word_then_a_blanked_notes.docx'.
    """
    ext = "." + str(doc_type or "docx").lstrip(".").lower()
    raw_src = (title or "").strip()
    if not raw_src or raw_src.lower() in ("document", "notes", "presentation", "spreadsheet", "report", "title"):
        raw_src = topic or "Document"

    # Keep before subtitle colon if crisp, else take primary clause
    primary = raw_src.split(":", 1)[0].strip() if len(raw_src.split(":", 1)[0].split()) >= 2 else raw_src
    tokens = re.findall(r"[A-Za-z0-9]+", primary)
    st = (style or "").lower()
    style_nouns = {"notes", "note", "report", "summary", "essay", "guide"} if st in ("notes", "report", "summary", "guide") else set()
    meaningful = [t for t in tokens if t.lower() not in _FILENAME_FILLER and t.lower() not in style_nouns and len(t) > 1]
    if not meaningful:
        meaningful = [t for t in tokens if t.lower() not in _FILENAME_FILLER and len(t) > 1][:5] or [t for t in tokens if len(t) > 1][:5] or ["Document"]

    words_out: list[str] = []
    for t in meaningful[:6]:
        words_out.append(t if t.isupper() and len(t) <= 5 else t.capitalize())

    suffix_tag = ""
    if st in ("notes", "report", "summary", "guide") and not any(w.lower() in st or st in w.lower() for w in words_out):
        suffix_tag = f"_{st.capitalize()}"
    elif doc_type == "pptx" and "presentation" not in "_".join(words_out).lower():
        suffix_tag = "_Presentation"

    stem = "_".join(words_out) + suffix_tag
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", stem).strip("._ ")
    if len(stem) > 54:
        parts = stem[:54].rsplit("_", 1)
        stem = parts[0] if len(parts[0]) >= 12 else stem[:54].rstrip("_")
    if stem.upper() in _WINDOWS_RESERVED_NAMES or not stem:
        stem = f"ARIA_{stem or 'Document'}"
    return f"{stem}{ext}"


# ── Named Entity Extraction & Contextual Resolution ───────────────────────────

_KNOWN_BROWSER_NAMES = {
    "google chrome": "Google Chrome",
    "chrome": "Google Chrome",
    "microsoft edge": "Microsoft Edge",
    "edge": "Microsoft Edge",
    "firefox": "Mozilla Firefox",
}
_KNOWN_SERVICE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:youtube\.com|youtube|yt)\b", re.IGNORECASE), "YouTube"),
    (re.compile(r"\b(?:spotify\.com|spotify)\b", re.IGNORECASE), "Spotify"),
    (re.compile(r"\b(?:wikipedia\.org|wikipedia)\b", re.IGNORECASE), "Wikipedia"),
    (re.compile(r"\b(?:github\.com|github)\b", re.IGNORECASE), "GitHub"),
]


def extract_named_entities(command: str) -> list[NamedEntity]:
    """
    Extract named entities from user command while preserving exact raw strings
    (URLs, domains, paths, handles, quoted payloads, recipients, proper nouns, acronyms).
    """
    cmd = (command or "").strip()
    cmd_l = cmd.lower()
    entities: list[NamedEntity] = []
    seen: set[tuple[str, str]] = set()

    def _add(raw: str, etype: str, clue: str = "", preserve: bool = True) -> None:
        clean = raw.strip(" .?!\"'`")
        if not clean:
            return
        k = (clean.lower(), etype)
        if k not in seen:
            seen.add(k)
            entities.append(NamedEntity(raw_text=clean, entity_type=etype, context_clue=clue, preserve_exact=preserve))

    # 0. Span-protected literals (URLs, domains, file paths, filenames, emails, handles, quoted payloads)
    spans = extract_protected_spans(cmd)
    for sp in spans:
        sk = sp["kind"]
        if sk == "url":
            _add(sp["raw"], "url", "explicit URL")
        elif sk == "domain":
            _add(sp["raw"], "domain", "target domain")
        elif sk in ("file_path", "filename"):
            _add(sp["raw"], "file_path", "target file/path")
        elif sk == "email":
            _add(sp["raw"], "email", "email address")
        elif sk == "handle":
            _add(sp["raw"], "handle", "user/channel handle")
        elif sk == "quoted_text" and sp.get("inner"):
            _add(sp["inner"], "quoted_payload", "literal quoted payload")

    # 1. Explicit YouTube @handle
    for m in re.finditer(r"(?:youtube\.com/|channel\s+)(@[A-Za-z0-9_.\-]+)", cmd, re.IGNORECASE):
        _add(m.group(1), "youtube_channel", "YouTube handle")

    # 2. "... from <NAME> YouTube channel" / "<NAME> channel" / "search YouTube for <NAME>"
    chan_patterns = [
        re.compile(r"(?:from|by|of|on)\s+([A-Za-z0-9][A-Za-z0-9 &._\-]{0,45}?)\s+(?:youtube|yt)\s+channel\b", re.IGNORECASE),
        re.compile(r"(?:youtube|yt)\s+channel\s+(?:named\s+|called\s+)?([A-Za-z0-9][A-Za-z0-9 &._\-]{0,45}?)(?:\s+and|\s+on|\s*$)", re.IGNORECASE),
        re.compile(r"(?:from|by|channel)\s+([A-Za-z0-9][A-Za-z0-9 &._\-]{1,40}?)\s+on\s+youtube\b", re.IGNORECASE),
        re.compile(r"\bsearch\s+(?:youtube|yt)\s+for\s+([A-Za-z0-9][A-Za-z0-9 &._\-]{1,45}?)(?:\s+and\b|\s+to\b|\s*$)", re.IGNORECASE),
        re.compile(r"\b(?:search|find|look\s+up)\s+(?:for\s+)?([A-Za-z0-9][A-Za-z0-9 &._\-]{1,45}?)\s+on\s+youtube\b", re.IGNORECASE),
        re.compile(r"\bplay\s+(?:a\s+)?(?:video|song|music|track)\s+(?:called|named|titled)?\s*(.+?)\s+(?:on\s+youtube|from\s+youtube)\b", re.IGNORECASE),
    ]
    for pat in chan_patterns:
        m = pat.search(cmd)
        if m:
            candidate = re.sub(r"^(?:a\s+video\s+from|the\s+|channel\s+)", "", m.group(1).strip(), flags=re.IGNORECASE).strip()
            if candidate and candidate.lower() not in ("youtube", "chrome", "a video", "video"):
                etype = "media_title" if "called" in pat.pattern or "song" in pat.pattern else "youtube_channel"
                _add(candidate, etype, "explicit creator/media phrase")

    # 2b. Generalized recipient / target conversation entity (independent of platform)
    masked_cmd, _ = mask_protected_spans(cmd)
    masked_norm = _apply_typo_replacements(masked_cmd)
    recipient = _extract_recipient_candidate(cmd, masked_norm, spans)
    if recipient:
        _add(recipient, "recipient", "target conversation/recipient")

    # 3. Services & URLs
    for pat, svc in _KNOWN_SERVICE_PATTERNS:
        if pat.search(cmd):
            _add(svc, "service", "target platform")
    for sp in spans:
        if sp["kind"] == "domain":
            _add(sp["raw"], "service", "target domain service")

    # 4. Applications with disambiguation
    for key, canon in _KNOWN_BROWSER_NAMES.items():
        if re.search(rf"\b{re.escape(key)}\b", cmd_l):
            _add(canon, "application", "browser application")

    # Contextual disambiguation for polysemous nouns (Apple, Python, Java, Rust, Word)
    if re.search(r"\bpython\b", cmd_l):
        if re.match(r"^(?:please\s+)?(?:open|launch|start)\s+python\b", cmd_l):
            _add("Python", "application", "open application command")
        elif not any(w in cmd_l for w in ("snake", "reptile", "species", "zoo")):
            _add("Python", "programming_language", "coding/CS context")

    if re.search(r"\bjava\b", cmd_l):
        if any(w in cmd_l for w in ("island", "indonesia", "jakarta", "geography", "coffee", "volcano")):
            _add("Java", "location_or_coffee", "geographical/coffee context")
        else:
            _add("Java", "programming_language", "software context")

    if re.search(r"\brust\b", cmd_l):
        if any(w in cmd_l for w in ("iron", "corrosion", "oxid", "metal", "paint")):
            _add("rust", "chemical_corrosion", "materials/chemistry context")
        else:
            _add("Rust", "programming_language", "programming context")

    if re.search(r"\bapple\b", cmd_l):
        if any(w in cmd_l for w in ("fruit", "pie", "tree", "juice", "nutrition", "orchard", "eat")):
            _add("apple", "fruit", "culinary/botanical context")
        else:
            _add("Apple", "company_technology", "tech context")

    if re.search(r"\bword\b", cmd_l) and any(w in cmd_l for w in ("document", "microsoft word", "ms word", "blank word", ".docx")):
        _add("Microsoft Word", "application", "document context")

    return entities


def _extract_recipient_candidate(raw: str, masked_norm: str, spans: list[dict[str, Any]]) -> str:
    """Extract recipient/contact/chat name cleanly without matching payload literals or domain names."""
    transparent = [sp for sp in spans if sp["kind"] not in ("quoted_text", "code_block", "inline_code")]
    scan = restore_protected_spans(masked_norm, transparent)
    # Keep quoted payloads as __ARIASPAN_i__ so we never pull words from inside the message body
    pats = [
        re.compile(
            r"\b(?:chat|conversation|dm|thread|contact|person|user|channel|group)\s+"
            r"(?:named|names|called|titled|with)\s+"
            r"([A-Za-z0-9_@.\-]+(?:\s+[A-Za-z0-9_@.\-]+){0,3}?)"
            r"(?=\s+(?:the\s+(?:message|text|reply|body|content)|saying|with\s+(?:the\s+)?(?:message|text)|that\b|on\b|to\b|but\b|and\b|__ARIASPAN|$)|[,.;:!?]|$)",
            re.IGNORECASE,
        ),
        re.compile(
            r"\b(?:message|dm|direct\s+message|text|email|reply\s+to|send\s+(?:a\s+|an\s+|the\s+)?(?:message|text|dm|email|reply)\s+to)\s+"
            r"(?:to\s+)?(?:(?:a|the)\s+(?:chat|contact|user|person)\s+(?:named|names|called)\s+)?"
            r"([A-Za-z0-9_@.\-]+(?:\s+[A-Za-z0-9_@.\-]+){0,3}?)"
            r"(?=\s+(?:the\s+(?:message|text|reply|body|content)|saying|with\s+(?:the\s+)?(?:message|text)|on\b|via\b|but\b|__ARIASPAN)|[,.;:!?]|$)",
            re.IGNORECASE,
        ),
    ]
    noise = {"a", "an", "the", "chat", "message", "msg", "text", "someone", "user", "contact", "it", "this", "that"}
    for pat in pats:
        m = pat.search(scan)
        if m:
            cand = restore_protected_spans(m.group(1).strip(" ,.;:!?\"'"), spans)
            if cand and cand.lower() not in noise and "__ARIASPAN" not in cand:
                # Reject if candidate is purely the domain itself
                if not any(sp["kind"] in ("domain", "url") and sp["raw"].lower() == cand.lower() for sp in spans):
                    return cand[:80]
    for sp in spans:
        if sp["kind"] in ("handle", "email"):
            return sp["raw"]
    return ""


def _extract_operation_details(
    raw: str,
    sem: dict[str, Any],
    sig: dict[str, Any],
    entities: list[NamedEntity],
) -> dict[str, Any]:
    """Extract structured objective-specific operation details (communication, file task, or generic target)."""
    exclusions = set(sem.get("exclusions") or [])
    spans = sem.get("protected_spans") or []
    quoted_vals = [p["value"] for p in (sem.get("literal_payloads") or []) if p.get("value")]
    url_ent = next((e.raw_text for e in entities if e.entity_type == "url"), "")
    dom_ent = next((e.raw_text for e in entities if e.entity_type == "domain"), "")
    svc_ent = next((e.raw_text for e in entities if e.entity_type == "service"), "")
    app_ent = next((e.raw_text for e in entities if e.entity_type == "application"), "")
    rec_ent = next((e.raw_text for e in entities if e.entity_type == "recipient"), "")

    if sig.get("has_comm"):
        msg_payload = quoted_vals[0] if quoted_vals else ""
        if not msg_payload:
            m_say = re.search(
                r"\b(?:the\s+message\s+(?:will\s+be|should\s+be|is)|saying|with\s+(?:message|text)|message\s*:)\s+([^\n.;!?]+?)(?=\s*(?:\bbut\b|\band\s+don'?t\b|$))",
                sem.get("affirmative_text") or raw,
                re.IGNORECASE,
            )
            if m_say:
                msg_payload = m_say.group(1).strip(" \"'")
        transmit = not bool(exclusions & {"send_message", "submit_form"})
        return {
            "kind": "communication",
            "service": url_ent or dom_ent or svc_ent or app_ent,
            "recipient": rec_ent,
            "message_payload": msg_payload,
            "transmit_requested": transmit,
        }

    if sig.get("has_file_op"):
        paths = [sp["raw"] for sp in spans if sp["kind"] in ("file_path", "filename")]
        return {
            "kind": "file_operation",
            "source": paths[0] if paths else "",
            "destination": paths[1] if len(paths) > 1 else "",
            "overwrite_allowed": "do_not_overwrite" not in exclusions,
            "delete_allowed": "do_not_delete" not in exclusions,
        }

    return {
        "kind": "general_operation",
        "target_url": url_ent or (f"https://{dom_ent}" if dom_ent and not dom_ent.startswith("http") else dom_ent),
        "target_service": dom_ent or svc_ent,
        "target_app": app_ent,
        "payloads": quoted_vals,
    }


# ── Conversational Context Resolution & Output-Delivery Contracts ────────────

_ANAPHORIC_REF_RE = re.compile(
    r"\b(?:this\s+stuff|this\s+concept|that\s+concept|this\s+topic|that\s+topic|"
    r"that\s+formula|this\s+formula|this\s+equation|that\s+equation|"
    r"this\s+distribution|that\s+distribution|the\s+distribution|same\s+distribution|its\s+distribution|"
    r"this\s+function|that\s+function|this\s+curve|that\s+curve|this\s+relationship|that\s+relationship|"
    r"this\s+dataset|that\s+dataset|this\s+data|that\s+data|these\s+values|this\s+table|"
    r"this\s+problem|that\s+problem|this\s+question|that\s+question|the\s+above|above\s+(?:formula|equation|distribution)|"
    r"same\s+graph|same\s+plot|for\s+this|for\s+it|of\s+this|of\s+it|about\s+it|from\s+it|"
    r"show\s+it|plot\s+it|graph\s+it|visuali[sz]e\s+it|draw\s+it|re-?plot\s+it|"
    r"render\s+(?:the\s+|this\s+|that\s+)?(?:graph|chart|plot|diagram))\b",
    re.IGNORECASE,
)

_UNDERSPECIFIED_VISUAL_RE = re.compile(
    r"^(?:i\s+(?:also\s+)?(?:need|want|would\s+like)\s+|please\s+|can\s+you\s+|could\s+you\s+)?"
    r"(?:(?:give|show|make|create|draw|plot|graph|visuali[sz]e|render)\s+(?:me\s+)?)?"
    r"(?:a|an|the)?\s*(?:example\s+)?(?:graph|chart|plot|curve|diagram|waveform|figure|visual)?\s*"
    r"(?:representation|visual(?:ization)?|graph|chart|plot|curve|diagram|waveform|figure)\s*"
    r"(?:(?:of|for|about|showing|depicting)\s+(?:this|that|it|the)(?:\s+(?:stuff|topic|concept|one|distribution|function|equation|formula|relation(?:ship)?|dataset|data))?)?"
    r"(?:\s+(?:in\s+(?:the\s+)?chat|here|please|now))?(?:\s*,?\s*(?:i\s+don'?t\s+want\s+code|no\s+code))?[?!. ]*$",
    re.IGNORECASE,
)

_NO_CODE_RE = re.compile(
    r"\b(?:don'?t|do\s+not|doesn'?t|never|without|no)\s+(?:want\s+)?(?:any\s+)?(?:python\s+|matplotlib\s+)?code\b|"
    r"\bnot\s+(?:a\s+)?(?:python(?:\s+code|\s+script)?|code)\b|"
    r"\bonly\s+(?:the\s+|a\s+)?(?:graph|chart|plot|diagram|visual)\b|"
    r"\bjust\s+(?:the\s+|a\s+)?(?:graph|chart|plot|diagram|visual)\b",
    re.IGNORECASE,
)

_CODE_REQ_RE = re.compile(
    r"\b(?:write|give\s+me|show\s+me|generate|create|provide|implement|produce)\s+"
    r"(?:a\s+|an\s+|the\s+|some\s+)?(?:python|c\+\+|c|java|javascript|js|typescript|ts|sql|rust|go|matlab)?\s*"
    r"(?:code|script|program|snippet|implementation|function)\b|"
    r"\b(?:in\s+python|using\s+matplotlib|matplotlib\s+code|numpy\s+code|"
    r"code\s+to\s+(?:plot|compute|solve|implement|graph)|"
    r"and\s+(?:also\s+)?(?:show|give|include|write)\s+(?:the\s+)?(?:python\s+)?code|"
    r"(?:python|c\+\+|javascript)\s+code)\b",
    re.IGNORECASE,
)

_CODE_ONLY_LEAD_RE = re.compile(
    r"^(?:please\s+|can\s+you\s+)?(?:write|give\s+me|show\s+me|generate|create|provide|implement)\s+"
    r"(?:a\s+|an\s+|the\s+)?(?:python|c\+\+|c|java|javascript|sql|rust|go|matlab)?\s*"
    r"(?:code|script|program|function|implementation)\b",
    re.IGNORECASE,
)

_EXPLICIT_SUBJECT_HINT_RE = re.compile(
    r"\b(?:fourier|sin|cos|tan|exp|log|ln|sqrt|parabola|gaussian|normal\s+distribution|"
    r"bst|binary\s+search|linked\s+list|avl|hash\s+table|pipeline|memory\s+hierarchy|"
    r"stack|queue|heap|merge\s+sort|quicksort|sort|quadratic|cubic|linear|sigmoid|"
    r"sawtooth|triangle|square\s+wave|pulse|convolution|bar\s+chart|pie\s+chart|"
    r"scatter\s+plot|histogram|compound\s+interest|unit\s+converter|percentage)\b",
    re.IGNORECASE,
)


def _extract_subject_from_turn(text: str) -> str:
    """Clean conversational filler from a turn string to recover its core topic."""
    s = re.sub(r"\s+", " ", (text or "").strip())
    if not s or _ANAPHORIC_REF_RE.search(s) or _UNDERSPECIFIED_VISUAL_RE.match(s):
        return ""
    # Explicit [Topic: foo] markers from memory/database.py
    m_tag = re.search(r"\[Topic:\s*([^\]]+)\]", s, re.IGNORECASE)
    if m_tag:
        return m_tag.group(1).strip(" .,!?;:")
    topic = re.sub(
        r"^(?:can\s+you\s+|could\s+you\s+|please\s+|tell\s+me\s+(?:and\s+)?|"
        r"explain\s+(?:to\s+)?me\s+|explain\s+|help\s+me\s+understand\s+|"
        r"teach\s+me\s+|what\s+is\s+|what\s+are\s+|plot\s+|graph\s+|draw\s+|visuali[sz]e\s+)+",
        "",
        s,
        flags=re.IGNORECASE,
    )
    topic = re.sub(r"^(?:the\s+)?concept\s+of\s+", "", topic, flags=re.IGNORECASE)
    topic = re.sub(
        r"\s+(?:with\s+the\s+help\s+of\s+.*|using\s+equations\s+and\s+graphs.*|"
        r"with\s+equations\s+and\s+graphs.*|in\s+the\s+most\s+simple\s+way.*|i\s+want\s+to\s+understand.*)$",
        "",
        topic,
        flags=re.IGNORECASE,
    ).strip(" .,!?;:")
    if not topic or topic.lower() in ("this", "that", "it", "this stuff", "assistant", "user", "system"):
        return ""
    return topic[:100]


_TOPIC_ACTION_STRIP_RE = re.compile(
    r"\b(?:yes|yeah|ok|okay|please|pls|plz|can|could|would|will|you|u|me|us|i|want|need|like|to|do|show|tell|"
    r"explain|teach|help|understand|give|make|create|build|generate|render|draw|plot|graph|chart|diagram|"
    r"flowchart|visuali[sz]e|illustrate|sketch|represent|representation|interactive|dynamic|slider|sliders|widget|explorer|simulator|"
    r"example|sample|simple|basic|easy|ez|an|a|the|of|for|on|about|with|using|via|from|in|and|or|"
    r"another|new|previous|prior|earlier|same|above|this|that|these|those|it|its|stuff|thing|one|version|mode|"
    r"change|adjust|modify|update|increase|decrease|double|halve|tune|set|solve|answer|summar(?:y|ize)|read|extract)\b",
    re.IGNORECASE,
)

_ANAPHORIC_FOLLOWUP_TOKENS = frozenset({
    "this", "that", "these", "those", "it", "its", "stuff", "thing", "same", "previous", "prior", "earlier", "above", "one",
    "graph", "plot", "chart", "curve", "diagram", "flowchart", "widget", "explorer", "interactive", "representation", "visual", "visualization",
    "version", "example", "frequency", "amplitude", "phase", "rate", "parameter", "parameters", "slider",
    "sliders", "range", "domain", "color", "scale", "axes", "axis",
})

_GENERIC_ANAPHORIC_HEAD_NOUNS = frozenset({
    "distribution", "distributions", "equation", "equations", "formula", "formulas", "function", "functions",
    "relation", "relationship", "dataset", "data", "values", "numbers", "table", "problem", "problems",
    "question", "questions", "tutorial", "section", "chapter", "document", "file", "attachment", "pdf",
    "figure", "model", "process", "concept", "topic", "subject", "result", "results",
})


_NON_SUBJECT_DELIVERY_RE = re.compile(
    r"\b(?:i\s+(?:do\s*n[o']?t|don't)\s+want\s+(?:any\s+)?(?:python|code|scripts?)\b|"
    r"(?:no|without)\s+(?:python|code|scripts?)\b|in\s+(?:the\s+)?chat\b|right\s+here\b|inline\b|only\b)",
    re.IGNORECASE,
)


def _has_explicit_new_subject(cmd: str) -> bool:
    """
    Determine generically whether `cmd` contains an explicit new subject, concept, or math formula,
    WITHOUT relying on a fixed allowlist of known scientific/mathematical topics.
    """
    s = (cmd or "").strip()
    if not s:
        return False
    # Explicit mathematical expression or equation in the turn (e.g. y = x^2, PV = nRT, sin(x))
    if "=" in s or re.search(r"\b(?:sin|cos|tan|exp|log|ln|sqrt|erf|factorial|comb)\s*\(|[a-zA-Z]\s*\^\s*[-+]?\d", s):
        return True

    stripped = _NON_SUBJECT_DELIVERY_RE.sub(" ", s)
    stripped = _TOPIC_ACTION_STRIP_RE.sub(" ", stripped)
    rem_tokens = [
        t.lower()
        for t in re.findall(r"[a-zA-Z0-9][a-zA-Z0-9_'-]*", stripped)
        if t.lower() not in _ANAPHORIC_FOLLOWUP_TOKENS and len(t) >= 2
    ]
    if not rem_tokens:
        return False
    if all(t in _GENERIC_ANAPHORIC_HEAD_NOUNS for t in rem_tokens):
        return False
    return True


def resolve_contextual_topic(
    command: str,
    context_text: str = "",
    attachments: list[dict[str, Any]] | None = None,
    context_bundle: dict[str, Any] | None = None,
) -> str:
    """
    Resolve anaphoric follow-ups ('Plot that', 'I need a graph representation of this distribution',
    'Make the previous graph interactive', 'Change the frequency') cleanly using precedence:
    1. Explicit current attachment or explicit new subject/formula -> return '' (never hijack).
    2. Structured anchors from immediately preceding valid exchange in `context_bundle`.
    3. Immediately preceding valid exchange subject / [Topic: ...] / artifact tag in thread history.
    """
    cmd = (command or "").strip()
    if not cmd:
        return ""

    # 1. Active attachment solving/summarization overrides prior unrelated thread topics
    if attachments and re.search(
        r"\b(?:attached|uploaded|file|pdf|document|docx|xlsx|tutorial|question|questions|problem|page|section|summar(?:y|ize)|solve|extract)\b",
        cmd,
        re.IGNORECASE,
    ):
        return ""

    # 1b. Self-contained operational tasks (browser/domain/messaging/app/file/code) without anaphoric cues
    #     must NEVER inherit an earlier unrelated educational or document topic.
    if not _ANAPHORIC_REF_RE.search(cmd) and not _UNDERSPECIFIED_VISUAL_RE.match(cmd):
        sem_iso = analyze_command_semantics(cmd, has_attachments=bool(attachments))
        sig_iso = _assess_routing_signals(cmd, sem_iso, has_attachments=bool(attachments))
        if (
            sig_iso["domain_or_url_spans"]
            or sig_iso["has_comm"]
            or sig_iso["has_exec"]
            or sig_iso["has_file_op"]
            or sig_iso["has_app_control"]
            or sig_iso["has_setting_op"]
        ):
            return ""

    anchors = list((context_bundle or {}).get("structured_anchors") or [])
    if not (context_text or "").strip() and not anchors:
        return ""

    # 2. Explicit subject or formula in current request NEVER gets replaced by old context
    if _has_explicit_new_subject(cmd):
        return ""

    needs_context = bool(
        _ANAPHORIC_REF_RE.search(cmd)
        or _UNDERSPECIFIED_VISUAL_RE.match(cmd)
        or re.search(
            r"\b(?:plot|graph|draw|visuali[sz]e|represent|representation|interactive|render|slider|frequency|amplitude|phase|adjust|change|distribution|equation|formula)\b",
            cmd,
            re.IGNORECASE,
        )
    )
    if not needs_context:
        return ""

    # Structured anchors first (newest-first valid exchange)
    if anchors:
        # If user explicitly refers to a chart/graph/widget/equation, prioritize matching anchor
        wants_prev_visual = bool(re.search(r"\b(?:previous|prior|earlier|same|above|that)\s+(?:graph|chart|plot|diagram|widget|curve|visual)\b|\b(?:frequency|amplitude|phase|slider)\b", cmd, re.IGNORECASE))
        wants_prev_eq = bool(re.search(r"\b(?:equation|formula|function)\b", cmd, re.IGNORECASE))
        for anc in reversed(anchors):
            if anc.get("is_bad"):
                continue
            if wants_prev_visual and anc.get("components"):
                comp0 = anc["components"][0]
                t_cand = str(comp0.get("title") or anc.get("topic") or "").strip()
                if t_cand and _has_explicit_new_subject(t_cand):
                    return t_cand[:80]
            if wants_prev_eq and anc.get("equations"):
                return str(anc["equations"][0])[:80]
            t_anc = str(anc.get("topic") or "").strip()
            if t_anc and t_anc.lower() not in ("this stuff", "this", "it", "that", "new chat") and _has_explicit_new_subject(t_anc):
                return t_anc[:80]
            if anc.get("concepts"):
                c0 = str(anc["concepts"][0]).strip()
                if c0 and _has_explicit_new_subject(c0):
                    return c0[:80]

    lines = [ln.strip() for ln in context_text.splitlines() if ln.strip()]
    # Ignore any residual failed/error/refusal lines
    clean_lines = [
        ln
        for ln in lines
        if not re.search(
            r"(?:An unexpected error occurred|Task failed|Response stopped by user|don'?t have file[\s\-]?upload|cannot read (?:the )?(?:pdf|file))",
            ln,
            re.IGNORECASE,
        )
    ]

    # Prefer immediately preceding thread history turns (USER/ASSISTANT newest first) over older artifact blocks
    thread_lines: list[str] = []
    other_lines: list[str] = []
    in_thread = False
    for ln in clean_lines:
        if ln.upper().startswith("THREAD HISTORY"):
            in_thread = True
            continue
        if in_thread:
            thread_lines.append(ln)
        else:
            other_lines.append(ln)

    def _scan_lines(seq: list[str]) -> str:
        # Walk newest-first so immediate prior turn wins over stale earlier turns
        for ln in reversed(seq):
            m_tag = re.search(r"\[Topic:\s*([^\]]+)\]", ln, re.IGNORECASE)
            if m_tag:
                cand = m_tag.group(1).strip(" .,!?;:")
                if cand and cand.lower() not in ("this stuff", "this", "it", "that", "new chat") and _has_explicit_new_subject(cand):
                    return cand[:80]
            m_usr = re.match(r"^(?:-\s*)?(?:user|you)(?:\s*\[[^\]]+\])?\s*:\s*(.+)$", ln, re.IGNORECASE)
            if m_usr:
                raw_prev = m_usr.group(1)
                if _has_explicit_new_subject(raw_prev):
                    cand = _extract_subject_from_turn(raw_prev)
                    if cand and len(cand.split()) <= 10:
                        return cand[:80]
            if re.match(r"^(?:-\s*)?assistant\b", ln, re.IGNORECASE):
                cleaned_asst = re.sub(r"^(?:-\s*)?assistant(?:\s*\[[^\]]+\])?\s*:\s*", "", ln, flags=re.IGNORECASE)
                cand = _extract_subject_from_turn(cleaned_asst)
                if cand and _has_explicit_new_subject(cand):
                    return cand[:80]
            m_art = re.match(r"^-\s*\[(?:component|artifact)\]\s*(.+?)(?:\s*\([^)]+\))?$", ln, re.IGNORECASE)
            if m_art:
                cand = m_art.group(1).strip(" .,!?;:")
                if cand and cand.lower() not in ("visualization", "interactive graph") and _has_explicit_new_subject(cand):
                    return cand[:80]
        return ""

    if thread_lines:
        hit = _scan_lines(thread_lines)
        if hit:
            return hit
    return _scan_lines(other_lines)


_EXPLICIT_FLOWCHART_RE = re.compile(
    r"\b(?:flow\s*charts?|flow\s+diagrams?|process\s+flows?|workflow\s+diagrams?|decision\s+trees?|decision\s+flowcharts?|control\s+flow\s+diagrams?)\b",
    re.IGNORECASE,
)
_EXPLICIT_DONUT_RE = re.compile(r"\b(?:donut\s+(?:charts?|graphs?|diagrams?)|doughnut\s+(?:charts?|graphs?|diagrams?)|ring\s+charts?)\b", re.IGNORECASE)
_EXPLICIT_PIE_RE = re.compile(r"\b(?:pie\s+(?:charts?|graphs?|diagrams?)|circle\s+(?:charts?|graphs?))\b", re.IGNORECASE)
_EXPLICIT_HISTOGRAM_RE = re.compile(
    r"\b(?:histograms?|frequency\s+(?:distributions?|histograms?|charts?|graphs?)|bin(?:ned)?\s+(?:charts?|distributions?))\b",
    re.IGNORECASE,
)
_EXPLICIT_SCATTER_RE = re.compile(
    r"\b(?:scatter\s+(?:plots?|graphs?|charts?|diagrams?)|correlation\s+(?:plots?|graphs?|charts?)|x-?y\s+(?:scatter|plots?))\b",
    re.IGNORECASE,
)
_EXPLICIT_BAR_RE = re.compile(
    r"\b(?:bar\s+(?:charts?|graphs?|plots?|diagrams?)|barcharts?|column\s+(?:charts?|graphs?)|(?:grouped|stacked|horizontal|vertical)\s+bars?)\b",
    re.IGNORECASE,
)
_EXPLICIT_LINE_CHART_RE = re.compile(
    r"\b(?:line\s+charts?|time[\s\-]?series\s+(?:charts?|graphs?|plots?)|trend\s+(?:charts?|graphs?))\b",
    re.IGNORECASE,
)
_EXPLICIT_LINE_GRAPH_RE = re.compile(r"\bline\s+graphs?\b", re.IGNORECASE)
_PROBABILITY_DIST_RE = re.compile(
    r"(?:\b(?:probability\s+(?:distributions?|density(?:\s+function)?)|cumulative\s+distribution(?:\s+function)?|"
    r"bell\s+curves?|normal\s+distribution|gaussian\s+(?:distribution|curve)|standard\s+normal|"
    r"z[\s\-]?distribution|student'?s?\s+t[\s\-]?distribution|chi[\s\-]?square\s+distribution|"
    r"poisson\s+distribution|binomial\s+distribution|exponential\s+distribution|probability\s+mass\s+function)\b|"
    r"(?<!\.)\b(?:pdf|cdf)\s+(?:of|for)\s+(?:a\s+|an\s+|the\s+)?(?:normal|gaussian|exponential|poisson|binomial|uniform|standard|random|distribution)\b)",
    re.IGNORECASE,
)
_EXPLICIT_STRUCT_DIAGRAM_RE = re.compile(
    r"\b(?:architecture\s+diagrams?|block\s+diagrams?|system\s+diagrams?|pipeline\s+diagrams?|datapath|"
    r"memory\s+hierarchy|cache\s+mapping|network\s+(?:topology|diagram)|er\s+diagram|entity[\s\-]?relationship|"
    r"state\s+diagram|sequence\s+diagram|hierarchy\s+diagram|org(?:anization(?:al)?)?\s+chart|"
    r"tree\s+(?:diagram|structure)|binary\s+search\s+tree|\bbst\b|avl\s+tree|linked\s+list|hash\s+table)\b",
    re.IGNORECASE,
)
_EMPIRICAL_DATA_CUE_RE = re.compile(
    r"\b(?:gdp|economic\s+growth|inflation|unemployment|population|revenue|sales|profits?|income|expenses?|"
    r"market\s+share|budget|spending|exports?|imports?|trade\s+balance|growth\s+rates?|statistics|dataset|"
    r"survey|census|quarterly|annual\s+rates?|by\s+(?:country|year|region|quarter|month|category|sector|department))\b",
    re.IGNORECASE,
)
_ILLUSTRATIVE_EXAMPLE_RE = re.compile(
    r"\b(?:illustrative|hypothetical|sample\s+data|example\s+data|for\s+example|mock\s+data|dummy\s+data|"
    r"with\s+(?:an?\s+)?example|demonstration\s+data)\b",
    re.IGNORECASE,
)


_PROSE_AFTER_NUM_RE = re.compile(
    r"^\s*-?\d+(?:\.\d+)?\s+(?:trials?|samples?|steps?|points?|bins?|harmonics?|seconds?|minutes?|hours?|days?|percent|items?|cleanly|briefly|on|over|in|for|with|using|and|to)\b",
    re.IGNORECASE,
)


def _has_explicit_math_formula(cmd: str) -> bool:
    """True when the prompt supplies a concrete algebraic formula, function call, or equation."""
    s = (cmd or "").strip()
    if re.search(
        r"\b(?:sin|cos|tan|asin|acos|atan|sinh|cosh|tanh|exp|log|ln|sqrt|abs|sinc|normpdf|normal_cdf|exponential_pdf|exponential_cdf|poisson_pmf|poisson_cdf|binomial_pmf|binomial_cdf|geometric_pmf|geometric_cdf)\s*\([^()]+\)",
        s,
        re.IGNORECASE,
    ):
        return True
    if re.search(r"[A-Za-z_]\w*\s*\(\s*[A-Za-z_]\w*\s*\)\s*=", s):
        return True
    m_assign = re.search(r"\b(?:[yYfFgGhHpPvVsS]|[A-Za-z_]\w*\s*\([^)]*\))\s*=\s*([^\n,;]{2,80})", s)
    if m_assign:
        rhs = re.split(
            r"\s+(?:from|over|between|where|cleanly|briefly|on\s+(?:an?|the)\b|with\s+(?:sliders?|parameters?)|and\s+(?:explain|show|plot|[A-Za-z_]\w*\s*=))\b",
            m_assign.group(1).strip(),
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip()
        # Reject parameter assignments followed by English nouns/prose like "p = 0.4 cleanly..." or "n = 20 trials"
        if _PROSE_AFTER_NUM_RE.match(rhs) or re.fullmatch(r"-?\d+(?:\.\d+)?", rhs):
            rhs = ""
        pair_cnt = len(re.findall(r"\b[A-Za-z0-9_]+\s*=\s*-?\d+(?:\.\d+)?(?:\s*%?)(?=\s*(?:[,;\n]|$|\s+(?:trials?|and|with|for)\b))", s, re.I))
        if rhs and pair_cnt < 2 and re.search(r"[\^*/]|(?:\S\s*[\+\-]\s*\S)|\(", rhs):
            return True
    if re.search(r"[a-zA-Z]\s*\^\s*[-+]?\d|\d+\s*\*?\s*[a-zA-Z]\s*[\+\-\^]", s):
        return True
    return False


def _detect_explicit_chart_type(cmd: str) -> tuple[str, str]:
    """Return (exact_component_type, visualization_family) when user explicitly requests a chart/flowchart subtype."""
    low = (cmd or "").lower()
    if _EXPLICIT_FLOWCHART_RE.search(low):
        return "flowchart", VisualizationFamily.PROCESS_FLOWCHART
    if _EXPLICIT_DONUT_RE.search(low):
        return "donut_chart", VisualizationFamily.PROPORTIONAL_BREAKDOWN
    if _EXPLICIT_PIE_RE.search(low):
        return "pie_chart", VisualizationFamily.PROPORTIONAL_BREAKDOWN
    if _EXPLICIT_HISTOGRAM_RE.search(low):
        return "histogram", VisualizationFamily.FREQUENCY_DISTRIBUTION
    if _EXPLICIT_SCATTER_RE.search(low):
        return "scatter_plot", VisualizationFamily.CORRELATION_SCATTER
    if _EXPLICIT_BAR_RE.search(low):
        return "bar_chart", VisualizationFamily.CATEGORICAL_COMPARISON
    if _EXPLICIT_LINE_CHART_RE.search(low):
        return "line_chart", VisualizationFamily.TIME_SERIES
    if _EXPLICIT_LINE_GRAPH_RE.search(low) and not _has_explicit_math_formula(cmd):
        return "line_chart", VisualizationFamily.TIME_SERIES
    return "", ""


def _extract_inline_dataset(cmd: str) -> dict[str, Any] | None:
    """
    Deterministically extract user-supplied tabular/categorical/scatter pairs from prompt text
    without misinterpreting prose numbers or algebraic equations.
    Returns {"labels": [...], "values": [...], "points": [...], "unit": str} or None.
    """
    text = (cmd or "").strip()
    if not text or _has_explicit_math_formula(text):
        return None

    # 0. Markdown 2-column or multi-column numeric table (e.g. "| Category | Value |\n|---|---|\n| Auth | 14 |")
    md_rows: list[list[str]] = []
    for raw_ln in text.splitlines():
        st = raw_ln.strip()
        if st.startswith("|") and st.endswith("|") and "|" in st[1:-1]:
            cells = [c.strip() for c in st.strip("|").split("|")]
            if cells and not all(re.fullmatch(r"[:\-\s]+", c or "-") for c in cells):
                md_rows.append(cells)
    if len(md_rows) >= 3 and len(md_rows[0]) >= 2:
        hdr_cells = md_rows[0]
        data_rows = md_rows[1:]
        num_re = re.compile(r"^([\$₹€£])?\s*(-?\d+(?:,\d{3})*(?:\.\d+)?)\s*(%|GW|MW|kW|USD|EUR|INR|ms|s|m)?$", re.IGNORECASE)
        parsed_lbls: list[str] = []
        parsed_vals: list[float] = []
        parsed_units: list[str] = []
        for r in data_rows[:60]:
            if len(r) < 2:
                continue
            nm = num_re.match(r[1].strip())
            if nm and r[0]:
                parsed_lbls.append(r[0][:60])
                parsed_vals.append(float(nm.group(2).replace(",", "")))
                u = (nm.group(1) or nm.group(3) or "").strip()
                if u:
                    parsed_units.append(u)
        if len(parsed_lbls) >= 2 and len(parsed_lbls) == len(parsed_vals):
            unit = parsed_units[0] if parsed_units and len(set(parsed_units)) == 1 else ""
            out_tbl: dict[str, Any] = {
                "labels": parsed_lbls,
                "values": parsed_vals,
                "points": [],
                "unit": unit,
                "ordered": True,
                "x_label": hdr_cells[0][:40],
                "y_label": hdr_cells[1][:40],
            }
            if len(hdr_cells) >= 3:
                extra_series: list[dict[str, Any]] = [{"name": hdr_cells[1][:40], "values": parsed_vals}]
                for ci in range(2, min(len(hdr_cells), 6)):
                    col_vals: list[float] = []
                    for r in data_rows[:60]:
                        nm_c = num_re.match(r[ci].strip()) if ci < len(r) else None
                        if nm_c:
                            col_vals.append(float(nm_c.group(2).replace(",", "")))
                    if len(col_vals) == len(parsed_lbls):
                        extra_series.append({"name": hdr_cells[ci][:40], "values": col_vals})
                if len(extra_series) >= 2:
                    out_tbl["series"] = extra_series
            return out_tbl

    # 1. Explicit scatter coordinate tuples: (x1, y1), (x2, y2), ...
    tuples = re.findall(r"\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)", text)
    if len(tuples) >= 2:
        pts = [{"x": float(a), "y": float(b)} for a, b in tuples[:60]]
        return {"labels": [], "values": [], "points": pts, "unit": "", "ordered": True}

    # Focus on data segment after leading request intro colon if that intro isn't itself a Label: Number pair
    data_text = text
    first_colon = text.find(":")
    if first_colon > 0:
        after_first = text[first_colon + 1 :].strip()
        if after_first and not re.match(r"^[\$₹€£+-]?\s*\d", after_first):
            data_text = after_first

    # 2. Label: Value or Label = Value pairs (supports years like 2021: 3.4%, currency $1,200, negative values, and missing values N/A|null|none)
    pair_re = re.compile(
        r"""(?:^|[,;\n•\-]\s*|\band\s+)["']?([A-Za-z0-9][A-Za-z0-9 _\-&./()]{0,90}?)["']?\s*(?::|=|\bis\b)\s*([\$₹€£])?\s*(-?\d+(?:,\d{3})*(?:\.\d+)?|n/a|na|null|none)\s*(%|GW|MW|kW|kg|g|m|km|USD|EUR|INR|M|B|K)?(?=$|\s*[,;\n.]|\s+and\b|\s*\([^)]{1,28}\))""",
        re.IGNORECASE,
    )
    matches = list(pair_re.finditer(data_text))
    if len(matches) >= 2:
        raw_pairs: list[tuple[str, float | None, str]] = []
        for idx_m, m in enumerate(matches[:60]):
            lbl = m.group(1).strip(" .\"'")
            if idx_m == 0:
                lbl = re.sub(
                    r"^(?:draw|create|make|plot|show|give|generate|build|visualize)\s+(?:me\s+)?(?:a|an|the)?\s*(?:bar|line|pie|donut|scatter|histogram|data)?\s*(?:chart|graph|plot)?\s*",
                    "",
                    lbl,
                    flags=re.IGNORECASE,
                ).strip()
            lbl = re.sub(
                r"^(?:.*?\b(?:for|of|with|from|using|data|values|categories|showing|comparing|across)\s+)" if idx_m == 0 else r"^(?:for|of|with|from|using|data|values|categories|showing|comparing)\s+",
                "",
                lbl,
                flags=re.IGNORECASE,
            ).strip()
            if not lbl or lbl.lower() in ("example", "sample", "chart", "graph", "data"):
                continue
            num_s = m.group(3).replace(",", "").strip()
            if num_s.lower() in ("n/a", "na", "null", "none"):
                val: float | None = None
            else:
                try:
                    val = float(num_s)
                except ValueError:
                    continue
            u = (m.group(2) or m.group(4) or "").strip()
            raw_pairs.append((lbl, val, u))
        if len(raw_pairs) >= 2 and any(p[1] is not None for p in raw_pairs):
            peer_words = [len(p[0].split()) for p in raw_pairs[1:] if p[0].split()]
            max_peer_w = max(peer_words) if peer_words else 1
            first_words = raw_pairs[0][0].split()
            if len(first_words) > max(max_peer_w + 1, 3):
                raw_pairs[0] = (" ".join(first_words[-max_peer_w:]), raw_pairs[0][1], raw_pairs[0][2])
            labels = [p[0][:60] for p in raw_pairs]
            values = [p[1] for p in raw_pairs]
            units = [p[2] for p in raw_pairs if p[2]]
            unit = units[0] if units and len(set(units)) == 1 else ""
            return {"labels": labels, "values": values, "points": [], "unit": unit, "ordered": True}

    # 3. Delimited "Label Value" / "Label (Value)" / "Label - Value" items (e.g. "Solar 42, Wind 35")
    if any(sep in data_text for sep in (",", ";", "\n")):
        seg_src = data_text
        if first_colon <= 0:
            m_lead = re.search(
                r"\b(?:with|from|using|data|values|comparing|of|for)\s+([A-Za-z0-9].+)$",
                data_text,
                re.IGNORECASE,
            )
            if m_lead and ("," in m_lead.group(1) or ";" in m_lead.group(1)):
                seg_src = m_lead.group(1)
        chunks = [c.strip() for c in re.split(r"\s*[,;\n]+\s*|\s+\band\b\s+", seg_src) if c.strip()]
        item_re = re.compile(
            r"""^["']?([A-Za-z0-9][A-Za-z0-9 _&./]{0,36}?)["']?\s*(?:-|\(|at)?\s*([\$₹€£])?\s*(-?\d+(?:,\d{3})*(?:\.\d+)?)\s*(%|GW|MW|kW|kg|g|m|km|USD|EUR|INR|M|B|K)?\)?$""",
            re.IGNORECASE,
        )
        labels = []
        values = []
        units = []
        for ch in chunks[:60]:
            ch_clean = re.sub(r"^(?:[-*•]\s*)", "", ch).strip()
            im = item_re.match(ch_clean)
            if not im:
                continue
            lbl = im.group(1).strip(" .\"'-")
            if not lbl or re.match(r"^(?:bar|line|pie|donut|chart|graph|data|values|plot|create|make|show)$", lbl, re.I):
                continue
            try:
                val = float(im.group(3).replace(",", ""))
            except ValueError:
                continue
            u = (im.group(2) or im.group(4) or "").strip()
            labels.append(lbl[:60])
            values.append(val)
            if u:
                units.append(u)
        if len(labels) >= 2:
            unit = units[0] if units and len(set(units)) == 1 else ""
            return {"labels": labels, "values": values, "points": [], "unit": unit, "ordered": True}

    return None


def _extract_required_labels_and_units(cmd: str, dataset: dict[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if dataset:
        if dataset.get("labels"):
            out["labels"] = list(dataset["labels"])
        if dataset.get("unit"):
            out["unit"] = dataset["unit"]
    # Extract "Y vs X" / "Y against X" axis expectations
    m_vs = re.search(
        r"\b([A-Za-z][A-Za-z0-9 _\-]{1,28}?)\s+(?:vs\.?|versus|against)\s+([A-Za-z][A-Za-z0-9 _\-]{1,28}?)(?=\s+(?:for|of|with|in|from|on|interactively)\b|[.,?!]|$)",
        cmd or "",
        re.IGNORECASE,
    )
    if m_vs:
        out["y_label"] = m_vs.group(1).strip()
        out["x_label"] = m_vs.group(2).strip()
    m_unit = re.search(r"\((%|GW|MW|kW|kPa|atm|bar|K|°C|°F|m/s|m|s|kg|mol|USD|EUR|INR|\$)\)", cmd or "")
    if m_unit and "unit" not in out:
        out["unit"] = m_unit.group(1)

    low = (cmd or "").lower()
    # Distinguish selection/ranking criterion vs plotted quantity (e.g. "population ... comparing the five largest economies")
    m_rank = re.search(
        r"\b((?:top|largest|biggest|smallest|highest|lowest)\s+(?:\d+|two|three|four|five|six|seven|eight|ten)\s+[a-z][a-z\s]{2,32}|by\s+(?:gdp|economic\s+size|population|area|revenue|market\s+cap))\b",
        low,
    )
    if m_rank:
        out["ranking_criterion"] = m_rank.group(1).strip()
    m_qty = re.search(
        r"\b(population|nominal\s+gdp|gdp\s+per\s+capita|gdp|economic\s+growth|inflation|unemployment|revenue|sales|profit|budget|exports?|imports?|temperature|emissions?)\b",
        low,
    )
    if m_qty:
        out["plotted_quantity"] = m_qty.group(1).strip()
    m_period = re.search(r"\b((?:19|20)\d{2}(?:\s*(?:to|-|–)\s*(?:19|20)\d{2})?|Q[1-4]\s*(?:19|20)\d{2})\b", cmd or "", re.IGNORECASE)
    if m_period:
        out["reference_period"] = m_period.group(1).strip()
    return out


def classify_deliverables(
    command: str,
    resolved_topic: str = "",
    attachments: list[dict[str, Any]] | None = None,
) -> tuple[list[DeliverableSpec], bool, str, bool]:
    """
    Classify exact user-expected deliverables using a unified visualization taxonomy
    rather than generic keyword collisions or fixed academic topic lists.
    Returns (deliverables, code_requested, clean_topic, code_only_visual).
    """
    cmd = normalize_informal_command((command or "").strip())
    low = cmd.lower()
    eff_low = f"{low} {(resolved_topic or '').lower()}".strip()
    att_exts = {
        Path(str(a.get("path") or a.get("name") or "")).suffix.lower()
        for a in (attachments or [])
    }

    explicit_no_code = bool(_NO_CODE_RE.search(low))
    sem = analyze_command_semantics(cmd, has_attachments=bool(attachments))
    if "source_code" in sem["exclusions"]:
        explicit_no_code = True
    code_requested = (not explicit_no_code) and bool(
        _CODE_REQ_RE.search(low)
        or (
            _EDU_CODING_QA_RE.search(low)
            and re.search(
                r"(?:\b(?:code|program|script|snippet|implementation|written\s+in|coded\s+in|in\s+c\s+language|in\s+python|in\s+java|in\s+javascript|in\s+rust|in\s+go|in\s+sql)\b|\bin\s+c\+\+(?=\W|$))",
                low,
            )
        )
        or re.search(
            r"\b(?:python|java|javascript|typescript|rust|go|sql|c\s+language)\s+(?:example|snippet|implementation|program|code|script)\b|\bc\+\+(?=\W)\s*(?:example|snippet|implementation|program|code)\b",
            low,
        )
    )

    wants_inline_too = bool(
        re.search(r"\b(?:and\s+(?:also\s+)?(?:plot|render|show|display|draw)|in\s+(?:the\s+)?chat|visual\s+graph|using\s+equations\s+and\s+graphs)\b", low)
    )
    code_only_visual = bool(
        code_requested
        and _CODE_ONLY_LEAD_RE.search(_strip_polite_openers(cmd))
        and not wants_inline_too
    )

    explicit_chart_type, explicit_chart_family = _detect_explicit_chart_type(cmd)
    # Only inherit resolved_topic flowchart/chart cues when current command doesn't already lock an explicit chart type
    if not explicit_chart_type and not _has_explicit_new_subject(cmd) and resolved_topic:
        explicit_chart_type, explicit_chart_family = _detect_explicit_chart_type(resolved_topic)

    inline_dataset = None if code_only_visual else _extract_inline_dataset(cmd)
    inline_formula = _extract_inline_math_expr(cmd) if _has_explicit_math_formula(cmd) else ""
    req_labels_units = _extract_required_labels_and_units(cmd, inline_dataset)

    explicit_widget_cues = bool(
        re.search(
            r"\b(?:interactive(?:ly)?|sliders?|adjust\w*|explorer|simulator|stepper|live\s+demo|manipulate|dynamic\s+(?:plot|graph|chart|widget|explorer|visuali[sz]ation))\b",
            low,
        )
    ) or (not _has_explicit_new_subject(cmd) and bool(
        re.search(
            r"\b(?:interactive(?:ly)?|sliders?|explorer|simulator|stepper|live\s+demo|manipulate)\b",
            eff_low,
        )
    ))
    is_interactive = bool(
        (
            explicit_widget_cues
            or (re.search(r"\bcalculator\b", low) and not code_requested)
        )
        and explicit_chart_type not in ("flowchart", "bar_chart", "line_chart", "pie_chart", "donut_chart", "scatter_plot", "histogram")
        and not (code_requested and not re.search(r"\b(?:interactive(?:ly)?|sliders?|widget|explorer)\b", low))
    )
    has_explicit_compare = bool(
        re.search(
            r"\b(?:compare|comparison\s+of|difference\s+between|pros?\s+(?:and|&)\s+cons?|trade[\s\-]?offs?\s+between)\b",
            low,
        )
    )
    has_plot_or_func_cue = bool(
        re.search(
            r"\b(?:plot|graph|sine|cosine|fourier|waveform|curve|visuali[sz]e|visuali[sz]ation|"
            r"explorer|interactive(?:ly)?|sliders?|function|x\^|sin\(|cos\()\b",
            low,
        )
    )
    is_comparison = (
        (not code_only_visual)
        and (not explicit_chart_type)
        and (inline_dataset is None)
        and (has_explicit_compare or (bool(re.search(r"\b(?:versus|vs\.?)\b", low)) and not has_plot_or_func_cue))
        and not any(w in low for w in ("word", ".docx", ".pptx", ".pdf"))
        and not re.search(r"\b(?:plot|graph|sine|cosine|fourier|waveform|curve|x\^|sin\(|cos\()\b", low)
    )
    is_quiz = (not code_only_visual) and bool(
        re.search(r"\b(?:quiz|mcq|test\s+me|practice\s+questions?|multiple\s+choice|check\s+my\s+understanding)\b", low)
    )
    is_flashcards = (not code_only_visual) and bool(
        re.search(r"\b(?:flash\s*cards?|study\s+cards?|revision\s+cards?|revise\s+with\s+cards)\b", low)
    )

    is_flowchart = (not code_only_visual) and (explicit_chart_type == "flowchart")
    has_spreadsheet_att = bool(att_exts & {".xlsx", ".csv"})
    has_image_att = bool(att_exts & {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})

    is_prob_dist = bool(_PROBABILITY_DIST_RE.search(low)) or (
        not _has_explicit_new_subject(cmd) and bool(_PROBABILITY_DIST_RE.search(eff_low))
    )
    has_struct_diagram_cue = bool(_EXPLICIT_STRUCT_DIAGRAM_RE.search(low)) or (
        not _has_explicit_new_subject(cmd) and bool(_EXPLICIT_STRUCT_DIAGRAM_RE.search(eff_low))
    )
    has_generic_diagram_word = bool(re.search(r"\b(?:diagrams?|schematic)\b", low))
    has_illustration_word = bool(
        re.search(r"\b(?:illustrate|illustrations?|relevant\s+(?:visual|illustration|figure)|visual\s+(?:explanation|aid|representation)|visuali[sz](?:e|ation))\b", low)
    )

    is_empirical_data_graph = bool(
        re.search(r"\b(?:plots?|graphs?|charts?|visuali[sz]e|show|draw|create|make|generate)\b", low)
        and (_EMPIRICAL_DATA_CUE_RE.search(low) or inline_dataset is not None)
        and not inline_formula
        and not is_prob_dist
        and not re.search(r"\b(?:fourier|sine|cosine|waveform|harmonic|equation|formula)\b", low)
    )

    is_data_chart = (not code_only_visual) and (not is_flowchart) and bool(
        (explicit_chart_type in ("bar_chart", "line_chart", "pie_chart", "donut_chart", "scatter_plot", "histogram"))
        or (re.search(r"\bdata\s+charts?\b|\bcharts?\b", low) and not re.search(r"\b(?:flow\s*chart|fourier|sine|cosine|waveform)\b", low))
        or (has_spreadsheet_att and re.search(r"\b(?:plot|chart|graph|visuali[sz]e|trend|breakdown|spend|sales|metrics?)\b", low))
        or is_empirical_data_graph
    )

    is_image_gallery = bool(
        has_image_att
        and not any(w in low for w in ("word", ".docx", ".pptx", ".pdf"))
        and re.search(r"\b(?:show|display|preview|view|open|inspect|gallery|zoom|image|photo|picture|diagram|screenshot)\b", low)
    )

    is_diagram = (
        (not is_flowchart)
        and (not is_data_chart)
        and (not code_only_visual)
        and (not is_prob_dist)
        and (not inline_formula)
        and bool(
            (has_struct_diagram_cue and re.search(r"\b(?:diagrams?|illustrate|visuali[sz]e|draw|sketch|schematic|show)\b", eff_low))
            or has_generic_diagram_word
            or (has_illustration_word and not re.search(r"\b(?:plots?|graphs?|curves?|waveforms?|harmonics|spectrum|equations?|formulas?)\b", low))
        )
    )

    is_math_graph = (
        (not code_only_visual)
        and (not is_flowchart)
        and (not is_data_chart)
        and (not is_comparison)
        and bool(
            inline_formula
            or (is_prob_dist and re.search(r"\b(?:plots?|graphs?|curves?|visuali[sz]e|draw|render|illustrate|illustrations?|diagrams?|show|with\s+a)\b", low))
            or re.search(r"\b(?:plots?|plotting|graphs?|curves?|waveforms?|harmonics|spectrum)\b", low)
            or (re.search(r"\bvisuali[sz](?:e|ation)\b", low) and not is_diagram)
            or re.search(r"\b(?:draw|render)\s+(?:a\s+|an\s+|the\s+)?(?:example\s+)?(?:graph|plot|curve|wave|function|distribution|signal)\b", low)
            or (is_interactive and not is_diagram and not re.search(r"\b(?:calculator|binary\s+search|sorting|stack|queue|tree\s+traversal|quiz|flashcards)\b", eff_low))
        )
    )

    has_math = bool(re.search(r"\b(?:equations?|formulas?|fourier|integrals?|derivatives?|theorems?|proof|series|solve\s+for)\b", eff_low))
    has_explanation = bool(
        re.search(r"\b(?:explain|understand|why\s+(?:do|to)\s+we\s+use|what\s+is|what\s+are|concept|teach|compare|tutorial|simple\s+way|easy\s+way|\bez\b|logic|summary|how\s+does|how\s+is)\b", low)
    )

    clean_topic = resolved_topic or _extract_subject_from_turn(cmd) or cmd[:80]

    # Source provenance determination:
    # - Attached/inline/illustrative take priority.
    # - Broad general-knowledge world/demographic reference comparisons (without live prices, private records,
    #   specific multi-year series "2010 to 2024", or exact annual commodity/sector data "in 2023") allow
    #   ordered resolution (Vault -> local files -> clearly qualified model-estimated historical figures).
    # - Specific empirical datasets & live stats default to `unavailable_offline` unless Vault/file data exists.
    is_live_volatile_or_empirical_series = bool(re.search(
        r"\b(?:today'?s?|right\s+now|live|real[\s\-]?time|yesterday'?s?|this\s+(?:week|month|morning|afternoon)|"
        r"current\s+(?:stock|share|crypto|bitcoin|eth|exchange|weather|temperature|score|price)|"
        r"my\s+(?:bank|account|personal|recent\s+expenses|downloads)|"
        r"(?:from|between)\s+(?:19|20)\d{2}\s+(?:to|and|-|–)\s+(?:19|20)\d{2}|"
        r"\b(?:in|for|during)\s+(?:19|20)\d{2}\b|"
        r"quarterly|annual\s+(?:trends?|rainfall|exports?|imports?|output|sales|revenue|inflation)|"
        r"mining|rainfall|exports?|imports?|survey|census|revenue|budget|profit)\b",
        low,
    ))
    is_general_macro_comparison = bool(
        re.search(
            r"\b(?:largest\s+economies|top\s+\d+\s+(?:economies|countries)|most\s+populous|"
            r"five\s+largest|top\s+five|g7|g20|continents|planets|oceans|mountains|"
            r"world\s+population|population\s+(?:of|by)\s+(?:the\s+)?(?:largest|top|major|countries|continents))\b",
            low,
        )
    )
    if has_spreadsheet_att or has_image_att:
        provenance = "attached_file"
    elif inline_dataset is not None or inline_formula:
        provenance = "user_supplied"
    elif _ILLUSTRATIVE_EXAMPLE_RE.search(low):
        provenance = "illustrative_example"
    elif is_data_chart and not inline_dataset:
        if is_general_macro_comparison and not is_live_volatile_or_empirical_series:
            provenance = "model_estimated_historical"
        else:
            provenance = "unavailable_offline"
    elif is_math_graph or is_prob_dist or is_interactive:
        provenance = "mathematical_definition"
    else:
        provenance = "local_knowledge"

    deliverables: list[DeliverableSpec] = []
    seen_types: set[str] = set()

    def _add(
        dtype: str,
        required: bool = True,
        detail: str = "",
        *,
        vis_family: str = "",
        exact_type: str = "",
        eq_or_data: Any = "",
        labels_units: dict[str, Any] | None = None,
        inter_req: bool = False,
        prov: str = "",
        necessity: str = "explicit",
    ) -> None:
        if dtype not in seen_types:
            seen_types.add(dtype)
            deliverables.append(
                DeliverableSpec(
                    type=dtype,
                    required=required,
                    detail=detail,
                    visualization_family=vis_family,
                    exact_component_type=exact_type,
                    subject=clean_topic,
                    equation_or_dataset=eq_or_data,
                    required_labels_units=dict(labels_units or {}),
                    interactivity_required=inter_req,
                    source_provenance=prov,
                    necessity=necessity,
                )
            )

    if is_interactive:
        i_family = (
            VisualizationFamily.EDUCATIONAL_SIMULATION
            if re.search(r"\b(?:calculator|binary\s+search|sorting|stack|queue|tree\s+traversal)\b", eff_low)
            else (VisualizationFamily.PROBABILITY_DISTRIBUTION if is_prob_dist else VisualizationFamily.INTERACTIVE_EXPLORER)
        )
        _add(
            DeliverableType.INTERACTIVE_WIDGET,
            True,
            "Interactive browser widget",
            vis_family=i_family,
            exact_type="interactive_widget" if i_family != VisualizationFamily.EDUCATIONAL_SIMULATION else "",
            eq_or_data=inline_formula or inline_dataset or "",
            labels_units=req_labels_units,
            inter_req=True,
            prov=provenance,
        )
    if is_image_gallery:
        _add(DeliverableType.IMAGE_GALLERY, True, "Offline local image gallery", exact_type="image_gallery", prov="attached_file")
    if is_comparison:
        _add(
            DeliverableType.COMPARISON,
            True,
            "Side-by-side adaptive comparison",
            vis_family=VisualizationFamily.CATEGORICAL_COMPARISON,
            exact_type="comparison",
            prov="local_knowledge",
        )
    if is_quiz:
        _add(
            DeliverableType.QUIZ,
            True,
            "Interactive quiz with deterministic grading",
            vis_family=VisualizationFamily.EDUCATIONAL_SIMULATION,
            exact_type="quiz",
            inter_req=True,
            prov="local_knowledge",
        )
    if is_flashcards:
        _add(
            DeliverableType.FLASHCARDS,
            True,
            "Interactive study flashcards",
            vis_family=VisualizationFamily.EDUCATIONAL_SIMULATION,
            exact_type="flashcards",
            inter_req=True,
            prov="local_knowledge",
        )
    is_discrete_seq_req = bool(
        re.search(r"\b(?:discrete\s+(?:sequence|signal|function|plot)|sequence\s+[a-zA-Z]|x\[[nk]\]|a_[nk]|a\([nk]\))\b", low)
    )
    if is_math_graph:
        m_family = (
            VisualizationFamily.PROBABILITY_DISTRIBUTION if is_prob_dist
            else (VisualizationFamily.DISCRETE_SEQUENCE if is_discrete_seq_req else VisualizationFamily.CONTINUOUS_FUNCTION)
        )
        _add(
            DeliverableType.MATHEMATICAL_GRAPH,
            True,
            "Rendered mathematical / signal plot",
            vis_family=m_family,
            exact_type="" if is_interactive else "math_graph",
            eq_or_data=inline_formula,
            labels_units=req_labels_units,
            inter_req=is_interactive,
            prov=provenance,
        )
    if is_data_chart:
        d_family = explicit_chart_family or (
            VisualizationFamily.TIME_SERIES
            if re.search(r"\b(?:over\s+time|years?|months?|quarters?|quarterly|annual|trend)\b", low)
            else VisualizationFamily.CATEGORICAL_COMPARISON
        )
        _add(
            DeliverableType.DATA_CHART,
            True,
            "Rendered data chart",
            vis_family=d_family,
            exact_type=explicit_chart_type,
            eq_or_data=inline_dataset or "",
            labels_units=req_labels_units,
            inter_req=is_interactive,
            prov=provenance,
        )
    if is_flowchart:
        _add(
            DeliverableType.FLOWCHART,
            True,
            "Rendered SVG flowchart",
            vis_family=VisualizationFamily.PROCESS_FLOWCHART,
            exact_type="flowchart",
            labels_units=req_labels_units,
            prov="local_knowledge",
        )
    if is_diagram:
        # Only lock exact_component_type='educational_diagram' when explicit structural/CS diagram requested;
        # generic "relevant illustration" allows AI semantic selection across math_graph / diagram / flowchart!
        is_explicit_struct = has_struct_diagram_cue or has_generic_diagram_word
        d_fam = (
            VisualizationFamily.HIERARCHICAL_DIAGRAM
            if re.search(r"\b(?:tree|bst|avl|heap|hierarchy|layers|org)\b", eff_low)
            else (VisualizationFamily.STRUCTURAL_DIAGRAM if has_struct_diagram_cue else "")
        )
        _add(
            DeliverableType.DIAGRAM,
            True,
            "Rendered educational visual/diagram",
            vis_family=d_fam,
            exact_type="educational_diagram" if (has_struct_diagram_cue or (has_generic_diagram_word and not has_illustration_word)) else "",
            labels_units=req_labels_units,
            prov=provenance,
        )
    if has_math and not code_only_visual:
        _add(DeliverableType.MATHEMATICS, True, "Formatted LaTeX equations")
    if code_requested:
        _add(DeliverableType.SOURCE_CODE, True, "Explicitly requested source code")
    if has_explanation or not deliverables:
        _add(DeliverableType.MARKDOWN, required=has_explanation or not deliverables, detail="Clear Markdown prose explanation")
    elif any(d.type in VISUAL_DELIVERABLE_TYPES for d in deliverables):
        # Provide brief contextual explanation alongside requested visuals
        _add(DeliverableType.MARKDOWN, required=False, detail="Supporting explanation of the visualization")

    return deliverables, code_requested, clean_topic, code_only_visual


# ── ARIA Canvas Deterministic Request Detection ───────────────────────────────


def _extract_local_image_gallery(attachments: list[dict[str, Any]] | None, low: str) -> dict[str, Any] | None:
    """Build an offline image_gallery payload pointing strictly to local attached images."""
    if not attachments or any(w in low for w in ("word", ".docx", ".pptx", ".pdf")):
        return None
    img_exts = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
    imgs: list[dict[str, str]] = []
    for att in attachments[:12]:
        raw_p = str(att.get("path") or "").strip()
        name = str(att.get("name") or (Path(raw_p).name if raw_p else "")).strip()
        if not raw_p:
            continue
        p = Path(raw_p)
        if p.suffix.lower() in img_exts and p.exists() and p.is_file():
            imgs.append({"path": str(p.resolve()), "name": name or p.name, "caption": f"Local file: {name or p.name}"})
    if not imgs:
        return None
    if not re.search(r"\b(?:show|display|preview|view|open|inspect|gallery|zoom|image|photo|picture|diagram|screenshot)\b", low):
        return None
    return {
        "component": {
            "version": 1,
            "type": "image_gallery",
            "title": imgs[0]["name"] if len(imgs) == 1 else f"Attached Images ({len(imgs)})",
            "data": {"title": imgs[0]["name"] if len(imgs) == 1 else "Attached Local Images", "images": imgs},
        },
        "response_mode": ResponseMode.MIXED_RICH,
    }


def _to_clean_float(val: Any) -> float | None:
    """Parse spreadsheet numeric cells including currency/comma formatting."""
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    txt = str(val).strip()
    if not txt:
        return None
    cleaned = re.sub(r"[$₹€£,\s%]", "", txt)
    try:
        return float(cleaned)
    except ValueError:
        return None


def _read_tabular_rows(path: Path, command_low: str = "") -> tuple[list[list[Any]], str]:
    """Read bounded rows from local .csv or .xlsx spreadsheet, respecting requested sheet name if mentioned."""
    ext = path.suffix.lower()
    if ext == ".csv":
        with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
            return [r for idx, r in enumerate(csv.reader(fh)) if idx < 80 and any(str(c).strip() for c in r)], path.stem
    if ext == ".xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            ws = wb.active
            selected_name = ws.title
            if command_low:
                for sname in wb.sheetnames:
                    sn_l = sname.strip().lower()
                    if sn_l and re.search(rf"(?<![a-z0-9]){re.escape(sn_l)}(?![a-z0-9])", command_low):
                        ws = wb[sname]
                        selected_name = sname
                        break
            rows = [list(r) for idx, r in enumerate(ws.iter_rows(values_only=True)) if idx < 80 and any(c is not None and str(c).strip() for c in r)]
            return rows, selected_name
        finally:
            wb.close()
    return [], ""


def _build_chart_from_spreadsheet_attachment(attachments: list[dict[str, Any]] | None, low: str) -> dict[str, Any] | None:
    """Build exact data_chart + measured metric_summary components from an attached .xlsx or .csv file."""
    if not attachments or not re.search(r"\b(?:plot|chart|bar|line|pie|donut|scatter|histogram|graph|visuali[sz]e|trend|breakdown|metrics?|summary)\b", low):
        return None
    target_path: Path | None = None
    for att in attachments[:4]:
        p = Path(str(att.get("path") or ""))
        if p.suffix.lower() in (".xlsx", ".csv") and p.exists() and p.is_file():
            target_path = p
            break
    if target_path is None:
        return None

    rows, sheet_name = _read_tabular_rows(target_path, command_low=low)
    if len(rows) < 2:
        return None

    headers = [str(h if h is not None else f"Col {i+1}").strip() for i, h in enumerate(rows[0])]
    data_rows = rows[1:61]
    label_col = 0
    for ci in range(len(headers)):
        nums = sum(1 for r in data_rows if ci < len(r) and _to_clean_float(r[ci]) is not None)
        if nums == 0:
            label_col = ci
            break

    labels = [str(r[label_col] if label_col < len(r) and r[label_col] is not None else f"Row {idx+1}").strip()[:60] for idx, r in enumerate(data_rows)]
    series: list[dict[str, Any]] = []
    for ci, h in enumerate(headers):
        if ci == label_col:
            continue
        vals: list[float | None] = []
        valid_cnt = 0
        for r in data_rows:
            nv = _to_clean_float(r[ci] if ci < len(r) else None)
            if nv is not None:
                valid_cnt += 1
            vals.append(round(nv, 4) if nv is not None else None)
        if valid_cnt >= max(1, len(data_rows) // 2):
            series.append({"name": h or f"Series {len(series)+1}", "values": vals})
            if len(series) >= 4:
                break
    if not series:
        return None

    ctype = "bar_chart"
    if "donut" in low:
        ctype = "donut_chart"
    elif "pie" in low:
        ctype = "pie_chart"
    elif "histogram" in low:
        ctype = "histogram"
    elif "line" in low or "trend" in low:
        ctype = "line_chart"
    elif "scatter" in low:
        ctype = "scatter_plot"

    src_sheet = f" (sheet '{sheet_name}')" if (sheet_name and target_path.suffix.lower() == ".xlsx") else ""
    chart_comp = {
        "version": 1,
        "type": ctype,
        "title": f"{target_path.stem.replace('_', ' ').title()} ({ctype.replace('_', ' ').title()})",
        "data": {
            "title": f"Chart from {target_path.name}{src_sheet}",
            "labels": labels,
            "series": series,
            "x_label": headers[label_col] if label_col < len(headers) else "Category",
            "y_label": series[0]["name"],
            "source_note": f"Exact values parsed from {target_path.name}{src_sheet} ({len(labels)} rows)",
        },
    }
    components: list[dict[str, Any]] = [chart_comp]
    primary_vals = series[0]["values"]
    finite_pairs = [(i, v) for i, v in enumerate(primary_vals) if isinstance(v, (int, float))]
    if finite_pairs:
        tot = sum(v for _, v in finite_pairs)
        peak_idx, peak_val = max(finite_pairs, key=lambda iv: iv[1])
        components.append({
            "version": 1,
            "type": "metric_summary",
            "title": f"Measured Summary — {series[0]['name']}",
            "data": {
                "title": f"Measured Summary — {target_path.name}{src_sheet}",
                "metrics": [
                    {"label": f"Total {series[0]['name']}", "value": round(tot, 2), "basis": "measured", "note": f"Across {len(finite_pairs)} valid rows"},
                    {"label": "Average", "value": round(tot / len(finite_pairs), 2), "basis": "measured"},
                    {"label": "Peak Item", "value": labels[peak_idx], "unit": str(round(peak_val, 2)), "percent": 100.0 if tot > 0 else 0.0, "basis": "measured"},
                ],
            },
        })
    return {"component": chart_comp, "components": components, "response_mode": ResponseMode.MIXED_RICH}


def _detect_structured_comparison(low: str) -> dict[str, Any] | None:
    """Comparison cards are generated at runtime by the AI + visualizer validator (zero canned presets)."""
    return None

def _extract_inline_math_expr(cmd: str) -> str:
    """Extract an explicit algebraic formula typed by the user (e.g. 'y = x^3 - 3*x', 'P(V) = n*R*T/V', 'a*cos(b*x) + c')."""
    m = re.search(
        r"(?:[A-Za-z_][A-Za-z0-9_]{0,15}\s*\(\s*[A-Za-z_][A-Za-z0-9_]{0,15}\s*\)|\b[A-Za-z_][A-Za-z0-9_]{0,3})\s*=\s*([A-Za-z0-9_.\s\+\-\*/\^\(\),]{2,100})",
        cmd,
        re.IGNORECASE,
    )
    if m:
        expr = m.group(1).strip(" .,;!?")
        expr = re.split(
            r"\s+(?:from|over|between|where|cleanly|briefly|trials?|on\s+(?:an?|the)\b|with\s+(?:sliders?|parameters?)|and\s+(?:explain|show|plot|[A-Za-z_]\w*\s*=))\b",
            expr,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip()
        if expr and not re.fullmatch(r"-?\d+(?:\.\d+)?", expr) and re.search(r"[\^*/\+\-\(]|[A-Za-z]", expr):
            if not _PROSE_AFTER_NUM_RE.match(expr) and not re.search(r"\b(?:cleanly|briefly|appropriate|support|domain|trials?)\b", expr, re.I):
                return expr

    m_op = re.search(
        r"\b(?:for|of|plot|graph)\s+([A-Za-z0-9_.\(\)]+(?:\s*[\+\-\*/\^]\s*[A-Za-z0-9_.\(\)\s\+\-\*/\^]+)+)",
        cmd,
        re.IGNORECASE,
    )
    if m_op:
        cand = re.split(
            r"\s+(?:from|over|between|with\s+(?:sliders?|parameters?)|and\s+(?:explain|show|cos\(|sin\())\b",
            m_op.group(1).strip(" .,;!?"),
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip()
        if any(op in cand for op in ("+", "-", "*", "/", "^")):
            return cand

    m_fn = re.search(
        r"(?<![A-Za-z0-9_*/\^+\-])((?:\d+(?:\.\d+)?\s*\*\s*)?(?:sin|cos|tan|asin|acos|atan|sinh|cosh|tanh|exp|log|ln|sqrt|abs|sinc|normpdf)\s*\([^()]{1,60}\))",
        cmd,
        re.IGNORECASE,
    )
    if m_fn:
        return m_fn.group(1).strip()
    return ""


def _extract_explicit_domain(cmd: str) -> tuple[float, float] | None:
    """Parse explicit numeric range 'from A to B' when user supplied bounds."""
    m = re.search(
        r"(?:from|between|on|over)\s+(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s+(?:to|and)\s+(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)",
        cmd,
        re.IGNORECASE,
    )
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
        if hi > lo:
            return lo, hi
    return None


def _extract_explicit_multi_exprs(cmd: str) -> list[str]:
    """Extract multiple explicit formulas like 'Plot sin(x) and cos(x)' or 'f(x)=x^2, g(x)=x^3'."""
    parts = re.split(r"\s*(?:\band\b|,|;)\s*", cmd)
    found: list[str] = []
    fn_re = re.compile(
        r"\b((?:\d+(?:\.\d+)?\s*\*\s*)?(?:sin|cos|tan|asin|acos|atan|sinh|cosh|tanh|exp|log|ln|sqrt|abs|sinc|normpdf)\s*\([^()]+\)(?:\s*[\+\-\*/\^]\s*[A-Za-z0-9_.\(\)\s\+\-\*/\^]+)?)",
        re.IGNORECASE,
    )
    for part in parts:
        cleaned_p = re.sub(r"\s+(?:from|over|between)\s+-?\d+(?:\.\d+)?\s+(?:to|and)\s+-?\d+(?:\.\d+)?.*$", "", part, flags=re.IGNORECASE).strip()
        rhs = _extract_inline_math_expr(cleaned_p)
        if rhs and rhs not in found:
            found.append(rhs)
            continue
        for m in fn_re.finditer(cleaned_p):
            cand = m.group(1).strip(" .,;!?")
            if cand and cand not in found:
                found.append(cand)
    return found


def _build_interactive_math_widget(cmd: str, low: str, eff_low: str) -> dict[str, Any] | None:
    """
    Deterministic extractor ONLY when the user explicitly supplies an algebraic expression/formula.
    Conceptual requests ('parabola', 'exponential', 'ideal gas law', 'normal distribution') return None
    so genuine AI-directed runtime generation designs the model from first principles.
    """
    from core.canvas_schema import _SAFE_CONSTS, _SAFE_FUNCS, SafeMathExpression

    inline_expr = _extract_inline_math_expr(cmd)
    if not inline_expr:
        return None

    m_lhs = re.search(
        r"([A-Za-z_][A-Za-z0-9_]{0,15})\s*\(\s*([A-Za-z_][A-Za-z0-9_]{0,15})\s*\)\s*=",
        cmd,
    )
    indep_var = m_lhs.group(2) if m_lhs else "x"
    dep_label = m_lhs.group(1) if m_lhs else "y"
    norm_expr = inline_expr.replace("ln(", "log(").replace("e^x", "exp(x)")
    tokens = re.findall(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\b", norm_expr)
    known = _SAFE_FUNCS.keys() | _SAFE_CONSTS.keys() | {indep_var}
    free_syms = [t for idx, t in enumerate(tokens) if t not in known and t not in tokens[:idx] and len(t) <= 6][:6]

    dom = _extract_explicit_domain(cmd) or (
        (0.1, 10.0) if ("log(" in norm_expr or "sqrt(" in norm_expr) else (-6.283185, 6.283185)
    )

    if free_syms:
        try:
            SafeMathExpression(norm_expr, extra_vars=set(free_syms), variable=indep_var)
            ps = [
                {"id": s, "label": f"Parameter {s}", "default": 1.0 if s != "c" else 0.0, "min": -5.0, "max": 5.0, "step": 0.1}
                for s in free_syms
            ]
            is_q = indep_var == "x" and {"a", "b", "c"}.issubset(set(free_syms)) and ("x^2" in norm_expr.replace(" ", "") or "x**2" in norm_expr.replace(" ", ""))
            return {
                "component": {
                    "version": 1,
                    "type": "interactive_widget",
                    "title": f"Interactive Explorer: {inline_expr}",
                    "data": {
                        "widget_type": "function_explorer",
                        "template": "function_explorer",
                        "title": f"Interactive Explorer: {inline_expr}",
                        "variable": indep_var,
                        "expression": norm_expr,
                        "expressions": [{"expr": norm_expr, "label": f"{dep_label} = {inline_expr}"}],
                        "domain": {"min": dom[0], "max": dom[1]},
                        "x_label": indep_var,
                        "y_label": dep_label,
                        "sample_count": 240,
                        "analysis": "quadratic" if is_q else "general",
                        "parameters": ps,
                        "params": {p["id"]: p["default"] for p in ps},
                        "source_mode": "deterministic_expression",
                    },
                },
                "response_mode": ResponseMode.INTERACTIVE_EXPLANATION,
            }
        except Exception:
            return None

    try:
        SafeMathExpression(norm_expr, variable=indep_var)
        wrapped = f"A * ({norm_expr}) + c"
        ps = [
            {"id": "A", "label": "Scale Factor (A)", "default": 1.0, "min": -4.0, "max": 4.0, "step": 0.1},
            {"id": "c", "label": "Vertical Offset (c)", "default": 0.0, "min": -8.0, "max": 8.0, "step": 0.2},
        ]
        if "^3" in norm_expr or "^2" in norm_expr or "exp(" in norm_expr:
            if _extract_explicit_domain(cmd) is None:
                dom = (-6.0, 6.0)
        return {
            "component": {
                "version": 1,
                "type": "interactive_widget",
                "title": f"Interactive Graph: {inline_expr}",
                "data": {
                    "widget_type": "function_explorer",
                    "template": "function_explorer",
                    "title": f"Interactive Graph: {inline_expr}",
                    "variable": indep_var,
                    "expression": wrapped,
                    "expressions": [{"expr": wrapped, "label": f"{dep_label} = A·({inline_expr}) + c"}],
                    "domain": {"min": dom[0], "max": dom[1]},
                    "x_label": indep_var,
                    "y_label": dep_label,
                    "sample_count": 240,
                    "analysis": "general",
                    "parameters": ps,
                    "params": {p["id"]: p["default"] for p in ps},
                    "source_mode": "deterministic_expression",
                },
            },
            "response_mode": ResponseMode.INTERACTIVE_EXPLANATION,
        }
    except Exception:
        return None


def detect_canvas_request(
    command: str,
    resolved_topic: str = "",
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """
    Detect strictly deterministic offline visual utilities:
    - Local attached images & CSV/XLSX spreadsheet charts
    - Fourier series harmonic convergence mathematical utility
    - Explicit mathematical formula(s) / inline numeric pairs supplied verbatim in prompt

    Conceptual visualizations (parabola, normal distribution, exponential, ideal gas law,
    BST/heap/pipeline diagrams, sorting flowcharts, comparison cards, calculators) return None
    so Orchestrator delegates them to genuine AI-directed runtime generation.
    """
    from core.canvas_schema import SafeMathExpression, compute_fourier_series

    cmd = (command or "").strip()
    low = cmd.lower()
    topic_low = (resolved_topic or "").lower()
    eff_low = f"{low} {topic_low}".strip()

    # Negative guard: educational coding questions OR negated/document-solving requests without explicit visual cues
    _explicit_canvas_word = re.search(
        r"\b(?:plot|graph|chart|diagram|flowchart|interactive(?:ly)?|sliders?|widget|explorer|visuali[sz](?:e|ation)|illustrate|draw)\b",
        low,
    )
    if (
        (_CODE_REQ_RE.search(low) or _EDU_CODING_QA_RE.search(low))
        and (_CODE_ONLY_LEAD_RE.search(_strip_polite_openers(cmd)) or not _explicit_canvas_word)
        and not _NO_CODE_RE.search(low)
    ):
        if not re.search(r"\b(?:and\s+(?:also\s+)?(?:plot|render|show\s+(?:the\s+)?graph)|in\s+(?:the\s+)?chat|visual\s+graph|using\s+equations\s+and\s+graphs)\b", low):
            return None

    # 0. Attached Local Images & Spreadsheets (strictly offline, exact values)
    img_req = _extract_local_image_gallery(attachments, low)
    if img_req is not None:
        return img_req
    sheet_req = _build_chart_from_spreadsheet_attachment(attachments, low)
    if sheet_req is not None:
        return sheet_req

    # Keep adaptive study/quiz/flashcard/comparison/diagram/flowchart generation routed to runtime AI synthesis
    if re.search(r"\b(?:quiz|mcq|test\s+me|practice\s+questions?|multiple\s+choice|flash\s*cards?|study\s+cards?|revision\s+cards?)\b", low):
        return None

    # 1. Explicit Data Charts & Flowcharts MUST take precedence over mathematical expression plotting
    explicit_chart_type, explicit_chart_family = _detect_explicit_chart_type(cmd)
    if explicit_chart_type == "flowchart":
        return None
    inline_dataset = _extract_inline_dataset(cmd)
    def _clean_chart_title(raw_cmd: str) -> str:
        t = re.sub(r"\s*:\s*.*$", "", (raw_cmd or "").strip())
        t = re.sub(
            r"^(?:create|make|draw|plot|show|generate|build|visualize)\s+(?:me\s+)?(?:a|an|the)?\s*(?:bar|line|pie|donut|scatter|histogram|data)?\s*(?:chart|graph|plot)?\s*(?:of|for|comparing|showing|with)?\s*",
            "",
            t,
            flags=re.IGNORECASE,
        ).strip()
        t = re.sub(r"\s+[A-Za-z0-9_]+\s*=.*$", "", t).strip(" ,.;:")
        return (t[:1].upper() + t[1:])[:84] if t else (_extract_subject_from_turn(raw_cmd) or "Data Visualization")[:84]

    if explicit_chart_type in ("bar_chart", "line_chart", "pie_chart", "donut_chart", "scatter_plot", "histogram"):
        if inline_dataset:
            req_lu = _extract_required_labels_and_units(cmd, inline_dataset)
            subj = _clean_chart_title(cmd)
            if explicit_chart_type == "scatter_plot" and inline_dataset.get("points"):
                series_payload = [{"name": subj[:48], "values": inline_dataset["points"]}]
                labels_payload = []
            elif inline_dataset.get("labels") and inline_dataset.get("values"):
                labels_payload = inline_dataset["labels"]
                series_payload = inline_dataset.get("series") or [{"name": req_lu.get("y_label") or inline_dataset.get("y_label") or "Values", "values": inline_dataset["values"]}]
            else:
                return None
            return {
                "component": {
                    "version": 1,
                    "type": explicit_chart_type,
                    "title": subj[:100],
                    "data": {
                        "title": subj[:100],
                        "labels": labels_payload,
                        "series": series_payload,
                        "x_label": req_lu.get("x_label") or inline_dataset.get("x_label") or "",
                        "y_label": req_lu.get("y_label") or inline_dataset.get("y_label") or "",
                        "unit": req_lu.get("unit") or inline_dataset.get("unit") or "",
                        "illustrative": False,
                        "source_note": "Exact values supplied by user",
                    },
                },
                "response_mode": ResponseMode.MIXED_RICH if re.search(r"\b(?:explain|understand|analyze|compare|summary)\b", low) else ResponseMode.CHART_EXPLANATION,
            }
        # Explicit data chart without inline numbers goes to AI synthesis / offline limitation handling (never math_graph)
        return None

    # Generic graph/chart with user-supplied categorical or scatter dataset (never route into math_graph)
    if inline_dataset and re.search(r"\b(?:plots?|graphs?|charts?|visuali[sz]e|draw|show)\b", low) and not _has_explicit_math_formula(cmd):
        req_lu = _extract_required_labels_and_units(cmd, inline_dataset)
        subj = _clean_chart_title(cmd)
        if inline_dataset.get("points"):
            return {
                "component": {
                    "version": 1,
                    "type": "scatter_plot",
                    "title": subj[:100],
                    "data": {
                        "title": subj[:100],
                        "labels": [],
                        "series": [{"name": subj[:48], "values": inline_dataset["points"]}],
                        "x_label": req_lu.get("x_label") or "x",
                        "y_label": req_lu.get("y_label") or "y",
                        "unit": req_lu.get("unit") or "",
                        "source_note": "Exact values supplied by user",
                    },
                },
                "response_mode": ResponseMode.CHART_EXPLANATION,
            }
        if inline_dataset.get("labels") and inline_dataset.get("values"):
            inferred_type = (
                "line_chart"
                if re.search(r"\b(?:over\s+time|years?|months?|quarters?|quarterly|annual|trend)\b", low)
                else "bar_chart"
            )
            return {
                "component": {
                    "version": 1,
                    "type": inferred_type,
                    "title": subj[:100],
                    "data": {
                        "title": subj[:100],
                        "labels": inline_dataset["labels"],
                        "series": [{"name": req_lu.get("y_label") or "Values", "values": inline_dataset["values"]}],
                        "x_label": req_lu.get("x_label") or "",
                        "y_label": req_lu.get("y_label") or "",
                        "unit": req_lu.get("unit") or inline_dataset.get("unit") or "",
                        "source_note": "Exact values supplied by user",
                    },
                },
                "response_mode": ResponseMode.CHART_EXPLANATION,
            }

    # 1b. Explicit Interactive Inline Formula OR Explicit Fourier Harmonic Utility
    is_interactive_req = any(
        w in low for w in ("interactive", "slider", "sliders", "adjust", "explorer", "live", "tune", "widget", "manipulate")
    )
    has_fourier_series_cue = bool(
        re.search(r"\b(?:fourier\s+series|square\s+wave|sawtooth|triangle\s+wave|pulse\s+wave|harmonics|gibbs)\b", eff_low)
    )
    if has_fourier_series_cue and is_interactive_req:
        wf = "sawtooth" if "sawtooth" in eff_low else ("triangle" if "triangle" in eff_low else ("pulse" if "pulse" in eff_low else "square"))
        m_harm = re.search(r"\b(\d{1,2})\s+harmonics?\b", eff_low)
        m_freq = re.search(r"\bfreq(?:uency)?\s*=?\s*(\d+(?:\.\d+)?)\b", eff_low)
        harm_v = max(1, min(15, int(m_harm.group(1)))) if m_harm else 5
        freq_v = max(0.1, min(10.0, float(m_freq.group(1)))) if m_freq else 1.0
        return {
            "component": {
                "version": 1,
                "type": "interactive_demo",
                "title": "Interactive Fourier Series Explorer",
                "data": {
                    "template": "fourier_explorer",
                    "params": {"waveform": wf, "harmonics": harm_v, "frequency": freq_v, "amplitude": 1.0},
                },
            },
            "response_mode": ResponseMode.INTERACTIVE_EXPLANATION,
        }
    if is_interactive_req:
        math_widget = _build_interactive_math_widget(cmd, low, eff_low)
        if math_widget is not None:
            return math_widget

    # 1c. Reusable Mathematical Fourier Series Convergence Utility
    has_visual_cue = bool(
        re.search(r"\b(?:plots?|plotting|graphs?|curves?|waveforms?|harmonics|visuali[sz]e|draw|render|show\s+it|example\s+graph)\b", low)
    )
    if has_fourier_series_cue and has_visual_cue:
        wf = "sawtooth" if "sawtooth" in eff_low else ("triangle" if "triangle" in eff_low else ("pulse" if "pulse" in eff_low else "square"))
        m_harm = re.search(r"\b(\d{1,2})\s+harmonics?\b", eff_low)
        m_freq = re.search(r"\bfreq(?:uency)?\s*=?\s*(\d+(?:\.\d+)?)\b", eff_low)
        harm_v = max(1, min(15, int(m_harm.group(1)))) if m_harm else 7
        freq_v = max(0.1, min(10.0, float(m_freq.group(1)))) if m_freq else 1.0
        fourier_data = compute_fourier_series(
            waveform=wf,
            harmonics=harm_v,
            frequency=freq_v,
            amplitude=1.0,
            x_min=-3.141593,
            x_max=3.141593,
            samples=360,
        )
        return {
            "component": {
                "version": 1,
                "type": "math_graph",
                "title": fourier_data["title"],
                "data": fourier_data,
            },
            "response_mode": ResponseMode.MIXED_RICH if re.search(r"\b(?:explain|understand|equation|concept)\b", low) else ResponseMode.CHART_EXPLANATION,
        }

    # 2. Explicit Mathematical Expression Plotting Utility (ONLY when verbatim formula(s) are supplied)
    is_plot_req = bool(
        re.search(r"\b(?:plots?|plotting|graphs?|curves?|visuali[sz]e|draw)\b", low)
        and not _EMPIRICAL_DATA_CUE_RE.search(low)
        and not re.search(r"\b(?:charts?|diagrams?|flowcharts?)\b", low)
    )
    if is_plot_req and not is_interactive_req and _has_explicit_math_formula(cmd):
        m_lhs = re.search(
            r"([A-Za-z_][A-Za-z0-9_]{0,15})\s*\(\s*([A-Za-z_][A-Za-z0-9_]{0,15})\s*\)\s*=",
            cmd,
        )
        indep_var = m_lhs.group(2) if m_lhs else "x"
        dep_lbl = m_lhs.group(1) if m_lhs else "y"
        dom = _extract_explicit_domain(cmd)
        expr_candidates = _extract_explicit_multi_exprs(cmd)
        exprs: list[dict[str, str]] = []
        for raw_e in expr_candidates[:4]:
            norm_e = raw_e.replace("ln(", "log(").replace("e^x", "exp(x)")
            if not re.search(rf"\b{re.escape(indep_var)}\b", norm_e) and not re.search(r"[a-zA-Z]", norm_e):
                continue
            try:
                SafeMathExpression(norm_e, variable=indep_var)
                exprs.append({"expr": norm_e, "label": raw_e})
            except Exception:
                continue

        if exprs:
            joined_e = " ".join(it["expr"] for it in exprs)
            is_discrete_expr = bool(
                (indep_var in ("n", "k") or re.search(r"\b(?:discrete|sequence|pmf)\b", low))
                and not re.search(r"\bcontinuous\b", low)
            )
            if dom:
                x_min, x_max = dom
            elif is_discrete_expr:
                x_min, x_max = (1.0, 20.0) if (f"/{indep_var}" in joined_e.replace(" ", "") or "log(" in joined_e) else (0.0, 15.0)
            else:
                x_min, x_max = (-6.283185, 6.283185)
                if "log(" in joined_e or "sqrt(" in joined_e:
                    x_min, x_max = 0.05, 10.0
                elif "^3" in joined_e or "^2" in joined_e or "exp(" in joined_e:
                    x_min, x_max = -4.0, 4.0
            title = f"Plot of {', '.join(it['label'] for it in exprs)}"
            return {
                "component": {
                    "version": 1,
                    "type": "math_graph",
                    "title": title,
                    "data": {
                        "title": title,
                        "variable": indep_var,
                        "expressions": exprs,
                        "x_min": x_min,
                        "x_max": x_max,
                        "samples": 360,
                        "discrete": is_discrete_expr,
                        "x_label": indep_var,
                        "y_label": dep_lbl,
                        "source_mode": "deterministic_expression",
                    },
                },
                "response_mode": ResponseMode.CHART_EXPLANATION,
            }

    return None


def extract_formatting_preference(raw: str) -> str:
    """Extract explicit response-formatting requirements without misinterpreting them as document sections."""
    s = (raw or "").strip()
    if not s:
        return ""
    patterns = [
        re.compile(
            r"(?:the\s+)?format\s+(?:will\s+be|should\s+be|must\s+be|is|:)\s*([^\n.?!]+?)"
            r"(?=\s*(?:\bsolve\s+(?:till|until|all|only|from)\b|\bfor\s+(?:tutorial|chapter|section)\b|[.?!]|$))",
            re.IGNORECASE,
        ),
        re.compile(
            r"(?:using|in|follow)\s+(?:the\s+|this\s+)?(?:following\s+)?format\s*:?\s*([^\n.?!]+)",
            re.IGNORECASE,
        ),
    ]
    for pat in patterns:
        m = pat.search(s)
        if m:
            cand = m.group(1).strip(" .,:;-")
            if len(cand) >= 4:
                return cand[:260]
    if re.search(r"\b(?:show\s+all\s+(?:the\s+)?(?:solving\s+)?steps|step[\s\-]?by[\s\-]?step)\b", s, re.IGNORECASE):
        return "Show complete step-by-step working"
    return ""


def is_document_followup(
    command: str,
    prior_doc: dict[str, Any] | None,
    has_attachments: bool = False,
) -> bool:
    """
    True ONLY when the user explicitly refers back to a previously attached document/task
    (or modifies its coverage/formatting/continuation), and NEVER on unrelated new educational topics.
    """
    if has_attachments:
        return bool(prior_doc and prior_doc.get("attachments"))
    if not prior_doc or not prior_doc.get("attachments"):
        return False
    cmd = (command or "").strip()
    if not cmd:
        return False
    low = cmd.lower()

    # Explicit document/attachment/continuation references
    explicit_doc_ref = bool(
        re.search(
            r"\b(?:attached|uploaded|this\s+(?:pdf|file|document|doc|sheet|tutorial|worksheet)|"
            r"that\s+(?:pdf|file|document|doc|sheet|tutorial|worksheet)|"
            r"the\s+(?:pdf|file|document|doc|sheet|tutorial|worksheet|rest\s+of\s+(?:the\s+)?(?:questions?|items?))|"
            r"remaining\s+(?:questions?|items?|problems?)|continue\s+(?:solving|missing|from)|"
            r"same\s+(?:format|document|file|pdf)|visible\s+part|partially\s+visible|readable\s+part)\b",
            low,
        )
    )
    if explicit_doc_ref:
        return True

    # Explicit section/question numbers matching the prior document task (e.g., "now solve question 5", "what about tutorial 7?")
    if re.search(r"\b(?:tutorial|chapter|worksheet|lab)\s*[:#]?\s*\d+\b", low) or re.search(
        r"\b(?:question|problem|exercise|q)\s*#?\s*\d+\b", low
    ):
        return True

    return False


# ── Unified Authoritative TaskContract Builder ────────────────────────────────

def build_task_contract(
    command: str,
    context_text: str = "",
    attachments: list[dict[str, Any]] | None = None,
    inference_manager: Any = None,
    requested_mode: str = "auto",
    context_bundle: dict[str, Any] | None = None,
) -> TaskContract:
    """
    Build the authoritative TaskContract before tool selection or execution.
    Uses clause-level modality & negation analysis + deterministic extraction first
    (0 extra LLM overhead for clear requests), invoking at most one compact semantic-planning
    pass ONLY when requests are genuinely ambiguous or conflicting.
    """
    raw = (command or "").strip()
    sem = analyze_command_semantics(raw, has_attachments=bool(attachments))
    cmd = sem["normalized"]
    cmd_l = cmd.lower()
    aff = sem["affirmative_text"]
    aff_l = aff.lower()
    exclusions = list(sem["exclusions"])
    excl_set = set(exclusions)

    prior_doc = (context_bundle or {}).get("prior_document_context") if isinstance(context_bundle, dict) else None
    is_doc_fu = is_document_followup(raw, prior_doc, has_attachments=bool(attachments))
    eff_attachments = list(attachments or [])
    if not eff_attachments and is_doc_fu and isinstance(prior_doc, dict):
        eff_attachments = [
            {"name": a.get("name", ""), "path": a.get("path", "")}
            for a in (prior_doc.get("attachments") or [])
            if isinstance(a, dict) and a.get("path")
        ]

    has_att = bool(eff_attachments)
    if has_att and sem["action_mode"] != "analytical":
        sem = analyze_command_semantics(raw, has_attachments=True)

    mode_hint = str(requested_mode or "auto").strip().lower()
    if mode_hint not in ("auto", "quick", "explain", "create", "operate"):
        mode_hint = "auto"
    entities = extract_named_entities(raw)
    sig = _assess_routing_signals(raw, sem, has_attachments=has_att, mode_hint=mode_hint)
    op_details = _extract_operation_details(raw, sem, sig, entities)
    literal_payloads = list(sem.get("literal_payloads") or [])
    protected_spans = list(sem.get("protected_spans") or [])
    decision = classify_intent(raw, has_attachments=has_att)
    resolved_topic = resolve_contextual_topic(raw, context_text, attachments=eff_attachments, context_bundle=context_bundle)
    deliverables, code_requested, clean_topic, code_only_visual = classify_deliverables(raw, resolved_topic, attachments=eff_attachments)
    if "source_code" in excl_set:
        code_requested = False

    # Preserve prior equation/parameters on anaphoric follow-ups when current turn lacks an explicit formula
    if resolved_topic and context_bundle and not (sig["has_comm"] or sig["has_domain_nav"] or sig["has_file_op"] or sig["has_app_control"]):
        anchors = list(context_bundle.get("structured_anchors") or [])
        for anc in reversed(anchors):
            if anc.get("is_bad"):
                continue
            eqs = anc.get("equations") or []
            if eqs:
                for d in deliverables:
                    if d.type in VISUAL_DELIVERABLE_TYPES and not d.equation_or_dataset:
                        d.equation_or_dataset = str(eqs[0])
                        break
                break

    # 1. Deterministic Time / Math / SysInfo / App Open
    if decision.kind == "deterministic_time":
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.INFORMATION_RETRIEVAL,
            response_mode=ResponseMode.SHORT_ANSWER,
            objective="Return current local date/time",
            subject="current time and date",
            requested_action="retrieve_time",
            action_mode="conversational",
            entities=entities,
            exclusions=exclusions,
            required_outcomes=[OutcomeRequirement("time_read", "Return current system time/date")],
            fast_path={"kind": "deterministic_time", **decision.payload},
        )
        ctr.validate()
        return ctr
    if decision.kind == "deterministic_math":
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.MATHEMATICAL_COMPUTATION,
            response_mode=ResponseMode.SHORT_ANSWER if mode_hint == "quick" else ResponseMode.MATH_SOLUTION,
            objective=f"Compute expression: {decision.payload.get('expression')}",
            subject=str(decision.payload.get("expression") or "arithmetic"),
            requested_action="evaluate_math",
            action_mode="analytical",
            entities=entities,
            exclusions=exclusions,
            constraints={"requested_mode": mode_hint, "concise_quick_mode": mode_hint == "quick"},
            required_outcomes=[OutcomeRequirement("math_eval", "Evaluate arithmetic accurately")],
            fast_path={"kind": "deterministic_math", **decision.payload},
        )
        ctr.validate()
        return ctr
    if decision.kind == "deterministic_sysinfo":
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.INFORMATION_RETRIEVAL,
            response_mode=ResponseMode.SHORT_ANSWER,
            objective="Inspect local system and hardware telemetry",
            subject="system diagnostics",
            requested_action="inspect_system",
            action_mode="analytical",
            exclusions=exclusions,
            allowed_tools=["system_info"],
            forbidden_tools=["content_generator", "office_suite"],
            required_outcomes=[OutcomeRequirement("sysinfo", "Read local system info")],
            fast_path={"kind": "deterministic_sysinfo", **decision.payload},
        )
        ctr.validate()
        return ctr
    if decision.kind == "deterministic_app":
        app_name = decision.payload["app_name"]
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.DESKTOP_OPERATION,
            response_mode=ResponseMode.ACTION_RESULT,
            objective=f"Open application: {app_name}",
            subject=app_name,
            requested_action="open_application",
            action_mode="executable",
            application=app_name,
            entities=entities,
            exclusions=exclusions,
            constraints={"use_requested_application": True},
            allowed_tools=["desktop_automation"],
            forbidden_tools=["content_generator", "office_suite", "code_runner"],
            required_outcomes=[OutcomeRequirement("app_open", f"Application '{app_name}' opened & verified")],
            plan_steps=[
                PlanStepContract(1, f"Launch or focus {app_name}", tool="desktop_automation", purpose="Open target application", expected_result=f"{app_name} window or process active", required_params=["action", "app_name"]),
            ],
            fast_path={"kind": "deterministic_app", **decision.payload},
        )
        ctr.validate()
        return ctr
    if decision.kind == "deterministic_navigate":
        url_t = decision.payload["url"]
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.BROWSER_OPERATION,
            response_mode=ResponseMode.ACTION_RESULT,
            objective=f"Navigate browser to {url_t}",
            subject=url_t,
            target_resource=url_t,
            service=url_t,
            requested_action="navigate",
            action_mode="executable",
            entities=entities,
            protected_spans=protected_spans,
            exclusions=exclusions,
            allowed_tools=["browser_control"],
            forbidden_tools=["desktop_automation", "content_generator", "office_suite", "code_runner", "file_manager", "system_info", "visualizer"],
            required_outcomes=[OutcomeRequirement("site_loaded", f"Target page '{url_t}' loaded and verified")],
            plan_steps=[
                PlanStepContract(1, f"Navigate to {url_t}", tool="browser_control", purpose="Load target URL", expected_result=f"{url_t} loaded cleanly", required_params=["action", "url"]),
            ],
            fast_path={"kind": "deterministic_navigate", **decision.payload},
            authorization_required=True,
        )
        ctr.validate()
        return ctr
    if decision.kind == "deterministic_desktop_action":
        act = decision.payload["action"]
        app_n = str(decision.payload.get("app_name") or "")
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.DESKTOP_OPERATION,
            response_mode=ResponseMode.ACTION_RESULT,
            objective=raw,
            subject=app_n or "desktop windows",
            application=app_n,
            requested_action=act,
            action_mode="executable",
            entities=entities,
            exclusions=exclusions,
            allowed_tools=["desktop_automation"],
            forbidden_tools=["browser_control", "content_generator", "office_suite", "code_runner", "file_manager", "system_info", "visualizer"],
            required_outcomes=[OutcomeRequirement("desktop_action_verified", f"Desktop action '{act}' verified")],
            fast_path={"kind": "deterministic_desktop_action", **decision.payload},
            authorization_required=True,
        )
        ctr.validate()
        return ctr
    if decision.kind == "deterministic_file_action":
        op_f = decision.payload["operation"]
        tgt_f = str(decision.payload.get("filename") or decision.payload.get("directory") or "")
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.FILE_MANAGEMENT,
            response_mode=ResponseMode.ACTION_RESULT,
            objective=raw,
            subject=tgt_f or "local files",
            requested_action=op_f,
            action_mode="executable",
            entities=entities,
            protected_spans=protected_spans,
            exclusions=exclusions,
            allowed_tools=["file_manager"],
            forbidden_tools=["browser_control", "desktop_automation", "content_generator", "office_suite", "code_runner", "system_info", "visualizer"],
            required_outcomes=[OutcomeRequirement("file_op", f"File operation '{op_f}' verified")],
            fast_path={"kind": "deterministic_file_action", **decision.payload},
            authorization_required=True,
        )
        ctr.validate()
        return ctr
    if decision.kind == "deterministic_code_run":
        lang_c = decision.payload["language"]
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.CODE_EXECUTION,
            response_mode=ResponseMode.PROGRAMMING,
            objective=f"Execute {lang_c} snippet in sandboxed code_runner",
            subject=f"{lang_c} sandbox execution",
            requested_action="execute_code",
            action_mode="executable",
            code_requested=True,
            allowed_tools=["code_runner"],
            forbidden_tools=["browser_control", "desktop_automation", "content_generator", "office_suite", "file_manager", "system_info", "visualizer"],
            required_outcomes=[OutcomeRequirement("code_ran", "Code compiled and ran cleanly in sandbox")],
            fast_path={"kind": "deterministic_code_run", **decision.payload},
            authorization_required=True,
        )
        ctr.validate()
        return ctr

    # 1b. Anaphoric Follow-Up Fast Resolvers ("plot its derivative", "export that as a PDF", "modify slide 3")
    if isinstance(context_bundle, dict) and aff_l:
        # Plot derivative of previous equation / function
        if re.search(r"\b(?:plot|graph|draw|show|visuali[sz]e)\b.*\b(?:its|the|that)\s+derivative\b|\bderivative\s+of\s+(?:that|it|the\s+(?:above|previous|prior)\s+(?:function|curve|equation|plot|graph))\b", cmd_l):
            prior_expr = ""
            prior_var = "x"
            for anc in reversed(list(context_bundle.get("structured_anchors") or [])):
                for eq in (anc.get("equations") or []):
                    eq_s = re.sub(r"[$`.\s]+$", "", str(eq or "")).strip()
                    if eq_s and not eq_s.startswith("template:"):
                        eq_rhs = re.sub(r"^\s*(?:[A-Za-z_][A-Za-z0-9_]*\s*(?:\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\))?)\s*=\s*", "", eq_s).strip()
                        eq_rhs = re.sub(r"[$`.\s]+$", "", eq_rhs).strip()
                        m_var = re.search(r"\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)\s*=", eq_s)
                        if m_var:
                            prior_var = m_var.group(1)
                        prior_expr = eq_rhs or eq_s
                        break
                if prior_expr:
                    break
            if prior_expr:
                try:
                    from core.canvas_schema import differentiate_math_expr
                    deriv_expr = differentiate_math_expr(prior_expr, variable=prior_var)
                    comp_deriv = {
                        "version": 1,
                        "type": "math_graph",
                        "title": f"Function & Derivative: f({prior_var}) = {prior_expr}",
                        "data": {
                            "title": f"Function & Derivative: f({prior_var}) = {prior_expr}",
                            "variable": prior_var,
                            "expressions": [
                                {"expr": prior_expr, "label": f"f({prior_var}) = {prior_expr}"},
                                {"expr": deriv_expr, "label": f"f'({prior_var}) = {deriv_expr}"},
                            ],
                            "x_min": -6.0,
                            "x_max": 6.0,
                            "samples": 360,
                            "discrete": False,
                            "x_label": prior_var,
                            "y_label": "y",
                            "source_mode": "deterministic_derivative",
                        },
                    }
                    ctr = TaskContract(
                        raw_command=raw,
                        normalized_command=cmd,
                        intent=IntentCategory.VISUALIZATION,
                        response_mode=ResponseMode.MATH_SOLUTION,
                        objective=f"Plot f({prior_var}) = {prior_expr} and its derivative f'({prior_var}) = {deriv_expr}",
                        topic=f"Derivative of {prior_expr}",
                        subject=f"Derivative of {prior_expr}",
                        requested_action="visualize_derivative",
                        action_mode="analytical",
                        deliverables=[DeliverableSpec(type=DeliverableType.MATHEMATICAL_GRAPH, required=True, equation_or_dataset=deriv_expr, detail="Original curve and symbolic/numeric derivative")],
                        allowed_tools=["visualizer"],
                        forbidden_tools=["office_suite", "desktop_automation", "browser_control", "code_runner"],
                        required_outcomes=[OutcomeRequirement("visual_rendered", "Derivative math graph rendered cleanly in ARIA Canvas")],
                        canvas_hint={"component": comp_deriv, "response_mode": ResponseMode.MATH_SOLUTION},
                        visualization={"family": "continuous_function", "exact_component_type": "math_graph", "subject": f"Derivative of {prior_expr}", "equation_or_dataset": deriv_expr},
                        resolved_context_topic=prior_expr,
                        route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
                    )
                    ctr.validate()
                    return ctr
                except Exception:
                    pass

        # Export prior substantive assistant reply/visual directly as PDF / DOCX / PPTX
        m_exp = re.search(
            r"\b(?:export|save|convert|turn|put)\s+(?:that|this|it|the\s+(?:above|previous|last)\s+(?:answer|response|output|explanation|summary|notes|result))\s+(?:to|into|as)\s+(?:a\s+)?(?P<fmt>pdf|docx?|word(?:\s+document)?|pptx?|powerpoint|presentation)\b",
            aff_l,
        )
        prior_txt = str(context_bundle.get("latest_assistant_output") or "").strip()
        if m_exp and prior_txt and not sig["has_domain_nav"] and not sig["has_comm"]:
            fmt_raw = m_exp.group("fmt").lower()
            doc_ext = "pdf" if "pdf" in fmt_raw else ("pptx" if ("ppt" in fmt_raw or "powerpoint" in fmt_raw or "presentation" in fmt_raw) else "docx")
            prior_topic = str(context_bundle.get("latest_assistant_topic") or context_bundle.get("last_valid_topic") or "ARIA Export").strip()
            prior_comps = list(context_bundle.get("latest_assistant_components") or [])
            ctr = TaskContract(
                raw_command=raw,
                normalized_command=cmd,
                intent=IntentCategory.DOCUMENT_CREATION,
                response_mode=ResponseMode.ARTIFACT_RESULT,
                objective=f"Export previous response/content on '{prior_topic}' as verified {doc_ext.upper()} artifact",
                topic=prior_topic,
                subject=prior_topic,
                requested_action=f"export_{doc_ext}",
                action_mode="creative",
                deliverables=[DeliverableSpec(type=DeliverableType.DOCUMENT, required=True, detail=f"{doc_ext.upper()} export")],
                allowed_tools=["office_suite"],
                forbidden_tools=["browser_control", "desktop_automation", "code_runner"],
                required_outcomes=[OutcomeRequirement("file_verified", f"Exported {doc_ext.upper()} verified on disk")],
                fast_path={
                    "kind": "direct_export_prior",
                    "doc_type": doc_ext,
                    "topic": prior_topic,
                    "content": prior_txt,
                    "components": prior_comps,
                },
                resolved_context_topic=prior_topic,
                route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
            )
            ctr.validate()
            return ctr

        # Modify specific slide N on recent/named PPTX presentation
        m_mod_slide = re.search(r"\b(?:modify|edit|update|change|revise|replace)\s+slide\s+#?(?P<num>\d+)\b", aff_l)
        if m_mod_slide and not sig["has_domain_nav"] and not sig["has_comm"]:
            slide_num = int(m_mod_slide.group("num"))
            pptx_path = ""
            m_fname = re.search(r"([A-Za-z0-9_.\-/\\:]+\.pptx)\b", cmd, re.IGNORECASE)
            if m_fname:
                pptx_path = m_fname.group(1)
            if not pptx_path:
                for art in (context_bundle.get("referenced_artifacts") or []):
                    ap = str(art.get("path") or art.get("name") or "")
                    if ap.lower().endswith(".pptx"):
                        pptx_path = ap
                        break
            if pptx_path:
                ctr = TaskContract(
                    raw_command=raw,
                    normalized_command=cmd,
                    intent=IntentCategory.DOCUMENT_MODIFICATION,
                    response_mode=ResponseMode.ARTIFACT_RESULT,
                    objective=f"Modify slide {slide_num} in {Path(pptx_path).name}",
                    target_resource=pptx_path,
                    subject=f"Slide {slide_num} update",
                    requested_action="modify_pptx_slide",
                    action_mode="creative",
                    deliverables=[DeliverableSpec(type=DeliverableType.DOCUMENT, required=True, detail="Updated PPTX file")],
                    allowed_tools=["office_suite", "content_generator"],
                    forbidden_tools=["browser_control", "desktop_automation", "code_runner"],
                    required_outcomes=[OutcomeRequirement("file_verified", f"Updated {Path(pptx_path).name} verified on disk")],
                    fast_path={"kind": "modify_pptx_slide", "slide_number": slide_num, "pptx_path": pptx_path, "instruction": raw},
                    resolved_context_topic=Path(pptx_path).stem,
                    route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
                )
                ctr.validate()
                return ctr

    # 2. Media Playback & Combined Browser-Media Operations (only on affirmative non-explanatory clauses!)
    is_media_action = bool(
        aff_l
        and "open_browser" not in excl_set
        and re.search(r"\b(?:play|watch|stream|pause|resume|mute|unmute|search)\b", aff_l)
        and any(w in aff_l for w in ("youtube", "youtu.be", "spotify", "video", "music", "song", "podcast", "channel", "track"))
    )
    if is_media_action and not any(w in aff_l for w in ("word", ".docx", ".pdf", "spreadsheet", "powerpoint")):
        app = next((e.raw_text for e in entities if e.entity_type == "application"), "")
        svc = next((e.raw_text for e in entities if e.entity_type == "service"), "YouTube" if "youtube" in aff_l else "")
        channel_ent = next((e for e in entities if e.entity_type == "youtube_channel"), None)
        title_ent = next((e for e in entities if e.entity_type == "media_title"), None)
        action_verb = "pause" if re.search(r"\bpause\b", aff_l) else ("resume" if re.search(r"\bresume\b", aff_l) else ("search" if re.search(r"\bsearch\b", aff_l) and not re.search(r"\bplay\b", aff_l) else "play"))
        target_label = (channel_ent.raw_text if channel_ent else (title_ent.raw_text if title_ent else ""))

        outcomes: list[OutcomeRequirement] = []
        plan: list[PlanStepContract] = []
        step_i = 1
        if app:
            outcomes.append(OutcomeRequirement("app_open", f"{app} opened"))
            plan.append(PlanStepContract(step_i, f"Launch or activate {app}", tool="desktop_automation", purpose="Open user-requested browser", expected_result=f"{app} window active"))
            step_i += 1
        if svc:
            outcomes.append(OutcomeRequirement("site_loaded", f"{svc} loaded"))
            plan.append(PlanStepContract(step_i, f"Navigate to {svc}", tool="browser_control", purpose="Load target service", expected_result=f"{svc} page loaded"))
            step_i += 1
        if channel_ent:
            outcomes.append(OutcomeRequirement("channel_identified", f"Requested channel '{channel_ent.raw_text}' identified"))
            plan.append(PlanStepContract(step_i, f"Search exact channel name '{channel_ent.raw_text}'", tool="browser_control", purpose="Preserve exact entity during search", expected_result="Matching channel found"))
            step_i += 1
            outcomes.append(OutcomeRequirement("video_belongs_to_channel", f"Selected video belongs to '{channel_ent.raw_text}'"))
            plan.append(PlanStepContract(step_i, f"Select a video from channel '{channel_ent.raw_text}'", tool="browser_control", purpose="Ensure channel ownership matches entity", expected_result="Video page on matching channel"))
            step_i += 1
        if action_verb == "play":
            outcomes.append(OutcomeRequirement("media_playing", "Active video playback started & verified"))
            plan.append(PlanStepContract(step_i, "Start and verify active media playback", tool="browser_control", purpose="Verify HTML5 player unpaused & advancing", expected_result="currentTime advancing"))
        elif action_verb == "pause":
            outcomes.append(OutcomeRequirement("media_paused", "Media playback paused"))
            plan.append(PlanStepContract(step_i, "Pause active media playback", tool="browser_control", purpose="Pause active media element", expected_result="player paused"))

        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.MEDIA_PLAYBACK if action_verb in ("play", "pause", "resume") else IntentCategory.BROWSER_OPERATION,
            response_mode=ResponseMode.ACTION_RESULT,
            objective=(
                f"{action_verb.title()} a video from requested channel '{target_label}' on {svc or 'browser'}"
                if channel_ent else f"{action_verb.title()} requested media '{target_label or svc}' using {app or 'browser'}"
            ),
            subject=target_label or svc,
            requested_action=f"{action_verb}_media",
            action_mode="executable",
            application=app,
            service=svc,
            entities=entities,
            exclusions=exclusions,
            constraints={"use_requested_application": bool(app), "preserve_exact_entities": True, "action": action_verb, "target": target_label},
            allowed_tools=(["desktop_automation", "browser_control"] if app else ["browser_control"]),
            forbidden_tools=([] if app else ["desktop_automation"]) + ["content_generator", "office_suite", "code_runner", "file_manager"],
            required_outcomes=outcomes,
            plan_steps=plan,
            fast_path={"kind": "direct_media", "action": action_verb, "app": app, "service": svc, "channel": channel_ent.raw_text if channel_ent else "", "query": target_label},
        )
        ctr.validate()
        return ctr

    # 3. Document Creation & Modification (Direct pipeline; Create mode also catches implicit artifact briefs)
    doc_spec = detect_document_request(raw, has_attachments=has_att)
    if doc_spec is None and mode_hint == "create" and not has_att and aff_l and not sig["has_domain_nav"] and not sig["has_comm"] and not sig["has_exec"]:
        if re.search(r"\b(?:word(?:\s+doc(?:ument)?)?|\.docx|pdf|notes|report|essay|summary|brief|guide|proposal|article|whitepaper)\b", aff_l) and not re.search(r"\b(?:excel|spreadsheet|powerpoint|slides|presentation|\.xlsx|\.pptx)\b", aff_l):
            doc_spec = detect_document_request(f"create a {'pdf' if 'pdf' in aff_l else 'word document'} on {raw}", has_attachments=False)
    if doc_spec is not None:
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.DOCUMENT_MODIFICATION if doc_spec.edit_active_word else IntentCategory.DOCUMENT_CREATION,
            response_mode=ResponseMode.ARTIFACT_RESULT,
            objective=f"{'Edit active Word document' if doc_spec.edit_active_word else 'Create and verify'} {doc_spec.doc_type.upper()} document on '{doc_spec.topic}'",
            subject=doc_spec.topic,
            requested_action="modify_document" if doc_spec.edit_active_word else f"create_{doc_spec.doc_type}",
            action_mode="creative",
            application="Microsoft Word" if doc_spec.doc_type == "docx" and doc_spec.open_app else "",
            entities=entities,
            exclusions=exclusions,
            constraints={"requested_mode": mode_hint, "wants_visuals": bool(doc_spec.wants_visuals or "diagram" in aff_l or "chart" in aff_l or "graph" in aff_l)},
            deliverables=[DeliverableSpec(type=DeliverableType.DOCUMENT, required=True, detail=f"{doc_spec.doc_type.upper()} artifact")],
            allowed_tools=["content_generator", "office_suite", "desktop_automation"],
            forbidden_tools=["browser_control", "code_runner"],
            required_outcomes=[
                OutcomeRequirement("content_generated", "Structured content generated and validated"),
                OutcomeRequirement("file_verified", f"Verified {doc_spec.doc_type.upper()} output on disk"),
            ],
            fast_path={"kind": "direct_document", "spec": doc_spec},
        )
        ctr.validate()
        return ctr

    # 4. Explicit or Contextual Visualization / Interactive Widget / Diagram / Flowchart Deliverables
    #    Guard: attached document problem-solving ("Solve ... show all steps ... PDF") NEVER gets hijacked by visualization
    is_doc_solve_request = bool(
        has_att
        and not _has_explicit_office_creation_intent(aff_l, has_attachments=has_att, exclusions=excl_set)
        and (
            is_doc_fu
            or re.search(r"\b(?:solve|tutorial|questions?|problems?|exercises?|visible\s+part|partially\s+visible|summar(?:y|ize)|extract|read|answer)\b", cmd_l)
        )
        and not re.search(r"\b(?:plot|bar\s+chart|line\s+chart|pie\s+chart|donut\s+chart|scatter\s+plot|histogram|flowchart)\b", cmd_l)
    )
    has_visual_deliverable = (mode_hint != "quick") and (not is_doc_solve_request) and any(d.required and d.type in VISUAL_DELIVERABLE_TYPES for d in deliverables)
    canvas_req = None if (mode_hint == "quick" or code_only_visual or is_doc_solve_request) else detect_canvas_request(raw, resolved_topic, attachments=eff_attachments)
    is_desktop_doc_or_file = (
        _has_explicit_office_creation_intent(aff_l, has_attachments=has_att, exclusions=excl_set)
        or bool(aff_l and re.search(r"\b(?:save\s+file|organize)\b", aff_l))
        or (bool(aff_l and re.search(r"\.xlsx\b", aff_l)) and not canvas_req and not has_att)
        or bool(sig["has_domain_nav"] or sig["has_comm"] or sig["has_exec"] or sig["has_file_op"])
    )
    if (canvas_req or has_visual_deliverable) and not code_only_visual and not is_desktop_doc_or_file and not is_doc_solve_request:
        comp = (canvas_req or {}).get("component") or (((canvas_req or {}).get("components") or [{}])[0])
        comp_type = comp.get("type", "")
        is_interactive = "interactive" in comp_type or any(d.type == DeliverableType.INTERACTIVE_WIDGET for d in deliverables)
        if canvas_req and "response_mode" in canvas_req:
            rmode = canvas_req["response_mode"]
        elif is_interactive:
            rmode = ResponseMode.INTERACTIVE_EXPLANATION
        elif any(d.type in (DeliverableType.FLOWCHART, DeliverableType.DIAGRAM) for d in deliverables):
            rmode = ResponseMode.DIAGRAM_EXPLANATION
        elif any(d.type == DeliverableType.COMPARISON for d in deliverables):
            rmode = ResponseMode.COMPARISON
        elif any(d.type == DeliverableType.MARKDOWN and d.required for d in deliverables) or len(deliverables) > 1:
            rmode = ResponseMode.MIXED_RICH
        else:
            rmode = ResponseMode.CHART_EXPLANATION

        req_outcomes = [
            OutcomeRequirement("visual_rendered", f"Validated {comp.get('title') or comp_type or 'visualization'} rendered in ARIA Canvas"),
        ]
        att_sources: list[dict[str, Any]] = []
        if has_att:
            for att in (eff_attachments or [])[:8]:
                ap = str(att.get("path") or "").strip()
                aname = str(att.get("name") or (Path(ap).name if ap else "attachment")).strip()
                att_sources.append({
                    "kind": "attached_file",
                    "name": aname,
                    "path": ap,
                    "status": "pending_extraction",
                    "role": "input_source",
                })
            req_outcomes.append(OutcomeRequirement("source_accessed", "Attached document(s) extracted and grounded"))
        if code_requested:
            req_outcomes.append(OutcomeRequirement("source_code_included", "Explicitly requested source code included cleanly"))
        if any(d.type == DeliverableType.MARKDOWN and d.required for d in deliverables):
            req_outcomes.append(OutcomeRequirement("explanation_delivered", "Structured Markdown explanation delivered"))

        allowed = ["visualizer"] + (["code_runner"] if (code_requested and "execute_code" not in excl_set and re.search(r"\b(?:run|compile|execute)\b", aff_l)) else [])
        forbidden = ["office_suite", "desktop_automation", "content_generator"] + ([] if "code_runner" in allowed else ["code_runner"])
        subj = comp.get("title") or clean_topic or raw[:90]
        primary_dv = next((d for d in deliverables if d.required and d.type in VISUAL_DELIVERABLE_TYPES), None)
        vis_contract = {
            "family": primary_dv.visualization_family if primary_dv else "",
            "exact_component_type": (comp_type or (primary_dv.exact_component_type if primary_dv else "")),
            "subject": (primary_dv.subject if primary_dv and primary_dv.subject else subj),
            "equation_or_dataset": primary_dv.equation_or_dataset if primary_dv else "",
            "required_labels_units": dict(primary_dv.required_labels_units or {}) if primary_dv else {},
            "interactivity_required": bool(primary_dv.interactivity_required) if primary_dv else is_interactive,
            "source_provenance": primary_dv.source_provenance if primary_dv else "local_knowledge",
            "necessity": primary_dv.necessity if primary_dv else "explicit",
        }
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.INTERACTIVE_EXPLANATION if is_interactive else IntentCategory.VISUALIZATION,
            response_mode=rmode,
            objective=f"Explain and render visual deliverable for '{subj}'" if any(d.type == DeliverableType.MARKDOWN and d.required for d in deliverables) else f"Render validated visual deliverable for '{subj}'",
            topic=clean_topic,
            subject=subj,
            requested_action="visualize",
            action_mode="analytical",
            entities=entities,
            exclusions=exclusions,
            deliverables=deliverables,
            code_requested=code_requested,
            resolved_context_topic=resolved_topic,
            constraints={
                "code_requested": code_requested,
                "suppress_unsolicited_plotting_code": not code_requested,
                "preserve_context_topic": bool(resolved_topic),
                "grounded_in_attachments": has_att,
            },
            allowed_tools=allowed,
            forbidden_tools=forbidden,
            required_outcomes=req_outcomes,
            canvas_hint=canvas_req or {},
            visualization=vis_contract,
            sources=att_sources,
        )
        ctr.validate()
        return ctr

    # 5. Pure Knowledge Explanation / Comparison / Tutorial / Educational Coding (Direct Streaming Chat, 0 external tools)
    has_exec = sig["has_exec"]
    has_any_operational_signal = bool(
        has_exec
        or sig["has_comm"]
        or sig["has_ui_op"]
        or sig["has_domain_nav"]
        or sig["has_web_media"]
        or sig["has_file_op"]
        or sig["has_office"]
        or sig["has_app_control"]
        or sig["has_setting_op"]
        or sig["domain_or_url_spans"]
    )
    if (
        (decision.kind == "chat" or (code_only_visual and not has_exec) or (mode_hint == "quick" and not has_any_operational_signal and not has_att))
        and not has_any_operational_signal
        and not has_att
        and mode_hint != "operate"
    ):
        rmode = ResponseMode.DETAILED_EXPLANATION
        intent_cat = IntentCategory.KNOWLEDGE_EXPLANATION
        if code_only_visual or code_requested or _EDU_CODING_QA_RE.search(cmd) or any(w in cmd_l for w in ("write a python", "write a c", "write a java", "algorithm", "function in", "code example", "python code")):
            rmode = ResponseMode.PROGRAMMING
            intent_cat = IntentCategory.CODE_GENERATION
        elif any(w in cmd_l for w in ("compare", "versus", " vs ", "difference between")):
            rmode = ResponseMode.COMPARISON
        elif any(w in cmd_l for w in ("teach me", "step-by-step", "step by step", "from zero", "tutorial")):
            rmode = ResponseMode.TUTORIAL
        elif any(w in cmd_l for w in ("solve ", "integral", "derivative", "equation", "formula")):
            rmode = ResponseMode.MATH_SOLUTION
        elif len(cmd.split()) <= 5 and any(g in cmd_l for g in ("hi", "hello", "hey", "thanks", "who are you")):
            rmode = ResponseMode.SHORT_ANSWER
            intent_cat = IntentCategory.GENERAL_CONVERSATION

        if mode_hint == "quick":
            rmode = ResponseMode.SHORT_ANSWER
        elif mode_hint == "explain":
            if rmode == ResponseMode.SHORT_ANSWER:
                rmode = ResponseMode.DETAILED_EXPLANATION
            intent_cat = IntentCategory.KNOWLEDGE_EXPLANATION if intent_cat == IntentCategory.GENERAL_CONVERSATION else intent_cat
        elif mode_hint == "create":
            if intent_cat == IntentCategory.KNOWLEDGE_EXPLANATION and not code_requested:
                rmode = ResponseMode.MIXED_RICH

        vis_meta = (
            {
                "family": "",
                "exact_component_type": "",
                "subject": clean_topic,
                "equation_or_dataset": "",
                "required_labels_units": {},
                "interactivity_required": False,
                "source_provenance": "local_knowledge",
                "necessity": "educational",
            }
            if (intent_cat in (IntentCategory.KNOWLEDGE_EXPLANATION, IntentCategory.MATHEMATICAL_COMPUTATION) and not code_requested and rmode != ResponseMode.SHORT_ANSWER and mode_hint != "quick")
            else {}
        )

        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=intent_cat,
            response_mode=rmode,
            objective=f"Answer and explain concisely & clearly: {raw}",
            topic=clean_topic,
            subject=clean_topic or raw[:80],
            requested_action="explain" if intent_cat != IntentCategory.CODE_GENERATION else "generate_code",
            action_mode="conversational" if intent_cat == IntentCategory.GENERAL_CONVERSATION else "explanatory",
            entities=entities,
            literal_payloads=literal_payloads,
            protected_spans=protected_spans,
            exclusions=exclusions,
            deliverables=deliverables,
            code_requested=code_requested,
            resolved_context_topic=resolved_topic,
            route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
            constraints={
                "requested_mode": mode_hint,
                "concise_quick_mode": mode_hint == "quick",
                **(
                    {"explanation_style": "first_principles"}
                    if mode_hint == "explain"
                    else {}
                ),
            },
            allowed_tools=[],
            forbidden_tools=[
                "code_runner",
                "browser_control",
                "desktop_automation",
                "file_manager",
                "office_suite",
                "content_generator",
                "visualizer",
            ],
            required_outcomes=[
                OutcomeRequirement("answer_streamed", "Relevant formatted answer delivered"),
                *(
                    [OutcomeRequirement("source_code_included", "Requested source code block included cleanly")]
                    if code_requested
                    else []
                ),
            ],
            visualization=vis_meta,
        )
        ctr.validate()
        return ctr

    # 6. Code Execution & Compilation Tasks (single or compound e.g. create + compile + open result)
    if has_exec and not _has_explicit_office_creation_intent(aff_l, has_attachments=has_att, exclusions=excl_set) and not sig["has_comm"] and not sig["has_domain_nav"]:
        wants_open_res = bool(re.search(r"\b(?:open|launch|show|display)\s+(?:the\s+|its\s+)?(?:result|output|app|window|file|executable|program)\b", aff_l))
        exec_tools = ["code_runner"] + (["file_manager"] if (sig["has_file_op"] or has_att) else []) + (["desktop_automation"] if wants_open_res else [])
        exec_outcomes = [
            OutcomeRequirement("code_ran", "Code compiled/executed via code_runner"),
            OutcomeRequirement("tests_passed", "Tests verified without errors"),
        ]
        if wants_open_res:
            exec_outcomes.append(OutcomeRequirement("desktop_action_verified", "Result opened/verified"))
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.COMBINED_WORKFLOW if wants_open_res else (IntentCategory.DEBUGGING if "debug" in aff_l or "fix " in aff_l else IntentCategory.CODE_EXECUTION),
            response_mode=ResponseMode.PROGRAMMING,
            objective=raw,
            subject=clean_topic or "code execution",
            requested_action="execute_code",
            action_mode="executable",
            entities=entities,
            literal_payloads=literal_payloads,
            protected_spans=protected_spans,
            operation_details=op_details,
            exclusions=exclusions,
            deliverables=[DeliverableSpec(type=DeliverableType.ACTION, required=True, detail="Verified compilation/execution output")] + deliverables,
            code_requested=True,
            route_confidence=RouteConfidence.HIGH_DETERMINISTIC if not wants_open_res else RouteConfidence.SEMANTIC_REQUIRED,
            allowed_tools=exec_tools,
            forbidden_tools=[t for t in ("browser_control", "content_generator", "office_suite", "visualizer") if t not in exec_tools],
            required_outcomes=exec_outcomes,
            authorization_required=True,
        )
        ctr.validate()
        return ctr

    # 7. Clear Standalone File Management Tasks (only when not mixed with browser/comm/office)
    if (
        aff_l
        and any(w in aff_l for w in ("organize", "duplicate", "zip ", "unzip ", "rename file", "downloads folder", "list files", "clean up"))
        and not _EXPLICIT_WEB_MEDIA_RE.search(aff)
        and not sig["has_domain_nav"]
        and not sig["has_comm"]
        and not sig["has_office"]
    ):
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.FILE_MANAGEMENT,
            response_mode=ResponseMode.ACTION_RESULT,
            objective=raw,
            subject=clean_topic or "local files",
            requested_action="manage_files",
            action_mode="executable",
            entities=entities,
            literal_payloads=literal_payloads,
            protected_spans=protected_spans,
            operation_details=op_details,
            exclusions=exclusions,
            deliverables=deliverables,
            route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
            allowed_tools=["file_manager"],
            forbidden_tools=["browser_control", "content_generator", "code_runner"],
            required_outcomes=[OutcomeRequirement("file_op", "File operation completed safely with approval where required")],
            authorization_required=True,
        )
        ctr.validate()
        return ctr

    # 8. Simple Web Research or Simple Browser Launch (non-communication, non-compound, non-form-fill)
    has_simple_browser_or_research = bool(
        aff_l
        and "open_browser" not in excl_set
        and not sig["has_comm"]
        and not sig["is_compound"]
        and not sig["quoted_spans"]
        and not re.search(r"\b(?:fill|type|submit|post|publish|login|sign\s+in|click|select|message|reply|comment|delete|purchase|buy)\b", aff_l)
        and (
            _EXPLICIT_WEB_MEDIA_RE.search(aff)
            or re.search(
                r"(?:\b(?:open|launch|start|close)\s+(?:the\s+|my\s+)?(?:chrome|google\s+chrome|edge|microsoft\s+edge|firefox|browser)\b"
                r"|\b(?:search\s+(?:the\s+)?web|search\s+online|research\s+online|look\s+up\s+online)\b)",
                aff_l,
            )
        )
    )
    if has_simple_browser_or_research:
        app = next((e.raw_text for e in entities if e.entity_type == "application"), "")
        svc = next((e.raw_text for e in entities if e.entity_type == "service"), "")
        is_research = any(w in aff_l for w in ("research", "find out", "look up", "summarize", "latest"))
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.WEB_RESEARCH if is_research else IntentCategory.BROWSER_OPERATION,
            response_mode=ResponseMode.RESEARCH_REPORT if is_research else ResponseMode.ACTION_RESULT,
            objective=raw,
            subject=svc or app or "web browser",
            target_resource=svc or app or "web browser",
            requested_action="web_research" if is_research else "open_browser",
            action_mode="executable",
            application=app,
            service=svc,
            entities=entities,
            literal_payloads=literal_payloads,
            protected_spans=protected_spans,
            operation_details=op_details,
            exclusions=exclusions,
            deliverables=deliverables,
            route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
            allowed_tools=["browser_control"] + (["desktop_automation"] if app else []) + (["content_generator", "office_suite"] if is_research and _has_explicit_office_creation_intent(aff_l, exclusions=excl_set) else []),
            forbidden_tools=(["code_runner"] + ([] if app else ["desktop_automation"])) if is_research else (["content_generator", "office_suite", "code_runner"] + ([] if app else ["desktop_automation"])),
            required_outcomes=[
                *([] if not app else [OutcomeRequirement("app_open", f"{app} opened")]),
                OutcomeRequirement("browser_verified", "Target page loaded or research retrieved"),
            ],
            authorization_required=True,
        )
        ctr.validate()
        return ctr

    # 8b. Attached Document Analysis / Problem-Solving / Summarization (ONLY when not creating Office docs or running external browser/comm/code tools)
    if (
        has_att
        and not _has_explicit_office_creation_intent(aff_l, has_attachments=True, exclusions=excl_set)
        and not sig["has_domain_nav"]
        and not sig["has_comm"]
        and not sig["has_exec"]
    ):
        att_sources: list[dict[str, Any]] = []
        for att in (eff_attachments or [])[:8]:
            ap = str(att.get("path") or "").strip()
            aname = str(att.get("name") or (Path(ap).name if ap else "attachment")).strip()
            att_sources.append({
                "kind": "attached_file",
                "name": aname,
                "path": ap,
                "status": "pending_extraction",
                "role": "input_source",
            })

        from core.document_intel import _extract_section_requests
        formatting_pref = extract_formatting_preference(raw)
        explicit_secs = _extract_section_requests(cmd)
        target_sections = [f"{k.title()} {v.upper() if len(v) == 1 else v}" for k, v in explicit_secs]
        partial_visible = bool(re.search(r"\b(?:visible\s+part|partially\s+visible|readable\s+part|readable\s+only|what\s+is\s+visible)\b", cmd_l))
        follow_up_merged = False
        ref_msgs: list[int] = []
        prior_obj = ""

        if is_doc_fu and isinstance(prior_doc, dict):
            follow_up_merged = True
            if prior_doc.get("message_id"):
                ref_msgs.append(int(prior_doc["message_id"]))
            prior_scope = prior_doc.get("scope") if isinstance(prior_doc.get("scope"), dict) else {}
            prior_cov = prior_doc.get("coverage") if isinstance(prior_doc.get("coverage"), dict) else {}
            if not target_sections:
                prior_secs = prior_scope.get("target_sections") or prior_cov.get("target_sections") or []
                if not prior_secs and prior_doc.get("command"):
                    prior_secs = [
                        f"{k.title()} {v.upper() if len(v) == 1 else v}"
                        for k, v in _extract_section_requests(str(prior_doc["command"]))
                    ]
                target_sections = list(prior_secs)
            if not formatting_pref:
                formatting_pref = str(prior_doc.get("formatting") or "") or extract_formatting_preference(str(prior_doc.get("command") or ""))
            prior_obj = str(prior_doc.get("objective") or "")

        scope_obj = {
            "target_sections": target_sections,
            "partial_visible_only": partial_visible,
            "follow_up_merged": follow_up_merged,
        }
        has_math_solve = bool(
            re.search(r"\b(?:solve|calculate|derive|formula|prove|tutorial|question|problem|equation)\b", cmd_l)
            or (follow_up_merged and re.search(r"\b(?:solve|formula|derive|question)\b", str((prior_doc or {}).get("command") or ""), re.I))
        )
        doc_delivs = [
            d for d in deliverables
            if d.type in (DeliverableType.MARKDOWN, DeliverableType.MATHEMATICS, DeliverableType.SOURCE_CODE)
        ] or [
            DeliverableSpec(type=DeliverableType.MARKDOWN, required=True, detail="Structured grounded response from attached document")
        ]
        if has_math_solve and not any(d.type == DeliverableType.MATHEMATICS for d in doc_delivs):
            doc_delivs.append(DeliverableSpec(type=DeliverableType.MATHEMATICS, required=True, detail="LaTeX formulas and step-by-step derivations"))
        rmode = ResponseMode.MATH_SOLUTION if has_math_solve else ResponseMode.DETAILED_EXPLANATION
        eff_obj = (
            f"Analyze attached document(s) ({', '.join(target_sections)}) and solve readable questions"
            if (follow_up_merged and target_sections)
            else (prior_obj if (follow_up_merged and prior_obj and len(raw.split()) <= 16) else f"Analyze attached document(s) and fulfill request accurately: {raw}")
        )
        if partial_visible:
            eff_obj += " (readable/visible portion only)"

        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.MATHEMATICAL_COMPUTATION if has_math_solve else IntentCategory.INFORMATION_RETRIEVAL,
            response_mode=rmode,
            objective=eff_obj,
            topic=clean_topic or (att_sources[0]["name"] if att_sources else ""),
            subject=", ".join(target_sections) or (att_sources[0]["name"] if att_sources else clean_topic),
            requested_action="solve_document" if has_math_solve else "analyze_document",
            action_mode="analytical",
            entities=entities,
            literal_payloads=literal_payloads,
            protected_spans=protected_spans,
            exclusions=exclusions,
            deliverables=doc_delivs,
            code_requested=code_requested,
            resolved_context_topic=resolved_topic,
            route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
            constraints={
                "grounded_in_attachments": True,
                "preserve_response_format": bool(formatting_pref),
                "partial_coverage_authorized": partial_visible,
            },
            allowed_tools=["file_manager"] + (["code_runner"] if code_requested else []),
            forbidden_tools=["office_suite", "content_generator", "browser_control", "desktop_automation"] + ([] if code_requested else ["code_runner"]),
            required_outcomes=[
                OutcomeRequirement("source_accessed", "Attached document(s) extracted and grounded"),
                OutcomeRequirement("document_covered", "All requested sections/questions in attached document(s) covered"),
                OutcomeRequirement("explanation_delivered", "Complete formatted solution delivered from grounded source"),
            ],
            sources=att_sources,
            relevant_sources=att_sources,
            referenced_messages=ref_msgs,
            scope=scope_obj,
            formatting=formatting_pref,
        )
        ctr.validate()
        return ctr

    # 9. PowerPoint / Excel / Document Creation (including compound attached-PDF-to-presentation!)
    create_mode_office = bool(
        mode_hint == "create"
        and not has_att
        and aff_l
        and "create_document" not in excl_set
        and re.search(r"\b(?:powerpoint|presentation|\.pptx|slide\s*deck|slides|excel|spreadsheet|\.xlsx|workbook|tracker)\b", aff_l)
    )
    if (_has_explicit_office_creation_intent(aff_l, has_attachments=has_att, exclusions=excl_set) or create_mode_office) and not sig["has_domain_nav"] and not sig["has_comm"]:
        att_sources = [
            {
                "kind": "attached_file",
                "name": str(att.get("name") or Path(str(att.get("path") or "attachment")).name).strip(),
                "path": str(att.get("path") or "").strip(),
                "status": "pending_extraction",
                "role": "input_source",
            }
            for att in (eff_attachments or [])[:8]
        ] if has_att else []
        req_outs = [OutcomeRequirement("file_verified", "Requested deliverable saved & verified on disk")]
        if has_att:
            req_outs.insert(0, OutcomeRequirement("source_accessed", "Attached input source extracted and grounded"))
        explicit_vis_doc = bool(
            re.search(
                r"\b(?:chart|graph|plot|diagram|flowchart|visuali[sz]e|visualization|widget|histogram|scatter|pie\s+chart|bar\s+chart|line\s+chart)\b",
                aff_l,
            )
        )
        doc_deliverables = [
            d for d in deliverables
            if d.type != DeliverableType.DOCUMENT and (explicit_vis_doc or d.type not in VISUAL_DELIVERABLE_TYPES)
        ] + [DeliverableSpec(type=DeliverableType.DOCUMENT, required=True, detail="Office/PDF file")]
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.DOCUMENT_CREATION if not has_att else IntentCategory.COMBINED_WORKFLOW,
            response_mode=ResponseMode.ARTIFACT_RESULT,
            objective=raw,
            subject=clean_topic or raw[:80],
            requested_action="create_artifact",
            action_mode="creative",
            entities=entities,
            literal_payloads=literal_payloads,
            protected_spans=protected_spans,
            operation_details=op_details,
            exclusions=exclusions,
            deliverables=doc_deliverables,
            route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
            constraints={"grounded_in_attachments": has_att},
            allowed_tools=["content_generator", "office_suite", "file_manager", "desktop_automation"],
            forbidden_tools=["code_runner"],
            required_outcomes=req_outs,
            sources=att_sources,
            relevant_sources=att_sources,
            authorization_required=True,
        )
        ctr.validate()
        return ctr

    # 10. Confidence-Aware Semantic Routing (Tier 2: Semantic Required | Tier 3: Genuine Ambiguity / Clarification)
    known_tools = {
        "visualizer",
        "file_manager",
        "office_suite",
        "content_generator",
        "code_runner",
        "browser_control",
        "desktop_automation",
        "system_info",
    }

    # Tier 3 early check: critical missing target/payload in an operational communication request
    if sig["has_comm"] and not has_att:
        missing_bits: list[str] = []
        if not op_details.get("service") and not op_details.get("target_app"):
            missing_bits.append("target application or website")
        if not op_details.get("recipient"):
            missing_bits.append("recipient or chat name")
        if not op_details.get("message_payload"):
            missing_bits.append("message content")
        # Require clarification only when both target AND (recipient or payload) are missing
        if len(missing_bits) >= 2 and not op_details.get("service"):
            ctr = TaskContract(
                raw_command=raw,
                normalized_command=cmd,
                intent=IntentCategory.COMMUNICATION,
                response_mode=ResponseMode.CLARIFICATION,
                objective=f"Clarify missing operational parameters before messaging: {raw}",
                subject="messaging clarification",
                requested_action="clarify_parameters",
                action_mode="preparation",
                entities=entities,
                literal_payloads=literal_payloads,
                protected_spans=protected_spans,
                operation_details=op_details,
                exclusions=exclusions,
                ambiguities=missing_bits,
                route_confidence=RouteConfidence.CLARIFICATION_OR_UNSUPPORTED,
                allowed_tools=[],
                forbidden_tools=sorted(known_tools),
                required_outcomes=[OutcomeRequirement("clarification_requested", f"Ask user to specify {', '.join(missing_bits)}")],
            )
            ctr.validate()
            return ctr

    def _build_deterministic_operational_fallback(route_conf: str = RouteConfidence.SEMANTIC_REQUIRED) -> TaskContract:
        """Build a generalized, verified, least-privilege operational contract without hardcoding sites or examples."""
        tools_needed: list[str] = []
        outcomes: list[OutcomeRequirement] = []
        steps: list[PlanStepContract] = []
        chosen_intent = IntentCategory.DESKTOP_OPERATION
        chosen_mode = ResponseMode.ACTION_RESULT
        action_mode = "preparation" if sem.get("preparation_only") else "executable"
        app = next((e.raw_text for e in entities if e.entity_type == "application"), "")
        svc = op_details.get("service") or next((e.raw_text for e in entities if e.entity_type in ("domain", "service", "url")), "")
        target_res = str(svc or app or "")

        if sig["has_comm"] or sig["has_domain_nav"] or sig["domain_or_url_spans"] or sig["has_web_media"]:
            chosen_intent = IntentCategory.COMMUNICATION if sig["has_comm"] else IntentCategory.BROWSER_OPERATION
            if sig["has_office"] or (sig["has_file_op"] and re.search(r"\b(?:save|write|export|download)\b", aff_l)):
                chosen_intent = IntentCategory.COMBINED_WORKFLOW
            if "open_browser" not in excl_set:
                tools_needed.append("browser_control")
            has_desktop_target = bool(app or (not sig["domain_or_url_spans"] and not svc))
            if has_desktop_target:
                if "open_app" not in excl_set:
                    tools_needed.append("desktop_automation")
            if sig["has_office"] and "create_document" not in excl_set:
                tools_needed.extend(["content_generator", "office_suite"])
            if sig["has_file_op"] or has_att:
                tools_needed.append("file_manager")
            if sig["has_visual"] and not code_only_visual:
                tools_needed.append("visualizer")

            step_n = 1
            if svc or sig["domain_or_url_spans"]:
                outcomes.append(OutcomeRequirement("site_loaded", f"Verified target page/origin '{svc}' loaded"))
                steps.append(PlanStepContract(step_n, f"Navigate to {svc}", tool="browser_control", purpose="Load target site and inspect state", expected_result=f"{svc} loaded cleanly"))
                step_n += 1
            if sig["has_comm"]:
                rec = op_details.get("recipient") or "requested recipient"
                outcomes.append(OutcomeRequirement("target_disambiguated", f"Verified target conversation/recipient '{rec}' selected"))
                steps.append(PlanStepContract(step_n, f"Locate and disambiguate '{rec}'", tool=tools_needed[0] if tools_needed else "browser_control", purpose="Locate exact recipient", expected_result="Matching conversation open"))
                step_n += 1
                if op_details.get("message_payload") or literal_payloads:
                    outcomes.append(OutcomeRequirement("message_prepared", "Exact user message prepared in composer"))
                if op_details.get("transmit_requested", True) and not sem.get("preparation_only"):
                    outcomes.append(OutcomeRequirement("message_sent", f"Authorized message sent and observed for '{rec}'"))
                else:
                    outcomes.append(OutcomeRequirement("no_prohibited_action", "Message not sent per user restriction"))
            elif chosen_intent == IntentCategory.COMBINED_WORKFLOW:
                if "office_suite" in tools_needed:
                    outcomes.append(OutcomeRequirement("file_verified", "Saved output artifact verified on disk"))
                if "file_manager" in tools_needed:
                    outcomes.append(OutcomeRequirement("file_op", "Local file operation verified"))
                outcomes.append(OutcomeRequirement("browser_action_verified", "Browser inspection/navigation verified"))
            else:
                outcomes.append(OutcomeRequirement("browser_action_verified", f"Requested browser operation verified on {svc or 'page'}"))

        elif sig["has_file_op"] or has_att:
            chosen_intent = IntentCategory.COMBINED_WORKFLOW if (sig["has_office"] or sig["has_exec"] or sig["has_visual"]) else IntentCategory.FILE_MANAGEMENT
            tools_needed = ["file_manager"]
            if sig["has_office"] and "create_document" not in excl_set:
                tools_needed.extend(["content_generator", "office_suite"])
            if sig["has_exec"] and "execute_code" not in excl_set:
                tools_needed.append("code_runner")
            if sig["has_visual"] and not code_only_visual:
                tools_needed.append("visualizer")
            outcomes.append(OutcomeRequirement("file_op" if not has_att else "source_accessed", "File operation or source grounding verified"))

        elif sig["has_app_control"] or sig["has_setting_op"] or sig["has_ui_op"] or sig["operate_mode"]:
            chosen_intent = IntentCategory.DESKTOP_OPERATION
            needs_sys = bool(re.search(r"\b(?:cpu|ram|gpu|vram|disk|storage|battery|hardware|specs|diagnostics)\b", aff_l))
            tools_needed = ["desktop_automation"] + (["system_info"] if needs_sys else [])
            if sig["has_ui_op"] and "open_browser" not in excl_set and not app and sig["domain_or_url_spans"]:
                tools_needed.append("browser_control")
            outcomes.append(OutcomeRequirement("desktop_action_verified", "Requested desktop/UI operation verified"))

        tools_needed = list(dict.fromkeys(t for t in tools_needed if t in known_tools))
        if not tools_needed:
            return TaskContract(
                raw_command=raw,
                normalized_command=cmd,
                intent=IntentCategory.GENERAL_CONVERSATION,
                response_mode=ResponseMode.CLARIFICATION,
                objective=raw,
                subject=clean_topic or raw[:80],
                requested_action="clarify_or_report_limitation",
                action_mode="preparation",
                entities=entities,
                literal_payloads=literal_payloads,
                protected_spans=protected_spans,
                operation_details=op_details,
                exclusions=exclusions,
                ambiguities=["Unable to identify a concrete authorized action or target from the request."],
                route_confidence=RouteConfidence.CLARIFICATION_OR_UNSUPPORTED,
                allowed_tools=[],
                forbidden_tools=sorted(known_tools),
                required_outcomes=[OutcomeRequirement("clarification_requested", "Clarify target or limitation honestly")],
            )

        ctr_fb = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=chosen_intent,
            response_mode=chosen_mode,
            objective=raw,
            topic=clean_topic or target_res,
            subject=target_res or clean_topic or raw[:80],
            requested_action=op_details.get("kind") or chosen_intent,
            action_mode=action_mode,
            application=app,
            service=str(svc),
            target_resource=target_res,
            entities=entities,
            literal_payloads=literal_payloads,
            protected_spans=protected_spans,
            operation_details=op_details,
            exclusions=exclusions,
            deliverables=deliverables,
            code_requested=code_requested,
            resolved_context_topic=resolved_topic,
            route_confidence=route_conf,
            constraints={
                "requested_mode": mode_hint,
                "grounded_in_attachments": has_att,
                "prepare_only": bool(sem.get("preparation_only")),
                "do_not_send": "send_message" in excl_set,
                "do_not_overwrite": "do_not_overwrite" in excl_set,
            },
            allowed_tools=tools_needed,
            forbidden_tools=sorted(t for t in known_tools if t not in set(tools_needed)),
            required_outcomes=outcomes,
            plan_steps=steps,
            authorization_required=True,
        )
        ctr_fb.validate()
        return ctr_fb

    _VALID_INTENT_TOOLS: dict[str, tuple[list[str], str]] = {
        IntentCategory.GENERAL_CONVERSATION: ([], ResponseMode.SHORT_ANSWER),
        IntentCategory.KNOWLEDGE_EXPLANATION: ([], ResponseMode.DETAILED_EXPLANATION),
        IntentCategory.CODE_GENERATION: ([], ResponseMode.PROGRAMMING),
        IntentCategory.VISUALIZATION: (["visualizer"], ResponseMode.MIXED_RICH),
        IntentCategory.INTERACTIVE_EXPLANATION: (["visualizer"], ResponseMode.INTERACTIVE_EXPLANATION),
        IntentCategory.FILE_MANAGEMENT: (["file_manager"], ResponseMode.ACTION_RESULT),
        IntentCategory.DOCUMENT_CREATION: (["content_generator", "office_suite", "file_manager"], ResponseMode.ARTIFACT_RESULT),
        IntentCategory.DOCUMENT_MODIFICATION: (["office_suite", "file_manager", "desktop_automation"], ResponseMode.ARTIFACT_RESULT),
        IntentCategory.CODE_EXECUTION: (["code_runner"], ResponseMode.PROGRAMMING),
        IntentCategory.BROWSER_OPERATION: (["browser_control"], ResponseMode.ACTION_RESULT),
        IntentCategory.COMMUNICATION: (["browser_control", "desktop_automation"], ResponseMode.ACTION_RESULT),
        IntentCategory.WEB_RESEARCH: (["browser_control"], ResponseMode.RESEARCH_REPORT),
        IntentCategory.MEDIA_PLAYBACK: (["browser_control"], ResponseMode.ACTION_RESULT),
        IntentCategory.DESKTOP_OPERATION: (["desktop_automation"], ResponseMode.ACTION_RESULT),
        IntentCategory.COMBINED_WORKFLOW: (["browser_control", "desktop_automation", "file_manager", "office_suite", "content_generator", "code_runner", "visualizer"], ResponseMode.ACTION_RESULT),
    }

    # Fast Tier-1 deterministic path when ALL critical operational communication slots are explicitly supplied without conflicts
    if (
        sig["has_comm"]
        and (sig["domain_or_url_spans"] or op_details.get("service"))
        and op_details.get("recipient")
        and op_details.get("message_payload")
        and not sig["has_office"]
        and not sig["has_exec"]
        and not sig["has_visual"]
        and not sig["has_file_op"]
        and (not sem.get("explanatory_text", "").strip() or bool(sem.get("preparation_only")))
    ):
        return _build_deterministic_operational_fallback(RouteConfidence.HIGH_DETERMINISTIC)

    # Fast Tier-1 path for unambiguous single-domain browser UI sequences with explicit URL/domain
    if (
        sig["domain_or_url_spans"]
        and sig["has_ui_op"]
        and not sig["has_setting_op"]
        and not sig["has_office"]
        and not sig["has_exec"]
        and not sig["has_visual"]
        and not sig["has_file_op"]
        and not sig["has_app_control"]
        and not re.search(r"\b(?:stuff|things?|whatever|something|figure\s+out)\b", aff_l)
        and not sem.get("explanatory_text", "").strip()
    ):
        return _build_deterministic_operational_fallback(RouteConfidence.HIGH_DETERMINISTIC)

    if inference_manager is not None:
        try:
            from models.base_client import parse_llm_json_response

            cap_summary = (
                "Tools: browser_control(navigate,get_state,click,fill,press,search_and_select,media_control,download_file,extract_page,search_extract); "
                "desktop_automation(open_app,close_app,list_windows,focus_window,arrange_window,inspect_controls,click_control,type_text,shortcut,capture_and_read,whatsapp_message); "
                "file_manager(list,read,read_pdf,create,write,copy,move,rename,delete,organize_preview,organize_apply,archive_*); "
                "office_suite(docx,xlsx,pptx,pdf); content_generator; code_runner(python,c,cpp); visualizer; system_info."
            )
            prompt = (
                "Resolve the user's semantic intent into a structured operational plan without altering protected literals or overriding negations.\n"
                f"Request: {raw}\n"
                f"Protected Literals: domains/urls={[sp['raw'] for sp in protected_spans if sp['kind'] in ('domain','url')]}, "
                f"paths={[sp['raw'] for sp in protected_spans if sp['kind'] in ('file_path','filename')]}, "
                f"payloads={[p['value'] for p in literal_payloads]}\n"
                f"Extracted Operation Hints: {op_details}\n"
                f"Detected Exclusions: {exclusions}\n"
                f"{cap_summary}\n"
                'JSON schema: {"intent":"general_conversation|knowledge_explanation|code_generation|file_management|document_creation|document_modification|code_execution|browser_operation|communication|web_research|desktop_operation|combined_workflow|visualization","action_mode":"conversational|explanatory|analytical|creative|executable|preparation","target_resource":"...","subject":"...","objective":"...","exclusions":[],"allowed_tools":["tool1"],"deliverables":["markdown|file|source_code|action|mathematical_graph"],"required_outcomes":[{"key":"site_loaded|target_disambiguated|message_prepared|message_sent|browser_action_verified|desktop_action_verified|file_op|file_verified|code_ran|visual_rendered|source_accessed|no_prohibited_action","name":"..."}],"ambiguities":[]}'
            )
            jr_raw = inference_manager.generate_json(
                prompt=prompt,
                system_prompt=(
                    "Classify user intent semantically: distinguish explaining how to do something from asking to execute it; "
                    "honor negations/exclusions (e.g. 'don't send it' => preparation mode + exclusion send_message); "
                    "preserve domains, recipients, paths, and quoted payloads verbatim; never mark executable tasks complete on prose alone."
                ),
                max_tokens=320,
            )
            if isinstance(jr_raw, str):
                from models.base_client import LLMResponse
                jr_raw = LLMResponse(text=jr_raw, model="json", provider="local", success=True)
            jr = parse_llm_json_response(jr_raw)
            parsed = jr.parsed if (jr.success and isinstance(jr.parsed, dict)) else None
            if parsed:
                c_intent = str(parsed.get("intent") or "").strip().lower()
                # Deterministic override: planner cannot downgrade an explicit operational request into tool-free explanation!
                explicit_op_evidence = bool(
                    sig["has_comm"] or sig["has_domain_nav"] or sig["domain_or_url_spans"]
                    or sig["has_file_op"] or sig["has_exec"] or sig["has_office"]
                )
                if c_intent in (IntentCategory.GENERAL_CONVERSATION, IntentCategory.KNOWLEDGE_EXPLANATION, IntentCategory.CODE_GENERATION) and explicit_op_evidence:
                    return _build_deterministic_operational_fallback()

                if c_intent in _VALID_INTENT_TOOLS:
                    default_tools, c_mode = _VALID_INTENT_TOOLS[c_intent]
                    raw_tools = parsed.get("allowed_tools")
                    p_excl = [str(x).strip().lower() for x in (parsed.get("exclusions") or []) if str(x).strip()]
                    merged_excl = list(dict.fromkeys(exclusions + p_excl))
                    if c_intent in (
                        IntentCategory.GENERAL_CONVERSATION,
                        IntentCategory.KNOWLEDGE_EXPLANATION,
                        IntentCategory.CODE_GENERATION,
                    ):
                        c_allowed: list[str] = []
                    elif isinstance(raw_tools, list) and raw_tools:
                        req_t = [str(t).strip() for t in raw_tools if str(t).strip() in known_tools]
                        scoped_pool = set(default_tools) or known_tools
                        c_allowed = [t for t in req_t if t in scoped_pool] or list(default_tools)
                    else:
                        c_allowed = list(default_tools)

                    # Ensure compound or domain/comm signals retain required tools deterministically
                    if (sig["has_comm"] or sig["domain_or_url_spans"]) and "open_browser" not in merged_excl and "browser_control" not in c_allowed and c_intent != IntentCategory.FILE_MANAGEMENT:
                        c_allowed.append("browser_control")
                    if sig["has_comm"] and not sig["domain_or_url_spans"] and "desktop_automation" not in c_allowed and "open_app" not in merged_excl:
                        c_allowed.append("desktop_automation")
                    # Strip redundant desktop_automation when explicit web URL/domain handles web/communication cleanly
                    app_ent_chk = next((e.raw_text for e in entities if e.entity_type == "application"), "")
                    if (sig["domain_or_url_spans"] or c_intent in (IntentCategory.BROWSER_OPERATION, IntentCategory.WEB_RESEARCH)) and not app_ent_chk:
                        c_allowed = [t for t in c_allowed if t != "desktop_automation"] or ["browser_control"]
                    if c_intent == IntentCategory.DESKTOP_OPERATION and not re.search(r"\b(?:cpu|ram|gpu|vram|disk|storage|battery|hardware|specs|diagnostics)\b", aff_l):
                        c_allowed = [t for t in c_allowed if t != "system_info"] or ["desktop_automation"]

                    c_delivs = list(deliverables)
                    raw_delivs = parsed.get("deliverables")
                    if isinstance(raw_delivs, list) and raw_delivs:
                        deliv_alias = {"file": DeliverableType.DOCUMENT, "code_execution": DeliverableType.ACTION}
                        valid_deliv_types = {
                            DeliverableType.MARKDOWN,
                            DeliverableType.SOURCE_CODE,
                            DeliverableType.ACTION,
                            DeliverableType.DOCUMENT,
                            DeliverableType.MATHEMATICAL_GRAPH,
                            DeliverableType.INTERACTIVE_WIDGET,
                            DeliverableType.DATA_CHART,
                            DeliverableType.DIAGRAM,
                            DeliverableType.FLOWCHART,
                        }
                        existing_by_type = {d.type: d for d in deliverables}
                        mapped_delivs = []
                        seen_dt: set[str] = set()
                        for dt in raw_delivs:
                            canon_dt = deliv_alias.get(str(dt).strip().lower(), str(dt).strip())
                            if canon_dt in valid_deliv_types and canon_dt not in seen_dt:
                                seen_dt.add(canon_dt)
                                if canon_dt in existing_by_type:
                                    mapped_delivs.append(existing_by_type[canon_dt])
                                else:
                                    mapped_delivs.append(DeliverableSpec(type=canon_dt, required=True, detail="Classified deliverable"))
                        for orig_d in deliverables:
                            if orig_d.required and orig_d.type not in seen_dt:
                                mapped_delivs.append(orig_d)
                                seen_dt.add(orig_d.type)
                        if mapped_delivs:
                            c_delivs = mapped_delivs

                    c_forbidden = sorted(t for t in known_tools if t not in set(c_allowed))
                    # Preserve full immutable objective if planner returned a shortened summary
                    p_obj = str(parsed.get("objective") or "").strip()
                    c_obj = raw if (not p_obj or len(p_obj) < len(raw) * 0.65) else p_obj
                    c_subj = str(parsed.get("subject") or op_details.get("service") or clean_topic or raw[:80])[:100]
                    c_target_res = str(parsed.get("target_resource") or op_details.get("service") or next((e.raw_text for e in entities if e.entity_type in ("domain", "url", "application")), "")).strip()
                    c_amode = str(parsed.get("action_mode") or ("preparation" if sem.get("preparation_only") else ("explanatory" if not c_allowed else "executable"))).lower()
                    if sem.get("preparation_only"):
                        c_amode = "preparation"

                    # Deterministic validation of planner-proposed outcomes (NEVER accept explanation_delivered alone for executable tasks!)
                    c_outcomes: list[OutcomeRequirement] = []
                    seen_okeys: set[str] = set()
                    raw_p_outs = parsed.get("required_outcomes")
                    if isinstance(raw_p_outs, list):
                        for item in raw_p_outs:
                            if isinstance(item, dict) and item.get("key"):
                                ok_k = str(item["key"]).strip().lower()
                                if ok_k in ("answer_streamed", "explanation_delivered") and c_allowed:
                                    continue
                                if ok_k not in seen_okeys:
                                    seen_okeys.add(ok_k)
                                    c_outcomes.append(OutcomeRequirement(ok_k, str(item.get("name") or ok_k)))

                    if any(d.required and d.type in VISUAL_DELIVERABLE_TYPES for d in c_delivs) and "visual_rendered" not in seen_okeys:
                        c_outcomes.append(OutcomeRequirement("visual_rendered", "Validated visual component rendered cleanly in ARIA Canvas"))
                        seen_okeys.add("visual_rendered")
                    if (any(d.required and d.type == DeliverableType.DOCUMENT for d in c_delivs) or "office_suite" in c_allowed) and "file_verified" not in seen_okeys:
                        c_outcomes.append(OutcomeRequirement("file_verified", "Requested output artifact saved and verified on disk"))
                        seen_okeys.add("file_verified")
                    if (has_att or "file_manager" in c_allowed) and "source_accessed" not in seen_okeys and "file_op" not in seen_okeys:
                        key_fm = "source_accessed" if has_att else "file_op"
                        c_outcomes.append(OutcomeRequirement(key_fm, "File operation or source grounding verified"))
                        seen_okeys.add(key_fm)
                    if "code_runner" in c_allowed and "code_ran" not in seen_okeys:
                        c_outcomes.append(OutcomeRequirement("code_ran", "Code compiled/executed cleanly"))
                        seen_okeys.add("code_ran")
                    if sig["has_comm"]:
                        if (c_target_res or sig["domain_or_url_spans"]) and "site_loaded" not in seen_okeys:
                            c_outcomes.append(OutcomeRequirement("site_loaded", f"Target site '{c_target_res}' loaded"))
                            seen_okeys.add("site_loaded")
                        if op_details.get("recipient") and "target_disambiguated" not in seen_okeys:
                            c_outcomes.append(OutcomeRequirement("target_disambiguated", f"Target '{op_details['recipient']}' identified"))
                            seen_okeys.add("target_disambiguated")
                        if (op_details.get("message_payload") or literal_payloads) and "message_prepared" not in seen_okeys:
                            c_outcomes.append(OutcomeRequirement("message_prepared", "Exact message payload prepared"))
                            seen_okeys.add("message_prepared")
                        if op_details.get("transmit_requested", True) and not ("send_message" in merged_excl) and "message_sent" not in seen_okeys:
                            c_outcomes.append(OutcomeRequirement("message_sent", "Outgoing message sent and observed"))
                            seen_okeys.add("message_sent")
                    if not c_outcomes:
                        if not c_allowed:
                            c_outcomes.append(OutcomeRequirement("answer_streamed", "Relevant formatted response delivered"))
                        elif "browser_control" in c_allowed:
                            c_outcomes.append(OutcomeRequirement("browser_action_verified", "Requested browser outcome verified"))
                        elif "desktop_automation" in c_allowed:
                            c_outcomes.append(OutcomeRequirement("desktop_action_verified", "Requested desktop outcome verified"))
                        else:
                            c_outcomes.append(OutcomeRequirement("operation_verified", "Requested operational outcome verified"))

                    primary_c_dv = next((d for d in c_delivs if d.required and d.type in VISUAL_DELIVERABLE_TYPES), None)
                    c_vis = (
                        {
                            "family": primary_c_dv.visualization_family,
                            "exact_component_type": primary_c_dv.exact_component_type,
                            "subject": primary_c_dv.subject or clean_topic,
                            "equation_or_dataset": primary_c_dv.equation_or_dataset,
                            "required_labels_units": dict(primary_c_dv.required_labels_units or {}),
                            "interactivity_required": bool(primary_c_dv.interactivity_required),
                            "source_provenance": primary_c_dv.source_provenance,
                            "necessity": primary_c_dv.necessity,
                        }
                        if primary_c_dv
                        else {}
                    )
                    app_ent = next((e.raw_text for e in entities if e.entity_type == "application"), "")
                    svc_ent = str(op_details.get("service") or c_target_res or "")
                    ctr = TaskContract(
                        raw_command=raw,
                        normalized_command=cmd,
                        intent=c_intent,
                        response_mode=c_mode,
                        objective=c_obj,
                        topic=clean_topic or c_subj,
                        subject=c_subj,
                        application=app_ent,
                        service=svc_ent,
                        target_resource=c_target_res,
                        requested_action=op_details.get("kind") or c_intent,
                        action_mode=c_amode,
                        entities=entities,
                        literal_payloads=literal_payloads,
                        protected_spans=protected_spans,
                        operation_details=op_details,
                        exclusions=merged_excl,
                        deliverables=c_delivs,
                        code_requested=(code_requested or (c_intent == IntentCategory.CODE_GENERATION)) and ("source_code" not in merged_excl),
                        resolved_context_topic=resolved_topic,
                        route_confidence=route_conf,
                        constraints={
                            "requested_mode": mode_hint,
                            "grounded_in_attachments": has_att,
                            "prepare_only": bool(sem.get("preparation_only") or "send_message" in merged_excl),
                            "do_not_send": "send_message" in merged_excl,
                            "do_not_overwrite": "do_not_overwrite" in merged_excl,
                        },
                        allowed_tools=c_allowed,
                        forbidden_tools=c_forbidden,
                        required_outcomes=c_outcomes,
                        visualization=c_vis,
                        formatting=extract_formatting_preference(raw),
                        authorization_required=bool(c_allowed),
                    )
                    ctr.validate()
                    return ctr
        except Exception:
            pass

    return _build_deterministic_operational_fallback()
