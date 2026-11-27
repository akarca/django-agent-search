import io
import json
from datetime import timedelta
from unittest import mock

from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone

from agent_search import crawl, extract, search
from agent_search.models import Chunk, Page

PAGE = """<!doctype html>
<html lang="en"><head>
<title>Webhooks | Example</title>
<meta name="description" content="How webhooks work">
<link rel="canonical" href="https://example.com/docs/webhooks/">
<script>var x = "<p>not content</p>";</script>
</head><body>
<header><nav><a href="/">Home</a> <a href="/pricing">Pricing</a></nav></header>
<main>
<h1>Webhooks</h1>
<p>Example sends a <strong>signed</strong> POST request to your URL for every event.</p>
<h2>Verifying signatures</h2>
<p>Each request has an <code>X-Signature</code> header. Compute an HMAC-SHA256 of the raw body
with your webhook secret and compare it with the header.</p>
<ul><li>Use a constant-time comparison.</li><li>Reject requests older than five minutes.</li></ul>
<pre>sig = hmac.new(secret, body, "sha256")
print(sig.hexdigest())</pre>
<div hidden>secret hidden text</div>
<form><input name="q"><button>Search</button></form>
<table><tr><th>Event</th><th>When</th></tr><tr><td>paid</td><td>after payment</td></tr></table>
</main>
<footer>Copyright footer text</footer>
</body></html>"""

OTHER = """<html lang="tr"><head><title>Alan adı transferi</title></head><body><main>
<h1>Alan adı transferi</h1><p>Alan adınızı transfer etmek için yetki kodunu girin. Transferler beş gün sürer.</p>
</main></body></html>"""


class ExtractTests(TestCase):
    def test_main_content_only(self):
        doc = extract.parse(PAGE)
        self.assertEqual(doc.title, "Webhooks | Example")
        self.assertEqual(doc.description, "How webhooks work")
        self.assertEqual(doc.lang, "en")
        self.assertEqual(doc.canonical, "https://example.com/docs/webhooks/")
        md = doc.markdown
        self.assertIn("# Webhooks", md)
        self.assertIn("## Verifying signatures", md)
        self.assertIn("`X-Signature`", md)
        self.assertIn("- Use a constant-time comparison.", md)
        self.assertIn("```\nsig = hmac.new(secret, body, \"sha256\")\nprint(sig.hexdigest())\n```", md)
        self.assertIn("Event | When", md)
        for unwanted in ("Pricing", "not content", "secret hidden", "Copyright", "Search"):
            self.assertNotIn(unwanted, md)

    def test_body_when_no_main(self):
        doc = extract.parse("<html><body><nav>menu</nav><p>Hello <b>there</b></p></body></html>")
        self.assertEqual(doc.markdown, "Hello there")

    def test_unclosed_tags(self):
        doc = extract.parse("<html><body><main><p>one<p>two<ul><li>a<li>b</ul></main><p>after</body></html>")
        self.assertEqual(doc.markdown.split("\n"), ["one", "", "two", "", "- a", "- b"])

    def test_inline_boxes_spaced(self):
        doc = extract.parse("<main><table><tr><th>Tidy My Mac<span>Cleanup + security</span></th></tr></table></main>")
        self.assertEqual(doc.markdown, "Tidy My Mac Cleanup + security")

    def test_noindex(self):
        self.assertTrue(extract.parse('<html><head><meta name="robots" content="noindex, follow"></head></html>').noindex)

    def test_split_by_headings(self):
        md = "# T\n\nintro " + "word " * 60 + "\n\n## A\n\n" + "alpha " * 200 + "\n\n## B\n\n" + "beta " * 200
        passages = extract.split(md, max_chars=2400)
        self.assertEqual([p.heading for p in passages], ["T", "A", "B"])

    def test_split_long_section(self):
        md = "## Long\n\n" + "\n\n".join("sentence number %d. " % i * 20 for i in range(20))
        passages = extract.split(md, max_chars=1000)
        self.assertGreater(len(passages), 3)
        self.assertTrue(all(len(p.text) <= 1000 for p in passages))
        self.assertTrue(all(p.heading == "Long" for p in passages))

    def test_split_drops_noise(self):
        long = "real words " * 200
        passages = extract.split("## Gallery\n\n1 / 1\n\n## Text\n\n" + long, max_chars=1000)
        self.assertFalse(any(p.text.strip() == "1 / 1" for p in passages))

    def test_split_merges_small(self):
        passages = extract.split("## A\n\nshort\n\n## B\n\nalso short", max_chars=2400)
        self.assertEqual(len(passages), 1)
        self.assertIn("## B", passages[0].text)


