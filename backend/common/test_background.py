"""Phase 5B: scheduled jobs, Redis/Celery settings, readiness, orphan sweeper."""

import importlib
import os
import tempfile
import time
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.storage import FileSystemStorage
from django.core.management import call_command, get_commands
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from celery.schedules import crontab

from common import health, orphans, tasks
from config.celery import app as celery_app
from events.models import Event
from gallery.models import GalleryMedia


class BeatScheduleTests(SimpleTestCase):
    def setUp(self):
        celery_app.loader.import_default_modules()
        self.schedule = celery_app.conf.beat_schedule

    def test_every_scheduled_task_is_registered(self):
        registered = set(celery_app.tasks)

        for name, entry in self.schedule.items():
            self.assertIn(entry["task"], registered, f"{name}: task {entry['task']} is not registered")

    def test_the_required_jobs_are_scheduled(self):
        tasks_scheduled = {entry["task"] for entry in self.schedule.values()}

        for task in (
            "payments.reconcile_payments", "notifications.close_stale_voice_calls", "gallery.purge_face_data",
            "memberships.expire_subscriptions", "users.flush_expired_tokens", "invitations.send_due_reminders",
            "gallery.scan_pending_faces", "common.sweep_orphan_files_report",
        ):
            self.assertIn(task, tasks_scheduled)

    def test_every_schedule_is_a_valid_crontab(self):
        for entry in self.schedule.values():
            self.assertIsInstance(entry["schedule"], crontab)

    def test_the_orphan_sweep_scheduled_is_report_only(self):
        with mock.patch.object(tasks, "run_command_once") as run:
            tasks.sweep_orphan_files_report()

        run.assert_called_once_with("sweep_orphan_files")  # no --apply

    def test_the_task_names_match_commands_that_exist(self):
        commands = get_commands()

        for name in (
            "reconcile_payments", "close_stale_voice_calls", "purge_face_data", "expire_subscriptions",
            "flushexpiredtokens", "sweep_orphan_files",
        ):
            self.assertIn(name, commands)


class RunCommandOnceTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_runs_the_command_and_reports_its_output(self):
        def fake(name, *args, stdout=None, **kw):
            stdout.write("done 3")

        with mock.patch.object(tasks, "call_command", side_effect=fake) as call:
            result = tasks.run_command_once("expire_subscriptions")

        self.assertEqual(result, {"command": "expire_subscriptions", "ok": True, "skipped": False, "output": "done 3"})
        self.assertEqual(call.call_args.args[0], "expire_subscriptions")

    def test_an_overlapping_run_is_skipped(self):
        cache.set("maintenance:expire_subscriptions:running", "1", 60)

        with mock.patch.object(tasks, "call_command") as call:
            result = tasks.run_command_once("expire_subscriptions")

        self.assertTrue(result["skipped"])
        call.assert_not_called()

    def test_the_lock_is_released_after_success_and_after_an_error(self):
        key = "maintenance:expire_subscriptions:running"

        with mock.patch.object(tasks, "call_command"):
            tasks.run_command_once("expire_subscriptions")
        self.assertIsNone(cache.get(key))

        with mock.patch.object(tasks, "call_command", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                tasks.run_command_once("expire_subscriptions")
        self.assertIsNone(cache.get(key))

    def test_a_known_command_error_is_reported_not_raised(self):
        with mock.patch.object(tasks, "call_command", side_effect=CommandError("Payments are not configured")):
            result = tasks.run_command_once("reconcile_payments")

        self.assertFalse(result["ok"])
        self.assertIn("not configured", result["output"])

    def test_each_task_runs_its_command(self):
        cases = {
            tasks.reconcile_payments: "reconcile_payments",
            tasks.close_stale_voice_calls: "close_stale_voice_calls",
            tasks.purge_face_data: "purge_face_data",
            tasks.expire_subscriptions: "expire_subscriptions",
            tasks.flush_expired_tokens: "flushexpiredtokens",
        }

        for task, command in cases.items():
            with mock.patch.object(tasks, "run_command_once", return_value={}) as run:
                task()

            run.assert_called_once_with(command)


class JobsAreRepeatable(TestCase):
    """The real commands, run twice: the second run changes nothing."""

    def run_twice(self, name):
        for _ in range(2):
            call_command(name, stdout=StringIO(), stderr=StringIO())

    def test_expire_subscriptions(self):
        self.run_twice("expire_subscriptions")

    def test_purge_face_data(self):
        self.run_twice("purge_face_data")

    def test_close_stale_voice_calls(self):
        self.run_twice("close_stale_voice_calls")

    def test_flushexpiredtokens(self):
        self.run_twice("flushexpiredtokens")

    def test_reconcile_payments_with_nothing_to_do(self):
        with mock.patch("payments.management.commands.reconcile_payments.reconcile_recent_orders",
                        return_value={"checked": 0, "settled": 0, "closed": 0, "pending": 0, "errors": 0}):
            self.run_twice("reconcile_payments")


# ---------------------------------------------------------------------
# Redis / Celery settings
# ---------------------------------------------------------------------

class RedisSettingsTests(SimpleTestCase):
    BASE = {
        "DJANGO_DEBUG": "True",
        "DJANGO_SECRET_KEY": "x" * 60,
        "CELERY_BROKER_URL": "",
        "CELERY_RESULT_BACKEND": "",
        "REDIS_URL": "",
    }

    def load(self, **over):
        env = {**self.BASE, **over}

        with mock.patch.dict(os.environ, env):
            import config.settings as module

            return importlib.reload(module)

    def tearDown(self):
        import config.settings as module

        importlib.reload(module)

    def test_without_redis_the_cache_is_per_process_and_celery_is_off(self):
        module = self.load()

        self.assertIn("locmem", module.CACHES["default"]["BACKEND"])
        self.assertFalse(module.FACE_SCAN_IN_CELERY)

    def test_redis_url_drives_cache_broker_and_results(self):
        module = self.load(REDIS_URL="redis://localhost:6379/1")

        self.assertIn("redis", module.CACHES["default"]["BACKEND"])
        self.assertEqual(module.CACHES["default"]["LOCATION"], "redis://localhost:6379/1")
        self.assertEqual(module.CELERY_BROKER_URL, "redis://localhost:6379/1")
        self.assertEqual(module.CELERY_RESULT_BACKEND, "redis://localhost:6379/1")
        self.assertTrue(module.FACE_SCAN_IN_CELERY)

    def test_the_cache_fails_fast_and_has_its_own_key_prefix(self):
        options = self.load(REDIS_URL="redis://localhost:6379/1").CACHES["default"]

        self.assertEqual(options["KEY_PREFIX"], "laverna")
        self.assertLessEqual(options["OPTIONS"]["socket_connect_timeout"], 5)
        self.assertLessEqual(options["OPTIONS"]["socket_timeout"], 5)

    def test_an_explicit_broker_url_wins(self):
        module = self.load(REDIS_URL="redis://localhost:6379/1", CELERY_BROKER_URL="redis://localhost:6379/2")

        self.assertEqual(module.CELERY_BROKER_URL, "redis://localhost:6379/2")
        self.assertEqual(module.CELERY_RESULT_BACKEND, "redis://localhost:6379/2")

    def test_long_jobs_are_not_prefetched(self):
        self.assertEqual(self.load().CELERY_WORKER_PREFETCH_MULTIPLIER, 1)


class ThrottleFailsOpenTests(TestCase):
    def test_a_cache_outage_does_not_break_requests(self):
        client = APIClient()

        with mock.patch("common.throttling.cache.get", side_effect=ConnectionError("redis down")):
            response = client.get(reverse("plan-list"))

        self.assertEqual(response.status_code, 200)


# ---------------------------------------------------------------------
# Readiness
# ---------------------------------------------------------------------

class ReadinessTests(TestCase):
    def setUp(self):
        health.forget_remembered_answer()
        self.addCleanup(health.forget_remembered_answer)
        self.url = reverse("health-ready")

    def get(self):
        return APIClient().get(self.url)

    def test_liveness_is_unchanged(self):
        response = APIClient().get(reverse("health-check"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_ready_when_database_and_cache_work(self):
        response = self.get()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ready", "checks": {"database": "ok", "cache": "ok"}})
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_503_when_the_database_is_down_and_no_error_text_leaks(self):
        with mock.patch.object(health, "_check_database", side_effect=Exception("password=hunter2 host=10.0.0.5")):
            response = self.get()

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["checks"]["database"], "fail")
        self.assertNotIn("hunter2", response.content.decode())
        self.assertNotIn("10.0.0.5", response.content.decode())

    def test_503_when_the_cache_is_down(self):
        with mock.patch.object(health, "_check_cache", side_effect=ConnectionError("down")):
            response = self.get()

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["checks"]["cache"], "fail")

    @override_settings(FACE_SCAN_IN_CELERY=False)
    def test_broker_is_not_checked_without_one(self):
        self.assertNotIn("broker", self.get().json()["checks"])

    @override_settings(FACE_SCAN_IN_CELERY=True)
    def test_broker_is_checked_when_configured(self):
        with mock.patch.object(health, "_check_broker", side_effect=ConnectionError("down")):
            response = self.get()

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["checks"]["broker"], "fail")

    @override_settings(FACE_SCAN_IN_CELERY=True)
    def test_broker_ok(self):
        with mock.patch.object(health, "_check_broker", return_value=True):
            self.assertEqual(self.get().json()["checks"]["broker"], "ok")

    def test_storage_is_off_by_default(self):
        with mock.patch.object(health, "_check_storage") as storage:
            self.get()

        storage.assert_not_called()

    @override_settings(HEALTH_CHECK_STORAGE=True)
    def test_storage_is_checked_when_switched_on(self):
        with mock.patch.object(health, "_check_storage", side_effect=Exception("bucket")):
            response = self.get()

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["checks"]["storage"], "fail")

    def test_the_answer_is_remembered_for_the_cache_window(self):
        with mock.patch.object(health, "_check_database", wraps=health._check_database) as database:
            self.get()
            self.get()
            self.get()

        self.assertEqual(database.call_count, 1)

    def test_the_answer_is_checked_again_after_the_window(self):
        with mock.patch.object(health, "_check_database", wraps=health._check_database) as database:
            self.get()
            health._remembered["until"] = time.monotonic() - 1
            self.get()

        self.assertEqual(database.call_count, 2)

    def test_a_failure_is_remembered_too_and_recovers(self):
        with mock.patch.object(health, "_check_database", side_effect=Exception("x")):
            self.assertEqual(self.get().status_code, 503)

        # Still remembered: even though the database is fine again.
        self.assertEqual(self.get().status_code, 503)
        health._remembered["until"] = time.monotonic() - 1
        self.assertEqual(self.get().status_code, 200)

    def test_it_needs_no_login(self):
        self.assertEqual(self.get().status_code, 200)


