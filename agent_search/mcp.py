"""An MCP server for AI agents at /mcp, and the cards that lead them to it.

Streamable HTTP, stateless: each POST is one JSON-RPC request and gets one JSON answer. No
sessions, no server-sent events, no sign-in. The tools only read what the site shows everyone:

- search_site: passages of the site's pages, the same index as /.well-known/search;
- get_page: one page's text, from that index;
- get_site_overview: the site's llms.txt (only when ``LLMS_TXT`` is in the URLconf).

/.well-known/mcp.json and /.well-known/mcp/server-card.json describe the server, so an agent that
only knows the site's address finds the endpoint.
"""

import copy
import json
from urllib.parse import urljoin, urlsplit

from django.http import HttpResponse, JsonResponse
from django.urls import Resolver404, resolve
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_safe

from . import __version__, conf, search
from .models import Page
from .views import render_markdown

# Newest first; a client asking for another gets the newest and decides whether it can go on.
PROTOCOL_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26"]
MAX_BODY = 64 * 1024
MAX_QUERY = 500


class RpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def base_url(request):
    return conf.get("BASE_URL") or request.build_absolute_uri("/").rstrip("/")


def _host(request):
    return (urlsplit(base_url(request)).hostname or "site").removeprefix("www.")


def site_name(request):
    return conf.get("SITE_NAME") or _host(request)


def _llms_view():
    path = conf.get("LLMS_TXT")
    if not path:
        return None
    try:
        return resolve(path)
    except Resolver404:
        return None


def _instructions(request):
    about = conf.get("SITE_DESCRIPTION")
    return (f"{about} " if about else "") + (
        f"Use search_site to answer questions about {site_name(request)} from the site's own pages, and "
        "get_page to read one of them in full. Cite the page URLs."
    )


def tools(request):
    name = site_name(request)
    read_only = {"readOnlyHint": True, "openWorldHint": False}
    listed = [
        {
            "name": "search_site",
            "title": f"Search {name}",
            "description": f"Search {name}'s website and get the best matching passages, each with its page URL. "
            "Every language the site has is searched; `lang` limits it to one.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "A question or keywords."},
                    "lang": {"type": "string", "description": "Only pages in this language, e.g. en or de."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8},
                },
                "required": ["query"],
            },
            "annotations": read_only,
        },
        {
            "name": "get_page",
            "title": f"Read a page of {name}",
            "description": f"The text of one page of {name}'s website as Markdown, by its URL or path, "
            "e.g. a URL from search_site.",
            "inputSchema": {
                "type": "object",
                "properties": {"url": {"type": "string", "description": "The page's URL or path."}},
                "required": ["url"],
            },
            "annotations": read_only,
        },
    ]
    if _llms_view():
        listed.append(
            {
                "name": "get_site_overview",
                "title": f"{name} overview",
                "description": f"What {name} is and a list of the site's main pages with their URLs (llms.txt).",
                "inputSchema": {"type": "object", "properties": {}},
                "annotations": read_only,
            }
        )
    return listed


