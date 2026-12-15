"""Pages as Markdown for AI agents.

``MarkdownMiddleware`` answers ``Accept: text/markdown`` on a page's own address with the page
as Markdown. ``AGENT_SEARCH["MARKDOWN"]`` says where the Markdown comes from:

- ``"convert"`` (default): from the page's HTML, with the extractor the search index uses plus
  the links. Each page also gets its own Markdown address, the page's with ``.md`` for the
  trailing slash: /docs/api/ -> /docs/api.md, / -> /index.md. Pages name it in a
  ``<link rel="alternate" type="text/markdown">`` and in an HTTP ``Link`` header. An address
  that is in the URLconf already is left to it. Pages that are noindex or that ``INCLUDE`` /
  ``EXCLUDE`` leave out have no Markdown version.
- ``"routes"``: from the site's own views at <page>index.md (the llmstxt.org convention). A page
  without one answers with its HTML. The page's ``<link rel="alternate">``, when its template
  prints one, is repeated in the ``Link`` header.

Put it above LocaleMiddleware and any full-page cache, and below a middleware that compresses or
that decides what a CDN may keep. The Markdown served at a page's own address is
``Cache-Control: private``: a cache that does not vary on Accept would hand it to browsers. Such
a cache (a CDN that keeps the HTML) also has to let requests with Accept: text/markdown through.
"""

import copy
import logging
import re
from urllib.parse import quote, urljoin, urlsplit

from django.conf import settings
from django.http import HttpResponse, HttpResponseNotFound
from django.urls import Resolver404, resolve
from django.utils import translation
from django.utils.cache import patch_vary_headers

from . import conf, crawl, extract

logger = logging.getLogger(__name__)

SUFFIX = ".md"
CONTENT_TYPE = "text/markdown; charset=utf-8"
NOINDEX = re.compile(rb"<meta\s[^>]*name=[\"']robots[\"'][^>]*noindex", re.I)
HEAD_END = re.compile(rb"</head\s*>", re.I)
ALTERNATE = re.compile(rb'<link\s+rel="alternate"\s+type="text/markdown"\s+href="([^"]+)"', re.I)


def md_path(path):
    """The .md address of a page; None for a path that isn't a page (no trailing slash)."""
    if path == "/":
        return "/index" + SUFFIX
    return path.rstrip("/") + SUFFIX if path.endswith("/") else None


def html_path(path):
    """The page of a .md address: /index.md -> /, /docs/api.md -> /docs/api/."""
    stem = path[: -len(SUFFIX)]
    if stem.endswith("/index"):
        stem = stem[: -len("/index")]
    return stem + "/"


def site_url(request, path):
    base = conf.get("BASE_URL") or request.build_absolute_uri("/").rstrip("/")
    return base + quote(path)


def is_listed(path):
    """Is the path in the URLconf? i18n prefixes only resolve in their own language."""
    with translation.override(translation.get_language_from_path(path) or settings.LANGUAGE_CODE):
        try:
            resolve(path)
        except Resolver404:
            return False
    return True


def wants_markdown(request):
    """Does the Accept header rank text/markdown at least as high as text/html?"""
    ranks = {}
    for part in request.headers.get("Accept", "").split(","):
        kind, *params = (p.strip().lower() for p in part.split(";"))
        q = 1.0
        for param in params:
            if param.startswith("q="):
                try:
                    q = float(param[2:])
                except ValueError:
                    q = 0.0
        ranks[kind] = max(q, ranks.get(kind, 0.0))
    markdown = ranks.get("text/markdown", 0.0)
    return markdown > 0 and markdown >= ranks.get("text/html", 0.0)


class _Parser(extract._Parser):
    """The search index's extractor, keeping the links ([text](url)) too."""

    def __init__(self, root, base):
        super().__init__(root)
        self.base = base
        self.links = []  # (href, len(self.out), len(self.line)) of the open <a>s

    def handle_starttag(self, tag, attrs_list):
        super().handle_starttag(tag, attrs_list)
        if tag == "a" and self.capturing:
            self.links.append((dict(attrs_list).get("href") or "", len(self.out), len(self.line)))

    def handle_endtag(self, tag):
        if tag == "a" and self.links:
            href, out_at, line_at = self.links.pop()
            # only a link whose text is still on the current line (no block inside it)
            if self.capturing and not self.pre and len(self.out) == out_at and len(self.line) >= line_at:
                raw = "".join(self.line[line_at:])
                text = re.sub(r"\s+", " ", raw).strip()
                url = self._url(href)
                if text and url:
                    glued = "".join(self.line[:line_at]).endswith(")")  # two links side by side
                    lead = " " if raw[0].isspace() or glued else ""
                    trail = " " if raw[-1].isspace() else ""
                    self.line[line_at:] = [f"{lead}[{text}]({url}){trail}"]
        super().handle_endtag(tag)

    def _url(self, href):
        href = href.strip()
        if not href or href.startswith("#"):
            return None
        try:
            url = urljoin(self.base, href)
            if urlsplit(url).scheme not in ("http", "https", "mailto"):
                return None
        except ValueError:
            return None
        return url.replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def to_markdown(html, url):
    """The page as Markdown: title, description and main content, with absolute links."""
    parser = _Parser("main" if re.search(r"<main[\s>]", html, re.I) else "body", url)
    parser.feed(html)
    doc = parser.close()
    title, body = f"# {doc.title}", doc.markdown
    h1 = re.search(r"^# .+$", body, re.M)
    if h1:  # the page's own <h1> is the better title; what stood above it follows
        title, body = h1.group(), (body[: h1.start()] + body[h1.end() :]).strip()
    parts = [title, f"> {doc.description}" if doc.description else "", body, "---", f"Source: {url}"]
    return "\n\n".join(p for p in parts if p) + "\n"


