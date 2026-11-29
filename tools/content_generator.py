"""
ARIA — Content Generator Tool (v5.0)
Generates verified, structured long-form documents, notes, slide outlines, and reports
using the hardware-aware InferenceManager and ContentValidator.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional

from core.content_validator import ContentValidator
from memory.logger import logger
from tools.registry import ToolResult

CONTENT_SYSTEM_PROMPT = """You are ARIA's technical and academic writer.
Write substantive, accurate, well-structured content directly addressing the topic.

Requirements:
- Use clean Markdown: # Title, ## Section Headings, ### Subheadings, - Bullet Points, | Tables |, > Callouts
- Never output placeholders, ellipses ("..."), stubs, "[insert ...]", or "TODO" items
- Do NOT write conversational meta-talk like "Here are your notes:" — begin directly with the content
- If an exact slide count is requested, generate the exact number of content sections (## Slide Title) needed."""


class ContentGeneratorTool:
    DESCRIPTION = (
        "Generate substantive, validated Markdown content (notes, reports, slide outlines, summaries) "
        "before creating Word, PowerPoint, or PDF documents."
    )
    PARAMETERS_SCHEMA = {
        "type": "object",
        "required": ["topic"],
        "properties": {
            "topic": {"type": "string", "description": "Subject or full prompt for content generation."},
            "style": {
                "type": "string",
                "enum": ["notes", "report", "slides", "summary", "essay"],
                "description": "Content format (default notes).",
            },
            "length": {
                "type": "string",
                "enum": ["short", "medium", "long"],
                "description": "Target depth (default medium).",
            },
            "extra_instructions": {"type": "string", "description": "Specific constraints (e.g. '7 content slides', table columns, source data)."},
        },
    }

    def __init__(self, inference_manager: Any) -> None:
        self.inference = inference_manager
        self._cancel_event: Optional[threading.Event] = None
        self._progress_callback: Optional[Callable[[str], None]] = None

    def execute(self, params: dict[str, Any]) -> ToolResult:
        topic = str(params.get("topic") or "").strip()
        style = str(params.get("style") or "notes").lower()
        length = str(params.get("length") or "medium").lower()
        extra = str(params.get("extra_instructions") or "").strip()

        cancel_event = params.get("_cancel_event") or self._cancel_event
        progress_cb = params.get("_progress_callback") or self._progress_callback

        if not topic:
            return ToolResult(success=False, error="No topic provided.")
        if cancel_event and cancel_event.is_set():
            return ToolResult(success=False, error="Cancelled before generation.")

        length_guide = {
            "short": "Concise 200-350 words with 2+ structured headings.",
            "medium": "Well-structured 400-650 words with headings, clear explanations, examples, and a comparison table where useful.",
            "long": "Comprehensive 650-1100 words with detailed sections, concrete examples, formulas/tables, and takeaways.",
        }
        token_map = {"short": 800, "medium": 1400, "long": 2048}
        max_tokens = token_map.get(length, 1400)

        prompt = (
            f"Write structured {style} on: {topic}\n"
            f"Target depth: {length_guide.get(length, length_guide['medium'])}\n"
        )
        if extra:
            prompt += f"Mandatory constraints: {extra}\n"

        def _generate_once(gen_prompt: str, limit: int, label: str = ""):
            chunks: list[str] = []
            last_emit = 0.0

            def on_tok(delta: str, count: int) -> None:
                nonlocal last_emit
                chunks.append(delta)
                now = time.time()
                if progress_cb and (count == 1 or count % 25 == 0 or now - last_emit >= 1.5):
                    last_emit = now
                    words = len("".join(chunks).split())
                    try:
                        progress_cb(f"{label}Generating {topic[:40]}: {words} words ({count} tokens)...")
                    except Exception:
                        pass

            return self.inference.generate(
                prompt=gen_prompt,
                system_prompt=CONTENT_SYSTEM_PROMPT,
                task_type="content",
                max_tokens=limit,
                on_token=on_tok,
                cancel_event=cancel_event,
                think=False,
            )

        resp = _generate_once(prompt, max_tokens)
        if getattr(resp, "user_cancelled", False):
            return ToolResult(success=False, error="Content generation cancelled by user.")
        if not resp.success:
            return ToolResult(success=False, error=f"Content generation failed: {resp.error}")

        raw_text = resp.text.strip()
        val_len = "short" if style == "slides" else length
        val = ContentValidator.validate(raw_text, topic=topic, length=val_len, doc_type="docx")

        if not val.is_valid and not (cancel_event and cancel_event.is_set()):
            logger.warning(f"Content validation flagged {val.detected_issues}; retrying once", "CONTENT")
            retry_prompt = (
                f"Rewrite complete, valid {style} about: {topic}.\n"
                f"Fix these defects from the previous draft: {'; '.join(val.detected_issues)}.\n"
                f"Include clear Markdown headings (#, ##), real examples, and zero '...' or placeholders.\n"
                + (f"Mandatory constraints: {extra}\n" if extra else "")
            )
            retry_resp = _generate_once(retry_prompt, min(max_tokens + 300, 2200), "[Refining] ")
            if getattr(retry_resp, "user_cancelled", False):
                return ToolResult(success=False, error="Content generation cancelled by user.")
            if retry_resp.success and retry_resp.text.strip():
                r_val = ContentValidator.validate(retry_resp.text.strip(), topic=topic, length=val_len, doc_type="docx")
                if r_val.score >= val.score:
                    raw_text = retry_resp.text.strip()
                    val = r_val

        if not val.is_valid:
            return ToolResult(
                success=False,
                error=f"Generated content failed quality validation: {'; '.join(val.detected_issues)}",
                data={"validation": val.to_dict()},
            )

        return ToolResult(
            success=True,
            output=raw_text,
            data={
                "content": raw_text,
                "word_count": val.word_count,
                "section_count": val.section_count,
                "tokens_used": resp.tokens_used,
                "tokens_per_sec": resp.tokens_per_sec,
                "validation": val.to_dict(),
            },
            verified=True,
            verification_summary=f"Validated {val.word_count} words across {val.section_count} sections.",
        )
