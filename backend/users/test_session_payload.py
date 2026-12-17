"""Phase 4: login returns the same user payload as /auth/me/ (W7 F7), and
/auth/me/ answers 401 (never 5xx or 200) when there is no valid session,
so the frontend can tell "logged out" apart from "server trouble"."""

import io
import tempfile

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image
from rest_framework.test import APIClient

from .models import User

PASSWORD = "Strong@Pass91"


class LoginPayloadTests(TestCase):
    def setUp(self):
        cache.clear()
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        override = override_settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)

        self.user = User.objects.create_user(
            mobile_number="9000010001", password=PASSWORD, full_name="Asha", email="asha@x.test",
        )
        self.user.is_verified = True
        buffer = io.BytesIO()
        Image.new("RGB", (8, 8), "red").save(buffer, format="PNG")
        self.user.profile_image = SimpleUploadedFile("me.png", buffer.getvalue(), "image/png")
        self.user.save()
        self.client = APIClient()

    def login(self):
        return self.client.post(reverse("login"), {"mobile_number": "9000010001", "password": PASSWORD}, format="json")

    def test_login_user_matches_auth_me(self):
        login_user = self.login().json()["data"]["user"]
        me = self.client.get(reverse("me")).json()["data"]

        self.assertEqual(login_user, me)

    def test_login_includes_the_profile_image(self):
        self.assertTrue(self.login().json()["data"]["user"]["profile_image"])

    def test_no_tokens_in_the_body(self):
        body = self.login().json()["data"]

        self.assertEqual(set(body), {"user"})


class AuthMeWithoutSessionTests(TestCase):
    def test_no_cookie_is_401(self):
        self.assertEqual(APIClient().get(reverse("me")).status_code, 401)

    def test_a_garbage_cookie_is_401(self):
        client = APIClient()
        client.cookies["access_token"] = "not-a-token"

        self.assertEqual(client.get(reverse("me")).status_code, 401)
