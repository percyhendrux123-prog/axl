import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import axl  # noqa: E402

CARD = """AXL/1  A1 · REVIEW · NEED owner:approve
ASK    Review the local fixture.
EV     file:docs/report.md
RISK   low · REVERSIBLE yes · TOUCHES none"""


class SlowInputTests(unittest.TestCase):
    def test_hostile_saved_english_is_rejected_quickly(self):
        lines = axl.to_english(axl.parse(CARD)).split("\n")
        hostile = (
            ["Card " + " is " * 7500 + "x"] + lines[1:],
            [lines[0], "Needs " + " to " * 7500 + "x"] + lines[2:],
            lines[:-1] + ["Risk is " + "; reversible: " * 1100 + "; touches: " * 1400 + "x"],
        )
        for text in hostile:
            started = time.monotonic()
            with self.assertRaises(ValueError):
                axl.from_english("\n".join(text))
            self.assertLess(time.monotonic() - started, 5)


class ReplyTextTests(unittest.TestCase):
    def test_text_that_is_not_unicode_is_unparsed(self):
        card = axl.parse(CARD)
        for text in ("change: \udcff", "A1 change: ok \ud800"):
            self.assertEqual(axl.parse_reply(text, [card]), axl.UNPARSED)
        out = io.StringIO()
        with redirect_stdout(out):
            code = axl.main(["reply", "change: \udcff", "--cards", json.dumps([CARD])])
        self.assertEqual((code, out.getvalue()), (1, "UNPARSED\n"))


class TotalDeadlineTests(unittest.TestCase):
    def test_a_request_that_outlives_the_deadline_is_unresolved(self):
        release = threading.Event()
        self.addCleanup(release.set)

        class Answer:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def slow(*args, **kwargs):
            # Stands for a server that keeps each read under the socket timeout.
            release.wait(5)
            return Answer()

        resolver = axl.LocalResolver(ROOT, net=True)
        evidence = axl.Evidence("url", "https://example.invalid/")
        with patch("urllib.request.OpenerDirector.open", side_effect=slow):
            with patch.object(axl, "NET_SECONDS", 0.2, create=True):
                started = time.monotonic()
                self.assertFalse(resolver(evidence))
                self.assertLess(time.monotonic() - started, 3)
        with patch("urllib.request.OpenerDirector.open", return_value=Answer()):
            self.assertTrue(resolver(evidence))

    def test_unexpected_errors_still_reach_the_reason(self):
        card = axl.parse(CARD.replace("file:docs/report.md", "url:https://example.invalid/"))
        with patch("urllib.request.OpenerDirector.open", side_effect=KeyError("boom")):
            result = axl.check_evidence(card, axl.LocalResolver(ROOT, net=True))
        self.assertIn("(KeyError)", result.reasons[0])


if __name__ == "__main__":
    unittest.main()
