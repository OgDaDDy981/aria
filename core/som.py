"""
ARIA — On-Demand Set-of-Mark (SoM) Visual Grounding Helper
Draws high-contrast numbered region badges ([1]..[N]) onto cropped viewport/window
screenshots strictly on demand (never continuous polling) and cleans up temporary
artifacts so qwen3.5:4b selects verified mark indices rather than guessing pixels.
"""

from __future__ import annotations

import io
import json
import math
import re
from pathlib import Path
from typing import Any


def render_som_overlay(
    image_bytes: bytes,
    regions: list[dict[str, Any]],
    *,
    max_tags: int = 36,
) -> tuple[bytes, list[dict[str, Any]]]:
    """
    Annotate interactive bounding boxes with numbered [1]..[N] Set-of-Mark badges.
    Returns (png_bytes, normalized_marks). Zero persistent files written.
    """
    from PIL import Image, ImageDraw, ImageFont

    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    draw = ImageDraw.Draw(img)
    width, height = img.size

    try:
        font = ImageFont.truetype("arial.ttf", 12)
    except Exception:
        font = ImageFont.load_default()

    marks: list[dict[str, Any]] = []
    for raw in regions:
        if len(marks) >= max_tags:
            break
        bbox = raw.get("bbox")
        if not bbox or len(bbox) != 4:
            continue
        try:
            x1, y1, x2, y2 = [int(round(float(v))) for v in bbox]
        except Exception:
            continue
        x1 = max(0, min(width - 2, x1))
        y1 = max(0, min(height - 2, y1))
        x2 = max(x1 + 1, min(width - 1, x2))
        y2 = max(y1 + 1, min(height - 1, y2))
        if (x2 - x1) < 6 or (y2 - y1) < 6:
            continue

        idx = len(marks) + 1
        cx = int((x1 + x2) / 2)
        cy = int((y1 + y2) / 2)
        tag = f"[{idx}]"

        # High-contrast Obsidian (#141614) + Champagne (#C8AA76) outline & pill
        draw.rectangle([x1, y1, x2, y2], outline=(20, 22, 20), width=3)
        draw.rectangle([x1, y1, x2, y2], outline=(200, 170, 118), width=2)
        try:
            tb = draw.textbbox((0, 0), tag, font=font)
            tw, th = max(16, tb[2] - tb[0]), max(12, tb[3] - tb[1])
        except Exception:
            tw, th = len(tag) * 7 + 4, 14
        bx1 = max(0, min(width - tw - 8, x1))
        by1 = max(0, y1 - th - 6) if y1 >= th + 6 else y1
        draw.rectangle([bx1, by1, bx1 + tw + 6, by1 + th + 4], fill=(20, 22, 20), outline=(200, 170, 118), width=1)
        draw.text((bx1 + 3, by1 + 2), tag, fill=(233, 229, 219), font=font)

        marks.append({
            "index": idx,
            "id": str(raw.get("id") or f"som-{idx}"),
            "role": str(raw.get("role") or "control")[:32],
            "name": str(raw.get("name") or "")[:96],
            "bbox": [x1, y1, x2, y2],
            "center": [cx, cy],
        })

    out_buf = io.BytesIO()
    img.save(out_buf, format="PNG")
    return out_buf.getvalue(), marks


def format_som_legend(marks: list[dict[str, Any]], *, max_items: int = 36) -> str:
    """Build a compact structured legend mapping [index] -> role, name, coords."""
    lines: list[str] = []
    for m in marks[:max_items]:
        idx = int(m.get("index", 0))
        role = str(m.get("role") or "control")
        name = str(m.get("name") or "").strip()
        label_part = f'"{name}"' if name else "<unlabeled>"
        cx, cy = m.get("center") or [0, 0]
        ref = str(m.get("id") or "")
        ref_part = f" ({ref})" if ref else ""
        lines.append(f"[{idx}] {role} {label_part}{ref_part} @({cx},{cy})")
    return "\n".join(lines)


