"""
ARIA — Template Intelligence, Blueprint Compiler, Designer Themes & Anti-Overflow QA (Phase 2)
Inspects uploaded .pptx, .docx, and .pdf templates deterministically to compile compact
structured blueprints: editable slots with word/line capacities, protected brand/header zones,
{{tag}} discovery, and Design DNA tokens (colors, typography, margins) injected cleanly into
both Office generation and core.visual_export vector rendering.
"""
from __future__ import annotations

import copy
import math
import re
import uuid
from pathlib import Path
from typing import Any, Optional

from memory.logger import logger

PLACEHOLDER_TAG_RE = re.compile(r"\{\{\s*([A-Za-z0-9_.\-]+)\s*\}\}")

LEFTOVER_JUNK_RE = re.compile(
    r"(?:\blorem\s+ipsum\b|\bdolor\s+sit\s+amet\b|\bclick\s+to\s+add\s+(?:title|text|subtitle)\b|"
    r"\bsubtitle\s+placeholder\b|\[\s*(?:insert|add|your)\s+[^\]]{2,40}\])",
    re.IGNORECASE,
)

# ─── Bundled Studio Designer Themes ───────────────────────────────────────────

DESIGNER_THEMES: dict[str, dict[str, Any]] = {
    "obsidian_executive": {
        "name": "obsidian_executive",
        "label": "Obsidian Executive",
        "polarity": "dark",
        "bg_hex": "#141614",
        "surface_hex": "#202420",
        "inset_hex": "#282D28",
        "accent_hex": "#C8AA76",
        "secondary_hex": "#7E9A81",
        "text_hex": "#E9E5DB",
        "muted_hex": "#92978F",
        "border_hex": "#343A34",
        "heading_font": "Segoe UI",
        "body_font": "Segoe UI",
        "heading_size_pt": 26.0,
        "body_size_pt": 15.0,
        "margins_in": {"top": 0.75, "bottom": 0.75, "left": 0.9, "right": 0.9},
        "pdf_bg_hex": "#FAF8F4",
        "pdf_surface_hex": "#F1EDE4",
        "pdf_text_hex": "#181A18",
        "pdf_accent_hex": "#8C6D3F",
    },
    "academic_lecture": {
        "name": "academic_lecture",
        "label": "Academic Lecture",
        "polarity": "dark",
        "bg_hex": "#0F172A",
        "surface_hex": "#1E293B",
        "inset_hex": "#273549",
        "accent_hex": "#38BDF8",
        "secondary_hex": "#F59E0B",
        "text_hex": "#F1F5F9",
        "muted_hex": "#94A3B8",
        "border_hex": "#334155",
        "heading_font": "Georgia",
        "body_font": "Segoe UI",
        "heading_size_pt": 26.0,
        "body_size_pt": 15.0,
        "margins_in": {"top": 0.8, "bottom": 0.8, "left": 0.9, "right": 0.9},
        "pdf_bg_hex": "#FFFFFF",
        "pdf_surface_hex": "#F1F5F9",
        "pdf_text_hex": "#0F172A",
        "pdf_accent_hex": "#0369A1",
    },
    "editorial_ivory": {
        "name": "editorial_ivory",
        "label": "Editorial Ivory",
        "polarity": "light",
        "bg_hex": "#FAF8F4",
        "surface_hex": "#F1EDE4",
        "inset_hex": "#E7E1D4",
        "accent_hex": "#2F5D46",
        "secondary_hex": "#8C6D3F",
        "text_hex": "#181A18",
        "muted_hex": "#66625A",
        "border_hex": "#CFC8B8",
        "heading_font": "Georgia",
        "body_font": "Segoe UI",
        "heading_size_pt": 25.0,
        "body_size_pt": 14.5,
        "margins_in": {"top": 0.85, "bottom": 0.85, "left": 1.0, "right": 1.0},
        "pdf_bg_hex": "#FAF8F4",
        "pdf_surface_hex": "#F1EDE4",
        "pdf_text_hex": "#181A18",
        "pdf_accent_hex": "#2F5D46",
    },
    "engineering_architecture": {
        "name": "engineering_architecture",
        "label": "Engineering Architecture",
        "polarity": "dark",
        "bg_hex": "#11161D",
        "surface_hex": "#1A222D",
        "inset_hex": "#232D3B",
        "accent_hex": "#4FD1C5",
        "secondary_hex": "#F6AD55",
        "text_hex": "#E2E8F0",
        "muted_hex": "#8FA3B8",
        "border_hex": "#2D3B4D",
        "heading_font": "Segoe UI",
        "body_font": "Consolas",
        "heading_size_pt": 24.0,
        "body_size_pt": 14.0,
        "margins_in": {"top": 0.7, "bottom": 0.7, "left": 0.8, "right": 0.8},
        "pdf_bg_hex": "#F8FAFC",
        "pdf_surface_hex": "#EDF2F7",
        "pdf_text_hex": "#1A202C",
        "pdf_accent_hex": "#0D9488",
    },
    # Word / PDF preset aliases inheriting coherent palette/typography
    "university_technical_report": {
        "name": "university_technical_report",
        "label": "University Technical Report",
        "polarity": "light",
        "bg_hex": "#FFFFFF",
        "surface_hex": "#F3F6FA",
        "inset_hex": "#E6ECF5",
        "accent_hex": "#1D4ED8",
        "secondary_hex": "#0F766E",
        "text_hex": "#111827",
        "muted_hex": "#6B7280",
        "border_hex": "#CBD5E1",
        "heading_font": "Segoe UI",
        "body_font": "Calibri",
        "heading_size_pt": 18.0,
        "body_size_pt": 11.0,
        "margins_in": {"top": 0.9, "bottom": 0.9, "left": 1.0, "right": 1.0},
        "pdf_bg_hex": "#FFFFFF",
        "pdf_surface_hex": "#F3F6FA",
        "pdf_text_hex": "#111827",
        "pdf_accent_hex": "#1D4ED8",
    },
    "study_guide": {
        "name": "study_guide",
        "label": "Structured Study Guide",
        "polarity": "light",
        "bg_hex": "#FCFBF7",
        "surface_hex": "#F4EFE4",
        "inset_hex": "#EAE2D0",
        "accent_hex": "#0F766E",
        "secondary_hex": "#B45309",
        "text_hex": "#1F2937",
        "muted_hex": "#6B7280",
        "border_hex": "#D6CFC0",
        "heading_font": "Segoe UI",
        "body_font": "Segoe UI",
        "heading_size_pt": 17.0,
        "body_size_pt": 10.5,
        "margins_in": {"top": 0.8, "bottom": 0.8, "left": 0.85, "right": 0.85},
        "pdf_bg_hex": "#FCFBF7",
        "pdf_surface_hex": "#F4EFE4",
        "pdf_text_hex": "#1F2937",
        "pdf_accent_hex": "#0F766E",
    },
    "formal_memo_proposal": {
        "name": "formal_memo_proposal",
        "label": "Formal Memo & Proposal",
        "polarity": "light",
        "bg_hex": "#FFFFFF",
        "surface_hex": "#F7F6F2",
        "inset_hex": "#ECEAE2",
        "accent_hex": "#7C2D12",
        "secondary_hex": "#374151",
        "text_hex": "#111827",
        "muted_hex": "#6B7280",
        "border_hex": "#D1D5DB",
        "heading_font": "Georgia",
        "body_font": "Georgia",
        "heading_size_pt": 17.0,
        "body_size_pt": 10.5,
        "margins_in": {"top": 1.0, "bottom": 0.9, "left": 1.0, "right": 1.0},
        "pdf_bg_hex": "#FFFFFF",
        "pdf_surface_hex": "#F7F6F2",
        "pdf_text_hex": "#111827",
        "pdf_accent_hex": "#7C2D12",
    },
}


