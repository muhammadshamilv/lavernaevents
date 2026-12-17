"""Liveness and readiness endpoints (no authentication, no secrets in answers)."""

import logging
import threading
import time

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.http import JsonResponse

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_remembered = {"until": 0.0, "payload": None, "status": 200}


def health_check(request):
    """Liveness: the process is up and can answer. Touches nothing else."""

    return JsonResponse({"status": "ok"})


def _check_database() -> bool:
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()
    return True


def _check_cache() -> bool:
    cache.set("health:ping", "1", 10)
    return cache.get("health:ping") == "1"


def _check_broker() -> bool:
    from config.celery import app

    with app.connection_for_read() as conn:
        conn.ensure_connection(max_retries=1, interval_start=0, timeout=2)
    return True


def _check_storage() -> bool:
    from django.core.files.storage import default_storage

    default_storage.exists("health-check-probe")
    return True


def _run(name, check) -> str:
    try:
        return "ok" if check() else "fail"
    except Exception:  # noqa: BLE001 - report only the component, never the error text
        logger.warning("Readiness check %s failed.", name, exc_info=True)
        return "fail"


def readiness_report() -> tuple[dict, int]:
    checks = {"database": _run("database", _check_database), "cache": _run("cache", _check_cache)}

    # The broker only matters when something is queued through it.
    if getattr(settings, "FACE_SCAN_IN_CELERY", False):
        checks["broker"] = _run("broker", _check_broker)

    if getattr(settings, "HEALTH_CHECK_STORAGE", False):
        checks["storage"] = _run("storage", _check_storage)

    ready = all(value == "ok" for value in checks.values())

    return {"status": "ready" if ready else "unavailable", "checks": checks}, 200 if ready else 503


def health_ready(request):
    """Readiness: can this instance do its job? 503 when not.

    The answer is remembered for HEALTH_READY_CACHE_SECONDS (in this process),
    so a monitor or load balancer polling often cannot load the database, the
    broker or the bucket."""

    ttl = getattr(settings, "HEALTH_READY_CACHE_SECONDS", 30)
    now = time.monotonic()

    with _lock:
        if _remembered["payload"] is not None and now < _remembered["until"]:
            payload, status = _remembered["payload"], _remembered["status"]
        else:
            payload, status = readiness_report()
            _remembered.update(until=now + ttl, payload=payload, status=status)

    response = JsonResponse(payload, status=status)
    response["Cache-Control"] = "no-store"
    return response


def forget_remembered_answer() -> None:
    """For tests."""

    with _lock:
        _remembered.update(until=0.0, payload=None, status=200)
