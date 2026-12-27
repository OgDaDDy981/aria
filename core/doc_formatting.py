"""
ARIA — Authoritative Document Metadata, Rich-Text/Math Normalization,
KaTeX Equation Rendering & Measured Box-Fit Layout Engine.

Enforces permanent class-wide invariants across .pptx, .docx, and .pdf:
  1. Structured Document Metadata extraction with zero prompt-instruction leakage
  2. Unit-bound numeric parsing (slides vs speakers vs duration vs examples)
  3. Unified LaTeX-to-Unicode / Office sub-superscript runs + offline KaTeX PNG rendering
  4. Measured glyph-metric box fit + ban on mid-sentence truncation
  5. Fail-closed on-disk XML / PDF audit checks shared with core.verifier
"""
from __future__ import annotations

import html
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageDraw, ImageFont

from config import SCREENSHOT_TEMP_DIR, WEB_DIR
from memory.logger import logger

# ─── Number Words & Unit-Bound Numeric Parsing ───────────────────────────────

_NUMBER_WORDS: dict[str, int] = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "fifteen": 15, "twenty": 20, "thirty": 30,
}

_NUM_PAT = r"(?:\d{1,3}|" + "|".join(_NUMBER_WORDS.keys()) + r")"


def _parse_num_token(tok: str) -> Optional[int]:
    s = str(tok or "").strip().lower()
    if s.isdigit():
        return int(s)
    return _NUMBER_WORDS.get(s)


def extract_document_numerics(command: str) -> dict[str, Optional[int]]:
    """
    Strictly bind numbers only to their syntactic units:
      - slide_count: ONLY numbers attached to slides/slide-deck (never "slide 3", never speakers/minutes/examples)
      - page_count: ONLY numbers attached to pages (never "page 3")
      - speaker_count: speakers / presenters / panelists / team members / people
      - duration_minutes: minutes / mins / hours -> minutes
      - example_count: examples / case studies / problems / scenarios
    """
    low = str(command or "").strip().lower()
    if not low:
        return {
            "slide_count": None,
            "page_count": None,
            "speaker_count": None,
            "duration_minutes": None,
            "example_count": None,
        }

    slide_count: Optional[int] = None
    m_sl = (
        re.search(rf"(?<!slide\s)(?<!#)\b({_NUM_PAT})\s*[-\s]?\s*slides?(?:\s+long|\s+total)?\b", low)
        or re.search(rf"\b(?:deck|presentation|powerpoint|pptx)\s+(?:with|of|having)\s+({_NUM_PAT})\s+slides?\b", low)
        or re.search(rf"\b({_NUM_PAT})[\s-]+slide\s+(?:deck|presentation|powerpoint)\b", low)
    )
    if m_sl:
        v = _parse_num_token(m_sl.group(1))
        if v is not None and 2 <= v <= 40:
            slide_count = v

    page_count: Optional[int] = None
    m_pg = (
        re.search(rf"(?<!page\s)(?<!#)\b({_NUM_PAT})\s*[-\s]?\s*pages?(?:\s+long|\s+total)?\b", low)
        or re.search(rf"\b(?:report|document|pdf|docx|notes)\s+(?:with|of|having)\s+({_NUM_PAT})\s+pages?\b", low)
    )
    if m_pg:
        v = _parse_num_token(m_pg.group(1))
        if v is not None and 1 <= v <= 100:
            page_count = v

    speaker_count: Optional[int] = None
    m_sp = (
        re.search(rf"\b({_NUM_PAT})\s*[-\s]?\s*(?:speakers?|presenters?|co[\-\s]?presenters?|panelists?|people|team\s+members?)\b", low)
        or re.search(rf"\b(?:for|by|with|across|between)\s+(?:a\s+)?(?:group|team|panel)\s+of\s+({_NUM_PAT})\b", low)
    )
    if m_sp:
        v = _parse_num_token(m_sp.group(1))
        if v is not None and 1 <= v <= 20:
            speaker_count = v

    duration_minutes: Optional[int] = None
    m_min = re.search(rf"\b({_NUM_PAT})\s*[-\s]?\s*(?:minutes?|mins?)\b|\b(\d+)\s*[-\s]?\s*min\b(?!\s*(?:width|height|value|score))", low)
    if m_min:
        raw_tok = m_min.group(1) or m_min.group(2) or ""
        v = _parse_num_token(raw_tok)
        if v is not None and 1 <= v <= 600:
            duration_minutes = v
    else:
        m_hr = re.search(r"\b(\d+(?:\.\d+)?)\s*[-\s]?\s*hours?\b", low)
        if m_hr:
            try:
                mins = int(round(float(m_hr.group(1)) * 60))
                if 10 <= mins <= 600:
                    duration_minutes = mins
            except ValueError:
                pass

    example_count: Optional[int] = None
    m_ex = re.search(
        rf"\b({_NUM_PAT})\s*[-\s]?\s*(?:real[\-\s]?world\s+|practical\s+|worked\s+|concrete\s+)?(?:examples?|case\s+studies|use\s+cases?|problems?|scenarios?)\b",
        low,
    )
    if m_ex:
        v = _parse_num_token(m_ex.group(1))
        if v is not None and 1 <= v <= 30:
            example_count = v

    return {
        "slide_count": slide_count,
        "page_count": page_count,
        "speaker_count": speaker_count,
        "duration_minutes": duration_minutes,
        "example_count": example_count,
    }


# ─── Invariant 1: Structured Document Metadata Extraction & Guard ─────────────

@dataclass
class DocumentMetadata:
    """Validated, prompt-leakage-free metadata for any generated artifact."""
    clean_title: str
    short_header: str
    filename_stem: str
    target_directory: str = ""
    doc_type: str = "docx"
    style: str = "notes"


_PROMPT_LEAKAGE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:can\s+you|could\s+you|would\s+you|please\s+(?:make|create|write|build|save|include|add)|help\s+me|i\s+(?:want|need)\s+(?:you\s+)?to)\b", re.I),
    re.compile(r"\b(?:save|put|store|write|export|place)\s+(?:it|this|that|the\s+(?:file|deck|presentation|pptx?|ppt|document|doc|report|notes|slides|pdf|workbook|spreadsheet))?\s*(?:to|in|into|on|onto|at)\s+(?:the\s+|my\s+)?(?:desktop|downloads|documents|workspace|laptop)\b", re.I),
    re.compile(r"\b(?:cleanly|neatly)\s+(?:on|in|to)\s+(?:the\s+|my\s+)?(?:desktop|downloads|documents|laptop)\b", re.I),
    re.compile(r"\b(?:totaling|lasting)\s+\d+\s*(?:minutes?|mins?|hours?)\b", re.I),
    re.compile(r"\bfor\s+\d+\s+(?:speakers?|presenters?|panelists?|people)\b", re.I),
    re.compile(r"\b(?:create|make|prepare|build|generate|draft)\s+(?:a|an|the)?\s*(?:powerpoint|pptx?|ppt|presentation|slide\s*deck|word\s+doc|pdf\s+doc)\b", re.I),
    re.compile(r"\b(?:make\s+it\s+(?:attractive|professional|clean|simple|concise|detailed)|make\s+sure\b|teaches?\s+well\b|which\s+is\s+(?:visually|a\s+detailed|detailed)|looks?\s+like\s+an?\b|the\s+topic\s+will\s+be\b|explaining\s+me|do\s+this\s+on\s+my\s+laptop|please\s+include)\b", re.I),
)

_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

_ACRONYM_PRESERVE = {
    "ai", "ml", "dl", "nlp", "llm", "llms", "gpu", "cpu", "vram", "ram", "api", "sql",
    "html", "css", "json", "xml", "pdf", "docx", "pptx", "xlsx", "dna", "rna", "mri",
    "iot", "ev", "dc", "ac", "rl", "bst", "avl", "dfs", "bfs", "os", "tcp", "ip",
    "http", "https", "usb", "led", "oled", "hvac", "lidar", "radar", "nasa", "isro",
    "gdp", "roi", "kpi", "b2b", "b2c", "saas", "risc-v", "fpga", "asic", "cmos",
    "mosfet", "igbt", "fft", "dft", "pid", "qkd", "qc", "usa", "uk", "eu", "un",
}

_TITLE_LOWER_JOINERS = {"and", "or", "of", "in", "on", "to", "for", "with", "vs", "via", "the", "a", "an", "from", "by", "as", "into"}

_META_FILLER_TOKENS = {
    "a", "an", "the", "and", "or", "then", "that", "this", "it", "for", "on", "of", "in", "to", "at",
    "about", "regarding", "into", "inside", "with", "using", "via", "concept", "topic", "subject",
    "word", "blank", "blanked", "document", "doc", "docx", "pdf", "powerpoint", "pptx", "ppt",
    "excel", "xlsx", "presentation", "deck", "slides", "slide", "spreadsheet", "workbook", "pitch",
    "can", "you", "could", "would", "please", "pls", "plz", "hey", "aria", "create", "make", "open",
    "generate", "write", "draft", "prepare", "build", "add", "explain", "explaining", "cover", "covering",
    "detailed", "comprehensive", "formatted", "messy", "informal", "formal", "attractive", "professional",
    "publication", "grade", "clean", "cleanly", "neat", "neatly", "simple", "most", "way", "file", "ms",
    "microsoft", "save", "saved", "store", "export", "put", "place", "desktop", "downloads", "documents",
    "workspace", "laptop", "folder", "directory", "my", "our", "me", "us", "totaling", "lasting",
    "speakers", "speaker", "presenters", "presenter", "minutes", "minute", "mins", "min", "hours", "hour",
    "examples", "example", "real", "world", "equations", "diagrams", "charts", "visuals", "images",
    "pictures", "photos", "notes", "report", "summary", "essay", "guide", "speaker", "talking", "points",
}