SITEMAP_INDEX = b"""<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>https://example.com/sitemap-a.xml</loc></sitemap></sitemapindex>"""
SITEMAP = b"""<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://example.com/docs/webhooks/</loc><lastmod>2026-11-01</lastmod></url>
<url><loc>https://example.com/tr/transfer/</loc></url>
<url><loc>https://example.com/private/</loc></url>
<url><loc>https://other.com/x/</loc></url>
</urlset>"""


class FakeResponse(io.BytesIO):
    def __init__(self, data, ctype="text/html; charset=utf-8", url="", status=200):
        super().__init__(data)
        self.headers = mock.MagicMock()
        self.headers.get.side_effect = lambda k, d="": {"Content-Type": ctype}.get(k, d)
        self.headers.get_content_charset.return_value = "utf-8"
        self.status = status
        self._url = url

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_urlopen(pages):
    def urlopen(request, timeout=None):
        url = request.full_url
        if url not in pages:
            raise crawl.urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        data, ctype = pages[url]
        return FakeResponse(data, ctype, url)

    return urlopen


SITE = {
    "https://example.com/sitemap.xml": (SITEMAP_INDEX, "application/xml"),
    "https://example.com/sitemap-a.xml": (SITEMAP, "application/xml"),
    "https://example.com/docs/webhooks/": (PAGE.encode(), "text/html; charset=utf-8"),
    "https://example.com/tr/transfer/": (OTHER.encode(), "text/html; charset=utf-8"),
}


@override_settings(AGENT_SEARCH={"BASE_URL": "https://example.com", "DELAY": 0, "CACHE_SECONDS": 0, "EXCLUDE": [r"^/private/"]})
class CrawlTests(TestCase):
    def crawl(self, pages=None, **kwargs):
        with mock.patch.object(crawl.urllib.request, "urlopen", fake_urlopen(pages or SITE)):
            return crawl.run(**kwargs)

    def test_index_and_search(self):
        stats = self.crawl()
        self.assertEqual(stats.sitemap_urls, 2)  # private excluded, other host ignored
        self.assertEqual(stats.indexed, 2)
        page = Page.objects.get(url="https://example.com/docs/webhooks/")
        self.assertTrue(page.indexed)
        self.assertEqual(page.lang, "en")
        self.assertEqual(page.lastmod.date().isoformat(), "2026-11-01")
        self.assertTrue(page.chunks.exists())
        if connection.vendor == "postgresql":
            self.assertEqual(page.chunks.first().config, "english")
            self.assertEqual(Chunk.objects.filter(page__lang="tr").first().config, "turkish")

        results = search.search("How do I verify webhook signatures?")
        self.assertTrue(results)
        self.assertEqual(results[0].url, "https://example.com/docs/webhooks/")
        self.assertIn("HMAC", results[0].text)

        many = search.search("webhook request signature body")
        self.assertEqual(len(many), len({(r.url, r.text) for r in many}))  # no duplicate passages

        results = search.search("transfer", languages=["tr"])
        self.assertEqual([r.url for r in results], ["https://example.com/tr/transfer/"])
        self.assertEqual(search.search("transfer", languages=["de"]), [])

    def test_second_run_only_fetches_due(self):
        self.crawl()
        stats = self.crawl()
        self.assertEqual(stats.fetched, 0)
        Page.objects.update(fetched_at=timezone.now() - timedelta(days=30))
        stats = self.crawl()
        self.assertEqual((stats.fetched, stats.unchanged), (2, 2))

    def test_removed_from_sitemap(self):
        self.crawl()
        site = dict(SITE)
        site["https://example.com/sitemap-a.xml"] = (
            SITEMAP.replace(b"<url><loc>https://example.com/tr/transfer/</loc></url>", b""),
            "application/xml",
        )
        stats = self.crawl(site)
        self.assertEqual(stats.removed, 1)
        self.assertFalse(Page.objects.filter(url__contains="/tr/").exists())
        self.assertFalse(Chunk.objects.filter(page__lang="tr").exists())

    def test_404_drops_passages(self):
        self.crawl()
        Page.objects.update(fetched_at=timezone.now() - timedelta(days=30))
        site = dict(SITE)
        del site["https://example.com/tr/transfer/"]
        self.crawl(site)
        page = Page.objects.get(url="https://example.com/tr/transfer/")
        self.assertFalse(page.indexed)
        self.assertEqual(page.status, 404)
        self.assertFalse(page.chunks.exists())

    def test_canonical_elsewhere_skipped(self):
        site = dict(SITE)
        site["https://example.com/tr/transfer/"] = (
            OTHER.replace("<head>", '<head><link rel="canonical" href="/en/transfer/">').encode(),
            "text/html",
        )
        self.crawl(site)
        page = Page.objects.get(url="https://example.com/tr/transfer/")
        self.assertFalse(page.indexed)
        self.assertEqual(page.skipped, "canonical is another URL")

    def test_command(self):
        out = io.StringIO()
        with mock.patch.object(crawl.urllib.request, "urlopen", fake_urlopen(SITE)):
            call_command("agent_search_index", stdout=out)
        self.assertIn("2 indexed", out.getvalue())
        out = io.StringIO()
        call_command("agent_search_query", "webhook signature", stdout=out)
        self.assertIn("https://example.com/docs/webhooks/", out.getvalue())


