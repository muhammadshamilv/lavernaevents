"""Finds the faces in uploaded gallery photos, once, in the background.

A guest's selfie (qr_codes/services.py) is compared against the face data
stored here, so a photo only becomes findable after it has been scanned.

How scanning is started
-----------------------
- Automatically after a photo is uploaded (``start_background_scan``),
  when the organizer's plan includes QR codes / face search.
- By the organizer from the gallery page ("Scan again").
- By ``python manage.py scan_faces`` - for backfilling old photos or for a
  scheduled job. This is the dependable path: it does not depend on a web
  process staying alive.

Photos waiting to be scanned simply have ``face_scan_status = PENDING``;
that column is the queue, so nothing is lost if the server restarts - the
next trigger picks the waiting photos up again.

Every function that reads or writes models imports them lazily so this
module can be imported without Django being fully set up.
"""

import importlib.util
import json
import logging
import os
import tempfile
import threading
import time
from datetime import timedelta

from decouple import config
from django.db import connections, transaction
from django.db.models import Q
from django.utils import timezone

from .retention import closed_event_q, face_search_closed

logger = logging.getLogger(__name__)

# Photos are shrunk before detection: a 12 MP phone photo is far more than
# the detector needs, and a smaller copy is much quicker and lighter. 2000 px
# (up from 1600) keeps the faces in a wide group shot big enough to be found.
# Lower it with FACE_SCAN_MAX_EDGE if the server runs out of memory.
SCAN_MAX_EDGE = config("FACE_SCAN_MAX_EDGE", default=2000, cast=int)
MAX_SCAN_PIXELS = 60_000_000

# Faces smaller than this (in the shrunk image) are background specks;
# their encodings are unreliable and cause wrong matches.
MIN_FACE_PX = 36
MAX_FACES_PER_PHOTO = 50

# --- Videos -------------------------------------------------------------
# A video is scanned by looking at still frames taken every few seconds
# (people stay in view for longer than that), never every frame.
VIDEO_FRAME_STEP_SECONDS = 2.0
MAX_VIDEO_FRAMES = 45
VIDEO_FRAME_MAX_EDGE = 1280
MAX_VIDEO_SCAN_SECONDS = 150

# The same person in neighbouring frames is stored once, not 40 times.
VIDEO_DUPLICATE_DISTANCE = 0.3

BATCH_SIZE = 20

# After a failed import, do not retry on every status poll.
_UNAVAILABLE_RETRY_SECONDS = 300


class FaceSearchUnavailable(Exception):
    """The face_recognition library (dlib) is not installed on this server."""


_library = None
_unavailable_until = 0.0


def _load_library():
    global _library, _unavailable_until

    if _library is not None:
        return _library

    if time.monotonic() < _unavailable_until:
        raise FaceSearchUnavailable("face_recognition is not installed.")

    try:
        import face_recognition
    except (ImportError, SystemExit):
        # face_recognition calls quit() when its model package is missing,
        # which raises SystemExit rather than ImportError.
        _unavailable_until = time.monotonic() + _UNAVAILABLE_RETRY_SECONDS
        raise FaceSearchUnavailable("face_recognition is not installed.")

    _library = face_recognition
    return _library


def face_search_available() -> bool:
    """Imports the library for real. For workers that are about to use it
    (the scan command); status pages use face_library_installed()."""

    try:
        _load_library()
        return True
    except FaceSearchUnavailable:
        return False


def _installed(module_name: str) -> bool:
    """True when the module can be found, WITHOUT importing it."""

    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError):
        return False


# face_recognition needs its model package and dlib; without the models it
# calls quit() on import.
FACE_LIBRARY_MODULES = ("face_recognition", "face_recognition_models", "dlib")


def face_library_installed() -> bool:
    """Whether face search is installed on this server, checked without
    importing it: importing loads dlib and its models (about 125 MB) into the
    web worker that answers the status page (load test B8). A broken install
    still fails where faces are really processed (the scan marks the photo
    FAILED, a selfie answers "temporarily unavailable")."""

    return all(_installed(name) for name in FACE_LIBRARY_MODULES)


def video_scan_available() -> bool:
    """Videos can be scanned when OpenCV (which reads video files) is
    installed. Without it videos are simply left alone - photos still work.
    Checked without importing cv2, so uploads and status pages do not load
    it; the scan imports it when it reads a video."""

    return _installed("cv2")


def scannable_media_types() -> list[str]:
    """The kinds of gallery media this server can look for faces in."""

    from .models import GalleryMedia

    types = [GalleryMedia.MediaType.IMAGE]

    if video_scan_available():
        types.append(GalleryMedia.MediaType.VIDEO)

    return types


def organizer_has_face_search(organizer) -> bool:
    """Face search is part of the QR-code feature of the plan."""

    from memberships.utils import get_effective_plan

    plan = get_effective_plan(organizer)

    return bool(plan and plan.qr_code_enabled)


