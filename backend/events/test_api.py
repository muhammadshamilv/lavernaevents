"""Phase 5A: events over HTTP (create, limits, validation, status moves, delete),
and the dashboard endpoints that read them."""

from datetime import time, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from guests.models import Guest, GuestCategory
from memberships.models import MembershipPlan, Subscription
from users.models import User

from .models import Event

ORIGIN = {"HTTP_ORIGIN": "http://testserver"}


def make_user(mobile, plan=None, role="ORGANIZER"):
    user = User.objects.create_user(
        mobile_number=mobile, password="Strong@Pass91", full_name=f"User {mobile}", email=f"u{mobile}@x.test", role=role,
    )
    user.is_verified = True
    user.save()

    if plan is not None:
        Subscription.objects.create(
            user=user, plan=plan, status=Subscription.Status.ACTIVE, expires_at=timezone.now() + timedelta(days=20),
        )

    return user


def payload(**over):
    return {
        "name": "Wedding", "event_type": "WEDDING", "venue_name": "Hall",
        "event_date": (timezone.localdate() + timedelta(days=10)).isoformat(),
        "event_time": "18:00:00", **over,
    }


class EventApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.plan = MembershipPlan.objects.create(
            name="Pro", slug="pro", price=Decimal("999"), duration_days=30, event_limit=2,
        )
        self.user = make_user("9000080001", self.plan)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.list_url = reverse("event-list-create")

    def create(self, **over):
        return self.client.post(self.list_url, payload(**over), format="json", **ORIGIN)

    def test_create_starts_with_default_guest_categories_and_is_owned_by_the_caller(self):
        response = self.create()

        self.assertEqual(response.status_code, 201)
        event = Event.objects.get()
        self.assertEqual(event.organizer, self.user)
        self.assertTrue(GuestCategory.objects.filter(event=event).exists())

    def test_organizer_field_in_the_body_is_ignored(self):
        other = make_user("9000080002", self.plan)

        self.create(organizer=other.pk)

        self.assertEqual(Event.objects.get().organizer, self.user)

    def test_the_plan_event_limit_is_enforced(self):
        self.assertEqual(self.create(name="One").status_code, 201)
        self.assertEqual(self.create(name="Two").status_code, 201)

        response = self.create(name="Three")

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["errors"]["event"][0][:11], "Event limit")
        self.assertEqual(Event.objects.count(), 2)

    def test_cancelled_events_do_not_count_and_uncancelling_rechecks_the_limit(self):
        first = Event.objects.get(pk=self.create(name="One").json()["data"]["id"])
        self.create(name="Two")
        Event.objects.filter(pk=first.pk).update(status=Event.Status.CANCELLED)

        self.assertEqual(self.create(name="Three").status_code, 201)  # slot freed by the cancelled one

        response = self.client.patch(
            reverse("event-detail", args=[first.pk]), {"status": "PUBLISHED"}, format="json", **ORIGIN,
        )

        self.assertNotEqual(response.status_code, 200)
        first.refresh_from_db()
        self.assertEqual(first.status, Event.Status.CANCELLED)

    def test_no_plan_cannot_create(self):
        Subscription.objects.filter(user=self.user).delete()

        self.assertNotEqual(self.create().status_code, 201)
        self.assertFalse(Event.objects.exists())

    def test_validation(self):
        past = (timezone.localdate() - timedelta(days=1)).isoformat()
        cases = [
            {"name": "   "},
            {"event_date": past},
            {"event_type": "NOPE"},
            {"event_type": "CUSTOM"},  # needs a label
            {"event_end_time": "18:00:00"},  # same as start
            {"event_end_time": "10:00:00"},  # before start, not overnight
            {"google_maps_link": "javascript:alert(1)"},
            {"status": "COMPLETED"},  # a new event is Draft or Published
        ]

        for over in cases:
            self.assertEqual(self.create(**over).status_code, 400, over)

        self.assertFalse(Event.objects.exists())

    def test_an_overnight_end_time_is_fine(self):
        self.assertEqual(self.create(event_end_time="01:00:00").status_code, 201)

    def test_detail_update_and_status_moves(self):
        event_id = self.create().json()["data"]["id"]
        url = reverse("event-detail", args=[event_id])

        self.assertEqual(self.client.get(url).json()["data"]["name"], "Wedding")
        self.assertEqual(self.client.patch(url, {"name": "Renamed"}, format="json", **ORIGIN).status_code, 200)
        self.assertEqual(self.client.patch(url, {"status": "PUBLISHED"}, format="json", **ORIGIN).status_code, 200)
        self.assertEqual(self.client.patch(url, {"status": "COMPLETED"}, format="json", **ORIGIN).status_code, 200)
        # COMPLETED may only go back to PUBLISHED.
        self.assertEqual(self.client.patch(url, {"status": "DRAFT"}, format="json", **ORIGIN).status_code, 400)
        self.assertEqual(self.client.patch(url, {"status": "CANCELLED"}, format="json", **ORIGIN).status_code, 400)
        self.assertEqual(Event.objects.get().name, "Renamed")

    def test_the_past_date_rule_does_not_block_editing_an_old_event(self):
        event = Event.objects.create(
            organizer=self.user, name="Old", event_type="WEDDING", venue_name="H",
            event_date=timezone.localdate() - timedelta(days=3), event_time=time(10, 0), status="PUBLISHED",
        )

        response = self.client.patch(
            reverse("event-detail", args=[event.pk]), {"status": "COMPLETED"}, format="json", **ORIGIN,
        )

        self.assertEqual(response.status_code, 200)

    def test_delete_removes_the_event_and_its_guests(self):
        event = Event.objects.get(pk=self.create().json()["data"]["id"])
        Guest.objects.create(event=event, name="G", mobile_number="9876500001")

        self.assertEqual(self.client.delete(reverse("event-detail", args=[event.pk]), **ORIGIN).status_code, 200)

        self.assertFalse(Event.objects.exists())
        self.assertFalse(Guest.objects.exists())
        self.assertEqual(self.client.get(reverse("event-detail", args=[event.pk])).status_code, 404)

    def test_list_filters_search_and_paging(self):
        self.create(name="Alpha Wedding")
        self.create(name="Beta Birthday", event_type="BIRTHDAY")

        names = lambda **q: [e["name"] for e in self.client.get(self.list_url, q).json()["data"]]  # noqa: E731

        self.assertEqual(len(names()), 2)
        self.assertEqual(names(search="alpha"), ["Alpha Wedding"])
        self.assertEqual(names(event_type="BIRTHDAY"), ["Beta Birthday"])
        self.assertEqual(names(status="CANCELLED"), [])
        self.assertEqual(len(names(when="upcoming")), 2)
        self.assertEqual(names(when="past"), [])
        self.assertEqual(self.client.get(self.list_url, {"page_size": "2"}).status_code, 200)

    def test_a_photographer_cannot_create_events(self):
        photographer = make_user("9000080003", role="PHOTOGRAPHER")
        client = APIClient()
        client.force_authenticate(photographer)

        self.assertEqual(client.post(self.list_url, payload(), format="json", **ORIGIN).status_code, 403)

    def test_a_search_term_is_treated_as_text_not_a_query(self):
        self.create(name="Alpha")

        for term in ("'; DROP TABLE events_event; --", "%", "_", "a" * 500):
            self.assertEqual(self.client.get(self.list_url, {"search": term}).status_code, 200)

        self.assertEqual(Event.objects.count(), 1)