def _text(text, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def search_site(request, args):
    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        return _text("Give a query.", is_error=True)
    query = query.strip()[:MAX_QUERY]
    try:
        limit = max(1, min(int(args.get("limit") or 8), 20))
    except (TypeError, ValueError):
        limit = 8
    lang = args.get("lang")
    languages = [lang.strip()] if isinstance(lang, str) and lang.strip() else []
    results = search.search(
        query, limit=limit, languages=languages, prefer=languages or [conf.get("DEFAULT_LANGUAGE")]
    )
    return _text(render_markdown(query, results, base_url(request) + "/.well-known/search"))


def get_page(request, args):
    url = args.get("url")
    if not isinstance(url, str) or not url.strip():
        return _text("Give a page URL.", is_error=True)
    base = base_url(request)
    try:
        parts = urlsplit(urljoin(base + "/", url.strip()))
    except ValueError:
        return _text(f"{url!r} is not a URL.", is_error=True)
    path = parts.path or "/"
    if path.endswith("/index.md"):
        path = path[: -len("index.md")]
    elif path.endswith(".md"):
        path = path[: -len(".md")] + "/"
    stem = path.rstrip("/")
    page = None
    if (parts.hostname or "").removeprefix("www.") == _host(request):
        page = Page.objects.filter(url__in={base + stem, base + stem + "/"}, indexed=True).first()
    if page is None:
        return _text(f"{url} is not one of this site's indexed pages. Find pages with search_site.", is_error=True)
    lines = [f"# {page.title}", ""]
    if page.description:
        lines += [f"> {page.description}", ""]
    heading = ""
    for chunk in page.chunks.order_by("position"):
        if chunk.heading and chunk.heading != heading:
            lines += [f"## {chunk.heading}", ""]
        heading = chunk.heading
        lines += [chunk.text, ""]
    return _text("\n".join(lines + ["---", "", f"Source: {page.url}"]) + "\n")


def get_site_overview(request, args):
    match = _llms_view()
    inner = copy.copy(request)
    inner.method = "GET"
    inner.path = inner.path_info = conf.get("LLMS_TXT")
    response = match.func(inner, *match.args, **match.kwargs)
    if hasattr(response, "render"):
        response.render()
    return _text(response.content.decode(response.charset or "utf-8"))


HANDLERS = {"search_site": search_site, "get_page": get_page, "get_site_overview": get_site_overview}


def _call(request, method, params):
    if method == "initialize":
        asked = params.get("protocolVersion")
        return {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": _host(request), "title": site_name(request), "version": __version__},
            "instructions": _instructions(request),
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": tools(request)}
    if method == "tools/call":
        name = params.get("name")
        if name not in [tool["name"] for tool in tools(request)]:
            raise RpcError(-32602, f"Unknown tool: {name}")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            raise RpcError(-32602, "arguments must be an object")
        return HANDLERS[name](request, args)
    raise RpcError(-32601, f"Method not found: {method}")


def _cors(response):
    response["Access-Control-Allow-Origin"] = "*"
    response["Access-Control-Allow-Methods"] = "POST, OPTIONS"
    response["Access-Control-Allow-Headers"] = "Content-Type, Accept, Mcp-Session-Id, MCP-Protocol-Version"
    response["Cache-Control"] = "no-store"
    response["X-Robots-Tag"] = "noindex"
    return response


def _reply(id_, result=None, error=None, status=200):
    body = {"jsonrpc": "2.0", "id": id_}
    if error:
        body["error"] = {"code": error.code, "message": error.message}
    else:
        body["result"] = result
    return _cors(JsonResponse(body, status=status, json_dumps_params={"ensure_ascii": False}))


def _content_length(request):
    try:
        return int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        return 0


@csrf_exempt
def endpoint(request):
    if request.method == "OPTIONS":
        return _cors(HttpResponse(status=204))
    if request.method != "POST":
        # no event stream: every answer comes back on its POST
        response = _cors(
            HttpResponse(
                "This is an MCP server (Streamable HTTP): POST JSON-RPC requests here.\n",
                status=405,
                content_type="text/plain; charset=utf-8",
            )
        )
        response["Allow"] = "POST, OPTIONS"
        return response
    if _content_length(request) > MAX_BODY:
        return _reply(None, error=RpcError(-32600, "Request too large"), status=413)
    try:
        message = json.loads(request.body)
    except ValueError:
        return _reply(None, error=RpcError(-32700, "Parse error"), status=400)
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return _reply(None, error=RpcError(-32600, "Invalid request: send one JSON-RPC 2.0 object"), status=400)
    if "id" not in message:
        return _cors(HttpResponse(status=202))  # a notification: nothing to answer
    params = message.get("params") or {}
    if not isinstance(params, dict):
        return _reply(message["id"], error=RpcError(-32602, "params must be an object"))
    try:
        return _reply(message["id"], _call(request, message["method"], params))
    except RpcError as error:
        return _reply(message["id"], error=error)


@require_safe
def server_card(request):
    base = base_url(request)
    card = {
        "$schema": "https://static.modelcontextprotocol.io/schemas/v1/server-card.schema.json",
        "name": ".".join(reversed(_host(request).split("."))) + "/mcp",
        "title": site_name(request),
        "version": __version__,
        "description": _instructions(request),
        "websiteUrl": base + "/",
        "protocolVersions": PROTOCOL_VERSIONS,
        "remotes": [{"type": "streamable-http", "url": base + "/mcp"}],
        "authentication": {"required": False},
        "capabilities": {"tools": {"listChanged": False}},
        "tools": tools(request),
    }
    response = JsonResponse(card, json_dumps_params={"ensure_ascii": False, "indent": 2})
    response["Access-Control-Allow-Origin"] = "*"
    response["Cache-Control"] = "public, max-age=3600"
    return response
