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
