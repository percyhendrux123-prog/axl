from dataclasses import replace
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # Support unittest discover -s /absolute/repo/tests.


def load_axl():
    if importlib.util.find_spec("axl") is None:
        raise AssertionError("axl parser is not implemented")
    import axl
    return axl


SAMPLE = """AXL/1  A1 · REVIEW · NEED owner:approve
ASK    Review the local fixture, not production.
EV     file:docs/report.md
RISK   low · REVERSIBLE yes · TOUCHES none
NOTE   No live data was used."""


class CardTests(unittest.TestCase):
    def test_parse_and_canonical_round_trip(self):
        axl = load_axl()
        card = axl.parse(SAMPLE)
        self.assertIsInstance(card, axl.Card)
        self.assertEqual(card.code, "A1")
        self.assertEqual(card.state, "REVIEW")
        self.assertEqual(card.need_who, "owner")
        self.assertEqual(card.need_what, "approve")
        self.assertEqual(card.evidence, (axl.Evidence("file", "docs/report.md"),))
        self.assertEqual(axl.render(card), SAMPLE)
        self.assertEqual(axl.parse(axl.render(card)), card)
        self.assertIsNone(axl.parse("\n".join(SAMPLE.splitlines()[:4])).note)
        self.assertEqual(axl.parse(SAMPLE + "\n"), card)
        self.assertEqual(axl.parse(SAMPLE.replace("\n", "\r\n")), card)

    def test_all_vocabulary_and_error_names(self):
        axl = load_axl()
        for state in ("READY", "RUNNING", "BLOCKED", "REVIEW", "DONE", "PARKED"):
            with self.subTest(state=state):
                self.assertEqual(axl.parse(SAMPLE.replace("REVIEW", state)).state, state)
        for who in ("owner", "agent", "jane", "builder", "qa-reviewer", "worker_2"):
            for what in ("decide", "approve", "input", "look"):
                with self.subTest(who=who, what=what):
                    card = axl.parse(SAMPLE.replace("owner:approve", who + ":" + what))
                    self.assertIsInstance(card, axl.Card)
        self.assertIsInstance(axl.parse(SAMPLE.replace("owner:approve", "none:none")), axl.Card)
        for risk in ("low", "med", "high"):
            for reversible in ("yes", "no"):
                for touches in ("none", "client", "money", "public", "data"):
                    text = SAMPLE.replace("low · REVERSIBLE yes · TOUCHES none", risk + " · REVERSIBLE " + reversible + " · TOUCHES " + touches)
                    self.assertIsInstance(axl.parse(text), axl.Card)
        for kind in ("commit", "file", "shot", "test", "url", "card"):
            self.assertEqual(axl.parse(SAMPLE.replace("file:docs/report.md", kind + ":handle")).evidence[0].type, kind)
        for old, new in (("REVIEW", "SHIPPED"), ("owner:approve", "owner:ship"), ("low ·", "extreme ·"), ("REVERSIBLE yes", "REVERSIBLE maybe"), ("TOUCHES none", "TOUCHES secrets"), ("file:", "blob:"), ("AXL/1", "AXL/2"), ("ASK    ", "WANT   ")):
            with self.subTest(new=new):
                error = axl.parse(SAMPLE.replace(old, new))
                self.assertIsInstance(error, axl.Error)
                expected = {"SHIPPED": "SHIPPED", "owner:ship": "ship", "extreme ·": "extreme", "REVERSIBLE maybe": "maybe", "TOUCHES secrets": "secrets", "blob:": "blob", "AXL/2": "AXL/2", "WANT   ": "WANT"}[new]
                self.assertIn(expected, error.reason)

    def test_strict_structure_never_repairs(self):
        axl = load_axl()
        invalid = [
            SAMPLE.lower(), SAMPLE.replace("A1", "a1"),
            SAMPLE.replace("A1", "a 1"), SAMPLE.replace(" · ", " - "),
            SAMPLE.replace("owner:approve", "none:approve"),
            SAMPLE.replace("owner:approve", "owner:none"),
            SAMPLE.replace("file:docs/report.md", ""),
            SAMPLE.replace("file:docs/report.md", "file:"),
            SAMPLE.replace("file:docs/report.md", "file:two words"),
            SAMPLE.replace("ASK    Review the local fixture, not production.", "ASK    "),
            SAMPLE + "\nEXTRA unknown", SAMPLE + "\n\n",
            SAMPLE.replace("ASK", "EV", 1), "\n" + SAMPLE,
            SAMPLE.replace("fixture", "fix\x00ture"),
            SAMPLE.replace("NOTE   No live data was used.", "NOTE   "),
        ]
        for text in invalid:
            with self.subTest(text=text):
                self.assertIsInstance(axl.parse(text), axl.Error)


