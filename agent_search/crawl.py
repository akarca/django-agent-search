"""Crawl the site's sitemaps and keep the index up to date.

One run:

1. reads every sitemap (indexes are followed) and records the URLs it lists;
2. forgets pages that are no longer in any sitemap;
3. fetches the pages that are due: never fetched, changed since (sitemap ``lastmod``), or
   older than REFRESH_DAYS, at most MAX_FETCH_PER_RUN of them, oldest first;
4. stores each page's main content as passages and, on PostgreSQL, their search vectors.

Pages are fetched over HTTP like any visitor sees them, so the site's template engine,
caching and language handling do not matter.
"""

import gzip
import hashlib
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

from django.db import connection, transaction
from django.db.models import F, Q
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from . import conf, extract, search
from .models import Chunk, Page

log = logging.getLogger("agent_search")
MAX_BYTES = 5 * 1024 * 1024
SITEMAP_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"


@dataclass
class Stats:
    sitemap_urls: int = 0
    removed: int = 0
    fetched: int = 0
    indexed: int = 0
    unchanged: int = 0
    skipped: int = 0
    errors: int = 0
    messages: list = field(default_factory=list)

    def __str__(self):
        return (
            f"{self.sitemap_urls} URLs in sitemaps, {self.removed} removed, {self.fetched} fetched: "
            f"{self.indexed} indexed, {self.unchanged} unchanged, {self.skipped} skipped, {self.errors} errors"
        )


@dataclass
class Fetched:
    url: str
    status: int = 0
    html: str = ""
    final_url: str = ""
    error: str = ""


def _request(url, accept="text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"):
    return urllib.request.Request(
        url,
        headers={
            "User-Agent": conf.get("USER_AGENT"),
            "Accept": accept,
            "Accept-Encoding": "gzip",
        },
    )


def _read(response):
    data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("response larger than 5 MB")
    if response.headers.get("Content-Encoding", "").lower() == "gzip" or data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data


def _charset(response, data):
    charset = response.headers.get_content_charset()
    if not charset:
        m = re.search(rb'<meta[^>]+charset=["\']?([\w-]+)', data[:4096], re.I)
        charset = m.group(1).decode() if m else "utf-8"
    return charset


def fetch(url, retries=2):
    """GET a page. Retries 429/503 after Retry-After (at most 60 s)."""
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(_request(url), timeout=conf.get("TIMEOUT")) as response:
                ctype = response.headers.get("Content-Type", "")
                if "html" not in ctype.lower():
                    return Fetched(url, response.status, final_url=response.geturl(), error=f"not HTML ({ctype})")
                data = _read(response)
                html = data.decode(_charset(response, data), errors="replace")
                return Fetched(url, response.status, html=html, final_url=response.geturl())
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 503) and attempt < retries:
                wait = exc.headers.get("Retry-After", "")
                time.sleep(min(int(wait) if wait.isdigit() else 10 * (attempt + 1), 60))
                continue
            return Fetched(url, exc.code, error=f"HTTP {exc.code}")
        except Exception as exc:  # network errors, timeouts, decoding
            if attempt < retries:
                time.sleep(2)
                continue
            return Fetched(url, 0, error=str(exc)[:200])
    return Fetched(url, 0, error="gave up")


def default_sitemaps():
    sitemaps = list(conf.get("SITEMAPS"))
    if not sitemaps and conf.get("BASE_URL"):
        sitemaps = [conf.get("BASE_URL") + "/sitemap.xml"]
    return sitemaps


def _parse_lastmod(value):
    if not value:
        return None
    value = value.strip()
    dt = parse_datetime(value)
    if dt is None:
        d = parse_date(value[:10])
        if d is None:
            return None
        dt = datetime(d.year, d.month, d.day)
    if timezone.is_naive(dt):
        dt = dt.replace(tzinfo=dt_timezone.utc)
    return dt


