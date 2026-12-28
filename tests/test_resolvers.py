"""Fixture-only host resolver checks. Never read a live board or use public HTTP."""
from pathlib import Path
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import atexit
import io
import json
import os
import shutil
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import axl


CARD = """AXL/1  A3 · REVIEW · NEED jane:look
ASK    Inspect synthetic evidence only.
EV     {evidence}
RISK   low · REVERSIBLE yes · TOUCHES none"""


def _make_loopback_cert():
    """Throwaway self-signed cert for 127.0.0.1, generated per run; None if no openssl."""
    if shutil.which("openssl") is None:
        return None
    folder = Path(tempfile.mkdtemp(prefix="axl-tls-"))
    atexit.register(shutil.rmtree, str(folder), True)
    config = folder / "openssl.cnf"
    config.write_text("[req]\ndistinguished_name=dn\nx509_extensions=ext\nprompt=no\n"
                      "[dn]\nCN=127.0.0.1\n[ext]\nsubjectAltName=IP:127.0.0.1\n"
                      "basicConstraints=CA:TRUE\n", encoding="utf-8")
    try:
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                        "-config", str(config), "-keyout", str(folder / "key.pem"),
                        "-out", str(folder / "cert.pem")],
                       check=True, capture_output=True, timeout=60)
    except (subprocess.SubprocessError, OSError):
        return None
    return folder / "cert.pem", folder / "key.pem"


_TLS = _make_loopback_cert()
LOOPBACK_CA = _TLS[0] if _TLS else None


def cli_check(folder, evidence, *options, env=None, cafile=None):
    body = folder / "card.axl"
    body.write_text(CARD.format(evidence=evidence), encoding="utf-8")
    command = [sys.executable, "-W", "error", str(ROOT / "axl.py")]
    if cafile is not None:
        # Run the real CLI parser/main with fixture trust injected in Python only.
        # SSL_CERT_FILE is ignored by some macOS LibreSSL builds. No CLI trust flag.
        command = [sys.executable, "-W", "error", "-c",
                   "import functools, ssl, sys, axl; "
                   "axl.LocalResolver = functools.partial(axl.LocalResolver, "
                   "ssl_context=ssl.create_default_context(cafile=sys.argv[1])); "
                   "sys.exit(axl.main(sys.argv[2:]))", str(cafile)]
    return subprocess.run([*command, "check", str(body),
                           "--root", str(folder), *options],
                          cwd=ROOT, capture_output=True, text=True, env=env)


