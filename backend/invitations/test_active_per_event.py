"""Phase 4 (F5-B): one active filled template per event, not per organizer.

Filling a template for a second event must not replace the first event's,
and sends for both events must work without re-confirming anything. Only
Fast2SMS's HTTP call is replaced.
"""

import os
from unittest import mock

from django.core.cache import cache
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient

from guests.models import Guest
from notifications.test_send_safety import SMS_ENV, SendFixture, make_organizer, ok_response

from .models import ActiveFilledTemplate, InvitationTemplate


class ActiveTemplatePerEventTests(TestCase):
    def setUp(self):
        cache.clear()
        self.organizer = SendFixture.make_sender("9000004001")
        self.event_a = SendFixture.make_event(self.organizer)
        self.event_b = SendFixture.make_event(self.organizer, days_ahead=40)
        # make_event fills a template for each event; start from none.
        ActiveFilledTemplate.objects.all().delete()
        self.template = InvitationTemplate.objects.create(
            name="Shared", channel="SMS", body_text="Hi {guest_name}, see you at {event_name}",
        )
        self.client = APIClient()
        self.client.force_authenticate(self.organizer)

        env = mock.patch.dict(os.environ, SMS_ENV)
        env.start()
        self.addCleanup(env.stop)
        post = mock.patch("requests.post", return_value=ok_response())
        self.post = post.start()
        self.addCleanup(post.stop)

    def fill(self, event, **standard):
        return self.client.post(
            reverse("active-filled-template"),
            {"template_id": self.template.pk, "event_id": event.pk, "standard_values": standard, "custom_values": {}},
            format="json",
        )

    def get_active(self, query=""):
        return self.client.get(reverse("active-filled-template") + query)

    def test_filling_a_second_event_keeps_the_first(self):
        self.assertEqual(self.fill(self.event_a).status_code, 200)
        self.assertEqual(self.fill(self.event_b).status_code, 200)

        rows = ActiveFilledTemplate.objects.filter(organizer=self.organizer)
        self.assertEqual(rows.count(), 2)
        self.assertEqual(set(rows.values_list("event_id", flat=True)), {self.event_a.pk, self.event_b.pk})

    def test_refilling_an_event_replaces_only_that_event(self):
        self.fill(self.event_a)
        self.fill(self.event_b)
        first_b = ActiveFilledTemplate.objects.get(event=self.event_b)

        self.assertEqual(self.fill(self.event_a, venue_name="New Hall").status_code, 200)

        self.assertEqual(ActiveFilledTemplate.objects.filter(organizer=self.organizer).count(), 2)
        self.assertEqual(ActiveFilledTemplate.objects.get(event=self.event_a).standard_values["venue_name"], "New Hall")
        self.assertEqual(ActiveFilledTemplate.objects.get(event=self.event_b).pk, first_b.pk)

    def test_get_by_event(self):
        self.fill(self.event_a)
        self.fill(self.event_b)

        self.assertEqual(self.get_active(f"?event={self.event_a.pk}").json()["data"]["event"], self.event_a.pk)
        self.assertEqual(self.get_active(f"?event={self.event_b.pk}").json()["data"]["event"], self.event_b.pk)

    def test_get_without_event_returns_the_most_recent(self):
        self.fill(self.event_b)
        self.fill(self.event_a)

        self.assertEqual(self.get_active().json()["data"]["event"], self.event_a.pk)

    def test_get_for_an_event_without_a_template_is_null(self):
        self.fill(self.event_a)

        response = self.get_active(f"?event={self.event_b.pk}")

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["data"])

    def test_bad_event_parameter_is_400(self):
        for value in ("abc", "0", "-3"):
            self.assertEqual(self.get_active(f"?event={value}").status_code, 400, value)
            response = self.client.delete(reverse("active-filled-template") + f"?event={value}")
            self.assertEqual(response.status_code, 400, value)

    def test_another_organizers_event_finds_nothing(self):
        other = SendFixture.make_sender("9000004002")
        other_event = SendFixture.make_event(other)

        response = self.get_active(f"?event={other_event.pk}")

        self.assertIsNone(response.json()["data"])
        self.client.delete(reverse("active-filled-template") + f"?event={other_event.pk}")
        self.assertTrue(ActiveFilledTemplate.objects.filter(organizer=other).exists())

    def test_list_returns_every_event(self):
        self.fill(self.event_a)
        self.fill(self.event_b)

        response = self.client.get(reverse("active-filled-template-list"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual({row["event"] for row in response.json()["data"]}, {self.event_a.pk, self.event_b.pk})

    def test_list_needs_an_organizer(self):
        self.assertEqual(APIClient().get(reverse("active-filled-template-list")).status_code, 401)

    def test_delete_by_event_removes_only_that_event(self):
        self.fill(self.event_a)
        self.fill(self.event_b)

        response = self.client.delete(reverse("active-filled-template") + f"?event={self.event_a.pk}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(ActiveFilledTemplate.objects.values_list("event_id", flat=True)), [self.event_b.pk]
        )

    def test_delete_without_event_removes_the_most_recent_only(self):
        self.fill(self.event_a)
        self.fill(self.event_b)

        self.client.delete(reverse("active-filled-template"))

        self.assertEqual(
            list(ActiveFilledTemplate.objects.values_list("event_id", flat=True)), [self.event_a.pk]
        )

    def test_preview_by_event(self):
        self.fill(self.event_a)

        found = self.client.get(reverse("active-filled-template-preview") + f"?event={self.event_a.pk}")
        missing = self.client.get(reverse("active-filled-template-preview") + f"?event={self.event_b.pk}")

        self.assertEqual(found.status_code, 200)
        self.assertIsNotNone(found.json()["data"])
        self.assertIsNone(missing.json()["data"])

    def test_sends_for_both_events_work_without_reconfirming(self):
        self.fill(self.event_a)
        self.fill(self.event_b)
        guest_a = Guest.objects.create(event=self.event_a, name="Asha", mobile_number="9000004011")
        guest_b = Guest.objects.create(event=self.event_b, name="Ravi", mobile_number="9000004012")

        sent_a = self.client.post(
            reverse("send-invitation", args=[self.event_a.pk]), {"guest_id": guest_a.pk, "channel": "SMS"}, format="json"
        )
        sent_b = self.client.post(
            reverse("send-invitation", args=[self.event_b.pk]), {"guest_id": guest_b.pk, "channel": "SMS"}, format="json"
        )

        self.assertEqual(sent_a.status_code, 201, sent_a.content)
        self.assertEqual(sent_b.status_code, 201, sent_b.content)
        self.assertEqual(self.post.call_count, 2)

    def test_send_for_an_event_without_a_template_says_so(self):
        self.fill(self.event_a)
        guest_b = Guest.objects.create(event=self.event_b, name="Ravi", mobile_number="9000004013")

        response = self.client.post(
            reverse("send-invitation", args=[self.event_b.pk]), {"guest_id": guest_b.pk, "channel": "SMS"}, format="json"
        )

        self.assertEqual(response.status_code, 409)
        self.assertIn("No template is selected for this event", response.json()["message"])
        self.post.assert_not_called()

    def test_one_row_per_organizer_and_event(self):
        ActiveFilledTemplate.objects.create(organizer=self.organizer, event=self.event_a, template=self.template)

        with self.assertRaises(IntegrityError), transaction.atomic():
            ActiveFilledTemplate.objects.create(organizer=self.organizer, event=self.event_a, template=self.template)


class ActiveTemplateMigrationTests(TransactionTestCase):
    """0009 keeps the rows written under the old one-per-organizer rule."""

    before = [("invitations", "0008_invitation_send_reminder_index")]
    after = [("invitations", "0009_active_template_per_event")]

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_existing_rows_survive(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.before)
        old_apps = executor.loader.project_state(self.before).apps

        organizer = make_organizer("9000004099")
        Event = old_apps.get_model("events", "Event")
        Template = old_apps.get_model("invitations", "InvitationTemplate")
        Active = old_apps.get_model("invitations", "ActiveFilledTemplate")
        event = Event.objects.create(
            organizer_id=organizer.pk, name="Old", event_type="BIRTHDAY", event_date="2030-01-01", event_time="18:00",
        )
        template = Template.objects.create(name="Old tpl", channel="SMS", body_text="Hi")
        row = Active.objects.create(organizer_id=organizer.pk, event_id=event.pk, template_id=template.pk)

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(self.after)
        new_apps = executor.loader.project_state(self.after).apps

        kept = new_apps.get_model("invitations", "ActiveFilledTemplate").objects.get(pk=row.pk)
        self.assertEqual((kept.organizer_id, kept.event_id), (organizer.pk, event.pk))
