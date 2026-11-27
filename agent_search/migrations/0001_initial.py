import django.db.models.deletion
from django.db import migrations, models

import agent_search.models


def create_gin_index(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(
            "CREATE INDEX IF NOT EXISTS agent_search_chunk_vector_gin "
            "ON agent_search_chunk USING gin (vector)"
        )


def drop_gin_index(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("DROP INDEX IF EXISTS agent_search_chunk_vector_gin")


class Migration(migrations.Migration):
    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="Page",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("url", models.URLField(max_length=2000, unique=True)),
                ("title", models.CharField(blank=True, max_length=500)),
                ("description", models.TextField(blank=True)),
                ("lang", models.CharField(blank=True, db_index=True, max_length=16)),
                ("lastmod", models.DateTimeField(blank=True, help_text="lastmod from the sitemap", null=True)),
                ("seen_at", models.DateTimeField(blank=True, help_text="Last time the URL was in a sitemap", null=True)),
                ("fetched_at", models.DateTimeField(blank=True, db_index=True, null=True)),
                ("status", models.PositiveSmallIntegerField(default=0, help_text="HTTP status of the last fetch")),
                ("content_hash", models.CharField(blank=True, max_length=64)),
                ("indexed", models.BooleanField(default=False, help_text="Has searchable passages")),
                ("skipped", models.CharField(blank=True, help_text="Why it is not indexed", max_length=200)),
            ],
            options={"ordering": ["url"]},
        ),
        migrations.CreateModel(
            name="Chunk",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("position", models.PositiveIntegerField()),
                ("heading", models.CharField(blank=True, max_length=500)),
                ("text", models.TextField()),
                ("text_hash", models.CharField(db_index=True, max_length=32)),
                ("config", models.CharField(default="simple", help_text="PostgreSQL text search configuration", max_length=32)),
                ("vector", agent_search.models.TSVectorField(blank=True, null=True)),
                (
                    "page",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, related_name="chunks", to="agent_search.page"
                    ),
                ),
            ],
            options={
                "ordering": ["page_id", "position"],
                "indexes": [models.Index(fields=["config"], name="agent_search_chunk_config")],
            },
        ),
        migrations.RunPython(create_gin_index, drop_gin_index),
    ]
