from django.core.management.base import BaseCommand, CommandError

from payments.services import PaymentError, reconcile_recent_orders


class Command(BaseCommand):
    help = (
        "Re-check recent unfinished Razorpay orders: settle the ones Razorpay "
        "says are paid, close unpaid ones older than 24 hours. Idempotent and "
        "safe to run every few minutes; prints nothing when nothing changed "
        "(use -v 2 for a summary every time)."
    )

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=7, help="How far back to look (default 7).")
        parser.add_argument("--limit", type=int, default=200, help="Most orders to check per run (default 200).")
        parser.add_argument("--dry-run", action="store_true", help="Report only; change nothing.")

    def handle(self, *args, **options):
        if options["days"] < 1 or options["limit"] < 1:
            raise CommandError("--days and --limit must be at least 1.")

        try:
            counts = reconcile_recent_orders(
                days=options["days"], limit=options["limit"], dry_run=options["dry_run"]
            )
        except PaymentError as error:
            raise CommandError(f"Payments are not configured: {error.code}") from error

        summary = (
            f"checked {counts['checked']}, settled {counts['settled']}, closed {counts['closed']}, "
            f"pending {counts['pending']}, errors {counts['errors']}"
            + (" (dry run, nothing changed)" if options["dry_run"] else "")
        )

        if counts["errors"]:
            self.stderr.write(f"reconcile_payments: {summary}")
        elif counts["settled"] or counts["closed"] or options["verbosity"] >= 2 or options["dry_run"]:
            self.stdout.write(f"reconcile_payments: {summary}")
