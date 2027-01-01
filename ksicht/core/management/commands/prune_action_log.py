from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from ksicht.core.models.audit import ActionLog


class Command(BaseCommand):
    help = "Remove ActionLog records older than the given number of years."

    def add_arguments(self, parser):
        parser.add_argument(
            "--years",
            type=int,
            default=3,
            help="Delete records older than this many years (default: 3).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report how many records would be deleted without deleting them.",
        )

    def handle(self, *args, **options):
        years = options["years"]
        if years < 1:
            raise CommandError("--years must be at least 1.")

        cutoff = timezone.now() - timedelta(days=365 * years)
        qs = ActionLog.objects.filter(created_at__lt=cutoff)
        count = qs.count()

        if options["dry_run"]:
            self.stdout.write(
                f"Dry run: {count} ActionLog record(s) older than {years} year(s) would be deleted."
            )
            return

        deleted, _ = qs.delete()
        self.stdout.write(
            self.style.SUCCESS(
                f"Deleted {deleted} ActionLog record(s) older than {years} year(s)."
            )
        )
