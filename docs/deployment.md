# Running Bluetooth Log Analyzer for other people

This is an operator's guide for running the web app and API on a server that more than one
person uses. Read the **limits** first. It is not a claim that the project is ready for the open
internet: the project has had no outside security review, and some things it does not provide
(section 7) have to come from the machine and the proxy around it.

For a single person on their own computer none of this is needed: `python -m src.web` listens on
`127.0.0.1` only and needs no configuration.

What is checked, and how: the behaviours in sections 3 and 5 were run against the real app, and
the systemd unit passed `systemd-analyze verify` except for the program path, which only exists on
your machine. A reverse proxy was **not** run; section 3 lists what it has to do instead of giving
a configuration that has not been tried.

## 1. Shape of a deployment

```
browser --HTTPS--> reverse proxy (you provide) --HTTP, same machine--> python -m src.web (127.0.0.1:8000)
                                                                          \--> SQLite file (one process)
```

* Keep the app on `127.0.0.1`. `--allow-remote` is **not** needed (and not recommended) when a
  proxy on the same machine forwards to it.
* Run **one** process. The rate limiter, the upload limits and the mail queue are per process, so
  several workers multiply every limit.
* TLS ends at the proxy. The app itself has no TLS.
* `127.0.0.1` is reachable by **every local user and process** on that machine, which can then go
  around the proxy's limits and path rules and use up the shared sign-in allowance. Deploy only on a
  host where you trust its local accounts, or add an operating-system rule that lets only the proxy
  connect to the port.

## 2. Settings that matter

Put them in an environment file readable only by the service account (section 6), not in the
repository. Defaults are in `docs/api-contract.md`, section 9.

| Setting | Default | For a shared server |
|---|---|---|
| `BTLA_AUTH_MODE` | `off` | `required`. Off means anyone who can reach the app sees every analysis |
| `BTLA_REGISTRATION` | `closed` | Keep `closed`. Create people with `python -m src.auth create-admin EMAIL` and the admin API |
| `BTLA_DB_PATH` | `~/.local/share/bluetooth-log-analyzer/analyses.db` | A path the service account owns, for example `/var/lib/btla/analyses.db` |
| `BTLA_ALLOWED_HOSTS` | `localhost,127.0.0.1,::1` | The public host name (section 3) |
| `BTLA_CORS_ORIGINS` | the six local development origins (`http://localhost` and `http://127.0.0.1` on ports 3000, 5173 and 8080) | Replace with only the origins you really serve the page from; an unlisted public origin is not allowed |
| `BTLA_STORE_TTL_SECONDS`, `BTLA_STORE_MAX_ITEMS` | 30 days, 1,000 (per user with accounts) | Lower them if disk is a concern |
| `BTLA_SESSION_TTL_SECONDS` | 28,800 (8 h) | Shorter for a shared computer |
| `BTLA_SMTP_*` | unset | Only if you want password-reset email (see the README) |

## 3. What the reverse proxy has to do

The app checks the `Host` header of every request. It also checks the `Origin` header of every
request that is not `GET`, `HEAD` or `OPTIONS` (`POST`, `DELETE` and `PATCH`) **when the header is
present**: browsers always send it on a cross-site write, so a hostile web page is stopped, but a
program that sends no `Origin` (such as `curl`) passes this check and is only stopped by signing in
(a `DELETE` with no `Origin` reached the handler; one with a foreign `Origin` got 403). Running the real app with a name that is not `localhost` gave:

| Proxy behaviour | Result |
|---|---|
| Passes the public `Host` (`bt.example.com`) and `BTLA_ALLOWED_HOSTS=bt.example.com` | 200 |
| Passes the public `Host` but the name is not in `BTLA_ALLOWED_HOSTS` | 403, `details.reason: host` |
| Passes the public `Host`; a write (including an admin `PATCH`) carries `Origin: https://bt.example.com` | accepted (the origin matches the host) |
| **Rewrites** `Host` to `127.0.0.1:8000`; a write carries `Origin: https://bt.example.com` | 403, `details.reason: origin` |
| Rewrites `Host`, and `BTLA_CORS_ORIGINS=https://bt.example.com` is set | accepted |

So: forward the original `Host` and list it in `BTLA_ALLOWED_HOSTS`, or, if your proxy rewrites it,
list the public origin in `BTLA_CORS_ORIGINS`. Do not use `BTLA_ALLOWED_HOSTS=*` or
`BTLA_CORS_ORIGINS=*`: they switch off the protections against DNS-rebinding and cross-site writes
(the wildcard origin also needs `BTLA_ALLOW_ANY_ORIGIN=yes`, on purpose).

Also set at the proxy:

* **Rate limiting and connection limits.** `python -m src.web` ignores `X-Forwarded-For` (anyone can
  forge it), so every client reaches the app from the proxy's address and shares one sign-in
  allowance of 10 calls a minute. Anyone can use that up and lock others out of signing in for the
  rest of the minute. Limit per client at the proxy and decide whether the shared allowance is
  acceptable for your users.
