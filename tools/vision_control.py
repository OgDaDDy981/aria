"""
ARIA — Vision Control Tool (v5.0 — Fully Local)

Two-stage vision pipeline for offline desktop automation:
  Stage 1: moondream (1.7B vision model) DESCRIBES the screenshot in plain English
  Stage 2: qwen2.5:7b (text model) PLANS the next action as structured JSON

Improvements over v4.0:
  - Two-stage pipeline fixes moondream's inability to produce JSON
  - Zero API keys, zero cloud calls, 100% offline via Ollama
  - Self-contained Observe → Describe → Plan → Act → Observe loop
  - Tier-1 pixel-hash post-click verification (zero cost)
  - Tier-2 LLM semantic verify (only on pixel-hash failure)
  - TITLE_PATTERNS: reliable window focus for 30+ common apps
  - Pre-screenshot stability check (no more splash-screen captures)
  - resize(1280,720) instead of thumbnail() — exact, predictable coordinate space
  - Coordinate sanity check before executing any click
  - New actions: double_click, right_click, scroll
"""

import hashlib
import json
import re
import time
import threading
from pathlib import Path

from tools.registry import ToolResult
from memory.key_store import load_model_preference
from memory.logger import logger

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from config import MAX_VISION_ATTEMPTS

from tools.window_patterns import TITLE_PATTERNS, force_activate_window, find_window_by_pattern

# Coordinate space the vision model is told to use
VISION_WIDTH  = 1280
VISION_HEIGHT = 720

# Pixel-hash verification region (square, centred on click)
VERIFY_REGION_PX = 200

# How long to wait for screen to stabilise before screenshot
STABILITY_POLL_INTERVAL = 0.2
STABILITY_MAX_WAIT      = 0.8

# How long to poll for app window before giving up
FOCUS_POLL_INTERVAL = 0.4
FOCUS_MAX_WAIT      = 3.0


