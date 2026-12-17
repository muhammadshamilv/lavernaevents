"""Phase 4 guest fixes: malformed CSV is a 400 (F-08), the plan is looked
up once per import (F-04), another tenant's category name never leaks
(F-05), and the export carries decline_reason and responded_at."""

import csv
import io
from datetime import time, timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from events.models import Event
from memberships.models import MembershipPlan, Subscription

from .models import Guest, GuestCategory
from .services import export_guests_to_csv


def organizer_with_plan(number, guest_limit=100):
    user = get_user_model().objects.create_user(
        mobile_number=number, password="Strong@Pass91", full_name="Org", email=f"{number}@example.com",
    )
    user.role = "ORGANIZER"
    user.is_verified = True
    user.save()
    plan = MembershipPlan.objects.create(
        name=f"P {number}", slug=f"p-{number}", price=Decimal("499.00"), guest_limit=guest_limit,
    )
    Subscription.objects.create(
        user=user, plan=plan, status=Subscription.Status.ACTIVE, expires_at=timezone.now() + timedelta(days=10),
    )
    return user


def make_event(organizer, name="Wedding"):
    return Event.objects.create(
        organizer=organizer, name=name, event_type="WEDDING",
        event_date=timezone.localdate() + timedelta(days=10), event_time=time(10, 0),
    )


class Phase4GuestApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.organizer = organizer_with_plan("9000007001")
        self.event = make_event(self.organizer)
        self.client = APIClient()
        self.client.force_authenticate(self.organizer)

    def import_csv(self, text):
        upload = SimpleUploadedFile("guests.csv", text.encode("utf-8"), content_type="text/csv")
        return self.client.post(f"/api/events/{self.event.pk}/guests/import-csv/", {"file": upload}, format="multipart")

    # F-08 -------------------------------------------------------------
    def test_a_huge_cell_is_400_not_500(self):
        huge = "x" * (csv.field_size_limit() + 10)
        response = self.import_csv(f"name,mobile_number\n{huge},9000007100\n")

        self.assertEqual(response.status_code, 400)
        self.assertIn("not a valid CSV", response.json()["message"])
        self.assertEqual(Guest.objects.count(), 0)

    def test_a_good_csv_still_imports(self):
        response = self.import_csv("name,mobile_number\nAsha,9000007102\nRavi,9000007103\n")

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["data"]["created_count"], 2)

    # F-04 -------------------------------------------------------------
    def test_plan_is_looked_up_once_per_csv_import(self):
        rows = "".join(f"Guest {i},90000072{i:02d}\n" for i in range(20))

        with mock.patch("guests.services.get_effective_plan", wraps=__import__("memberships.utils", fromlist=["x"]).get_effective_plan) as lookup:
            response = self.import_csv("name,mobile_number\n" + rows)

        self.assertEqual(response.json()["data"]["created_count"], 20)
        self.assertEqual(lookup.call_count, 1)

    def test_the_limit_still_stops_the_import(self):
        Subscription.objects.filter(user=self.organizer).update(plan=MembershipPlan.objects.create(
            name="Tiny", slug="tiny", price=Decimal("1.00"), guest_limit=2,
        ))
        rows = "".join(f"Guest {i},90000073{i:02d}\n" for i in range(5))

        data = self.import_csv("name,mobile_number\n" + rows).json()["data"]

        self.assertEqual(data["created_count"], 2)
        self.assertIn("Guest limit reached", data["skipped_rows"][-1]["reason"])

    def test_plan_is_looked_up_once_per_contact_import(self):
        guests = [{"name": f"C {i}", "mobile_number": f"90000074{i:02d}"} for i in range(10)]

        with mock.patch("guests.services.get_effective_plan", wraps=__import__("memberships.utils", fromlist=["x"]).get_effective_plan) as lookup:
            response = self.client.post(
                f"/api/events/{self.event.pk}/guests/import-contacts/", {"guests": guests}, format="json"
            )

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(lookup.call_count, 1)

    # F-05 -------------------------------------------------------------
    def test_contact_import_does_not_echo_another_tenants_category(self):
        other = organizer_with_plan("9000007002")
        secret = GuestCategory.objects.create(event=make_event(other), name="Secret Name")

        response = self.client.post(
            f"/api/events/{self.event.pk}/guests/import-contacts/",
            {"guests": [{"name": "A", "mobile_number": "9000007501", "category": secret.pk}]},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertNotIn("Secret Name", response.content.decode())

    def test_guest_create_answers_the_same_for_foreign_and_unknown_categories(self):
        other = organizer_with_plan("9000007003")
        foreign = GuestCategory.objects.create(event=make_event(other), name="Theirs")

        def errors(category_id):
            response = self.client.post(
                f"/api/events/{self.event.pk}/guests/",
                {"name": "A", "mobile_number": "9000007502", "category": category_id},
                format="json",
            )
            self.assertEqual(response.status_code, 400)
            return response.json()["errors"]["category"][0].replace(str(category_id), "ID")

        self.assertEqual(errors(foreign.pk), errors(999999))

    def test_guest_update_cannot_take_another_events_category(self):
        guest = Guest.objects.create(event=self.event, name="A", mobile_number="9000007503")
        other_event_category = GuestCategory.objects.create(event=make_event(self.organizer, "Other"), name="X")

        response = self.client.patch(
            f"/api/events/{self.event.pk}/guests/{guest.pk}/", {"category": other_event_category.pk}, format="json"
        )

        self.assertEqual(response.status_code, 400)

    def test_own_category_still_works(self):
        mine = GuestCategory.objects.create(event=self.event, name="Mine")

        response = self.client.post(
            f"/api/events/{self.event.pk}/guests/",
            {"name": "A", "mobile_number": "9000007504", "category": mine.pk},
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.content)


class ExportColumnsTests(TestCase):
    def test_export_has_decline_reason_and_responded_at_escaped(self):
        organizer = organizer_with_plan("9000007004")
        event = make_event(organizer)
        answered = timezone.now()
        Guest.objects.create(
            event=event, name="Asha", mobile_number="9000007601", response_status="REJECTED",
            decline_reason="=HYPERLINK(\"http://x\")", responded_at=answered,
        )
        Guest.objects.create(event=event, name="Ravi", mobile_number="9000007602")

        rows = list(csv.DictReader(io.StringIO(export_guests_to_csv(event))))

        asha = next(row for row in rows if row["name"] == "Asha")
        ravi = next(row for row in rows if row["name"] == "Ravi")
        self.assertEqual(asha["decline_reason"], "'=HYPERLINK(\"http://x\")")
        self.assertEqual(asha["responded_at"], answered.isoformat())
        self.assertEqual(ravi["decline_reason"], "")
        self.assertEqual(ravi["responded_at"], "")
