"""F14: upserts that a concurrent request could collide with no longer end
in an IntegrityError (500)."""

from unittest import mock

from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from common.testing import future_date
from events.models import Event
from guests.models import Guest, GuestCategory

from .models import PendingWhatsAppReminder, ReminderSchedule, ReportCountAdjustment
from .reports import set_report_adjustments
from .services import upsert_reminder_schedule


class UpsertTests(TestCase):
    def setUp(self):
        self.organizer = get_user_model().objects.create_user(
            mobile_number="9000001501", password="Strong@Pass91", full_name="Org", email="o1501@example.com",
        )
        self.organizer.role = "ORGANIZER"
        self.organizer.is_verified = True
        self.organizer.save()
        self.event = Event.objects.create(
            organizer=self.organizer, name="Party", event_type="BIRTHDAY",
            event_date=future_date(), event_time="18:00", status="PUBLISHED",
        )
        self.category = GuestCategory.objects.create(event=self.event, name="Family")
        self.guest = Guest.objects.create(
            event=self.event, name="Asha", mobile_number="9000001502", category=self.category, family_member_count=3,
        )

    def test_schedule_upsert_replaces_the_active_one(self):
        upsert_reminder_schedule(self.event, 24, category=self.category)
        upsert_reminder_schedule(self.event, 48, category=self.category)

        active = ReminderSchedule.objects.filter(category=self.category, is_active=True)
        self.assertEqual(list(active.values_list("delay_hours", flat=True)), [48])

    def test_schedule_upsert_survives_a_concurrent_create(self):
        real_create = ReminderSchedule.objects.create
        calls = {"n": 0}

        def racing_create(**kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                # Another request created the active row first.
                real_create(**{**kwargs, "delay_hours": 12})
                raise IntegrityError("duplicate active schedule")
            return real_create(**kwargs)

        with mock.patch.object(ReminderSchedule.objects, "create", side_effect=racing_create):
            schedule = upsert_reminder_schedule(self.event, 24, guest=self.guest)

        self.assertEqual(schedule.delay_hours, 24)
        self.assertEqual(ReminderSchedule.objects.filter(guest=self.guest, is_active=True).count(), 1)

    def test_report_adjustment_survives_a_concurrent_create(self):
        from django.db.models.query import QuerySet

        # Another tab committed its row just after our first update looked
        # (so that update matched nothing) and before our create.
        ReportCountAdjustment.objects.create(event=self.event, category=self.category, delta=1, note="other tab")
        real_update = QuerySet.update
        calls = {"n": 0}

        def first_update_misses(queryset, **kwargs):
            calls["n"] += 1
            if queryset.model is ReportCountAdjustment and calls["n"] == 1:
                return 0
            return real_update(queryset, **kwargs)

        with mock.patch.object(QuerySet, "update", first_update_misses):
            set_report_adjustments(self.event, [{"category_id": self.category.pk, "delta": 2, "note": "mine"}])

        row = ReportCountAdjustment.objects.get(event=self.event, category=self.category)
        self.assertEqual((row.delta, row.note), (2, "mine"))

    def test_pending_whatsapp_reminder_for_an_opted_out_guest_is_cleared(self):
        pending = PendingWhatsAppReminder.objects.create(event=self.event, guest=self.guest, due_at=timezone.now())
        Guest.objects.filter(pk=self.guest.pk).update(contact_opt_out_at=timezone.now())
        client = APIClient()
        client.force_authenticate(self.organizer)

        response = client.post(reverse("send-pending-whatsapp-reminder", args=[pending.pk]))

        self.assertEqual(response.status_code, 409)
        self.assertFalse(PendingWhatsAppReminder.objects.filter(pk=pending.pk).exists())