class VisionControlTool:
    """
    A robust vision-based agent tool that uses local models (moondream + qwen2.5:7b
    via Ollama) + PyAutoGUI to see the screen and interact with it.
    Two-stage pipeline: moondream describes → qwen plans actions as JSON.
    Supports bi-directional scrolling and dynamic loop history.
    """

    def __init__(self, router=None):
        from models.router import ModelRouter
        self.router = router or ModelRouter()  # Fallback to local if not passed
        self._cancel_event: threading.Event | None = None

    # ── Dependency check ─────────────────────────────────────────────────────

    def _check_dependencies(self):
        try:
            import pyautogui
            from PIL import ImageGrab
            pyautogui.FAILSAFE = False
        except ImportError:
            pass  # Errors reported at execution time

    # ── Local Vision Model Ordering ──────────────────────────────────────────

    def _get_vision_model_order(self) -> list[str]:
        """Local vision models."""
        return ["llava"]

    # ── Window focus ──────────────────────────────────────────────────────────

    def _bring_app_to_front(self, app_name: str, pid: int = None) -> bool:
        """
        Focus, restore, and maximise the target application window.
        Strategy 1: PID-based (exact) via pywinauto — requires pid kwarg.
        Strategy 2: Title-pattern polling — flexible, handles any naming.
        Strategy 3: Browser fallback — if app_name looks like a browser but
                     pattern didn't match, try the generic "browser" patterns.
        Returns True if focus was confirmed, False if timed out.
        """
        if not app_name:
            time.sleep(0.5)
            return False

        patterns = TITLE_PATTERNS.get(app_name.lower(), [app_name])

        # ── Strategy 1: PID-based (most reliable when PID is available) ──────
        if pid:
            try:
                from pywinauto import Application
                pw_app = Application().connect(process=pid, timeout=10)
                w = pw_app.top_window()
                w.maximize()
                w.set_focus()
                time.sleep(0.4)
                logger.info(f"PID-based focus succeeded for '{app_name}' (pid={pid})", "VISION")
                return True
            except Exception as e:
                logger.warning(f"PID focus failed ({e}), trying title-pattern poll", "VISION")

        # ── Strategy 2: Title-pattern polling ─────────────────────────────────
        try:
            import pygetwindow as gw
        except ImportError:
            logger.warning("pygetwindow not installed — cannot focus window reliably", "VISION")
            time.sleep(0.4)
            return False

        # Known browser app names — if app_name is one of these, we'll try
        # the generic "browser" patterns as a fallback
        BROWSER_NAMES = {"chrome", "google chrome", "chrome.exe", "edge", "msedge.exe",
                         "microsoft edge", "firefox", "firefox.exe", "opera", "brave",
                         "browser", "internet", "web"}

        # Build pattern sets to try: specific first, then generic browser fallback
        pattern_sets = [patterns]
        if app_name.lower() in BROWSER_NAMES:
            browser_patterns = TITLE_PATTERNS.get("browser", [])
            if browser_patterns != patterns:
                pattern_sets.append(browser_patterns)

        for current_patterns in pattern_sets:
            deadline = time.time() + FOCUS_MAX_WAIT
            while time.time() < deadline:
                try:
                    for w in gw.getAllWindows():
                        if not w.title or not w.visible:
                            continue
                        if any(p.lower() in w.title.lower() for p in current_patterns):
                            try:
                                if getattr(w, "isMinimized", False):
                                    w.restore()
                                force_activate_window(w)
                                time.sleep(0.4)
                                logger.info(
                                    f"Title-pattern focus succeeded: '{w.title}' for app '{app_name}'",
                                    "VISION"
                                )
                                return True
                            except Exception:
                                pass
                except Exception:
                    pass
                time.sleep(FOCUS_POLL_INTERVAL)

        logger.warning(
            f"Could not confirm focus for '{app_name}' within {FOCUS_MAX_WAIT}s — "
            "proceeding with screenshot anyway",
            "VISION"
        )
        return False

    # ── Pre-screenshot stability ──────────────────────────────────────────────

    def _wait_for_screen_stable(self) -> None:
        """
        Poll consecutive tiny screenshots until two hashes match.
        Prevents capturing a UI mid-animation (e.g. Word splash screen).
        Max wait = STABILITY_MAX_WAIT seconds, then proceeds regardless.
        """
        try:
            from PIL import ImageGrab
        except ImportError:
            time.sleep(0.5)
            return

        prev_hash = None
        deadline = time.time() + STABILITY_MAX_WAIT
        while time.time() < deadline:
            try:
                img = ImageGrab.grab()
                img = img.resize((320, 180))   # tiny for speed
                h = hashlib.md5(img.tobytes()).hexdigest()
                if h == prev_hash:
                    return  # Two consecutive identical frames — stable
                prev_hash = h
            except Exception:
                pass
            time.sleep(STABILITY_POLL_INTERVAL)

    # ── JSON parsing ──────────────────────────────────────────────────────────

    def _parse_steps_from_response(self, raw_text: str) -> list[dict]:
        """Robustly extract a list of action dicts from any LLM response format.
        Handles: raw JSON, ```json blocks, **Answer:** prefixes, markdown wrappers."""
        text = raw_text.strip()
        # Strip markdown code fences
        text = re.sub(r'^```(?:json)?\s*', '', text)
        text = re.sub(r'\s*```$', '', text)
        # Strip common LLM preamble (e.g., "**Answer:**", "Here is the JSON:", etc.)
        text = re.sub(r'^[\s\S]*?(?=[\{\[])', '', text, count=1)
        text = text.strip()

        if not text:
            raise ValueError(f"No JSON content found in response: {raw_text[:300]}")

        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            # Try to find a JSON object {...} anywhere in the text
            obj_match = re.search(r'\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}', text, re.DOTALL)
            if obj_match:
                try:
                    parsed = json.loads(obj_match.group())
                except json.JSONDecodeError:
                    raise ValueError(f"Cannot parse JSON from response: {raw_text[:300]}")
            else:
                # Try to find a JSON array [...]
                arr_match = re.search(r'\[.*\]', text, re.DOTALL)
                if arr_match:
                    try:
                        parsed = json.loads(arr_match.group())
                    except json.JSONDecodeError:
                        raise ValueError(f"Cannot parse JSON from response: {raw_text[:300]}")
                else:
                    raise ValueError(f"No JSON found in response: {raw_text[:300]}")

        if isinstance(parsed, dict):
            return [parsed]
        if not isinstance(parsed, list):
            raise ValueError(f"Expected list or dict, got {type(parsed).__name__}")

        result = []
        def flatten(obj):
            if isinstance(obj, dict):
                result.append(obj)
            elif isinstance(obj, list):
                for sub in obj:
                    flatten(sub)
        flatten(parsed)

        if not result:
            raise ValueError("Parsed JSON contained no action dictionaries")
        return result

    # ── Image utility ────────────────────────────────────────────────────────

    def _image_to_bytes(self, image) -> bytes:
        """Convert a PIL Image to JPEG bytes."""
        import io
        if image.mode in ('RGBA', 'P'):
            image = image.convert('RGB')
        buf = io.BytesIO()
        image.save(buf, format='JPEG')
        return buf.getvalue()

    # ── Vision call (backward-compat, used by _verify_action) ─────────────

    def _call_vision_model(self, image, prompt: str) -> str | None:
        """
        Send image + prompt to the vision model via the Router.
        Returns response text on success, sentinel strings on fatal failures, or None.
        """
        try:
            image_bytes = self._image_to_bytes(image)
            resp = self.router.generate_vision(prompt, image_bytes, task_type="vision")
            if resp.success:
                return resp.text
            err = resp.error or ""
            logger.error(f"Vision request failed: {err}", "VISION")
            if any(k in err.lower() for k in ["failed to respond", "not reachable", "not running"]):
                return "ALL_PROVIDERS_FAILED"
            return None
        except Exception as e:
            logger.error(f"Error in vision router call: {e}", "VISION")
            return None

    # ── Multimodal vision pipeline ─────────────────────────────────────────

    def _plan_action_direct_vision(self, image, objective: str, action_history: list[str]) -> str | None:
        """
        Single-stage direct multimodal action planning with local LLaVA.
        LLaVA directly inspects the screenshot with percentage coordinate overlay
        and returns the next action in structured JSON.
        """
        history_text = ""
        if action_history:
            history_text = "\nPrevious actions taken:\n" + "\n".join(f"  - {h}" for h in action_history[-4:])

        planning_prompt = (
            "You are JARVIS, an autonomous AI desktop assistant controlling a Windows computer.\n"
            "Look at this screenshot with the percentage coordinate grid (0% left to 100% right, 0% top to 100% bottom).\n\n"
            f"USER OBJECTIVE: \"{objective}\"\n"
            f"{history_text}\n\n"
            "Determine the SINGLE NEXT action to achieve the objective.\n"
            "RULES:\n"
            "- If the objective is ALREADY ACHIEVED, return: {\"thought\": \"Objective achieved.\", \"action\": \"done\"}\n"
            "- Use PERCENTAGE coordinates (0.0 to 100.0) based on the grid labels on the screenshot.\n"
            "- To click an element (video result, button, link, search bar), return action \"click\" with x_percent and y_percent.\n"
            "- If previous click had no effect, try double_click or a keyboard shortcut.\n\n"
            "VALID ACTIONS (return exactly ONE as JSON):\n"
            "  {\"thought\": \"...\", \"action\": \"click\", \"target\": \"element name\", \"x_percent\": 35.0, \"y_percent\": 30.0}\n"
            "  {\"thought\": \"...\", \"action\": \"double_click\", \"target\": \"element name\", \"x_percent\": 24.5, \"y_percent\": 22.0}\n"
            "  {\"thought\": \"...\", \"action\": \"type\", \"text\": \"text to type\", \"press_enter\": true}\n"
            "  {\"thought\": \"...\", \"action\": \"press\", \"key\": \"enter\"}\n"
            "  {\"thought\": \"...\", \"action\": \"hotkey\", \"keys\": [\"ctrl\", \"n\"]}\n"
            "  {\"thought\": \"...\", \"action\": \"scroll\", \"direction\": \"down\", \"amount\": 3}\n"
            "  {\"thought\": \"...\", \"action\": \"done\"}\n\n"
            "Respond with ONLY the JSON object. No markdown explanations."
        )

        try:
            image_bytes = self._image_to_bytes(image)
            resp = self.router.generate_vision(planning_prompt, image_bytes, task_type="vision")
            if resp.success and resp.text:
                logger.info(f"Direct vision action: {resp.text[:200]}", "VISION")
                return resp.text
            err = resp.error or ""
            logger.error(f"Direct vision planning failed: {err}", "VISION")
            if any(k in err.lower() for k in ["failed to respond", "not reachable", "not running"]):
                return "ALL_PROVIDERS_FAILED"
            return None
        except Exception as e:
            logger.error(f"Error in direct vision planning: {e}", "VISION")
            return None

    def _describe_screen(self, image, objective: str, action_history: list[str]) -> str | None:
        """
        Stage 1 — Ask the local vision model (moondream) to DESCRIBE
        what is currently visible on the screenshot.  The prompt is kept
        extremely simple because moondream (1.7B) only returns free-form
        English descriptions.  We do NOT ask for JSON here.
        """
        history_text = ""
        if action_history:
            history_text = "\nPrevious actions taken: " + "; ".join(action_history[-4:])

        describe_prompt = (
            f"Describe this screenshot in detail for a desktop automation agent.\n"
            f"The user's goal is: \"{objective}\"\n"
            f"{history_text}\n\n"
            f"List every visible UI element with its APPROXIMATE position as a "
            f"percentage of screen width (left=0%, right=100%) and height (top=0%, bottom=100%).\n"
            f"For example: 'Search button at about 85% from left, 5% from top'\n"
            f"Focus on: buttons, text fields, links, video thumbnails, menus, "
            f"popups, dialogs, and anything relevant to the user's goal.\n"
            f"Be specific about text labels you can read."
        )

        try:
            image_bytes = self._image_to_bytes(image)
            resp = self.router.generate_vision(describe_prompt, image_bytes, task_type="vision")
            if resp.success and resp.text:
                logger.info(f"Screen description ({len(resp.text)} chars): {resp.text[:200]}", "VISION")
                return resp.text
            err = resp.error or ""
            logger.error(f"Screen describe failed: {err}", "VISION")
            if any(k in err.lower() for k in ["failed to respond", "not reachable", "not running"]):
                return "ALL_PROVIDERS_FAILED"
            return None
        except Exception as e:
            logger.error(f"Error describing screen: {e}", "VISION")
            return None

    def _plan_action_from_description(self, description: str, objective: str,
                                       action_history: list[str]) -> str | None:
        """
        Stage 2 — Feed the screen description (from moondream) to the text
        model (qwen2.5:7b) and ask it to decide the SINGLE NEXT action
        as structured JSON.  qwen2.5:7b is excellent at following JSON
        schemas — this is the step that generates the actionable output.
        """
        if action_history:
            history_text = "Previous actions you already took (DO NOT repeat failed ones):\n"
            for h in action_history[-5:]:
                history_text += f"  - {h}\n"
        else:
            history_text = "No previous actions yet. This is the first step."

        planning_prompt = f"""You are an AI agent controlling a Windows desktop. A vision model has described the current screenshot for you.

USER OBJECTIVE: "{objective}"

SCREEN DESCRIPTION (from vision model):
{description}

{history_text}

Based on the screen description, determine the SINGLE NEXT action to achieve the objective.

RULES:
- If the objective is ALREADY ACHIEVED, return: {{"thought": "Objective achieved.", "action": "done"}}
- Use PERCENTAGE coordinates (0.0 to 100.0) based on the positions described.
- If a popup or dialog is blocking, dismiss it first (press Escape or click X).
- Do NOT repeat actions that already failed.
- If previous clicks had no effect, try double_click, a keyboard shortcut, or different coordinates.

VALID ACTIONS (return exactly ONE as JSON):
  {{"thought": "...", "action": "click", "target": "element name", "x_percent": 42.0, "y_percent": 31.5}}
  {{"thought": "...", "action": "double_click", "target": "element name", "x_percent": 24.5, "y_percent": 22.0}}
  {{"thought": "...", "action": "type", "text": "search query", "press_enter": true}}
  {{"thought": "...", "action": "press", "key": "enter"}}
  {{"thought": "...", "action": "hotkey", "keys": ["ctrl", "n"]}}
  {{"thought": "...", "action": "scroll", "direction": "down", "amount": 3}}
  {{"thought": "...", "action": "done"}}

Respond with ONLY the JSON object. No markdown, no explanation, no array brackets."""

        try:
            resp = self.router.generate_json(planning_prompt, task_type="general")
            if resp.success and resp.text:
                logger.info(f"Action plan: {resp.text[:200]}", "VISION")
                return resp.text
            logger.error(f"Action planning failed: {resp.error}", "VISION")
            return None
        except Exception as e:
            logger.error(f"Error planning action: {e}", "VISION")
            return None

    # ── Post-action verification ──────────────────────────────────────────────

    def _verify_action(self, objective: str, pre_screenshot,
                       click_x: int = None, click_y: int = None) -> tuple[bool, str]:
        """
        Takes a new screenshot and asks the LLM if the objective was achieved.
        Returns (verified: bool, reason: str).
        """
        try:
            from PIL import ImageGrab
        except ImportError:
            return True, "Pillow not available — assuming success"

        # Give the UI time to react
        time.sleep(1.0)
        
        post_screenshot = None
        for _ in range(3):
            try:
                post_screenshot = ImageGrab.grab()
                break
            except Exception:
                time.sleep(0.5)

        if post_screenshot is None:
            return False, "Could not capture post-action screenshot"

        # --- Tier-1: Pixel Hash Verification ---
        if pre_screenshot is not None:
            try:
                pre_hash = hashlib.md5(pre_screenshot.tobytes()).hexdigest()
                post_hash = hashlib.md5(post_screenshot.tobytes()).hexdigest()
                if pre_hash != post_hash:
                    logger.info("Tier-1 Verify: Screen changed successfully.", "VISION")
                    return True, "Tier-1 verify: Screen updated."
            except Exception as e:
                logger.warning(f"Tier-1 verify error: {e}", "VISION")
        
        # --- Tier-2: LLM Verification ---
        logger.info("Tier-1 failed (no screen change). Verifying success with Tier-2 LLM.", "VISION")
        thumb = post_screenshot.resize((VISION_WIDTH, VISION_HEIGHT))
        verify_prompt = (
            f'You are verifying whether a UI task succeeded.\n'
            f'Task objective: "{objective}"\n'
            f'Look at this screenshot. Did the screen state change as expected to satisfy the objective? (e.g. if the goal was to open a menu, is the menu open? If the goal was to click a button, did the new page load?)\n'
            f'Reply ONLY with valid JSON: {{"success": true or false, "reason": "one sentence"}}'
        )

        raw = self._call_vision_model(thumb, verify_prompt)
        if raw:
            m = re.search(r'\{.*\}', raw, re.DOTALL)
            if m:
                try:
                    data = json.loads(m.group())
                    success = bool(data.get("success", False))
                    reason  = data.get("reason", "Vision model did not provide a reason")
                    logger.info(f"Tier-2 LLM verify: {success} — {reason}", "VISION")
                    return success, reason
                except json.JSONDecodeError:
                    pass

        return False, "LLM verify unavailable"

    # ── Step executor ─────────────────────────────────────────────────────────

    def _execute_steps(self, steps: list[dict],
                       win_left: int, win_top: int, win_w: int, win_h: int) -> tuple[list[str], int | None, int | None, tuple[float, float] | None]:
        """
        Execute the list of action dicts returned by the vision pipeline.
        Returns (log_lines, last_click_physical_x, last_click_physical_y, last_click_pct).
        Maps percentage coordinates (0-100) to absolute screen pixels.
        """
        try:
            import pyautogui
            import pyperclip
            HAS_PYPERCLIP = True
        except ImportError:
            HAS_PYPERCLIP = False
            try:
                import pyautogui
            except ImportError:
                return ["pyautogui not installed"], None, None, None

        log_output: list[str] = []
        last_click_x: int | None = None
        last_click_y: int | None = None
        last_click_pct: tuple[float, float] | None = None

        def get_real_coords(step_dict, default_x=50.0, default_y=50.0):
            x_pct = step_dict.get("x_percent")
            y_pct = step_dict.get("y_percent")
            if x_pct is None or y_pct is None:
                # Fallback to old format if model disobeys, or default to center if omitted
                raw_x = step_dict.get("x")
                raw_y = step_dict.get("y")
                if raw_x is not None and raw_y is not None:
                    x_pct = (raw_x / VISION_WIDTH) * 100
                    y_pct = (raw_y / VISION_HEIGHT) * 100
                else:
                    x_pct = default_x
                    y_pct = default_y

            # Auto-correct pixel values: if model returned pixel coords (>100),
            # convert them to percentages using the image dimensions
            if isinstance(x_pct, (int, float)) and x_pct > 100:
                logger.warning(f"Vision model returned pixel x={x_pct}, converting to percentage.", "VISION")
                x_pct = (x_pct / VISION_WIDTH) * 100
            if isinstance(y_pct, (int, float)) and y_pct > 100:
                logger.warning(f"Vision model returned pixel y={y_pct}, converting to percentage.", "VISION")
                y_pct = (y_pct / VISION_HEIGHT) * 100

            x_pct = max(0.0, min(100.0, float(x_pct)))
            y_pct = max(0.0, min(100.0, float(y_pct)))

            real_x = int(win_left + (x_pct / 100.0) * win_w)
            real_y = int(win_top + (y_pct / 100.0) * win_h)
            return real_x, real_y, (round(x_pct, 1), round(y_pct, 1))

        for i, step in enumerate(steps):
            act = step.get("action", "").lower()

            # ── click ────────────────────────────────────────────────────────
            if act == "click":
                real_x, real_y, click_pct = get_real_coords(step)
                pyautogui.moveTo(real_x, real_y, duration=0.15)
                time.sleep(0.08)  # Hover settling pause so UI registers hover state before click
                pyautogui.click()
                last_click_x, last_click_y = real_x, real_y
                last_click_pct = click_pct
                log_output.append(
                    f"Step {i+1}: Clicked '{step.get('target', '?')}' at ({real_x}, {real_y}) [{click_pct[0]}%, {click_pct[1]}%]"
                )
                time.sleep(0.2)

            # ── double_click ─────────────────────────────────────────────────
            elif act == "double_click":
                real_x, real_y, click_pct = get_real_coords(step)
                pyautogui.moveTo(real_x, real_y, duration=0.15)
                time.sleep(0.08)  # Hover settling pause
                pyautogui.doubleClick()
                last_click_x, last_click_y = real_x, real_y
                last_click_pct = click_pct
                log_output.append(
                    f"Step {i+1}: Double-clicked '{step.get('target','?')}' at ({real_x},{real_y}) [{click_pct[0]}%, {click_pct[1]}%]"
                )
                time.sleep(0.2)

            # ── right_click ──────────────────────────────────────────────────
            elif act == "right_click":
                real_x, real_y, click_pct = get_real_coords(step)
                pyautogui.moveTo(real_x, real_y, duration=0.15)
                time.sleep(0.08)  # Hover settling pause
                pyautogui.rightClick()
                last_click_x, last_click_y = real_x, real_y
                last_click_pct = click_pct
                log_output.append(
                    f"Step {i+1}: Right-clicked '{step.get('target','?')}' at ({real_x},{real_y}) [{click_pct[0]}%, {click_pct[1]}%]"
                )
                time.sleep(0.2)

            # ── scroll ───────────────────────────────────────────────────────
            elif act == "scroll":
                real_x, real_y, _ = get_real_coords(step)
                pyautogui.moveTo(real_x, real_y, duration=0.15)
                direction = str(step.get("direction", "")).lower()
                amount = step.get("amount", step.get("clicks", 0))
                
                try:
                    amount = int(amount)
                except (ValueError, TypeError):
                    amount = 0
                
                if not amount:
                    amount = -4 if direction in ["down", "bottom"] else 4
                elif direction in ["down", "bottom"] and amount > 0:
                    amount = -amount
                elif direction in ["up", "top"] and amount < 0:
                    amount = -amount
                
                # In Windows, 1 standard scroll notch is 120. Convert small numbers (clicks/lines) to WHEEL_DELTA units.
                if abs(amount) <= 50:
                    amount = amount * 150
                
                pyautogui.scroll(amount, x=real_x, y=real_y)
                log_output.append(f"Step {i+1}: Scrolled {'down' if amount < 0 else 'up'} ({amount}) at ({real_x},{real_y})")
                time.sleep(0.3)

            # ── type ─────────────────────────────────────────────────────────
            elif act == "type":
                text = step.get("text", "")
                if text:
                    # Do NOT click before typing even if coordinates were returned by the model,
                    # because clicking inside an open document or text input moves the caret mid-word/mid-paragraph!
                    # To focus an input box, the model should issue a separate "click" action in the step before typing.
                    try:
                        import pyperclip
                        pyperclip.copy(text)
                        pyautogui.hotkey('ctrl', 'v')
                        time.sleep(0.15)
                        # CRITICAL: Clear clipboard immediately to prevent
                        # residual content from being pasted after force-stop
                        pyperclip.copy('')
                    except ImportError:
                        pyautogui.write(text, interval=0.02)
                    log_output.append(f"Step {i+1}: Typed '{text[:60]}...'")
                    if step.get("press_enter", False) or step.get("submit", False):
                        time.sleep(0.25)
                        pyautogui.press('enter')
                        log_output.append(f"Step {i+1}: Pressed Enter to submit")
                    time.sleep(0.3)

            # ── press ────────────────────────────────────────────────────────
            elif act == "press":
                key = step.get("key", "")
                if key:
                    pyautogui.press(key)
                    log_output.append(f"Step {i+1}: Pressed '{key}'")
                    time.sleep(0.3)

            # ── hotkey ───────────────────────────────────────────────────────
            elif act == "hotkey":
                keys = step.get("keys", [])
                if keys:
                    pyautogui.hotkey(*keys)
                    log_output.append(f"Step {i+1}: Hotkey {'+'.join(str(k) for k in keys)}")
                    time.sleep(0.3)

            # ── wait ─────────────────────────────────────────────────────────
            elif act == "wait":
                sec = step.get("seconds", 1)
                time.sleep(sec)
                log_output.append(f"Step {i+1}: Waited {sec}s")

            else:
                log_output.append(f"Step {i+1}: Unknown action '{act}', skipped")

        return log_output, last_click_x, last_click_y, last_click_pct

    # ── Main public entry point ───────────────────────────────────────────────

    def execute(self, params: dict) -> ToolResult:
        action    = params.get("action", "batch_execute")
        app_name  = params.get("app_name", "")
        objective = params.get("objective", "")
        content   = params.get("content", "")
        
        context   = params.get("_execution_context", {})
        pid       = params.get("pid") or context.get("last_app_pid")
        
        # Override app_name with context if not explicitly provided or if generic
        if not app_name and context.get("last_app_name"):
            app_name = context.get("last_app_name")

        # Fast path: direct text paste (no vision needed)
        obj_lower = (objective or "").lower()
        is_typing_task = (
            action in ("type_text", "paste", "type") or 
            (content and not objective) or 
            (content and any(w in obj_lower for w in ["type", "paste", "write", "insert", "add", "note", "document", "text", "page"]))
        )
        if is_typing_task:
            return self._type_text_directly(app_name, content or objective)

        if not objective:
            return ToolResult(success=False, error="Must provide an 'objective'.")

        # Fast path: Read screen (OCR)
        if action == "read_screen":
            return self._ocr_execute(app_name, objective, pid=pid)

        # Fast path: DOM/Accessibility (UIA) Background Click Heuristic
        uia_result = self._attempt_fast_uia_click(app_name, objective, pid)
        if uia_result:
            return uia_result

        if action == "batch_execute" and content:
            objective = f"{objective}\n\nContent to type/use:\n{content}"

        return self._vision_execute(app_name, objective, pid=pid)

    # ── Specialized OCR execution ──────────────────────────────────────────────
    def _ocr_execute(self, app_name: str, objective: str, pid: int = None) -> ToolResult:
        """
        Take a single screenshot and pass it to the router as an OCR task.
        """
        logger.info(f"Starting OCR reading for '{app_name}'", "VISION")

        if app_name:
            focus_success = self._bring_app_to_front(app_name, pid)
            if not focus_success:
                logger.warning(f"Could not focus {app_name}. Reading current screen anyway.", "VISION")
                
        self._wait_for_screen_stable()
        
        try:
            from PIL import ImageGrab
            screenshot = ImageGrab.grab(all_screens=True)
        except Exception as e:
            return ToolResult(success=False, error=f"Screenshot failed: {e}")
            
        try:
            import io
            byte_stream = io.BytesIO()
            if screenshot.mode in ('RGBA', 'P'):
                screenshot = screenshot.convert('RGB')
            screenshot.save(byte_stream, format='JPEG')
            image_bytes = byte_stream.getvalue()
            
            prompt = f"Please extract the relevant text from this screen based on this objective: {objective}"
            resp = self.router.generate_vision(prompt, image_bytes, task_type="ocr")
            
            if resp.success:
                return ToolResult(success=True, output=f"Extracted Text:\n{resp.text}")
            else:
                return ToolResult(success=False, error=f"OCR failed: {resp.error}")
        except Exception as e:
            return ToolResult(success=False, error=f"OCR error: {e}")

    # ── Core Vision Loop (Multi-step) ────────────────────────────────────────────────────
    
    def _attempt_fast_uia_click(self, app_name: str, objective: str, pid: int = None) -> ToolResult | None:
        """Heuristic: if objective is 'click on "Blank document"' or similar, try shortcut or UIA invoke directly."""
        obj_lower = objective.lower()

        # Fast-track 1: Known hotkeys for blank document in Office apps
        if any(term in obj_lower for term in ["blank document", "new document", "blank presentation", "blank workbook"]):
            if any(app in (app_name or "").lower() for app in ["word", "winword", "excel", "powerpnt", "powerpoint"]):
                try:
                    import pyautogui
                    self._bring_app_to_front(app_name, pid=pid)
                    time.sleep(0.4)
                    w = find_window_by_pattern(app_name)
                    # If Word is on Start screen, Enter opens Blank document; Ctrl+N is inert!
                    if w and w.title.strip().lower() in ["word", "microsoft word"]:
                        pyautogui.press("enter")
                        time.sleep(0.8)
                    else:
                        pyautogui.hotkey('ctrl', 'n')
                        time.sleep(0.5)

                    new_w = find_window_by_pattern(app_name)
                    if new_w:
                        force_activate_window(new_w)

                    logger.success(f"UIA Fast-Track: Created new/blank document in {app_name}", "VISION")
                    return ToolResult(success=True, output=f"Fast-Track: Created new blank document in {app_name}.")
                except Exception as e:
                    logger.warning(f"Fast-track blank document failed: {e}", "VISION")

        if "click" not in obj_lower:
            return None
            
        m = re.search(r'[\'"]([^\'"]+)[\'"]', objective)
        if not m:
            return None
            
        target_name = m.group(1)
        if len(target_name) < 2:
            return None
            
        logger.info(f"UIA Heuristic: Trying background invoke for '{target_name}' before Vision", "VISION")
        try:
            from pywinauto import Application
            import pygetwindow as gw
            
            w = None
            
            # Try finding window via pygetwindow first (faster than desktop.windows())
            try:
                patterns = TITLE_PATTERNS.get(app_name.lower(), [app_name]) if app_name else []
                for gw_win in gw.getWindowsWithTitle(""):
                    if gw_win.title != "" and any(p.lower() in gw_win.title.lower() for p in patterns):
                        # Found a matching window, connect to it
                        app = Application(backend="uia").connect(handle=gw_win._hWnd)
                        w = app.window(handle=gw_win._hWnd)
                        break
            except Exception as e:
                logger.info(f"UIA Heuristic: pygetwindow fallback failed: {e}", "VISION")

            if not w:
                logger.info("UIA Heuristic: Window not found, aborting fast-track.", "VISION")
                return None
                        
            # Search across common control types for the element
            control_types = ["Button", "ListItem", "Hyperlink", "MenuItem", "Custom", "Text"]
            for ctype in control_types:
                try:
                    elem = w.child_window(title_re=f"(?i)^{re.escape(target_name)}$", control_type=ctype, found_index=0)
                    if elem.exists(timeout=0.3):
                        try:
                            elem.wrapper_object().invoke()
                        except Exception:
                            try:
                                elem.double_click_input()
                            except Exception:
                                elem.click_input()
                        logger.success(f"UIA Fast-Track: Clicked '{target_name}' ({ctype}) without Vision", "VISION")
                        return ToolResult(success=True, output=f"UIA Fast-Track: Clicked '{target_name}' in the background without Vision.")
                except Exception:
                    continue

            logger.warning(f"UIA Heuristic: '{target_name}' not found in UI tree.", "VISION")
        except Exception as e:
            logger.warning(f"UIA Heuristic outer exception: {e}", "VISION")
            
        return None

    # ── Direct text typing ────────────────────────────────────────────────────

    def _type_text_directly(self, app_name: str, text: str) -> ToolResult:
        """Type text directly into the active window using clipboard paste."""
        try:
            import pyautogui
        except ImportError:
            return ToolResult(success=False, error="pyautogui not installed")

        try:
            self._bring_app_to_front(app_name)
            time.sleep(0.5)

            # Special handling for Word / Office:
            # If Word is still stuck on the Start Screen (title is just 'Word' without a document),
            # Ctrl+V does nothing! We must open a blank document first.
            is_word = any(p in (app_name or "").lower() for p in ["word", "winword", "microsoft word"])
            if is_word:
                w = find_window_by_pattern("word")
                if w and w.title.strip().lower() in ["word", "microsoft word"]:
                    logger.info("Word is on Start Screen — pressing Enter to open Blank Document before typing", "VISION")
                    pyautogui.press("enter")
                    time.sleep(1.0)
                    doc_w = find_window_by_pattern("word")
                    if doc_w:
                        force_activate_window(doc_w)
                        time.sleep(0.5)

            # Ensure caret/cursor is focused in document body before pasting
            try:
                target_key = app_name or ("word" if is_word else "")
                if target_key:
                    w = find_window_by_pattern(target_key)
                    if w and hasattr(w, "left"):
                        cx = w.left + max(80, w.width // 2)
                        cy = w.top + max(140, w.height // 2)
                        pyautogui.click(cx, cy)
                        time.sleep(0.3)
            except Exception:
                pass

            try:
                import pyperclip
                pyperclip.copy(text)
                time.sleep(0.3)
                pyautogui.hotkey('ctrl', 'v')
                # Allow application sufficient time to ingest large clipboard text
                time.sleep(1.2)
                # Note: We do NOT wipe the clipboard immediately here (pyperclip.copy(''))
                # because clearing after 500ms causes large pastes (e.g. 6000+ chars) in Word to fail.
            except ImportError:
                for line in text.split('\n'):
                    pyautogui.write(line, interval=0.01)
                    pyautogui.press('enter')
                    time.sleep(0.05)

            logger.info(f"Typed {len(text)} chars into {app_name or 'active window'}", "VISION")
            return ToolResult(
                success=True,
                output=f"Successfully typed {len(text)} characters into {app_name or 'the active window'}."
            )
        except Exception as e:
            return ToolResult(success=False, error=f"type_text failed: {e}")

    def _add_grid_to_image(self, img, last_click_pct: tuple[float, float] | None = None) -> 'Image.Image':
        """
        Draws an ultra-crisp coordinate grid:
        - Major 10% lines (semi-transparent bright red/cyan)
        - Minor 5% tick marks (subtle)
        - Dual-axis labels on Top, Bottom, Left, and Right with dark background badges
        - Center mark at (50%, 50%)
        - Last-click visual marker with crosshairs and label (closed-loop visual feedback)
        """
        try:
            from PIL import ImageDraw
            draw = ImageDraw.Draw(img)
            w, h = img.size

            # Draw 5% minor grid lines (faint)
            for i in range(1, 20):
                if i % 2 == 0:
                    continue
                x = int(w * i / 20)
                draw.line([(x, 0), (x, h)], fill=(120, 120, 120, 80), width=1)
                y = int(h * i / 20)
                draw.line([(0, y), (w, y)], fill=(120, 120, 120, 80), width=1)

            # Draw 10% major grid lines with high-contrast edge badges
            for i in range(1, 10):
                x = int(w * i / 10)
                draw.line([(x, 0), (x, h)], fill=(255, 0, 0, 160), width=1)
                txt = f"{i*10}%"
                bbox = draw.textbbox((0, 0), txt)
                tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
                # Top badge
                draw.rectangle([x - tw//2 - 2, 2, x + tw//2 + 2, 4 + th + 2], fill=(0, 0, 0), outline=(255, 255, 0))
                draw.text((x - tw//2, 4), txt, fill=(255, 255, 0))
                # Bottom badge
                draw.rectangle([x - tw//2 - 2, h - th - 6, x + tw//2 + 2, h - 2], fill=(0, 0, 0), outline=(255, 255, 0))
                draw.text((x - tw//2, h - th - 4), txt, fill=(255, 255, 0))

            for i in range(1, 10):
                y = int(h * i / 10)
                draw.line([(0, y), (w, y)], fill=(255, 0, 0, 160), width=1)
                txt = f"{i*10}%"
                bbox = draw.textbbox((0, 0), txt)
                tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
                # Left badge
                draw.rectangle([2, y - th//2 - 2, 4 + tw + 2, y + th//2 + 2], fill=(0, 0, 0), outline=(255, 255, 0))
                draw.text((4, y - th//2), txt, fill=(255, 255, 0))
                # Right badge
                draw.rectangle([w - tw - 6, y - th//2 - 2, w - 2, y + th//2 + 2], fill=(0, 0, 0), outline=(255, 255, 0))
                draw.text((w - tw - 4, y - th//2), txt, fill=(255, 255, 0))

            # Draw Center Mark (50%, 50%)
            cx, cy = w // 2, h // 2
            draw.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=(0, 255, 255))

            # Draw Last Click Marker if available (Closed-loop visual feedback)
            if last_click_pct:
                lx = int(w * (last_click_pct[0] / 100.0))
                ly = int(h * (last_click_pct[1] / 100.0))
                # Crosshair circle
                draw.ellipse([lx - 12, ly - 12, lx + 12, ly + 12], outline=(0, 255, 255), width=2)
                draw.line([(lx - 18, ly), (lx + 18, ly)], fill=(0, 255, 255), width=2)
                draw.line([(lx, ly - 18), (lx, ly + 18)], fill=(0, 255, 255), width=2)
                # Label badge
                lbl = f"LAST CLICK ({last_click_pct[0]}%, {last_click_pct[1]}%)"
                lbox = draw.textbbox((0, 0), lbl)
                lw, lh = lbox[2] - lbox[0], lbox[3] - lbox[1]
                badge_x = min(w - lw - 8, max(4, lx + 14))
                badge_y = min(h - lh - 8, max(4, ly - lh // 2))
                draw.rectangle([badge_x - 2, badge_y - 2, badge_x + lw + 2, badge_y + lh + 2], fill=(0, 0, 0), outline=(0, 255, 255))
                draw.text((badge_x, badge_y), lbl, fill=(0, 255, 255))

            return img
        except Exception as e:
            logger.warning(f"Failed to add grid overlay: {e}", "VISION")
            return img

    def _vision_execute(self, app_name: str, objective: str, pid: int = None) -> ToolResult:
        """
        Two-stage agentic vision loop:
          1. Focus app
          2. Take screenshot
          3. Stage 1: Ask moondream (vision model) to DESCRIBE the screen
          4. Stage 2: Ask qwen2.5:7b (text model) to PLAN the next action as JSON
          5. If the action is "done" → return success
          6. Execute that ONE action
          7. Check if screen changed (pixel hash)
             - No change? Retry same step up to MAX_VISION_ATTEMPTS
          8. Loop back to step 2 with a fresh screenshot
          9. Give up after MAX_VISION_STEPS total actions
        """
        try:
            import pyautogui
            import pygetwindow as gw
            from PIL import ImageGrab
        except ImportError:
            return ToolResult(
                success=False,
                error="Missing dependencies: pyautogui, pygetwindow, or Pillow not installed"
            )

        from config import MAX_VISION_STEPS

        all_log_lines: list[str] = []

        # ── Launch Overlay ────────────────────────────────────────────────────
        overlay_proc = None
        try:
            import subprocess
            import sys
            import os
            overlay_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "safety", "overlay.py")
            if os.path.exists(overlay_path):
                creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
                overlay_proc = subprocess.Popen([sys.executable, overlay_path, app_name or "", str(os.getpid())], creationflags=creationflags)
        except Exception as e:
            logger.warning(f"Failed to launch overlay: {e}", "VISION")

        try:
            consecutive_no_change = 0  # Track repeated "nothing happened" to avoid infinite loops
            action_history: list[str] = []  # Track past actions for the prompt
            repeated_action_count = 0  # Track how many times the SAME action was attempted
            last_action_signature = ""  # Signature of the last action to detect repeats
            last_click_pct: tuple[float, float] | None = None  # Track last click for closed-loop visual feedback

            for step_num in range(1, MAX_VISION_STEPS + 1):
                # ── CHECK CANCELLATION ──
                if self._cancel_event and self._cancel_event.is_set():
                    logger.warning("Vision loop cancelled by user.", "VISION")
                    return ToolResult(
                        success=False,
                        error="Vision task cancelled by user."
                    )

                logger.info(f"Vision step {step_num}/{MAX_VISION_STEPS} — objective: '{objective[:80]}'", "VISION")

                # ── 1. Focus the application window ───────────────────────────────
                # Only do a full focus on the first step. On subsequent steps, just
                # verify the window is still in front. Calling activate()/set_focus()
                # every step steals DOM focus from browser inputs (search bars, chat boxes).
                if step_num == 1:
                    self._bring_app_to_front(app_name, pid=pid)
                else:
                    # Light check: is our window still the active one?
                    try:
                        active_win = gw.getActiveWindow()
                        patterns = TITLE_PATTERNS.get(app_name.lower(), [app_name]) if app_name else []
                        is_still_front = False
                        if active_win and active_win.title:
                            is_still_front = any(p.lower() in active_win.title.lower() for p in patterns)
                        if not is_still_front:
                            logger.info("Window lost focus, re-activating.", "VISION")
                            self._bring_app_to_front(app_name, pid=pid)
                    except Exception:
                        pass  # Can't check, assume it's fine

                # ── 2. Wait for screen to stabilise ───────────────────────────────
                self._wait_for_screen_stable()

                # ── 3. Capture screenshot ─────────────────────────────────────────
                try:
                    # Full screen capture ensures:
                    # 1. 1:1 aspect ratio with 1280x720 (zero stretching or squashing)
                    # 2. Complete visibility of popups, dialogs, and overlays
                    # 3. Stable absolute percentage coordinates across all steps
                    screen_w, screen_h = pyautogui.size()
                    win_left, win_top, win_w, win_h = 0, 0, screen_w, screen_h

                    raw_screenshot = pyautogui.screenshot()
                    pre_hash = hashlib.md5(raw_screenshot.tobytes()).hexdigest()

                    gridded_image = raw_screenshot.copy()
                    gridded_image = self._add_grid_to_image(gridded_image, last_click_pct=last_click_pct)
                    vision_image = gridded_image.resize((VISION_WIDTH, VISION_HEIGHT))
                    if vision_image.mode in ('RGBA', 'P'):
                        vision_image = vision_image.convert('RGB')
                except Exception as e:
                    return ToolResult(success=False, error=f"Screenshot failed: {e}")

                # ── 4. Direct Single-Pass Vision Action Planning (Fast & Accurate via LLaVA) ──
                raw_response = self._plan_action_direct_vision(vision_image, objective, action_history)

                # ── 4a. Check for unrecoverable failure ──
                if raw_response == "ALL_PROVIDERS_FAILED":
                    logger.error("Local vision model failed to respond.", "VISION")
                    return ToolResult(
                        success=False,
                        error="Vision failed: Local vision model (llava) did not respond. Please make sure Ollama is running on http://localhost:11434."
                    )

                # Fallback: if direct vision failed, try two-stage describe -> plan
                if not raw_response:
                    screen_description = self._describe_screen(vision_image, objective, action_history)
                    if screen_description and screen_description != "ALL_PROVIDERS_FAILED":
                        raw_response = self._plan_action_from_description(screen_description, objective, action_history)

                if not raw_response:
                    logger.warning("Action planning failed — retrying after delay", "VISION")
                    time.sleep(1.5)
                    continue

                logger.info(f"Planned action: {raw_response[:200]}", "VISION")

                # ── 6. Parse the single action ────────────────────────────────────
                try:
                    steps = self._parse_steps_from_response(raw_response)
                except ValueError as e:
                    logger.warning(f"Parse failed: {e}", "VISION")
                    action_history.append("[PARSE ERROR — response was not valid JSON]")
                    time.sleep(1.0)
                    continue

                if not steps:
                    logger.warning("No action returned by vision model", "VISION")
                    action_history.append("[NO ACTION — model returned empty response]")
                    continue

                action_dict = steps[0]  # We only care about the first action
                action_name = action_dict.get("action", "").lower()

                # Build a signature for this action to detect repeats
                action_sig = f"{action_name}:{action_dict.get('key', '')}:{action_dict.get('text', '')[:30]}:{action_dict.get('x_percent', '')}:{action_dict.get('y_percent', '')}"
                if action_sig == last_action_signature:
                    repeated_action_count += 1
                    if repeated_action_count >= 3:
                        logger.warning(f"Same action repeated {repeated_action_count} times, forcing different approach.", "VISION")
                        action_history.append(f"[SYSTEM: Action '{action_name}' repeated {repeated_action_count}x with no effect. You MUST try something completely different.]")
                        repeated_action_count = 0
                        continue  # Skip this action, let the model see the warning in history
                else:
                    repeated_action_count = 0
                    last_action_signature = action_sig

                # ── 7. Check for "done" signal ────────────────────────────────────
                if action_name == "done":
                    logger.info("Vision model reports objective is COMPLETE.", "VISION")
                    return ToolResult(
                        success=True,
                        output=(
                            f"Vision objective completed in {step_num} steps.\n"
                            + "\n".join(all_log_lines)
                        )
                    )

                # ── 8. Execute the single action ─────────────────────────────────
                log_lines, _, _, executed_click_pct = self._execute_steps(
                    [action_dict], win_left, win_top, win_w, win_h
                )
                all_log_lines.extend(log_lines)
                if executed_click_pct:
                    last_click_pct = executed_click_pct

                # Record action in history for the prompt
                thought = action_dict.get('thought', '')
                if action_name == 'click':
                    action_history.append(f"Clicked '{action_dict.get('target', '?')}' at ({action_dict.get('x_percent', '?')}%, {action_dict.get('y_percent', '?')}%)")
                elif action_name == 'double_click':
                    action_history.append(f"Double-clicked '{action_dict.get('target', '?')}' at ({action_dict.get('x_percent', '?')}%, {action_dict.get('y_percent', '?')}%)")
                elif action_name == 'type':
                    action_history.append(f"Typed: '{action_dict.get('text', '')[:40]}'")
                elif action_name == 'press':
                    action_history.append(f"Pressed key: '{action_dict.get('key', '?')}'")
                elif action_name == 'scroll':
                    action_history.append(f"Scrolled {action_dict.get('direction', '?')} by {action_dict.get('amount', '?')}")
                else:
                    action_history.append(f"{action_name}: {thought[:50]}")

                # ── 9. Check if screen actually changed (pixel hash) ──────────────
                # Longer delay for actions that trigger page loads
                if action_name in ('press', 'click'):
                    time.sleep(0.5)  # Give browser/app time to respond
                else:
                    time.sleep(0.2)

                try:
                    post_screenshot = pyautogui.screenshot()
                    post_hash = hashlib.md5(post_screenshot.tobytes()).hexdigest()

                    if pre_hash == post_hash:
                        consecutive_no_change += 1
                        action_history[-1] += " → [NO EFFECT — screen did not change]"
                        logger.warning(
                            f"Screen did NOT change after action '{action_name}' "
                            f"(no-change streak: {consecutive_no_change}/{MAX_VISION_ATTEMPTS})",
                            "VISION"
                        )
                        if consecutive_no_change >= MAX_VISION_ATTEMPTS:
                            logger.warning(f"Screen unchanged for {consecutive_no_change} actions — forcing alternative approach.", "VISION")
                            action_history.append(
                                f"[SYSTEM: {consecutive_no_change} consecutive actions had NO EFFECT on the screen. "
                                f"The element may not be clickable, coordinates may be wrong, or a modal/popup is blocking. "
                                f"Try a COMPLETELY different approach: press Escape to dismiss popups, double-click instead of single-clicking, "
                                f"or use a keyboard shortcut like Enter or Ctrl+N.]"
                            )
                            consecutive_no_change = 0  # Reset and let model try alternative
                        time.sleep(0.15)  # Wait a bit before retrying
                    else:
                        # Screen changed — action had an effect, reset the no-change counter
                        consecutive_no_change = 0
                        action_history[-1] += " → [SUCCESS — screen changed]"
                except Exception:
                    consecutive_no_change = 0  # Can't verify, assume it worked

                # Loop continues — next iteration will take a fresh screenshot

            # ── All steps exhausted without "done" ────────────────────────────────
            return ToolResult(
                success=False,
                error=(
                    f"Vision reached maximum {MAX_VISION_STEPS} steps without completing the objective. "
                    f"Objective: '{objective}'. "
                    f"Last actions: {'; '.join(all_log_lines[-5:])}"
                )
            )
        finally:
            # ── Ensure Overlay is Terminated ──────────────────────────────────
            if overlay_proc:
                try:
                    overlay_proc.terminate()
                except Exception:
                    pass

