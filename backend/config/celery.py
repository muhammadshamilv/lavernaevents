import os

from celery import Celery
from celery.schedules import crontab

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("lavernaevents")

app.config_from_object("django.conf:settings", namespace="CELERY")

app.autodiscover_tasks()

# Times are in settings.CELERY_TIMEZONE (Asia/Kolkata). Every job is safe to
# run repeatedly (docs/13_BACKGROUND_JOBS.md), so a missed or doubled run does
# no harm. Without Redis/Celery the same commands run from cron or systemd
# timers: the names below are the management commands.
app.conf.beat_schedule = {
    "send-due-reminders-every-10-minutes": {
        "task": "invitations.send_due_reminders",
        "schedule": crontab(minute="*/10"),
    },
    # Sweep: picks up photos whose upload-time enqueue was lost (broker down).
    "scan-pending-faces-every-15-minutes": {
        "task": "gallery.scan_pending_faces",
        "schedule": crontab(minute="*/15"),
    },
    # Settles orders Razorpay says are paid but whose webhook never arrived.
    "reconcile-payments-every-10-minutes": {
        "task": "payments.reconcile_payments",
        "schedule": crontab(minute="3,13,23,33,43,53"),
    },
    "expire-subscriptions-hourly": {
        "task": "memberships.expire_subscriptions",
        "schedule": crontab(minute=7),
    },
    "close-stale-voice-calls-hourly": {
        "task": "notifications.close_stale_voice_calls",
        "schedule": crontab(minute=17),
    },
    # DPDP: face data is deleted FACE_DATA_RETENTION_DAYS after the event.
    "purge-face-data-daily": {
        "task": "gallery.purge_face_data",
        "schedule": crontab(hour=3, minute=30),
    },
    "flush-expired-tokens-daily": {
        "task": "users.flush_expired_tokens",
        "schedule": crontab(hour=3, minute=45),
    },
    # External dead man's switch: a no-op while HEARTBEAT_URL is empty.
    "heartbeat-every-5-minutes": {
        "task": "common.ping_heartbeat",
        "schedule": crontab(minute="*/5"),
    },
    # Report only (dry run). Deleting is a manual `sweep_orphan_files --apply`.
    "orphan-files-report-weekly": {
        "task": "common.sweep_orphan_files_report",
        "schedule": crontab(hour=4, minute=15, day_of_week="sunday"),
    },
}
