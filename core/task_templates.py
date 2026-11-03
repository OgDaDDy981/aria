"""
ARIA — Task Templates
Pre-built execution plans for common tasks.
If a user request matches a template, skip LLM planning entirely — instant execution.
Includes strict platform isolation and compound web interaction support.
"""

import re
from typing import Optional


def _clean_youtube_query(text: str) -> str:
    """Strip noise phrases from YouTube search queries."""
    q = text.strip()
    for phrase in [
        "on youtube itself", "on youtube.com itself", "on youtube.com", "on youtube",
        "in a new tab", "in new tab", "itself", "official video", "music video"
    ]:
        pattern = re.compile(re.escape(phrase) + r"\s*$", re.IGNORECASE)
        q = pattern.sub("", q).strip()
    return q


def _clean_query(text: str) -> str:
    """General query cleaner."""
    q = text.strip()
    for phrase in ["on spotify", "in spotify", "please"]:
        pattern = re.compile(re.escape(phrase) + r"\s*$", re.IGNORECASE)
        q = pattern.sub("", q).strip()
    return q


# Order is CRITICAL: Most specific platform/compound templates FIRST, generic fallbacks LAST.
TEMPLATES = [
    # ── 0. Create Notes in Word ──
    {
        "name": "NOTES_IN_WORD",
        "condition": lambda cmd: any(w in cmd.lower() for w in ("word", "winword", "document")) and any(n in cmd.lower() for n in ("note", "notes", "write", "generate", "essay")),
        "patterns": [
            r"(?:open\s+(?:microsoft\s+)?word\s+)?(?:and\s+)?(?:then\s+)?(?:a\s+)?(?:blank\s+document\s+)?(?:inside\s+that\s+)?(?:generate|write|create|make)\s+notes\s+(?:for|on|about)\s+(.+)",
            r"(?:generate|write|create|make)\s+notes\s+(?:for|on|about)\s+(.+?)\s+(?:in|inside)\s+(?:word|document)",
            r"open\s+(?:microsoft\s+)?word\s+and\s+(?:generate|write|create|make)\s+(?:notes\s+)?(?:on|about|for)\s+(.+)",
        ],
        "extract": "topic",
        "steps": [
            {"tool_name": "content_generator", "tool_params": {"topic": "{topic}", "style": "notes", "length": "medium"}, "description": "Generate comprehensive notes on '{topic}'"},
            {"tool_name": "app_launcher", "tool_params": {"action": "open_app", "app_name": "word"}, "description": "Open Microsoft Word with a blank document"},
            {"tool_name": "vision_control", "tool_params": {"action": "type_text", "app_name": "word", "objective": "Paste notes into Word document"}, "description": "Paste formatted notes into Word"},
        ],
    },

    # ── 0b. Create Notes in Notepad ──
    {
        "name": "NOTES_IN_NOTEPAD",
        "condition": lambda cmd: "notepad" in cmd.lower() and any(n in cmd.lower() for n in ("note", "notes", "write", "generate")),
        "patterns": [
            r"(?:open\s+notepad\s+and\s+)?(?:generate|write|create|make)\s+notes\s+(?:for|on|about)\s+(.+)",
            r"(?:generate|write|create|make)\s+notes\s+(?:for|on|about)\s+(.+?)\s+(?:in|inside)\s+notepad",
        ],
        "extract": "topic",
        "steps": [
            {"tool_name": "content_generator", "tool_params": {"topic": "{topic}", "style": "notes", "length": "medium"}, "description": "Generate notes on '{topic}'"},
            {"tool_name": "app_launcher", "tool_params": {"action": "open_app", "app_name": "notepad"}, "description": "Open Notepad"},
            {"tool_name": "vision_control", "tool_params": {"action": "type_text", "app_name": "notepad", "objective": "Paste notes into Notepad"}, "description": "Paste notes into Notepad"},
        ],
    },

    # ── 0c. System Diagnostics / Hardware Status ──
    {
        "name": "SYSTEM_STATUS_JARVIS",
        "condition": lambda cmd: any(k in cmd.lower() for k in ("system status", "system info", "hardware info", "cpu usage", "system health", "diagnostics")),
        "patterns": [
            r"(?:jarvis\s+)?(?:check\s+)?(?:system\s+(?:status|info|health|diagnostics)|hardware\s+(?:info|stats)|cpu\s+usage)",
        ],
        "extract": "none",
        "steps": [
            {"tool_name": "system_info", "tool_params": {"info_type": "all"}, "description": "Run hardware diagnostics and system info"},
        ],
    },

    # ── 1. YouTube Video Playback / Search (Highest Priority for YouTube requests) ──
    {
        "name": "PLAY_YOUTUBE_VIDEO",
        "condition": lambda cmd: any(k in cmd.lower() for k in ("youtube", "youtube.com", "music video")),
        "patterns": [
            r"(?:open\s+youtube[^\s]*\s+.*and\s+)?(?:play|watch|find|search\s+for)\s+(.+)",
            r"play\s+(.+?)(?:\s+on\s+youtube.*)?$",
            r"watch\s+(.+?)(?:\s+on\s+youtube.*)?$",
            r"youtube[^\s]*\s+(?:play|watch|search)\s+(.+)",
        ],
        "extract": "youtube_query",
        "steps": [
            {
                "tool_name": "browser_control",
                "tool_params": {"action": "search_site", "site": "youtube", "query": "{query}"},
                "description": "Search YouTube for '{query}'"
            },
            {
                "tool_name": "vision_control",
                "tool_params": {
                    "action": "batch_execute",
                    "app_name": "browser",
                    "objective": "Click on the first video result for '{query}' and wait for it to play"
                },
                "description": "Play the first video result"
            },
        ],
    },

    # ── 2. Compound Web Automation (Open Website + Perform Action) ──
    {
        "name": "OPEN_AND_INTERACT_WEB",
        "condition": lambda cmd: any(k in cmd.lower() for k in ("and then", "and message", "and send", "and post", "and click", "and dm", "and search", "and find", "and chat")),
        "patterns": [
            r"open\s+([\w.]+\.(?:com|org|net|io|co|dev|ai|app)).*?\b(?:and\s+then|and)\b\s*(.+)",
            r"go\s+to\s+([\w.]+\.(?:com|org|net|io|co|dev|ai|app)).*?\b(?:and\s+then|and)\b\s*(.+)",
        ],
        "extract": "url_and_objective",
        "steps": [
            {"tool_name": "browser_control", "tool_params": {"action": "open_url", "url": "https://{url}"}, "description": "Open {url}"},
            {"tool_name": "vision_control", "tool_params": {"action": "batch_execute", "app_name": "browser", "objective": "{objective}"}, "description": "Execute: {objective}"},
        ],
    },

    # ── 3. Explicit Spotify Music Playback ──
    {
        "name": "PLAY_MUSIC_SPOTIFY",
        "condition": lambda cmd: "spotify" in cmd.lower() or ("youtube" not in cmd.lower() and "video" not in cmd.lower()),
        "patterns": [
            r"play\s+(.+?)(?:\s+on\s+spotify)?$",
            r"listen\s+to\s+(.+?)(?:\s+on\s+spotify)?$",
            r"play\s+(?:the\s+)?song\s+(.+)",
        ],
        "extract": "query",
        "steps": [
            {"tool_name": "app_launcher", "tool_params": {"action": "open_app", "app_name": "spotify"}, "description": "Open Spotify"},
            {"tool_name": "app_launcher", "tool_params": {"action": "search_in_app", "app_name": "spotify", "query": "{query}"}, "description": "Search for '{query}'"},
            {"tool_name": "vision_control", "tool_params": {"action": "batch_execute", "app_name": "spotify", "objective": "Click the play button on the first search result for '{query}'"}, "description": "Play the first result"},
        ],
    },

    # ── 4. Site Search ──
    {
        "name": "SEARCH_SITE",
        "condition": lambda cmd: True,
        "patterns": [
            r"search\s+(?:for\s+)?(.+?)\s+on\s+(\w+(?:\.\w+)?)",
            r"find\s+(.+?)\s+on\s+(\w+(?:\.\w+)?)",
        ],
        "extract": "query_and_site",
        "steps": [
            {"tool_name": "browser_control", "tool_params": {"action": "search_site", "site": "{site}", "query": "{query}"}, "description": "Search {site} for '{query}'"},
        ],
    },

    # ── 5. Web Search ──
    {
        "name": "SEARCH_WEB",
        "condition": lambda cmd: True,
        "patterns": [
            r"(?:search|google|look\s+up)\s+(?:for\s+)?(.+?)(?:\s+on\s+(?:the\s+)?(?:web|internet|google))?$",
        ],
        "extract": "query",
        "steps": [
            {"tool_name": "browser_control", "tool_params": {"action": "search_site", "site": "google", "query": "{query}"}, "description": "Search Google for '{query}'"},
        ],
    },

    # ── 6. Simple Open Website (ONLY if no compound actions follow) ──
    {
        "name": "OPEN_WEBSITE",
        "condition": lambda cmd: not any(k in cmd.lower() for k in ("and then", "and message", "and send", "and post", "and click", "and dm", "and search", "and find", "and play")),
        "patterns": [
            r"open\s+([\w.]+\.(?:com|org|net|io|co|dev|ai|app))\s*(?:in\s+(?:a\s+)?new\s+tab)?\s*$",
            r"go\s+to\s+([\w.]+\.(?:com|org|net|io|co|dev|ai|app))\s*$",
        ],
        "extract": "url",
        "steps": [
            {"tool_name": "browser_control", "tool_params": {"action": "open_url", "url": "https://{url}"}, "description": "Open {url}"},
        ],
    },
]


