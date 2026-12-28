import io
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing, redirect_stdout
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
            ["Card " + " is " * 40000 + "x"] + lines[1:],
            [lines[0], "Needs " + " to " * 40000 + "x"] + lines[2:],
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
    def test_an_answer_that_came_late_does_not_count_even_if_the_thread_is_done(self):
        class Answer:
            status = 204

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def answer_after(delay):
            def respond(*args, **options):
                time.sleep(delay)
                return Answer()
            return respond

        real = threading.Thread.join

        def paused(thread, timeout=None):  # this thread gets no time until the worker is long done
            real(thread, timeout)
            real(thread, 5)

        resolver = axl.LocalResolver(ROOT, net=True)
        for delay, expected in ((0, True), (0.5, False)):
            opened = patch("urllib.request.OpenerDirector.open", side_effect=answer_after(delay))
            with patch("axl.NET_SECONDS", 0.3), opened, patch.object(threading.Thread, "join", paused):
                self.assertIs(resolver(axl.Evidence("url", "https://fixture.invalid/")), expected)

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


class GrammarTests(unittest.TestCase):
    def test_names_and_handles_that_only_look_right_are_errors(self):
        for old, new in (("owner:approve", "Owner:approve"), ("owner:approve", "0wner:approve"),
                         ("file:docs/report.md", "file:docs/a\u00a0b")):
            self.assertIsInstance(axl.parse(CARD.replace(old, new)), axl.Error, new)


class ReplyContextTests(unittest.TestCase):
    def test_duplicate_code_is_unparsed_even_when_one_is_done(self):
        card = axl.parse(CARD)
        done = axl.parse(CARD.replace("REVIEW", "DONE"))
        self.assertEqual(axl.parse_reply("A1 go", [card, done]), axl.UNPARSED)

    def test_control_characters_in_a_change_are_unparsed(self):
        card = axl.parse(CARD)
        for char in ("\x1b", "\x00", "\x7f", "\x9b", "\u2028"):
            self.assertEqual(axl.parse_reply("change: a" + char + "b", [card]), axl.UNPARSED)


class CommitLookupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.git("init", "-q")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "--allow-empty", "-qm", "fixture")
        self.commit = self.git("rev-parse", "HEAD")
        self.resolver = axl.LocalResolver(self.repo, repo=self.repo)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def test_fewer_than_seven_digits_do_not_resolve(self):
        self.assertTrue(self.resolver(axl.Evidence("commit", self.commit[:7])))
        self.assertFalse(self.resolver(axl.Evidence("commit", self.commit[:6])))

    def test_replace_refs_cannot_turn_a_blob_into_a_commit(self):
        (self.repo / "blob.txt").write_text("fixture\n", encoding="utf-8")
        blob = self.git("hash-object", "-w", "blob.txt")
        self.git("replace", "-f", blob, self.commit)
        self.assertFalse(self.resolver(axl.Evidence("commit", blob)))

    def test_git_is_limited_and_isolated(self):
        real, calls = subprocess.run, []

        def spy(command, **options):
            calls.append(options)
            return real(command, **options)

        with patch("axl.subprocess.run", side_effect=spy):
            self.assertTrue(self.resolver(axl.Evidence("commit", self.commit)))
        for options in calls:
            self.assertEqual(options["timeout"], 5)
            environment = options["env"]
            self.assertEqual(environment["GIT_NO_LAZY_FETCH"], "1")
            self.assertEqual(environment["GIT_TERMINAL_PROMPT"], "0")
            self.assertEqual(environment["GIT_CONFIG_NOSYSTEM"], "1")
            self.assertEqual(environment["GIT_CONFIG_GLOBAL"], os.devnull)

    def test_known_limit_a_commit_on_no_branch_still_resolves(self):
        orphan = self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                          "commit-tree", "-m", "orphan", self.git("write-tree"))
        self.assertEqual(self.git("branch", "--contains", orphan), "")
        self.assertTrue(self.resolver(axl.Evidence("commit", orphan)))

    def test_two_matching_objects_do_not_resolve(self):
        def two(command, **options):
            out = self.commit + "\n" + "0" * 40 + "\n" if "rev-parse" in command else "commit\n"
            return subprocess.CompletedProcess(command, 0, stdout=out)

        with patch("axl.subprocess.run", side_effect=two):
            self.assertFalse(self.resolver(axl.Evidence("commit", self.commit[:7])))


