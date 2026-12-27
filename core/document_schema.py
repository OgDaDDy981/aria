"""
ARIA — Structured Document Representation & Deterministic Parser
Converts generated Markdown / section drafts into a normalized structured
document AST (title, sections, headings, paragraphs, bullet/numbered lists,
tables, math blocks, code blocks, callouts) for deterministic rendering into
Word (.docx), PowerPoint (.pptx), PDF (.pdf), and open Word COM documents.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class DocumentBlock:
    """Single structural block inside a document section."""
    kind: str  # "paragraph" | "bullet_list" | "numbered_list" | "table" | "code_block" | "math_block" | "callout" | "divider"
    text: str = ""
    items: List[str] = field(default_factory=list)
    rows: List[List[str]] = field(default_factory=list)
    language: str = ""
    level: int = 0


@dataclass
class DocumentSection:
    """Named section with heading level and ordered blocks."""
    heading: str
    level: int = 2
    blocks: List[DocumentBlock] = field(default_factory=list)


@dataclass
class StructuredDocument:
    """Normalized representation of an educational/technical document."""
    title: str
    subject: str = ""
    sections: List[DocumentSection] = field(default_factory=list)
    raw_markdown: str = ""

    @property
    def all_blocks(self) -> List[tuple[Optional[DocumentSection], DocumentBlock]]:
        out: List[tuple[Optional[DocumentSection], DocumentBlock]] = []
        for sec in self.sections:
            for blk in sec.blocks:
                out.append((sec, blk))
        return out


def strip_inline_markdown(text: str) -> str:
    """Strip inline bold/italic/code markers cleanly when plain text is needed."""
    s = str(text or "")
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", s)
    s = re.sub(r"(?<!\*)\*([^\*\n]+?)\*(?!\*)", r"\1", s)
    s = re.sub(r"`([^`\n]+)`", r"\1", s)
    return s


def parse_markdown_to_structured_doc(
    markdown: str,
    fallback_title: str = "Document",
    subject: str = "",
) -> StructuredDocument:
    """
    Deterministically parse Markdown (including LaTeX math blocks, fenced code
    blocks, tables, bullet/numbered lists, callouts, and dividers) into a
    StructuredDocument without dropping trailing unclosed blocks.
    """
    src = (markdown or "").replace("\r\n", "\n").replace("\r", "\n")
    doc_title = ""
    sections: List[DocumentSection] = []
    current_section: Optional[DocumentSection] = None

    def ensure_section(heading: str = "", level: int = 2) -> DocumentSection:
        nonlocal current_section
        if current_section is None:
            current_section = DocumentSection(heading=heading, level=level)
            sections.append(current_section)
        return current_section

    lines = src.split("\n")
    i = 0
    in_code = False
    code_lang = ""
    code_buf: List[str] = []
    in_math = False
    math_buf: List[str] = []
    table_buf: List[str] = []
    bullet_buf: List[str] = []
    number_buf: List[str] = []

    def flush_table() -> None:
        if not table_buf:
            return
        rows: List[List[str]] = []
        for tl in table_buf:
            inner = tl.strip().strip("|")
            if re.match(r"^[\s\-\|\:]+$", inner):
                continue
            cells = [c.strip() for c in tl.strip().strip("|").split("|")]
            if cells:
                rows.append(cells)
        table_buf.clear()
        if rows:
            ensure_section().blocks.append(DocumentBlock(kind="table", rows=rows))

    def flush_bullets() -> None:
        if bullet_buf:
            ensure_section().blocks.append(DocumentBlock(kind="bullet_list", items=list(bullet_buf)))
            bullet_buf.clear()

    def flush_numbers() -> None:
        if number_buf:
            ensure_section().blocks.append(DocumentBlock(kind="numbered_list", items=list(number_buf)))
            number_buf.clear()

    def flush_non_text_buffers() -> None:
        flush_table()
        flush_bullets()
        flush_numbers()

    while i < len(lines):
        raw_line = lines[i]
        s = raw_line.strip()
        i += 1

        # Fenced code blocks
        if s.startswith("```"):
            flush_non_text_buffers()
            if in_code:
                ensure_section().blocks.append(
                    DocumentBlock(kind="code_block", text="\n".join(code_buf), language=code_lang)
                )
                code_buf.clear()
                code_lang = ""
                in_code = False
            else:
                in_code = True
                code_lang = s[3:].strip()
            continue
        if in_code:
            code_buf.append(raw_line)
            continue

        # Display math blocks ($$ ... $$ or \[ ... \], allowing optional trailing punctuation)
        if s.startswith("$$") or s.startswith(r"\["):
            flush_non_text_buffers()
            m_dd_one = re.fullmatch(r"\$\$(.+?)\$\$[.,;:]?", s)
            m_br_one = re.fullmatch(r"\\\[(.+?)\\\][.,;:]?", s)
            if not in_math and m_dd_one:
                ensure_section().blocks.append(DocumentBlock(kind="math_block", text=m_dd_one.group(1).strip()))
                continue
            if not in_math and m_br_one:
                ensure_section().blocks.append(DocumentBlock(kind="math_block", text=m_br_one.group(1).strip()))
                continue
            if in_math:
                ensure_section().blocks.append(DocumentBlock(kind="math_block", text="\n".join(math_buf).strip()))
                math_buf.clear()
                in_math = False
            else:
                in_math = True
                rest = s[2:].strip()
                if rest:
                    math_buf.append(rest)
            continue
        if in_math:
            m_dd_end = re.fullmatch(r"(.*?)\$\$[.,;:]?", s)
            m_br_end = re.fullmatch(r"(.*?)\\\][.,;:]?", s)
            if m_dd_end or m_br_end:
                tail = (m_dd_end.group(1) if m_dd_end else m_br_end.group(1)).strip()
                if tail:
                    math_buf.append(tail)
                ensure_section().blocks.append(DocumentBlock(kind="math_block", text="\n".join(math_buf).strip()))
                math_buf.clear()
                in_math = False
                continue
            # Defensive recovery: if an LLM forgets the closing $$ / \], never swallow subsequent
            # Markdown headings, code fences, tables, blockquotes, or prose lists into a giant math_block.
            looks_like_markdown_exit = bool(
                re.match(r"^(?:#{1,6}\s+\S|```|>\s+\S|[-*•]\s+\S|\d+[\.\)]\s+\S|\|.+\|$|-{3,}$|\*{3,}$)", s)
            )
            if looks_like_markdown_exit:
                recovered = "\n".join(math_buf).strip()
                math_buf.clear()
                in_math = False
                if recovered:
                    # Emit unclosed math line cleanly so KaTeX renders it without swallowing the document
                    is_single_expr = (
                        "\n" not in recovered
                        and not re.search(r"(?:^|\s)#{1,6}\s|\$", recovered)
                        and len(recovered) <= 220
                    )
                    ensure_section().blocks.append(
                        DocumentBlock(kind="math_block" if is_single_expr else "paragraph", text=recovered)
                    )
                # Fall through and parse the current Markdown line normally!
            else:
                math_buf.append(raw_line)
                continue

        # Markdown table lines
        if s.startswith("|") and s.endswith("|") and "|" in s[1:-1]:
            flush_bullets()
            flush_numbers()
            table_buf.append(s)
            continue
        flush_table()

        if not s:
            flush_bullets()
            flush_numbers()
            continue

        # Horizontal rules
        if re.fullmatch(r"(?:-{3,}|\*{3,}|_{3,})", s):
            flush_non_text_buffers()
            ensure_section().blocks.append(DocumentBlock(kind="divider"))
            continue

        # Headings (# .. ######)
        m_h = re.match(r"^(#{1,6})\s+(.+)$", s)
        if m_h:
            flush_non_text_buffers()
            level = len(m_h.group(1))
            htext = strip_inline_markdown(m_h.group(2).strip())
            if level == 1 and not doc_title:
                doc_title = htext
                continue
            current_section = DocumentSection(heading=htext, level=level)
            sections.append(current_section)
            continue

        # Bullets
        if s.startswith("- ") or s.startswith("* ") or s.startswith("• "):
            flush_numbers()
            bullet_buf.append(s[2:].strip())
            continue
        flush_bullets()

        # Numbered lists
        m_num = re.match(r"^\d+[\.\)]\s+(.+)$", s)
        if m_num:
            number_buf.append(m_num.group(1).strip())
            continue
        flush_numbers()

        # Blockquote / Callout
        if s.startswith("> "):
            ensure_section().blocks.append(DocumentBlock(kind="callout", text=s[2:].strip()))
            continue

        # Regular paragraph
        ensure_section().blocks.append(DocumentBlock(kind="paragraph", text=s))

    # Flush any unclosed buffers at EOF so nothing is ever lost
    if in_code and code_buf:
        ensure_section().blocks.append(
            DocumentBlock(kind="code_block", text="\n".join(code_buf), language=code_lang)
        )
    if in_math and math_buf:
        ensure_section().blocks.append(DocumentBlock(kind="math_block", text="\n".join(math_buf).strip()))
    flush_non_text_buffers()

    final_title = doc_title or fallback_title or "Document"
    return StructuredDocument(
        title=final_title,
        subject=subject or final_title,
        sections=[sec for sec in sections if sec.heading or sec.blocks],
        raw_markdown=src,
    )
