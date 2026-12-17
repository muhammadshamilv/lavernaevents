"""Phase 5A: strict production web settings, and nothing leaks when DEBUG is off."""

import importlib
import os
from unittest import mock

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from config.startup_checks import check_web_security_env

GOOD = dict(
    debug=False,
    allowed_hosts=["api.lavernaevents.com"],
    csrf_origins=["https://lavernaevents.com"],
    cors_origins=[],
    samesite="Lax",
)


class WebSecurityGuardTests(SimpleTestCase):
    def check(self, **over):
        check_web_security_env(**{**GOOD, **over})

    def test_a_good_production_setup_passes(self):
        self.check()

    def test_samesite_none_is_refused_even_in_debug(self):
        for value in ("None", "none", ""):
            with self.assertRaises(ImproperlyConfigured):
                self.check(samesite=value, debug=True)

    def test_samesite_strict_is_fine(self):
        self.check(samesite="Strict")

    def test_wildcard_host_is_refused(self):
        for hosts in (["*"], ["api.lavernaevents.com", "*"], ["."]):
            with self.assertRaises(ImproperlyConfigured):
                self.check(allowed_hosts=hosts)

    def test_localhost_only_hosts_are_refused_in_production(self):
        with self.assertRaises(ImproperlyConfigured):
            self.check(allowed_hosts=["localhost", "127.0.0.1"])

    def test_localhost_alongside_a_public_host_is_fine(self):
        self.check(allowed_hosts=["localhost", "api.lavernaevents.com"])

    def test_http_origins_are_refused_in_production(self):
        with self.assertRaises(ImproperlyConfigured):
            self.check(csrf_origins=["http://lavernaevents.com"])

        with self.assertRaises(ImproperlyConfigured):
            self.check(cors_origins=["http://localhost:5173"])

    def test_development_may_use_localhost_and_http(self):
        self.check(
            debug=True, allowed_hosts=["localhost"], csrf_origins=["http://localhost:5173"],
            cors_origins=["http://localhost:5173"],
        )

    def test_the_message_names_the_problem_and_no_values(self):
        with self.assertRaises(ImproperlyConfigured) as ctx:
            self.check(csrf_origins=["http://secret-host.example"])

        self.assertIn("CSRF_TRUSTED_ORIGINS", str(ctx.exception))
        self.assertNotIn("secret-host", str(ctx.exception))


