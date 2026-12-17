"""Phase 4: face data is deleted FACE_DATA_RETENTION_DAYS days after the
event date, and is never rebuilt after that."""

import json
from datetime import date, time, timedelta
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from events.models import Event

from . import face_scan
from .models import FaceEmbedding, GalleryMedia
from .retention import face_search_closed, retention_cutoff


def make_event(organizer, days_ago, name="Party"):
    return Event.objects.create(
        organizer=organizer, name=name, event_type="BIRTHDAY",
        event_date=timezone.localdate() - timedelta(days=days_ago), event_time=time(18, 0),
    )


def make_media(event, faces=1, status=GalleryMedia.FaceScanStatus.PROCESSED, number=[0]):
    number[0] += 1
    media = GalleryMedia.objects.create(
        event=event, media_type="IMAGE", file=f"gallery/r-{number[0]}.jpg", face_scan_status=status,
    )
    for _ in range(faces):
        FaceEmbedding.objects.create(media=media, encoding_json=json.dumps([0.1] * 128))
    return media


class RetentionRuleTests(SimpleTestCase):
    today = date(2027, 6, 1)

    def test_closed_only_after_the_window(self):
        def event(days_ago):
            return mock.Mock(event_date=self.today - timedelta(days=days_ago))

        self.assertFalse(face_search_closed(event(90), days=90, today=self.today))
        self.assertTrue(face_search_closed(event(91), days=90, today=self.today))
        self.assertFalse(face_search_closed(event(-10), days=90, today=self.today))

    def test_an_event_without_a_date_is_never_closed(self):
        self.assertFalse(face_search_closed(mock.Mock(event_date=None), days=0, today=self.today))

    @override_settings(FACE_DATA_RETENTION_DAYS=30)
    def test_the_setting_is_the_default(self):
        self.assertEqual(retention_cutoff(today=self.today), self.today - timedelta(days=30))

    @override_settings(FACE_DATA_RETENTION_DAYS=-5)
    def test_a_negative_setting_counts_as_zero(self):
        self.assertEqual(retention_cutoff(today=self.today), self.today)


@override_settings(FACE_DATA_RETENTION_DAYS=90)
class PurgeCommandTests(TestCase):
    def setUp(self):
        self.organizer = get_user_model().objects.create_user(
            mobile_number="9000005001", password="Strong@Pass91", full_name="Org", email="r1@example.com",
        )
        self.old = make_event(self.organizer, days_ago=91, name="Old")
        self.edge = make_event(self.organizer, days_ago=90, name="Edge")
        self.recent = make_event(self.organizer, days_ago=3, name="Recent")
        self.old_media = make_media(self.old, faces=2)
        self.edge_media = make_media(self.edge)
        self.recent_media = make_media(self.recent)

    def run_command(self, *args):
        out = StringIO()
        call_command("purge_face_data", *args, stdout=out)
        return out.getvalue()

    def test_deletes_only_events_past_the_window(self):
        output = self.run_command()

        self.assertFalse(FaceEmbedding.objects.filter(media=self.old_media).exists())
        self.assertTrue(FaceEmbedding.objects.filter(media=self.edge_media).exists())
        self.assertTrue(FaceEmbedding.objects.filter(media=self.recent_media).exists())
        self.assertIn("2 face record(s) in 1 photo(s) of 1 event(s)", output)

    def test_photos_are_kept(self):
        self.run_command()

        self.assertTrue(GalleryMedia.objects.filter(pk=self.old_media.pk).exists())

    def test_dry_run_deletes_nothing(self):
        output = self.run_command("--dry-run")

        self.assertEqual(FaceEmbedding.objects.count(), 4)
        self.assertIn("would delete 2 face record(s)", output)

    def test_days_option_overrides_the_setting(self):
        self.run_command("--days", "5")

        self.assertEqual(list(FaceEmbedding.objects.values_list("media_id", flat=True)), [self.recent_media.pk])

    def test_safe_to_run_again(self):
        self.run_command()
        output = self.run_command()

        self.assertIn("Nothing to delete", output)
        self.assertEqual(FaceEmbedding.objects.count(), 2)

    def test_negative_days_is_refused(self):
        with self.assertRaises(CommandError):
            self.run_command("--days", "-1")

    def test_many_rows_are_deleted_in_batches(self):
        with mock.patch("gallery.management.commands.purge_face_data.BATCH", 1):
            self.run_command()

        self.assertFalse(FaceEmbedding.objects.filter(media__event=self.old).exists())


@override_settings(FACE_DATA_RETENTION_DAYS=90)
class ClosedEventsAreNotRescannedTests(TestCase):
    def setUp(self):
        self.organizer = get_user_model().objects.create_user(
            mobile_number="9000005002", password="Strong@Pass91", full_name="Org", email="r2@example.com",
        )
        self.old = make_event(self.organizer, days_ago=200, name="Old")
        self.recent = make_event(self.organizer, days_ago=1, name="Recent")
        self.old_pending = make_media(self.old, faces=0, status=GalleryMedia.FaceScanStatus.PENDING)
        self.recent_pending = make_media(self.recent, faces=0, status=GalleryMedia.FaceScanStatus.PENDING)

    def test_pending_queue_skips_closed_events(self):
        ids = set(face_scan.pending_queryset(respect_plan=False).values_list("id", flat=True))

        self.assertEqual(ids, {self.recent_pending.pk})

    def test_scan_media_refuses_a_closed_event(self):
        with mock.patch.object(face_scan, "_load_library", return_value=mock.Mock()), \
             mock.patch.object(face_scan, "_scan_one") as scan_one:
            self.assertIsNone(face_scan.scan_media(self.old_pending.pk))

        scan_one.assert_not_called()

    def test_summary_reports_closed(self):
        self.assertTrue(face_scan.get_face_scan_summary(self.old)["retention_closed"])
        self.assertFalse(face_scan.get_face_scan_summary(self.recent)["retention_closed"])

    def test_organizer_scan_again_is_410_for_a_closed_event(self):
        client = APIClient()
        self.organizer.role = "ORGANIZER"
        self.organizer.is_verified = True
        self.organizer.save()
        client.force_authenticate(self.organizer)

        with mock.patch("gallery.views.get_face_scan_summary", return_value={
            "pending": 1, "available": True, "plan_enabled": True, "retention_closed": True,
        }):
            response = client.post(f"/api/events/{self.old.pk}/gallery/face-scan/")

        self.assertEqual(response.status_code, 410)
        self.assertIn("90 days", response.json()["message"])