def has_prompt_leakage(text: str) -> tuple[bool, str]:
    """Return True + reason if text looks like leaked user prompt instructions rather than a document title/header."""
    s = re.sub(r"\s+", " ", str(text or "").strip())
    if not s:
        return True, "Empty title/header"
    for pat in _PROMPT_LEAKAGE_PATTERNS:
        m = pat.search(s)
        if m:
            return True, f"Prompt instruction leakage detected ('{m.group(0)}')"
    if len(s) > 105:
        return True, f"Title exceeds maximum concise length ({len(s)} chars)"
    return False, ""


def _smart_title_case(phrase: str) -> str:
    words = [w for w in re.split(r"\s+", phrase.strip()) if w]
    out: list[str] = []
    for idx, w in enumerate(words):
        prefix = ""
        suffix = ""
        m = re.match(r"^([^A-Za-z0-9]*)(.*?)([^A-Za-z0-9]*)$", w)
        if m:
            prefix, core, suffix = m.group(1), m.group(2), m.group(3)
        else:
            core = w
        low = core.lower()
        if not core:
            out.append(w)
            continue
        if low in _ACRONYM_PRESERVE:
            c = core.upper() if "-" not in core else "-".join(p.upper() if len(p) <= 4 else p.capitalize() for p in core.split("-"))
        elif re.search(r"[A-Z].*[A-Z]|[a-z][A-Z]", core):
            c = core  # Preserve existing CamelCase / mixed technical casing like PyTorch, RISC-V, LaTeX
        elif idx > 0 and idx < len(words) - 1 and low in _TITLE_LOWER_JOINERS:
            c = low
        else:
            c = core.capitalize()
        out.append(f"{prefix}{c}{suffix}")
    return " ".join(out)


def extract_clean_document_topic(raw_command: str, explicit_title: str = "") -> str:
    """
    Deterministically isolate the clean conceptual subject/title from a noisy user command,
    eliminating save directives, speaker/time counts, audience clauses, and meta-verbs.
    """
    exp = re.sub(r"^[#*\s]+|[#*\s]+$", "", str(explicit_title or "").strip())
    exp = re.sub(r"\s+", " ", exp).strip(" .,:;-")
    leaked_exp, _ = has_prompt_leakage(exp)
    if (
        exp
        and not leaked_exp
        and len(exp) <= 80
        and len(exp.split()) <= 10
        and exp.lower() not in ("document", "presentation", "notes", "report", "summary", "overview", "title", "slides")
    ):
        return _smart_title_case(exp)

    work = re.sub(r"\s+", " ", str(raw_command or "").strip())
    if not work:
        return "Technical Overview"

    # Strip explicit file paths / names first
    work = re.sub(r"\b(?:named|called|filename|saved\s+as|save\s+as)\s+[\"'`]?[A-Za-z0-9_\-./\\:]+\.(?:docx|pdf|pptx?|xlsx)[\"'`]?", " ", work, flags=re.I)
    work = re.sub(r"\b[A-Za-z0-9_\-./\\:]+\.(?:docx|pdf|pptx?|xlsx)\b", " ", work, flags=re.I)
    work = re.sub(r"[A-Za-z]:\\[^\s\"']+", " ", work)

    # Strip save/destination clauses anywhere
    work = re.sub(
        r"(?:,\s*|\band\s+|\bthen\s+)?\b(?:please\s+)?(?:save|put|store|write|export|place|output)\s+(?:it|this|that|the\s+(?:file|deck|presentation|pptx?|ppt|document|doc|report|notes|slides|pdf|workbook|spreadsheet))?\s*"
        r"(?:cleanly\s+|neatly\s+|directly\s+)?(?:to|in|into|on|onto|inside|at)\s+(?:the\s+|my\s+)?(?:desktop|downloads|documents|workspace|laptop)(?:\s+(?:folder|directory))?[^.!?\n]*",
        " ",
        work,
        flags=re.I,
    )
    work = re.sub(r"\b(?:on|in|into|onto|to)\s+(?:the\s+|my\s+)?(?:desktop|downloads|documents|workspace)(?:\s+(?:folder|directory))?\b", " ", work, flags=re.I)
    work = re.sub(
        r"(?:,\s*|\band\s+|\bthen\s+)?\b(?:please\s+)?(?:save|export|store)\s+(?:it|this|that|the\s+(?:file|deck|presentation|pptx?|ppt|document|doc|report|notes|slides|pdf|workbook|spreadsheet))\s*$",
        " ",
        work,
        flags=re.I,
    )
    work = re.sub(r"\bdo\s+this\s+on\s+my\s+laptop\b", " ", work, flags=re.I)

    # Strip polite openers and request verbs
    work = re.sub(
        r"^(?:hey\s+aria[,]?\s+|hi\s+aria[,]?\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+|please\s+|i\s+(?:want|need)\s+(?:you\s+)?to\s+|help\s+me\s+)+",
        "",
        work,
        flags=re.I,
    )

    # Strip speaker / duration / slide / page / example quantifiers
    work = re.sub(rf"\b(?:for|with|across|by|split\s+between)\s+{_NUM_PAT}\s*[-\s]?\s*(?:speakers?|presenters?|co-?presenters?|panelists?|people|team\s+members?)\b", " ", work, flags=re.I)
    work = re.sub(rf"\b(?:totaling|lasting|for|of|in)?\s*{_NUM_PAT}\s*[-\s]?\s*(?:minutes?|mins?|min|hours?|hrs?)(?:\s+long|\s+total|\s+talk)?\b", " ", work, flags=re.I)
    work = re.sub(rf"\b{_NUM_PAT}\s*[-\s]?\s*(?:slides?|pages?)(?:\s+long|\s+total)?\b", " ", work, flags=re.I)
    work = re.sub(
        rf"(?:,\s*|\band\s+|\bwith\s+|\bincluding\s+)?\b(?:(?:please\s+)?(?:include|add|use|show|provide|incorporate)\s+(?:[a-zA-Z\-]+\s+)?|(?:{_NUM_PAT}\s+)?)(?:real[\-\s]?world|practical|worked|concrete|clear|relevant|detailed)?\s*"
        r"(?:examples?|case\s+studies|equations?|formulas?|diagrams?|illustrations?|charts?|graphs?|plots?|visuals?|images?|photos?|pictures?|speaker\s+notes?)\b(?:\s+and\s+(?:real[\-\s]?world\s+)?(?:examples?|equations?|diagrams?|charts?|visuals?|speaker\s+notes?|notes))*",
        " ",
        work,
        flags=re.I,
    )

    # Strip audience & manner directives (multi-word modifiers like 'undergrad students', 'technical audience')
    work = re.sub(
        r"\b(?:for|aimed\s+at|suitable\s+for|targeted\s+at|tailored\s+(?:to|for))\s+"
        r"(?:(?:high[\-\s]?school|college|university|undergrad(?:uate)?|grad(?:uate)?|phd|non[\-\s]?technical|technical|general|executive|business|first[\-\s]?year)\s+)?"
        r"(?:investors?|beginners?|students?|undergrad(?:uate)?s?|learners?|executives?|engineers?|developers?|managers?|researchers?|stakeholders?|audience|readers?)\b",
        " ",
        work,
        flags=re.I,
    )
    work = re.sub(
        r"(?:,\s*|\band\s+)?\b(?:make\s+it|keep\s+it|style\s+it\s+as)\s+(?:very\s+)?(?:attractive|professional|clean|neat|concise|simple|clear|detailed|comprehensive|structured|modern|visual)\b",
        " ",
        work,
        flags=re.I,
    )
    work = re.sub(
        r"\b(?:in\s+(?:the\s+)?(?:most\s+)?simple\s+way|cleanly|neatly|professionally|informally|messy|please\s+include|please|if\s+possible)\b",
        " ",
        work,
        flags=re.I,
    )

    # Locate topic pivot after creation/format header: "... presentation/report/notes (on|about|regarding|explaining|covering|for) <SUBJECT>"
    work_clean = re.sub(r"\s+", " ", work).strip(" ,.;:!?-")
    _clause_cut = (
        r"(?:\s+(?:make\s+sure|ensure\s+that|ensure|so\s+that|which\s+(?:is|teaches?|explains?|includes?|covers?|looks?|should)|"
        r"that\s+(?:teaches?|explains?|includes?|covers?|looks?|is\s+detailed|is\s+attractive|must)|"
        r"with\s+(?:the\s+help\s+of|figures?|diagrams?|charts?|graphs?|plots?|images?|photos?|pictures?|step[\s\-]?by[\s\-]?step|solved\s+examples?|examples?)|"
        r"add\s+(?:[a-z]+\s+){0,2}(?:images?|photos?|pictures?|figures?|diagrams?|examples?|charts?)|"
        r"include\s+(?:[a-z]+\s+){0,2}(?:images?|photos?|pictures?|figures?|diagrams?|examples?|charts?)|"
        r"the\s+(?:pdf|ppt|pptx|doc|docx|document|file|notes|deck)\s+(?:must|should|will)|"
        r"must\s+(?:be\s+)?save|save\s+it|looks?\s+like|and\s+(?:make\s+sure|save|include|add|keep|put|export|ensure)|"
        r"for\s+the\s+problem|with\s+(?:an?\s+)?[a-z]+\s+name)\b)"
    )
    m_topic_marker = re.search(
        r"\b(?:the\s+)?(?:topic|subject)\s+(?:is|will\s+be|of|:)\s*(.+)$",
        work_clean,
        flags=re.I,
    ) or re.search(
        r"\b(?:for|on|about|regarding|covering|discussing|exploring)\s+(?:the\s+)?(?:topic|subject)\s+(?:of\s+)?(.+)$",
        work_clean,
        flags=re.I,
    )
    m_pivot = m_topic_marker or re.search(
        r"\b(?:powerpoint|pptx?|ppt|presentation|slide\s*deck|slides|deck|word\s+doc(?:ument)?|pdf\s+doc(?:ument)?|"
        r"document|doc|report|notes|essay|summary|guide|pitch|proposal|brief|whitepaper|spreadsheet|workbook)\b"
        r"(?:\s+(?:for|inside|which|that))?"
        r".{0,60}?\b(?:on|about|regarding|explaining|covering|discussing|exploring|introducing|titled|called|for)\s+(.+)$",
        work_clean,
        flags=re.I,
    )
    if m_pivot:
        cand = m_pivot.group(1).strip(" ,.;:!?-")
    else:
        cand = re.sub(
            r"^(?:open|create|make|build|prepare|generate|write|draft|export)\s+(?:a|an|the)?\s*"
            r"(?:(?:new|blank|messy|informal|comprehensive|detailed|short|brief|structured|formatted|microsoft)\s+)*"
            r"(?:powerpoint|pptx?|ppt|presentation|slide\s*deck|slides|deck|word|docx|pdf|report|notes|essay|summary|guide|pitch|document|doc|file)?\s*"
            r"(?:on|about|regarding|explaining|covering|for|of|into)?\s*",
            "",
            work_clean,
            flags=re.I,
        ).strip(" ,.;:!?-")
    # Strip trailing instructional clauses after the topic phrase
    cand = re.split(_clause_cut, cand, maxsplit=1, flags=re.I)[0].strip(" ,.;:!?-")
    cand = re.sub(r"\s+(?:as\s+(?:a\s+)?(?:pdf|word|docx|pptx?|powerpoint)|in\s+(?:pdf|word|docx|pptx?)(?:\s+format)?|also|too)\s*$", "", cand, flags=re.I).strip(" ,.;:!?-")

    # Remove dangling leading prepositions / action wrappers
    cand = re.sub(
        r"^(?:how\s+to\s+create\s+[^,.;]*|inside\s+(?:it\s+)?(?:add|write|include)?\s*|(?:the\s+)?(?:concept|topic|subject)\s+of\s+|(?:the\s+)?(?:topic|subject)\s+|(?:a|an|the|on|about|regarding|for|of|with|to|and|explaining|covering)\s+)+",
        "",
        cand,
        flags=re.I,
    ).strip(" ,.;:!?-")
    cand = re.sub(r"(?:\s+(?:and|or|with|for|on|about|to|in|at|of|concept|topic|presentation|slides|document|report))+$", "", cand, flags=re.I).strip(" ,.;:!?-")

    # Filter if meta words still dominate or phrase is empty
    words = [w for w in cand.split() if w]
    while words and words[-1].lower().strip(".,;:") in _TITLE_LOWER_JOINERS:
        words.pop()
    cand = " ".join(words[:10]).strip(" ,.;:!?-")

    leaked, _ = has_prompt_leakage(cand)
    if not cand or len(cand) < 3 or leaked:
        # Recover pure substantive nouns/terms outside filler set
        raw_tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9\-]*", work_clean)
        kept: list[str] = []
        for tk in raw_tokens:
            low = tk.lower()
            if low in _META_FILLER_TOKENS or tk.isdigit() or len(tk) < 2:
                continue
            if low not in {k.lower() for k in kept}:
                kept.append(tk)
            if len(kept) >= 6:
                break
        cand = " ".join(kept) or "Overview"

    return _smart_title_case(cand)


