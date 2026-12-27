"""
ARIA — Keyless Deep Web Research & Website Image Curation Engine
Zero mandatory API keys. Inference stays 100% local (`OLLAMA_NO_CLOUD=1`).

Pipeline tuned specifically for local 4B–9B parameter models on 6 GB VRAM:
  1. Privacy-safe multi-angle query planning (strips local paths/emails/secrets).
  2. Parallel keyless search (`ddgs`) + optional Wikipedia REST summary lookup.
  3. Selective concurrent page fetch (SSRF-hardened manual redirects + `trafilatura` Markdown).
  4. CPU-side paragraph chunking & pure-Python BM25 passage ranking inside the caller's token budget.
  5. Relevant website image extraction directly from fetched article HTML (`og:image`, `twitter:image`,
     content `<img>` + `srcset` + `<figcaption>`/`alt`), quality/relevance gated via Pillow, re-encoded
     cleanly as JPEG under `WEB_IMAGES_DIR` (served strictly via `/api/local_image`, zero remote browser calls).
  6. Untrusted-content isolation via `safety.security.wrap_untrusted_content` and graceful offline fallback.
"""

from __future__ import annotations

import hashlib
import html as _html
import io
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageOps

from config import WEB_IMAGES_DIR
from core.contracts import IntentCategory, ResponseMode
from memory.logger import logger
from safety.security import wrap_untrusted_content
from tools.browser_control import _is_blocked_http_target
from tools.web_images import (
    BLOCKED_STOCK_DOMAINS,
    _is_ssrf_url,
    _search_wikimedia_commons,
    is_watermarked_or_blocked_url,
    score_image_candidate_relevance,
)

# ─── Constants & Bounded Policies ──────────────────────────────────────────────
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
_WIKI_USER_AGENT = "ARIA-Desktop-Assistant/7.1 (local-research-client)"
_MAX_HTML_BYTES = 4 * 1024 * 1024        # 4 MB HTML fetch cap per page
_MAX_IMAGE_BYTES = 8 * 1024 * 1024       # 8 MB download cap per image
_MAX_REDIRECTS = 5
_CACHE_TTL_SECONDS = 900.0               # 15 min in-memory extraction cache
_CACHE_MAX_ENTRIES = 48
WEB_IMAGES_MAX_TOTAL_BYTES = 40 * 1024 * 1024  # 40 MB LRU cap on cached website images

_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "if", "then", "else", "when", "where", "why", "how",
    "what", "which", "who", "whom", "whose", "is", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "do", "does", "did", "can", "could", "will", "would", "shall", "should",
    "may", "might", "must", "to", "of", "in", "on", "at", "by", "for", "with", "about", "against",
    "between", "into", "through", "during", "before", "after", "above", "below", "from", "up", "down",
    "out", "off", "over", "under", "again", "further", "once", "here", "there", "all", "any", "both",
    "each", "few", "more", "most", "other", "some", "such", "no", "nor", "not", "only", "own", "same",
    "so", "than", "too", "very", "just", "also", "now", "please", "pls", "tell", "give", "show",
    "explain", "describe", "help", "me", "my", "our", "your", "their", "this", "that", "these", "those",
    "it", "its", "them", "they", "we", "you", "need", "want", "know", "make", "write", "find",
    "search", "web", "online", "internet", "google", "deep", "depth", "detail", "detailed", "response",
    "answer", "summary", "summarize", "overview", "using", "based", "look", "check", "images", "image",
    "picture", "pictures", "photo", "photos", "display", "relevant", "website", "websites",
})

_SPAM_OR_LOW_VALUE_DOMAINS = (
    "pinterest.",
    "quora.com",
    "tiktok.com",
    "instagram.com",
    "facebook.com",
    "linkedin.com/pulse",
    "scribd.com",
    "coursehero.com",
    "chegg.com",
    "studocu.com",
    "slideshare.net",
    "w3schools.com",  # prefer MDN / official docs for depth when available
)

_IMAGE_JUNK_URL_RE = re.compile(
    r"(?:^|[/_\-.?=&])(?:logo|logos|icon|icons|favicon|avatar|avatars|sprite|sprites|badge|badges|"
    r"button|buttons|pixel|tracker|tracking|beacon|blank|spacer|placeholder|default[-_]?(?:img|image|thumb|avatar)|"
    r"author|profile|emoji|emojis|arrow|arrows|chevron|loader|spinner|captcha|share|social|"
    r"facebook|twitter|instagram|linkedin|youtube[-_]?icon|whatsapp|newsletter|subscribe|banner[-_]?ad|"
    r"ad[-_]?banner|ads?/|doubleclick|googlesyndication|scorecardresearch|gravatar|1x1|blank\.gif|"
    r"loading\.gif|transparent\.png|cookie|gdpr)(?:$|[/_\-.?=&\d])",
    re.IGNORECASE,
)

_IMAGE_JUNK_ALT_RE = re.compile(
    r"\b(?:logo|icon|avatar|profile\s+picture|headshot|author\s+photo|favicon|sprite|badge|"
    r"subscribe|newsletter|advertisement|sponsored|cookie|share\s+on|follow\s+us|button|arrow|"
    r"loading|placeholder|thumbnail\s+placeholder|watermark|shutterstock|getty)\b",
    re.IGNORECASE,
)

_BOILERPLATE_LINE_RE = re.compile(
    r"^(?:cookie|accept\s+all|reject\s+all|privacy\s+policy|terms\s+of\s+(?:use|service)|"
    r"subscribe|sign\s+up|log\s+in|sign\s+in|newsletter|advertisement|sponsored\s+content|"
    r"follow\s+us|share\s+this|read\s+more|related\s+articles|all\s+rights\s+reserved|"
    r"copyright\s*©?|table\s+of\s+contents|skip\s+to\s+content|menu|navigation|breadcrumb)\b",
    re.IGNORECASE,
)

_LOCAL_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\"'<>|]+")
_UNIX_HOME_RE = re.compile(r"(?:/home/|/Users/)[^\s\"'<>|]+")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SECRET_LIKE_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_\-]{12,}|AIza[A-Za-z0-9_\-]{12,}|ghp_[A-Za-z0-9]{12,}|Bearer\s+\S+)\b"
)

_RECENCY_CUE_RE = re.compile(
    r"\b(?:latest|recent|recently|current|currently|today|yesterday|this\s+(?:week|month|year)|"
    r"news|update|updates|release|released|version|pricing|price|cost|weather|score|standings|"
    r"stock|market|gdp|population|ceo|president|winner|award|202[4-9]|203\d|new\s+in)\b",
    re.IGNORECASE,
)

_COMPARISON_CUE_RE = re.compile(r"\b(?:vs\.?|versus|compare|comparison|difference|differences|pros\s+and\s+cons|better\s+than)\b", re.IGNORECASE)
_CODE_ONLY_CUE_RE = re.compile(
    r"\b(?:write\s+a\s+(?:c|c\+\+|python|java|js|javascript|rust|go|sql)\s+(?:program|script|function)|"
    r"fix\s+this\s+(?:bug|error|code)|debug\s+this|refactor\s+this|reverse\s+a\s+linked\s+list|"
    r"binary\s+search\s+in\s+(?:c|python|java))\b",
    re.IGNORECASE,
)
_EXPLICIT_WEB_CUE_RE = re.compile(
    r"\b(?:search\s+(?:the\s+)?web|look\s+up|find\s+online|web\s+search|from\s+the\s+internet|"
    r"research\s+|latest\s+news|current\s+events|sources?|citations?|references?)\b",
    re.IGNORECASE,
)
_VISUAL_SKIP_RE = re.compile(
    r"\b(?:syntax\s+error|traceback|stack\s+trace|regex\s+for|sql\s+query|bash\s+command|"
    r"powershell\s+command|json\s+schema|unit\s+test|hello\s+world)\b",
    re.IGNORECASE,
)

