"""Find (and optionally delete) stored files that no database row refers to.

Files become orphans when a row is deleted by a path that does not clean up
(old code, a crash between save and commit, a manual delete in the admin).
They stay publicly reachable, so they should be swept now and then.

Safe by design:
* it only looks inside the folders that model file fields upload to
  (``upload_to`` of every FileField/ImageField), never the whole bucket, so a
  backup or anything else kept elsewhere is never touched;
* a file younger than ``min_age_hours`` is never an orphan (an upload may be
  between "file saved" and "row committed");
* it refuses to delete when the database refers to no file at all but the
  storage holds some (wrong database or wrong bucket);
* at most ``max_delete`` files are removed per run.

Everything goes through the storage API, so it works for local storage and
any S3-compatible bucket.
"""

import logging
from datetime import timedelta

from django.apps import apps
from django.db import models
from django.utils import timezone

logger = logging.getLogger(__name__)

DEFAULT_MIN_AGE_HOURS = 24
DEFAULT_MAX_DELETE = 500


class SweepRefused(Exception):
    """A safety check stopped the sweep from deleting anything."""


def _file_fields():
    return [
        field
        for model in apps.get_models()
        for field in model._meta.get_fields()
        if isinstance(field, models.FileField) and not field.many_to_many
    ]


def _static_prefix(upload_to) -> str | None:
    """"gallery/%Y/%m/" -> "gallery/". None when upload_to is a function."""

    if not isinstance(upload_to, str):
        return None

    return upload_to.split("%", 1)[0] if upload_to else ""


def referenced_names(fields=None) -> dict:
    """{storage: set of file names stored in the database}."""

    result: dict = {}

    for field in fields if fields is not None else _file_fields():
        names = result.setdefault(field.storage, set())
        queryset = field.model._default_manager.exclude(**{field.name: ""}).exclude(**{f"{field.name}__isnull": True})
        names.update(queryset.values_list(field.name, flat=True).iterator())

    return result


def sweep_roots(fields=None) -> dict:
    """{storage: sorted folder prefixes to look in}, nested ones merged."""

    roots: dict = {}

    for field in fields if fields is not None else _file_fields():
        prefix = _static_prefix(field.upload_to)

        if not prefix:
            # A function (unknown folder) or the storage root: not swept.
            continue

        roots.setdefault(field.storage, set()).add(prefix.rstrip("/"))

    merged = {}

    for storage, prefixes in roots.items():
        kept = []

        for prefix in sorted(prefixes, key=len):
            if not any(prefix == k or prefix.startswith(k + "/") for k in kept):
                kept.append(prefix)

        merged[storage] = kept

    return merged


def _walk(storage, folder):
    try:
        directories, files = storage.listdir(folder)
    except (FileNotFoundError, NotADirectoryError):
        return

    for name in files:
        yield f"{folder}/{name}" if folder else name

    for directory in directories:
        yield from _walk(storage, f"{folder}/{directory}" if folder else directory)


def find_orphans(*, min_age_hours: int = DEFAULT_MIN_AGE_HOURS, now=None) -> dict:
    """Scan; delete nothing. Returns {"scanned", "referenced", "orphans": [names...],
    "skipped_young"}. ``orphans`` carries (storage, name) pairs under "pairs"."""

    now = now or timezone.now()
    cutoff = now - timedelta(hours=min_age_hours)

    fields = _file_fields()
    referenced = referenced_names(fields)
    roots = sweep_roots(fields)

    scanned = 0
    young = 0
    pairs = []

    for storage, folders in roots.items():
        known = referenced.get(storage, set())

        for folder in folders:
            for name in _walk(storage, folder):
                scanned += 1

                if name in known:
                    continue

                try:
                    modified = storage.get_modified_time(name)
                except Exception:  # noqa: BLE001 - unknown age: leave it alone
                    young += 1
                    continue

                if timezone.is_naive(modified):
                    modified = timezone.make_aware(modified)

                if modified > cutoff:
                    young += 1
                    continue

                pairs.append((storage, name))

    return {
        "scanned": scanned,
        "referenced": sum(len(names) for names in referenced.values()),
        "skipped_young": young,
        "pairs": pairs,
        "orphans": sorted(name for _, name in pairs),
    }


def sweep(*, apply: bool = False, min_age_hours: int = DEFAULT_MIN_AGE_HOURS, max_delete: int = DEFAULT_MAX_DELETE) -> dict:
    """Dry run unless ``apply``. Returns find_orphans()'s summary plus
    "deleted" and "failed" counts."""

    found = find_orphans(min_age_hours=min_age_hours)
    found["deleted"] = 0
    found["failed"] = 0

    if not apply or not found["pairs"]:
        return found

    if found["referenced"] == 0:
        raise SweepRefused(
            "The database refers to no stored file at all, but the storage has files. "
            "This looks like the wrong database or bucket; nothing was deleted."
        )

    for storage, name in found["pairs"][:max_delete]:
        try:
            storage.delete(name)
            found["deleted"] += 1
        except Exception:  # noqa: BLE001 - keep going, report the count
            found["failed"] += 1
            logger.warning("Could not delete orphan file %s", name, exc_info=True)

    return found
