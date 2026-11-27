from django.core.management.base import BaseCommand, CommandError

from agent_search import crawl


class Command(BaseCommand):
    help = "Read the sitemaps and (re)index the pages that are due. Run it daily from cron."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, help="Fetch at most this many pages (default MAX_FETCH_PER_RUN)")
        parser.add_argument("--sitemap", action="append", help="Sitemap URL (default AGENT_SEARCH['SITEMAPS'])")
        parser.add_argument("--url", action="append", help="Index only this URL (repeatable); skips the sitemaps")
        parser.add_argument("--vectors", action="store_true", help="Only rebuild every search vector (PostgreSQL)")

    def handle(self, *args, **options):
        if options["vectors"]:
            crawl.update_vectors()
            self.stdout.write("search vectors rebuilt")
            return
        try:
            stats = crawl.run(
                limit=options["limit"],
                sitemaps=options["sitemap"],
                urls=options["url"],
                log_fn=lambda msg: self.stdout.write(msg) if options["verbosity"] > 1 else None,
            )
        except (RuntimeError, ValueError) as exc:
            raise CommandError(str(exc))
        self.stdout.write(str(stats))
        for message in stats.messages[:20]:
            self.stderr.write(message)
