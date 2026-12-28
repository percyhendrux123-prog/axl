#!/usr/bin/env python3
"""AXL/1: deterministic card text, not an executor. Python 3.9+ stdlib only."""
import argparse
from contextlib import closing
from dataclasses import asdict, dataclass
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from typing import Callable, Optional, Tuple, Union
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

STATES = ("READY", "RUNNING", "BLOCKED", "REVIEW", "DONE", "PARKED")
ACTIONS = ("decide", "approve", "input", "look", "none")
EVIDENCE_TYPES = ("commit", "file", "shot", "test", "url", "card")
RISKS = ("low", "med", "high")
TOUCHES = ("none", "client", "money", "public", "data")
CODE = r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*"
PROFILE = r"[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*"
# The name a bare reply (`go`, `why`, ...) is routed to. Any PROFILE-shaped word
# works as NEED who; this only chooses which one counts as "the human owner".
DEFAULT_OWNER = "owner"
# Upper bound, in seconds, for one url: request from start to finish.
NET_SECONDS = 10
# The same for one card: lookup in a SQLite export.
SQL_SECONDS = 10
# Largest JSON export read, in bytes.
MAX_EXPORT = 64 * 1024 * 1024


@dataclass(frozen=True)
class Evidence:
    type: str
    handle: str


@dataclass(frozen=True)
class Card:
    code: str
    state: str
    need_who: str
    need_what: str
    ask: str
    evidence: Tuple[Evidence, ...]
    risk: str
    reversible: bool
    touches: str
    note: Optional[str] = None


@dataclass(frozen=True)
class Error:
    reason: str


def _word(word, vocabulary, field):
    if word not in vocabulary:
        raise ValueError("unknown {} word {!r}".format(field, word))
    return word


def _field(line, label):
    match = re.fullmatch(re.escape(label) + r" +(.+)", line)
    if not match:
        raise ValueError("expected {} field, got {!r}".format(label, line))
    value = match[1]
    if value != value.strip():
        raise ValueError("{} has surrounding whitespace".format(label))
    return value


def parse(text: str) -> Union[Card, Error]:
    """Parse only AXL/1, returning a named error rather than guessing."""
    try:
        # Permit CRLF and a single final newline, not tabs/control characters.
        text = text.replace("\r\n", "\n")
        if any((ord(c) < 32 and c != "\n") or 127 <= ord(c) <= 159 or
               c in "\u2028\u2029" for c in text):
            raise ValueError("control character in card")
        lines = text.removesuffix("\n").split("\n")
        if len(lines) not in (4, 5):
            raise ValueError("expected 4 fields and optional NOTE; got {} lines".format(len(lines)))
        header = _field(lines[0], "AXL/1")
        parts = header.split(" · ")
        if len(parts) != 3:
            raise ValueError("expected CODE · STATE · NEED who:what; got {!r}".format(header))
        code, state, need = parts
        if not re.fullmatch(CODE, code):
            raise ValueError("invalid CODE {!r}".format(code))
        _word(state, STATES, "STATE")
        match = re.fullmatch(r"NEED ([^: ]+):([^: ]+)", need)
        if not match:
            raise ValueError("expected NEED who:what; got {!r}".format(need))
        who, what = match.groups()
        if not re.fullmatch(PROFILE, who):
            raise ValueError("invalid NEED who {!r}".format(who))
        _word(what, ACTIONS, "NEED what")
        if (who == "none") != (what == "none"):
            raise ValueError("NEED none must be none:none")
        ask = _field(lines[1], "ASK")
        evidence = []
        for token in _field(lines[2], "EV").split(" "):
            if not token:
                continue
            kind, sep, handle = token.partition(":")
            _word(kind, EVIDENCE_TYPES, "EV type")
            if not sep or not handle or any(c.isspace() for c in handle):
                raise ValueError("invalid EV handle {!r}".format(token))
            evidence.append(Evidence(kind, handle))
        if not evidence:
            raise ValueError("EV requires at least one handle")
        risk_parts = _field(lines[3], "RISK").split(" · ")
        if len(risk_parts) != 3:
            raise ValueError("expected risk · REVERSIBLE yes|no · TOUCHES word")
        risk, reversible, touches = risk_parts
        _word(risk, RISKS, "RISK")
        reversible = _word(_field(reversible, "REVERSIBLE"), ("yes", "no"), "REVERSIBLE")
        touches = _word(_field(touches, "TOUCHES"), TOUCHES, "TOUCHES")
        note = _field(lines[4], "NOTE") if len(lines) == 5 else None
        return Card(code, state, who, what, ask, tuple(evidence), risk,
                    reversible == "yes", touches, note)
    except ValueError as exc:
        return Error(str(exc))


