"""
ARIA — Content Validation Module
Provides context-aware, multi-tier content validation for text generation and
document creation pipelines. Distinguishes internal application templates from
legitimate LaTeX, mathematics, quantum/chemical notation, code blocks, JSON,
and set notation while preserving strict checks for empty, stub, truncated,
off-topic, and placeholder outputs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple


APP_CONTENT_PLACEHOLDER = "[[ARIA_CONTENT_PLACEHOLDER]]"


@dataclass
class ValidationResult:
    """Structured result of content quality validation."""
    is_valid: bool
    word_count: int
    section_count: int
    detected_issues: List[str] = field(default_factory=list)
    score: float = 1.0  # Quality score 0.0 - 1.0
    topic_matched: bool = True
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "is_valid": self.is_valid,
            "word_count": self.word_count,
            "section_count": self.section_count,
            "detected_issues": self.detected_issues,
            "score": round(self.score, 2),
            "topic_matched": self.topic_matched,
            "details": self.details,
        }


class ContentValidator:
    """Comprehensive, context-aware content validator for generated documents and responses."""

    # Explicit application-owned placeholder markers (must never appear in final output)
    APP_PLACEHOLDER_REGEX = re.compile(r"\[\[ARIA_[A-Z0-9_]+\]\]")
    DOUBLE_BRACE_TEMPLATE_REGEX = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]{1,50})\s*\}\}")
    SINGLE_BRACE_CANDIDATE_REGEX = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]{1,50})\}")

    # Template variable names that represent unexpanded application templates when found in plain prose
    KNOWN_TEMPLATE_KEYS = {
        "topic", "subject", "title", "subtitle", "filename", "file_path", "filepath",
        "content", "body", "text", "summary", "output", "result", "style", "length",
        "query", "prompt", "user_input", "instruction", "instructions", "section",
        "heading", "placeholder", "todo", "tbd", "date", "time", "datetime",
        "author", "user", "context", "details", "description", "notes", "answer",
        "response", "step1_output", "step2_output", "step3_output",
    }
    TEMPLATE_KEY_PREFIX_SUFFIX_RE = re.compile(
        r"^(?:step_?\d+.*|var_?\d+|item_?\d+|section_?\d+|(?:insert|add|your|fill|replace|enter|put)_[a-z0-9_]+|"
        r"[a-z0-9_]+_(?:here|placeholder|output|input|title|text|content|value|name))$",
        re.IGNORECASE,
    )

    # Explicit stub / placeholder prose patterns
    PLACEHOLDER_REGEXES = [
        re.compile(r"^\s*(?:\.\.\.|…|\.|\-|--|---)\s*$", re.IGNORECASE),
        re.compile(r"\[\s*(?:insert|add|todo|tbd|fill)\b[^\]]*\]", re.IGNORECASE),
        re.compile(
            r"\[\s*(?:placeholder|your\s+(?:text|content|title|name|notes)|"
            r"(?:content|text|title|notes)\s+(?:here|goes\s+here|tbd))\s*\]",
            re.IGNORECASE,
        ),
        re.compile(r"<\s*(?:insert|placeholder|your\s+(?:text|content|title)|todo)\b[^>]*>", re.IGNORECASE),
        re.compile(
            r"\b(?:lorem\s+ipsum|dolor\s+sit\s+amet|sample\s+text|placeholder\s+text|"
            r"content\s+goes\s+here|insert\s+content\s+here|your\s+text\s+here|body\s+content\s+here)\b",
            re.IGNORECASE,
        ),
        re.compile(r"^\s*(?:todo|tbd|none|n/a|pending|coming\s+soon)\s*$", re.IGNORECASE),
        re.compile(r"^\s*here\s+are\s+(?:the|your)\s+notes\s*:\s*$", re.IGNORECASE),
    ]

    # Line-level stub markers (evaluated outside fenced code blocks)
    LINE_STUB_REGEX = re.compile(
        r"^(?:[-*+]\s+|\d+[\.\)]\s+)?(?:\.\.\.|…|TODO\b.*|TBD\b.*)$",
        re.IGNORECASE,
    )

    # Standard length thresholds (min words, min sections)
    THRESHOLDS = {
        "short": {"min_words": 50, "min_sections": 1},
        "medium": {"min_words": 120, "min_sections": 1},
        "long": {"min_words": 200, "min_sections": 2},
        "default": {"min_words": 25, "min_sections": 1},
    }

    # Stop words to filter out when extracting topic keywords
    TOPIC_STOP_WORDS = {
        "a", "an", "the", "and", "or", "of", "in", "on", "at", "to", "for",
        "with", "by", "about", "as", "into", "like", "through", "over",
        "notes", "note", "detailed", "comprehensive", "formatted", "document",
        "word", "doc", "docx", "blank", "create", "generate", "write", "open",
        "explaining", "explain", "please", "make", "prepare", "summary",
        "briefing", "report", "presentation", "sheet", "excel", "powerpoint",
        "what", "is", "are", "inside", "that", "this", "my", "your", "topic",
        "add", "give", "using", "containing", "include", "including",
    }

    # ── Template Construction & Expansion Helpers ─────────────────────────────

    @classmethod
    def render_template(cls, template: str, values: Dict[str, Any]) -> str:
        """
        Safely construct a prompt or template string using explicit [[ARIA_*]] or
        named placeholders, and verify all declared placeholders were expanded
        before returning. Never interpolates values recursively.
        """
        token_map: Dict[str, str] = {}
        for key, val in values.items():
            replacement = "" if val is None else str(val)
            token_map[f"[[{key}]]"] = replacement
            token_map[f"{{{key}}}"] = replacement
        if token_map:
            pattern = re.compile("|".join(re.escape(tok) for tok in sorted(token_map, key=len, reverse=True)))
            rendered = pattern.sub(lambda m: token_map[m.group(0)], template)
        else:
            rendered = template

        ok, missing = cls.validate_template_expansion(rendered, expected_tokens=[f"[[{k}]]" for k in values])
        if not ok:
            raise ValueError(f"Unresolved template tokens during construction: {', '.join(missing)}")
        return rendered

    @classmethod
    def validate_template_expansion(
        cls,
        rendered: str,
        expected_tokens: Optional[Iterable[str]] = None,
    ) -> Tuple[bool, List[str]]:
        """Verify no internal [[ARIA_*]] or declared placeholders remain unexpanded."""
        remaining: List[str] = []
        remaining.extend(cls.APP_PLACEHOLDER_REGEX.findall(rendered or ""))
        if expected_tokens:
            for tok in expected_tokens:
                if tok and tok in (rendered or ""):
                    remaining.append(tok)
        deduped = list(dict.fromkeys(remaining))
        return len(deduped) == 0, deduped

    # ── Context-Aware Masking & Placeholder Detection ─────────────────────────

    @classmethod
    def _strip_code_blocks(cls, text: str) -> str:
        """Remove fenced code blocks and inline code spans."""
        s = re.sub(r"```[\s\S]*?```", "\n", text or "")
        s = re.sub(r"`[^`\n]+`", " ", s)
        return s

    @classmethod
    def _strip_non_template_contexts(cls, text: str) -> str:
        """
        Strip contexts where curly braces are syntactically normal:
        fenced code, inline code, LaTeX/math delimiters, LaTeX commands,
        superscripts/subscripts, escaped braces, JSON/dicts, and set literals.
        """
        if not text:
            return ""

        s = cls._strip_code_blocks(text)

        # 1. Strip LaTeX environments and display math
        s = re.sub(r"\\begin\{[a-zA-Z*]+\}[\s\S]*?\\end\{[a-zA-Z*]+\}", " ", s)
        s = re.sub(r"\$\$[\s\S]*?\$\$", " ", s)
        s = re.sub(r"\\\[[\s\S]*?\\\]", " ", s)
        s = re.sub(r"\\\([\s\S]*?\\\)", " ", s)

        # 2. Strip inline $...$ math (avoiding currency pairs like "$10 and $20")
        def _mask_inline_math(m: re.Match[str]) -> str:
            inner = m.group(1)
            # Currency heuristics: starts with digit and contains no math operators/LaTeX
            if re.match(r"^\d[\d,.]*(?:\s|$)", inner) and not re.search(r"[\\^_{}=+\-*/<>|]", inner):
                return m.group(0)
            return " "

        s = re.sub(r"(?<!\\)\$(\S[^\n$]*?\S|\S)(?<!\\)\$", _mask_inline_math, s)

        # 3. Strip escaped braces \{ and \}
        s = s.replace(r"\{", " ").replace(r"\}", " ")

        # 4. Iteratively strip LaTeX commands with brace arguments and ^ / _ scripts
        #    Handles nested forms like \frac{\sqrt{2}}{2} or \sum_{i=1}^{N} or x^{2} or H_{2}O
        for _ in range(5):
            prev = s
            s = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?(?:\s*\{[^{}]*\})+", " ", s)
            s = re.sub(r"[\^_]\{[^{}]*\}", " ", s)
            if s == prev:
                break

        # 5. Strip JSON objects, Python dicts, and multi-element set literals
        for _ in range(4):
            prev = s
            s = re.sub(r"\{[^{}\n]*:[^{}\n]*\}", " ", s)   # {"key": value}
            s = re.sub(r"\{[^{}\n]*,[^{}\n]*\}", " ", s)   # {1, 2, 3} or {a, b}
            s = re.sub(r"\{\s*\}", " ", s)                 # {}
            if s == prev:
                break

        # 6. Strip un-fenced code lines (e.g., C/C++/JS/JSON snippets with trailing braces/semicolons)
        clean_lines: List[str] = []
        for ln in s.splitlines():
            st = ln.strip()
            if re.match(r"^(?:#include|int\s+|void\s+|double\s+|float\s+|char\s+|struct\s+|class\s+|def\s+|function\s+|return\b|for\s*\(|while\s*\(|if\s*\()", st):
                continue
            if st.endswith((";", "{")) and ("{" in st or "}" in st):
                continue
            clean_lines.append(ln)
        return "\n".join(clean_lines)

    @classmethod
    def find_unresolved_templates(cls, text: str) -> List[str]:
        """
        Detect genuine unresolved application template variables while ignoring
        LaTeX, math superscripts/subscripts, code blocks, JSON, dicts, and sets.
        """
        if not text:
            return []

        found: List[str] = []

        # 1. Explicit internal ARIA markers anywhere in document
        found.extend(cls.APP_PLACEHOLDER_REGEX.findall(text))

        # 2. Check plain prose after masking non-template contexts
        prose = cls._strip_non_template_contexts(text)

        # Double-braced template vars like {{step1_output}}, {{topic}}
        for m in cls.DOUBLE_BRACE_TEMPLATE_REGEX.finditer(prose):
            found.append(m.group(0))

        # Single-braced template vars in prose (only real template variable patterns, never {1}, {2}, {N}, {H})
        for m in cls.SINGLE_BRACE_CANDIDATE_REGEX.finditer(prose):
            ident = m.group(1)
            ident_l = ident.lower()
            if ident_l in cls.KNOWN_TEMPLATE_KEYS or cls.TEMPLATE_KEY_PREFIX_SUFFIX_RE.match(ident):
                found.append(m.group(0))

        return list(dict.fromkeys(found))

    @classmethod
    def is_placeholder(cls, text: str) -> Tuple[bool, str]:
        """Check if text is empty, an ellipsis, an obvious placeholder, or contains stub lines."""
        if not text or not text.strip():
            return True, "Content is completely empty or whitespace only"

        cleaned = text.strip()

        # Check explicit internal placeholder marker anywhere
        app_ph = cls.APP_PLACEHOLDER_REGEX.search(cleaned)
        if app_ph:
            return True, f"Content contains unresolved application placeholder: {app_ph.group(0)}"

        # Check pure ellipsis / punctuation
        if cleaned in ("...", "…", ".", "-", "--", "---"):
            return True, f"Content is a literal ellipsis or punctuation: '{cleaned}'"

        # Evaluate prose (outside fenced code blocks) against placeholder regexes and stub lines
        prose_no_code = re.sub(r"```[\s\S]*?```", "\n", cleaned)
        for rx in cls.PLACEHOLDER_REGEXES:
            if rx.search(prose_no_code):
                return True, f"Content matches placeholder pattern: {rx.pattern}"

        for ln in prose_no_code.splitlines():
            st = ln.strip()
            if st and cls.LINE_STUB_REGEX.match(st):
                return True, f"Content contains placeholder/stub line: '{st[:60]}'"

        # If content has only 1-4 words and is an obvious stub
        words = cleaned.split()
        if len(words) < 5 and any(w.lower().strip(".,:;") in ("placeholder", "todo", "tbd", "...", "sample") for w in words):
            return True, f"Content is trivial stub ({len(words)} words): '{cleaned}'"

        return False, ""

    @classmethod
    def is_invalid_title(cls, title: str) -> Tuple[bool, str]:
        """Check if a document title is empty, an ellipsis, placeholder, or leaked user prompt instructions."""
        if not title or not title.strip():
            return True, "Title is empty"
        cleaned = title.strip()
        if cls.APP_PLACEHOLDER_REGEX.search(cleaned):
            return True, f"Title contains unresolved placeholder: '{cleaned}'"
        if cleaned in ("...", "…", ".", "-", "--", "---"):
            return True, f"Title is literal ellipsis: '{cleaned}'"
        for rx in cls.PLACEHOLDER_REGEXES:
            if rx.search(cleaned):
                return True, f"Title matches placeholder pattern: '{cleaned}'"
        if cls.find_unresolved_templates(cleaned):
            return True, f"Title contains unresolved template variable: '{cleaned}'"
        try:
            from core.doc_formatting import has_prompt_leakage
            leaked, leak_reason = has_prompt_leakage(cleaned)
            if leaked:
                return True, leak_reason
        except Exception:
            pass
        return False, ""

    @classmethod
    def count_words_detailed(cls, text: str) -> Tuple[int, int, int]:
        """Return (total_words, prose_words, code_words)."""
        if not text:
            return 0, 0, 0
        code_blocks = re.findall(r"```(?:[^\n]*\n)?([\s\S]*?)```", text)
        code_words = sum(len(re.findall(r"[A-Za-z0-9_]+", blk)) for blk in code_blocks)

        prose = re.sub(r"```[\s\S]*?```", " ", text)
        prose = re.sub(r"\|", " ", prose)
        prose = re.sub(r"[#*_>`~=$\\]", " ", prose)
        prose_words = len([w for w in prose.split() if any(ch.isalnum() for ch in w)])
        return prose_words + code_words, prose_words, code_words

    @classmethod
    def count_words(cls, text: str) -> int:
        """Count meaningful words across prose and code blocks."""
        total, _, _ = cls.count_words_detailed(text)
        return total

    @classmethod
    def count_sections(cls, text: str) -> int:
        """Count markdown headings (#..####), bold section headers, or numbered section headers."""
        if not text:
            return 0
        prose = re.sub(r"```[\s\S]*?```", "\n", text)
        lines = prose.split("\n")
        section_count = 0
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            # 1. Markdown headings (#, ##, ###, ####)
            if re.match(r"^#{1,4}\s+\S+", stripped):
                section_count += 1
            # 2. Standalone bold headers like **1. Introduction:** or **Key Concepts (Overview)**
            elif re.match(r"^(?:\d+[\.\)]\s*)?\*\*[^*]{3,80}\*\*[:]?$", stripped):
                section_count += 1
            # 3. Numbered section titles like "Section 1: Overview"
            elif re.match(r"^Section\s+\d+[:.\s]+\S+", stripped, re.IGNORECASE):
                section_count += 1
            # 4. Prominent headers ending with colon like "Introduction:" or "Overview:"
            elif re.match(r"^[A-Z][A-Za-z0-9\s,&()_-]{3,50}:$", stripped):
                section_count += 1
        return section_count

    @classmethod
    def check_topic_relevance(cls, content: str, topic: str) -> Tuple[bool, List[str]]:
        """Verify that significant topic keywords appear in the generated content."""
        if not topic or not topic.strip():
            return True, []

        raw_tokens = re.findall(r"[\w\u0900-\u097F+#]{2,}", topic.lower())
        keywords = [
            w for w in raw_tokens
            if w not in cls.TOPIC_STOP_WORDS and (len(w) >= 3 or w in ("c++", "c#", "ai", "ml", "os", "db", "io") or not w.isascii())
        ]
        # Handle "C program" / "C code"
        if re.search(r"\bc\s+(?:program|code|language|syntax|sorting|pointers)\b", topic.lower()):
            keywords.append("int")

        if not keywords:
            return True, []

        content_lower = content.lower()
        def _kw_present(kw: str) -> bool:
            if not kw.isascii():
                return re.search(rf"(?<![\w\u0900-\u097F]){re.escape(kw)}(?![\w\u0900-\u097F])", content_lower) is not None
            if any(ch in kw for ch in "+#"):
                return re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9+#])", content_lower) is not None
            return re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", content_lower) is not None

        matched = [k for k in keywords if _kw_present(k)]
        missing = [k for k in keywords if not _kw_present(k)]

        if not matched:
            return False, missing
        return True, matched

    @classmethod
    def check_truncation(cls, content: str) -> Tuple[bool, str]:
        """Detect if content appears abruptly truncated mid-sentence or mid-block."""
        if not content or not content.strip():
            return False, ""

        stripped = content.strip()

        # Check for unclosed markdown code blocks
        if stripped.count("```") % 2 != 0:
            return True, "Unclosed markdown code block detected"

        lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
        if not lines:
            return False, ""
        last_line = lines[-1]

        # Complete endings: code block close, table row, math block close, or terminal punctuation
        if last_line == "```" or last_line.endswith(("|", "$$", ".", "!", "?", ":", ")", "]", "}", "\"", "'", "`")):
            return False, ""

        # Trailing punctuation strongly indicating cut-off
        if last_line.endswith((",", "-", "—", "...", "…")):
            return True, "Content ends with trailing punctuation suggesting truncation"

        # Check trailing lowercase connector words (avoiding false positives on uppercase labels like "Class A")
        raw_tokens = last_line.split()
        if raw_tokens:
            raw_last = raw_tokens[-1].rstrip(",;:")
            trailing_indicators = {
                "and", "or", "the", "a", "an", "with", "is", "are", "of", "to",
                "in", "on", "for", "because", "which", "that", "including", "versus",
            }
            if raw_last in trailing_indicators:
                return True, f"Content ends abruptly with trailing word '{raw_last}'"

        return False, ""

    @classmethod
    def validate(
        cls,
        content: str,
        topic: str = "",
        length: str = "medium",
        doc_type: str = "docx",
    ) -> ValidationResult:
        """Comprehensive, context-aware quality validation for generated content."""
        details: Dict[str, Any] = {}

        # 1. Basic emptiness / placeholder check
        is_ph, ph_reason = cls.is_placeholder(content)
        total_words, prose_words, code_words = cls.count_words_detailed(content)
        details["prose_words"] = prose_words
        details["code_words"] = code_words

        if is_ph:
            return ValidationResult(
                is_valid=False,
                word_count=total_words,
                section_count=0,
                detected_issues=[ph_reason],
                score=0.0,
                topic_matched=False,
                details={**details, "reason": ph_reason},
            )

        critical_issues: List[str] = []
        warnings: List[str] = []

        # 2. Context-aware check for genuine unresolved template variables
        unresolved = cls.find_unresolved_templates(content)
        if unresolved:
            critical_issues.append(f"Unresolved template variables found: {', '.join(unresolved)}")

        # 3. Word count & Section count
        sections = cls.count_sections(content)
        details["word_count"] = total_words
        details["section_count"] = sections

        threshold = cls.THRESHOLDS.get((length or "medium").lower(), cls.THRESHOLDS["medium"])
        min_words = threshold["min_words"]
        min_sections = threshold["min_sections"]

        if total_words < min_words:
            critical_issues.append(
                f"Content is substantially shorter than requested ({total_words} words vs min {min_words} for {length})"
            )

        if code_words > 0 and prose_words < 15:
            critical_issues.append(
                f"Document contains code without sufficient explanatory prose ({prose_words} prose words)"
            )

        if sections < min_sections:
            msg = f"Content has fewer structural sections than requested ({sections} headings vs min {min_sections} for {length})"
            if min_sections >= 2 and sections == 0:
                critical_issues.append(msg)
            else:
                warnings.append(msg)

        # 4. Topic relevance
        topic_ok, topic_data = cls.check_topic_relevance(content, topic)
        if not topic_ok:
            critical_issues.append(
                f"Content does not appear to match requested topic '{topic}' (missing keywords: {topic_data})"
            )
        details["topic_matched"] = topic_ok

        # 5. Truncation check
        is_trunc, trunc_reason = cls.check_truncation(content)
        if is_trunc:
            critical_issues.append(f"Incomplete generation: {trunc_reason}")
        details["truncation"] = trunc_reason

        # 6. Deterministic Python syntax & invalid-escape validation for fenced ```python blocks
        import ast as _ast
        import warnings as _warnings
        py_syntax_errors: List[str] = []
        for idx_py, py_code in enumerate(re.findall(r"```(?:python|py)\s*\n([\s\S]*?)```", content, re.IGNORECASE), 1):
            try:
                with _warnings.catch_warnings(record=True) as caught_w:
                    _warnings.simplefilter("always", SyntaxWarning)
                    _ast.parse(py_code)
                    for w in caught_w:
                        if issubclass(w.category, SyntaxWarning) and "invalid escape sequence" in str(w.message):
                            warnings.append(f"Python block {idx_py} line {w.lineno}: {w.message} (use raw string r'...')")
            except SyntaxError as syn_e:
                py_syntax_errors.append(f"Python block {idx_py} line {syn_e.lineno}: {syn_e.msg}")
        if py_syntax_errors:
            critical_issues.append(f"Invalid Python code syntax ({'; '.join(py_syntax_errors[:2])})")
            details["python_syntax_errors"] = py_syntax_errors

        # 7. Deterministic LaTeX static linting for fenced ```latex/```tex blocks or full \documentclass docs
        lx_errors, lx_warnings, lx_lessons = cls.lint_latex_blocks(content)
        if lx_errors:
            critical_issues.extend(lx_errors)
            details["latex_errors"] = lx_errors
        if lx_warnings:
            warnings.extend(lx_warnings)
            details["latex_warnings"] = lx_warnings
        if lx_lessons:
            details["latex_lessons"] = lx_lessons

        all_issues = critical_issues + warnings

        is_valid = len(critical_issues) == 0 and total_words >= min_words

        score = 1.0
        if total_words < min_words:
            score -= 0.3 * (1.0 - (total_words / max(min_words, 1)))
        if code_words > 0 and prose_words < 15:
            score -= 0.25
        if not topic_ok:
            score -= 0.4
        if is_trunc:
            score -= 0.2
        if unresolved:
            score -= 0.25
        if py_syntax_errors:
            score -= 0.35
        if lx_errors:
            score -= 0.35
        if sections < min_sections:
            score -= 0.1
        score = max(0.0, min(1.0, score))
        if not is_valid:
            score = min(score, 0.59)

        return ValidationResult(
            is_valid=is_valid,
            word_count=total_words,
            section_count=sections,
            detected_issues=all_issues,
            score=score,
            topic_matched=topic_ok,
            details=details,
        )

    @classmethod
    def validate_office_input(cls, content: str, title: str = "", doc_type: str = "docx") -> ValidationResult:
        """
        Standalone validation before office_suite creates any file.
        Rejects empty content, stubs, ellipses, and unresolved app templates
        while allowing legitimate math/LaTeX/code/JSON curly braces.
        """
        issues: List[str] = []
        is_ph, ph_reason = cls.is_placeholder(content)
        words = cls.count_words(content)
        if is_ph:
            return ValidationResult(
                is_valid=False,
                word_count=words,
                section_count=0,
                detected_issues=[ph_reason],
                score=0.0,
                topic_matched=False,
                details={"input_rejected": True, "reason": ph_reason},
            )

        sections = cls.count_sections(content)
        min_words = 25
        if words < min_words:
            issues.append(f"Body content has only {words} words (minimum required: {min_words})")

        unresolved = cls.find_unresolved_templates(content)
        if unresolved:
            issues.append(f"Unresolved template variables: {', '.join(unresolved)}")

        is_valid = len(issues) == 0
        return ValidationResult(
            is_valid=is_valid,
            word_count=words,
            section_count=sections,
            detected_issues=issues,
            score=1.0 if is_valid else 0.2,
            topic_matched=True,
            details={"input_validated": True, "word_count": words, "section_count": sections},
        )

    # ── Deterministic LaTeX Static Linter (no TeX binary required) ────────────

    _LATEX_PACKAGE_USAGE: Dict[str, str] = {
        "pgfplots": r"\\begin\{axis\}|\\begin\{tikzpicture\}|\\addplot\b|\\pgfplotsset\b",
        "tikz": r"\\begin\{tikzpicture\}|\\tikz\b|\\usetikzlibrary\b",
        "booktabs": r"\\(?:toprule|midrule|bottomrule|cmidrule)\b",
        "graphicx": r"\\includegraphics\b",
        "listings": r"\\begin\{lstlisting\}|\\lstinputlisting\b|\\lstset\b",
        "algorithm2e": r"\\begin\{algorithm\}|\\KwData\b|\\KwResult\b",
        "algpseudocode": r"\\begin\{algorithmic\}|\\State\b|\\Require\b",
        "multirow": r"\\multirow\b",
        "subcaption": r"\\begin\{subfigure\}|\\subcaption\b",
    }

    _VERBATIM_ENVS = ("verbatim", "verbatim*", "lstlisting", "minted", "comment", "filecontents")

    @classmethod
    def _extract_latex_sources(cls, content: str) -> List[str]:
        """Extract fenced ```latex/```tex blocks, or the whole text if it is a raw \\documentclass source."""
        if not content:
            return []
        blocks = re.findall(r"```(?:latex|tex)\s*\n([\s\S]*?)```", content, re.IGNORECASE)
        if blocks:
            return [b for b in blocks if b.strip()]
        if r"\documentclass" in content and (r"\begin{document}" in content or r"\usepackage" in content):
            return [content]
        return []

    @classmethod
    def _strip_latex_comments_and_verbatim(cls, src: str) -> str:
        """Strip verbatim-like environments and unescaped % line comments while preserving escaped \\%."""
        cleaned = src
        for env in cls._VERBATIM_ENVS:
            cleaned = re.sub(
                rf"\\begin\{{{re.escape(env)}\}}[\s\S]*?\\end\{{{re.escape(env)}\}}",
                "\n",
                cleaned,
            )
        out_lines: List[str] = []
        for ln in cleaned.splitlines():
            buf: List[str] = []
            i = 0
            n = len(ln)
            while i < n:
                ch = ln[i]
                if ch == "\\" and i + 1 < n:
                    buf.append(ch)
                    buf.append(ln[i + 1])
                    i += 2
                    continue
                if ch == "%":
                    break
                buf.append(ch)
                i += 1
            out_lines.append("".join(buf))
        return "\n".join(out_lines)

    @classmethod
    def _check_latex_braces(cls, src: str) -> Optional[str]:
        """Verify balanced unescaped curly braces outside comments and verbatim blocks."""
        depth = 0
        i = 0
        n = len(src)
        while i < n:
            ch = src[i]
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth < 0:
                    return "Unbalanced '}' closing brace before matching '{'"
            i += 1
        if depth > 0:
            return f"Unclosed '{{' brace(s) detected ({depth} unclosed)"
        return None

    @classmethod
    def lint_latex_blocks(cls, content: str) -> Tuple[List[str], List[str], List[Dict[str, str]]]:
        """
        Statically validate fenced ```latex/```tex blocks (or standalone \\documentclass documents).
        Returns (critical_errors, warnings, lesson_records). Never flags plain Markdown/KaTeX prose.
        """
        sources = cls._extract_latex_sources(content)
        if not sources:
            return [], [], []

        errors: List[str] = []
        warnings: List[str] = []
        lessons: List[Dict[str, str]] = []

        def _add_lesson(sig: str, err_pat: str, fix_rule: str) -> None:
            if not any(ls["error_sig"] == sig for ls in lessons):
                lessons.append({"error_sig": sig, "error_pattern": err_pat, "fix_rule": fix_rule})

        for idx, raw_src in enumerate(sources, 1):
            label = f"LaTeX block {idx}" if len(sources) > 1 else "LaTeX"
            src = cls._strip_latex_comments_and_verbatim(raw_src)

            # Collect loaded packages (handles \usepackage[opts]{pkg1,pkg2})
            pkgs: set[str] = set()
            for m in re.finditer(r"\\usepackage(?:\[[^\]]*\])?\{([^}]+)\}", src):
                for p in m.group(1).split(","):
                    pn = p.strip().lower()
                    if pn:
                        pkgs.add(pn)

            has_doc_begin = bool(re.search(r"\\begin\{document\}", src))
            has_doc_end = bool(re.search(r"\\end\{document\}", src))
            if has_doc_begin and not has_doc_end:
                errors.append(f"{label}: Missing \\end{{document}} (truncated document)")
                _add_lesson(
                    "latex_missing_end_document",
                    "missing \\end{document}",
                    "Always close every \\begin{document} with \\end{document} and avoid truncating output.",
                )

            # Environment balance stack
            stack: List[str] = []
            mismatch_msg = ""
            for m in re.finditer(r"\\(begin|end)\{([A-Za-z0-9*]+)\}", src):
                kind, env_name = m.group(1), m.group(2)
                if kind == "begin":
                    stack.append(env_name)
                else:
                    if not stack:
                        mismatch_msg = f"{label}: Unexpected \\end{{{env_name}}} without matching \\begin{{{env_name}}}"
                        break
                    top = stack.pop()
                    if top != env_name:
                        mismatch_msg = f"{label}: Mismatched \\end{{{env_name}}} for open \\begin{{{top}}}"
                        break
            if mismatch_msg:
                errors.append(mismatch_msg)
                _add_lesson(
                    "latex_unbalanced_env",
                    "mismatched \\begin/\\end environments",
                    "Match every \\begin{env} with the exact corresponding \\end{env} in LIFO order.",
                )
            elif stack and not (stack == ["document"] and has_doc_begin and not has_doc_end):
                errors.append(f"{label}: Unclosed environment(s): {', '.join(stack[:3])}")
                _add_lesson(
                    "latex_unclosed_env",
                    "unclosed LaTeX environment",
                    "Close all opened \\begin{...} environments before ending the document.",
                )

            # Curly brace balance
            brace_err = cls._check_latex_braces(src)
            if brace_err:
                errors.append(f"{label}: {brace_err}")
                _add_lesson(
                    "latex_unbalanced_braces",
                    "unbalanced curly braces",
                    "Balance every unescaped '{' and '}' inside LaTeX commands and math expressions.",
                )

            # amsthm + \newtheorem{proof} collision
            if "amsthm" in pkgs and re.search(r"\\newtheorem\*?\{proof\}", src):
                errors.append(f"{label}: \\newtheorem{{proof}} collides with amsthm (proof environment is already defined)")
                _add_lesson(
                    "latex_amsthm_proof_collision",
                    "\\newtheorem{proof} with amsthm",
                    "Never redefine \\newtheorem{proof} when loading amsthm; use amsthm's built-in proof environment.",
                )

            # Body split for TOC / unused packages / $$ checks
            body = src.split(r"\begin{document}", 1)[1] if has_doc_begin else src
            if has_doc_end:
                body = body.split(r"\end{document}", 1)[0]

            # \tableofcontents with only starred headings -> blank TOC
            if re.search(r"\\tableofcontents\b", body):
                starred = len(re.findall(r"\\(?:chapter|section|subsection)\*", body))
                numbered = len(re.findall(r"\\(?:chapter|section|subsection)(?!\*)\s*(?:\[[^\]]*\])?\{", body))
                if starred > 0 and numbered == 0:
                    errors.append(f"{label}: \\tableofcontents produces a blank TOC because all headings use starred forms (\\section*)")
                    _add_lesson(
                        "latex_blank_toc_starred",
                        "\\tableofcontents with starred \\section*",
                        "Use unstarred \\section{...} / \\chapter{...} headings whenever \\tableofcontents is present.",
                    )

            # Deprecated $$...$$ inside amsmath document
            if "amsmath" in pkgs and re.search(r"(?<!\\)\$\$[\s\S]+?(?<!\\)\$\$", body):
                errors.append(f"{label}: Avoid deprecated $$...$$ display math with amsmath; use \\[...\\] or equation*/align*")
                _add_lesson(
                    "latex_amsmath_double_dollar",
                    "deprecated $$...$$ with amsmath",
                    "Use \\[...\\], equation*, or align* instead of $$...$$ inside LaTeX documents loading amsmath.",
                )

            # Unused heavyweight packages
            unused_pkgs = [
                pkg
                for pkg, usage_rx in cls._LATEX_PACKAGE_USAGE.items()
                if pkg in pkgs and not re.search(usage_rx, body)
            ]
            if unused_pkgs:
                warnings.append(f"{label}: Unused loaded package(s): {', '.join(sorted(unused_pkgs))}")
                _add_lesson(
                    "latex_unused_packages",
                    "unused LaTeX packages",
                    "Only load \\usepackage{pgfplots,tikz,booktabs,graphicx,listings} when matching commands are actually used.",
                )

        return errors, warnings, lessons


_PROTOCOL_TOKEN_RE = re.compile(
    r"(?:<\|(?:im_start|im_end|endoftext|end|assistant|user|system|start_of_turn|end_of_turn)[^|>]*\|>|<start_of_turn>(?:model|user)\s*|<end_of_turn>|<think>[\s\S]*?</think>)",
    re.IGNORECASE,
)


def sanitize_model_output(text: str) -> str:
    """
    Strip internal chat-template tokens, leaked thinking blocks, or bare role markers
    while strictly preserving math, LaTeX, Unicode, curly braces, and code indentation.
    Unclosed <think> is only stripped when it starts the response so prose discussing
    the literal tag is never truncated.
    """
    if not text:
        return ""
    cleaned = _PROTOCOL_TOKEN_RE.sub("", text)
    cleaned = re.sub(r"^\s*<think>[\s\S]*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"^(?:\s*(?:assistant|model)\s*(?::\s*|\r?\n\s*))+", "", cleaned, flags=re.IGNORECASE)
    stripped = cleaned.strip()
    if stripped.lower() in ("assistant", "user", "system", "model"):
        return ""
    return stripped
