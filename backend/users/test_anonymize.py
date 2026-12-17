"""Phase 5A: DPDP erasure (users/anonymize.py, `anonymize_user` command and
POST /api/auth/delete-account/). Financial records survive; personal data and
content do not; nothing refunds."""

import io
from datetime import date, time, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

from common.models import PaymentProvider
from events.models import Event
from gallery.models import GalleryMedia
from guests.models import Guest
from invitations.models import ActiveFilledTemplate, Invitation, InvitationTemplate
from memberships.models import MembershipPlan, Subscription
from memberships.topup_models import TopupPack, TopupPurchase
from notifications.models import OrganizerNotification
from payments.models import Payment
from photographers.models import PhotographerEventAccess

from .anonymize import AnonymizeError, anonymize_user
from .models import MobileOTP, User

PASSWORD = "Strong@Pass91"
ORIGIN = {"HTTP_ORIGIN": "http://testserver"}
MEMORY_STORAGE = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


def _file(name="f.jpg"):
    return ContentFile(b"x", name=name)


def make_user(mobile, role="ORGANIZER"):
    user = User.objects.create_user(
        mobile_number=mobile, password=PASSWORD, full_name="Real Name", email=f"real{mobile}@x.test", role=role,
    )
    user.is_verified = True
    user.save()
    return user


