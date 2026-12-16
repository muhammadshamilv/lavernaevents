import logging
from datetime import timedelta

from celery import shared_task
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger(__name__)

# A reminder that fails this many times (for the same original invitation)
# is given up on, so a wrong number or a provider outage can't trigger a
# paid provider call every 10 minutes forever. Each failure is stored as a
# FAILED reminder row, so the organizer's report shows what happened.
MAX_FAILED_REMINDER_ATTEMPTS = 3


def _reminder_blocked(guest, original_send) -> str | None:
    """Why this guest must NOT be reminded now, or None if they may be.

    Called once before taking the guest's row lock (cheap filter) and AGAIN
    after taking it, because another overlapping run may have reminded the
    guest in between.
    """

    from invitations.models import InvitationSend

    reminders = InvitationSend.objects.filter(
        event=original_send.event_id,
        guest=guest,
        is_reminder=True,
        created_at__gte=original_send.created_at,
    )

    if reminders.filter(status=InvitationSend.Status.SENT).exists():
        return "already_reminded"

    if reminders.filter(status=InvitationSend.Status.FAILED).count() >= MAX_FAILED_REMINDER_ATTEMPTS:
        return "gave_up"

    return None


def _failed_reminder_count(guest, original_send) -> int:
    from invitations.models import InvitationSend

    return InvitationSend.objects.filter(
        event=original_send.event_id,
        guest=guest,
        is_reminder=True,
        status=InvitationSend.Status.FAILED,
        created_at__gte=original_send.created_at,
    ).count()


def _record_failed_reminder(guest, original_send, organizer, reason: str) -> None:
    """Store a failed attempt that stopped BEFORE reaching a provider (no
    quota left, event closed, ...). Provider failures are already stored by
    notifications.services.send_active_template_to_guest."""

    from invitations.models import InvitationSend

    InvitationSend.objects.create(
        event=guest.event,
        guest=guest,
        template=original_send.template,
        channel=original_send.channel,
        status=InvitationSend.Status.FAILED,
        is_reminder=True,
        sent_by=organizer,
        failure_reason=(reason or "Reminder could not be sent.")[:255],
    )


# Errors that mean "another send is handling this guest right now" (the
# send lock in notifications/send_lock.py). They are not failed attempts:
# nothing is recorded and the next tick looks again.
NOT_AN_ATTEMPT_CODES = {"send_in_progress", "recently_sent"}

# A reminder can never succeed for these: no failure row, just skip.
SKIP_CODES = {"guest_opted_out", "event_date_passed", "voice_unavailable"}


@shared_task(name="invitations.send_due_reminders")
def send_due_reminders():
    """Find guests whose reminder has come due and act on it.

    Runs every N minutes via Celery Beat (the schedule is in
    config/celery.py). For each guest who:
      - still has response_status == PENDING and has not opted out
      - is on an event that is not cancelled/completed and whose date has
        not passed
      - has at least one successful (non-reminder) InvitationSend
      - has an applicable ReminderSchedule (individual or category-level)
      - is now past sent_at + delay_hours
      - has NOT already been SUCCESSFULLY reminded since that original send

    ...this either sends the reminder (Email/SMS - channels the server can
    send on its own) or queues a PendingWhatsAppReminder for the organizer
    to one-click-send. The reminder goes out over the SAME channel as the
    original invitation. If the organizer's active template is now for
    another event, the guest's existing invitation is sent again (F5).

    The provider is called OUTSIDE any database transaction, so no
    subscription or platform-pool row lock is held while it answers (F2).
    Every guest is handled on its own: any error is logged (ids only) and
    the run carries on with the next guest (F3).
    """

    from guests.models import Guest
    from invitations.models import InvitationSend

    today = timezone.localdate()

    # Only guests that can possibly be due: a schedule (their own, or via
    # their category), a successful original send, still pending, not
    # opted out, on an event that is still running and not yet past.
    candidates = (
        Guest.objects.filter(
            Q(reminder_schedules__is_active=True)
            | Q(category__reminder_schedules__is_active=True),
            response_status=Guest.ResponseStatus.PENDING,
            contact_opt_out_at__isnull=True,
            event__event_date__gte=today,
            invitation_sends__status=InvitationSend.Status.SENT,
            invitation_sends__is_reminder=False,
        )
        .exclude(event__status__in=["CANCELLED", "COMPLETED"])
        .select_related("event", "event__organizer", "category")
        .distinct()
    )

    counts = {"sent": 0, "queued_whatsapp": 0, "skipped": 0, "errors": 0}

    for guest in candidates:
        try:
            outcome = _process_guest(guest)
        except Exception:
            # Never let one guest stop the run for everyone else.
            logger.exception("Reminder run: guest %s (event %s) failed unexpectedly.", guest.pk, guest.event_id)
            outcome = "errors"

        if outcome in counts:
            counts[outcome] += 1

    return counts