def read_sitemap(url, seen=None, depth=0):
    """Yield (loc, lastmod) for every URL of a sitemap or sitemap index."""
    seen = seen if seen is not None else set()
    if url in seen or depth > 3:
        return
    seen.add(url)
    try:
        with urllib.request.urlopen(_request(url, "application/xml,text/xml;q=0.9,*/*;q=0.5"), timeout=conf.get("TIMEOUT")) as response:
            data = _read(response)
    except Exception as exc:
        log.warning("sitemap %s: %s", url, exc)
        raise
    root = ET.fromstring(data)
    tag = root.tag.replace(SITEMAP_NS, "")
    if tag == "sitemapindex":
        for node in root.findall(f"{SITEMAP_NS}sitemap"):
            loc = (node.findtext(f"{SITEMAP_NS}loc") or "").strip()
            if loc:
                yield from read_sitemap(loc, seen, depth + 1)
    else:
        for node in root.findall(f"{SITEMAP_NS}url"):
            loc = (node.findtext(f"{SITEMAP_NS}loc") or "").strip()
            if loc:
                yield loc, _parse_lastmod(node.findtext(f"{SITEMAP_NS}lastmod"))


def wanted(url, hosts):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or parts.hostname not in hosts:
        return False
    return wanted_path(parts.path + ("?" + parts.query if parts.query else ""))


def wanted_path(path):
    """Do INCLUDE and EXCLUDE let this path (with its query string) in?"""
    include = conf.get("INCLUDE")
    if include and not any(re.search(rx, path) for rx in include):
        return False
    return not any(re.search(rx, path) for rx in conf.get("EXCLUDE"))


def _same(a, b):
    return a.rstrip("/").split("#")[0] == b.rstrip("/").split("#")[0]


def sync_sitemaps(stats, sitemaps=None):
    """Record the URLs of the sitemaps; forget the ones that are gone. Returns run start."""
    started = timezone.now()
    sitemaps = sitemaps or default_sitemaps()
    if not sitemaps:
        raise ValueError("No sitemap: set AGENT_SEARCH['SITEMAPS'] or AGENT_SEARCH['BASE_URL']")
    hosts = {urllib.parse.urlsplit(s).hostname for s in sitemaps}
    entries = {}
    for sitemap in sitemaps:
        for loc, lastmod in read_sitemap(sitemap):
            if wanted(loc, hosts) and loc not in entries:
                entries[loc] = lastmod
                if len(entries) >= conf.get("MAX_PAGES"):
                    break
    stats.sitemap_urls = len(entries)
    existing = dict(Page.objects.values_list("url", "id"))
    new = [Page(url=u, lastmod=m, seen_at=started) for u, m in entries.items() if u not in existing]
    Page.objects.bulk_create(new, batch_size=1000)
    # Update lastmod/seen_at for the known ones, in batches
    known = [u for u in entries if u in existing]
    for i in range(0, len(known), 1000):
        batch = known[i : i + 1000]
        Page.objects.filter(url__in=batch).update(seen_at=started)
        by_lastmod = {}
        for u in batch:
            by_lastmod.setdefault(entries[u], []).append(u)
        for lastmod, urls in by_lastmod.items():
            Page.objects.filter(url__in=urls).exclude(lastmod=lastmod).update(lastmod=lastmod)
    gone = Page.objects.filter(Q(seen_at__lt=started) | Q(seen_at__isnull=True))
    stats.removed = gone.count()
    gone.delete()
    return started


def due_pages(limit):
    stale = timezone.now() - timedelta(days=conf.get("REFRESH_DAYS"))
    never = Page.objects.filter(fetched_at__isnull=True).order_by("id")
    changed = Page.objects.filter(fetched_at__isnull=False, lastmod__gt=F("fetched_at")).order_by("fetched_at")
    old = Page.objects.filter(fetched_at__lt=stale).order_by("fetched_at")
    pages, ids = [], set()
    for qs in (never, changed, old):
        for page in qs[: max(0, limit - len(pages))]:
            if page.id not in ids:
                ids.add(page.id)
                pages.append(page)
        if len(pages) >= limit:
            break
    return pages