class DashboardApiTests(TestCase):
    def setUp(self):
        cache.clear()
        plan = MembershipPlan.objects.create(name="Pro", slug="pro", price=Decimal("999"), duration_days=30)
        self.user = make_user("9000080011", plan)
        self.other = make_user("9000080012", plan)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.event = Event.objects.create(
            organizer=self.user, name="Mine", event_type="WEDDING", venue_name="H",
            event_date=timezone.localdate() + timedelta(days=4), event_time=time(10, 0),
        )
        Guest.objects.create(event=self.event, name="A", mobile_number="9876500011", response_status="ACCEPTED", family_member_count=3)
        Guest.objects.create(event=self.event, name="B", mobile_number="9876500012", response_status="REJECTED")
        Guest.objects.create(event=self.event, name="C", mobile_number="9876500013")

    def test_event_dashboard_counts(self):
        data = self.client.get(reverse("event-dashboard", args=[self.event.pk])).json()["data"]

        self.assertEqual(data["total_guests"], 3)
        self.assertEqual(data["accepted_count"], 1)
        self.assertEqual(data["rejected_count"], 1)
        self.assertEqual(data["pending_count"], 1)
        self.assertEqual(data["response_rate"], round(2 / 3, 2))
        self.assertEqual(data["expected_attendance"], 3)

    def test_overview_counts_only_my_events(self):
        other_event = Event.objects.create(
            organizer=self.other, name="Theirs", event_type="WEDDING", venue_name="H",
            event_date=timezone.localdate() + timedelta(days=4), event_time=time(10, 0),
        )
        Guest.objects.create(event=other_event, name="Z", mobile_number="9876500099")

        data = self.client.get(reverse("organizer-overview")).json()["data"]

        self.assertEqual(data["total_events"], 1)
        self.assertEqual(data["total_guests"], 3)

    def test_charts_and_invitation_overview_answer(self):
        for name, args in (
            ("event-dashboard-charts", [self.event.pk]), ("organizer-invitation-overview", []),
        ):
            response = self.client.get(reverse(name, args=args))

            self.assertEqual(response.status_code, 200, name)
            self.assertTrue(response.json()["success"])

    def test_a_new_account_with_nothing_gets_zeros_not_errors(self):
        fresh = make_user("9000080013")
        client = APIClient()
        client.force_authenticate(fresh)

        for name in ("organizer-overview", "organizer-invitation-overview"):
            self.assertEqual(client.get(reverse(name)).status_code, 200, name)

    def test_the_dashboard_of_another_organizers_event_is_404(self):
        client = APIClient()
        client.force_authenticate(self.other)

        self.assertEqual(client.get(reverse("event-dashboard", args=[self.event.pk])).status_code, 404)
