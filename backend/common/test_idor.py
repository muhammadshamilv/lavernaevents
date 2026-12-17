"""Phase 5A: cross-tenant (IDOR) matrix.

Organizer A owns one of everything. Organizer B, a photographer without a
grant and an anonymous caller then hit every owner-scoped route with A's ids.
B must get 404 (never A's data, never a change to A's data); the others must
be refused. The route table below is checked against the URL configuration,
so a NEW owner-scoped route that is not listed here fails the suite.
"""

from datetime import time, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import TestCase
from django.urls import get_resolver, reverse
from django.utils import timezone
from rest_framework.test import APIClient

from common.models import PaymentProvider
from events.models import Event
from gallery.models import GalleryMedia
from guests.models import Guest, GuestCategory
from invitations.models import (
    Invitation,
    InvitationTemplate,
    PendingWhatsAppReminder,
    ReminderSchedule,
)
from memberships.models import MembershipPlan, Subscription
from memberships.topup_models import TopupPack, TopupPurchase
from notifications.models import NotificationLog, OrganizerNotification
from payments.models import Payment
from photographers.models import PhotographerEventAccess
from qr_codes.models import EventQRCode
from users.models import User

PASSWORD = "Strong@Pass91"
ORIGIN = {"HTTP_ORIGIN": "http://testserver"}


def make_user(mobile, role="ORGANIZER"):
    user = User.objects.create_user(
        mobile_number=mobile, password=PASSWORD, full_name=f"User {mobile}", email=f"u{mobile}@x.test", role=role,
    )
    user.is_verified = True
    user.save()
    return user


class IdorFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cache.clear()
        cls.plan = MembershipPlan.objects.create(
            name="Gold", slug="gold", price=Decimal("999.00"), duration_days=30, total_invitations=1000,
            gallery_enabled=True, qr_code_enabled=True, photographer_access_enabled=True,
        )
        cls.a = make_user("9000050001")
        cls.b = make_user("9000050002")
        cls.photographer = make_user("9000050003", role="PHOTOGRAPHER")
        cls.stranger_photographer = make_user("9000050004", role="PHOTOGRAPHER")

        for user in (cls.a, cls.b):
            Subscription.objects.create(
                user=user, plan=cls.plan, status=Subscription.Status.ACTIVE,
                expires_at=timezone.now() + timedelta(days=20),
            )

        cls.event = Event.objects.create(
            organizer=cls.a, name="A Wedding", event_type="WEDDING", venue_name="Hall",
            event_date=timezone.localdate() + timedelta(days=20), event_time=time(10, 0),
        )
        cls.category = GuestCategory.objects.create(event=cls.event, name="Family")
        cls.guest = Guest.objects.create(
            event=cls.event, name="Secret Guest", mobile_number="9876500001", category=cls.category,
        )
        cls.platform_template = InvitationTemplate.objects.create(name="P", channel="SMS", body_text="Hi {name}")
        cls.custom_template = InvitationTemplate.objects.create(
            name="Mine", channel="EMAIL", body_text="Hi", owner=cls.a, is_custom=True,
        )
        cls.invitation = Invitation.objects.create(
            event=cls.event, guest=cls.guest, template=cls.platform_template, response_token="a" * 32,
        )
        cls.log = NotificationLog.objects.create(
            invitation=cls.invitation, guest=cls.guest, channel="WHATSAPP", status="FAILED",
        )
        cls.schedule = ReminderSchedule.objects.create(event=cls.event, category=cls.category, delay_hours=24)
        cls.pending = PendingWhatsAppReminder.objects.create(
            event=cls.event, guest=cls.guest, schedule=cls.schedule, due_at=timezone.now(),
        )
        cls.media = GalleryMedia.objects.create(
            event=cls.event, media_type="IMAGE", file=ContentFile(b"x", name="m.jpg"),
            thumbnail=ContentFile(b"x", name="t.jpg"), uploaded_by=cls.a,
        )
        cls.qr = EventQRCode.objects.create(event=cls.event)
        cls.grant = PhotographerEventAccess.objects.create(
            event=cls.event, photographer=cls.photographer, granted_by=cls.a,
        )
        OrganizerNotification.objects.create(
            organizer=cls.a, event=cls.event, guest=cls.guest, kind="DECLINE_REASON", message="private reason",
        )
        cls.payment = Payment.objects.create(
            user=cls.a, plan=cls.plan, provider=PaymentProvider.RAZORPAY, provider_order_id="order_A",
            amount=Decimal("999.00"), status=Payment.Status.PAID,
        )
        pack = TopupPack.objects.create(name="Pack", kind="INVITATIONS", quantity=10, price=Decimal("100"))
        cls.topup = TopupPurchase.objects.create(
            user=cls.a, pack=pack, provider=PaymentProvider.RAZORPAY, provider_order_id="order_TA",
            amount=Decimal("100"),
        )

    def client_for(self, user):
        client = APIClient()

        if user is not None:
            client.force_authenticate(user)

        return client