_HTML_CACHE_LOCK = threading.Lock()
_HTML_CACHE: dict[str, tuple[float, "WebPageDoc"]] = {}


# ─── Data Structures ───────────────────────────────────────────────────────────

@dataclass
class WebSearchResult:
    title: str
    url: str
    snippet: str
    query: str = ""
    domain: str = ""
    source_engine: str = "ddgs"


@dataclass
class RawImageCandidate:
    url: str
    page_url: str
    page_title: str
    page_domain: str
    alt: str = ""
    caption: str = ""
    is_og: bool = False
    in_article: bool = False
    declared_width: int = 0
    declared_height: int = 0
    from_article: bool = True
    license: str = "Web Image"
    relevance_score: float = 0.0


@dataclass
class WebPageDoc:
    url: str
    title: str
    domain: str
    markdown: str
    html: str = ""
    snippet: str = ""
    reader_engine: str = "trafilatura"
    image_candidates: list[RawImageCandidate] = field(default_factory=list)
    fetch_ok: bool = False


@dataclass
class WebImageAsset:
    path: str
    name: str
    caption: str
    source_url: str
    source_domain: str
    source_title: str
    width: int
    height: int
    aspect_ratio: float
    from_article: bool = True
    is_diagram_like: bool = False
    relevance_score: float = 0.0

    def to_gallery_item(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "name": self.name,
            "caption": self.caption,
            "source_url": self.source_url,
            "source_domain": self.source_domain,
            "source_title": self.source_title,
            "width": self.width,
            "height": self.height,
            "aspect_ratio": round(self.aspect_ratio, 3),
            "from_article": self.from_article,
            "fit": "contain" if self.is_diagram_like else "cover",
        }


@dataclass
class RankedPassage:
    source_idx: int
    url: str
    title: str
    domain: str
    text: str
    score: float


@dataclass
class WebResearchPack:
    enabled: bool = True
    ok: bool = False
    offline_or_failed: bool = False
    error: str = ""
    queries: list[str] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    passages: list[RankedPassage] = field(default_factory=list)
    images: list[WebImageAsset] = field(default_factory=list)
    gallery_component: dict[str, Any] | None = None
    context_block: str = ""
    injection_flags: list[str] = field(default_factory=list)
    pages_fetched: int = 0
    duration_ms: int = 0

    def to_status_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "ok": self.ok,
            "offline_or_failed": self.offline_or_failed,
            "error": self.error,
            "queries": list(self.queries),
            "source_count": len(self.sources),
            "pages_fetched": self.pages_fetched,
            "passage_count": len(self.passages),
            "image_count": len(self.images),
            "duration_ms": self.duration_ms,
        }


# ─── Privacy & Query Helpers ───────────────────────────────────────────────────

def _extract_domain(url: str) -> str:
    try:
        host = (urlparse(str(url or "")).hostname or "").lower().strip()
        if host.startswith("www."):
            host = host[4:]
        return host
    except Exception:
        return ""