class LogResolverTests(unittest.TestCase):
    def test_saved_nonempty_log_is_green_without_execution(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            log = folder / "unit.log"
            # Resolution records presence, not a claimed test outcome or executable.
            log.write_text("Saved test output: FAIL (synthetic).\n", encoding="utf-8")
            log.chmod(0o755)
            resolver = axl.LocalResolver(folder)
            with patch("axl.subprocess.run", side_effect=AssertionError("must not execute logs")):
                self.assertTrue(resolver(axl.Evidence("test", "unit.log")))
            result = cli_check(folder, "test:unit.log")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(result.stdout.startswith("GREEN:"), result.stdout)

    def test_empty_missing_and_root_escape_logs_stay_red(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            (folder / "empty.log").touch()
            (folder / "escape.log").symlink_to(ROOT / "README.md")
            resolver = axl.LocalResolver(folder)
            for handle in ("empty.log", "missing.log", ".", "../README.md", "escape.log", "18-pass"):
                with self.subTest(handle=handle):
                    result = cli_check(folder, "test:" + handle)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("unresolved evidence test:" + handle, result.stdout)
                    self.assertFalse(resolver(axl.Evidence("test", handle)))
            (folder / "unit.log").write_bytes(b"\n")
            (folder / "within.log").symlink_to(folder / "unit.log")
            self.assertTrue(resolver(axl.Evidence("test", "within.log")))
            self.assertTrue(resolver(axl.Evidence("test", str(folder / "unit.log"))))


def fixture_board(path):
    with closing(sqlite3.connect(str(path))) as database:
        database.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT)")
        database.executemany("INSERT INTO tasks VALUES (?, ?)", [
            ("t_fixture", "B2 · Fixture predecessor"),
            ("t_other", "B20 · Different code"),
            ("t_punctuation", "A3· Missing space"),
            ("t_hyphenated", "AXL-1 · Synthetic card"),
        ])
        database.commit()


class CardResolverTests(unittest.TestCase):
    def test_json_export_resolves_ids_and_codes(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            export = folder / "tasks.json"
            tasks = [{"id": "t_one", "title": "A1 · Acme Co report"}, {"id": "t_two", "title": "B20 · Other"}]
            for payload in (tasks, {"tasks": tasks}):
                export.write_text(json.dumps(payload), encoding="utf-8")
                for handle in ("A1", "t_one", "B20"):
                    result = cli_check(folder, "card:" + handle, "--kanban", str(export))
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                for handle in ("A", "B2", "a1", "t_ONE", "t_"):
                    result = cli_check(folder, "card:" + handle, "--kanban", str(export))
                    self.assertEqual(result.returncode, 1, handle)
            for broken in ("[", "{}", '{"tasks": 5}', "[1, 2]"):
                export.write_text(broken, encoding="utf-8")
                result = cli_check(folder, "card:A1", "--kanban", str(export))
                self.assertEqual(result.returncode, 1, broken)
                self.assertNotIn("Traceback", result.stderr)


    def test_fixture_code_and_exact_id_resolve_through_cli(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            board = folder / "board ?#%.sqlite"
            fixture_board(board)
            before = board.read_bytes()
            for handle in ("B2", "t_fixture", "AXL-1"):
                result = cli_check(folder, "card:" + handle, "--kanban", str(board))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue(result.stdout.startswith("GREEN:"), result.stdout)
            self.assertEqual(board.read_bytes(), before)
            self.assertEqual(sorted(path.name for path in folder.iterdir()), [board.name, "card.axl"])

    def test_kanban_is_opened_with_readonly_uri(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            board = folder / "board.sqlite"
            fixture_board(board)
            connect = sqlite3.connect
            observed = []

            def readonly_connection(database_uri, **kwargs):
                self.assertEqual(database_uri, board.resolve().as_uri() + "?mode=ro")
                self.assertIs(kwargs.get("uri"), True)
                database = connect(database_uri, **kwargs)
                with self.assertRaises(sqlite3.OperationalError):
                    database.execute("INSERT INTO tasks VALUES ('t_forbidden', 'A9 · forbidden')")
                observed.append(database_uri)
                return database

            with patch("axl.sqlite3.connect", side_effect=readonly_connection):
                self.assertTrue(axl.LocalResolver(folder, kanban=board)(axl.Evidence("card", "B2")))
            self.assertEqual(len(observed), 1)

    def test_symlinked_directory_resolves_board_and_log_consistently(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            real = folder / "real"
            real.mkdir()
            alias = folder / "alias"
            alias.symlink_to(real.name, target_is_directory=True)
            board = real / "board ?#%.sqlite"
            fixture_board(board)
            (real / "unit.log").write_text("saved fixture output\n", encoding="utf-8")
            (real / "escape.log").symlink_to(ROOT / "README.md")
            linked_board = alias / board.name
            for root_path, board_path in ((real, linked_board), (alias, board), (alias, linked_board)):
                with self.subTest(root=str(root_path), board=str(board_path)):
                    resolver = axl.LocalResolver(root_path, kanban=board_path)
                    self.assertEqual(resolver.root, real.resolve())
                    self.assertEqual(resolver.kanban, board.resolve())
                    for log in ("unit.log", str(alias / "unit.log")):
                        result = cli_check(root_path, "card:B2  card:t_fixture  test:" + log,
                                           "--kanban", str(board_path))
                        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                        self.assertTrue(result.stdout.startswith("GREEN:"), result.stdout)
                    result = cli_check(root_path, "test:escape.log", "--kanban", str(board_path))
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("unresolved evidence test:escape.log", result.stdout)
            dangling = alias / "missing.sqlite"
            dangling.symlink_to("no-target.sqlite")
            result = cli_check(alias, "card:B2", "--kanban", str(dangling))
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("unresolved evidence card:B2", result.stdout)
            self.assertFalse((real / "no-target.sqlite").exists())

    def test_endless_view_named_tasks_is_unresolved_in_bounded_time(self):
        with tempfile.TemporaryDirectory() as temporary:
            board = Path(temporary) / "board.sqlite"
            with closing(sqlite3.connect(str(board))) as database:
                database.execute("CREATE VIEW tasks AS WITH RECURSIVE n(id, title) AS (SELECT 'x', 'x' UNION ALL "
                                 "SELECT id, title FROM n) SELECT id, title FROM n")
                database.commit()
            with patch("axl.SQL_SECONDS", 0.2):
                started = time.monotonic()
                self.assertFalse(axl.LocalResolver(Path(temporary), kanban=board)(axl.Evidence("card", "t_0badc0de")))
            self.assertLess(time.monotonic() - started, 5)

    def test_absent_bad_or_unconfigured_boards_stay_red(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            board = folder / "board.sqlite"
            fixture_board(board)
            for handle in ("B1", "A3", "b2", "t_missing", "fixture", "t_fixture'OR'1'='1"):
                result = cli_check(folder, "card:" + handle, "--kanban", str(board))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("unresolved evidence card:" + handle, result.stdout)
            result = cli_check(folder, "card:B2")
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            missing = folder / "missing.sqlite"
            corrupt = folder / "corrupt.sqlite"
            corrupt.write_bytes(b"not a sqlite database")
            empty = folder / "empty.sqlite"
            with closing(sqlite3.connect(str(empty))):
                pass
            for path in (missing, corrupt, empty, folder):
                result = cli_check(folder, "card:B2", "--kanban", str(path))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("RED:", result.stdout)
                self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(missing.exists(), "read-only open must not create a database")

    def test_exact_id_does_not_inherit_nocase_or_rtrim_collation(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            for collation, stored, handle in (("NOCASE", "t_fixture", "t_FIXTURE"),
                                               ("RTRIM", "t_fixture ", "t_fixture")):
                board = folder / (collation + ".sqlite")
                with closing(sqlite3.connect(str(board))) as database:
                    database.execute("CREATE TABLE tasks (id TEXT COLLATE " + collation + ", title TEXT)")
                    database.execute("INSERT INTO tasks VALUES (?, ?)", (stored, "B2 · Fixture"))
                    database.commit()
                result = cli_check(folder, "card:" + handle, "--kanban", str(board))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("unresolved evidence card:" + handle, result.stdout)

    def test_symlink_loop_in_board_path_is_red_without_traceback(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            board = folder / "loop.sqlite"
            board.symlink_to(board.name)
            result = cli_check(folder, "card:B2", "--kanban", str(board))
            self.assertIn("RED:", result.stdout + result.stderr)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Traceback", result.stderr)

    def test_closed_wal_fixture_resolves_through_cli_without_sidecars(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            board = folder / "closed-wal.sqlite"
            fixture_board(board)
            with closing(sqlite3.connect(str(board))) as writer:
                self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            self.assertFalse(Path(str(board) + "-wal").exists())
            self.assertFalse(Path(str(board) + "-shm").exists())
            before = board.read_bytes()
            result = cli_check(folder, "card:B2  card:t_fixture", "--kanban", str(board))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(result.stdout.startswith("GREEN:"), result.stdout)
            self.assertEqual(board.read_bytes(), before)

    def test_wal_backup_without_sidecars_resolves_through_cli(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            source = folder / "source.sqlite"
            backup = folder / "backup.sqlite"
            fixture_board(source)
            with closing(sqlite3.connect(str(source))) as writer:
                writer.execute("PRAGMA journal_mode=WAL")
                writer.execute("INSERT INTO tasks VALUES ('t_new', 'A5 · Backed up from WAL')")
                writer.commit()
                with closing(sqlite3.connect(str(backup))) as destination:
                    writer.backup(destination)
            self.assertEqual(backup.read_bytes()[18:20], b"\x02\x02", "fixture must preserve WAL mode")
            self.assertFalse(Path(str(backup) + "-wal").exists())
            self.assertFalse(Path(str(backup) + "-shm").exists())
            before = backup.read_bytes()
            result = cli_check(folder, "card:B2  card:t_fixture  card:A5  card:t_new",
                               "--kanban", str(backup))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(result.stdout.startswith("GREEN:"), result.stdout)
            self.assertEqual(backup.read_bytes(), before)

    def test_readonly_open_failure_retries_only_without_nonempty_wal(self):
        # Apple system SQLite can reject a clean WAL backup without sidecars.
        # Inject only that open failure; the fallback reads a real fixture DB.
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            board = folder / "closed-wal ?#%.sqlite"
            fixture_board(board)
            with closing(sqlite3.connect(str(board))) as writer:
                writer.execute("PRAGMA journal_mode=WAL")
            before = board.read_bytes()
            wal = Path(str(board) + "-wal")
            uri = board.resolve().as_uri() + "?mode=ro"
            connect = sqlite3.connect

            def apple_readonly_open(database_uri, **kwargs):
                self.assertIs(kwargs.get("uri"), True)
                if database_uri == uri:
                    raise sqlite3.OperationalError("unable to open database file")
                self.assertEqual(database_uri, uri + "&immutable=1")
                database = connect(database_uri, **kwargs)
                with self.assertRaises(sqlite3.OperationalError):
                    database.execute("INSERT INTO tasks VALUES ('t_forbidden', 'A9 · forbidden')")
                return database

            for empty_wal in (False, True):
                with self.subTest(empty_wal=empty_wal):
                    if empty_wal:
                        wal.touch()
                    with patch("axl.sqlite3.connect", side_effect=apple_readonly_open) as opened:
                        resolver = axl.LocalResolver(folder, kanban=board)
                        self.assertTrue(resolver(axl.Evidence("card", "B2")))
                        self.assertEqual(opened.call_count, 2)
                    self.assertEqual(board.read_bytes(), before)

    def test_nonempty_wal_never_retries_immutable_after_open_failure(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            board = folder / "board.sqlite"
            fixture_board(board)
            with closing(sqlite3.connect(str(board))) as writer:
                writer.execute("PRAGMA journal_mode=WAL")
                writer.execute("DELETE FROM tasks WHERE id = 't_fixture'")
                writer.commit()
                wal = Path(str(board) + "-wal")
                self.assertGreater(wal.stat().st_size, 0)
                before = (board.read_bytes(), wal.read_bytes())
                # Prove the immutable snapshot would wrongly resolve deleted B2.
                with closing(sqlite3.connect(board.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as stale:
                    self.assertIsNotNone(stale.execute("SELECT 1 FROM tasks WHERE id = 't_fixture'").fetchone())
                with patch("axl.sqlite3.connect", side_effect=sqlite3.OperationalError(
                        "unable to open database file")) as opened:
                    resolver = axl.LocalResolver(folder, kanban=board)
                    for handle in ("B2", "t_fixture"):
                        self.assertFalse(resolver(axl.Evidence("card", handle)))
                    self.assertEqual(opened.call_count, 2, "only the two standard opens, never immutable")
                    self.assertTrue(all(call.args == (board.resolve().as_uri() + "?mode=ro",)
                                        for call in opened.call_args_list))
                self.assertEqual((board.read_bytes(), wal.read_bytes()), before)

    def test_dangling_wal_sidecar_stays_red_through_cli(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            board = folder / "board.sqlite"
            fixture_board(board)
            with closing(sqlite3.connect(str(board))) as writer:
                writer.execute("PRAGMA journal_mode=WAL")
            Path(str(board) + "-wal").symlink_to(folder / "missing-parent" / "wal")
            result = cli_check(folder, "card:B2  card:t_fixture", "--kanban", str(board))
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("RED:", result.stdout)
            self.assertNotIn("Traceback", result.stderr)

    def test_fallback_inspection_errors_and_nonregular_wal_stay_unresolved(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            board = folder / "board.sqlite"
            fixture_board(board)
            resolver = axl.LocalResolver(folder, kanban=board)
            wal = Path(str(board.resolve()) + "-wal")
            original_lstat = Path.lstat

            def uninspectable(path, *args, **kwargs):
                if path == wal:
                    raise PermissionError("synthetic denied WAL lstat")
                return original_lstat(path, *args, **kwargs)

            with patch("axl.sqlite3.connect", side_effect=sqlite3.OperationalError(
                    "unable to open database file")) as opened:
                with patch.object(Path, "lstat", uninspectable):
                    self.assertFalse(resolver(axl.Evidence("card", "B2")))
                self.assertEqual(opened.call_count, 1)
                wal.mkdir()
                self.assertFalse(resolver(axl.Evidence("card", "B2")))
                self.assertEqual(opened.call_count, 2)
                wal.rmdir()
                empty_target = folder / "empty-wal-target"
                empty_target.touch()
                wal.symlink_to(empty_target)
                self.assertFalse(resolver(axl.Evidence("card", "B2")))
                self.assertEqual(opened.call_count, 3, "even empty symlink targets must not permit retry")

    def test_other_sqlite_errors_do_not_trigger_immutable_retry(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            board = folder / "board.sqlite"
            fixture_board(board)
            resolver = axl.LocalResolver(folder, kanban=board)
            for error in (sqlite3.OperationalError("no such table: tasks"),
                          sqlite3.OperationalError("database is locked"),
                          sqlite3.DatabaseError("file is not a database")):
                with self.subTest(error=str(error)):
                    with patch("axl.sqlite3.connect", side_effect=error) as opened:
                        self.assertFalse(resolver(axl.Evidence("card", "B2")))
                        self.assertEqual(opened.call_count, 1)

    def test_deferred_readonly_open_failure_closes_before_retry(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            board = folder / "board.sqlite"
            fixture_board(board)
            connect = sqlite3.connect
            closed = []

            class DeferredOpenFailure:
                def set_progress_handler(self, *args):
                    pass

                def execute(self, *args):
                    raise sqlite3.OperationalError("unable to open database file")

                def close(self):
                    closed.append(True)

            def deferred_open(database_uri, **kwargs):
                if database_uri.endswith("?mode=ro"):
                    return DeferredOpenFailure()
                self.assertEqual(closed, [True])
                return connect(database_uri, **kwargs)

            with patch("axl.sqlite3.connect", side_effect=deferred_open) as opened:
                self.assertTrue(axl.LocalResolver(folder, kanban=board)(axl.Evidence("card", "B2")))
                self.assertEqual(opened.call_count, 2)
            self.assertEqual(closed, [True])

    def test_fallback_rejects_wal_frames_created_during_retry(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            board = folder / "board.sqlite"
            fixture_board(board)
            connect = sqlite3.connect
            with closing(connect(str(board))) as writer:
                writer.execute("PRAGMA journal_mode=WAL")
                writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                wal = Path(str(board) + "-wal")
                self.assertTrue(not wal.exists() or wal.stat().st_size == 0)
                uri = board.resolve().as_uri() + "?mode=ro"

                def wal_appears(database_uri, **kwargs):
                    if database_uri == uri:
                        raise sqlite3.OperationalError("unable to open database file")
                    self.assertEqual(database_uri, uri + "&immutable=1")
                    writer.execute("DELETE FROM tasks WHERE id = 't_fixture'")
                    writer.commit()
                    self.assertGreater(wal.stat().st_size, 0)
                    return connect(database_uri, **kwargs)

                with patch("axl.sqlite3.connect", side_effect=wal_appears):
                    resolver = axl.LocalResolver(folder, kanban=board)
                    self.assertFalse(resolver(axl.Evidence("card", "B2")),
                                     "immutable retry must not resolve a row deleted into a new WAL")

    def test_committed_wal_rows_are_current_not_an_immutable_snapshot(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            board = folder / "board.sqlite"
            fixture_board(board)
            with closing(sqlite3.connect(str(board))) as writer:
                writer.execute("PRAGMA journal_mode=WAL")
                writer.execute("DELETE FROM tasks WHERE id = ?", ("t_fixture",))
                writer.execute("INSERT INTO tasks VALUES (?, ?)", ("t_current", "A4 · Current fixture"))
                writer.commit()
                source_files = (board, Path(str(board) + "-wal"))
                before = {path.name: path.read_bytes() for path in source_files}
                resolver = axl.LocalResolver(folder, kanban=board)
                self.assertFalse(resolver(axl.Evidence("card", "t_fixture")))
                self.assertFalse(resolver(axl.Evidence("card", "B2")))
                self.assertTrue(resolver(axl.Evidence("card", "t_current")))
                self.assertTrue(resolver(axl.Evidence("card", "A4")))
                self.assertEqual({path.name: path.read_bytes() for path in source_files}, before)
                self.assertEqual(writer.execute("SELECT title FROM tasks WHERE id = ?", ("t_current",)).fetchone(),
                                 ("A4 · Current fixture",))


class FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append((self.command, self.path, self.headers.get("User-Agent")))
        self.send_response(302 if self.path == "/redirect" else int(self.path[1:]))
        if self.path == "/redirect":
            self.send_header("Location", self.server.url + "/200")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


@contextmanager
def loopback_server():
    # A certificate generated for this run trusts only this loopback endpoint.
    server = HTTPServer(("127.0.0.1", 0), FixtureHandler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*_TLS)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.requests = []
    server.url = "https://127.0.0.1:" + str(server.server_port)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


@unittest.skipIf(_TLS is None, "openssl not available to make a throwaway test certificate")
class URLResolverTests(unittest.TestCase):
    def test_explicit_net_gets_https_and_only_2xx_is_green(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp, loopback_server() as server:
            folder = Path(temp)
            for status in (200, 204, 299, 302, 404, 500):
                with self.subTest(status=status):
                    result = cli_check(folder, "url:" + server.url + "/" + str(status),
                                       "--net", cafile=LOOPBACK_CA)
                    self.assertEqual(result.returncode, 0 if 200 <= status < 300 else 1,
                                     result.stdout + result.stderr)
                    self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(server.requests, [("GET", "/" + str(status), "axl/1")
                                               for status in (200, 204, 299, 302, 404, 500)])

    def test_no_net_or_invalid_url_never_opens_transport(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp, loopback_server() as server:
            folder = Path(temp)
            result = cli_check(folder, "url:" + server.url + "/200", cafile=LOOPBACK_CA)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual(server.requests, [])
            with patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("no transport")) as transport:
                resolver = axl.LocalResolver(folder, net=True)
                for url in (server.url.replace("https:", "http:") + "/200", "file:///etc/passwd",
                            "https:///missing", "https://", "https://user:pass@127.0.0.1/200"):
                    self.assertFalse(resolver(axl.Evidence("url", url)))
                self.assertFalse(axl.LocalResolver(folder)(axl.Evidence("url", server.url + "/200")))
                transport.assert_not_called()

    def test_redirect_and_untrusted_tls_fail_closed(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp, loopback_server() as server:
            folder = Path(temp)
            result = cli_check(folder, "url:" + server.url + "/redirect", "--net", cafile=LOOPBACK_CA)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual(server.requests, [("GET", "/redirect", "axl/1")])
            untrusted = dict(os.environ, SSL_CERT_FILE=os.devnull, SSL_CERT_DIR=str(folder))
            result = cli_check(folder, "url:" + server.url + "/200", "--net", env=untrusted)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual(len(server.requests), 1, "must keep normal TLS certificate verification")

    def test_explicit_fixture_trust_does_not_depend_on_environment(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp, loopback_server() as server:
            folder = Path(temp)
            environment = dict(os.environ, SSL_CERT_FILE=os.devnull, SSL_CERT_DIR=str(folder))
            result = cli_check(folder, "url:" + server.url + "/200", "--net",
                               env=environment, cafile=LOOPBACK_CA)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(result.stdout.startswith("GREEN:"), result.stdout)
            self.assertEqual(server.requests, [("GET", "/200", "axl/1")])

    def test_http_error_response_is_closed(self):
        resolver = axl.LocalResolver(ROOT, net=True)
        for status in (302, 404, 500):
            with self.subTest(status=status):
                with io.BytesIO(b"synthetic error body") as body:
                    with closing(HTTPError("https://127.0.0.1/error", status, "fixture", {}, body)) as error:
                        with patch("urllib.request.OpenerDirector.open", side_effect=error):
                            self.assertFalse(resolver(axl.Evidence("url", error.url)))
                        self.assertTrue(body.closed, "HTTPError owns a response even though open raised")

    def test_transport_failure_uses_ten_second_timeout(self):
        resolver = axl.LocalResolver(ROOT, net=True)
        for failure in (TimeoutError, OSError):
            with patch("urllib.request.OpenerDirector.open", side_effect=failure) as transport:
                self.assertFalse(resolver(axl.Evidence("url", "https://127.0.0.1:1/200")))
                self.assertEqual(transport.call_args.kwargs["timeout"], 10)
                request = transport.call_args.args[0]
                self.assertEqual(request.get_method(), "GET")
                self.assertEqual(request.get_header("User-agent"), "axl/1")

    def test_all_three_host_resolvers_can_make_one_card_green(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp, loopback_server() as server:
            folder = Path(temp)
            board = folder / "board.sqlite"
            fixture_board(board)
            (folder / "tests.log").write_text("synthetic test run\n", encoding="utf-8")
            evidence = "card:B2  card:t_fixture  test:tests.log  url:" + server.url + "/200"
            result = cli_check(folder, evidence, "--kanban", str(board), "--net", cafile=LOOPBACK_CA)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(result.stdout.startswith("GREEN:"), result.stdout)
            # A missing handle cannot be hidden by other resolved handles.
            result = cli_check(folder, evidence.replace("card:B2", "card:A9"),
                               "--kanban", str(board), "--net", cafile=LOOPBACK_CA)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("card:A9", result.stdout)
            self.assertEqual(len(server.requests), 2, "still check later handles after failure")


if __name__ == "__main__":
    unittest.main()
