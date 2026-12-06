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

The console should also be in good company with how established CLI tools
behave. The conventions worth copying, all of them TTY-aware:

- **Live output only on a TTY, plain append-only lines on pipes** — docker
  compose and gh degrade to plain lines when stdout is not a terminal, so CI
  logs stay clean; the callback's `_live` flag already does this.
- **Markers and level words on task lines** — Kamal 2 marks its task lines
  with `✓`/`✗` plus durations; compose prints `✔ Container … Started`. The
  Ansible words (`ok`, `changed`, `skipped`, `FAILED`) stay as the vocabulary.
- **A spinner for the slow steps, replaced by the final line when the step
  ends** — vercel and compose spin during builds/transfers and never animate
  fast steps. depp's slow steps (image build, image transfer) are single
  Ansible tasks, so a spinner would belong on the callback's existing
  running-task line, driven by elapsed time. (depp did not adopt this — the
  machinery cost more than the hint is worth; see Decisions.)
- **`NO_COLOR`/`FORCE_COLOR` respected everywhere** — as the callback already
  does via Ansible's colour settings.
- **Timestamps and plain text in files, never on the console** — rustc's
  `error:`/`warning:` words and every tool's log files agree on this split.

Python's `rich` library is the reference implementation of this whole style,
but adding a dependency for a spinner and markers would not be depp's way:
these conventions are a few dozen hand-rolled lines.

## Decisions

| Decision | Why |
| --- | --- |
| Control-node only: complete the existing `runs/<ts>-<command>.log` under `$XDG_STATE_HOME/depp/`. No `~/.depp/logs/`, no host-side copy. | The 2026-11-03 XDG decision is documented and tested; Kamal and flyctl persist no deploy log either; `history.log` stays the host's record. |
| A dedicated slim module `depp/log.py` (~70 lines, no new dependencies): `info`, `warn`, `error`, `summary`, a file sink, and nothing else. Not stdlib `logging`'s handler/level/dictConfig machinery. | One place defines what a depp line looks like; the summary box becomes a function of the module. Django's pattern inspired the split, its complexity does not fit. |
| Messages stay plain; each sink formats. Console: a level word and colour on a TTY only (respecting `NO_COLOR`, like the callback). File: UTC timestamp and level. | Friendly console, diagnosable file. The console keeps today's `Error: …`/`Warning: …` text, so scripts and tests that match it keep working; call sites drop the literal prefixes. |
| The file sink writes to the same run log `ANSIBLE_LOG_PATH` fills: the file is created owner-only at depp's first line — before the playbook subprocess appends to the same path — and flushed line by line, so both append chronologically; a command depp says nothing about leaves no empty file. | One file per command tells the whole story: depp's narrative interleaved with every Ansible task result. |
| Best effort: a file-sink failure warns once and changes neither what the command did nor its exit status. | The journal's philosophy (2026-11-03); logging must never break a deploy. |
| The summary boxes lose the `====` frames: on a terminal, a `+`/`x` marker and title line, then aligned key/value pairs; off a terminal and in the run log, a plain title. A plan or pre-flight notice gets no marker. | The backlog's slimming item lists the boxes as a candidate; the maintainer asked for them in this batch, in the style Kamal 2 and compose use. |
| Task lines carry `+`/`-`/`x` markers on a TTY (ok/changed, skipped/ignored, FAILED/unreachable); the Ansible words stay. Pipes and the run log keep today's plain words. | Kamal 2 and compose mark task lines; CI output and the log stay byte-identical to today, so nothing downstream changes. |
| The markers are ASCII: `✓`/`✗`/`·` are East-Asian width-ambiguous — a CJK locale renders them one or two columns wide and shifts the aligned status column. | Fixed-width by construction; no locale or font can break the columns. |
| No spinner for the slow steps: implemented in this branch (braille frames on the running-task line past ~2s) and dropped before merge. | The animation needs a timer thread plus a lock around every screen write so frames never smear into results — ~75 lines of machinery and most of the budget overrun, for a progress hint the static running-task line already gives. Left in the backlog. |
| No new dependencies; `rich` is a reference, not a requirement. | depp stays lean and installs nothing new. |
| `exec`/`logs` ssh passthrough is not captured; only depp's own lines are persisted. | Capturing the stream would break TTY interactivity, and the app's logs already come through `depp logs`. |

## Steps

Budget: about +140/−45 lines of non-test code; landed at +240/−113 after the
spinner came out — the docstrings that carry the conventions are most of the
overage. Tests and docs are separate.

### 1. The module

Files: `depp/log.py`, `tests/test_log.py`.

