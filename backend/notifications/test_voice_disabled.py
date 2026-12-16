"""Voice call invitations are switched off, and Plivo/Twilio are gone.

Fast2SMS can only play one pre-approved recording to every number, so it
cannot speak a guest's own invitation. Nothing here calls any provider.
"""

import ast
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from rest_framework.test import APIClient

from events.models import Event
from guests.models import Guest
from invitations.models import Invitation, InvitationSend, InvitationTemplate
from memberships.models import MembershipPlan, Subscription

from . import services
from .models import NotificationLog


def make_organizer(number: str):
    user = get_user_model().objects.create_user(
        mobile_number=number, password="Strong@Pass91", full_name="Org", email=f"{number}@example.com",
    )
    user.role = "ORGANIZER"
    user.is_verified = True
    user.save()
    return user


class VoiceSwitchedOffTests(TestCase):
    def setUp(self):
        self.organizer = make_organizer("9000000901")
        plan = MembershipPlan.objects.create(
            name="Gold", slug="gold-voice", price=Decimal("999.00"),
            total_invitations=10, voice_call_limit=10,
        )
        self.subscription = Subscription.objects.create(
            user=self.organizer, plan=plan, status=Subscription.Status.ACTIVE,
            expires_at=timezone.now() + timedelta(days=10),
        )
        self.event = Event.objects.create(
            organizer=self.organizer, name="Party", event_type="BIRTHDAY",
            event_date=timezone.localdate() + timedelta(days=30),
            event_time=timezone.now().time().replace(microsecond=0), status="PUBLISHED",
        )
        self.guest = Guest.objects.create(event=self.event, name="Asha", mobile_number="9000000902")
        self.client = APIClient()
        self.client.force_authenticate(self.organizer)

    def assert_nothing_spent(self):
        self.subscription.refresh_from_db()
        self.assertEqual(self.subscription.voice_calls_used, 0)
        self.assertEqual(self.subscription.invitations_used, 0)
        self.assertFalse(NotificationLog.objects.exists())
        self.assertFalse(InvitationSend.objects.exists())

    def test_single_send_by_voice_is_refused_with_a_clear_message(self):
        response = self.client.post(
            reverse("send-invitation", args=[self.event.pk]),
            {"guest_id": self.guest.pk, "channel": "VOICE_CALL"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])
        self.assertEqual(response.data["message"], services.VOICE_UNAVAILABLE_MESSAGE)
        self.assert_nothing_spent()

    def test_bulk_send_by_voice_is_refused(self):
        response = self.client.post(
            reverse("send-invitations-bulk", args=[self.event.pk]),
            {"channel": "VOICE_CALL", "select_all": True},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("not available", response.data["message"])
        self.assert_nothing_spent()

    def test_a_voice_template_as_the_default_channel_is_refused_too(self):
        active = mock.Mock(template=mock.Mock(channel="VOICE_CALL"), event_id=self.event.pk)

        with mock.patch.object(services, "ensure_sendable_active_template", return_value=active):
            with self.assertRaises(services.NotificationError) as raised:
                services.send_active_template_to_guest(self.event, self.guest, self.organizer)

        self.assertEqual(raised.exception.code, "voice_unavailable")
        self.assert_nothing_spent()

    def test_no_voice_handler_remains(self):
        self.assertNotIn("VOICE_CALL", services.CHANNEL_HANDLERS)

    def test_plivo_webhook_routes_are_gone(self):
        for name in ("voice-answer", "voice-status-callback"):
            with self.assertRaises(NoReverseMatch):
                reverse(name, args=[1])

        self.assertEqual(self.client.post("/api/notifications/voice/answer/1/").status_code, 404)


class CloseStaleVoiceCallsTests(TestCase):
    def setUp(self):
        organizer = make_organizer("9000000911")
        event = Event.objects.create(
            organizer=organizer, name="Party", event_type="BIRTHDAY",
            event_date=timezone.localdate() + timedelta(days=30),
            event_time=timezone.now().time().replace(microsecond=0), status="PUBLISHED",
        )
        template = InvitationTemplate.objects.create(name="Plain", channel="SMS", body_text="Hi")
        self.guest = Guest.objects.create(event=event, name="Asha", mobile_number="9000000912")
        invitation = Invitation.objects.create(
            event=event, guest=self.guest, template=template, response_token="tok-voice-1",
        )

        def log(status, minutes_ago, channel=NotificationLog.Channel.VOICE_CALL):
            row = NotificationLog.objects.create(
                invitation=invitation, guest=self.guest, channel=channel, status=status,
            )
            NotificationLog.objects.filter(pk=row.pk).update(
                created_at=timezone.now() - timedelta(minutes=minutes_ago)
            )
            return row

        self.old_call = log(NotificationLog.Status.CALLING, 600)
        self.recent_call = log(NotificationLog.Status.CALLING, 5)
        self.finished_call = log(NotificationLog.Status.SENT, 600)
        self.sms = log(NotificationLog.Status.SENT, 600, channel=NotificationLog.Channel.SMS)

    def status_of(self, row):
        row.refresh_from_db()
        return row.status

    def test_old_calling_rows_become_failed_and_nothing_else_changes(self):
        out = StringIO()
        call_command("close_stale_voice_calls", stdout=out)

        self.assertEqual(self.status_of(self.old_call), "FAILED")
        self.assertEqual(self.old_call.failure_reason, services.STALE_CALL_REASON)
        self.assertEqual(self.status_of(self.recent_call), "CALLING")
        self.assertEqual(self.status_of(self.finished_call), "SENT")
        self.assertEqual(self.status_of(self.sms), "SENT")
        self.assertIn("1 call log(s) closed", out.getvalue())

        self.guest.refresh_from_db()
        self.assertEqual(self.guest.invitation_status, "FAILED")

    def test_running_twice_changes_nothing_more(self):
        self.assertEqual(services.close_stale_voice_calls(), 1)
        self.assertEqual(services.close_stale_voice_calls(), 0)

    def test_dry_run_changes_nothing(self):
        self.assertEqual(services.close_stale_voice_calls(dry_run=True), 1)
        self.assertEqual(self.status_of(self.old_call), "CALLING")

    def test_a_guest_already_sent_stays_sent(self):
        Guest.objects.filter(pk=self.guest.pk).update(invitation_status="SENT")

        services.close_stale_voice_calls()

        self.guest.refresh_from_db()
        self.assertEqual(self.guest.invitation_status, "SENT")


class OldProvidersRemovedTests(TestCase):
    """No backend source file imports or configures Plivo or Twilio."""

    def test_no_module_imports_plivo_or_twilio(self):
        base = Path(settings.BASE_DIR)
        offenders = []

        for path in base.rglob("*.py"):
            if "venv" in path.parts or "migrations" in path.parts:
                continue

            tree = ast.parse(path.read_text(encoding="utf-8"))

            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]

                if any(name.split(".")[0] in ("plivo", "twilio") for name in names):
                    offenders.append(str(path.relative_to(base)))

        self.assertEqual(offenders, [])

    def test_requirements_and_settings_do_not_name_them(self):
        base = Path(settings.BASE_DIR)
        requirements = (base / "requirements.txt").read_text().lower()

        self.assertNotIn("plivo", requirements)
        self.assertNotIn("twilio", requirements)

        for name in dir(settings):
            self.assertFalse(name.startswith(("PLIVO_", "TWILIO_")), name)