def _is_html(response):
    return (
        response.status_code == 200
        and "text/html" in response.get("Content-Type", "")
        and not getattr(response, "streaming", False)
        and not response.has_header("Content-Encoding")
    )


def _has_markdown(request, response):
    """Does this HTML page get a Markdown version ("convert")?"""
    return (
        md_path(request.path) is not None
        and "noindex" not in response.get("X-Robots-Tag", "")
        and not NOINDEX.search(response.content)
        and crawl.wanted_path(request.path)
    )


def _add_link(response, value):
    existing = response.get("Link")
    if not existing:
        response["Link"] = value
    elif value not in existing:
        response["Link"] = f"{existing}, {value}"


class MarkdownMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method not in ("GET", "HEAD"):
            return self.get_response(request)
        convert = conf.get("MARKDOWN") == "convert"
        if convert and request.path.endswith(SUFFIX) and not is_listed(request.path):
            return self._md_address(request)
        wanted = request.path.endswith("/") and wants_markdown(request)
        if wanted and not convert:
            response = self._from_route(request)
            if response is not None:
                return response
        response = self.get_response(request)
        if not _is_html(response):
            return response
        patch_vary_headers(response, ["Accept"])
        if convert and _has_markdown(request, response):
            if wanted:
                markdown = self._convert(request, response, request.path)
                if markdown is not None:
                    return self._at_page_address(markdown)
            self._announce(request, response)
        else:
            self._repeat_alternate(response)
        # a site may have named a more specific llms.txt itself
        if conf.get("LLMS_TXT") and "describedby" not in response.get("Link", ""):
            _add_link(response, f'<{site_url(request, conf.get("LLMS_TXT"))}>; rel="describedby"')
        return response

    # -- "convert"
    def _md_address(self, request):
        """A .md address: the rest of the stack sees the page's path."""
        original, page = request.path, html_path(request.path)
        # for a middleware further out that decides what a CDN may keep
        request.markdown_address = True
        request.path = request.path_info = page
        try:
            response = self.get_response(request)
            if response.has_header("Location"):
                response["Location"] = self._md_location(request, response["Location"])
                return response
            if not _is_html(response):
                return response
            if _has_markdown(request, response):
                markdown = self._convert(request, response, page)
                if markdown is not None:
                    if response.has_header("Cache-Control"):
                        markdown["Cache-Control"] = response["Cache-Control"]
                    return markdown
        finally:
            request.path = request.path_info = original
        return HttpResponseNotFound(
            "This page has no Markdown version.\n", content_type="text/plain; charset=utf-8"
        )

    @staticmethod
    def _convert(request, response, page):
        url = site_url(request, page)
        try:
            text = to_markdown(response.content.decode(response.charset or "utf-8", errors="replace"), url)
        except Exception:  # never break the page
            logger.exception("no Markdown for %s", page)
            return None
        markdown = HttpResponse(text, content_type=CONTENT_TYPE)
        if response.has_header("Content-Language"):
            markdown["Content-Language"] = response["Content-Language"]
        markdown["Link"] = f'<{url}>; rel="canonical"'
        return markdown

    @staticmethod
    def _announce(request, response):
        url = site_url(request, md_path(request.path))
        match = HEAD_END.search(response.content)
        if match and not ALTERNATE.search(response.content):
            tag = f'<link rel="alternate" type="text/markdown" href="{url}">\n'.encode()
            response.content = response.content[: match.start()] + tag + response.content[match.start() :]
            if response.has_header("Content-Length"):
                response["Content-Length"] = str(len(response.content))
        _add_link(response, f'<{url}>; rel="alternate"; type="text/markdown"')

    @staticmethod
    def _md_location(request, location):
        """A redirect to one of this site's pages goes to that page's .md address."""
        parts = urlsplit(location)
        ours = ("", request.get_host(), urlsplit(conf.get("BASE_URL")).netloc)
        target = md_path(parts.path)
        if parts.netloc not in ours or target is None or not is_listed(parts.path):
            return location
        return parts._replace(path=target).geturl()

    # -- "routes"
    def _from_route(self, request):
        """The site's own <page>index.md, or None when it has none for this page."""
        path = request.path + "index.md"
        if not is_listed(path):
            return None
        # a copy: when the view has no Markdown after all, the page is still to be served
        inner = copy.copy(request)
        inner.path = inner.path_info = path
        response = self.get_response(inner)
        if response.status_code != 200 or "text/markdown" not in response.get("Content-Type", ""):
            return None
        # A new response: marks that let a CDN or the page cache keep it belong to the .md address
        markdown = HttpResponse(response.content, content_type=response["Content-Type"])
        for header in ("Content-Language", "Link"):
            if response.has_header(header):
                markdown[header] = response[header]
        _add_link(markdown, f'<{site_url(request, request.path)}>; rel="canonical"')
        return self._at_page_address(markdown)

    @staticmethod
    def _repeat_alternate(response):
        head = HEAD_END.search(response.content)
        match = ALTERNATE.search(response.content, 0, head.start() if head else len(response.content))
        if match:
            _add_link(response, f'<{match.group(1).decode()}>; rel="alternate"; type="text/markdown"')

    @staticmethod
    def _at_page_address(markdown):
        markdown["Cache-Control"] = "private"
        patch_vary_headers(markdown, ["Accept"])
        return markdown