class ProductionSettingsTests(SimpleTestCase):
    """Import the real settings module with production-like env names."""

    ENV = {
        "DJANGO_DEBUG": "False",
        "DJANGO_SECRET_KEY": "x" * 60,
        "DJANGO_ALLOWED_HOSTS": "api.example.com",
        "CSRF_TRUSTED_ORIGINS": "https://example.com",
        "CORS_ALLOWED_ORIGINS": "",
        "AUTH_COOKIE_SAMESITE": "Lax",
        "SECURE_SSL_REDIRECT": "True",
        "AWS_STORAGE_BUCKET_NAME": "bucket",
        "AWS_ACCESS_KEY_ID": "k",
        "AWS_SECRET_ACCESS_KEY": "s",
        "TRUSTED_PROXY_COUNT": "1",
        "RAZORPAY_KEY_ID": "rzp_test_x",
        "RAZORPAY_KEY_SECRET": "s",
        "RAZORPAY_WEBHOOK_SECRET": "s",
        "OTP_DELIVERY": "email",
        "SECURE_HSTS_SECONDS": "",
    }

    def load(self, **over):
        env = {**self.ENV, **over}
        env = {k: v for k, v in env.items() if v is not None}

        with mock.patch.dict(os.environ, env):
            if env.get("SECURE_HSTS_SECONDS") == "":
                os.environ.pop("SECURE_HSTS_SECONDS")

            import config.settings as module

            return importlib.reload(module)

    def tearDown(self):
        # Put the settings module back the way the test run had it.
        import config.settings as module

        importlib.reload(module)

    def test_hsts_is_on_by_default_without_subdomains_or_preload(self):
        module = self.load()

        self.assertEqual(module.SECURE_HSTS_SECONDS, 31536000)
        self.assertFalse(module.SECURE_HSTS_INCLUDE_SUBDOMAINS)
        self.assertFalse(module.SECURE_HSTS_PRELOAD)

    def test_cookies_and_headers_are_secure(self):
        module = self.load()

        self.assertTrue(module.SESSION_COOKIE_SECURE)
        self.assertTrue(module.CSRF_COOKIE_SECURE)
        self.assertTrue(module.AUTH_COOKIE_SECURE)
        self.assertTrue(module.SECURE_SSL_REDIRECT)
        self.assertEqual(module.SECURE_PROXY_SSL_HEADER, ("HTTP_X_FORWARDED_PROTO", "https"))
        self.assertEqual(module.X_FRAME_OPTIONS, "DENY")
        self.assertFalse(module.DEBUG)

    def test_both_health_endpoints_skip_the_https_redirect(self):
        import re

        exempt = self.load().SECURE_REDIRECT_EXEMPT

        for path in ("api/health/", "api/health/ready/"):
            self.assertTrue(any(re.match(pattern, path) for pattern in exempt), path)

        self.assertFalse(any(re.match(pattern, "api/auth/login/") for pattern in exempt))

    def test_cors_is_empty_unless_set(self):
        self.assertEqual(self.load().CORS_ALLOWED_ORIGINS, [])

    def test_the_browsable_api_is_off(self):
        renderers = self.load().REST_FRAMEWORK["DEFAULT_RENDERER_CLASSES"]

        self.assertEqual(renderers, ("rest_framework.renderers.JSONRenderer",))

    def test_refresh_rotation_is_on(self):
        jwt = self.load().SIMPLE_JWT

        self.assertTrue(jwt["ROTATE_REFRESH_TOKENS"])
        self.assertTrue(jwt["BLACKLIST_AFTER_ROTATION"])

    def test_wildcard_host_stops_startup(self):
        with self.assertRaises(ImproperlyConfigured):
            self.load(DJANGO_ALLOWED_HOSTS="*")

    def test_samesite_none_stops_startup(self):
        with self.assertRaises(ImproperlyConfigured):
            self.load(AUTH_COOKIE_SAMESITE="None")

    def test_insecure_secret_key_stops_startup(self):
        with self.assertRaises(ImproperlyConfigured):
            self.load(DJANGO_SECRET_KEY="django-insecure-abc")


@override_settings(DEBUG=False)
class NoDebugLeakageTests(TestCase):
    def test_unknown_api_path_gives_a_json_404_without_a_debug_page(self):
        response = APIClient().get("/api/does-not-exist/")

        self.assertEqual(response.status_code, 404)
        self.assertNotIn(b"DEBUG = True", response.content)
        self.assertNotIn(b"urlpatterns", response.content)

    def test_an_unhandled_error_is_generic_json_without_a_traceback(self):
        client = APIClient(raise_request_exception=False)

        with mock.patch("users.views.User.objects") as objects:
            objects.filter.side_effect = RuntimeError("secret-internal-detail /srv/app/file.py")
            response = client.post(
                reverse("forgot-password"), {"identifier": "9000000000"}, format="json",
            )

        body = response.content.decode()
        self.assertNotIn("secret-internal-detail", body)
        self.assertNotIn("Traceback", body)
        self.assertNotIn("/srv/app", body)

    def test_the_default_admin_path_is_configurable(self):
        from django.conf import settings

        self.assertTrue(settings.DJANGO_ADMIN_URL.endswith("/"))

    def test_health_check_exposes_only_a_status(self):
        response = APIClient().get(reverse("health-check"))

        self.assertEqual(response.json(), {"status": "ok"})
