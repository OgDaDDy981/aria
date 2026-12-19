"""
ARIA — Elegant Non-Activating Floating Desktop Control Pill & Approval Card (Windows 11).
Provides calm, minimal, matte dark frosted feedback anchored near the target application
without stealing keyboard focus (`WS_EX_NOACTIVATE`), moving the user's cursor, drawing
cheap screen borders, or playing sound beeps.
"""

from __future__ import annotations

import ctypes
import os
import queue
import threading
from typing import Any, Callable, Optional


_GWL_EXSTYLE = -20
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010
_HWND_TOPMOST = -1


def _apply_noactivate(hwnd: int) -> None:
    if os.name != "nt" or not hwnd:
        return
    try:
        u32 = ctypes.windll.user32
        ex = int(u32.GetWindowLongW(hwnd, _GWL_EXSTYLE))
        u32.SetWindowLongW(hwnd, _GWL_EXSTYLE, ex | _WS_EX_TOPMOST | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE)
        u32.SetWindowPos(hwnd, _HWND_TOPMOST, 0, 0, 0, 0, _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE)
    except Exception:
        pass


class DesktopControlHUD:
    """
    Single lazy-started tkinter daemon thread managing a minimal, non-activating
    status capsule and in-context approval popup for native desktop automation.
    """

    def __init__(self) -> None:
        self._q: "queue.Queue[tuple[str, dict[str, Any]]]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._started = False
        self._stopped = False

    def _ensure_started(self) -> bool:
        if os.name != "nt" or os.environ.get("ARIA_DISABLE_NATIVE_HUD") == "1":
            return False
        with self._lock:
            if self._stopped:
                return False
            if self._started and self._thread and self._thread.is_alive():
                return True
            try:
                import tkinter  # noqa: F401
            except Exception:
                return False
            self._started = True
            self._thread = threading.Thread(target=self._run_loop, name="aria-desktop-hud", daemon=True)
            self._thread.start()
            return True

    def show_status(
        self,
        text: str,
        *,
        mode_label: str = "UIA",
        target_rect: Optional[tuple[int, int, int, int]] = None,
        on_stop: Optional[Callable[[], None]] = None,
    ) -> None:
        if not self._ensure_started():
            return
        self._q.put(("status", {
            "text": str(text or "Working…")[:64],
            "mode_label": str(mode_label or "UIA")[:20],
            "rect": target_rect,
            "on_stop": on_stop,
        }))

    def hide_status(self) -> None:
        if not self._started:
            return
        self._q.put(("hide", {}))

    def show_permission(
        self,
        req_id: str,
        title: str,
        message: str,
        risk_level: str,
        on_resolve: Callable[[bool], None],
        *,
        target_rect: Optional[tuple[int, int, int, int]] = None,
    ) -> bool:
        if not self._ensure_started():
            return False
        clean_msg = str(message or "").split("\n\nParameters:")[0].strip()[:220]
        self._q.put(("perm", {
            "id": str(req_id),
            "title": str(title or "Approval Required")[:70],
            "message": clean_msg,
            "risk": str(risk_level or "medium"),
            "on_resolve": on_resolve,
            "rect": target_rect,
        }))
        return True

    def dismiss_permission(self, req_id: str = "") -> None:
        if not self._started:
            return
        self._q.put(("dismiss_perm", {"id": str(req_id or "")}))

    def shutdown(self) -> None:
        with self._lock:
            self._stopped = True
            if not self._started:
                return
        self._q.put(("quit", {}))
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _run_loop(self) -> None:
        import tkinter as tk

        try:
            root = tk.Tk()
            root.withdraw()
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            try:
                root.attributes("-alpha", 0.94)
            except Exception:
                pass
            bg_main = "#10131a"
            bg_border = "#283042"
            fg_main = "#f3f5f8"
            fg_muted = "#9aa6b8"
            root.configure(bg=bg_border)

            frame = tk.Frame(root, bg=bg_main, padx=14, pady=9)
            frame.pack(padx=1, pady=1, fill="both", expand=True)

            # Status row
            row = tk.Frame(frame, bg=bg_main)
            row.pack(fill="x")
            dot = tk.Canvas(row, width=10, height=10, bg=bg_main, highlightthickness=0)
            dot_id = dot.create_oval(2, 2, 8, 8, fill="#93c5fd", outline="")
            dot.pack(side="left", padx=(0, 7))
            status_lbl = tk.Label(row, text="ARIA · Ready", bg=bg_main, fg=fg_main, font=("Segoe UI", 9, "bold"))
            status_lbl.pack(side="left")
            stop_cb: dict[str, Optional[Callable[[], None]]] = {"fn": None}
            stop_btn = tk.Label(row, text="Stop", bg=bg_main, fg=fg_muted, font=("Segoe UI", 8), cursor="hand2", padx=6)
            stop_btn.bind("<Button-1>", lambda _e: stop_cb["fn"]() if stop_cb["fn"] else None)
            stop_btn.pack(side="right", padx=(12, 0))

            # Permission expansion frame (hidden until ASK)
            perm_box = tk.Frame(frame, bg=bg_main, pady=6)
            perm_title = tk.Label(perm_box, text="", bg=bg_main, fg=fg_main, font=("Segoe UI", 10, "bold"), anchor="w", justify="left")
            perm_title.pack(fill="x")
            perm_msg = tk.Label(perm_box, text="", bg=bg_main, fg=fg_muted, font=("Segoe UI", 9), wraplength=340, anchor="w", justify="left")
            perm_msg.pack(fill="x", pady=(4, 10))
            btn_row = tk.Frame(perm_box, bg=bg_main)
            btn_row.pack(fill="x")

            perm_state: dict[str, Any] = {"id": "", "cb": None}

            def _resolve(approved: bool) -> None:
                cb = perm_state.get("cb")
                perm_state["id"] = ""
                perm_state["cb"] = None
                perm_box.pack_forget()
                root.update_idletasks()
                if cb:
                    try:
                        cb(approved)
                    except Exception:
                        pass
                status_lbl.config(text="ARIA · Continuing…")
                dot.itemconfig(dot_id, fill="#93c5fd")

            deny_btn = tk.Button(
                btn_row, text="Deny", command=lambda: _resolve(False),
                bg="#1a2030", fg=fg_main, activebackground="#252e42", activeforeground="#fff",
                relief="flat", bd=0, padx=12, pady=4, font=("Segoe UI", 9), cursor="hand2",
            )
            allow_btn = tk.Button(
                btn_row, text="Allow", command=lambda: _resolve(True),
                bg="#f4f5f8", fg="#0f172a", activebackground="#e2e8f0", activeforeground="#0f172a",
                relief="flat", bd=0, padx=14, pady=4, font=("Segoe UI", 9, "bold"), cursor="hand2",
            )
            allow_btn.pack(side="right", padx=(6, 0))
            deny_btn.pack(side="right")

            def _place(rect: Optional[tuple[int, int, int, int]]) -> None:
                root.update_idletasks()
                w = max(240, root.winfo_reqwidth())
                h = max(36, root.winfo_reqheight())
                if rect and len(rect) == 4 and (rect[2] - rect[0]) > 120:
                    cx = (int(rect[0]) + int(rect[2])) // 2
                    x = max(12, cx - w // 2)
                    y = max(12, int(rect[1]) + 16)
                else:
                    sw = root.winfo_screenwidth()
                    x = max(12, (sw - w) // 2)
                    y = 18
                root.geometry(f"{w}x{h}+{x}+{y}")

            def _show_noactivate(rect: Optional[tuple[int, int, int, int]]) -> None:
                _place(rect)
                root.deiconify()
                root.update_idletasks()
                try:
                    hwnd = int(ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id())
                    _apply_noactivate(hwnd)
                except Exception:
                    pass

            def _poll() -> None:
                try:
                    while True:
                        cmd, data = self._q.get_nowait()
                        if cmd == "quit":
                            root.destroy()
                            return
                        if cmd == "hide":
                            if not perm_state["id"]:
                                root.withdraw()
                        elif cmd == "status":
                            status_lbl.config(text=f"ARIA · {data['mode_label']} · {data['text']}")
                            stop_cb["fn"] = data.get("on_stop")
                            dot.itemconfig(dot_id, fill="#93c5fd")
                            _show_noactivate(data.get("rect"))
                        elif cmd == "perm":
                            perm_state["id"] = data["id"]
                            perm_state["cb"] = data["on_resolve"]
                            dot.itemconfig(dot_id, fill="#e2e8f0")
                            status_lbl.config(text="ARIA · Confirmation needed")
                            perm_title.config(text=data["title"])
                            perm_msg.config(text=data["message"])
                            allow_btn.config(bg="#f4f5f8" if data["risk"] != "high" else "#fecdd3")
                            perm_box.pack(fill="x", pady=(6, 0))
                            _show_noactivate(data.get("rect"))
                        elif cmd == "dismiss_perm":
                            if not data["id"] or perm_state["id"] == data["id"]:
                                perm_state["id"] = ""
                                perm_state["cb"] = None
                                perm_box.pack_forget()
                                root.withdraw()
                except queue.Empty:
                    pass
                root.after(80, _poll)

            root.after(80, _poll)
            root.mainloop()
        except Exception:
            pass


desktop_hud = DesktopControlHUD()