def render(card: Card) -> str:
    """Canonical AXL text; parse(render(card)) == card for valid cards."""
    lines = [
        "AXL/1  {} · {} · NEED {}:{}".format(card.code, card.state, card.need_who, card.need_what),
        "ASK    " + card.ask,
        "EV     " + "  ".join(e.type + ":" + e.handle for e in card.evidence),
        "RISK   {} · REVERSIBLE {} · TOUCHES {}".format(card.risk, "yes" if card.reversible else "no", card.touches),
    ]
    if card.note is not None:
        lines.append("NOTE   " + card.note)
    return "\n".join(lines)


STATE_ENGLISH = dict(zip(STATES, ("ready", "running", "blocked", "in review", "done", "parked")))
RISK_ENGLISH = {"low": "low", "med": "medium", "high": "high"}


def _valid_card(card):
    if not isinstance(card, Card):
        raise ValueError("expected Card")
    strings = (card.code, card.state, card.need_who, card.need_what,
               card.ask, card.risk, card.touches)
    if (not all(isinstance(s, str) for s in strings) or
            type(card.reversible) is not bool or
            (card.note is not None and not isinstance(card.note, str)) or
            not isinstance(card.evidence, tuple) or
            not all(isinstance(e, Evidence) and isinstance(e.type, str) and
                    isinstance(e.handle, str) for e in card.evidence)):
        raise ValueError("invalid Card field types")
    parsed = parse(render(card))
    if not isinstance(parsed, Card) or parsed != card:
        raise ValueError("invalid Card: {!r}".format(parsed))


def to_english(card: Card) -> str:
    """Controlled English. Quoted payloads preserve arbitrary text exactly."""
    _valid_card(card)
    lines = ["Card {} is {}.".format(card.code, STATE_ENGLISH[card.state])]
    lines.append("Needs no one to act." if card.need_who == "none" else
                 "Needs {} to {}.".format(card.need_who, card.need_what))
    lines.append("Ask: " + json.dumps(card.ask, ensure_ascii=False))
    lines.extend("Evidence ({}): {}".format(e.type, json.dumps(e.handle, ensure_ascii=False))
                 for e in card.evidence)
    lines.append("Risk is {}; reversible: {}; touches: {}.".format(
        RISK_ENGLISH[card.risk], "yes" if card.reversible else "no", card.touches))
    if card.note is not None:
        lines.append("Note: " + json.dumps(card.note, ensure_ascii=False))
    return "\n".join(lines)


def from_english(english: str) -> Card:
    """Inverse of to_english, not an interpreter of unrestricted prose.

    Raise ValueError for any noncanonical template, vocabulary, or payload.
    """
    lines = english.split("\n")
    try:
        header = re.fullmatch(r"Card ([^ ]+) is (.+)\.", lines[0])
        code, state = header.groups() if header else ("", "")
        state = {v: k for k, v in STATE_ENGLISH.items()}[state]
        if lines[1] == "Needs no one to act.":
            who, what = "none", "none"
        else:
            need = re.fullmatch(r"Needs ([^ ]+) to ([^ ]+)\.", lines[1])
            who, what = need.groups() if need else ("", "")
        ask = json.loads(lines[2].removeprefix("Ask: "))
        evidence = []
        index = 3
        while lines[index].startswith("Evidence ("):
            match = re.fullmatch(r"Evidence \(([^)]+)\): (.+)", lines[index])
            if not match:
                raise ValueError("malformed evidence sentence")
            evidence.append(Evidence(match[1], json.loads(match[2])))
            index += 1
        risk = re.fullmatch(r"Risk is ([^;]+); reversible: ([^;]+); touches: ([^;]+)\.", lines[index])
        if not risk or risk[2] not in ("yes", "no"):
            raise ValueError("malformed risk sentence")
        note = json.loads(lines[index + 1].removeprefix("Note: ")) if index + 1 < len(lines) else None
        if not all(isinstance(s, str) for s in [ask] + [e.handle for e in evidence]) or (note is not None and not isinstance(note, str)):
            raise ValueError("quoted payload must be a string")
        risk_word = {v: k for k, v in RISK_ENGLISH.items()}[risk[1]]
        card = Card(code, state, who, what, ask, tuple(evidence), risk_word, risk[2] == "yes", risk[3], note)
        if to_english(card) != english:
            raise ValueError("English drift: not the canonical rendering")
        return card
    except (ValueError, KeyError, IndexError, TypeError, RecursionError) as exc:
        raise ValueError("English drift: {}".format(exc)) from exc


