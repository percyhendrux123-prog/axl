<!-- SPDX-License-Identifier: CC0-1.0 -->
<!-- To the extent possible under law, the authors have waived all copyright and
related rights to this specification. https://creativecommons.org/publicdomain/zero/1.0/ -->

# AXL/1 specification

AXL/1 is a five-line status card. An agent writes it, a script checks it.
It describes work; it never runs commands, updates tasks, or grants permission
to act. A card normally lives at the top of a task body, a report, or a chat
message.

## The card

Four lines, then an optional fifth:

```text
AXL/1  A1 · REVIEW · NEED jane:approve
ASK    Review the Acme Co report draft before anyone sends it.
EV     file:docs/report.md  commit:3f2a9c1
RISK   med · REVERSIBLE yes · TOUCHES client
NOTE   Draft only; nothing has been sent to Acme Co.
```

- **CODE** (after `AXL/1`): uppercase ASCII letters and digits, starting with a
  letter; internal hyphens may separate groups. Examples: `A1`, `B2`, `AXL-1`.
- **STATE:** `READY RUNNING BLOCKED REVIEW DONE PARKED`, exactly as written.
- **NEED who:what.** *who* is `none` or a name: lowercase ASCII letters and
  digits with internal hyphens or underscores, starting with a letter
  (`owner`, `agent`, `builder`, `jane`, `qa-reviewer`). It is a name only; it
  is not looked up. By convention `owner` is the accountable human and `agent`
  is any automated worker; teams may use their own names.
  *what* is one of `decide approve input look none`. No need is `none:none`;
  neither half may be `none` alone.
- **EV** types: `commit file shot test url card`. Supply at least one
  `type:handle`, separated by spaces. A handle is nonempty and has no
  whitespace; further colons belong to the handle
  (`url:https://example.com/proof`).
- **RISK:** `low med high`. **REVERSIBLE:** `yes no`.
  **TOUCHES:** `none client money public data` (one value).
- **ASK / NOTE:** nonempty single-line text, preserved literally. Omit NOTE
  when absent.

Field order, labels, case, and the ` · ` separators are fixed. One or more
ASCII spaces follow labels and separate evidence. No surrounding value
whitespace, tabs, control characters, blank lines, or extra fields. LF or CRLF
and one final newline are accepted. Unknown words are errors that name the word.

## Read, verify, speak back

`render(card)` writes canonical AXL. `to_english(card)` writes fixed English
sentences, quoting ASK, NOTE, and handles so punctuation is never lost.
`from_english` accepts only that exact English, not paraphrases. Both
`parse(render(card)) == card` and `from_english(to_english(card)) == card` must
hold. Compare saved English with `check(..., english=saved)` to detect changed
meaning; without a saved reference, a valid edit cannot be detected.

## Results

**GREEN**: valid vocabulary, matching round-trips, and every evidence handle
resolved. **RED**: invalid vocabulary, drift, or unresolved evidence; the reason
names the problem. A body that begins with `AXL` is never treated as legacy,
even when malformed. Any other prose is **LEGACY** and is shown unchanged.

These results are about existence of proof, not quality. GREEN does not mean the
work is good, authorized, or approved.

## Evidence resolution

A checker resolves evidence from explicit sources and only reads. The reference
checker (`axl.py`) does the following:

- `file:<path>` / `shot:<path>`: a regular file inside `--root` (default `.`).
- `test:<path>`: a saved, non-empty regular log file inside `--root`, for
  example `test:logs/unit.log`; not a result claim like `test:18-pass`. It is
  never executed and its contents are not interpreted. Symlink targets for
  file, shot and test must stay inside the root.
- `commit:<hash>`: an unambiguous 7-40 digit hexadecimal commit object in
  `--repo`. Branch names and revision expressions do not resolve.
- `card:<CODE>` / `card:<id>`: a task in an explicitly supplied `--kanban <path>`
  export. The export is either a JSON file (`[{"id": "t_1", "title": "A1 · ..."}]`
  or `{"tasks": [...]}`) or a SQLite file with a `tasks(id, title)` table, opened
  read-only (`mode=ro`). Ids start with `t_` and match exactly; a CODE matches a
  title that starts with the literal `<CODE> ·` (case-sensitive). There is no
  default location and nothing is created or written. For SQLite, the read-only
  open may create or update `-wal`/`-shm` bookkeeping sidecars; use a consistent
  backup if the source directory must stay untouched. If the normal read-only
  open fails with `unable to open database file`, one retry with
  `mode=ro&immutable=1` is made only when `-wal` is absent or an empty regular
  file, and rechecked afterwards; any other WAL state, or any other error, stays
  unresolved. Use stable, consistent copies; the check takes no locks.
- `url:<https-url>`: only with `--net`. GET, 10-second timeout for the whole
  request, User-Agent `axl/1`, normal TLS verification, a 2xx response. No
  redirects, ambient proxies, or URL credentials. Plain HTTP is not accepted. Without `--net` no
  connection is opened.

Missing files or rows, unavailable sources, invalid URLs, TLS or network
failures, and unsupported evidence types fail closed as unresolved, so RED.

## Replies

A person answers a card with a fixed phrase:

```text
A1 go          A1 no          A1 hold
A1 why         A1 show
A1 change: Use the shorter layout.
```

A bare `go`, `no`, `hold`, `why`, `show`, or `change: ...` selects a card only
when exactly one open card needs the configured owner name (default `owner`;
`--owner <name>` on the CLI, `owner=` in the API). Open means not DONE; PARKED
cards can still be addressed. Duplicate codes, invalid context, unknown codes,
punctuation changes, empty changes, and ambiguous bare replies are **UNPARSED**.

Replies need exactly one ASCII space between CODE and action and after
`change:`, with no surrounding whitespace; change text stays literal, including
internal spaces. `A1  go` and `a 1 go` are UNPARSED. Only the reply's CODE and
action tokens ignore ASCII case (`a1 Why`, `A1 WHY`, `Go`, `CHANGE:`); the
payload and card bodies stay case-exact. A parsed reply changes nothing.

## Non-goals

AXL is not a workflow engine or a permission system. Neither a GREEN card nor a
parsed reply authorizes a deploy, a message, a spend, or a live change; the
system that acts on cards decides that separately.