* **Request size and time.** The app refuses uploads over 5 MiB (`BTLA_MAX_UPLOAD_BYTES`), gives up
  on a silent upload after 30 s and a slow one after 300 s. The proxy's body limit must be at least a
  little above 5 MiB, and its read timeout must not be shorter than the app's, or users see the
  proxy's error page instead of the app's JSON error.
* **Security headers.** The app already sends `X-Frame-Options: DENY`, `frame-ancestors 'none'`,
  `nosniff`, `Referrer-Policy: no-referrer` and `Cache-Control: no-store` on API answers. It does
  not send HSTS: add it at the proxy once HTTPS works.
* **Do not expose** `/docs`, `/redoc` and `/openapi.json` publicly if you do not want the API listed
  (they answer 200 on the app); `/docs` loads scripts from a public CDN.

### Static files

`python -m src.web` serves only the files the page loads (the list is `PUBLIC_SITE_PATTERNS` in
`src/web/site.py`); the rest of the repository's `web/` folder (tests, notes, the component-kit demo,
the fixture generator) gets a `404`. Before this was added, all of it was served; if you ran an older
version on a shared host, assume those files were readable by anyone who could reach it. They hold no
secrets or user data, but they describe the application's internals.

If your proxy serves `web/` itself instead of passing those paths to the app, it bypasses this list:
copy only `index.html`, `css/*.css`, `js/`, `vendor/` and `mock/` to the folder it serves.

## 4. Starting it

Example systemd unit, checked with `systemd-analyze verify` (the only complaint was that the
program path does not exist on the machine it was checked on):

```ini
[Unit]
Description=Bluetooth Log Analyzer
After=network.target

[Service]
User=btla
Group=btla
WorkingDirectory=/opt/bluetooth-log-analyzer
EnvironmentFile=/etc/btla/btla.env
ExecStart=/opt/bluetooth-log-analyzer/.venv/bin/python -m src.web --host 127.0.0.1 --port 8000
Restart=on-failure
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
StateDirectory=btla
StateDirectoryMode=0700

[Install]
WantedBy=multi-user.target
```

