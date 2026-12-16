"""The one place that talks to Fast2SMS's bulkV2 SMS API (DLT route).

Used by OTP SMS (users/services.py) and invitation/reminder SMS
(notifications/services.py). No Django model imports, so it is easy to test.

Payload fields follow Fast2SMS's documented POST /dev/bulkV2 for the DLT
route: route, sender_id, message (the Message ID shown in Fast2SMS's DLT
Manager), variables_values ("|"-separated, in template order) and numbers
(10-digit Indian numbers). There is no `flash` field in that spec, so none
is sent.
"""

import logging

import requests

from common.phone import default_country_code, normalize_phone_digits

logger = logging.getLogger(__name__)

BULK_V2_URL = "https://www.fast2sms.com/dev/bulkV2"
TIMEOUT_SECONDS = 20


def indian_national_number(mobile_number: str = "", *, digits: str | None = None) -> str | None:
    """The 10-digit national number Fast2SMS wants, or None when the number
    is not an Indian mobile number (Fast2SMS only delivers inside India).

    Pass `digits` (with country code) when the caller already converted the
    number its own way; otherwise `mobile_number` is read as typed input.
    """

    country_code = default_country_code()

    if digits is None:
        digits = normalize_phone_digits(mobile_number or "")

    if digits.startswith(country_code) and len(digits) == len(country_code) + 10:
        return digits[len(country_code):]

    return None


def missing_names(pairs) -> list[str]:
    """Names (never values) of the settings in `pairs` that are blank."""

    return [name for name, value in pairs if not str(value or "").strip()]


def dlt_payload(*, sender_id: str, message_id: str, values: str, number: str) -> dict:
    return {
        "route": "dlt",
        "sender_id": sender_id,
        "message": message_id,
        "variables_values": values,
        "numbers": number,
    }


def post_bulk_v2(api_key: str, payload: dict) -> tuple[bool, dict, int]:
    """POST one request. Returns (ok, response json, http status).

    Never raises: a network error or a non-JSON reply comes back as
    ok=False with a short "message", and http status 0 when nothing was
    received. Nothing here logs the payload (it holds phone numbers and,
    for OTP, the code).
    """

    try:
        response = requests.post(
            BULK_V2_URL,
            json=payload,
            headers={"authorization": api_key, "Content-Type": "application/json"},
            timeout=TIMEOUT_SECONDS,
        )
    except Exception as exc:
        logger.warning("Fast2SMS request did not complete: %s", exc.__class__.__name__)
        return False, {"message": f"could not reach Fast2SMS ({exc.__class__.__name__})"}, 0

    try:
        data = response.json()
    except ValueError:
        data = {"message": (response.text or "")[:200]}

    if not isinstance(data, dict):
        data = {"message": str(data)[:200]}

    ok = response.status_code == 200 and bool(data.get("return"))

    return ok, data, response.status_code


def response_detail(data: dict, http_status: int) -> str:
    """Fast2SMS's message (a string or a list of strings) as one line."""

    raw = data.get("message", "")
    detail = ", ".join(str(m) for m in raw) if isinstance(raw, list) else str(raw)

    return detail or f"HTTP {http_status}"
