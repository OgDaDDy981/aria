import tkinter as tk
import ctypes
import sys
import time

def main():
    target_title = sys.argv[1] if len(sys.argv) > 1 else ""
    parent_pid = int(sys.argv[2]) if len(sys.argv) > 2 else None
    
    root = tk.Tk()
    root.overrideredirect(True)
    
    TRANSPARENT_COLOR = '#010203'
    root.attributes("-transparentcolor", TRANSPARENT_COLOR)
    root.attributes("-topmost", True)
    root.configure(bg=TRANSPARENT_COLOR)
    
    # We will dynamically resize the canvas
    canvas = tk.Canvas(root, bg=TRANSPARENT_COLOR, highlightthickness=0)
    canvas.pack(fill=tk.BOTH, expand=True)
    
    # Make click-through immediately
    root.update_idletasks()
    try:
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        WS_EX_TRANSPARENT = 0x00000020
        
        style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED | WS_EX_TRANSPARENT)
    except Exception as e:
        print(f"Failed to set click-through style: {e}")

    # Track if we've ever successfully locked onto the window
    root.found_once = False

    def update_position():
        if parent_pid is not None:
            try:
                import psutil
                if not psutil.pid_exists(parent_pid):
                    print("Parent process died. Exiting overlay.")
                    root.destroy()
                    return
            except ImportError:
                pass
                
        try:
            import pygetwindow as gw
            
            x, y, w, h = 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()
            
            if target_title:
                found_now = False
                # Find matching window
                for win in gw.getAllWindows():
                    if target_title.lower() in win.title.lower() and win.visible and win.title != "":
                        x, y = win.left, win.top
                        w, h = win.width, win.height
                        found_now = True
                        break
                
                if found_now:
                    root.found_once = True
                elif root.found_once:
                    # The window was found previously but is now gone (closed)
                    print("Target window closed. Exiting overlay.")
                    root.destroy()
                    return
            
            # Ensure safe bounds
            if w <= 0 or h <= 0:
                w, h = root.winfo_screenwidth(), root.winfo_screenheight()
                
            root.geometry(f"{w}x{h}+{x}+{y}")
            
            # Redraw
            canvas.delete("all")
            canvas.create_rectangle(0, 0, w-1, h-1, outline="#FF00FF", width=12)
            canvas.create_rectangle(12, 12, w-13, h-13, outline="#00FFFF", width=4)
            
            # Badge
            badge_text = "⚠️ ARIA AGENT ACTIVE ⚠️"
            canvas.create_rectangle((w//2)-200, 0, (w//2)+200, 40, fill="black", outline="#FF00FF", width=2)
            canvas.create_text(w//2, 20, text=badge_text, fill="#00FFFF", font=("Segoe UI", 14, "bold"))
            
        except Exception:
            pass
            
        root.after(500, update_position) # Update 2 times a second

    update_position()
    root.mainloop()

if __name__ == "__main__":
    main()
