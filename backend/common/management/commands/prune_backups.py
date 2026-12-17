from django.core.management.base import BaseCommand, CommandError

from common import backups


class Command(BaseCommand):
    help = (
        "Delete backups outside the retention rule (BACKUP_KEEP_DAILY/WEEKLY/MONTHLY). "
        "Dry run unless --apply. Only touches files named laverna-<timestamp>.dump.gpg."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        cfg = backups.load_config()

        try:
            backups.validate_config(cfg, need_recipient=False)
            doomed = backups.prune(backups.open_store(cfg), cfg, dry_run=not options["apply"])
        except backups.BackupError as error:
            raise CommandError(str(error)) from error

        verb = "deleted" if options["apply"] else "would delete (dry run)"
        self.stdout.write(f"{verb} {len(doomed)} backup(s)")

        for key in doomed:
            self.stdout.write(f"  {key}")
