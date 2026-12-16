"""Remove stored files that belong to rows about to be deleted.

Database cascades delete the rows but never the files, which would stay
publicly reachable. Collect the names BEFORE deleting, then call
delete_files_on_commit inside the same transaction: nothing is removed if the
delete rolls back. Everything goes through each field's storage, so it works
with local storage and any S3-compatible bucket.
"""

import logging

from django.db import transaction

logger = logging.getLogger(__name__)


def stored_files(queryset, *field_names) -> list:
    """(storage, name) for every non-empty file field of the queryset's rows."""

    fields = [queryset.model._meta.get_field(name) for name in field_names]

    return [
        (field.storage, name)
        for row in queryset.values_list(*field_names)
        for field, name in zip(fields, row)
        if name
    ]


def event_files(events) -> list:
    """Cover images, gallery files and invitation cards of an Event queryset."""

    from gallery.models import GalleryMedia
    from invitations.models import Invitation

    return (
        stored_files(events, "cover_image")
        + stored_files(GalleryMedia.objects.filter(event__in=events), "file", "thumbnail")
        + stored_files(Invitation.objects.filter(event__in=events), "image_file", "pdf_file")
    )


def delete_files_on_commit(files: list) -> None:
    def _delete():
        for storage, name in files:
            try:
                storage.delete(name)
            except Exception:  # noqa: BLE001 - a storage error must not fail the request
                logger.warning("Could not delete stored file %s", name, exc_info=True)

    transaction.on_commit(_delete)
