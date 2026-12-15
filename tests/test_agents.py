"""The Markdown pages, the MCP server and the discovery documents."""

import json

from django.test import TestCase, override_settings

from agent_search.models import Chunk, Page

BASE = {"BASE_URL": "https://example.com", "EXCLUDE": [r"^/private/"], "CACHE_SECONDS": 0}
MD = "text/markdown, text/html, */*"
BROWSER = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"


@override_settings(AGENT_SEARCH=BASE)
class ConvertTests(TestCase):
    def test_md_address(self):
        r = self.client.get("/docs.md")
        self.assertEqual(r["Content-Type"], "text/markdown; charset=utf-8")
        self.assertEqual(r["Link"], '<https://example.com/docs/>; rel="canonical"')
        self.assertEqual(
            r.content.decode(),
            "# Docs\n\n> All docs\n\nRead the [API guide](https://example.com/docs/api/) first.\n\n"
            "---\n\nSource: https://example.com/docs/\n",
        )
        self.assertEqual(self.client.get("/index.md").status_code, 200)

    def test_accept(self):
        r = self.client.get("/docs/", HTTP_ACCEPT=MD)
        self.assertTrue(r["Content-Type"].startswith("text/markdown"))
        self.assertEqual(r["Cache-Control"], "private")
        self.assertIn("Accept", r["Vary"])
        self.assertNotIn("X-Edge-Cache", r)
        for accept in (BROWSER, "*/*", "", "text/html, text/markdown;q=0.5", "text/markdown;q=0"):
            with self.subTest(accept=accept):
                r = self.client.get("/docs/", HTTP_ACCEPT=accept)
                self.assertTrue(r["Content-Type"].startswith("text/html"))

    def test_html_names_its_markdown(self):
        r = self.client.get("/docs/")
        self.assertContains(r, '<link rel="alternate" type="text/markdown" href="https://example.com/docs.md">', 1)
        self.assertIn('<https://example.com/docs.md>; rel="alternate"; type="text/markdown"', r["Link"])
        self.assertIn('<https://example.com/llms.txt>; rel="describedby"', r["Link"])

    def test_pages_without_markdown(self):
        for path in ("/hidden", "/private"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path + ".md").status_code, 404)
                r = self.client.get(path + "/", HTTP_ACCEPT=MD)
                self.assertTrue(r["Content-Type"].startswith("text/html"))
                self.assertNotIn("alternate", r["Link"])
        self.assertEqual(self.client.get("/nothing.md").status_code, 404)
        self.assertEqual(self.client.get("/listed.md").content, b"mine")

    def test_redirect_goes_to_markdown(self):
        self.assertEqual(self.client.get("/old.md")["Location"], "/docs.md")


@override_settings(AGENT_SEARCH={**BASE, "MARKDOWN": "routes"})
class RoutesTests(TestCase):
    def test_accept_gets_the_sites_own_view(self):
        r = self.client.get("/routed/", HTTP_ACCEPT=MD)
        self.assertEqual(r.content, b"# Routed")
        self.assertEqual(r["Cache-Control"], "private")
        self.assertNotIn("X-Edge-Cache", r)
        self.assertIn('<https://example.com/routed/>; rel="canonical"', r["Link"])

    def test_its_own_address_is_untouched(self):
        self.assertEqual(self.client.get("/routed/index.md")["X-Edge-Cache"], "1")

    def test_no_route_no_markdown(self):
        self.assertTrue(self.client.get("/docs/", HTTP_ACCEPT=MD)["Content-Type"].startswith("text/html"))
        self.assertEqual(self.client.get("/docs.md").status_code, 404)

    def test_link_header(self):
        self.assertIn('<https://example.com/routed/index.md>; rel="alternate"', self.client.get("/routed/")["Link"])
        self.assertNotIn("alternate", self.client.get("/docs/")["Link"])


