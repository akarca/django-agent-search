"""Small documents under /.well-known/ that agents and people look for."""

import json
from datetime import datetime, timedelta, timezone

from django.http import Http404, HttpResponse
from django.views.decorators.http import require_safe

from . import conf
from .mcp import base_url


@require_safe
def security_txt(request):
    """RFC 9116: where to report a vulnerability. 404 until SECURITY_CONTACT is set."""
    contact = conf.get("SECURITY_CONTACT")
    if not contact:
        raise Http404
    if "@" in contact and ":" not in contact:
        contact = "mailto:" + contact
    # Expires has to be less than a year away; computed, so it never lapses
    expires = datetime.now(timezone.utc) + timedelta(days=180)
    lines = [
        f"Contact: {contact}",
        f"Expires: {expires:%Y-%m-%dT%H:%M:%SZ}",
        f"Preferred-Languages: {conf.get('SECURITY_LANGUAGES')}",
        f"Canonical: {base_url(request)}/.well-known/security.txt",
    ]
    return HttpResponse("\n".join(lines) + "\n", content_type="text/plain; charset=utf-8")


@require_safe
def api_catalog(request):
    """RFC 9727: the site's APIs. The search and the MCP server, plus API_CATALOG's own entries."""
    base = base_url(request)
    linkset = [
        {
            "anchor": base + "/.well-known/search",
            "service-doc": [{"href": conf.get("DOCUMENTATION"), "type": "text/html"}],
        },
        {
            "anchor": base + "/mcp",
            "service-desc": [{"href": base + "/.well-known/mcp/server-card.json", "type": "application/json"}],
        },
        *conf.get("API_CATALOG"),
    ]
    response = HttpResponse(
        json.dumps({"linkset": linkset}, indent=2),
        content_type='application/linkset+json; profile="https://www.rfc-editor.org/info/rfc9727"',
    )
    response["Access-Control-Allow-Origin"] = "*"
    response["Cache-Control"] = "public, max-age=3600"
    return response
