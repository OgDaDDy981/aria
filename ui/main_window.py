"""
ARIA — Main Application Window (v3.0)
Complete UI Modernization:
  - Glassmorphic dark theme with gradient accents
  - Rich text rendering (Markdown bold/italic/code/headings + LaTeX math)
  - Modern card-based chat with user/AI differentiation
  - Smooth progress animations and status indicators
"""

import threading
import os
import subprocess
import time
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

import customtkinter as ctk

from config import (
    APP_NAME, APP_VERSION, WINDOW_WIDTH, WINDOW_HEIGHT,
    SUPPORTED_PROVIDERS, WORKSPACE_DIR,
)
from memory.key_store import get_configured_providers
from memory.logger import logger
from memory.history import CommandHistory, ConversationMemory
from models.router import ModelRouter
from core.interpreter import TaskInterpreterPlanner
from core.executor import Executor, ExecutionResult
from core.feedback import FeedbackLoop
from tools.registry import ToolRegistry
from tools.file_manager import FileManagerTool
from tools.content_generator import ContentGeneratorTool
from tools.app_launcher import AppLauncherTool
from tools.office_suite import OfficeSuiteTool
from tools.code_runner import CodeRunnerTool
from tools.browser_control import BrowserControlTool
from tools.system_info import SystemInfoTool
from safety.permissions import PermissionManager
from ui.hitl_dialog import HITLDialog
from ui.log_viewer import ExecutionLogViewer
from ui.rich_text import RichTextRenderer


# ─── Modern Theme ─────────────────────────────────────────────────────────────
C = {
    "bg_main":      "#0a0a12",
    "bg_secondary": "#10101c",
    "bg_sidebar":   "#0e0e1a",
    "bg_card":      "#16162a",
    "bg_card_user": "#1c1c3a",
    "bg_input":     "#12121f",
    "bg_hover":     "#1e1e38",
    "text_primary": "#e2e8f0",
    "text_secondary":"#a0aec0",
    "text_muted":   "#5a6178",
    "border":       "#2a2a45",
    "border_light": "#3a3a58",
    "accent":       "#7c3aed",       # Vibrant purple
    "accent_light": "#a78bfa",
    "accent_glow":  "#8b5cf6",
    "purple":       "#8b5cf6",
    "success":      "#34d399",
    "warning":      "#fbbf24",
    "error":        "#f87171",
    "gradient_start":"#7c3aed",
    "gradient_end": "#3b82f6",
}

_MAX_CARDS = 60
_CPU_ALERT_THRESHOLD = 88.0
_CPU_SUPPRESS_SECONDS = 600


# ─── AI Response Card (Rich Text) ────────────────────────────────────────────

