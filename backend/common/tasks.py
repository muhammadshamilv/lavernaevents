"""Scheduled maintenance, run by Celery beat (config/celery.py).

Every job here is a management command, so the same job can also be run by
hand or from cron / a systemd timer when Redis and Celery are not available
(docs/13_BACKGROUND_JOBS.md). Each command is safe to run repeatedly; the
wrapper adds a single-flight lock so two overlapping runs never happen.

A job that fails for a known reason (e.g. payments not configured) is logged
and reported in the result; an unexpected error is logged and re-raised so it
shows up as a failed task (and in Sentry once that is set up).
"""

import io
import logging

from celery import shared_task
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError

logger = logging.getLogger(__name__)

LOCK_SECONDS = 30 * 60


def run_command_once(name: str, *args, **options) -> dict:
    """Run a management command unless the same job is already running."""

    key = f"maintenance:{name}:running"

    if not cache.add(key, "1", LOCK_SECONDS):
        logger.info("%s skipped: the previous run is still going.", name)
        return {"command": name, "ok": True, "skipped": True, "output": ""}

    out = io.StringIO()

    try:
        call_command(name, *args, stdout=out, stderr=out, **options)
    except CommandError as error:
        logger.warning("%s: %s", name, error)
        return {"command": name, "ok": False, "skipped": False, "output": str(error)}
    except Exception:
        logger.exception("%s failed.", name)
        raise
    finally:
        cache.delete(key)

    output = out.getvalue().strip()

    if output:
        logger.info("%s: %s", name, output.replace("\n", " | "))

    return {"command": name, "ok": True, "skipped": False, "output": output}


@shared_task(name="payments.reconcile_payments", time_limit=15 * 60)
def reconcile_payments() -> dict:
    return run_command_once("reconcile_payments")


@shared_task(name="notifications.close_stale_voice_calls", time_limit=10 * 60)
def close_stale_voice_calls() -> dict:
    return run_command_once("close_stale_voice_calls")


@shared_task(name="gallery.purge_face_data", time_limit=30 * 60)
def purge_face_data() -> dict:
    return run_command_once("purge_face_data")


@shared_task(name="memberships.expire_subscriptions", time_limit=10 * 60)
def expire_subscriptions() -> dict:
    return run_command_once("expire_subscriptions")


@shared_task(name="users.flush_expired_tokens", time_limit=15 * 60)
def flush_expired_tokens() -> dict:
    return run_command_once("flushexpiredtokens")


@shared_task(name="common.sweep_orphan_files_report", time_limit=30 * 60)
def sweep_orphan_files_report() -> dict:
    """Report only. Deleting stays a deliberate step: run
    `manage.py sweep_orphan_files --apply` after reading the report."""

    return run_command_once("sweep_orphan_files")


@shared_task(name="common.ping_heartbeat", time_limit=30)
def ping_heartbeat() -> dict:
    """Tell an external monitor that beat AND a worker are alive.

    Beat enqueues this every 5 minutes and a worker runs it, so a silent
    monitor means beat, the worker or Redis stopped. Does nothing while
    HEARTBEAT_URL is empty. The URL identifies the monitor, so it is never
    logged (not even inside an error message)."""

    from django.conf import settings

    url = (getattr(settings, "HEARTBEAT_URL", "") or "").strip()

    if not url:
        return {"sent": False, "reason": "off"}

    if not url.startswith("https://"):
        logger.error("HEARTBEAT_URL must be an https:// address; heartbeat not sent.")
        return {"sent": False, "reason": "not_https"}

    import requests

    try:
        response = requests.get(url, timeout=10, allow_redirects=False)
    except requests.RequestException as error:
        logger.warning("Heartbeat not delivered (%s).", type(error).__name__)
        return {"sent": False, "reason": type(error).__name__}

    if response.status_code >= 400:
        logger.warning("Heartbeat answered HTTP %s.", response.status_code)
        return {"sent": False, "reason": f"http_{response.status_code}"}

    return {"sent": True, "reason": "ok"}
