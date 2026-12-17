"""Tests for report.py: the notes sections, and that docs/18 is reproducible.

Run with the other kit tests:
    backend/venv/bin/python -m unittest discover -s loadtest -p 'test_*.py'

The reproduction test needs the git-ignored run folders of the 2026-12-17 laptop
baseline under loadtest/results/; without them it is skipped (it never writes docs/18).
"""

import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))

import report  # noqa: E402

NOTES = HERE / "report_notes" / "2026-12-17-laptop-baseline.md"
DOC = REPO / "docs" / "18_LOAD_TEST_REPORT.md"
RESULTS = HERE / "results"

# The exact arguments docs/18 was generated with (see PHASE_LOG.md).
BASELINE = RESULTS / "20261217-205525"
UPLOAD = RESULTS / "20261217-214730"
DIAG = RESULTS / "20261217-213426"


class SplitNotesTests(unittest.TestCase):
    def test_markers_split_into_sections(self):
        text = "<!-- comment -->\n<!-- report:preamble -->\nP\n<!-- report:memory -->\nM\n" \
               "<!-- report:analysis -->\n## 7.\nA\n<!-- report:caveats -->\n- C\n"
        parts = report.split_notes(text)
        self.assertEqual(parts["preamble"], "P")
        self.assertEqual(parts["memory"], "M")
        self.assertEqual(parts["analysis"], "## 7.\nA")
        self.assertEqual(parts["caveats"], "- C")
        self.assertEqual(parts["staging"], "")

    def test_old_notes_without_markers_are_analysis(self):
        parts = report.split_notes("## 7. Findings\n\ntext\n")
        self.assertEqual(parts["analysis"], "## 7. Findings\n\ntext")
        self.assertEqual(parts["memory"], "")

    def test_unknown_marker_is_refused(self):
        with self.assertRaises(ValueError):
            report.split_notes("<!-- report:memroy -->\nx\n")

    def test_no_notes(self):
        self.assertTrue(all(v == "" for v in report.split_notes(None).values()))


class BaselineNotesTests(unittest.TestCase):
    """The corrected analysis lives in the notes file, not only in docs/18."""

    def setUp(self):
        self.parts = report.split_notes(NOTES.read_text())

    def test_every_section_present(self):
        for name in report.NOTE_SECTIONS:
            self.assertTrue(self.parts[name], f"notes section {name!r} is empty")

    def test_corrected_figures_present(self):
        text = NOTES.read_text()
        for needle in ("319 MB peak", "3 workers × 320 MB", "cap 5 in flight", "cap 8 in flight",
                       "### B8.", "find_spec", "**`anon` only**", "TRUSTED_PROXY_COUNT=1",
                       "Keep PBKDF2 at Django's default; no Argon2"):
            self.assertIn(needle, text)

    def test_old_wording_gone(self):
        text = NOTES.read_text()
        for stale in ("at most 10\nselfies in flight", "at most 10 selfies in flight",
                      "switch to Argon2id", "main pool 3 × 90 MB", "A normal web worker uses about **86 MB**."):
            self.assertNotIn(stale, text)

    def test_login_target_is_the_decided_one(self):
        self.assertEqual(report.LOGIN_P95_MS, 1500)


@unittest.skipUnless(BASELINE.is_dir() and UPLOAD.is_dir() and DIAG.is_dir(),
                     "baseline run folders not present (git-ignored); reproduction not checked")
class ReproduceDoc18Tests(unittest.TestCase):
    def test_regenerated_report_matches_docs_18(self):
        built = report.build(
            BASELINE.resolve(),
            NOTES.read_text(),
            replace={"upload": UPLOAD.resolve()},
            extras=[("b4. Selfie search with --threads 1 (diagnostic)", (DIAG / "selfie").resolve()),
                    ("b5. Selfie concurrency ramp with --threads 1 (diagnostic)", (DIAG / "selfie_ramp").resolve())],
        )
        if built != DOC.read_text():
            with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as fh:
                fh.write(built)
            self.fail(f"docs/18 differs from the regenerated report; diff it against {fh.name}")


if __name__ == "__main__":
    unittest.main()
