"""The load-test nginx config keeps the deploy file's selfie rules unchanged.

    backend/venv/bin/python -m unittest discover -s loadtest -p 'test_*.py'
"""

import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "nginx"))
import render_conf  # noqa: E402

DEPLOY = render_conf.DEPLOY_CONF.read_text()


def block(text: str, start: str) -> str:
    """The text from `start` to its matching closing brace."""
    i = text.index(start)
    depth = 0
    for j in range(i, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return text[i:j + 1]
    raise AssertionError(f"unclosed block {start!r}")


class RenderConfTests(unittest.TestCase):
    def setUp(self):
        self.out = render_conf.render(DEPLOY, "127.0.0.1:18000", "127.0.0.1:18001", "127.0.0.1:18080")

    def test_selfie_rules_identical(self):
        for start in ("location ~ ^/api/qr/[^/]+/selfie/$", "location @laverna_selfie_busy",
                      "map $request_method $laverna_selfie_upstream", "map $request_method $laverna_selfie_key",
                      "location /api/ {"):
            self.assertEqual(block(self.out, start), block(DEPLOY, start), start)
        for line in ("limit_conn_zone $laverna_selfie_key zone=laverna_selfie:1m;",
                     "limit_req_zone $binary_remote_addr zone=laverna_api:10m rate=20r/s;",
                     "limit_conn laverna_selfie 5;", "add_header Retry-After 30 always;"):
            self.assertIn(line, self.out)

    def test_local_upstreams_and_listen(self):
        self.assertNotIn("unix:", self.out)
        self.assertIn("server 127.0.0.1:18000 fail_timeout=0;", self.out)
        self.assertIn("server 127.0.0.1:18001 fail_timeout=0;", self.out)
        self.assertIn("listen 127.0.0.1:18080;", self.out)
        self.assertNotRegex(self.out, r"listen (80|443|\[::\])")
        self.assertNotIn("http2 on;", self.out)
        self.assertEqual(len(re.findall(r"^server \{", self.out, re.M)), 1)

    def test_writes_conf_and_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "laverna.conf"
            render_conf.main(["--out", str(out)])
            self.assertTrue(out.read_text().startswith("# GENERATED"))
            self.assertIn("-    listen 443 ssl;", out.with_suffix(".diff").read_text())

    def test_unexpected_deploy_file_stops(self):
        with self.assertRaises(SystemExit):
            render_conf.render(DEPLOY.replace("http2 on;", ""), "a:1", "b:2", "c:3")


if __name__ == "__main__":
    unittest.main()