def get_designer_theme(theme_name: str = "") -> dict[str, Any]:
    """Return a clean designer theme dict matching name/alias, defaulting to obsidian_executive."""
    key = re.sub(r"[\s\-]+", "_", str(theme_name or "").strip().lower())
    if key in DESIGNER_THEMES:
        return dict(DESIGNER_THEMES[key])
    for t_k, t_val in DESIGNER_THEMES.items():
        if key and (key in t_k or key in str(t_val.get("label", "")).lower()):
            return dict(t_val)
    return dict(DESIGNER_THEMES["obsidian_executive"])


def hex_to_rgb_tuple(hex_str: str, fallback: tuple[int, int, int] = (20, 22, 20)) -> tuple[int, int, int]:
    s = str(hex_str or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return fallback
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return fallback


def _rgb_to_hex(rgb: Any) -> str:
    try:
        return f"#{int(rgb[0]):02X}{int(rgb[1]):02X}{int(rgb[2]):02X}"
    except Exception:
        return ""


def _rel_luminance(hex_color: str) -> float:
    r, g, b = hex_to_rgb_tuple(hex_color, (250, 248, 244))
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255.0


def _estimate_capacity(width_in: float, height_in: float, font_size_pt: float) -> dict[str, int]:
    """Deterministically estimate line/word budget for a physical bounding box."""
    w_pt = max(72.0, float(width_in or 4.0) * 72.0)
    h_pt = max(24.0, float(height_in or 1.5) * 72.0)
    f_pt = max(9.0, float(font_size_pt or 14.0))
    chars_per_line = max(12, int(w_pt / (f_pt * 0.54)))
    max_lines = max(1, int(h_pt / (f_pt * 1.32)))
    avg_words_per_line = max(2, int(chars_per_line / 6.0))
    max_words = max(4, max_lines * avg_words_per_line)
    return {
        "max_chars_per_line": chars_per_line,
        "max_lines": max_lines,
        "max_words": max_words,
    }


def _classify_pptx_slide_archetype(
    slide_idx: int,
    total_slides: int,
    slots: list[dict[str, Any]],
    has_small_or_photo_image: bool,
) -> str:
    if slide_idx == 0:
        return "cover"
    if slide_idx == total_slides - 1 and len(slots) <= 2:
        return "closing"
    body_slots = [s for s in slots if s.get("role") in ("body", "bullets")]
    if has_small_or_photo_image and body_slots:
        return "image_split"
    if len(body_slots) >= 2:
        # Two columns if horizontal centers are significantly separated
        xs = sorted(float(s.get("bbox_in", {}).get("left", 0.0)) for s in body_slots)
        if xs[-1] - xs[0] >= 3.0:
            return "two_column"
    if len(slots) <= 2 and all(s.get("role") in ("title", "subtitle") for s in slots):
        return "section_divider"
    return "bullets"


def _inspect_pptx_template(path: Path) -> dict[str, Any]:
    from pptx import Presentation

    prs = Presentation(str(path))
    slide_w = round(float(prs.slide_width) / 914400.0, 3)
    slide_h = round(float(prs.slide_height) / 914400.0, 3)

    slots: list[dict[str, Any]] = []
    protected_zones: list[dict[str, Any]] = []
    slide_archetypes: list[dict[str, Any]] = []
    tags_found: list[str] = []

    bg_hex_candidates: list[str] = []
    text_hex_candidates: list[str] = []
    accent_hex_candidates: list[str] = []
    font_names: dict[str, int] = {}
    heading_sizes: list[float] = []
    body_sizes: list[float] = []
    has_master_placeholders = False

    total_slides = len(prs.slides)
    for s_idx, slide in enumerate(prs.slides):
        # Background fill extraction
        try:
            fill = slide.background.fill
            if fill is not None and fill.type is not None:
                fg = getattr(fill, "fore_color", None)
                rgb = getattr(fg, "rgb", None)
                if rgb:
                    bg_hex_candidates.append(f"#{str(rgb)}")
        except Exception:
            pass

        s_slots: list[dict[str, Any]] = []
        has_img_frame = False
        for sh_idx, shape in enumerate(slide.shapes):
            left = round(float(shape.left) / 914400.0, 2)
            top = round(float(shape.top) / 914400.0, 2)
            w = round(float(shape.width) / 914400.0, 2)
            h = round(float(shape.height) / 914400.0, 2)
            area_frac = (w * h) / max(0.01, slide_w * slide_h)

            is_ph = bool(getattr(shape, "is_placeholder", False))
            ph_type_str = ""
            if is_ph:
                has_master_placeholders = True
                try:
                    ph_type_str = str(shape.placeholder_format.type).lower()
                except Exception:
                    ph_type_str = ""

            # Picture inspection: large background or corner logo -> protected; mid/large visual slot -> image_frame
            if shape.shape_type == 13:  # PICTURE
                if area_frac >= 0.65:
                    protected_zones.append({
                        "slide_index": s_idx,
                        "shape_name": getattr(shape, "name", f"bg_{sh_idx}"),
                        "reason": "full_bleed_background",
                        "bbox_in": {"left": left, "top": top, "width": w, "height": h},
                    })
                elif area_frac <= 0.08 or top < 0.7 or top > slide_h - 0.9:
                    protected_zones.append({
                        "slide_index": s_idx,
                        "shape_name": getattr(shape, "name", f"logo_{sh_idx}"),
                        "reason": "brand_logo_or_crest",
                        "bbox_in": {"left": left, "top": top, "width": w, "height": h},
                    })
                else:
                    has_img_frame = True
                    sl_rec = {
                        "slot_id": f"s{s_idx + 1}_img_{sh_idx}",
                        "role": "image_frame",
                        "slide_index": s_idx,
                        "shape_index": sh_idx,
                        "shape_name": getattr(shape, "name", f"img_{sh_idx}"),
                        "bbox_in": {"left": left, "top": top, "width": w, "height": h},
                        "capacity": {"max_words": 0, "max_lines": 0, "max_chars_per_line": 0},
                        "tags": [],
                        "is_placeholder": is_ph,
                    }
                    slots.append(sl_rec)
                    s_slots.append(sl_rec)
                continue

            # Non-text backdrop rectangles -> color DNA + protected decorative layer
            if not getattr(shape, "has_text_frame", False) or not (shape.text_frame.text or "").strip():
                try:
                    sh_fill = shape.fill
                    if sh_fill is not None and sh_fill.type is not None:
                        rgb = getattr(getattr(sh_fill, "fore_color", None), "rgb", None)
                        if rgb:
                            hx = f"#{str(rgb)}"
                            if area_frac >= 0.55:
                                bg_hex_candidates.append(hx)
                            else:
                                accent_hex_candidates.append(hx)
                except Exception:
                    pass
                if area_frac >= 0.55 or h <= 0.18 or w <= 0.18:
                    protected_zones.append({
                        "slide_index": s_idx,
                        "shape_name": getattr(shape, "name", f"deco_{sh_idx}"),
                        "reason": "backdrop_or_decorative",
                        "bbox_in": {"left": left, "top": top, "width": w, "height": h},
                    })
                continue

            raw_txt = shape.text_frame.text.strip()
            shape_tags = PLACEHOLDER_TAG_RE.findall(raw_txt)
            tags_found.extend(shape_tags)

            # Extract font + color DNA from first non-empty runs
            f_pt = 15.0
            for p in shape.text_frame.paragraphs:
                for run in p.runs:
                    if run.font.name:
                        font_names[run.font.name] = font_names.get(run.font.name, 0) + 1
                    if run.font.size:
                        f_pt = round(float(run.font.size.pt), 1)
                    try:
                        rgb = getattr(getattr(run.font, "color", None), "rgb", None)
                        if rgb:
                            text_hex_candidates.append(f"#{str(rgb)}")
                    except Exception:
                        pass

            # Footer / Slide number -> protected read-only
            if any(tok in ph_type_str for tok in ("footer", "slide_number", "date")) or (
                top >= slide_h * 0.87 and h <= 0.6 and len(raw_txt.split()) <= 10 and not shape_tags
            ):
                protected_zones.append({
                    "slide_index": s_idx,
                    "shape_name": getattr(shape, "name", f"footer_{sh_idx}"),
                    "reason": "footer_or_page_number",
                    "bbox_in": {"left": left, "top": top, "width": w, "height": h},
                })
                continue

            if "title" in ph_type_str and "sub" not in ph_type_str:
                role = "title"
            elif "sub" in ph_type_str:
                role = "subtitle"
            elif top < slide_h * 0.25 and (f_pt >= 20.0 or len(raw_txt.split()) <= 12):
                role = "title"
            elif s_idx == 0 and f_pt <= 18.0 and top >= slide_h * 0.42:
                role = "subtitle"
            elif "\n" in raw_txt or "•" in raw_txt or len(shape.text_frame.paragraphs) > 1 or h >= 2.2:
                role = "bullets"
            else:
                role = "body"

            if role == "title":
                heading_sizes.append(f_pt)
            else:
                body_sizes.append(f_pt)

            cap = _estimate_capacity(w, h, f_pt)
            sl_rec = {
                "slot_id": f"s{s_idx + 1}_{role}_{sh_idx}",
                "role": role,
                "slide_index": s_idx,
                "shape_index": sh_idx,
                "shape_name": getattr(shape, "name", f"shape_{sh_idx}"),
                "bbox_in": {"left": left, "top": top, "width": w, "height": h},
                "font_size_pt": f_pt,
                "capacity": cap,
                "tags": shape_tags,
                "sample_text": raw_txt[:80],
                "is_placeholder": is_ph,
            }
            slots.append(sl_rec)
            s_slots.append(sl_rec)

        arch = _classify_pptx_slide_archetype(s_idx, total_slides, s_slots, has_img_frame)
        slide_archetypes.append({
            "slide_index": s_idx,
            "archetype": arch,
            "slot_ids": [x["slot_id"] for x in s_slots],
        })

    bg_hex = bg_hex_candidates[0] if bg_hex_candidates else "#FAF8F4"
    polarity = "dark" if _rel_luminance(bg_hex) < 0.45 else "light"
    default_txt = "#E9E5DB" if polarity == "dark" else "#181A18"
    text_hex = text_hex_candidates[0] if text_hex_candidates else default_txt
    accent_hex = accent_hex_candidates[0] if accent_hex_candidates else ("#C8AA76" if polarity == "dark" else "#2F5D46")
    surface_hex = accent_hex_candidates[1] if len(accent_hex_candidates) > 1 else ("#202420" if polarity == "dark" else "#F1EDE4")
    top_font = max(font_names.items(), key=lambda kv: kv[1])[0] if font_names else "Segoe UI"

    if tags_found:
        tmode = "jinja_tags"
    elif has_master_placeholders:
        tmode = "master_placeholders"
    else:
        tmode = "untagged_archetypes"

    return {
        "doc_type": "pptx",
        "template_mode": tmode,
        "page_count": total_slides,
        "size_in": {"width": slide_w, "height": slide_h},
        "tags": list(dict.fromkeys(tags_found)),
        "slots": slots,
        "slide_archetypes": slide_archetypes,
        "protected_zones": protected_zones,
        "design_dna": {
            "polarity": polarity,
            "bg_hex": bg_hex,
            "surface_hex": surface_hex,
            "accent_hex": accent_hex,
            "text_hex": text_hex,
            "muted_hex": "#92978F" if polarity == "dark" else "#66625A",
            "heading_font": top_font,
            "body_font": top_font,
            "heading_size_pt": round(sum(heading_sizes) / len(heading_sizes), 1) if heading_sizes else 26.0,
            "body_size_pt": round(sum(body_sizes) / len(body_sizes), 1) if body_sizes else 15.0,
            "palette_hexes": list(dict.fromkeys(bg_hex_candidates + accent_hex_candidates + text_hex_candidates))[:8],
        },
    }


def _inspect_docx_template(path: Path) -> dict[str, Any]:
    from docx import Document

    doc = Document(str(path))
    sec0 = doc.sections[0]
    w_in = round(float(sec0.page_width) / 914400.0, 2) if sec0.page_width is not None else 8.5
    h_in = round(float(sec0.page_height) / 914400.0, 2) if sec0.page_height is not None else 11.0
    margins = {
        "top": round(float(sec0.top_margin) / 914400.0, 2) if sec0.top_margin is not None else 1.0,
        "bottom": round(float(sec0.bottom_margin) / 914400.0, 2) if sec0.bottom_margin is not None else 1.0,
        "left": round(float(sec0.left_margin) / 914400.0, 2) if sec0.left_margin is not None else 1.0,
        "right": round(float(sec0.right_margin) / 914400.0, 2) if sec0.right_margin is not None else 1.0,
    }

    slots: list[dict[str, Any]] = []
    protected_zones: list[dict[str, Any]] = []
    tags_found: list[str] = []
    font_names: dict[str, int] = {}
    accent_hexes: list[str] = []
    heading_styles: list[str] = []

    for s_idx, sec in enumerate(doc.sections):
        if any(p.text.strip() for p in sec.header.paragraphs) or sec.header._element.xpath(".//w:drawing"):
            protected_zones.append({"section_index": s_idx, "reason": "document_header_or_crest"})
        if any(p.text.strip() for p in sec.footer.paragraphs):
            protected_zones.append({"section_index": s_idx, "reason": "document_footer"})
        for p in list(sec.header.paragraphs) + list(sec.footer.paragraphs):
            tags_found.extend(PLACEHOLDER_TAG_RE.findall(p.text or ""))

    content_w = max(3.5, w_in - margins["left"] - margins["right"])
    for p_idx, p in enumerate(doc.paragraphs):
        txt = (p.text or "").strip()
        if p._element.xpath(".//w:drawing") and not txt:
            protected_zones.append({"paragraph_index": p_idx, "reason": "embedded_cover_or_brand_image"})
            continue
        style_nm = str(getattr(p.style, "name", "Normal") or "Normal")
        p_tags = PLACEHOLDER_TAG_RE.findall(txt)
        tags_found.extend(p_tags)
        for r in p.runs:
            if r.font.name:
                font_names[r.font.name] = font_names.get(r.font.name, 0) + 1
            try:
                if r.font.color and r.font.color.rgb:
                    accent_hexes.append(f"#{str(r.font.color.rgb)}")
            except Exception:
                pass
        if "heading" in style_nm.lower() or "title" in style_nm.lower():
            heading_styles.append(style_nm)
            slots.append({
                "slot_id": f"p_{p_idx}_heading",
                "role": "section_heading",
                "style": style_nm,
                "paragraph_index": p_idx,
                "capacity": _estimate_capacity(content_w, 0.5, 15.0),
                "tags": p_tags,
                "sample_text": txt[:80],
            })
        elif p_tags or len(txt.split()) >= 4:
            slots.append({
                "slot_id": f"p_{p_idx}_body",
                "role": "body",
                "style": style_nm,
                "paragraph_index": p_idx,
                "capacity": _estimate_capacity(content_w, 2.0, 11.0),
                "tags": p_tags,
                "sample_text": txt[:80],
            })

    for t_idx, tbl in enumerate(doc.tables):
        t_tags: list[str] = []
        for row in tbl.rows:
            for cell in row.cells:
                t_tags.extend(PLACEHOLDER_TAG_RE.findall(cell.text or ""))
        tags_found.extend(t_tags)
        slots.append({
            "slot_id": f"tbl_{t_idx}",
            "role": "table",
            "table_index": t_idx,
            "rows": len(tbl.rows),
            "cols": len(tbl.columns) if tbl.rows else 0,
            "capacity": {"max_words": 160, "max_lines": max(2, len(tbl.rows)), "max_chars_per_line": 40},
            "tags": list(dict.fromkeys(t_tags)),
        })

    top_font = max(font_names.items(), key=lambda kv: kv[1])[0] if font_names else "Segoe UI"
    tmode = "jinja_tags" if tags_found else "untagged_styles"
    return {
        "doc_type": "docx",
        "template_mode": tmode,
        "page_count": max(1, len(doc.sections)),
        "size_in": {"width": w_in, "height": h_in},
        "margins_in": margins,
        "named_styles": list(dict.fromkeys(heading_styles))[:10],
        "tags": list(dict.fromkeys(tags_found)),
        "slots": slots,
        "protected_zones": protected_zones,
        "design_dna": {
            "polarity": "light",
            "bg_hex": "#FFFFFF",
            "surface_hex": "#F5F3EE",
            "accent_hex": next((c for c in accent_hexes if c not in ("#000000", "#111111")), "#2F5D46"),
            "text_hex": "#181A18",
            "muted_hex": "#66625A",
            "heading_font": top_font,
            "body_font": top_font,
            "heading_size_pt": 16.0,
            "body_size_pt": 10.5,
            "margins_in": margins,
            "palette_hexes": list(dict.fromkeys(accent_hexes))[:6],
        },
    }


def _inspect_pdf_template(path: Path) -> dict[str, Any]:
    import pypdf

    reader = pypdf.PdfReader(str(path))
    pages = len(reader.pages)
    if pages == 0:
        raise ValueError(f"PDF template '{path.name}' contains 0 pages.")
    first = reader.pages[0]
    w_pt = float(first.mediabox.width)
    h_pt = float(first.mediabox.height)
    w_in = round(w_pt / 72.0, 2)
    h_in = round(h_pt / 72.0, 2)

    fields = reader.get_fields() or {}
    slots: list[dict[str, Any]] = []
    protected_zones: list[dict[str, Any]] = []

    if fields:
        tmode = "acroform"
        for fname, fmeta in fields.items():
            slots.append({
                "slot_id": f"field_{fname}",
                "role": "form_field",
                "field_name": str(fname),
                "field_type": str((fmeta or {}).get("/FT") or "/Tx"),
                "capacity": {"max_words": 40, "max_lines": 2, "max_chars_per_line": 60},
                "tags": [str(fname)],
            })
        protected_zones.append({"reason": "pdf_static_form_layout", "pages": pages})
    else:
        total_words = sum(len(((p.extract_text() or "").strip()).split()) for p in reader.pages[:4])
        if pages == 1 and total_words <= 45:
            tmode = "stationery_letterhead"
            protected_zones.append({"page_index": 0, "reason": "locked_letterhead_stationery"})
            slots.append({
                "slot_id": "letterhead_body",
                "role": "body",
                "capacity": _estimate_capacity(max(4.0, w_in - 2.0), max(5.0, h_in - 2.5), 10.5),
                "tags": [],
            })
        else:
            tmode = "visual_reference"
            slots.append({
                "slot_id": "reflow_document_body",
                "role": "body",
                "capacity": _estimate_capacity(max(4.0, w_in - 1.8), max(6.0, h_in - 1.8), 10.5),
                "tags": [],
            })

    return {
        "doc_type": "pdf",
        "template_mode": tmode,
        "page_count": pages,
        "size_in": {"width": w_in, "height": h_in},
        "tags": list(fields.keys()) if fields else [],
        "slots": slots,
        "protected_zones": protected_zones,
        "design_dna": {
            "polarity": "light",
            "bg_hex": "#FFFFFF",
            "surface_hex": "#F4F1EA",
            "accent_hex": "#2F5D46",
            "text_hex": "#181A18",
            "muted_hex": "#66625A",
            "heading_font": "Segoe UI",
            "body_font": "Segoe UI",
            "heading_size_pt": 18.0,
            "body_size_pt": 10.5,
            "margins_in": {"top": 1.2 if tmode == "stationery_letterhead" else 0.85, "bottom": 0.9, "left": 0.95, "right": 0.95},
            "palette_hexes": ["#2F5D46", "#8C6D3F", "#181A18"],
        },
    }


def compile_template_blueprint(file_path: str | Path, *, name: str = "") -> dict[str, Any]:
    """Compile a deterministic Template Blueprint + Design DNA from a .pptx, .docx, or .pdf file."""
    p = Path(file_path)
    if not p.exists() or not p.is_file():
        raise FileNotFoundError(f"Template file not found: {p}")
    ext = p.suffix.lower().lstrip(".")
    if ext == "pptx":
        bp = _inspect_pptx_template(p)
    elif ext == "docx":
        bp = _inspect_docx_template(p)
    elif ext == "pdf":
        bp = _inspect_pdf_template(p)
    else:
        raise ValueError(f"Unsupported template format '.{ext}' (supported: .pptx, .docx, .pdf).")

    bp["name"] = (name or p.stem).strip()[:120]
    bp["file_path"] = str(p.resolve())
    bp["slot_count"] = len(bp.get("slots") or [])
    bp["protected_count"] = len(bp.get("protected_zones") or [])
    return bp


# ─── Anti-Overflow Guard & Placeholder Scrubber ──────────────────────────────

def scrub_placeholder_text(text: str) -> str:
    """Remove leftover template placeholder artifacts and collapse redundant whitespace cleanly."""
    cleaned = str(text or "")
    cleaned = PLACEHOLDER_TAG_RE.sub("", cleaned)
    cleaned = LEFTOVER_JUNK_RE.sub("", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def fit_slides_to_slot_budgets(
    slides_data: list[dict[str, Any]],
    *,
    max_bullets_per_slide: int = 6,
    max_words_per_bullet: int = 24,
    max_slide_words: int = 115,
    exact_slide_limit: int | None = None,
) -> list[dict[str, Any]]:
    """
    Measured box-fit layout planner for presentation slides:
      - Assigns/preserves immutable slide_id and keeps visuals/diagrams bound to owning slide records
      - Condenses only at complete sentence boundaries when rigid exact_slide_limit applies
        (NEVER truncates mid-sentence or mid-clause)
      - Dynamically steps font size (15.0 -> 14.0 -> 13.0 -> 12.0 pt) using glyph measurements
      - Splits overflow cleanly between complete bullets onto continuation slides (`(cont.)`)
        when slide count is flexible, preserving omitted detail in Speaker Notes.
    """
    from core.doc_formatting import (
        condense_at_sentence_boundary,
        fit_pptx_callout_box,
        measure_pptx_text_block,
        rich_text_to_plain_unicode,
    )

    fitted: list[dict[str, Any]] = []
    can_split = exact_slide_limit is None or len(slides_data) < (exact_slide_limit - 1)

    for s_idx, s in enumerate(slides_data, start=1):
        base_id = str(s.get("slide_id") or f"slide_{s_idx}")
        raw_title = rich_text_to_plain_unicode(scrub_placeholder_text(s.get("title") or "")) or "Overview"
        raw_pts = [scrub_placeholder_text(p) for p in (s.get("points") or s.get("bullets") or [])]
        raw_pts = [p for p in raw_pts if p]
        raw_callouts = [scrub_placeholder_text(c) for c in (s.get("callouts") or []) if scrub_placeholder_text(c)]
        raw_eqs = [str(e).strip() for e in (s.get("display_equations") or []) if str(e).strip()]
        notes = scrub_placeholder_text(s.get("notes") or "")
        overflow_notes: list[str] = list(s.get("overflow_notes") or [])

        visual_kind = str(s.get("visual_kind") or "none")
        visual_query = str(s.get("visual_query") or "")
        visual_spec = s.get("visual_spec")
        attached_img = s.get("attached_image")
        has_visual = bool(attached_img or (visual_kind in ("web_photo", "vector_diagram") and (visual_query or visual_spec)))
        if len(raw_pts) >= 2 and not has_visual and s.get("reserve_visual_width"):
            has_visual = True

        # Fit callouts first so bullet box budget reserves exact measured callout height
        fitted_callouts: list[str] = []
        callout_h_in = 0.0
        callout_font_pt = 12.0
        if raw_callouts:
            callout_w_in = (6.05 if has_visual else 11.63) - 0.65
            co_fit = fit_pptx_callout_box(raw_callouts[0], callout_w_in)
            if co_fit["text"]:
                fitted_callouts = [co_fit["text"]]
                callout_h_in = float(co_fit["box_height_in"])
                callout_font_pt = float(co_fit["font_size_pt"])
                if co_fit.get("overflow_note") and co_fit["overflow_note"] not in overflow_notes:
                    overflow_notes.append(co_fit["overflow_note"])

        # Inner text box dimensions on our 13.333" x 7.5" widescreen grid (6.48 - 1.90 = 4.58" max card body)
        text_w_in = 5.45 if has_visual else 11.0
        base_text_h_in = 4.50
        if fitted_callouts:
            base_text_h_in -= (callout_h_in + 0.14)
        if raw_eqs:
            base_text_h_in -= 1.02
        base_text_h_in = max(1.8, base_text_h_in)

        # Normalize extremely dense paragraphs at complete sentence boundaries only when rigid limit forces it
        norm_pts: list[str] = []
        for pt in raw_pts:
            plain_wc = len(rich_text_to_plain_unicode(pt).split())
            if not can_split and plain_wc > max_words_per_bullet + 6:
                compacted = condense_at_sentence_boundary(pt, max_words_per_bullet + 4)
                if len(rich_text_to_plain_unicode(compacted).split()) < plain_wc:
                    overflow_notes.append(rich_text_to_plain_unicode(pt))
                norm_pts.append(compacted)
            else:
                norm_pts.append(pt)

        cap_font_pt = float(s["_cap_font_size_pt"]) if s.get("_cap_font_size_pt") else None

        def _pick_font_size(pts_chunk: list[str], h_in: float) -> tuple[float, bool]:
            cand_sizes = (14.5, 13.5, 12.5, 12.0) if has_visual else (15.5, 14.5, 13.5, 12.5, 12.0)
            if cap_font_pt is not None:
                cand_sizes = tuple(f for f in cand_sizes if f <= cap_font_pt) or (12.0,)
            for fsz in cand_sizes:
                m = measure_pptx_text_block(
                    pts_chunk,
                    text_w_in,
                    h_in,
                    fsz,
                    font_name="Segoe UI",
                    space_before_pt=7.0 if has_visual else 8.0,
                    line_spacing=1.18,
                    bullet_prefix=True,
                )
                if m["fits"]:
                    return fsz, True
            return 12.0, False

        def _make_record(
            *,
            sid: str,
            stitle: str,
            chunk: list[str],
            fsz: float,
            is_parent: bool,
            extra_notes: list[str],
        ) -> dict[str, Any]:
            rec = {
                "slide_id": sid,
                "title": stitle,
                "points": chunk,
                "callouts": fitted_callouts if is_parent else [],
                "callout_height_in": callout_h_in if (is_parent and fitted_callouts) else 0.72,
                "callout_font_pt": callout_font_pt if (is_parent and fitted_callouts) else 12.0,
                "display_equations": raw_eqs if is_parent else [],
                "notes": notes if is_parent else "",
                "overflow_notes": extra_notes,
                "font_size_pt": max(12.0, fsz),
                "visual_kind": visual_kind if is_parent else "none",
                "visual_query": visual_query if is_parent else "",
                "visual_spec": visual_spec if is_parent else None,
                "attached_image": attached_img if is_parent else None,
            }
            if s.get("speaker_tag"):
                rec["speaker_tag"] = s["speaker_tag"]
            return rec

        fsz_all, fits_all = _pick_font_size(norm_pts, base_text_h_in)
        over_bullet_cap = len(norm_pts) > max_bullets_per_slide
        if fits_all and not over_bullet_cap:
            fitted.append(_make_record(
                sid=base_id,
                stitle=raw_title,
                chunk=norm_pts,
                fsz=fsz_all,
                is_parent=True,
                extra_notes=overflow_notes,
            ))
            continue

        if can_split and len(norm_pts) >= 2:
            # Partition bullets greedily at measured height + bullet count ceiling cleanly
            chunks: list[list[str]] = []
            cur_chunk: list[str] = []
            for pt in norm_pts:
                trial = cur_chunk + [pt]
                # Parent slide may hold visual/callout/eq; continuation slides get full 11.0" width & full 4.42" height
                is_first = len(chunks) == 0
                w_use = text_w_in if is_first else 11.0
                h_use = base_text_h_in if is_first else 4.42
                cap_bullets = max_bullets_per_slide if is_first else (max_bullets_per_slide + 1)
                m_try = measure_pptx_text_block(
                    trial,
                    w_use,
                    h_use,
                    12.0,
                    font_name="Segoe UI",
                    space_before_pt=7.0 if (is_first and has_visual) else 8.0,
                    line_spacing=1.18,
                    bullet_prefix=True,
                )
                if cur_chunk and (len(trial) > cap_bullets or not m_try["fits"]):
                    chunks.append(cur_chunk)
                    cur_chunk = [pt]
                else:
                    cur_chunk = trial
            if cur_chunk:
                chunks.append(cur_chunk)

            for idx_c, chunk in enumerate(chunks):
                is_first = idx_c == 0
                suffix = "" if is_first else (f" (cont. {idx_c})" if len(chunks) > 2 else " (cont.)")
                sid = base_id if is_first else f"{base_id}_c{idx_c}"
                w_use = text_w_in if is_first else 11.0
                h_use = base_text_h_in if is_first else 4.42
                fsz_c, _ = _pick_font_size(chunk, h_use) if is_first else (
                    next(
                        (
                            f for f in (15.5, 14.5, 13.5, 12.5, 12.0)
                            if measure_pptx_text_block(chunk, w_use, h_use, f, bullet_prefix=True)["fits"]
                        ),
                        12.0,
                    ),
                    True,
                )
                fitted.append(_make_record(
                    sid=sid,
                    stitle=f"{raw_title}{suffix}",
                    chunk=chunk,
                    fsz=fsz_c,
                    is_parent=is_first,
                    extra_notes=overflow_notes if is_first else [],
                ))
        else:
            # Rigid slide budget: select complete bullets that fit within 12.0pt box, moving omitted bullets to Speaker Notes
            kept_pts: list[str] = []
            dropped_pts: list[str] = list(overflow_notes)
            for pt in norm_pts[:max_bullets_per_slide]:
                trial = kept_pts + [pt]
                m_try = measure_pptx_text_block(
                    trial,
                    text_w_in,
                    base_text_h_in,
                    12.0,
                    font_name="Segoe UI",
                    space_before_pt=7.0 if has_visual else 8.0,
                    line_spacing=1.18,
                    bullet_prefix=True,
                )
                if m_try["fits"] or not kept_pts:
                    kept_pts = trial
                else:
                    dropped_pts.append(rich_text_to_plain_unicode(pt))
            for rem_pt in norm_pts[max_bullets_per_slide:]:
                dropped_pts.append(rich_text_to_plain_unicode(rem_pt))
            fsz_k, _ = _pick_font_size(kept_pts, base_text_h_in)
            fitted.append(_make_record(
                sid=base_id,
                stitle=raw_title,
                chunk=kept_pts,
                fsz=fsz_k,
                is_parent=True,
                extra_notes=dropped_pts,
            ))

    if exact_slide_limit and exact_slide_limit >= 2:
        max_content = exact_slide_limit - 1
        if len(fitted) > max_content:
            omitted = fitted[max_content:]
            fitted = fitted[:max_content]
            if fitted:
                target_notes = list(fitted[-1].get("overflow_notes") or [])
                for om in omitted:
                    om_pts = "; ".join(rich_text_to_plain_unicode(pt) for pt in (om.get("points") or []) if pt)
                    note_txt = f"[Truncated to fit {exact_slide_limit}-slide limit — omitted '{om.get('title', 'Slide')}']"
                    if om_pts:
                        note_txt += f": {om_pts}"
                    target_notes.append(note_txt)
                fitted[-1]["overflow_notes"] = target_notes
    return fitted


def post_render_qa_audit(
    file_path: str | Path,
    doc_type: str,
    *,
    template_mode: bool = False,
    code_blocks: list[str] | None = None,
) -> tuple[bool, list[str]]:
    """
    Fail-closed on-disk QA audit across .pptx, .docx, and .pdf:
      1. File exists & non-empty
      2. Zero placeholder junk or unreplaced {{tags}}
      3. Zero raw LaTeX delimiters/commands or raw Markdown tokens inside XML runs / extracted text
      4. Zero mid-sentence truncation artifacts (dangling connectors, unfinished clauses)
      5. Clean short filename/title/running header (zero prompt leakage; <=45 char single-line header)
      6. Measured bounding-box fit & zero inter-shape overlap on .pptx slides
      7. Embedded media relationships resolve to non-empty decodable image bytes via Pillow
    """
    import io
    import zipfile
    from PIL import Image
    from core.doc_formatting import (
        detect_raw_markup_leaks,
        has_dangling_clause_ending,
        has_prompt_leakage,
        inspect_pptx_slide_geometry,
    )

    p = Path(file_path)
    issues: list[str] = []
    if not p.exists() or p.stat().st_size == 0:
        return False, ["Output file does not exist or is zero bytes."]
    ext = (doc_type or p.suffix.lstrip(".")).lower()

    stem_leak, stem_reason = has_prompt_leakage(p.stem.replace("_", " "))
    if stem_leak:
        issues.append(f"Filename leaked prompt instructions: {stem_reason}")

    texts: list[str] = []
    non_code_texts: list[str] = []
    prose_segments: list[str] = []
    media_issues: list[str] = []
    vector_media_exts = {".svg", ".emf", ".wmf"}

    try:
        if ext == "pptx":
            from pptx import Presentation

            prs = Presentation(str(p))
            slide_w_in = float(prs.slide_width) / 914400.0
            slide_h_in = float(prs.slide_height) / 914400.0

            with zipfile.ZipFile(str(p), "r") as zf:
                media_names = [nm for nm in zf.namelist() if nm.startswith("ppt/media/")]
                for nm in media_names:
                    try:
                        raw_b = zf.read(nm)
                        if not raw_b:
                            media_issues.append(f"Empty embedded PPTX media: {nm}")
                            continue
                        if Path(nm).suffix.lower() in vector_media_exts:
                            continue
                        with Image.open(io.BytesIO(raw_b)) as im:
                            im.verify()
                    except Exception as me:
                        media_issues.append(f"Corrupt embedded PPTX media '{nm}': {me}")

            for s_idx, s in enumerate(prs.slides, start=1):
                geom_issues = inspect_pptx_slide_geometry(s, slide_w_in, slide_h_in, template_mode=template_mode)
                for gi in geom_issues:
                    issues.append(f"Slide {s_idx}: {gi}")

                for sh in s.shapes:
                    if not sh.has_text_frame:
                        continue
                    t = sh.text_frame.text.strip()
                    if not t:
                        continue
                    texts.append(t)
                    runs_all = [r for para in sh.text_frame.paragraphs for r in para.runs]
                    is_code = bool(runs_all) and all((getattr(r.font, "name", "") or "").lower() == "consolas" for r in runs_all)
                    if not is_code:
                        non_code_texts.append(t)
                        for leak in detect_raw_markup_leaks(t):
                            issues.append(f"Slide {s_idx} {leak}")
                        for para in sh.text_frame.paragraphs:
                            pt_s = (para.text or "").strip()
                            if pt_s:
                                prose_segments.append(pt_s)
                if s.has_notes_slide and s.notes_slide.notes_text_frame:
                    nt = (s.notes_slide.notes_text_frame.text or "").strip()
                    if nt:
                        for leak in detect_raw_markup_leaks(nt):
                            issues.append(f"Slide {s_idx} notes {leak}")

        elif ext == "docx":
            from docx import Document

            with zipfile.ZipFile(str(p), "r") as zf:
                media_names = [nm for nm in zf.namelist() if nm.startswith("word/media/")]
                for nm in media_names:
                    try:
                        raw_b = zf.read(nm)
                        if not raw_b:
                            media_issues.append(f"Empty embedded DOCX media: {nm}")
                            continue
                        if Path(nm).suffix.lower() in vector_media_exts:
                            continue
                        with Image.open(io.BytesIO(raw_b)) as im:
                            im.verify()
                    except Exception as me:
                        media_issues.append(f"Corrupt embedded DOCX media '{nm}': {me}")

            doc = Document(str(p))
            for para in doc.paragraphs:
                pt = (para.text or "").strip()
                if not pt:
                    continue
                texts.append(pt)
                runs_all = list(para.runs)
                is_code = bool(runs_all) and all((getattr(r.font, "name", "") or "").lower() == "consolas" for r in runs_all)
                if not is_code:
                    non_code_texts.append(pt)
                    for leak in detect_raw_markup_leaks(pt):
                        issues.append(f"DOCX paragraph {leak}")
                    style_nm = str(getattr(para.style, "name", "") or "").lower()
                    if "heading" not in style_nm and "title" not in style_nm:
                        prose_segments.append(pt)
            for sec in doc.sections:
                for container in (sec.header, sec.footer):
                    for para in container.paragraphs:
                        pt = (para.text or "").strip()
                        if pt:
                            texts.append(pt)
                            non_code_texts.append(pt)
                            leaked_h, reason_h = has_prompt_leakage(pt)
                            if leaked_h:
                                issues.append(f"DOCX header/footer prompt leakage: {reason_h}")
            for tbl in doc.tables:
                for row in tbl.rows:
                    for cell in row.cells:
                        ct = cell.text.strip()
                        if ct:
                            texts.append(ct)
                            non_code_texts.append(ct)
                            for leak in detect_raw_markup_leaks(ct):
                                issues.append(f"DOCX table {leak}")

        elif ext == "pdf":
            import pypdf

            code_lines = {
                re.sub(r"\s+", " ", ln.strip())
                for blk in (code_blocks or [])
                for ln in str(blk or "").splitlines()
                if ln.strip() and len(ln.strip()) >= 4
            }
            code_blobs = [
                re.sub(r"\s+", "", str(blk))
                for blk in (code_blocks or [])
                if len(re.sub(r"\s+", "", str(blk))) >= 12
            ]

            def _strip_pdf_code_lines(page_text: str) -> str:
                lines = page_text.splitlines()
                if not lines:
                    return ""
                drop = [
                    re.sub(r"\s+", " ", ln.strip()) in code_lines
                    for ln in lines
                ]
                if code_blobs:
                    compacts = [re.sub(r"\s+", "", ln) for ln in lines]
                    for blob in code_blobs:
                        i = 0
                        while i < len(lines):
                            if not compacts[i]:
                                i += 1
                                continue
                            # 1. Exact contiguous full code-block span (handles Chromium soft-wrapping inside <pre>)
                            if blob.startswith(compacts[i]):
                                acc = compacts[i]
                                j = i
                                matched_end = i if acc == blob else -1
                                while j + 1 < len(lines) and len(acc) < len(blob):
                                    nxt = compacts[j + 1]
                                    if not nxt:
                                        j += 1
                                        continue
                                    cand = acc + nxt
                                    if blob.startswith(cand):
                                        acc = cand
                                        j += 1
                                        if acc == blob:
                                            matched_end = j
                                            break
                                    else:
                                        break
                                if matched_end >= i:
                                    for k in range(i, matched_end + 1):
                                        drop[k] = True
                                    i = matched_end + 1
                                    continue
                                if len(acc) >= 12 and (j > i or len(acc) >= 24):
                                    # Partial prefix at bottom of a page break
                                    for k in range(i, j + 1):
                                        drop[k] = True
                                    i = j + 1
                                    continue
                            # 2. Continuation chunk from a previous page break (suffix or long interior substring)
                            if not drop[i] and len(compacts[i]) >= 8 and compacts[i] in blob:
                                acc = compacts[i]
                                j = i
                                while j + 1 < len(lines):
                                    nxt = compacts[j + 1]
                                    if not nxt:
                                        j += 1
                                        continue
                                    cand = acc + nxt
                                    if cand in blob:
                                        acc = cand
                                        j += 1
                                    else:
                                        break
                                if (blob.endswith(acc) and len(acc) >= 12) or len(acc) >= 48:
                                    for k in range(i, j + 1):
                                        drop[k] = True
                                    i = j + 1
                                    continue
                            i += 1
                return "\n".join(ln for idx, ln in enumerate(lines) if not drop[idx])

            reader = pypdf.PdfReader(str(p))
            if len(reader.pages) == 0:
                return False, ["PDF output contains 0 pages."]
            for pg_i, pg in enumerate(reader.pages, start=1):
                t = (pg.extract_text() or "").strip()
                if t:
                    texts.append(t)
                    scan_t = _strip_pdf_code_lines(t) if (code_lines or code_blobs) else t
                    non_code_texts.append(scan_t)
                    for leak in detect_raw_markup_leaks(scan_t):
                        # PDF Studio renders KaTeX glyphs; flag unrendered raw LaTeX/Markdown leaks outside code blocks
                        if leak.startswith("Raw LaTeX:") or leak.startswith("Raw Markdown: **") or leak.startswith("Raw Markdown: ##"):
                            issues.append(f"PDF page {pg_i} {leak}")
    except Exception as e:
        return False, [f"Failed reopening {ext.upper()} for QA audit: {e}"]

    joined = "\n".join(non_code_texts)
    if LEFTOVER_JUNK_RE.search(joined):
        m = LEFTOVER_JUNK_RE.search(joined)
        issues.append(f"Leftover placeholder junk detected: '{m.group(0)}'")
    unreplaced = PLACEHOLDER_TAG_RE.findall(joined)
    if unreplaced:
        issues.append(f"Unreplaced template tags remaining: {', '.join(unreplaced[:5])}")

    for seg in prose_segments:
        trunc, t_reason = has_dangling_clause_ending(seg)
        if trunc:
            issues.append(f"Mid-sentence truncation detected: {t_reason}")
            break

    issues.extend(media_issues)
    # Deduplicate preserving order cleanly
    deduped = list(dict.fromkeys(issues))
    return len(deduped) == 0, deduped
