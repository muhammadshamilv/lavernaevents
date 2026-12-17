"""No double sends (audit S-12 / F10, F11): the per-guest + channel lock, the
recent-send check, throttles, and HTTP-level ownership for send, retry and
bulk. The real send path runs; only Fast2SMS's HTTP call is replaced.
"""

import os
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from common.throttling import VIEW_RULES
from events.models import Event
from guests.models import Guest
from invitations.models import ActiveFilledTemplate, Invitation, InvitationSend, InvitationTemplate
from memberships.models import MembershipPlan, Subscription

from . import services
from .models import NotificationLog
from .send_lock import RECENT_SEND_SECONDS, lock_key

SMS_ENV = {
    "FAST2SMS_API_KEY": "test-key",
    "FAST2SMS_SENDER_ID": "LAVERN",
    "FAST2SMS_TEMPLATE_ID": "111111",
    "FAST2SMS_VARIABLES": "name,link",
    "FAST2SMS_ROUTE": "dlt",
}


def ok_response():
    response = mock.MagicMock(status_code=200)
    response.json.return_value = {"return": True, "request_id": "r1", "message": ["ok"]}
    return response


def make_organizer(number: str):
    user = get_user_model().objects.create_user(
        mobile_number=number, password="Strong@Pass91", full_name="Org", email=f"{number}@example.com",
    )
    user.role = "ORGANIZER"
    user.is_verified = True
    user.save()
    return user


class SendFixture(TestCase):
    """An organizer with a plan, a future event, an active SMS template and
    three guests. Fast2SMS is replaced for every test."""

    organizer_number = "9000001001"

    def setUp(self):
        cache.clear()
        self.organizer = self.make_sender(self.organizer_number)
        self.event = self.make_event(self.organizer)
        self.guests = [
            Guest.objects.create(event=self.event, name=f"Guest {i}", mobile_number=f"900000110{i}")
            for i in range(3)
        ]
        self.guest = self.guests[0]

        env = mock.patch.dict(os.environ, SMS_ENV)
        env.start()
        self.addCleanup(env.stop)

        post = mock.patch("requests.post", return_value=ok_response())
        self.post = post.start()
        self.addCleanup(post.stop)

        self.client = APIClient()
        self.client.force_authenticate(self.organizer)

    @staticmethod
    def make_sender(number):
        organizer = make_organizer(number)
        plan = MembershipPlan.objects.create(
            name=f"Plan {number}", slug=f"plan-{number}", price=Decimal("499.00"),
            total_invitations=100, voice_call_limit=0,
        )
        Subscription.objects.create(
            user=organizer, plan=plan, status=Subscription.Status.ACTIVE,
            expires_at=timezone.now() + timedelta(days=10),
        )
        return organizer

    @staticmethod
    def make_event(organizer, days_ahead=30):
        event = Event.objects.create(
            organizer=organizer, name="Party", event_type="BIRTHDAY",
            event_date=timezone.localdate() + timedelta(days=days_ahead),
            event_time=timezone.now().time().replace(microsecond=0), status="PUBLISHED",
        )
        template = InvitationTemplate.objects.create(name="Plain", channel="SMS", body_text="Hi {guest_name}")
        ActiveFilledTemplate.objects.update_or_create(
            organizer=organizer,
            event=event,
            defaults={"template": template, "rendered_preview_text": "Hi {guest_name}, join us"},
        )
        return event

    def used(self):
        return Subscription.objects.get(user=self.organizer).invitations_used

    def send(self, guest=None, channel="SMS"):
        return self.client.post(
            reverse("send-invitation", args=[self.event.pk]),
            {"guest_id": (guest or self.guest).pk, "channel": channel},
            format="json",
        )

    def bulk(self, **body):
        return self.client.post(
            reverse("send-invitations-bulk", args=[self.event.pk]),
            {"channel": "SMS", **body},
            format="json",
        )


class SendLockTests(SendFixture):
    def test_a_held_lock_refuses_the_send_before_quota_or_provider(self):
        cache.add(lock_key(self.guest.pk, "SMS"), "someone-else", 60)

        response = self.send()

        self.assertEqual(response.status_code, 409)
        self.assertIn("already being sent", response.data["message"])
        self.post.assert_not_called()
        self.assertEqual(self.used(), 0)
        self.assertFalse(InvitationSend.objects.exists())

    def test_a_second_send_while_the_first_is_at_the_provider_is_refused(self):
        seen = {}

        def provider(*args, **kwargs):
            if "second" not in seen:
                seen["second"] = self.send().status_code
            return ok_response()

        self.post.side_effect = provider

        self.assertEqual(self.send().status_code, 201)
        self.assertEqual(seen["second"], 409)
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(self.used(), 1)

    def test_another_channel_for_the_same_guest_is_not_blocked(self):
        cache.add(lock_key(self.guest.pk, "EMAIL"), "someone-else", 60)

        self.assertEqual(self.send().status_code, 201)

    def test_the_lock_is_released_after_a_failure(self):
        failed = mock.MagicMock(status_code=400)
        failed.json.return_value = {"return": False, "status_code": 424, "message": "Invalid Message ID"}
        self.post.return_value = failed

        self.assertEqual(self.send().status_code, 502)
        self.assertIsNone(cache.get(lock_key(self.guest.pk, "SMS")))

        self.post.return_value = ok_response()
        self.assertEqual(self.send().status_code, 201)

    def test_the_lock_is_released_after_success(self):
        self.send()

        self.assertIsNone(cache.get(lock_key(self.guest.pk, "SMS")))


