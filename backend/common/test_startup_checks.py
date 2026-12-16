from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from config.startup_checks import check_payments_env, check_production_env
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


class PaymentsEnvTests(SimpleTestCase):
    KEYS = {"key_id": "rzp_test_abc", "key_secret": "s3cr3t-value", "webhook_secret": "wh-value"}

    def check(self, *, debug=False, enabled=True, **keys):
        check_payments_env(debug=debug, enabled=enabled, **{**self.KEYS, **keys})

    def test_all_set_passes(self):
        self.check()

    def test_live_key_passes(self):
        self.check(key_id="rzp_live_abc")

    def test_missing_variables_are_named_without_values(self):
        with self.assertRaises(ImproperlyConfigured) as caught:
            self.check(key_secret="", webhook_secret="  ")

        message = str(caught.exception)
        self.assertIn("RAZORPAY_KEY_SECRET", message)
        self.assertIn("RAZORPAY_WEBHOOK_SECRET", message)
        self.assertNotIn("Missing: RAZORPAY_KEY_ID", message)
        for value in self.KEYS.values():
            self.assertNotIn(value, message)

    def test_missing_key_id_is_named(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "Missing: RAZORPAY_KEY_ID."):
            self.check(key_id="")

    def test_wrong_key_prefix_fails_without_echoing_it(self):
        with self.assertRaises(ImproperlyConfigured) as caught:
            self.check(key_id="key_wrongvalue")

        self.assertIn("rzp_test_", str(caught.exception))
        self.assertNotIn("key_wrongvalue", str(caught.exception))

    def test_payments_off_skips_the_check(self):
        self.check(enabled=False, key_id="", key_secret="", webhook_secret="")

    def test_debug_skips_the_check(self):
        self.check(debug=True, key_id="", key_secret="", webhook_secret="")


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