def make_short_header(clean_title: str, max_chars: int = 45) -> str:
    """Guarantee a single-line running header <= max_chars with zero mid-word slicing or prompt leakage."""
    s = re.sub(r"[\r\n]+", " ", str(clean_title or "").strip())
    s = re.sub(r"\s+", " ", s).strip(" .,:;-")
    leaked, _ = has_prompt_leakage(s)
    if leaked:
        s = extract_clean_document_topic(s)
    if len(s) <= max_chars:
        return s

    # Prefer clause before colon/dash if concise
    for sep in (":", " — ", " – ", " - "):
        if sep in s:
            head = s.split(sep, 1)[0].strip()
            if 6 <= len(head) <= max_chars:
                return head

    # Accumulate whole words cleanly without ending on dangling connector
    words = s.split()
    kept: list[str] = []
    for w in words:
        trial = " ".join(kept + [w])
        if len(trial) <= max_chars:
            kept.append(w)
        else:
            break
    while len(kept) > 1 and kept[-1].lower().strip(".,;:") in _TITLE_LOWER_JOINERS:
        kept.pop()
    res = " ".join(kept).strip(" .,:;-")
    return res or s[:max_chars].strip()


def make_clean_filename_stem(
    clean_title: str,
    *,
    topic: str = "",
    doc_type: str = "docx",
    style: str = "",
    max_chars: int = 48,
) -> str:
    """Build a Windows-safe, human-readable filename stem <= max_chars with zero prompt leakage."""
    src = str(clean_title or "").strip()
    leaked, _ = has_prompt_leakage(src)
    if not src or leaked or src.lower() in ("document", "notes", "presentation", "spreadsheet", "report", "title"):
        src = str(topic or "").strip()
        if not src or has_prompt_leakage(src)[0]:
            src = extract_clean_document_topic(src or clean_title)

    primary = src.split(":", 1)[0].strip() if len(src.split(":", 1)[0].split()) >= 2 else src
    tokens = re.findall(r"[A-Za-z0-9]+", primary)
    st = (style or "").lower()
    style_nouns = {"notes", "note", "report", "summary", "essay", "guide"} if st in ("notes", "report", "summary", "guide") else set()
    meaningful = [
        t for t in tokens
        if t.lower() not in _META_FILLER_TOKENS and t.lower() not in style_nouns and not t.isdigit() and len(t) > 1
    ]
    if not meaningful:
        meaningful = [t for t in tokens if t.lower() not in _META_FILLER_TOKENS and len(t) > 1][:5]
    if not meaningful:
        meaningful = [t for t in tokens if len(t) > 1][:5] or ["Document"]

    words_out = [t if (t.isupper() and len(t) <= 5) else t.capitalize() for t in meaningful[:5]]
    suffix_tag = ""
    if st in ("notes", "report", "summary", "guide") and not any(st in w.lower() or w.lower() in st for w in words_out):
        suffix_tag = f"_{st.capitalize()}"
    elif doc_type == "pptx" and "presentation" not in "_".join(words_out).lower():
        suffix_tag = "_Deck" if len("_".join(words_out)) > 32 else "_Presentation"

    stem = "_".join(words_out) + suffix_tag
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", stem).strip("._ ")
    if len(stem) > max_chars:
        if suffix_tag and len(suffix_tag) < max_chars - 8:
            head_limit = max_chars - len(suffix_tag)
            head = "_".join(words_out)
            if len(head) > head_limit:
                parts = head[:head_limit].rsplit("_", 1)
                head = parts[0] if len(parts[0]) >= 8 else head[:head_limit].rstrip("_")
            stem = f"{head}{suffix_tag}"
        else:
            parts = stem[:max_chars].rsplit("_", 1)
            stem = parts[0] if len(parts[0]) >= 8 else stem[:max_chars].rstrip("_")
    stem = stem[:max_chars].strip("._ ")
    if stem.upper() in _WINDOWS_RESERVED_NAMES or not stem:
        stem = f"ARIA_{stem or 'Document'}"[:max_chars]
    return stem


def build_validated_document_metadata(
    raw_command: str,
    *,
    doc_type: str = "docx",
    style: str = "notes",
    explicit_title: str = "",
    save_dir: str = "",
) -> DocumentMetadata:
    """
    Authoritative metadata builder & validator: rejects any title/header/filename containing
    prompt leakage or exceeding length bounds, regenerating cleanly from the conceptual core.
    """
    clean_title = extract_clean_document_topic(raw_command, explicit_title=explicit_title)
    leaked, _ = has_prompt_leakage(clean_title)
    if leaked or len(clean_title) > 85:
        clean_title = extract_clean_document_topic(raw_command, explicit_title="")
    if has_prompt_leakage(clean_title)[0]:
        clean_title = make_short_header(clean_title, max_chars=48)

    short_header = make_short_header(clean_title, max_chars=45)
    filename_stem = make_clean_filename_stem(
        clean_title,
        topic=raw_command,
        doc_type=doc_type,
        style=style,
        max_chars=48,
    )
    return DocumentMetadata(
        clean_title=clean_title,
        short_header=short_header,
        filename_stem=filename_stem,
        target_directory=save_dir,
        doc_type=doc_type,
        style=style,
    )


# ─── Invariant 3: Unified Rich-Text & Math Normalizer + KaTeX PNG Renderer ────

@dataclass
class RichRun:
    text: str
    bold: bool = False
    italic: bool = False
    code: bool = False
    superscript: bool = False
    subscript: bool = False