@dataclass(frozen=True)
class EvidenceCheck:
    ok: bool
    reasons: Tuple[str, ...]


Resolver = Callable[[Evidence], bool]


def check_evidence(card: Card, resolver: Resolver) -> EvidenceCheck:
    """Resolve ALL handles, preserving order; exceptions/unknowns fail closed."""
    _valid_card(card)
    reasons = []
    for evidence in card.evidence:
        name = evidence.type + ":" + evidence.handle
        try:
            if resolver(evidence) is not True:
                reasons.append("unresolved evidence " + name)
        except Exception as exc:
            reasons.append("unresolved evidence {} ({})".format(name, type(exc).__name__))
    return EvidenceCheck(not reasons, tuple(reasons))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _wal_absent_or_empty(board):
    """Never bypass WAL frames or treat an uninspectable sidecar as absent."""
    try:
        metadata = Path(str(board) + "-wal").lstat()
    except FileNotFoundError:
        return True
    return stat.S_ISREG(metadata.st_mode) and metadata.st_size == 0


def _has_row(uri, query, parameters, deadline):
    """True when the query finds a row before the deadline, waiting for a locked file included.

    A crafted export can hold a view that never ends.
    """
    with closing(sqlite3.connect(uri, uri=True, timeout=max(0, deadline - time.monotonic()))) as database:
        database.set_progress_handler(lambda: time.monotonic() > deadline, 10000)
        found = database.execute(query, parameters).fetchone() is not None
        return found and time.monotonic() <= deadline


