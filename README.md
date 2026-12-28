# AXL/1

AXL is a five-line status card that an agent writes at the top of its output and
a small script checks. The card says what state the work is in, who it needs
something from, and what proof exists. The script only reads. It runs nothing
that a card names (to check `commit:` it calls `git`), and it never grants
permission to act.

```text
AXL/1  A1 · REVIEW · NEED jane:approve
ASK    Review the Acme Co report draft before anyone sends it.
EV     file:docs/report.md
RISK   med · REVERSIBLE yes · TOUCHES client
NOTE   Draft only; nothing has been sent to Acme Co.
```

## Why lead with AXL/1

Agent output is usually long. A person scanning ten of them wants three things
before anything else: what state is this in, does it need me, and is there proof.
When every output starts with the same card, those answers are in the first five
lines, in the same place, in the same words. The checker then confirms that the
proof named in the card exists, so "done" has to point at something that is
there.

## The card

| Line | Meaning |
| --- | --- |
| `AXL/1  CODE · STATE · NEED who:what` | Short id, state, and who must do what next |
| `ASK` | One plain-English line: what is being asked or reported |
| `EV` | Evidence handles as `type:handle`, separated by spaces |
| `RISK` | Risk level, whether it can be undone, what it touches |
| `NOTE` | Optional extra line |

## The allowed words

- STATE: `READY RUNNING BLOCKED REVIEW DONE PARKED`
- NEED who: `none` or a lowercase name such as `owner`, `agent`, `builder`,
  `jane`, `qa-reviewer`. It is only a name; nothing is looked up.
- NEED what: `decide approve input look none`. Nobody needed is `none:none`.
- EV types: `commit file shot test url card`
- RISK: `low med high`. REVERSIBLE: `yes no`.
  TOUCHES: `none client money public data`.
- CODE: uppercase letters and digits starting with a letter, such as `A1`, `B2`,
  `AXL-1`.

Labels, order, case and the ` · ` separators are exact. Anything else is an
error that names the offending word. The full rules are in [SPEC.md](SPEC.md).

## What GREEN, RED and LEGACY mean

- **GREEN**: the card is well formed, saying it in English and parsing it back
  gives the same card, and every evidence handle exists.
- **RED**: a word is wrong, the meaning drifted, or a handle does not resolve.
  The reason is printed.
- **LEGACY**: the text is not an AXL card. It is shown unchanged.

GREEN means proof exists. It does not mean the work is good, correct, or
approved, and it is not permission to deploy, send, spend, or change anything.

## Replying

A person can answer a card with a fixed phrase:

```text
A1 go      A1 no      A1 hold      A1 why      A1 show
A1 change: Use the shorter layout.
```

A bare `go`, `why`, `change: ...` and so on works only when exactly one open
card needs the owner (default name `owner`; use `--owner jane` for another).
Wrong spacing, unknown codes and ambiguous replies are `UNPARSED`. A parsed reply
only tells your tooling what the person said; AXL does not act on it.

## Quickstart

Python 3.9 or newer, standard library only. Nothing to install.

```sh
git clone <this repository> && cd axl
python3 axl.py check examples/card.axl
# GREEN: valid; round-trips match; all evidence resolved

python3 axl.py render examples/card.axl      # the card in plain English
python3 axl.py check examples/blocked.axl
python3 axl.py reply 'A1 go' --cards @examples/open-cards.json
python3 axl.py reply 'a 1 go' --cards @examples/open-cards.json   # UNPARSED
python3 -m unittest discover -s tests         # tests run offline
```

Exit codes: 0 for GREEN, LEGACY, rendered text or a parsed reply; 1 for RED or
UNPARSED; 2 for a card or English file that cannot be read. An unreadable
`--cards` file is `UNPARSED` (1). Because LEGACY also exits 0, a gate must look
for output starting with `GREEN:`, not only at the exit code.

## Where proof is looked up

The check reads only what you point it at.