_LATEX_SYMBOLS: dict[str, str] = {
    # Greek lowercase
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε",
    "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ", "iota": "ι", "kappa": "κ",
    "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π", "varpi": "ϖ",
    "rho": "ρ", "varrho": "ϱ", "sigma": "σ", "varsigma": "ς", "tau": "τ", "upsilon": "υ",
    "phi": "φ", "varphi": "ϕ", "chi": "χ", "psi": "ψ", "omega": "ω",
    # Greek uppercase
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ",
    "Pi": "Π", "Sigma": "Σ", "Upsilon": "Υ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
    # Delimiters, brackets & operators
    "langle": "⟨", "rangle": "⟩", "lvert": "|", "rvert": "|", "lVert": "‖", "rVert": "‖",
    "lfloor": "⌊", "rfloor": "⌋", "lceil": "⌈", "rceil": "⌉",
    "sum": "∑", "prod": "∏", "coprod": "∐", "int": "∫", "iint": "∬", "iiint": "∭", "oint": "∮",
    "partial": "∂", "nabla": "∇", "infty": "∞", "hbar": "ℏ", "ell": "ℓ", "aleph": "ℵ",
    "Re": "Re", "Im": "Im", "wp": "℘",
    # Relations & arrows
    "approx": "≈", "sim": "∼", "simeq": "≃", "cong": "≅", "equiv": "≡",
    "neq": "≠", "ne": "≠", "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥",
    "ll": "≪", "gg": "≫", "propto": "∝", "perp": "⊥", "parallel": "∥",
    "pm": "±", "mp": "∓", "times": "×", "cdot": "·", "ast": "*", "star": "⋆", "circ": "∘",
    "bullet": "•", "div": "÷", "oplus": "⊕", "otimes": "⊗", "dagger": "†", "ddagger": "‡",
    "to": "→", "rightarrow": "→", "leftarrow": "←", "leftrightarrow": "↔", "mapsto": "↦",
    "Rightarrow": "⇒", "Leftarrow": "⇐", "Leftrightarrow": "⇔", "implies": "⇒", "iff": "⇔",
    "uparrow": "↑", "downarrow": "↓",
    # Sets & logic
    "forall": "∀", "exists": "∃", "nexists": "∄", "neg": "¬", "lnot": "¬",
    "in": "∈", "notin": "∉", "ni": "∋", "subset": "⊂", "subseteq": "⊆",
    "supset": "⊃", "supseteq": "⊇", "cup": "∪", "cap": "∩", "emptyset": "∅", "varnothing": "∅",
    "land": "∧", "lor": "∨", "dots": "…", "cdots": "⋯", "ldots": "…", "vdots": "⋮",
    "degree": "°", "prime": "′", "angle": "∠", "triangle": "△",
    # Named functions
    "sin": "sin", "cos": "cos", "tan": "tan", "csc": "csc", "sec": "sec", "cot": "cot",
    "arcsin": "arcsin", "arccos": "arccos", "arctan": "arctan",
    "sinh": "sinh", "cosh": "cosh", "tanh": "tanh",
    "exp": "exp", "log": "log", "ln": "ln", "lg": "lg", "lim": "lim",
    "max": "max", "min": "min", "sup": "sup", "inf": "inf", "argmax": "argmax", "argmin": "argmin",
    "det": "det", "dim": "dim", "tr": "tr", "ker": "ker", "Pr": "Pr",
    "quad": "  ", "qquad": "   ",
}

_BLACKBOARD_MAP = {"R": "ℝ", "C": "ℂ", "N": "ℕ", "Z": "ℤ", "Q": "ℚ", "E": "𝔼", "P": "ℙ", "H": "ℍ"}

_SUPERSCRIPT_CHAR_MAP = str.maketrans({
    "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴", "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹",
    "+": "⁺", "-": "⁻", "=": "⁼", "(": "⁽", ")": "⁾", "n": "ⁿ", "i": "ⁱ", "*": "*", "T": "ᵀ",
})
_SUBSCRIPT_CHAR_MAP = str.maketrans({
    "0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄", "5": "₅", "6": "₆", "7": "₇", "8": "₈", "9": "₉",
    "+": "₊", "-": "₋", "=": "₌", "(": "₍", ")": "₎",
    "a": "ₐ", "e": "ₑ", "h": "ₕ", "i": "ᵢ", "j": "ⱼ", "k": "ₖ", "l": "ₗ", "m": "ₘ",
    "n": "ₙ", "o": "ₒ", "p": "ₚ", "r": "ᵣ", "s": "ₛ", "t": "ₜ", "u": "ᵤ", "v": "ᵥ", "x": "ₓ",
})


def _read_brace_group(s: str, pos: int) -> tuple[str, int]:
    """Read `{...}` starting at pos (ignoring leading whitespace), handling balanced nested braces."""
    n = len(s)
    while pos < n and s[pos].isspace():
        pos += 1
    if pos >= n or s[pos] != "{":
        if pos < n:
            return s[pos], pos + 1
        return "", pos
    depth = 0
    start = pos + 1
    i = pos
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return s[start:i], i + 1
        i += 1
    return s[start:], n


def _is_fully_wrapped_in_parens(t: str) -> bool:
    if not (t.startswith("(") and t.endswith(")")):
        return False
    depth = 0
    for idx, ch in enumerate(t):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0 and idx < len(t) - 1:
                return False
    return depth == 0


def _needs_frac_parens(expr_txt: str, *, is_denom: bool = False) -> bool:
    t = expr_txt.strip()
    if len(t) <= 1 or _is_fully_wrapped_in_parens(t):
        return False
    if re.search(r"[\s+\-*/]", t):
        return True
    if is_denom and re.match(r"^(?:\d+[A-Za-z]|[A-Za-z]{2,}\b)", t):
        # Wrap implicit products like `2x` in denominator `1/(2x)` (skip plain function calls like sin(x))
        if "(" not in t:
            return True
    return False


def latex_to_segments(expr: str, *, bold: bool = False, italic: bool = False) -> list[RichRun]:
    """Convert any LaTeX math expression into clean Unicode RichRuns with native sub/superscripts."""
    s = str(expr or "").strip()
    if not s:
        return []

    out: list[RichRun] = []
    n = len(s)
    i = 0

    def _emit(txt: str, *, b: bool = bold, it: bool = italic, sup: bool = False, sub: bool = False) -> None:
        if not txt:
            return
        if out and (
            out[-1].bold == b
            and out[-1].italic == it
            and not out[-1].code
            and out[-1].superscript == sup
            and out[-1].subscript == sub
        ):
            out[-1].text += txt
        else:
            out.append(RichRun(text=txt, bold=b, italic=it, superscript=sup, subscript=sub))

    while i < n:
        ch = s[i]
        if ch == "\\":
            if i + 1 < n and s[i + 1] in ("{", "}", "$", "%", "&", "_", "#", "|"):
                _emit("‖" if s[i + 1] == "|" else s[i + 1])
                i += 2
                continue
            if i + 1 < n and s[i + 1] in (",", ";", ":", "!", " "):
                _emit(" " if s[i + 1] != "!" else "")
                i += 2
                continue
            if i + 1 < n and s[i + 1] == "\\":
                _emit(" ")
                i += 2
                continue
            m_cmd = re.match(r"([A-Za-z]+)", s[i + 1:])
            if not m_cmd:
                i += 1
                continue
            cmd = m_cmd.group(1)
            i += 1 + len(cmd)

            if cmd in ("left", "right", "big", "Big", "bigg", "Bigg", "displaystyle", "textstyle"):
                continue

            if cmd in ("frac", "dfrac", "tfrac", "cfrac"):
                num_raw, i = _read_brace_group(s, i)
                den_raw, i = _read_brace_group(s, i)
                num_segs = latex_to_segments(num_raw, bold=bold, italic=italic)
                den_segs = latex_to_segments(den_raw, bold=bold, italic=italic)
                num_plain = "".join(r.text for r in num_segs).strip()
                den_plain = "".join(r.text for r in den_segs).strip()
                vulgar = {("1", "2"): "½", ("1", "3"): "⅓", ("2", "3"): "⅔", ("1", "4"): "¼", ("3", "4"): "¾"}
                if (num_plain, den_plain) in vulgar:
                    _emit(vulgar[(num_plain, den_plain)])
                else:
                    wrap_n = _needs_frac_parens(num_plain, is_denom=False)
                    wrap_d = _needs_frac_parens(den_plain, is_denom=True)
                    if wrap_n:
                        _emit("(")
                    for seg in num_segs:
                        _emit(seg.text, b=seg.bold, it=seg.italic, sup=seg.superscript, sub=seg.subscript)
                    if wrap_n:
                        _emit(")")
                    _emit("/")
                    if wrap_d:
                        _emit("(")
                    for seg in den_segs:
                        _emit(seg.text, b=seg.bold, it=seg.italic, sup=seg.superscript, sub=seg.subscript)
                    if wrap_d:
                        _emit(")")
                continue

            if cmd == "sqrt":
                root_deg = ""
                if i < n and s[i] == "[":
                    end_b = s.find("]", i + 1)
                    if end_b > i:
                        root_deg = "".join(r.text for r in latex_to_segments(s[i + 1 : end_b]))
                        i = end_b + 1
                inner_raw, i = _read_brace_group(s, i)
                inner_segs = latex_to_segments(inner_raw, bold=bold, italic=italic)
                inner_plain = "".join(r.text for r in inner_segs).strip()
                if root_deg:
                    _emit(root_deg, sup=True)
                _emit("√")
                wrap_r = len(inner_plain) > 1
                if wrap_r:
                    _emit("(")
                for seg in inner_segs:
                    _emit(seg.text, b=seg.bold, it=seg.italic, sup=seg.superscript, sub=seg.subscript)
                if wrap_r:
                    _emit(")")
                continue

            if cmd in ("text", "mathrm", "textrm", "textup", "operatorname", "mbox", "boldsymbol", "mathbf", "textbf", "mathit", "textit", "mathcal"):
                grp, i = _read_brace_group(s, i)
                is_b = bold or cmd in ("mathbf", "textbf", "boldsymbol")
                is_it = italic or cmd in ("mathit", "textit")
                if cmd in ("text", "mathrm", "textrm", "textup", "mbox"):
                    _emit(re.sub(r"\s+", " ", grp), b=is_b, it=False)
                else:
                    for seg in latex_to_segments(grp, bold=is_b, italic=is_it):
                        _emit(seg.text, b=seg.bold, it=seg.italic, sup=seg.superscript, sub=seg.subscript)
                continue

            if cmd == "mathbb":
                grp, i = _read_brace_group(s, i)
                mapped = "".join(_BLACKBOARD_MAP.get(ch_b, ch_b) for ch_b in grp.strip())
                _emit(mapped)
                continue

            if cmd in ("hat", "vec", "bar", "tilde", "dot", "ddot", "overline"):
                grp, i = _read_brace_group(s, i)
                inner_txt = "".join(r.text for r in latex_to_segments(grp, bold=bold, italic=italic)).strip()
                comb = {"hat": "\u0302", "vec": "\u20d7", "bar": "\u0304", "tilde": "\u0303", "dot": "\u0307", "ddot": "\u0308", "overline": "\u0304"}[cmd]
                if len(inner_txt) == 1:
                    _emit(inner_txt + comb)
                else:
                    _emit(inner_txt)
                continue

            if cmd in ("ket", "bra"):
                grp, i = _read_brace_group(s, i)
                inner_segs = latex_to_segments(grp, bold=bold, italic=italic)
                _emit("⟨" if cmd == "bra" else "|")
                for seg in inner_segs:
                    _emit(seg.text, b=seg.bold, it=seg.italic, sup=seg.superscript, sub=seg.subscript)
                _emit("|" if cmd == "bra" else "⟩")
                continue

            if cmd in _LATEX_SYMBOLS:
                _emit(_LATEX_SYMBOLS[cmd])
                continue

            # Unknown LaTeX command: emit plain name cleanly without raw backslash
            _emit(cmd)
            continue

        if ch in ("^", "_"):
            is_sup = ch == "^"
            i += 1
            while i < n and s[i].isspace():
                i += 1
            if i < n and s[i] == "{":
                grp, i = _read_brace_group(s, i)
            elif i < n and s[i] == "\\":
                m_cmd = re.match(r"([A-Za-z]+)", s[i + 1 :])
                if m_cmd:
                    grp = "\\" + m_cmd.group(1)
                    i += 1 + len(m_cmd.group(1))
                else:
                    grp = s[i]
                    i += 1
            elif i < n:
                grp = s[i]
                i += 1
            else:
                grp = ""
            sub_txt = "".join(r.text for r in latex_to_segments(grp, bold=bold, italic=italic)).strip()
            if sub_txt:
                _emit(sub_txt, b=bold, it=italic, sup=is_sup, sub=(not is_sup))
            continue

        if ch in ("{", "}"):
            i += 1
            continue

        _emit(ch)
        i += 1

    return out


