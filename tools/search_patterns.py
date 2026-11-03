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


def get_search_url(site: str, query: str) -> str:
    """Get deterministic search URL. Falls back to Google site: search for unknown sites."""
    encoded = urllib.parse.quote_plus(query)
    
    # Normalize site name (strip .com, .org, etc.)
    site_key = site.lower().strip()
    for suffix in (".com", ".org", ".net", ".io", ".in", ".co", ".tv", ".dev", ".ai", ".app"):
        site_key = site_key.replace(suffix, "")
    site_key = site_key.strip(".")
    
    if site_key in SITE_SEARCH_PATTERNS:
        return SITE_SEARCH_PATTERNS[site_key].format(q=encoded)
    
    # Universal fallback: Google site: search (works for ANY website)
    return f"https://www.google.com/search?q={encoded}+site:{site}"
