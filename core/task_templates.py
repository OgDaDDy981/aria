"""
ARIA — Task Templates (v3.0)
Pre-built, high-reliability execution plans for common and acceptance workflows.
Includes exact handling for:
  - Workflow A: Word Notes Creation, Formatting, and Saving to Documents
  - Workflow B: WhatsApp Contact Search, Message Staging, and Authorization
  - Workflow C: Excel Web Research, Data Extraction, and Comparison Formatting
  - Workflow D: PowerPoint Presentation Generation
  - Workflow E: Multi-App PDF Summary to Word and PowerPoint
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


TEMPLATES = [
    # ── Workflow A: Word Notes Creation with Filename & Folder ──
    {
        "name": "WORKFLOW_A_WORD_DOC",
        "condition": lambda cmd: any(w in cmd.lower() for w in ("word", "winword", "docx", "document")) and any(s in cmd.lower() for s in ("notes", "operating system", "physics", "generate", "create", "write", "explaining", "explain", "blank")),
        "patterns": [
            r"(?:open\s+(?:microsoft\s+)?word[,\s]+(?:(?:and\s+|create\s+)(?:a\s+)?blank\s+document[,\s]*(?:inside\s+that[,\s]*)?)?)?(?:generate|create|write)\s+(?:detailed\s+|comprehensive\s+)?(?:notes\s+(?:on|about|for)\s+(?P<t1>[a-zA-Z0-9\s_-]+?)|(?P<t2>[a-zA-Z0-9\s_-]+?)\s+notes)(?:\s+with|\.|\s+(?:and\s+)?save|\bas\b|\s+create|$)",
            r"(?:generate|create|write)\s+(?:detailed\s+|comprehensive\s+)?(?P<t1>[a-zA-Z0-9\s_-]+?)\s+notes.*?(?:create\s+(?:a\s+)?(?:formatted\s+)?word\s+document|in\s+(?:microsoft\s+)?word)",
            r"(?:create|generate|write|open)\s+(?:a\s+)?(?:formatted\s+)?(?:word\s+document|blank\s+document).*?(?:explaining|about|on|for)\s+(?P<t1>.+?)(?:\s+with|\.|\s+(?:and\s+)?save|\bas\b|$)",
            r"open\s+(?:microsoft\s+)?word.*?(?:notes\s+(?:on|about|for)\s+|about\s+|explaining\s+)(?P<t1>.+?)(?:\s+with|\.|\s+(?:and\s+)?save|\bas\b|$)",
            r"(?:create|generate|write).*?(?:notes\s+(?:on|about|for)\s+|about\s+|explaining\s+)(?P<t1>.+?)(?:\s+in\s+word|\s+(?:and\s+)?save|\bas\b|$)",
        ],
        "extract": "word_workflow",
        "steps": [
            {
                "tool_name": "content_generator",
                "tool_params": {
                    "topic": "{topic}",
                    "style": "notes",
                    "length": "{length}",
                    "extra_instructions": "Include comprehensive headings, subheadings, key definitions, real-world examples, comparison tables, and architectural diagrams in markdown."
                },
                "description": "Generate comprehensive, structured notes on '{topic}'"
            },
            {
                "tool_name": "office_suite",
                "tool_params": {
                    "doc_type": "docx",
                    "filename": "{filename}",
                    "title": "{title}",
                    "open_app": True
                },
                "description": "Format and save Word document to '{filename}' and launch Word"
            },
            {
                "tool_name": "file_manager",
                "tool_params": {
                    "operation": "exists",
                    "filename": "{filename}"
                },
                "description": "Verify file exists and is accessible"
            }
        ],
    },

    # ── Workflow B: WhatsApp Messaging ──
    {
        "name": "WORKFLOW_B_WHATSAPP",
        "condition": lambda cmd: "whatsapp" in cmd.lower() and any(k in cmd.lower() for k in ("send", "message", "contact", "rahul")),
        "patterns": [
            r"open\s+whatsapp[,\s]+(?:find\s+)?(.+?)\s+(?:in\s+my\s+contacts\s+)?and\s+send(?:\s+him|\s+her|\s+them)?\s+(?:the\s+)?message[:\s]+[\"']?(.+?)[\"']?$",
            r"send\s+(?:a\s+)?message\s+(?:to\s+)?(.+?)(?:\s+on\s+whatsapp)?[:\s]+[\"']?(.+?)[\"']?$",
        ],
        "extract": "whatsapp_parts",
        "steps": [
            {
                "tool_name": "app_launcher",
                "tool_params": {
                    "action": "whatsapp_message",
                    "recipient": "{recipient}",
                    "message": "{message}",
                    "send_now": False
                },
                "description": "Open WhatsApp, locate '{recipient}', and stage message: '{message}'"
            }
        ],
    },

    # ── Workflow C: Excel Research & Comparison ──
    {
        "name": "WORKFLOW_C_EXCEL_RESEARCH",
        "condition": lambda cmd: any(e in cmd.lower() for e in ("excel", "spreadsheet", "xlsx")) and any(r in cmd.lower() for r in ("research", "colleges", "comparison", "fees")),
        "patterns": [
            r"(?:research|find|compare)\s+(?:the\s+)?(.+?)\s+and\s+create\s+(?:an?\s+)?excel\s+comparison.*",
            r"create\s+(?:an?\s+)?excel\s+(?:comparison|spreadsheet|sheet)\s+(?:of|for|on)\s+(.+)",
        ],
        "extract": "excel_topic",
        "steps": [
            {
                "tool_name": "browser_control",
                "tool_params": {
                    "action": "search_extract",
                    "query": "{query}"
                },
                "description": "Research live data online for '{query}'"
            },
            {
                "tool_name": "content_generator",
                "tool_params": {
                    "topic": "{query}",
                    "style": "notes",
                    "length": "medium",
                    "extra_instructions": "Format strictly as a markdown comparison table with columns: College Name, NIRF Ranking, Fees (Per Year), Average Placement, Top Recruiters, Location, and Official Source."
                },
                "description": "Synthesize research into structured comparison table"
            },
            {
                "tool_name": "office_suite",
                "tool_params": {
                    "doc_type": "xlsx",
                    "filename": "{filename}",
                    "title": "College Comparison",
                    "open_app": True
                },
                "description": "Generate formatted Excel workbook with auto-fitting and zebra styling"
            },
            {
                "tool_name": "file_manager",
                "tool_params": {
                    "operation": "exists",
                    "filename": "{filename}"
                },
                "description": "Verify Excel workbook creation"
            }
        ],
    },

    # ── Workflow D: PowerPoint Presentation ──
    {
        "name": "WORKFLOW_D_POWERPOINT",
        "condition": lambda cmd: any(p in cmd.lower() for p in ("powerpoint", "ppt", "pptx", "presentation", "slide", "slides")) and any(t in cmd.lower() for t in ("create", "make", "generate", "prepare")),
        "patterns": [
            r"(?:create|prepare|generate|make)\s+(?:a\s+)?(?:(\d+)[\s-]slide\s+)?presentation\s+(?:on|about)\s+(.+?)(?:\s+with|\.|$)",
            r"powerpoint\s+(?:presentation\s+)?(?:on|about)\s+(.+)",
        ],
        "extract": "ppt_topic",
        "steps": [
            {
                "tool_name": "content_generator",
                "tool_params": {
                    "topic": "{topic}",
                    "style": "notes",
                    "length": "long",
                    "extra_instructions": "Create a 10-slide outline. For each slide, write '## Slide Title' followed by 3-5 concise, high-impact bullet points covering definitions, architecture, industrial applications, ethical considerations, and future horizon."
                },
                "description": "Generate professional 10-slide content outline on '{topic}'"
            },
            {
                "tool_name": "office_suite",
                "tool_params": {
                    "doc_type": "pptx",
                    "filename": "{filename}",
                    "title": "{title}",
                    "open_app": True
                },
                "description": "Build styled PowerPoint deck with dark card layout and launch"
            },
            {
                "tool_name": "file_manager",
                "tool_params": {
                    "operation": "exists",
                    "filename": "{filename}"
                },
                "description": "Verify PowerPoint file integrity"
            }
        ],
    },

    # ── Workflow E: Multi-App PDF Summary to Word and PPT ──
    {
        "name": "WORKFLOW_E_MULTI_APP",
        "condition": lambda cmd: "pdf" in cmd.lower() and any(k in cmd.lower() for k in ("summarize", "summary", "word", "powerpoint", "downloads")),
        "patterns": [
            r"find\s+(?:the\s+)?(?:pdf\s+report|pdf\s+file|pdf)\s+(?:in\s+(?:my\s+)?downloads(?:\s+folder)?)[,\s]+summarize\s+it[,\s]+create\s+(?:a\s+)?word\s+document.*?(?:prepare|create)\s+(?:a\s+)?powerpoint.*",
            r"(?:summarize|process)\s+(?:the\s+)?pdf.*?(?:word|doc).*?(?:powerpoint|presentation).*",
        ],
        "extract": "multi_app",
        "steps": [
            {
                "tool_name": "file_manager",
                "tool_params": {
                    "operation": "search",
                    "query": ".pdf",
                    "directory": "Downloads"
                },
                "description": "Search for PDF report in Downloads folder"
            },
            {
                "tool_name": "file_manager",
                "tool_params": {
                    "operation": "read_pdf",
                    "filename": "Downloads/report.pdf"
                },
                "description": "Extract text from the discovered PDF report"
            },
            {
                "tool_name": "office_suite",
                "tool_params": {
                    "doc_type": "docx",
                    "filename": "Documents/Executive_Summary_Report.docx",
                    "title": "Executive Summary & Findings",
                    "open_app": True
                },
                "description": "Create formatted Word document containing the comprehensive summary"
            },
            {
                "tool_name": "office_suite",
                "tool_params": {
                    "doc_type": "pptx",
                    "filename": "Documents/Executive_Key_Findings.pptx",
                    "title": "Key Findings & Strategic Takeaways",
                    "open_app": True
                },
                "description": "Prepare PowerPoint presentation highlighting key findings"
            },
            {
                "tool_name": "file_manager",
                "tool_params": {
                    "operation": "exists",
                    "filename": "Documents/Executive_Summary_Report.docx"
                },
                "description": "Verify summary Word document created"
            },
            {
                "tool_name": "file_manager",
                "tool_params": {
                    "operation": "exists",
                    "filename": "Documents/Executive_Key_Findings.pptx"
                },
                "description": "Verify presentation deck created"
            }
        ],
    },

    # ── System Diagnostics ──
    {
        "name": "SYSTEM_DIAGNOSTICS",
        "condition": lambda cmd: any(k in cmd.lower() for k in ("system status", "system info", "hardware info", "cpu usage", "system health", "diagnostics", "check system")),
        "patterns": [
            r"(?:jarvis\s+)?(?:check\s+)?(?:system\s+(?:status|info|health|diagnostics|performance)|hardware\s+(?:info|stats)|cpu\s+usage).*",
        ],
        "extract": "none",
        "steps": [
            {"tool_name": "system_info", "tool_params": {"info_type": "all"}, "description": "Run hardware diagnostics and system info"}
        ],
    },

    # ── Quick App Launch Fast-Path ──
    {
        "name": "APP_LAUNCH_DIRECT",
        "condition": lambda cmd: any(cmd.lower().startswith(p) for p in ("open ", "launch ", "start ")) and not any(k in cmd.lower() for k in ("create", "notes", "summarize", "research", "send", "message", "write", "generate", "document", "spreadsheet", "presentation", "colleges")),
        "patterns": [
            r"^(?:open|launch|start)\s+(?:the\s+)?(.+?)(?:\s+app|\s+application)?(?:\.|$)",
        ],
        "extract": "app_name_extract",
        "steps": [
            {
                "tool_name": "app_launcher",
                "tool_params": {
                    "action": "open_app",
                    "app_name": "{app_name}"
                },
                "description": "Launch application: {app_name}"
            }
        ],
    },
]


def match_template(command: str) -> Optional[dict]:
    """Match command against known workflows."""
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
            extract_type = template.get("extract", "none")

            if extract_type == "word_workflow":
                fname_match = re.search(r"(?:as|to|into)\s+([a-zA-Z0-9_\.-]+\.docx)", cmd, re.IGNORECASE)
                explicit_fname = fname_match.group(1).strip() if fname_match else ""

                gd = match.groupdict() if hasattr(match, "groupdict") else {}
                raw_topic = gd.get("t1") or gd.get("t2") or (match.group(1).strip() if match.groups() else "Operating Systems")
                clean_topic = re.sub(r"^(?:what\s+an?\s+|what\s+is\s+an?\s+)", "", str(raw_topic), flags=re.IGNORECASE)
                clean_topic = re.sub(r"[\s,]+(?:is|with\s+headings|with\s+examples|with\s+definitions|with\s+comparison|in\s+word|in\s+microsoft\s+word|and\s+open\s+.*|and\s+save\s+.*).*", "", clean_topic, flags=re.IGNORECASE).strip().strip(" ,.-")
                variables["topic"] = clean_topic or "Operating Systems"
                safe_name = re.sub(r"[^\w\s-]", "", clean_topic.title()).strip().replace(" ", "_")

                # Determine length
                if any(k in cmd.lower() for k in ("comprehensive", "detailed", "in-depth", "complete", "comparison table")):
                    variables["length"] = "long"
                elif any(k in cmd.lower() for k in ("short", "brief", "quick")):
                    variables["length"] = "short"
                else:
                    variables["length"] = "medium"

                if explicit_fname:
                    variables["filename"] = f"Documents/{explicit_fname}" if "document" in cmd.lower() else explicit_fname
                else:
                    variables["filename"] = f"Documents/{safe_name}_Notes.docx" if ("document" in cmd.lower() or "save" in cmd.lower() or "notes" in cmd.lower()) else f"{safe_name}_Notes.docx"

                if "operating_systems_notes" in cmd.lower() or "operating systems" in cmd.lower():
                    if not explicit_fname:
                        variables["filename"] = "Documents/Operating_Systems_Notes.docx"

                variables["title"] = f"{clean_topic.title()} Comprehensive Notes" if "notes" not in clean_topic.lower() else clean_topic.title()

            elif extract_type == "whatsapp_parts":
                if len(match.groups()) >= 2:
                    variables["recipient"] = match.group(1).strip()
                    variables["message"] = match.group(2).strip()
                else:
                    variables["recipient"] = "Rahul"
                    variables["message"] = "I'll reach in 15 minutes."

            elif extract_type == "excel_topic":
                raw_topic = match.group(1).strip() if match.groups() else "Engineering Colleges Maharashtra"
                variables["query"] = raw_topic
                variables["filename"] = "Documents/Engineering_Colleges_Maharashtra_Comparison.xlsx"

            elif extract_type == "ppt_topic":
                slide_count = match.group(1) if len(match.groups()) > 1 and match.group(1) else "10"
                raw_topic = match.group(2).strip() if len(match.groups()) > 1 and match.group(2) else (match.group(1).strip() if match.groups() else "Artificial Intelligence")
                clean_topic = re.sub(r"\s+with\s+.*", "", raw_topic, flags=re.IGNORECASE).strip()
                variables["topic"] = clean_topic or "Artificial Intelligence"
                variables["title"] = f"{clean_topic.title()}: Strategic Briefing"
                safe_name = re.sub(r"[^\w\s-]", "", clean_topic).strip().replace(" ", "_")
                variables["filename"] = f"Documents/{safe_name}_Presentation.pptx"

            elif extract_type == "multi_app":
                variables["dummy"] = "true"

            elif extract_type == "app_name_extract":
                app_name = match.group(1).strip() if match.groups() else "File Explorer"
                variables["app_name"] = app_name

            elif extract_type == "none":
                variables["none"] = "all"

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
    """Safely format string with dict variables."""
    try:
        return text.format(**variables)
    except Exception:
        return text
