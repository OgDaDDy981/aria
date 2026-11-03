"""
ARIA — Content Generator Tool
Generates text content (notes, essays, code, emails) using LLM.
"""

from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from tools.registry import ToolResult
from models.router import ModelRouter
from memory.logger import logger


CONTENT_SYSTEM_PROMPT = """You are a professional content writer. Generate high-quality content based on the user's request.

Rules:
- Write comprehensive, well-structured content
- Use clear headings and subheadings where appropriate
- Be detailed and informative
- Match the requested style (notes, essay, code, email, letter, list)
- Do NOT add meta-commentary like "here are your notes" — just write the content directly
- For code: include comments, proper structure, and error handling"""


class ContentGeneratorTool:
    """Generates text content using LLM."""

    def __init__(self, router: ModelRouter):
        self.router = router

    def execute(self, params: dict) -> ToolResult:
        topic = params.get("topic", "")
        style = params.get("style", "notes")
        length = params.get("length", "medium")
        extra = params.get("extra_instructions", "")

        if not topic:
            return ToolResult(success=False, error="No topic provided for content generation")

        length_guide = {
            "short": "Keep it concise, around 250-400 words.",
            "medium": "Write a well-structured piece, around 600-900 words.",
            "long": "Write a detailed, comprehensive piece with clear sections, around 1000-1500 words.",
        }

        prompt = (
            f"Generate {style} about: {topic}\n"
            f"Length: {length_guide.get(length, length_guide['medium'])}\n"
        )
        if extra:
            prompt += f"Additional instructions: {extra}\n"

        # Use code model for code generation
        task_type = "code" if style == "code" else "content"

        response = self.router.generate(
            prompt=prompt,
            system_prompt=CONTENT_SYSTEM_PROMPT,
            task_type=task_type,
        )

        if response.success:
            return ToolResult(
                success=True,
                output=response.text,
                data={"content": response.text, "word_count": len(response.text.split())},
            )
        else:
            return ToolResult(success=False, error=f"Content generation failed: {response.error}")