# ---------------------------------------------------------------------
# Orphan files
# ---------------------------------------------------------------------

class OrphanSweepTests(TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.storage = FileSystemStorage(location=str(self.root))
        self.media_root = override_settings(MEDIA_ROOT=str(self.root))
        self.media_root.enable()
        self.addCleanup(self.media_root.disable)

        # Every model file field uses this temporary storage.
        self.patches = [
            mock.patch.object(field, "storage", self.storage) for field in orphans._file_fields()
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)

        self.organizer = get_user_model().objects.create_user(
            mobile_number="9000007001", password="Strong@Pass91", full_name="Org", email="o1@example.com",
        )
        self.event = Event.objects.create(
            organizer=self.organizer, name="E", event_type="BIRTHDAY",
            event_date=timezone.localdate(), event_time="18:00",
        )

    def write(self, name, age_hours=48):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        old = time.time() - age_hours * 3600
        os.utime(path, (old, old))
        return name

    def referenced_media(self, name):
        return GalleryMedia.objects.create(event=self.event, media_type="IMAGE", file=name)

    def test_dry_run_lists_orphans_and_deletes_nothing(self):
        kept = self.write("gallery/2026/12/kept.jpg")
        self.referenced_media(kept)
        orphan = self.write("gallery/2026/12/orphan.jpg")

        result = orphans.sweep()

        self.assertEqual(result["orphans"], [orphan])
        self.assertEqual(result["deleted"], 0)
        self.assertTrue((self.root / orphan).exists())

    def test_apply_deletes_only_orphans(self):
        kept = self.write("gallery/2026/12/kept.jpg")
        self.referenced_media(kept)
        orphan = self.write("gallery/2026/12/orphan.jpg")

        result = orphans.sweep(apply=True)

        self.assertEqual(result["deleted"], 1)
        self.assertFalse((self.root / orphan).exists())
        self.assertTrue((self.root / kept).exists())

    def test_a_second_apply_finds_nothing(self):
        self.referenced_media(self.write("gallery/2026/12/kept.jpg"))
        self.write("gallery/2026/12/orphan.jpg")
        orphans.sweep(apply=True)

        again = orphans.sweep(apply=True)

        self.assertEqual(again["orphans"], [])
        self.assertEqual(again["deleted"], 0)

    def test_young_files_are_never_orphans(self):
        self.referenced_media(self.write("gallery/2026/12/kept.jpg"))
        young = self.write("gallery/2026/12/just-uploaded.jpg", age_hours=1)

        result = orphans.sweep(apply=True)

        self.assertEqual(result["orphans"], [])
        self.assertEqual(result["skipped_young"], 1)
        self.assertTrue((self.root / young).exists())

    def test_files_outside_upload_folders_are_never_touched(self):
        self.referenced_media(self.write("gallery/2026/12/kept.jpg"))
        backup = self.write("backups/db-2026-12-17.dump.age")
        stray = self.write("other/readme.txt")

        orphans.sweep(apply=True)

        self.assertTrue((self.root / backup).exists())
        self.assertTrue((self.root / stray).exists())

    def test_thumbnails_and_other_fields_count_as_referenced(self):
        main = self.write("gallery/2026/12/a.jpg")
        thumb = self.write("gallery/thumbnails/2026/12/a.jpg")
        cover = self.write("events/covers/c.jpg")
        GalleryMedia.objects.create(event=self.event, media_type="IMAGE", file=main, thumbnail=thumb)
        self.event.cover_image = cover
        self.event.save()

        self.assertEqual(orphans.sweep()["orphans"], [])

    def test_refuses_to_delete_when_the_database_refers_to_no_files(self):
        self.write("gallery/2026/12/a.jpg")
        self.write("gallery/2026/12/b.jpg")

        with self.assertRaises(orphans.SweepRefused):
            orphans.sweep(apply=True)

        self.assertTrue((self.root / "gallery/2026/12/a.jpg").exists())

    def test_dry_run_with_an_empty_database_just_reports(self):
        self.write("gallery/2026/12/a.jpg")

        self.assertEqual(len(orphans.sweep()["orphans"]), 1)

    def test_max_delete_caps_a_run(self):
        self.referenced_media(self.write("gallery/2026/12/kept.jpg"))
        for number in range(5):
            self.write(f"gallery/2026/12/orphan{number}.jpg")

        result = orphans.sweep(apply=True, max_delete=2)

        self.assertEqual(result["deleted"], 2)
        self.assertEqual(len(orphans.sweep()["orphans"]), 3)

    def test_nested_upload_folders_are_merged(self):
        roots = orphans.sweep_roots()[self.storage]

        self.assertIn("gallery", roots)
        self.assertNotIn("gallery/thumbnails", roots)

    def test_command_defaults_to_dry_run(self):
        self.referenced_media(self.write("gallery/2026/12/kept.jpg"))
        orphan = self.write("gallery/2026/12/orphan.jpg")
        out = StringIO()

        call_command("sweep_orphan_files", stdout=out)

        self.assertIn("dry run", out.getvalue())
        self.assertIn(orphan, out.getvalue())
        self.assertIn("--apply", out.getvalue())
        self.assertTrue((self.root / orphan).exists())

    def test_command_apply(self):
        self.referenced_media(self.write("gallery/2026/12/kept.jpg"))
        orphan = self.write("gallery/2026/12/orphan.jpg")

        call_command("sweep_orphan_files", "--apply", stdout=StringIO())

        self.assertFalse((self.root / orphan).exists())

    def test_command_validates_numbers_and_reports_refusal(self):
        with self.assertRaises(CommandError):
            call_command("sweep_orphan_files", "--min-age-hours", "0", stdout=StringIO())

        self.write("gallery/2026/12/a.jpg")

        with self.assertRaises(CommandError):
            call_command("sweep_orphan_files", "--apply", stdout=StringIO())