def _sanitize_query_for_web(text: str) -> str:
    """Strip local paths, emails, secrets, and extra whitespace before any outbound search."""
    s = str(text or "")
    s = _LOCAL_PATH_RE.sub(" ", s)
    s = _UNIX_HOME_RE.sub(" ", s)
    s = _EMAIL_RE.sub(" ", s)
    s = _SECRET_LIKE_RE.sub(" ", s)
    s = re.sub(r"```[\s\S]*?```", " ", s)
    s = re.sub(r"[\r\n\t]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _tokenize(text: str, *, drop_stop: bool = True, min_len: int = 2) -> list[str]:
    raw = re.findall(r"[A-Za-z0-9][A-Za-z0-9+#._\-]*", str(text or "").lower())
    out: list[str] = []
    for tok in raw:
        tok = tok.strip("._-")
        if len(tok) < min_len:
            continue
        if "-" in tok:
            for sub in tok.split("-"):
                sub = sub.strip("._")
                if len(sub) >= min_len and (not drop_stop or sub not in _STOPWORDS):
                    out.append(sub)
        if drop_stop and tok in _STOPWORDS:
            continue
        out.append(tok)
    return out


def plan_search_queries(user_command: str, *, mode: str = "auto", max_queries: int = 3) -> list[str]:
    """
    Build 1–3 privacy-safe, multi-angle search queries tuned for keyless `ddgs`.
    Strips conversational filler and local sensitive strings.
    """
    sanitized = _sanitize_query_for_web(user_command)
    if not sanitized:
        return []

    # Strip leading polite imperatives while keeping core entities/year/technical terms intact
    core = re.sub(
        r"^(?:please\s+|pls\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+)?"
        r"(?:explain|describe|tell\s+me\s+about|what\s+is|what\s+are|how\s+does|how\s+do|why\s+is|why\s+do|"
        r"give\s+me\s+(?:a\s+)?(?:detailed|deep|in-depth|comprehensive)\s+(?:explanation|overview|breakdown|summary)\s+(?:of|on|about)|"
        r"search\s+(?:the\s+)?web\s+(?:for|about)|research|look\s+up|find\s+out\s+about|summarize)\s+",
        "",
        sanitized,
        flags=re.IGNORECASE,
    ).strip(" ?.!,:;")

    # Strip trailing fluff like "with images" or "in depth"
    core = re.sub(
        r"\s+(?:in\s+depth|in\s+detail|with\s+sources?|with\s+images?|from\s+the\s+web|online|please|pls)[?.!]*$",
        "",
        core,
        flags=re.IGNORECASE,
    ).strip(" ?.!,:;")

    if len(core) < 3:
        core = sanitized[:140].strip(" ?.!,:;")
    primary = core[:130].strip()

    if mode == "quick" or max_queries <= 1:
        return [primary]

    queries: list[str] = [primary]
    toks = _tokenize(primary, drop_stop=True, min_len=2)
    concise_topic = " ".join(dict.fromkeys(toks[:7])).strip()

    if _COMPARISON_CUE_RE.search(sanitized):
        # Split "A vs B" angles subtly for broader coverage
        parts = re.split(r"\b(?:vs\.?|versus)\b", primary, maxsplit=1, flags=re.IGNORECASE)
        if len(parts) == 2:
            a = " ".join(_tokenize(parts[0], drop_stop=True, min_len=2)[:4])
            b = " ".join(_tokenize(parts[1], drop_stop=True, min_len=2)[:4])
            if a and b:
                queries.append(f"{a} {b} comparison benchmarks trade-offs")
    elif _RECENCY_CUE_RE.search(sanitized):
        year_match = re.search(r"\b20\d{2}\b", sanitized)
        year_tok = year_match.group(0) if year_match else ""
        if concise_topic and year_tok and year_tok not in concise_topic:
            queries.append(f"{concise_topic} {year_tok} details")
        elif concise_topic:
            queries.append(f"{concise_topic} latest official details")
    else:
        if concise_topic and len(toks) >= 2 and max_queries >= 2:
            queries.append(f"{concise_topic} overview key facts")
        if concise_topic and len(toks) >= 2 and max_queries >= 3 and mode in ("explain", "research", "deep"):
            queries.append(f"{concise_topic} technical details examples")

    # Deduplicate case-insensitively while preserving order
    deduped: list[str] = []
    seen: set[str] = set()
    for q in queries:
        qn = re.sub(r"\s+", " ", q).strip()
        key = qn.lower()
        if qn and key not in seen:
            seen.add(key)
            deduped.append(qn)
        if len(deduped) >= max_queries:
            break
    return deduped


def should_use_web_grounding(
    command: str,
    contract: Any = None,
    *,
    web_search_enabled: bool = False,
    has_attachments: bool = False,
) -> bool:
    """
    Smart gate deciding whether this turn should run keyless web grounding.
    - Returns False when the Web toggle is OFF (strict offline-first default).
    - Skips desktop/app/file/document-creation/pure-code-edit/localhost operational tasks
      so leaving Web ON never hijacks "open notepad" or "organize Downloads".
    - Triggers for knowledge, comparisons, tutorials, current events, general Q&A,
      and read-only web research.
    """
    if not web_search_enabled:
        return False
    cmd = (command or "").strip()
    if len(cmd) < 4:
        return False

    # Pure greetings / thanks
    if re.fullmatch(
        r"(?:hi|hello|hey|yo|sup|good\s+(?:morning|afternoon|evening)|thanks|thank\s+you|ok|okay|bye|goodbye)[!.?]*",
        cmd,
        re.IGNORECASE,
    ):
        return False

    # Don't leak attached local document questions to the web unless explicitly asked
    if has_attachments and not _EXPLICIT_WEB_CUE_RE.search(cmd):
        return False

    if contract is None:
        return not bool(_CODE_ONLY_CUE_RE.search(cmd))

    fp_kind = str((getattr(contract, "fast_path", None) or {}).get("kind") or "")
    if fp_kind in (
        "deterministic_time",
        "deterministic_math",
        "deterministic_sysinfo",
        "deterministic_app",
        "deterministic_navigate",
        "deterministic_desktop_action",
        "deterministic_file_action",
        "deterministic_undo",
        "deterministic_routine",
        "direct_document",
    ):
        return False

    intent = str(getattr(contract, "intent", "") or "").lower()
    # Skip operational/mutating desktop, browser click/login, file, code-exec, media tasks
    if intent in (
        IntentCategory.DESKTOP_OPERATION,
        IntentCategory.BROWSER_OPERATION,
        IntentCategory.COMMUNICATION,
        IntentCategory.MEDIA_PLAYBACK,
        IntentCategory.FILE_MANAGEMENT,
        IntentCategory.DOCUMENT_CREATION,
        IntentCategory.DOCUMENT_MODIFICATION,
        IntentCategory.CODE_EXECUTION,
        IntentCategory.DEBUGGING,
        IntentCategory.COMBINED_WORKFLOW,
    ):
        return False

    if intent == IntentCategory.WEB_RESEARCH:
        # Only use fast read-only grounding when it's not pointing strictly to a localhost URL
        if re.search(r"\b(?:127\.0\.0\.1|localhost|0\.0\.0\.0|\.local)\b", cmd, re.IGNORECASE):
            return False
        return True

    if intent in (
        IntentCategory.KNOWLEDGE_EXPLANATION,
        IntentCategory.INFORMATION_RETRIEVAL,
        IntentCategory.GENERAL_CONVERSATION,
    ):
        # Skip trivial pure code-generation prompts unless user mentions web/latest/docs
        if _CODE_ONLY_CUE_RE.search(cmd) and not _EXPLICIT_WEB_CUE_RE.search(cmd) and not _RECENCY_CUE_RE.search(cmd):
            return False
        return True

    # For math/data/visual explanation turns, only web-search if user explicitly asks for current/real-world web info
    if _EXPLICIT_WEB_CUE_RE.search(cmd) or _RECENCY_CUE_RE.search(cmd):
        return True
    return False


# ─── Search Backends (Keyless) ─────────────────────────────────────────────────

def _ddgs_text_search(query: str, max_results: int = 6) -> list[WebSearchResult]:
    out: list[WebSearchResult] = []
    try:
        from ddgs import DDGS
        with DDGS() as ddgs:
            rows = list(ddgs.text(query, max_results=max_results, safesearch="moderate"))
        for row in rows:
            if not isinstance(row, dict):
                continue
            href = str(row.get("href") or row.get("url") or "").strip()
            if not href.startswith(("http://", "https://")):
                continue
            blk, _ = _is_blocked_http_target(href, resolve_dns=False)
            if blk:
                continue
            dom = _extract_domain(href)
            if not dom or any(bad in dom for bad in _SPAM_OR_LOW_VALUE_DOMAINS):
                continue
            out.append(
                WebSearchResult(
                    title=str(row.get("title") or dom).strip()[:180],
                    url=href,
                    snippet=re.sub(r"\s+", " ", str(row.get("body") or row.get("snippet") or "")).strip()[:450],
                    query=query,
                    domain=dom,
                    source_engine="ddgs",
                )
            )
    except Exception as exc:
        logger.debug(f"DDGS text search failed for {query!r}: {exc}", "WEB_RESEARCH")
    return out


def search_wikipedia_summary(query: str, *, timeout: float = 5.0) -> tuple[WebPageDoc | None, list[RawImageCandidate]]:
    """
    Keyless MediaWiki REST/search enrichment for encyclopedic background & high-resolution lead image.
    Returns `(page_doc, image_candidates)` or `(None, [])` on miss/offline.
    """
    clean_q = _sanitize_query_for_web(query)
    if not clean_q or _RECENCY_CUE_RE.search(clean_q):
        return None, []
    headers = {"User-Agent": _WIKI_USER_AGENT}
    try:
        s_resp = requests.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": clean_q,
                "srlimit": 2,
                "format": "json",
            },
            headers=headers,
            timeout=timeout,
        )
        if s_resp.status_code != 200:
            return None, []
        hits = ((s_resp.json().get("query") or {}).get("search")) or []
        if not hits:
            return None, []

        q_toks = set(_tokenize(clean_q, drop_stop=True, min_len=3))
        chosen_title = ""
        for h in hits:
            ht = str(h.get("title") or "").strip()
            ht_toks = set(_tokenize(ht, drop_stop=True, min_len=3))
            if ht and (not q_toks or (ht_toks & q_toks)):
                chosen_title = ht
                break
        if not chosen_title:
            return None, []

        encoded_t = chosen_title.replace(" ", "_")
        sum_resp = requests.get(
            f"https://en.wikipedia.org/api/rest_v1/page/summary/{encoded_t}",
            headers=headers,
            timeout=timeout,
        )
        if sum_resp.status_code != 200:
            return None, []
        data = sum_resp.json()
        if str(data.get("type") or "") == "disambiguation":
            return None, []
        extract = str(data.get("extract") or "").strip()
        page_url = str(((data.get("content_urls") or {}).get("desktop") or {}).get("page") or f"https://en.wikipedia.org/wiki/{encoded_t}")
        page_title = str(data.get("title") or chosen_title).strip()
        if not extract or len(extract) < 80:
            return None, []

        imgs: list[RawImageCandidate] = []
        orig_img = data.get("originalimage") or {}
        thumb_img = data.get("thumbnail") or {}
        img_src = str(thumb_img.get("source") or orig_img.get("source") or "").strip()
        if img_src and not is_watermarked_or_blocked_url(img_src) and not _IMAGE_JUNK_URL_RE.search(img_src):
            imgs.append(
                RawImageCandidate(
                    url=img_src,
                    page_url=page_url,
                    page_title=page_title,
                    page_domain="en.wikipedia.org",
                    alt=str(data.get("description") or page_title),
                    caption=f"{page_title} — {str(data.get('description') or 'Wikipedia overview')}".strip(" —"),
                    is_og=True,
                    in_article=True,
                    declared_width=int(thumb_img.get("width") or orig_img.get("width") or 0),
                    declared_height=int(thumb_img.get("height") or orig_img.get("height") or 0),
                    from_article=True,
                    license="Wikimedia / Wikipedia",
                )
            )
        doc = WebPageDoc(
            url=page_url,
            title=f"{page_title} — Wikipedia",
            domain="en.wikipedia.org",
            markdown=extract,
            snippet=extract[:300],
            reader_engine="wikipedia_rest",
            image_candidates=imgs,
            fetch_ok=True,
        )
        return doc, imgs
    except Exception as exc:
        logger.debug(f"Wikipedia summary skipped for {clean_q!r}: {exc}", "WEB_RESEARCH")
        return None, []


