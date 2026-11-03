"""
ARIA — HITL Dialog
Human-in-the-Loop popup dialogs for permission requests, input gathering, and info display.
"""

import customtkinter as ctk
from typing import Optional


class HITLDialog:
    """Creates popup dialogs for Human-in-the-Loop interactions."""

    @staticmethod
    def ask_permission(parent, title: str, message: str) -> bool:
        """Show a Yes/No permission dialog. Returns True if user approves."""
        dialog = ctk.CTkToplevel(parent)
        dialog.title(f"🤖 ARIA — {title}")
        dialog.geometry("500x250")
        dialog.resizable(False, False)
        dialog.transient(parent)
        dialog.grab_set()

        # Center on parent
        dialog.update_idletasks()
        x = parent.winfo_x() + (parent.winfo_width() - 500) // 2
        y = parent.winfo_y() + (parent.winfo_height() - 250) // 2
        dialog.geometry(f"+{x}+{y}")

        result = {"value": False}

        # Icon/Title
        title_label = ctk.CTkLabel(
            dialog, text=f"⚠️ {title}",
            font=ctk.CTkFont(size=16, weight="bold"),
        )
        title_label.pack(pady=(20, 10), padx=20)

        # Message
        msg_label = ctk.CTkLabel(
            dialog, text=message,
            font=ctk.CTkFont(size=13),
            wraplength=450,
            justify="left",
        )
        msg_label.pack(pady=10, padx=20)

        # Buttons
        btn_frame = ctk.CTkFrame(dialog, fg_color="transparent")
        btn_frame.pack(pady=20)

        def on_yes():
            result["value"] = True
            dialog.destroy()

        def on_no():
            result["value"] = False
            dialog.destroy()

        ctk.CTkButton(
            btn_frame, text="✅ Yes, Proceed", command=on_yes,
            fg_color="#2ea043", hover_color="#3fb950",
            width=150, height=40,
        ).pack(side="left", padx=10)

        ctk.CTkButton(
            btn_frame, text="❌ No, Skip", command=on_no,
            fg_color="#da3633", hover_color="#f85149",
            width=150, height=40,
        ).pack(side="left", padx=10)

        dialog.wait_window()
        return result["value"]

    @staticmethod
    def ask_input(parent, title: str, message: str, input_label: str = "Your input:") -> Optional[str]:
        """Show an input dialog. Returns the user's input or None if cancelled."""
        dialog = ctk.CTkToplevel(parent)
        dialog.title(f"🤖 ARIA — {title}")
        dialog.geometry("500x300")
        dialog.resizable(False, False)
        dialog.transient(parent)
        dialog.grab_set()

        dialog.update_idletasks()
        x = parent.winfo_x() + (parent.winfo_width() - 500) // 2
        y = parent.winfo_y() + (parent.winfo_height() - 300) // 2
        dialog.geometry(f"+{x}+{y}")

        result = {"value": None}

        # Title
        ctk.CTkLabel(
            dialog, text=f"💬 {title}",
            font=ctk.CTkFont(size=16, weight="bold"),
        ).pack(pady=(20, 10), padx=20)

        # Message
        ctk.CTkLabel(
            dialog, text=message,
            font=ctk.CTkFont(size=13),
            wraplength=450,
            justify="left",
        ).pack(pady=5, padx=20)

        # Input
        ctk.CTkLabel(
            dialog, text=input_label,
            font=ctk.CTkFont(size=12),
        ).pack(pady=(10, 5), padx=20, anchor="w")

        input_entry = ctk.CTkEntry(dialog, width=440, height=35)
        input_entry.pack(padx=20)
        input_entry.focus()

        # Buttons
        btn_frame = ctk.CTkFrame(dialog, fg_color="transparent")
        btn_frame.pack(pady=20)

        def on_submit():
            result["value"] = input_entry.get()
            dialog.destroy()

        def on_cancel():
            result["value"] = None
            dialog.destroy()

        input_entry.bind("<Return>", lambda e: on_submit())

        ctk.CTkButton(
            btn_frame, text="Submit", command=on_submit,
            fg_color="#2ea043", hover_color="#3fb950",
            width=150, height=40,
        ).pack(side="left", padx=10)

        ctk.CTkButton(
            btn_frame, text="Cancel", command=on_cancel,
            fg_color="#6e7681", hover_color="#8b949e",
            width=150, height=40,
        ).pack(side="left", padx=10)

        dialog.wait_window()
        return result["value"]

    @staticmethod
    def show_info(parent, title: str, message: str):
        """Show an informational dialog."""
        dialog = ctk.CTkToplevel(parent)
        dialog.title(f"🤖 ARIA — {title}")
        dialog.geometry("450x200")
        dialog.resizable(False, False)
        dialog.transient(parent)
        dialog.grab_set()

        dialog.update_idletasks()
        x = parent.winfo_x() + (parent.winfo_width() - 450) // 2
        y = parent.winfo_y() + (parent.winfo_height() - 200) // 2
        dialog.geometry(f"+{x}+{y}")

        ctk.CTkLabel(
            dialog, text=f"ℹ️ {title}",
            font=ctk.CTkFont(size=16, weight="bold"),
        ).pack(pady=(20, 10), padx=20)

        ctk.CTkLabel(
            dialog, text=message,
            font=ctk.CTkFont(size=13),
            wraplength=400,
            justify="left",
        ).pack(pady=10, padx=20)

        ctk.CTkButton(
            dialog, text="OK", command=dialog.destroy,
            width=120, height=35,
        ).pack(pady=15)

        dialog.wait_window()