def match_template(command: str) -> Optional[dict]:
    """Try to match a command against known task templates with strict platform isolation.
    
    Returns:
        {"name": "TEMPLATE_NAME", "steps": [...filled steps...], "variables": {...}} or None
    """
    cmd = command.strip()
    
    for template in TEMPLATES:
        cond = template.get("condition")
        if cond and not cond(cmd):
            continue

        for pattern in template["patterns"]:
            match = re.search(pattern, cmd, re.IGNORECASE)
            if not match:
                continue
            
            variables = {}
            extract_type = template.get("extract", "query")
            
            if extract_type == "youtube_query":
                raw_q = match.group(1).strip()
                variables["query"] = _clean_youtube_query(raw_q)
            elif extract_type == "query":
                raw_q = match.group(1).strip()
                variables["query"] = _clean_query(raw_q)
            elif extract_type == "query_and_site":
                variables["query"] = _clean_query(match.group(1).strip())
                variables["site"] = match.group(2).strip()
            elif extract_type == "url":
                variables["url"] = match.group(1).strip()
            elif extract_type == "url_and_objective":
                variables["url"] = match.group(1).strip()
                variables["objective"] = match.group(2).strip()
            elif extract_type == "topic":
                variables["topic"] = match.group(match.lastindex).strip()
            elif extract_type == "none":
                variables["none"] = "all"
            
            if not variables:
                continue

            filled_steps = []
            for step in template["steps"]:
                filled = {
                    "tool_name": step["tool_name"],
                    "description": _safe_format(step["description"], variables),
                    "tool_params": {}
                }
                for k, v in step["tool_params"].items():
                    if isinstance(v, str):
                        filled["tool_params"][k] = _safe_format(v, variables)
                    else:
                        filled["tool_params"][k] = v
                filled_steps.append(filled)
            
            return {
                "name": template["name"],
                "steps": filled_steps,
                "variables": variables,
            }
    
    return None


def _safe_format(text: str, variables: dict) -> str:
    """Format string with variables, ignoring missing keys."""
    try:
        return text.format(**variables)
    except (KeyError, IndexError):
        return text