# ---------------------------------------------------------------------
# Scanning one photo
# ---------------------------------------------------------------------

def _load_image_array(media):
    """The stored photo as an upright RGB array, at most SCAN_MAX_EDGE px."""

    import numpy as np
    from PIL import Image, ImageOps

    media.file.open("rb")

    try:
        image = Image.open(media.file)

        if image.width * image.height > MAX_SCAN_PIXELS:
            raise ValueError("image has too many pixels")

        # Phones store portraits sideways plus a rotate flag; the detector
        # ignores the flag, so rotate first or no face is found.
        image = ImageOps.exif_transpose(image).convert("RGB")
        image.thumbnail((SCAN_MAX_EDGE, SCAN_MAX_EDGE))

        return np.array(image)
    finally:
        media.file.close()


def _encode_faces(library, image_array) -> list[list[float]]:
    """One 128-number encoding per usable face (largest first)."""

    # Each location is (top, right, bottom, left).
    locations = [
        box
        for box in library.face_locations(image_array)
        if min(box[2] - box[0], box[1] - box[3]) >= MIN_FACE_PX
    ]

    locations.sort(key=lambda box: (box[2] - box[0]) * (box[1] - box[3]), reverse=True)
    locations = locations[:MAX_FACES_PER_PHOTO]

    if not locations:
        return []

    # Same settings as the selfie in qr_codes/services.py - both sides of a
    # comparison must be encoded the same way.
    return [[float(value) for value in encoding] for encoding in library.face_encodings(image_array, locations)]


def _copy_to_temp_file(media) -> str:
    """A video must sit in a real file for OpenCV to read it. Returns the
    path; the caller deletes it."""

    suffix = os.path.splitext(media.file.name or "")[1] or ".mp4"
    handle = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)

    try:
        media.file.open("rb")

        try:
            for chunk in iter(lambda: media.file.read(1024 * 1024), b""):
                handle.write(chunk)
        finally:
            media.file.close()
    except Exception:
        handle.close()
        os.unlink(handle.name)
        raise

    handle.close()
    return handle.name


def _video_frames(path: str):
    """Still frames (RGB arrays) taken every few seconds, at most
    MAX_VIDEO_FRAMES of them, spread over the whole video."""

    import cv2

    capture = cv2.VideoCapture(path)

    try:
        if not capture.isOpened():
            raise ValueError("the video could not be opened")

        fps = capture.get(cv2.CAP_PROP_FPS) or 0
        total = capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0
        fps = fps if fps and fps > 0 else 25.0
        duration = total / fps if total and total > 0 else 0

        # Long videos are sampled more thinly so the whole video is covered.
        step_seconds = max(VIDEO_FRAME_STEP_SECONDS, duration / MAX_VIDEO_FRAMES)
        step_frames = max(1, int(round(step_seconds * fps)))

        index = 0
        taken = 0

        while taken < MAX_VIDEO_FRAMES:
            if not capture.grab():
                break

            if index % step_frames == 0:
                ok, frame = capture.retrieve()

                if ok and frame is not None:
                    height, width = frame.shape[:2]
                    scale = min(1.0, VIDEO_FRAME_MAX_EDGE / max(height, width))

                    if scale < 1.0:
                        frame = cv2.resize(
                            frame,
                            (max(1, int(width * scale)), max(1, int(height * scale))),
                            interpolation=cv2.INTER_AREA,
                        )

                    yield cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    taken += 1

            index += 1
    finally:
        capture.release()


def _encode_video(library, media) -> list[list[float]]:
    """Faces seen in a video, each person once per stretch of video."""

    import numpy as np

    path = _copy_to_temp_file(media)
    kept: list[list[float]] = []
    started = time.monotonic()

    try:
        for frame in _video_frames(path):
            for encoding in _encode_faces(library, frame):
                if kept:
                    distances = np.linalg.norm(np.asarray(kept) - np.asarray(encoding), axis=1)

                    if distances.min() < VIDEO_DUPLICATE_DISTANCE:
                        continue

                kept.append(encoding)

            if time.monotonic() - started > MAX_VIDEO_SCAN_SECONDS:
                logger.info("Video %s: scan stopped early after %s s.", getattr(media, "pk", "?"), MAX_VIDEO_SCAN_SECONDS)
                break
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass

    return kept[: MAX_FACES_PER_PHOTO * 4]


