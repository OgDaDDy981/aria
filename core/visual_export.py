"""
ARIA — Offline PIL Visual Component Rasterizer (v1.0)
Deterministically renders validated Canvas components (charts, math graphs,
flowcharts, educational/tree/block diagrams, and math widgets) into high-DPI PNG
images for export and Word/PDF/PPTX artifact embedding with zero external CDNs.
"""

from __future__ import annotations

import math
import uuid
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from config import SCREENSHOT_TEMP_DIR
from core.canvas_schema import compute_fourier_series, sample_math_graph


def _load_font(size: int, bold: bool = False) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    candidates = (
        ["segoeuib.ttf", "arialbd.ttf", "calibrib.ttf", "consolab.ttf"]
        if bold
        else ["segoeui.ttf", "arial.ttf", "calibri.ttf", "consola.ttf"]
    )
    for name in candidates:
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return ImageFont.load_default()


_MATH_GLYPH_RE = __import__("re").compile(r"[⟨⟩∅∀∃∈∉⊂⊃∪∩≤≥≠≈≡∝∞∫∑∏√∂∇⊗⊕]")


def _load_math_font(size: int, bold: bool = False) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for name in ("cambria.ttc", "seguisym.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return _load_font(size, bold=bold)


def _font_for_text(text: str, base_font: Any, size: int, bold: bool = False) -> Any:
    if _MATH_GLYPH_RE.search(str(text or "")):
        return _load_math_font(size, bold=bold)
    return base_font


_LATEX_LABEL_HINT_RE = __import__("re").compile(r"\\[A-Za-z]{2,}|\$[^$\n]+\$")
_WIN_PATH_HINT_RE = __import__("re").compile(r"[A-Za-z]:\\")
_BARE_LATEX_LABEL_SPAN_RE = __import__("re").compile(
    r"(?:\|)?\\[A-Za-z]+(?:_\{?[A-Za-z0-9+\-]+\}?|\^\{?[A-Za-z0-9+\-]+\}?|\{[^{}]*\})*(?:\\[A-Za-z]+(?:_\{?[A-Za-z0-9+\-]+\}?|\^\{?[A-Za-z0-9+\-]+\}?|\{[^{}]*\})*)*(?:\|)?"
)


def _plain_diag_label(text: str) -> str:
    """Convert simple LaTeX math tokens inside diagram labels into clean Unicode."""
    s = str(text or "")
    if not s or _WIN_PATH_HINT_RE.search(s) or not _LATEX_LABEL_HINT_RE.search(s):
        return s
    try:
        from core.doc_formatting import rich_text_to_plain_unicode

        if "$" not in s:
            return _BARE_LATEX_LABEL_SPAN_RE.sub(
                lambda mt: rich_text_to_plain_unicode(f"${mt.group(0)}$"),
                s,
            )
        return rich_text_to_plain_unicode(s)
    except Exception:
        return s


def _hex_rgb(hex_val: Any, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    s = str(hex_val or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return fallback
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return fallback


def _palette(theme: str, design_dna: dict[str, Any] | None = None) -> dict[str, Any]:
    dna = design_dna or {}
    eff_theme = str(dna.get("polarity") or theme or "light").lower()
    if eff_theme == "dark":
        pal: dict[str, Any] = {
            "bg": (20, 22, 20),
            "surface": (28, 31, 28),
            "inset": (36, 40, 36),
            "border": (78, 84, 76),
            "grid": (46, 50, 46),
            "text": (233, 229, 219),
            "muted": (158, 154, 145),
            "accent": (200, 170, 118),
            "sage": (126, 154, 129),
            "series": [
                (210, 180, 140),
                (136, 176, 148),
                (204, 131, 106),
                (122, 166, 194),
                (181, 156, 122),
            ],
        }
    else:
        pal = {
            "bg": (250, 248, 244),
            "surface": (244, 241, 234),
            "inset": (237, 233, 224),
            "border": (176, 168, 153),
            "grid": (222, 217, 206),
            "text": (24, 26, 24),
            "muted": (102, 98, 90),
            "accent": (140, 109, 63),
            "sage": (59, 110, 82),
            "series": [
                (140, 109, 63),
                (59, 110, 82),
                (180, 78, 58),
                (46, 94, 130),
                (125, 78, 109),
            ],
        }
    if dna:
        if dna.get("bg_hex"):
            pal["bg"] = _hex_rgb(dna["bg_hex"], pal["bg"])
        if dna.get("surface_hex"):
            pal["surface"] = _hex_rgb(dna["surface_hex"], pal["surface"])
            pal["inset"] = _hex_rgb(dna.get("inset_hex") or dna["surface_hex"], pal["inset"])
        if dna.get("text_hex"):
            pal["text"] = _hex_rgb(dna["text_hex"], pal["text"])
        if dna.get("muted_hex"):
            pal["muted"] = _hex_rgb(dna["muted_hex"], pal["muted"])
        if dna.get("accent_hex"):
            ac = _hex_rgb(dna["accent_hex"], pal["accent"])
            pal["accent"] = ac
            pal["series"][0] = ac
        if dna.get("secondary_hex"):
            sc = _hex_rgb(dna["secondary_hex"], pal["sage"])
            pal["sage"] = sc
            pal["series"][1] = sc
    return pal


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font: Any, max_w: int, max_lines: int = 3) -> list[str]:
    words = str(text or "").strip().split()
    if not words:
        return [""]
    cap = max(1, int(max_lines))
    lines: list[str] = []
    cur = words[0]
    overflowed = False
    for idx, w in enumerate(words[1:], start=1):
        test = f"{cur} {w}"
        bw = draw.textbbox((0, 0), test, font=font)[2]
        if bw <= max_w:
            cur = test
        elif len(lines) < cap - 1:
            lines.append(cur)
            cur = w
        else:
            overflowed = True
            break
    if overflowed:
        ell = "…"
        trimmed = cur
        while trimmed and draw.textbbox((0, 0), trimmed + ell, font=font)[2] > max_w:
            trimmed = trimmed[:-1].rstrip()
        cur = (trimmed + ell) if trimmed else ell
    lines.append(cur)
    return lines[:cap]


def _draw_arrow_head(draw: ImageDraw.ImageDraw, x1: float, y1: float, x2: float, y2: float, color: tuple[int, int, int]) -> None:
    ang = math.atan2(y2 - y1, x2 - x1)
    size = 9
    p1 = (x2, y2)
    p2 = (x2 - size * math.cos(ang - 0.45), y2 - size * math.sin(ang - 0.45))
    p3 = (x2 - size * math.cos(ang + 0.45), y2 - size * math.sin(ang + 0.45))
    draw.polygon([p1, p2, p3], fill=color)


def _draw_xy_plot(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    pal: dict[str, Any],
    ctype: str,
    title: str,
    data: dict[str, Any],
) -> None:
    W, H = img.size
    f_title = _load_font(20, bold=True)
    f_sub = _load_font(13)
    f_tick = _load_font(12)
    draw.text((36, 22), title[:72], fill=pal["text"], font=f_title)
    sub = str(data.get("source_note") or (f"Domain [{data.get('x_min')}, {data.get('x_max')}]" if ctype == "math_graph" else ""))
    if sub:
        draw.text((36, 50), sub[:88], fill=pal["muted"], font=f_sub)

    series = [s for s in (data.get("series") or []) if isinstance(s, dict)][:6]
    labels = [str(x) for x in (data.get("labels") or [])]

    M_left, M_right, M_top, M_bot = 82, 40, 82, 74
    pw = W - M_left - M_right
    ph = H - M_top - M_bot

    all_x: list[float] = []
    all_y: list[float] = []
    for s in series:
        pts = s.get("points") or s.get("values") or []
        for idx, p in enumerate(pts):
            if isinstance(p, dict):
                px, py = p.get("x", idx), p.get("y")
            else:
                px, py = idx, p
            if py is not None:
                try:
                    fx, fy = float(px), float(py)
                    if math.isfinite(fx) and math.isfinite(fy):
                        all_x.append(fx)
                        all_y.append(fy)
                except Exception:
                    pass

    if not all_x or not all_y:
        draw.text((M_left, M_top + 40), "No numeric data points to plot.", fill=pal["muted"], font=f_sub)
        return

    x_min = float(data["x_min"]) if data.get("x_min") is not None else min(all_x)
    x_max = float(data["x_max"]) if data.get("x_max") is not None else max(all_x)
    if x_min == x_max:
        x_min, x_max = x_min - 1.0, x_max + 1.0
    y_lo, y_hi = min(all_y), max(all_y)
    if ctype in ("bar_chart", "histogram"):
        y_lo = min(0.0, y_lo)
    if y_lo == y_hi:
        y_lo, y_hi = y_lo - 1.0, y_hi + 1.0
    y_pad = (y_hi - y_lo) * 0.08
    y_min = y_lo - (0.0 if (ctype in ("bar_chart", "histogram") and y_lo == 0) else y_pad)
    y_max = y_hi + y_pad

    sx = lambda x: M_left + ((x - x_min) / (x_max - x_min)) * pw
    sy = lambda y: M_top + ph - ((y - y_min) / (y_max - y_min)) * ph

    draw.rectangle([M_left, M_top, W - M_right, H - M_bot], fill=pal["surface"], outline=pal["border"], width=1)
    for k in range(5):
        yv = y_min + (k / 4.0) * (y_max - y_min)
        py = sy(yv)
        draw.line([(M_left, py), (W - M_right, py)], fill=pal["grid"], width=1)
        draw.text((14, py - 7), f"{yv:.2g}", fill=pal["muted"], font=f_tick)

    if y_min < 0 < y_max:
        zy = sy(0.0)
        draw.line([(M_left, zy), (W - M_right, zy)], fill=pal["border"], width=2)
    if x_min < 0 < x_max and ctype not in ("bar_chart", "histogram"):
        zx = sx(0.0)
        draw.line([(zx, M_top), (zx, H - M_bot)], fill=pal["border"], width=2)

    if ctype in ("bar_chart", "histogram") and labels:
        n_cats = max(len(labels), 1)
        slot_w = pw / n_cats
        bar_w = max(8.0, (slot_w * 0.68) / max(1, len(series)))
        for si, s in enumerate(series):
            col = pal["series"][si % len(pal["series"])]
            raw_vals = s.get("values")
            if not raw_vals and s.get("points"):
                raw_vals = [p.get("y") if isinstance(p, dict) else p for p in s["points"]]
            for ci, val in enumerate(raw_vals or []):
                try:
                    yv = float(val)
                except Exception:
                    continue
                bx = M_left + ci * slot_w + slot_w * 0.16 + si * bar_w
                y0 = sy(max(y_min, min(y_max, 0.0)))
                by = sy(yv)
                draw.rectangle([bx, min(by, y0), bx + max(4.0, bar_w - 2), max(by, y0)], fill=col)
        for ci, lbl in enumerate(labels[:16]):
            cx = M_left + (ci + 0.5) * slot_w
            draw.text((cx - 18, H - M_bot + 8), lbl[:14], fill=pal["muted"], font=f_tick)
    else:
        for k in range(6):
            xv = x_min + (k / 5.0) * (x_max - x_min)
            px = sx(xv)
            draw.line([(px, M_top), (px, H - M_bot)], fill=pal["grid"], width=1)
            draw.text((px - 14, H - M_bot + 8), f"{xv:.2g}", fill=pal["muted"], font=f_tick)

        zy = sy(max(y_min, min(y_max, 0.0)))
        for si, s in enumerate(series):
            col = pal["series"][si % len(pal["series"])]
            is_disc = bool(s["discrete"]) if "discrete" in s else bool(data.get("discrete", False))
            pts_raw = s.get("points") or s.get("values") or []
            if ctype == "scatter_plot" or is_disc:
                for idx, p in enumerate(pts_raw):
                    px_v, py_v = (p.get("x", idx), p.get("y")) if isinstance(p, dict) else (idx, p)
                    if py_v is None:
                        continue
                    px, py = sx(float(px_v)), sy(float(py_v))
                    if is_disc:
                        draw.line([(px, zy), (px, py)], fill=col, width=2)
                    draw.ellipse([px - 4, py - 4, px + 4, py + 4], fill=col)
            else:
                seg: list[tuple[float, float]] = []
                prev_y: float | None = None
                for idx, p in enumerate(pts_raw):
                    px_v, py_v = (p.get("x", idx), p.get("y")) if isinstance(p, dict) else (idx, p)
                    if py_v is None:
                        if len(seg) > 1:
                            draw.line(seg, fill=col, width=3)
                        seg = []
                        prev_y = None
                        continue
                    fy = float(py_v)
                    if prev_y is not None and abs(fy - prev_y) > (y_max - y_min) * 0.75:
                        if len(seg) > 1:
                            draw.line(seg, fill=col, width=3)
                        seg = []
                    seg.append((sx(float(px_v)), sy(fy)))
                    prev_y = fy
                if len(seg) > 1:
                    draw.line(seg, fill=col, width=3)

    # Compact legend strip
    lx = M_left
    ly = H - 30
    for si, s in enumerate(series):
        col = pal["series"][si % len(pal["series"])]
        lbl = str(s.get("label") or s.get("name") or f"Series {si + 1}")[:28]
        draw.rectangle([lx, ly + 2, lx + 12, ly + 14], fill=col)
        draw.text((lx + 18, ly), lbl, fill=pal["text"], font=f_tick)
        lx += max(110, len(lbl) * 8 + 34)
        if lx > W - 120:
            break


def _draw_pie(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    pal: dict[str, Any],
    title: str,
    data: dict[str, Any],
    is_donut: bool = False,
) -> None:
    W, H = img.size
    f_title = _load_font(20, bold=True)
    f_lbl = _load_font(13)
    draw.text((36, 22), title[:72], fill=pal["text"], font=f_title)
    labels = [str(x) for x in (data.get("labels") or [])]
    series0 = (data.get("series") or [{}])[0]
    raw_pie_vals = series0.get("values")
    if not raw_pie_vals and series0.get("points"):
        raw_pie_vals = [p.get("y") if isinstance(p, dict) else p for p in series0["points"]]
    vals = [max(0.0, float(v or 0)) for v in (raw_pie_vals or [])]
    total = sum(vals) or 1.0
    box = [80, 96, 400, 416]
    ang = -90.0
    ly = 110
    for idx, v in enumerate(vals[:10]):
        if v <= 0:
            continue
        sweep = (v / total) * 360.0
        col = pal["series"][idx % len(pal["series"])]
        draw.pieslice(box, start=ang, end=ang + sweep, fill=col, outline=pal["bg"], width=2)
        ang += sweep
        lbl = (labels[idx] if idx < len(labels) else f"Item {idx + 1}")[:28]
        pct = (v / total) * 100.0
        draw.rectangle([450, ly + 2, 464, ly + 16], fill=col)
        draw.text((474, ly), f"{lbl} ({pct:.1f}%)", fill=pal["text"], font=f_lbl)
        ly += 28
    if is_donut:
        draw.ellipse([168, 184, 312, 328], fill=pal["bg"])


def _draw_node_diagram(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    pal: dict[str, Any],
    title: str,
    ctype: str,
    data: dict[str, Any],
) -> None:
    W, H = img.size
    f_title = _load_font(20, bold=True)
    f_node = _load_font(13, bold=True)
    f_lbl = _load_font(11)
    draw.text((36, 22), title[:72], fill=pal["text"], font=f_title)
    kind = str(data.get("kind") or ("flowchart" if ctype == "flowchart" else "process")).lower()

    if kind in ("memory_hierarchy", "layers"):
        levels = data.get("levels") or [{"label": str(it), "detail": ""} for it in (data.get("items") or [])]
        if not levels:
            levels = [
                {"label": "Registers", "detail": "~1 KB • < 1 ns"},
                {"label": "L1 / L2 / L3 Cache", "detail": "64 KB - 16 MB • 1-12 ns"},
                {"label": "Main RAM", "detail": "16 GB • ~60 ns"},
                {"label": "NVMe SSD Storage", "detail": "512 GB • ~50 µs"},
            ]
        lv_cnt = min(len(levels), 8)
        tier_h = min(64, max(38, int((H - 130) / max(lv_cnt, 1)) - 10))
        top_y = 86
        draw.text((40, 62), "Faster & Smaller", fill=pal["accent"], font=f_lbl)
        draw.text((40, H - 28), "Larger & Persistent", fill=pal["muted"], font=f_lbl)
        for i, lv in enumerate(levels[:8]):
            lbl_s = str(lv.get("label") if isinstance(lv, dict) else lv)
            det_s = str(lv.get("detail") or "") if isinstance(lv, dict) else ""
            w_tier = min(W - 140, max(240, 260 + i * 76))
            x1, y1 = (W - w_tier) / 2, top_y + i * (tier_h + 10)
            outline = pal["accent"] if i == 0 else pal["border"]
            draw.rounded_rectangle([x1, y1, x1 + w_tier, y1 + tier_h], radius=8, fill=pal["inset"], outline=outline, width=2)
            tw = draw.textbbox((0, 0), lbl_s[:42], font=f_node)[2]
            if det_s:
                draw.text((W / 2 - tw / 2, y1 + max(4, tier_h * 0.16)), lbl_s[:42], fill=pal["text"], font=f_node)
                dw = draw.textbbox((0, 0), det_s[:52], font=f_lbl)[2]
                draw.text((W / 2 - dw / 2, y1 + tier_h * 0.56), det_s[:52], fill=pal["muted"], font=f_lbl)
            else:
                tb = draw.textbbox((0, 0), lbl_s[:42], font=f_node)
                draw.text((W / 2 - (tb[2] - tb[0]) / 2, y1 + (tier_h - (tb[3] - tb[1])) / 2), lbl_s[:42], fill=pal["text"], font=f_node)
        return

    if kind in ("bst", "avl_tree", "binary_tree", "heap"):
        vals = (data.get("values") or data.get("items") or [50, 30, 70, 20, 40, 60, 80])[:15]
        nodes: list[dict[str, Any]] = []
        if kind in ("bst", "avl_tree"):
            def _ins(r: dict | None, v: Any) -> dict:
                if r is None:
                    return {"val": v, "left": None, "right": None}
                try:
                    go_l = float(v) < float(r["val"])
                except Exception:
                    go_l = str(v) < str(r["val"])
                if go_l:
                    r["left"] = _ins(r["left"], v)
                else:
                    r["right"] = _ins(r["right"], v)
                return r
            root = None
            for v in vals:
                root = _ins(root, v)
        else:
            def _lvl(i: int) -> dict | None:
                if i >= len(vals) or vals[i] is None:
                    return None
                return {"val": vals[i], "left": _lvl(2 * i + 1), "right": _lvl(2 * i + 2)}
            root = _lvl(0)

        slot = 0
        def _layout(n: dict | None, lvl: int) -> dict | None:
            nonlocal slot
            if n is None or lvl > 5:
                return None
            lr = _layout(n["left"], lvl + 1)
            rec = {"val": str(n["val"]), "lvl": lvl, "slot": slot, "left": lr, "right": None}
            slot += 1
            nodes.append(rec)
            rec["right"] = _layout(n["right"], lvl + 1)
            return rec
        top = _layout(root, 1)
        count = max(len(nodes), 1)
        for rec in nodes:
            rec["x"] = 70 + ((rec["slot"] + 0.5) / count) * (W - 140)
            rec["y"] = 96 + (rec["lvl"] - 1) * 92

        def _edges(r: dict | None) -> None:
            if not r:
                return
            for ch in (r.get("left"), r.get("right")):
                if ch:
                    draw.line([(r["x"], r["y"]), (ch["x"], ch["y"])], fill=pal["border"], width=2)
                    _edges(ch)
        _edges(top)
        for rec in nodes:
            cx, cy = rec["x"], rec["y"]
            lbl_t = rec["val"][:16]
            tb = draw.textbbox((0, 0), lbl_t, font=f_node)
            tw, th = tb[2] - tb[0], tb[3] - tb[1]
            outline = pal["sage"] if rec["lvl"] == 1 else pal["accent"]
            if tw <= 34:
                rad = 24
                draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=pal["surface"], outline=outline, width=2)
            else:
                hw = max(28, int(tw / 2) + 14)
                hh = max(20, int(th / 2) + 10)
                draw.rounded_rectangle([cx - hw, cy - hh, cx + hw, cy + hh], radius=hh, fill=pal["surface"], outline=outline, width=2)
            draw.text((cx - tw / 2, cy - th / 2 - 2), lbl_t, fill=pal["text"], font=f_node)
        return

    raw_nodes = data.get("nodes") or [{"id": f"n{i}", "label": str(it)} for i, it in enumerate(data.get("items") or [])]
    if not raw_nodes:
        raw_nodes = [{"id": "n1", "label": title or "Process"}]
    raw_edges = data.get("edges") or [
        {"from": raw_nodes[i].get("id"), "to": raw_nodes[i + 1].get("id")}
        for i in range(len(raw_nodes) - 1)
    ]

    pos: dict[str, dict[str, Any]] = {}
    node_ids = [str(n.get("id") or f"n{i}") for i, n in enumerate(raw_nodes)]
    node_set = set(node_ids)
    ranks: dict[str, int] = {nid: 0 for nid in node_ids}
    # Ignore cycle back-edges when computing topological ranks so cycles never distort or loop
    adj: dict[str, list[str]] = {nid: [] for nid in node_ids}
    for e in raw_edges:
        u, v = str(e.get("from") or ""), str(e.get("to") or "")
        if u in node_set and v in node_set and u != v:
            adj[u].append(v)
    dag_edges: list[tuple[str, str]] = []
    color: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done

    def _dfs_dag(u_id: str) -> None:
        color[u_id] = 1
        for v_id in adj.get(u_id, ()):
            st = color.get(v_id, 0)
            if st == 1:
                continue  # back-edge (cycle) skipped for rank layering
            dag_edges.append((u_id, v_id))
            if st == 0:
                _dfs_dag(v_id)
        color[u_id] = 2

    for nid in node_ids:
        if color.get(nid, 0) == 0:
            _dfs_dag(nid)

    max_rank_cap = max(0, len(node_ids) - 1)
    for _ in range(len(node_ids)):
        changed = False
        for u, v in dag_edges:
            cand = min(max_rank_cap, ranks[u] + 1)
            if cand > ranks[v]:
                ranks[v] = cand
                changed = True
        if not changed:
            break
    max_r = max(ranks.values(), default=0)
    buckets: dict[int, list[dict[str, Any]]] = {}
    for i, n in enumerate(raw_nodes):
        nid = str(n.get("id") or f"n{i}")
        buckets.setdefault(ranks.get(nid, 0), []).append(n)

    cols = max(max_r + 1, 1)
    col_w = (W - 100) / cols
    for r, items in buckets.items():
        row_h = (H - 120) / max(len(items), 1)
        for ri, n in enumerate(items):
            nid = str(n.get("id") or "")
            bw = min(195, max(108, int(col_w * 0.72)))
            bh = 56
            cx = 50 + (r + 0.5) * col_w
            cy = 88 + (ri + 0.5) * row_h
            pos[nid] = {"cx": cx, "cy": cy, "w": bw, "h": bh, "label": _plain_diag_label(str(n.get("label") or nid)), "shape": str(n.get("shape") or "rect")}

    # Spread multi-edge left-side fan-in and right-side fan-out attachment ports vertically so arrowheads never stack
    fwd_in_groups: dict[str, list[int]] = {}
    fwd_out_groups: dict[str, list[int]] = {}
    for ei, e in enumerate(raw_edges):
        u_id, v_id = str(e.get("from") or ""), str(e.get("to") or "")
        a, b = pos.get(u_id), pos.get(v_id)
        if a and b and a is not b and abs(a["cx"] - b["cx"]) >= 14 and a["cx"] < b["cx"]:
            fwd_out_groups.setdefault(u_id, []).append(ei)
            fwd_in_groups.setdefault(v_id, []).append(ei)
    for grp in fwd_out_groups.values():
        grp.sort(key=lambda idx: (pos.get(str(raw_edges[idx].get("to") or "")) or {}).get("cy", 0))
    for grp in fwd_in_groups.values():
        grp.sort(key=lambda idx: (pos.get(str(raw_edges[idx].get("from") or "")) or {}).get("cy", 0))

    def _port_y_offset(group: list[int], ei: int, h: float) -> float:
        n_grp = len(group)
        if n_grp <= 1:
            return 0.0
        idx = group.index(ei)
        spread = min(h * 0.30, 16.0)
        return -spread + (2.0 * spread) * (idx / (n_grp - 1))

    for ei, e in enumerate(raw_edges):
        u_id, v_id = str(e.get("from") or ""), str(e.get("to") or "")
        a = pos.get(u_id)
        b = pos.get(v_id)
        if not a or not b:
            continue
        elbl = _plain_diag_label(str(e.get("label") or ""))[:20]
        if a is b:
            lx, ly = a["cx"] + a["w"] / 2, a["cy"]
            draw.arc([lx - 18, ly - 24, lx + 30, ly + 24], start=-110, end=110, fill=pal["border"], width=2)
            _draw_arrow_head(draw, lx + 12, ly + 20, lx + 2, ly + 16, pal["accent"])
            continue
        if abs(a["cx"] - b["cx"]) < 14 and b["cy"] > a["cy"]:
            # Same-column downward edge
            x1, y1, x2, y2 = a["cx"], a["cy"] + a["h"] / 2, b["cx"], b["cy"] - b["h"] / 2
            draw.line([(x1, y1), (x2, y2)], fill=pal["border"], width=2)
            _draw_arrow_head(draw, x1, y1, x2, y2, pal["accent"])
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        elif abs(a["cx"] - b["cx"]) < 14 and b["cy"] < a["cy"]:
            # Same-column upward back-edge around right side
            rx = max(a["cx"] + a["w"] / 2, b["cx"] + b["w"] / 2) + 26
            x1, y1, x2, y2 = a["cx"] + a["w"] / 2, a["cy"], b["cx"] + b["w"] / 2, b["cy"]
            draw.line([(x1, y1), (rx, y1), (rx, y2), (x2, y2)], fill=pal["border"], width=2)
            _draw_arrow_head(draw, rx, y2, x2, y2, pal["accent"])
            mx, my = rx, (y1 + y2) / 2
        elif a["cx"] >= b["cx"]:
            x1, y1, x2, y2 = a["cx"], a["cy"] + a["h"] / 2, b["cx"], b["cy"] + b["h"] / 2
            mid_y = min(H - 18, max(y1, y2) + 28)
            draw.line([(x1, y1), (x1, mid_y), (x2, mid_y), (x2, y2)], fill=pal["border"], width=2)
            _draw_arrow_head(draw, x2, mid_y, x2, y2, pal["accent"])
            mx, my = (x1 + x2) / 2, mid_y
        else:
            out_off = _port_y_offset(fwd_out_groups.get(u_id, [ei]), ei, a["h"])
            in_off = _port_y_offset(fwd_in_groups.get(v_id, [ei]), ei, b["h"])
            x1, y1 = a["cx"] + a["w"] / 2, a["cy"] + out_off
            x2, y2 = b["cx"] - b["w"] / 2, b["cy"] + in_off
            draw.line([(x1, y1), (x2, y2)], fill=pal["border"], width=2)
            _draw_arrow_head(draw, x1, y1, x2, y2, pal["accent"])
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        if elbl:
            f_el = _font_for_text(elbl, f_lbl, 11)
            eb = draw.textbbox((0, 0), elbl, font=f_el, anchor="mm")
            ew = max(20, (eb[2] - eb[0]) + 12)
            eh = max(18, (eb[3] - eb[1]) + 8)
            draw.rounded_rectangle([mx - ew / 2, my - eh / 2, mx + ew / 2, my + eh / 2], radius=5, fill=pal["surface"], outline=pal["border"], width=1)
            draw.text((mx, my), elbl, fill=pal["accent"], font=f_el, anchor="mm")

    for p in pos.values():
        x1, y1 = p["cx"] - p["w"] / 2, p["cy"] - p["h"] / 2
        x2, y2 = p["cx"] + p["w"] / 2, p["cy"] + p["h"] / 2
        f_np = _font_for_text(p["label"], f_node, 13, bold=True)
        if p["shape"] in ("junction", "circle"):
            draw.ellipse([p["cx"] - 22, p["cy"] - 22, p["cx"] + 22, p["cy"] + 22], fill=pal["inset"], outline=pal["accent"], width=2)
            draw.text((p["cx"], p["cy"]), p["label"][:4], fill=pal["text"], font=f_np, anchor="mm")
        elif p["shape"] == "diamond":
            cx_p, cy_p = p["cx"], p["cy"]
            hw_p, hh_p = p["w"] / 2, max(p["h"] / 2, 34)
            draw.polygon([(cx_p, cy_p - hh_p), (cx_p + hw_p, cy_p), (cx_p, cy_p + hh_p), (cx_p - hw_p, cy_p)], fill=pal["inset"], outline=pal["accent"], width=2)
            lines = _wrap_text(draw, p["label"], f_np, int(p["w"] * 0.56), max_lines=2)
            line_h = 16
            sy_t = cy_p - (len(lines) - 1) * line_h / 2
            for ln in lines:
                draw.text((cx_p, sy_t), ln, fill=pal["text"], font=f_np, anchor="mm")
                sy_t += line_h
        else:
            rad = int(p["h"] / 2) if p["shape"] == "pill" else (12 if p["shape"] == "rounded" else 8)
            outline_c = pal["accent"] if p["shape"] == "pill" else pal["border"]
            draw.rounded_rectangle([x1, y1, x2, y2], radius=rad, fill=pal["inset"], outline=outline_c, width=2)
            lines = _wrap_text(draw, p["label"], f_np, int(p["w"] - 14), max_lines=2)
            line_h = 16
            sy_t = p["cy"] - (len(lines) - 1) * line_h / 2
            for ln in lines:
                draw.text((p["cx"], sy_t), ln, fill=pal["text"], font=f_np, anchor="mm")
                sy_t += line_h


def _materialize_widget_to_chart_data(data: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    tpl = str(data.get("template") or data.get("widget_type") or "").lower()
    if tpl == "fourier_explorer":
        f_data = compute_fourier_series(
            waveform=str(data.get("waveform") or "square"),
            harmonics=int(data.get("harmonics") or 5),
            frequency=float(data.get("frequency") or 1.0),
            amplitude=float(data.get("amplitude") or 1.0),
        )
        return "math_graph", f_data
    if tpl in ("tree_traversal_demo",):
        return "educational_diagram", {"kind": "bst", "values": data.get("values") or [50, 30, 70, 20, 40, 60, 80]}
    exprs = data.get("expressions") or ([data["expression"]] if data.get("expression") else [])
    if exprs:
        expr_specs = [{"expr": e["expr"] if isinstance(e, dict) else str(e), "label": e.get("label") if isinstance(e, dict) else str(e)} for e in exprs]
        dom = data.get("domain") or {}
        raw_consts = data.get("constants") if isinstance(data.get("constants"), dict) else {}
        const_map: dict[str, float] = {}
        for ck, cv in raw_consts.items():
            rv = cv.get("value") if isinstance(cv, dict) else cv
            try:
                fv = float(rv)
                if math.isfinite(fv):
                    const_map[str(ck)] = fv
            except Exception:
                pass
        mg = sample_math_graph(
            expr_specs,
            x_min=float(dom.get("min", -6.28)),
            x_max=float(dom.get("max", 6.28)),
            variable=str(data.get("variable") or "x"),
            constants=const_map or None,
        )
        return "math_graph", mg
    return "educational_diagram", {"kind": "process", "nodes": [{"id": "n1", "label": str(data.get("title") or tpl or "Interactive Visual")}], "edges": []}


def render_component_to_png(
    component: dict[str, Any],
    out_path: str | Path | None = None,
    *,
    theme: str = "light",
    width: int = 960,
    height: int = 540,
    design_dna: dict[str, Any] | None = None,
) -> str:
    """Render any supported Canvas component deterministically to a crisp PNG on disk."""
    if not isinstance(component, dict):
        raise ValueError("Component must be a dict.")
    ctype = str(component.get("type") or "").lower()
    data = dict(component.get("data") or {})
    title = str(component.get("title") or data.get("title") or ctype.replace("_", " ").title())

    if ctype in ("interactive_widget", "interactive_demo"):
        ctype, m_data = _materialize_widget_to_chart_data(data)
        data = {**data, **m_data}

    pal = _palette(theme, design_dna=design_dna)
    img = Image.new("RGB", (width, height), pal["bg"])
    draw = ImageDraw.Draw(img)

    if ctype in ("math_graph", "line_chart", "bar_chart", "histogram", "scatter_plot"):
        _draw_xy_plot(img, draw, pal, ctype, title, data)
    elif ctype in ("pie_chart", "donut_chart"):
        _draw_pie(img, draw, pal, title, data, is_donut=(ctype == "donut_chart"))
    else:
        _draw_node_diagram(img, draw, pal, title, ctype, data)

    if out_path is None:
        SCREENSHOT_TEMP_DIR.mkdir(parents=True, exist_ok=True)
        dst = SCREENSHOT_TEMP_DIR / f"vis_{uuid.uuid4().hex[:8]}.png"
    else:
        dst = Path(out_path)
        dst.parent.mkdir(parents=True, exist_ok=True)

    img.save(str(dst), format="PNG")
    return str(dst)