class RecentSendTests(SendFixture):
    def test_a_second_send_right_after_success_is_refused(self):
        self.assertEqual(self.send().status_code, 201)

        response = self.send()

        self.assertEqual(response.status_code, 409)
        self.assertIn("a moment ago", response.data["message"])
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(self.used(), 1)

    def test_after_the_window_a_new_send_is_allowed(self):
        self.send()
        NotificationLog.objects.update(created_at=timezone.now() - timedelta(seconds=RECENT_SEND_SECONDS + 5))

        self.assertEqual(self.send().status_code, 201)
        self.assertEqual(self.used(), 2)

    def test_a_recent_failure_does_not_block_a_new_send(self):
        failed = mock.MagicMock(status_code=400)
        failed.json.return_value = {"return": False, "message": "error"}
        self.post.return_value = failed
        self.send()

        self.post.return_value = ok_response()
        self.assertEqual(self.send().status_code, 201)


class RetryTests(SendFixture):
    def failed_log(self):
        invitation = Invitation.objects.create(
            event=self.event, guest=self.guest,
            template=ActiveFilledTemplate.objects.get(organizer=self.organizer).template,
            response_token="tok-retry-1",
        )
        return NotificationLog.objects.create(
            invitation=invitation, guest=self.guest, channel="SMS", status=NotificationLog.Status.FAILED,
        )

    def retry(self, log, client=None):
        return (client or self.client).post(reverse("retry-notification", args=[log.pk]))

    def test_retry_sends_once(self):
        log = self.failed_log()

        self.assertEqual(self.retry(log).status_code, 200)
        self.assertEqual(self.post.call_count, 1)
        self.assertFalse(NotificationLog.objects.filter(pk=log.pk).exists())

    def test_retry_while_a_send_holds_the_lock_is_refused(self):
        log = self.failed_log()
        cache.add(lock_key(self.guest.pk, "SMS"), "someone-else", 60)

        self.assertEqual(self.retry(log).status_code, 409)
        self.post.assert_not_called()
        self.assertTrue(NotificationLog.objects.filter(pk=log.pk).exists())

    def test_a_double_tapped_retry_sends_once(self):
        log = self.failed_log()

        self.assertEqual(self.retry(log).status_code, 200)
        self.assertEqual(self.retry(log).status_code, 404)
        self.assertEqual(self.post.call_count, 1)

    def test_another_organizer_cannot_retry(self):
        log = self.failed_log()
        intruder = APIClient()
        intruder.force_authenticate(self.make_sender("9000001099"))

        self.assertEqual(self.retry(log, intruder).status_code, 404)
        self.post.assert_not_called()


class BulkTests(SendFixture):
    def test_bulk_sends_each_guest_once(self):
        response = self.bulk(select_all=True)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"]["sent"], 3)
        self.assertEqual(self.post.call_count, 3)

    def test_a_concurrent_bulk_run_skips_the_guest_being_sent(self):
        cache.add(lock_key(self.guests[1].pk, "SMS"), "other-tab", 60)

        data = self.bulk(select_all=True).data["data"]

        self.assertEqual(data["sent"], 2)
        self.assertEqual(data["skipped"], 1)
        skipped = [r for r in data["results"] if r["outcome"] == "skipped"]
        self.assertEqual(skipped[0]["guest_id"], self.guests[1].pk)
        self.assertEqual(self.used(), 2)

    def test_two_bulk_runs_in_a_row_without_skip_do_not_double_send(self):
        self.bulk(select_all=True)
        data = self.bulk(select_all=True, skip_already_sent=False).data["data"]

        self.assertEqual(data["sent"], 0)
        self.assertEqual(data["skipped"], 3)
        self.assertEqual(self.post.call_count, 3)

    def test_another_organizers_event_is_not_found(self):
        intruder = APIClient()
        intruder.force_authenticate(self.make_sender("9000001098"))

        response = intruder.post(
            reverse("send-invitations-bulk", args=[self.event.pk]),
            {"channel": "SMS", "select_all": True},
            format="json",
        )

        self.assertEqual(response.status_code, 404)
        self.post.assert_not_called()

    def test_guest_ids_from_another_organizers_event_are_ignored(self):
        other = self.make_sender("9000001097")
        other_event = self.make_event(other)
        foreign = Guest.objects.create(event=other_event, name="Foreign", mobile_number="9000001190")

        data = self.bulk(guest_ids=[foreign.pk]).data["data"]

        self.assertEqual(data["total_matching"], 0)
        self.post.assert_not_called()