@override_settings(AGENT_SEARCH={"BASE_URL": "https://example.com", "DELAY": 0, "CACHE_SECONDS": 0})
class EndpointTests(TestCase):
    def setUp(self):
        with mock.patch.object(crawl.urllib.request, "urlopen", fake_urlopen(SITE)):
            crawl.run()

    def test_get_markdown(self):
        r = self.client.get("/.well-known/search", {"q": "verify webhook signatures"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "text/markdown; charset=utf-8")
        self.assertEqual(r["Access-Control-Allow-Origin"], "*")
        self.assertEqual(r["X-Robots-Tag"], "noindex")
        body = r.content.decode()
        self.assertTrue(body.startswith('# Search results for: "verify webhook signatures"'))
        self.assertIn("URL: https://example.com/docs/webhooks/", body)

    def test_json(self):
        r = self.client.get("/.well-known/search", {"q": "webhook"}, HTTP_ACCEPT="application/json")
        data = r.json()
        self.assertEqual(data["query"], "webhook")
        self.assertEqual(data["results"][0]["url"], "https://example.com/docs/webhooks/")
        self.assertIn("content", data["results"][0])

    def test_query_method_text_and_json(self):
        r = self.client.generic("QUERY", "/.well-known/search", "webhook signatures", content_type="text/plain")
        self.assertEqual(r.status_code, 200)
        self.assertIn("webhooks/", r.content.decode())
        r = self.client.generic(
            "QUERY", "/.well-known/search", json.dumps({"q": "transfer", "lang": "tr"}), content_type="application/json"
        )
        self.assertIn("/tr/transfer/", r.content.decode())
        r = self.client.generic("QUERY", "/.well-known/search", "{bad", content_type="application/json")
        self.assertEqual(r.status_code, 400)

    def test_missing_query_and_methods(self):
        r = self.client.get("/.well-known/search")
        self.assertEqual(r.status_code, 400)
        self.assertIn("GET https://example.com/.well-known/search?q=", r.content.decode())
        self.assertEqual(self.client.options("/.well-known/search").status_code, 204)
        self.assertEqual(self.client.delete("/.well-known/search").status_code, 405)

    def test_no_results(self):
        r = self.client.get("/.well-known/search", {"q": "zebra"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("No results", r.content.decode())

    def test_limit(self):
        r = self.client.get("/.well-known/search", {"q": "webhook transfer", "limit": "1", "format": "json"})
        self.assertEqual(len(r.json()["results"]), 1)


@override_settings(AGENT_SEARCH={"BASE_URL": "https://example.com"})
class RenderTests(TestCase):
    def test_passage_headings_demoted_outside_code(self):
        from agent_search.views import demote_headings

        text = "## Setup\n\n```\n# a shell comment\n```\n\n### Deeper"
        self.assertEqual(demote_headings(text), "#### Setup\n\n```\n# a shell comment\n```\n\n##### Deeper")


class MiddlewareTests(TestCase):
    def test_tags_injected_once(self):
        r = self.client.get("/page/")
        html = r.content.decode()
        self.assertIn('<meta name="agent:endpoint" content="https://example.com/.well-known/search?q={query}">', html)
        self.assertIn('<meta name="agent:method" content="GET">', html)
        self.assertIn('name="agent:instructions"', html)
        self.assertLess(html.index("agent:endpoint"), html.index("</head>"))
        self.assertEqual(html.count("agent:endpoint"), 1)

    @override_settings(AGENT_SEARCH={"INJECT_META": False})
    def test_disabled(self):
        self.assertNotIn("agent:endpoint", self.client.get("/page/").content.decode())

    def test_not_on_search_endpoint(self):
        r = self.client.get("/.well-known/search", {"q": "x"})
        self.assertNotIn(b"agent:endpoint", r.content)