def query_som_recommendation(
    inference_manager: Any,
    annotated_png: bytes,
    marks: list[dict[str, Any]],
    objective: str,
    *,
    cancel_event: Any = None,
) -> dict[str, Any]:
    """
    Ask multimodal vision model strictly for the best matching Set-of-Mark index #N.
    Never invents coordinates; only resolves against provided `marks`.
    """
    if not inference_manager or not marks or not objective.strip():
        return {"index": None, "reason": ""}

    legend = format_som_legend(marks)
    prompt = (
        "You see a screenshot with numbered bounding-box tags [1], [2], ...\n"
        f"USER GOAL: {objective.strip()[:240]}\n"
        f"MARK LEGEND:\n{legend}\n\n"
        "Respond strictly with JSON containing {\"index\": <integer or null>, \"reason\": \"<brief why>\"} "
        "identifying which numbered tag [N] best matches the next interactive control to click."
    )
    try:
        resp = inference_manager.generate_vision(
            prompt,
            annotated_png,
            system_prompt="Return only valid JSON {\"index\": number|null, \"reason\": string}. Never invent pixel coordinates.",
            cancel_event=cancel_event,
        )
    except Exception:
        return {"index": None, "reason": ""}

    if not getattr(resp, "success", False) or not getattr(resp, "text", ""):
        return {"index": None, "reason": ""}

    raw_txt = str(resp.text).strip()
    m_idx = None
    reason = ""
    json_parsed = False
    json_m = re.search(r"\{[\s\S]*?\}", raw_txt)
    if json_m:
        try:
            obj = json.loads(json_m.group(0))
            if isinstance(obj, dict):
                json_parsed = True
                raw_idx = obj.get("index")
                if raw_idx is not None and not isinstance(raw_idx, bool):
                    if isinstance(raw_idx, int):
                        m_idx = raw_idx
                    elif isinstance(raw_idx, str) and re.fullmatch(r"\d+", raw_idx.strip()):
                        m_idx = int(raw_idx.strip())
                reason = str(obj.get("reason") or "")[:180]
        except Exception:
            pass
    if m_idx is None and not json_parsed:
        low_txt = raw_txt.lower()
        refused = bool(re.search(r"\b(?:null|none|no\s+match|not\s+found|not\s+visible|cannot|unable|don't\s+see|absent)\b", low_txt))
        if not refused:
            num_m = re.search(r"\[(\d+)\]", raw_txt)
            if num_m:
                m_idx = int(num_m.group(1))

    valid_ids = {int(m["index"]) for m in marks}
    if m_idx not in valid_ids:
        m_idx = None
    return {"index": m_idx, "reason": reason}


def parse_mai_ui_bbox(
    raw_text: str,
    *,
    width: int = 0,
    height: int = 0,
) -> dict[str, Any]:
    """
    Parse [x1, y1, x2, y2] or coordinate outputs from MAI-UI-2B JSON responses.
    Supports pixel coordinates as well as normalized [0..1] floats.
    """
    txt = str(raw_text or "").strip()
    coords: list[float] | None = None
    reason = ""
    json_m = re.search(r"\{[\s\S]*?\}", txt)
    if json_m:
        try:
            obj = json.loads(json_m.group(0))
            reason = str(obj.get("reason") or "")[:180]
            raw_box = obj.get("bbox") or obj.get("box") or obj.get("rect")
            if isinstance(raw_box, (list, tuple)) and len(raw_box) == 4:
                coords = [float(v) for v in raw_box]
            elif isinstance(obj.get("coordinate") or obj.get("point"), (list, tuple)):
                pt = obj.get("coordinate") or obj.get("point")
                if len(pt) >= 2:
                    px, py = float(pt[0]), float(pt[1])
                    if not (math.isfinite(px) and math.isfinite(py)):
                        coords = None
                    else:
                        if width > 0 and height > 0 and max(abs(px), abs(py)) <= 1.05:
                            px, py = px * width, py * height
                        coords = [px - 8.0, py - 8.0, px + 8.0, py + 8.0]
        except Exception:
            coords = None

    if coords is None:
        arr_m = re.search(
            r"\[\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\]",
            txt,
        )
        if arr_m:
            coords = [float(arr_m.group(i)) for i in range(1, 5)]

    if not coords or not all(math.isfinite(v) for v in coords):
        return {"bbox": None, "center": None, "reason": reason}

    x1, y1, x2, y2 = coords
    # Handle normalized 0..1 coordinates when explicit image dimensions are provided.
    if width > 0 and height > 0 and max(abs(x1), abs(y1), abs(x2), abs(y2)) <= 1.05:
        x1, x2 = x1 * width, x2 * width
        y1, y2 = y1 * height, y2 * height

    if x2 < x1:
        x1, x2 = x2, x1
    if y2 < y1:
        y1, y2 = y2, y1

    ix1, iy1, ix2, iy2 = int(round(x1)), int(round(y1)), int(round(x2)), int(round(y2))
    if width > 0:
        ix1 = max(0, min(width - 1, ix1))
        ix2 = max(ix1 + 1, min(width, ix2))
    if height > 0:
        iy1 = max(0, min(height - 1, iy1))
        iy2 = max(iy1 + 1, min(height, iy2))

    cx = int(round((ix1 + ix2) / 2.0))
    cy = int(round((iy1 + iy2) / 2.0))
    return {"bbox": [ix1, iy1, ix2, iy2], "center": [cx, cy], "reason": reason}


