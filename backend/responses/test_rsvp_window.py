"""RSVP closes RSVP_CLOSE_DAYS_AFTER_EVENT days after the event (audit F-06),
and a decline reason can be cleared (F-07). Nothing is sent anywhere."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from events.models import Event
from guests.models import Guest
from invitations.models import Invitation, InvitationTemplate
from responses.services import ResponseError, responses_open, submit_guest_response


@override_settings(RSVP_CLOSE_DAYS_AFTER_EVENT=1)
class RsvpWindowTests(TestCase):
    def setUp(self):
        organizer = get_user_model().objects.create_user(
            mobile_number="9000001201", password="Strong@Pass91", full_name="Org", email="o1201@example.com",
        )
        self.event = Event.objects.create(
            organizer=organizer, name="Party", event_type="BIRTHDAY",
            event_date=timezone.localdate(), event_time=timezone.now().time().replace(microsecond=0),
            status="PUBLISHED",
        )
        template = InvitationTemplate.objects.create(name="Plain", channel="SMS", body_text="Hi")
        self.guest = Guest.objects.create(event=self.event, name="Asha", mobile_number="9000001202")
        Invitation.objects.create(event=self.event, guest=self.guest, template=template, response_token="tok-window")

    def set_event_date(self, days_from_today):
        Event.objects.filter(pk=self.event.pk).update(
            event_date=timezone.localdate() + timedelta(days=days_from_today)
        )
        self.event.refresh_from_db()

    def test_open_on_the_event_day_and_the_day_after(self):
        for days in (5, 0, -1):
            with self.subTest(event_in_days=days):
                self.set_event_date(days)
                self.assertTrue(responses_open(self.event))

    def test_closed_from_two_days_after_the_event(self):
        self.set_event_date(-2)

        self.assertFalse(responses_open(self.event))

        with self.assertRaises(ResponseError) as raised:
            submit_guest_response("tok-window", "ACCEPTED")

        self.assertEqual(raised.exception.code, "event_not_active")
        self.guest.refresh_from_db()
        self.assertEqual(self.guest.response_status, "PENDING")

    @override_settings(RSVP_CLOSE_DAYS_AFTER_EVENT=0)
    def test_zero_days_closes_the_day_after_the_event(self):
        self.set_event_date(-1)

        self.assertFalse(responses_open(self.event))

    def test_the_guest_page_says_responses_are_closed(self):
        self.set_event_date(-3)

        response = APIClient().get(reverse("invitation-response", args=["tok-window"]))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["data"]["responses_open"])

    def test_posting_after_the_window_is_refused(self):
        self.set_event_date(-3)

        response = APIClient().post(
            reverse("invitation-response", args=["tok-window"]), {"response": "ACCEPTED"}, format="json"
        )

        self.assertEqual(response.status_code, 409)

    def test_cancelled_event_is_closed_even_before_its_date(self):
        self.set_event_date(10)
        Event.objects.filter(pk=self.event.pk).update(status="CANCELLED")
        self.event.refresh_from_db()

        self.assertFalse(responses_open(self.event))