@override_settings(AGENT_SEARCH={**BASE, "SITE_NAME": "Example", "SITE_DESCRIPTION": "Example sells examples."})
class McpTests(TestCase):
    def setUp(self):
        page = Page.objects.create(url="https://example.com/docs/", title="Docs", lang="en", indexed=True)
        Chunk.objects.create(page=page, position=0, heading="Setup", text="Install the widget.", text_hash="a")
        Chunk.objects.create(page=page, position=1, heading="Setup", text="Then restart.", text_hash="b")
        from agent_search import crawl

        crawl.update_vectors(page.id)

    def rpc(self, method, params=None, **extra):
        message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}, **extra}
        return self.client.post("/mcp", json.dumps(message), content_type="application/json")

    def call(self, name, **args):
        return self.rpc("tools/call", {"name": name, "arguments": args}).json()["result"]

    def test_initialize(self):
        result = self.rpc("initialize", {"protocolVersion": "2025-06-18"}).json()["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["serverInfo"]["title"], "Example")
        self.assertTrue(result["instructions"].startswith("Example sells examples."))
        result = self.rpc("initialize", {"protocolVersion": "1999-01-01"}).json()["result"]
        self.assertEqual(result["protocolVersion"], "2025-11-25")

    def test_notification(self):
        r = self.client.post(
            "/mcp", '{"jsonrpc": "2.0", "method": "notifications/initialized"}', content_type="application/json"
        )
        self.assertEqual(r.status_code, 202)

    def test_tools(self):
        names = [t["name"] for t in self.rpc("tools/list").json()["result"]["tools"]]
        self.assertEqual(names, ["search_site", "get_page", "get_site_overview"])
        found = self.call("search_site", query="widget")
        self.assertFalse(found["isError"])
        self.assertIn("https://example.com/docs/", found["content"][0]["text"])
        self.assertTrue(self.call("search_site")["isError"])
        self.assertEqual(self.call("get_site_overview")["content"][0]["text"], "# Example\n")

    def test_get_page(self):
        for url in ("https://example.com/docs/", "/docs/", "/docs", "/docs.md", "https://www.example.com/docs/index.md"):
            with self.subTest(url=url):
                text = self.call("get_page", url=url)["content"][0]["text"]
                self.assertEqual(text.count("## Setup"), 1)
                self.assertIn("Then restart.", text)
        for url in ("https://other.com/docs/", "/nope/", "http://[bad"):
            with self.subTest(url=url):
                self.assertTrue(self.call("get_page", url=url)["isError"])

    @override_settings(AGENT_SEARCH={**BASE, "LLMS_TXT": ""})
    def test_no_llms_txt(self):
        names = [t["name"] for t in self.rpc("tools/list").json()["result"]["tools"]]
        self.assertEqual(names, ["search_site", "get_page"])
        self.assertEqual(self.rpc("tools/call", {"name": "get_site_overview"}).json()["error"]["code"], -32602)

    def test_errors(self):
        self.assertEqual(self.rpc("nope").json()["error"]["code"], -32601)
        self.assertEqual(self.client.post("/mcp", "{", content_type="application/json").status_code, 400)
        self.assertEqual(self.client.post("/mcp", "[]", content_type="application/json").status_code, 400)
        big = self.client.post("/mcp", "x" * 70000, content_type="application/json")
        self.assertEqual(big.status_code, 413)
        self.assertEqual(self.client.get("/mcp").status_code, 405)
        self.assertEqual(self.client.options("/mcp").status_code, 204)

    def test_cards(self):
        card = self.client.get("/.well-known/mcp.json").json()
        self.assertEqual(card["name"], "com.example/mcp")
        self.assertEqual(card["remotes"], [{"type": "streamable-http", "url": "https://example.com/mcp"}])
        self.assertEqual(card, self.client.get("/.well-known/mcp/server-card.json").json())


class DiscoveryTests(TestCase):
    @override_settings(AGENT_SEARCH={**BASE, "SECURITY_CONTACT": "security@example.com"})
    def test_security_txt(self):
        text = self.client.get("/.well-known/security.txt").content.decode()
        self.assertIn("Contact: mailto:security@example.com\n", text)
        self.assertRegex(text, r"Expires: \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\n")
        self.assertIn("Canonical: https://example.com/.well-known/security.txt\n", text)

    def test_no_contact_no_security_txt(self):
        self.assertEqual(self.client.get("/.well-known/security.txt").status_code, 404)

    @override_settings(AGENT_SEARCH={**BASE, "API_CATALOG": [{"anchor": "https://example.com/api/"}]})
    def test_api_catalog(self):
        r = self.client.get("/.well-known/api-catalog")
        self.assertTrue(r["Content-Type"].startswith("application/linkset+json"))
        anchors = [entry["anchor"] for entry in json.loads(r.content)["linkset"]]
        self.assertEqual(anchors[1:], ["https://example.com/mcp", "https://example.com/api/"])
