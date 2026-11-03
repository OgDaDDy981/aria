"""
ARIA — Execution Log Viewer
A dedicated popup window showing full step-by-step execution logs
with colour-coded levels and copy/export buttons.
"""

import customtkinter as ctk
import time
import os
from pathlib import Path


# Level colours (match ARIA theme)
_LEVEL_COLORS = {
    "INFO":    "#a6adc8",
    "SUCCESS": "#a6e3a1",
    "WARNING": "#f9e2af",
    "ERROR":   "#f38ba8",
}
_LEVEL_PREFIX = {
    "INFO":    "  ℹ",
    "SUCCESS": "  ✅",
    "WARNING": "  ⚠",
    "ERROR":   "  ❌",
}
_BG         = "#11111b"
_BG2        = "#181825"
_CARD       = "#313244"
_BORDER     = "#45475a"
_ACCENT     = "#89b4fa"
_TEXT       = "#cdd6f4"
_MUTED      = "#7f849c"


class ExecutionLogViewer(ctk.CTkToplevel):
    """
    Opens a floating window showing the full execution log of the last run task.
    Call  ExecutionLogViewer(parent, executor)  any time after a task runs.
    """

    def __init__(self, parent, executor):
        super().__init__(parent)
        self.title("ARIA — Execution Log")
        self.geometry("800x540")
        self.minsize(640, 400)
        self.configure(fg_color=_BG)
        self.transient(parent)

        # Centre on parent
        self.update_idletasks()
        px, py = parent.winfo_x(), parent.winfo_y()
        pw, ph = parent.winfo_width(), parent.winfo_height()
        x = px + (pw - 800) // 2
        y = py + (ph - 540) // 2
        self.geometry(f"+{x}+{y}")

        self._executor = executor
        self._build()
        self._populate()

    # ─── Build UI ─────────────────────────────────────────

    def _build(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # ── Header
        hdr = ctk.CTkFrame(self, fg_color=_BG2, corner_radius=0)
        hdr.grid(row=0, column=0, sticky="ew")
        hdr.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            hdr, text="📋  Execution Log",
            font=ctk.CTkFont(size=16, weight="bold"), text_color=_TEXT
        ).grid(row=0, column=0, padx=20, pady=12, sticky="w")

        self._task_label = ctk.CTkLabel(
            hdr, text="", font=ctk.CTkFont(size=12), text_color=_MUTED
        )
        self._task_label.grid(row=0, column=1, padx=10, pady=12, sticky="w")

        btn_frame = ctk.CTkFrame(hdr, fg_color="transparent")
        btn_frame.grid(row=0, column=2, padx=15, pady=8, sticky="e")

        ctk.CTkButton(
            btn_frame, text="📋 Copy All", width=90, height=30,
            font=ctk.CTkFont(size=12),
            fg_color="transparent", text_color=_ACCENT,
            border_width=1, border_color=_ACCENT,
            hover_color=_CARD,
            command=self._copy_all
        ).pack(side="left", padx=5)

        ctk.CTkButton(
            btn_frame, text="💾 Export", width=80, height=30,
            font=ctk.CTkFont(size=12),
            fg_color="transparent", text_color=_ACCENT,
            border_width=1, border_color=_ACCENT,
            hover_color=_CARD,
            command=self._export_log
        ).pack(side="left", padx=5)

        ctk.CTkButton(
            btn_frame, text="✕  Close", width=80, height=30,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color="#f38ba8", text_color=_BG,
            hover_color="#f5a0b5",
            command=self.destroy
        ).pack(side="left", padx=5)

        # ── Log TextBox
        self._log_box = ctk.CTkTextbox(
            self,
            fg_color=_BG2,
            text_color=_TEXT,
            font=ctk.CTkFont(family="Consolas", size=13),
            border_width=1, border_color=_BORDER,
            corner_radius=0,
            wrap="word",
        )
        self._log_box.grid(row=1, column=0, sticky="nsew", padx=0, pady=0)

        # Tag colours — CTkTextbox uses the underlying tk.Text for tags
        tb = self._log_box._textbox
        for level, color in _LEVEL_COLORS.items():
            tb.tag_configure(level, foreground=color)
        tb.tag_configure("DETAIL",  foreground=_MUTED, font=("Consolas", 11))
        tb.tag_configure("DIVIDER", foreground=_BORDER)
        tb.tag_configure("CMD",     foreground=_ACCENT, font=("Consolas", 13, "bold"))

        # ── Footer
        ftr = ctk.CTkFrame(self, fg_color=_BG2, corner_radius=0, height=32)
        ftr.grid(row=2, column=0, sticky="ew")

        self._status_label = ctk.CTkLabel(
            ftr, text="", font=ctk.CTkFont(size=11), text_color=_MUTED
        )
        self._status_label.pack(side="left", padx=15, pady=5)

        self._refresh_btn = ctk.CTkButton(
            ftr, text="🔄 Refresh", height=24, width=80,
            font=ctk.CTkFont(size=11),
            fg_color="transparent", text_color=_MUTED,
            hover_color=_CARD,
            command=self._populate
        )
        self._refresh_btn.pack(side="right", padx=10, pady=4)

    # ─── Populate ─────────────────────────────────────────

    def _populate(self):
        """Fill the log box with entries from executor.last_log."""
        self._log_box.configure(state="normal")
        tb = self._log_box._textbox
        tb.delete("1.0", "end")

        log = self._executor.last_log if self._executor else None

        if not log:
            tb.insert("end", "  No execution log available yet.\n  Run a task first.\n", "DETAIL")
            self._log_box.configure(state="disabled")
            return

        # Task header
        self._task_label.configure(text=f"Task: {log.command[:80]}")
        tb.insert("end", f"  Task: {log.command}\n", "CMD")
        tb.insert("end", "─" * 80 + "\n", "DIVIDER")

        entries = log.get_all()
        for entry in entries:
            prefix  = _LEVEL_PREFIX.get(entry["level"], "  •")
            tag     = entry["level"]
            ts      = entry.get("time", "")
            msg     = entry.get("message", "")
            detail  = entry.get("detail", "")

            # Main line
            tb.insert("end", f"{prefix}  [{ts}]  {msg}\n", tag)

            # Detail (smaller, muted) if present
            if detail:
                detail_text = detail.replace("\n", "  \n         ")
                tb.insert("end", f"         {detail_text}\n", "DETAIL")

        tb.insert("end", "─" * 80 + "\n", "DIVIDER")
        tb.insert("end", f"  {len(entries)} log entries\n", "DETAIL")
        self._log_box.configure(state="disabled")
        self._log_box.see("end")

        total = len(entries)
        errors = sum(1 for e in entries if e["level"] == "ERROR")
        warnings = sum(1 for e in entries if e["level"] == "WARNING")
        self._status_label.configure(
            text=f"{total} entries  |  {errors} errors  |  {warnings} warnings"
        )

    # ─── Actions ─────────────────────────────────────────

    def _copy_all(self):
        """Copy the full log text to clipboard."""
        content = self._log_box._textbox.get("1.0", "end")
        self.clipboard_clear()
        self.clipboard_append(content)

    def _export_log(self):
        """Save the log to a file in ARIA workspace."""
        from config import LOGS_DIR
        ts = time.strftime("%Y%m%d_%H%M%S")
        out_path = LOGS_DIR / f"exec_log_{ts}.txt"
        try:
            content = self._log_box._textbox.get("1.0", "end")
            out_path.write_text(content, encoding="utf-8")
            self._status_label.configure(text=f"✅ Exported to {out_path.name}")
            # Open in Notepad
            try:
                os.startfile(str(out_path))
            except Exception:
                pass
        except Exception as e:
            self._status_label.configure(text=f"❌ Export failed: {e}")
