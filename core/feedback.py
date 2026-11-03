"""
ARIA — Feedback Loop
Handles error detection and intelligent retry using LLM.
"""

from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from models.router import ModelRouter
from memory.logger import logger
from config import MAX_RETRIES


RETRY_SYSTEM_PROMPT = """You are ARIA's error recovery system. A task step has failed. 
Analyze the error and suggest a fix.

Respond with JSON:
{
    "can_retry": true/false,
    "suggested_fix": "description of what to change",
    "new_tool_params": {updated params if applicable},
    "alternative_tool": "different tool name if the current one can't work, or null"
}

Be practical — if the error is a missing package, suggest installing it.
If the error is a path issue, suggest the correct path.
If the error is unfixable, set can_retry to false."""


class FeedbackLoop:
    """Detects errors in step execution and suggests retries."""

    def __init__(self, router: ModelRouter):
        self.router = router
        self._retry_counts: dict[int, int] = {}
        self._retry_history: dict[int, list[tuple[str, str]]] = {}

    def reset(self):
        """Reset retry counts for a new task."""
        self._retry_counts.clear()
        self._retry_history.clear()

    def can_retry(self, step_number: int) -> bool:
        """Check if a step can still be retried."""
        return self._retry_counts.get(step_number, 0) < MAX_RETRIES

    def _categorize_error(self, error: str) -> str:
        err = error.lower()
        if "timeout" in err: return "TIMEOUT"
        if "not found" in err or "no such file" in err: return "NOT_FOUND"
        if "permission" in err or "access denied" in err: return "PERMISSION"
        if "quota" in err or "rate limit" in err or "429" in err: return "QUOTA"
        if "parse" in err or "json" in err or "syntax" in err: return "PARSE_ERROR"
        return "TOOL_ERROR"

    def analyze_failure(self, step_number: int, step_description: str,
                        tool_name: str, tool_params: dict,
                        error: str) -> dict | None:
        """
        Analyze why a step failed and suggest a retry approach.
        Returns a dict with retry info, or None if retry is not possible.
        """
        self._retry_counts[step_number] = self._retry_counts.get(step_number, 0) + 1
        attempt = self._retry_counts[step_number]

        if attempt > MAX_RETRIES:
            logger.warning(
                f"Step {step_number} exceeded max retries ({MAX_RETRIES})",
                "FEEDBACK",
            )
            return None

        logger.info(
            f"Analyzing failure for step {step_number} (attempt {attempt}/{MAX_RETRIES})",
            "FEEDBACK",
        )

        error_category = self._categorize_error(error)
        history = self._retry_history.get(step_number, [])
        history_text = ""
        if history:
            history_text = "\nPrevious failed attempts for this step:\n"
            for i, (prev_err, prev_sug) in enumerate(history):
                history_text += f"- Attempt {i+1}: Error='{prev_err}', Suggestion='{prev_sug}'\n"
            history_text += "\nDO NOT suggest the same fix as before."

        prompt = (
            f"Step {step_number} failed.\n"
            f"Description: {step_description}\n"
            f"Tool: {tool_name}\n"
            f"Parameters: {tool_params}\n"
            f"Error [{error_category}]: {error}\n"
            f"Attempt: {attempt}/{MAX_RETRIES}\n"
            f"{history_text}\n"
            f"\nAnalyze the error and suggest how to fix it."
        )

        response = self.router.generate_json(
            prompt=prompt,
            system_prompt=RETRY_SYSTEM_PROMPT,
            task_type="reasoning",
        )

        if not response.success:
            logger.error("Failed to analyze error via LLM", "FEEDBACK")
            return None

        # Robust JSON parsing (3-strategy)
        data = None
        raw_text = response.text.strip()
        
        try:
            import json, re
            # Strategy 1: Direct loads
            data = json.loads(raw_text)
        except Exception:
            # Strategy 2: Strip markdown
            if raw_text.startswith("```json"):
                try:
                    clean_text = raw_text.split("```json", 1)[1].rsplit("```", 1)[0].strip()
                    data = json.loads(clean_text)
                except Exception:
                    pass
            # Strategy 3: Regex extract
            if data is None:
                match = re.search(r'\{.*\}', raw_text, re.DOTALL)
                if match:
                    try:
                        data = json.loads(match.group(0))
                    except Exception:
                        pass

        if not data:
            return None

        if not data.get("can_retry", False):
            logger.info(f"LLM says step {step_number} cannot be retried", "FEEDBACK")
            return None

        suggestion = data.get('suggested_fix', 'no details')
        logger.info(f"Retry suggestion: {suggestion}", "FEEDBACK")
        
        if step_number not in self._retry_history:
            self._retry_history[step_number] = []
        self._retry_history[step_number].append((error, suggestion))
        
        return data
