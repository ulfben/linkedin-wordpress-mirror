# Security

## Report a vulnerability

Use [GitHub's private vulnerability reporting](https://github.com/ulfben/linkedin-wordpress-mirror/security/advisories/new).
Don't open a public issue, and don't include tokens or private addresses.

## The token

Make proves who it is with one secret, `MIRROR_TOKEN`. Someone who has it can
add posts to your queue, which the importer then saves for review in WordPress.
They can't publish anything, and can't log in to WordPress or the server.

Keep it in the settings file and in Make's connection, nowhere else. To replace
it:

1. Create a new one:

   ```sh
   python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
   ```

2. Put it in `MIRROR_TOKEN` in `/etc/linkedin-mirror/environment`, and restart
   the receiver. The old token stops working at once.

   ```sh
   sudo systemctl restart linkedin-mirror-receiver.service
   ```

3. In Make, create a connection with the new token, choose it in the HTTP
   modules of all three scenarios, and delete the old connection.

## On the server

The [installation guide](docs/deployment.md) sets this up:

- **The receiver isn't public.** It listens on `127.0.0.1`, and your web server
  passes requests on over HTTPS. Requests without the token are refused, and so
  are those over 4 MB.
- **Nothing runs as root.** Commands started with `sudo` read the settings, then
  switch to the service user before doing anything else. They refuse to run if
  they can't.
- **The services can write to very little.** The receiver can write only to the
  queue's folder, and the worker also to WordPress's uploads. Neither can change
  its own code or WordPress itself.
- **Only the worker can read `wp-config.php`.** The receiver, which takes
  requests from outside, isn't in the web server's group. Keep it that way.

| Path | Owner | Mode |
|---|---|---|
| `/opt/linkedin-mirror` | root | `755` |
| `/etc/linkedin-mirror/environment` | root, readable by the service's group | `640` |
| `/var/lib/linkedin-mirror` | the service user | `700` |
| `/var/lib/linkedin-mirror/queue.sqlite3` | the service user | `600` |

Commands you run by hand use the service user and its groups, but not the
restrictions in the systemd units.

## Content from LinkedIn

Posts, links and page titles come from outside and are not trusted:

- Text is escaped, so it can't add HTML, scripts or WordPress shortcodes.
- Images are downloaded only from LinkedIn's own servers, over HTTPS, up to
  25 MB each.
- Page titles are fetched only from public addresses, never from your internal
  network, and at most 512 KB is read. Redirects are checked in the same way.

The wording of a page title is still up to whoever owns the page. Read each
post before you publish it.
