"""ARIA — Intent Semantic Classification, Domain Ambiguity & Topic Resolution (Phase 1 Modular)."""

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
from core.intent_spans import (
    _BIN_OPS,
    _UNARY_OPS,
    safe_eval_math,
    _COMMON_FILE_EXTENSIONS,
    _COMMON_DOMAIN_TLDS,
    _PROTECTED_SPAN_RE,
    _classify_dotted_span,
    extract_protected_spans,
    mask_protected_spans,
    restore_protected_spans,
    normalize_informal_command,
    normalize_visual_terms,
    strip_visual_modifiers,
    IntentDecision,
    DocumentRequestSpec,
)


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
    "calculator", "calc", "notepad", "wordpad", "paint", "mspaint",
    "file explorer", "explorer", "task manager", "terminal", "windows terminal",
    "control panel", "control", "setting", "settings", "windows setting", "windows settings", "system setting", "system settings",
    "personalization", "personalizer", "wallpaper settings", "display settings",
    "wifi setting", "wifi settings", "bluetooth setting", "bluetooth settings", "sound setting", "sound settings",
    "windows security", "defender", "store", "microsoft store", "photos",
    "clock", "alarms", "timer", "camera", "snipping tool", "device manager",
    "recycle bin", "sticky notes", "onenote", "outlook", "teams", "zoom",
    "obs", "postman", "figma", "steam", "7-zip", "winrar", "spotify", "vlc",
    "discord", "slack", "telegram", "whatsapp",
    "chrome", "google chrome", "edge", "microsoft edge", "firefox", "brave", "opera",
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
    r"save\s+(?:it\s+|this\s+|that\s+|the\s+file\s+)?(?:to|in|on|onto|into|inside|as|at|locally)|write\s+to\s+file|export\s+(?:to|as)|take\s+(?:a\s+)?screenshot)\b"
    r"|\b(?:downloads|documents|desktop|workspace)\s+(?:folder|stuff|files?|directory)\b"
    r"|\b(?:in|on|to|into|onto|inside)\s+(?:the\s+|my\s+)?(?:downloads|documents|workspace)\b"
    r"|\b(?:in|on|to|into|onto|inside)\s+my\s+desktop\b"
    r"|\b(?:put|place|store|drop|write|create|save|move|copy|keep|export|dump|generate|output)\b[^.!?\n]{0,40}\b(?:in|on|to|into|onto|inside)\s+(?:the\s+|my\s+)?desktop\b"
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

_NEG_IDIOM_LOOKAHEAD = r"(?!\s*(?:problem|worries|doubt|issue|issues|trouble|matter|wonder|kidding|sweat|big\s+deal)\b)"
_NEGATION_LEAD_RE = re.compile(
    rf"(?:^|\b)(?:don'?t|do\s+not|doesn'?t|never|avoid|skip|stop|without|no\s+{_NEG_IDIOM_LOOKAHEAD}|not\s+|instead\s+of|rather\s+than)\b",
    re.IGNORECASE,
)
_EXCL_NEG_PREFIX = rf"\b(?:don'?t|do\s+not|never|avoid|skip|no\b{_NEG_IDIOM_LOOKAHEAD}|not|without|instead\s+of)\b"


def _extract_clause_exclusions(clause_low: str) -> list[str]:
    """Identify negated actions or excluded artifact formats in a negated clause."""
    excl: list[str] = []
    if re.search(rf"{_EXCL_NEG_PREFIX}[^,;\n]{{0,35}}\b(?:pdf|\.pdf)\b", clause_low):
        excl.append("create_pdf")
    if re.search(rf"{_EXCL_NEG_PREFIX}[^,;\n]{{0,35}}\b(?:word|docx|\.docx)\b", clause_low):
        excl.append("create_docx")
    if re.search(rf"{_EXCL_NEG_PREFIX}[^,;\n]{{0,35}}(?:\b(?:powerpoint|pptx?|slides?|presentation)\b|\.(?:pptx?|ppt)\b)", clause_low):
        excl.append("create_pptx")
    if re.search(rf"{_EXCL_NEG_PREFIX}[^,;\n]{{0,35}}\b(?:excel|xlsx|\.xlsx|spreadsheet|workbook)\b", clause_low):
        excl.append("create_xlsx")
    if re.search(rf"{_EXCL_NEG_PREFIX}[^,;\n]{{0,35}}\b(?:create|make|generate|save|export|write)\s+(?:a\s+|an\s+|the\s+)?(?:document|file|doc|report)\b", clause_low):
        excl.append("create_document")
    if re.search(rf"{_EXCL_NEG_PREFIX}[^,;\n]{{0,35}}\b(?:run|execute|compile|test)\b", clause_low):
        excl.append("execute_code")
    if re.search(rf"{_EXCL_NEG_PREFIX}[^,;\n]{{0,35}}\b(?:python(?:\s+code)?|matplotlib|code|scripts?)\b", clause_low):
        excl.append("source_code")
    if re.search(rf"{_EXCL_NEG_PREFIX}[^,;\n]{{0,35}}\b(?:chrome|edge|firefox|browser|open\s+(?:the\s+)?(?:web|site|url))\b", clause_low):
        excl.append("open_browser")
    if re.search(rf"{_EXCL_NEG_PREFIX}[^,;\n]{{0,35}}\b(?:open|launch|start)\b", clause_low):
        if "open_browser" not in excl or not re.fullmatch(
            r"\s*(?:don'?t|do\s+not|never|avoid|skip|without)\s+(?:open|launch|start)\s+(?:the\s+|my\s+)?(?:google\s+)?(?:chrome|microsoft\s+edge|msedge|edge|firefox|brave|opera|browser)\s*",
            clause_low,
        ):
            excl.append("open_app")
    if re.search(
        rf"{_EXCL_NEG_PREFIX}[^,;\n]{{0,35}}\b(?:send(?:ing)?|transmit|dispatch|post(?:ing)?|publish(?:ing)?|hit\s+send|press\s+send)\b"
        r"|\bwithout\s+sending\b|\bbefore\s+sending\b",
        clause_low,
    ):
        excl.append("send_message")
    if re.search(
        rf"{_EXCL_NEG_PREFIX}[^,;\n]{{0,35}}\b(?:submit(?:ting)?|confirm(?:ing)?|checkout|pay)\b"
        r"|\bwithout\s+submitting\b",
        clause_low,
    ):
        excl.append("submit_form")
    if re.search(
        rf"{_EXCL_NEG_PREFIX}[^,;\n]{{0,35}}\b(?:overwrit(?:e|ing|ten)|replace\s+existing)\b",
        clause_low,
    ):
        excl.append("do_not_overwrite")
    if re.search(
        rf"{_EXCL_NEG_PREFIX}[^,;\n]{{0,35}}\b(?:delete|remove|erase)\b",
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
    (r"\bheaphones\b|\bheadphons\b|\bheadfones\b", "headphones"),
    (r"\bheaphone\b|\bheadphon\b|\bheadfone\b", "headphone"),
    (r"\bmsg\b", "message"),
    (r"\bmsgs\b", "messages"),
    (r"\bms\s+word\b", "microsoft word"),
    (r"\bms\s+excel\b", "microsoft excel"),
    (r"\bms\s+powerpoint\b", "microsoft powerpoint"),
]


