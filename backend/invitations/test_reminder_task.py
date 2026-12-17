"""Tests for the Celery reminder task (invitations.tasks.send_due_reminders).

The provider send itself (notifications.services.send_reminder_to_guest) is
mocked: no SMS, email or call is ever made. Everything else (guests,
schedules, audit rows, the retry cap) is real database work.

Run:  python manage.py test invitations --settings=config.test_settings
"""

from datetime import time, timedelta
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from common.testing import future_date
from events.models import Event
from guests.models import Guest
from notifications.models import NotificationLog
from notifications.services import NotificationError

from . import tasks
from .models import ActiveFilledTemplate, InvitationSend, ReminderSchedule
from .services import InvitationError


SEND_PATH = "notifications.services.send_reminder_to_guest"


class ReminderTaskTests(TestCase):
    def setUp(self):
        self.organizer = get_user_model().objects.create_user(
            mobile_number="9000000201", password="Strong@Pass91", full_name="Org", email="o201@example.com",
        )
        self.organizer.role = "ORGANIZER"
        self.organizer.is_verified = True
        self.organizer.save()

        self.event = Event.objects.create(
            organizer=self.organizer, name="Reception", event_type="WEDDING",
            event_date=future_date(), event_time=time(19, 0), status="PUBLISHED",
        )
        self.guest = Guest.objects.create(event=self.event, name="Guest A", mobile_number="919000000301")
        ReminderSchedule.objects.create(event=self.event, guest=self.guest, delay_hours=24)

        self.original = self.make_original_send()


    def make_original_send(self, hours_ago=48):
        return InvitationSend.objects.create(
            event=self.event, guest=self.guest, channel="SMS",
            status=InvitationSend.Status.SENT, is_reminder=False, sent_by=self.organizer,
            sent_at=timezone.now() - timedelta(hours=hours_ago),
        )

    def reminder_rows(self, status):
        return InvitationSend.objects.filter(guest=self.guest, is_reminder=True, status=status)

    def provider_failure(self, *args, **kwargs):
        """Like a real provider failure: the send path stores its own FAILED row, then raises."""

        InvitationSend.objects.create(
            event=self.event, guest=self.guest, channel="SMS", status=InvitationSend.Status.FAILED,
            is_reminder=True, sent_by=self.organizer, failure_reason="Fast2SMS rejected the number",
        )
        raise NotificationError("SMS failed: invalid number", code="sms_failed")

    def provider_success(self, *args, **kwargs):
        InvitationSend.objects.create(
            event=self.event, guest=self.guest, channel="SMS", status=InvitationSend.Status.SENT,
            is_reminder=True, sent_by=self.organizer, sent_at=timezone.now(),
        )
        return SimpleNamespace(status="SENT")

    # ------------------------------------------------------------------

    def test_successful_reminder_is_sent_once(self):
        with mock.patch(SEND_PATH, side_effect=self.provider_success) as send:
            first = tasks.send_due_reminders()
            second = tasks.send_due_reminders()

        self.assertEqual(send.call_count, 1)
        self.assertEqual(first["sent"], 1)
        self.assertEqual(second["sent"], 0)

    def test_provider_failure_retried_at_most_three_times_and_recorded_once_each(self):
        with mock.patch(SEND_PATH, side_effect=self.provider_failure) as send:
            for _ in range(6):
                tasks.send_due_reminders()

        self.assertEqual(send.call_count, tasks.MAX_FAILED_REMINDER_ATTEMPTS)
        # One FAILED row per attempt - the task does not add a duplicate.
        self.assertEqual(self.reminder_rows(InvitationSend.Status.FAILED).count(), 3)
        self.assertEqual(
            self.reminder_rows(InvitationSend.Status.FAILED).first().failure_reason,
            "Fast2SMS rejected the number",
        )

    def test_failure_before_the_provider_is_recorded_and_capped(self):
        no_quota = InvitationError("Invitation limit reached.", code="invitation_limit_exceeded")

        with mock.patch(SEND_PATH, side_effect=no_quota) as send:
            for _ in range(5):
                tasks.send_due_reminders()

        self.assertEqual(send.call_count, 3)
        failed = self.reminder_rows(InvitationSend.Status.FAILED)
        self.assertEqual(failed.count(), 3)
        self.assertEqual(failed.first().failure_reason, "Invitation limit reached.")
        self.assertEqual(failed.first().channel, "SMS")

    def test_two_failures_then_success_sends_once(self):
        outcomes = iter([self.provider_failure, self.provider_failure, self.provider_success])

        with mock.patch(SEND_PATH, side_effect=lambda *a, **k: next(outcomes)(*a, **k)) as send:
            for _ in range(5):
                tasks.send_due_reminders()

        self.assertEqual(send.call_count, 3)
        self.assertEqual(self.reminder_rows(InvitationSend.Status.SENT).count(), 1)

    def test_a_new_invitation_resets_the_failure_cap(self):
        with mock.patch(SEND_PATH, side_effect=self.provider_failure):
            for _ in range(3):
                tasks.send_due_reminders()

        # The organizer sends the invitation again later; its reminder may
        # be tried again.
        newer = self.make_original_send(hours_ago=30)
        InvitationSend.objects.filter(pk=newer.pk).update(created_at=timezone.now())

        with mock.patch(SEND_PATH, side_effect=self.provider_success) as send:
            tasks.send_due_reminders()

        self.assertEqual(send.call_count, 1)

    def test_rechecks_after_the_lock_when_another_run_already_reminded(self):
        real_check = tasks._reminder_blocked
        calls = {"n": 0}

        def stale_then_real(guest, original_send):
            calls["n"] += 1
            if calls["n"] == 1:
                # Another overlapping run sends right after our first look.
                self.provider_success()
                return None
            return real_check(guest, original_send)

        with mock.patch.object(tasks, "_reminder_blocked", side_effect=stale_then_real), \
                mock.patch(SEND_PATH) as send:
            result = tasks.send_due_reminders()

        send.assert_not_called()
        self.assertEqual(result["sent"], 0)

    def test_rechecks_after_the_lock_when_the_guest_just_replied(self):
        real_check = tasks._reminder_blocked

        def guest_replies_first(guest, original_send):
            Guest.objects.filter(pk=self.guest.pk).update(response_status=Guest.ResponseStatus.ACCEPTED)
            return real_check(guest, original_send)

        with mock.patch.object(tasks, "_reminder_blocked", side_effect=guest_replies_first), \
                mock.patch(SEND_PATH) as send:
            tasks.send_due_reminders()

        send.assert_not_called()

    def test_not_due_yet_is_left_alone(self):
        InvitationSend.objects.filter(pk=self.original.pk).update(sent_at=timezone.now() - timedelta(hours=2))

        with mock.patch(SEND_PATH) as send:
            tasks.send_due_reminders()

        send.assert_not_called()

    # ------------------------------------------------------------------
    # Phase 3: lock scope, error isolation, date / opt-out / voice rules
    # ------------------------------------------------------------------

    def test_the_provider_is_called_outside_any_transaction_of_the_task(self):
        from django.db import connection

        baseline = len(connection.atomic_blocks)
        seen = {}

        def provider(*args, **kwargs):
            seen["depth"] = len(connection.atomic_blocks)
            return self.provider_success()

        with mock.patch(SEND_PATH, side_effect=provider):
            tasks.send_due_reminders()

        # Only the test case's own transaction is open, nothing of the task's.
        self.assertEqual(seen["depth"], baseline)

    def test_one_crashing_guest_does_not_stop_the_others(self):
        other = Guest.objects.create(event=self.event, name="Guest B", mobile_number="919000000302")
        ReminderSchedule.objects.create(event=self.event, guest=other, delay_hours=24)
        InvitationSend.objects.create(
            event=self.event, guest=other, channel="SMS", status=InvitationSend.Status.SENT,
            is_reminder=False, sent_by=self.organizer, sent_at=timezone.now() - timedelta(hours=48),
        )
        reached = []

        def provider(event, guest, organizer, channel):
            reached.append(guest.pk)
            if guest.pk == self.guest.pk:
                raise RuntimeError("storage is down")
            return SimpleNamespace(status="SENT")

        with mock.patch(SEND_PATH, side_effect=provider):
            with self.assertLogs("invitations.tasks", level="ERROR") as logs:
                result = tasks.send_due_reminders()

        self.assertEqual(sorted(reached), sorted([self.guest.pk, other.pk]))
        self.assertEqual(result["errors"], 1)
        self.assertEqual(result["sent"], 1)
        # The crash counts as an attempt (so it is capped), and the log has ids only.
        self.assertEqual(self.reminder_rows(InvitationSend.Status.FAILED).count(), 1)
        self.assertNotIn(self.guest.mobile_number, "\n".join(logs.output))
        self.assertNotIn(self.guest.name, "\n".join(logs.output))

    def test_events_whose_date_has_passed_are_not_reminded(self):
        Event.objects.filter(pk=self.event.pk).update(event_date=timezone.localdate() - timedelta(days=1))

        with mock.patch(SEND_PATH) as send:
            tasks.send_due_reminders()

        send.assert_not_called()

    def test_opted_out_guests_are_not_reminded(self):
        Guest.objects.filter(pk=self.guest.pk).update(contact_opt_out_at=timezone.now())

        with mock.patch(SEND_PATH) as send:
            tasks.send_due_reminders()

        send.assert_not_called()

    def test_voice_originals_are_skipped_without_a_failure_row(self):
        InvitationSend.objects.filter(pk=self.original.pk).update(channel="VOICE_CALL")

        with mock.patch(SEND_PATH) as send:
            result = tasks.send_due_reminders()

        send.assert_not_called()
        self.assertEqual(result["skipped"], 1)
        self.assertFalse(self.reminder_rows(InvitationSend.Status.FAILED).exists())

    def test_a_send_already_in_progress_is_not_counted_as_a_failure(self):
        busy = NotificationError("busy", code="send_in_progress")

        with mock.patch(SEND_PATH, side_effect=busy):
            for _ in range(5):
                tasks.send_due_reminders()

        self.assertFalse(self.reminder_rows(InvitationSend.Status.FAILED).exists())

    def test_whatsapp_reminder_is_queued_once(self):
        from .models import PendingWhatsAppReminder

        InvitationSend.objects.filter(pk=self.original.pk).update(channel="WHATSAPP")

        first = tasks.send_due_reminders()
        second = tasks.send_due_reminders()

        self.assertEqual(first["queued_whatsapp"], 1)
        self.assertEqual(second["queued_whatsapp"], 0)
        self.assertEqual(PendingWhatsAppReminder.objects.filter(guest=self.guest).count(), 1)


