"""
ARIA — Content Generator Tool (v4.0)
Generates rich, substantive text content (notes, essays, code, reports) using local LLM.
Features:
  - Live token streaming with word-count progress emission
  - Multi-tier content quality validation via ContentValidator
  - Controlled single-retry self-repair on insufficient or truncated content
  - Rejection of stubs, placeholders, ellipses, and unfulfilled templates
  - Instant socket closure on user cancellation
"""

from pathlib import Path
import time
import sys
from typing import Callable, Optional
import threading

sys.path.insert(0, str(Path(__file__).parent.parent))
from tools.registry import ToolResult
from models.router import ModelRouter
from core.content_validator import ContentValidator, ValidationResult
from memory.logger import logger


CONTENT_SYSTEM_PROMPT = """You are ARIA's master academic and technical writer.
Generate substantive, comprehensive, and impeccably structured content based on the user's topic.

Strict Requirements:
- Write comprehensive, in-depth content with clear sections and explanations
- Use markdown formatting: # Title, ## Section Headings, ### Subheadings, - Bullet Points, | Tables |, > Definitions/Callouts
- Never output placeholders, ellipses ("..."), stubs, or "TODO" notes
- Provide concrete definitions, thorough theoretical explanations, and real-world examples
- Do NOT add conversational meta-talk like "Here are your notes" or "Sure, I can help" — start directly with the content
- For code: include complete, working code with inline documentation"""


class ContentGeneratorTool:
    """Generates substantive text content using LLM with live progress, validation, and cancellation."""

    def __init__(self, router: ModelRouter):
        self.router = router
        self._cancel_event: Optional[threading.Event] = None
        self._progress_callback: Optional[Callable[[str], None]] = None

    def execute(self, params: dict) -> ToolResult:
        topic = params.get("topic", "")
        style = params.get("style", "notes")
        length = params.get("length", "medium")
        extra = params.get("extra_instructions", "")

        cancel_event = params.get("_cancel_event") or self._cancel_event
        progress_callback = params.get("_progress_callback") or self._progress_callback

        if not topic:
            return ToolResult(success=False, error="No topic provided for content generation")

        if cancel_event and cancel_event.is_set():
            return ToolResult(success=False, error="Content generation cancelled before start")

        length_guide = {
            "short": "Concise summary around 200-350 words with at least 1-2 structured headings.",
            "medium": "Well-structured educational piece around 400-700 words with headings, definitions, and examples.",
            "long": "Comprehensive educational notes around 700-1200 words with detailed headings, technical definitions, practical examples, comparison tables, and key takeaways.",
        }

        token_map = {
            "short": 600,
            "medium": 1000,
            "long": 1500,
        }
        max_tokens = token_map.get(length, 1000)

        prompt = (
            f"Generate comprehensive, structured {style} about: {topic}\n"
            f"Depth Level: {length_guide.get(length, length_guide['medium'])}\n"
        )
        if extra:
            prompt += f"Mandatory formatting and coverage: {extra}\n"

        task_type = "code" if style == "code" else "content"

        def _run_generation(gen_prompt: str, tokens_limit: int, attempt_label: str = ""):
            tokens_accumulator = []
            last_progress_time = 0.0

            def on_token_received(delta: str, token_count: int):
                nonlocal last_progress_time
                tokens_accumulator.append(delta)
                now = time.time()
                if token_count == 1 or token_count % 20 == 0 or (now - last_progress_time >= 1.5):
                    last_progress_time = now
                    words = len("".join(tokens_accumulator).split())
                    if progress_callback:
                        try:
                            prefix = f"{attempt_label} " if attempt_label else ""
                            progress_callback(f"{prefix}Writing {topic}: {words} words ({token_count} tokens generated)...")
                        except Exception:
                            pass

            if progress_callback:
                try:
                    prefix = f"{attempt_label} " if attempt_label else ""
                    progress_callback(f"{prefix}Connecting to local model to research and write {topic}...")
                except Exception:
                    pass

            return self.router.generate(
                prompt=gen_prompt,
                system_prompt=CONTENT_SYSTEM_PROMPT,
                task_type=task_type,
                max_tokens=tokens_limit,
                on_token=on_token_received,
                cancel_event=cancel_event,
            )

        # ── Primary Generation ──
        response = _run_generation(prompt, max_tokens)

        if getattr(response, "user_cancelled", False):
            return ToolResult(success=False, error="Content generation cancelled by user")

        if not response.success:
            return ToolResult(success=False, error=f"Content generation failed: {response.error}")

        raw_text = response.text.strip()

        # ── Validation Tier 1 ──
        val_result = ContentValidator.validate(raw_text, topic=topic, length=length, doc_type="docx")

        # ── Controlled Single-Retry on Validation Failure ──
        if not val_result.is_valid and not (cancel_event and cancel_event.is_set()):
            logger.warning(
                f"Generated content failed quality validation ({val_result.detected_issues}). "
                f"Attempting single controlled regeneration...",
                "CONTENT"
            )
            if progress_callback:
                try:
                    progress_callback(
                        f"Content quality check flagged issues ({'; '.join(val_result.detected_issues[:2])}). "
                        f"Initiating controlled completion for {topic}..."
                    )
                except Exception:
                    pass

            retry_prompt = (
                f"Generate full, comprehensive {style} on: {topic}.\n"
                f"The previous draft had issues: {'; '.join(val_result.detected_issues)}.\n"
                f"Requirements:\n"
                f"- Write a fully elaborated academic text with detailed markdown headings (#, ##, ###)\n"
                f"- Include clear definitions, in-depth theoretical explanations, and real-world examples\n"
                f"- Include a markdown comparison table where relevant\n"
                f"- CRITICAL: Do NOT use ellipses ('...'), TODOs, stubs, or placeholders. Write every section out in full detail.\n"
            )
            if extra:
                retry_prompt += f"Mandatory elements: {extra}\n"

            # Give a slight token headroom on retry
            retry_tokens = min(max_tokens + 200, 1600)
            retry_response = _run_generation(retry_prompt, retry_tokens, attempt_label="[Refining]")

            if getattr(retry_response, "user_cancelled", False):
                return ToolResult(success=False, error="Content generation cancelled by user")

            if retry_response.success and retry_response.text.strip():
                retry_val = ContentValidator.validate(retry_response.text.strip(), topic=topic, length=length, doc_type="docx")
                # If retry improved content, adopt it
                if retry_val.score >= val_result.score:
                    raw_text = retry_response.text.strip()
                    val_result = retry_val

        # ── Final Validation Decision ──
        if not val_result.is_valid:
            error_msg = f"Content generation failed quality validation: {'; '.join(val_result.detected_issues)}"
            logger.error(error_msg, "CONTENT")
            if progress_callback:
                try:
                    progress_callback(f"❌ {error_msg}")
                except Exception:
                    pass
            return ToolResult(
                success=False,
                error=error_msg,
                data={"validation": val_result.to_dict(), "raw_sample": raw_text[:200]},
            )

        # Content is verified and valid
        if progress_callback:
            try:
                progress_callback(
                    f"Content validation passed: {val_result.word_count} words across {val_result.section_count} sections."
                )
            except Exception:
                pass

        logger.info(
            f"Content generator succeeded: {val_result.word_count} words, "
            f"{val_result.section_count} sections, quality score {val_result.score:.2f}",
            "CONTENT"
        )

        return ToolResult(
            success=True,
            output=raw_text,
            data={
                "content": raw_text,
                "word_count": val_result.word_count,
                "section_count": val_result.section_count,
                "tokens_used": response.tokens_used,
                "validation": val_result.to_dict(),
            },
        )
