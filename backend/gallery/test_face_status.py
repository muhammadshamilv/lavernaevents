"""B8 (load test): the organizer's face-scan status and the upload path check
that the face library and OpenCV are installed WITHOUT importing them, so
main web workers never load dlib (about 125 MB) or cv2."""

import sys
from datetime import time, timedelta
from importlib.util import find_spec as real_find_spec
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from events.models import Event
from users.models import User

from . import face_scan, services
from .models import GalleryMedia

HEAVY_MODULES = ("face_recognition", "face_recognition_models", "dlib", "cv2")


def _forget_heavy_modules():
    """Inside mock.patch.dict(sys.modules): make it look as if no earlier test
    imported the libraries, so an import during the test would show up."""

    for name in list(sys.modules):
        if name.split(".")[0] in HEAVY_MODULES:
            del sys.modules[name]


def _find_spec_without(missing):
    def find_spec(name, *args, **kwargs):
        if name == missing:
            return None
        return real_find_spec(name, *args, **kwargs)

    return find_spec


class FaceScanStatusDoesNotImportTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            mobile_number="9000050001", password="Strong@Pass91", full_name="Org", email="o50001@x.test",
        )
        self.user.is_verified = True
        self.user.save()
        self.event = Event.objects.create(
            organizer=self.user, name="E", event_type="WEDDING",
            event_date=timezone.localdate() + timedelta(days=5), event_time=time(10, 0),
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = reverse("event-gallery-face-scan", args=[self.event.pk])

    def _get_status_with_clean_modules(self):
        with mock.patch.dict(sys.modules), \
             mock.patch.object(face_scan, "_library", None), \
             mock.patch.object(face_scan, "organizer_has_face_search", return_value=True), \
             mock.patch("gallery.views.request_scan") as ask:
            _forget_heavy_modules()
            response = self.client.get(self.url)
            loaded = [name for name in HEAVY_MODULES if name in sys.modules]

        return response, loaded, ask

    def test_status_with_nothing_pending_does_not_import_the_libraries(self):
        response, loaded, ask = self._get_status_with_clean_modules()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(loaded, [])
        ask.assert_not_called()

    def test_status_with_photos_waiting_does_not_import_the_libraries(self):
        GalleryMedia.objects.create(
            event=self.event, media_type="IMAGE", file="gallery/s-1.jpg",
            face_scan_status=GalleryMedia.FaceScanStatus.PENDING,
        )

        response, loaded, ask = self._get_status_with_clean_modules()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(loaded, [])
        if face_scan.face_library_installed():
            # Installed here: the status still queues the waiting photo.
            self.assertTrue(response.json()["data"]["available"])
            ask.assert_called_once_with()

    def test_post_refuses_when_a_face_module_is_missing(self):
        with mock.patch.object(face_scan, "organizer_has_face_search", return_value=True), \
             mock.patch.object(face_scan.importlib.util, "find_spec", _find_spec_without("dlib")):
            response = self.client.post(self.url)

        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.json()["success"])


class FaceLibraryInstalledTests(SimpleTestCase):
    def test_each_module_is_required(self):
        for missing in face_scan.FACE_LIBRARY_MODULES:
            with self.subTest(missing=missing), \
                 mock.patch.object(face_scan.importlib.util, "find_spec", _find_spec_without(missing)):
                self.assertFalse(face_scan.face_library_installed())

    def test_installed_when_all_modules_are_found(self):
        with mock.patch.object(face_scan.importlib.util, "find_spec", return_value=object()):
            self.assertTrue(face_scan.face_library_installed())

    def test_a_find_spec_error_counts_as_not_installed(self):
        with mock.patch.object(face_scan.importlib.util, "find_spec", side_effect=ValueError):
            self.assertFalse(face_scan.face_library_installed())
            self.assertFalse(face_scan.video_scan_available())

    def test_status_summary_uses_the_no_import_check(self):
        with mock.patch.object(face_scan, "_load_library") as load:
            face_scan.face_library_installed()
            face_scan.video_scan_available()

        load.assert_not_called()


class UploadOpenCVCheckTests(SimpleTestCase):
    def test_upload_check_does_not_import_opencv(self):
        with mock.patch.dict(sys.modules):
            _forget_heavy_modules()
            expected = real_find_spec("cv2") is not None
            self.assertEqual(services._can_scan_video(), expected)
            self.assertNotIn("cv2", sys.modules)
