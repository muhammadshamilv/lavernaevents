from django.core.management.base import BaseCommand, CommandError

from common import backups


class Command(BaseCommand):
    help = (
        "Encrypted PostgreSQL backup: pg_dump piped into gpg (public key only on this "
        "server), uploaded to the private backup bucket (BACKUP_S3_*) or BACKUP_LOCAL_DIR, "
        "then old backups are pruned (BACKUP_KEEP_*). Pings BACKUP_PING_URL on success. "
        "Run daily from the systemd timer."
    )

    def add_arguments(self, parser):
        parser.add_argument("--no-prune", action="store_true", help="Do not delete old backups afterwards.")

    def handle(self, *args, **options):
        cfg = backups.load_config()

        try:
            result = backups.create_backup(cfg)
        except backups.BackupError as error:
            raise CommandError(f"backup failed: {error}") from error

        self.stdout.write(f"backup ok: {result['key']} ({result['bytes']} bytes, sha256 {result['sha256'][:12]}...)")

        if not options["no_prune"]:
            try:
                deleted = backups.prune(backups.open_store(cfg), cfg)
            except backups.BackupError as error:
                # The new backup is safe; report the prune problem loudly but do not hide success.
                raise CommandError(f"backup saved, but pruning failed: {error}") from error

            self.stdout.write(f"pruned {len(deleted)} old backup(s)")

        if backups.ping_success(cfg.ping_url):
            self.stdout.write("monitor pinged")
