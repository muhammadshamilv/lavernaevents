"""Face scanning runs here (a Celery worker), never in the web process.

`request_scan()` (gallery/face_scan.py) enqueues `gallery.scan_pending_faces`
after an upload or a "scan again"; beat also runs it every few minutes as a
sweep, which is what recovers photos if the broker was down at upload time.
Photos are claimed one at a time with a short lease (a timestamp on the row,
see scan_media), so two workers never scan the same photo and no database
transaction stays open while a long video is scanned.
"""

import logging

from celery import shared_task
from django.core.cache import cache

from .face_scan import BATCH_SIZE, FaceSearchUnavailable, pending_queryset, scan_pending

logger = logging.getLogger(__name__)

RUN_LOCK_KEY = "gallery:scan_pending_faces:running"
# A crashed worker frees the lock by itself after this long.
RUN_LOCK_SECONDS = 30 * 60
MAX_BATCHES_PER_RUN = 200


@shared_task(name="gallery.scan_pending_faces")
def scan_pending_faces(_again: bool = False) -> dict:
    """Scan every waiting photo (plan permitting) in batches until none is left.

    Single flight: if another run holds the lock this one returns at once
    (that run keeps looking for new photos until the queue is empty).
    """

    if not cache.add(RUN_LOCK_KEY, "1", RUN_LOCK_SECONDS):
        return {"skipped": "already running"}

    attempted_total = 0

    try:
        for _ in range(MAX_BATCHES_PER_RUN):
            result = scan_pending(limit=BATCH_SIZE)
            attempted_total += result["attempted"]

            if result["attempted"] == 0:
                break
    except FaceSearchUnavailable:
        logger.info("Face scan skipped: face_recognition is not installed on this worker.")
        return {"skipped": "library missing"}
    finally:
        cache.delete(RUN_LOCK_KEY)

    # A photo uploaded just as the loop ended found the lock taken and
    # returned; look once more so it does not wait for the next sweep.
    if attempted_total and not _again and pending_queryset().exists():
        scan_pending_faces.delay(True)

    return {"attempted": attempted_total}
