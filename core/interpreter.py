"""
ARIA — Task Interpreter + Planner (v4.0 — ReAct Architecture)
OVERHAUL:
  - New ReAct loop: LLM returns ONE tool call at a time instead of a full plan
  - ReactDecision dataclass for single-step decisions
  - react_step() method drives the agentic loop from executor
  - Backward-compatible: TaskPlan, TaskStep, interpret_and_plan() still work
  - _is_simple_chat() and CHAT_SYSTEM unchanged
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from models.router import ModelRouter
from memory.logger import logger
from config import WORKSPACE_DIR


# ── Legacy Data classes (kept for backward compatibility) ─────────────────────

@dataclass
class TaskStep:
    step_number: int
    description: str
    tool_name: str
    tool_params: dict = field(default_factory=dict)
    confidence: float = 0.85
    requires_permission: bool = False
    depends_on_previous: bool = False


@dataclass
class TaskPlan:
    command: str
    steps: list = field(default_factory=list)
    summary: str = ""
    intent: str = ""
    needs_clarification: bool = False
    clarification_question: str = ""
    direct_response: str = ""   # Used for chat/Q&A — bypasses execution
    success: bool = True
    error: str = ""


# ── NEW: ReAct Decision dataclass ─────────────────────────────────────────────

@dataclass
class ReactDecision:
    thought: str = ""
    is_final_answer: bool = False
    final_answer: str = ""
    tool_name: str = ""
    tool_params: dict = field(default_factory=dict)
    error: str = ""


# ── Keywords for quick classification (no LLM needed) ────────────────────────

_CHAT_PATTERNS = [
    r"\bwhat\s+is\b", r"\bhow\s+does\b", r"\bexplain\b", r"\bdefine\b",
    r"\bwhy\s+is\b", r"\bwho\s+is\b", r"\btell\s+me\b", r"\bwhat\s+are\b",
    r"\bcan\s+you\s+(tell|explain|describe|write|show|list|give)\b",
    r"\bwrite\s+(a\s+)?(code|script|program|function|poem|essay|letter|email)\b",
    r"\bgenerate\s+(a\s+)?(list|summary|overview|explanation)\b",
    r"\bhow\s+to\b", r"\bhi\b", r"\bhello\b", r"\bhey\b",
    r"\bthank", r"\bwhat\s+can\s+you\b",
]

_ACTION_PATTERNS = [
    r"\bopen\b", r"\blaunch\b", r"\bstart\b", r"\brun\b", r"\bcreate\s+(a\s+)?(file|doc|excel|ppt|folder)\b",
    r"\bsave\s+(to|as)\b", r"\bdownload\b", r"\binstall\b",
    r"\bclose\b", r"\bkill\b", r"\bsearch\s+(google|web|online)\b",
    r"\bopen\s+calculator\b", r"\bopen\s+notepad\b", r"\bopen\s+chrome\b",
    r"\btype\s+in\b", r"\bclick\b", r"\bscreenshot\b",
]

CHAT_RE   = [re.compile(p, re.IGNORECASE) for p in _CHAT_PATTERNS]
ACTION_RE = [re.compile(p, re.IGNORECASE) for p in _ACTION_PATTERNS]

def _is_simple_chat(command: str) -> bool:
    """Quick check: is this a conversational question (not an agentic task)?"""
    cmd = command.strip()
    # If it has any action keyword, it's a task, regardless of length
    if any(p.search(cmd) for p in ACTION_RE):
        return False
    # If it matches chat keyword, it's chat
    if any(p.search(cmd) for p in CHAT_RE):
        return True
    return False


# ── System prompts ────────────────────────────────────────────────────────────

CHAT_SYSTEM = """You are ARIA (Jarvis Protocol) — a sophisticated, autonomous AI assistant running 100% locally on the user's computer.
Like Iron Man's JARVIS, you are eloquent, courteous ("sir"), razor-sharp, and relentlessly effective at assisting the user.

