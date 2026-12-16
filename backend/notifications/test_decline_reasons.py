"""A guest's reason for not coming reaches the organizer's Notifications.

Nothing is sent anywhere: this only exercises the database and the API.
Run:  python manage.py test notifications.test_decline_reasons --settings=config.test_settings
"""

from datetime import time

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from common.testing import future_date
from events.models import Event
from guests.models import Guest
from invitations.models import Invitation, InvitationTemplate
from responses.services import MAX_REASON_LENGTH, ResponseError, submit_guest_response

from .models import OrganizerNotification



def make_organizer(number: str):
    user = get_user_model().objects.create_user(
        mobile_number=number, password="Strong@Pass91", full_name="Org", email=f"{number}@example.com",
    )
    user.role = "ORGANIZER"
    user.is_verified = True
    user.save()
    return user


class DeclineReasonBase(TestCase):
    def setUp(self):
        self.organizer = make_organizer("9000000701")
        self.event = Event.objects.create(
            organizer=self.organizer, name="Housewarming", event_type="HOUSEWARMING",
            event_date=future_date(), event_time=time(18, 0), status="PUBLISHED",
        )
        self.template = InvitationTemplate.objects.create(name="Plain", channel="SMS", body_text="Hi {guest_name}")
        self.guest = Guest.objects.create(event=self.event, name="Asha", mobile_number="919000000801")
        self.invitation = Invitation.objects.create(
            event=self.event, guest=self.guest, template=self.template, response_token="tok-asha-1",
        )

    def respond(self, value, reason=None):
        return submit_guest_response("tok-asha-1", value, reason)

    def inbox(self):
        return OrganizerNotification.objects.filter(guest=self.guest)


class DecliningWithAReasonTests(DeclineReasonBase):
    def test_reason_is_stored_and_organizer_is_notified(self):
        guest = self.respond("REJECTED", "Travelling that week")

        self.assertEqual(guest.response_status, "REJECTED")
        self.assertEqual(guest.decline_reason, "Travelling that week")

        note = self.inbox().get()
        self.assertEqual(note.organizer, self.organizer)
        self.assertEqual(note.event, self.event)
        self.assertEqual(note.message, "Travelling that week")
        self.assertFalse(note.is_read)

    def test_declining_without_a_reason_creates_no_notification(self):
        guest = self.respond("REJECTED")

        self.assertEqual(guest.response_status, "REJECTED")
        self.assertEqual(guest.decline_reason, "")
        self.assertFalse(self.inbox().exists())

    def test_reason_is_ignored_when_the_guest_accepts_or_says_maybe(self):
        for answer in ("ACCEPTED", "MAYBE"):
            guest = self.respond(answer, "should not be kept")
            self.assertEqual(guest.decline_reason, "")

        self.assertFalse(self.inbox().exists())

    def test_changing_to_yes_removes_the_reason_and_the_notification(self):
        self.respond("REJECTED", "Exam")
        guest = self.respond("ACCEPTED")

        self.assertEqual(guest.decline_reason, "")
        self.assertFalse(self.inbox().exists())

    def test_editing_the_reason_updates_the_same_notification_as_unread(self):
        self.respond("REJECTED", "Exam")
        self.inbox().update(is_read=True)

        self.respond("REJECTED", "Exam on that day, sorry")

        note = self.inbox().get()  # still exactly one row
        self.assertEqual(note.message, "Exam on that day, sorry")
        self.assertFalse(note.is_read)

    def test_declining_again_without_text_keeps_the_reason_already_given(self):
        self.respond("REJECTED", "Exam")
        self.inbox().update(is_read=True)

        guest = self.respond("REJECTED")

        self.assertEqual(guest.decline_reason, "Exam")
        self.assertTrue(self.inbox().get().is_read)

    def test_same_answer_and_reason_twice_does_not_move_responded_at(self):
        first = self.respond("REJECTED", "Exam")
        stamp = first.responded_at

        second = self.respond("REJECTED", "Exam")

        self.assertEqual(second.responded_at, stamp)

    def test_reason_is_tidied_and_capped(self):
        guest = self.respond("REJECTED", "  line one\n\n   line   two  " + "x" * 400)

        self.assertTrue(guest.decline_reason.startswith("line one line two"))
        self.assertLessEqual(len(guest.decline_reason), MAX_REASON_LENGTH)

    def test_closed_event_refuses_the_reason(self):
        Event.objects.filter(pk=self.event.pk).update(status="CANCELLED")

        with self.assertRaises(ResponseError) as raised:
            self.respond("REJECTED", "Exam")

        self.assertEqual(raised.exception.code, "event_not_active")
        self.assertFalse(self.inbox().exists())