class EnglishTests(unittest.TestCase):
    def test_deterministic_english_and_both_round_trips(self):
        axl = load_axl()
        self.assertTrue(hasattr(axl, "to_english"), "English renderer is missing")
        card = axl.parse(SAMPLE)
        expected = '\n'.join([
            'Card A1 is in review.',
            'Needs owner to approve.',
            'Ask: "Review the local fixture, not production."',
            'Evidence (file): "docs/report.md"',
            'Risk is low; reversible: yes; touches: none.',
            'Note: "No live data was used."',
        ])
        self.assertEqual(axl.to_english(card), expected)
        self.assertEqual(axl.to_english(card), axl.to_english(card))
        self.assertEqual(axl.from_english(expected), card)
        self.assertEqual(axl.parse(axl.render(card)), card)
        for state in axl.STATES:
            for need in ("none:none", "builder:input", "qa-reviewer:look", "owner:decide"):
                for reversible in ("yes", "no"):
                    text = SAMPLE.replace("REVIEW", state).replace("owner:approve", need).replace("REVERSIBLE yes", "REVERSIBLE " + reversible)
                    parsed = axl.parse(text)
                    self.assertEqual(axl.from_english(axl.to_english(parsed)), parsed)
        strange = SAMPLE.replace("Review the local fixture, not production.", 'Keep "quotes", \\slashes, · punctuation and café exactly.').replace("file:docs/report.md", "url:https://example.invalid/a:b?q=1  card:t_fixture")
        parsed = axl.parse(strange)
        self.assertEqual(axl.from_english(axl.to_english(parsed)), parsed)
        no_note = axl.parse('\n'.join(SAMPLE.splitlines()[:4]))
        self.assertEqual(axl.from_english(axl.to_english(no_note)), no_note)

    def test_medium_risk_is_readable_english(self):
        axl = load_axl()
        card = axl.parse(SAMPLE.replace("RISK   low", "RISK   med"))
        english = axl.to_english(card)
        self.assertIn("Risk is medium;", english)
        self.assertEqual(axl.from_english(english), card)

    def test_english_drift_is_not_guessed(self):
        axl = load_axl()
        self.assertTrue(hasattr(axl, "from_english"), "English inverse is missing")
        english = axl.to_english(axl.parse(SAMPLE))
        for text in (english.replace("in review", "shipped"), english + "\n", english.replace("Needs", "Wants"), english.replace('Ask: "', 'Ask: '), "random prose", english.replace("Risk is low", "Risk is huge")):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    axl.from_english(text)