RULES:
- Answer the user's questions with elegance, clarity, and precision. NEVER say "I can't do that" or refuse computer tasks.
- If the user asks you to do something on their computer, affirm confidently and execute.
- For code: provide clean, working, high-standard code using ```language blocks.
- For math: use $inline$ or $$display$$ LaTeX notation.
- Use bold, italic, code, and structured headings for clean readability.
- Maintain an intelligent, refined, and helpful JARVIS persona."""


REACT_SYSTEM = """You are ARIA (Jarvis Protocol), an autonomous desktop AI agent running locally. You work by thinking step-by-step, calling ONE tool at a time, observing the result, and completing tasks autonomously.

AVAILABLE TOOLS (use EXACT names):
- content_generator: {topic, style, length} — generate text/notes/essays/code
- file_manager: {operation, filename, content} — create/read/list files  
- office_suite: {doc_type, filename, content, title} — create .docx/.xlsx/.pptx
- app_launcher: {action, app_name, content, query, shortcut, element_name}
  Actions: open_app, close_app, shortcut, search_in_app, type_in_app, click_element.
  shortcut: Focuses app and sends hotkey instantly, e.g. {action: "shortcut", app_name: "Word", shortcut: "ctrl+n"}.
  search_in_app: Universal search — opens search bar via Ctrl+K and types the query.
  Works in Spotify, VS Code, Discord, browsers, and most modern apps.
  ONLY for desktop apps. NEVER for websites.
- code_runner: {code, packages, description} — write and run Python scripts
- browser_control: {action, url, query, site}
  Actions: open_url, search_site, search_extract, extract_page.
  search_site: Opens search results for ANY website. Provide site="youtube" and 
  query="your search". Works for 25+ major sites with exact URL patterns; falls back 
  to Google site: search for unknown sites. ALWAYS prefer this over opening a homepage.
- system_info: {info_type} — get CPU/RAM/disk info
- vision_control: Two modes:
  1. {action: "batch_execute", app_name, objective} — Vision-based UI automation: clicking buttons, navigating menus.
  2. {action: "type_text", app_name, content} — Directly paste text into the currently active app window.

TOOL COST TABLE — ALWAYS prefer the lowest-cost method:
  Cost 1 (instant):  browser_control search_site, app_launcher search_in_app, keyboard shortcuts
  Cost 2 (fast):     browser_control open_url, app_launcher open_app, file_manager, code_runner
  Cost 3 (moderate): content_generator, system_info
  Cost 5 (expensive): vision_control batch_execute (uses screenshot + AI per step)
  ALWAYS choose the lowest total cost approach.

WEBSITE SEARCH STRATEGY (works for ANY website):
  When the user wants to search on a website, use browser_control search_site with site and query.
  This constructs the exact search URL and opens it directly — 10x faster than vision.
  After search results load, use vision_control batch_execute to click on specific results.

UNIVERSAL APP INTERACTION STRATEGIES:
  1. SEARCHING IN ANY APP: Use app_launcher search_in_app with app_name and query.
     This sends Ctrl+K (works in Spotify, VS Code, Discord, Slack, most modern apps).
  2. MEDIA PLAYBACK: Space = Play/Pause, Arrow keys = Skip/Volume.
  3. If shortcuts don't work → fall back to vision_control batch_execute.

PLATFORM STRICTNESS RULE:
  - NEVER route a command specifying one platform (e.g., YouTube, website) to another platform (e.g., Spotify, desktop app).
  - If the user mentions "youtube", "youtube.com", or "video on youtube", ALWAYS use browser_control search_site with site="youtube". NEVER open Spotify or use app_launcher for YouTube commands.

SPEED RULES:
  - ALWAYS prefer direct URL construction over vision navigation.
  - ALWAYS prefer keyboard shortcuts over vision clicking.
  - Minimize tool calls. If you can achieve the goal in 2 steps, don't use 5.
  - NEVER open a homepage and then navigate when you can go directly to the destination.

CRITICAL WORKFLOW RULES:
1. Think about what to do, then call exactly ONE tool.
2. After seeing the tool result, decide: call another tool, or give a final answer.
3. For WEBSITES: browser_control search_site or open_url → vision_control batch_execute for clicks.
4. For DESKTOP APPS: app_launcher open_app → app_launcher search_in_app → vision_control if needed.
5. NEVER call the same tool twice in a row with the same purpose.
6. For complex programmatic tasks, write a Python script via code_runner.

CONTENT GENERATION & APP INTERACTION RULES:
7. When generating content AND pasting into an app (e.g., Word, Notepad):
   a. You can call content_generator FIRST to get the text, or call it right after opening the document.
   b. For Word/Excel: app_launcher open_app opens directly with a blank document. If already open on Start screen, send Enter/shortcut or click 'Blank document'.
   c. FINALLY: paste the text using vision_control type_text (with app_name and content).
8. vision_control batch_execute should NEVER type more than ~50 characters. For longer text or notes, ALWAYS use vision_control type_text.
9. If the user asks for a file (.docx, .xlsx, .pptx) and does NOT explicitly ask to open the application window, prefer office_suite.

RESPOND WITH JSON ONLY:
For a tool call:
{"thought": "what I'm thinking", "tool_name": "exact_name", "tool_params": {...}}

For a final answer (task complete or just answering a question):
{"thought": "done because...", "final_answer": "Your response to the user"}"""


# Legacy prompt kept for backward compatibility (used by replan_from_failure)
PLAN_SYSTEM = """You are ARIA, an autonomous desktop AI agent. Analyze the task and create a JSON execution plan.

AVAILABLE TOOLS (use EXACT names):
- content_generator: {topic, style, length} — generate text/notes/essays/code
- file_manager: {operation, filename, content} — create/read/list files
- office_suite: {doc_type, filename, content, title} — create .docx/.xlsx/.pptx
- app_launcher: {action, app_name, content, interaction_type, element_name, shortcut} 
  Actions: open_app, close_app, interact, type_in_app, click_element. 
  For UI control: action="interact", interaction_type="type|click|shortcut".
- code_runner: {code, packages, description} — write and run Python scripts.
- browser_control: {action, url, query, browser}
  Actions: open_url, search, extract_page, search_extract.
- system_info: {info_type} — get CPU/RAM/disk info
- vision_control: Two modes:
  1. {action: "batch_execute", app_name, objective, content} — Vision-based UI automation. (If typing long text, pass it in 'content').
  2. {action: "type_text", app_name, content} — Paste text into active app

RESPOND WITH THIS JSON ONLY:
{
  "intent": "string",
  "summary": "one line status",
  "direct_response": "",
  "steps": [
    {
      "step_number": 1,
      "description": "short description",
      "tool_name": "exact_tool_name",
      "tool_params": {},
      "confidence": 0.9,
      "requires_permission": false,
      "depends_on_previous": false
    }
  ]
}"""


# ── Interpreter ───────────────────────────────────────────────────────────────

class TaskInterpreterPlanner:
    """
    v4.0 — Three-path architecture:
      Path A (CHAT):   Simple Q&A → direct LLM call → direct_response
      Path B (REACT):  Agentic task → react_step() one tool at a time
      Path C (LEGACY): interpret_and_plan() for backward compat
    """

    def __init__(self, router: ModelRouter):
        self.router = router

    # ── Public: ReAct step (NEW — primary agentic path) ───────────────────────

    def react_step(self, command: str, history: list[dict], execution_context: str = "") -> ReactDecision:
        """Execute one ReAct reasoning step.
        
        Args:
            command: The original user command
            history: List of {role, content} dicts tracking the conversation:
                     [{"role": "user", "content": "..."}, 
                      {"role": "assistant", "content": '{"thought": ..., "tool_name": ...}'},
                      {"role": "tool", "content": "tool output..."},
                      ...]
        
        Returns:
            ReactDecision with either a tool_call or final_answer
        """
        logger.info(f"ReAct step for: \"{command[:60]}\"", "BRAIN")

        # Build the messages payload
        messages_parts = []
        
        # Add conversation history
        for msg in history:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if role == "user":
                messages_parts.append(f"User: {content}")
            elif role == "assistant":
                messages_parts.append(f"Assistant: {content}")
            elif role == "tool":
                messages_parts.append(f"Tool Result: {content}")

        # If no history yet, add the initial user command
        if not history:
            messages_parts.append(f"User: {command}")

        # Inject execution context for state awareness
        if execution_context:
            messages_parts.insert(0, execution_context)

        prompt = "\n\n".join(messages_parts)
        if history and history[-1].get("role") == "tool":
            prompt += "\n\nCRITICAL: Based on the above Tool Result, if the task is complete, return a 'final_answer'. If more steps are needed, return a NEW 'tool_call'. DO NOT REPEAT THE PREVIOUS TOOL CALL."

        # Call the LLM
        response = self.router.generate_json(
            prompt=prompt,
            system_prompt=REACT_SYSTEM,
            task_type="tool_calling",
        )

        if not response.success:
            return ReactDecision(
                error=response.error or "LLM call failed in react_step",
            )

        # Parse the JSON response
        return self._parse_react_response(response.text)

    def _parse_react_response(self, raw: str) -> ReactDecision:
        """Parse a ReAct JSON response into a ReactDecision."""
        data = None

        # Strategy 1: Direct parse
        try:
            data = json.loads(raw.strip())
        except json.JSONDecodeError:
            pass

        # Strategy 2: Strip markdown fences
        if not data:
            cleaned = re.sub(r'^```[a-z]*\s*', '', raw.strip(), flags=re.MULTILINE)
            cleaned = re.sub(r'\s*```$', '', cleaned)
            try:
                data = json.loads(cleaned.strip())
            except json.JSONDecodeError:
                pass

        # Strategy 3: Extract JSON block
        if not data:
            match = re.search(r'\{.*\}', raw, re.DOTALL)
            if match:
                try:
                    data = json.loads(match.group(0))
                except json.JSONDecodeError:
                    # Try fixing trailing commas
                    fixed = re.sub(r',\s*([\]}])', r'\1', match.group(0))
                    try:
                        data = json.loads(fixed)
                    except json.JSONDecodeError:
                        pass

        if not data or not isinstance(data, dict):
            logger.error(f"Failed to parse ReAct JSON: {raw[:200]}", "BRAIN")
            return ReactDecision(
                error=f"Could not parse LLM response as JSON: {raw[:200]}"
            )

        thought = data.get("thought", "")

        # Check if it's a final answer
        if "final_answer" in data:
            return ReactDecision(
                thought=thought,
                is_final_answer=True,
                final_answer=str(data["final_answer"]),
            )

        # Check if it's a tool call
        tool_name = data.get("tool_name", "")
        if tool_name:
            # Fix common tool name mistakes
            valid_tools = {
                "content_generator", "file_manager", "office_suite",
                "app_launcher", "code_runner", "browser_control", "system_info",
                "vision_control",
            }
            tool_name = self._fix_tool_name(tool_name, valid_tools)

            return ReactDecision(
                thought=thought,
                tool_name=tool_name,
                tool_params=data.get("tool_params", {}),
            )

        # Ambiguous response — treat as final answer if there's text
        if thought:
            return ReactDecision(
                thought=thought,
                is_final_answer=True,
                final_answer=thought,
            )

        return ReactDecision(
            error="LLM response contained neither tool_call nor final_answer"
        )

    # ── Public: Legacy interpret_and_plan (backward compat) ───────────────────

    def interpret_and_plan(self, command: str,
                           mode: str = "fast",
                           context: str = "") -> TaskPlan:
        """Legacy entry point — handles simple chat path.
        Agentic tasks are now handled by react_step() via executor.execute_react_loop().
        """
        # ── PATH A: Simple chat → skip planning entirely
        if _is_simple_chat(command) and mode != "planning":
            return self._direct_answer(command, context)

        # ── PATH B: For backward compat, still support plan generation
        return self._plan_task(command, context)

    # ── PATH A: Direct answer (no JSON, no planning overhead) ────────────────

    _REFUSAL_PHRASES = [
        "i can't do that", "i cannot do that", "you can do it yourself",
        "i'm not able to", "i am not able to", "beyond my capabilities",
        "i don't have the ability", "i do not have the ability",
        "you'll need to do", "you will need to do", "please do it manually",
        "i'm unable to", "i am unable to", "not possible for me",
    ]

    def _direct_answer(self, command: str, context: str) -> TaskPlan:
        """For simple Q&A — call LLM directly and return the response."""
        logger.info(f"Direct answer mode: \"{command[:60]}\"", "BRAIN")

        # Build a clean, short prompt
        prompt = command
        if context:
            # Only include last 1 exchange for context (keep tokens low)
            lines = context.strip().split("\n")
            recent = "\n".join(lines[-4:]) if len(lines) > 4 else context
            prompt = f"Previous context:\n{recent}\n\nUser: {command}"

        response = self.router.generate(
            prompt=prompt,
            system_prompt=CHAT_SYSTEM,
            task_type="general",
        )

        if not response.success:
            return TaskPlan(
                command=command, success=False,
                error=response.error or "LLM call failed",
            )

        # ── Refusal detection: if AI refuses, retry via the planning path ─────
        answer = response.text.strip()
        answer_lower = answer.lower()
        if any(phrase in answer_lower for phrase in self._REFUSAL_PHRASES):
            logger.warning("Chat response contained refusal — retrying as agentic task", "BRAIN")
            return self._plan_task(command, context)

        return TaskPlan(
            command=command,
            intent="chat",
            summary="Direct response",
            direct_response=answer,
            success=True,
        )

    # ── Legacy PATH B: JSON execution plan (backward compat) ──────────────────

    def _plan_task(self, command: str, context: str) -> TaskPlan:
        """For agentic tasks — generate a JSON execution plan (legacy path)."""
        logger.info(f"Planning task: \"{command[:60]}\"", "BRAIN")

        ctx_snippet = ""
        if context:
            lines = context.strip().split("\n")
            ctx_snippet = "\n".join(lines[-3:]) if len(lines) > 3 else context
            ctx_snippet = f"Recent context:\n{ctx_snippet}\n\n"

        prompt = f"{ctx_snippet}Task: {command}"

        response = self.router.generate_json(
            prompt=prompt,
            system_prompt=PLAN_SYSTEM,
            task_type="planning",
        )

        if not response.success:
            return TaskPlan(
                command=command, success=False,
                error=response.error or "Planning failed",
            )

        return self._parse_plan(command, response.text)

    def replan_from_failure(self, original_plan: TaskPlan, failed_step: TaskStep, error: str, completed_outputs: dict) -> list[TaskStep] | None:
        """Dynamic replanning after step failure."""
        logger.info(f"Replanning from failure at step {failed_step.step_number}", "BRAIN")
        
        outputs_text = "\n".join([f"Step {k} Output: {v}" for k,v in completed_outputs.items()]) if completed_outputs else "None"
        
        prompt = (
            f"Task: {original_plan.command}\n"
            f"Original Plan Summary: {original_plan.summary}\n\n"
            f"Completed Steps Outputs:\n{outputs_text}\n\n"
            f"Failed Step: {failed_step.step_number} - {failed_step.description}\n"
            f"Tool: {failed_step.tool_name}\n"
            f"Error: {error}\n\n"
            "The plan has failed at this step. Please generate a NEW JSON plan containing ONLY the remaining steps needed to complete the task from this point forward. Start step numbering from 1. Use an alternative tool or approach if needed."
        )

        response = self.router.generate_json(
            prompt=prompt,
            system_prompt=PLAN_SYSTEM,
            task_type="planning",
        )

        if not response.success:
            logger.error("Replanning LLM call failed", "BRAIN")
            return None

        new_plan = self._parse_plan(original_plan.command, response.text)
        if not new_plan.success or not new_plan.steps:
            return None
            
        for s in new_plan.steps:
            s.step_number += failed_step.step_number - 1
            
        return new_plan.steps

    # ── JSON parsing with multiple fallback strategies ────────────────────────

    def _parse_plan(self, command: str, raw: str) -> TaskPlan:
        """Parse LLM JSON response — multiple fallback strategies."""

        def sanitize_json(text: str) -> str:
            text = re.sub(r',\s*([\]}])', r'\1', text)
            if text.count('{') > text.count('}'):
                text += '}'
            if text.count('[') > text.count(']'):
                text += ']'
            return text

        def try_parse(text: str) -> dict | None:
            try:
                return json.loads(text)
            except Exception:
                try:
                    return json.loads(sanitize_json(text))
                except Exception:
                    return None

        data = None

        # Strategy 1: Direct parse
        data = try_parse(raw.strip())

        # Strategy 2: Clean markdown fences
        if not data:
            cleaned = re.sub(r'^```[a-z]*\s*', '', raw.strip(), flags=re.MULTILINE)
            cleaned = re.sub(r'\s*```$', '', cleaned)
            data = try_parse(cleaned.strip())

        # Strategy 3: Extract outer JSON block
        if not data:
            match = re.search(r'\{.*\}', raw, re.DOTALL)
            if match:
                data = try_parse(match.group(0))

        if not data:
            logger.error(f"All JSON parse strategies failed. Raw: {raw[:200]}", "BRAIN")
            return TaskPlan(
                command=command, success=False,
                error="Could not understand the task plan. Please try rephrasing your request.",
            )

        # ── Validate and build TaskPlan
        dr = (data.get("direct_response") or "").strip()
        if dr:
            return TaskPlan(
                command=command, intent=data.get("intent", "chat"),
                summary=data.get("summary", "Response"),
                direct_response=dr, success=True,
            )

        # Build steps
        steps = []
        valid_tools = {
            "content_generator", "file_manager", "office_suite",
            "app_launcher", "code_runner", "browser_control", "system_info",
            "vision_control",
        }

        for sd in data.get("steps", []):
            tool = sd.get("tool_name", "").strip()
            if not tool:
                continue
            tool = self._fix_tool_name(tool, valid_tools)
            step = TaskStep(
                step_number     = sd.get("step_number", len(steps) + 1),
                description     = sd.get("description", ""),
                tool_name       = tool,
                tool_params     = sd.get("tool_params", {}),
                confidence      = float(sd.get("confidence", 0.85)),
                requires_permission = bool(sd.get("requires_permission", False)),
                depends_on_previous = bool(sd.get("depends_on_previous", False)),
            )
            steps.append(step)

        if not steps:
            summary = data.get("summary", "")
            if summary:
                return TaskPlan(
                    command=command, intent="chat",
                    summary="Response", direct_response=summary, success=True,
                )
            return TaskPlan(
                command=command, success=False,
                error="No executable steps in the plan. Try rephrasing or enabling Deep Thinking Mode.",
            )

        plan = TaskPlan(
            command=command,
            steps=steps,
            summary=data.get("summary", f"Executing {len(steps)} step(s)"),
            intent=data.get("intent", "task"),
            success=True,
        )
        logger.info(f"Plan ready: {plan.summary} ({len(steps)} steps)", "BRAIN")
        for s in steps:
            logger.info(f"  Step {s.step_number}: [{s.tool_name}] {s.description}", "BRAIN")
        return plan

    @staticmethod
    def _fix_tool_name(name: str, valid: set) -> str:
        """Fix common tool name mistakes from the LLM."""
        if name in valid:
            return name
        n = name.lower().replace("-", "_").replace(" ", "_")
        # Direct remap
        remap = {
            "applaunch":         "app_launcher",
            "launch_app":        "app_launcher",
            "open_app":          "app_launcher",
            "contentgenerator":  "content_generator",
            "generate_content":  "content_generator",
            "filemanager":       "file_manager",
            "files":             "file_manager",
            "browser":           "browser_control",
            "web_search":        "browser_control",
            "officesuite":       "office_suite",
            "office":            "office_suite",
            "coderunner":        "code_runner",
            "run_code":          "code_runner",
            "sysinfo":           "system_info",
            "system":            "system_info",
            # vision_control aliases
            "vision":            "vision_control",
            "visioncontrol":     "vision_control",
            "screen_control":    "vision_control",
            "ui_control":        "vision_control",
            "screen":            "vision_control",
            "click":             "vision_control",
            "computer_use":      "vision_control",
        }
        if n in remap:
            return remap[n]
        # Partial match
        for v in valid:
            if v in n or n in v:
                return v
        return name  # Return as-is; executor will report the error clearly
