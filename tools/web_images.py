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

import html
import io
import ipaddress
import re
import socket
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
    "slideshare.net",
    "slideplayer.",
    "slidetodoc.",
    "slidesgo.com",
    "canva.com",
    "pinterest.",
    "pinimg.com",
    "pngtree.com",
    "cleanpng.com",
    "kisspng.com",
    "vectorstock.com",
    "freepik.com",
    "scribd.com",
    "coursehero.com",
    "chegg.com",
    "studocu.com",
    "clipart-library.",
    "clipartmax.",
    "clipartkey.",
)

_IRRELEVANT_IMAGE_META_RE = re.compile(
    r"\b(?:powerpoint|ppt\s+template|slide\s+deck|google\s+slides|slides\s+template|"
    r"clip\s*art|cartoon|coloring\s+page|worksheet|meme|banner\s+template|i\.ytimg\.com|wallpapers?\.com)\b",
    re.IGNORECASE,
)

_NON_VISUAL_SLIDE_TITLE_RE = re.compile(
    r"^(?:agenda|outline|table\s+of\s+contents|contents|overview|introduction|summary|conclusion|"
    r"key\s+takeaways|takeaways|references|bibliography|thank\s+you|questions|q\s*&\s*a|roadmap)\b",
    re.IGNORECASE,
)

_POETIC_QUERY_NOISE = frozenset({
    "the", "and", "for", "with", "from", "into", "about", "understanding", "exploring", "unlocking",
    "deep", "dive", "journey", "essence", "secret", "secrets", "horizon", "horizons", "future",
    "modern", "world", "role", "power", "impact", "overview", "introduction", "summary", "conclusion",
    "basics", "fundamentals", "principles", "key", "takeaways", "applications", "examples", "section",
    "slide", "presentation", "speaker", "speakers", "minutes", "detailed", "simple", "concept",
})

_VECTOR_DIAGRAM_CUE_RE = re.compile(
    r"\b(?:flowchart|flow\s+chart|block\s+diagram|architecture\s+diagram|pipeline\s+diagram|"
    r"state\s+machine|sequence\s+diagram|er\s+diagram|entity\s+relationship|uml|binary\s+(?:search\s+)?tree|"
    r"\bbst\b|\bavl\b|red[\s\-]?black\s+tree|heap\s+tree|linked\s+list|hash\s+table|graph\s+(?:of|traversal|bfs|dfs)|"
    r"cpu\s+architecture|alu|datapath|circuit\s+diagram|logic\s+gate|timing\s+diagram|schematic\s+diagram|"
    r"plot\s+(?:y\s*=|f\(|sin|cos|exp)|fourier|spectrum|waveform|histogram|bar\s+chart|line\s+chart|pie\s+chart)\b",
    re.IGNORECASE,
)

_HEADERS = {
    "User-Agent": "ARIA-Desktop-Assistant/1.0 (https://github.com/shashankshukla981/aria; local-desktop-agent)"
}


def should_use_vector_diagram(description: str) -> bool:
    """True when an asset should be generated deterministically by core.visual_export instead of a web photo."""
    return bool(_VECTOR_DIAGRAM_CUE_RE.search(str(description or "")))


_MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB download cap
_MAX_IMAGE_REDIRECTS = 5
_BLOCKED_SSRF_PORTS = frozenset({9222, 11434})


