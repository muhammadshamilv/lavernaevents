"""The organizer's manual headcount changes on the invitation report.

The guest list must never change; adjustments only layer on top.
Run:  python manage.py test invitations.test_report_adjustments --settings=config.test_settings
"""

from datetime import date, time

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from events.models import Event
from guests.models import Guest, GuestCategory

from .models import ReportCountAdjustment
from .report_pdf import render_report_pdf
from .reports import (
    ReportAdjustmentError,
    build_full_report,
    reset_report_adjustments,
    set_report_adjustments,
)


def make_organizer(number: str):
    user = get_user_model().objects.create_user(
        mobile_number=number, password="Strong@Pass91", full_name="Org", email=f"{number}@example.com",
    )
    user.role = "ORGANIZER"
    user.is_verified = True
    user.save()
    return user


class ReportAdjustmentTests(TestCase):
    def setUp(self):
        self.organizer = make_organizer("9000000711")
        self.event = Event.objects.create(
            organizer=self.organizer, name="Wedding", event_type="WEDDING",
            event_date=date(2026, 12, 24), event_time=time(18, 0), status="PUBLISHED",
        )
        self.family = GuestCategory.objects.create(event=self.event, name="Family")
        self.friends = GuestCategory.objects.create(event=self.event, name="Friends")

        # Family: 4 + 3 = 7 people. Friends: 2. Uncategorized: 5.
        Guest.objects.create(event=self.event, category=self.family, name="A", mobile_number="919000001001", family_member_count=4)
        Guest.objects.create(event=self.event, category=self.family, name="B", mobile_number="919000001002", family_member_count=3)
        Guest.objects.create(event=self.event, category=self.friends, name="C", mobile_number="919000001003", family_member_count=2)
        Guest.objects.create(event=self.event, name="D", mobile_number="919000001004", family_member_count=5)

    def row(self, report, category_id):
        return next(item for item in report["category_breakdown"] if item["category_id"] == category_id)

    def test_without_adjustments_adjusted_equals_real(self):
        report = build_full_report(self.event)

        self.assertEqual(report["total_expected_headcount"], 14)
        self.assertEqual(report["total_expected_headcount_adjusted"], 14)
        self.assertEqual(report["total_adjustment"], 0)
        self.assertFalse(report["has_adjustments"])
        self.assertEqual(self.row(report, self.family.id)["headcount_actual"], 7)

    def test_adding_people_changes_the_report_but_not_the_guests(self):
        guests_before = list(Guest.objects.values_list("id", "family_member_count"))

        set_report_adjustments(self.event, [{"category_id": self.family.id, "delta": 5, "note": "cousins"}])
        report = build_full_report(self.event)

        family = self.row(report, self.family.id)
        self.assertEqual(family["headcount_actual"], 7)
        self.assertEqual(family["headcount_adjustment"], 5)
        self.assertEqual(family["headcount_adjusted"], 12)
        self.assertEqual(family["adjustment_note"], "cousins")
        self.assertEqual(report["total_expected_headcount"], 14)        # real figure kept
        self.assertEqual(report["total_expected_headcount_adjusted"], 19)
        self.assertEqual(report["total_adjustment"], 5)
        self.assertTrue(report["has_adjustments"])
        self.assertEqual(list(Guest.objects.values_list("id", "family_member_count")), guests_before)

    def test_reducing_people(self):
        set_report_adjustments(self.event, [{"category_id": self.friends.id, "delta": -1}])

        self.assertEqual(build_full_report(self.event)["total_expected_headcount_adjusted"], 13)

    def test_saving_again_replaces_and_zero_removes(self):
        set_report_adjustments(self.event, [{"category_id": self.family.id, "delta": 5}])
        set_report_adjustments(self.event, [{"category_id": self.family.id, "delta": 2}])
        self.assertEqual(ReportCountAdjustment.objects.count(), 1)
        self.assertEqual(self.row(build_full_report(self.event), self.family.id)["headcount_adjusted"], 9)

        set_report_adjustments(self.event, [{"category_id": self.family.id, "delta": 0}])
        self.assertEqual(ReportCountAdjustment.objects.count(), 0)

    def test_uncategorized_bucket_can_be_adjusted(self):
        set_report_adjustments(self.event, [{"category_id": None, "delta": 3}])
        set_report_adjustments(self.event, [{"category_id": None, "delta": 4}])

        self.assertEqual(ReportCountAdjustment.objects.filter(category__isnull=True).count(), 1)
        self.assertEqual(self.row(build_full_report(self.event), None)["headcount_adjusted"], 9)

    def test_cannot_go_below_zero(self):
        with self.assertRaises(ReportAdjustmentError) as raised:
            set_report_adjustments(self.event, [{"category_id": self.friends.id, "delta": -3}])

        self.assertEqual(raised.exception.code, "below_zero")
        self.assertEqual(ReportCountAdjustment.objects.count(), 0)

    def test_one_bad_row_saves_nothing(self):
        with self.assertRaises(ReportAdjustmentError):
            set_report_adjustments(
                self.event,
                [
                    {"category_id": self.family.id, "delta": 5},
                    {"category_id": self.friends.id, "delta": -9},
                ],
            )

        self.assertEqual(ReportCountAdjustment.objects.count(), 0)

    def test_a_category_from_another_event_is_refused(self):
        other_event = Event.objects.create(
            organizer=self.organizer, name="Other", event_type="BIRTHDAY",
            event_date=date(2026, 12, 25), event_time=time(18, 0), status="PUBLISHED",
        )
        foreign = GuestCategory.objects.create(event=other_event, name="Foreign")

        with self.assertRaises(ReportAdjustmentError) as raised:
            set_report_adjustments(self.event, [{"category_id": foreign.id, "delta": 1}])

        self.assertEqual(raised.exception.code, "invalid_category")

    def test_the_same_category_twice_is_refused(self):
        with self.assertRaises(ReportAdjustmentError) as raised:
            set_report_adjustments(
                self.event,
                [{"category_id": self.family.id, "delta": 1}, {"category_id": self.family.id, "delta": 2}],
            )

        self.assertEqual(raised.exception.code, "duplicate_category")

    def test_reset_removes_everything(self):
        set_report_adjustments(
            self.event,
            [{"category_id": self.family.id, "delta": 5}, {"category_id": None, "delta": 1}],
        )

        self.assertEqual(reset_report_adjustments(self.event), 2)
        self.assertEqual(build_full_report(self.event)["total_adjustment"], 0)

    def test_removing_guests_never_shows_a_negative_category(self):
        set_report_adjustments(self.event, [{"category_id": self.friends.id, "delta": -2}])
        Guest.objects.filter(category=self.friends).delete()

        self.assertEqual(self.row(build_full_report(self.event), self.friends.id)["headcount_adjusted"], 0)

    def test_pdf_still_builds_with_adjustments(self):
        set_report_adjustments(self.event, [{"category_id": self.family.id, "delta": 5}])

        pdf = render_report_pdf(build_full_report(self.event))

        self.assertTrue(pdf.startswith(b"%PDF"))


