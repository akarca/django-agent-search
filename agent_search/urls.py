"""Include at the root of your URLconf, outside i18n_patterns:

    path("", include("agent_search.urls")),
"""

from django.urls import path

from . import views

urlpatterns = [
    path(".well-known/search", views.search_view, name="agent-search"),
]