class SingleSendOwnershipTests(SendFixture):
    def test_another_organizer_cannot_send_to_my_guest(self):
        intruder_user = self.make_sender("9000001096")
        intruder = APIClient()
        intruder.force_authenticate(intruder_user)

        response = intruder.post(
            reverse("send-invitation", args=[self.event.pk]),
            {"guest_id": self.guest.pk, "channel": "SMS"},
            format="json",
        )

        self.assertEqual(response.status_code, 404)
        self.post.assert_not_called()

    def test_a_guest_of_another_event_cannot_be_sent_through_mine(self):
        other_event = self.make_event(self.make_sender("9000001095"))
        foreign = Guest.objects.create(event=other_event, name="Foreign", mobile_number="9000001191")

        response = self.send(guest=foreign)

        self.assertEqual(response.status_code, 404)
        self.post.assert_not_called()


class ThrottleRuleTests(TestCase):
    def test_retry_preview_and_pdf_have_their_own_limits(self):
        self.assertEqual(VIEW_RULES["RetryNotificationView"], (("send", "user"),))
        self.assertEqual(VIEW_RULES["ActiveFilledTemplatePreviewView"], (("render", "user"),))
        self.assertEqual(VIEW_RULES["InvitationReportPdfView"], (("render", "user"),))

    def test_the_render_rate_is_configured(self):
        from django.conf import settings

        self.assertIn("render", settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"])


class RenderFailureTests(SendFixture):
    """F22: a card that cannot be rendered leaves a FAILED audit row."""

    def test_render_failure_is_recorded_and_refunded(self):
        from invitations.services import InvitationError

        error = InvitationError("image rendering failed", code="render_failed")

        with mock.patch.object(services, "_get_or_create_invitation_for_active", side_effect=error):
            response = self.send()

        self.assertEqual(response.status_code, 500)
        self.post.assert_not_called()
        self.assertEqual(self.used(), 0)

        row = InvitationSend.objects.get()
        self.assertEqual(row.status, InvitationSend.Status.FAILED)
        self.assertEqual(row.failure_reason, "image rendering failed")

        self.guest.refresh_from_db()
        self.assertEqual(self.guest.invitation_status, "FAILED")
        self.assertIsNone(cache.get(lock_key(self.guest.pk, "SMS")))


class PastEventTests(SendFixture):
    """F-06: nothing is sent for an event whose date has passed."""

    def move_event(self, days_from_today):
        Event.objects.filter(pk=self.event.pk).update(event_date=timezone.localdate() + timedelta(days=days_from_today))

    def test_single_send_after_the_event_date_is_refused(self):
        self.move_event(-1)

        response = self.send()

        self.assertEqual(response.status_code, 409)
        self.assertIn("date has passed", response.data["message"])
        self.post.assert_not_called()
        self.assertEqual(self.used(), 0)

    def test_bulk_after_the_event_date_stops_at_once(self):
        self.move_event(-1)

        data = self.bulk(select_all=True).data["data"]

        self.assertTrue(data["stopped"])
        self.assertEqual(data["sent"], 0)
        self.post.assert_not_called()

    def test_sending_on_the_event_day_still_works(self):
        self.move_event(0)

        self.assertEqual(self.send().status_code, 201)


class OptedOutGuestTests(SendFixture):
    """A guest who asked not to be contacted is skipped on every channel."""

    def setUp(self):
        super().setUp()
        Guest.objects.filter(pk=self.guests[1].pk).update(contact_opt_out_at=timezone.now())

    def test_single_send_is_refused_on_every_channel(self):
        for channel in ("SMS", "WHATSAPP", "EMAIL"):
            with self.subTest(channel=channel):
                response = self.send(guest=self.guests[1], channel=channel)

                self.assertEqual(response.status_code, 409)
                self.assertIn("asked not to be contacted", response.data["message"])

        self.post.assert_not_called()
        self.assertEqual(self.used(), 0)
        self.assertFalse(NotificationLog.objects.exists())

    def test_bulk_skips_and_names_the_reason(self):
        data = self.bulk(select_all=True).data["data"]

        self.assertEqual(data["sent"], 2)
        self.assertEqual(data["skipped"], 1)
        skipped = [r for r in data["results"] if r["outcome"] == "skipped"][0]
        self.assertEqual(skipped["guest_id"], self.guests[1].pk)
        self.assertEqual(skipped["message"], "Asked not to be contacted.")

    def test_opt_out_during_a_bulk_run_is_respected(self):
        # The guest row was loaded before the opt-out; the fresh check wins.
        guest = Guest.objects.get(pk=self.guests[0].pk)
        Guest.objects.filter(pk=guest.pk).update(contact_opt_out_at=timezone.now())

        with self.assertRaises(services.NotificationError) as raised:
            services.send_active_template_to_guest(self.event, guest, self.organizer, channel="SMS")

        self.assertEqual(raised.exception.code, "guest_opted_out")

    def test_organizer_guest_list_shows_the_opt_out(self):
        response = self.client.get(f"/api/events/{self.event.pk}/guests/")

        self.assertEqual(response.status_code, 200)
        rows = {row["id"]: row for row in response.data["data"]}
        self.assertIsNotNone(rows[self.guests[1].pk]["contact_opt_out_at"])
        self.assertIsNone(rows[self.guests[0].pk]["contact_opt_out_at"])
