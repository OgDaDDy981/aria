"""
ARIA — Free Internet Image Fetcher & Quality Gate (Phase 2)
Cascade with zero mandatory paid API keys:
  1. Wikimedia Commons API (free high-res imagery + license/artist attribution)
  2. DuckDuckGo Image Search via local `ddgs` package fallback
  3. Optional user-supplied free Pexels / Unsplash API key from DPAPI vault (if configured)

Every candidate passes a strict quality gate before document embedding:
  - Blocks watermarked stock photo domains (Shutterstock, Getty, Alamy, iStock, etc.)
  - Verifies image integrity and minimum pixel dimensions via Pillow
  - Center-crops cleanly without distortion to match target frame orientation/aspect ratio

Also includes smart visual routing so technical diagrams/charts/math always stay on
ARIA's deterministic vector renderer (core.visual_export) rather than web photos.
"""
from __future__ import annotations

import io
import re
import uuid
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import httpx
from PIL import Image, ImageOps

from config import SCREENSHOT_TEMP_DIR
from memory.logger import logger

BLOCKED_STOCK_DOMAINS = (
    "shutterstock.com",
    "gettyimages.",
    "alamy.com",
    "istockphoto.com",
    "123rf.com",
    "dreamstime.com",
    "depositphotos.com",
    "vecteezy.com",
    "stock.adobe.com",
    "pond5.com",
    "canstockphoto.",
    "bigstockphoto.",
    "plus.unsplash.com",
)

_VECTOR_DIAGRAM_CUE_RE = re.compile(
    r"\b(?:flowchart|flow\s+chart|block\s+diagram|architecture\s+diagram|pipeline\s+diagram|"
    r"state\s+machine|sequence\s+diagram|er\s+diagram|entity\s+relationship|uml|binary\s+(?:search\s+)?tree|"
    r"\bbst\b|\bavl\b|red[\s\-]?black\s+tree|heap\s+tree|linked\s+list|hash\s+table|graph\s+(?:of|traversal|bfs|dfs)|"
    r"cpu\s+architecture|alu|datapath|circuit\s+diagram|logic\s+gate|timing\s+diagram|schematic\s+diagram|"
    r"plot\s+(?:y\s*=|f\(|sin|cos|exp)|fourier|spectrum|waveform|histogram|bar\s+chart|line\s+chart|pie\s+chart)\b",
    re.IGNORECASE,
)

_HEADERS = {
    "User-Agent": "ARIA-Desktop-Assistant/1.0 (https://github.com/OgDaDDy981/aria; local-desktop-agent)"
}


def should_use_vector_diagram(description: str) -> bool:
    """True when an asset should be generated deterministically by core.visual_export instead of a web photo."""
    return bool(_VECTOR_DIAGRAM_CUE_RE.search(str(description or "")))


def is_watermarked_or_blocked_url(url: str) -> bool:
    raw = str(url or "").strip().lower()
    if not raw.startswith(("http://", "https://")):
        return True
    try:
        host = urlparse(raw).netloc.lower()
    except Exception:
        return True
    if any(bad in host for bad in BLOCKED_STOCK_DOMAINS):
        return True
    if any(tok in raw for tok in ("watermark", "/wm/", "preview-watermark")):
        return True
    return False


def _search_wikimedia_commons(query: str, limit: int = 6) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrnamespace": "6",  # File: namespace
        "gsrsearch": query,
        "gsrlimit": str(max(4, limit * 2)),
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": "1280",
    }
    try:
        with httpx.Client(timeout=10.0, headers=_HEADERS, follow_redirects=True) as client:
            resp = client.get("https://commons.wikimedia.org/w/api.php", params=params)
            if resp.status_code != 200:
                return []
            data = resp.json()
        pages = ((data.get("query") or {}).get("pages") or {}).values()
        for pg in pages:
            infos = pg.get("imageinfo") or []
            if not infos:
                continue
            ii = infos[0]
            mime = str(ii.get("mime") or "").lower()
            if mime not in ("image/jpeg", "image/png", "image/webp"):
                continue
            img_url = str(ii.get("thumburl") or ii.get("url") or "").strip()
            if not img_url or is_watermarked_or_blocked_url(img_url):
                continue
            extmeta = ii.get("extmetadata") or {}
            lic = str((extmeta.get("LicenseShortName") or {}).get("value") or "Wikimedia Commons").strip()
            artist_raw = str((extmeta.get("Artist") or {}).get("value") or "").strip()
            artist = re.sub(r"<[^>]+>", "", artist_raw).strip()[:60]
            results.append({
                "url": img_url,
                "title": str(pg.get("title") or query).replace("File:", "").strip(),
                "source": "Wikimedia Commons",
                "license": lic,
                "attribution": f"Wikimedia Commons ({lic})" + (f" — {artist}" if artist else ""),
                "width": int(ii.get("thumbwidth") or ii.get("width") or 0),
                "height": int(ii.get("thumbheight") or ii.get("height") or 0),
            })
    except Exception as e:
        logger.debug(f"Wikimedia search error for {query!r}: {e}", "IMAGES")
    return results[:limit]


