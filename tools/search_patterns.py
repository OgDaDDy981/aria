"""
ARIA — Deterministic Search URL Patterns
Maps site names to their search URL templates. No LLM guesswork.
Falls back to Google site: search for unknown sites.
"""

import urllib.parse

SITE_SEARCH_PATTERNS = {
    # Video
    "youtube":      "https://www.youtube.com/results?search_query={q}",
    "vimeo":        "https://vimeo.com/search?q={q}",
    "dailymotion":  "https://www.dailymotion.com/search/{q}",
    "twitch":       "https://www.twitch.tv/search?term={q}",
    
    # Shopping
    "amazon":       "https://www.amazon.com/s?k={q}",
    "flipkart":     "https://www.flipkart.com/search?q={q}",
    "ebay":         "https://www.ebay.com/sch/i.html?_nkw={q}",
    
    # Social / Forums
    "reddit":       "https://www.reddit.com/search/?q={q}",
    "twitter":      "https://twitter.com/search?q={q}",
    "x":            "https://x.com/search?q={q}",
    "instagram":    "https://www.instagram.com/explore/tags/{q}",
    "linkedin":     "https://www.linkedin.com/search/results/all/?keywords={q}",
    "quora":        "https://www.quora.com/search?q={q}",
    
    # Dev
    "github":       "https://github.com/search?q={q}",
    "stackoverflow": "https://stackoverflow.com/search?q={q}",
    "npmjs":        "https://www.npmjs.com/search?q={q}",
    "pypi":         "https://pypi.org/search/?q={q}",
    
    # Knowledge
    "wikipedia":    "https://en.wikipedia.org/w/index.php?search={q}",
    "google":       "https://www.google.com/search?q={q}",
    "bing":         "https://www.bing.com/search?q={q}",
    "duckduckgo":   "https://duckduckgo.com/?q={q}",
    
    # Music
    "spotify":      "https://open.spotify.com/search/{q}",
    "soundcloud":   "https://soundcloud.com/search?q={q}",
    
    # Maps / Travel
    "maps":         "https://www.google.com/maps/search/{q}",
    "booking":      "https://www.booking.com/searchresults.html?ss={q}",
}


_REGIONAL_TLDS = (
    ".co.in", ".co.uk", ".co.jp", ".co.nz", ".co.za", ".com.au", ".com.br", ".com.mx",
    ".in", ".uk", ".de", ".fr", ".ca", ".jp", ".au", ".sg", ".ae", ".nl", ".es", ".it",
)
_REGIONAL_HOST_PATTERNS = {
    "amazon": "https://www.{host}/s?k={q}",
    "ebay": "https://www.{host}/sch/i.html?_nkw={q}",
    "google": "https://www.{host}/search?q={q}",
}


def get_search_url(site: str, query: str) -> str:
    """Get deterministic search URL preserving regional TLDs (e.g. amazon.in, amazon.co.uk). Falls back to Google site: search."""
    raw_site = str(site or "").strip()
    site_low = raw_site.lower().strip("/")
    if site_low.startswith(("https://", "http://")):
        site_low = urllib.parse.urlparse(site_low).netloc.lower()
    if site_low.startswith("www."):
        site_low = site_low[4:]

    site_key = site_low
    regional_tld = ""
    for suffix in _REGIONAL_TLDS:
        if site_low.endswith(suffix):
            site_key = site_low.removesuffix(suffix).strip(".")
            regional_tld = suffix
            break
    if not regional_tld:
        for suffix in (".com", ".org", ".net", ".io", ".co", ".tv", ".dev", ".ai", ".app"):
            if site_low.endswith(suffix):
                site_key = site_low.removesuffix(suffix).strip(".")
                break

    if regional_tld and site_key in _REGIONAL_HOST_PATTERNS:
        tpl = _REGIONAL_HOST_PATTERNS[site_key].format(host=f"{site_key}{regional_tld}", q="{q}")
        encoded = urllib.parse.quote_plus(query)
        return tpl.format(q=encoded)

    if site_key in SITE_SEARCH_PATTERNS and not regional_tld:
        tpl = SITE_SEARCH_PATTERNS[site_key]
        # Path-segment templates (no `?` before `{q}`) require RFC 3986 `%20`, not `+`.
        q_pos = tpl.find("{q}")
        is_path_seg = "?" not in tpl[:q_pos] if q_pos >= 0 else False
        encoded = urllib.parse.quote(query, safe="") if is_path_seg else urllib.parse.quote_plus(query)
        return tpl.format(q=encoded)

    # Universal fallback: Google site: search (works for ANY website & preserves regional domains)
    encoded_q = urllib.parse.quote_plus(query)
    encoded_site = urllib.parse.quote(raw_site, safe=".:-")
    return f"https://www.google.com/search?q={encoded_q}+site:{encoded_site}"
