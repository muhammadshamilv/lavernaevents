"""How long face data is kept (Phase 4).

Face data (FaceEmbedding rows) for an event is deleted FACE_DATA_RETENTION_DAYS
days after the event date by ``manage.py purge_face_data``. From that day
on the event is "closed" for face search: its photos are no longer scanned
and the guest selfie search answers 410 face_search_closed, so purged data
is never rebuilt.

An event without a date (not possible today, Event.event_date is required)
is never closed, so nothing is deleted on a guess.
"""

from datetime import date, timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

DEFAULT_RETENTION_DAYS = 90


def retention_days() -> int:
    days = int(getattr(settings, "FACE_DATA_RETENTION_DAYS", DEFAULT_RETENTION_DAYS))
    return max(days, 0)


def retention_cutoff(days: int | None = None, today: date | None = None) -> date:
    """Events dated BEFORE this day are closed for face search."""

    days = retention_days() if days is None else max(int(days), 0)
    return (today or timezone.localdate()) - timedelta(days=days)


def face_search_closed(event, days: int | None = None, today: date | None = None) -> bool:
    event_date = getattr(event, "event_date", None)

    if event_date is None:
        return False

    return event_date < retention_cutoff(days, today)


def closed_event_q(prefix: str = "", days: int | None = None, today: date | None = None) -> Q:
    """Q() matching rows whose event is closed. prefix is the path to the
    event, e.g. "media__event__" for FaceEmbedding or "event__" for
    GalleryMedia."""

    return Q(**{f"{prefix}event_date__lt": retention_cutoff(days, today)})
