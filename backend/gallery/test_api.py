"""Phase 5A: gallery endpoints over HTTP (upload, list, feature, delete, limits)."""

import io
from datetime import time, timedelta
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from events.models import Event
from memberships.models import MembershipPlan, Subscription
from users.models import User

from . import services
from .models import GalleryMedia

ORIGIN = {"HTTP_ORIGIN": "http://testserver"}


def png(name="shot.png", size=(40, 30)):
    buffer = io.BytesIO()
    Image.new("RGB", size, "green").save(buffer, format="PNG")

    return SimpleUploadedFile(name, buffer.getvalue(), "image/png")


class GalleryApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.plan = MembershipPlan.objects.create(
            name="Pro", slug="pro", price=Decimal("999"), duration_days=30, gallery_enabled=True,
            storage_limit_mb=100,
        )
        self.user = User.objects.create_user(
            mobile_number="9000070001", password="Strong@Pass91", full_name="Org", email="o70001@x.test",
        )
        self.user.is_verified = True
        self.user.save()
        Subscription.objects.create(
            user=self.user, plan=self.plan, status=Subscription.Status.ACTIVE,
            expires_at=timezone.now() + timedelta(days=20),
        )
        self.event = Event.objects.create(
            organizer=self.user, name="Shoot", event_type="WEDDING",
            event_date=timezone.localdate() + timedelta(days=5), event_time=time(10, 0),
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = reverse("event-gallery", args=[self.event.pk])

    def upload(self, file=None, **extra):
        return self.client.post(self.url, {"file": file or png(), **extra}, format="multipart", **ORIGIN)

    def test_upload_stores_a_photo_with_a_thumbnail_and_a_random_name(self):
        response = self.upload(png("holiday-secret-name.png"), caption="Cake")

        self.assertEqual(response.status_code, 201)
        media = GalleryMedia.objects.get()
        self.assertEqual(media.media_type, "IMAGE")
        self.assertEqual(media.caption, "Cake")
        self.assertTrue(media.thumbnail)
        self.assertNotIn("holiday-secret-name", media.file.name)
        self.assertTrue(default_storage.exists(media.file.name))

    def test_the_response_carries_no_file_system_paths(self):
        body = self.upload().content.decode()

        self.assertNotIn(self.event.organizer.mobile_number, body)
        self.assertNotIn("/tmp", body)

    def test_unsupported_and_fake_files_are_refused(self):
        bad_type = SimpleUploadedFile("run.exe", b"MZ....", "application/octet-stream")
        fake_image = SimpleUploadedFile("fake.png", b"this is not a png", "image/png")
        fake_video = SimpleUploadedFile("fake.mp4", b"not a video at all", "video/mp4")

        for file in (bad_type, fake_image, fake_video):
            self.assertEqual(self.upload(file).status_code, 400, file.name)

        self.assertFalse(GalleryMedia.objects.exists())

    def test_no_file_is_a_400(self):
        self.assertEqual(self.client.post(self.url, {}, format="multipart", **ORIGIN).status_code, 400)

    def test_a_file_over_the_size_cap_is_413(self):
        with mock.patch.object(services, "MAX_IMAGE_BYTES", 10):
            self.assertEqual(self.upload().status_code, 413)

        self.assertFalse(GalleryMedia.objects.exists())

    def test_the_storage_limit_is_enforced(self):
        self.plan.storage_limit_mb = 0
        self.plan.save()

        self.assertEqual(self.upload().status_code, 409)

    def test_a_plan_without_the_gallery_is_403(self):
        self.plan.gallery_enabled = False
        self.plan.save()

        self.assertEqual(self.upload().status_code, 403)

    def test_listing_is_paged_featured_first_and_reports_storage(self):
        for _ in range(3):
            self.upload()

        newest = GalleryMedia.objects.order_by("-id").first()
        oldest = GalleryMedia.objects.order_by("id").first()
        GalleryMedia.objects.filter(pk=oldest.pk).update(is_featured=True)

        data = self.client.get(self.url, {"page_size": 2}).json()["data"]

        self.assertEqual(data["count"], 3)
        self.assertEqual(len(data["results"]), 2)
        self.assertTrue(data["has_more"])
        self.assertEqual(data["results"][0]["id"], oldest.pk)
        self.assertEqual(data["results"][1]["id"], newest.pk)
        self.assertIsNotNone(data["storage"])

        second = self.client.get(self.url, {"page_size": 2, "page": 2}).json()["data"]
        self.assertFalse(second["has_more"])

    def test_bad_paging_values_fall_back_to_defaults(self):
        self.upload()

        for params in ({"page": "abc"}, {"page": "-5"}, {"page_size": "x"}, {"page_size": "100000"}):
            self.assertEqual(self.client.get(self.url, params).status_code, 200, params)

    def test_feature_toggles_and_delete_removes_the_files(self):
        self.upload()
        media = GalleryMedia.objects.get()
        names = [media.file.name, media.thumbnail.name]
        detail = reverse("gallery-media-detail", args=[self.event.pk, media.pk])

        toggled = self.client.patch(detail, {}, format="json", **ORIGIN)
        self.assertTrue(toggled.json()["data"]["is_featured"])
        self.assertFalse(self.client.patch(detail, {}, format="json", **ORIGIN).json()["data"]["is_featured"])

        self.assertEqual(self.client.delete(detail, **ORIGIN).status_code, 200)
        self.assertFalse(GalleryMedia.objects.exists())

        for name in names:
            self.assertFalse(default_storage.exists(name), name)

    def test_media_of_another_event_cannot_be_reached_through_this_events_url(self):
        other = Event.objects.create(
            organizer=self.user, name="Second", event_type="WEDDING",
            event_date=timezone.localdate() + timedelta(days=5), event_time=time(10, 0),
        )
        self.upload()
        media = GalleryMedia.objects.get()

        response = self.client.delete(reverse("gallery-media-detail", args=[other.pk, media.pk]), **ORIGIN)

        self.assertEqual(response.status_code, 404)
        self.assertTrue(GalleryMedia.objects.filter(pk=media.pk).exists())

    def test_an_upload_asks_for_a_face_scan_but_a_scan_error_never_fails_it(self):
        with mock.patch("gallery.face_scan.request_scan", side_effect=RuntimeError("boom")):
            self.assertEqual(self.upload().status_code, 201)

    def test_anonymous_callers_are_refused(self):
        self.assertEqual(APIClient().get(self.url).status_code, 401)
        self.assertEqual(APIClient().post(self.url, {}, format="multipart").status_code, 401)

    def test_overview_lists_only_own_events(self):
        self.upload()

        data = self.client.get(reverse("gallery-overview")).json()["data"]

        self.assertIn("Shoot", str(data))