class ExportTests(unittest.TestCase):
    def resolve(self, content):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            export = Path(temp) / "tasks.json"
            export.write_bytes(content)
            return axl.LocalResolver(temp, kanban=export)(axl.Evidence("card", "t_one"))

    def test_deeply_nested_export_is_unresolved_without_raising(self):
        self.assertFalse(self.resolve(b"[" * 200000))

    def test_export_past_64_mib_is_unresolved(self):
        self.assertTrue(self.resolve(b'[{"id": "t_one"}]'))
        self.assertFalse(self.resolve(b"[" + b" " * (64 * 1024 * 1024) + b'{"id": "t_one"}]'))


    def test_one_byte_past_the_limit_is_unresolved_even_when_the_start_is_valid(self):
        for limit in (64 * 1024 * 1024, 4096):
            with patch("axl.MAX_EXPORT", limit, create=True):
                full = b'[{"id": "t_one"}]'.ljust(limit)
                self.assertTrue(self.resolve(full))
                self.assertFalse(self.resolve(full + b"x"))
                self.assertFalse(self.resolve(full + b" "))


class LockedBoardTests(unittest.TestCase):
    def board(self, temp):
        path = Path(temp) / "board.sqlite"
        writer = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        writer.execute("CREATE TABLE tasks (id TEXT, title TEXT)")
        writer.execute("INSERT INTO tasks VALUES ('t_1', 'x')")
        return path, writer

    def test_waiting_for_a_locked_board_counts_against_the_limit(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            path, writer = self.board(temp)
            with closing(writer):
                check = axl.LocalResolver(temp, kanban=path)
                self.assertTrue(check(axl.Evidence("card", "t_1")))
                writer.execute("BEGIN EXCLUSIVE")
                release = threading.Timer(0.4, writer.execute, ("COMMIT",))
                release.start()
                with patch("axl.SQL_SECONDS", 0.1):
                    self.assertFalse(check(axl.Evidence("card", "t_1")))
                release.join()
                self.assertTrue(check(axl.Evidence("card", "t_1")))

    def test_a_row_found_after_the_limit_does_not_count(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            path, writer = self.board(temp)
            writer.close()
            with patch("axl.SQL_SECONDS", -1):
                self.assertFalse(axl.LocalResolver(temp, kanban=path)(axl.Evidence("card", "t_1")))


class NetworkRuleTests(unittest.TestCase):
    def test_only_true_turns_the_network_on(self):
        for value in (1, "no", "false"):
            self.assertFalse(axl.LocalResolver(ROOT, net=value).net)

    def test_a_url_with_blanks_never_opens_a_connection(self):
        with patch("urllib.request.OpenerDirector.open") as transport:
            resolver = axl.LocalResolver(ROOT, net=True)
            for url in ("https://example.invalid/a b", "https://example.invalid/\tb"):
                self.assertFalse(resolver(axl.Evidence("url", url)))
            transport.assert_not_called()

    def test_proxy_settings_are_ignored(self):
        with socket.socket() as proxy:
            proxy.bind(("127.0.0.1", 0))
            proxy.listen()
            proxy.settimeout(0.2)
            address = "http://127.0.0.1:%d" % proxy.getsockname()[1]
            resolver = axl.LocalResolver(ROOT, net=True)
            environment = {"https_proxy": address, "HTTPS_PROXY": address, "no_proxy": "", "NO_PROXY": ""}
            with patch.dict(os.environ, environment), patch.object(axl, "NET_SECONDS", 1):
                self.assertFalse(resolver(axl.Evidence("url", "https://127.0.0.1:1/")))
            with self.assertRaises(socket.timeout):
                proxy.accept()


if __name__ == "__main__":
    unittest.main()
