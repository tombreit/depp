# apache-config: one file per vhost, one ProxyPass

## Context

An administrator who opens `sites-available/<fqdn>.conf` must find every setting of that site. Today
the project's part is in a second file, `/etc/apache2/depp/<fqdn>.vhost.conf`. This hid the cause of
the AH01146 warnings: one `ProxyPass /` in each file, for the same app. The split also needs rules in
README, checks in depp and extra tasks in the playbook. All of that gets simpler.

The result on the host, shortened:

```apache
# Managed by depp, rewritten by every `depp provision`: change the project's vhost.snippet.conf instead.
Define DEPP_BACKEND http://127.0.0.1:8100
Define DEPP_PROXY_PARAMS "max=15 acquire=100"
…
<VirtualHost *:443>
    … depp's settings, one short comment each …

    # --- from the project's vhost.snippet.conf ---
    Header always set Strict-Transport-Security "max-age=31536000"
    Define DEPP_PROXY_PARAMS "max=5 acquire=200"
    # --- end of the project's vhost.snippet.conf ---

    # Last, as Apache takes the first ProxyPass that matches
    ProxyPass / ${DEPP_BACKEND}/ ${DEPP_PROXY_PARAMS}
</VirtualHost>
```

## Decisions

| Decision | Why |
| --- | --- |
| The project's `vhost.conf` is written into the vhost, between two marker comments | One canonical file, linked from `sites-enabled` as usual. Apache's errors name that file, line and directive; depp adds nothing |
| That file is renamed to `vhost.snippet.conf`, and a `vhost.conf` stops every command with an error that names the new name | The old name reads like a whole vhost. Ignored, its lines, such as access rules, would vanish from the site without a word |
| Only depp writes `ProxyPass /`. The project sets its parameters with `Define DEPP_PROXY_PARAMS "…"` | No warning, as there is only one line. Tried with Apache 2.4.72 inside a `<VirtualHost>`: the project's values apply, a wrong one is an error |
| A `ProxyPass /` in `vhost.conf` becomes an error that names the `Define` | Otherwise the old trap stays: no `max` in it means no limit for the site. Other paths, such as `/ws`, stay allowed |
| Two variables stay: `DEPP_BACKEND` and `DEPP_PROXY_PARAMS`. Any other `DEPP_…` in `vhost.conf` is an error | Nobody uses `DEPP_FQDN`, `DEPP_APP`, `DEPP_USER`, `DEPP_LOOPBACK_PORT`. Apache itself only warns about an unknown variable and loads the config |
| `provision` finds a site's user by the account's comment, `Deployment user for <fqdn>` | depp sets it since the first release. One lookup replaces reading the vhost and the special case for 0.0.1 |
| Defaults: `LogLevel warn` instead of `info`, and `DeflateAlterETag NoChange`. No HSTS | Every project at hand sets both. The second only `<IfModule mod_deflate.c>`: without that module it is a syntax error |
| One short comment per setting, the same in the template and on the host | 53 of 121 lines are comments today. A reviewer reads what the administrator reads; longer reasons are in the docstrings of the template's tests |
| depp's own `ProxyPass /` uses `DEPP_BACKEND`, and `provision` finds a port used twice by the `Define` or by the `ProxyPass` | The port is in the file once, and the variable has a visible use. Vhosts of 0.0.1 have no `Define` |
| `provision` removes the second file after the config test, and its directory once it is empty | Until then the old vhost includes the file, and so do the vhosts of sites not provisioned again yet |

## Steps

All in one commit, with the tests, README and UPGRADING.md.

- [x] **Plan** as `PLANS/apache-config.md`.
- [x] **One file** (about +15/−40). `provision.yml`: write the text of `vhost.conf`, passed by the CLI, into the
  template, drop the directory, the copy and its backup; the task that deletes the second file stays
  and now always runs, after the config test, so that a put-back vhost still finds it.
  `apache-vhost.conf.j2`: markers instead of `Include`. `cli.py`: `apache_snippet_path()` goes.
- [x] **One ProxyPass** (about +15/−5). Template; `depp/vhost.py`: refuse `ProxyPass /`, and let
  `unlimited_proxy_passes()` also check the `Define`. README, "Limits" and "Customizing the Apache
  vhost": the rule "first one wins" goes.
- [x] **The site's user** (about +15/−45). `provision.yml`: one `getent`, two refusals. README: "Changing
  the deployment user" loses a step, "Removing an app" finds the user by the comment.
- [x] **Fewer variables** (about +10/−15). Template, and the check in `depp/vhost.py`.
- [x] **Defaults** (about +4/−1).
- [x] **DEPP_BACKEND in depp's own ProxyPass** (about +5/−5), with the search for a port used twice.
- [x] **Short comments** (template only, no directive changes).
- [x] **The new name** (about +15/−5 in `depp/layout.py`, else only names). `vhost.conf` becomes
  `vhost.snippet.conf`, the variable `vhost_snippet`.
- [x] **Merge review**: `/code-review`, `/simplify`, and `/security-review`, as provisioning changes;
  `tox` green.
- [ ] **Drop the plan, tidy the commits.** To the backlog: WebSockets through depp's own `ProxyPass`,
  removing the clean-up task for the second file later, and the checks on a real host.

## By hand and in CI/CD

No new command or option. Everything applies with the next `depp provision`; `depp deploy` never
touches the vhost. The new errors come before anything runs on the host, also in `depp doctor`,
with exit status 1.

## For existing projects (UPGRADING.md)

```apache
# before
ProxyPass "/" "${DEPP_BACKEND}/" max=5 acquire=200 ttl=4
# after
Define DEPP_PROXY_PARAMS "max=5 acquire=200 ttl=4"
```

`LogLevel warn` and `DeflateAlterETag NoChange` can go; HSTS stays there. Then
`git mv depp/vhost.conf depp/vhost.snippet.conf`. Both after installing the new depp, not before: an
older one ignores the `Define`, and does not find the file under its new name.

## Verification

1. `tox`, with `tests/expected/apache-vhost.legacy.conf` updated, and
   new tests: the project's text arrives unchanged, also with `{{` in it; the search for a used port
   finds a rendered vhost; a second user for the same site is refused.
2. In a Debian 13 container with the real Apache: `apachectl configtest` for a site without
   `vhost.conf`, with one, and with a broken one. No AH01146; the previous file is back after the
   broken one, also when that previous one still includes the second file.
3. By you, on a real host: `depp provision` for one site. `/etc/apache2/depp/<fqdn>.vhost.conf` is
   gone, `sites-available/<fqdn>.conf` shows everything, and the log has no new AH01146.
