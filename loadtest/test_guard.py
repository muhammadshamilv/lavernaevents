"""Tests for the load-test safety guard and the settings overlay.

    backend/venv/bin/python -m unittest discover -s loadtest -p 'test_*.py'

No database, network or real service is touched: the Django checks run in a
subprocess that only calls django.setup() (which opens no connection).
"""

import os
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent / "backend"
sys.path.insert(0, str(HERE))

import guard  # noqa: E402

SECRETISH = "sk_live_SHOULD_NEVER_BE_PRINTED_123"


def safe_local(**overrides):
    values = {
        "RAZORPAY_KEY_ID": "rzp_test_loadtest_placeholder",
        "FAST2SMS_API_KEY": guard.FAST2SMS_MOCK_KEY,
        "BREVO_API_KEY": "",
        "EMAIL_HOST": "",
        "EMAIL_BACKEND": "django.core.mail.backends.dummy.EmailBackend",
        "AWS_STORAGE_BUCKET_NAME": "",
        "DB_HOST": "127.0.0.1",
        "DB_PORT": 55432,
        "DB_NAME": "laverna_loadtest",
        "REDIS_URL": "redis://127.0.0.1:56379/0",
        "SMS_MOCK_INSTALLED": True,
    }
    values.update(overrides)
    return values


class TargetTests(unittest.TestCase):
    def test_localhost_allowed(self):
        for url in ("http://127.0.0.1:18000", "http://localhost:18000/", "http://[::1]:18000"):
            self.assertEqual(guard.check_target(url, {}), [], url)

    def test_unknown_host_refused(self):
        self.assertTrue(guard.check_target("https://example.com", {}))

    def test_allow_listed_without_confirm_refused(self):
        env = {"LOADTEST_ALLOWED_HOSTS": "staging.example.org"}
        problems = guard.check_target("https://staging.example.org", env)
        self.assertEqual(len(problems), 1)
        self.assertIn("LOADTEST_CONFIRM", problems[0])

    def test_allow_listed_with_confirm_allowed(self):
        env = {"LOADTEST_ALLOWED_HOSTS": " Staging.Example.org ,other", "LOADTEST_CONFIRM": "yes"}
        self.assertEqual(guard.check_target("https://staging.example.org/api", env), [])

    def test_confirm_without_allow_list_refused(self):
        self.assertTrue(guard.check_target("https://staging.example.org", {"LOADTEST_CONFIRM": "yes"}))

    def test_allow_list_is_exact_not_suffix(self):
        env = {"LOADTEST_ALLOWED_HOSTS": "example.org", "LOADTEST_CONFIRM": "yes"}
        self.assertTrue(guard.check_target("https://evil.example.org", env))

    def test_deny_list_beats_allow_list(self):
        for host in ("lavernaevents.com", "api.lavernaevents.com", "x.supabase.co", "laverna.onrender.com",
                     "lavernaevents.pages.dev"):
            env = {"LOADTEST_ALLOWED_HOSTS": host, "LOADTEST_CONFIRM": "yes"}
            self.assertTrue(guard.check_target(f"https://{host}", env), host)

    def test_real_local_service_ports_refused(self):
        for port in (5432, 5433, 6379):
            self.assertTrue(guard.check_target(f"http://127.0.0.1:{port}", {}), port)

    def test_bad_urls_refused(self):
        for url in ("", "ftp://127.0.0.1", "127.0.0.1:18000", "http://"):
            self.assertTrue(guard.check_target(url, {}), url)

    def test_cli_exit_codes(self):
        self.assertEqual(guard.main(["target", "http://127.0.0.1:18000"]), 0)
        self.assertEqual(guard.main(["target", "https://lavernaevents.com"]), 2)


