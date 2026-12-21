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
with a shorter one. Keep it in `/etc/linkedin-mirror/environment` with mode
`600`, and do not put it in the repository, a screenshot or a shared Make
blueprint.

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

4. Update the `Authorization` header in both HTTP modules of both Make
   scenarios.

The old token stops working as soon as the receiver restarts. Until Make is
updated, its requests get `401 Unauthorized`.

## Loopback and TLS

Run Gunicorn on `127.0.0.1:8765` and expose it through the site's TLS reverse
proxy under a dedicated path. Do not bind the receiver to a public address.
The proxy must forward the `Authorization` header.

The receiver accepts only JSON POST bodies, rejects bodies larger than 4 MiB,
and returns `404` for authenticated requests to unknown endpoints. A valid
token can queue posts and image URLs and can make the worker create WordPress
drafts. It cannot publish them.

## File permissions

- `/etc/linkedin-mirror/environment`: mode `600`, readable by the service
  user and root.
- `MIRROR_STATE_DIR`: mode `700`, owned by the service user.
- The receiver unit sets `UMask=0077`. The worker sets `UMask=0027` so media
  files it creates are readable by the web server; the state directory's
  `700` mode keeps the queue private.

The state directory holds `queue.sqlite3`, which contains the LinkedIn source
URN, post metadata, image download URLs, WordPress IDs and any stored error
class. Imported jobs discard their payload and image rows and clear signed
download URLs, but the queue still records which posts were imported.

The code creates the state directory if it is missing, but it does not set
the directory or database permissions. Create them yourself and check them
after changing the service or its umask.

The service user needs to read the WordPress installation, run WP-CLI and
write `wp-content/uploads`. Give it only the access WordPress needs; do not
run the receiver or worker as root.

## Content from LinkedIn is untrusted

Post text, links, image alt text and fetched page titles are data from
another service. The importer does not execute remote HTML or JavaScript.
It escapes text for HTML, resolves links, builds WordPress blocks and imports
images as media files. Treat every imported draft as untrusted until you have
reviewed it.

Two current limits matter:

- WordPress shortcode syntax in post text is not stripped. A post containing
  square-bracket shortcode syntax can be interpreted by WordPress when the
  draft is rendered or published. Review drafts before publishing, and do
  not publish imported content unreviewed.
- A page title comes from a remote page. It is escaped when rendered, but the
  page itself is controlled by whoever owns the link.

Images are fetched only from HTTPS hosts under `*.licdn.com` or
`*.licdn-ei.com`, on port 443, with redirects checked, and with a 25 MiB
limit. Page-title fetches use only globally routable addresses and stop at
512 KiB; redirects are followed as separate requests, and each target is
checked the same way. Short-link resolution follows only LinkedIn's
short-link and safety redirects.

## Report a vulnerability

Use GitHub's private vulnerability reporting on the repository:

<https://github.com/ulfben/linkedin-wordpress-mirror/security/advisories/new>

Do not open a public issue for a security problem. Do not include tokens,
private URLs or other secrets in a report.
