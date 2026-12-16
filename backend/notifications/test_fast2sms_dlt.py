"""SMS sent through Fast2SMS's DLT route: the cleaned variable values, the
query-style link that is whitelisted with Jio, and the separate reminder
template. Nothing here calls Fast2SMS - requests.post is replaced - and no
database is used."""

import os
from datetime import date, time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, override_settings

from notifications import services
from notifications.dlt import ALPHANUMERIC_MAX_LENGTH, dlt_alphanumeric, join_variable_values


class DltAlphanumericTests(SimpleTestCase):
    def test_plain_name_is_unchanged(self):
        self.assertEqual(dlt_alphanumeric("Anil and Meera Wedding"), "Anil and Meera Wedding")

    def test_apostrophes_are_dropped_and_symbols_become_spaces(self):
        self.assertEqual(dlt_alphanumeric("Meera's Baby-Shower & Tea"), "Meeras Baby Shower Tea")

    def test_spaces_collapse_and_are_trimmed(self):
        self.assertEqual(dlt_alphanumeric("  Anil    Kumar \n"), "Anil Kumar")

    def test_long_text_is_cut_at_a_word_within_the_limit(self):
        text = "Anil and Meera Grand Wedding Reception Celebration"
        result = dlt_alphanumeric(text)

        self.assertLessEqual(len(result), ALPHANUMERIC_MAX_LENGTH)
        self.assertEqual(result, "Anil and Meera Grand Wedding Reception")

    def test_one_very_long_word_is_cut_hard(self):
        result = dlt_alphanumeric("A" * 100)

        self.assertEqual(len(result), ALPHANUMERIC_MAX_LENGTH)

    def test_text_with_no_usable_characters_uses_the_fallback(self):
        self.assertEqual(dlt_alphanumeric("അനില്", fallback="Guest"), "Guest")
        self.assertEqual(dlt_alphanumeric(None, fallback="Guest"), "Guest")
        self.assertEqual(dlt_alphanumeric(""), "")

    def test_join_removes_the_separator_from_values(self):
        self.assertEqual(join_variable_values(["Anil", "a|b", "https://x.com/r?t=1"]), "Anil|a b|https://x.com/r?t=1")


def _invitation(guest_name="Anil", event_name="Anil and Meera Wedding", venue="Grand Hall"):
    event = SimpleNamespace(
        name=event_name,
        event_date=date(2026, 12, 20),
        event_time=time(19, 0),
        event_end_time=None,
        venue_name=venue,
        organizer=SimpleNamespace(full_name="Host"),
    )
    guest = SimpleNamespace(name=guest_name, mobile_number="9188560170")

    return SimpleNamespace(event=event, guest=guest, response_token="Ab3-dE9_xK2m")


def _ok_response():
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {"return": True, "message": ["SMS sent successfully."]}

    return response


BASE_ENV = {
    "FAST2SMS_API_KEY": "test-key",
    "FAST2SMS_ROUTE": "dlt",
    "FAST2SMS_SENDER_ID": "LAVERN",
    "FAST2SMS_TEMPLATE_ID": "111111",
    "FAST2SMS_VARIABLES": "name,link",
}

OPTIONAL_ENV = ("FAST2SMS_REMINDER_TEMPLATE_ID", "FAST2SMS_REMINDER_VARIABLES")


@override_settings(FRONTEND_GUEST_RESPONSE_URL="https://lavernaevents.com/respond")
class Fast2SmsDltPayloadTests(SimpleTestCase):
    def _send(self, invitation=None, env=None, is_reminder=False):
        invitation = invitation or _invitation()
        log = MagicMock()
        full_env = {**BASE_ENV, **(env or {})}

        with patch.dict(os.environ, full_env):
            for name in OPTIONAL_ENV:
                if name not in (env or {}):
                    os.environ.pop(name, None)

            with patch("requests.post", return_value=_ok_response()) as post:
                services._send_via_fast2sms(invitation, log, invitation.guest, is_reminder=is_reminder)

        self.assertEqual(post.call_count, 1)

        return post.call_args.kwargs["json"], log

    def test_link_builder_has_a_path_style_and_a_query_style(self):
        self.assertEqual(
            services.build_response_link("TOKEN123"),
            "https://lavernaevents.com/respond/TOKEN123",
        )
        self.assertEqual(
            services.build_response_link("TOKEN123", query_style=True),
            "https://lavernaevents.com/respond?t=TOKEN123",
        )

    def test_invitation_payload_uses_the_whitelisted_link_and_cleaned_name(self):
        payload, log = self._send(_invitation(guest_name="Anil K."))

        self.assertEqual(payload["route"], "dlt")
        self.assertEqual(payload["sender_id"], "LAVERN")
        self.assertEqual(payload["message"], "111111")
        self.assertEqual(payload["numbers"], "9188560170")
        self.assertEqual(
            payload["variables_values"],
            "Anil K|https://lavernaevents.com/respond?t=Ab3-dE9_xK2m",
        )
        self.assertEqual(log.status, services.NotificationLog.Status.SENT)

    def test_event_name_is_cut_to_the_slot_limit(self):
        invitation = _invitation(event_name="Anil and Meera Grand Wedding Reception Celebration Night")
        payload, _log = self._send(invitation, env={"FAST2SMS_VARIABLES": "event,link"})

        event_value = payload["variables_values"].split("|")[0]

        self.assertLessEqual(len(event_value), ALPHANUMERIC_MAX_LENGTH)
        self.assertEqual(event_value, "Anil and Meera Grand Wedding Reception")

    def test_a_name_with_no_latin_letters_falls_back_to_guest(self):
        payload, _log = self._send(_invitation(guest_name="അനില്"))

        self.assertTrue(payload["variables_values"].startswith("Guest|"))

    def test_reminder_uses_its_own_template_and_variables_when_set(self):
        payload, _log = self._send(
            env={"FAST2SMS_REMINDER_TEMPLATE_ID": "222222", "FAST2SMS_REMINDER_VARIABLES": "event,link"},
            is_reminder=True,
        )

        self.assertEqual(payload["message"], "222222")
        self.assertEqual(
            payload["variables_values"],
            "Anil and Meera Wedding|https://lavernaevents.com/respond?t=Ab3-dE9_xK2m",
        )

    def test_reminder_falls_back_to_the_invitation_template_when_not_set(self):
        payload, _log = self._send(is_reminder=True)

        self.assertEqual(payload["message"], "111111")
        self.assertTrue(payload["variables_values"].startswith("Anil|"))

    def test_invitation_ignores_the_reminder_template(self):
        payload, _log = self._send(
            env={"FAST2SMS_REMINDER_TEMPLATE_ID": "222222", "FAST2SMS_REMINDER_VARIABLES": "event,link"},
            is_reminder=False,
        )

        self.assertEqual(payload["message"], "111111")

    def test_missing_sender_id_is_reported_and_nothing_is_sent(self):
        invitation = _invitation()
        log = MagicMock()

        with patch.dict(os.environ, {**BASE_ENV, "FAST2SMS_SENDER_ID": ""}):
            with patch("requests.post") as post:
                with self.assertRaises(services.NotificationError) as caught:
                    services._send_via_fast2sms(invitation, log, invitation.guest)

        self.assertEqual(caught.exception.code, "sms_not_configured")
        post.assert_not_called()

    def test_sms_text_for_other_providers_carries_the_query_link(self):
        invitation = _invitation()
        invitation.event.event_date = date(2026, 12, 20)

        text = services._build_message_for_channel(invitation, services.NotificationLog.Channel.SMS)

        self.assertIn("https://lavernaevents.com/respond?t=Ab3-dE9_xK2m", text)