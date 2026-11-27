from django.core.management.base import BaseCommand

from agent_search import conf, search, views
from agent_search.models import Page


class Command(BaseCommand):
    help = "Search the index from the shell and print what the endpoint would answer."

    def add_arguments(self, parser):
        parser.add_argument("query")
        parser.add_argument("--limit", type=int, default=5)
        parser.add_argument("--lang", action="append")

    def handle(self, *args, **options):
        results = search.search(options["query"], limit=options["limit"], languages=options["lang"])
        endpoint = (conf.get("BASE_URL") or "") + "/.well-known/search"
        self.stdout.write(views.render_markdown(options["query"], results, endpoint))
        self.stdout.write(
            f"[index: {Page.objects.filter(indexed=True).count()} pages indexed, {Page.objects.count()} URLs]"
        )
