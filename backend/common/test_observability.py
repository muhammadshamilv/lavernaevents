"""Phase 5C: Sentry is off without a DSN and never receives personal data; heartbeat."""

import importlib
import os
from unittest import mock

import requests
from django.test import SimpleTestCase, override_settings

from common import tasks
from config import observability
from config.observability import init_sentry, scrub_event, scrub_text

PHONE = "9876543210"
EMAIL = "priya.sharma@example.com"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJ1c2VyX2lkIjoxfQ.abcDEFghiJKL"


class ScrubTextTests(SimpleTestCase):
    def test_removes_email_phone_and_tokens(self):
        text = scrub_text(f"failed for {EMAIL} / +91 {PHONE[:5]} {PHONE[5:]} with {JWT} and Bearer abcdefghij123456")

        for secret in (EMAIL, PHONE, JWT, "abcdefghij123456", "priya"):
            self.assertNotIn(secret, text)

        self.assertIn("[email]", text)
        self.assertIn("[phone]", text)

    def test_plain_messages_are_kept(self):
        self.assertEqual(scrub_text("KeyError: 'plan' in memberships.services line 42"), "KeyError: 'plan' in memberships.services line 42")

    def test_short_numbers_are_not_phones(self):
        self.assertEqual(scrub_text("event 12345 guest 678"), "event 12345 guest 678")

    def test_long_random_strings_are_redacted(self):
        self.assertNotIn("a" * 40, scrub_text("key=" + "a" * 40))

    def test_non_strings_pass_through(self):
        self.assertIsNone(scrub_text(None))


class ScrubEventTests(SimpleTestCase):
    def event(self):
        return {
            "request": {
                "url": f"https://api.example.com/api/auth/login/?mobile={PHONE}",
                "method": "POST",
                "data": {"mobile_number": PHONE, "password": "hunter2hunter2"},
                "cookies": {"access_token": JWT},
                "headers": {"Authorization": f"Bearer {JWT}", "Cookie": "x=1"},
                "query_string": f"mobile={PHONE}",
            },
            "user": {"id": 5, "email": EMAIL, "ip_address": "1.2.3.4"},
            "breadcrumbs": {"values": [{"message": EMAIL}]},
            "exception": {"values": [{
                "type": "ValueError",
                "value": f"bad number {PHONE} for {EMAIL}",
                "stacktrace": {"frames": [{"filename": "a.py", "lineno": 3, "vars": {"password": "hunter2hunter2"}, "context_line": "x = \"hunter2hunter2\""}]},
            }]},
            "logentry": {"message": f"user {EMAIL} failed", "params": [PHONE]},
            "extra": {"mobile": PHONE},
        }

    def test_nothing_personal_survives(self):
        text = repr(scrub_event(self.event()))

        for secret in (PHONE, EMAIL, JWT, "hunter2", "1.2.3.4", "priya"):
            self.assertNotIn(secret, text)

    def test_useful_debugging_information_is_kept(self):
        event = scrub_event(self.event())

        self.assertEqual(event["request"]["method"], "POST")
        self.assertEqual(event["request"]["url"], "https://api.example.com/api/auth/login/")
        exception = event["exception"]["values"][0]
        self.assertEqual(exception["type"], "ValueError")
        self.assertEqual(exception["stacktrace"]["frames"][0]["lineno"], 3)
        self.assertEqual(exception["stacktrace"]["frames"][0]["filename"], "a.py")

    def test_an_event_without_a_request_is_fine(self):
        self.assertEqual(scrub_event({"message": "plain"}), {"message": "plain"})


