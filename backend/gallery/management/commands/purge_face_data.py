from django.core.management.base import BaseCommand, CommandError

from gallery.models import FaceEmbedding
from gallery.retention import closed_event_q, retention_cutoff, retention_days

BATCH = 1000


class Command(BaseCommand):
    help = (
        "Delete face data (FaceEmbedding rows) of events whose date is more than "
        "FACE_DATA_RETENTION_DAYS days ago. Photos themselves are kept. Safe to run "
        "repeatedly or on a schedule: a second run finds nothing to delete."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            help="Retention in days after the event date (default: the FACE_DATA_RETENTION_DAYS setting).",
        )
        parser.add_argument("--dry-run", action="store_true", help="Only count what would be deleted.")

    def handle(self, *args, **options):
        days = options["days"]

        if days is not None and days < 0:
            raise CommandError("--days must be 0 or more.")

        if days is None:
            days = retention_days()

        cutoff = retention_cutoff(days)
        expired = FaceEmbedding.objects.filter(closed_event_q("media__event__", days=days))

        faces = expired.count()
        photos = expired.values("media_id").distinct().count()
        events = expired.values("media__event_id").distinct().count()

        summary = f"{faces} face record(s) in {photos} photo(s) of {events} event(s) dated before {cutoff.isoformat()}"

        if options["dry_run"]:
            self.stdout.write(f"Dry run: would delete {summary}.")
            return

        deleted = 0

        while True:
            ids = list(expired.order_by("pk").values_list("pk", flat=True)[:BATCH])

            if not ids:
                break

            count, _ = FaceEmbedding.objects.filter(pk__in=ids).delete()
            deleted += count

        self.stdout.write(self.style.SUCCESS(f"Deleted {summary}." if deleted else "Nothing to delete."))