# ─── SSRF-Safe HTML Fetch + Article Image Extraction ───────────────────────────

def _pick_best_srcset_url(srcset: str, base_url: str) -> tuple[str, int]:
    """Choose the best medium-high resolution candidate from a responsive srcset attribute."""
    best_url = ""
    best_w = 0
    for part in str(srcset or "").split(","):
        pieces = part.strip().split()
        if not pieces:
            continue
        raw_u = pieces[0].strip()
        if not raw_u or raw_u.startswith("data:"):
            continue
        w_val = 0
        if len(pieces) >= 2:
            desc = pieces[1].lower()
            m_w = re.match(r"(\d+)w$", desc)
            m_x = re.match(r"(\d+(?:\.\d+)?)x$", desc)
            if m_w:
                w_val = int(m_w.group(1))
            elif m_x:
                w_val = int(float(m_x.group(1)) * 600)
        # Prefer crisp 640–1600px images without grabbing absurd 6000px raw TIFFs
        score_w = w_val if w_val <= 1800 else 1799
        if score_w >= best_w:
            best_w = w_val
            best_url = urljoin(base_url, raw_u)
    return best_url, best_w


def _score_candidate_metadata(
    cand: RawImageCandidate,
    query_tokens: set[str],
    subject_tokens: set[str],
) -> float:
    """
    Score how relevant and clean an image candidate extracted from a webpage is.
    Returns negative value to reject junk/unrelated images cleanly.
    """
    url_l = cand.url.lower()
    if not url_l.startswith(("http://", "https://")):
        return -10.0
    if is_watermarked_or_blocked_url(cand.url):
        return -10.0
    parsed_path = urlparse(url_l).path
    if parsed_path.endswith((".svg", ".ico", ".gif", ".bmp", ".tif", ".tiff")):
        return -10.0
    if _IMAGE_JUNK_URL_RE.search(url_l):
        return -10.0
    alt_cap = f"{cand.alt} {cand.caption}".strip()
    if alt_cap and _IMAGE_JUNK_ALT_RE.search(alt_cap):
        return -10.0
    # Tiny declared dimensions reject icons/avatars early before HTTP download
    if (0 < cand.declared_width < 260) or (0 < cand.declared_height < 160):
        return -10.0

    # Score lexical relevance across alt text, figcaption, filename, and page title
    filename_hint = Path(parsed_path).stem.replace("-", " ").replace("_", " ")
    img_blob = f"{alt_cap} {filename_hint}".lower()
    page_blob = f"{cand.page_title} {cand.page_domain}".lower()
    img_toks = set(_tokenize(img_blob, drop_stop=True, min_len=3))
    page_toks = set(_tokenize(page_blob, drop_stop=True, min_len=3))

    score = 0.0
    direct_hits = len(img_toks & query_tokens)
    subj_hits = len(img_toks & subject_tokens)
    page_hits = len(page_toks & query_tokens)

    # Stem prefix match helps plurals/morphological variants ("transformer"/"transformers")
    if direct_hits == 0 and query_tokens:
        q_stems = {t[:5] for t in query_tokens if len(t) >= 5}
        i_stems = {t[:5] for t in img_toks if len(t) >= 5}
        if q_stems & i_stems:
            direct_hits = 1

    # Require genuine relevance signal either directly in image meta OR a curated OG/article image on a strongly matching page
    if direct_hits == 0:
        if (cand.is_og or cand.in_article) and page_hits >= max(1, min(2, len(query_tokens))):
            score += 0.8 + 0.3 * page_hits
        else:
            return -1.0
    else:
        score += 2.2 * direct_hits + 1.1 * subj_hits + 0.35 * page_hits

    if cand.in_article:
        score += 1.4
    if cand.is_og:
        score += 0.9
    if cand.caption and len(cand.caption) >= 12:
        score += 0.7
    if any(k in img_blob for k in ("diagram", "architecture", "chart", "figure", "graph", "illustration", "map", "schematic")):
        score += 0.8
    if cand.declared_width >= 600:
        score += 0.5
    return score


def extract_relevant_images_from_html(
    html_text: str,
    page_url: str,
    page_title: str,
    query: str,
    *,
    max_per_page: int = 3,
) -> list[RawImageCandidate]:
    """
    Extract high-signal, relevant images directly from a fetched article's HTML.
    Prefers content `<figure>/<img>` inside `<article>`/`<main>` and `og:image`,
    filtering out logos, icons, ads, trackers, SVGs, avatars, and watermarked stock sites.
    """
    if not html_text or len(html_text) < 200:
        return []
    page_dom = _extract_domain(page_url)
    query_tokens = set(_tokenize(query, drop_stop=True, min_len=3))
    subject_tokens = set(_tokenize(query, drop_stop=True, min_len=3)[:4])

    try:
        soup = BeautifulSoup(html_text, "html.parser")
    except Exception:
        return []

    raw_cands: list[RawImageCandidate] = []
    seen_urls: set[str] = set()

    def _add_cand(c: RawImageCandidate) -> None:
        norm_u = c.url.split("#")[0].strip()
        if not norm_u or norm_u in seen_urls:
            return
        seen_urls.add(norm_u)
        sc = _score_candidate_metadata(c, query_tokens, subject_tokens)
        if sc >= 0.8:
            c.relevance_score = sc
            raw_cands.append(c)

    # 1. Article/main content images (richest captions & highest topical relevance)
    article_root = (
        soup.find("article")
        or soup.find("main")
        or soup.find(attrs={"role": "main"})
        or soup.find("div", class_=re.compile(r"\b(?:article|post|entry|content|story|wiki|mw-parser-output)\b", re.I))
    )
    img_nodes = article_root.find_all("img", limit=40) if article_root is not None else soup.find_all("img", limit=24)

    for img in img_nodes:
        # Skip images explicitly inside header/footer/nav/aside chrome
        if img.find_parent(["header", "footer", "nav", "aside"]):
            continue
        cls_id = f"{' '.join(img.get('class') or [])} {img.get('id') or ''}".lower()
        if re.search(r"\b(?:logo|icon|avatar|emoji|badge|social|ad|banner|author|gravatar|pixel)\b", cls_id):
            continue

        chosen_url = ""
        decl_w = 0
        decl_h = 0
        try:
            decl_w = int(re.sub(r"[^\d]", "", str(img.get("width") or "")) or 0)
            decl_h = int(re.sub(r"[^\d]", "", str(img.get("height") or "")) or 0)
        except ValueError:
            pass

        srcset_val = str(img.get("srcset") or img.get("data-srcset") or "").strip()
        if srcset_val:
            ss_u, ss_w = _pick_best_srcset_url(srcset_val, page_url)
            if ss_u:
                chosen_url = ss_u
                decl_w = max(decl_w, ss_w)
        if not chosen_url:
            for attr in ("data-original", "data-lazy-src", "data-src", "src"):
                val = str(img.get(attr) or "").strip()
                if val and not val.startswith("data:"):
                    chosen_url = urljoin(page_url, val)
                    break
        if not chosen_url:
            continue

        alt = re.sub(r"\s+", " ", str(img.get("alt") or img.get("title") or "")).strip()[:220]
        caption = ""
        fig = img.find_parent("figure")
        if fig is not None:
            fc = fig.find("figcaption")
            if fc is not None:
                caption = re.sub(r"\s+", " ", fc.get_text(" ", strip=True)).strip()[:240]
        if not caption:
            # Check Wikimedia-style thumbcaption sibling
            parent = img.parent
            for _ in range(2):
                if parent is None:
                    break
                tc = parent.find(class_=re.compile(r"thumbcaption|caption", re.I))
                if tc is not None and tc is not img:
                    caption = re.sub(r"\s+", " ", tc.get_text(" ", strip=True)).strip()[:240]
                    break
                parent = parent.parent

        _add_cand(
            RawImageCandidate(
                url=chosen_url,
                page_url=page_url,
                page_title=page_title,
                page_domain=page_dom,
                alt=alt,
                caption=caption or alt or page_title,
                is_og=False,
                in_article=(article_root is not None),
                declared_width=decl_w,
                declared_height=decl_h,
                from_article=True,
            )
        )

    # 2. OpenGraph / Twitter card lead image (great clean hero photo when article images lack metadata)
    for attr_name, attr_val in (("property", "og:image"), ("name", "twitter:image"), ("property", "og:image:secure_url")):
        meta = soup.find("meta", attrs={attr_name: attr_val})
        if not meta:
            continue
        raw_u = str(meta.get("content") or "").strip()
        if not raw_u or raw_u.startswith("data:"):
            continue
        og_alt_meta = soup.find("meta", attrs={"property": "og:image:alt"}) or soup.find("meta", attrs={"name": "twitter:image:alt"})
        og_alt = re.sub(r"\s+", " ", str(og_alt_meta.get("content") if og_alt_meta else "")).strip()[:200]
        _add_cand(
            RawImageCandidate(
                url=urljoin(page_url, raw_u),
                page_url=page_url,
                page_title=page_title,
                page_domain=page_dom,
                alt=og_alt or page_title,
                caption=og_alt or page_title,
                is_og=True,
                in_article=True,
                from_article=True,
            )
        )

    raw_cands.sort(key=lambda c: (c.relevance_score, int(c.in_article), int(bool(c.caption))), reverse=True)
    return raw_cands[:max_per_page]


