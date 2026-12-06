# Unified logging: depp's own lines join the run log

Status: **polishing after review** · started 2026-12-06 · branch `logging`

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
| A dedicated slim module `depp/log.py` (no new dependencies): `info`, `warn`, `error`, `summary`, a file sink, and nothing else. Not stdlib `logging`'s handler/level/dictConfig machinery. | One place defines what a depp line looks like; the summary box becomes a function of the module. Django's pattern inspired the split, its complexity does not fit. |
| `depp/journal.py` merges into `depp/log.py` (review): one module owns the console, the run log (name, rotation, depp's lines) and `journal.jsonl`; the runner reads `log.run_log()`, `log_runs_to` goes. | The run log was handled by three modules and set twice in `main()`; one owner removes the duplicated owner-only open and warning. |
| Messages stay plain; each sink formats. Console: a level word and colour on a TTY only (respecting `NO_COLOR`, like the callback). File: Ansible's line format and local clock, `… p= u= n=depp LEVEL\| msg`; a summary or a multi-line error is one record, like Ansible's. | Friendly console, diagnosable file: depp's lines and Ansible's read and sort as one log, and `grep n=depp` shows depp's own. The console keeps today's `Error: …`/`Warning: …` text; call sites drop the literal prefixes. |
| Every run that wrote a run log ends with `Run log: <path>` on stderr, whatever its exit status. | The user always learns where the whole story is; stderr keeps `depp exec … > file` clean. |
| The file sink writes to the same run log `ANSIBLE_LOG_PATH` fills. depp creates it owner-only and exclusively when the command starts — a command started in the same second as another of its kind gets `-2` — and flushes line by line, so both append chronologically; `finish` removes a file nobody wrote to. | One file per command tells the whole story: depp's narrative interleaved with every Ansible task result. Exclusive creation means two runs never share a file, and the file is owner-only even when a playbook writes to it first. |
| Best effort: a file-sink failure warns once and changes neither what the command did nor its exit status. | The journal's philosophy (2026-11-03); logging must never break a deploy. |
| The summary boxes lose the `====` frames: a title line, then aligned key/value pairs. Only a success gets a marker (`+`, on a terminal); a plan or pre-flight notice — doctor's included, as its remote checks still follow — gets none. Banners stay tight, plain lines. | The backlog's slimming item lists the boxes as a candidate; the maintainer asked for them in this batch, in the style Kamal 2 and compose use. No caller had a failure verdict, so `x` went. |
| Task lines carry `+`/`-`/`x` markers on a TTY (ok/changed, skipped/ignored, FAILED/unreachable) in the two-column left margin; the Ansible words stay. Pipes keep today's plain lines; the run log always gets the plain line (`log_only`), never markers or colour codes. | Kamal 2 and compose mark task lines; the margin keeps the status column's width, and CI output stays byte-identical to today. |
| The markers and the running-task placeholder are ASCII. | ASCII renders the same in every font and console and is always one column wide. (`✓`/`✗` are East-Asian *neutral*; `…`, `·` and `—` are the ambiguous ones that a CJK locale may draw two columns wide.) |
| `FORCE_COLOR` forces colour on both halves: depp's lines read it, and the runner passes it to Ansible as `ANSIBLE_FORCE_COLOR`. | One switch; Ansible ignores `FORCE_COLOR` on its own. |
| Ctrl-C ends the running-task line (or the prompt) with a newline, then `Error: Interrupted.` | The interrupted task stays visible; a clear could not reach a line Ansible had already written to. |
| No spinner for the slow steps: implemented in this branch (braille frames on the running-task line past ~2s) and dropped before merge. | The animation needs a timer thread plus a lock around every screen write so frames never smear into results — ~75 lines of machinery and most of the budget overrun, for a progress hint the static running-task line already gives. Left in the backlog. |
| No new dependencies; `rich` is a reference, not a requirement. | depp stays lean and installs nothing new. |
| `exec`/`logs` ssh passthrough is not captured, and the two keep no run log at all (review). | Capturing the stream would break TTY interactivity, and the app's logs already come through `depp logs`; a one-line log from every Ctrl-C of `logs -f` would push the deploys' logs out of the 100 kept. |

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

- [x] `log.start(command, started)` names the run log; `log.finish(entry)`
  closes it and writes the journal line (step 7 merged journal.py in; at
  first `log_runs_to` filled Ansible's side).
- [x] Every run that wrote a run log names it (`Run log: <path>`, on stderr);
  at first only a failed one did.
- [x] `confirm()` prompts stay raw stdin/stdout: interactive, not logged.
- [x] On `KeyboardInterrupt`, end any live line with a newline so
  "Interrupted." starts on a clean line (a clear came first; see step 7).

### 3. The callback: markers

Files: `depp/ansible_callback/depp.py`, `tests/test_callback.py`.

- [x] Status lines carry a marker in the margin on a TTY: `+ ok`,
  `+ changed`, `- skipped`, `- ignored`, `x FAILED`, `x UNREACH`; the status
  column keeps its width so names still line up. Pipes and the run log keep
  today's plain lines.
- [x] The markers are ASCII: the same in every font and console. (First
  argued from East-Asian width, which was wrong for `✓`/`✗`; see
  Decisions.)
- [x] The spinner that was built here — braille frames on the running-task
  line past ~2s, driven by a daemon thread under a lock around every screen
  write — is dropped before merge: it cost ~75 lines and most of the budget
  overrun, for a hint the static running-task line already gives. The
  running-task line and its retry suffix stay exactly as they were.

### 4. Replace the print() calls and restyle the boxes

Files: `depp/cli.py` (64 sites).

- [x] Banner/progress lines ("Deploying X to Y...", "Provisioning ...") become
  one `log.info` instead of the blank/print/blank triples; they stay tight,
  without blank lines around them (decided in review).
- [x] `print(f"Error: …", file=sys.stderr)` becomes `log.error`,
  `print(f"Warning: …", …)` becomes `log.warn`; doctor's failed-check output
  goes through the same paths.
- [x] `print_summary` is deleted; its eleven call sites use `log.summary`
  with their content lines unchanged (`+` on the success summary).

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

### 7. Polish after review

Budget: the branch's non-test code shrinks by about 60 lines; `log.py`
stays under ~170.

- [x] `journal.py` merges into `log.py`: `start(command, started)`,
  `run_log()`, `finish(entry)`; one owner-only append helper, one warning.
  The runner reads `log.run_log()`; `main()` calls `start` and `finish`.
- [x] `finish` prints `Run log: <path>` on stderr after every run that wrote
  one.
- [x] depp's run-log lines in Ansible's format and local clock; summaries
  and multi-line errors as one record.
- [x] Callback: markers in the margin, the run log gets the plain line, the
  running placeholder is ASCII.
- [x] `FORCE_COLOR` reaches Ansible as `ANSIBLE_FORCE_COLOR`.
- [x] Summaries mark only success; doctor's carries no marker; Ctrl-C ends
  the live line with a newline.
- [x] README, UPGRADING and the backlog pitfall follow; the width rationale
  is stated once and correctly.
- [x] Tests: the pipe test passes under `pytest -s`; the stale `✓` check
  goes; the screen/log split of a task line is pinned.
- [x] Run log names: created exclusively at the start, `-2` for a command
  started in the same second as another of its kind; two runs never share a
  file (found in review, already on main).
- [x] Merge review (`/code-review main...logging`): non-UTF-8 paths escaped
  in the run log; no run log for `exec`/`logs`; colour settings cleared in
  the test fixture; rotation tolerates a concurrent delete; no home directory
  only warns; a failed write still names what was written; a crash is
  journaled; doctor's captured check is never coloured. Skipped: the `-2`
  rotation order (only which same-second sibling goes first) and the blank
  line after a Ctrl-C between lines (harmless). Earlier commits keep their
  docs and tests separate; history left as is (maintainer).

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
  - [ ] a successful interactive deploy: the box shows with its `+` marker
    and without `====` frames, task lines carry margin markers, and the run
    log holds depp's lines and Ansible's in one format — no markers, no
    `\033[`; `Run log: <path>` ends the output;
  - [ ] a failed deploy (broken health path): the rollback narrative and the
    error are in the file, and the `Run log:` hint names it;
  - [ ] Ctrl-C mid-playbook: the running task's line stays, and
    `Error: Interrupted.` starts on its own line;
  - [ ] `depp exec … > out`: the stream is untouched and `out` holds no
    `Run log:` hint;
  - [ ] piped or CI output: no markers, no colour — byte-identical to
    today's plain lines;
  - [ ] an unwritable state dir: only a warning, the exit status unchanged.
