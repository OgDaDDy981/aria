"""
ARIA — Math/LaTeX Renderer
Renders LaTeX expressions as images embedded in the chat textbox.
Uses matplotlib mathtext — no full LaTeX install needed.
"""

import re
import io
from typing import Optional

# Deferred imports for startup speed
_matplotlib_available = None


def _check_matplotlib() -> bool:
    global _matplotlib_available
    if _matplotlib_available is None:
        try:
            import matplotlib
            matplotlib.use("Agg")  # Non-interactive backend
            import matplotlib.pyplot as plt
            import matplotlib.mathtext as mathtext
            from PIL import Image
            _matplotlib_available = True
        except ImportError:
            _matplotlib_available = False
    return _matplotlib_available


def render_latex_to_image(latex_expr: str, fontsize: int = 14, dpi: int = 120,
                           bg_color: str = "#1e1e2e", text_color: str = "#cdd6f4") -> Optional[object]:
    """
    Render a LaTeX expression to a PIL Image using matplotlib mathtext.
    Returns a PIL Image, or None on failure.
    """
    if not _check_matplotlib():
        return None

    try:
        import matplotlib.pyplot as plt
        from matplotlib import rcParams
        from PIL import Image

        # Convert hex color to RGB 0-1 range
        def hex_to_rgb(h):
            h = h.lstrip("#")
            return tuple(int(h[i:i+2], 16) / 255.0 for i in (0, 2, 4))

        bg_rgb = hex_to_rgb(bg_color)
        fg_rgb = hex_to_rgb(text_color)

        # Wrap with $...$ if not already wrapped
        expr = latex_expr.strip()
        if not expr.startswith("$"):
            expr = f"${expr}$"

        fig, ax = plt.subplots(figsize=(0.01, 0.01))
        fig.patch.set_facecolor(bg_rgb)
        ax.set_axis_off()

        text_obj = ax.text(
            0.5, 0.5, expr,
            fontsize=fontsize,
            ha="center", va="center",
            color=fg_rgb,
            transform=ax.transAxes,
        )

        # Measure bounding box
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        bbox = text_obj.get_window_extent(renderer=renderer)
        width = max(int(bbox.width) + 20, 40)
        height = max(int(bbox.height) + 10, 20)

        plt.close(fig)

        # Re-render at correct size
        fig2, ax2 = plt.subplots(figsize=(width / dpi, height / dpi), dpi=dpi)
        fig2.patch.set_facecolor(bg_rgb)
        ax2.set_axis_off()
        ax2.text(
            0.5, 0.5, expr,
            fontsize=fontsize,
            ha="center", va="center",
            color=fg_rgb,
            transform=ax2.transAxes,
        )

        buf = io.BytesIO()
        fig2.savefig(buf, format="png", dpi=dpi,
                     facecolor=bg_rgb, bbox_inches="tight", pad_inches=0.05)
        plt.close(fig2)
        buf.seek(0)
        img = Image.open(buf).copy()
        buf.close()
        return img

    except Exception:
        return None


# Regex patterns to find LaTeX/math in text
# Matches $$...$$ (display math), $...$ (inline math)
DISPLAY_MATH_RE = re.compile(r'\$\$(.+?)\$\$', re.DOTALL)
INLINE_MATH_RE  = re.compile(r'\$(.+?)\$', re.DOTALL)


def split_message_with_math(text: str) -> list:
    """
    Split a message into alternating plain-text and math segments.
    Returns list of dicts: {"type": "text"|"math"|"display_math", "content": str}
    """
    segments = []
    pos = 0

    # Combined pattern: 
    # 1: $$...$$ 
    # 2: \[...\] 
    # 3: $...$ 
    # 4: \(...\)
    pattern = r'\$\$(.+?)\$\$|\\\[(.*?)\\\]|\$([^$\n]+?)\$|\\\((.*?)\\\)'
    combined = re.compile(pattern, re.DOTALL)

    for match in combined.finditer(text):
        start, end = match.start(), match.end()

        # Text before this math block
        if pos < start:
            segments.append({"type": "text", "content": text[pos:start]})

        if match.group(1) is not None:
            segments.append({"type": "display_math", "content": match.group(1).strip()})
        elif match.group(2) is not None:
            segments.append({"type": "display_math", "content": match.group(2).strip()})
        elif match.group(3) is not None:
            segments.append({"type": "math", "content": match.group(3).strip()})
        elif match.group(4) is not None:
            segments.append({"type": "math", "content": match.group(4).strip()})

        pos = end

    # Remaining text
    if pos < len(text):
        segments.append({"type": "text", "content": text[pos:]})

    return segments if segments else [{"type": "text", "content": text}]
