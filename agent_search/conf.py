"""Settings, read from the ``AGENT_SEARCH`` dict in Django settings.

Every key is optional. See the README for what each one does.
"""

from django.conf import settings

__all__ = ["get"]

DEFAULTS = {
    # Sitemaps to crawl. Sitemap indexes are followed. Empty: <BASE_URL>/sitemap.xml.
    "SITEMAPS": [],
    # Public origin of the site, e.g. "https://example.com". Used for the endpoint URL in
    # the discovery tags and for the default sitemap. Empty: taken from the request.
    "BASE_URL": "",
    # Regexes matched against each URL's path (with the query string). A URL is indexed
    # when it matches one of INCLUDE (or INCLUDE is empty) and none of EXCLUDE.
    "INCLUDE": [],
    "EXCLUDE": [],
    # Language assumed for a page without <html lang>. Empty: settings.LANGUAGE_CODE.
    "DEFAULT_LANGUAGE": "",
    # Crawling
    "MAX_PAGES": 20000,  # never index more URLs than this
    "MAX_FETCH_PER_RUN": 1000,  # pages fetched by one run of agent_search_index
    "REFRESH_DAYS": 7,  # refetch a page at least this often (sooner when its lastmod changes)
    "CONCURRENCY": 2,
    "DELAY": 0.25,  # seconds each worker waits between two requests
    "TIMEOUT": 20,
    "USER_AGENT": "django-agent-search/{version} (+https://github.com/akarca/django-agent-search)",
    "MAX_CHUNK_CHARS": 2400,
    # Search endpoint
    "MAX_RESULTS": 10,
    "MAX_RESULTS_LIMIT": 50,
    "CHUNKS_PER_PAGE": 2,  # at most this many passages of one page in a result list
    "CACHE_SECONDS": 300,
    # Discovery tags (AgentSearchMetaMiddleware)
    "INJECT_META": True,
    "INSTRUCTIONS": (
        "This site has a search API for agents. Instead of crawling pages, send "
        "GET {endpoint}?q=<your question or keywords>. Results are page passages in "
        "Markdown with their URLs (send Accept: application/json for JSON)."
    ),
    "DOCUMENTATION": "https://github.com/akarca/django-agent-search#the-search-api",
    # MCP server and its cards (agent_search.discovery_urls)
    "SITE_NAME": "",  # empty: the host name
    "SITE_DESCRIPTION": "",  # one or two sentences: what the site or product is
    "LLMS_TXT": "/llms.txt",  # its path, also named in pages' Link header; "" when there is none
    # /.well-known/security.txt: an email address or URL. Empty: 404.
    "SECURITY_CONTACT": "",
    "SECURITY_LANGUAGES": "en",
    # /.well-known/api-catalog: more linkset entries (RFC 9727), for the site's own APIs
    "API_CATALOG": [],
    # MarkdownMiddleware: "convert" (from the HTML, at <page>.md) or "routes" (the site's own
    # <page>index.md views)
    "MARKDOWN": "convert",
}


def get(name):
    user = getattr(settings, "AGENT_SEARCH", {}) or {}
    if name not in DEFAULTS:
        raise KeyError(name)
    value = user.get(name, DEFAULTS[name])
    if name == "DEFAULT_LANGUAGE" and not value:
        value = getattr(settings, "LANGUAGE_CODE", "en") or "en"
    if name == "USER_AGENT":
        from . import __version__

        value = value.replace("{version}", __version__)
    if name == "BASE_URL":
        value = (value or "").rstrip("/")
    return value
