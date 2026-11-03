"""
ARIA — Rich Text Renderer for CustomTkinter
Parses Markdown-like syntax and renders it with proper formatting in CTkTextbox.
Supports: **bold**, *italic*, `code`, ```code blocks```, ## headings, bullet lists, LaTeX math.
"""

import re
from typing import Optional
import customtkinter as ctk


# ── Theme constants (match main_window.py) ────────────────────────────────────
_THEME = {
    "bg_main":      "#0f0f17",
    "bg_card":      "#1a1a2e",
    "text_primary": "#e2e8f0",
    "text_secondary":"#a0aec0",
    "text_muted":   "#718096",
    "accent":       "#7c3aed",
    "accent_light": "#a78bfa",
    "code_bg":      "#1e1e30",
    "code_fg":      "#c4b5fd",
    "heading_fg":   "#f1f5f9",
    "link_fg":      "#60a5fa",
    "success":      "#34d399",
    "error":        "#f87171",
    "warning":      "#fbbf24",
}

# ── Markdown regex patterns ───────────────────────────────────────────────────
_CODE_BLOCK = re.compile(r'```(\w*)\n(.*?)```', re.DOTALL)
_INLINE_CODE = re.compile(r'`([^`\n]+?)`')
_BOLD = re.compile(r'\*\*(.+?)\*\*')
_ITALIC = re.compile(r'(?<!\*)\*([^*\n]+?)\*(?!\*)')
_HEADING3 = re.compile(r'^### (.+)$', re.MULTILINE)
_HEADING2 = re.compile(r'^## (.+)$', re.MULTILINE)
_HEADING1 = re.compile(r'^# (.+)$', re.MULTILINE)
_BULLET = re.compile(r'^(\s*)[-•*]\s+(.+)$', re.MULTILINE)
_NUMBERED = re.compile(r'^(\s*)\d+\.\s+(.+)$', re.MULTILINE)
_DISPLAY_MATH = re.compile(r'\$\$(.+?)\$\$', re.DOTALL)
_INLINE_MATH = re.compile(r'\$([^$\n]+?)\$')


