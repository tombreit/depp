# Say "use -K" when sudo on the host needs a password (issue #10)

## Context

Without `-K`, `depp provision` fails on a host whose sudo wants a password, and only says
"The following modules failed to execute: ansible.legacy.setup". The reason is in the run
log alone, one level deeper, in `failed_modules`.

## Decisions

| Decision | Why |
| --- | --- |
| A hint after the failure, no check beforehand | No extra connection, and Ansible detects the case itself. The check stays an idea for the backlog |
| sudo answers in English: `ANSIBLE_BECOME_EXE="env LC_ALL=C sudo"` | Ansible looks for sudo's English text. The host may ignore a language sent over ssh, not one set in the command. pyinfra asks sudo with `LC_ALL=C` too |
| `C`, not `C.UTF-8` | `LANGUAGE` may still translate there |
| The hint matches two exact texts, not every line that starts with `sudo:` | `sudo: unable to resolve host …` starts the same way and has nothing to do with a password |
| Every text writes `-K, --ask-become-pass` | The long form says what the option does |

## Steps

Budget: about 15 lines in `depp/`.

- [x] Callback: show the errors in `failed_modules`, for every failed "Gathering Facts"
- [x] Runner: sudo answers in English; an operator's own `ANSIBLE_BECOME_EXE` wins
- [x] Callback: the hint. With `-v`, Ansible's own "Missing sudo password" is shown
- [x] CLI: the question before provisioning names the option, unless it was given
- [x] README: the option, and `ANSIBLE_BECOME_PASSWORD_FILE` for unattended runs (try it
  first)
- [x] UPGRADING.md: the hint, and `LC_ALL=C` for what sudo starts

## Manual and CI/CD

By hand, the hint names the option to add. A CI job gets the same lines, plain, and the
same exit status as before; nothing new prompts.

## Verification

- [x] `tox`; a test runs real Ansible with a fake `sudo` that answers in German unless
  `LC_ALL=C`
- [ ] By the maintainer, on a host whose sudo wants a password: `depp provision --check`
  shows the hint, and runs through with `-K, --ask-become-pass`
