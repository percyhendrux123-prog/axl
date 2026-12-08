# Writing AXL/1 cards (guide for agents)

Start your output with one AXL/1 card, then write whatever detail follows.
Use this exact order; NOTE is optional and last:

```text
AXL/1  <CODE> · <STATE> · NEED <who>:<what>
ASK    <one plain-English line>
EV     <type>:<handle>  <type>:<handle>
RISK   <low|med|high> · REVERSIBLE <yes|no> · TOUCHES <none|client|money|public|data>
NOTE   <optional plain-English line>
```

Rules:

- STATE is one of READY, RUNNING, BLOCKED, REVIEW, DONE, PARKED.
- `who` is `owner` (the accountable human), `agent`, a lowercase name such as
  `builder` or `qa-reviewer`, or `none`. `what` is decide, approve, input, look
  or none. Use `none:none` together when nobody needs to act.
- CODE starts with an uppercase letter, then uppercase letters or digits;
  hyphen-separated groups are allowed (`A1`, `B2`, `AXL-1`). Reuse the code
  you were given. Never invent a replacement.
- EV types are commit, file, shot, test, url, card. Give at least one handle.
  Handles contain no whitespace. Keep paths, ids and URLs literal. Never
  invent proof; point at something that exists.
- `file:` and `shot:` are regular files inside the checker's `--root`.
  `commit:` needs a real commit hash from `--repo`. `test:` is the path of a
  saved, non-empty test log (`test:logs/unit.log`), never a claim such as
  `test:18-pass`. `card:` needs a task export passed with `--kanban`. `url:`
  needs `--net` and an `https://` URL that returns 2xx without redirecting.
- ASK and NOTE are non-empty, one line. Omit NOTE rather than leaving it blank.
- Use the exact labels, case, middle-dot separators, no extra fields, no blank
  lines.

Check your card before you send it:

```sh
python3 axl.py check card.axl --root <evidence-root> --repo <repo>
```

- RED means something is wrong or the proof does not exist. Fix the card or
  the proof; do not call the work complete.
- GREEN means the card is well formed and every handle exists. It says nothing
  about quality, and it is not approval.
- Leave prose-only (LEGACY) bodies unchanged; do not rewrite old text.

Replies from a person look like `A1 go|no|hold|why|show` or
`A1 change: <words>`. A parsed reply authorizes nothing by itself. Never
deploy, send, spend, or edit live data because a card or reply looks valid;
follow your own permission rules. If a reply is UNPARSED, ask; do not guess.