def _fetch_and_extract_page(
    result: WebSearchResult,
    user_query: str,
    *,
    timeout: float = 9.0,
    include_images: bool = True,
) -> WebPageDoc:
    """
    SSRF-safe manual-redirect HTML fetch + `trafilatura` Markdown extraction + article image harvesting.
    Uses a short in-memory TTL cache to speed up follow-up queries.
    """
    url = result.url
    cache_key = f"{url}::{int(include_images)}"
    now = time.time()
    with _HTML_CACHE_LOCK:
        hit = _HTML_CACHE.get(cache_key)
        if hit and (now - hit[0]) <= _CACHE_TTL_SECONDS:
            return hit[1]

    doc = WebPageDoc(
        url=url,
        title=result.title,
        domain=result.domain or _extract_domain(url),
        markdown=result.snippet,
        snippet=result.snippet,
        reader_engine="snippet_fallback",
        fetch_ok=False,
    )

    cur_url = url
    resp = None
    try:
        with requests.Session() as sess:
            for _ in range(_MAX_REDIRECTS + 1):
                blk, blk_reason = _is_blocked_http_target(cur_url, resolve_dns=True)
                if blk:
                    logger.debug(f"Blocked web research URL {cur_url!r}: {blk_reason}", "WEB_RESEARCH")
                    return doc
                r_hop = sess.get(
                    cur_url,
                    headers={"User-Agent": _USER_AGENT, "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"},
                    timeout=timeout,
                    stream=True,
                    allow_redirects=False,
                )
                if r_hop.status_code in (301, 302, 303, 307, 308):
                    loc = r_hop.headers.get("Location") or r_hop.headers.get("location") or ""
                    r_hop.close()
                    if not loc:
                        return doc
                    cur_url = urljoin(cur_url, loc)
                    continue
                resp = r_hop
                break
            if resp is None or resp.status_code >= 400:
                if resp is not None:
                    resp.close()
                return doc
            try:
                ctype = str(resp.headers.get("Content-Type") or "").lower()
                if ctype and "html" not in ctype and "xml" not in ctype and "text/plain" not in ctype:
                    return doc
                final_url = str(resp.url or cur_url)
                blk_f, _ = _is_blocked_http_target(final_url, resolve_dns=True)
                if blk_f:
                    return doc
                buf = bytearray()
                for chunk in resp.iter_content(chunk_size=32768):
                    if chunk:
                        buf.extend(chunk)
                        if len(buf) > _MAX_HTML_BYTES:
                            break
                enc = resp.encoding or resp.apparent_encoding or "utf-8"
                html_text = buf.decode(enc, errors="replace")
            finally:
                resp.close()
    except Exception as exc:
        logger.debug(f"Web page fetch failed for {url!r}: {exc}", "WEB_RESEARCH")
        return doc

    page_title = result.title or _extract_domain(final_url)
    m_t = re.search(r"<title[^>]*>([\s\S]*?)</title>", html_text, re.IGNORECASE)
    if m_t:
        cleaned_t = _html.unescape(re.sub(r"\s+", " ", m_t.group(1)).strip())
        if cleaned_t and len(cleaned_t) <= 180:
            page_title = cleaned_t

    extracted_md = ""
    engine = "bs4_markdownify"
    try:
        import trafilatura
        res_md = trafilatura.extract(
            html_text,
            url=final_url,
            fast=True,
            output_format="markdown",
            include_links=False,
            include_comments=False,
            with_metadata=False,
        )
        if res_md and len(res_md.strip()) >= 120:
            extracted_md = res_md.strip()
            engine = "trafilatura"
    except Exception:
        extracted_md = ""

    if not extracted_md:
        try:
            soup = BeautifulSoup(html_text, "html.parser")
            for el in soup(["script", "style", "nav", "header", "footer", "aside", "noscript", "form"]):
                el.decompose()
            body_text = soup.get_text("\n", strip=True)
            if len(body_text) >= 120:
                extracted_md = body_text
        except Exception:
            extracted_md = ""

    img_cands: list[RawImageCandidate] = []
    if include_images and html_text:
        img_cands = extract_relevant_images_from_html(
            html_text,
            final_url,
            page_title,
            user_query,
            max_per_page=3,
        )

    doc = WebPageDoc(
        url=final_url,
        title=page_title,
        domain=_extract_domain(final_url),
        markdown=(extracted_md[:28000] if extracted_md else result.snippet),
        html="",  # Do not retain raw HTML in memory cache
        snippet=result.snippet,
        reader_engine=engine if extracted_md else "snippet_fallback",
        image_candidates=img_cands,
        fetch_ok=bool(extracted_md),
    )
    with _HTML_CACHE_LOCK:
        if len(_HTML_CACHE) >= _CACHE_MAX_ENTRIES:
            oldest_k = min(_HTML_CACHE, key=lambda k: _HTML_CACHE[k][0])
            _HTML_CACHE.pop(oldest_k, None)
        _HTML_CACHE[cache_key] = (time.time(), doc)
    return doc


# ─── CPU-Side Chunking & Pure-Python BM25 Passage Ranking ─────────────────────

def _chunk_page_markdown(markdown: str, *, target_chars: int = 460, max_chunks: int = 30) -> list[str]:
    """Split extracted article Markdown into clean, boilerplate-free topical chunks."""
    if not markdown:
        return []
    blocks = re.split(r"\n{2,}", markdown.replace("\r\n", "\n"))
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    active_heading = ""

    for raw_b in blocks:
        b = re.sub(r"\s+", " ", raw_b).strip()
        if not b or len(b) < 35:
            if b.startswith("#") and len(b) < 120:
                active_heading = b.lstrip("#").strip()
            continue
        if _BOILERPLATE_LINE_RE.match(b):
            continue
        # Drop link-farm navigation fragments with excessive pipes/bullets
        if b.count("|") >= 5 and len(b) < 260:
            continue
        if b.startswith("#") and len(b) < 120:
            active_heading = b.lstrip("#").strip()
            continue
        piece = f"{active_heading}: {b}" if (active_heading and not cur and len(active_heading) <= 72) else b
        # Only coalesce tiny consecutive fragments (<100 chars each) so distinct paragraphs stay independently ranked by BM25
        if cur and (len(piece) >= 100 or cur_len >= 100 or cur_len + len(piece) > target_chars):
            chunks.append("\n".join(cur)[:target_chars + 220])
            cur = [piece]
            cur_len = len(piece)
        else:
            cur.append(piece)
            cur_len += len(piece)
        if len(chunks) >= max_chunks:
            break
    if cur and len(chunks) < max_chunks:
        chunks.append("\n".join(cur)[:target_chars + 220])
    return chunks


