"""Safety guard for every load-test run. Prints variable NAMES only, never values.

    python loadtest/guard.py target http://127.0.0.1:18000
    python loadtest/guard.py django            # local run, under loadtest_settings
    python loadtest/guard.py django --remote   # on the staging VPS, its own settings

Target rule: localhost / 127.0.0.1 / ::1 is allowed. Any other host must be
listed exactly in LOADTEST_ALLOWED_HOSTS (comma separated) AND the run needs
LOADTEST_CONFIRM=yes. Production and test-hosting domains are refused even when
allow-listed. Exit code 0 = OK, 2 = refused.

Service rule: the run fails on a Razorpay live key, a real Fast2SMS key, any
Brevo or SMTP email setup, and (locally) anything but the throwaway Postgres on
127.0.0.1:55432, Redis on 127.0.0.1:56379 and local media storage.
"""

import os
import sys
from urllib.parse import urlsplit

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
# Never a load-test target, whatever the allow-list says.
DENY_EXACT = frozenset({"lavernaevents.com", "www.lavernaevents.com", "api.lavernaevents.com"})
DENY_SUFFIXES = (".supabase.co", ".supabase.com", ".onrender.com", ".render.com", ".pages.dev")
# Real local services that must never be used by a run.
FORBIDDEN_PORTS = frozenset({5432, 5433, 6379})

FAST2SMS_MOCK_KEY = "loadtest-mock-not-a-key"
LOCAL_DB = {"host": "127.0.0.1", "port": 55432, "name": "laverna_loadtest"}
LOCAL_REDIS_PORT = 56379
SAFE_EMAIL_BACKENDS = (
    "django.core.mail.backends.dummy.EmailBackend",
    "django.core.mail.backends.locmem.EmailBackend",
    "django.core.mail.backends.console.EmailBackend",
)
HOSTED_DB_MARKERS = ("supabase", "render.com", "pooler", "rds.amazonaws", "neon.tech")


def _denied(host: str) -> bool:
    return host in DENY_EXACT or any(host.endswith(s) or host == s.lstrip(".") for s in DENY_SUFFIXES)


def check_target(url: str, env=None) -> list[str]:
    """Problems with the target URL (empty list = allowed)."""

    env = os.environ if env is None else env
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return ["LOADTEST_TARGET is not a valid URL."]

    if parts.scheme not in ("http", "https") or not host:
        return ["LOADTEST_TARGET must be an http(s) URL with a host."]

    if _denied(host):
        return ["LOADTEST_TARGET is a production or test-hosting domain: never load-tested."]

    if port in FORBIDDEN_PORTS:
        return [f"LOADTEST_TARGET uses port {port}, which belongs to a real local service."]

    if host in LOCAL_HOSTS:
        return []

    allowed = {h.strip().lower() for h in env.get("LOADTEST_ALLOWED_HOSTS", "").split(",") if h.strip()}
    problems = []
    if host not in allowed:
        problems.append("LOADTEST_TARGET host is not localhost and not listed in LOADTEST_ALLOWED_HOSTS.")
    if env.get("LOADTEST_CONFIRM", "") != "yes":
        problems.append("A remote target also needs LOADTEST_CONFIRM=yes.")
    return problems


def _redis_port(url: str):
    try:
        parts = urlsplit(url)
        return (parts.hostname or "").lower(), parts.port or 6379
    except ValueError:
        return "", None


