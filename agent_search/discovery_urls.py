"""The MCP server and the discovery documents. Include at the root, outside i18n_patterns,
next to agent_search.urls:

    path("", include("agent_search.discovery_urls")),
"""

from django.urls import path

from . import discovery, mcp

urlpatterns = [
    path("mcp", mcp.endpoint, name="agent-mcp"),
    path(".well-known/mcp.json", mcp.server_card, name="agent-mcp-json"),
    path(".well-known/mcp/server-card.json", mcp.server_card, name="agent-mcp-server-card"),
    path(".well-known/api-catalog", discovery.api_catalog, name="agent-api-catalog"),
    path(".well-known/security.txt", discovery.security_txt, name="agent-security-txt"),
]
