"""
ARIA — Studio Office Template Population & In-Place Revision Engine (Phase 2)
Handles:
  - Run-preserving {{tag}} replacement across .docx and .pptx XML runs
  - Native Slide Master & untagged Canva/SlidesGo archetype cloning for .pptx
    (preserving protected logos, backgrounds, crests, and footers)
  - Style-preserving & {{tag}} .docx population + targeted section modification
  - Smart image frame swap inside cloned/target slides
"""
from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any, Optional

from core.document_schema import StructuredDocument
from core.template_intel import (
    PLACEHOLDER_TAG_RE,
    compile_template_blueprint,
    hex_to_rgb_tuple,
    scrub_placeholder_text,
)


def _replace_paragraph_tags(
    para: Any,
    tag_map: dict[str, str],
    *,
    clear_unmatched: bool = True,
) -> bool:
    """Replace {{tag}} placeholders across split XML runs while keeping first run's style."""
    full = str(getattr(para, "text", "") or "")
    if "{{" not in full:
        return False

    lower_map = {str(k).strip().lower(): str(v) for k, v in tag_map.items()}
    changed = False

    def _sub(m: re.Match[str]) -> str:
        nonlocal changed
        key = m.group(1).strip().lower()
        if key in lower_map:
            changed = True
            return lower_map[key]
        if clear_unmatched:
            changed = True
            return ""
        return m.group(0)

    new_text = PLACEHOLDER_TAG_RE.sub(_sub, full)
    if not changed and new_text == full:
        return False

    runs = list(getattr(para, "runs", []) or [])
    if runs:
        runs[0].text = new_text
        for extra in runs[1:]:
            if extra._element.xpath(".//w:drawing"):
                continue
            extra.text = ""
    else:
        para.text = new_text
    return True


def _build_default_tag_map(
    title: str,
    sdoc: Optional[StructuredDocument],
    slides_data: list[dict[str, Any]] | None,
    explicit_vars: dict[str, Any] | None,
) -> dict[str, str]:
    tmap: dict[str, str] = {
        "title": title,
        "document_title": title,
        "deck_title": title,
        "subject": title,
        "subtitle": f"Prepared by ARIA Studio",
        "author": "ARIA Local Intelligence",
        "date": "",
    }
    if sdoc is not None:
        all_txt = "\n\n".join(
            str(item)
            for s in sdoc.sections
            for item in (([s.heading] if s.heading else []) + [b.text or "\n".join(b.items or []) for b in s.blocks])
            if item
        )
        tmap["body"] = all_txt.strip()
        tmap["content"] = all_txt.strip()
        for idx, s in enumerate(sdoc.sections[:12], start=1):
            tmap[f"section_{idx}_title"] = s.heading or f"Section {idx}"
            sec_txt = "\n".join(b.text or "\n".join(b.items or []) for b in s.blocks).strip()
            tmap[f"section_{idx}_body"] = sec_txt
    if slides_data:
        for idx, sl in enumerate(slides_data[:16], start=1):
            tmap[f"slide_{idx}_title"] = str(sl.get("title") or "")
            tmap[f"slide_{idx}_body"] = "\n".join(sl.get("points") or [])
    for k, v in (explicit_vars or {}).items():
        tmap[str(k).strip().lower()] = str(v)
    return tmap


def _is_protected_shape(shape: Any, slide_idx: int, protected_zones: list[dict[str, Any]]) -> bool:
    sh_name = str(getattr(shape, "name", "") or "")
    left = round(float(shape.left) / 914400.0, 2)
    top = round(float(shape.top) / 914400.0, 2)
    for pz in protected_zones:
        if pz.get("slide_index") != slide_idx:
            continue
        if pz.get("shape_name") == sh_name:
            bb = pz.get("bbox_in") or {}
            if abs(float(bb.get("left", left)) - left) < 0.08 and abs(float(bb.get("top", top)) - top) < 0.08:
                return True
    return False