class ReminderForAnEarlierEventTests(TestCase):
    """F5 (option A): the organizer's active template is now for another
    event, yet the reminder for the first event still goes out, resending
    the guest's existing invitation. Only Fast2SMS's HTTP call is replaced."""

    def setUp(self):
        import os

        from notifications.test_send_safety import SMS_ENV, SendFixture, ok_response

        env = mock.patch.dict(os.environ, SMS_ENV)
        env.start()
        self.addCleanup(env.stop)
        post = mock.patch("requests.post", return_value=ok_response())
        self.post = post.start()
        self.addCleanup(post.stop)

        self.organizer = SendFixture.make_sender("9000001401")
        self.first_event = SendFixture.make_event(self.organizer)
        self.guest = Guest.objects.create(event=self.first_event, name="Asha", mobile_number="9000001402")
        ReminderSchedule.objects.create(event=self.first_event, guest=self.guest, delay_hours=24)

        from notifications.services import send_active_template_to_guest

        send_active_template_to_guest(self.first_event, self.guest, self.organizer, channel="SMS")
        InvitationSend.objects.update(sent_at=timezone.now() - timedelta(hours=48))
        from notifications.models import NotificationLog

        NotificationLog.objects.update(created_at=timezone.now() - timedelta(hours=48))
        self.post.reset_mock()

        from .models import Invitation

        self.invitation = Invitation.objects.get(guest=self.guest)

        # The organizer now fills a template for a second event; the first
        # event keeps its own (Phase 4: one active template per event).
        SendFixture.make_event(self.organizer)

    def test_the_reminder_resends_the_existing_invitation(self):
        result = tasks.send_due_reminders()

        self.assertEqual(result["sent"], 1)
        self.assertEqual(self.post.call_count, 1)
        values = self.post.call_args.kwargs["json"]["variables_values"]
        self.assertIn(self.invitation.response_token, values)

        reminder = InvitationSend.objects.get(is_reminder=True)
        self.assertEqual(reminder.status, InvitationSend.Status.SENT)
        self.assertEqual(reminder.event, self.first_event)
        self.assertEqual(reminder.template, self.invitation.template)

    def test_a_manual_send_for_the_first_event_works_without_reconfirming(self):
        from notifications.services import send_active_template_to_guest

        NotificationLog.objects.update(created_at=timezone.now() - timedelta(hours=48))
        InvitationSend.objects.update(sent_at=timezone.now() - timedelta(hours=48))

        send_active_template_to_guest(self.first_event, self.guest, self.organizer, channel="SMS")

        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(ActiveFilledTemplate.objects.filter(organizer=self.organizer).count(), 2)