def bm25_select_passages(
    pages: list[WebPageDoc],
    query: str,
    *,
    token_budget: int = 2200,
    max_per_source: int = 3,
    k1: float = 1.5,
    b: float = 0.75,
) -> tuple[list[RankedPassage], list[dict[str, Any]]]:
    """
    Rank paragraph chunks across all fetched pages using pure-Python BM25,
    enforce source diversity, and return the top passages fitting cleanly inside `token_budget`.
    """
    q_tokens = _tokenize(query, drop_stop=True, min_len=2)
    if not q_tokens:
        q_tokens = _tokenize(query, drop_stop=False, min_len=2)
    q_set = set(q_tokens)

    # Index sources first (1-based indices used for inline [1], [2] citations)
    sources: list[dict[str, Any]] = []
    source_chunks: list[tuple[int, WebPageDoc, str, list[str]]] = []
    for doc in pages:
        chunks = _chunk_page_markdown(doc.markdown)
        if not chunks and doc.snippet:
            chunks = [doc.snippet]
        if not chunks:
            continue
        src_idx = len(sources) + 1
        sources.append({
            "index": src_idx,
            "title": doc.title,
            "url": doc.url,
            "domain": doc.domain,
            "snippet": (doc.snippet or chunks[0])[:220],
            "reader": doc.reader_engine,
            "fetched": doc.fetch_ok,
        })
        for ch in chunks:
            source_chunks.append((src_idx, doc, ch, _tokenize(ch, drop_stop=True, min_len=2)))

    if not source_chunks:
        return [], sources

    n_docs = len(source_chunks)
    avg_dl = sum(len(toks) for _, _, _, toks in source_chunks) / max(1, n_docs)
    df: dict[str, int] = {}
    for _, _, _, toks in source_chunks:
        seen_t = set(toks)
        for t in q_set:
            if t in seen_t:
                df[t] = df.get(t, 0) + 1

    scored: list[RankedPassage] = []
    for src_idx, doc, ch, toks in source_chunks:
        dl = len(toks)
        if dl == 0:
            continue
        tf_map: dict[str, int] = {}
        for t in toks:
            if t in q_set:
                tf_map[t] = tf_map.get(t, 0) + 1
        score = 0.0
        lex_hits = 0
        for qt in q_tokens:
            tf = tf_map.get(qt, 0)
            if tf == 0:
                continue
            lex_hits += 1
            idf = math.log(1.0 + (n_docs - df.get(qt, 0) + 0.5) / (df.get(qt, 0) + 0.5))
            score += idf * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dl / max(1.0, avg_dl)))
        # Slight bonus ONLY when passage actually overlaps query terms so off-topic chunks stay at 0.0
        if lex_hits > 0:
            if doc.fetch_ok:
                score += 0.25
            if re.search(r"\b\d+(?:\.\d+)?%?\b", ch):
                score += 0.15
        scored.append(
            RankedPassage(
                source_idx=src_idx,
                url=doc.url,
                title=doc.title,
                domain=doc.domain,
                text=ch,
                score=score,
            )
        )

    scored.sort(key=lambda p: p.score, reverse=True)
    # Drop strictly zero-overlap chunks whenever at least one relevant passage exists
    if any(p.score > 0.0 for p in scored):
        scored = [p for p in scored if p.score > 0.0]

    # First guarantee top 1 chunk from each diverse source (up to token budget) so answers synthesize multiple sources!
    selected: list[RankedPassage] = []
    used_tokens = 0
    per_src_count: dict[int, int] = {}
    used_keys: set[tuple[int, str]] = set()

    def _tok_est(txt: str) -> int:
        return max(12, (len(txt) + 3) // 4 + 14)

    for p in scored:
        if p.source_idx in per_src_count:
            continue
        est = _tok_est(p.text)
        if used_tokens + est > token_budget and selected:
            continue
        selected.append(p)
        used_tokens += est
        per_src_count[p.source_idx] = 1
        used_keys.add((p.source_idx, p.text[:80]))

    for p in scored:
        k = (p.source_idx, p.text[:80])
        if k in used_keys or per_src_count.get(p.source_idx, 0) >= max_per_source:
            continue
        est = _tok_est(p.text)
        if used_tokens + est > token_budget:
            continue
        selected.append(p)
        used_tokens += est
        per_src_count[p.source_idx] = per_src_count.get(p.source_idx, 0) + 1
        used_keys.add(k)

    # Order selected passages grouped by source index for clean model comprehension & accurate [1],[2] citations
    selected.sort(key=lambda p: (p.source_idx, -p.score))
    return selected, sources


# ─── Image Download, Quality Gate & Bounded Cache ──────────────────────────────

def prune_web_images_cache(dst_dir: Path | None = None, *, max_bytes: int = WEB_IMAGES_MAX_TOTAL_BYTES) -> int:
    """Enforce bounded LRU byte ceiling on cached website research images."""
    target = dst_dir or WEB_IMAGES_DIR
    if not target.exists():
        return 0
    files: list[tuple[float, int, Path]] = []
    total = 0
    for p in target.iterdir():
        if not p.is_file():
            continue
        try:
            st = p.stat()
            files.append((st.st_mtime, st.st_size, p))
            total += st.st_size
        except OSError:
            continue
    if total <= max_bytes:
        return 0
    files.sort(key=lambda row: row[0])  # oldest first
    removed = 0
    for _, sz, path in files:
        if total <= max_bytes:
            break
        try:
            path.unlink(missing_ok=True)
            total -= sz
            removed += 1
        except OSError:
            pass
    return removed


def _detect_diagram_like(img: Image.Image, cand: RawImageCandidate) -> bool:
    """Detect charts/diagrams/screenshots so frontend uses `object-fit: contain` (never crops labels!)."""
    meta = f"{cand.alt} {cand.caption} {cand.url}".lower()
    if any(k in meta for k in ("diagram", "chart", "graph", "plot", "architecture", "flowchart", "schematic", "table", "infographic", "map")):
        return True
    w, h = img.size
    ratio = w / max(1.0, float(h))
    if ratio >= 1.95 or ratio <= 0.85:
        return True
    return False


def download_and_prepare_article_image(
    cand: RawImageCandidate,
    *,
    dst_dir: Path | None = None,
    raw_bytes_override: bytes | None = None,
    min_width: int = 360,
    min_height: int = 220,
    max_width: int = 1280,
    max_height: int = 860,
    seen_hashes: set[str] | None = None,
) -> WebImageAsset | None:
    """
    Download (SSRF-safe, manual redirects), verify with Pillow (rejecting corrupt, tiny,
    or ultra-skinny banners), preserve aspect ratio cleanly without distorting crops,
    and save as optimized JPEG inside `WEB_IMAGES_DIR`.
    """
    if raw_bytes_override is None:
        if is_watermarked_or_blocked_url(cand.url):
            return None
        cur_u = cand.url
        raw_bytes: bytes | None = None
        try:
            with requests.Session() as sess:
                for _ in range(_MAX_REDIRECTS + 1):
                    if is_watermarked_or_blocked_url(cur_u) or _is_ssrf_url(cur_u, resolve_dns=True):
                        return None
                    r_hop = sess.get(
                        cur_u,
                        headers={
                            "User-Agent": _USER_AGENT,
                            "Referer": cand.page_url or "",
                            "Accept": "image/avif,image/webp,image/png,image/jpeg,*/*;q=0.5",
                        },
                        timeout=8.0,
                        stream=True,
                        allow_redirects=False,
                    )
                    if r_hop.status_code in (301, 302, 303, 307, 308):
                        loc = r_hop.headers.get("Location") or r_hop.headers.get("location") or ""
                        r_hop.close()
                        if not loc:
                            return None
                        cur_u = urljoin(cur_u, loc)
                        continue
                    try:
                        if r_hop.status_code != 200:
                            return None
                        final_u = str(r_hop.url or cur_u)
                        if is_watermarked_or_blocked_url(final_u) or _is_ssrf_url(final_u, resolve_dns=True):
                            return None
                        ctype = str(r_hop.headers.get("Content-Type") or "").lower()
                        path_l = urlparse(final_u).path.lower()
                        if "image/" not in ctype and not path_l.endswith((".jpg", ".jpeg", ".png", ".webp")):
                            return None
                        if "svg" in ctype or "gif" in ctype or "icon" in ctype:
                            return None
                        buf = bytearray()
                        for chunk in r_hop.iter_content(chunk_size=32768):
                            if chunk:
                                buf.extend(chunk)
                                if len(buf) > _MAX_IMAGE_BYTES:
                                    return None
                        raw_bytes = bytes(buf)
                    finally:
                        r_hop.close()
                    break
        except Exception as exc:
            logger.debug(f"Article image download failed for {cand.url!r}: {exc}", "WEB_RESEARCH")
            return None
        if not raw_bytes:
            return None
    else:
        raw_bytes = raw_bytes_override

    if len(raw_bytes) < 2048:
        return None

    digest = hashlib.sha256(raw_bytes).hexdigest()[:16]
    if seen_hashes is not None:
        if digest in seen_hashes:
            return None
        seen_hashes.add(digest)

    try:
        with Image.open(io.BytesIO(raw_bytes)) as im_chk:
            im_chk.verify()
        with Image.open(io.BytesIO(raw_bytes)) as im:
            im = ImageOps.exif_transpose(im)
            w, h = im.size
            if w < min_width or h < min_height:
                return None
            ratio = w / max(1.0, float(h))
            # Reject extreme banner strips and ultra-tall skyscraper ads
            if ratio > 2.65 or ratio < 0.55:
                return None
            diagram_like = _detect_diagram_like(im, cand)
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                rgb = bg
            else:
                rgb = im.convert("RGB")
            rgb.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)

            target_dir = dst_dir or WEB_IMAGES_DIR
            target_dir.mkdir(parents=True, exist_ok=True)
            out_path = target_dir / f"webctx_{digest}.jpg"
            if not out_path.exists():
                rgb.save(str(out_path), format="JPEG", quality=86, optimize=True)
            else:
                try:
                    out_path.touch()
                except OSError:
                    pass

            clean_cap = re.sub(r"\s+", " ", (cand.caption or cand.alt or cand.page_title)).strip()[:180]
            clean_name = re.sub(r"\s+", " ", (cand.alt or cand.page_title or "Website visual")).strip()[:90]
            return WebImageAsset(
                path=str(out_path.resolve()),
                name=clean_name,
                caption=clean_cap,
                source_url=cand.page_url,
                source_domain=cand.page_domain or _extract_domain(cand.page_url),
                source_title=(cand.page_title or cand.page_domain)[:140],
                width=rgb.width,
                height=rgb.height,
                aspect_ratio=rgb.width / max(1.0, float(rgb.height)),
                from_article=cand.from_article,
                is_diagram_like=diagram_like,
                relevance_score=cand.relevance_score,
            )
    except Exception:
        return None