def _set_shape_text_preserving_style(
    shape: Any,
    lines: list[str],
    *,
    is_bullet: bool = False,
    bold_default: bool | None = None,
) -> None:
    """Write text/bullets into an existing PPTX text_frame preserving template font/color while rendering rich Markdown & LaTeX runs."""
    if not getattr(shape, "has_text_frame", False):
        return
    from pptx.util import Pt
    from core.doc_formatting import render_rich_runs_pptx

    tf = shape.text_frame
    orig_paras = list(tf.paragraphs)
    sample_font_name = None
    sample_font_size = None
    sample_font_color = None
    sample_bold = None
    for op in orig_paras:
        for r in op.runs:
            if r.font.name and not sample_font_name:
                sample_font_name = r.font.name
            if r.font.size and not sample_font_size:
                sample_font_size = r.font.size
            if r.font.bold is not None and sample_bold is None:
                sample_bold = r.font.bold
            try:
                if r.font.color and r.font.color.rgb and sample_font_color is None:
                    sample_font_color = r.font.color.rgb
            except Exception:
                pass
            break
        if sample_font_size:
            break

    f_pt = float(sample_font_size.pt) if sample_font_size else 15.0
    f_name = str(sample_font_name or "Segoe UI")
    eff_bold = bool(sample_bold) if bold_default is None else bool(bold_default)

    tf.clear()
    clean_lines = [scrub_placeholder_text(ln) for ln in lines if scrub_placeholder_text(ln)]
    if not clean_lines:
        return
    for i, txt in enumerate(clean_lines):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        if i > 0 and is_bullet:
            p.space_before = Pt(6)
        raw_txt = re.sub(r"^\s*•\s+", "", txt) if is_bullet else txt
        render_rich_runs_pptx(
            p,
            raw_txt,
            font_size_pt=f_pt,
            color_rgb=sample_font_color,
            font_name=f_name,
            bold_default=eff_bold,
            prefix="•  " if is_bullet else "",
            prefix_color_rgb=sample_font_color,
        )


def _clone_pptx_slide(prs: Any, template_slide: Any) -> Any:
    """Clone an existing PPTX slide (preserving untagged shapes, fills, backgrounds, and non-image styles)."""
    dest = prs.slides.add_slide(template_slide.slide_layout)
    # Remove default empty placeholder shapes on new blank/cloned slide before copying source elements
    sp_tree = dest.shapes._spTree
    for child in list(sp_tree):
        tag = child.tag.rsplit("}", 1)[-1]
        if tag in ("sp", "grpSp", "graphicFrame", "cxnSp", "pic"):
            sp_tree.remove(child)

    # Copy image relationships so cloned logos/backgrounds remain valid inside the ZIP package
    rel_map: dict[str, str] = {}
    for rel in template_slide.part.rels.values():
        if "image" in str(rel.reltype) and not rel.is_external:
            new_rId = dest.part.relate_to(rel.target_part, rel.reltype)
            rel_map[rel.rId] = new_rId

    for child in template_slide.shapes._spTree:
        tag = child.tag.rsplit("}", 1)[-1]
        if tag in ("sp", "grpSp", "graphicFrame", "cxnSp", "pic"):
            el = copy.deepcopy(child)
            # Rebind r:embed attributes cleanly to copied relationship IDs
            for node in el.iter():
                for attr_k, attr_v in list(node.attrib.items()):
                    if attr_k.endswith("}embed") and attr_v in rel_map:
                        node.attrib[attr_k] = rel_map[attr_v]
            sp_tree.append(el)

    # Copy explicit slide background if present
    try:
        src_bg = template_slide._element.cSld.bg
        if src_bg is not None:
            dst_csld = dest._element.cSld
            if dst_csld.bg is not None:
                dst_csld.remove(dst_csld.bg)
            dst_csld.insert(0, copy.deepcopy(src_bg))
    except Exception:
        pass
    return dest


def _delete_pptx_slide(prs: Any, slide_index: int) -> None:
    sldIdLst = prs.slides._sldIdLst
    sldIds = list(sldIdLst)
    if 0 <= slide_index < len(sldIds):
        rId = sldIds[slide_index].rId
        prs.part.drop_rel(rId)
        sldIdLst.remove(sldIds[slide_index])


