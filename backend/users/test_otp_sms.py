"""OTP SMS on Fast2SMS's DLT route (audit S-4). requests.post is always
replaced: nothing here reaches Fast2SMS."""

import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import requests
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, TestCase

from config.startup_checks import OTP_SMS_VARIABLES, check_otp_sms_env
from notifications.fast2sms import BULK_V2_URL
from users import services
from users.models import MobileOTP

OTP_ENV = {
    "FAST2SMS_API_KEY": "test-key",
    "FAST2SMS_SENDER_ID": "LAVERN",
    "FAST2SMS_OTP_TEMPLATE_ID": "333333",
}


def _response(status=200, body=None, json_error=False):
    response = MagicMock()
    response.status_code = status
    response.text = "<html>gateway error</html>"

    if json_error:
        response.json.side_effect = ValueError("no json")
    else:
        response.json.return_value = body if body is not None else {"return": True, "request_id": "r1"}

    return response


def _user(mobile="9188560170"):
    return SimpleNamespace(mobile_number=mobile)


class OtpSmsPayloadTests(SimpleTestCase):
    def _send(self, env=None, user=None, response=None):
        with patch.dict(os.environ, {**OTP_ENV, **(env or {})}):
            with patch("requests.post", return_value=response or _response()) as post:
                services._send_otp_sms(user or _user(), "text", "subject", "482913")

        return post

    def test_payload_is_the_dlt_route_with_the_code_as_the_only_variable(self):
        post = self._send()

        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.args[0], BULK_V2_URL)
        self.assertEqual(
            post.call_args.kwargs["json"],
            {
                "route": "dlt",
                "sender_id": "LAVERN",
                "message": "333333",
                "variables_values": "482913",
                "numbers": "9188560170",
            },
        )
        self.assertEqual(post.call_args.kwargs["headers"]["authorization"], "test-key")
        self.assertEqual(post.call_args.kwargs["timeout"], 20)

    def test_no_flash_field_and_no_free_text(self):
        payload = self._send().call_args.kwargs["json"]

        self.assertNotIn("flash", payload)
        self.assertNotEqual(payload["message"], "text")

    def test_old_route_setting_is_ignored(self):
        payload = self._send(env={"FAST2SMS_OTP_ROUTE": "q"}).call_args.kwargs["json"]

        self.assertEqual(payload["route"], "dlt")

    def test_number_with_country_code_is_sent_as_ten_digits(self):
        payload = self._send(user=_user("+91 91885 60170")).call_args.kwargs["json"]

        self.assertEqual(payload["numbers"], "9188560170")

    def test_each_missing_setting_is_named_and_nothing_is_sent(self):
        for name in OTP_SMS_VARIABLES:
            with self.subTest(name=name):
                with patch.dict(os.environ, {**OTP_ENV, name: ""}):
                    with patch("requests.post") as post:
                        with self.assertRaises(RuntimeError) as caught:
                            services._send_otp_sms(_user(), "text", "subject", "1")

                post.assert_not_called()
                self.assertIn(name, str(caught.exception))
                self.assertNotIn("test-key", str(caught.exception))

    def test_foreign_number_is_refused_before_any_request(self):
        with patch.dict(os.environ, OTP_ENV):
            with patch("requests.post") as post:
                with self.assertRaisesMessage(RuntimeError, "Indian"):
                    services._send_otp_sms(_user("+447911123456"), "text", "subject", "1")

        post.assert_not_called()

    def test_return_false_is_an_error(self):
        response = _response(400, {"return": False, "status_code": 424, "message": "Invalid Message ID"})

        with self.assertRaises(RuntimeError) as caught:
            self._send(response=response)

        self.assertIn("424", str(caught.exception))
        self.assertIn("Invalid Message ID", str(caught.exception))

    def test_http_error_with_return_true_is_still_an_error(self):
        with self.assertRaises(RuntimeError):
            self._send(response=_response(500, {"return": True}))

    def test_non_json_reply_is_an_error(self):
        with self.assertRaises(RuntimeError):
            self._send(response=_response(502, json_error=True))

    def test_network_error_is_an_error_without_the_code(self):
        with patch.dict(os.environ, OTP_ENV):
            with patch("requests.post", side_effect=requests.Timeout("slow")):
                with self.assertRaises(RuntimeError) as caught:
                    services._send_otp_sms(_user(), "text", "subject", "482913")

        self.assertNotIn("482913", str(caught.exception))


class OtpSmsStartupCheckTests(SimpleTestCase):
    def check(self, delivery, debug=False, **overrides):
        check_otp_sms_env(debug=debug, otp_delivery=delivery, values={**OTP_ENV, **overrides})

    def test_complete_settings_pass(self):
        self.check("email,sms")

    def test_missing_settings_fail_naming_them_only(self):
        with self.assertRaises(ImproperlyConfigured) as caught:
            self.check("email,sms", FAST2SMS_OTP_TEMPLATE_ID="", FAST2SMS_SENDER_ID=" ")

        message = str(caught.exception)
        self.assertIn("FAST2SMS_OTP_TEMPLATE_ID", message)
        self.assertIn("FAST2SMS_SENDER_ID", message)
        self.assertNotIn("FAST2SMS_API_KEY", message)
        self.assertNotIn("test-key", message)

    def test_email_only_needs_nothing(self):
        self.check("email", FAST2SMS_API_KEY="", FAST2SMS_SENDER_ID="", FAST2SMS_OTP_TEMPLATE_ID="")

    def test_sms_is_matched_as_a_whole_mode(self):
        self.check(" Email , SMSX ", FAST2SMS_OTP_TEMPLATE_ID="")

        with self.assertRaises(ImproperlyConfigured):
            self.check(" Email , SMS ", FAST2SMS_OTP_TEMPLATE_ID="")

    def test_debug_skips_the_check(self):
        self.check("sms", debug=True, FAST2SMS_API_KEY="")


class SendOtpBySmsTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            mobile_number="9188560170",
            email="otp-user@example.com",
            full_name="OTP User",
            password="a-strong-pass-123",
        )

    def test_send_otp_delivers_by_sms(self):
        with patch.dict(os.environ, {**OTP_ENV, "OTP_DELIVERY": "sms"}):
            with patch("requests.post", return_value=_response()) as post:
                otp = services.send_otp(self.user, MobileOTP.Purpose.VERIFY_MOBILE)

        self.assertEqual(otp.delivered_via, ["sms"])
        self.assertEqual(post.call_args.kwargs["json"]["variables_values"], otp.code)

    def test_unconfigured_sms_is_logged_and_not_reported_as_delivered(self):
        with patch.dict(os.environ, {"OTP_DELIVERY": "sms", "FAST2SMS_OTP_TEMPLATE_ID": ""}):
            with patch("requests.post") as post:
                with self.assertLogs("users.services", level="ERROR") as logs:
                    otp = services.send_otp(self.user, MobileOTP.Purpose.VERIFY_MOBILE)

        post.assert_not_called()
        self.assertEqual(otp.delivered_via, [])
        self.assertIn("FAST2SMS_OTP_TEMPLATE_ID", "\n".join(logs.output))