def _build_evidence_prompt_block(
    passages: list[RankedPassage],
    sources: list[dict[str, Any]],
) -> tuple[str, list[str]]:
    lines = ["VERIFIED WEB RESEARCH EVIDENCE (cite facts inline as [1], [2], etc.; never invent URLs or facts beyond these sources):"]
    for src in sources:
        lines.append(f"[{src['index']}] {src['title']} ({src['domain']}) — {src['url']}")
    lines.append("")
    for p in passages:
        lines.append(f"[{p.source_idx}] ({p.domain}): {p.text}")
    raw_block = "\n".join(lines)
    wrapped, flags = wrap_untrusted_content("web_research", raw_block)
    return wrapped, flags


def _curate_images(
    candidates: list[RawImageCandidate],
    *,
    query: str,
    max_images: int,
    dst_dir: Path | None = None,
    allow_wikimedia_fallback: bool = True,
    cancel_event: Any = None,
) -> list[WebImageAsset]:
    """Rank, deduplicate by domain & hash, and download up to `max_images` crisp relevant visuals."""
    if max_images <= 0:
        return []
    ordered = sorted(
        candidates,
        key=lambda c: (c.relevance_score, int(c.from_article), int(c.in_article), int(bool(c.caption))),
        reverse=True,
    )
    selected_cands: list[RawImageCandidate] = []
    per_domain: dict[str, int] = {}
    seen_urls: set[str] = set()
    for c in ordered:
        u = c.url.split("#")[0].strip()
        if not u or u in seen_urls:
            continue
        dom = c.page_domain or _extract_domain(c.page_url)
        if per_domain.get(dom, 0) >= 2:
            continue
        seen_urls.add(u)
        per_domain[dom] = per_domain.get(dom, 0) + 1
        selected_cands.append(c)
        if len(selected_cands) >= max_images * 3:
            break

    assets: list[WebImageAsset] = []
    seen_hashes: set[str] = set()
    if selected_cands:
        with ThreadPoolExecutor(max_workers=min(4, len(selected_cands))) as pool:
            futs = [
                pool.submit(
                    download_and_prepare_article_image,
                    c,
                    dst_dir=dst_dir,
                    seen_hashes=seen_hashes,
                )
                for c in selected_cands
            ]
            for fut in as_completed(futs):
                if cancel_event is not None and cancel_event.is_set():
                    break
                try:
                    asset = fut.result()
                except Exception:
                    asset = None
                if asset is not None:
                    assets.append(asset)
                    if len(assets) >= max_images:
                        break

    # Keyless Wikimedia Commons fallback ONLY when crawled pages yielded zero clean visuals
    if not assets and allow_wikimedia_fallback and not _VISUAL_SKIP_RE.search(query):
        try:
            wiki_q = " ".join(_tokenize(query, drop_stop=True, min_len=3)[:5])
            if wiki_q:
                wiki_hits = _search_wikimedia_commons(wiki_q, limit=4)
                for wh in wiki_hits:
                    if cancel_event is not None and cancel_event.is_set():
                        break
                    rel = score_image_candidate_relevance(wh, wiki_q, core_subject=wiki_q)
                    if rel < 1.5:
                        continue
                    wc = RawImageCandidate(
                        url=str(wh.get("url") or ""),
                        page_url=str(wh.get("url") or ""),
                        page_title=str(wh.get("title") or wiki_q),
                        page_domain="commons.wikimedia.org",
                        alt=str(wh.get("title") or wiki_q),
                        caption=str(wh.get("attribution") or wh.get("title") or wiki_q),
                        is_og=True,
                        in_article=True,
                        from_article=False,
                        license=str(wh.get("license") or "Wikimedia Commons"),
                        relevance_score=rel,
                    )
                    asset = download_and_prepare_article_image(wc, dst_dir=dst_dir, seen_hashes=seen_hashes)
                    if asset is not None:
                        assets.append(asset)
                        if len(assets) >= min(2, max_images):
                            break
        except Exception as exc:
            logger.debug(f"Wikimedia image fallback skipped: {exc}", "WEB_RESEARCH")

    assets.sort(key=lambda a: (int(a.from_article), a.relevance_score), reverse=True)
    return assets[:max_images]


