"""Phase 5B: face scanning claims a photo with a short lease, never a long lock."""

from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from . import face_scan
from .models import FaceEmbedding, GalleryMedia
from .test_retention import make_event, make_media

PENDING = GalleryMedia.FaceScanStatus.PENDING
PROCESSED = GalleryMedia.FaceScanStatus.PROCESSED
FAILED = GalleryMedia.FaceScanStatus.FAILED


class LeaseTests(TestCase):
    def setUp(self):
        organizer = get_user_model().objects.create_user(
            mobile_number="9000006001", password="Strong@Pass91", full_name="Org", email="l1@example.com",
        )
        self.event = make_event(organizer, days_ago=1)
        self.media = make_media(self.event, faces=0, status=PENDING)
        patcher = mock.patch.object(face_scan, "_load_library", return_value=mock.Mock())
        patcher.start()
        self.addCleanup(patcher.stop)

    def scan(self, result=(PROCESSED, [[0.1] * 128])):
        with mock.patch.object(face_scan, "_scan_one", return_value=result) as scan_one:
            return face_scan.scan_media(self.media.pk), scan_one

    def reload(self):
        self.media.refresh_from_db()
        return self.media

    def test_scan_stores_faces_and_clears_the_lease(self):
        status, _ = self.scan()

        self.assertEqual(status, PROCESSED)
        media = self.reload()
        self.assertEqual(media.face_scan_status, PROCESSED)
        self.assertIsNone(media.face_scan_lease_until)
        self.assertEqual(FaceEmbedding.objects.filter(media=media).count(), 1)

    def test_the_lease_is_visible_to_other_workers_while_scanning(self):
        seen = {}

        def during_scan(library, media):
            seen["lease"] = GalleryMedia.objects.get(pk=media.pk).face_scan_lease_until
            return PROCESSED, []

        with mock.patch.object(face_scan, "_scan_one", side_effect=during_scan):
            face_scan.scan_media(self.media.pk)

        self.assertGreater(seen["lease"], timezone.now())

    def test_scan_never_uses_select_for_update(self):
        with CaptureQueriesContext(connection) as queries:
            self.scan()

        self.assertFalse([q for q in queries if "FOR UPDATE" in q["sql"].upper()])

    def test_a_live_lease_blocks_a_second_worker(self):
        GalleryMedia.objects.filter(pk=self.media.pk).update(
            face_scan_lease_until=timezone.now() + timedelta(minutes=5)
        )

        status, scan_one = self.scan()

        self.assertIsNone(status)
        scan_one.assert_not_called()
        self.assertEqual(self.reload().face_scan_status, PENDING)

    def test_an_expired_lease_is_taken_over(self):
        GalleryMedia.objects.filter(pk=self.media.pk).update(
            face_scan_lease_until=timezone.now() - timedelta(seconds=1)
        )

        status, scan_one = self.scan()

        self.assertEqual(status, PROCESSED)
        scan_one.assert_called_once()

    def test_two_claims_in_a_row_only_one_wins(self):
        first, lease = face_scan._claim(self.media.pk)
        second, _ = face_scan._claim(self.media.pk)

        self.assertIsNotNone(first)
        self.assertIsNotNone(lease)
        self.assertIsNone(second)

    def test_lease_is_released_when_the_scan_crashes(self):
        with mock.patch.object(face_scan, "_scan_one", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                face_scan.scan_media(self.media.pk)

        media = self.reload()
        self.assertEqual(media.face_scan_status, PENDING)
        self.assertIsNone(media.face_scan_lease_until)

    def test_result_is_discarded_when_another_worker_took_over(self):
        def slow_scan(library, media):
            # Our lease ran out and a second worker claimed (and holds) it.
            GalleryMedia.objects.filter(pk=media.pk).update(
                face_scan_lease_until=timezone.now() + timedelta(minutes=9)
            )
            return PROCESSED, [[0.5] * 128]

        with mock.patch.object(face_scan, "_scan_one", side_effect=slow_scan):
            status = face_scan.scan_media(self.media.pk)

        self.assertIsNone(status)
        media = self.reload()
        self.assertEqual(media.face_scan_status, PENDING)
        self.assertEqual(FaceEmbedding.objects.filter(media=media).count(), 0)

    def test_result_is_discarded_when_the_photo_was_deleted_meanwhile(self):
        def delete_during(library, media):
            GalleryMedia.objects.filter(pk=media.pk).delete()
            return PROCESSED, [[0.5] * 128]

        with mock.patch.object(face_scan, "_scan_one", side_effect=delete_during):
            self.assertIsNone(face_scan.scan_media(self.media.pk))

        self.assertFalse(FaceEmbedding.objects.exists())

    def test_result_is_discarded_when_the_event_closed_meanwhile(self):
        def close_event(library, media):
            self.event.event_date = timezone.localdate() - timedelta(days=400)
            self.event.save(update_fields=["event_date"])
            return PROCESSED, [[0.5] * 128]

        with mock.patch.object(face_scan, "_scan_one", side_effect=close_event):
            self.assertIsNone(face_scan.scan_media(self.media.pk))

        self.assertFalse(FaceEmbedding.objects.filter(media=self.media).exists())

    def test_rescanning_replaces_faces_never_duplicates(self):
        self.scan(result=(PROCESSED, [[0.1] * 128, [0.2] * 128]))
        GalleryMedia.objects.filter(pk=self.media.pk).update(face_scan_status=PENDING)
        self.scan(result=(PROCESSED, [[0.3] * 128]))

        self.assertEqual(FaceEmbedding.objects.filter(media=self.media).count(), 1)

    def test_a_failed_scan_is_recorded_and_clears_the_lease(self):
        status, _ = self.scan(result=(FAILED, []))

        self.assertEqual(status, FAILED)
        media = self.reload()
        self.assertEqual(media.face_scan_status, FAILED)
        self.assertIsNone(media.face_scan_lease_until)

    def test_a_missing_library_does_not_touch_the_photo(self):
        with mock.patch.object(face_scan, "_load_library", side_effect=face_scan.FaceSearchUnavailable("x")):
            with self.assertRaises(face_scan.FaceSearchUnavailable):
                face_scan.scan_media(self.media.pk)

        self.assertIsNone(self.reload().face_scan_lease_until)


class NoTransactionWhileScanningTests(TransactionTestCase):
    """TestCase wraps every test in a transaction, so this one cannot; it
    proves the scan itself runs with no transaction open."""

    def test_the_scan_runs_outside_any_transaction(self):
        organizer = get_user_model().objects.create_user(
            mobile_number="9000006002", password="Strong@Pass91", full_name="Org", email="l2@example.com",
        )
        media = make_media(make_event(organizer, days_ago=1), faces=0, status=PENDING)
        seen = {}

        def during_scan(library, m):
            seen["in_atomic_block"] = connection.in_atomic_block
            return PROCESSED, []

        with mock.patch.object(face_scan, "_load_library", return_value=mock.Mock()), \
             mock.patch.object(face_scan, "_scan_one", side_effect=during_scan):
            self.assertEqual(face_scan.scan_media(media.pk), PROCESSED)

        self.assertIs(seen["in_atomic_block"], False)