E = lambda: IdorFixture.event.pk  # noqa: E731 - evaluated lazily, after setUpTestData


# (name, kwargs-from-fixture, methods, body) for every owner-scoped route.
# kwargs values are attribute names on the fixture class.
OWNER_ROUTES = [
    ("event-detail", {"pk": "event"}, ["GET", "PATCH", "DELETE"], {"name": "Hacked"}),
    ("guest-list-create", {"event_pk": "event"}, ["GET", "POST"], {"name": "X", "mobile_number": "9876500009"}),
    ("guest-detail", {"event_pk": "event", "guest_pk": "guest"}, ["GET", "PATCH", "DELETE"], {"name": "Hacked"}),
    ("guest-import-csv", {"event_pk": "event"}, ["POST"], {}),
    ("guest-import-contacts", {"event_pk": "event"}, ["POST"], {"contacts": []}),
    ("guest-export-csv", {"event_pk": "event"}, ["GET"], None),
    ("guest-category-list-create", {"event_pk": "event"}, ["GET", "POST"], {"name": "Hacked"}),
    ("guest-category-detail", {"event_pk": "event", "category_pk": "category"}, ["PATCH", "DELETE"], {"name": "H"}),
    ("invitation-preview", {"event_pk": "event"}, ["POST"], {}),
    ("event-standard-defaults", {"event_pk": "event"}, ["GET"], None),
    ("event-invitation-list", {"event_pk": "event"}, ["GET"], None),
    ("reminder-schedule-list-create", {"event_pk": "event"}, ["GET", "POST"], {"delay_hours": 12}),
    ("reminder-schedule-detail", {"event_pk": "event", "schedule_pk": "schedule"}, ["DELETE"], None),
    ("invitation-report", {"event_id": "event"}, ["GET"], None),
    ("invitation-report-adjustments", {"event_id": "event"}, ["PUT", "DELETE"], {"adjustments": []}),
    ("invitation-report-pdf", {"event_id": "event"}, ["GET"], None),
    ("send-invitation", {"event_pk": "event"}, ["POST"], {"guest_id": "guest", "channel": "SMS"}),
    ("send-invitations-bulk", {"event_pk": "event"}, ["POST"], {"channel": "SMS"}),
    ("send-reminder", {"event_pk": "event"}, ["POST"], {"guest_id": "guest", "channel": "SMS"}),
    ("mark-whatsapp-sent", {"log_pk": "log"}, ["POST"], {}),
    ("retry-notification", {"log_pk": "log"}, ["POST"], {}),
    ("event-notification-logs", {"event_pk": "event"}, ["GET"], None),
    ("send-pending-whatsapp-reminder", {"pending_pk": "pending"}, ["POST"], {}),
    ("event-dashboard", {"event_pk": "event"}, ["GET"], None),
    ("event-dashboard-charts", {"event_pk": "event"}, ["GET"], None),
    ("event-photographer-access", {"event_pk": "event"}, ["GET", "POST"], {"mobile_number": "9000050004"}),
    ("revoke-photographer-access", {"event_pk": "event", "grant_pk": "grant"}, ["POST"], {}),
    ("event-gallery", {"event_pk": "event"}, ["GET", "POST"], {}),
    ("event-gallery-face-scan", {"event_pk": "event"}, ["GET", "POST"], {}),
    ("gallery-media-detail", {"event_pk": "event", "media_pk": "media"}, ["PATCH", "DELETE"], {"is_featured": True}),
    ("event-qr-code", {"event_pk": "event"}, ["GET", "PATCH"], {"is_active": False}),
    ("event-qr-code-png", {"event_pk": "event"}, ["GET"], None),
    ("event-qr-code-pdf", {"event_pk": "event"}, ["GET"], None),
    ("payment-status", {"session_id": "payment_order"}, ["GET"], None),
    ("topup-purchase-status", {"session_id": "topup_order"}, ["GET"], None),
    ("invitation-template-delete", {"template_pk": "custom_template"}, ["DELETE"], None),
]

