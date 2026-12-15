from django.http import HttpResponse, HttpResponseRedirect
from django.urls import include, path


def page(request):
    return HttpResponse("<html><head><title>Hi</title></head><body><main><p>x</p></main></body></html>")


def docs(request):
    response = HttpResponse(
        '<html><head><title>Docs | Example</title><meta name="description" content="All docs"></head><body>'
        '<nav><a href="/">Home</a></nav><main><h1>Docs</h1><p>Read the <a href="/docs/api/">API guide</a> first.</p>'
        "</main></body></html>"
    )
    response["X-Edge-Cache"] = "1"
    return response


def hidden(request):
    return HttpResponse('<html><head><meta name="robots" content="noindex, follow"></head><body>me</body></html>')


def routed(request):
    return HttpResponse(
        '<html><head><link rel="alternate" type="text/markdown" href="https://example.com/routed/index.md"></head>'
        "<body>html</body></html>"
    )


def routed_md(request):
    response = HttpResponse("# Routed", content_type="text/markdown; charset=utf-8")
    response["X-Edge-Cache"] = "1"
    return response


urlpatterns = [
    path("", include("agent_search.urls")),
    path("", include("agent_search.discovery_urls")),
    path("llms.txt", lambda request: HttpResponse("# Example\n", content_type="text/plain")),
    path("", docs),
    path("page/", page),
    path("docs/", docs),
    path("hidden/", hidden),
    path("private/", docs),
    path("old/", lambda request: HttpResponseRedirect("/docs/")),
    path("listed.md", lambda request: HttpResponse("mine", content_type="text/plain")),
    path("routed/", routed),
    path("routed/index.md", routed_md),
]
