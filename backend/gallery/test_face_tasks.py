"""Phase 5A: face scanning runs in a Celery task; the web request only enqueues."""

from datetime import time, timedelta
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from events.models import Event
from users.models import User

from . import face_scan, services, tasks


class RequestScanTests(SimpleTestCase):
    def test_off_switch_wins(self):
        with mock.patch.object(face_scan, "background_scan_enabled", return_value=False), \
             mock.patch.object(tasks.scan_pending_faces, "delay") as delay, \
             mock.patch.object(face_scan, "start_background_scan") as thread:
            self.assertFalse(face_scan.request_scan())

        delay.assert_not_called()
        thread.assert_not_called()

    @override_settings(FACE_SCAN_IN_CELERY=True)
    def test_with_a_broker_it_only_enqueues(self):
        with mock.patch.object(face_scan, "background_scan_enabled", return_value=True), \
             mock.patch.object(tasks.scan_pending_faces, "delay") as delay, \
             mock.patch.object(face_scan, "start_background_scan") as thread, \
             mock.patch.object(face_scan.threading, "Thread") as new_thread:
            self.assertTrue(face_scan.request_scan())

        delay.assert_called_once_with()
        thread.assert_not_called()
        new_thread.assert_not_called()

    @override_settings(FACE_SCAN_IN_CELERY=True)
    def test_broker_down_never_fails_the_request_and_starts_no_thread(self):
        with mock.patch.object(face_scan, "background_scan_enabled", return_value=True), \
             mock.patch.object(tasks.scan_pending_faces, "delay", side_effect=ConnectionError("down")), \
             mock.patch.object(face_scan, "start_background_scan") as thread:
            self.assertFalse(face_scan.request_scan())

        thread.assert_not_called()

    @override_settings(FACE_SCAN_IN_CELERY=False)
    def test_without_a_broker_the_thread_is_the_fallback(self):
        with mock.patch.object(face_scan, "background_scan_enabled", return_value=True), \
             mock.patch.object(tasks.scan_pending_faces, "delay") as delay, \
             mock.patch.object(face_scan, "start_background_scan", return_value=True) as thread:
            self.assertTrue(face_scan.request_scan())

        thread.assert_called_once_with()
        delay.assert_not_called()

    def test_an_upload_only_asks_for_a_scan_and_survives_an_error(self):
        with mock.patch.object(face_scan, "request_scan") as ask:
            services._schedule_face_scan()

        ask.assert_called_once_with()

        with mock.patch.object(face_scan, "request_scan", side_effect=RuntimeError("boom")):
            services._schedule_face_scan()  # must not raise


class ScanTaskTests(SimpleTestCase):
    def setUp(self):
        cache.delete(tasks.RUN_LOCK_KEY)
        self.addCleanup(cache.delete, tasks.RUN_LOCK_KEY)

    def run_task(self, results, pending=False, again=False):
        queue = iter(results)

        with mock.patch.object(tasks, "scan_pending", side_effect=lambda **kw: next(queue)) as scan, \
             mock.patch.object(tasks, "pending_queryset") as queryset, \
             mock.patch.object(tasks.scan_pending_faces, "delay") as delay:
            queryset.return_value.exists.return_value = pending
            outcome = tasks.scan_pending_faces(again)

        return outcome, scan, delay

    def test_scans_batches_until_nothing_is_left(self):
        outcome, scan, _ = self.run_task([{"attempted": 3}, {"attempted": 2}, {"attempted": 0}])

        self.assertEqual(outcome, {"attempted": 5})
        self.assertEqual(scan.call_count, 3)

    def test_the_lock_is_released_afterwards(self):
        self.run_task([{"attempted": 0}])

        self.assertTrue(cache.add(tasks.RUN_LOCK_KEY, "1", 5))

    def test_a_second_run_while_one_is_active_returns_at_once(self):
        cache.add(tasks.RUN_LOCK_KEY, "1", 60)

        outcome, scan, _ = self.run_task([])

        self.assertEqual(outcome, {"skipped": "already running"})
        scan.assert_not_called()

    def test_missing_library_is_a_quiet_skip_and_frees_the_lock(self):
        with mock.patch.object(tasks, "scan_pending", side_effect=face_scan.FaceSearchUnavailable):
            outcome = tasks.scan_pending_faces()

        self.assertEqual(outcome, {"skipped": "library missing"})
        self.assertTrue(cache.add(tasks.RUN_LOCK_KEY, "1", 5))

    def test_an_unexpected_error_frees_the_lock_and_propagates(self):
        with mock.patch.object(tasks, "scan_pending", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                tasks.scan_pending_faces()

        self.assertTrue(cache.add(tasks.RUN_LOCK_KEY, "1", 5))

    def test_a_photo_that_arrived_during_the_run_triggers_one_more_run(self):
        _, _, delay = self.run_task([{"attempted": 1}, {"attempted": 0}], pending=True)

        delay.assert_called_once_with(True)

    def test_the_follow_up_run_does_not_chain_forever(self):
        _, _, delay = self.run_task([{"attempted": 1}, {"attempted": 0}], pending=True, again=True)

        delay.assert_not_called()

    def test_nothing_done_means_no_follow_up(self):
        _, _, delay = self.run_task([{"attempted": 0}], pending=True)

        delay.assert_not_called()

    def test_the_task_is_registered_and_scheduled(self):
        from config.celery import app

        self.assertEqual(tasks.scan_pending_faces.name, "gallery.scan_pending_faces")
        self.assertIn("gallery.scan_pending_faces", [e["task"] for e in app.conf.beat_schedule.values()])


class GalleryViewEnqueueTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            mobile_number="9000040001", password="Strong@Pass91", full_name="Org", email="o40001@x.test",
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

    def summary(self, **over):
        base = {"pending": 3, "available": True, "plan_enabled": True, "retention_closed": False}

        return {**base, **over}

    def test_opening_the_status_enqueues_when_photos_wait(self):
        with mock.patch("gallery.views.get_face_scan_summary", return_value=self.summary()), \
             mock.patch("gallery.views.request_scan") as ask:
            self.assertEqual(self.client.get(self.url).status_code, 200)

        ask.assert_called_once_with()

    def test_it_does_not_enqueue_when_nothing_waits_or_the_plan_lacks_it(self):
        for over in ({"pending": 0}, {"plan_enabled": False}, {"retention_closed": True}, {"available": False}):
            with mock.patch("gallery.views.get_face_scan_summary", return_value=self.summary(**over)), \
                 mock.patch("gallery.views.request_scan") as ask:
                self.client.get(self.url)

            ask.assert_not_called()
