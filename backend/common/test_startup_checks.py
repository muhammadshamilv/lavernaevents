from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from config.startup_checks import check_production_env
from users import services


class ProductionEnvTests(SimpleTestCase):
    def check(self, *, debug=False, bucket="media", secret="", count=""):
        check_production_env(debug=debug, bucket=bucket, proxy_secret=secret, proxy_count=count)

    def test_secret_only_passes(self):
        self.check(secret="s")

    def test_proxy_count_only_passes(self):
        self.check(count="1")

    def test_proxy_count_zero_counts_as_set(self):
        self.check(count="0")

    def test_both_pass(self):
        self.check(secret="s", count="1")

    def test_neither_fails(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "TRUSTED_PROXY_COUNT"):
            self.check()

    def test_missing_bucket_fails_and_is_provider_neutral(self):
        with self.assertRaises(ImproperlyConfigured) as caught:
            self.check(bucket="", secret="s")

        self.assertIn("AWS_STORAGE_BUCKET_NAME", str(caught.exception))
        self.assertNotIn("supabase", str(caught.exception).lower())

    def test_debug_skips_every_check(self):
        self.check(debug=True, bucket="")


class ConsoleOtpModeTests(SimpleTestCase):
    def modes(self):
        with patch.object(services, "config", return_value="console,email"):
            return services._delivery_modes()

    @override_settings(OTP_CONSOLE_ALLOWED=False)
    def test_console_is_dropped_in_production_with_a_warning(self):
        with self.assertLogs("users.services", "WARNING"):
            self.assertEqual(self.modes(), ["email"])

    @override_settings(OTP_CONSOLE_ALLOWED=True)
    def test_console_is_used_in_development(self):
        self.assertEqual(self.modes(), ["console", "email"])