class InitTests(SimpleTestCase):
    def test_off_without_a_dsn(self):
        with mock.patch("sentry_sdk.init") as init:
            self.assertFalse(init_sentry(dsn=""))
            self.assertFalse(init_sentry(dsn="   "))

        init.assert_not_called()

    def test_a_non_https_dsn_is_refused_without_echoing_it(self):
        with self.assertRaises(ValueError) as ctx:
            init_sentry(dsn="http://key@host.example/1")

        self.assertNotIn("key@", str(ctx.exception))

    def test_end_to_end_the_sent_event_has_no_personal_data(self):
        import sentry_sdk

        sent = []

        from sentry_sdk.transport import Transport

        class Capture(Transport):
            def __init__(self, options=None):
                super().__init__(options)

            def capture_envelope(self, envelope):
                for item in envelope.items:
                    if item.type == "event":
                        sent.append(item.payload.json)

        self.addCleanup(lambda: sentry_sdk.init(dsn=None))

        self.assertTrue(init_sentry(dsn="https://key@o1.ingest.example.com/1", transport=Capture))

        try:
            password = "hunter2hunter2"  # noqa: F841 - a local variable must not be sent
            raise ValueError(f"cannot text {PHONE} / {EMAIL}")
        except ValueError:
            sentry_sdk.capture_exception()

        sentry_sdk.flush()

        self.assertEqual(len(sent), 1)
        text = repr(sent[0])
        for secret in (PHONE, EMAIL, "hunter2"):
            self.assertNotIn(secret, text)
        self.assertEqual(sent[0]["exception"]["values"][0]["type"], "ValueError")


class SettingsTests(SimpleTestCase):
    def load(self, **env):
        base = {"DJANGO_DEBUG": "True", "DJANGO_SECRET_KEY": "x" * 60, "SENTRY_DSN": ""}

        with mock.patch.dict(os.environ, {**base, **env}):
            import config.settings as module

            return importlib.reload(module)

    def tearDown(self):
        import config.settings as module

        importlib.reload(module)

    def test_default_is_off(self):
        with mock.patch.object(observability, "init_sentry") as init:
            module = self.load()

        init.assert_not_called()
        self.assertEqual(module.SENTRY_DSN, "")
        self.assertEqual(module.SENTRY_TRACES_SAMPLE_RATE, 0.0)

    def test_a_dsn_starts_it_with_the_environment_names(self):
        with mock.patch.object(observability, "init_sentry") as init:
            self.load(SENTRY_DSN="https://k@o1.ingest.example.com/1", SENTRY_ENVIRONMENT="staging")

        self.assertEqual(init.call_args.kwargs["environment"], "staging")
        self.assertEqual(init.call_args.kwargs["traces_sample_rate"], 0.0)


class HeartbeatTests(SimpleTestCase):
    URL = "https://monitor.example.com/ping/SECRET-TOKEN-123"

    @override_settings(HEARTBEAT_URL="")
    def test_off_when_empty(self):
        with mock.patch("requests.get") as get:
            self.assertEqual(tasks.ping_heartbeat(), {"sent": False, "reason": "off"})

        get.assert_not_called()

    @override_settings(HEARTBEAT_URL=URL)
    def test_pings_the_url(self):
        with mock.patch("requests.get", return_value=mock.Mock(status_code=200)) as get:
            self.assertTrue(tasks.ping_heartbeat()["sent"])

        self.assertEqual(get.call_args.args[0], self.URL)
        self.assertEqual(get.call_args.kwargs["timeout"], 10)
        self.assertFalse(get.call_args.kwargs["allow_redirects"])

    @override_settings(HEARTBEAT_URL="http://monitor.example.com/x")
    def test_plain_http_is_refused(self):
        with mock.patch("requests.get") as get:
            self.assertEqual(tasks.ping_heartbeat()["reason"], "not_https")

        get.assert_not_called()

    @override_settings(HEARTBEAT_URL=URL)
    def test_a_network_error_never_raises_and_never_logs_the_url(self):
        error = requests.ConnectionError(f"HTTPSConnectionPool: failed for url {self.URL}")

        with mock.patch("requests.get", side_effect=error), self.assertLogs("common.tasks", "WARNING") as logs:
            result = tasks.ping_heartbeat()

        self.assertFalse(result["sent"])
        self.assertNotIn("SECRET-TOKEN", "".join(logs.output))
        self.assertNotIn("SECRET-TOKEN", repr(result))

    @override_settings(HEARTBEAT_URL=URL)
    def test_an_error_status_is_reported_not_raised(self):
        with mock.patch("requests.get", return_value=mock.Mock(status_code=500)):
            self.assertEqual(tasks.ping_heartbeat(), {"sent": False, "reason": "http_500"})

    def test_it_is_scheduled_every_five_minutes(self):
        from config.celery import app

        entry = [e for e in app.conf.beat_schedule.values() if e["task"] == "common.ping_heartbeat"]

        self.assertEqual(len(entry), 1)
        self.assertEqual(entry[0]["schedule"]._orig_minute, "*/5")
