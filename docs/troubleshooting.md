# Troubleshooting

Start with the service logs and the queue counts:

```sh
sudo journalctl -u linkedin-mirror-receiver.service
sudo journalctl -u linkedin-mirror-worker.service
curl --fail --silent --show-error \
  -H "Authorization: Bearer $MIRROR_TOKEN" \
  https://example.org/linkedin-mirror/status
```

`/status` returns the job counts under `counts`: `pending`, `ready`,
`processing`, `imported`, `failed` and `blocked`. Every job still waiting is
under `pending`, one entry per job with its URN, current `state`, attempt
count, last `error`, next `retry_at` (ISO 8601 in UTC, or `null`) and
`waiting_images`, the image URNs whose signed URLs are still missing. A
text-only job keeps the state `ready` while it waits for a retry time, so
read `retry_at` to see why it has not been claimed. It also lists each failed
or blocked job, with its URN, attempt count and error, under `failed` and
`blocked`. Posts LinkedIn rejected are under `rejected`, each with its URN,
the reason and how many times it was seen. A routine batch does not record a
post LinkedIn reports as deleted (status 404); a 404 for a post you asked for
with `fetch` is recorded there so you can see that it is gone.
`sudo linkedin-wordpress-mirror status` prints the same response locally.

To see how complete the archive is rather than what is waiting right now, run
`sudo linkedin-wordpress-mirror report`. It counts every post the mirror has seen
— imported, waiting, failed, blocked, rejected or skipped — and lists the
rejection and skip reasons with their counts. Add `--json` for
machine-readable output. A routine 404 is not counted: nothing says the post
still exists. A requested post that LinkedIn reports as missing is counted,
because you asked and the outcome matters.

## The bridge returns 401 Unauthorized

The receiver rejected the `Authorization` header. Check that every
HTTP module in Make uses the receiver connection, and that the connection's
key is exactly `Bearer <token>`, with the same token as `MIRROR_TOKEN` in
`/etc/linkedin-mirror/environment`, sent in a header named `Authorization`.

After changing the token, restart the receiver, create a connection with the
new token in Make and choose it in the HTTP modules of all three scenarios. The old token gets `401 Unauthorized` immediately.
If the reverse proxy does not forward the header, add
`proxy_set_header Authorization $http_authorization;` to its location block.

A token shorter than 32 characters stops the receiver at startup with
`MIRROR_TOKEN must be a random secret of at least 32 characters`; check the
receiver log.

## The bridge returns 400

A `400 Bad Request` means the request envelope itself could not be read:
`Missing requested LinkedIn post IDs` when the `requested_ids` wrapper is
absent, `Expected a LinkedIn batch posts response with results` when the
module sent something other than a batch response, or `Expected LinkedIn
status and error maps` when `statuses` or `errors` is not an object. Check
that `Get full posts` sends the requested IDs and the LinkedIn response to
`/prepare` unchanged. `/images` has a matching
`Expected a LinkedIn batch images response with results` message.

Problems with individual posts do not fail the request. `/prepare` returns
`200` and queues every valid post; a post LinkedIn cannot return, returns
under a different key, or whose metadata cannot be parsed appears in
`rejected` as `{"id": "<urn>", "reason": "<short reason>"}`. A post LinkedIn
reports as `404` also appears in `not_found`. The next run asks for it again.
The response still contains `accepted`, `duplicates`, `skipped`,
`image_batches` and `post_batches`, so existing Make mappings keep working.

## The bridge returns 503 or 500

A `503 Service Unavailable` with `The queue is busy. Try again.` means the
queue database is locked, usually because a worker or another request holds
it for a moment. Let the scenario retry. If it keeps happening, check that
only one worker runs and that the state disk is healthy.

A `500 Internal Server Error` means the request reached the receiver but
something else failed. The receiver log has the traceback; the response does
not include it. Check the log for the operation named in it.

## A job stays pending or ready

A `pending` job is waiting for an image URL, or for the worker to retry it.
`ready` means all image URLs are present and the worker has not claimed the
job yet.

- Run the recovery scenario to refresh expired image URLs; a job whose URLs
  have expired becomes `pending` again.
- Check the timer: `systemctl status linkedin-mirror-worker.timer`. Run one
  worker pass with `sudo systemctl start linkedin-mirror-worker.service`.
- `/status` shows each waiting job under `pending`: `waiting_images` lists
  the images whose URLs are still missing, and `retry_at` says when the
  worker may try the job again.
- Check the worker log for `Import of <urn> failed: <operation>: <Exception>:
  <message>`. The same text is stored in `jobs.error`; signed URLs and bearer
  tokens are redacted.
- A failed job returns to the queue and is retried after 1, 2, 4 and 8
  minutes. After five failed attempts it moves to `failed` and stops being
  claimed. `/status` lists it with its URN and error. Retry it after fixing
  the cause:

  ```sh
  sudo linkedin-wordpress-mirror retry urn:li:share:1234567890
  sudo linkedin-wordpress-mirror retry --all
  ```

  A job left in `processing` after a crashed worker returns to `pending` on
  the next worker start. A stored post that is no longer an original public
  post from the configured organisation (it became a reshare, lost its
  author or is no longer public) fails immediately instead of being retried.

If the worker exits at once, check `worker.lock` in the state directory and
whether another worker still holds it. Do not delete the lock file while a
worker is running.

## `doctor` reports FAIL

`sudo linkedin-wordpress-mirror doctor` prints one `ok` or `FAIL` line per check
and exits non-zero if any check fails. It only reads; running it does not
create or change the queue. The check names are stable:

- **organization URN** — set `LINKEDIN_ORGANIZATION_URN` to a value such as
  `urn:li:organization:123456`.
