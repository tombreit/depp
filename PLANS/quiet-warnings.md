# quiet-warnings: keep two harmless warnings out of depp's output

## Context

`depp doctor` prints two warnings between its own lines. Neither is about the
project or the host, and the operator can do nothing about either.

`-v`/`--verbose` exists already: without it depp uses its compact callback,
`-v` shows Ansible's own output, `-vv` adds `-vvv`. The two warnings bypass it,
for different reasons:

| Warning | Source | Shown in |
| --- | --- | --- |
| `Host … is using the discovered Python interpreter` | `ansible_common/doctor.yml` lacks `ansible_python_interpreter: auto_silent`; the other 8 playbooks set it | `doctor` only |
| `CryptographyDeprecationWarning: DSA is deprecated` | Python itself, on stderr, when ansible-core imports DSA from `cryptography` 51. Checked: ansible-core 2.21.7 with 51.0.1 warns, 2.21.3 with 50.0.1 does not | every playbook command |

## Decisions

- **Interpreter warning: silence it always, not behind `-v`.** It is an omission
  in one playbook. With the fix, `doctor` behaves like the other commands.
- **DSA warning: hide it by default, show it with `-v`.** `-v` promises
  Ansible's unfiltered output.
- **Filter that one message, not all warnings.** Ansible's other `[WARNING]`s
  and Python's other warnings may matter and stay visible without `-v`.
- **By message, not by category.** `PYTHONWARNINGS` cannot name a class from
  site-packages (tried: `Invalid -W option ignored: invalid module name`).
- **`setdefault`**, so an operator's own `PYTHONWARNINGS` wins, as with
  `ANSIBLE_SUDO_EXE`.
- No new option or config key. No pin on `cryptography`: that would hold back
  security updates to hide a message.

## Steps

Branch `quiet-warnings` from local `main`. One-line commit messages, no user
hosts in them.

- [ ] **Plan commit**: this plan as `PLANS/quiet-warnings.md`.
- [ ] **Doctor** (~+3 YAML, ~+8 test)
  - `depp/ansible_common/doctor.yml`: add `vars:` with
    `ansible_python_interpreter: auto_silent`, as in `ansible_deploy/restart.yml`.
  - `tests/test_playbooks.py`: parametrized over the existing `PLAYBOOKS`, every
    play sets it, so the next playbook cannot forget it.
- [ ] **Runner** (~+5 Python, ~+4 test, ~+2 README)
  - `depp/ansible_common/runner.py`, in the existing `if not verbose:` block of
    `run_ansible_playbook()`:
    `env.setdefault("PYTHONWARNINGS", "ignore:DSA is deprecated")`, with a
    comment saying where the warning comes from.
  - `tests/test_runner.py`: extend
    `test_verbosity_picks_output_and_debug_level`: set at verbosity 0, absent
    at 1 and 2.
  - `README.md`, the paragraph on `-v` below the output example: say that `-v`
    also shows this warning.
- [ ] **Merge review**: `/code-review` on `main...quiet-warnings`, `tox` green.
- [ ] **Drop the plan**; to `PLANS/backlog.md`:
  - Open: remove the filter once ansible-core no longer imports DSA.
  - Pitfall: `PYTHONWARNINGS` takes no category from site-packages.

No UPGRADING.md entry: nothing to do or to know for an existing deployment.

## By hand and in CI/CD

Same behaviour in both: no prompt, no change to the exit status. CI logs lose
the same lines. The DSA warning never reached the run log (it is Python's
stderr, not Ansible's log), and still does not.

## Not in this change

A `[WARNING]` that Ansible prints while a task runs lands on the live `...`
line, because the callback clears that line only when a task ends (from reading
`ansible_callback/depp.py`, not reproduced). Without the interpreter warning
there is no known case left. Goes to the backlog as a small finding.

## Verification

1. `tox`.
2. In a venv with `cryptography` 51, run this checkout against
   `examples/wagtail-postgres` with `XDG_STATE_HOME` in the scratchpad:
   `depp doctor --connection local` shows neither warning; with `-v` it shows
   the DSA one only.
3. By the maintainer, against the real host: `depp doctor`. Nothing between
   "Checking target capabilities..." and the task lines.