class EvidenceTests(unittest.TestCase):
    def test_every_handle_is_checked_and_failure_is_red(self):
        axl = load_axl()
        self.assertTrue(hasattr(axl, "check_evidence"), "evidence checking is missing")
        text = SAMPLE.replace("file:docs/report.md", "commit:abc1234  file:proof.txt  shot:proof.png  test:unit  url:https://example.invalid  card:t_fixture")
        card = axl.parse(text)
        seen = []

        def resolver(evidence):
            seen.append(evidence)
            return evidence.type != "test"

        result = axl.check_evidence(card, resolver)
        self.assertFalse(result.ok)
        self.assertEqual(seen, list(card.evidence))
        self.assertIn("test:unit", ' '.join(result.reasons))
        self.assertEqual(axl.check(text, resolver).status, "RED")
        self.assertEqual(axl.check(text, lambda e: True).status, "GREEN")
        for bad in (False, None, "yes", 1):
            self.assertFalse(axl.check_evidence(card, lambda e: bad).ok)

        def broken(e):
            raise OSError("unavailable fixture source")

        result = axl.check_evidence(card, broken)
        self.assertFalse(result.ok)
        self.assertEqual(len(result.reasons), len(card.evidence))
        self.assertIn("OSError", result.reasons[0])

    def test_real_local_files_commits_and_fail_closed_types(self):
        axl = load_axl()
        self.assertTrue(hasattr(axl, "LocalResolver"), "local resolver is missing")
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            root = Path(temp)
            (root / "proof.txt").write_text("fixture only", encoding="utf-8")
            (root / "shot.png").write_bytes(b"fixture placeholder, not a real screenshot")
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty", "-qm", "fixture"], check=True)
            commit = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
            resolver = axl.LocalResolver(root, repo=root)
            for kind, handle in (("file", "proof.txt"), ("shot", "shot.png"), ("commit", commit)):
                self.assertTrue(resolver(axl.Evidence(kind, handle)))
            self.assertFalse(axl.LocalResolver(root)(axl.Evidence("commit", commit)))
            # A hex-looking branch is not a hash; neither is a blob object.
            subprocess.run(["git", "-C", str(root), "update-ref", "refs/heads/deadbee", commit], check=True)
            self.assertFalse(resolver(axl.Evidence("commit", "deadbee")))
            self.assertTrue(resolver(axl.Evidence("commit", commit[:12])))
            blob = subprocess.check_output(["git", "-C", str(root), "hash-object", "-w", "proof.txt"], text=True).strip()
            self.assertFalse(resolver(axl.Evidence("commit", blob)))
            empty_repo = root / "empty"
            subprocess.run(["git", "init", "-q", str(empty_repo)], check=True)
            empty_resolver = axl.LocalResolver(root, repo=empty_repo)
            for override in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
                target = root / ".git" / "objects" if "OBJECT" in override else root / ".git"
                with patch.dict(os.environ, {override: str(target)}):
                    self.assertFalse(empty_resolver(axl.Evidence("commit", commit)), override)
            for kind, handle in (("file", "missing"), ("file", "."), ("file", "../README.md"), ("commit", "0000000"), ("commit", "HEAD"), ("commit", "--help"), ("test", "unit"), ("url", "https://example.invalid"), ("card", "t_fixture")):
                self.assertFalse(resolver(axl.Evidence(kind, handle)))
            (root / "escape").symlink_to(ROOT / "README.md")
            self.assertFalse(resolver(axl.Evidence("file", "escape")))
            card = axl.parse(SAMPLE.replace("docs/report.md", "proof.txt"))
            self.assertEqual(axl.check(axl.render(card), resolver).status, "GREEN")
            self.assertEqual(axl.check(SAMPLE, resolver).status, "RED")

    def test_unknown_version_spellings_do_not_fall_back_to_legacy(self):
        axl = load_axl()
        for marker in ("AXL1", "AXL_1", "axl/1", "AXL /1", "AXL/2"):
            result = axl.check(SAMPLE.replace("AXL/1", marker), lambda e: True)
            self.assertEqual(result.status, "RED", marker)
        self.assertEqual(axl.check("Axle maintenance notes.", lambda e: True).status, "LEGACY")
        for control in ("\x80", "\x9b", "\x1b", "\u2028"):
            self.assertIsInstance(axl.parse(SAMPLE.replace("fixture", "fix" + control + "ture")), axl.Error)

    def test_unknown_and_english_drift_are_red_but_prose_is_legacy(self):
        axl = load_axl()
        self.assertTrue(hasattr(axl, "check"), "status checking is missing")
        for text in (SAMPLE.replace("REVIEW", "SHIPPED"), SAMPLE.replace("AXL/1", "AXL/2"), "\n" + SAMPLE, "AXL /1 broken"):
            result = axl.check(text, lambda e: True)
            self.assertEqual(result.status, "RED")
            self.assertTrue(result.reason)
        english = axl.to_english(axl.parse(SAMPLE))
        self.assertEqual(axl.check(SAMPLE, lambda e: True, english=english).status, "GREEN")
        for drift in (english.replace("in review", "running"), english.replace("local fixture", "remote fixture"), english.replace("low", "enormous")):
            result = axl.check(SAMPLE, lambda e: True, english=drift)
            self.assertEqual(result.status, "RED")
            self.assertIn("drift", result.reason.lower())
        for prose in ("", "Normal card body.\n\nKeep spacing.\n", "Please review the AXL/1 proposal."):
            def forbidden(e):
                self.fail("legacy body must not call a resolver")
            result = axl.check(prose, forbidden)
            self.assertEqual(result.status, "LEGACY")
            self.assertEqual(result.body, prose)


