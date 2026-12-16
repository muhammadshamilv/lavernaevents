from django.core.management.base import BaseCommand, CommandError

from notifications.services import close_stale_voice_calls


class Command(BaseCommand):
    help = (
        "Mark old voice-call logs still CALLING as FAILED (voice calls are switched "
        "off, so no result will ever arrive for them). Idempotent; run once after deploy."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--older-than-minutes", type=int, default=120,
            help="Only calls placed at least this long ago (default 120).",
        )
        parser.add_argument("--dry-run", action="store_true", help="Count only; change nothing.")

    def handle(self, *args, **options):
        minutes = options["older_than_minutes"]

        if minutes < 1:
            raise CommandError("--older-than-minutes must be at least 1.")

        closed = close_stale_voice_calls(older_than_minutes=minutes, dry_run=options["dry_run"])
        suffix = " (dry run, nothing changed)" if options["dry_run"] else ""

        self.stdout.write(f"close_stale_voice_calls: {closed} call log(s) closed{suffix}")