def _apply_typo_replacements(masked_text: str) -> str:
    out = masked_text
    # Sync clipped sentence/clause-initial 'pen <site/app>' -> 'open <site/app>' safely
    out = re.sub(
        r"(?:(?<=^)|(?<=\band\s)|(?<=\bthen\s)|(?<=,\s))pen(?=\s+(?:https?://|[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b|__ARIASPAN[X]*_\d+__|chrome\b|edge\b|firefox\b|brave\b|opera\b|youtube\b|spotify\b|notepad\b|calculator\b|word\b|excel\b|powerpoint\b|settings\b|explorer\b|terminal\b))",
        "open",
        out,
        flags=re.IGNORECASE,
    )
    for pat, repl in _TYPO_NORMALIZATIONS:
        out = re.sub(rf"(?<!\.){pat}(?!\.)", repl, out, flags=re.IGNORECASE)
    return normalize_visual_terms(out)


_COMM_ACTION_RE = re.compile(
    r"\b(?:message|dm|direct\s+message|reply|respond|chat\s+with|"
    r"(?<!the\s)(?<!raw\s)text\s+(?:to\s+|me\b|him\b|her\b|them\b|us\b)|"
    r"send\s+(?:a\s+|an\s+|the\s+)?(?:message|text|dm|email|reply)|"
    r"email\s+(?!address\b|field\b|input\b|box\b|id\b|['\"][^'\"]*@)(?:to\s+)?[a-z0-9_.\-]{2,}|"
    r"type\s+(?:the\s+|a\s+)?(?:message|text|reply))\b",
    re.IGNORECASE,
)
_COMM_ACTION_NON_EMAIL_RE = re.compile(
    r"\b(?:message|dm|direct\s+message|reply|respond|chat\s+with|"
    r"send\s+(?:a\s+|an\s+|the\s+)?(?:message|text|dm|email|reply)|"
    r"type\s+(?:the\s+|a\s+)?(?:message|text|reply))\b",
    re.IGNORECASE,
)
_TEXT_NOUN_PREV_WORDS = frozenset({
    "the", "this", "that", "a", "an", "my", "your", "our", "their", "selected",
    "highlighted", "copied", "body", "plain", "raw", "full", "some", "any",
    "read", "copy", "paste", "highlight", "select", "edit", "replace", "format",
    "clear", "search", "find", "extracted", "visible", "input", "button", "link",
})
_TEXT_NOUN_NEXT_WORDS = frozenset({
    "and", "or", "then", "but", "on", "in", "at", "from", "with", "into",
    "box", "field", "area", "editor", "file", "content", "here", "above",
    "below", "is", "are", "was", "were", "color", "size", "style", "font",
    "align", "alignment", "bold", "italic", "message", "layer", "block",
})
_FORM_EMAIL_PREFIX_RE = re.compile(
    r"(?:,\s*|:\s*|\b(?:fill|enter|type|set|with|input|put|field|labeled)\s+(?:[a-z]+\s+){0,2})$",
    re.IGNORECASE,
)
_EMAIL_BODY_CUE_RE = re.compile(
    r"^\s+(?:about|saying|that|with\s+(?:the\s+)?(?:subject|body|message)|asking|telling|regarding|to\s+(?:confirm|ask|tell|inform|let))\b",
    re.IGNORECASE,
)


def _has_comm_action(scan_aff: str, spans: list[dict[str, Any]]) -> bool:
    if not scan_aff:
        return False
    if _COMM_ACTION_NON_EMAIL_RE.search(scan_aff):
        return True
    for m in re.finditer(r"\btext\s+(?:to\s+)?([A-Za-z0-9_@.\-]+)", scan_aff, re.IGNORECASE):
        before_words = re.findall(r"[A-Za-z]+", scan_aff[max(0, m.start() - 28):m.start()].lower())
        if before_words and before_words[-1] in _TEXT_NOUN_PREV_WORDS:
            continue
        nxt = m.group(1).lower()
        if nxt in _TEXT_NOUN_NEXT_WORDS:
            continue
        return True
    span_by_tok = {str(sp.get("token") or ""): sp for sp in (spans or []) if sp.get("token")}
    for m in re.finditer(r"\bemail\s+(?:to\s+)?([a-z0-9_.\-]{2,})", scan_aff, re.IGNORECASE):
        target = m.group(1)
        if target.lower() in {"address", "field", "input", "box", "id"}:
            continue
        sp = span_by_tok.get(target)
        after = scan_aff[m.end():m.end() + 40]
        before = scan_aff[max(0, m.start() - 32):m.start()]
        # Quoted email literal used as a form field value (e.g. "fill Full Name 'X', Email 'a@b.c'")
        if sp and sp.get("kind") == "quoted_text" and "@" in str(sp.get("inner") or ""):
            if _FORM_EMAIL_PREFIX_RE.search(before) and not _EMAIL_BODY_CUE_RE.search(after):
                continue
        if after.startswith(":"):
            continue
        return True
    return False
_UI_OPERATE_RE = re.compile(
    r"\b(?:click|tap|press|fill|type|enter|select|choose|toggle|submit|post|publish|upload|download|"
    r"scroll|login|sign\s+in|log\s+in|navigate|browse|visit|go\s+to|invite|activate|deactivate|"
    r"revoke|promote|apply|update|dismiss|bookmark|filter|check|uncheck|edit|change|switch)\b",
    re.IGNORECASE,
)
_REVERSAL_ACTION_RE = re.compile(
    r"\b(?:undo|revert|reverse|roll\s*back)\s+(?:the\s+|that\s+|last\s+|previous\s+)?(?:file|move|copy|rename|organize|operation|change|action)\b",
    re.IGNORECASE,
)
_FILE_OPERATE_RE = re.compile(
    r"\b(?:organize|duplicate|zip|unzip|archive|rename|move|copy|delete|remove|extract|clean\s+(?:\w+\s+)?up|"
    r"list\s+files|read\s+file|save\s+(?:it\s+|this\s+|that\s+|the\s+\w+\s+|results?\s+)?(?:to|in|on|onto|into|inside|as|at|locally)|write\s+to\s+file|export\s+(?:to|as))\b"
    r"|\b(?:in|on|to|into|onto|inside)\s+(?:the\s+|my\s+)?(?:desktop|downloads)\b",
    re.IGNORECASE,
)
_CONCEPTUAL_IDIOM_RE = re.compile(
    r"\b(?:open\s+source|open\s+ended|open\s+question|close\s+loop|start\s+with\s+the\s+basics|"
    r"focus\s+on\s+the\s+logic|type\s+of|enter\s+into|mental\s+plan|debug\s+my\s+understanding|"
    r"check\s+how\s+\w+\s+works|build\s+intuition)\b",
    re.IGNORECASE,
)


_INLINE_CONTRASTIVE_NOT_RE = re.compile(
    r"(?:,\s*|\s+)not\s+(?:the\s+|a\s+|an\s+)?([A-Za-z0-9_.\-]+(?:\s+[A-Za-z0-9_.\-]+){0,2}?)"
    r"(?=\s+(?:and|then|but|or|to|with|for|on|in|from|about|so|while)\b|\s*[,.;:!?]|$)",
    re.IGNORECASE,
)
_PRE_NOT_AUX_TOKENS = frozenset({
    "do", "does", "did", "don", "doesn", "didn", "will", "would", "should", "could",
    "can", "must", "may", "might", "is", "are", "was", "were", "has", "have", "had",
    "be", "been", "being", "but", "and", "or", "if", "when", "that", "why", "to", "just",
})
_CONTRASTIVE_VERB_HEADS = frozenset({
    "open", "launch", "start", "run", "execute", "compile", "create", "make", "generate",
    "write", "send", "submit", "post", "publish", "delete", "remove", "erase", "overwrite",
    "replace", "save", "export", "click", "fill", "type", "play", "close", "kill", "touch",
    "modify", "edit", "change", "use", "go", "visit", "browse", "navigate", "press", "select",
})
_EXPLICIT_BROWSER_TOKEN_RE = re.compile(
    r"\b(?:google\s+chrome|chrome|microsoft\s+edge|msedge|edge|firefox|brave|opera)\b",
    re.IGNORECASE,
)


