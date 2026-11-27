"""Search the indexed passages.

On PostgreSQL each passage is stored with a ``tsvector`` built with the text search
configuration of its page's language (``turkish`` for a Turkish page, ``english`` for an
English one, ``simple`` when PostgreSQL has none), so words are matched by their stem and
stopwords are ignored. A query matches a passage when it shares at least one word with
it; passages that contain every word rank higher, and higher still when the page's title
has every word (the page is about the topic), and pages in the preferred language rank
above their translations. Elsewhere (SQLite) a case-insensitive
substring match is used, which is good enough for tests and tiny sites.
"""

import re
from dataclasses import dataclass

from django.db import connection
from django.db.models import Q

from . import conf
from .models import Chunk

# ISO 639-1 code -> PostgreSQL text search configuration
PG_CONFIGS = {
    "ar": "arabic", "hy": "armenian", "eu": "basque", "ca": "catalan", "da": "danish",
    "nl": "dutch", "en": "english", "fi": "finnish", "fr": "french", "de": "german",
    "el": "greek", "hi": "hindi", "hu": "hungarian", "id": "indonesian", "ga": "irish",
    "it": "italian", "lt": "lithuanian", "ne": "nepali", "nb": "norwegian", "nn": "norwegian",
    "no": "norwegian", "pt": "portuguese", "ro": "romanian", "ru": "russian", "sr": "serbian",
    "es": "spanish", "sv": "swedish", "ta": "tamil", "tr": "turkish", "yi": "yiddish",
}
MAX_TERMS = 32
_available = None


@dataclass
class Result:
    url: str
    title: str
    heading: str
    lang: str
    text: str
    score: float


def primary_language(code):
    return (code or "").replace("_", "-").split("-")[0].lower()


def available_configs():
    global _available
    if _available is None:
        if connection.vendor != "postgresql":
            _available = {"simple"}
        else:
            with connection.cursor() as cursor:
                cursor.execute("SELECT cfgname FROM pg_ts_config")
                _available = {row[0] for row in cursor.fetchall()}
    return _available


def config_for(lang):
    name = PG_CONFIGS.get(primary_language(lang), "simple")
    return name if name in available_configs() else "simple"


def terms(query):
    words = re.findall(r"\w+", query.lower())
    seen = []
    for word in words:
        word = word.strip("_")
        if word and word not in seen:
            seen.append(word)
    return seen[:MAX_TERMS]


def search(query, limit=None, languages=None, prefer=None):
    """Return up to ``limit`` Results for ``query``.

    ``languages``: only pages in these languages (primary subtags, e.g. ["en", "tr"]).
    ``prefer``: languages that rank higher (the caller's Accept-Language). Default: the
    site's DEFAULT_LANGUAGE, so a site with translations answers in its main language
    unless the caller asks for another one.
    """
    limit = limit or conf.get("MAX_RESULTS")
    words = terms(query)
    if not words:
        return []
    languages = [primary_language(lang) for lang in (languages or []) if lang]
    prefer = [primary_language(lang) for lang in (prefer or []) if lang and lang != "*"]
    if not prefer:
        prefer = [primary_language(conf.get("DEFAULT_LANGUAGE"))]
    per_page = conf.get("CHUNKS_PER_PAGE")
    if connection.vendor == "postgresql":
        rows = _search_pg(query, words, limit * (per_page + 3), languages, prefer)
    else:
        rows = _search_simple(words, limit * (per_page + 3), languages, prefer)

    results, per_url, seen_text = [], {}, set()
    for row in rows:
        url, text_hash = row[0], row[5]
        if text_hash in seen_text or per_url.get(url, 0) >= per_page:
            continue
        seen_text.add(text_hash)
        per_url[url] = per_url.get(url, 0) + 1
        results.append(Result(url=row[0], title=row[1], heading=row[2], lang=row[3], text=row[4], score=round(row[6], 3)))
        if len(results) >= limit:
            break
    return results


def _lang_filter(column, languages):
    """SQL + params limiting ``column`` (a page language) to primary subtags."""
    if not languages:
        return "", []
    parts = []
    params = []
    for lang in languages:
        parts.append(f"(lower({column}) = %s OR lower({column}) LIKE %s)")
        params += [lang, lang + "-%"]
    return " AND (" + " OR ".join(parts) + ")", params


def _search_pg(query, words, n, languages, prefer):
    or_query = " | ".join("'" + w.replace("'", "") + "'" for w in words)
    configs = sorted(set(Chunk.objects.order_by().values_list("config", flat=True).distinct()))
    configs = [c for c in configs if c in available_configs()]
    if not configs:
        return []
    lang_sql, lang_params = _lang_filter("p.lang", languages)
    prefer_sql, prefer_params = "FALSE", []
    if prefer:
        prefer_sql, prefer_params = _lang_filter("p.lang", prefer)
        prefer_sql = prefer_sql[len(" AND "):]
    selects, params = [], []
    for config in configs:
        # The configuration is a literal per branch, so the GIN index on vector is used.
        selects.append(
            f"""
            SELECT p.url, p.title, c.heading, p.lang, c.text, c.text_hash,
                   ts_rank_cd(c.vector, q.orq, 32)
                   + CASE WHEN c.vector @@ q.andq THEN 1 ELSE 0 END
                   + CASE WHEN to_tsvector('{config}'::regconfig, p.title) @@ q.andq THEN 0.5 ELSE 0 END
                   + CASE WHEN {prefer_sql} THEN 0.5 ELSE 0 END AS score
            FROM agent_search_chunk c
            JOIN agent_search_page p ON p.id = c.page_id,
                 (SELECT to_tsquery('{config}'::regconfig, %s) AS orq,
                         plainto_tsquery('{config}'::regconfig, %s) AS andq) q
            WHERE c.config = %s AND c.vector @@ q.orq {lang_sql}
            """
        )
        params += prefer_params + [or_query, query, config] + lang_params
    sql = " UNION ALL ".join(selects) + " ORDER BY 7 DESC LIMIT %s"
    params.append(n)
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        rows = cursor.fetchall()
    return [(r[0], r[1], r[2], r[3], r[4], r[5], float(r[6]) / 3.0) for r in rows]


def _search_simple(words, n, languages, prefer):
    words = [w for w in words if len(w) > 2] or words
    condition = Q()
    for word in words:
        condition |= Q(text__icontains=word) | Q(heading__icontains=word) | Q(page__title__icontains=word)
    qs = Chunk.objects.filter(condition).select_related("page")[:2000]
    rows = []
    for chunk in qs:
        page = chunk.page
        lang = primary_language(page.lang)
        if languages and lang not in languages:
            continue
        haystack = f"{page.title} {chunk.heading} {chunk.text}".lower()
        found = sum(1 for w in words if w in haystack)
        in_title = all(w in page.title.lower() for w in words)
        score = found / len(words) + (0.5 if in_title else 0) + (0.5 if lang in prefer else 0)
        rows.append((page.url, page.title, chunk.heading, page.lang, chunk.text, chunk.text_hash, score / 2.0))
    rows.sort(key=lambda r: -r[6])
    return rows[:n]