def _is_currency_dollar_span(inner: str) -> bool:
    t = inner.strip()
    return bool(
        re.match(r"^\d[\d,.]*(?:\s*(?:to|and)\s+\d[\d,.]*|\s*[kmbKMB]\b)?$", t)
        and not re.search(r"[\\^_{}=*+\-/<>|]", t)
    )


_BARE_LATEX_RE = re.compile(
    r"\\(?:frac|dfrac|tfrac|sqrt|text|mathrm|mathbf|mathit|mathbb|mathcal|operatorname|"
    r"langle|rangle|left|right|sum|prod|int|oint|partial|nabla|infty|hbar|approx|equiv|"
    r"neq|leq|geq|times|cdot|pm|to|rightarrow|leftarrow|leftrightarrow|Rightarrow|"
    r"alpha|beta|gamma|delta|epsilon|varepsilon|theta|lambda|mu|nu|xi|pi|rho|sigma|tau|phi|varphi|chi|psi|omega|"
    r"Gamma|Delta|Theta|Lambda|Pi|Sigma|Phi|Psi|Omega|ket|bra)\b(?:\s*\{[^{}]*\})*",
)


def tokenize_rich_text_and_math(
    text: str,
    *,
    bold_default: bool = False,
    italic_default: bool = False,
) -> list[RichRun]:
    """
    Parse Markdown inline formatting (**bold**, *italic*, `code`, [label](url), > callout prefix)
    PLUS inline math ($...$, \\(...\\)) AND bare LaTeX commands into normalized RichRuns
    with zero raw Markdown or LaTeX syntax leaking through.
    """
    raw = str(text or "")
    if not raw:
        return []

    # Clean structural markdown prefixes/links while preserving **, *, `, $...$, and Python __dunder__ names
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", raw)
    s = re.sub(r"^\s*>\s*", "", s)
    s = re.sub(r"^\s*#{1,6}\s+", "", s)

    _PY_DUNDERS = {
        "init", "new", "del", "repr", "str", "bytes", "format", "eq", "ne", "lt", "le", "gt", "ge",
        "hash", "bool", "call", "len", "iter", "next", "enter", "exit", "aenter", "aexit", "aiter", "anext",
        "getitem", "setitem", "delitem", "contains", "add", "sub", "mul", "truediv", "floordiv", "mod", "pow",
        "main", "name", "file", "doc", "dict", "slots", "all", "version", "class", "bases", "mro",
        "path", "package", "spec", "loader", "annotations", "post_init", "copy", "deepcopy",
        "getstate", "setstate", "reduce", "getattr", "setattr", "delattr", "getattribute", "dir",
    }

    token_re = re.compile(
        r"(?P<code_span>`[^`\n]+?`)"
        r"|(?P<disp_dollar>\$\$[\s\S]+?\$\$)"
        r"|(?P<disp_bracket>\\\[[\s\S]+?\\\])"
        r"|(?P<inline_paren>\\\([\s\S]+?\\\))"
        r"|(?P<inline_dollar>(?<!\\)\$[^$\n]{1,220}?(?<!\\)\$)"
        r"|(?P<bold>\*\*[^*\n]+?\*\*)"
        r"|(?P<dunder_bold>(?<![A-Za-z0-9_])__(?!\s)([^_\n]+?)(?<!\s)__(?![A-Za-z0-9_]))"
        r"|(?P<italic>(?<!\*)\*(?!\s)[^*\n]*?(?<!\s)\*(?!\*))"
    )

    runs: list[RichRun] = []

    def _append_run(r: RichRun) -> None:
        if not r.text:
            return
        if runs and (
            runs[-1].bold == r.bold
            and runs[-1].italic == r.italic
            and runs[-1].code == r.code
            and runs[-1].superscript == r.superscript
            and runs[-1].subscript == r.subscript
        ):
            runs[-1].text += r.text
        else:
            runs.append(r)

    def _emit_plain_with_bare_latex(chunk: str, b: bool, it: bool) -> None:
        if not chunk:
            return
        # Clean stray escaped \$ or unmatched formatting markers
        chunk_c = chunk.replace(r"\$", "$")
        last_pos = 0
        # Also detect compact algebraic sub/superscripts only when accompanied by LaTeX commands
        for m_lx in _BARE_LATEX_RE.finditer(chunk_c):
            if m_lx.start() > last_pos:
                pre = chunk_c[last_pos : m_lx.start()].replace("**", "")
                if pre:
                    _append_run(RichRun(text=pre, bold=b, italic=it))
            # Extend match to include immediately trailing ^{...} / _{...} or consecutive math chain
            end_i = m_lx.end()
            while end_i < len(chunk_c):
                rem = chunk_c[end_i:]
                m_ext = re.match(r"^(?:\s*[\^_](?:\{[^{}]*\}|\\[A-Za-z]+|[A-Za-z0-9+\-]+)|\s*\{[^{}]*\})", rem)
                if m_ext:
                    end_i += m_ext.end()
                else:
                    break
            seg_txt = chunk_c[m_lx.start() : end_i]
            for mr in latex_to_segments(seg_txt, bold=b, italic=it):
                _append_run(mr)
            last_pos = end_i
        if last_pos < len(chunk_c):
            tail = chunk_c[last_pos:].replace("**", "")
            if tail:
                _append_run(RichRun(text=tail, bold=b, italic=it))

    pos = 0
    for m in token_re.finditer(s):
        if m.start() > pos:
            _emit_plain_with_bare_latex(s[pos : m.start()], bold_default, italic_default)
        kind = m.lastgroup
        tok = m.group(0)
        if kind == "code_span":
            _append_run(RichRun(text=tok[1:-1], bold=bold_default, italic=False, code=True))
        elif kind in ("disp_dollar", "disp_bracket"):
            inner = tok[2:-2].strip()
            for mr in latex_to_segments(inner, bold=bold_default, italic=italic_default):
                _append_run(mr)
        elif kind == "inline_paren":
            inner = tok[2:-2].strip()
            for mr in latex_to_segments(inner, bold=bold_default, italic=italic_default):
                _append_run(mr)
        elif kind == "inline_dollar":
            inner = tok[1:-1]
            if _is_currency_dollar_span(inner):
                _emit_plain_with_bare_latex(tok, bold_default, italic_default)
            else:
                for mr in latex_to_segments(inner, bold=bold_default, italic=italic_default):
                    _append_run(mr)
        elif kind == "bold":
            inner_runs = tokenize_rich_text_and_math(tok[2:-2], bold_default=True, italic_default=italic_default)
            for ir in inner_runs:
                _append_run(ir)
        elif kind == "dunder_bold":
            inner_txt = tok[2:-2]
            if inner_txt.lower() in _PY_DUNDERS:
                _append_run(RichRun(text=tok, bold=bold_default, italic=italic_default))
            else:
                inner_runs = tokenize_rich_text_and_math(inner_txt, bold_default=True, italic_default=italic_default)
                for ir in inner_runs:
                    _append_run(ir)
        elif kind == "italic":
            inner_runs = tokenize_rich_text_and_math(tok[1:-1], bold_default=bold_default, italic_default=True)
            for ir in inner_runs:
                _append_run(ir)
        pos = m.end()

    if pos < len(s):
        _emit_plain_with_bare_latex(s[pos:], bold_default, italic_default)

    return runs


def rich_text_to_plain_unicode(text: str) -> str:
    """Convert any Markdown + LaTeX string into clean Unicode plain text (zero raw LaTeX/Markdown tokens)."""
    runs = tokenize_rich_text_and_math(text)
    out: list[str] = []
    for r in runs:
        if r.superscript:
            conv = r.text.translate(_SUPERSCRIPT_CHAR_MAP)
            out.append(conv if conv != r.text or all(c in "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ*" for c in conv) else f"^({r.text})" if len(r.text) > 1 else conv)
        elif r.subscript:
            conv = r.text.translate(_SUBSCRIPT_CHAR_MAP)
            out.append(conv if conv != r.text or all(c in "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ" for c in conv) else f"_{r.text}")
        else:
            out.append(r.text)
    txt = "".join(out)
    txt = re.sub(r"\$\$([^$]+)\$\$", r"\1", txt)
    txt = re.sub(r"\s{2,}", " ", txt).strip()
    return txt