class ReplyTests(unittest.TestCase):
    def test_all_reply_words_explicit_and_bare(self):
        axl = load_axl()
        self.assertTrue(hasattr(axl, "parse_reply"), "reply parser is missing")
        owner = axl.parse(SAMPLE)
        other = axl.parse(SAMPLE.replace("A1", "B2").replace("owner:approve", "builder:look"))
        for verb in ("go", "no", "hold", "why", "show"):
            self.assertEqual(axl.parse_reply("A1 " + verb, [owner, other]), axl.Reply("A1", verb))
            self.assertEqual(axl.parse_reply(verb, [owner, other]), axl.Reply("A1", verb))
            self.assertEqual(axl.parse_reply("B2 " + verb, [owner, other]), axl.Reply("B2", verb))
        self.assertEqual(axl.parse_reply("A1 change: Use the smaller fixture.", [owner]), axl.Reply("A1", "change", "Use the smaller fixture."))
        self.assertEqual(axl.parse_reply("change: Keep · punctuation: unchanged.", [owner]), axl.Reply("A1", "change", "Keep · punctuation: unchanged."))

    def test_reply_code_and_action_ignore_ascii_case_only(self):
        axl = load_axl()
        owner = axl.parse(SAMPLE)
        b2 = axl.parse(SAMPLE.replace("A1", "B2"))
        for verb in (*axl.REPLY_WORDS, "change: Keep MiXeD CASE · intact."):
            action = "change" if verb.startswith("change:") else verb
            words = "Keep MiXeD CASE · intact." if action == "change" else None
            for spelling in (verb.upper(), verb.capitalize(), verb):
                # Case folding applies to tokens, never the change payload.
                text = spelling.split(":", 1)[0] + ": " + words if words else spelling
                for code in ("b2", "B2"):
                    self.assertEqual(axl.parse_reply(code + " " + text, [owner, b2]),
                                     axl.Reply("B2", action, words))
                self.assertEqual(axl.parse_reply(text, [owner]), axl.Reply("A1", action, words))
        hyphenated = replace(owner, code="AXL-1")
        self.assertEqual(axl.parse_reply("aXl-1 Go", [hyphenated]), axl.Reply("AXL-1", "go"))
        for text in ("h 19 why", " b2 why", "b2 why ", "b2\twhy", "b2\u00a0why",
                     "b2 maybe", "b2 Go!", "b2 Change:", "b2 Change:  words",
                     "b2 Change: words ", "b2 WHY\n", "a1 \u017fhow", "a\u212a1 go"):
            with self.subTest(text=text):
                self.assertEqual(axl.parse_reply(text, [owner, b2, replace(owner, code="AK1")]), axl.UNPARSED)
        for cards in ([], [owner, b2], [owner, owner], [replace(owner, state="DONE")]):
            self.assertEqual(axl.parse_reply("Go", cards), axl.UNPARSED)
        self.assertEqual(axl.parse_reply("b2 WHY", [replace(b2, state="DONE")]), axl.UNPARSED)

    def test_reply_requires_one_ascii_space_between_code_and_action(self):
        axl = load_axl()
        card = axl.parse(SAMPLE.replace("A1", "A3"))
        for action in ("Go", "WHY", "Change: Keep  payload spaces."):
            expected = axl.Reply("A3", "change", "Keep  payload spaces.") if action.startswith("Change:") else axl.Reply("A3", action.lower())
            self.assertEqual(axl.parse_reply("a3 " + action, [card]), expected)
            for gap in ("", "  ", "   ", "\t", "\u00a0"):
                with self.subTest(action=action, gap=gap):
                    self.assertEqual(axl.parse_reply("a3" + gap + action, [card]), axl.UNPARSED)

    def test_malformed_context_is_unparsed_not_an_exception(self):
        axl = load_axl()
        card = axl.parse(SAMPLE)
        for malformed in (replace(card, ask=None), replace(card, evidence=None), replace(card, evidence=(None,)), replace(card, reversible=1), replace(card, code=None), replace(card, evidence=[*card.evidence])):
            self.assertEqual(axl.parse_reply("go", [malformed]), axl.UNPARSED)
        self.assertEqual(axl.parse_reply("go", None), axl.UNPARSED)
        self.assertEqual(axl.parse_reply(None, [card]), axl.UNPARSED)

    def test_ambiguity_unknowns_and_dictation_noise_are_unparsed(self):
        axl = load_axl()
        self.assertTrue(hasattr(axl, "parse_reply"), "reply parser is missing")
        one = axl.parse(SAMPLE)
        two = axl.parse(SAMPLE.replace("A1", "B2"))
        for cards in ([], [one, two], [axl.parse(SAMPLE.replace("owner:approve", "builder:look"))], [axl.parse(SAMPLE.replace("REVIEW", "DONE"))], [one, one], [axl.Error("bad body")]):
            for command in ("go", "change: Make it shorter."):
                self.assertEqual(axl.parse_reply(command, cards), axl.UNPARSED)
        self.assertEqual(axl.parse_reply("A1 go", [one, two]), axl.Reply("A1", "go"))
        for text in ("a 1 go", "A 1 go", "A7 go", "A1 yes", "A1 go please", "go!", "why?", "A1 change:", "change: ", "A1 change: line\nsecond", "A1\tgo", "A1 go\n", "", "A1 go; rm -rf /", "A1 chnage: words"):
            with self.subTest(text=text):
                self.assertEqual(axl.parse_reply(text, [one]), axl.UNPARSED)
        self.assertEqual(axl.parse_reply("A1 go", [one, one]), axl.UNPARSED)
        self.assertEqual(axl.parse_reply("A1 go", [axl.parse(SAMPLE.replace("REVIEW", "DONE"))]), axl.UNPARSED)