def _split_inline_contrastive_phrases(masked_clause: str) -> tuple[str, list[str]]:
    """
    Separate inline contrastive noun exclusions (e.g. 'in google chrome not edge and play ...',
    'the normal one not the chromnium and write ...') from affirmative action clauses
    without altering verb negations ('do not send', 'not open chrome').
    """
    keep_parts: list[str] = []
    contrastive: list[str] = []
    cursor = 0
    for m in _INLINE_CONTRASTIVE_NOT_RE.finditer(masked_clause):
        prefix = masked_clause[:m.start()].rstrip()
        if not prefix:
            continue
        prev_m = re.search(r"([A-Za-z0-9_']+)\s*$", prefix)
        prev_tok = prev_m.group(1).lower().strip("'") if prev_m else ""
        if prev_tok in _PRE_NOT_AUX_TOKENS:
            continue
        target_phrase = m.group(1).strip()
        first_tgt = re.split(r"\s+", target_phrase, maxsplit=1)[0].lower()
        if first_tgt in _CONTRASTIVE_VERB_HEADS or first_tgt.startswith("__ariaspan"):
            # Keep verb negations ('... not open chrome') and protected spans untouched
            if first_tgt in _CONTRASTIVE_VERB_HEADS:
                continue
        keep_parts.append(masked_clause[cursor:m.start()])
        contrastive.append(m.group(0).lstrip(" ,"))
        cursor = m.end()
    if not contrastive:
        return masked_clause, []
    keep_parts.append(masked_clause[cursor:])
    cleaned = re.sub(r"\s+", " ", "".join(keep_parts)).strip(" ,")
    return cleaned, contrastive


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
            r"(?:[.!?;\n]+|(?:,\s*|\s+)(?=(?:but(?:\s+(?:don'?t|do\s+not|never|avoid|skip|not|without|only|just))?|without\s+(?:sending|submitting|running|executing|overwriting|deleting|saving|opening|closing)|instead\s+of|rather\s+than|and\s+(?:don'?t|do\s+not|explain|never|avoid|skip|without))\b)|,\s*(?=(?:just|while|never|avoid|skip)\b|(?:don'?t|do\s+not)\s+(?:send|submit|post|publish|hit\s+send|press\s+send|overwrite|delete|remove|erase|open|launch|close|run|execute|compile|create|make|generate|save|export|add|use|include)\b|(?:create|make|build|generate|prepare|draft|write|export|save)\s+(?:a|an|the|my)?\s*(?:pdf|word|docx?|pptx?|powerpoint|presentation|slides?|excel|xlsx|spreadsheet|workbook|doc(?:ument)?)\b))",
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
    contrastive_browser_excl = False
    non_contrastive_browser_excl = False

    expanded_clauses: list[tuple[str, bool]] = []
    for m_cl in masked_clauses:
        main_cl, cont_list = _split_inline_contrastive_phrases(m_cl)
        if main_cl:
            expanded_clauses.append((main_cl, False))
        for c_ph in cont_list:
            expanded_clauses.append((c_ph, True))

    for m_cl, is_contrastive in expanded_clauses:
        # Keep quoted strings & code blocks masked when scanning for negations/explanations,
        # while restoring URLs, domains, filenames, paths, emails, decimals, versions, handles.
        scan_cl = restore_protected_spans(m_cl, transparent_spans)
        scan_low = scan_cl.lower()
        restored_cl = restore_protected_spans(m_cl, spans)
        cl_low = restored_cl.lower()

        # Mask unquoted communication message bodies (e.g. "saying Hi there, don't forget lunch") before negation scanning
        scan_neg_low = re.sub(
            r"\b(?:saying|with\s+(?:the\s+)?(?:message|text)|message\s*:|the\s+message\s+(?:is|should\s+be|will\s+be))\s+[^\n.;!?]+$",
            "",
            scan_low,
        ).strip() or scan_low
        # Mask conditional fallback branches ("if not seen", "if not found", "if it doesn't exist", "if no ...")
        # so conditional branches never misclassify an executable command as negated/explanatory.
        scan_neg_cond_low = re.sub(
            r"\b(?:if|when|unless|in\s+case)\s+(?:it(?:'s|\s+is|\s+are)?\s+|they(?:'re|\s+are)?\s+|there(?:'s|\s+is|\s+are)?\s+|the\s+\w+\s+(?:is|are)\s+)?"
            r"(?:not\s+(?:found|seen|present|available|visible|there|connected|paired|open|running|installed|already|supported|working|ready|enabled|showing|listed|detected|returned)|"
            r"no\s+[a-z0-9_\-]+(?:\s+(?:is|are|was|were|found|seen|present|available|connected|paired|listed))?|"
            r"doesn'?t\s+(?:exist|show|appear|work|connect|open|match)|isn'?t\s+(?:found|seen|present|available|connected|paired|open|running|installed|visible|there)|"
            r"aren'?t\s+(?:found|seen|present|available|connected|paired|visible|there)|cannot\s+(?:find|be\s+found|see|connect|pair))\b",
            " ",
            scan_neg_low,
            flags=re.IGNORECASE,
        )
        scan_neg_cond_low = re.sub(r"\s+", " ", scan_neg_cond_low).strip()
        cl_excl = _extract_clause_exclusions(scan_neg_cond_low)
        for ex in cl_excl:
            if ex == "open_browser":
                if is_contrastive:
                    contrastive_browser_excl = True
                    continue
                non_contrastive_browser_excl = True
            if ex not in exclusions:
                exclusions.append(ex)

        is_neg = is_contrastive or bool(cl_excl) or bool(
            _NEGATION_LEAD_RE.search(scan_neg_cond_low)
            and re.search(
                r"\b(?:create|make|open|launch|run|execute|compile|save|export|write|delete|remove|build|generate|send|submit|post|publish|overwrite|replace)\b",
                scan_neg_cond_low,
            )
        )
        has_explicit_exec_suffix = bool(
            re.search(r"\b(?:and\s+(?:run|compile|execute|test)\s+it|compile\s+and\s+(?:run|execute|test))\b", scan_low)
        )
        has_explicit_doc_or_media_action = bool(
            re.search(
                r"\b(?:create|make|build|generate|prepare|draft|export|save|produce)\s+(?:a|an|the|my|me\s+a)?\s*(?:\w+\s+){0,3}"
                r"(?:pdf|powerpoint|pptx?|slides?|slide\s*deck|presentation|word(?:\s+doc(?:ument)?)?|docx?|excel|xlsx|spreadsheet|workbook|document|report|notes|study\s+guide)\b"
                r"|\b(?:open|launch|start)\s+(?:the\s+|my\s+)?(?:chrome|google\s+chrome|edge|microsoft\s+edge|firefox|brave|opera|browser|youtube|spotify|notepad|calculator|word|excel|powerpoint)\b"
                r"|\b(?:play|watch|stream)\s+(?:a\s+|the\s+|some\s+)?(?:video|song|music|track|podcast|audio)\b",
                scan_low,
            )
        )
        is_expl = (
            bool(_EXPLANATORY_CLAUSE_RE.search(scan_low))
            and not has_explicit_exec_suffix
            and not has_explicit_doc_or_media_action
        )

        # Data-structure concepts mentioning "delete/insert/remove" are educational unless targeting files/folders
        if (
            not has_explicit_doc_or_media_action
            and re.search(r"\b(?:linked[\s\-]?list|binary\s+tree|bst|avl|heap|node|array|stack|queue)\b", scan_low)
            and not re.search(
                r"\b(?:downloads|documents|desktop|folder|directory|\.[a-z0-9]{1,5}\b|[A-Za-z]:\\)\b",
                scan_low,
            )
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
            "contrastive": is_contrastive,
            "explanatory": is_expl,
            "exclusions": cl_excl,
        })
        if is_expl or is_neg:
            explanatory_parts.append(restored_cl)
        else:
            affirmative_parts.append(restored_cl)

    affirmative_text = ". ".join(affirmative_parts).strip()
    if contrastive_browser_excl and not non_contrastive_browser_excl:
        has_aff_browser_or_url = bool(_EXPLICIT_BROWSER_TOKEN_RE.search(affirmative_text)) or any(
            sp["kind"] in ("url", "domain") and sp["raw"] in affirmative_text for sp in spans
        )
        if not has_aff_browser_or_url and "open_browser" not in exclusions:
            exclusions.append("open_browser")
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
    has_comm = _has_comm_action(scan_aff, spans)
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
    _explicit_os_app_re = re.compile(
        r"\b(?:notepad|calculator|calc|explorer|file\s+explorer|windows\s+settings|ms-settings|task\s+manager|"
        r"powershell|cmd|terminal|command\s+prompt|paint|vscode|vs\s+code|slack|teams|discord|spotify|"
        r"whatsapp\s+desktop|outlook|word|excel|powerpoint|control\s+panel|registry|regedit)\b",
        re.IGNORECASE,
    )
    _is_pure_web_url_flow = bool(domain_or_url_spans) and not bool(_explicit_os_app_re.search(scan_low))
    has_app_control = bool(scan_aff) and not is_edu_code_only and ("open_app" not in exclusions) and (
        not _CONCEPTUAL_IDIOM_RE.search(scan_low)
        and bool(re.search(
            r"\b(?:open|launch|start|close|kill|minimize|maximize|focus|arrange)\s+(?:the\s+|my\s+)?"
            r"(?!https?://|localhost\b|\d+\.\d+\.|[a-z0-9\-]+\.(?:com|org|net|io|ai|co|dev|app|in|edu|gov|local|test|example)\b)"
            r"(?!website\b|site\b|webpage\b|url\b|page\b|chat\b|conversation\b|message\b|panel\b|controls\b|display\b|"
            r"settings\b|preferences\b|menu\b|modal\b|dialog\b|popup\b|dropdown\b|section\b|tab\b|"
            r"drawer\b|alerts?\b|notifications?\b|cart\b|quick\s+view\b|war\s+room\b|header\b|wizard\b|"
            r"command\s+palette\b|audit\s+log\b|edit\b|['\"])[A-Za-z0-9_.\-]+",
            scan_low,
        ))
        and (not _is_pure_web_url_flow or bool(re.search(r"\b(?:close|kill|minimize|maximize|focus|arrange)\s+(?:the\s+)?window\b", scan_low)))
    )
    has_setting_op = bool(scan_aff) and (not _is_pure_web_url_flow) and bool(
        re.search(
            r"\b(?:turn\s+(?:on|off|up|down)|enable|disable|toggle|switch\s+\w+\s+(?:on|off)|"
            r"(?:change|set|adjust|increase|decrease|raise|lower)\s+(?:the\s+|my\s+)?(?:settings?|theme|mode|preference|volume|sound|audio|brightness|wallpaper|background|display|resolution|bluetooth|wi[\-\s]?fi|hotspot|night\s+light|airplane\s+mode)|"
            r"(?:open|launch|go\s+to|show|check|inspect)\s+(?:the\s+|my\s+|windows\s+|system\s+)?(?:settings?|control\s+panel|device\s+manager|bluetooth|wi[\-\s]?fi|recycle\s+bin)|"
            r"(?:pair|unpair|scan\s+for|look\s+for|check(?:\s+(?:if|for))?|connect(?:\s+to)?|disconnect(?:\s+from)?|list|show)\b[^.!?\n]{0,45}\b(?:bluetooth|headphones?|earbuds?|headsets?|airpods?|speakers?|audio\s+devices?|wi[\-\s]?fi|hotspot|network)|"
            r"empty\s+(?:the\s+)?recycle\s+bin)\b",
            scan_low,
        )
    )
    has_visual = False
    if scan_aff:
        from core.intent_visual import classify_deliverables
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
        bool(has_setting_op or (has_app_control and (bool(_explicit_os_app_re.search(scan_low)) or (not has_domain_nav and not has_office)))),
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

    # 2. Deterministic Arithmetic & Physical Unit Conversions (zero AI)
    math_candidate = re.sub(
        r"^(?:please\s+)?(?:calculate|compute|eval(?:uate)?|calc|what\s+is)\s+",
        "",
        cmd,
        flags=re.IGNORECASE,
    ).rstrip("?=. ")
    val = safe_eval_math(math_candidate)
    if val is not None and any(op in math_candidate for op in ("+", "-", "*", "/", "%", "^")):
        try:
            val_str = str(val)
        except ValueError:
            val_str = ""
        if val_str:
            return IntentDecision(
                kind="deterministic_math",
                payload={
                    "expression": math_candidate,
                    "answer": f"`{math_candidate}` = **{val_str}**",
                    "route_confidence": RouteConfidence.HIGH_DETERMINISTIC,
                },
            )
    if (
        not has_attachments
        and not sem["explanatory_text"]
        and re.match(r"^(?:please\s+)?(?:convert\s+|what\s+is\s+)?-?\d+(?:\.\d+)?\s*[A-Za-z°/]+\s+(?:to|in|into|as)\s+[A-Za-z°/]+\??$", cmd, re.IGNORECASE)
    ):
        from core.math_verifier import convert_units_query
        u_res = convert_units_query(cmd)
        if u_res is not None:
            return IntentDecision(
                kind="deterministic_math",
                payload={
                    "expression": cmd,
                    "answer": u_res["fast_path_answer"],
                    "route_confidence": RouteConfidence.HIGH_DETERMINISTIC,
                },
            )

    # 2b. Deterministic Undo / Rollback Fast Path (zero AI)
    if (
        not has_attachments
        and "undo" not in exclusions
        and re.fullmatch(
            r"(?:please\s+)?(?:undo|revert|rollback|roll\s+back)\s+(?:the\s+|my\s+)?(?:last|latest|previous)\s+(?:file\s+)?(?:move|change|edit|operation|action|organize|overwrite)s?",
            aff.strip(" .!?"),
            re.IGNORECASE,
        )
    ):
        return IntentDecision(
            kind="deterministic_undo",
            payload={"route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
        )

    # 2c. Deterministic Named Routine Launch (zero AI)
    m_rout = re.fullmatch(
        r"(?:please\s+)?(?:run|execute|replay|start)\s+(?:the\s+)?(?:saved\s+)?(?:routine|workflow)\s+[\"'`]?([^\"'`\n]{2,80})[\"'`]?",
        aff.strip(" .!?"),
        re.IGNORECASE,
    )
    if m_rout and not has_attachments:
        return IntentDecision(
            kind="deterministic_routine",
            payload={"routine_name": m_rout.group(1).strip(), "route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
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

    # 4c. Deterministic Single-Step Desktop Window/App/OS-Settings Control (zero AI)
    if (
        not has_attachments
        and aff
        and not sem["explanatory_text"]
        and not sem["literal_payloads"]
        and not any(sp["kind"] in ("url", "domain", "email") for sp in (sem.get("protected_spans") or []))
    ):
        aff_core = _strip_polite_openers(aff).strip(" .!?")
        aff_low = aff_core.lower()

        # List available wallpapers / themes
        if re.search(r"\b(?:list|show|what(?:\s+are)?|get|available)\b.{0,20}\b(?:wallpapers?|desktop\s+backgrounds?|windows\s+themes?)\b", aff_low):
            return IntentDecision(
                kind="deterministic_desktop_action",
                payload={"action": "list_wallpapers", "route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
            )

        # Set desktop wallpaper (handles natural phrasing like "...change the wallpaper ... name is glow apply it")
        if (
            re.search(r"\b(?:wallpaper|desktop\s+background)\b", aff_low)
            and re.search(r"\b(?:change|set|apply|switch|use|update|make|put)\b", aff_low)
            and not re.search(r"\b(?:settings?\s+page|open\s+(?:wallpaper|background)\s+settings?)\b", aff_low)
        ):
            wp_target = ""
            m_path = re.search(r"([A-Za-z]:\\[^\s\"']+\.(?:jpg|jpeg|png|bmp|webp))", aff_core, re.IGNORECASE)
            if m_path:
                wp_target = m_path.group(1)
            else:
                # 1) Explicit "name is X" / "named X" / "called X" (strictest)
                m_wp = (
                    re.search(
                        r"\b(?:name\s+is|named|called|titled)\s+[\"']?([A-Za-z0-9 _\-.]{2,80}?)[\"']?(?:\s+(?:and\s+)?(?:apply|set|please|now|on\s+the\s+desktop|to\s+desktop)\b|[.,!?]|$)",
                        aff_core,
                        re.IGNORECASE,
                    )
                    # 2) "set/change wallpaper to/as X"
                    or re.search(
                        r"\b(?:wallpaper|background)\b[^,.!?]{0,45}?\b(?:to|as|:)\s+[\"']?([A-Za-z0-9 _\-.]{2,80}?)[\"']?(?:\s+(?:and\s+)?(?:apply|wallpaper|background|please|now|on\s+the\s+desktop)\b|[.,!?]|$)",
                        aff_core,
                        re.IGNORECASE,
                    )
                    # 3) "apply/use/set <X> wallpaper"
                    or re.search(
                        r"\b(?:apply|use|set)\s+(?:the\s+|my\s+)?[\"']?([A-Za-z0-9 _\-.]{2,60}?)[\"']?\s+(?:as\s+)?(?:my\s+|the\s+)?(?:desktop\s+)?(?:wallpaper|background)\b",
                        aff_core,
                        re.IGNORECASE,
                    )
                )
                if m_wp:
                    cand_wp = m_wp.group(1).strip(" .,:;\"'")
                    cand_wp = re.sub(
                        r"^(?:(?:the|my|a|an|desktop|wallpaper|background|theme|named|called|name|is|to|as|of|for|user)\s+)+",
                        "",
                        cand_wp,
                        flags=re.IGNORECASE,
                    ).strip()
                    cand_wp = re.sub(
                        r"(?:\s+(?:the|wallpaper|background|apply|it|please|now))+$",
                        "",
                        cand_wp,
                        flags=re.IGNORECASE,
                    ).strip()
                    if cand_wp and cand_wp.lower() not in ("desktop", "user", "it", "settings", "a", "new"):
                        wp_target = cand_wp
            if wp_target:
                return IntentDecision(
                    kind="deterministic_desktop_action",
                    payload={"action": "set_wallpaper", "wallpaper": wp_target, "route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
                )

        # Windows dark/light theme switching
        m_theme = re.search(
            r"\b(?:switch|change|set|turn\s+on|enable|activate|use|make\s+(?:windows|system))\b.{0,28}\b(?P<mode>dark|light)\s+(?:mode|theme)\b",
            aff_low,
        )
        if m_theme and not re.search(r"\b(?:aria|discord|slack|spotify|word|excel|notepad|terminal|vscode|vs\s+code|code|chrome|edge|firefox|browser|app|website|site|page)\b", aff_low):
            return IntentDecision(
                kind="deterministic_desktop_action",
                payload={"action": "set_theme", "mode": m_theme.group("mode").lower(), "route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
            )

        # Volume / mute controls
        if re.fullmatch(r"(?:mute|unmute|toggle\s+mute)(?:\s+(?:the\s+)?(?:system\s+|pc\s+|laptop\s+|computer\s+)?(?:volume|sound|audio))?", aff_low):
            return IntentDecision(
                kind="deterministic_desktop_action",
                payload={"action": "volume", "mode": "toggle_mute", "route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
            )
        m_vol = re.fullmatch(
            r"(?:turn\s+)?(?P<dir>increase|raise|turn\s+up|volume\s+up|louder|decrease|lower|turn\s+down|volume\s+down|quieter)"
            r"(?:\s+(?:the\s+)?(?:system\s+|pc\s+|laptop\s+)?(?:volume|sound|audio))?"
            r"(?:\s+by\s+(?P<amt>\d{1,3})\s*(?:%|percent|steps?|points?)?)?",
            aff_low,
        )
        if m_vol:
            dir_tok = m_vol.group("dir")
            v_mode = "up" if any(w in dir_tok for w in ("increase", "raise", "up", "louder")) else "down"
            raw_amt = m_vol.group("amt")
            if raw_amt:
                amt_int = int(raw_amt)
                steps_v = max(1, min(25, round(amt_int / 2))) if ("%" in aff_low or "percent" in aff_low) else max(1, min(25, amt_int))
            else:
                steps_v = 5
            return IntentDecision(
                kind="deterministic_desktop_action",
                payload={"action": "volume", "mode": v_mode, "amount": steps_v, "route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
            )

        # Open Windows Settings deep links (e.g. "open wifi settings", "open bluetooth settings", "open personalization")
        m_set = re.fullmatch(
            r"(?:open|launch|go\s+to|show)\s+(?:the\s+)?(?:windows\s+)?(?P<page>[a-z0-9\- ]{2,32}?)\s+settings?",
            aff_low,
        )
        if m_set:
            page_name = m_set.group("page").strip()
            from tools.windows_system import WINDOWS_SETTINGS_URIS
            if page_name in WINDOWS_SETTINGS_URIS or any(k in page_name for k in ("wifi", "wi-fi", "bluetooth", "display", "sound", "audio", "update", "battery", "power", "storage", "privacy", "network", "wallpaper", "background", "personaliz", "theme", "color", "lock", "taskbar", "apps", "mouse", "keyboard", "touchpad", "time", "language", "accessibility", "notification", "gaming", "about", "account", "defender", "security")):
                return IntentDecision(
                    kind="deterministic_desktop_action",
                    payload={"action": "open_settings", "app_name": page_name, "route_confidence": RouteConfidence.HIGH_DETERMINISTIC},
                )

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
        r"^(?:please\s+)?run\s+(?:this\s+)?(?P<lang>python|py|c\+\+|cpp|c)\s+(?:code|snippet|program)[^`\n]*:?\s*\n+```[a-zA-Z0-9_+#-]*\n(?P<code>[\s\S]+?)\r?\n?```\s*$",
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


def extract_requested_save_dir(command: str) -> str:
    """
    Resolve explicit user folder destinations in natural phrasing
    (e.g. 'save it on the desktop', 'in my downloads', 'to Documents') -> canonical sandbox folder name or ''.
    """
    raw = str(command or "").strip().lower()
    if not raw:
        return ""
    # Explicit drive path is handled downstream by Sandbox.resolve_safe_path
    if re.search(r"[a-z]:\\", raw):
        return ""
    m = re.search(
        r"(?:\b(?:save|put|write|store|export|keep|place|output|create|make)\b[^.!?\n]{0,48}\b(?:to|in|into|on|onto|inside|at)\s+(?:the\s+|my\s+)?(?<!remote\s)(?P<f1>desktop|downloads|documents|workspace)(?:\s+(?:folder|directory))?\b"
        r"(?!\s+(?:protocol|app|application|environment|shortcut|ui|computer|pc|version)\b)"
        r"|\b(?:on|in|onto|to)\s+(?:the\s+|my\s+)(?<!remote\s)(?P<f2>desktop|downloads)\b"
        r"(?!\s+(?:protocol|app|application|environment|shortcut|ui|computer|pc|version)\b)"
        r"|\b(?:save|put|write|store|export|keep|place|output)\b[^.!?\n]{0,36}\b(?:to|in|into|on|onto)\s+(?<!remote\s)(?P<f3>desktop|downloads)\b"
        r"(?!\s+(?:protocol|app|application|environment|shortcut|ui|computer|pc|version)\b))",
        raw,
        re.IGNORECASE,
    )
    if not m:
        return ""
    folder = str(m.group("f1") or m.group("f2") or m.group("f3") or "").strip().lower()
    return {
        "desktop": "Desktop",
        "downloads": "Downloads",
        "documents": "Documents",
        "workspace": "Workspace",
    }.get(folder, "")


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
        r"\b(?:create|make|build|generate|prepare|draft|write|export|save|produce|convert|render|compile|typeset|add|edit|append|update|insert|format)\b",
        eff_l,
    ))
    analysis_only_cue = bool(re.search(
        r"\b(?:solve|answer|explain|summar(?:y|ize)|extract|read|inspect|analy[sz]e|list|from\s+(?:the\s+)?(?:attached|uploaded|this|that)\s+(?:pdf|docx|xlsx|file|document))\b",
        eff_l,
    ))
    explicit_output_phrase = bool(re.search(
        r"(?:\b(?:create|make|build|generate|prepare|draft|export|save|produce|convert|render|compile|typeset)\b[^.!?\n]{0,40}"
        r"\b(?:word|docx|powerpoint|presentation|pptx?|excel|xlsx|pdf|slides|slide\s*deck|workbook|spreadsheet|report|document)\b"
        r"|\b(?:save|export|write|output)\s+(?:it\s+|the\s+\w+\s+)?(?:as|to|in|on|into)\s+(?:a\s+)?(?:new\s+)?(?:pdf|word|docx|pptx?|xlsx|powerpoint|spreadsheet)\b"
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
            (
                re.search(r"\b(?:powerpoint|presentation|pptx?|slide\s*deck|slides)\b|\.(?:pptx?|ppt)\b", eff_l)
            )
            and (create_or_edit_verb or re.search(r"\b(?:\d+\s*[-\s]?\s*slides?|pptx?)\b|\.(?:pptx?|ppt)\b", eff_l))
            and not analysis_only_cue
        )
    )
    has_pdf = (
        "create_pdf" not in excl
        and "create_document" not in excl
        and bool(
            re.search(
                r"\b(?:pdf\s+doc(?:ument)?|revision\s+pdf|save\s+as\s+pdf|export\s+(?:to|as)\s+pdf|"
                r"as\s+(?:a\s+)?pdf|in\s+pdf(?:\s+format)?|"
                r"(?:create|make|build|generate|prepare|draft|write|produce|render|compile|typeset)\s+(?:me\s+)?(?:a\s+|an\s+|the\s+)?(?:[\w\-]+\s+){0,4}pdf)\b",
                eff_l,
            )
            or (".pdf" in eff_l and create_or_edit_verb and not has_attachments)
        )
    )
    return has_word or has_excel or has_ppt or has_pdf


def detect_document_request(command: str, has_attachments: bool = False) -> DocumentRequestSpec | None:
    """
    Identify self-contained Word, PDF, or PowerPoint creation (or open-Word edit) requests
    that can execute cleanly via the deterministic direct document pipeline
    (skipping multi-turn ReAct tool-calling overhead while resolving requested save folders).
    Honors negations and explanatory clauses so 'Don't create a PDF. Explain it here.' never creates a file.
    """
    sem = analyze_command_semantics(command, has_attachments=has_attachments)
    cmd = sem["normalized"]
    aff = sem["affirmative_text"]
    exclusions = set(sem["exclusions"])
    if not aff or has_attachments:
        return None
    cmd_l = aff.lower()

    # Multi-tool / non-prose workflows stay on the full ReAct orchestrator (avoid rejecting topic words like HTTP, browser caching, Linux directory structure, python script security)
    if re.search(
        r"\b(?:search\s+(?:the\s+web|online|google|youtube|files?|folders?|my\b|for\s+files?)|"
        r"research\s+(?:online|the\s+web|and\s+(?:create|make|write|prepare|build|generate))|"
        r"(?:search|browse|scrape|open)\s+(?:the\s+)?web\b|\bweb\s+(?:search|scraping)\b|"
        r"(?:search|research|look\s+up|find|browse)\s+online\b|"
        r"(?:open|launch|in|via|using)\s+(?:the\s+|a\s+)?browser\b|"
        r"(?:open|launch|play|watch|check)\s+youtube\b|"
        r"https?://|"
        r"organize\s+(?:my\s+|the\s+)?(?:files?|folders?|downloads|desktop|documents|directory)\b|"
        r"(?:clean|sort|move|rename|delete|list|scan|check|from|in)\s+(?:my\s+|the\s+|this\s+|that\s+)?(?:folder|directory)\b|"
        r"\b(?:compile|gcc|g\+\+)\s+(?:and\s+run|it|the|my|a)\b|\b(?:run|execute)\s+(?:this|the|a|my)\s+(?:python\s+script|c\s+program|c\+\+\s+program|code|script)\b|"
        r"\btest\s+case(?:s)?\s+(?:on|in|for\s+my)\b|"
        r"take\s+(?:a\s+)?screenshot|send\s+(?:a\s+)?whatsapp|open\s+whatsapp|"
        r"excel|spreadsheet|read\s+(?:the\s+|my\s+|this\s+|that\s+)?(?:file|pdf|doc(?:ument)?|docx|xlsx|csv|txt)\b|"
        r"summarize\s+the\s+file|from\s+my|attached)\b"
        r"|\.(?:xlsx)\b",
        cmd_l,
    ):
        return None

    strict_create_verb = bool(re.search(
        r"\b(?:create|make|build|prepare|generate|draft|write|export|save|produce|convert|render|compile|typeset|add|edit|append|update|insert|format)\b",
        cmd_l,
    ))
    create_or_edit_verb = strict_create_verb or bool(re.search(r"\bopen\b", cmd_l))
    is_existing_file_lookup = bool(
        re.search(
            r"\b(?:check|find|search(?:\s+for)?|locate|look\s+for|list|exists?|doesn'?t\s+exist|if\s+missing|if\s+not\s+found)\b",
            cmd_l,
        )
        and not strict_create_verb
    )
    if is_existing_file_lookup:
        return None
    wants_ppt = (
        "create_pptx" not in exclusions
        and "create_document" not in exclusions
        and bool(
            (
                re.search(r"\b(?:powerpoint|presentation|pptx?|slide\s*deck|pitch\s*deck|slides)\b|\.(?:pptx?|ppt)\b", cmd_l)
                and (strict_create_verb or re.search(r"\b(?:\d+\s*[-\s]?\s*slides?|pptx?)\b", cmd_l))
            )
        )
    )
    wants_pdf = (
        "create_pdf" not in exclusions
        and "create_document" not in exclusions
        and bool(
            re.search(
                r"\b(?:pdf\s+doc(?:ument)?|revision\s+pdf|save\s+as\s+pdf|export\s+(?:to|as)\s+pdf|"
                r"as\s+(?:a\s+)?pdf|in\s+pdf(?:\s+format)?|"
                r"(?:create|make|build|generate|prepare|draft|write|produce|render|compile|typeset)\s+(?:me\s+)?(?:a\s+|an\s+|the\s+)?(?:[\w\-]+\s+){0,4}pdf)\b",
                cmd_l,
            )
            or (".pdf" in cmd_l and strict_create_verb)
        )
    )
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
            or (not wants_pdf and not wants_ppt and bool(re.search(r"\b(?:create|make|prepare|generate|draft|write)\s+(?:a|an|me)?\s*(?:[\w\-]+\s+){0,3}(?:study\s+notes|notes)\b", cmd_l)))
            or (
                not wants_ppt
                and not wants_pdf
                and not re.search(r"\b(?:bug|error|crash|test|status|incident|progress)\s+report\b", cmd_l)
                and re.search(
                    r"\b(?:create|make|build|prepare|generate|draft|write)\s+(?:a|an|me)?\s*(?:[\w\-]+\s+){0,4}(?:report|study\s+guide|whitepaper|proposal|memo|brief)\b",
                    cmd_l,
                )
            )
        )
    )
    if not wants_word and not wants_pdf and not wants_ppt:
        return None

    doc_type = "pptx" if (wants_ppt and not wants_word and not wants_pdf) else ("pdf" if (wants_pdf and not wants_word) else "docx")

    # Distinguish editing an already-open active Word document vs creating/opening a new file
    edit_active_word = bool(
        doc_type == "docx"
        and (
            re.search(r"\b(?:currently\s+open|already\s+open|active\s+word|existing\s+open)\s+(?:word\s+)?doc(?:ument)?\b", cmd_l)
            or re.search(r"\b(?:into|to)\s+(?:my|the)\s+open\s+word\b", cmd_l)
        )
        and "blank" not in cmd_l
    )

    # Modify-slide revisions stay on modify_pptx_slide handler
    if doc_type == "pptx" and re.search(r"\b(?:modify|edit|update|change|revise|replace)\s+slide\s+#?\d+\b", cmd_l):
        return None

    # Mask topic noun idioms (e.g. 'open source', 'product launch', 'display technologies') before checking open_app
    _open_app_scan = re.sub(
        r"\b(?:open[\s\-]+source|open[\s\-]+ended|open[\s\-]+question|open[\s\-]+access|open[\s\-]+standard|"
        r"(?:product|market|brand|project|campaign|rocket|satellite|soft)\s+launch|launch\s+(?:event|strategy|plan|phase|date)|"
        r"display\s+(?:technologies|technology|tech|panel|screen|port|driver|adapter|resolution|settings?)|"
        r"(?:slide|talk|tv|trade|fashion|road)\s+show)\b",
        " ",
        cmd_l,
    )
    open_app = bool(re.search(r"\b(?:open|launch|show|display)\b", _open_app_scan))

    from core.doc_formatting import build_validated_document_metadata, extract_document_numerics

    numerics = extract_document_numerics(cmd)
    slide_count: Optional[int] = None
    if doc_type == "pptx" and numerics.get("slide_count") is not None:
        slide_count = max(2, min(30, int(numerics["slide_count"])))
    page_count: Optional[int] = numerics.get("page_count")
    speaker_count: Optional[int] = numerics.get("speaker_count")
    duration_minutes: Optional[int] = numerics.get("duration_minutes")
    example_count: Optional[int] = numerics.get("example_count")

    style = "slides" if doc_type == "pptx" else "notes"
    if doc_type != "pptx":
        if "report" in cmd_l:
            style = "report"
        elif "essay" in cmd_l:
            style = "essay"
        elif "summary" in cmd_l:
            style = "summary"

    length = "medium"
    if (
        any(k in cmd_l for k in ("detailed", "comprehensive", "in-depth", "thorough", "complete", "monograph", "1500", "long"))
        or (page_count is not None and page_count >= 4)
        or (example_count is not None and example_count >= 3)
    ):
        length = "long"
    elif any(k in cmd_l for k in ("short", "brief", "concise", "quick")):
        length = "short"

    save_dir = extract_requested_save_dir(command)

    # Extract explicit filename if provided (e.g. "named foo.docx" or "Desktop/deck.pptx")
    filename_hint = ""
    m_file = re.search(r"([A-Za-z0-9_\-./\\:]+\.(?:docx|pdf|pptx?))\b", cmd, re.IGNORECASE)
    if m_file:
        filename_hint = m_file.group(1)
        if filename_hint.lower().endswith(".ppt"):
            filename_hint += "x"
        if save_dir and not any(sep in filename_hint for sep in ("/", "\\", ":")):
            filename_hint = f"{save_dir}/{filename_hint}"

    meta = build_validated_document_metadata(
        cmd,
        doc_type=doc_type,
        style=style,
        explicit_title="",
        save_dir=save_dir,
    )
    topic = meta.clean_title

    wants_visuals = (doc_type == "pptx") or bool(
        re.search(
            r"\b(?:with|including|include|add|using|containing|show(?:ing)?)\s+(?:\w+\s+){0,5}(?:diagrams?|charts?|graphs?|plots?|visuals?|figures?|illustrations?|images?|photos?|pictures?)\b"
            r"|\b(?:diagrams?|charts?|graphs?|plots?|figures?|illustrations?|visuals?)\s+(?:are\s+|should\s+be\s+)?(?:shown|included|added|embedded|drawn|displayed)\b"
            r"|\band\s+(?:diagrams?|charts?|graphs?|plots?|figures?|illustrations?)\b",
            cmd_l,
        )
    )

    return DocumentRequestSpec(
        doc_type=doc_type,
        topic=topic,
        style=style,
        length=length,
        open_app=open_app,
        edit_active_word=edit_active_word,
        slide_count=slide_count,
        filename_hint=filename_hint,
        wants_visuals=wants_visuals,
        save_dir=save_dir,
        clean_title=meta.clean_title,
        short_header=meta.short_header,
        filename_stem=meta.filename_stem,
        page_count=page_count,
        speaker_count=speaker_count,
        duration_minutes=duration_minutes,
        example_count=example_count,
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
    Build a clean, concise, Windows-safe descriptive filename (<= 48 char stem) from validated metadata.
    Never leaks raw command instructions or clips arbitrarily mid-word.
    """
    from core.doc_formatting import make_clean_filename_stem

    ext = "." + str(doc_type or "docx").lstrip(".").lower()
    stem = make_clean_filename_stem(
        title or "",
        topic=topic or "",
        doc_type=doc_type,
        style=style,
        max_chars=48,
    )
    return f"{stem}{ext}"


# ── Named Entity Extraction & Contextual Resolution ───────────────────────────

_KNOWN_BROWSER_NAMES = {
    "google chrome": "Google Chrome",
    "chrome": "Google Chrome",
    "microsoft edge": "Microsoft Edge",
    "edge": "Microsoft Edge",
    "firefox": "Mozilla Firefox",
    "brave": "Brave",
    "opera": "Opera",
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
    for pat, etype in (
        *[(p, "") for p in chan_patterns],
        (re.compile(r"\b(?:play|watch|stream|listen\s+to)\s+(?:the\s+|a\s+|an\s+)?(?:song|video|music|track|podcast|audio)?\s*([^.,;\n]{2,90}?)(?:\s+(?:on|in)\s+[A-Za-z0-9.\-]+\s*$|\s*$)", re.IGNORECASE), "media_title"),
    ):
        m = pat.search(cmd)
        if m:
            candidate = re.sub(r"^(?:a\s+video\s+from|the\s+|channel\s+|a\s+song\s+(?:called|named)\s+)", "", m.group(1).strip(), flags=re.IGNORECASE).strip()
            if etype == "media_title":
                # Preserve exact artist & track words while removing connector noise like "song from" / "on youtube"
                candidate = re.sub(r"\s+\b(?:on|in)\s+(?:youtube|youtu\.be|spotify|chrome|edge|browser)\b.*$", "", candidate, flags=re.IGNORECASE).strip()
                candidate = re.sub(r"\s+\b(?:song|video|music|track|podcast)\s+(?:from|by)\b", " ", candidate, flags=re.IGNORECASE).strip()
                candidate = re.sub(r"\s+", " ", candidate).strip(" .?!\"'`")
            if candidate and candidate.lower() not in ("youtube", "spotify", "chrome", "edge", "a video", "video", "song", "music", "track", "it", "this", "that"):
                resolved_type = etype or ("media_title" if ("called" in pat.pattern or "song" in pat.pattern) else "youtube_channel")
                if not any(e.entity_type in ("youtube_channel", "media_title") for e in entities):
                    _add(candidate, resolved_type, "explicit creator/media phrase")

    # 2b. Generalized recipient / target conversation entity (independent of platform)
    masked_cmd, _ = mask_protected_spans(cmd)
    masked_norm = _apply_typo_replacements(masked_cmd)
    recipient = _extract_recipient_candidate(cmd, masked_norm, spans)
    if recipient:
        _add(recipient, "recipient", "target conversation/recipient")

    # 3. Services & URLs (canonical service names take precedence over bare domain spans)
    known_svcs: set[str] = set()
    for pat, svc in _KNOWN_SERVICE_PATTERNS:
        if pat.search(cmd):
            _add(svc, "service", "target platform")
            known_svcs.add(svc.lower())
    for sp in spans:
        if sp["kind"] == "domain":
            dom_low = str(sp["raw"] or "").lower()
            dom_stem = dom_low.split(".", 1)[0]
            if any(dom_stem == ks or dom_stem in ks for ks in known_svcs):
                continue
            _add(sp["raw"], "service", "target domain service")
    # Also extract arbitrary .com/.org/.in/.edu/.io domains (e.g., .in which span stopword guard may skip)
    for m_dom in re.finditer(r"(?<![A-Za-z0-9_@/\-])([A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?)*\.(?:com|org|in|edu|io))(?![A-Za-z0-9_])", cmd, re.IGNORECASE):
        dom_raw = m_dom.group(1)
        dom_low = dom_raw.lower()
        dom_stem = dom_low.split(".", 1)[0]
        if dom_stem in ("java", "javax", "self", "cls", "app", "file", "config", "input", "output", "std"):
            continue
        if any(dom_stem == ks or dom_stem in ks for ks in known_svcs):
            continue
        _add(dom_raw, "domain", "target domain")
        _add(dom_raw, "service", "target domain service")

    # 4. Applications with disambiguation (ignore browsers strictly negated e.g. 'not edge', 'do not open chrome')
    for key, canon in _KNOWN_BROWSER_NAMES.items():
        for m_br in re.finditer(rf"\b{re.escape(key)}\b", cmd_l):
            before_br = cmd_l[max(0, m_br.start() - 28):m_br.start()]
            if re.search(r"\b(?:not|except|instead\s+of|rather\s+than|don'?t\s+(?:use|open)|do\s+not\s+(?:use|open)|never\s+(?:use|open))\s+(?:the\s+)?$", before_br):
                continue
            _add(canon, "application", "browser application")
            break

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
    noise = {
        "a", "an", "the", "chat", "message", "msg", "text", "someone", "user", "contact", "it", "this", "that",
        "whatsapp", "telegram", "discord", "slack", "teams", "instagram", "youtube", "gmail", "outlook", "email",
        "browser", "chrome", "edge", "firefox",
    }
    for pat in pats:
        m = pat.search(scan)
        if m:
            cand = restore_protected_spans(m.group(1).strip(" ,.;:!?\"'"), spans)
            if cand and "__ARIASPAN" not in cand:
                cl = cand.lower()
                if cl in noise or re.match(r"^(?:on|via|in|using|from|about|with|for|at)\b", cl):
                    continue
                # Reject if candidate is purely the domain itself
                if not any(sp["kind"] in ("domain", "url") and sp["raw"].lower() == cl for sp in spans):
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
                r"\b(?:the\s+message\s+(?:will\s+be|should\s+be|is)|saying|with\s+(?:message|text)|message\s*:)\s+([^\n.;!?]+?)(?=\s*(?:,\s*(?:but\b|and\s+(?:don'?t|do\s+not)\b|(?:don'?t|do\s+not)\s+(?:send|submit|post|publish|hit\s+send|press\s+send)\b)|\bbut\b|\band\s+(?:don'?t|do\s+not)\b|$))",
                sem.get("affirmative_text") or raw,
                re.IGNORECASE,
            )
            if m_say:
                msg_payload = m_say.group(1).strip(" \"'")
        transmit = not bool(exclusions & {"send_message", "submit_form"})
        _dom_scheme = "http" if re.match(r"^(?:localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)(?::|/|$)", dom_ent or "", re.IGNORECASE) else "https"
        return {
            "kind": "communication",
            "service": url_ent or dom_ent or svc_ent or app_ent,
            "target_url": url_ent or (f"{_dom_scheme}://{dom_ent}" if dom_ent and not dom_ent.startswith("http") else dom_ent),
            "target_app": app_ent,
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

    _dom_scheme = "http" if re.match(r"^(?:localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)(?::|/|$)", dom_ent or "", re.IGNORECASE) else "https"
    return {
        "kind": "general_operation",
        "target_url": url_ent or (f"{_dom_scheme}://{dom_ent}" if dom_ent and not dom_ent.startswith("http") else dom_ent),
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
    r"(?:(?:of|for|about|showing|depicting)\s+(?:this|that|it|the)(?:\s+(?:[a-z]+)){0,2})?"
    r"(?:\s+(?:in\s+(?:the\s+)?chat|here|please|now))?(?:\s*,?\s*(?:(?:i\s+)?(?:don'?t|do\s+not)\s+(?:want|need)\s+(?:any\s+)?code|no\s+code|without\s+code))?[?!. ]*$",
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
    topic = strip_visual_modifiers(topic) or topic
    if not topic or topic.lower() in ("this", "that", "it", "this stuff", "assistant", "user", "system"):
        return ""
    return topic[:100]


_TOPIC_ACTION_STRIP_RE = re.compile(
    r"\b(?:yes|yeah|ok|okay|please|pls|plz|can|could|would|will|you|u|me|us|i|want|need|like|to|do|show|tell|"
    r"explain|teach|help|understand|give|make|create|build|generate|render|draw|plot|graph|chart|diagrams?|diagrammatic(?:ally)?|"
    r"flowchart|visual(?:ly)?|visuali[sz](?:e|ation|ations)|illustrat(?:e|es|ed|ing|ions?|ive)|schematics?(?:ally)?|"
    r"pictorial(?:ly)?|sketch(?:es)?|figures?|represent|representation|aids?|interactive|dynamic|slider|sliders|widget|explorer|simulator|"
    r"example|sample|simple|basic|easy|ez|an|a|the|of|for|on|about|with|using|via|from|in|and|or|too|"
    r"another|new|previous|prior|earlier|same|above|this|that|these|those|it|its|stuff|thing|one|version|mode|"
    r"change|adjust|modify|update|increase|decrease|double|halve|tune|set|solve|answer|summar(?:y|ize)|read|extract)\b",
    re.IGNORECASE,
)

_ANAPHORIC_FOLLOWUP_TOKENS = frozenset({
    "this", "that", "these", "those", "it", "its", "stuff", "thing", "same", "previous", "prior", "earlier", "above", "one",
    "graph", "plot", "chart", "curve", "diagram", "diagrams", "diagrammatic", "diagrammatically",
    "flowchart", "widget", "explorer", "interactive", "representation", "visual", "visually", "visualization",
    "illustration", "illustrations", "illustrate", "illustrative", "schematic", "sketch", "figure", "figures",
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
    ctx_str = context_text if isinstance(context_text, str) else ""
    if not ctx_str.strip() and not anchors:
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


