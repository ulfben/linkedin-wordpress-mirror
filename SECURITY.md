# Security

## The bridge token

The receiver protects `/status`, `/prepare` and `/images` with one bearer
token, `MIRROR_TOKEN`. Every request must send:

```http
Authorization: Bearer <token>
```

The receiver compares the header with the configured value in constant time.
A missing or wrong header gets `401 Unauthorized`. The token is the only
authentication: there are no user accounts and no separate rate limiting.

Use a random token of at least 32 characters. The receiver refuses to start
with a shorter one. Keep it in `/etc/linkedin-mirror/environment`, owned by
root and readable by the service user's group (mode `640`), and do not put it
in the repository, a screenshot or a shared Make blueprint.

### Rotate the token

1. Generate a new token:

   ```sh
   python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
   ```

2. Replace `MIRROR_TOKEN` in `/etc/linkedin-mirror/environment`.
3. Restart the receiver:

   ```sh
   sudo systemctl restart linkedin-mirror-receiver.service
   ```

4. In Make, create a connection with the new token, choose it in the HTTP
   modules of all three scenarios, and delete the old connection.

The old token stops working as soon as the receiver restarts. Until Make is
updated, its requests get `401 Unauthorized`.

## Loopback and TLS

Run Gunicorn on `127.0.0.1:8765` and expose it through the site's TLS reverse
proxy under a dedicated path. Do not bind the receiver to a public address.
The proxy must forward the `Authorization` header.

The receiver accepts only JSON POST bodies, rejects bodies larger than 4 MiB,
and returns `404` for authenticated requests to unknown endpoints. A valid
token can queue posts and image URLs and can make the worker create WordPress
posts in Pending Review. It cannot publish them.

## File permissions

- `/opt/linkedin-mirror`: owned by root and mode `755`. The service user can
  read and execute the checkout and its virtual environment but cannot change
  them. Build the virtual environment as root, and run `git pull` and `pip`
  as root when updating.
- `/etc/linkedin-mirror/environment`: owned by root, group-readable by the
  service user, mode `640`. A command started as root refuses it if anyone
  else owns it or group or others can write to it.
- `MIRROR_STATE_DIR`: mode `700`, owned by the service user. `queue.sqlite3`
  is mode `600`.
- The receiver unit sets `UMask=0077`. The worker sets `UMask=0027` so media
  files it creates are readable by the web server; the state directory's
  `700` mode keeps the queue private.

Both systemd units run the processes as an unprivileged user with
`NoNewPrivileges=true`, `PrivateTmp=true`, `ProtectSystem=strict`,
`ProtectHome=true`, `ProtectKernelTunables=true`,
`ProtectKernelModules=true`, `ProtectControlGroups=true`,
`RestrictSUIDSGID=true`, `LockPersonality=true`,
`RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6` and
`SystemCallArchitectures=native`. `ProtectSystem=strict` makes the whole
filesystem read-only except the directories listed in `ReadWritePaths`. The
receiver may write only the state directory. The worker may write the state
directory and `wp-content/uploads`; WordPress core and the application
checkout stay read-only. The worker sets `WP_CLI_CACHE_DIR` under the state
directory because its root-owned home is not writable.

The worker is the only service that receives the web server's group, through
`SupplementaryGroups=www-data` in its unit. The receiver unit deliberately has no
`SupplementaryGroups=`, so the internet-facing process cannot read a
`wp-config.php` that only that group can read. A command run by hand gets the
same group through `MIRROR_GROUPS=www-data`.

The state directory holds `queue.sqlite3`, which contains the LinkedIn source
URN, post metadata, image download URLs, WordPress IDs and any stored error
class. Imported jobs discard their payload and image rows and clear signed
download URLs, but the queue still records which posts were imported.

The queue creates the state directory with mode `700` and `queue.sqlite3`
with mode `600`, whatever the umask. Check both after changing the service
user or moving the directory.

The worker account needs to read the WordPress installation, run WP-CLI and
write `wp-content/uploads`. Give it only the access WordPress needs; do not
run the receiver or worker as root. The one exception is the installed
`linkedin-wordpress-mirror` command: it may be started with `sudo`, but it
drops root before it does any work. The receiver needs only the state
directory and its loopback socket.

The receiver and worker can share one account. A separate receiver account is
optional and only worth it when the receiver is exposed beyond loopback: it
costs two accounts, a shared group on the state directory, and a token both
can read, and the queue's `700` directory and `600` database would have to be
relaxed before the two accounts could share them.

## What runs as root

`sudo linkedin-wordpress-mirror` starts as root only long enough to read the
settings file and prove that its owner and mode are safe. It then resolves
`MIRROR_USER` and `MIRROR_GROUPS`, sets the supplementary groups, the group
and the user, and checks that the real, effective and saved user IDs all
changed. An unknown user or group, or any user or group ID `0`, stops the
command while it is still safe to do so; there is no option to keep running
as root.

Only then does the command open the queue, run WP-CLI or create a file. The
environment is replaced by the settings plus `HOME`, `USER`, `LOGNAME` and a
fixed `PATH`, the working directory becomes `/`, and the worker's `0027`
umask is set. `serve` and `work` use the same path when started with `sudo`;
the normal units start them as the service user already.

A command run by hand is **not** inside the systemd unit's sandbox. It has
the service user's own permissions and groups, but not `ProtectSystem`,
`ProtectHome`, `PrivateTmp`, the unit's `ReadWritePaths` or the rest of the
unit hardening. Use the units for routine work; use the command for checks,
`fetch`, `reconcile`, `retry`, `status` and `report`.

## Content from LinkedIn is untrusted

Post text, links, image alt text and fetched page titles are data from
another service. The importer does not execute remote HTML or JavaScript.
It escapes text for HTML, writes square brackets in text and link labels as
HTML entities so they cannot become WordPress shortcodes, resolves links,
builds WordPress blocks and imports images as media files. Treat every
imported post as untrusted until you have reviewed it.

One current limit matters:

- A page title comes from a remote page. It is escaped when rendered, but the
  page itself is controlled by whoever owns the link.

Images are fetched only from HTTPS hosts under `*.licdn.com` or
`*.licdn-ei.com`, on port 443, with redirects checked, and with a 25 MiB
limit. Page-title fetches use only globally routable addresses, refusing 6to4,
Teredo and NAT64 transitions, and stop at
512 KiB; redirects are followed as separate requests, and each target is
checked the same way. Short-link resolution follows only LinkedIn's
short-link and safety redirects.

## Report a vulnerability

Use GitHub's private vulnerability reporting on the repository:

<https://github.com/ulfben/linkedin-wordpress-mirror/security/advisories/new>

Do not open a public issue for a security problem. Do not include tokens,
private URLs or other secrets in a report.