class RichTextRenderer:
    """Renders markdown-formatted text into a CTkTextbox with rich formatting."""

    def __init__(self, textbox: ctk.CTkTextbox):
        self.tb = textbox
        self._math_images = []  # Keep references so GC doesn't destroy them
        self._setup_tags()

    def _setup_tags(self):
        """Configure text tags for rich formatting."""
        t = self.tb

        # Headings
        t._textbox.tag_config("h1", font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"),
                      foreground=_THEME["heading_fg"], spacing1=12, spacing3=6)
        t._textbox.tag_config("h2", font=ctk.CTkFont(family="Segoe UI", size=17, weight="bold"),
                      foreground=_THEME["heading_fg"], spacing1=10, spacing3=5)
        t._textbox.tag_config("h3", font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"),
                      foreground=_THEME["accent_light"], spacing1=8, spacing3=4)

        # Inline styles
        t._textbox.tag_config("bold", font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
                      foreground=_THEME["text_primary"])
        t._textbox.tag_config("italic", font=ctk.CTkFont(family="Segoe UI", size=13, slant="italic"),
                      foreground=_THEME["text_secondary"])
        t._textbox.tag_config("code_inline",
                      font=ctk.CTkFont(family="Cascadia Code", size=12),
                      foreground=_THEME["code_fg"],
                      background=_THEME["code_bg"])

        # Code block
        t._textbox.tag_config("code_block",
                      font=ctk.CTkFont(family="Cascadia Code", size=12),
                      foreground=_THEME["code_fg"],
                      background=_THEME["code_bg"],
                      spacing1=6, spacing3=6, lmargin1=16, lmargin2=16, rmargin=16)

        # Lists
        t._textbox.tag_config("bullet", lmargin1=24, lmargin2=36,
                      font=ctk.CTkFont(family="Segoe UI", size=13),
                      foreground=_THEME["text_primary"])
        t._textbox.tag_config("numbered", lmargin1=24, lmargin2=36,
                      font=ctk.CTkFont(family="Segoe UI", size=13),
                      foreground=_THEME["text_primary"])

        # Normal body
        t._textbox.tag_config("body", font=ctk.CTkFont(family="Segoe UI", size=13),
                      foreground=_THEME["text_primary"],
                      spacing1=2, spacing3=2)

        # Math
        t._textbox.tag_config("math", justify="center", spacing1=6, spacing3=6)

    def render(self, text: str):
        """Parse markdown text and render into the textbox with rich formatting."""
        self.tb.configure(state="normal")
        self.tb.delete("0.0", "end")
        self._math_images.clear()

        if not text or not text.strip():
            self.tb.configure(state="disabled")
            return

        # Process code blocks first — they should not be parsed for markdown
        segments = self._extract_code_blocks(text)

        for seg in segments:
            if seg["type"] == "code_block":
                self._insert_code_block(seg["content"], seg.get("lang", ""))
            elif seg["type"] == "text":
                self._render_markdown_block(seg["content"])

        self.tb.configure(state="disabled")

    def _extract_code_blocks(self, text: str) -> list:
        """Split text into code block segments and text segments."""
        segments = []
        pos = 0
        for match in _CODE_BLOCK.finditer(text):
            start, end = match.start(), match.end()
            if pos < start:
                segments.append({"type": "text", "content": text[pos:start]})
            segments.append({
                "type": "code_block",
                "lang": match.group(1),
                "content": match.group(2).strip()
            })
            pos = end
        if pos < len(text):
            segments.append({"type": "text", "content": text[pos:]})
        return segments

    def _insert_code_block(self, code: str, lang: str = ""):
        """Insert a styled code block."""
        header = f"  {lang.upper()}  \n" if lang else ""
        if header:
            self.tb.insert("end", header, "h3")
        self.tb.insert("end", code + "\n\n", "code_block")

    def _render_markdown_block(self, text: str):
        """Render a block of text with markdown formatting."""
        lines = text.split("\n")
        i = 0
        while i < len(lines):
            line = lines[i]

            # Skip empty lines
            if not line.strip():
                self.tb.insert("end", "\n")
                i += 1
                continue

            # Headings
            m = _HEADING1.match(line)
            if m:
                self.tb.insert("end", m.group(1) + "\n", "h1")
                i += 1
                continue
            m = _HEADING2.match(line)
            if m:
                self.tb.insert("end", m.group(1) + "\n", "h2")
                i += 1
                continue
            m = _HEADING3.match(line)
            if m:
                self.tb.insert("end", m.group(1) + "\n", "h3")
                i += 1
                continue

            # Bullet points
            m = _BULLET.match(line)
            if m:
                content = m.group(2)
                self._insert_inline_formatted("  •  " + content + "\n", "bullet")
                i += 1
                continue

            # Numbered lists
            m = _NUMBERED.match(line)
            if m:
                content = m.group(2)
                self._insert_inline_formatted("     " + content + "\n", "numbered")
                i += 1
                continue

            # Display math ($$...$$) on its own line
            m = _DISPLAY_MATH.match(line.strip())
            if m:
                self._insert_math(m.group(1), display=True)
                i += 1
                continue

            # Normal text with inline formatting
            self._insert_inline_formatted(line + "\n", "body")
            i += 1

    def _insert_inline_formatted(self, text: str, base_tag: str = "body"):
        """Insert text with inline bold, italic, code, and math formatting."""
        # Build a list of (text, tags) tuples
        parts = self._parse_inline(text)
        for content, tags in parts:
            if tags:
                self.tb.insert("end", content, tags)
            else:
                self.tb.insert("end", content, base_tag)

    def _parse_inline(self, text: str) -> list:
        """Parse inline markdown into (text, tag) pairs."""
        result = []
        pos = 0

        # Combined pattern for inline elements
        # Order matters: bold before italic, inline code before all
        pattern = re.compile(
            r'`([^`\n]+?)`'           # inline code
            r'|\$([^$\n]+?)\$'         # inline math
            r'|\*\*(.+?)\*\*'          # bold
            r'|(?<!\*)\*([^*\n]+?)\*(?!\*)'  # italic
        )

        for m in pattern.finditer(text):
            start, end = m.start(), m.end()
            # Text before this match
            if pos < start:
                result.append((text[pos:start], None))

            if m.group(1) is not None:
                result.append((m.group(1), "code_inline"))
            elif m.group(2) is not None:
                # Inline math — render as styled text (fallback for simple math)
                result.append((m.group(2), "code_inline"))
            elif m.group(3) is not None:
                result.append((m.group(3), "bold"))
            elif m.group(4) is not None:
                result.append((m.group(4), "italic"))

            pos = end

        if pos < len(text):
            result.append((text[pos:], None))

        return result

    def _insert_math(self, expr: str, display: bool = False):
        """Insert LaTeX math expression — rendered as an image if possible, otherwise as styled text."""
        try:
            from ui.math_renderer import render_latex_to_image
            img = render_latex_to_image(
                expr, fontsize=16 if display else 13,
                bg_color=_THEME["bg_card"],
                text_color=_THEME["text_primary"]
            )
            if img:
                ctk_img = ctk.CTkImage(light_image=img, dark_image=img,
                                        size=(img.width, img.height))
                self._math_images.append(ctk_img)
                label = ctk.CTkLabel(self.tb, image=ctk_img, text="",
                                      fg_color="transparent")
                self.tb.window_create("end", window=label)
                self.tb.insert("end", "\n")
                return
        except Exception:
            pass

        # Fallback: render as styled monospace text
        prefix = "\n" if display else ""
        suffix = "\n" if display else ""
        self.tb.insert("end", f"{prefix}{expr}{suffix}", "code_inline")
