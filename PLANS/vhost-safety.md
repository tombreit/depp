# Vhost safety: a rejected Apache config is rolled back

Status: **implemented; merge review open** · started 2026-12-05 · branch `vhost-safety`

## Context

`provision` writes three things under `/etc/apache2`: the project's snippet
(`depp/<fqdn>.vhost.conf`), the vhost (`sites-available/<fqdn>.conf`) and the
`sites-enabled` link. Apache sees them only on reload, and the reload handler
runs `apachectl configtest` first. When Apache rejects the new config, the
run fails and Apache keeps serving the old config, but the rejected files
stay on disk. The next restart (a reboot, an unattended upgrade) then fails
for **every site on the host**.

On a re-provision the failure usually comes earlier than the handler.
`community.general.apache2_module` runs `apache2ctl -M`, which parses the
whole config, so a broken snippet fails the "Ensure required Apache modules"
task. Handlers never run, and the files stay where they are.

## Decisions

| Decision | Why |
| --- | --- |
| Back up, write, test, put back on failure: a `block` with `backup: true` on the snippet and the vhost, `apachectl configtest` as its last task, and a `rescue` that restores the backups, removes files this run created, and fails with Apache's message. "Created" comes from a `stat` before the block (merge review): `backup: true` copies only when the content changes, so "changed without a backup" also means a mode change. | This is certbot's Apache plugin pattern: it saves a checkpoint, edits, runs configtest and reverts. Ansible's `validate:` cannot do it: it tests one file alone, and a vhost is only valid inside the whole config. |
| The block covers snippet, vhost and site link. Modules are enabled before it with `a2enmod` + `creates:`, not `community.general.apache2_module`. | `apache2_module` runs `apache2ctl -M`, which parses the whole live config. After the files it failed first on a broken snippet (nine lines, Apache's message cut) and would deadlock a template that needs a new module; before them it stopped a provision that would fix a broken host. `a2enmod` parses nothing, and enables dependencies (ssl: `socache_shmcb`) and `.conf` files, so manual links are no option either. |
| Modules stay enabled after a rollback. | Every depp host enables the same ones, and an enabled module does not break a config. |
| The stale-snippet removal moves after the block. | Done first, a rollback would restore an old vhost that includes a file that is gone. |
| `configtest` runs on every provision, inside the block. The two "Validate … before" handlers and the unused `Restart Apache` handler go. | One test, at the point where a failure can still be rolled back. `systemctl reload` runs `apachectl graceful`, which refuses a broken config on its own. |
| The backups are removed after a passing test, or after they are put back; the restore is `no_log`. | The vhost backup holds the ACME EAB credential (0640, root). Not in `always` (merge review): a failed restore must leave the last good copy on the host. |
| A failure caused by another site on the host still fails the run. | This is today's behaviour too. Apache's message names the file, and putting back depp's own previous files is harmless. |

## Steps

Budget: provision.yml about +35/−15, tests about +20. No generated-file
change, so `tests/expected/` stays as it is. Landed: provision.yml 336 → 379
lines (+43 net, of which ~12 comment lines), test +24. After the merge
review fixes: 393 lines (+57 net, ~20 of them comments), test +26.

- [x] `provision.yml`:
  - [x] wrap snippet, vhost and site link in a block (modules moved before
    it, see Decisions), adding
    `backup: true` and `register` to the snippet and the vhost, and
    `register` to the link;
  - [x] add `apachectl configtest` as the block's last task;
  - [x] in `rescue`: copy each `backup_file` back with `remote_src`; remove
    each dest that changed and has no backup; fail with "Apache rejected
    the new config: <its error>. The previous config is back in place;
    Apache was not reloaded.";
  - [x] in `always`: remove the backup files;
  - [x] move the stale-snippet removal after the block;
  - [x] drop the validate handlers and `Restart Apache`.
- [x] Test in `tests/test_playbooks.py`: the tasks that write under
  `/etc/apache2` sit in a block that has a rescue; the snippet and the vhost
  use `backup: true`; the block's last task is `apachectl configtest`.
- [x] README "provision": a rejected config is put back on disk too, so the
  next restart still works. Same in the `vhost.conf` section ("checked by
  `apachectl configtest` … before the reload").
- [x] UPGRADING.md, Unreleased, Worth knowing: provision rolls the Apache
  files back when Apache rejects them, and runs configtest on every run.
- [x] Backlog: remove "Vhost safety" from Ideas (this commit).

## By hand and in CI/CD

Nothing new to pass. A rejected config exits non-zero. Apache's error (file
and line) and the rollback note are in the log. `--check` cannot run
configtest, as before.

## Verification

- `tox`.
- By hand, in a disposable Debian 13 container (podman, root inside, apache2
  and python3 installed), running `provision.yml` from the Apache section
  with `--start-at-task` and the podman connection:
  - [x] first run, valid snippet: files written, configtest passes, no `…~`
    left;
  - [x] re-run with a broken snippet: Apache's error names the snippet line,
    and the snippet and vhost are byte-identical to before;
    `apachectl configtest` passes;
  - [x] first run with a broken snippet: vhost, snippet and link are gone
    again;
  - [x] re-run without a snippet: the stale snippet is removed after the
    test passes;
  - [x] unchanged re-run: 0 changed, no reload;
  - [x] a host left broken by an older depp heals on the next provision;
  - [x] merge review: snippet and vhost with a drifted mode (0644) plus a
    broken other site: configtest names the other site, depp's files keep
    their content and are not deleted.

## Leftovers for the backlog (when this plan is dropped)

- Pitfall: `community.general.apache2_module` runs `apache2ctl -M`, which
  parses the whole live config. It fails on any broken site, and on a vhost
  that needs a module not enabled yet, so it must run before depp writes the
  vhost.
