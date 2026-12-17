from django.core.management.base import BaseCommand, CommandError

from common.orphans import DEFAULT_MAX_DELETE, DEFAULT_MIN_AGE_HOURS, SweepRefused, sweep


class Command(BaseCommand):
    help = (
        "List stored files (photos, covers, invitation cards...) that no database row "
        "refers to. DRY RUN unless --apply is given. Only looks in the folders model "
        "fields upload to, skips files younger than --min-age-hours, and deletes at "
        "most --max-delete per run. Safe to run repeatedly."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Actually delete the orphans (default: report only).")
        parser.add_argument("--min-age-hours", type=int, default=DEFAULT_MIN_AGE_HOURS)
        parser.add_argument("--max-delete", type=int, default=DEFAULT_MAX_DELETE)

    def handle(self, *args, **options):
        if options["min_age_hours"] < 1 or options["max_delete"] < 1:
            raise CommandError("--min-age-hours and --max-delete must be at least 1.")

        try:
            result = sweep(
                apply=options["apply"],
                min_age_hours=options["min_age_hours"],
                max_delete=options["max_delete"],
            )
        except SweepRefused as error:
            raise CommandError(str(error)) from error

        orphans = result["orphans"]
        mode = "applied" if options["apply"] else "dry run, nothing deleted"

        self.stdout.write(
            f"sweep_orphan_files ({mode}): scanned {result['scanned']} file(s), "
            f"{result['referenced']} referenced in the database, {len(orphans)} orphan(s), "
            f"{result['skipped_young']} too new to judge"
            + (f", deleted {result['deleted']}, failed {result['failed']}" if options["apply"] else "")
        )

        for name in orphans[:20]:
            self.stdout.write(f"  {name}")

        if len(orphans) > 20:
            self.stdout.write(f"  ... and {len(orphans) - 20} more")

        if not options["apply"] and orphans:
            self.stdout.write("Run again with --apply to delete them.")
