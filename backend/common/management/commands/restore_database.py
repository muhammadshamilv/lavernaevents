from django.core.management.base import BaseCommand, CommandError

from common import backups


class Command(BaseCommand):
    help = (
        "Restore an encrypted backup into a database. Run it on a machine that has the "
        "PRIVATE key (never the web server). The target must be a different, EMPTY "
        "database unless --force / --i-am-recovering-the-live-database are given. "
        "Verifies the checksum before touching the target."
    )

    def add_arguments(self, parser):
        parser.add_argument("--target-db", required=True, help="Database to restore into (must already exist).")
        parser.add_argument("--key", default="", help="Backup to restore (default: the newest).")
        parser.add_argument("--list", action="store_true", help="List the backups and exit.")
        parser.add_argument("--force", action="store_true", help="Restore into a database that already has tables.")
        parser.add_argument("--i-am-recovering-the-live-database", action="store_true", dest="allow_live")

    def handle(self, *args, **options):
        cfg = backups.load_config()

        try:
            backups.validate_config(cfg, need_recipient=False)
            store = backups.open_store(cfg)

            if options["list"]:
                for key in store.keys():
                    if backups.parse_stamp(key):
                        self.stdout.write(key)
                return

            result = backups.restore_backup(
                options["key"], target_db=options["target_db"], cfg=cfg, store=store,
                allow_live=options["allow_live"], force=options["force"],
            )
        except backups.BackupError as error:
            raise CommandError(str(error)) from error

        self.stdout.write(f"restored {result['key']} into database {result['database']}")
