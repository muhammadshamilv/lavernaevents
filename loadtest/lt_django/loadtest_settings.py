"""Django settings for a LOCAL load-test run. Never used in production.

    DJANGO_SETTINGS_MODULE=loadtest_settings  PYTHONPATH=<repo>/loadtest/lt_django

Safety, in this order:
1. python-decouple is told to read the process environment ONLY: backend/.env
   is never opened, so no real key, database or bucket can leak in.
2. Every name that could reach an outside service is forced to a blank,
   a mock sentinel or a throwaway local value (Postgres 127.0.0.1:55432,
   Redis 127.0.0.1:56379, local media storage, dummy email backend,
   Razorpay test-mode placeholder, payments off).
3. HTTP(S)_PROXY points at a closed local port: any outgoing HTTP call that
   is not mocked fails instead of leaving the machine.
4. The `loadtest_app` app replaces Fast2SMS's single HTTP function with a
   mock (sms_mock.py) once Django is ready.
`loadtest/guard.py django` checks the effective values before every run.

Settings are imported with DEBUG on (the production startup guard requires a
media bucket when DEBUG is off), then DEBUG is switched off so requests run
the production code path (no SQL query log, no debug pages, JSON renderer).
"""

import os

import decouple

REQUIRED = ("LOADTEST_DB_PASSWORD", "LOADTEST_RESULTS_DIR", "LOADTEST_PROXY_SECRET", "LOADTEST_MEDIA_ROOT")
_missing = [name for name in REQUIRED if not os.environ.get(name)]
if _missing:
    raise RuntimeError(f"loadtest_settings needs {', '.join(_missing)} (set by loadtest/run.sh).")

# 1. Environment only: never read backend/.env.
decouple.config.config = decouple.Config(decouple.RepositoryEmpty())

FAST2SMS_MOCK_KEY = "loadtest-mock-not-a-key"
PG_PORT = "55432"
REDIS_PORT = "56379"

_FORCED_ENV = {
    "DB_NAME": "laverna_loadtest",
    "DB_USER": "laverna_loadtest",
    "DB_PASSWORD": os.environ["LOADTEST_DB_PASSWORD"],
    "DB_HOST": "127.0.0.1",
    "DB_PORT": PG_PORT,
    "DB_SSLMODE": "disable",
    "DB_CONN_MAX_AGE": os.environ.get("LOADTEST_DB_CONN_MAX_AGE", "0"),
    "DJANGO_SECRET_KEY": "loadtest-only-secret-key-" + os.environ["LOADTEST_PROXY_SECRET"][:16],
    "DJANGO_DEBUG": "True",
    "DJANGO_ALLOWED_HOSTS": "localhost,127.0.0.1",
    "DJANGO_LOG_LEVEL": "WARNING",
    "SECURE_SSL_REDIRECT": "False",
    "AUTH_COOKIE_SECURE": "False",
    "FRONTEND_URL": "http://localhost:5173",
    "CSRF_TRUSTED_ORIGINS": "http://localhost:5173",
    "CORS_ALLOWED_ORIGINS": "http://localhost:5173",
    "PUBLIC_BACKEND_URL": "",
    # Messaging: SMS goes to the mock, email nowhere, OTP to the console.
    "OTP_DELIVERY": "console",
    "FAST2SMS_API_KEY": FAST2SMS_MOCK_KEY,
    "FAST2SMS_SENDER_ID": "LAVERN",
    "FAST2SMS_TEMPLATE_ID": "loadtest-template",
    "FAST2SMS_OTP_TEMPLATE_ID": "",
    "FAST2SMS_VARIABLES": "name,event,date,link",
    "FAST2SMS_ROUTE": "dlt",
    "FAST2SMS_REMINDER_TEMPLATE_ID": "",
    "FAST2SMS_REMINDER_VARIABLES": "",
    "BREVO_API_KEY": "",
    "EMAIL_HOST": "",
    # Storage: local folder only.
    "AWS_STORAGE_BUCKET_NAME": "",
    "SUPABASE_PROJECT_REF": "",
    "HEALTH_CHECK_STORAGE": "False",
    # Throwaway Redis (cache, throttles, Celery broker).
    "REDIS_URL": f"redis://127.0.0.1:{REDIS_PORT}/0",
    "CELERY_BROKER_URL": "",
    "CELERY_RESULT_BACKEND": "",
    "FACE_SCAN_IN_CELERY": "True",
    # Payments: test-mode placeholders, switched off.
    "RAZORPAY_KEY_ID": "rzp_test_loadtest_placeholder",
    "RAZORPAY_KEY_SECRET": "loadtest-placeholder",
    "RAZORPAY_WEBHOOK_SECRET": "loadtest-placeholder",
    "PAYMENTS_ENABLED": "False",
    # Client IP: k6 sends X-Client-IP with this per-run secret, like the Pages proxy.
    "PROXY_SHARED_SECRET": os.environ["LOADTEST_PROXY_SECRET"],
    "TRUSTED_PROXY_COUNT": "0",
    # Monitoring and backups: off.
    "SENTRY_DSN": "",
    "HEARTBEAT_URL": "",
    "BACKUP_S3_BUCKET": "",
    "BACKUP_PING_URL": "",
    # 3. Last safety net for any un-mocked HTTP call.
    "HTTP_PROXY": "http://127.0.0.1:9",
    "HTTPS_PROXY": "http://127.0.0.1:9",
    "http_proxy": "http://127.0.0.1:9",
    "https_proxy": "http://127.0.0.1:9",
    "NO_PROXY": "",
    "no_proxy": "",
}
os.environ.update(_FORCED_ENV)

from config.settings import *  # noqa: E402,F401,F403
from config import settings as _base  # noqa: E402

DEBUG = False
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
MEDIA_ROOT = os.environ["LOADTEST_MEDIA_ROOT"]
EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
REST_FRAMEWORK = dict(_base.REST_FRAMEWORK)
REST_FRAMEWORK["DEFAULT_RENDERER_CLASSES"] = ("rest_framework.renderers.JSONRenderer",)

# 4. The SMS mock (installed in loadtest_app's ready()).
INSTALLED_APPS = list(_base.INSTALLED_APPS) + ["loadtest_app"]

LOADTEST = True