# Routes that act on "the caller's own data" and take no foreign id: they must
# never show A's data to B. (name, methods)
OWN_DATA_ROUTES = [
    "event-list-create", "organizer-notification-list", "organizer-notification-unread-count",
    "payment-history", "pending-whatsapp-reminders", "gallery-overview", "invitation-template-mine",
    "organizer-overview", "organizer-invitation-overview", "active-filled-template-list",
    "my-subscription", "my-usage",
]

# Routes that are deliberately not tenant-scoped (public, auth, or platform data).
NOT_OWNER_SCOPED = {
    "health-check", "health-ready", "register", "verify-mobile", "resend-otp", "login", "token-refresh", "logout", "me",
    "delete-account", "change-password", "forgot-password", "reset-password",
    "plan-list", "plan-detail", "subscribe", "change-plan", "portal-access", "topup-pack-list",
    "create-checkout-session", "payment-verify", "razorpay-webhook", "create-topup-checkout-session",
    "invitation-template-list", "invitation-template-upload",
    "active-filled-template", "active-filled-template-preview",  # take ?event= : covered below
    "invitation-response", "invitation-calendar", "invitation-opt-out", "invitation-share",
    "my-photographer-events", "scanned-event", "guest-selfie-match", "guest-media-download", "reviews-public",
    "organizer-notification-mark-read",  # acts on the caller's own rows: covered below
}


def _all_route_names():
    """Names of every API route except Django admin and the admin portal (the
    latter has its own role audit in common/tests.py)."""

    from django.conf import settings

    skipped = (settings.DJANGO_ADMIN_URL, "api/admin-panel/")
    names = set()

    def walk(patterns, prefix=""):
        for pattern in patterns:
            here = prefix + str(pattern.pattern)

            if here.startswith(skipped):
                continue

            if hasattr(pattern, "url_patterns"):
                walk(pattern.url_patterns, here)
            elif pattern.name:
                names.add(pattern.name)

    walk(get_resolver().url_patterns)

    return names


class RouteTableIsCompleteTests(TestCase):
    def test_every_route_is_either_in_the_matrix_or_explained(self):
        listed = {r[0] for r in OWNER_ROUTES} | set(OWN_DATA_ROUTES) | NOT_OWNER_SCOPED
        unknown = _all_route_names() - listed

        self.assertEqual(unknown, set(), "Add these routes to common/test_idor.py (OWNER_ROUTES or NOT_OWNER_SCOPED).")


