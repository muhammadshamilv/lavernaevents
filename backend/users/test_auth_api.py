"""Phase 5A: auth over HTTP (register, OTP, lockout, login, refresh rotation
with its grace window, logout, password change/reset, cookie flags) and the
Origin check for cookie-authenticated writes."""

from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

from .models import MobileOTP, User
from .services import RESEND_COOLDOWN_SECONDS

PASSWORD = "Strong@Pass91"
NEW_PASSWORD = "Another@Pass92"
MOBILE = "9000020001"
ORIGIN = {"HTTP_ORIGIN": "http://testserver"}


def make_user(mobile=MOBILE, verified=True, **extra):
    user = User.objects.create_user(
        mobile_number=mobile, password=PASSWORD, full_name="Test User",
        email=f"u{mobile}@x.test", **extra,
    )
    user.is_verified = verified
    user.save()
    return user


def login(client, mobile=MOBILE, password=PASSWORD):
    # A real browser always sends Origin on a POST.
    return client.post(
        reverse("login"), {"mobile_number": mobile, "password": password}, format="json", **ORIGIN,
    )


class AuthTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()


class RegisterTests(AuthTestCase):
    payload = {
        "full_name": "New Person", "email": "new@x.test", "mobile_number": "9000020010",
        "password": PASSWORD, "password_confirm": PASSWORD,
    }

    def register(self, **over):
        return self.client.post(reverse("register"), {**self.payload, **over}, format="json")

    def test_register_creates_an_unverified_organizer_and_an_otp(self):
        response = self.register()

        self.assertEqual(response.status_code, 201)
        user = User.objects.get(email="new@x.test")
        self.assertEqual(user.role, User.Role.ORGANIZER)
        self.assertFalse(user.is_verified)
        self.assertTrue(MobileOTP.objects.filter(user=user, purpose=MobileOTP.Purpose.VERIFY_MOBILE).exists())
        self.assertNotIn("access_token", response.cookies)
        self.assertNotIn("password", response.content.decode())

    def test_admin_role_cannot_be_self_assigned(self):
        self.assertEqual(self.register(role="ADMIN").status_code, 400)
        self.assertFalse(User.objects.filter(email="new@x.test").exists())

    def test_photographer_role_is_allowed(self):
        self.assertEqual(self.register(role="PHOTOGRAPHER").status_code, 201)

    def test_duplicate_mobile_and_email_are_refused(self):
        self.assertEqual(self.register().status_code, 201)
        self.assertEqual(self.register(email="other@x.test").status_code, 400)
        self.assertEqual(self.register(mobile_number="9000020011").status_code, 400)

    def test_password_mismatch_and_weak_password_are_refused(self):
        self.assertEqual(self.register(password_confirm="Different@Pass1").status_code, 400)
        self.assertEqual(self.register(password="12345678", password_confirm="12345678").status_code, 400)