def render_rich_runs_docx(
    paragraph: Any,
    text: str,
    *,
    base_size_pt: float = 10.5,
    base_color: Any = None,
    font_name: str = "Segoe UI",
    bold_default: bool = False,
    italic_default: bool = False,
) -> None:
    """Emit native python-docx XML runs with bold, italic, Consolas code, superscript & subscript."""
    from docx.shared import Pt, RGBColor

    color = base_color or RGBColor(32, 36, 32)
    runs = tokenize_rich_text_and_math(text, bold_default=bold_default, italic_default=italic_default)
    if not runs:
        return
    for seg in runs:
        r = paragraph.add_run(seg.text)
        r.bold = seg.bold
        r.italic = seg.italic
        r.font.name = "Consolas" if seg.code else font_name
        r.font.size = Pt(max(8.0, base_size_pt - 0.5) if seg.code else base_size_pt)
        r.font.color.rgb = color
        if seg.superscript:
            r.font.superscript = True
        elif seg.subscript:
            r.font.subscript = True


def render_rich_runs_pptx(
    paragraph: Any,
    text: str,
    *,
    font_size_pt: float = 15.0,
    color_rgb: Any = None,
    font_name: str = "Segoe UI",
    bold_default: bool = False,
    italic_default: bool = False,
    prefix: str = "",
    prefix_color_rgb: Any = None,
) -> None:
    """Emit native python-pptx runs with bold, italic, Consolas code, and DrawingML superscript/subscript baseline."""
    from pptx.dml.color import RGBColor
    from pptx.util import Pt

    body_color = color_rgb or RGBColor(233, 229, 219)
    if prefix:
        pr = paragraph.add_run()
        pr.text = prefix
        pr.font.name = font_name
        pr.font.size = Pt(font_size_pt)
        pr.font.bold = True
        pr.font.color.rgb = prefix_color_rgb or body_color

    runs = tokenize_rich_text_and_math(text, bold_default=bold_default, italic_default=italic_default)
    for seg in runs:
        r = paragraph.add_run()
        r.text = seg.text
        r.font.name = "Consolas" if seg.code else font_name
        r.font.size = Pt(max(10.0, font_size_pt - 1.0) if seg.code else font_size_pt)
        r.font.bold = seg.bold
        r.font.italic = seg.italic
        r.font.color.rgb = body_color
        if seg.superscript or seg.subscript:
            try:
                # r.font._element in python-pptx is already CT_TextCharacterProperties (<a:rPr>)
                r.font._element.set("baseline", "30000" if seg.superscript else "-25000")
            except Exception:
                pass


# ─── Display Equation Rendering via Bundled Offline KaTeX + Playwright ─────────

def render_display_equations_katex(
    expressions: list[str],
    *,
    text_hex: str = "#E9E5DB",
    font_px: int = 34,
    out_dir: Optional[Path] = None,
) -> list[dict[str, Any] | None]:
    """
    Batch-render display LaTeX equations ($$...$$ / \\[...\\]) into transparent high-DPI PNGs
    in one single Chromium Playwright launch using bundled offline KaTeX assets.
    Returns a parallel list of dicts {path, width_px, height_px, aspect} or None if Chromium unavailable.
    """
    cleaned = [str(e or "").strip().strip("$").strip() for e in (expressions or [])]
    if not cleaned or not any(cleaned):
        return [None for _ in cleaned]

    katex_css = (WEB_DIR / "vendor" / "katex" / "katex.min.css")
    katex_js = (WEB_DIR / "vendor" / "katex" / "katex.min.js")
    if not katex_css.is_file() or not katex_js.is_file():
        return [None for _ in cleaned]

    dst_dir = out_dir or SCREENSHOT_TEMP_DIR
    dst_dir.mkdir(parents=True, exist_ok=True)
    html_file = dst_dir / f"eq_batch_{uuid.uuid4().hex[:8]}.html"
    results: list[dict[str, Any] | None] = [None for _ in cleaned]

    eq_divs = "\n".join(
        f'<div class="eq-item" id="eq-{idx}" data-expr="{html.escape(expr, quote=True)}"></div>'
        for idx, expr in enumerate(cleaned)
        if expr
    )
    html_src = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8" />
<link rel="stylesheet" href="{katex_css.resolve().as_uri()}" />
<style>
  html, body {{
    margin: 0;
    padding: 0;
    background: transparent;
  }}
  .eq-item {{
    display: inline-block;
    padding: 10px 18px;
    color: {text_hex};
    font-size: {int(font_px)}px;
    line-height: 1.2;
    background: transparent;
  }}
  .katex-display {{
    margin: 0 !important;
  }}
</style>
</head>
<body>
{eq_divs}
<script src="{katex_js.resolve().as_uri()}"></script>
<script>
  (function () {{
    if (typeof katex !== "undefined") {{
      document.querySelectorAll(".eq-item").forEach((el) => {{
        try {{
          katex.render(el.dataset.expr || "", el, {{ throwOnError: false, displayMode: true }});
        }} catch (_) {{
          el.textContent = el.dataset.expr || "";
        }}
      }});
    }}
    window.__ARIA_EQ_READY__ = true;
  }})();
