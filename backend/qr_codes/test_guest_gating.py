"""Phase 4 (S-8, S-9, F-02, F-12, F-11): who may switch the QR off, when the
public scan and selfie endpoints answer, the consent flag, the retention
window, and selfies kept in memory only. No face library is needed: the
matching itself is replaced where a request would reach it.
"""

import builtins
import io
import os
from datetime import time, timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import InMemoryUploadedFile, SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from events.models import Event
from gallery import face_scan
from memberships.models import MembershipPlan, Subscription

from .models import EventQRCode
from .services import MAX_SELFIE_REQUEST_BYTES, QRCodeError, get_or_create_event_qr_code, match_selfie_to_gallery


def make_organizer(number, qr_plan=True):
    user = get_user_model().objects.create_user(
        mobile_number=number, password="Strong@Pass91", full_name="Org", email=f"{number}@example.com",
    )
    user.role = "ORGANIZER"
    user.is_verified = True
    user.save()

    if qr_plan is not None:
        plan = MembershipPlan.objects.create(
            name=f"P {number}", slug=f"p-{number}", price=Decimal("499.00"), qr_code_enabled=qr_plan,
        )
        Subscription.objects.create(
            user=user, plan=plan, status=Subscription.Status.ACTIVE, expires_at=timezone.now() + timedelta(days=10),
        )

    return user


def make_event(organizer, days_ahead=5, status="PUBLISHED"):
    return Event.objects.create(
        organizer=organizer, name="Wedding", event_type="WEDDING", status=status,
        event_date=timezone.localdate() + timedelta(days=days_ahead), event_time=time(10, 0),
    )


def png_bytes(size=(64, 64)):
    buffer = io.BytesIO()
    Image.new("RGB", size, "green").save(buffer, format="PNG")
    return buffer.getvalue()


def selfie(data=None):
    return SimpleUploadedFile("me.png", data or png_bytes(), "image/png")


class OrganizerQRSwitchTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def url(self, event, suffix=""):
        return f"/api/events/{event.pk}/qr-code/{suffix}"

    def test_get_works_without_a_plan_and_says_so(self):
        organizer = make_organizer("9000006001", qr_plan=None)
        event = make_event(organizer)
        self.client.force_authenticate(organizer)

        response = self.client.get(self.url(event))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["data"]["plan_includes_qr"])

    def test_get_with_a_plan(self):
        organizer = make_organizer("9000006002")
        self.client.force_authenticate(organizer)

        response = self.client.get(self.url(make_event(organizer)))

        self.assertTrue(response.json()["data"]["plan_includes_qr"])

    def test_switch_off_works_without_a_plan(self):
        organizer = make_organizer("9000006003", qr_plan=None)
        event = make_event(organizer)
        get_or_create_event_qr_code(event)
        self.client.force_authenticate(organizer)

        response = self.client.patch(self.url(event), {"is_active": False}, format="json")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["data"]["is_active"])
        self.assertFalse(EventQRCode.objects.get(event=event).is_active)

    def test_switch_off_works_when_the_plan_has_no_qr(self):
        organizer = make_organizer("9000006004", qr_plan=False)
        event = make_event(organizer)
        self.client.force_authenticate(organizer)

        response = self.client.patch(self.url(event), {"is_active": False}, format="json")

        self.assertEqual(response.status_code, 200)

    def test_switch_on_still_needs_the_plan(self):
        organizer = make_organizer("9000006005", qr_plan=None)
        event = make_event(organizer)
        self.client.force_authenticate(organizer)

        self.assertEqual(self.client.patch(self.url(event), {"is_active": True}, format="json").status_code, 402)

    def test_downloads_still_need_the_plan(self):
        organizer = make_organizer("9000006006", qr_plan=False)
        event = make_event(organizer)
        self.client.force_authenticate(organizer)

        self.assertEqual(self.client.get(self.url(event, "png/")).status_code, 403)
        self.assertEqual(self.client.get(self.url(event, "pdf/")).status_code, 403)

    def test_another_organizers_event_is_404(self):
        owner = make_organizer("9000006007")
        event = make_event(owner)
        self.client.force_authenticate(make_organizer("9000006008", qr_plan=None))

        self.assertEqual(self.client.get(self.url(event)).status_code, 404)
        self.assertEqual(self.client.patch(self.url(event), {"is_active": False}, format="json").status_code, 404)


@override_settings(FACE_DATA_RETENTION_DAYS=90)
class GuestScanGatingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def scan(self, event):
        return self.client.get(f"/api/qr/{get_or_create_event_qr_code(event).token}/")

    def test_open_event_with_a_plan(self):
        response = self.scan(make_event(make_organizer("9000006101")))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["data"]["face_search_open"])

    def test_cancelled_event_is_404(self):
        self.assertEqual(self.scan(make_event(make_organizer("9000006102"), status="CANCELLED")).status_code, 404)

    def test_no_plan_is_404(self):
        self.assertEqual(self.scan(make_event(make_organizer("9000006103", qr_plan=None))).status_code, 404)

    def test_plan_without_qr_is_404(self):
        self.assertEqual(self.scan(make_event(make_organizer("9000006104", qr_plan=False))).status_code, 404)

    def test_switched_off_is_404(self):
        event = make_event(make_organizer("9000006105"))
        qr = get_or_create_event_qr_code(event)
        qr.is_active = False
        qr.save()

        self.assertEqual(self.scan(event).status_code, 404)

    def test_landing_says_when_face_search_has_closed(self):
        response = self.scan(make_event(make_organizer("9000006106"), days_ahead=-91))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["data"]["face_search_open"])