class ServiceTests(unittest.TestCase):
    def test_safe_local_values_pass(self):
        self.assertEqual(guard.check_services(safe_local()), [])

    def test_live_razorpay_key_detected(self):
        self.assertTrue(guard.check_services(safe_local(RAZORPAY_KEY_ID="rzp_live_abc")))
        self.assertTrue(guard.check_services(safe_local(RAZORPAY_KEY_ID="rzp_live_abc"), remote=True))

    def test_real_fast2sms_key_detected(self):
        self.assertTrue(guard.check_services(safe_local(FAST2SMS_API_KEY="real")))
        self.assertTrue(guard.check_services(safe_local(FAST2SMS_API_KEY="real"), remote=True))

    def test_mock_not_installed_detected_locally(self):
        self.assertTrue(guard.check_services(safe_local(SMS_MOCK_INSTALLED=False)))

    def test_brevo_smtp_and_real_backends_detected(self):
        self.assertTrue(guard.check_services(safe_local(BREVO_API_KEY="x"), remote=True))
        self.assertTrue(guard.check_services(safe_local(EMAIL_HOST="smtp.example.org"), remote=True))
        self.assertTrue(guard.check_services(safe_local(EMAIL_BACKEND="anymail.backends.brevo.EmailBackend")))

    def test_bucket_refused_locally(self):
        self.assertTrue(guard.check_services(safe_local(AWS_STORAGE_BUCKET_NAME="media")))

    def test_real_local_postgres_and_redis_refused(self):
        self.assertTrue(guard.check_services(safe_local(DB_PORT=5432)))
        self.assertTrue(guard.check_services(safe_local(DB_PORT=5433)))
        self.assertTrue(guard.check_services(safe_local(DB_NAME="laverna")))
        self.assertTrue(guard.check_services(safe_local(REDIS_URL="redis://127.0.0.1:6379/0")))
        self.assertTrue(guard.check_services(safe_local(REDIS_URL="redis://127.0.0.1/0")))

    def test_hosted_database_refused_everywhere(self):
        host = "aws-0-ap-south-1.pooler.supabase.com"
        self.assertTrue(guard.check_services(safe_local(DB_HOST=host)))
        self.assertTrue(guard.check_services(safe_local(DB_HOST=host), remote=True))

    def test_remote_mode_accepts_blank_providers_and_vps_db(self):
        values = safe_local(FAST2SMS_API_KEY="", SMS_MOCK_INSTALLED=False, DB_HOST="127.0.0.1", DB_PORT=5432,
                            DB_NAME="laverna", REDIS_URL="redis://127.0.0.1:6379/0", AWS_STORAGE_BUCKET_NAME="r2")
        self.assertEqual(guard.check_services(values, remote=True), [])

    def test_values_never_in_messages(self):
        values = safe_local(RAZORPAY_KEY_ID="rzp_live_" + SECRETISH, FAST2SMS_API_KEY=SECRETISH,
                            BREVO_API_KEY=SECRETISH, EMAIL_HOST=SECRETISH, AWS_STORAGE_BUCKET_NAME=SECRETISH,
                            DB_HOST=SECRETISH + ".supabase.com", DB_NAME=SECRETISH,
                            REDIS_URL=f"redis://:{SECRETISH}@127.0.0.1:6379/0")
        problems = guard.check_services(values)
        self.assertGreater(len(problems), 5)
        self.assertNotIn(SECRETISH, "\n".join(problems))


def _run_django(settings_module: str, code: str, extra_env: dict) -> subprocess.CompletedProcess:
    env = {"PATH": os.environ.get("PATH", ""), "DJANGO_SETTINGS_MODULE": settings_module, **extra_env}
    return subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=env, capture_output=True, text=True,
                          timeout=120)


LOADTEST_ENV = {
    "PYTHONPATH": f"{BACKEND}{os.pathsep}{HERE / 'lt_django'}{os.pathsep}{HERE}",
    "LOADTEST_DB_PASSWORD": "unit-test-only",
    "LOADTEST_RESULTS_DIR": "/nonexistent-loadtest-results",
    "LOADTEST_PROXY_SECRET": "unit-test-proxy-secret-0123456789",
    "LOADTEST_MEDIA_ROOT": "/nonexistent-loadtest-media",
}


class SettingsOverlayTests(unittest.TestCase):
    def test_overlay_passes_the_guard_and_mocks_sms(self):
        code = (
            "import guard, sys\n"
            "v = guard.django_values()\n"
            "from django.conf import settings\n"
            "assert settings.DEBUG is False, 'DEBUG must be off at runtime'\n"
            "assert v['SMS_MOCK_INSTALLED'] is True\n"
            "sys.exit(guard.check_services(v) and 3 or 0)\n"
        )
        result = _run_django("loadtest_settings", code, LOADTEST_ENV)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    def test_overlay_ignores_backend_dotenv_and_outer_environment(self):
        # A real-looking key in the outer environment must be overwritten.
        env = dict(LOADTEST_ENV, FAST2SMS_API_KEY="outer-real-key", BREVO_API_KEY="outer", DB_PORT="5432")
        code = "import guard, sys; sys.exit(guard.check_services(guard.django_values()) and 3 or 0)"
        self.assertEqual(_run_django("loadtest_settings", code, env).returncode, 0)

    def test_overlay_refuses_without_run_variables(self):
        env = {"PYTHONPATH": LOADTEST_ENV["PYTHONPATH"]}
        result = _run_django("loadtest_settings", "import django; django.setup()", env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("LOADTEST_DB_PASSWORD", result.stderr)

    def test_backend_settings_never_load_the_mock(self):
        # The project's own settings (test settings wrap config.settings) with the
        # load-test folders on the path: the mock must still not be installed.
        code = (
            "import django, sys; django.setup()\n"
            "from notifications import fast2sms\n"
            "assert 'sms_mock' not in sys.modules\n"
            "assert 'loadtest_app' not in sys.modules\n"
            "assert not getattr(fast2sms.post_bulk_v2, '_loadtest_mock', False)\n"
        )
        result = _run_django("config.test_settings", code, {"PYTHONPATH": LOADTEST_ENV["PYTHONPATH"]})
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