def populate_pptx_from_template(
    template_path: str | Path,
    out_path: str | Path,
    title: str,
    slides_data: list[dict[str, Any]],
    *,
    template_vars: dict[str, Any] | None = None,
    images: list[dict[str, Any]] | None = None,
    blueprint: dict[str, Any] | None = None,
) -> Path:
    """
    Populate a user .pptx template cleanly across 3 modes:
      - jinja_tags: replaces {{tag}} across shapes without altering protected logos/backgrounds
      - master_placeholders / untagged_archetypes: preserves Slide 0 cover + clones matching
        archetype content slides cleanly, populates editable slots, swaps image frames if supplied,
        never touches protected zones, and removes leftover example slides.
    """
    from pptx import Presentation

    src = Path(template_path)
    dst = Path(out_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    bp = blueprint or compile_template_blueprint(src)
    prs = Presentation(str(src))
    tmode = str(bp.get("template_mode") or "untagged_archetypes")
    protected = list(bp.get("protected_zones") or [])
    slots = list(bp.get("slots") or [])
    archetypes = list(bp.get("slide_archetypes") or [])
    tmap = _build_default_tag_map(title, None, slides_data, template_vars)

    if tmode == "jinja_tags" and not slides_data:
        for s_idx, slide in enumerate(prs.slides):
            for sh in slide.shapes:
                if _is_protected_shape(sh, s_idx, protected) or not getattr(sh, "has_text_frame", False):
                    continue
                for p in sh.text_frame.paragraphs:
                    _replace_paragraph_tags(p, tmap, clear_unmatched=True)
        prs.save(str(dst))
        return dst

    from core.doc_formatting import build_validated_document_metadata, rich_text_to_plain_unicode, synthesize_speaker_notes

    meta = build_validated_document_metadata(title, doc_type="pptx", style="slides", explicit_title=title)
    clean_cover_title = meta.clean_title

    # Cover Slide (index 0): replace {{tags}} or title/subtitle slots
    if len(prs.slides) > 0:
        s0 = prs.slides[0]
        s0_slots = [sl for sl in slots if sl.get("slide_index") == 0]
        title_sl = next((sl for sl in s0_slots if sl.get("role") == "title"), None)
        sub_sl = next((sl for sl in s0_slots if sl.get("role") in ("subtitle", "body")), None)
        for sh_idx, sh in enumerate(s0.shapes):
            if _is_protected_shape(sh, 0, protected) or not getattr(sh, "has_text_frame", False):
                continue
            had_tag = any(_replace_paragraph_tags(p, tmap, clear_unmatched=True) for p in sh.text_frame.paragraphs)
            if not had_tag:
                if title_sl and sh_idx == title_sl.get("shape_index"):
                    _set_shape_text_preserving_style(sh, [clean_cover_title], is_bullet=False)
                elif sub_sl and sh_idx == sub_sl.get("shape_index"):
                    _set_shape_text_preserving_style(sh, [f"Prepared by ARIA  •  {len(slides_data) + 1} Slides"], is_bullet=False)
        try:
            s0.notes_slide.notes_text_frame.text = synthesize_speaker_notes(
                {"title": clean_cover_title, "notes": ""},
                deck_title=clean_cover_title,
                slide_index=1,
                total_slides=len(slides_data) + 1,
            )
        except Exception:
            pass

    # Determine available archetype template slides in the original file
    orig_count = len(prs.slides)
    content_arch = [a for a in archetypes if a["slide_index"] > 0]
    default_content_idx = content_arch[0]["slide_index"] if content_arch else 0

    def _pick_template_slide_idx(wants_image: bool) -> int:
        if wants_image:
            for a in content_arch:
                if a.get("archetype") == "image_split":
                    return int(a["slide_index"])
        for a in content_arch:
            if a.get("archetype") in ("bullets", "two_column"):
                return int(a["slide_index"])
        return int(default_content_idx)

    # Bind images strictly to owning slide records (NEVER pop from a positional queue!)
    id_to_img: dict[str, dict[str, Any]] = {}
    num_to_img: dict[int, dict[str, Any]] = {}
    unassigned_imgs: list[dict[str, Any]] = []
    for im in (images or []):
        if not isinstance(im, dict) or not Path(str(im.get("path") or "")).is_file():
            continue
        if im.get("slide_id"):
            id_to_img[str(im["slide_id"])] = im
        elif int(im.get("slide_number") or 0) >= 2:
            num_to_img[int(im["slide_number"])] = im
        else:
            unassigned_imgs.append(im)

    for seq_i, s_data in enumerate(slides_data):
        if s_data.get("attached_image"):
            continue
        sid = str(s_data.get("slide_id") or "")
        if sid and sid in id_to_img:
            s_data["attached_image"] = id_to_img[sid]
        elif (seq_i + 2) in num_to_img:
            s_data["attached_image"] = num_to_img[seq_i + 2]
        elif unassigned_imgs and "(cont" not in str(s_data.get("title") or "").lower():
            st_low = str(s_data.get("title") or "").strip().lower()
            if not any(k in st_low for k in ("agenda", "outline", "table of contents", "references", "thank you")):
                s_data["attached_image"] = unassigned_imgs.pop(0)

    def _populate_content_slide(slide_obj: Any, template_s_idx: int, s_data: dict[str, Any], slide_seq_num: int) -> None:
        attached_img = s_data.get("attached_image")
        tpl_slots = [sl for sl in slots if sl.get("slide_index") == template_s_idx]
        t_slot = next((sl for sl in tpl_slots if sl.get("role") == "title"), None)
        b_slots = [sl for sl in tpl_slots if sl.get("role") in ("bullets", "body", "subtitle")]
        i_slot = next((sl for sl in tpl_slots if sl.get("role") == "image_frame"), None)

        shapes_list = list(slide_obj.shapes)
        if t_slot and 0 <= int(t_slot["shape_index"]) < len(shapes_list):
            t_sh = shapes_list[int(t_slot["shape_index"])]
            if getattr(t_sh, "has_text_frame", False):
                _set_shape_text_preserving_style(t_sh, [rich_text_to_plain_unicode(s_data.get("title") or "Overview")], is_bullet=False)

        pts = [scrub_placeholder_text(x) for x in (s_data.get("points") or s_data.get("bullets") or []) if scrub_placeholder_text(x)]
        for eq_s in (s_data.get("display_equations") or []):
            pts.append(str(eq_s))
        for co_s in (s_data.get("callouts") or []):
            pts.append(f"**Takeaway:** {co_s}")

        if b_slots:
            if len(b_slots) >= 2 and len(pts) >= 2:
                mid = (len(pts) + 1) // 2
                chunks = [pts[:mid], pts[mid:]]
            else:
                chunks = [pts]
            for b_i, b_sl in enumerate(b_slots):
                sidx = int(b_sl["shape_index"])
                if 0 <= sidx < len(shapes_list):
                    chunk = chunks[b_i] if b_i < len(chunks) else []
                    _set_shape_text_preserving_style(shapes_list[sidx], chunk, is_bullet=True)

        # Scrub any remaining non-protected text boxes still carrying {{tags}} or placeholder strings
        for sh_i, sh in enumerate(shapes_list):
            if _is_protected_shape(sh, template_s_idx, protected) or not getattr(sh, "has_text_frame", False):
                continue
            for p in sh.text_frame.paragraphs:
                _replace_paragraph_tags(p, tmap, clear_unmatched=True)

        # Swap image_frame in place while keeping its exact bounding box!
        if attached_img and i_slot and Path(str(attached_img.get("path", ""))).is_file():
            isidx = int(i_slot["shape_index"])
            if 0 <= isidx < len(shapes_list):
                old_pic = shapes_list[isidx]
                left, top, width, height = old_pic.left, old_pic.top, old_pic.width, old_pic.height
                old_el = old_pic._element
                old_el.getparent().remove(old_el)
                slide_obj.shapes.add_picture(str(attached_img["path"]), left, top, width=width, height=height)

        try:
            slide_obj.notes_slide.notes_text_frame.text = synthesize_speaker_notes(
                s_data,
                deck_title=clean_cover_title,
                slide_index=slide_seq_num,
                total_slides=len(slides_data) + 1,
            )
        except Exception:
            pass

    template_sources = [prs.slides[i] for i in range(orig_count)]
    new_clones: list[tuple[Any, int, dict[str, Any], int]] = []

    for seq_i, s_data in enumerate(slides_data):
        has_img_for_slide = bool(s_data.get("attached_image") and Path(str((s_data["attached_image"] or {}).get("path") or "")).is_file())
        tpl_idx = _pick_template_slide_idx(has_img_for_slide)
        cloned = _clone_pptx_slide(prs, template_sources[tpl_idx])
        new_clones.append((cloned, tpl_idx, s_data, seq_i + 2))

    for cloned_slide, tpl_idx, s_data, seq_num in new_clones:
        _populate_content_slide(cloned_slide, tpl_idx, s_data, seq_num)

    # Remove old example content slides 1..(orig_count-1) cleanly, leaving Slide 0 (cover) + fresh populated slides
    for del_i in range(orig_count - 1, 0, -1):
        _delete_pptx_slide(prs, del_i)

    prs.save(str(dst))
    return dst


def populate_docx_from_template(
    template_path: str | Path,
    out_path: str | Path,
    title: str,
    sdoc: StructuredDocument,
    render_structured_fn: Any,
    *,
    template_vars: dict[str, Any] | None = None,
    images: list[dict[str, Any]] | None = None,
    blueprint: dict[str, Any] | None = None,
) -> Path:
    """
    Populate an uploaded .docx template while keeping cover logos, margins, headers/footers,
    and named Word styles intact.
    """
    from docx import Document
    from docx.shared import Inches

    src = Path(template_path)
    dst = Path(out_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    bp = blueprint or compile_template_blueprint(src)
    doc = Document(str(src))
    tmap = _build_default_tag_map(title, sdoc, None, template_vars)

    replaced_any = False
    for sec in doc.sections:
        for container in (sec.header, sec.footer):
            for p in container.paragraphs:
                if _replace_paragraph_tags(p, tmap, clear_unmatched=True):
                    replaced_any = True
            for tbl in container.tables:
                for row in tbl.rows:
                    for cell in row.cells:
                        for p in cell.paragraphs:
                            if _replace_paragraph_tags(p, tmap, clear_unmatched=True):
                                replaced_any = True

    for p in doc.paragraphs:
        if _replace_paragraph_tags(p, tmap, clear_unmatched=True):
            replaced_any = True

    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    if _replace_paragraph_tags(p, tmap, clear_unmatched=True):
                        replaced_any = True

    # For untagged sample reports clear non-image sample body paragraphs/tables and inherit named
    # Word styles. For jinja_tags templates without {{body}}/{{content}}, KEEP all populated
    # paragraphs, tables, and headers intact and append any structured sections afterwards.
    has_body_tag = "body" in [t.lower() for t in (bp.get("tags") or [])] or "content" in [t.lower() for t in (bp.get("tags") or [])]
    if bp.get("template_mode") == "untagged_styles":
        keep_first_heading = False
        for p in list(doc.paragraphs):
            has_img = bool(p._element.xpath(".//w:drawing"))
            if has_img:
                continue
            style_nm = str(getattr(p.style, "name", "") or "").lower()
            if not keep_first_heading and ("title" in style_nm or "heading" in style_nm) and len((p.text or "").strip()) > 0:
                p.text = title
                keep_first_heading = True
                continue
            parent_p = p._element.getparent()
            if parent_p is not None:
                parent_p.remove(p._element)
        for tbl in list(doc.tables):
            tbl_el = tbl._element
            if tbl_el.xpath(".//w:drawing"):
                continue
            parent = tbl_el.getparent()
            if parent is not None:
                parent.remove(tbl_el)
        render_structured_fn(doc, sdoc, include_title=not keep_first_heading)
    elif not has_body_tag and sdoc is not None and sdoc.sections:
        render_structured_fn(doc, sdoc, include_title=False)

    if images:
        for im in images:
            p_raw = str(im.get("path") or "").strip()
            if p_raw and Path(p_raw).is_file():
                doc.add_picture(p_raw, width=Inches(5.8))

    doc.save(str(dst))
    return dst


def modify_docx_section(
    docx_path: str | Path,
    section_title: str,
    new_content: str,
    *,
    new_heading: str = "",
) -> tuple[bool, str]:
    """Targeted in-place revision of a named section inside an existing .docx without full regeneration."""
    from docx import Document

    p = Path(docx_path)
    if not p.is_file():
        return False, f"Document '{p.name}' not found."
    doc = Document(str(p))
    target_low = re.sub(r"\s+", " ", section_title.strip().lower())
    paras = list(doc.paragraphs)

    start_idx = -1
    start_level = 99
    for idx, para in enumerate(paras):
        style_nm = str(getattr(para.style, "name", "") or "")
        style_low = style_nm.lower()
        if "heading" not in style_low and "title" not in style_low:
            continue
        txt_low = re.sub(r"\s+", " ", (para.text or "").strip().lower())
        txt_norm = re.sub(r"^\d+(?:\.\d+)*[\.\):\-]?\s+", "", txt_low).strip()
        target_norm = re.sub(r"^\d+(?:\.\d+)*[\.\):\-]?\s+", "", target_low).strip()
        if target_low and (txt_low == target_low or txt_norm == target_norm):
            start_idx = idx
            m_lvl = re.search(r"(\d+)", style_nm)
            start_level = int(m_lvl.group(1)) if m_lvl else 2
            break

    if start_idx < 0:
        return False, f"Section '{section_title}' not found in '{p.name}'."

    end_idx = len(paras)
    for idx in range(start_idx + 1, len(paras)):
        style_nm = str(getattr(paras[idx].style, "name", "") or "")
        if "heading" in style_nm.lower():
            m_lvl = re.search(r"(\d+)", style_nm)
            lvl = int(m_lvl.group(1)) if m_lvl else 2
            if lvl <= start_level:
                end_idx = idx
                break

    from core.doc_formatting import render_rich_runs_docx, rich_text_to_plain_unicode

    # Update heading if requested
    if new_heading.strip():
        paras[start_idx].text = rich_text_to_plain_unicode(new_heading.strip())

    # Remove old body paragraphs AND tables strictly between start_el and end_el
    anchor_el = paras[start_idx]._element
    end_el = paras[end_idx]._element if end_idx < len(paras) else None
    body_el = anchor_el.getparent()
    if body_el is not None:
        children = list(body_el)
        try:
            pos_s = children.index(anchor_el)
            pos_e = children.index(end_el) if end_el is not None else len(children)
        except ValueError:
            pos_s, pos_e = -1, -1
        if pos_s >= 0:
            for el in children[pos_s + 1 : pos_e]:
                tag = el.tag.rsplit("}", 1)[-1]
                if tag == "sectPr":
                    continue
                if el.xpath(".//w:drawing"):
                    continue
                if tag in ("p", "tbl"):
                    body_el.remove(el)

    # Insert replacement paragraphs immediately after heading
    clean_lines = [scrub_placeholder_text(ln) for ln in new_content.splitlines() if scrub_placeholder_text(ln)]
    if not clean_lines:
        clean_lines = [scrub_placeholder_text(new_content)]
    insert_after = anchor_el
    for ln in clean_lines:
        new_p = doc.add_paragraph()
        render_rich_runs_docx(new_p, ln)
        new_p._element.getparent().remove(new_p._element)
        insert_after.addnext(new_p._element)
        insert_after = new_p._element

    doc.save(str(p))
    return True, f"Updated section '{new_heading or section_title}' in '{p.name}'."
