from django.http import HttpResponse
from django.urls import include, path


def page(request):
    return HttpResponse("<html><head><title>Hi</title></head><body><main><p>x</p></main></body></html>")


urlpatterns = [path("", include("agent_search.urls")), path("page/", page)]
