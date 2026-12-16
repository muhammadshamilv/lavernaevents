"""Stop the same invitation going to the same guest twice at once.

A double-tap on Send or Retry, two tabs running a bulk send, or a reminder
run overlapping a manual send would otherwise each reserve quota and call
the provider. Two guards, both per guest + channel:

1. A short lock in Django's cache (cache.add is atomic). With REDIS_URL set
   it holds across every worker and server; without it (LocMemCache) only
   within one process.
2. A database check that works across processes even without Redis: a
   successful send to the same guest on the same channel in the last
   RECENT_SEND_SECONDS is refused. (Two processes checking at the very same
   instant can both pass it; the cache lock closes that gap once Redis is on.)
"""

import uuid
from contextlib import contextmanager
from datetime import timedelta

from django.core.cache import cache
from django.utils import timezone

LOCK_SECONDS = 90
RECENT_SEND_SECONDS = 60

SEND_IN_PROGRESS_MESSAGE = "This guest is already being sent this invitation. Please wait a moment."
RECENTLY_SENT_MESSAGE = "This guest was sent this a moment ago. Please wait a minute before sending again."


def lock_key(guest_id: int, channel: str) -> str:
    return f"send-lock:{guest_id}:{channel}"


@contextmanager
def guest_channel_lock(guest_id: int, channel: str, error_class):
    """Hold the lock for the body, or raise error_class(message,
    code="send_in_progress") if another send holds it. Only the owner
    releases it; a crashed holder's lock expires after LOCK_SECONDS."""

    key = lock_key(guest_id, channel)
    token = uuid.uuid4().hex

    if not cache.add(key, token, LOCK_SECONDS):
        raise error_class(SEND_IN_PROGRESS_MESSAGE, code="send_in_progress")

    try:
        yield
    finally:
        if cache.get(key) == token:
            cache.delete(key)


def recently_sent(guest_id: int, channel: str) -> bool:
    """True if this guest got a successful (or in-flight) send on this
    channel within RECENT_SEND_SECONDS."""

    from .models import NotificationLog

    return NotificationLog.objects.filter(
        guest_id=guest_id,
        channel=channel,
        status__in=[NotificationLog.Status.SENT, NotificationLog.Status.CALLING],
        created_at__gte=timezone.now() - timedelta(seconds=RECENT_SEND_SECONDS),
    ).exists()