# ─── Public Entry Point ────────────────────────────────────────────────────────

def run_deep_web_research(
    command: str,
    *,
    mode: str = "auto",
    num_ctx: int = 4096,
    include_images: bool = True,
    max_images: int = 4,
    cancel_event: Any = None,
    emit: Optional[Callable[[dict[str, Any]], None]] = None,
    dst_dir: Path | None = None,
) -> WebResearchPack:
    """
    Execute the complete keyless web grounding pipeline:
      plan queries -> parallel ddgs + Wikipedia -> SSRF-safe trafilatura fetch ->
      optional gap-fill round -> BM25 passage ranking -> website image curation.
    Never raises; reports honest offline/empty state via `pack.offline_or_failed`.
    """
    t0 = time.perf_counter()
    is_quick = str(mode or "auto").lower() == "quick"
    max_queries = 1 if is_quick else 3
    max_pages = 2 if is_quick else 4
    eff_max_images = (0 if not include_images else (2 if is_quick else max(1, min(4, int(max_images)))))

    # Scale evidence token budget safely to 6 GB VRAM `num_ctx` headroom
    if num_ctx <= 3072:
        token_budget = 950 if is_quick else 1200
    elif num_ctx <= 4096:
        token_budget = 1050 if is_quick else 1800
    elif num_ctx <= 8192:
        token_budget = 1300 if is_quick else 2800
    else:
        token_budget = 1500 if is_quick else 3600

    queries = plan_search_queries(command, mode=("quick" if is_quick else mode), max_queries=max_queries)
    pack = WebResearchPack(enabled=True, queries=queries)
    if not queries:
        pack.offline_or_failed = True
        pack.error = "Could not derive a safe web search query."
        pack.duration_ms = int((time.perf_counter() - t0) * 1000)
        return pack

    if emit:
        emit({"type": "task_stage", "stage": "inspecting", "message": f"Searching the web ({len(queries)} {'query' if len(queries) == 1 else 'queries'})..."})

    # 1. Parallel keyless search (DDGS + optional Wikipedia)
    raw_results: list[WebSearchResult] = []
    wiki_doc: WebPageDoc | None = None
    wiki_imgs: list[RawImageCandidate] = []
    with ThreadPoolExecutor(max_workers=min(4, len(queries) + 1)) as pool:
        search_futs = {pool.submit(_ddgs_text_search, q, 6): ("ddgs", q) for q in queries}
        if not is_quick:
            search_futs[pool.submit(search_wikipedia_summary, queries[0])] = ("wiki", queries[0])
        for fut in as_completed(search_futs):
            if cancel_event is not None and cancel_event.is_set():
                pack.error = "Cancelled by user."
                pack.duration_ms = int((time.perf_counter() - t0) * 1000)
                return pack
            kind, _ = search_futs[fut]
            try:
                res = fut.result()
                if kind == "ddgs":
                    raw_results.extend(res)
                else:
                    wiki_doc, wiki_imgs = res
            except Exception:
                continue

    # Deduplicate URLs and diversify domains (avoid 4 results from the exact same site)
    chosen_results: list[WebSearchResult] = []
    seen_urls: set[str] = set()
    domain_counts: dict[str, int] = {}
    for r in raw_results:
        norm_u = r.url.split("#")[0].rstrip("/")
        if norm_u in seen_urls:
            continue
        if wiki_doc and r.domain == "en.wikipedia.org":
            continue
        if domain_counts.get(r.domain, 0) >= 2:
            continue
        seen_urls.add(norm_u)
        domain_counts[r.domain] = domain_counts.get(r.domain, 0) + 1
        chosen_results.append(r)
        if len(chosen_results) >= max_pages:
            break

    # Optional gap-fill round if initial hits are sparse
    if not is_quick and len(chosen_results) < 2 and not wiki_doc and (cancel_event is None or not cancel_event.is_set()):
        fallback_q = " ".join(_tokenize(command, drop_stop=True, min_len=2)[:5])
        if fallback_q and fallback_q.lower() not in {q.lower() for q in queries}:
            pack.queries.append(fallback_q)
            for r in _ddgs_text_search(fallback_q, max_results=6):
                norm_u = r.url.split("#")[0].rstrip("/")
                if norm_u not in seen_urls:
                    seen_urls.add(norm_u)
                    chosen_results.append(r)
                if len(chosen_results) >= max_pages:
                    break

    if not chosen_results and wiki_doc is None:
        pack.offline_or_failed = True
        pack.error = "No live web results reachable (offline or search engine rate-limited)."
        pack.duration_ms = int((time.perf_counter() - t0) * 1000)
        return pack

    # 2. Concurrent SSRF-safe article fetch + image candidate harvesting
    if emit:
        n_to_read = len(chosen_results) + (1 if wiki_doc else 0)
        emit({"type": "task_stage", "stage": "inspecting", "message": f"Reading {n_to_read} web source{'s' if n_to_read != 1 else ''}..."})

    pages: list[WebPageDoc] = []
    if wiki_doc is not None:
        pages.append(wiki_doc)

    if chosen_results:
        with ThreadPoolExecutor(max_workers=min(4, len(chosen_results))) as pool:
            futs = [
                pool.submit(_fetch_and_extract_page, r, command, include_images=include_images)
                for r in chosen_results
            ]
            for fut in as_completed(futs):
                if cancel_event is not None and cancel_event.is_set():
                    pack.error = "Cancelled by user."
                    pack.duration_ms = int((time.perf_counter() - t0) * 1000)
                    return pack
                try:
                    pages.append(fut.result())
                except Exception:
                    continue

    # Preserve Wikipedia first or strong fetched pages first for clean source ordering
    pages.sort(key=lambda d: (int(d.fetch_ok), int(d.reader_engine == "trafilatura"), len(d.markdown)), reverse=True)
    pack.pages_fetched = sum(1 for p in pages if p.fetch_ok)

    # 3. CPU-side BM25 passage ranking inside `token_budget`
    passages, sources = bm25_select_passages(pages, command, token_budget=token_budget)
    if not passages or not sources:
        pack.offline_or_failed = True
        pack.error = "Fetched web pages did not contain readable text."
        pack.duration_ms = int((time.perf_counter() - t0) * 1000)
        return pack

    pack.passages = passages
    pack.sources = sources
    pack.context_block, pack.injection_flags = _build_evidence_prompt_block(passages, sources)

    # 4. Curate relevant website images directly from fetched articles (plus Wikipedia/Wikimedia fallback)
    if include_images and eff_max_images > 0 and not _VISUAL_SKIP_RE.search(command):
        if emit:
            emit({"type": "task_stage", "stage": "inspecting", "message": "Selecting relevant visuals from websites..."})
        all_cands: list[RawImageCandidate] = list(wiki_imgs)
        for p in pages:
            all_cands.extend(p.image_candidates)
        assets = _curate_images(
            all_cands,
            query=command,
            max_images=eff_max_images,
            dst_dir=dst_dir,
            allow_wikimedia_fallback=True,
            cancel_event=cancel_event,
        )
        prune_web_images_cache(dst_dir)
        pack.images = assets
        if assets:
            pack.gallery_component = {
                "version": 1,
                "component_id": f"webimg-{hashlib.sha1(command.encode('utf-8', errors='ignore')).hexdigest()[:8]}",
                "type": "image_gallery",
                "title": "Visuals from Web Sources",
                "data": {
                    "title": "Visuals from Web Sources",
                    "variant": "web_context",
                    "images": [a.to_gallery_item() for a in assets],
                },
            }

    pack.ok = True
    pack.duration_ms = int((time.perf_counter() - t0) * 1000)
    return pack