def _scan_one(library, media) -> tuple[str, list[list[float]]]:
    """(status, encodings). A photo or video that cannot be read is FAILED,
    never an exception: one bad file must not stop the rest of the batch."""

    from .models import GalleryMedia

    try:
        if getattr(media, "media_type", GalleryMedia.MediaType.IMAGE) == GalleryMedia.MediaType.VIDEO:
            return GalleryMedia.FaceScanStatus.PROCESSED, _encode_video(library, media)

        return GalleryMedia.FaceScanStatus.PROCESSED, _encode_faces(library, _load_image_array(media))
    except Exception:
        logger.warning("Face scan failed for gallery media %s.", getattr(media, "pk", "?"), exc_info=True)
        return GalleryMedia.FaceScanStatus.FAILED, []


# How long a worker owns a photo it is scanning. Longer than the slowest scan
# (a video is capped at MAX_VIDEO_SCAN_SECONDS plus copying it), so a healthy
# scan never loses its claim; a crashed worker's photo is retried after this.
SCAN_LEASE_SECONDS = config("FACE_SCAN_LEASE_SECONDS", default=600, cast=int)


def _claim(media_id: int):
    """Take the lease on one waiting photo. Returns (media, lease_until), or
    (None, None) if there is nothing to do or another worker holds it.

    One short UPDATE; the row is not kept locked afterwards."""

    from .models import GalleryMedia

    now = timezone.now()
    lease_until = now + timedelta(seconds=SCAN_LEASE_SECONDS)

    claimed = (
        GalleryMedia.objects.filter(
            Q(face_scan_lease_until__isnull=True) | Q(face_scan_lease_until__lt=now),
            pk=media_id,
            media_type__in=scannable_media_types(),
            face_scan_status=GalleryMedia.FaceScanStatus.PENDING,
        )
        # Past the face-data retention window: never rebuild purged data.
        .exclude(closed_event_q("event__"))
        .update(face_scan_lease_until=lease_until)
    )

    if not claimed:
        return None, None

    return GalleryMedia.objects.filter(pk=media_id).first(), lease_until


def scan_media(media_id: int) -> str | None:
    """Scan one waiting photo. Returns the new status, or None when there
    was nothing to do (already scanned, deleted, a video this server cannot
    read, or another worker holds its lease).

    Three short steps and no long transaction: claim (one UPDATE setting a
    lease), scan (no database lock at all - a video can take minutes), then
    save (one short transaction that only succeeds if the photo is still
    PENDING and still holds OUR lease). If the lease was lost - the photo was
    deleted, its event closed, or the scan outlived the lease and another
    worker took over - the result is discarded rather than written twice.
    Raises FaceSearchUnavailable - without touching the photo - when the
    library is missing.
    """

    from .models import FaceEmbedding, GalleryMedia

    library = _load_library()

    media, lease_until = _claim(media_id)

    if media is None:
        return None

    try:
        status, encodings = _scan_one(library, media)
    except BaseException:
        # Let go at once so the next run does not wait out the lease.
        GalleryMedia.objects.filter(pk=media_id, face_scan_lease_until=lease_until).update(
            face_scan_lease_until=None
        )
        raise

    with transaction.atomic():
        saved = (
            GalleryMedia.objects.filter(
                pk=media_id,
                face_scan_status=GalleryMedia.FaceScanStatus.PENDING,
                face_scan_lease_until=lease_until,
            )
            .exclude(closed_event_q("event__"))
            .update(face_scan_status=status, face_scan_lease_until=None, updated_at=timezone.now())
        )

        if not saved:
            logger.info("Face scan result for media %s discarded: its lease was lost.", media_id)
            return None

        # Replace, never append: scanning the same photo twice must not
        # leave duplicate faces.
        FaceEmbedding.objects.filter(media_id=media_id).delete()
        FaceEmbedding.objects.bulk_create(
            [FaceEmbedding(media_id=media_id, encoding_json=json.dumps(encoding)) for encoding in encodings]
        )

    return status


# ---------------------------------------------------------------------
# Queue
# ---------------------------------------------------------------------

def pending_queryset(event_id: int | None = None, respect_plan: bool = True):
    """Photos (and videos, when supported) waiting to be scanned. With
    respect_plan (the default) only photos of organizers whose plan includes face search are returned, so
    a free-plan gallery does not use up server time."""

    from django.contrib.auth import get_user_model

    from .models import GalleryMedia

    queryset = GalleryMedia.objects.filter(
        media_type__in=scannable_media_types(),
        face_scan_status=GalleryMedia.FaceScanStatus.PENDING,
    ).exclude(closed_event_q("event__"))

    if event_id is not None:
        queryset = queryset.filter(event_id=event_id)

    if respect_plan:
        organizer_ids = set(queryset.values_list("event__organizer_id", flat=True).distinct())
        allowed = [
            user.pk
            for user in get_user_model().objects.filter(pk__in=organizer_ids)
            if organizer_has_face_search(user)
        ]
        queryset = queryset.filter(event__organizer_id__in=allowed)

    return queryset


