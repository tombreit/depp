# Provision reloads Apache once mod_md has the first certificate

Status: **reviewed, dropping** · merge review 2026-12-11 · started 2026-12-11 · branch `cert-reload`

## Context

`depp provision` writes the vhost with its `<MDomainSet>`, and Apache reloads
at the end of the play. mod_md then requests the certificate in the
background and stores it in its **staging** area. Apache uses it only after
the **next reload**, and nothing triggers that reload. Until then, `:443`
serves mod_md's self-signed fallback certificate and answers 503 (depp's
maintenance page), and `:80` redirects there. Debian's daily logrotate
reload (`/etc/logrotate.d/apache2`) ends this eventually, up to a day later.

Facts checked against the httpd 2.4.x source (modules/md):

- mod_md never reloads Apache itself. Its renewal runs in a watchdog thread
  of a child process, which sends no signal to the parent.
- The store is `/etc/apache2/md` on Debian 13 (`MDStoreDir` is unset). On
  a live Debian 13 host, each `domains/<fqdn>/` that serves a certificate
  holds `job.json`, `md.json`, `privkey.pem` and `pubcert.pem`.
- A finished certificate sits in `staging/<fqdn>/`. At the next reload
  mod_md checks the staged set (`acme_preload`: a key and a chain for each
  key spec), moves it to `domains/<fqdn>/`, and serves it from there. If
  that check fails, mod_md discards the staged set and has to request the
  certificate again (`AH10069`).
- With the default key spec, the chain is `pubcert.pem`. It is the last
  certificate file mod_md saves to `staging/`.
- mod_md writes `pubcert.pem` **in place** (`md_chain_fsave`: `fopen "w"`),
  not through a temp file and rename. The file can exist for a moment while
  still empty.
- `domains/<fqdn>/` exists **before** any certificate: mod_md writes
  `md.json` there at startup and stores `fallback-pubcert.pem` there. Only
  the exact file name `domains/<fqdn>/pubcert.pem` means "serving a real
  certificate".
- Renewals do not need this change. mod_md renews when a third of the
  certificate's lifetime is left (30 days for Let's Encrypt), and the daily
  logrotate reload activates the new certificate long before the old one
  expires.

Intended outcome: the first `depp provision` of a host ends with Apache
serving the real certificate. If the certificate cannot arrive yet (DNS not
pointed, port 80 blocked, a CA error), provision says so instead of leaving
a silent 503. A host stuck in this state today recovers with one
`depp provision`.

## Decisions

| Decision | Why |
| --- | --- |
| Check mod_md's **store**, not its log: `domains/<fqdn>/pubcert.pem` means served, `staging/<fqdn>/pubcert.pem` means waiting for a reload. | A file check answers the question directly. Grepping `error.log` for `AH10059` matches stale lines, misses lines that log rotation moved away, and reports `changed` on re-runs. |
| Look **before** the reload whether `domains` or `staging` already holds a certificate, and reload unless `domains` does (review: was "if `staging` does"). Then flush the handlers. | The reload activates a certificate waiting in `staging/` (a host stuck today, or a first run whose certificate arrived after the wait gave up), and it makes mod_md start a failed request over at once: at a reload mod_md purges the staging area of a job with errors, its `job.json` and backoff included (`AH10064`). Without the early look, a re-run that also changes the config would activate the staged certificate in its first reload and then wait in vain. |
| The vhost pins `MDPrivateKeys RSA 2048`, mod_md's default, in its `<MDomainSet>` (review) | A host-wide `MDPrivateKeys` renames the files (`pubcert.<spec>.pem`): an EC-only key would make every provision wait in vain, and two keys would let the wait match the RSA chain while the other is still being fetched, so the reload fails mod_md's check and the staged set is discarded and requested again. A value in `<MDomainSet>` applies to that domain only. |
| Store path: the notice names it and README says depp expects mod_md's default store; no detection (review) | A host with its own `MDStoreDir` is unlikely; there every provision waits the two minutes and says so. Detecting it would cost a task that waits for `md.json` after the reload. |
| Wait up to **120 s** for `staging/<fqdn>/pubcert.pem`, but only when neither file existed before the reload. When it appears, notify `Reload Apache` again (handlers run again at the end of the play). | Only a new managed domain requests a certificate; a re-run that changes `vhost.conf` has nothing to wait for. Let's Encrypt usually issues a certificate within 30 s. |
| The wait matches `-----END CERTIFICATE-----` in the file (`wait_for` with `search_regex`), not just its existence. | mod_md writes the chain in place, and a reload that saw an empty file would make mod_md discard the staged set. The reload follows the match by seconds, while the write itself takes far less. |
| A timeout prints a notice and exits 0. | Provisioning a new host before pointing DNS at it is a valid order of steps, and the host is fully provisioned. mod_md keeps retrying. The notice names the likely causes, says that mod_md's errors are in `/var/log/apache2/error.log`, and gives the fix: run `depp provision` again (the early look then activates the certificate). |
| The store path is a play var, `md_store_dir: /etc/apache2/md`. | It is named once. If the path is wrong, the result is visible: a first run times out with the notice. |
| `--check` skips the wait. | In check mode the handler did not really reload. |
| Rejected: grepping `AH10059` in `error.log` | See the first row. |
| Rejected: `MDMessageCmd` plus a systemd path unit that reloads Apache on every `renewed` | Four host files and a trigger that `www-data` can write, for renewals that the daily reload already covers. |
| Rejected: reloading from `deploy` | `deploy` runs without `become`. |

## Steps

