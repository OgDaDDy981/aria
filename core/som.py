"""
ARIA — On-Demand Set-of-Mark (SoM) Visual Grounding Helper
Draws high-contrast numbered region badges ([1]..[N]) onto cropped viewport/window
screenshots strictly on demand (never continuous polling) and cleans up temporary
artifacts so qwen3.5:4b selects verified mark indices rather than guessing pixels.
"""

from __future__ import annotations

import io
import json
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
    json_m = re.search(r"\{[\s\S]*?\}", raw_txt)
    if json_m:
        try:
            obj = json.loads(json_m.group(0))
            if obj.get("index") is not None:
                m_idx = int(obj["index"])
            reason = str(obj.get("reason") or "")[:180]
        except Exception:
            pass
    if m_idx is None:
        num_m = re.search(r"\[(\d+)\]", raw_txt) or re.search(r"\b(\d{1,2})\b", raw_txt)
        if num_m:
            m_idx = int(num_m.group(1))

    valid_ids = {int(m["index"]) for m in marks}
    if m_idx not in valid_ids:
        m_idx = None
    return {"index": m_idx, "reason": reason}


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
