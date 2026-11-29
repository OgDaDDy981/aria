"""
ARIA — Content Validation Module
Provides reusable, multi-tier content validation for text generation and document creation pipelines.
Enforces quality thresholds, detects placeholders, unfulfilled templates, topic divergence,
and truncated responses.
"""

import re
from dataclasses import dataclass, field
from typing import Optional, List, Tuple, Dict, Any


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
    """Comprehensive content validator ensuring high-standard educational and professional outputs."""

    # Explicit placeholder regexes
    PLACEHOLDER_REGEXES = [
        re.compile(r"^\s*(?:\.\.\.|…|\.|\-)\s*$", re.IGNORECASE),
        re.compile(r"\[(?:insert|add|placeholder|todo|content|text|title).*?\]", re.IGNORECASE),
        re.compile(r"\b(?:lorem\s+ipsum|dolor\s+sit\s+amet|sample\s+text|placeholder\s+text|content\s+goes\s+here|insert\s+content\s+here|your\s+text\s+here|body\s+content\s+here)\b", re.IGNORECASE),
        re.compile(r"^\s*(?:todo|tbd|none|n/a|pending|coming soon)\s*$", re.IGNORECASE),
        re.compile(r"^\s*here\s+are\s+the\s+notes\s*:\s*$", re.IGNORECASE),
    ]

    # Template variable placeholders like {topic}, {filename}, etc.
    TEMPLATE_VAR_REGEX = re.compile(r"\{[a-zA-Z0-9_]+\}")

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
        "what", "is", "are", "inside", "that", "this", "my", "your"
    }

    @classmethod
    def is_placeholder(cls, text: str) -> Tuple[bool, str]:
        """Check if text is empty, an ellipsis, or an obvious placeholder."""
        if not text or not text.strip():
            return True, "Content is completely empty or whitespace only"

        cleaned = text.strip()

        # Check pure ellipsis
        if cleaned in ("...", "…", ".", "-", "--"):
            return True, f"Content is a literal ellipsis or punctuation: '{cleaned}'"

        # Check against placeholder regexes
        for rx in cls.PLACEHOLDER_REGEXES:
            if rx.search(cleaned):
                return True, f"Content matches placeholder pattern: {rx.pattern}"

        # If content has only 1-4 words and is an obvious placeholder
        words = cleaned.split()
        if len(words) < 5 and any(w.lower() in ("placeholder", "todo", "tbd", "...", "sample") for w in words):
            return True, f"Content is trivial stub ({len(words)} words): '{cleaned}'"

        return False, ""

    @classmethod
    def is_invalid_title(cls, title: str) -> Tuple[bool, str]:
        """Check if a document title is empty, an ellipsis, or an explicit placeholder."""
        if not title or not title.strip():
            return True, "Title is empty"
        cleaned = title.strip()
        if cleaned in ("...", "…", ".", "-", "--"):
            return True, f"Title is literal ellipsis: '{cleaned}'"
        for rx in cls.PLACEHOLDER_REGEXES:
            if rx.search(cleaned):
                return True, f"Title matches placeholder pattern: '{cleaned}'"
        return False, ""

    @classmethod
    def count_words(cls, text: str) -> int:
        """Count words in text, ignoring markdown markup symbols."""
        if not text:
            return 0
        # Strip code fences and table markers
        cleaned = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
        cleaned = re.sub(r"\|", " ", cleaned)
        cleaned = re.sub(r"[#*_>`~=-]", " ", cleaned)
        words = cleaned.split()
        return len(words)

    @classmethod
    def count_sections(cls, text: str) -> int:
        """Count markdown headings (#, ##, ###), bold titles, or prominent section headers."""
        if not text:
            return 0
        lines = text.split("\n")
        section_count = 0
        for line in lines:
            stripped = line.strip()
            # 1. Markdown headings (#, ##, ###, ####)
            if re.match(r"^#{1,4}\s+\S+", stripped):
                section_count += 1
            # 2. Bold headers like **1. Introduction:** or **Key Concepts**
            elif re.match(r"^(?:\d+[\.\)]\s*)?\*\*[A-Za-z0-9\s_-]{3,50}\*\*[:]?$", stripped):
                section_count += 1
            # 3. Numbered sections like 1. Introduction or Section 1:
            elif re.match(r"^(?:Section\s+\d+|[0-9]+[\.\)])\s+[A-Za-z0-9\s_-]{3,50}[:]?$", stripped):
                section_count += 1
            # 4. Prominent headers ending with colon like Introduction: or Overview:
            elif re.match(r"^[A-Z][A-Za-z0-9\s_-]{3,40}:$", stripped):
                section_count += 1
        return max(section_count, 1 if len(lines) > 3 else 0)

    @classmethod
    def check_topic_relevance(cls, content: str, topic: str) -> Tuple[bool, List[str]]:
        """Verify that significant topic keywords appear in the generated content."""
        if not topic or not topic.strip():
            return True, []

        # Extract meaningful topic terms
        topic_words = re.findall(r"[a-zA-Z]{3,}", topic.lower())
        keywords = [w for w in topic_words if w not in cls.TOPIC_STOP_WORDS]

        if not keywords:
            return True, []

        content_lower = content.lower()
        matched = [k for k in keywords if k in content_lower]
        missing = [k for k in keywords if k not in content_lower]

        # At least one significant keyword must match, or >= 50% of multi-word topic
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

        # Check trailing tokens that indicate sentence cut-off
        last_line = stripped.split("\n")[-1].strip()
        trailing_indicators = (
            "and", "or", "the", "a", "an", "with", "is", "are", "of", "to",
            "in", "on", "for", "because", "such as", "for example", "e.g.",
            "i.e.", "which", "that", "including", "vs.", "vs", "versus"
        )
        last_word = last_line.split()[-1].lower().rstrip(",;:-") if last_line.split() else ""
        if last_word in trailing_indicators:
            return True, f"Content ends abruptly with trailing word '{last_word}'"

        if last_line.endswith((",", "-", "—", "...", "…")):
            return True, "Content ends with trailing punctuation suggesting truncation"

        return False, ""

    @classmethod
    def validate(
        cls,
        content: str,
        topic: str = "",
        length: str = "medium",
        doc_type: str = "docx"
    ) -> ValidationResult:
        """
        Comprehensive quality validation for generated content.
        
        Args:
            content: Raw text content to validate
            topic: Target topic or prompt subject
            length: Target length ('short', 'medium', 'long')
            doc_type: Document format ('docx', 'xlsx', 'pptx', 'text')
            
        Returns:
            ValidationResult with boolean validity, word count, section count, and issues
        """
        issues = []
        details = {}

        # 1. Basic emptiness / placeholder check
        is_ph, ph_reason = cls.is_placeholder(content)
        if is_ph:
            return ValidationResult(
                is_valid=False,
                word_count=cls.count_words(content),
                section_count=0,
                detected_issues=[ph_reason],
                score=0.0,
                topic_matched=False,
                details={"reason": ph_reason}
            )

        # 2. Check for unresolved template variables
        critical_issues = []
        warnings = []

        unresolved = cls.TEMPLATE_VAR_REGEX.findall(content)
        if unresolved:
            critical_issues.append(f"Unresolved template variables found: {', '.join(set(unresolved))}")

        # 3. Word count & Section count
        words = cls.count_words(content)
        sections = cls.count_sections(content)
        details["word_count"] = words
        details["section_count"] = sections

        threshold = cls.THRESHOLDS.get(length.lower(), cls.THRESHOLDS["medium"])
        min_words = threshold["min_words"]
        min_sections = threshold["min_sections"]

        if words < min_words:
            critical_issues.append(f"Content is substantially shorter than requested ({words} words vs min {min_words} for {length})")

        if sections < min_sections:
            warnings.append(f"Content has fewer structural sections than ideal ({sections} headings vs target {min_sections} for {length})")

        # 4. Topic relevance
        topic_ok, topic_data = cls.check_topic_relevance(content, topic)
        if not topic_ok:
            critical_issues.append(f"Content does not appear to match requested topic '{topic}' (missing keywords: {topic_data})")
        details["topic_matched"] = topic_ok

        # 5. Truncation check
        is_trunc, trunc_reason = cls.check_truncation(content)
        if is_trunc:
            critical_issues.append(f"Incomplete generation: {trunc_reason}")
        details["truncation"] = trunc_reason

        all_issues = critical_issues + warnings

        # Calculate score (deduct points per issue)
        score = 1.0
        if is_ph:
            score = 0.0
        else:
            if words < min_words:
                score -= 0.3 * (1.0 - (words / max(min_words, 1)))
            if not topic_ok:
                score -= 0.4
            if is_trunc:
                score -= 0.2
            if unresolved:
                score -= 0.2
            if sections < min_sections:
                score -= 0.1
        score = max(0.0, min(1.0, score))

        is_valid = len(critical_issues) == 0 and words >= min_words

        return ValidationResult(
            is_valid=is_valid,
            word_count=words,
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
        Rejects empty content, stubs, ellipses, and unformatted placeholders.
        """
        issues = []
        is_ph, ph_reason = cls.is_placeholder(content)
        if is_ph:
            return ValidationResult(
                is_valid=False,
                word_count=cls.count_words(content),
                section_count=0,
                detected_issues=[ph_reason],
                score=0.0,
                topic_matched=False,
                details={"input_rejected": True, "reason": ph_reason}
            )

        words = cls.count_words(content)
        sections = cls.count_sections(content)

        # Baseline substantive check for office documents
        min_words = 25  # Minimum viable body content for any office document
        if words < min_words:
            issues.append(f"Body content has only {words} words (minimum required: {min_words})")

        unresolved = cls.TEMPLATE_VAR_REGEX.findall(content)
        if unresolved:
            issues.append(f"Unresolved template variables: {', '.join(set(unresolved))}")

        is_valid = (len(issues) == 0)

        return ValidationResult(
            is_valid=is_valid,
            word_count=words,
            section_count=sections,
            detected_issues=issues,
            score=1.0 if is_valid else 0.2,
            topic_matched=True,
            details={"input_validated": True, "word_count": words, "section_count": sections}
        )
