"""Every delete path removes the stored files of what it deletes (finding B6).

Files are real files in a fresh local MEDIA_ROOT (FileSystemStorage), so each
test checks the disk itself. On-commit callbacks are run, as in production.
"""

import os
import tempfile
from datetime import date, time, timedelta

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from rest_framework.test import APIClient

from admin_panel import services as admin_services
from common.admin_mixins import NO_DELETE_NOTE
from events.models import Event
from gallery.models import GalleryMedia
from guests.models import Guest
from invitations.models import Invitation, InvitationTemplate
from memberships.models import MembershipPlan, Subscription
from memberships.topup_models import TopupPack, TopupPurchase
from payments.models import Payment

PASSWORD = "Strong@Pass123"
ORIGIN = {"HTTP_ORIGIN": "http://testserver"}
FILE_STORAGE = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


def _file(name):
    return ContentFile(b"x", name=name)


class LocalFilesMixin:
    """A fresh MEDIA_ROOT per test, removed afterwards."""

    def setUp(self):
        media = tempfile.TemporaryDirectory(prefix="laverna-delete-paths-")
        self.addCleanup(media.cleanup)
        settings_override = override_settings(STORAGES=FILE_STORAGE, MEDIA_ROOT=media.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        super().setUp()

    def assertOnDisk(self, names, expected=True):
        self.assertTrue(names)
        for name in names:
            self.assertEqual(os.path.exists(default_storage.path(name)), expected, name)


class World:
    """An organizer with a profile image, an own template (preview +
    background), one event (cover, photo + thumbnail) and two guests with an
    invitation card image + PDF each, the first one on the own template."""

    _n = 0

    def __init__(self, platform_template=None):
        World._n += 1
        n = World._n
        users = get_user_model().objects
        self.organizer = users.create_user(
            mobile_number=f"+9197000{n:05d}", email=f"org{n}@example.com", password=PASSWORD,
            full_name=f"Org {n}",
        )
        self.organizer.profile_image.save("me.jpg", _file("me.jpg"), save=True)
        self.template = InvitationTemplate.objects.create(
            name=f"Own {n}", channel="EMAIL", body_text="Hi", owner=self.organizer, is_custom=True,
            preview_image=_file("preview.jpg"), background_image=_file("bg.jpg"),
        )
        self.platform = platform_template or InvitationTemplate.objects.create(
            name=f"Platform {n}", channel="EMAIL", body_text="Hi", preview_image=_file("platform.jpg"),
        )
        self.event = Event.objects.create(
            organizer=self.organizer, name="Wedding", event_date=date(2027, 1, 1),
            event_time=time(18, 0), venue_name="Hall", cover_image=_file("cover.jpg"),
        )
        self.media = GalleryMedia.objects.create(
            event=self.event, media_type="IMAGE", file=_file("photo.jpg"), thumbnail=_file("thumb.jpg"),
        )
        self.guest = Guest.objects.create(event=self.event, name="G1", mobile_number=f"98760{n:05d}")
        self.other_guest = Guest.objects.create(event=self.event, name="G2", mobile_number=f"98761{n:05d}")
        self.card = self._card(self.guest, self.template, f"a{n}")
        self.other_card = self._card(self.other_guest, self.platform, f"b{n}")

    def _card(self, guest, template, token):
        return Invitation.objects.create(
            event=self.event, guest=guest, template=template, response_token=token.ljust(32, "0"),
            image_file=_file("card.jpg"), pdf_file=_file("card.pdf"),
        )

    @staticmethod
    def names(*fields):
        return [field.name for field in fields]

    def card_files(self, card):
        return self.names(card.image_file, card.pdf_file)

    def template_files(self):
        return self.names(self.template.preview_image, self.template.background_image)

    def event_files(self):
        return (
            self.names(self.event.cover_image, self.media.file, self.media.thumbnail)
            + self.card_files(self.card)
            + self.card_files(self.other_card)
        )

    def all_files(self):
        return self.event_files() + self.template_files() + self.names(self.organizer.profile_image)


def _admin_user():
    user = get_user_model().objects.create_user(
        mobile_number="+919799999999", email="panel@example.com", password=PASSWORD,
        full_name="Panel admin", role="ADMIN",
    )
    return user


def _client(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


class OrganizerDeletePathTests(LocalFilesMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.world = World()
        self.client = _client(self.world.organizer)

    def test_guest_delete_removes_their_card_image_and_pdf(self):
        w = self.world
        url = reverse("guest-detail", args=[w.event.pk, w.guest.pk])

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(url)

        self.assertEqual(response.status_code, 200)
        self.assertOnDisk(w.card_files(w.card), False)
        self.assertOnDisk(w.card_files(w.other_card))
        self.assertTrue(Guest.objects.filter(pk=w.other_guest.pk).exists())

    def test_event_delete_removes_its_files(self):
        w = self.world

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(reverse("event-detail", args=[w.event.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertOnDisk(w.event_files(), False)
        self.assertOnDisk(w.template_files())

    def test_gallery_media_delete_removes_photo_and_thumbnail(self):
        w = self.world

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(reverse("gallery-media-detail", args=[w.event.pk, w.media.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertOnDisk(w.names(w.media.file, w.media.thumbnail), False)

    def test_unused_custom_template_delete_removes_its_images(self):
        w = self.world
        Invitation.objects.filter(template=w.template).update(template=w.platform)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(reverse("invitation-template-delete", args=[w.template.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertOnDisk(w.template_files(), False)

    def test_delete_my_account_removes_every_file(self):
        w = self.world

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("delete-account"), {"password": PASSWORD, "confirm": True}, format="json", **ORIGIN
            )

        self.assertEqual(response.status_code, 200)
        self.assertOnDisk(w.all_files(), False)


class AdminPanelDeletePathTests(LocalFilesMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.admin = _admin_user()
        self.client = _client(self.admin)
        self.world = World()

    def delete_user(self, user):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.delete(reverse("admin-user-detail", args=[user.pk]))

    def assertRefused(self, response, code_text):
        w = self.world
        self.assertEqual(response.status_code, 409)
        self.assertFalse(response.data["success"])
        self.assertIn(code_text, response.data["message"])
        self.assertTrue(get_user_model().objects.filter(pk=w.organizer.pk).exists())
        self.assertTrue(Event.objects.filter(pk=w.event.pk).exists())
        self.assertOnDisk(w.all_files())

    def test_template_delete_removes_preview_and_background(self):
        template = InvitationTemplate.objects.create(
            name="Unused", channel="EMAIL", body_text="Hi",
            preview_image=_file("p.jpg"), background_image=_file("b.jpg"),
        )
        names = World.names(template.preview_image, template.background_image)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(reverse("admin-template-detail", args=[template.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(InvitationTemplate.objects.filter(pk=template.pk).exists())
        self.assertOnDisk(names, False)

    def test_template_in_use_is_refused_and_keeps_its_files(self):
        w = self.world

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(reverse("admin-template-detail", args=[w.platform.pk]))

        self.assertEqual(response.status_code, 409)
        self.assertOnDisk(World.names(w.platform.preview_image))

    def test_user_delete_when_own_template_unused_removes_every_file(self):
        w = self.world
        Invitation.objects.filter(template=w.template).update(template=w.platform)

        response = self.delete_user(w.organizer)

        self.assertEqual(response.status_code, 200)
        self.assertOnDisk(w.all_files(), False)

    def test_user_delete_when_own_template_used_on_own_invitation_succeeds(self):
        w = self.world
        self.assertTrue(Invitation.objects.filter(template=w.template).exists())

        response = self.delete_user(w.organizer)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(get_user_model().objects.filter(pk=w.organizer.pk).exists())
        self.assertFalse(InvitationTemplate.objects.filter(pk=w.template.pk).exists())
        self.assertOnDisk(w.all_files(), False)
        self.assertOnDisk(World.names(w.platform.preview_image))

    def _plan(self, price):
        return MembershipPlan.objects.create(name=f"Plan {price}", slug=f"plan-{price}", price=price, duration_days=30)

    def test_payment_row_blocks_with_the_payment_message(self):
        Payment.objects.create(
            user=self.world.organizer, plan=self._plan(100), provider_order_id="order_b6_1", amount=100,
            status=Payment.Status.FAILED,
        )

        self.assertRefused(self.delete_user(self.world.organizer), "payment records")

    def test_topup_purchase_blocks_with_the_payment_message(self):
        pack = TopupPack.objects.create(name="Pack", kind="INVITATIONS", quantity=10, price=50)
        TopupPurchase.objects.create(user=self.world.organizer, pack=pack, provider_order_id="order_b6_2", amount=50)

        self.assertRefused(self.delete_user(self.world.organizer), "payment records")

    def test_subscriptions_free_or_paid_do_not_block_and_cascade(self):
        # Only one ACTIVE subscription per user: an expired free one (history)
        # and a current paid one.
        now = timezone.now()
        Subscription.objects.create(
            user=self.world.organizer, plan=self._plan(0), status=Subscription.Status.EXPIRED,
            expires_at=now - timedelta(days=1),
        )
        Subscription.objects.create(user=self.world.organizer, plan=self._plan(100), expires_at=now + timedelta(days=30))

        self.assertEqual(self.delete_user(self.world.organizer).status_code, 200)
        self.assertFalse(Subscription.objects.filter(user_id=self.world.organizer.pk).exists())
        self.assertOnDisk(self.world.all_files(), False)

    def test_own_template_used_by_another_organizer_blocks_with_its_own_message(self):
        w = self.world
        other = World(platform_template=w.template)

        response = self.delete_user(w.organizer)

        self.assertRefused(response, "another organizer")
        self.assertOnDisk(other.all_files())

    def test_service_message_names_unknown_protected_records(self):
        error = admin_services.ProtectedError("kept", {self.world.card})

        self.assertIn("invitations", admin_services._protected_message(error))


@override_settings(STORAGES=FILE_STORAGE)
class DjangoAdminDeleteDisabledTests(TestCase):
    """Django's /admin/ cannot delete rows that own files (it would leave them)."""

    def setUp(self):
        media = tempfile.TemporaryDirectory(prefix="laverna-delete-paths-")
        self.addCleanup(media.cleanup)
        settings_override = override_settings(MEDIA_ROOT=media.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)

        self.staff = get_user_model().objects.create_superuser(
            mobile_number="+919799999998", email="staff@example.com", full_name="Staff", password=PASSWORD,
        )
        self.client.force_login(self.staff)
        w = self.world = World()
        self.rows = [w.event, w.organizer, w.guest, w.media, w.template]

    def _url(self, obj, view, *args):
        meta = obj._meta
        return reverse(f"admin:{meta.app_label}_{meta.model_name}_{view}", args=args)

    def test_delete_page_is_forbidden_and_the_row_stays(self):
        for obj in self.rows:
            with self.subTest(model=obj._meta.model_name):
                self.assertEqual(self.client.post(self._url(obj, "delete", obj.pk), {"post": "yes"}).status_code, 403)
                self.assertTrue(type(obj).objects.filter(pk=obj.pk).exists())

    def test_bulk_delete_selected_is_not_offered_and_does_nothing(self):
        for obj in self.rows:
            with self.subTest(model=obj._meta.model_name):
                request = self.client.get(self._url(obj, "changelist")).wsgi_request
                model_admin = admin.site._registry[type(obj)]
                self.assertNotIn("delete_selected", model_admin.get_actions(request))

                self.client.post(
                    self._url(obj, "changelist"),
                    {"action": "delete_selected", "_selected_action": [obj.pk], "post": "yes"},
                )
                self.assertTrue(type(obj).objects.filter(pk=obj.pk).exists())

    def test_list_shows_the_note_and_the_change_page_still_works(self):
        for obj in self.rows:
            with self.subTest(model=obj._meta.model_name):
                response = self.client.get(self._url(obj, "changelist"))
                self.assertContains(response, escape(NO_DELETE_NOTE))
                self.assertEqual(self.client.get(self._url(obj, "change", obj.pk)).status_code, 200)

    def test_other_admin_actions_stay(self):
        request = self.client.get(self._url(self.world.media, "changelist")).wsgi_request

        self.assertIn("queue_for_face_scan", admin.site._registry[GalleryMedia].get_actions(request))