def _parse_normalized_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse standard, IPv4-mapped IPv6, decimal, hex, octal, and shortened dotted IPv4 literals."""
    h = str(host or "").strip().lower().strip("[]")
    if not h:
        return None
    try:
        ip = ipaddress.ip_address(h)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            return ip.ipv4_mapped
        return ip
    except ValueError:
        pass
    parts = h.split(".")
    if 1 <= len(parts) <= 4:
        nums: list[int] = []
        try:
            for part in parts:
                if not part:
                    return None
                if part.startswith("0x"):
                    nums.append(int(part, 16))
                elif part.startswith("0") and len(part) > 1 and all(c in "01234567" for c in part):
                    nums.append(int(part, 8))
                elif part.isdigit():
                    nums.append(int(part, 10))
                else:
                    return None
            if len(parts) == 1 and 0 <= nums[0] <= 0xFFFFFFFF:
                return ipaddress.IPv4Address(nums[0])
            if len(parts) == 2 and 0 <= nums[0] <= 0xFF and 0 <= nums[1] <= 0xFFFFFF:
                return ipaddress.IPv4Address((nums[0] << 24) | nums[1])
            if len(parts) == 3 and 0 <= nums[0] <= 0xFF and 0 <= nums[1] <= 0xFF and 0 <= nums[2] <= 0xFFFF:
                return ipaddress.IPv4Address((nums[0] << 24) | (nums[1] << 16) | nums[2])
            if len(parts) == 4 and all(0 <= n <= 0xFF for n in nums):
                return ipaddress.IPv4Address((nums[0] << 24) | (nums[1] << 16) | (nums[2] << 8) | nums[3])
        except Exception:
            return None
    return None


def _is_ssrf_url(url: str, *, resolve_dns: bool = False) -> bool:
    raw = str(url or "").strip()
    try:
        parsed = urlparse(raw)
    except Exception:
        return True
    if parsed.scheme.lower() not in ("http", "https"):
        return True
    host = (parsed.hostname or "").strip().lower().strip("[]")
    if not host:
        return True
    try:
        port = parsed.port
    except ValueError:
        return True
    if port in _BLOCKED_SSRF_PORTS:
        return True
    if host in ("localhost", "169.254.169.254", "metadata.google.internal", "metadata.goog") or host.endswith(".localhost"):
        return True
    ip = _parse_normalized_ip(host)
    if ip is not None:
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return True
    elif resolve_dns:
        try:
            infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            for _fam, _ty, _pr, _cn, sa in infos:
                resolved_ip = _parse_normalized_ip(sa[0])
                if resolved_ip is not None and (
                    resolved_ip.is_private
                    or resolved_ip.is_loopback
                    or resolved_ip.is_link_local
                    or resolved_ip.is_multicast
                    or resolved_ip.is_reserved
                    or resolved_ip.is_unspecified
                ):
                    return True
        except socket.gaierror:
            return False
        except Exception:
            return True
    return False


_UNICODE_WORD_RE = re.compile(r"[^\s,.;:!?()\[\]{}\"'`|/\\<>+=*&^%$#@~–—-]+", re.UNICODE)


def _extract_unicode_tokens(text: str, *, min_len: int = 2) -> list[str]:
    """Tokenize Latin, Devanagari/Indic (preserving combining vowel marks), and other Unicode scripts cleanly."""
    out: list[str] = []
    for tok in _UNICODE_WORD_RE.findall(str(text or "")):
        cleaned = tok.strip("_-:.")
        if len(cleaned) >= min_len and any(ch.isalnum() or "\u0900" <= ch <= "\u0DFF" for ch in cleaned):
            out.append(cleaned)
    return out


def is_watermarked_or_blocked_url(url: str) -> bool:
    raw = str(url or "").strip().lower()
    if not raw.startswith(("http://", "https://")):
        return True
    if _is_ssrf_url(raw, resolve_dns=False):
        return True
    try:
        host = urlparse(raw).netloc.lower()
    except Exception:
        return True
    if any(bad in host for bad in BLOCKED_STOCK_DOMAINS):
        return True
    if any(tok in raw for tok in ("watermark", "/wm/", "preview-watermark", "clipart")):
        return True
    return False


def build_grounded_visual_query(core_subject: str, slide_title: str = "", bullets: list[str] | None = None) -> tuple[str, str]:
    """
    Build a domain-anchored visual plan `(visual_kind, query)` from concrete domain nouns,
    skipping structural/poetic words so search never degrades into off-topic clip-art.
    """
    subj = re.sub(r"\s+", " ", str(core_subject or "").strip())
    st = re.sub(r"^(?:Slide\s*\d+\s*[:\-]\s*|Speaker\s*\d+\s*[:\-]\s*)", "", str(slide_title or ""), flags=re.I).strip()
    if st and _NON_VISUAL_SLIDE_TITLE_RE.match(st):
        return "none", ""

    subj_words = [w for w in _extract_unicode_tokens(subj, min_len=2) if w.lower() not in _POETIC_QUERY_NOISE]
    st_words = [w for w in _extract_unicode_tokens(st, min_len=3) if w.lower() not in _POETIC_QUERY_NOISE]
    bullet_text = " ".join(str(b or "") for b in (bullets or [])[:4])
    combo = f"{subj} {st} {bullet_text}".strip()

    if should_use_vector_diagram(combo):
        q = " ".join(dict.fromkeys(subj_words[:4] + st_words[:4])) or subj or st
        return "vector_diagram", q[:80]

    # Anchor subtitle tokens strictly to domain vocabulary (core_subject + bullet content)
    # so metaphorical/poetic slide headers cannot hijack image queries into off-topic hits.
    subj_lc = {w.lower() for w in subj_words}
    subj_stems = {w[:5] for w in subj_lc if len(w) >= 5}
    raw_b_words = [w for w in _extract_unicode_tokens(bullet_text, min_len=4) if w.lower() not in _POETIC_QUERY_NOISE]
    b_lc = {w.lower() for w in raw_b_words}
    b_stems = {w[:5] for w in b_lc if len(w) >= 5}
    anchor_stems = subj_stems | b_stems
    anchor_words = subj_lc | b_lc

    grounded_st = [
        w for w in st_words
        if w.lower() not in subj_lc
        and (
            not raw_b_words
            or w.lower() in anchor_words
            or (len(w) >= 5 and w.lower()[:5] in anchor_stems)
            or (w.isupper() and len(w) <= 5)
        )
    ]
    concrete_bullets = [w for w in raw_b_words if w.lower() not in subj_lc]
    extra_words = grounded_st if grounded_st else concrete_bullets

    q_tokens = list(dict.fromkeys(subj_words[:4] + extra_words[:3]))
    query = " ".join(q_tokens).strip() or subj
    if not query:
        return "none", ""
    return "web_photo", query[:80]


def score_image_candidate_relevance(cand: dict[str, Any], query: str, core_subject: str = "") -> float:
    """Score candidate relevance against domain terms; reject slide templates, clip-art, and zero-match hits."""
    title_t = str(cand.get("title") or "")
    attr_t = str(cand.get("attribution") or cand.get("source") or "")
    url_t = str(cand.get("url") or "")
    meta_blob = f"{title_t} {attr_t} {url_t}".lower()

    if is_watermarked_or_blocked_url(url_t) or _IRRELEVANT_IMAGE_META_RE.search(meta_blob):
        return -1.0

    # Domain keywords from core subject and query (Unicode-aware incl. Devanagari combining marks)
    src_str = f"{core_subject} {query}".lower()
    domain_words = [w for w in _extract_unicode_tokens(src_str, min_len=3) if w not in _POETIC_QUERY_NOISE]
    if not domain_words:
        return 1.0

    subj_words = [w for w in _extract_unicode_tokens(core_subject.lower(), min_len=3) if w not in _POETIC_QUERY_NOISE]
    hits = sum(1 for w in set(domain_words) if w in meta_blob)
    subj_hits = sum(1 for w in set(subj_words) if w in meta_blob) if subj_words else hits

    if hits == 0:
        return -1.0
    if subj_words and subj_hits == 0 and hits < 2:
        return -1.0
    return float(hits) + (0.5 * float(subj_hits))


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
            artist = html.unescape(re.sub(r"<[^>]+>", "", artist_raw)).strip()[:60]
            lic = html.unescape(lic)
            results.append({
                "url": img_url,
                "title": html.unescape(str(pg.get("title") or query).replace("File:", "").strip()),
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
            if _IRRELEVANT_IMAGE_META_RE.search(low_meta):
                continue
            cand_obj = {
                "url": img_url,
                "title": str(h.get("title") or query).strip(),
                "source": str(h.get("source") or "Web Search"),
                "license": "Web Image",
                "attribution": str(h.get("source") or urlparse(img_url).netloc),
                "width": int(h.get("width") or 0),
                "height": int(h.get("height") or 0),
            }
            if score_image_candidate_relevance(cand_obj, query) <= 0:
                continue
            results.append(cand_obj)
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

            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                rgb_im = bg
            else:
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
    core_subject: str = "",
    candidate_override: Optional[list[dict[str, Any]]] = None,
) -> list[dict[str, Any]]:
    """
    Search free high-resolution images (Wikimedia Commons -> DDGS -> optional Pexels/Unsplash),
    filter out watermarked/clipart/slide-screenshot sites, score domain relevance,
    validate via Pillow, and return center-cropped local files.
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

    # Rank and filter candidates by domain relevance before downloading
    scored_candidates: list[tuple[float, dict[str, Any]]] = []
    for cand in candidates:
        rel_sc = score_image_candidate_relevance(cand, clean_q, core_subject=core_subject)
        if rel_sc < 0:
            continue
        scored_candidates.append((rel_sc, cand))
    scored_candidates.sort(key=lambda pair: pair[0], reverse=True)

    if not scored_candidates:
        return []

    prepared: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    needs_http = any(c.get("_raw_bytes") is None for _, c in scored_candidates)

    def _process_candidates(dl: httpx.Client | None) -> None:
        for _score, cand in scored_candidates:
            if len(prepared) >= count:
                break
            u = str(cand.get("url") or "").strip()
            if not u or u in seen_urls or is_watermarked_or_blocked_url(u):
                continue
            seen_urls.add(u)
            raw_bytes = cand.get("_raw_bytes")
            if raw_bytes is None:
                if dl is None:
                    continue
                try:
                    cur_u = u
                    raw_bytes = None
                    for _hop in range(_MAX_IMAGE_REDIRECTS + 1):
                        if is_watermarked_or_blocked_url(cur_u) or _is_ssrf_url(cur_u, resolve_dns=True):
                            break
                        with dl.stream("GET", cur_u, follow_redirects=False) as resp:
                            if resp.status_code in (301, 302, 303, 307, 308):
                                loc = resp.headers.get("location") or ""
                                if not loc:
                                    break
                                from urllib.parse import urljoin
                                cur_u = urljoin(cur_u, loc)
                                continue
                            if resp.status_code != 200:
                                break
                            final_u = str(resp.url or cur_u)
                            if is_watermarked_or_blocked_url(final_u) or _is_ssrf_url(final_u, resolve_dns=True):
                                break
                            ctype = str(resp.headers.get("content-type") or "").lower()
                            url_path = urlparse(final_u).path.lower()
                            if "image/" not in ctype and not url_path.endswith((".jpg", ".jpeg", ".png", ".webp")):
                                break
                            buf = bytearray()
                            too_big = False
                            for chunk in resp.iter_bytes(chunk_size=65536):
                                buf.extend(chunk)
                                if len(buf) > _MAX_IMAGE_BYTES:
                                    too_big = True
                                    break
                            if not too_big:
                                raw_bytes = bytes(buf)
                            break
                    if raw_bytes is None:
                        continue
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
                    "relevance_score": _score,
                })

    if needs_http:
        try:
            with httpx.Client(timeout=10.0, headers=_HEADERS, follow_redirects=False) as dl:
                _process_candidates(dl)
        except Exception as e:
            logger.debug(f"Web image HTTP client error for {clean_q!r}: {e}", "IMAGES")
    else:
        _process_candidates(None)
    return prepared
