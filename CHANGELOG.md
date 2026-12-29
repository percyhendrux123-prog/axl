# Changelog

## 2026-12-28

- `url:` checks now give up after 10 seconds for the whole request. Before,
  the limit applied to each read, so a server that answered slowly could keep a
  check open far longer and still pass.
- A `card:` lookup in a SQLite export stops after 10 seconds. An export with an
  endless view under the name `tasks` used to hang the check. The limit includes
  waiting for a locked file.
- A JSON export over 64 MiB is unresolved. Only its first 64 MiB were read, so a
  damaged end went unnoticed.
- A crafted saved-English file (`--english`) is rejected at once. It could take
  most of a minute at 30,000 characters.
- Reply text that is not valid Unicode is `UNPARSED`. It used to crash the CLI
  or print bytes that are not UTF-8.
- README: a Known limits section, and corrected wording on what is run and on
  exit codes.
- Added SECURITY.md, CI and more tests. The card format is unchanged.
