"""Phase 4: the admin template API exposes channel and body_text."""

import io
import tempfile

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework.test import APIClient

from invitations.models import InvitationTemplate
from users.models import User

URL = "/api/admin-panel/templates/"


def png():
    buffer = io.BytesIO()
    Image.new("RGB", (16, 16), "white").save(buffer, format="PNG")
    return SimpleUploadedFile("bg.png", buffer.getvalue(), "image/png")


class AdminTemplateChannelTests(TestCase):
    def setUp(self):
        cache.clear()
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        override = override_settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)

        admin = User.objects.create_user(
            mobile_number="9000009001", password="Strong@Pass91", full_name="Admin", email="a@x.test", role="ADMIN",
        )
        self.client = APIClient()
        self.client.force_authenticate(admin)

    def create(self, **fields):
        return self.client.post(URL, {"name": "Card", "background_image": png(), **fields}, format="multipart")

    def test_sms_template_with_text(self):
        response = self.create(channel="SMS", body_text="Hi {guest_name}, join us for {event_name}")

        self.assertEqual(response.status_code, 201, response.content)
        template = InvitationTemplate.objects.get()
        self.assertEqual((template.channel, template.body_text[:2]), ("SMS", "Hi"))
        self.assertEqual(response.json()["data"]["channel"], "SMS")

    def test_list_shows_channel_and_text(self):
        self.create(channel="WHATSAPP", body_text="Hello {guest_name}")

        row = self.client.get(URL).json()["data"][0]

        self.assertEqual(row["channel"], "WHATSAPP")
        self.assertEqual(row["body_text"], "Hello {guest_name}")

    def test_default_stays_email(self):
        self.assertEqual(self.create().status_code, 201)
        self.assertEqual(InvitationTemplate.objects.get().channel, "EMAIL")

    def test_voice_is_refused(self):
        response = self.create(channel="VOICE_CALL", body_text="Hi {guest_name}")

        self.assertEqual(response.status_code, 400)
        self.assertFalse(InvitationTemplate.objects.exists())

    def test_text_channels_need_text(self):
        for channel in ("SMS", "WHATSAPP"):
            self.assertEqual(self.create(channel=channel).status_code, 400, channel)

    def test_unknown_placeholder_is_refused(self):
        self.assertEqual(self.create(channel="SMS", body_text="Hi {nickname}").status_code, 400)

    def test_switching_an_email_template_to_sms_needs_text(self):
        self.create()
        template = InvitationTemplate.objects.get()

        missing = self.client.patch(f"{URL}{template.pk}/", {"channel": "SMS"}, format="multipart")
        given = self.client.patch(f"{URL}{template.pk}/", {"channel": "SMS", "body_text": "Hi {guest_name}"}, format="multipart")

        self.assertEqual(missing.status_code, 400)
        self.assertEqual(given.status_code, 200, given.content)

    def test_body_text_length_is_capped(self):
        self.assertEqual(self.create(channel="SMS", body_text="x" * 1001).status_code, 400)