- [x] `start(run_log: Path | None)`: open the file sink (0600; the `runs/`
  dir is already 0700 via `journal.run_log_path`), best effort. `None` means
  console only.
- [x] `info(msg)`, `warn(msg)`, `error(msg)`: console (stdout, stderr) and
  file; the level word comes from the formatter, not the call site. Console
  colour on a TTY only, respecting `NO_COLOR` and `FORCE_COLOR` (`FORCE_COLOR`
  wins), like the callback does.
- [x] `summary(title, lines, ok=None)`: `ok` picks `+`/`x` and colour; a plan
  or pre-flight notice (`ok=None`) gets a plain title. The marker shows on a
  terminal only; the file copy stays plain (no markers, no colour,
  timestamped).
- [x] `stop()`: flush and close; a file error warns once.
- [x] Tests: console and file output, level words, no colour off-TTY or with
  `NO_COLOR`, the summary rendering both ways, the 0600 mode, an unwritable
  sink only warning.

### 2. Wire into main()

Files: `depp/cli.py`.

- [x] After `journal.run_log_path`, `log.start(run_log)`; `log.stop()` before
  the journal line is written. `log_runs_to` keeps filling Ansible's side of
  the same file.
- [x] On a non-zero exit with a run log, print where the full log is
  (`Run log: <path>`), so a failed command names its diagnosis.
- [x] `confirm()` prompts stay raw stdin/stdout: interactive, not logged.
- [x] On `KeyboardInterrupt`, clear any live line first so "Interrupted."
  starts on a clean line.

### 3. The callback: markers

Files: `depp/ansible_callback/depp.py`, `tests/test_callback.py`.

- [x] Status lines carry a marker on a TTY: `+ ok`, `+ changed`,
  `- skipped`, `- ignored`, `x FAILED`, `x UNREACH`; the status column keeps
  its width so names still line up. Pipes keep today's plain words.
- [x] The markers are ASCII: `✓`/`✗`/`·` are East-Asian width-ambiguous and
  would shift the columns in a CJK locale.
- [x] The spinner that was built here — braille frames on the running-task
  line past ~2s, driven by a daemon thread under a lock around every screen
  write — is dropped before merge: it cost ~75 lines and most of the budget
  overrun, for a hint the static running-task line already gives. The
  running-task line and its retry suffix stay exactly as they were.

### 4. Replace the print() calls and restyle the boxes

Files: `depp/cli.py` (64 sites).

- [x] Banner/progress lines ("Deploying X to Y...", "Provisioning ...") become
  one `log.info` instead of the blank/print/blank triples; the module owns the
  spacing around them.
- [x] `print(f"Error: …", file=sys.stderr)` becomes `log.error`,
  `print(f"Warning: …", …)` becomes `log.warn`; doctor's failed-check output
  goes through the same paths.
- [x] `print_summary` is deleted; its eleven call sites use `log.summary`
  with their content lines unchanged (`✗` on the failure summaries).

### 5. Tests

Files: `tests/test_journal.py`, `tests/test_cli_behavior.py`,
`tests/test_doctor.py`, `tests/test_log.py`, `tests/test_callback.py`.

- [x] Run-log completeness: a playbook run's log holds depp's lines and
  Ansible's lines together, depp's first, plain and timestamped (extend
  `test_journal.py`).
- [x] A non-TTY run is byte-identical to today's plain output — the real
  Ansible tests pin it; the marker tests drive the callback in-process
  against a fake terminal.
- [x] Update assertions that match exact console text (the deprecation
  notice, doctor's failed check, the helper error) for the formatter-owned
  prefixes; the text itself must not change.

### 6. Docs and backlog

Files: `README.md`, `UPGRADING.md`, `PLANS/backlog.md`.

- [x] README, Journal: the run log now also holds depp's own lines; the
  console example follows the new output (markers, boxes).
- [x] README, output section: one sentence on the conventions — live output
  and colour on a TTY only, plain lines on pipes, `NO_COLOR` honoured.
- [x] UPGRADING.md: the console and summary changes. Not breaking: no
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
  - [ ] a successful deploy: the box shows with its `+` marker and without
    `====` frames, the run log holds depp's lines plus the full Ansible log;
  - [ ] a failed deploy (broken health path): the rollback narrative, the
    `x` box, the error and the `Run log:` hint are all in the file;
  - [ ] Ctrl-C mid-playbook: the live line clears and "Interrupted." starts
    on a clean line;
  - [ ] `depp exec`/`depp logs`: the stream is untouched, depp's own lines
    still reach the run log;
  - [ ] piped or CI output: no markers, no colour — byte-identical to
    today's plain lines;
  - [ ] an unwritable state dir: only a warning, the exit status unchanged.
