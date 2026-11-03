"""
ARIA — Entry Point
Sets process to HIGH priority before launching the UI for best performance.
"""

import sys
import os
from pathlib import Path

# ── High-priority process (Windows) ──────────────────────────────────────────
def _set_high_priority():
    """Set this process to HIGH priority in the Windows scheduler."""
    try:
        import psutil, ctypes
        proc = psutil.Process(os.getpid())
        proc.nice(psutil.HIGH_PRIORITY_CLASS)          # Windows HIGH_PRIORITY_CLASS
        print("[ARIA] ✅ Process priority set to HIGH")
    except Exception as e:
        print(f"[ARIA] ℹ️  Could not set high priority: {e}")

_set_high_priority()

import threading
import webbrowser

def launch_browser():
    # Wait a second for the server to start, then open the browser
    import time
    time.sleep(1.5)
    webbrowser.open("http://127.0.0.1:5000/")

if __name__ == "__main__":
    from server import start_server
    print("[ARIA] Starting Local Web Server...")
    
    # Start browser opener thread
    threading.Thread(target=launch_browser, daemon=True).start()
    
    # Start Flask app (blocks main thread)
    start_server()
