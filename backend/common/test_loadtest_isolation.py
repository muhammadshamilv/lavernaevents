"""The load-test kit (loadtest/) must never reach production code.

Its settings overlay installs a fake Fast2SMS. These tests prove the project
settings never load it and no backend module refers to it.
"""

import sys
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from notifications import fast2sms

BACKEND = Path(__file__).resolve().parent.parent


class LoadtestIsolationTests(SimpleTestCase):
    def test_sms_mock_not_installed(self):
        self.assertFalse(getattr(fast2sms.post_bulk_v2, "_loadtest_mock", False))
        self.assertEqual(fast2sms.post_bulk_v2.__module__, "notifications.fast2sms")
        self.assertNotIn("sms_mock", sys.modules)

    def test_loadtest_app_not_installed(self):
        self.assertNotIn("loadtest_app", settings.INSTALLED_APPS)
        self.assertFalse(getattr(settings, "LOADTEST", False))

    def test_no_backend_module_refers_to_the_kit(self):
        offenders = []
        for path in BACKEND.rglob("*.py"):
            if "venv" in path.parts or path.name == Path(__file__).name:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if "sms_mock" in text or "loadtest_settings" in text or "loadtest_app" in text:
                offenders.append(str(path.relative_to(BACKEND)))
        self.assertEqual(offenders, [])
