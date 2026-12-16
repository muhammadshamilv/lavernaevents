"""The guest's "don't contact me again" switch on the invitation page."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from common.testing import future_date
from common.throttling import VIEW_RULES
from events.models import Event
from guests.models import Guest
from invitations.models import Invitation, InvitationTemplate


class GuestOptOutTests(TestCase):
    def setUp(self):
        organizer = get_user_model().objects.create_user(
            mobile_number="9000001301", password="Strong@Pass91", full_name="Org", email="o1301@example.com",
        )
        self.event = Event.objects.create(
            organizer=organizer, name="Party", event_type="BIRTHDAY",
            event_date=future_date(), event_time="18:00", status="PUBLISHED",
        )
        template = InvitationTemplate.objects.create(name="Plain", channel="SMS", body_text="Hi")
        self.guest = Guest.objects.create(event=self.event, name="Asha", mobile_number="9000001302")
        Invitation.objects.create(event=self.event, guest=self.guest, template=template, response_token="tok-optout")
        self.client = APIClient()

    def opt_out(self, body=None, token="tok-optout"):
        return self.client.post(reverse("invitation-opt-out", args=[token]), body or {}, format="json")

    def test_opting_out_is_recorded_and_shown_on_the_page(self):
        response = self.opt_out()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["data"]["contact_opted_out"])
        self.assertEqual(response["Cache-Control"], "no-store")
        self.guest.refresh_from_db()
        self.assertIsNotNone(self.guest.contact_opt_out_at)

        page = self.client.get(reverse("invitation-response", args=["tok-optout"]))
        self.assertTrue(page.data["data"]["contact_opted_out"])

    def test_opting_out_twice_keeps_the_first_time(self):
        self.opt_out()
        self.guest.refresh_from_db()
        first = self.guest.contact_opt_out_at

        self.opt_out({"opt_out": True})

        self.guest.refresh_from_db()
        self.assertEqual(self.guest.contact_opt_out_at, first)

    def test_the_guest_can_take_it_back(self):
        self.opt_out()

        response = self.opt_out({"opt_out": False})

        self.assertFalse(response.data["data"]["contact_opted_out"])
        self.guest.refresh_from_db()
        self.assertIsNone(self.guest.contact_opt_out_at)

    def test_works_after_the_event_is_cancelled(self):
        Event.objects.filter(pk=self.event.pk).update(status="CANCELLED")

        self.assertEqual(self.opt_out().status_code, 200)

    def test_unknown_token_is_404_and_changes_nothing(self):
        self.assertEqual(self.opt_out(token="not-a-real-token").status_code, 404)
        self.guest.refresh_from_db()
        self.assertIsNone(self.guest.contact_opt_out_at)

    def test_bad_value_is_400(self):
        self.assertEqual(self.opt_out({"opt_out": "maybe"}).status_code, 400)

    def test_opting_out_does_not_change_the_rsvp(self):
        self.opt_out()
        self.guest.refresh_from_db()

        self.assertEqual(self.guest.response_status, "PENDING")

    def test_is_rate_limited_like_the_other_guest_pages(self):
        self.assertEqual(VIEW_RULES["InvitationOptOutView"], (("guest_public", "ip"),))
