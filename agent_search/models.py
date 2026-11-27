from django.db import models


class TSVectorField(models.Field):
    """A PostgreSQL ``tsvector`` column (plain text elsewhere, unused there).

    Defined here instead of using django.contrib.postgres so the app also installs and
    migrates on SQLite, where search falls back to a simple substring match.
    """

    description = "Text search vector"

    def db_type(self, connection):
        return "tsvector" if connection.vendor == "postgresql" else "text"


class Page(models.Model):
    url = models.URLField(max_length=2000, unique=True)
    title = models.CharField(max_length=500, blank=True)
    description = models.TextField(blank=True)
    lang = models.CharField(max_length=16, blank=True, db_index=True)
    lastmod = models.DateTimeField(null=True, blank=True, help_text="lastmod from the sitemap")
    seen_at = models.DateTimeField(null=True, blank=True, help_text="Last time the URL was in a sitemap")
    fetched_at = models.DateTimeField(null=True, blank=True, db_index=True)
    status = models.PositiveSmallIntegerField(default=0, help_text="HTTP status of the last fetch")
    content_hash = models.CharField(max_length=64, blank=True)
    indexed = models.BooleanField(default=False, help_text="Has searchable passages")
    skipped = models.CharField(max_length=200, blank=True, help_text="Why it is not indexed")

    class Meta:
        ordering = ["url"]

    def __str__(self):
        return self.url


class Chunk(models.Model):
    page = models.ForeignKey(Page, on_delete=models.CASCADE, related_name="chunks")
    position = models.PositiveIntegerField()
    heading = models.CharField(max_length=500, blank=True)
    text = models.TextField()
    text_hash = models.CharField(max_length=32, db_index=True)
    config = models.CharField(max_length=32, default="simple", help_text="PostgreSQL text search configuration")
    vector = TSVectorField(null=True, blank=True)

    class Meta:
        ordering = ["page_id", "position"]
        indexes = [models.Index(fields=["config"], name="agent_search_chunk_config")]

    def __str__(self):
        return f"{self.page.url} #{self.position}"