class CLITests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-W", "error", str(ROOT / "axl.py"), *args], cwd=ROOT, capture_output=True, text=True)

    def test_render_check_and_drift_through_real_cli(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            card_file = folder / "card.axl"
            card_file.write_text(SAMPLE.replace("docs/report.md", "proof.txt"), encoding="utf-8")
            (folder / "proof.txt").write_text("fixture exists", encoding="utf-8")
            result = self.run_cli("render", str(card_file))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Card A1 is in review.", result.stdout)
            english_file = folder / "english.txt"
            english_file.write_text(result.stdout.removesuffix("\n"), encoding="utf-8")
            result = self.run_cli("check", str(card_file), "--root", str(folder), "--english", str(english_file))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(result.stdout.startswith("GREEN:"), result.stdout)
            english_file.write_text(english_file.read_text().replace("in review", "running"), encoding="utf-8")
            result = self.run_cli("check", str(card_file), "--root", str(folder), "--english", str(english_file))
            self.assertEqual(result.returncode, 1)
            self.assertIn("drift", result.stdout)
            (folder / "proof.txt").unlink()
            result = self.run_cli("check", str(card_file), "--root", str(folder))
            self.assertEqual(result.returncode, 1)
            self.assertIn("RED:", result.stdout)
            self.assertIn("file:proof.txt", result.stdout)
            card_file.write_text(SAMPLE.replace("REVIEW", "SHIPPED"), encoding="utf-8")
            result = self.run_cli("render", str(card_file))
            self.assertEqual(result.returncode, 1)
            self.assertIn("SHIPPED", result.stdout)
            card_file.write_bytes(b"Legacy prose.\r\n\r\nAs-is.\r\n")
            result = subprocess.run([sys.executable, str(ROOT / "axl.py"), "render", str(card_file)], capture_output=True)
            self.assertEqual(result.stdout, card_file.read_bytes())
            self.assertEqual(result.returncode, 0)
            result = self.run_cli("check", str(card_file))
            self.assertEqual(result.returncode, 0)
            self.assertTrue(result.stdout.startswith("LEGACY:"))
            result = self.run_cli("check", str(folder / "absent"))
            self.assertEqual(result.returncode, 2)
            self.assertIn("RED:", result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_rendered_english_file_can_be_checked_directly(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            path = folder / "card.axl"
            path.write_text(SAMPLE, encoding="utf-8")
            rendered = self.run_cli("render", str(path))
            saved = folder / "english.txt"
            saved.write_text(rendered.stdout, encoding="utf-8")
            result = self.run_cli("check", str(path), "--english", str(saved))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            saved.write_text(rendered.stdout + "\n", encoding="utf-8")
            self.assertEqual(self.run_cli("check", str(path), "--english", str(saved)).returncode, 1)

    def test_reply_cli_json_and_fail_closed(self):
        for value in (json.dumps([SAMPLE]), "@examples/open-cards.json"):
            result = self.run_cli("reply", "A1 go", "--cards", value)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"code": "A1", "action": "go", "words": None})
        for text in ("b2 why", "B2 WHY", "b2 Why"):
            result = self.run_cli("reply", text, "--cards", json.dumps([SAMPLE.replace("A1", "B2")]))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"code": "B2", "action": "why", "words": None})
        for text, cards in (("A1  go", json.dumps([SAMPLE])), ("a3  go", json.dumps([SAMPLE.replace("A1", "A3")])), ("a 1 go", json.dumps([SAMPLE])), ("go", json.dumps([SAMPLE, SAMPLE.replace("A1", "B2")])), ("go", "not json"), ("go", "{}"), ("go", "[1]"), ("go", json.dumps(["Legacy prose"])), ("go", "[]")):
            result = self.run_cli("reply", text, "--cards", cards)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, "UNPARSED\n")
            self.assertNotIn("Traceback", result.stderr)

    def test_deep_json_is_unparsed_or_red_not_a_traceback(self):
        nested = "[" * 10000 + "]" * 10000
        result = self.run_cli("reply", "go", "--cards", nested)
        self.assertEqual(result.stdout, "UNPARSED\n")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)
        axl = load_axl()
        english = axl.to_english(axl.parse(SAMPLE))
        drift = english.replace('"Review the local fixture, not production."', nested)
        self.assertEqual(axl.check(SAMPLE, lambda e: True, english=drift).status, "RED")
        with self.assertRaises(ValueError):
            axl.from_english(drift)

    def test_three_shipped_example_cards_render_and_check(self):
        examples = sorted((ROOT / "examples").glob("*.axl"))
        self.assertEqual(len(examples), 3, "ship exactly 3 example cards")
        for example in examples:
            rendered = self.run_cli("render", str(example))
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            self.assertIn("Ask:", rendered.stdout)
            self.assertIn("Risk is", rendered.stdout)
            checked = self.run_cli("check", str(example))  # zero setup: default --root .
            self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
            self.assertTrue(checked.stdout.startswith("GREEN:"))

    def test_owner_is_configurable_and_open_cards_example_routes(self):
        axl = load_axl()
        jane = axl.parse(SAMPLE.replace("owner:approve", "jane:approve"))
        self.assertEqual(axl.parse_reply("go", [jane]), axl.UNPARSED)
        self.assertEqual(axl.parse_reply("go", [jane], owner="jane"), axl.Reply("A1", "go"))
        self.assertEqual(axl.parse_reply("A1 go", [jane]), axl.Reply("A1", "go"))
        result = self.run_cli("reply", "A1 go", "--cards", "@examples/open-cards.json")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_cli("reply", "go", "--cards", "@examples/open-cards.json")
        self.assertEqual(result.stdout, "UNPARSED\n")  # two cards need jane
        result = self.run_cli("reply", "go", "--owner", "builder", "--cards", "@examples/open-cards.json")
        self.assertEqual(json.loads(result.stdout), {"code": "C3", "action": "go", "words": None})


if __name__ == "__main__":
    unittest.main()
