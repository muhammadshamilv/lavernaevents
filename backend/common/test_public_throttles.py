"""Phase 5A: the public, unauthenticated endpoints (RSVP, calendar, share,
opt-out, QR scan, selfie, downloads, reviews) are rate limited per client IP,
guesses at tokens count too, and a client cannot dodge the limit by faking
its IP header."""

import uuid

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

SMALL = {
    "anon": "1000/min", "user": "1000/min",
    "guest_public": "3/min", "selfie": "2/min", "selfie_hour": "4/hour", "download": "3/min",
}


def with_rates(**over):
    rest = dict(settings.REST_FRAMEWORK)
    rest["DEFAULT_THROTTLE_RATES"] = {**SMALL, **over}

    return override_settings(REST_FRAMEWORK=rest, PROXY_SHARED_SECRET="s3cret", TRUSTED_PROXY_COUNT=1)


def from_ip(ip):
    return {"HTTP_X_CLIENT_IP": ip, "HTTP_X_PROXY_SECRET": "s3cret"}


@with_rates()
class PublicThrottleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.token = "t" * 32  # no such invitation: 404s must count too
        self.qr = uuid.uuid4()

    def hammer(self, method, url, times, ip="10.0.0.1", **kw):
        return [getattr(self.client, method)(url, **kw, **from_ip(ip)).status_code for _ in range(times)]

    def assert_limited(self, method, url, limit, **kw):
        codes = self.hammer(method, url, limit + 2, **kw)

        self.assertNotIn(429, codes[:limit], f"{url} limited too early: {codes}")
        self.assertEqual(codes[limit:], [429, 429], f"{url} not limited after {limit}: {codes}")

    def test_rsvp_page_get_and_post_share_one_budget(self):
        url = reverse("invitation-response", args=[self.token])

        codes = [self.client.get(url, **from_ip("10.0.0.2")).status_code for _ in range(2)]
        codes.append(self.client.post(url, {"status": "ACCEPTED"}, format="json", **from_ip("10.0.0.2")).status_code)
        codes.append(self.client.get(url, **from_ip("10.0.0.2")).status_code)

        self.assertEqual(codes[-1], 429)
        self.assertNotIn(429, codes[:3])

    def test_unknown_tokens_are_throttled_so_they_cannot_be_enumerated(self):
        codes = []

        for index in range(6):
            codes.append(
                self.client.get(reverse("invitation-response", args=[f"guess{index:027d}"]), **from_ip("10.0.0.3")).status_code
            )

        self.assertEqual(codes[:3], [404, 404, 404])
        self.assertEqual(set(codes[3:]), {429})

    def test_each_public_guest_page_is_limited(self):
        for name, method in (
            ("invitation-calendar", "get"), ("invitation-share", "get"), ("invitation-opt-out", "post"),
        ):
            cache.clear()
            self.assert_limited(method, reverse(name, args=[self.token]), 3)

        cache.clear()
        self.assert_limited("get", reverse("scanned-event", args=[self.qr]), 3)

    def test_the_selfie_endpoint_has_its_own_tight_limits(self):
        self.assert_limited("post", reverse("guest-selfie-match", args=[self.qr]), 2)

    def test_the_hourly_selfie_cap_holds_even_across_minutes(self):
        url = reverse("guest-selfie-match", args=[self.qr])

        with with_rates(selfie="100/min", selfie_hour="4/hour"):
            codes = self.hammer("post", url, 6, ip="10.0.0.4")

        self.assertEqual(codes[4:], [429, 429])

    def test_downloads_are_limited(self):
        self.assert_limited("get", reverse("guest-media-download", args=[self.qr, 1]), 3)

    def test_public_reviews_are_limited(self):
        self.assert_limited("get", reverse("reviews-public"), 3)

    def test_one_ip_being_limited_does_not_limit_another(self):
        url = reverse("invitation-response", args=[self.token])
        self.hammer("get", url, 5, ip="10.0.1.1")

        self.assertEqual(self.client.get(url, **from_ip("10.0.1.1")).status_code, 429)
        self.assertEqual(self.client.get(url, **from_ip("10.0.1.2")).status_code, 404)

    def test_a_429_uses_the_error_envelope_and_says_when_to_retry(self):
        url = reverse("invitation-response", args=[self.token])
        self.hammer("get", url, 3)

        response = self.client.get(url, **from_ip("10.0.0.1"))

        self.assertEqual(response.status_code, 429)
        self.assertFalse(response.json()["success"])
        self.assertTrue(int(response["Retry-After"]) >= 1)

    def test_a_fake_ip_header_without_the_proxy_secret_does_not_reset_the_limit(self):
        url = reverse("invitation-response", args=[self.token])
        codes = []

        for index in range(6):
            codes.append(self.client.get(url, HTTP_X_CLIENT_IP=f"10.9.9.{index}").status_code)  # no secret

        self.assertEqual(codes[3:], [429, 429, 429])

    def test_a_wrong_proxy_secret_is_ignored_too(self):
        url = reverse("invitation-response", args=[self.token])
        codes = [
            self.client.get(url, HTTP_X_CLIENT_IP=f"10.8.8.{i}", HTTP_X_PROXY_SECRET="wrong").status_code
            for i in range(6)
        ]

        self.assertEqual(codes[3:], [429, 429, 429])

    def test_budgets_are_separate_per_scope(self):
        self.hammer("get", reverse("invitation-response", args=[self.token]), 5, ip="10.0.2.1")

        # The guest-page budget (RSVP, reviews, scan landing) is spent; the
        # download budget of the same IP is separate.
        self.assertEqual(self.client.get(reverse("reviews-public"), **from_ip("10.0.2.1")).status_code, 429)
        self.assertNotEqual(
            self.client.get(reverse("guest-media-download", args=[self.qr, 1]), **from_ip("10.0.2.1")).status_code, 429,
        )
