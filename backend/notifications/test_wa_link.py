"""The wa.me link carries the whole letter, so it must not be length-limited.

SQLite (used by tests) ignores varchar limits, so the field type itself is
asserted too: that is what protects the Postgres deployment.
"""

from types import SimpleNamespace

from django.db import models
from django.test import SimpleTestCase, TestCase

from notifications.models import NotificationLog
from notifications.services import build_wa_link

LONG_LETTER = "പ്രിയപ്പെട്ട സുഹൃത്തേ, ഞങ്ങളുടെ വിവാഹത്തിന് നിങ്ങളെ ക്ഷണിക്കുന്നു. " * 30


def _long_link() -> str:
    invitation = SimpleNamespace(guest=SimpleNamespace(mobile_number="9876543210"))
    return build_wa_link(invitation, LONG_LETTER)


class WaLinkFieldTests(SimpleTestCase):
    def test_field_has_no_length_limit(self):
        field = NotificationLog._meta.get_field("wa_link")

        self.assertIsInstance(field, models.TextField)
        self.assertIsNone(field.max_length)

    def test_long_malayalam_letter_builds_a_link_over_1000_characters(self):
        self.assertGreater(len(_long_link()), 1000)


class WaLinkStorageTests(TestCase):
    def test_long_link_is_stored_unchanged(self):
        from datetime import date, time

        from django.contrib.auth import get_user_model

        from events.models import Event
        from guests.models import Guest
        from invitations.models import Invitation, InvitationTemplate

        organizer = get_user_model().objects.create_user(
            mobile_number="+919000000001", email="org@example.com", password="pass-12345", full_name="Org"
        )
        event = Event.objects.create(
            organizer=organizer,
            name="Wedding",
            event_date=date(2027, 1, 1),
            event_time=time(18, 0),
            venue_name="Hall",
        )
        guest = Guest.objects.create(event=event, name="Guest", mobile_number="9876543210")
        template = InvitationTemplate.objects.create(name="T", channel="WHATSAPP", body_text="Hi")
        invitation = Invitation.objects.create(
            event=event, guest=guest, template=template, response_token="t" * 32
        )
        link = _long_link()

        log = NotificationLog.objects.create(
            invitation=invitation,
            guest=guest,
            channel=NotificationLog.Channel.WHATSAPP,
            wa_link=link,
        )
        log.refresh_from_db()

        self.assertEqual(log.wa_link, link)