| Handle | Resolves when |
| --- | --- |
| `file:` `shot:` | a regular file exists inside `--root` (default `.`) |
| `test:` | a saved, non-empty log file exists inside `--root`; it is never run or read for results |
| `commit:` | the hash is a commit in `--repo` |
| `card:` | the code or id is in the task export given as `--kanban`: a JSON file (`[{"id": "t_1", "title": "A1 · Report"}]`) or a SQLite file with a `tasks(id, title)` table |
| `url:` | only with `--net`: an HTTPS GET returns 2xx within 10 seconds, no redirects |

If a source is not supplied, handles of that type are unresolved and the card is
RED. Cards that use only `file:` need no setup at all.

```sh
python3 axl.py check card.axl --root ./project --repo ./project --kanban tasks.json --net
```

## Python

```python
import axl

card = axl.parse(open("examples/card.axl", encoding="utf-8").read())
assert not isinstance(card, axl.Error), card
result = axl.check(axl.render(card), axl.LocalResolver(root="."))
print(result.status, result.reason)
```

`check_evidence(card, resolver)` accepts any callable that takes an `Evidence`
and returns `True`, so you can plug in your own lookup instead of
`LocalResolver`.

## Example cards

A card waiting on a person to approve:

```text
AXL/1  A1 · REVIEW · NEED jane:approve
ASK    Review the Acme Co report draft before anyone sends it.
EV     file:docs/report.md
RISK   med · REVERSIBLE yes · TOUCHES client
NOTE   Draft only; nothing has been sent to Acme Co.
```

A blocked card that needs a decision:

```text
AXL/1  B2 · BLOCKED · NEED jane:input
ASK    Choose which of the two report layouts the builder should use.
EV     file:docs/report.md  file:README.md
RISK   low · REVERSIBLE yes · TOUCHES none
```

A finished card where nobody needs to act:

```text
AXL/1  A3 · DONE · NEED none:none
ASK    Add the owner name to the report footer.
EV     file:docs/report.md
RISK   low · REVERSIBLE yes · TOUCHES none
NOTE   Footer change is in the report file; no one needs to act.
```

## For agents

[AGENTS.md](AGENTS.md) is a short instruction block you can drop into
an agent's instructions so it writes valid cards.

## Known limits

**What GREEN does not tell you**

- Only that each handle exists. A `file:` or `test:` handle can be any file (a
  test log only has to be non-empty), including one the card's writer just made,
  or the card itself.
- `card:` means the task is in the export, whatever its status. Whoever can
  write the export decides what is in it.
- `commit:` accepts any commit object stored in the repository, reachable from a
  branch or not. A folder inside a repository uses that repository, and `git`
  reads the repository's own config.
- `url:` means something answered 2xx. The content is not read.

**For a gate built on the checker**

- Text that only resembles a card is LEGACY, which exits 0: a look-alike letter
  in `AXL`, a zero-width character first, a code fence, or a line of prose above
  the card. A card saved with a byte-order mark is RED.
- The file checked must hold one card and nothing else.
- Point `--root` at a narrow folder. It defaults to the working directory.
- A hard link inside `--root` to a file outside it resolves. Letter case follows
  the disk, so a path can resolve on macOS and not on Linux.
- Files and tasks can change after the check.

**Network and size**

- With `--net`, addresses are not filtered: a card can make the checker request
  `localhost`, a private network or a link-local address, with its query string.
  Do not use `--net` on cards from someone you don't trust.
- There is one request per `url:` handle and no cap on the number of handles or
  the size of a card, so a large card can take a long time.
- After the 10-second limit an abandoned request can stay open until the process
  ends.
- A JSON export over 64 MiB is unresolved.
- A SQLite query has no time limit. A crafted database (for example `tasks` as
  an endless view) can hang the check; use exports you made.

**Text**

- ASK and NOTE are kept as written, including zero-width and direction-changing
  characters and letters that look like other letters.
- A parsed reply says what was typed, not who typed it.
- Windows is not tested.

## License

Code is MIT, see [LICENSE](LICENSE). The specification, [SPEC.md](SPEC.md), is
dedicated to the public domain under CC0-1.0.