def query_visual_grounding(
    inference_manager: Any,
    image_bytes: bytes,
    regions: list[dict[str, Any]],
    objective: str,
    *,
    labeled_count: int | None = None,
    width: int = 0,
    height: int = 0,
    cancel_event: Any = None,
) -> dict[str, Any]:
    """
    On-demand visual GUI grounding ladder:
    1. Reject immediately if >= 3 labeled interactive refs are already known (no SoM spam).
    2. Prefer MAI-UI-2B (keep_alive=0, format='json', temperature=0) when installed in Ollama.
    3. Fall back seamlessly to ARIA annotated Set-of-Mark overlay + legend.
    """
    if labeled_count is not None and int(labeled_count) >= 3:
        return {
            "skipped": True,
            "source": "guard",
            "reason": f"Skipped visual grounding: {int(labeled_count)} labeled interactive refs already present.",
            "bbox": None,
            "center": None,
            "index": None,
            "marks": [],
            "annotated_png": b"",
        }

    # Resolve image dimensions if not passed explicitly
    if (width <= 0 or height <= 0) and image_bytes:
        try:
            from PIL import Image

            with Image.open(io.BytesIO(image_bytes)) as im:
                width, height = im.size
        except Exception:
            pass

    if inference_manager and hasattr(inference_manager, "query_mai_ui_grounding") and str(objective or "").strip():
        try:
            has_mai = bool(getattr(inference_manager, "resolve_mai_ui_model", lambda: "")())
            if has_mai:
                resp = inference_manager.query_mai_ui_grounding(
                    image_bytes,
                    objective,
                    cancel_event=cancel_event,
                )
                if getattr(resp, "success", False) and getattr(resp, "text", ""):
                    parsed = parse_mai_ui_bbox(resp.text, width=width, height=height)
                    if parsed.get("center") and parsed.get("bbox"):
                        return {
                            "skipped": False,
                            "source": "mai-ui-2b",
                            "bbox": parsed["bbox"],
                            "center": parsed["center"],
                            "index": None,
                            "marks": [],
                            "annotated_png": b"",
                            "reason": parsed.get("reason") or "Localized via MAI-UI-2B",
                        }
        except Exception:
            pass

    # Seamless fallback: annotated Set-of-Mark overlay
    if regions:
        annotated_png, marks = render_som_overlay(image_bytes, regions)
        rec = query_som_recommendation(
            inference_manager,
            annotated_png,
            marks,
            objective,
            cancel_event=cancel_event,
        )
        matched = next((m for m in marks if int(m.get("index", 0)) == rec.get("index")), None)
        return {
            "skipped": False,
            "source": "som",
            "bbox": matched.get("bbox") if matched else None,
            "center": matched.get("center") if matched else None,
            "index": rec.get("index"),
            "marks": marks,
            "annotated_png": annotated_png,
            "reason": rec.get("reason") or "",
        }

    return {
        "skipped": False,
        "source": "none",
        "bbox": None,
        "center": None,
        "index": None,
        "marks": [],
        "annotated_png": b"",
        "reason": "No visual grounding candidate available.",
    }


def cleanup_temp_files(paths: list[str | Path]) -> int:
    """Best-effort immediate cleanup of temporary screenshot captures."""
    removed = 0
    for p in paths:
        try:
            fp = Path(p)
            if fp.exists() and fp.is_file():
                fp.unlink()
                removed += 1
        except Exception:
            pass
    return removed