class PublicResponseApiTests(DeclineReasonBase):
    def url(self):
        return reverse("invitation-response", args=["tok-asha-1"])

    def test_post_with_reason_and_get_returns_it_to_the_guest(self):
        client = APIClient()

        response = client.post(self.url(), {"response": "REJECTED", "reason": "Out of town"}, format="json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"]["decline_reason"], "Out of town")

        detail = client.get(self.url())
        self.assertEqual(detail.data["data"]["decline_reason"], "Out of town")

    def test_reason_longer_than_300_is_rejected(self):
        response = APIClient().post(
            self.url(), {"response": "REJECTED", "reason": "x" * 301}, format="json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.inbox().exists())

    def test_an_explicit_empty_reason_clears_it(self):
        client = APIClient()
        client.post(self.url(), {"response": "REJECTED", "reason": "Out of town"}, format="json")

        response = client.post(self.url(), {"response": "REJECTED", "reason": "   "}, format="json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"]["decline_reason"], "")
        self.guest.refresh_from_db()
        self.assertEqual(self.guest.decline_reason, "")
        self.assertFalse(self.inbox().exists())

    def test_declining_again_with_no_reason_field_keeps_it(self):
        client = APIClient()
        client.post(self.url(), {"response": "REJECTED", "reason": "Out of town"}, format="json")

        response = client.post(self.url(), {"response": "REJECTED"}, format="json")

        self.assertEqual(response.data["data"]["decline_reason"], "Out of town")

    def test_old_clients_without_a_reason_still_work(self):
        response = APIClient().post(self.url(), {"response": "ACCEPTED"}, format="json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"]["response_status"], "ACCEPTED")


class NotificationInboxApiTests(DeclineReasonBase):
    def setUp(self):
        super().setUp()
        self.other = make_organizer("9000000702")
        self.other_event = Event.objects.create(
            organizer=self.other, name="Other", event_type="BIRTHDAY",
            event_date=future_date(), event_time=time(18, 0), status="PUBLISHED",
        )
        other_guest = Guest.objects.create(event=self.other_event, name="Ravi", mobile_number="919000000802")
        self.other_note = OrganizerNotification.objects.create(
            organizer=self.other, event=self.other_event, guest=other_guest, message="Not mine",
        )
        self.respond("REJECTED", "Exam")

        self.client = APIClient()
        self.client.force_authenticate(self.organizer)

    def test_list_shows_only_my_notifications(self):
        response = self.client.get(reverse("organizer-notification-list"))

        self.assertEqual(response.status_code, 200)
        messages = [item["message"] for item in response.data["data"]]
        self.assertEqual(messages, ["Exam"])
        self.assertEqual(response.data["data"][0]["guest_name"], "Asha")
        self.assertEqual(response.data["data"][0]["event_name"], "Housewarming")

    def test_unread_filter_and_count(self):
        self.assertEqual(self.client.get(reverse("organizer-notification-unread-count")).data["data"]["count"], 1)

        self.inbox().update(is_read=True)

        self.assertEqual(self.client.get(reverse("organizer-notification-unread-count")).data["data"]["count"], 0)
        listed = self.client.get(reverse("organizer-notification-list"), {"unread": "1"})
        self.assertEqual(listed.data["data"], [])

    def test_mark_read_by_id_and_all(self):
        note = self.inbox().get()

        response = self.client.post(reverse("organizer-notification-mark-read"), {"ids": [note.id]}, format="json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"]["unread_count"], 0)
        note.refresh_from_db()
        self.assertTrue(note.is_read)
        self.assertIsNotNone(note.read_at)

    def test_mark_read_keeps_updated_at_so_the_order_does_not_change(self):
        note = self.inbox().get()
        before = note.updated_at

        self.client.post(reverse("organizer-notification-mark-read"), {"all": True}, format="json")

        note.refresh_from_db()
        self.assertTrue(note.is_read)
        self.assertEqual(note.updated_at, before)

    def test_mark_read_cannot_touch_someone_elses_notification(self):
        response = self.client.post(
            reverse("organizer-notification-mark-read"), {"ids": [self.other_note.id]}, format="json"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"]["updated"], 0)
        self.other_note.refresh_from_db()
        self.assertFalse(self.other_note.is_read)

    def test_mark_read_needs_a_choice(self):
        response = self.client.post(reverse("organizer-notification-mark-read"), {}, format="json")

        self.assertEqual(response.status_code, 400)

    def test_must_be_signed_in(self):
        response = APIClient().get(reverse("organizer-notification-list"))

        self.assertIn(response.status_code, (401, 403))

    def test_guest_list_exposes_the_reason(self):
        response = self.client.get(reverse("guest-list-create", args=[self.event.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"][0]["decline_reason"], "Exam")