class CrossTenantTests(IdorFixture):
    ORDER_IDS = {"payment_order": "order_A", "topup_order": "order_TA"}

    def resolve(self, name, kwargs):
        return reverse(
            name,
            kwargs={k: self.ORDER_IDS[v] if v in self.ORDER_IDS else getattr(type(self), v).pk for k, v in kwargs.items()},
        )

    def body(self, body):
        if not body:
            return body

        return {k: (self.guest.pk if v == "guest" else v) for k, v in body.items()}

    def call(self, client, method, url, body):
        return getattr(client, method.lower())(url, self.body(body), format="json", **ORIGIN) if method != "GET" else client.get(url)

    def snapshot(self):
        return (
            Event.objects.filter(pk=self.event.pk).values_list("name", "status").get(),
            list(Guest.objects.filter(event=self.event).values_list("pk", "name")),
            list(GuestCategory.objects.filter(event=self.event).values_list("pk", "name")),
            list(GalleryMedia.objects.filter(event=self.event).values_list("pk", "is_featured")),
            list(ReminderSchedule.objects.filter(event=self.event).values_list("pk", "is_active")),
            list(PhotographerEventAccess.objects.filter(event=self.event).values_list("pk", "is_active")),
            EventQRCode.objects.filter(event=self.event).values_list("is_active", flat=True).get(),
            list(NotificationLog.objects.filter(guest=self.guest).values_list("pk", "status")),
            list(InvitationTemplate.objects.filter(owner=self.a).values_list("pk")),
            Invitation.objects.filter(event=self.event).count(),
        )

    def test_another_organizer_gets_404_on_every_route_and_changes_nothing(self):
        client = self.client_for(self.b)
        before = self.snapshot()
        problems = []

        for name, kwargs, methods, body in OWNER_ROUTES:
            url = self.resolve(name, kwargs)

            for method in methods:
                response = self.call(client, method, url, body)

                if response.status_code != 404:
                    problems.append(f"{method} {name}: {response.status_code}")

                self.assertNotIn(b"Secret Guest", response.content, f"{method} {name} leaked A's guest")
                self.assertNotIn(b"A Wedding", response.content, f"{method} {name} leaked A's event")

        self.assertEqual(problems, [])
        self.assertEqual(before, self.snapshot())

    def test_the_owner_is_not_refused_on_the_same_routes(self):
        """Guards the matrix itself: with the owner's session the same routes
        must NOT all be 404, otherwise the test above proves nothing."""

        client = self.client_for(self.a)
        not_found = [
            name for name, kwargs, methods, body in OWNER_ROUTES
            if self.call(client, methods[0], self.resolve(name, kwargs), body).status_code == 404
        ]

        self.assertEqual(not_found, [])

    def test_anonymous_callers_get_401_everywhere(self):
        client = self.client_for(None)
        problems = []

        for name, kwargs, methods, body in OWNER_ROUTES:
            for method in methods:
                status = self.call(client, method, self.resolve(name, kwargs), body).status_code

                if status != 401:
                    problems.append(f"{method} {name}: {status}")

        self.assertEqual(problems, [])

    def test_a_photographer_cannot_use_organizer_routes(self):
        client = self.client_for(self.stranger_photographer)
        # The gallery is shared with photographers who hold a grant; a
        # photographer WITHOUT one is covered in photographers/tests.py.
        problems = []

        for name, kwargs, methods, body in OWNER_ROUTES:
            for method in methods:
                status = self.call(client, method, self.resolve(name, kwargs), body).status_code

                if status not in (403, 404):
                    problems.append(f"{method} {name}: {status}")

        self.assertEqual(problems, [])

    def test_own_data_lists_show_nothing_of_a_to_b(self):
        client = self.client_for(self.b)

        for name in OWN_DATA_ROUTES:
            response = client.get(reverse(name))
            content = response.content

            self.assertEqual(response.status_code, 200, name)

            for secret in (b"Secret Guest", b"A Wedding", b"private reason", b"order_A", b"order_TA", b"Mine"):
                self.assertNotIn(secret, content, f"{name} leaked {secret!r} to another organizer")

    def test_active_template_routes_are_scoped_by_event_owner(self):
        client = self.client_for(self.b)

        for name in ("active-filled-template", "active-filled-template-preview"):
            response = client.get(reverse(name), {"event": self.event.pk})

            self.assertIn(response.status_code, (200, 404), name)
            self.assertNotIn(b"Secret Guest", response.content)

        response = client.post(
            reverse("active-filled-template"), {"event": self.event.pk, "template_id": self.platform_template.pk,
                                                 "fields": {}}, format="json", **ORIGIN,
        )
        self.assertIn(response.status_code, (400, 404))

    def test_marking_notifications_read_only_touches_the_callers_rows(self):
        OrganizerNotification.objects.filter(organizer=self.a).update(is_read=False)
        client = self.client_for(self.b)

        client.post(reverse("organizer-notification-mark-read"), {"all": True}, format="json", **ORIGIN)

        self.assertFalse(OrganizerNotification.objects.filter(organizer=self.a, is_read=True).exists())

    def test_deleting_a_template_of_another_organizer_is_a_404_and_keeps_it(self):
        client = self.client_for(self.b)

        response = client.delete(reverse("invitation-template-delete", kwargs={"template_pk": self.custom_template.pk}), **ORIGIN)

        self.assertEqual(response.status_code, 404)
        self.assertTrue(InvitationTemplate.objects.filter(pk=self.custom_template.pk).exists())

    def test_platform_templates_cannot_be_deleted_by_an_organizer(self):
        client = self.client_for(self.a)

        response = client.delete(reverse("invitation-template-delete", kwargs={"template_pk": self.platform_template.pk}), **ORIGIN)

        self.assertEqual(response.status_code, 404)
        self.assertTrue(InvitationTemplate.objects.filter(pk=self.platform_template.pk).exists())
