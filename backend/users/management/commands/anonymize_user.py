from django.core.management.base import BaseCommand, CommandError

from users.anonymize import AnonymizeError, anonymize_user
from users.models import User


class Command(BaseCommand):
    help = (
        "Erase a user's personal data and content (DPDP erasure). Payment, "
        "top-up and subscription records are kept. Dry run unless --apply."
    )

    def add_arguments(self, parser):
        parser.add_argument("user_id", type=int)
        parser.add_argument("--apply", action="store_true", help="Really erase (default: report only).")
        parser.add_argument(
            "--ack-paid-subscription",
            action="store_true",
            help="Allow erasing an account with an active paid plan (closed locally, no refund).",
        )

    def handle(self, *args, **options):
        user = User.objects.filter(pk=options["user_id"]).first()

        if user is None:
            raise CommandError("No such user.")

        try:
            summary = anonymize_user(
                user,
                acknowledge_paid_subscription=options["ack_paid_subscription"],
                dry_run=not options["apply"],
            )
        except AnonymizeError as exc:
            raise CommandError(f"{exc.code}: {exc.message}")

        if summary.get("already_anonymized"):
            self.stdout.write("Already anonymized; nothing to do.")
            return

        prefix = "Erased" if options["apply"] else "Dry run, would erase"
        details = ", ".join(f"{k}={v}" for k, v in summary.items() if k != "already_anonymized")
        self.stdout.write(f"{prefix} user {user.pk}: {details}")

        if not options["apply"]:
            self.stdout.write("Nothing was changed. Run again with --apply.")