def _process_guest(guest) -> str | None:
    """Handle one candidate. Returns the counter to bump, or None."""

    from guests.models import Guest
    from invitations.models import InvitationSend, PendingWhatsAppReminder
    from invitations.services import InvitationError, get_applicable_schedule
    from notifications.services import NotificationError, send_reminder_to_guest

    schedule = get_applicable_schedule(guest)

    if schedule is None:
        return None

    original_send = (
        InvitationSend.objects.filter(
            event=guest.event,
            guest=guest,
            status=InvitationSend.Status.SENT,
            is_reminder=False,
        )
        .order_by("-sent_at", "-created_at")
        .first()
    )

    if original_send is None or original_send.sent_at is None:
        return None

    due_at = original_send.sent_at + timedelta(hours=schedule.delay_hours)

    if timezone.now() < due_at:
        return None

    # Already reminded since the original send, or failed too often:
    # don't try again on every Beat tick. Fewer than
    # MAX_FAILED_REMINDER_ATTEMPTS failures are retried on the next tick.
    if _reminder_blocked(guest, original_send) is not None:
        return None

    if original_send.channel == "VOICE_CALL":
        # Voice calls are switched off; there is nothing to remind with.
        return "skipped"

    organizer = guest.event.organizer

    if original_send.channel == "WHATSAPP":
        _pending, created = PendingWhatsAppReminder.objects.get_or_create(
            guest=guest,
            defaults={"event": guest.event, "schedule": schedule, "due_at": due_at},
        )
        return "queued_whatsapp" if created else None

    # Re-check under the guest's row lock (another overlapping run may have
    # reminded the guest, or the guest replied), then COMMIT before calling
    # the provider. A row another run holds is skipped this tick. The send
    # itself is protected against overlap by the guest + channel send lock.
    with transaction.atomic():
        locked = (
            Guest.objects.select_for_update(skip_locked=True)
            .select_related("event")
            .filter(pk=guest.pk)
            .first()
        )

        if (
            locked is None
            or locked.response_status != Guest.ResponseStatus.PENDING
            or _reminder_blocked(locked, original_send) is not None
        ):
            return None

        failures_before = _failed_reminder_count(locked, original_send)

    try:
        send_reminder_to_guest(
            event=locked.event,
            guest=locked,
            organizer=organizer,
            channel=original_send.channel,
        )
    except (InvitationError, NotificationError) as error:
        code = getattr(error, "code", "error")

        if code in NOT_AN_ATTEMPT_CODES:
            return None

        if code in SKIP_CODES:
            return "skipped"

        # Quota exhausted, provider error... Always leave exactly one FAILED
        # row per attempt, so it counts towards MAX_FAILED_REMINDER_ATTEMPTS.
        if _failed_reminder_count(locked, original_send) == failures_before:
            _record_failed_reminder(locked, original_send, organizer, error.message)

        logger.warning(
            "Reminder for guest %s failed (%s): attempt %s of %s.",
            locked.pk, code, failures_before + 1, MAX_FAILED_REMINDER_ATTEMPTS,
        )
        return "skipped"
    except Exception:
        # Unexpected (storage, database...): still counts as an attempt, so
        # a guest that always crashes is given up on after the cap.
        if _failed_reminder_count(locked, original_send) == failures_before:
            _record_failed_reminder(locked, original_send, organizer, "Reminder could not be sent (unexpected error).")
        raise

    return "sent"