`StateDirectory=btla` creates `/var/lib/btla` for the service account and
`StateDirectoryMode=0700` keeps it private (without it systemd makes it `0755`, and the app only
tightens a folder it created itself), so set `BTLA_DB_PATH=/var/lib/btla/analyses.db`. Create the first admin once, as the service account, with
the database path. **Options go before the subcommand** (after it they are rejected):
`sudo -u btla .venv/bin/python -m src.auth --db /var/lib/btla/analyses.db create-admin you@example.com`.
It asks for the password (add `--password-stdin` before the subcommand in a script); a password is
never taken from the command line. The same tool has `create-user`, `set-password` (also ends that
account's sessions), `list` and `adopt-old-analyses`. Running it as the service account matters: a
database created by root is not readable by the service.

## 5. Data, backups and upgrades

* **Files.** The database folder is created `0700` and the database `0600`, including the `-wal` and
  `-shm` files that appear while it runs. Analyses hold log lines; with "mask MAC addresses"
  switched off they hold real MAC addresses. The database is **not encrypted**: whoever controls the
  machine or its backups can read it.
* **Backups.** Copy the file with SQLite's online backup, not `cp`, so the copy is consistent while
  the app runs. This was run on a live database and the copy passed `integrity_check`. Write each
  backup to a **new** file under a private umask: `umask` does not change a file that already exists,
  and without it the copy came out `0644`. Run it as the service account.
  ```bash
  umask 077
  python3 -c "import sqlite3,sys; s=sqlite3.connect('/var/lib/btla/analyses.db'); d=sqlite3.connect(sys.argv[1]); s.backup(d); d.close(); s.close()" /backup/btla-$(date +%F).db
  ```
  Keep backups as protected as the database.
* **Restoring.** Stop the service. Remove the old `analyses.db-wal` and `analyses.db-shm` next to the
  database, because a leftover `-wal` from an unclean stop would be replayed onto the restored file.
  Put the backup in place **as the service account** (or `chown btla:btla` it, with mode `0600`):
  a file owned by root with mode `0600` cannot be opened by the service. Start the service.
* **A restore also rolls back accounts and sessions.** Anything that changed after the backup comes
  back: a deleted analysis, a disabled or deleted account, a changed password, and sessions that were
  signed out. Sessions last up to `BTLA_SESSION_TTL_SECONDS` (8 hours by default). After a restore,
  re-disable or delete the accounts you had removed, run `set-password` for accounts whose password
  changed (it ends their sessions), and tell people their deletions need repeating.
* **Upgrades.** Back up first. A database opened by a newer version (for example the first start with
  accounts) is changed in a way an older version cannot read, and the change is not reversible except
  by restoring the backup. Stop the old copy before starting the new one: two versions on one file is
  not supported.
* **Upgrading to schema version 3 (storage accounting).** The first start of this version adds a
  `stored_bytes` column and fills it in for every existing analysis with one statement, in one
  all-or-nothing transaction. Nothing is deleted. It rewrites each analysis row once, so the
  write-ahead log grows by about the size of the `analyses` table while it runs. Measured on a
  321 MB database: 1.3 seconds, peak log 312 MB, final file size unchanged. Have at least that much
  free disk, take a backup first, and stop every older copy of the program before starting the new
  one: a row written by an older copy has no `stored_bytes` (it reads `0`) until
  `python -m src.storage recount` repairs it. Run `python -m src.storage report` first if you want to
  see the database before upgrading: it opens the file read-only and works on version 2.
* **Command-line tools never delete analyses.** Only the running server applies retention. Before
  this was fixed, `python -m src.auth` (every command, even `list`) opened the database with the
  default 30-day retention and deleted older analyses; on a server configured for longer that removed
  analyses the server still served. If you ran it that way on an older version, analyses older than 30
  days may be missing. It now opens the database without purging, whatever its environment is.
* **Storage limits (database only).** Three limits protect the disk, each switched off by `0`:
  `BTLA_USER_QUOTA_BYTES` (default 50 MiB per user), `BTLA_STORAGE_BUDGET_BYTES` (default 2 GiB for
  all stored analyses) and `BTLA_MIN_FREE_DISK_BYTES` (default 500 MiB that must stay free where the
  database lives). A save that would pass one is refused with `507 storage_full` (`details.scope`
  `user`, `server` or `disk`); nothing is stored and nothing stored before changes. The quota and
  budget count stored text plus a fixed allowance, not the size of the upload or of the file, and they
  do not count the write-ahead log, so keep the reserve above the database's growth. Expired
  analyses are removed first, so they never count. Rows written by an older program count `0` until
  `python -m src.storage recount` is run. `python -m src.storage report` shows the sizes. These
  limits apply to the database only, not to `BTLA_STORE_DIR` or memory storage.
* **Turning accounts on for an existing database.** Analyses made before accounts existed have no
  owner, so nobody sees them in History. Give them to an account with
  `python -m src.auth --db PATH adopt-old-analyses EMAIL` (tested: `0` became `1 analyses` for the
  account), or leave them to expire with retention.
* **Disk.** Retention deletes rows, but SQLite does not shrink the file. With accounts the cap is per
  user, so total size can reach users × the cap. `python -m src.storage report` shows the sizes
  that differ: logical data, pages in use, free pages, the file, the write-ahead log and the free
  space on the volume. This release measures; it does not yet limit.

## 6. Secrets

* Credentials (`BTLA_SMTP_PASSWORD`, and anything else) go in an environment file owned by root,
  readable by the service group only (`chmod 640`, or `600` if the service runs as root), outside the
  repository and outside any backup that people can read.
* The app never prints the SMTP password, a reset code, a session token, an email address from a
  reset request or an uploaded log to its logs. It logs counts and exception class names. If you add
  your own logging at the proxy, do not log request bodies or the `Authorization` header.
* Rotate the mail password if it was ever pasted into a chat, ticket or shell history.

## 7. What this does not provide

* TLS, and any protection of the network between the proxy and the app (keep them on one machine).
* Encryption at rest, a key-management story, or an audit trail beyond the counts-only usage metrics.
* A rate limit that works across processes or machines, or that sees real client addresses behind a
  proxy. It is a basic guard, not a defence against a determined or distributed attacker.
* Cookie sessions with CSRF protection. Sessions are bearer tokens that the web page keeps in memory and in the
  tab's `sessionStorage` (gone when the tab closes); anyone who can run script on the page (a
  cross-site-scripting bug) could read them. The
  page treats all text from the API as untrusted, but this has not been independently reviewed.
* Mail delivery tested against a real provider, or addresses that are not plain ASCII.
* An outside security review or penetration test.

## 8. Before you let other people in

- [ ] `BTLA_AUTH_MODE=required` and `BTLA_REGISTRATION=closed`.
- [ ] The app listens on `127.0.0.1` and only the proxy can reach it.
- [ ] HTTPS works end to end and HTTP redirects to it.
- [ ] `BTLA_ALLOWED_HOSTS` (or `BTLA_CORS_ORIGINS`) is the public name, not `*`.
- [ ] You signed in as the admin, created a normal user, and confirmed that user cannot see the
      admin pages or the admin's history.
- [ ] An upload of 5 MiB succeeds through the proxy, one just over it gets the app's JSON error, and
      eleven sign-in attempts in a minute (with an address that has no account, so no real account is
      locked) get the "try again later" message.
- [ ] A backup was taken and a restore was tried on another machine.
- [ ] After the upgrade, `python -m src.storage report` says every row matches its recomputed value.
- [ ] The environment file and the backups are readable only by the people who should read them.
- [ ] You know who gets told when a log line is missed or wrongly classified: the detection rules come
      from real kernel and BlueZ message formats, not from captured hardware logs.
