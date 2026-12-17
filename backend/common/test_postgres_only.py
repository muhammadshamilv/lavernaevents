"""Phase 5A: behaviour that SQLite cannot show. These tests need real row locks
and run only on PostgreSQL (the CI Postgres job, or locally:

    TEST_PG_HOST=127.0.0.1 TEST_PG_PORT=55432 TEST_PG_USER=... TEST_PG_PASSWORD=... \
        python manage.py test --settings=config.settings_pg_test

On SQLite they are skipped. The two schema tests run everywhere.
"""

import threading
from datetime import time, timedelta
from decimal import Decimal

from django.db import IntegrityError, connection, connections, transaction
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.utils import timezone

from events.models import Event
from events.services import EventError, create_event
from gallery.models import GalleryMedia
from guests.models import Guest
from invitations.models import ActiveFilledTemplate, Invitation, InvitationTemplate
from memberships.models import MembershipPlan, Subscription
from memberships.services import reserve_send_quota
from memberships.utils import LimitExceededError
from notifications.models import NotificationLog
from users.models import User


def make_organizer(mobile):
    user = User.objects.create_user(
        mobile_number=mobile, password="Strong@Pass91", full_name="Org", email=f"o{mobile}@x.test",
    )
    user.is_verified = True
    user.save()

    return user


def in_threads(count, work):
    """Run work(index) in `count` threads, each with its own DB connection,
    all released together. Returns the results (or the exception) per thread."""

    barrier = threading.Barrier(count)
    results = [None] * count

    def run(index):
        try:
            barrier.wait(timeout=10)
            results[index] = work(index)
        except Exception as exc:  # noqa: BLE001 - the test inspects it
            results[index] = exc
        finally:
            connections.close_all()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(count)]

    for thread in threads:
        thread.start()

    for thread in threads:
        thread.join(timeout=30)

    return results


class SchemaTests(TestCase):
    """Run on every database; on Postgres they check the real constraints."""

    def test_wa_link_holds_a_long_whatsapp_link(self):
        """The audit's top production bug: varchar(1000) rejected normal wa.me links."""

        organizer = make_organizer("9000090001")
        event = Event.objects.create(
            organizer=organizer, name="E", event_type="WEDDING",
            event_date=timezone.localdate() + timedelta(days=5), event_time=time(10, 0),
        )
        guest = Guest.objects.create(event=event, name="G", mobile_number="9876500001")
        template = InvitationTemplate.objects.create(name="P", channel="SMS", body_text="Hi")
        invitation = Invitation.objects.create(event=event, guest=guest, template=template, response_token="w" * 32)
        link = "https://wa.me/919876500001?text=" + ("%E0%B4%AE" * 600)

        log = NotificationLog.objects.create(invitation=invitation, guest=guest, channel="WHATSAPP", wa_link=link)

        log.refresh_from_db()
        self.assertGreater(len(link), 1000)
        self.assertEqual(log.wa_link, link)

    def test_one_active_template_per_event_not_per_organizer(self):
        """Migration invitations.0009: OneToOne(organizer) became FK + unique(organizer, event)."""

        organizer = make_organizer("9000090002")
        template = InvitationTemplate.objects.create(name="P", channel="SMS", body_text="Hi")
        events = [
            Event.objects.create(
                organizer=organizer, name=f"E{i}", event_type="WEDDING",
                event_date=timezone.localdate() + timedelta(days=5), event_time=time(10, 0),
            )
            for i in range(2)
        ]

        ActiveFilledTemplate.objects.create(organizer=organizer, event=events[0], template=template)
        ActiveFilledTemplate.objects.create(organizer=organizer, event=events[1], template=template)

        with self.assertRaises(IntegrityError), transaction.atomic():
            ActiveFilledTemplate.objects.create(organizer=organizer, event=events[0], template=template)

        self.assertEqual(ActiveFilledTemplate.objects.filter(organizer=organizer).count(), 2)

    def test_payment_foreign_keys_are_protected_in_the_database_layer(self):
        from payments.models import Payment

        for field in ("user", "plan"):
            self.assertEqual(Payment._meta.get_field(field).remote_field.on_delete.__name__, "PROTECT")


@skipUnlessDBFeature("has_select_for_update")
class RowLockTests(TransactionTestCase):
    """Real concurrent transactions (these need committed data, hence TransactionTestCase)."""

    def setUp(self):
        self.plan = MembershipPlan.objects.create(
            name="One", slug="one", price=Decimal("0"), event_limit=1, total_invitations=3,
        )
        self.organizer = make_organizer("9000091001")
        Subscription.objects.create(
            user=self.organizer, plan=self.plan, status=Subscription.Status.ACTIVE,
            expires_at=timezone.now() + timedelta(days=5),
        )

    def event_data(self, index):
        return {
            "name": f"Race {index}", "event_type": "WEDDING", "venue_name": "H",
            "event_date": timezone.localdate() + timedelta(days=5), "event_time": time(10, 0),
        }

    def test_parallel_event_creation_cannot_exceed_the_plan_limit(self):
        results = in_threads(6, lambda i: create_event(self.organizer, self.event_data(i)))

        created = [r for r in results if isinstance(r, Event)]
        refused = [r for r in results if isinstance(r, EventError)]

        self.assertEqual(len(created), 1, results)
        self.assertEqual(len(refused), 5, results)
        self.assertEqual(Event.objects.filter(organizer=self.organizer).count(), 1)

    def test_parallel_sends_cannot_take_more_quota_than_is_left(self):
        results = in_threads(8, lambda i: reserve_send_quota(self.organizer, "SMS", 1))

        taken = [r for r in results if not isinstance(r, Exception)]
        refused = [r for r in results if isinstance(r, LimitExceededError)]

        self.assertEqual(len(taken), 3, results)
        self.assertEqual(len(refused), 5, results)
        subscription = Subscription.objects.get(user=self.organizer)
        self.assertEqual(subscription.invitations_used, 3)

    def test_a_locked_photo_is_skipped_not_waited_for(self):
        """scan_media claims a photo with select_for_update(skip_locked): a
        second worker must move on instead of scanning the same photo."""

        event = Event.objects.create(
            organizer=self.organizer, name="E", event_type="WEDDING",
            event_date=timezone.localdate() + timedelta(days=5), event_time=time(10, 0),
        )
        media = GalleryMedia.objects.create(event=event, media_type="IMAGE", file="x.jpg", thumbnail="t.jpg")
        holder_ready = threading.Event()
        release = threading.Event()
        outcome = {}

        def holder():
            try:
                with transaction.atomic():
                    GalleryMedia.objects.select_for_update().get(pk=media.pk)
                    holder_ready.set()
                    release.wait(timeout=10)
            finally:
                connections.close_all()

        thread = threading.Thread(target=holder)
        thread.start()
        self.assertTrue(holder_ready.wait(timeout=10))

        try:
            with transaction.atomic():
                outcome["claimed"] = GalleryMedia.objects.select_for_update(skip_locked=True).filter(pk=media.pk).first()
        finally:
            release.set()
            thread.join(timeout=10)

        self.assertIsNone(outcome["claimed"])

        with transaction.atomic():
            self.assertIsNotNone(GalleryMedia.objects.select_for_update(skip_locked=True).filter(pk=media.pk).first())

    def test_database_is_postgres_when_these_run(self):
        self.assertEqual(connection.vendor, "postgresql")
