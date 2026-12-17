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


def check_web_security_env(
    *, debug: bool, allowed_hosts: list, csrf_origins: list, cors_origins: list, samesite: str
) -> None:
    """Strict host, origin and cookie settings.

    * SameSite=None is refused always (it would make every cookie-authenticated
      write cross-site; the Origin check in users/authentication.py is a second
      line of defence, not a licence).
    * With DEBUG off: ALLOWED_HOSTS must hold a real public host (no "*", not
      only localhost); trusted and CORS origins must be https:// and not "*".
    """

    problems = []

    if (samesite or "").strip().lower() not in ("lax", "strict"):
        problems.append("AUTH_COOKIE_SAMESITE must be Lax or Strict.")

    if not debug:
        hosts = [h.strip() for h in allowed_hosts if h.strip()]
        public = [h for h in hosts if h not in ("localhost", "127.0.0.1", "[::1]")]

        if any(h in ("*", ".") for h in hosts):
            problems.append("DJANGO_ALLOWED_HOSTS must not contain a wildcard.")
        elif not public:
            problems.append(
                "DJANGO_ALLOWED_HOSTS lists only localhost. Set it to your public host names."
            )

        for name, origins in (
            ("CSRF_TRUSTED_ORIGINS", csrf_origins),
            ("CORS_ALLOWED_ORIGINS", cors_origins),
        ):
            bad = [o for o in origins if not o.strip().startswith("https://")]

            if bad:
                problems.append(f"{name} must hold https:// origins only.")

    if problems:
        raise ImproperlyConfigured("Web security settings are unsafe. " + " ".join(problems))
