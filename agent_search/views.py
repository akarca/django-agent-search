"""The /.well-known/search endpoint.

GET  /.well-known/search?q=<query>[&limit=10][&lang=en]
QUERY /.well-known/search            (RFC 10008) body: the query as text/plain, or
                                     application/json {"q": ..., "limit": ..., "lang": ...}
POST  is accepted like QUERY for clients that cannot send QUERY.

The answer is Markdown (text/markdown) by default, JSON when the client asks for
application/json (Accept header or format=json). Results are passages of the site's own
pages with their URLs, not a generated answer.
"""

import hashlib
import json
import re

from django.core.cache import cache
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt

from . import conf, search

ALLOWED = "GET, HEAD, QUERY, POST, OPTIONS"
MAX_QUERY = 500


def _cors(response):
    response["Access-Control-Allow-Origin"] = "*"
    response["Access-Control-Allow-Methods"] = ALLOWED
    response["Access-Control-Allow-Headers"] = "Content-Type, Accept"
    # Result lists must not show up in search engines as thin pages of their own.
    response["X-Robots-Tag"] = "noindex"
    response["Vary"] = "Accept, Accept-Language"
    return response


def _text(body, status=200):
    return _cors(HttpResponse(body, status=status, content_type="text/markdown; charset=utf-8"))


def _wants_json(request, params):
    if (params.get("format") or "").lower() == "json":
        return True
    if (params.get("format") or "").lower() in ("md", "markdown"):
        return False
    accept = request.headers.get("Accept", "")
    return "application/json" in accept and "text/markdown" not in accept


def _params(request):
    """Query parameters from the URL, then from a QUERY/POST body."""
    params = {k: v for k, v in request.GET.items()}
    if request.method in ("QUERY", "POST"):
        ctype = (request.content_type or "").lower()
        body = request.body[:8192]
        if "json" in ctype:
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                raise ValueError("The body is not valid JSON.")
            if not isinstance(data, dict):
                raise ValueError('Send a JSON object such as {"q": "..."}.')
            params.update({k: str(v) for k, v in data.items() if v is not None})
        elif "form" in ctype:
            params.update({k: v for k, v in request.POST.items()})
        elif body:
            params["q"] = body.decode(request.encoding or "utf-8", errors="replace")
    return params


def _usage(base):
    return (
        "# Search API\n\n"
        "Search this site's pages. Send a question or keywords:\n\n"
        f"    GET {base}?q=how+do+I+...\n\n"
        "Optional parameters: `limit` (1-{max}), `lang` (e.g. `en`, or `en,de`).\n"
        "Results are Markdown passages with their URLs; send `Accept: application/json` for JSON.\n"
    ).replace("{max}", str(conf.get("MAX_RESULTS_LIMIT")))


def _endpoint(request):
    base = conf.get("BASE_URL")
    return (base or request.build_absolute_uri("/").rstrip("/")) + "/.well-known/search"


def demote_headings(text, levels=2):
    """Push the passage's own headings below the result headings (## n. Title), outside code blocks."""
    out, fenced = [], False
    for line in text.split("\n"):
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced:
            m = re.match(r"^(#{1,6}) ", line)
            if m:
                line = "#" * min(6, len(m.group(1)) + levels) + line[len(m.group(1)) :]
        out.append(line)
    return "\n".join(out)


def render_markdown(query, results, endpoint):
    lines = [f'# Search results for: "{query}"', ""]
    if not results:
        lines += [
            "No results. Try other keywords, fewer words, or another language (`lang=`).",
            "",
            f"Endpoint: {endpoint}?q={{query}}",
        ]
        return "\n".join(lines) + "\n"
    lines += [f"{len(results)} passages from this site, best match first. Each one shows its page URL.", ""]
    for i, r in enumerate(results, 1):
        title = r.title or r.url
        if r.heading and r.heading not in title:
            title = f"{title} — {r.heading}"
        lines += [f"## {i}. {title}", "", f"URL: {r.url}  ", f"Score: {r.score:.3f}" + (f" · Language: {r.lang}" if r.lang else ""), "", demote_headings(r.text), "", "---", ""]
    return "\n".join(lines)


@csrf_exempt
def search_view(request):
    if request.method == "OPTIONS":
        response = _cors(HttpResponse(status=204))
        response["Allow"] = ALLOWED
        return response
    if request.method not in ("GET", "HEAD", "QUERY", "POST"):
        response = _text("Method not allowed. Use GET or QUERY.\n", status=405)
        response["Allow"] = ALLOWED
        return response

    try:
        params = _params(request)
    except ValueError as exc:
        return _text(f"{exc}\n", status=400)
    as_json = _wants_json(request, params)
    query = (params.get("q") or params.get("query") or "").strip()[:MAX_QUERY]
    endpoint = _endpoint(request)
    if not query:
        if as_json:
            return _cors(JsonResponse({"error": "Missing q", "usage": f"{endpoint}?q={{query}}"}, status=400))
        return _text(_usage(endpoint), status=400)

    try:
        limit = int(params.get("limit") or conf.get("MAX_RESULTS"))
    except ValueError:
        limit = conf.get("MAX_RESULTS")
    limit = max(1, min(limit, conf.get("MAX_RESULTS_LIMIT")))
    languages = [x.strip() for x in (params.get("lang") or "").split(",") if x.strip()]
    prefer = languages or [
        part.split(";")[0].strip() for part in request.headers.get("Accept-Language", "").split(",")[:3]
    ]

    key = "agent_search:" + hashlib.sha256(
        json.dumps([query, limit, languages, prefer]).encode()
    ).hexdigest()
    results = cache.get(key)
    if results is None:
        results = search.search(query, limit=limit, languages=languages, prefer=prefer)
        cache.set(key, results, conf.get("CACHE_SECONDS"))

    if as_json:
        response = JsonResponse(
            {
                "query": query,
                "results": [
                    {
                        "url": r.url,
                        "title": r.title,
                        "heading": r.heading,
                        "lang": r.lang,
                        "score": r.score,
                        "content": r.text,
                    }
                    for r in results
                ],
            },
            json_dumps_params={"ensure_ascii": False},
        )
        _cors(response)
    else:
        response = _text(render_markdown(query, results, endpoint))
    response["Cache-Control"] = f"public, max-age={conf.get('CACHE_SECONDS')}"
    return response