def _search_ddgs_images(query: str, limit: int = 6, *, wide: bool = False) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    q_words = [w for w in re.findall(r"[a-z0-9]{3,}", str(query or "").lower()) if w not in ("the", "and", "for", "with", "from")]
    try:
        from ddgs import DDGS
        with DDGS() as ddgs:
            # NOTE: avoid passing layout="Wide" because the installed ddgs backend returns off-topic wallpaper hits when layout is constrained;
            # Pillow orientation gating in validate_and_prepare_image filters aspect ratios cleanly afterwards.
            hits = list(ddgs.images(query, max_results=max(6, limit * 2), safesearch="moderate"))
        for h in hits:
            if not isinstance(h, dict):
                continue
            img_url = str(h.get("image") or "").strip()
            src_url = str(h.get("url") or "").strip()
            if is_watermarked_or_blocked_url(img_url) or (src_url and is_watermarked_or_blocked_url(src_url)):
                continue
            low_meta = f"{h.get('title') or ''} {img_url} {src_url}".lower()
            if "i.ytimg.com" in low_meta or "wallpapers.com" in low_meta:
                continue
            if q_words and not any(w in low_meta for w in q_words):
                continue
            results.append({
                "url": img_url,
                "title": str(h.get("title") or query).strip(),
                "source": str(h.get("source") or "Web Search"),
                "license": "Web Image",
                "attribution": str(h.get("source") or urlparse(img_url).netloc),
                "width": int(h.get("width") or 0),
                "height": int(h.get("height") or 0),
            })
    except Exception as e:
        logger.debug(f"DDGS image search error for {query!r}: {e}", "IMAGES")
    return results[:limit]


def _search_optional_stock_providers(query: str, limit: int = 4) -> list[dict[str, Any]]:
    """Query optional user-configured free Pexels / Unsplash API keys ONLY if saved in SQLite vault."""
    results: list[dict[str, Any]] = []
    try:
        from memory.database import db
        pexels_key = db.get_secret("pexels_api_key", "")
        unsplash_key = db.get_secret("unsplash_api_key", "")
    except Exception:
        return []

    if pexels_key:
        try:
            with httpx.Client(timeout=8.0, headers={"Authorization": pexels_key, **_HEADERS}) as client:
                r = client.get("https://api.pexels.com/v1/search", params={"query": query, "per_page": limit})
                if r.status_code == 200:
                    for p in (r.json().get("photos") or []):
                        src = p.get("src") or {}
                        u = str(src.get("large") or src.get("original") or "").strip()
                        if u:
                            results.append({
                                "url": u,
                                "title": str(p.get("alt") or query),
                                "source": "Pexels",
                                "license": "Pexels License",
                                "attribution": f"Photo by {p.get('photographer', 'Contributor')} (Pexels)",
                                "width": int(p.get("width") or 0),
                                "height": int(p.get("height") or 0),
                            })
        except Exception:
            pass

    if unsplash_key and len(results) < limit:
        try:
            with httpx.Client(timeout=8.0, headers={"Authorization": f"Client-ID {unsplash_key}", **_HEADERS}) as client:
                r = client.get("https://api.unsplash.com/search/photos", params={"query": query, "per_page": limit})
                if r.status_code == 200:
                    for p in (r.json().get("results") or []):
                        urls = p.get("urls") or {}
                        u = str(urls.get("regular") or urls.get("full") or "").strip()
                        if u:
                            user_nm = str(((p.get("user") or {}).get("name")) or "Contributor")
                            results.append({
                                "url": u,
                                "title": str(p.get("alt_description") or query),
                                "source": "Unsplash",
                                "license": "Unsplash License",
                                "attribution": f"Photo by {user_nm} (Unsplash)",
                                "width": int(p.get("width") or 0),
                                "height": int(p.get("height") or 0),
                            })
        except Exception:
            pass
    return results[:limit]


