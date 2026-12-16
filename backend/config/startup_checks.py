"""Refuse to start a production deployment that would silently misbehave."""

from django.core.exceptions import ImproperlyConfigured


def check_production_env(*, debug: bool, bucket: str, proxy_secret: str, proxy_count: str) -> None:
    """`proxy_count` is the raw TRUSTED_PROXY_COUNT value, "" when not set."""

    if debug:
        return

    problems = []

    if not bucket.strip():
        problems.append(
            "AWS_STORAGE_BUCKET_NAME is not set, so uploads would go to the server's own disk. "
            "Set it (with the other AWS_* variables of your S3-compatible storage)."
        )

    if not proxy_secret.strip() and not str(proxy_count).strip():
        problems.append(
            "Neither PROXY_SHARED_SECRET nor TRUSTED_PROXY_COUNT is set, so rate limits cannot "
            "tell visitors apart. Set PROXY_SHARED_SECRET (behind the frontend proxy) or "
            "TRUSTED_PROXY_COUNT (number of reverse proxies in front of Django)."
        )

    if problems:
        raise ImproperlyConfigured("Production settings are incomplete. " + " ".join(problems))


RAZORPAY_KEY_PREFIXES = ("rzp_test_", "rzp_live_")


def check_payments_env(
    *, debug: bool, enabled: bool, key_id: str, key_secret: str, webhook_secret: str
) -> None:
    """With DEBUG off and payments on, the three Razorpay variables must be set.

    The message names the missing variables only, never a value.
    """

    if debug or not enabled:
        return

    missing = [
        name
        for name, value in (
            ("RAZORPAY_KEY_ID", key_id),
            ("RAZORPAY_KEY_SECRET", key_secret),
            ("RAZORPAY_WEBHOOK_SECRET", webhook_secret),
        )
        if not (value or "").strip()
    ]

    problems = []

    if missing:
        problems.append("Missing: " + ", ".join(missing) + ".")

    if "RAZORPAY_KEY_ID" not in missing and not key_id.strip().startswith(RAZORPAY_KEY_PREFIXES):
        problems.append("RAZORPAY_KEY_ID must start with rzp_test_ or rzp_live_.")

    if problems:
        raise ImproperlyConfigured(
            "Online payments are on (PAYMENTS_ENABLED) but not configured. "
            + " ".join(problems)
            + " Set them, or set PAYMENTS_ENABLED=False."
        )


OTP_SMS_VARIABLES = ("FAST2SMS_API_KEY", "FAST2SMS_SENDER_ID", "FAST2SMS_OTP_TEMPLATE_ID")


def check_otp_sms_env(*, debug: bool, otp_delivery: str, values: dict) -> None:
    """With DEBUG off and "sms" in OTP_DELIVERY, the OTP SMS settings must be
    set, because OTP SMS only ever goes out on the DLT route (no fallback).

    `values` maps each name in OTP_SMS_VARIABLES to its value. The message
    names the missing variables only, never a value. With OTP_DELIVERY=email
    (no "sms") nothing is required, so a deployment can run before the DLT
    template is approved.
    """

    if debug:
        return

    modes = {mode.strip().lower() for mode in (otp_delivery or "").split(",")}

    if "sms" not in modes:
        return

    missing = [name for name in OTP_SMS_VARIABLES if not str(values.get(name) or "").strip()]

    if missing:
        raise ImproperlyConfigured(
            "OTP_DELIVERY includes sms but OTP SMS is not configured. Missing: "
            + ", ".join(missing)
            + ". Set them, or remove sms from OTP_DELIVERY."
        )