class ReportAdjustmentApiTests(TestCase):
    def setUp(self):
        self.organizer = make_organizer("9000000721")
        self.event = Event.objects.create(
            organizer=self.organizer, name="Wedding", event_type="WEDDING",
            event_date=date(2026, 12, 24), event_time=time(18, 0), status="PUBLISHED",
        )
        self.family = GuestCategory.objects.create(event=self.event, name="Family")
        Guest.objects.create(event=self.event, category=self.family, name="A", mobile_number="919000002001", family_member_count=4)

        self.client = APIClient()
        self.client.force_authenticate(self.organizer)
        self.url = reverse("invitation-report-adjustments", args=[self.event.pk])

    def test_put_saves_and_returns_the_refreshed_report(self):
        response = self.client.put(
            self.url, {"adjustments": [{"category_id": self.family.id, "delta": 6, "note": "relatives"}]}, format="json"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"]["total_expected_headcount_adjusted"], 10)

    def test_put_below_zero_is_a_400(self):
        response = self.client.put(
            self.url, {"adjustments": [{"category_id": self.family.id, "delta": -9}]}, format="json"
        )

        self.assertEqual(response.status_code, 400)

    def test_delete_resets(self):
        set_report_adjustments(self.event, [{"category_id": self.family.id, "delta": 6}])

        response = self.client.delete(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"]["total_adjustment"], 0)

    def test_another_organizer_gets_404_and_changes_nothing(self):
        intruder = APIClient()
        intruder.force_authenticate(make_organizer("9000000722"))

        response = intruder.put(
            self.url, {"adjustments": [{"category_id": self.family.id, "delta": 6}]}, format="json"
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(ReportCountAdjustment.objects.count(), 0)

    def test_the_report_endpoint_carries_the_new_fields(self):
        response = self.client.get(reverse("invitation-report", args=[self.event.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertIn("total_expected_headcount_adjusted", response.data["data"])
        self.assertIn("headcount_adjusted", response.data["data"]["category_breakdown"][0])