def scan_pending(limit: int | None = BATCH_SIZE, event_id: int | None = None, respect_plan: bool = True) -> dict:
    """Scan up to `limit` waiting photos (None = all). Returns counts."""

    from .models import GalleryMedia

    ids = pending_queryset(event_id, respect_plan).order_by("id").values_list("id", flat=True)
    ids = list(ids if limit is None else ids[:limit])

    counts = {"attempted": 0, "processed": 0, "failed": 0}

    for media_id in ids:
        status = scan_media(media_id)

        if status is None:
            continue

        counts["attempted"] += 1

        if status == GalleryMedia.FaceScanStatus.FAILED:
            counts["failed"] += 1
        else:
            counts["processed"] += 1

    return counts


def retry_failed(event_id: int | None = None) -> int:
    """Put photos that failed back in the queue. Returns how many."""

    from .models import GalleryMedia

    queryset = GalleryMedia.objects.filter(
        media_type__in=scannable_media_types(),
        face_scan_status=GalleryMedia.FaceScanStatus.FAILED,
    )

    if event_id is not None:
        queryset = queryset.filter(event_id=event_id)

    return queryset.update(face_scan_status=GalleryMedia.FaceScanStatus.PENDING)


# ---------------------------------------------------------------------
# Background runner
# ---------------------------------------------------------------------

_runner_lock = threading.Lock()


def background_scan_enabled() -> bool:
    return config("FACE_SCAN_BACKGROUND", default=True, cast=bool)


def celery_scan_enabled() -> bool:
    """True when a real Celery broker is configured (FACE_SCAN_IN_CELERY):
    the web process then only enqueues and a worker does the scanning."""

    from django.conf import settings

    return bool(getattr(settings, "FACE_SCAN_IN_CELERY", False))


def request_scan() -> bool:
    """Ask for waiting photos to be scanned. The ONLY call web code makes.

    * With a Celery broker: enqueue `gallery.scan_pending_faces` and return.
      If the broker is down the request still succeeds; the scheduled sweep
      (beat) picks the photos up later. No scanning ever runs in the web
      process in this mode.
    * Without one (single-process hosts, local development): the old
      background thread, so a small deployment still works.

    Returns True when a scan was queued or started.
    """

    if not background_scan_enabled():
        return False

    if celery_scan_enabled():
        try:
            from .tasks import scan_pending_faces

            scan_pending_faces.delay()
            return True
        except Exception:
            logger.warning(
                "Could not queue the face scan; the scheduled sweep will pick the photos up.",
                exc_info=True,
            )
            return False

    return start_background_scan()


def start_background_scan() -> bool:
    """Scan waiting photos in a background thread of this web process
    (the fallback of request_scan() when no Celery broker is configured).

    Only one such thread runs per process; asking again while it is busy
    does nothing, because the running thread keeps looking for newly
    waiting photos until none are left. Returns True if a thread started.
    """

    if not background_scan_enabled():
        return False

    if not _runner_lock.acquire(blocking=False):
        return False

    try:
        threading.Thread(target=_run_background, name="face-scan", daemon=True).start()
    except Exception:
        _runner_lock.release()
        raise

    return True


def _run_background() -> None:
    attempted_total = 0

    try:
        try:
            while True:
                result = scan_pending(limit=BATCH_SIZE)
                attempted_total += result["attempted"]

                if result["attempted"] == 0:
                    break
        except FaceSearchUnavailable:
            logger.info("Face scan skipped: face_recognition is not installed.")
        except Exception:
            logger.exception("Background face scan stopped unexpectedly.")
        finally:
            _runner_lock.release()

        # A photo uploaded just as the loop above ended would otherwise wait
        # for the next trigger.
        if attempted_total:
            try:
                if pending_queryset().exists():
                    start_background_scan()
            except Exception:
                logger.exception("Could not check for newly uploaded photos.")
    finally:
        connections.close_all()


# ---------------------------------------------------------------------
# Status for the organizer
# ---------------------------------------------------------------------

def get_face_scan_summary(event) -> dict:
    from django.db.models import Count, Q

    from .models import FaceEmbedding, GalleryMedia

    status = GalleryMedia.FaceScanStatus

    counts = event.gallery_media.filter(media_type__in=scannable_media_types()).aggregate(
        total=Count("id"),
        pending=Count("id", filter=Q(face_scan_status=status.PENDING)),
        processed=Count("id", filter=Q(face_scan_status=status.PROCESSED)),
        failed=Count("id", filter=Q(face_scan_status=status.FAILED)),
    )

    return {
        **counts,
        "faces_found": FaceEmbedding.objects.filter(media__event=event).count(),
        "available": face_library_installed(),
        "videos_supported": video_scan_available(),
        "plan_enabled": organizer_has_face_search(event.organizer),
        # Past the face-data retention window: no scanning, no selfie search.
        "retention_closed": face_search_closed(event),
    }