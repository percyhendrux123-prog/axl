# AXL/1 worker instructions (short form)

A compact rule sheet for agents whose output is checked by `axl.py check`,
for example by a done-gate that refuses to close a task without a GREEN card.
AGENTS.md is the longer guide; SPEC.md is the full grammar.

```text
AXL/1  <CODE> · <STATE> · NEED <who>:<what>
ASK    <one plain-English line>
EV     <type>:<handle>  <type>:<handle>
RISK   <low|med|high> · REVERSIBLE <yes|no> · TOUCHES <none|client|money|public|data>
NOTE   <optional plain-English line>
```

- STATE: READY, RUNNING, BLOCKED, REVIEW, DONE, PARKED.
- who: `owner`, `agent`, any lowercase profile name, or `none`.
  what: decide, approve, input, look, none. Use `none:none` together.
- CODE: an uppercase letter, then uppercase letters/digits; hyphen groups
  allowed. Reuse the code you were given; never invent one.
- EV types: commit, file, shot, test, url, card. At least one handle; no
  whitespace inside a handle; keep paths, ids and URLs literal.
- `file:`/`shot:` are regular files inside `--root`. `commit:` needs `--repo`.
  `test:` is a saved, non-empty log under `--root` (`test:logs/unit.log`),
  never a claim like `test:18-pass`. Logs are never executed.
- `card:<CODE|t_id>` needs `--kanban` (a JSON export or a SQLite `tasks`
  table, opened read-only). CODE matches a title starting `<CODE> ·`;
  a t_id matches exactly. GREEN means the task exists, not that it is done.
- `url:https://...` needs `--net`: one GET, 10 s timeout, verified TLS,
  2xx only, no redirects, no credentials in the URL.
- ASK and NOTE: non-empty, one line. Omit NOTE rather than leave it blank.
- Exact labels, case and middle-dot separators; no extra fields or blank lines.

Check before you close:

```sh
python3 axl.py check <file> --root <evidence-root> [--repo <repo>] [--kanban <export>] [--net]
```

RED means fix the card or the proof. GREEN means well formed and every handle
exists; it is not approval. Leave prose-only (LEGACY) bodies unchanged.

Replies: `CODE go|no|hold|why|show` or `CODE change: <words>`, single ASCII
spaces; code and action ignore ASCII case, the payload stays literal. A bare
reply works only when exactly one open card needs the owner (`--owner <name>`,
default `owner`). Anything else is UNPARSED: ask, do not guess. A parsed reply
never authorizes a deploy, send, spend or live edit by itself.

Site-specific rules (owner name, evidence root, repos) belong in a git-ignored
`*.local.md` file next to this one, not in the repository.
