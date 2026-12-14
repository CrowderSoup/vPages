from django.core.management.base import BaseCommand

from apps.stats.counting import today
from apps.stats.rollup import rollup


class Command(BaseCommand):
    help = "Fold finished days of views into the daily stats tables. Runs on its own too; this is for by hand."

    def handle(self, *args, **options):
        folded = rollup(today())
        self.stdout.write(f"Folded {len(folded)} day(s): {', '.join(d.isoformat() for d in folded) or 'none'}")