def validate_and_prepare_image(
    raw_bytes: bytes,
    *,
    min_width: int = 400,
    min_height: int = 280,
    target_width: int = 1200,
    target_height: int = 800,
    orientation: str = "any",
    out_dir: Optional[Path] = None,
) -> dict[str, Any] | None:
    """
    Validate raw image bytes with Pillow, enforce min resolution & orientation gate,
    and center-crop cleanly to target aspect ratio without distortion.
    """
    if not raw_bytes or len(raw_bytes) < 2048:
        return None
    try:
        with Image.open(io.BytesIO(raw_bytes)) as im_check:
            im_check.verify()
        with Image.open(io.BytesIO(raw_bytes)) as im:
            im = ImageOps.exif_transpose(im)
            w, h = im.size
            if w < min_width or h < min_height:
                return None
            aspect = w / max(1.0, float(h))
            if aspect > 4.2 or aspect < 0.25:
                return None
            ori = orientation.lower().strip()
            if ori == "landscape" and h > w * 1.15:
                return None
            if ori == "portrait" and w > h * 1.15:
                return None

            rgb_im = im.convert("RGB")
            cropped = ImageOps.fit(
                rgb_im,
                (int(target_width), int(target_height)),
                method=Image.Resampling.LANCZOS,
                centering=(0.5, 0.5),
            )
            dst_dir = out_dir or SCREENSHOT_TEMP_DIR
            dst_dir.mkdir(parents=True, exist_ok=True)
            out_path = dst_dir / f"webimg_{uuid.uuid4().hex[:10]}.jpg"
            cropped.save(str(out_path), format="JPEG", quality=90, optimize=True)
            return {
                "path": str(out_path),
                "width": cropped.width,
                "height": cropped.height,
                "orig_width": w,
                "orig_height": h,
            }
    except Exception:
        return None


def fetch_web_images(
    query: str,
    *,
    count: int = 1,
    target_width: int = 1200,
    target_height: int = 800,
    min_width: int = 400,
    min_height: int = 280,
    orientation: str = "landscape",
    candidate_override: Optional[list[dict[str, Any]]] = None,
) -> list[dict[str, Any]]:
    """
    Search free high-resolution images (Wikimedia Commons -> DDGS -> optional Pexels/Unsplash),
    filter out watermarked stock sites, validate via Pillow, and return center-cropped local files.
    """
    clean_q = re.sub(r"\s+", " ", str(query or "").strip())
    if not clean_q:
        return []

    if candidate_override is not None:
        candidates = list(candidate_override)
    else:
        candidates = _search_wikimedia_commons(clean_q, limit=max(4, count * 3))
        if len(candidates) < count:
            candidates.extend(_search_ddgs_images(clean_q, limit=max(4, count * 3), wide=(target_width >= int(target_height * 1.15))))
        if len(candidates) < count:
            candidates.extend(_search_optional_stock_providers(clean_q, limit=count * 2))

    prepared: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    with httpx.Client(timeout=10.0, headers=_HEADERS, follow_redirects=True) as dl:
        for cand in candidates:
            if len(prepared) >= count:
                break
            u = str(cand.get("url") or "").strip()
            if not u or u in seen_urls or is_watermarked_or_blocked_url(u):
                continue
            seen_urls.add(u)
            raw_bytes = cand.get("_raw_bytes")
            if raw_bytes is None:
                try:
                    resp = dl.get(u)
                    if resp.status_code != 200:
                        continue
                    ctype = str(resp.headers.get("content-type") or "").lower()
                    url_path = urlparse(u).path.lower()
                    if "image/" not in ctype and not url_path.endswith((".jpg", ".jpeg", ".png", ".webp")):
                        continue
                    raw_bytes = resp.content
                except Exception:
                    continue
            prep = validate_and_prepare_image(
                raw_bytes,
                min_width=min_width,
                min_height=min_height,
                target_width=target_width,
                target_height=target_height,
                orientation=orientation,
            )
            if prep:
                prepared.append({
                    **prep,
                    "title": cand.get("title") or clean_q,
                    "caption": cand.get("attribution") or cand.get("title") or clean_q,
                    "source": cand.get("source") or "",
                    "license": cand.get("license") or "",
                    "url": u,
                })
    return prepared
