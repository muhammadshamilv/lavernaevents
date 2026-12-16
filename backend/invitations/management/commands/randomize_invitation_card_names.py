"""Give EXISTING invitation card files unguessable names.

New cards already get random names (invitations.services.card_filename).
Cards rendered before that are called invitation_<pk>.jpg, so anyone can
walk the numbers. This copies each one to a random name, points the database
at the copy, then deletes the old file. Safe to run more than once.

    python manage.py randomize_invitation_card_names               # dry run (default)
    python manage.py randomize_invitation_card_names --apply       # do it
    python manage.py randomize_invitation_card_names --apply --keep-old

Back up the database first. Uses the storage API only, so it works with local
storage and any S3-compatible bucket. Direct image links in emails that were
already sent stop working once the old files are deleted (the attachment and
the response page keep working).
"""

import os
import re
import uuid

from django.core.management.base import BaseCommand

from invitations.models import Invitation

_ALREADY_RANDOM = re.compile(r"^[0-9a-f]{32}$")
_FIELDS = ("image_file", "pdf_file")


class Command(BaseCommand):
    help = "Rename invitation card files to random, unguessable names (dry run unless --apply)."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Make the changes. Without it nothing changes.")
        parser.add_argument("--dry-run", action="store_true", help="Show what would change (the default).")
        parser.add_argument("--keep-old", action="store_true", help="Do not delete the old files after copying.")

    def handle(self, *args, **options):
        apply = options["apply"] and not options["dry_run"]
        keep_old = options["keep_old"]
        changed = skipped = failed = 0

        for invitation in Invitation.objects.all().iterator():
            for field_name in _FIELDS:
                field = getattr(invitation, field_name)

                if not field or not field.name:
                    continue

                old_name = field.name
                directory, base = os.path.split(old_name)
                stem, extension = os.path.splitext(base)

                if _ALREADY_RANDOM.match(stem):
                    skipped += 1
                    continue

                new_name = f"{directory}/{uuid.uuid4().hex}{extension.lower()}".lstrip("/")

                if not apply:
                    self.stdout.write(f"[dry run] invitation {invitation.pk} {field_name}: {old_name} -> {new_name}")
                    changed += 1
                    continue

                try:
                    storage = field.storage

                    with storage.open(old_name, "rb") as source:
                        saved_name = storage.save(new_name, source)

                    # update() leaves updated_at alone, so cards are not re-rendered.
                    Invitation.objects.filter(pk=invitation.pk).update(**{field_name: saved_name})

                    if not keep_old:
                        storage.delete(old_name)

                    changed += 1
                    self.stdout.write(f"invitation {invitation.pk} {field_name}: renamed")
                except Exception as error:  # keep going; report at the end
                    failed += 1
                    self.stderr.write(f"invitation {invitation.pk} {field_name}: FAILED ({error})")

        verb = "renamed" if apply else "would rename"
        self.stdout.write(self.style.SUCCESS(f"Done: {verb} {changed}, already random {skipped}, failed {failed}."))
