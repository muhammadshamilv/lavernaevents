"""The test suite against PostgreSQL (SQLite hides Postgres-only behaviour:
varchar lengths, row locks, migration 0009, constraint timing).

    TEST_PG_HOST=127.0.0.1 TEST_PG_PORT=55432 TEST_PG_USER=laverna_test \
    TEST_PG_PASSWORD=<throwaway> python manage.py test --settings=config.settings_pg_test

Everything else is exactly config.test_settings (mocked providers, no real
side effects). The database must be a THROWAWAY server: Django creates and
drops its own `test_<name>` database on it. Never point this at a real
database; it refuses names that do not look like a test server.
"""

import os

from .test_settings import *  # noqa: F401,F403

_host = os.environ.get("TEST_PG_HOST", "")

if not _host:
    raise RuntimeError("Set TEST_PG_HOST (and TEST_PG_PORT/USER/PASSWORD) to a throwaway Postgres server.")

if os.environ.get("TEST_PG_ALLOW_ANY_HOST") != "1" and _host not in ("127.0.0.1", "localhost", "postgres"):
    raise RuntimeError("TEST_PG_HOST must be a local or CI service host.")

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("TEST_PG_NAME", "laverna"),
        "USER": os.environ.get("TEST_PG_USER", "laverna_test"),
        "PASSWORD": os.environ.get("TEST_PG_PASSWORD", ""),
        "HOST": _host,
        "PORT": os.environ.get("TEST_PG_PORT", "5432"),
        "TEST": {"NAME": "test_" + os.environ.get("TEST_PG_NAME", "laverna")},
    }
}