def check_services(values: dict, remote: bool = False) -> list[str]:
    """Problems with the effective provider/database settings. `values` maps
    setting names to values; only names ever appear in the result."""

    problems = []
    get = lambda name: str(values.get(name) or "").strip()  # noqa: E731

    key_id = get("RAZORPAY_KEY_ID")
    if key_id.startswith("rzp_live_"):
        problems.append("RAZORPAY_KEY_ID is a LIVE key (rzp_live_): only test mode is allowed.")
    elif key_id and not key_id.startswith("rzp_test_"):
        problems.append("RAZORPAY_KEY_ID is not a test key (rzp_test_).")

    sms_key = get("FAST2SMS_API_KEY")
    if sms_key and sms_key != FAST2SMS_MOCK_KEY:
        problems.append("FAST2SMS_API_KEY is a real key: real SMS would be sent.")
    if not remote and (sms_key != FAST2SMS_MOCK_KEY or not values.get("SMS_MOCK_INSTALLED")):
        problems.append("The Fast2SMS mock is not active (FAST2SMS_API_KEY / loadtest_app).")

    if get("BREVO_API_KEY"):
        problems.append("BREVO_API_KEY is set: real email would be sent.")
    if get("EMAIL_HOST"):
        problems.append("EMAIL_HOST is set: real email would be sent over SMTP.")
    backend = get("EMAIL_BACKEND")
    if backend and backend not in SAFE_EMAIL_BACKENDS:
        problems.append("EMAIL_BACKEND sends real email.")

    db_host = get("DB_HOST").lower()
    if any(marker in db_host for marker in HOSTED_DB_MARKERS):
        problems.append("DB_HOST is a hosted database (Supabase/Render/...): never load-tested.")

    if not remote:
        if get("AWS_STORAGE_BUCKET_NAME"):
            problems.append("AWS_STORAGE_BUCKET_NAME is set: local runs use local file storage only.")
        try:
            db_port = int(get("DB_PORT") or 0)
        except ValueError:
            db_port = 0
        if db_port in FORBIDDEN_PORTS:
            problems.append(f"DB_PORT is {db_port}, a real local Postgres: refused.")
        if (db_host, db_port, get("DB_NAME")) != (LOCAL_DB["host"], LOCAL_DB["port"], LOCAL_DB["name"]):
            problems.append("DB_HOST/DB_PORT/DB_NAME are not the throwaway 127.0.0.1:55432/laverna_loadtest.")
        r_host, r_port = _redis_port(get("REDIS_URL"))
        if r_port in FORBIDDEN_PORTS:
            problems.append(f"REDIS_URL uses port {r_port}, a real local Redis: refused.")
        if (r_host, r_port) != ("127.0.0.1", LOCAL_REDIS_PORT):
            problems.append("REDIS_URL is not the throwaway 127.0.0.1:56379.")
    return problems


def django_values() -> dict:
    """Effective values inside a configured Django process."""

    import django

    django.setup()
    from decouple import config
    from django.conf import settings

    db = settings.DATABASES["default"]
    try:
        import sms_mock

        mock_on = sms_mock.installed()
    except ImportError:
        mock_on = False
    return {
        "RAZORPAY_KEY_ID": getattr(settings, "RAZORPAY_KEY_ID", ""),
        # Read at send time with decouple, exactly like the services do.
        "FAST2SMS_API_KEY": config("FAST2SMS_API_KEY", default=""),
        "BREVO_API_KEY": getattr(settings, "BREVO_API_KEY", ""),
        "EMAIL_HOST": getattr(settings, "EMAIL_HOST", ""),
        "EMAIL_BACKEND": settings.EMAIL_BACKEND,
        "AWS_STORAGE_BUCKET_NAME": getattr(settings, "AWS_STORAGE_BUCKET_NAME", ""),
        "DB_HOST": db.get("HOST", ""),
        "DB_PORT": db.get("PORT", ""),
        "DB_NAME": db.get("NAME", ""),
        "REDIS_URL": getattr(settings, "REDIS_URL", ""),
        "SMS_MOCK_INSTALLED": mock_on,
    }


def _report(kind: str, problems: list[str]) -> int:
    if problems:
        print(f"LOADTEST GUARD: {kind} REFUSED", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 2
    print(f"LOADTEST GUARD: {kind} OK")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "target":
        return _report("target", check_target(argv[1]))
    if argv and argv[0] == "django":
        remote = "--remote" in argv
        return _report("services" + (" (remote)" if remote else ""), check_services(django_values(), remote))
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