Budget: about +35 lines in `provision.yml`, +15 in tests, +15 in docs.
Landed at +56 in `provision.yml` (about 20 of them comments on mod_md's
behaviour), +29 in tests, +17 in docs.

### 0. Plan

- [x] `git switch -c cert-reload main`, then commit this file as
  `PLANS/cert-reload.md`.

### 1. Activate the first certificate (one commit: playbook, test, README, UPGRADING)

`depp/ansible_provisioning/provision.yml`, a new section "Certificate"
between "Remove the vhost snippet the project no longer ships" and the
summary:

- [x] A play var `md_store_dir: /etc/apache2/md`, with a comment: mod_md's
  default store on Debian.
- [x] `ansible.builtin.stat` in a loop over `[domains, staging]` on
  `{{ md_store_dir }}/{{ item }}/{{ inventory_hostname }}/pubcert.pem`:
  - `register: md_certificate`;
  - `changed_when: item == 'staging' and md_certificate.stat.exists`;
  - `notify: Reload Apache`.
- [x] `ansible.builtin.meta: flush_handlers`, commented: mod_md requests the
  certificate only after Apache has read the new vhost.
- [x] `ansible.builtin.wait_for` on the staging `pubcert.pem`:
  - `search_regex: "-----END CERTIFICATE-----"`, `timeout: 120`;
  - `failed_when: false`, and `changed_when` only when it matched
    (`match_groups`, which `wait_for` returns only on a match);
  - `notify: Reload Apache`;
  - `when`: not check mode, and neither `stat` found a file.
- [x] An `ansible.builtin.debug` notice when that wait ran and found nothing.
  For example: "No certificate for example.com yet; mod_md keeps trying.
  Check that example.com resolves to this host and that port 80 is
  reachable; mod_md's errors are in /var/log/apache2/error.log. Run
  `depp provision` again once DNS is in place."

Test, in `tests/test_playbooks.py`:

- [x] The store `stat` comes before a `flush_handlers`, and the wait comes
  after it and notifies `Reload Apache`. A wait before the reload would time
  out on every first provision.

Docs:

- [x] README, `depp provision`: a step 6, "Waits up to two minutes for the
  site's first certificate and reloads Apache so it serves it". Add a short
  paragraph:
  - the site answers 503 with a self-signed certificate until then;
  - the notice on a timeout, and that re-running provision activates a
    certificate that arrived later;
  - renewals are activated by Debian's daily logrotate reload.
- [x] UPGRADING.md, under "Worth knowing": the first provision now waits
  for the certificate. A host whose site still answers 503 since its first
  provision: run `depp provision` once.

### 2. Merge review and drop the plan

- [x] Run `/code-review` on `main...cert-reload` and fix what it finds on
  the branch. `tox` must be green.
- [ ] Move to `PLANS/backlog.md`:
  - the decisions above, with the rejected log grep and `MDMessageCmd`
    designs and their why;
  - pitfalls:
    - mod_md writes `pubcert.pem` in place;
    - `domains/<fqdn>/` exists before any certificate;
    - a staged set that fails the check at a reload is discarded;
  - the real-host check below, under "Test on a real host".
- [ ] The last commit deletes `PLANS/cert-reload.md`.
- [ ] Stop and give the maintainer the merge command:
  `git switch main && git merge --ff-only cert-reload`.

### Merge review (2026-12-11)

`/code-review` (xhigh) found three issues, all fixed on the branch:

- [x] **A re-run after DNS was fixed waited in vain.** Nothing changed, so
  nothing reloaded, and mod_md was in its error backoff. Fix: reload
  whenever `domains/` has no certificate; a reload makes mod_md start a
  failed request over (`AH10064`, checked in `mod_md_drive.c`).
- [x] **A host-wide `MDPrivateKeys` renames `pubcert.pem`.** Fix (the
  maintainer's choice): pin `MDPrivateKeys RSA 2048` in depp's
  `<MDomainSet>`; expected render, test and UPGRADING note updated.
- [x] **A custom `MDStoreDir` makes every provision wait.** Fix (the
  maintainer's choice): the notice names the store it looked in, README
  says depp expects mod_md's default store.


## Manual and CI/CD notes

- Provision is invoked the same way: no prompts, `-y` works, and the exit
  status is unchanged.
- A first provision whose certificate cannot arrive takes two minutes
  longer.

## Verification

1. **`tox`**: pytest (including the new order test), ruff, ansible-lint, on
   each supported Python.
2. **Store path and file name**: confirmed on a live Debian 13 host
   (`/etc/apache2/md/domains/<fqdn>/pubcert.pem`).
3. **Real host** (disposable Debian 13 with public DNS, Let's Encrypt
   staging):
   - **First run:** `depp provision -y` ends with the wait `changed` and a
     second reload. `curl -skv https://<fqdn>/ 2>&1 | grep issuer` shows the
     staging CA instead of mod_md's fallback. `error.log` has no `AH10069`.
   - **Re-run:** `depp provision -y` reports both `stat`s `ok` and skips the
     wait, with no reload.
   - **A host stuck since an earlier provision:** re-running provision (with
     and without a changed `vhost.conf`) serves the staged certificate
     without waiting.
   - **DNS not pointed:** with a fqdn that does not resolve to the host,
     provision exits 0 after about two minutes and shows the notice.
4. **`--check`** on a fresh host skips the wait.

Also confirm on a host that is still waiting (a first provision whose
certificate has not been activated): the certificate sits in
`staging/<fqdn>/pubcert.pem`, and the files in `domains/<fqdn>/` do not
include `pubcert.pem`.