class LocalResolver:
    """Read-only evidence: root-bounded artifacts, explicit repo/board/HTTPS.

    No test execution or task-data writes (SQLite may write WAL/SHM bookkeeping).
    A read-only open failure permits immutable retry only with no nonempty WAL.
    Network requests require net=True; unavailable evidence never passes by inference.
    ssl_context is a Python-only trust injection seam; CLI uses system TLS defaults.
    """
    def __init__(self, root, repo=None, *, kanban=None, net=False, ssl_context=None):
        self.root = Path(root).resolve()
        self.repo = Path(repo).resolve() if repo is not None else None
        self.kanban = Path(kanban).resolve() if kanban is not None else None
        self.net = net is True
        self.ssl_context = ssl_context

    def _json_tasks(self):
        """Tasks from a JSON export, or None when the file is not JSON.

        Accepted shapes: [{"id": ..., "title": ...}, ...] or {"tasks": [...]}.
        A file that starts with `[` or `{` but is malformed gives [] (unresolved).
        """
        try:
            with open(self.kanban, "rb") as stream:
                raw = stream.read(MAX_EXPORT + 1)
        except OSError:
            return None
        if not raw.lstrip()[:1] in (b"[", b"{"):
            return None
        if len(raw) > MAX_EXPORT:
            return []
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            return []
        if isinstance(data, dict):
            data = data.get("tasks")
        if not isinstance(data, list):
            return []
        return [t for t in data if isinstance(t, dict)]

    @staticmethod
    def _card_in(tasks, handle):
        if handle.startswith("t_") and len(handle) > 2:
            return any(t.get("id") == handle for t in tasks)
        if re.fullmatch(CODE, handle):
            return any(isinstance(t.get("title"), str) and t["title"].startswith(handle + " ·")
                       for t in tasks)
        return False

    def _get_ok(self, handle):
        """One GET, True only for a 2xx that arrives within NET_SECONDS.

        The socket timeout bounds each read, not the whole request, so the
        request runs in a daemon thread that is abandoned at the deadline. An
        answer counts by when it came, not by when this thread looks at it.
        """
        answer, failure = [], []
        deadline = time.monotonic() + NET_SECONDS

        def fetch():
            try:
                if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in handle):
                    return
                url = urlsplit(handle)
                if url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None:
                    return
                # No ambient proxy, authentication handler, or redirect (including HTTPS -> HTTP).
                request = Request(handle, headers={"User-Agent": "axl/1"}, method="GET")
                with build_opener(ProxyHandler({}), _NoRedirect(),
                                  HTTPSHandler(context=self.ssl_context)).open(request, timeout=NET_SECONDS) as response:
                    good = 200 <= response.status < 300
                    answer.append(good and time.monotonic() <= deadline)
            except HTTPError as exc:
                # open() raised before entering the response context manager.
                exc.close()
            except (OSError, ValueError, HTTPException):
                pass
            except Exception as exc:
                failure.append(exc)

        worker = threading.Thread(target=fetch, daemon=True)
        worker.start()
        worker.join(max(0, deadline - time.monotonic()))
        if worker.is_alive():
            return False
        if failure:
            raise failure[0]
        return answer == [True]

    def __call__(self, evidence: Evidence) -> bool:
        if evidence.type in ("file", "shot", "test"):
            path = (self.root / evidence.handle).resolve()
            try:
                path.relative_to(self.root)
            except ValueError:
                return False
            return path.is_file() and (evidence.type != "test" or path.stat().st_size > 0)
        if evidence.type == "commit" and self.repo is not None:
            if not re.fullmatch(r"[0-9a-fA-F]{7,40}", evidence.handle):
                return False
            # Disambiguate object IDs, never resolve hex-looking branch/tag names.
            command = ["git", "--no-replace-objects", "-C", str(self.repo)]
            # Inherited GIT_DIR/object/config overrides must not redirect --repo.
            environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
            environment.update(GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0",
                               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
            options = dict(stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           timeout=5, text=True, env=environment)
            result = subprocess.run(command + ["rev-parse", "--disambiguate=" + evidence.handle], **options)
            objects = result.stdout.splitlines()
            if result.returncode != 0 or len(objects) != 1:
                return False
            result = subprocess.run(command + ["cat-file", "-t", objects[0]], **options)
            return result.returncode == 0 and result.stdout.strip() == "commit"
        if evidence.type == "card" and self.kanban is not None:
            exported = self._json_tasks()
            if exported is not None:
                return self._card_in(exported, evidence.handle)
            if evidence.handle.startswith("t_") and len(evidence.handle) > 2:
                query, parameters = "SELECT 1 FROM tasks WHERE id COLLATE BINARY = ? LIMIT 1", (evidence.handle,)
            elif re.fullmatch(CODE, evidence.handle):
                prefix = evidence.handle + " ·"
                query = "SELECT 1 FROM tasks WHERE substr(title, 1, ?) = ? LIMIT 1"
                parameters = (len(prefix), prefix)
            else:
                return False
            try:
                uri = self.kanban.as_uri() + "?mode=ro"
                deadline = time.monotonic() + SQL_SECONDS
                try:
                    return _has_row(uri, query, parameters, deadline)
                except sqlite3.OperationalError as exc:
                    # Some Apple SQLite builds cannot read a clean WAL backup
                    # without sidecars. Never ignore an existing nonempty WAL.
                    if str(exc) != "unable to open database file" or not _wal_absent_or_empty(self.kanban):
                        return False
                exists = _has_row(uri + "&immutable=1", query, parameters, deadline)
                # Reject a WAL that appeared/grew while the fallback was reading.
                return _wal_absent_or_empty(self.kanban) and exists
            except (sqlite3.Error, OSError, ValueError):
                return False
        if evidence.type == "url" and self.net:
            return self._get_ok(evidence.handle)
        return False


@dataclass(frozen=True)
class Check:
    status: str
    reason: str
    body: str
    card: Optional[Card] = None


def _is_axl(text):
    return re.match(r"AXL(?:\b|[_0-9])", text.lstrip().lstrip("\ufeff").lstrip(), re.IGNORECASE) is not None


def check(text: str, resolver: Resolver, *, english: Optional[str] = None) -> Check:
    """Validate a body plus optional saved English to detect semantic drift.

    AXL-like prefixes are reserved, even when malformed. Prose is untouched.
    GREEN means syntax, round-trips and handle resolution, not permission to act.
    """
    if not _is_axl(text):
        return Check("LEGACY", "non-AXL body; shown as-is", text)
    card = parse(text)
    if isinstance(card, Error):
        return Check("RED", card.reason, text)
    try:
        body = to_english(card)
        if parse(render(card)) != card or from_english(body) != card:
            raise ValueError("round-trip drift")
        if english is not None and from_english(english) != card:
            raise ValueError("English drift: does not match AXL card")
    except ValueError as exc:
        return Check("RED", str(exc), text, card)
    evidence = check_evidence(card, resolver)
    if not evidence.ok:
        return Check("RED", "; ".join(evidence.reasons), body, card)
    return Check("GREEN", "valid; round-trips match; all evidence resolved", body, card)


UNPARSED = "UNPARSED"
REPLY_WORDS = ("go", "no", "hold", "why", "show")


@dataclass(frozen=True)
class Reply:
    code: str
    action: str
    words: Optional[str] = None


def parse_reply(text: str, open_cards, owner: str = DEFAULT_OWNER) -> Union[Reply, str]:
    """Parse an exact speak-back, never execute it or infer a card code.

    The caller supplies Cards (not a board connection). DONE is not open.
    A bare reply selects the single open card whose NEED who equals `owner`.
    Duplicate codes or malformed context make routing unsafe: UNPARSED.
    """
    if not isinstance(text, str):
        return UNPARSED
    try:
        cards = list(open_cards)
        for card in cards:
            if not isinstance(card, Card):
                return UNPARSED
            _valid_card(card)
    except (ValueError, TypeError):
        return UNPARSED
    if len({c.code for c in cards}) != len(cards):
        return UNPARSED
    # Only ASCII code/action case varies; never repair spacing or dictation.
    # Lone surrogates (undecodable argument bytes) are not text and cannot be printed.
    if any(ord(c) < 32 or 127 <= ord(c) <= 159 or 0xD800 <= ord(c) <= 0xDFFF or
           c in "\u2028\u2029" for c in text):
        return UNPARSED
    match = re.fullmatch(r"(?:(" + CODE + r") )?(go|no|hold|why|show|change: (.+))",
                         text, re.IGNORECASE | re.ASCII)
    if not match:
        return UNPARSED
    code, command, words = match.groups()
    if words is not None and (not words.strip() or words != words.strip()):
        return UNPARSED
    candidates = [c for c in cards if c.state != "DONE" and
                  (c.code == code.upper() if code is not None else c.need_who == owner)]
    if len(candidates) != 1:
        return UNPARSED
    return Reply(candidates[0].code, "change" if words is not None else command.lower(), words)


def _read_text(filename):
    # newline='' is needed for literal legacy passthrough, including CRLF.
    with open(filename, encoding="utf-8", newline="") as stream:
        return stream.read()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    render_parser = commands.add_parser("render", help="render AXL as English; legacy prose as-is (no evidence check)")
    render_parser.add_argument("file")
    check_parser = commands.add_parser("check", help="check syntax, round-trips and explicit evidence sources")
    check_parser.add_argument("file")
    check_parser.add_argument("--root", default=".", help="file/shot/test evidence root (default: working directory)")
    check_parser.add_argument("--repo", help="explicit repository for commit evidence")
    check_parser.add_argument("--kanban", help="explicit read-only task list for card evidence: a SQLite file (tasks table with id, title) or a JSON export")
    check_parser.add_argument("--net", action="store_true", help="allow HTTPS GET for url evidence (10s timeout)")
    check_parser.add_argument("--english", help="compare a saved canonical English rendering for drift")
    reply_parser = commands.add_parser("reply", help="parse only; never execute a reply")
    reply_parser.add_argument("text")
    reply_parser.add_argument("--owner", default=DEFAULT_OWNER, help="NEED who name that bare replies route to (default: owner)")
    reply_parser.add_argument("--cards", required=True, help="JSON array of AXL body strings; or @path to that JSON")
    args = parser.parse_args(argv)
    if args.command == "reply":
        try:
            raw = _read_text(args.cards[1:]) if args.cards.startswith("@") else args.cards
            bodies = json.loads(raw)
            if not isinstance(bodies, list) or not all(isinstance(b, str) for b in bodies):
                raise ValueError("cards must be an array of AXL body strings")
            reply = parse_reply(args.text, [parse(body) for body in bodies], args.owner)
        except (ValueError, OSError, RecursionError):
            reply = UNPARSED
        if reply == UNPARSED:
            print(UNPARSED)
            return 1
        print(json.dumps(asdict(reply), ensure_ascii=False))
        return 0
    try:
        text = _read_text(args.file)
        if args.command == "render":
            # Rendering never claims GREEN without evidence checks.
            if not _is_axl(text):
                sys.stdout.write(text)
                return 0
            card = parse(text)
            if isinstance(card, Error):
                print("RED: " + card.reason)
                return 1
            print(to_english(card))
            return 0
        # render CLI adds one terminal LF; it is not part of the English template.
        english = _read_text(args.english).removesuffix("\n") if args.english is not None else None
        result = check(text, LocalResolver(args.root, args.repo, kanban=args.kanban, net=args.net), english=english)
        print(result.status + ": " + result.reason)
        return 1 if result.status == "RED" else 0
    except (OSError, ValueError, RuntimeError) as exc:
        print("RED: cannot read/check input: {}".format(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