class AIResponseCard(ctk.CTkFrame):
    """Modern AI response card with rich markdown rendering and accent stripe."""

    def __init__(self, parent, title: str, body: str,
                 card_type: str = "info", file_path: str = "",
                 icon_override: str = "", **kw):
        _TYPE_CONFIG = {
            "info":    ("🤖", C["accent_light"], C["accent"]),
            "success": ("✅", C["success"], C["success"]),
            "error":   ("❌", C["error"], C["error"]),
            "warning": ("⚠️",  C["warning"], C["warning"]),
        }
        icon, fg, stripe_color = _TYPE_CONFIG.get(card_type, _TYPE_CONFIG["info"])
        if icon_override:
            icon = icon_override

        super().__init__(
            parent, corner_radius=14, fg_color=C["bg_card"],
            border_width=0, **kw
        )
        self.grid_columnconfigure(1, weight=1)

        # ── Left accent stripe
        stripe = ctk.CTkFrame(self, width=4, corner_radius=2,
                               fg_color=stripe_color)
        stripe.grid(row=0, column=0, rowspan=3, sticky="ns", padx=(0, 0), pady=0)

        # ── Header row
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=1, sticky="ew", padx=16, pady=(14, 4))
        header.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            header, text=icon, font=ctk.CTkFont(size=18),
            text_color=fg
        ).grid(row=0, column=0, padx=(0, 8))

        ctk.CTkLabel(
            header, text=title,
            font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"),
            text_color=C["text_primary"], anchor="w"
        ).grid(row=0, column=1, sticky="w")

        # ── Rich text body
        if body:
            text_frame = ctk.CTkFrame(self, fg_color="transparent")
            text_frame.grid(row=1, column=1, sticky="ew", padx=16, pady=(2, 14))
            text_frame.grid_columnconfigure(0, weight=1)

            # Calculate needed height (rough estimate: ~20px per line, min 50, max 400)
            line_count = max(body.count("\n") + 1, 1)
            est_height = min(max(line_count * 22, 50), 400)

            textbox = ctk.CTkTextbox(
                text_frame, height=est_height,
                font=ctk.CTkFont(family="Segoe UI", size=13),
                fg_color="transparent", text_color=C["text_primary"],
                corner_radius=0, border_width=0,
                wrap="word", activate_scrollbars=False,
            )
            textbox.grid(row=0, column=0, sticky="ew")

            # Use rich text renderer for markdown/LaTeX support
            renderer = RichTextRenderer(textbox)
            renderer.render(body)

            # Keep renderer reference alive for images
            self._renderer = renderer

        # ── Open-File button
        if file_path and os.path.exists(file_path):
            btn = ctk.CTkButton(
                self, text="📂  Open File", width=110, height=30,
                font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
                fg_color=C["accent"], text_color="white",
                hover_color=C["accent_light"], corner_radius=8,
                command=lambda p=file_path: self._open_file(p)
            )
            btn.grid(row=2, column=1, padx=16, pady=(0, 14), sticky="w")

    @staticmethod
    def _open_file(path: str):
        try:
            os.startfile(path)
        except Exception as e:
            logger.error(f"Cannot open file: {e}", "UI")


class UserBubble(ctk.CTkFrame):
    """Styled user message bubble — aligned right with accent background."""

    def __init__(self, parent, text: str, **kw):
        super().__init__(parent, fg_color="transparent", **kw)
        self.grid_columnconfigure(0, weight=1)

        bubble = ctk.CTkFrame(self, corner_radius=16, fg_color=C["accent"],
                                border_width=0)
        bubble.pack(side="right", padx=16, pady=2)

        ctk.CTkLabel(
            bubble, text=text,
            font=ctk.CTkFont(family="Segoe UI", size=13),
            text_color="white",
            wraplength=480, justify="right",
            padx=18, pady=10,
        ).pack()


# ─── Main Window ──────────────────────────────────────────────────────────────