</script>
</body>
</html>"""
    try:
        from core.lifecycle import lifecycle_manager
        from playwright.sync_api import sync_playwright

        if lifecycle_manager.is_shutting_down or not lifecycle_manager.auto_start_dependencies:
            return [None for _ in cleaned]

        html_file.write_text(html_src, encoding="utf-8")
        with lifecycle_manager.dependency_lease("browser", owner="katex_render"):
            with sync_playwright() as p:
                from core.studio_pdf import launch_headless_chromium
                browser = launch_headless_chromium(p)
                try:
                    page = browser.new_page(viewport={"width": 1400, "height": 900}, device_scale_factor=2)
                    page.goto(html_file.as_uri(), wait_until="load")
                    page.wait_for_function("() => window.__ARIA_EQ_READY__ === true", timeout=4000)
                    for idx, expr in enumerate(cleaned):
                        if not expr or lifecycle_manager.is_shutting_down:
                            continue
                        loc = page.locator(f"#eq-{idx}")
                        if loc.count() <= 0:
                            continue
                        png_p = dst_dir / f"eq_{uuid.uuid4().hex[:10]}.png"
                        loc.screenshot(path=str(png_p), omit_background=True)
                        if png_p.is_file() and png_p.stat().st_size > 0:
                            with Image.open(png_p) as im:
                                pw, ph = im.size
                            results[idx] = {
                                "path": str(png_p),
                                "width": pw,
                                "height": ph,
                                "aspect": float(pw) / float(max(1, ph)),
                                "expr": expr,
                                "_temp_eq_path": str(png_p),
                            }
                finally:
                    browser.close()
    except Exception as e:
        logger.debug(f"Offline KaTeX Chromium render skipped (using Unicode equation card fallback): {e}", "OFFICE")
        return [None for _ in cleaned]
    finally:
        html_file.unlink(missing_ok=True)
    return results


# ─── Invariant 4: Measured Box-Fit Engine & Zero Mid-Sentence Truncation ──────

_DANGLING_TAIL_WORDS = frozenset({
    "and", "or", "but", "nor", "so", "yet", "the", "a", "an", "of", "to", "in", "on", "at",
    "for", "with", "by", "from", "as", "into", "onto", "through", "between", "among", "under",
    "over", "about", "regarding", "including", "using", "via", "such", "which", "that", "who",
    "where", "when", "while", "because", "although", "since", "unless", "if", "than",
    "is", "are", "was", "were", "be", "been", "being", "has", "have", "had",
})


def has_dangling_clause_ending(text: str) -> tuple[bool, str]:
    """
    Detect brutal mid-sentence or mid-clause slicing on multi-word prose/bullets.
    Ignores short 1-3 word titles/labels, numeric values, and clean terminal punctuation.
    """
    s = re.sub(r"\s+", " ", str(text or "").strip())
    if not s:
        return False, ""
    if s.endswith((",", ";", "—", "–", "...", "…")):
        return True, f"Ends with incomplete punctuation ('{s[-8:]}')"
    if re.search(r"[A-Za-z0-9]-$", s):
        return True, f"Ends with dangling hyphen ('{s[-12:]}')"

    words = s.split()
    if len(words) < 4:
        return False, ""
    if s.endswith((".", "!", "?", ":", ")", "]", "}", "\"", "'", "%")):
        return False, ""

    last_tok = words[-1].rstrip(",;:")
    last_low = last_tok.lower()
    # Allow intentional short uppercase acronym/symbol tokens like "Equation (1)" or "Quantum Bits Qubits"
    if last_low in _DANGLING_TAIL_WORDS:
        return True, f"Dangling unfinished word '{last_tok}' at end of '{s[-36:]}'"
    return False, ""


def condense_at_sentence_boundary(text: str, max_words: int) -> str:
    """
    Compact text strictly at complete sentence or clause boundaries — NEVER mid-sentence.
    Guarantees the result never ends with a dangling preposition, article, or conjunction.
    """
    clean = rich_text_to_plain_unicode(text)
    words = clean.split()
    if len(words) <= max_words:
        return clean

    # 1. Split into complete sentences and take as many complete sentences as fit
    sentences = [st.strip() for st in re.split(r"(?<=[.!?])\s+", clean) if st.strip()]
    acc: list[str] = []
    acc_wc = 0
    for st in sentences:
        wc = len(st.split())
        if acc_wc + wc <= max_words:
            acc.append(st)
            acc_wc += wc
        else:
            break
    if acc:
        return " ".join(acc)

    # 2. Try semicolon or colon boundaries if single sentence is very long
    clauses = [cl.strip() for cl in re.split(r"\s*[;:]\s+", sentences[0] if sentences else clean) if cl.strip()]
    if len(clauses) > 1 and len(clauses[0].split()) <= max_words:
        c0 = clauses[0].rstrip(",;:")
        if not has_dangling_clause_ending(c0)[0]:
            return c0 + ("." if not c0.endswith((".", "!", "?")) else "")

    # 3. Last resort when single clause slightly exceeds max_words: keep the FULL complete sentence
    #    rather than chopping it in half! (Downstream box measurement will step font size or split slide.)
    return sentences[0] if sentences else clean


_FONT_CACHE: dict[tuple[str, int, bool], ImageFont.ImageFont | ImageFont.FreeTypeFont] = {}
_PROBE_DRAW = ImageDraw.Draw(Image.new("RGB", (16, 16)))


def _get_measure_font(font_name: str, size_px: int, bold: bool = False) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    key = (font_name.lower(), int(size_px), bool(bold))
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    cand_map = {
        "georgia": ["georgiab.ttf", "georgia.ttf"] if bold else ["georgia.ttf"],
        "calibri": ["calibrib.ttf", "calibri.ttf"] if bold else ["calibri.ttf"],
        "consolas": ["consolab.ttf", "consola.ttf"] if bold else ["consola.ttf"],
        "arial": ["arialbd.ttf", "arial.ttf"] if bold else ["arial.ttf"],
        "segoe ui": ["segoeuib.ttf", "segoeui.ttf"] if bold else ["segoeui.ttf"],
    }
    cands = list(cand_map.get(font_name.lower(), [])) + (["segoeuib.ttf", "arialbd.ttf"] if bold else ["segoeui.ttf", "arial.ttf"])
    loaded: ImageFont.ImageFont | ImageFont.FreeTypeFont = ImageFont.load_default()
    for c in cands:
        try:
            loaded = ImageFont.truetype(c, size_px)
            break
        except Exception:
            continue
    _FONT_CACHE[key] = loaded
    return loaded


def _measure_str_width_pt(txt: str, font_name: str, font_size_pt: float, bold: bool = False) -> float:
    # Render font at 2x points in px, then divide by 2.0 for sub-point precision
    px_sz = max(12, int(round(font_size_pt * 2.0)))
    fnt = _get_measure_font(font_name, px_sz, bold=bold)
    try:
        w_px = float(_PROBE_DRAW.textlength(txt, font=fnt))
        return (w_px / 2.0) * 1.05  # +5% PowerPoint DirectWrite kerning margin
    except Exception:
        return len(txt) * font_size_pt * 0.56


def wrap_line_measured_pt(txt: str, avail_w_pt: float, font_name: str, font_size_pt: float, bold: bool = False) -> list[str]:
    clean = rich_text_to_plain_unicode(txt)
    if not clean:
        return [""]
    words = clean.split()
    lines: list[str] = []
    cur = words[0]
    for w in words[1:]:
        trial = f"{cur} {w}"
        if _measure_str_width_pt(trial, font_name, font_size_pt, bold=bold) <= avail_w_pt:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines


def measure_pptx_text_block(
    paragraphs: list[str],
    box_width_in: float,
    box_height_in: float,
    font_size_pt: float,
    *,
    font_name: str = "Segoe UI",
    space_before_pt: float = 8.0,
    line_spacing: float = 1.18,
    bullet_prefix: bool = True,
    bold: bool = False,
    margin_h_in: float = 0.22,
    margin_v_in: float = 0.12,
) -> dict[str, Any]:
    """
    Deterministically measure exact wrapped height in points for a list of paragraphs
    inside a physical PPTX bounding box using glyph metrics.
    """
    inner_w_pt = max(60.0, (float(box_width_in) - max(0.0, float(margin_h_in))) * 72.0)
    avail_h_pt = max(8.0, (float(box_height_in) - max(0.0, float(margin_v_in))) * 72.0)
    prefix_str = "•  " if bullet_prefix else ""

    total_h_pt = 0.0
    line_counts: list[int] = []
    non_empty = [p for p in paragraphs if str(p or "").strip()]
    for idx, para in enumerate(non_empty):
        wrapped = wrap_line_measured_pt(f"{prefix_str}{para}", inner_w_pt, font_name, font_size_pt, bold=bold)
        n_lines = max(1, len(wrapped))
        line_counts.append(n_lines)
        if idx > 0:
            total_h_pt += space_before_pt
        # Extra 1.24 factor accounts for PPTX line-box ascender+descender height cleanly
        total_h_pt += n_lines * font_size_pt * line_spacing * 1.12

    return {
        "fits": total_h_pt <= avail_h_pt,
        "required_height_pt": round(total_h_pt, 1),
        "available_height_pt": round(avail_h_pt, 1),
        "line_counts": line_counts,
        "total_lines": sum(line_counts),
    }


def step_title_font_size(title_text: str, box_width_in: float, box_height_in: float, font_name: str = "Segoe UI", start_pt: float = 25.0) -> float:
    """Step slide title font size down cleanly so it stays comfortably inside the header box."""
    cand = float(start_pt)
    while cand >= 14.0:
        m = measure_pptx_text_block(
            [title_text],
            box_width_in,
            box_height_in,
            cand,
            font_name=font_name,
            space_before_pt=0.0,
            line_spacing=1.18,
            bullet_prefix=False,
            bold=True,
            margin_h_in=0.22,
            margin_v_in=0.12,
        )
        if m["fits"]:
            return cand
        cand -= 1.5
    return 14.0


def fit_pptx_callout_box(
    text: str,
    box_width_in: float,
    *,
    font_name: str = "Segoe UI",
    min_box_h_in: float = 0.72,
    max_box_h_in: float = 1.18,
) -> dict[str, Any]:
    """
    Measure and fit a PPTX callout box so its rendered height never overflows
    `inspect_pptx_slide_geometry`. Condenses strictly at sentence/clause boundaries
    when exceeding `max_box_h_in`, returning full omitted text for Speaker Notes.
    """
    raw_plain = rich_text_to_plain_unicode(text)
    clean_single_para = re.sub(r"\s+", " ", str(text or "").strip())
    if not clean_single_para:
        return {"text": "", "font_size_pt": 12.0, "box_height_in": min_box_h_in, "overflow_note": ""}

    def _measure_cand(cand_txt: str, fsz: float, target_box_h: float) -> dict[str, Any]:
        inner_h = max(0.55, target_box_h - 0.06)
        return measure_pptx_text_block(
            [cand_txt],
            box_width_in,
            inner_h,
            fsz,
            font_name=font_name,
            space_before_pt=0.0,
            line_spacing=1.18,
            bullet_prefix=False,
            bold=True,
            margin_h_in=0.22,
            margin_v_in=0.12,
        )

    for fsz in (12.0, 11.0, 10.5):
        m = _measure_cand(clean_single_para, fsz, max_box_h_in)
        if m["fits"]:
            needed_box_h = max(min_box_h_in, round(m["required_height_pt"] / 72.0 + 0.18, 2))
            return {
                "text": clean_single_para,
                "font_size_pt": fsz,
                "box_height_in": min(max_box_h_in, needed_box_h),
                "overflow_note": "",
            }

    words = raw_plain.split()
    condensed = raw_plain
    for cap_w in range(max(8, len(words) - 4), 7, -4):
        trial = condense_at_sentence_boundary(raw_plain, cap_w)
        condensed = trial
        if _measure_cand(trial, 10.5, max_box_h_in)["fits"]:
            break

    if not _measure_cand(condensed, 10.5, max_box_h_in)["fits"]:
        clauses = [c.strip() for c in re.split(r"\s*[;:]\s+|\s+—\s+|,\s+", condensed) if c.strip()]
        if len(clauses) > 1:
            acc: list[str] = []
            for cl in clauses:
                cand_c = ", ".join(acc + [cl]).rstrip(".,;:") + "."
                if _measure_cand(cand_c, 10.5, max_box_h_in)["fits"] or not acc:
                    acc.append(cl)
                else:
                    break
            cand_joined = ", ".join(acc).rstrip(".,;:") + "."
            if not has_dangling_clause_ending(cand_joined)[0] and _measure_cand(cand_joined, 10.5, max_box_h_in)["fits"]:
                condensed = cand_joined

    m_out = _measure_cand(condensed, 10.5, max_box_h_in)
    needed_box_h = max(min_box_h_in, round(m_out["required_height_pt"] / 72.0 + 0.18, 2))
    return {
        "text": condensed,
        "font_size_pt": 10.5,
        "box_height_in": min(1.85, needed_box_h),
        "overflow_note": raw_plain if condensed != raw_plain else "",
    }


def synthesize_speaker_notes(slide_data: dict[str, Any], *, deck_title: str = "", slide_index: int = 1, total_slides: int = 1, duration_per_slide: str = "") -> str:
    """Guarantee substantive spoken presenter notes on every slide (zero raw LaTeX/Markdown)."""
    existing = rich_text_to_plain_unicode(str(slide_data.get("notes") or "").strip())
    stitle = rich_text_to_plain_unicode(str(slide_data.get("title") or deck_title or "Slide")).strip()
    points = [rich_text_to_plain_unicode(p) for p in (slide_data.get("points") or slide_data.get("bullets") or []) if str(p).strip()]
    callouts = [rich_text_to_plain_unicode(c) for c in (slide_data.get("callouts") or []) if str(c).strip()]
    overflow_notes = [rich_text_to_plain_unicode(x) for x in (slide_data.get("overflow_notes") or []) if str(x).strip()]

    if existing and len(existing.split()) >= 14:
        if overflow_notes:
            return existing + "\n\nAdditional details: " + " ".join(overflow_notes)
        return existing

    parts: list[str] = []
    if slide_index == 1:
        parts.append(f"Welcome the audience and introduce {deck_title or stitle}.")
        parts.append("Frame the core objectives and key themes covered in this presentation.")
    else:
        lead = f"Slide {slide_index} focuses on {stitle}."
        if duration_per_slide:
            lead += f" Suggested pacing: {duration_per_slide}."
        parts.append(lead)
        for p in points[:4]:
            sent = p if p.endswith((".", "!", "?")) else f"{p}."
            parts.append(f"Explain: {sent}")
        for c in callouts[:1]:
            parts.append(f"Key takeaway to emphasize: {c}")
    if overflow_notes:
        parts.append("Extended talking points: " + " ".join(overflow_notes))
    if existing and existing not in " ".join(parts):
        parts.insert(0, existing)
    return " ".join(parts).strip()


# ─── Invariant 6: Comprehensive On-Disk QA Audit Helpers ─────────────────────

_RAW_LATEX_LEAK_RE = re.compile(
    r"(?:\$\$|\\\[|\\\]|\\\(|\\\)|\\(?:frac|dfrac|tfrac|sqrt|langle|rangle|text\s*\{|mathrm\s*\{|mathbf\s*\{|mathbb\s*\{|"
    r"operatorname\s*\{|sum|prod|int|oint|partial|nabla|infty|hbar|alpha|beta|gamma|delta|theta|lambda|mu|sigma|phi|psi|omega|"
    r"Gamma|Delta|Theta|Lambda|Sigma|Phi|Psi|Omega|left|right|approx|neq|leq|geq|times|cdot|rightarrow|Rightarrow)\b|"
    r"(?<![0-9\w])\$[^$\n]{1,120}(?:[\\^_{}=+\-*/]|alpha|beta|psi|frac)[^$\n]{0,120}\$)",
)

_RAW_MARKDOWN_LEAK_RE = re.compile(
    r"(?:\*\*[^*\n]{1,120}\*\*|(?:^|\n)\s*#{1,6}\s+\S|(?:^|\n)\s*[•\-*]?\s*>\s+\S|`[^`\n]{2,80}`)",
)


def detect_raw_markup_leaks(text: str) -> list[str]:
    """Return concrete leaked raw LaTeX or raw Markdown tokens found in rendered Office XML text."""
    s = str(text or "")
    if not s:
        return []
    leaks: list[str] = []
    for m in _RAW_LATEX_LEAK_RE.finditer(s):
        tok = m.group(0).strip()[:40]
        if tok and tok not in leaks:
            leaks.append(f"Raw LaTeX: {tok}")
            if len(leaks) >= 4:
                break
    for m in _RAW_MARKDOWN_LEAK_RE.finditer(s):
        tok = m.group(0).strip()[:40]
        if tok and tok not in leaks:
            leaks.append(f"Raw Markdown: {tok}")
            if len(leaks) >= 6:
                break
    return leaks


def _boxes_overlap(a: dict[str, float], b: dict[str, float], margin_in: float = 0.04) -> bool:
    """True when two foreground rectangles overlap beyond harmless border tolerance."""
    return (
        a["left"] + margin_in < b["right"]
        and b["left"] + margin_in < a["right"]
        and a["top"] + margin_in < b["bottom"]
        and b["top"] + margin_in < a["bottom"]
    )


def inspect_pptx_slide_geometry(slide: Any, slide_w_in: float, slide_h_in: float, *, template_mode: bool = False) -> list[str]:
    """Verify no running-header wrap/leak, zero inter-shape overlap, and measured text-frame fit."""
    issues: list[str] = []
    fg_boxes: list[dict[str, Any]] = []

    for sh in slide.shapes:
        left = float(sh.left) / 914400.0
        top = float(sh.top) / 914400.0
        w = float(sh.width) / 914400.0
        h = float(sh.height) / 914400.0
        area_frac = (w * h) / max(0.01, slide_w_in * slide_h_in)

        # Skip full-bleed backgrounds and backdrop rounded cards behind textboxes
        if sh.shape_type != 13 and not getattr(sh, "has_text_frame", False):
            continue
        if sh.shape_type == 13 and area_frac >= 0.65:
            continue

        sh_name = str(getattr(sh, "name", "") or "")
        txt = ""
        is_code_box = False
        if getattr(sh, "has_text_frame", False):
            txt = (sh.text_frame.text or "").strip()
            if not txt:
                # Skip empty decorative rectangles / card container shapes behind foreground textboxes
                continue
            runs_all = [r for p in sh.text_frame.paragraphs for r in p.runs]
            if runs_all and all((getattr(r.font, "name", "") or "").lower() == "consolas" for r in runs_all):
                is_code_box = True
        elif sh.shape_type != 13:
            continue

        role = "picture" if sh.shape_type == 13 else "text"
        box = {
            "name": sh_name,
            "role": role,
            "left": left,
            "top": top,
            "right": left + w,
            "bottom": top + h,
            "w": w,
            "h": h,
        }
        fg_boxes.append(box)

        if getattr(sh, "has_text_frame", False):
            tf = sh.text_frame
            paras = [p.text.strip() for p in tf.paragraphs if p.text.strip()]
            sizes: list[float] = []
            f_names: dict[str, int] = {}
            bold_chars = 0
            total_chars = 0
            space_pts: list[float] = []
            for idx_p, p in enumerate(tf.paragraphs):
                if idx_p > 0 and getattr(p, "space_before", None):
                    try:
                        space_pts.append(float(p.space_before.pt))
                    except Exception:
                        pass
                p_size = float(p.font.size.pt) if getattr(p.font, "size", None) else None
                p_name = str(p.font.name) if getattr(p.font, "name", None) else None
                p_bold = bool(getattr(p.font, "bold", False))
                if p.runs:
                    for r in p.runs:
                        rt = r.text or ""
                        total_chars += len(rt)
                        if r.font.bold or (r.font.bold is None and p_bold):
                            bold_chars += len(rt)
                        r_sz = float(r.font.size.pt) if r.font.size else p_size
                        if r_sz:
                            sizes.append(r_sz)
                        r_nm = str(r.font.name) if r.font.name else p_name
                        if r_nm:
                            f_names[r_nm] = f_names.get(r_nm, 0) + len(rt)
                elif p.text.strip():
                    pt_len = len(p.text)
                    total_chars += pt_len
                    if p_bold:
                        bold_chars += pt_len
                    if p_size:
                        sizes.append(p_size)
                    if p_name:
                        f_names[p_name] = f_names.get(p_name, 0) + pt_len

            max_f_pt = max(sizes) if sizes else (10.0 if h <= 0.48 else 14.0)
            first_f_pt = max(sizes) if sizes else max_f_pt
            first_f_name = max(f_names.items(), key=lambda kv: kv[1])[0] if f_names else "Segoe UI"
            dom_bold = (bold_chars > total_chars * 0.6) if total_chars > 0 else False

            # Identify running header textboxes at top band vs real slide/cover title boxes (never body bullet boxes)
            if not template_mode and top < 0.6 and h <= 0.48 and "•" in txt:
                hdr_part = txt.split("•", 1)[1].strip() if "•" in txt else txt
                if "\n" in txt or len(hdr_part) > 45:
                    issues.append(f"Running header exceeds 45 chars or wraps onto multiple lines: '{hdr_part[:60]}'")
                leaked, reason = has_prompt_leakage(hdr_part)
                if leaked:
                    issues.append(f"Running header contains prompt leakage: {reason}")
            elif not template_mode and not is_code_box and (
                (top < 1.35 and h <= 1.25 and w > 3.5)
                or (top < 3.6 and h <= 2.2 and w > 4.0 and max_f_pt >= 20.0)
            ):
                # Cover or slide title: reject leaked instructions
                leaked_t, reason_t = has_prompt_leakage(txt.splitlines()[0])
                if leaked_t:
                    issues.append(f"Slide title contains prompt leakage: {reason_t}")

            # Skip measured text-height overflow audit on external user templates whose boxes are fixed
            if template_mode or is_code_box:
                continue

            m_top_in = (float(tf.margin_top) / 914400.0) if tf.margin_top is not None else 0.05
            m_bot_in = (float(tf.margin_bottom) / 914400.0) if tf.margin_bottom is not None else 0.05
            m_left_in = (float(tf.margin_left) / 914400.0) if tf.margin_left is not None else 0.1
            m_right_in = (float(tf.margin_right) / 914400.0) if tf.margin_right is not None else 0.1
            avg_sp = (sum(space_pts) / len(space_pts)) if space_pts else (6.0 if len(paras) > 1 else 0.0)
            m_fit = measure_pptx_text_block(
                paras,
                w,
                h,
                first_f_pt,
                font_name=first_f_name,
                space_before_pt=avg_sp,
                line_spacing=1.18,
                bullet_prefix=False,
                bold=dom_bold,
                margin_h_in=m_left_in + m_right_in,
                margin_v_in=m_top_in + m_bot_in,
            )
            if not m_fit["fits"] and (m_fit["required_height_pt"] > m_fit["available_height_pt"] * 1.06):
                issues.append(
                    f"Text overflows bounding box ({m_fit['required_height_pt']:.0f}pt needed > {m_fit['available_height_pt']:.0f}pt box height)"
                )

    if not template_mode:
        for i in range(len(fg_boxes)):
            for j in range(i + 1, len(fg_boxes)):
                a, b = fg_boxes[i], fg_boxes[j]
                if _boxes_overlap(a, b, margin_in=0.06):
                    issues.append(
                        f"Overlapping slide shapes ({a['role']} [{a['top']:.2f},{a['bottom']:.2f}] vs {b['role']} [{b['top']:.2f},{b['bottom']:.2f}])"
                    )
    return issues
