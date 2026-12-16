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
        # Blank (never removed): a removed name would make decouple read .env.
        full_env = {**{name: "" for name in OPTIONAL_ENV}, **BASE_ENV, **(env or {})}

        with patch.dict(os.environ, full_env):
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

@override_settings(FRONTEND_GUEST_RESPONSE_URL="https://lavernaevents.com/respond")
class Fast2SmsSafetyTests(SimpleTestCase):
    def _post(self, env=None, response=None, invitation=None, debug=False):
        invitation = invitation or _invitation()
        log = MagicMock()
        full_env = {**{name: "" for name in OPTIONAL_ENV}, **BASE_ENV, **(env or {})}

        with override_settings(DEBUG=debug), patch.dict(os.environ, full_env):
            with patch("requests.post", return_value=response or _ok_response()) as post:
                services._send_via_fast2sms(invitation, log, invitation.guest)

        return post, log

    def test_invitation_payload_has_no_flash_field(self):
        post, _log = self._post()

        self.assertNotIn("flash", post.call_args.kwargs["json"])

    def test_free_text_route_is_ignored_in_production(self):
        post, _log = self._post(env={"FAST2SMS_ROUTE": "q"}, debug=False)

        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["route"], "dlt")
        self.assertEqual(payload["message"], "111111")

    def test_free_text_route_works_only_with_debug_on(self):
        post, _log = self._post(env={"FAST2SMS_ROUTE": "q"}, debug=True)

        self.assertEqual(post.call_args.kwargs["json"]["route"], "q")

    def test_blank_route_and_variables_fall_back_to_the_defaults(self):
        post, _log = self._post(env={"FAST2SMS_ROUTE": "", "FAST2SMS_VARIABLES": ""})

        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["route"], "dlt")
        self.assertEqual(payload["variables_values"].count("|"), 3)

    def test_rejected_template_is_reported_and_logged_as_failed(self):
        response = MagicMock(status_code=400)
        response.json.return_value = {"return": False, "status_code": 424, "message": "Invalid Message ID"}

        with self.assertRaises(services.NotificationError) as caught:
            self._post(response=response)

        self.assertEqual(caught.exception.code, "sms_send_failed")
        self.assertIn("template", caught.exception.message)

    def test_wallet_balance_error_is_named(self):
        response = MagicMock(status_code=400)
        response.json.return_value = {"return": False, "status_code": 416, "message": "Low balance"}

        with self.assertRaises(services.NotificationError) as caught:
            self._post(response=response)

        self.assertIn("no balance", caught.exception.message)

    def test_network_error_marks_the_log_failed(self):
        invitation = _invitation()
        log = MagicMock()

        with patch.dict(os.environ, {**{n: "" for n in OPTIONAL_ENV}, **BASE_ENV}):
            with patch("requests.post", side_effect=OSError("down")):
                with self.assertRaises(services.NotificationError):
                    services._send_via_fast2sms(invitation, log, invitation.guest)

        self.assertEqual(log.status, services.NotificationLog.Status.FAILED)

    def test_foreign_number_is_refused_before_any_request(self):
        invitation = _invitation()
        invitation.guest.mobile_number = "447911123456"
        log = MagicMock()

        with patch.dict(os.environ, {**{n: "" for n in OPTIONAL_ENV}, **BASE_ENV}):
            with patch("requests.post") as post:
                with self.assertRaises(services.NotificationError) as caught:
                    services._send_via_fast2sms(invitation, log, invitation.guest)

        post.assert_not_called()
        self.assertEqual(caught.exception.code, "sms_international_unsupported")


class DltTimeTests(SimpleTestCase):
    """F17: the time fits an {#alphanumeric#} slot (no ':' or '-')."""

    def test_on_the_hour(self):
        from notifications.dlt import dlt_time

        self.assertEqual(dlt_time(time(19, 0)), "7 PM")

    def test_with_minutes_and_an_end(self):
        from notifications.dlt import dlt_time

        self.assertEqual(dlt_time(time(9, 30), time(12, 5)), "9 30 AM to 12 05 PM")

    def test_midnight_and_noon(self):
        from notifications.dlt import dlt_time

        self.assertEqual(dlt_time(time(0, 0)), "12 AM")
        self.assertEqual(dlt_time(time(12, 0)), "12 PM")

    def test_output_passes_the_alphanumeric_cleaner_unchanged(self):
        from notifications.dlt import dlt_time

        value = dlt_time(time(19, 45), time(22, 0))

        self.assertEqual(dlt_alphanumeric(value), value)

    def test_time_slot_in_the_sms_payload_is_clean(self):
        invitation = _invitation()
        invitation.event.event_end_time = time(22, 0)
        log = MagicMock()
        env = {**{n: "" for n in OPTIONAL_ENV}, **BASE_ENV, "FAST2SMS_VARIABLES": "date,time"}

        with patch.dict(os.environ, env), patch("requests.post", return_value=_ok_response()) as post:
            services._send_via_fast2sms(invitation, log, invitation.guest)

        self.assertEqual(post.call_args.kwargs["json"]["variables_values"], "20 Dec 2026|7 PM to 10 PM")


class EmailFailureLogTests(SimpleTestCase):
    """F12: a failed email is logged with ids only."""

    def test_the_address_is_not_logged(self):
        from django.core import mail

        guest = SimpleNamespace(pk=41, email="asha.private@example.com", name="Asha Private")
        invitation = MagicMock(pk=42, guest=guest, image_file=None)
        log = MagicMock()

        with patch.object(services.NotificationLog.objects, "create", return_value=log), \
                patch.object(services, "build_email_identity", return_value=("From <f@example.com>", [])), \
                patch.object(services, "build_invitation_html", return_value="<p>x</p>"), \
                patch.object(services, "build_response_link", return_value="https://x/r"), \
                patch.object(services, "build_invitation_image_link", return_value=""), \
                patch.object(mail.EmailMultiAlternatives, "send", side_effect=OSError("550 asha.private@example.com rejected")):
            with self.assertLogs("notifications.services", level="ERROR") as logs, \
                    self.assertRaises(services.NotificationError):
                services._send_via_email(invitation, "message", organizer=SimpleNamespace(full_name="Org"))

        output = "\n".join(logs.output)
        self.assertIn("guest=41", output)
        self.assertNotIn("asha.private", output)
        self.assertNotIn("Asha Private", output)