class AriaApp(ctk.CTk):

    def __init__(self):
        super().__init__()

        self.title(APP_NAME)
        self.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")
        self.minsize(960, 680)
        self.configure(fg_color=C["bg_main"])
        ctk.set_appearance_mode("dark")

        self._init_backend()
        self._build_ui()
        self._connect_logger()
        self._load_saved_settings()
        self._start_cpu_monitor()

        logger.info(f"ARIA v{APP_VERSION} ready", "SYSTEM")

    # ══════════════════════════════════════════════════════
    # Backend
    # ══════════════════════════════════════════════════════

    def _init_backend(self):
        self.permissions = PermissionManager()
        self.router      = ModelRouter()
        self.brain       = TaskInterpreterPlanner(self.router)
        self.feedback    = FeedbackLoop(self.router)
        self.history     = CommandHistory()
        self.memory      = ConversationMemory()

        self.tools = ToolRegistry()
        self.tools.register("file_manager",      FileManagerTool(self.permissions.sandbox))
        self.tools.register("content_generator", ContentGeneratorTool(self.router))
        self.tools.register("app_launcher",      AppLauncherTool())
        self.tools.register("office_suite",      OfficeSuiteTool(self.permissions.sandbox))
        self.tools.register("code_runner",       CodeRunnerTool(self.permissions.sandbox))
        self.tools.register("browser_control",   BrowserControlTool())
        self.tools.register("system_info",       SystemInfoTool())

        self.executor = Executor(self.tools, self.permissions, self.feedback)
        self.executor.set_hitl_callbacks(
            ask_permission=self._hitl_ask_permission,
            ask_input=self._hitl_ask_input,
            show_info=self._hitl_show_info,
        )

        self._is_executing = False
        self._card_count   = 0
        self._task_queue: list[str] = []
        self._cpu_last_alert = 0.0

    # ══════════════════════════════════════════════════════
    # UI Construction
    # ══════════════════════════════════════════════════════

    def _build_ui(self):
        self.grid_columnconfigure(0, weight=0, minsize=300)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(1, weight=1)
        self.grid_rowconfigure(2, weight=0)

        self._build_header()

        # ── Sidebar
        sidebar = ctk.CTkFrame(self, corner_radius=0, fg_color=C["bg_sidebar"],
                                border_width=1, border_color=C["border"])
        sidebar.grid(row=1, column=0, sticky="nsew")
        sidebar.grid_rowconfigure(1, weight=1)
        sidebar.grid_columnconfigure(0, weight=1)
        self._build_settings(sidebar)
        self._build_context(sidebar)

        # ── Main panel
        main = ctk.CTkFrame(self, corner_radius=0, fg_color=C["bg_main"])
        main.grid(row=1, column=1, sticky="nsew")
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(0, weight=1)
        main.grid_rowconfigure(1, weight=0)
        main.grid_rowconfigure(2, weight=0)
        self._main = main

        self._build_chat(main)
        self._build_log_drawer(main)
        self._build_input(main)
        self._build_status_bar()

    # ── Header ────────────────────────────────────────────
    def _build_header(self):
        hdr = ctk.CTkFrame(self, height=62, corner_radius=0, fg_color=C["bg_secondary"],
                            border_width=0)
        hdr.grid(row=0, column=0, columnspan=2, sticky="ew")
        hdr.grid_columnconfigure(1, weight=1)

        # Accent line at top
        accent_line = ctk.CTkFrame(hdr, height=3, fg_color=C["accent"],
                                    corner_radius=0)
        accent_line.place(relx=0, rely=0, relwidth=1)

        # Logo
        logo = ctk.CTkFrame(hdr, fg_color="transparent")
        logo.grid(row=0, column=0, padx=20, pady=12, sticky="w")

        ctk.CTkLabel(logo, text="◆", font=ctk.CTkFont(size=24),
                     text_color=C["accent"]).pack(side="left", padx=(0, 10))
        ctk.CTkLabel(logo, text="ARIA",
                     font=ctk.CTkFont(family="Segoe UI", size=22, weight="bold"),
                     text_color=C["text_primary"]).pack(side="left")
        ctk.CTkLabel(logo, text=f"  v{APP_VERSION}",
                     font=ctk.CTkFont(size=11),
                     text_color=C["text_muted"]).pack(side="left", padx=(4, 0))

        ctk.CTkLabel(hdr, text="Autonomous Desktop Agent",
                     font=ctk.CTkFont(family="Segoe UI", size=13),
                     text_color=C["text_muted"]
                     ).grid(row=0, column=1, padx=10, sticky="w")

        # Header buttons
        btns = ctk.CTkFrame(hdr, fg_color="transparent")
        btns.grid(row=0, column=2, padx=16, pady=10, sticky="e")

        self._log_popup_btn = ctk.CTkButton(
            btns, text="📋  Execution Log",
            width=140, height=34,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            fg_color="transparent", text_color=C["accent_light"],
            border_width=1, border_color=C["accent"],
            hover_color=C["bg_hover"],
            command=self._open_execution_log,
            state="disabled",
        )
        self._log_popup_btn.pack(side="right", padx=(8, 0))

        self._drawer_btn = ctk.CTkButton(
            btns, text="🖥  Logs",
            width=85, height=34,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            fg_color="transparent", text_color=C["text_muted"],
            border_width=1, border_color=C["border"],
            hover_color=C["bg_hover"],
            command=self._toggle_log_drawer,
        )
        self._drawer_btn.pack(side="right", padx=6)

    # ── Settings sidebar ──────────────────────────────────
    def _build_settings(self, parent):
        box = ctk.CTkFrame(parent, corner_radius=14,
                           fg_color=C["bg_card"],
                           border_width=1, border_color=C["border"])
        box.grid(row=0, column=0, sticky="ew", padx=14, pady=14)
        box.grid_columnconfigure(0, weight=1)

        # Header
        h = ctk.CTkFrame(box, fg_color="transparent")
        h.pack(fill="x", padx=14, pady=(14, 8))
        ctk.CTkLabel(h, text="⚙  Configuration",
                     font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"),
                     text_color=C["text_primary"]).pack(side="left")
        self._prov_status = ctk.CTkLabel(h, text="● Not configured",
                                          font=ctk.CTkFont(size=11),
                                          text_color=C["text_muted"])
        self._prov_status.pack(side="right")

        # Provider label + dropdown
        ctk.CTkLabel(box, text="Provider",
                     font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
                     text_color=C["text_secondary"],
                     ).pack(anchor="w", padx=14, pady=(4, 0))
        self._provider_var = ctk.StringVar(value="ollama")
        self._provider_dd = ctk.CTkComboBox(
            box, values=list(SUPPORTED_PROVIDERS.keys()),
            variable=self._provider_var,
            height=34, state="readonly",
            fg_color=C["bg_input"], border_color=C["border"],
            button_color=C["border"], button_hover_color=C["text_muted"],
            dropdown_fg_color=C["bg_card"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
            command=self._on_provider_change,
        )
        self._provider_dd.pack(fill="x", padx=14, pady=4)

        # Model label + dropdown
        ctk.CTkLabel(box, text="Model",
                     font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
                     text_color=C["text_secondary"],
                     ).pack(anchor="w", padx=14, pady=(6, 0))
        self._model_var = ctk.StringVar()
        self._model_dd = ctk.CTkComboBox(
            box, variable=self._model_var,
            height=34, state="readonly",
            fg_color=C["bg_input"], border_color=C["border"],
            button_color=C["border"], button_hover_color=C["text_muted"],
            dropdown_fg_color=C["bg_card"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
            command=self._on_model_change,
        )
        self._model_dd.pack(fill="x", padx=14, pady=4)

        # Local AI Status
        ctk.CTkLabel(box, text="Offline Engine",
                     font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
                     text_color=C["text_secondary"],
                     ).pack(anchor="w", padx=14, pady=(8, 0))
        self._local_status_lbl = ctk.CTkLabel(
            box, text="🟢 Running Locally (Zero API Keys)",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=C["success"],
            anchor="w",
        )
        self._local_status_lbl.pack(fill="x", padx=14, pady=4)

        # Buttons
        row = ctk.CTkFrame(box, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(8, 16))
        row.grid_columnconfigure(0, weight=1)

        ctk.CTkButton(
            row, text="💾  Set Active Model", height=34,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            fg_color=C["accent"], text_color="white",
            hover_color=C["accent_light"],
            corner_radius=10,
            command=self._save_key,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6))

        ctk.CTkButton(
            row, text="Test", width=65, height=34,
            font=ctk.CTkFont(family="Segoe UI", size=13),
            fg_color=C["bg_input"], text_color=C["text_primary"],
            border_width=1, border_color=C["border"],
            hover_color=C["bg_hover"],
            corner_radius=10,
            command=self._test_connection,
        ).grid(row=0, column=1)

    # ── Context sidebar ───────────────────────────────────
    def _build_context(self, parent):
        box = ctk.CTkFrame(parent, corner_radius=14,
                           fg_color=C["bg_card"],
                           border_width=1, border_color=C["border"])
        box.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 14))
        box.grid_rowconfigure(1, weight=1)
        box.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(box, text="🧠  Active Context",
                     font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"),
                     text_color=C["text_primary"],
                     ).grid(row=0, column=0, padx=14, pady=(14, 6), sticky="w")

        self._ctx_box = ctk.CTkTextbox(
            box, fg_color=C["bg_input"], text_color=C["text_muted"],
            font=ctk.CTkFont(family="Segoe UI", size=12), corner_radius=10,
            border_width=1, border_color=C["border"],
        )
        self._ctx_box.grid(row=1, column=0, sticky="nsew", padx=12, pady=4)
        self._ctx_box.insert("0.0", "New session started.\nReady for tasks.")
        self._ctx_box.configure(state="disabled")

        ctk.CTkButton(
            box, text="🧹  Clear Memory", height=32,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            fg_color="transparent", text_color=C["error"],
            border_width=1, border_color=C["error"],
            hover_color=C["bg_hover"],
            corner_radius=10,
            command=self._clear_memory,
        ).grid(row=2, column=0, padx=14, pady=(6, 14), sticky="ew")

    # ── Chat area ─────────────────────────────────────────
    def _build_chat(self, parent):
        self._chat = ctk.CTkScrollableFrame(
            parent, fg_color="transparent", corner_radius=0,
            scrollbar_button_color=C["border"],
            scrollbar_button_hover_color=C["accent"],
        )
        self._chat.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)
        self._chat.grid_columnconfigure(0, weight=1)

        # Welcome card
        self._add_card(
            "Welcome to ARIA",
            "I'm your **autonomous desktop agent**. I run 100% locally on your computer.\n\n"
            "**Try these commands:**\n"
            "- *Open Word and write a summary of quantum physics*\n"
            "- *Create an Excel report on top 5 tech companies*\n"
            "- *Open Notepad and draft a meeting agenda*\n\n"
            "Powered by local offline models (Zero API Keys required).",
            card_type="info", icon="◆"
        )

    # ── Inline log drawer ─────────────────────────────────
    def _build_log_drawer(self, parent):
        self._drawer = ctk.CTkFrame(parent, corner_radius=12, fg_color=C["bg_secondary"],
                                    border_width=1, border_color=C["border"])
        self._drawer.grid_columnconfigure(0, weight=1)
        self._drawer.grid_rowconfigure(1, weight=1)
        self._drawer_visible = False

        ctk.CTkLabel(self._drawer, text="📋  Real-Time Log",
                     font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
                     text_color=C["text_secondary"],
                     ).grid(row=0, column=0, padx=14, pady=(10, 4), sticky="w")

        self._drawer_log = ctk.CTkTextbox(
            self._drawer, height=150,
            font=ctk.CTkFont(family="Cascadia Code", size=11),
            fg_color=C["bg_input"], text_color=C["text_muted"],
            state="disabled", border_width=1, border_color=C["border"],
            corner_radius=8,
        )
        self._drawer_log.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))

    def _toggle_log_drawer(self):
        self._drawer_visible = not self._drawer_visible
        if self._drawer_visible:
            self._drawer.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 6))
            self._drawer_btn.configure(text="🙈  Hide Logs")
        else:
            self._drawer.grid_forget()
            self._drawer_btn.configure(text="🖥  Logs")

    # ── Input panel ───────────────────────────────────────
    def _build_input(self, parent):
        wrap = ctk.CTkFrame(parent, corner_radius=18,
                            fg_color=C["bg_secondary"],
                            border_width=1, border_color=C["border"])
        wrap.grid(row=2, column=0, sticky="ew", padx=20, pady=(0, 16))
        wrap.grid_columnconfigure(0, weight=1)

        # Entry row
        row = ctk.CTkFrame(wrap, fg_color="transparent")
        row.pack(fill="x", padx=8, pady=8)
        row.grid_columnconfigure(0, weight=1)

        self._entry = ctk.CTkEntry(
            row, placeholder_text="Ask ARIA to do something...",
            font=ctk.CTkFont(family="Segoe UI", size=15),
            height=52, fg_color=C["bg_input"],
            border_width=0, corner_radius=14,
            text_color=C["text_primary"],
            placeholder_text_color=C["text_muted"],
        )
        self._entry.grid(row=0, column=0, sticky="ew", padx=(8, 8))
        self._entry.bind("<Return>", self._on_submit)

        self._send_btn = ctk.CTkButton(
            row, text="Execute  ▶", width=125, height=52,
            font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"),
            fg_color=C["accent"], text_color="white",
            hover_color=C["accent_light"], corner_radius=14,
            command=self._on_submit,
        )
        self._send_btn.grid(row=0, column=1, padx=(0, 4))

        self._cancel_btn = ctk.CTkButton(
            row, text="⏹", width=52, height=52,
            font=ctk.CTkFont(size=18, weight="bold"),
            fg_color=C["bg_input"], text_color=C["error"],
            hover_color=C["bg_hover"], corner_radius=14,
            command=self._on_cancel,
            state="disabled",
        )
        self._cancel_btn.grid(row=0, column=2, padx=(0, 6))

        # Options row
        opts = ctk.CTkFrame(wrap, fg_color="transparent")
        opts.pack(fill="x", padx=20, pady=(0, 10))

        self._deep_mode = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(
            opts, text="  Deep Thinking Mode — better for complex multi-step tasks",
            variable=self._deep_mode,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            progress_color=C["accent"],
            button_color=C["text_secondary"],
            button_hover_color=C["accent_light"],
        ).pack(side="left")

    # ── Status bar ────────────────────────────────────────
    def _build_status_bar(self):
        bar = ctk.CTkFrame(self, height=34, corner_radius=0, fg_color=C["bg_secondary"],
                           border_width=0)
        bar.grid(row=2, column=0, columnspan=2, sticky="ew")
        bar.grid_columnconfigure(1, weight=1)

        # Accent bottom line
        accent_line = ctk.CTkFrame(bar, height=2, fg_color=C["accent"],
                                    corner_radius=0)
        accent_line.place(relx=0, rely=0, relwidth=1)

        self._status_lbl = ctk.CTkLabel(
            bar, text="●  Ready",
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            text_color=C["success"],
        )
        self._status_lbl.grid(row=0, column=0, padx=18, pady=8)

        self._progress = ctk.CTkProgressBar(bar, width=200, height=4,
                                             progress_color=C["accent"],
                                             fg_color=C["bg_input"],
                                             corner_radius=2)
        self._progress.grid(row=0, column=1, padx=16, sticky="w")
        self._progress.set(0)

        ctk.CTkLabel(
            bar, text=f"Workspace: {WORKSPACE_DIR}",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=C["text_muted"],
        ).grid(row=0, column=2, padx=18)

    # ══════════════════════════════════════════════════════
    # Settings logic
    # ══════════════════════════════════════════════════════

    def _load_saved_settings(self):
        self._refresh_model_dd()
        configured = get_configured_providers()
        if configured:
            self._provider_var.set(configured[0])
            self._on_provider_change(configured[0])

    def _on_provider_change(self, provider: str):
        self._refresh_model_dd()
        self._refresh_key_status()
        if provider == "ollama":
            self.router.set_preferred(provider, self._model_var.get())

    def _on_model_change(self, model: str):
        provider = self._provider_var.get()
        if provider == "ollama":
            self.router.set_preferred(provider, model)

    def _refresh_model_dd(self):
        p = self._provider_var.get()
        info = SUPPORTED_PROVIDERS.get(p, {})
        models = info.get("models", [])
        default = info.get("default_model", "")
        self._model_dd.configure(values=models)
        self._model_var.set(default)

    def _refresh_key_status(self):
        self._prov_status.configure(text="● Ollama (Local) active", text_color=C["success"])

    def _save_key(self):
        p = "ollama"
        m = self._model_var.get()
        save_model_preference(p, m)
        self.router.set_preferred(p, m)
        self._add_card("Configuration Saved",
                       f"Local model **{m}** is now active.",
                       card_type="success")

    def _test_connection(self):
        m = self._model_var.get()
        self._add_card("Testing…", f"Connecting to local `{m}`…", card_type="info")

        def run():
            r = self.router.generate("Say OK", "Reply with OK only.")
            if r.success:
                self.after(0, self._add_card, "Connection OK",
                           f"Model: `{r.model}`  ✓", "success")
            else:
                self.after(0, self._add_card, "Connection Failed", r.error or "Unknown error", "error")
        threading.Thread(target=run, daemon=True).start()

    # ══════════════════════════════════════════════════════
    # Chat / Card helpers
    # ══════════════════════════════════════════════════════

    def _add_user_bubble(self, text: str):
        bubble = UserBubble(self._chat, text)
        bubble.pack(fill="x", pady=4)
        self._scroll_bottom()

    def _add_card(self, title: str, body: str, card_type: str = "info",
                  icon: str = "", file_path: str = ""):
        if self._card_count >= _MAX_CARDS:
            widgets = self._chat.winfo_children()
            if len(widgets) > 5:
                widgets[0].destroy()
            else:
                self._card_count = 0

        card = AIResponseCard(
            self._chat, title, body,
            card_type=card_type, file_path=file_path,
            icon_override=icon,
        )
        card.pack(fill="x", pady=6, padx=8)
        self._card_count += 1
        self._scroll_bottom()
        return card

    def _add_execution_cards(self, result: ExecutionResult):
        ct = "success" if result.success else "error"

        lines = []
        for sr in result.step_results:
            sym = "✅" if sr.success else ("⏭️" if sr.skipped else "❌")
            dur = f"  `{sr.duration_ms}ms`" if sr.duration_ms else ""
            lines.append(f"- {sym} **{sr.description}**{dur}")
        body = "\n".join(lines) or "No steps recorded."

        self._add_card(result.summary, body, card_type=ct)

        for sr in result.step_results:
            if sr.success and sr.output:
                out = sr.output
                if "workspace" in out.lower() or ".docx" in out or ".xlsx" in out or ".pptx" in out or ".py" in out:
                    fp = self._extract_path(out)
                    if fp:
                        self._add_card("File Created", f"`{fp}`", card_type="info",
                                       icon="📄", file_path=fp)

    @staticmethod
    def _extract_path(text: str) -> str:
        import re
        m = re.search(r'[A-Za-z]:\\[^\s"\']+', text)
        if m:
            return m.group(0)
        return ""

    def _scroll_bottom(self):
        self.after(80, lambda: self._chat._parent_canvas.yview_moveto(1.0))

    # ══════════════════════════════════════════════════════
    # Execution flow
    # ══════════════════════════════════════════════════════

    def _on_submit(self, _event=None):
        cmd = self._entry.get().strip()
        if not cmd or self._is_executing:
            return
        self._entry.delete(0, "end")
        self._add_user_bubble(cmd)

        if not self.router.get_available_providers():
            self._add_card("Setup Required",
                           "Please ensure Ollama is running on your machine.",
                           card_type="warning")
            return

        self._task_queue.append(cmd)
        self._pump_queue()

    def _pump_queue(self):
        if self._is_executing or not self._task_queue:
            return
        cmd = self._task_queue.pop(0)
        self._set_executing(True)
        threading.Thread(target=self._run_command, args=(cmd,), daemon=True).start()

    def _on_cancel(self):
        if self._is_executing:
            self.executor.cancel()
            self._add_card("Cancellation Sent",
                           "Stopping after the current step completes…",
                           card_type="warning", icon="⏹")

    def _set_executing(self, on: bool):
        self._is_executing = on
        state = "disabled" if on else "normal"
        self._send_btn.configure(state=state)
        self._cancel_btn.configure(state="normal" if on else "disabled")
        self._entry.configure(state=state)

        if on:
            self._status_lbl.configure(text="●  Executing…", text_color=C["warning"])
            self._progress.set(0.1)
        else:
            self._status_lbl.configure(text="●  Ready", text_color=C["success"])
            self._progress.set(0)

    def _run_command(self, command: str):
        try:
            mode = "planning" if self._deep_mode.get() else "fast"
            ctx  = self.memory.get_context_string()

            self.after(0, self._status_lbl.configure, {"text": "🧠  Analysing…"})

            plan = self.brain.interpret_and_plan(command, mode=mode, context=ctx)

            if not plan.success:
                self.after(0, self._add_card, "Planning Failed", plan.error or "", "error")
                return

            if plan.needs_clarification:
                self.after(0, self._add_card, "Clarification Needed",
                           plan.clarification_question, "warning", "❓")
                self.memory.add_interaction(command, plan.clarification_question)
                self._update_ctx()
                return

            if plan.direct_response:
                self.after(0, self._add_card, "Response", plan.direct_response, "info", "🤖")
                self.memory.add_interaction(command, plan.direct_response)
                self._update_ctx()
                return

            def _status_cb(n, total, emoji, desc):
                try:
                    prog = min(0.15 + 0.85 * n / total, 1.0)
                    self.after(0, self._progress.set, prog)
                    self.after(0, self._status_lbl.configure,
                               {"text": f"⚙️  Step {n}/{total}"})
                except Exception:
                    pass

            result = self.executor.execute_plan(plan, status_callback=_status_cb)

            self.after(0, self._log_popup_btn.configure, {"state": "normal"})

            self.after(0, self._add_execution_cards, result)
            self.history.add(command=command, result=result.summary,
                             status="success" if result.success else "failed")
            self.memory.add_interaction(command, result.summary)
            self._update_ctx()

        except Exception as e:
            self.after(0, self._add_card, "Fatal Error", f"`{str(e)}`", "error")
            logger.error(f"Crash in execute thread: {e}", "SYSTEM")
        finally:
            self.after(0, self._set_executing, False)
            self.after(200, self._pump_queue)

    # ══════════════════════════════════════════════════════
    # Execution Log popup
    # ══════════════════════════════════════════════════════

    def _open_execution_log(self):
        ExecutionLogViewer(self, self.executor)

    # ══════════════════════════════════════════════════════
    # CPU Monitor
    # ══════════════════════════════════════════════════════

    def _start_cpu_monitor(self):
        def _monitor():
            try:
                import psutil
            except ImportError:
                return
            psutil.cpu_percent(interval=1)
            while True:
                try:
                    cpu = psutil.cpu_percent(interval=3)
                    if cpu >= _CPU_ALERT_THRESHOLD:
                        now = time.time()
                        if now - self._cpu_last_alert > _CPU_SUPPRESS_SECONDS:
                            self._cpu_last_alert = now
                            self.after(0, self._add_card,
                                       "High CPU Alert",
                                       f"CPU usage is **{cpu:.0f}%** — consider closing unused applications.",
                                       "warning", "🌡️")
                except Exception:
                    pass
                time.sleep(12)
        threading.Thread(target=_monitor, daemon=True).start()

    # ══════════════════════════════════════════════════════
    # Helpers
    # ══════════════════════════════════════════════════════

    def _update_ctx(self):
        def _do():
            self._ctx_box.configure(state="normal")
            self._ctx_box.delete("0.0", "end")
            ctx = self.memory.get_context_string() or "Session started."
            self._ctx_box.insert("0.0", ctx[-800:])
            self._ctx_box.configure(state="disabled")
        self.after(0, _do)

    def _clear_memory(self):
        self.memory.clear()
        self._update_ctx()
        self._add_card("Memory Cleared", "Context reset. **Fresh session started.**", card_type="info")

    # ── Logger connection ─────────────────────────────────
    def _connect_logger(self):
        logger.add_callback(self._on_log_entry)

    def _on_log_entry(self, entry: dict):
        def _do():
            self._drawer_log.configure(state="normal")
            lvl = entry.get("level", "")
            prefix = {"ERROR": "!! ", "WARNING": "** "}.get(lvl, "   ")
            line = f"{prefix}[{entry['timestamp']}] [{entry['category']}] {entry['message']}\n"
            self._drawer_log.insert("end", line)
            self._drawer_log.configure(state="disabled")
            self._drawer_log.see("end")
        self.after(0, _do)

    # ── HITL ─────────────────────────────────────────────
    def _hitl_ask_permission(self, title: str, message: str) -> bool:
        result = {"v": False}
        ev = threading.Event()
        def show():
            result["v"] = HITLDialog.ask_permission(self, title, message)
            ev.set()
        self.after(0, show)
        ev.wait()
        return result["v"]

    def _hitl_ask_input(self, title: str, message: str):
        result = {"v": None}
        ev = threading.Event()
        def show():
            result["v"] = HITLDialog.ask_input(self, title, message)
            ev.set()
        self.after(0, show)
        ev.wait()
        return result["v"]

    def _hitl_show_info(self, title: str, message: str):
        self.after(0, HITLDialog.show_info, self, title, message)