- **receiver token** — set `MIRROR_TOKEN` to a random secret of at least 32
  characters. The receiver uses the same minimum.
- **state directory** — `MIRROR_STATE_DIR` must exist, be writable and
  executable by the service user, and have mode `0700`. `doctor` never
  creates it. Create it as described in
  [Deployment](deployment.md#create-the-service-user-and-directories).
- **queue database** — if `queue.sqlite3` exists, it must be readable by the
  service user, have mode `0600`, and not come from a newer version of the
  program. An older schema is reported as `ok`; the next start upgrades it.
  A missing database is also `ok`; the first batch creates it.
- **WP-CLI** — `WP_CLI` (or `wp` on `PATH`) must run `wp --info`. Check the
  path and that the service user may execute it.
- **WordPress** — `WORDPRESS_PATH` must be a directory, and `wp --path=...`
  `core is-installed` must succeed. The same line also checks that
  `WORDPRESS_AUTHOR_ID` is a positive number naming an existing user, that a
  non-zero `WORDPRESS_CATEGORY_ID` or `WORDPRESS_TAG_ID` names an existing
  term, and that `wp-content/uploads` is writable. A category or tag ID of
  zero is skipped.

Run it with `sudo`, so it reads the same settings as the service and adopts
the worker's groups from `MIRROR_GROUPS`:

```sh
sudo linkedin-wordpress-mirror doctor
```

A `Permission denied` on `wp-config.php` while `ls -l` shows that the web
server's group can read it usually means `MIRROR_GROUPS` does not name that
group, or the command was started as the service user instead of with
`sudo`. Set `MIRROR_GROUPS` to the worker unit's `SupplementaryGroups=`.
Check the directories above the file with
`namei -l /var/www/example/public_html/wp-config.php`; a missing execute bit
on a directory causes the same message. Do not loosen the file permission to
make a command started with the wrong groups pass.

## Link titles are missing

Each shortened link gets five seconds to resolve, and all links in one post
share a 30 second budget. When the budget runs out, the remaining links keep
their shortened URLs, so the post still imports. The worker log records
`Link resolution reached its 30 second budget; remaining links keep their
shortened URLs`. A slow or unreachable destination causes this; the post's
text and links are otherwise complete.

## WP-CLI is not found or fails

The worker records a WordPress failure as `WordPressError` in the log and in
`jobs.error`. The adapter stores the operation and the first line of WP-CLI's
stderr; run the same operation by hand as the service user for the full
output. The adapter reads the result only after a marker line at the end of
WP-CLI's output, so a notice printed before it does not break the import.

```sh
sudo linkedin-wordpress-mirror doctor
```

Check `WP_CLI`, `WORDPRESS_PATH` and `WORDPRESS_AUTHOR_ID` in the environment
file. The author ID must be an existing WordPress user. If a variable is
missing, the receiver or worker stops with `Set <NAME>` in its log.

## Permission errors

The service user must own the state directory and write the WordPress media
directory. The application checkout is root-owned and read-only to the
service user. `doctor`, run with `sudo`, checks all of it with the worker's
groups:

```sh
ls -ld /opt/linkedin-mirror /var/lib/linkedin-mirror /etc/linkedin-mirror
ls -l /etc/linkedin-mirror/environment
ls -l /var/lib/linkedin-mirror/queue.sqlite3
sudo linkedin-wordpress-mirror doctor
```

The application directory should be root-owned, mode `755`. The state
directory should be mode `700`; the environment file should be owned by root,
group-readable by the service user, mode `640`. The receiver unit should set
`UMask=0077`, and the worker unit should set `UMask=0027` so the web server
can read imported media. If root created files in the state directory, change
their owner to the service user. An `unable to open database file` message in
the receiver or worker log usually means the service user cannot write
`queue.sqlite3` or its directory.

If `doctor` reports that WordPress is not working, check that
`MIRROR_GROUPS` names the worker unit's `SupplementaryGroups=` and that
`namei -l /var/www/example/public_html/wp-config.php` shows an execute bit on
every directory above it. A command run by hand is not inside the unit's
sandbox, but it does use the same user and groups.

## An image never arrives

A post stays `pending` while an image row has no `url` and no
`attachment_id`. Run the recovery scenario and check the acquisition's
`Supply image download URLs` response for `unavailable_images`.

The receiver accepts only image URLs that are HTTPS, on port 443, on a
`*.licdn.com` or `*.licdn-ei.com` host, and not already expired. LinkedIn
must return the image with `status: AVAILABLE` and a `downloadUrl`. Images
larger than 25 MiB are rejected. A `429`, a `5xx`, or a missing status means
LinkedIn's image service is having a temporary problem: the job records the
error and waits out the normal retry backoff, and the failed answer does not
count against the image. If LinkedIn reports a permanent status (such as
`403`, `404` or `410`) on three separate runs, the job moves to `blocked`
and stops asking for it. `/status` lists it under `blocked` with the image
URN and LinkedIn's status. After the image becomes available, retry the job:

```sh
sudo linkedin-wordpress-mirror retry urn:li:share:1234567890
```

The retry resets the image counter and asks for a fresh download URL.

## A duplicate post or attachment appears

The importer looks up an existing post by its LinkedIn URN, its slug and the
attribution at the end of its text. If several posts match, WordPress
reports `Multiple WordPress posts match this LinkedIn source`. The worker records the
operation and error text, but run the lookup by hand to see the full message.
The job stays pending until it becomes `failed` or is retried.

Inspect the imported posts and their `_linkedin_mirror_source` metadata, keep
one copy, and remove or merge the others deliberately. Media titles are derived
from the post URN, image URN and position, so a retry normally finds its own
attachment. A crash inside WordPress can still leave an unreferenced file in
the Media Library; remove that file after checking that no imported post uses
it.