def store(page, fetched, stats):
    """Save one fetched page and its passages."""
    page.fetched_at = timezone.now()
    page.status = fetched.status
    if fetched.error or not fetched.html:
        page.skipped = (fetched.error or "empty")[:200]
        gone = fetched.status in (404, 410) or fetched.error.startswith("not HTML")
        if gone:
            # The page is gone or is not a page: drop its passages. On other errors
            # (timeouts, 5xx) the old passages stay until a later fetch succeeds.
            page.indexed = False
            page.content_hash = ""
            page.chunks.all().delete()
            stats.skipped += 1
        else:
            stats.errors += 1
        page.save()
        return

    final_host = urllib.parse.urlsplit(fetched.final_url or page.url).hostname
    doc = extract.parse(fetched.html)
    reason = ""
    if final_host != urllib.parse.urlsplit(page.url).hostname:
        reason = f"redirects to {final_host}"
    elif doc.noindex:
        reason = "noindex"
    elif doc.canonical:
        canonical = urllib.parse.urljoin(fetched.final_url or page.url, doc.canonical)
        if not _same(canonical, page.url) and not _same(canonical, fetched.final_url or page.url):
            reason = "canonical is another URL"
    elif fetched.final_url and not _same(fetched.final_url, page.url):
        reason = "redirects"

    digest = hashlib.sha256(
        "\x00".join([doc.title, doc.description, doc.lang, doc.markdown, reason]).encode()
    ).hexdigest()
    if digest == page.content_hash and not reason and page.indexed:
        page.skipped = ""
        page.save(update_fields=["fetched_at", "status", "skipped"])
        stats.unchanged += 1
        return

    lang = doc.lang or conf.get("DEFAULT_LANGUAGE")
    with transaction.atomic():
        page.title = doc.title[:500]
        page.description = doc.description
        page.lang = lang[:16]
        page.content_hash = digest
        page.chunks.all().delete()
        passages = [] if reason else extract.split(doc.markdown, conf.get("MAX_CHUNK_CHARS"))
        if reason or not passages:
            page.indexed = False
            page.skipped = reason or "no content"
            page.save()
            stats.skipped += 1
            return
        config = search.config_for(lang)
        Chunk.objects.bulk_create(
            [
                Chunk(page=page, position=i, heading=p.heading[:500], text=p.text, text_hash=p.hash, config=config)
                for i, p in enumerate(passages)
            ]
        )
        page.indexed = True
        page.skipped = ""
        page.save()
        update_vectors(page.id)
    stats.indexed += 1


def update_vectors(page_id=None):
    if connection.vendor != "postgresql":
        return
    sql = """
        UPDATE agent_search_chunk c SET vector =
            setweight(to_tsvector(c.config::regconfig, coalesce(p.title, '')), 'A')
            || setweight(to_tsvector(c.config::regconfig, coalesce(c.heading, '')), 'A')
            || setweight(to_tsvector(c.config::regconfig, c.text), 'B')
        FROM agent_search_page p
        WHERE p.id = c.page_id
    """
    params = []
    if page_id is not None:
        sql += " AND c.page_id = %s"
        params.append(page_id)
    with connection.cursor() as cursor:
        cursor.execute(sql, params)


def _lock():
    """Postgres advisory lock so two runs never overlap. True when acquired (or not PG)."""
    if connection.vendor != "postgresql":
        return True
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(hashtext('django-agent-search'))")
        return cursor.fetchone()[0]


def _unlock():
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(hashtext('django-agent-search'))")


def run(limit=None, sitemaps=None, urls=None, log_fn=None):
    """Sync the sitemaps and fetch what is due. ``urls``: (re)index just these URLs."""
    stats = Stats()
    say = log_fn or (lambda msg: log.info(msg))
    if not _lock():
        raise RuntimeError("another agent_search_index run is in progress")
    try:
        if urls:
            pages = []
            for url in urls:
                page, _ = Page.objects.get_or_create(url=url, defaults={"seen_at": timezone.now()})
                pages.append(page)
        else:
            sync_sitemaps(stats, sitemaps)
            say(f"sitemaps: {stats.sitemap_urls} URLs, {stats.removed} removed")
            pages = due_pages(limit or conf.get("MAX_FETCH_PER_RUN"))
            say(f"{len(pages)} pages due")
        delay = conf.get("DELAY")

        def work(page):
            result = fetch(page.url)
            if delay:
                time.sleep(delay)
            return page, result

        with ThreadPoolExecutor(max_workers=max(1, conf.get("CONCURRENCY"))) as pool:
            for n, (page, result) in enumerate(pool.map(work, pages), 1):
                stats.fetched += 1
                try:
                    store(page, result, stats)
                except Exception as exc:  # one broken page must not stop the run
                    stats.errors += 1
                    log.exception("agent_search: storing %s failed", page.url)
                    stats.messages.append(f"{page.url}: {exc}")
                if n % 100 == 0:
                    say(f"{n}/{len(pages)} fetched")
    finally:
        _unlock()
    return stats