class VerifyMobileTests(AuthTestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user(verified=False)
        self.otp = MobileOTP.create_for_user(self.user, purpose=MobileOTP.Purpose.VERIFY_MOBILE)

    def verify(self, code):
        return self.client.post(reverse("verify-mobile"), {"mobile_number": MOBILE, "code": code}, format="json")

    def wrong(self):
        return "000000" if self.otp.code != "000000" else "111111"

    def test_right_code_verifies_once(self):
        self.assertEqual(self.verify(self.otp.code).status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_verified)

    def test_wrong_code_counts_attempts_then_the_code_dies(self):
        for _ in range(MobileOTP.MAX_ATTEMPTS):
            self.assertEqual(self.verify(self.wrong()).status_code, 400)

        # The right code no longer works: lockout.
        self.assertEqual(self.verify(self.otp.code).status_code, 400)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_verified)

    def test_expired_code_is_refused(self):
        MobileOTP.objects.filter(pk=self.otp.pk).update(expires_at=timezone.now() - timedelta(seconds=1))

        response = self.verify(self.otp.code)

        self.assertEqual(response.status_code, 400)
        self.assertIn("expired", response.json()["message"])

    def test_unknown_number_gets_the_generic_answer(self):
        response = self.client.post(
            reverse("verify-mobile"), {"mobile_number": "9000029999", "code": "123456"}, format="json",
        )

        self.assertEqual(response.status_code, 400)

    def test_resend_respects_the_cooldown(self):
        first = self.client.post(reverse("resend-otp"), {"mobile_number": MOBILE}, format="json")
        again = self.client.post(reverse("resend-otp"), {"mobile_number": MOBILE}, format="json")

        # Both answer the same shape whether or not a code went out.
        self.assertEqual(first.status_code, again.status_code)
        self.assertEqual(
            MobileOTP.objects.filter(user=self.user, purpose=MobileOTP.Purpose.VERIFY_MOBILE).count(), 1,
        )

    def test_resend_after_the_cooldown_issues_a_new_code(self):
        MobileOTP.objects.filter(pk=self.otp.pk).update(
            created_at=timezone.now() - timedelta(seconds=RESEND_COOLDOWN_SECONDS + 1)
        )

        self.client.post(reverse("resend-otp"), {"mobile_number": MOBILE}, format="json")

        self.assertEqual(MobileOTP.objects.filter(user=self.user).count(), 2)