@override_settings(STORAGES=MEMORY_STORAGE)
class AnonymizeTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = make_user("9000030001")
        self.user.profile_image.save("me.jpg", _file(), save=True)
        self.profile_name = self.user.profile_image.name
        self.free = MembershipPlan.objects.create(name="Free", slug="free", price=Decimal("0"))
        self.gold = MembershipPlan.objects.create(
            name="Gold", slug="gold", price=Decimal("999.00"), duration_days=30,
        )

        self.event = Event.objects.create(
            organizer=self.user, name="Wedding", event_date=date(2030, 1, 1), event_time=time(18, 0),
            venue_name="Hall", cover_image=_file("cover.jpg"),
        )
        self.media = GalleryMedia.objects.create(
            event=self.event, media_type="IMAGE", file=_file("m.jpg"), thumbnail=_file("t.jpg"),
        )
        platform = InvitationTemplate.objects.create(name="P", channel="EMAIL", body_text="Hi")
        self.custom = InvitationTemplate.objects.create(
            name="Own", channel="EMAIL", body_text="Hi", owner=self.user, is_custom=True,
            preview_image=_file("prev.jpg"),
        )
        guest = Guest.objects.create(event=self.event, name="G", mobile_number="9876543210")
        # PROTECT: the invitation uses the organizer's own template.
        Invitation.objects.create(
            event=self.event, guest=guest, template=self.custom, response_token="t" * 32,
            image_file=_file("card.jpg"),
        )
        ActiveFilledTemplate.objects.create(organizer=self.user, event=self.event, template=platform)
        OrganizerNotification.objects.create(
            organizer=self.user, event=self.event, guest=guest, kind="DECLINE_REASON", message="m",
        )
        MobileOTP.create_for_user(self.user, purpose=MobileOTP.Purpose.VERIFY_MOBILE)

        self.payment = Payment.objects.create(
            user=self.user, plan=self.gold, provider_order_id="order_1", amount=Decimal("999.00"),
            status=Payment.Status.PAID,
        )
        pack = TopupPack.objects.create(name="Pack", kind="INVITATIONS", quantity=10, price=Decimal("100"))
        self.topup = TopupPurchase.objects.create(
            user=self.user, pack=pack, provider_order_id="order_2", amount=Decimal("100"),
        )

        self.refresh = APIClient()
        self.refresh.post(
            reverse("login"), {"mobile_number": "9000030001", "password": PASSWORD}, format="json", **ORIGIN,
        )

    def subscribe(self, plan, **extra):
        return Subscription.objects.create(
            user=self.user, plan=plan, status=Subscription.Status.ACTIVE,
            expires_at=timezone.now() + timedelta(days=10), **extra,
        )

    # -- the service -----------------------------------------------------

    def test_personal_data_is_replaced_and_login_is_impossible(self):
        anonymize_user(self.user)
        self.user.refresh_from_db()

        self.assertIsNotNone(self.user.anonymized_at)
        self.assertEqual(self.user.full_name, "Deleted user")
        self.assertNotIn("real", self.user.email)
        self.assertTrue(self.user.email.endswith("@anonymized.invalid"))
        self.assertNotIn("9000030001", self.user.mobile_number)
        self.assertFalse(self.user.is_active)
        self.assertFalse(self.user.has_usable_password())
        self.assertFalse(self.user.profile_image)

        login = APIClient().post(
            reverse("login"), {"mobile_number": "9000030001", "password": PASSWORD}, format="json", **ORIGIN,
        )
        self.assertEqual(login.status_code, 401)

    def test_content_and_files_are_removed(self):
        names = [
            self.event.cover_image.name, self.media.file.name, self.media.thumbnail.name,
            self.custom.preview_image.name, self.profile_name,
            Invitation.objects.get().image_file.name,
        ]

        with self.captureOnCommitCallbacks(execute=True):
            summary = anonymize_user(self.user)

        self.assertEqual(summary["events"], 1)
        self.assertFalse(Event.objects.filter(organizer=self.user).exists())
        self.assertFalse(GalleryMedia.objects.exists())
        self.assertFalse(Guest.objects.exists())
        self.assertFalse(Invitation.objects.exists())
        self.assertFalse(InvitationTemplate.objects.filter(owner=self.user).exists())
        self.assertFalse(ActiveFilledTemplate.objects.exists())
        self.assertFalse(MobileOTP.objects.filter(user=self.user).exists())
        self.assertFalse(OrganizerNotification.objects.exists())

        for name in names:
            self.assertFalse(default_storage.exists(name), name)

    def test_financial_records_are_kept_and_still_linked(self):
        self.subscribe(self.gold)
        anonymize_user(self.user, acknowledge_paid_subscription=True)

        self.payment.refresh_from_db()
        self.topup.refresh_from_db()

        self.assertEqual(self.payment.user_id, self.user.pk)
        self.assertEqual(self.payment.amount, Decimal("999.00"))
        self.assertEqual(self.payment.status, Payment.Status.PAID)
        self.assertEqual(self.topup.user_id, self.user.pk)
        self.assertEqual(Subscription.objects.filter(user=self.user).count(), 1)

    def test_every_session_is_revoked_without_grace(self):
        self.assertTrue(OutstandingToken.objects.filter(user=self.user).exists())

        anonymize_user(self.user)

        self.assertEqual(
            BlacklistedToken.objects.filter(token__user=self.user).count(),
            OutstandingToken.objects.filter(user=self.user).count(),
        )
        old = self.refresh.cookies["refresh_token"].value
        other = APIClient()
        other.cookies["refresh_token"] = old
        self.assertEqual(other.post(reverse("token-refresh")).status_code, 401)

    def test_running_it_twice_changes_nothing(self):
        anonymize_user(self.user)
        self.user.refresh_from_db()
        first = (self.user.email, self.user.mobile_number, self.user.anonymized_at)

        again = anonymize_user(self.user)
        self.user.refresh_from_db()

        self.assertTrue(again["already_anonymized"])
        self.assertEqual(first, (self.user.email, self.user.mobile_number, self.user.anonymized_at))

    def test_the_same_mobile_and_email_can_register_again(self):
        anonymize_user(self.user)

        response = APIClient().post(
            reverse("register"),
            {"full_name": "Back Again", "email": "real9000030001@x.test", "mobile_number": "9000030001",
             "password": PASSWORD, "password_confirm": PASSWORD},
            format="json", **ORIGIN,
        )

        self.assertEqual(response.status_code, 201)

    def test_other_peoples_data_is_untouched(self):
        other = make_user("9000030002")
        event = Event.objects.create(
            organizer=other, name="Other", event_date=date(2030, 1, 1), event_time=time(18, 0), venue_name="H",
        )

        anonymize_user(self.user)

        self.assertTrue(Event.objects.filter(pk=event.pk).exists())
        other.refresh_from_db()
        self.assertEqual(other.full_name, "Real Name")

    def test_admin_accounts_are_refused(self):
        admin = make_user("9000030003", role="ADMIN")

        with self.assertRaises(AnonymizeError) as ctx:
            anonymize_user(admin)

        self.assertEqual(ctx.exception.code, "admin_account")
        admin.refresh_from_db()
        self.assertIsNone(admin.anonymized_at)

    def test_a_photographer_loses_grants_but_not_the_organizers_photos(self):
        photographer = make_user("9000030004", role="PHOTOGRAPHER")
        PhotographerEventAccess.objects.create(
            event=self.event, photographer=photographer, granted_by=self.user,
        )
        media = GalleryMedia.objects.create(
            event=self.event, media_type="IMAGE", file=_file("p.jpg"), thumbnail=_file("pt.jpg"),
            uploaded_by=photographer,
        )

        anonymize_user(photographer)

        self.assertFalse(PhotographerEventAccess.objects.filter(photographer=photographer).exists())
        media.refresh_from_db()
        self.assertEqual(media.uploaded_by.full_name, "Deleted user")
        self.assertTrue(default_storage.exists(media.file.name))

    # -- paid subscription -----------------------------------------------

    def test_active_paid_plan_needs_an_acknowledgement(self):
        self.subscribe(self.gold)

        with self.assertRaises(AnonymizeError) as ctx:
            anonymize_user(self.user)

        self.assertEqual(ctx.exception.code, "paid_subscription_active")
        self.user.refresh_from_db()
        self.assertIsNone(self.user.anonymized_at)
        self.assertTrue(Event.objects.filter(organizer=self.user).exists())

    def test_acknowledged_paid_plan_is_closed_locally_with_no_refund(self):
        sub = self.subscribe(self.gold)
        payments_before = list(Payment.objects.values_list("pk", "status", "amount"))

        summary = anonymize_user(self.user, acknowledge_paid_subscription=True)

        sub.refresh_from_db()
        self.assertTrue(summary["paid_subscription_closed"])
        self.assertEqual(sub.status, Subscription.Status.CANCELLED)
        self.assertEqual(payments_before, list(Payment.objects.values_list("pk", "status", "amount")))

    def test_free_or_expired_plans_need_no_acknowledgement(self):
        self.subscribe(self.free)
        Subscription.objects.filter(user=self.user).update(expires_at=timezone.now() + timedelta(days=5))

        anonymize_user(self.user)

        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.anonymized_at)

    def test_dry_run_changes_nothing(self):
        summary = anonymize_user(self.user, dry_run=True)

        self.assertEqual(summary["events"], 1)
        self.user.refresh_from_db()
        self.assertIsNone(self.user.anonymized_at)
        self.assertTrue(Event.objects.filter(organizer=self.user).exists())
        self.assertTrue(default_storage.exists(self.profile_name))

    # -- endpoint --------------------------------------------------------

    def post(self, body):
        client = APIClient()
        client.force_authenticate(self.user)

        return client.post(reverse("delete-account"), body, format="json", **ORIGIN)

    def test_endpoint_needs_confirm_and_the_right_password(self):
        self.assertEqual(self.post({"password": PASSWORD}).status_code, 400)
        self.assertEqual(self.post({"password": "Wrong@Pass000", "confirm": True}).status_code, 400)
        self.assertEqual(self.post({"confirm": True}).status_code, 400)
        self.user.refresh_from_db()
        self.assertIsNone(self.user.anonymized_at)

    def test_endpoint_requires_login(self):
        response = APIClient().post(reverse("delete-account"), {"password": PASSWORD, "confirm": True}, format="json")

        self.assertEqual(response.status_code, 401)

    def test_endpoint_erases_and_clears_cookies(self):
        response = self.post({"password": PASSWORD, "confirm": True})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.cookies["access_token"].value, "")
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.anonymized_at)

    def test_endpoint_warns_about_a_paid_plan_then_goes_ahead_when_acknowledged(self):
        self.subscribe(self.gold)

        first = self.post({"password": PASSWORD, "confirm": True})

        self.assertEqual(first.status_code, 409)
        self.assertIn("paid_subscription", first.json()["errors"])
        self.assertIn("no refund", first.json()["errors"]["paid_subscription"][0])
        self.user.refresh_from_db()
        self.assertIsNone(self.user.anonymized_at)

        second = self.post({"password": PASSWORD, "confirm": True, "acknowledge_paid_subscription": True})

        self.assertEqual(second.status_code, 200)
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.anonymized_at)

    def test_endpoint_refuses_admins(self):
        admin = make_user("9000030005", role="ADMIN")
        client = APIClient()
        client.force_authenticate(admin)

        response = client.post(reverse("delete-account"), {"password": PASSWORD, "confirm": True}, format="json", **ORIGIN)

        self.assertEqual(response.status_code, 403)

    def test_endpoint_is_cookie_origin_checked(self):
        client = APIClient()
        client.post(reverse("login"), {"mobile_number": "9000030001", "password": PASSWORD}, format="json", **ORIGIN)

        response = client.post(
            reverse("delete-account"), {"password": PASSWORD, "confirm": True}, format="json",
            HTTP_ORIGIN="https://evil.example",
        )

        self.assertEqual(response.status_code, 403)
        self.user.refresh_from_db()
        self.assertIsNone(self.user.anonymized_at)

    # -- command ---------------------------------------------------------

    def run_command(self, *args):
        out = io.StringIO()
        call_command("anonymize_user", *args, stdout=out)

        return out.getvalue()

    def test_command_is_a_dry_run_by_default(self):
        output = self.run_command(str(self.user.pk))

        self.assertIn("Dry run", output)
        self.user.refresh_from_db()
        self.assertIsNone(self.user.anonymized_at)

    def test_command_apply_erases(self):
        output = self.run_command(str(self.user.pk), "--apply")

        self.assertIn("Erased", output)
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.anonymized_at)
        self.assertNotIn("9000030001", output)
        self.assertNotIn("real", output)

    def test_command_refuses_a_paid_plan_without_the_flag(self):
        self.subscribe(self.gold)

        with self.assertRaises(CommandError):
            self.run_command(str(self.user.pk), "--apply")

        self.run_command(str(self.user.pk), "--apply", "--ack-paid-subscription")
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.anonymized_at)

    def test_command_unknown_user(self):
        with self.assertRaises(CommandError):
            self.run_command("999999")

    def test_command_second_apply_is_harmless(self):
        self.run_command(str(self.user.pk), "--apply")

        self.assertIn("Already", self.run_command(str(self.user.pk), "--apply"))