@override_settings(FACE_DATA_RETENTION_DAYS=90)
class GuestSelfieTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.event = make_event(make_organizer("9000006201"))
        self.qr = get_or_create_event_qr_code(self.event)
        match = mock.patch("qr_codes.views.match_selfie_to_gallery", side_effect=self.fake_match)
        self.match = match.start()
        self.addCleanup(match.stop)
        self.received = []

    def fake_match(self, event, selfie_files):
        self.received.extend(selfie_files)
        session = mock.Mock(match_count=0)
        return [], session

    def post(self, qr=None, **data):
        return self.client.post(f"/api/qr/{(qr or self.qr).token}/selfie/", data, format="multipart")

    def test_with_consent_the_search_runs(self):
        response = self.post(selfie=selfie(), consent="true")

        self.assertEqual(response.status_code, 200, response.content)
        self.match.assert_called_once()

    def test_without_consent_it_is_refused(self):
        response = self.post(selfie=selfie())

        self.assertEqual(response.status_code, 400)
        self.assertIn("consent", response.json()["errors"])
        self.match.assert_not_called()

    def test_consent_must_be_true(self):
        for value in ("false", "0", "yes", ""):
            response = self.post(selfie=selfie(), consent=value)
            self.assertEqual(response.status_code, 400, value)
            cache.clear()

        self.match.assert_not_called()

    def test_consent_is_case_insensitive(self):
        self.assertEqual(self.post(selfie=selfie(), consent="TRUE").status_code, 200)

    def test_closed_event_answers_410_with_a_friendly_message(self):
        old = make_event(self.event.organizer, days_ahead=-91)

        response = self.post(qr=get_or_create_event_qr_code(old), selfie=selfie(), consent="true")

        self.assertEqual(response.status_code, 410)
        self.assertIn("Photo search for this event has ended", response.json()["message"])
        self.assertIn("event", response.json()["errors"])
        self.match.assert_not_called()

    def test_cancelled_event_is_404(self):
        self.event.status = "CANCELLED"
        self.event.save()

        self.assertEqual(self.post(selfie=selfie(), consent="true").status_code, 404)
        self.match.assert_not_called()

    def test_lapsed_plan_is_404(self):
        Subscription.objects.filter(user=self.event.organizer).update(expires_at=timezone.now() - timedelta(days=1))

        self.assertEqual(self.post(selfie=selfie(), consent="true").status_code, 404)

    def test_oversized_request_is_413_before_reading(self):
        response = self.client.post(
            f"/api/qr/{self.qr.token}/selfie/", {"consent": "true", "selfie": selfie()}, format="multipart",
            CONTENT_LENGTH=str(MAX_SELFIE_REQUEST_BYTES + 1),
        )

        self.assertEqual(response.status_code, 413)
        self.match.assert_not_called()

    def test_a_large_selfie_stays_in_memory(self):
        # About 6 MB of incompressible pixels: above FILE_UPLOAD_MAX_MEMORY_SIZE
        # (5 MB), where Django would normally use a temporary file on disk.
        noise = Image.frombytes("RGB", (1450, 1450), os.urandom(1450 * 1450 * 3))
        buffer = io.BytesIO()
        noise.save(buffer, format="PNG")
        data = buffer.getvalue()
        self.assertGreater(len(data), 5 * 1024 * 1024)

        with mock.patch("django.core.files.uploadhandler.TemporaryFileUploadHandler.new_file") as temp_file:
            response = self.post(selfie=selfie(data), consent="true")

        self.assertEqual(response.status_code, 200, response.content)
        temp_file.assert_not_called()
        self.assertEqual(len(self.received), 1)
        self.assertIsInstance(self.received[0], InMemoryUploadedFile)


class SelfieLibraryLoadingTests(TestCase):
    """F-11: face_recognition calls quit() (SystemExit) when its model
    package is missing; the selfie path must answer 'unavailable', not die."""

    def test_system_exit_on_import_becomes_unavailable(self):
        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == "face_recognition":
                raise SystemExit("models missing")
            return real_import(name, *args, **kwargs)

        event = make_event(make_organizer("9000006301"))

        with mock.patch.object(face_scan, "_library", None), \
             mock.patch.object(face_scan, "_unavailable_until", 0), \
             mock.patch("builtins.__import__", side_effect=fake_import):
            with self.assertRaises(QRCodeError) as raised:
                match_selfie_to_gallery(event=event, selfie_files=[selfie()])

        self.assertEqual(raised.exception.code, "face_matching_unavailable")
