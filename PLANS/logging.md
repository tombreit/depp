# Unified logging: depp's own lines join the run log

Status: **open for discussion** · started 2026-12-06 · branch `logging`

## Context

depp's output lives in three places that do not share anything:

- the `depp` Ansible callback (`depp/ansible_callback/depp.py`): one aligned
  line per task, TTY-aware, already compact;
- ~64 `print()` calls in `depp/cli.py`: banners, the "Deploying X to Y..."
  lines, errors and warnings on stderr, and `print_summary`, the boxed
  summaries at eleven call sites (three `====` rules each);
- the journal (`depp/journal.py`, decided 2026-11-03): `journal.jsonl` plus
  `runs/<ts>-<command>.log` under `$XDG_STATE_HOME/depp/`.

The gap: the run log holds **only Ansible's log** (via `ANSIBLE_LOG_PATH`).
depp's own narrative — which release was rolled back and why, what was
cancelled, the summaries, the errors — exists only on the console and is lost
once the terminal closes. On a CI runner it is lost with the job. The
persistent log per command is therefore incomplete, and depp's console output
cannot be reused for a file because it is not a logging layer at all.

The backlog idea asks for a persistent log per deployment and a unified
console layer, and says to check Kamal and flyctl. Both keep deploy output
ephemeral (CI captures stdout); `kamal logs` and `fly logs` fetch the *app's*
logs from where the app runs, which is what `depp logs` already does. Neither
persists a deploy log locally, so the journal is already ahead of both; what
remains is to complete it. The maintainer wants the log control-node-only,
the summary boxes in scope (beautified in this batch), and a dedicated module
that takes care of logging and the other printed blocks. Django's central
logging module is the inspiration — one place defines how a line is built,
formatters own how it is shown — not a pattern to copy: its full machinery is
more than depp needs.

## Decisions

| Decision | Why |
| --- | --- |
| Control-node only: complete the existing `runs/<ts>-<command>.log` under `$XDG_STATE_HOME/depp/`. No `~/.depp/logs/`, no host-side copy. | The 2026-11-03 XDG decision is documented and tested; Kamal and flyctl persist no deploy log either; `history.log` stays the host's record. |
| A dedicated slim module `depp/log.py` (~70 lines, no new dependencies): `info`, `warn`, `error`, `summary`, a file sink, and nothing else. Not stdlib `logging`'s handler/level/dictConfig machinery. | One place defines what a depp line looks like; the summary box becomes a function of the module. Django's pattern inspired the split, its complexity does not fit. |
| Messages stay plain; each sink formats. Console: a level word and colour on a TTY only (respecting `NO_COLOR`, like the callback). File: UTC timestamp and level. | Friendly console, diagnosable file. The console keeps today's `Error: …`/`Warning: …` text, so scripts and tests that match it keep working; call sites drop the literal prefixes. |
| The file sink writes to the same run log `ANSIBLE_LOG_PATH` fills: depp creates it 0600 before the playbook subprocess starts and flushes around it, so both append chronologically. | One file per command tells the whole story: depp's narrative interleaved with every Ansible task result. |
| Best effort: a file-sink failure warns once and changes neither what the command did nor its exit status. | The journal's philosophy (2026-11-03); logging must never break a deploy. |
| The summary boxes lose the `====` frames: one title line, then aligned key/value pairs, the title coloured on a TTY (success/failure). | The backlog's slimming item lists the boxes as a candidate; the maintainer asked for them in this batch. Exact styling is open for review. |
| `exec`/`logs` ssh passthrough is not captured; only depp's own lines are persisted. | Capturing the stream would break TTY interactivity, and the app's logs already come through `depp logs`. |

## Steps

Budget: about +90/−40 lines of non-test code. Tests and docs are separate.

### 1. The module

Files: `depp/log.py`, `tests/test_log.py`.

- [ ] `start(run_log: Path | None)`: open the file sink (0600; the `runs/`
  dir is already 0700 via `journal.run_log_path`), best effort. `None` means
  console only.
- [ ] `info(msg)`, `warn(msg)`, `error(msg)`: console (stdout, stderr) and
  file; the level word comes from the formatter, not the call site.
- [ ] `summary(title, lines)`: the beautified box, to both sinks.
- [ ] `stop()`: flush and close; a file error warns once.
- [ ] Tests: console and file output, level words, no colour off-TTY or with
  `NO_COLOR`, the summary rendering, the 0600 mode, an unwritable sink only
  warning.

### 2. Wire into main()

Files: `depp/cli.py`.

- [ ] After `journal.run_log_path`, `log.start(run_log)`; `log.stop()` before
  the journal line is written. `log_runs_to` keeps filling Ansible's side of
  the same file.
- [ ] On a non-zero exit with a run log, print where the full log is
  (`Run log: <path>`), so a failed command names its diagnosis.
- [ ] `confirm()` prompts stay raw stdin/stdout: interactive, not logged.

### 3. Replace the print() calls

Files: `depp/cli.py` (64 sites).

- [ ] Banner/progress lines ("Deploying X to Y...", "Provisioning ...") become
  one `log.info` instead of the blank/print/blank triples; the module owns the
  spacing around them.
- [ ] `print(f"Error: …", file=sys.stderr)` becomes `log.error`,
  `print(f"Warning: …", …)` becomes `log.warn`; doctor's failed-check output
  goes through the same paths.
- [ ] `print_summary` is deleted; its eleven call sites use `log.summary`
  with their content lines unchanged.

### 4. Tests

Files: `tests/test_journal.py`, `tests/test_cli_behavior.py`,
`tests/test_doctor.py`, `tests/test_log.py`.

- [ ] Run-log completeness: a playbook run's log holds depp's lines and
  Ansible's lines together, depp's first (extend `test_journal.py`).
- [ ] Update assertions that match exact console text (the deprecation
  notice, doctor's failed check, the helper error) for the formatter-owned
  prefixes; the text itself must not change.

### 5. Docs and backlog

Files: `README.md`, `UPGRADING.md`, `PLANS/backlog.md`.

- [ ] README, Journal: the run log now also holds depp's own lines; the
  console example follows the new boxes if the output changed.
- [ ] UPGRADING.md: the console and summary changes. Not breaking: no
  generated unit or vhost changes (`tests/expected/` untouched).
- [x] The Logging idea leaves the backlog; this plan takes it over.

## By hand and in CI/CD

- No new flags, config keys or environment variables; `-y`, exit statuses and
  the journal's contract are unchanged.
- CI: unchanged. The README's advice (point `XDG_STATE_HOME` into the
  workspace, keep the run logs as an artifact) already applies; the artifact
  is simply more useful now.
- By hand: `depp doctor` and a deploy of `examples/wagtail-postgres`
  (`--connection local` is enough), then inspect the newest `runs/*.log`:
  depp's banner and summary interleaved with Ansible's task log, file mode
  0600, and `NO_COLOR=1` or a pipe showing no escape codes.

## Verification

- `tox` green.
- By hand:
  - [ ] a successful deploy: the box shows without `====` frames, the run log
    holds depp's lines plus the full Ansible log;
  - [ ] a failed deploy (broken health path): the rollback narrative, the
    error and the `Run log:` hint are all in the file;
  - [ ] `depp exec`/`depp logs`: the stream is untouched, depp's own lines
    still reach the run log;
  - [ ] an unwritable state dir: only a warning, the exit status unchanged.