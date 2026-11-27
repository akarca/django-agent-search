"""Adds the discovery tags to every HTML page, so agents find the search endpoint:

    <meta name="agent:instructions" content="...">
    <meta name="agent:endpoint" content="https://example.com/.well-known/search?q={query}">
    <meta name="agent:method" content="GET">
    <meta name="agent:documentation" content="...">

These are the tags Cloudflare's "Search for Agents" adds. Put the middleware *below*
GZipMiddleware (and any middleware that compresses) in MIDDLEWARE: it skips responses
that are already compressed.
"""

import re

from django.utils.html import escape

from . import conf

HEAD_END = re.compile(rb"</head\s*>", re.I)
MARKER = b'name="agent:endpoint"'


def discovery_tags(endpoint):
    instructions = conf.get("INSTRUCTIONS").replace("{endpoint}", endpoint)
    tags = [
        ("agent:instructions", instructions),
        ("agent:endpoint", endpoint + "?q={query}"),
        ("agent:method", "GET"),
        ("agent:documentation", conf.get("DOCUMENTATION")),
    ]
    return "".join(f'<meta name="{name}" content="{escape(value)}">\n' for name, value in tags if value)


class AgentSearchMetaMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if not conf.get("INJECT_META"):
            return response
        if (
            response.status_code != 200
            or getattr(response, "streaming", False)
            or response.has_header("Content-Encoding")
            or "text/html" not in response.get("Content-Type", "")
        ):
            return response
        content = response.content
        if MARKER in content:
            return response
        match = HEAD_END.search(content)
        if not match:
            return response
        base = conf.get("BASE_URL") or request.build_absolute_uri("/").rstrip("/")
        tags = discovery_tags(base + "/.well-known/search").encode()
        response.content = content[: match.start()] + tags + content[match.start() :]
        if response.has_header("Content-Length"):
            response["Content-Length"] = str(len(response.content))
        return response