class LoginTests(AuthTestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user()

    def test_cookie_flags(self):
        response = login(self.client)

        self.assertEqual(response.status_code, 200)

        for name in ("access_token", "refresh_token"):
            cookie = response.cookies[name]
            self.assertTrue(cookie["httponly"])
            self.assertEqual(cookie["samesite"], "Lax")
            self.assertEqual(cookie["path"], "/")
            self.assertEqual(cookie["domain"], "")

    @override_settings(AUTH_COOKIE_SECURE=True)
    def test_cookies_are_secure_when_configured(self):
        response = login(self.client)

        self.assertTrue(response.cookies["access_token"]["secure"])
        self.assertTrue(response.cookies["refresh_token"]["secure"])

    def test_bad_password_is_a_generic_401(self):
        response = login(self.client, password="Wrong@Pass000")

        self.assertEqual(response.status_code, 401)
        self.assertNotIn("access_token", response.cookies)

    def test_unknown_user_gets_the_same_answer_as_a_bad_password(self):
        a = login(self.client, mobile="9000029998")
        b = login(self.client, password="Wrong@Pass000")

        self.assertEqual((a.status_code, a.json()["message"]), (b.status_code, b.json()["message"]))

    def test_suspended_user_is_refused(self):
        User.objects.filter(pk=self.user.pk).update(is_suspended=True)

        self.assertEqual(login(self.client).status_code, 403)

    def test_inactive_user_is_refused(self):
        User.objects.filter(pk=self.user.pk).update(is_active=False)

        self.assertEqual(login(self.client).status_code, 401)

    def test_mobile_in_other_formats_works(self):
        for form in ("+919000020001", "09000020001", "91 9000020001"):
            cache.clear()
            self.assertEqual(login(self.client, mobile=form).status_code, 200, form)

    def test_suspension_takes_effect_on_the_next_request(self):
        login(self.client)
        self.assertEqual(self.client.get(reverse("me")).status_code, 200)

        User.objects.filter(pk=self.user.pk).update(is_suspended=True)

        self.assertEqual(self.client.get(reverse("me")).status_code, 401)

    def test_login_is_throttled_per_identifier(self):
        statuses = {login(self.client, password="Wrong@Pass000").status_code for _ in range(12)}

        self.assertIn(429, statuses)


class RefreshTests(AuthTestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.old = login(self.client).cookies["refresh_token"].value

    def refresh_with(self, token, **extra):
        client = APIClient()
        client.cookies["refresh_token"] = token
        return client.post(reverse("token-refresh"), **extra)

    def test_refresh_rotates_the_refresh_token(self):
        response = self.refresh_with(self.old)

        self.assertEqual(response.status_code, 200)
        self.assertIn("access_token", response.cookies)
        new = response.cookies["refresh_token"].value
        self.assertNotEqual(new, self.old)
        self.assertTrue(response.cookies["refresh_token"]["httponly"])
        self.assertTrue(BlacklistedToken.objects.filter(token__token=self.old).exists())
        self.assertTrue(OutstandingToken.objects.filter(token=new).exists())

    def test_the_new_refresh_token_works_and_rotates_again(self):
        new = self.refresh_with(self.old).cookies["refresh_token"].value

        self.assertEqual(self.refresh_with(new).status_code, 200)

    def test_old_token_inside_the_grace_window_gets_an_access_token_only(self):
        self.refresh_with(self.old)

        second = self.refresh_with(self.old)

        self.assertEqual(second.status_code, 200)
        self.assertIn("access_token", second.cookies)
        self.assertNotIn("refresh_token", second.cookies)

    def test_old_token_after_the_grace_window_is_refused(self):
        self.refresh_with(self.old)
        BlacklistedToken.objects.update(
            blacklisted_at=timezone.now() - timedelta(seconds=settings.REFRESH_REUSE_GRACE_SECONDS + 5)
        )

        response = self.refresh_with(self.old)

        self.assertEqual(response.status_code, 401)
        self.assertNotIn("access_token", [k for k, v in response.cookies.items() if v.value])

    def test_grace_does_not_apply_to_a_suspended_user(self):
        self.refresh_with(self.old)
        User.objects.filter(pk=self.user.pk).update(is_suspended=True)

        self.assertEqual(self.refresh_with(self.old).status_code, 401)

    def test_missing_cookie_is_401(self):
        self.assertEqual(APIClient().post(reverse("token-refresh")).status_code, 401)

    def test_garbage_token_is_401(self):
        self.assertEqual(self.refresh_with("not-a-token").status_code, 401)

    def test_an_access_token_is_not_accepted_as_a_refresh_token(self):
        client = APIClient()
        access = login(client).cookies["access_token"].value

        self.assertEqual(self.refresh_with(access).status_code, 401)

    def test_suspended_user_cannot_refresh(self):
        User.objects.filter(pk=self.user.pk).update(is_suspended=True)

        self.assertEqual(self.refresh_with(self.old).status_code, 401)

    def test_deleted_user_cannot_refresh(self):
        OutstandingToken.objects.all().delete()
        User.objects.filter(pk=self.user.pk).delete()

        self.assertEqual(self.refresh_with(self.old).status_code, 401)


class LogoutTests(AuthTestCase):
    def setUp(self):
        super().setUp()
        make_user()

    def test_logout_blacklists_the_refresh_token_and_clears_cookies(self):
        refresh = login(self.client).cookies["refresh_token"].value

        response = self.client.post(reverse("logout"), **ORIGIN)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.cookies["access_token"].value, "")
        self.assertEqual(response.cookies["refresh_token"].value, "")
        self.assertTrue(BlacklistedToken.objects.filter(token__token=refresh).exists())

    def test_a_logged_out_refresh_token_is_dead_at_once_no_grace(self):
        refresh = login(self.client).cookies["refresh_token"].value
        self.client.post(reverse("logout"), **ORIGIN)

        other = APIClient()
        other.cookies["refresh_token"] = refresh

        self.assertEqual(other.post(reverse("token-refresh")).status_code, 401)

    def test_logout_without_a_session_is_fine(self):
        self.assertEqual(APIClient().post(reverse("logout")).status_code, 200)


class PasswordTests(AuthTestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user()

    def test_change_password_revokes_old_sessions_with_no_grace(self):
        old_refresh = login(self.client).cookies["refresh_token"].value

        response = self.client.post(
            reverse("change-password"),
            {"current_password": PASSWORD, "new_password": NEW_PASSWORD, "new_password_confirm": NEW_PASSWORD},
            format="json", **ORIGIN,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(login(APIClient(), password=NEW_PASSWORD).status_code, 200)
        self.assertEqual(login(APIClient()).status_code, 401)

        other = APIClient()
        other.cookies["refresh_token"] = old_refresh
        self.assertEqual(other.post(reverse("token-refresh")).status_code, 401)

    def test_change_password_needs_the_current_password(self):
        login(self.client)

        response = self.client.post(
            reverse("change-password"),
            {"current_password": "Wrong@Pass000", "new_password": NEW_PASSWORD, "new_password_confirm": NEW_PASSWORD},
            format="json", **ORIGIN,
        )

        self.assertEqual(response.status_code, 400)

    def forgot(self, identifier):
        return self.client.post(reverse("forgot-password"), {"identifier": identifier}, format="json", **ORIGIN)

    def test_forgot_password_answer_is_the_same_for_known_and_unknown(self):
        known = self.forgot(MOBILE)
        unknown = self.forgot("9000029997")

        self.assertEqual(known.status_code, unknown.status_code)
        self.assertEqual(known.json()["message"], unknown.json()["message"])
        self.assertEqual(MobileOTP.objects.filter(purpose=MobileOTP.Purpose.RESET_PASSWORD).count(), 1)

    def test_reset_password_flow_revokes_sessions_and_burns_the_code(self):
        old_refresh = login(self.client).cookies["refresh_token"].value
        self.forgot(MOBILE)
        code = MobileOTP.objects.get(purpose=MobileOTP.Purpose.RESET_PASSWORD).code
        body = {
            "identifier": MOBILE, "code": code,
            "new_password": NEW_PASSWORD, "new_password_confirm": NEW_PASSWORD,
        }

        self.assertEqual(self.client.post(reverse("reset-password"), body, format="json", **ORIGIN).status_code, 200)
        self.assertEqual(self.client.post(reverse("reset-password"), body, format="json", **ORIGIN).status_code, 400)
        self.assertEqual(login(APIClient(), password=NEW_PASSWORD).status_code, 200)

        other = APIClient()
        other.cookies["refresh_token"] = old_refresh
        self.assertEqual(other.post(reverse("token-refresh")).status_code, 401)

    def test_reset_with_a_wrong_code_locks_out_after_five_tries(self):
        self.forgot(MOBILE)
        code = MobileOTP.objects.get(purpose=MobileOTP.Purpose.RESET_PASSWORD).code
        wrong = "000000" if code != "000000" else "111111"
        body = {"identifier": MOBILE, "new_password": NEW_PASSWORD, "new_password_confirm": NEW_PASSWORD}

        for _ in range(MobileOTP.MAX_ATTEMPTS):
            cache.clear()  # the per-identifier throttle is a separate limit
            self.assertEqual(
                self.client.post(reverse("reset-password"), {**body, "code": wrong}, format="json").status_code, 400,
            )

        cache.clear()
        self.assertEqual(
            self.client.post(reverse("reset-password"), {**body, "code": code}, format="json").status_code, 400,
        )
        self.assertEqual(login(APIClient(), password=PASSWORD).status_code, 200)


class ProfileTests(AuthTestCase):
    def test_me_requires_a_session_and_hides_secrets(self):
        make_user()
        self.assertEqual(APIClient().get(reverse("me")).status_code, 401)

        login(self.client)
        body = self.client.get(reverse("me")).content.decode()

        for word in ("password", "token", "otp"):
            self.assertNotIn(word, body.lower())

    def test_patch_me_ignores_role_and_verification_fields(self):
        user = make_user()
        login(self.client)

        self.client.patch(
            reverse("me"), {"full_name": "Renamed", "role": "ADMIN", "is_verified": False, "email": "z@x.test"},
            format="json", **ORIGIN,
        )

        user.refresh_from_db()
        self.assertEqual(user.full_name, "Renamed")
        self.assertEqual(user.role, User.Role.ORGANIZER)
        self.assertTrue(user.is_verified)
        self.assertEqual(user.email, f"u{MOBILE}@x.test")


class OriginCheckTests(AuthTestCase):
    """Cookie-authenticated writes need an allowed Origin/Referer."""

    def setUp(self):
        super().setUp()
        make_user()
        login(self.client)

    def patch_me(self, **headers):
        return self.client.patch(reverse("me"), {"full_name": "Changed"}, format="json", **headers)

    def test_write_without_origin_or_referer_is_refused(self):
        response = self.patch_me()

        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.json()["success"])

    def test_write_from_a_foreign_origin_is_refused(self):
        self.assertEqual(self.patch_me(HTTP_ORIGIN="https://evil.example").status_code, 403)

    def test_origin_null_is_refused(self):
        self.assertEqual(self.patch_me(HTTP_ORIGIN="null").status_code, 403)

    def test_write_from_the_same_host_is_allowed(self):
        self.assertEqual(self.patch_me(HTTP_ORIGIN="http://testserver").status_code, 200)

    def test_referer_is_used_when_there_is_no_origin(self):
        self.assertEqual(self.patch_me(HTTP_REFERER="http://testserver/portal/account").status_code, 200)
        self.assertEqual(self.patch_me(HTTP_REFERER="https://evil.example/x").status_code, 403)

    @override_settings(CSRF_TRUSTED_ORIGINS=["https://app.example.com"])
    def test_a_trusted_origin_is_allowed(self):
        self.assertEqual(self.patch_me(HTTP_ORIGIN="https://app.example.com").status_code, 200)
        self.assertEqual(self.patch_me(HTTP_ORIGIN="https://app.example.com.evil.io").status_code, 403)

    @override_settings(CSRF_TRUSTED_ORIGINS=["https://*.example.com"])
    def test_wildcard_trusted_origins_match_subdomains_only(self):
        self.assertEqual(self.patch_me(HTTP_ORIGIN="https://app.example.com").status_code, 200)
        self.assertEqual(self.patch_me(HTTP_ORIGIN="https://example.com.evil.io").status_code, 403)

    @override_settings(FRONTEND_URL="https://lavernaevents.com")
    def test_the_frontend_origin_is_allowed(self):
        self.assertEqual(self.patch_me(HTTP_ORIGIN="https://lavernaevents.com").status_code, 200)

    def test_reads_need_no_origin(self):
        self.assertEqual(self.client.get(reverse("me")).status_code, 200)

    def test_bearer_requests_are_exempt(self):
        access = self.client.cookies["access_token"].value
        bearer = APIClient()

        response = bearer.patch(
            reverse("me"), {"full_name": "Via Bearer"}, format="json", HTTP_AUTHORIZATION=f"Bearer {access}",
        )

        self.assertEqual(response.status_code, 200)

    def test_a_public_endpoint_is_not_blocked_for_an_anonymous_caller(self):
        self.assertEqual(APIClient().post(reverse("forgot-password"), {"identifier": "x"}, format="json").status_code, 200)


class CookieAuthEdgeTests(AuthTestCase):
    def test_a_stale_cookie_does_not_break_a_public_endpoint(self):
        make_user()
        self.client.cookies["access_token"] = "stale.invalid.token"

        self.assertEqual(login(self.client).status_code, 200)

    def test_header_takes_priority_over_the_cookie(self):
        make_user()
        other = make_user("9000020002")
        login(self.client, mobile="9000020002")
        cookie_user_token = self.client.cookies["access_token"].value
        self.client.cookies["access_token"] = "stale.invalid.token"

        response = self.client.get(reverse("me"), HTTP_AUTHORIZATION=f"Bearer {cookie_user_token}")

        self.assertEqual(response.json()["data"]["id"], other.id)
