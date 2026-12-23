# Configuration

The receiver and worker read their settings from the environment. The
receiver uses `LINKEDIN_ORGANIZATION_URN`, `MIRROR_TOKEN` and
`MIRROR_STATE_DIR`; the worker uses `LINKEDIN_ORGANIZATION_URN`,
`MIRROR_STATE_DIR`, `WORDPRESS_PATH`, `WORDPRESS_AUTHOR_ID`,
`WORDPRESS_CATEGORY_ID`, `WORDPRESS_TAG_ID`, `WP_CLI` and
`OMIT_TRAILING_PERSON_TAGS`. In the service setup they all come from
`/etc/linkedin-mirror/environment`.

Commands run from the installed `linkedin-wordpress-mirror` command read the
same file, or the one named with `--config PATH`. A value already present in
the environment wins over the file, so the systemd units keep working exactly
as before, even when only root can read the file, and a command can run with
no file at all. The WSGI application
that Gunicorn imports, `create_app()`, only reads the environment.

| Variable | Required | Default | What it does |
|---|---|---|---|
| `LINKEDIN_ORGANIZATION_URN` | Yes | None | The organisation whose posts are imported, in the form `urn:li:organization:<number>`. The receiver refuses to start if the value does not match that form. |
| `MIRROR_TOKEN` | Yes | None | The bearer token that Make must send to `/prepare`, `/images` and `/status`. The receiver refuses to start if it is shorter than 32 characters. Generate it with `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`. |
| `MIRROR_STATE_DIR` | Yes | None | The directory for the queue, the worker lock and temporary image downloads. See [State directory](#state-directory). |
| `WORDPRESS_PATH` | Yes | None | The WordPress installation root. WP-CLI receives it as `--path`. |
| `WORDPRESS_AUTHOR_ID` | Yes | None | The numeric ID of an existing WordPress user who becomes the author of each imported post. |
| `WORDPRESS_CATEGORY_ID` | No | `0` | A numeric category ID for imported posts. `0` leaves the category unset. A non-zero value must be an existing category. |
| `WORDPRESS_TAG_ID` | No | `0` | A numeric tag ID for imported posts. `0` leaves the tag unset. A non-zero value must be an existing tag. |
| `WP_CLI` | No | `wp` | The WP-CLI executable. Set an absolute path if the service user's `PATH` does not contain `wp`. |
| `OMIT_TRAILING_PERSON_TAGS` | No | `true` | When true, a standalone final paragraph that contains only person mentions is omitted. Only the value `false` (case does not matter) keeps those paragraphs. Any other value is treated as true. |
| `MIRROR_USER` | No | `linkedin-mirror` | The service account a command run with `sudo` becomes before it does any work. An unknown user, or one with user ID `0`, is refused. |
| `MIRROR_GROUPS` | No | none | Extra groups for a command run with `sudo`, separated by commas. Use the group that can read `wp-config.php`, such as `www-data`. An unknown group, or one with group ID `0`, is refused. |

All values are read when the receiver or worker starts. After changing the
environment file, restart the receiver and let the next worker run pick up
the change.

### Settings file

The file keeps the format systemd's `EnvironmentFile=` accepts:

- one `KEY=value` per line, with optional spaces around `=`;
- blank lines and lines starting with `#` or `;`;
- single or double quotes around a value with spaces.

Nothing in the file is executed or expanded, so `$HOME` stays the
literal text `$HOME`, and a value cannot run a command. If a line cannot be
read, the command names its line number and stops without printing the line:
the file may contain the bridge token.

Precedence is: the caller's environment, then the settings file, then the
defaults in the table. When a command starts as root, it refuses a settings
file that is not a regular file owned by root, or that group or others can
write to. The example file's mode `640` is safe because only the owner can
write it.

`sudo linkedin-wordpress-mirror` reads the root-owned file, then becomes
`MIRROR_USER` with its own groups plus `MIRROR_GROUPS` before it opens the
queue, runs WP-CLI or creates a file. See [Security](../SECURITY.md) for what
that means for the service and for a command run by hand.

### Time limits

Link resolution gets 30 seconds per post, and each request inside it at most
5 seconds. The DNS lookup counts against the same deadline, so a slow
resolver cannot stretch it. Image downloads get 60 seconds in total, with at
most 20 seconds per request and redirects counted in the total. When a link
budget runs out, the remaining links keep their shortened URLs and the worker
logs one warning; a slow page never fails the import.

## State directory

`MIRROR_STATE_DIR` contains:

- `queue.sqlite3` — the `jobs`, `images`, `seen_posts` and `requests` tables. A job is `pending`,
  `ready`, `processing`, `imported`, `failed` or `blocked`. Imported jobs keep their
  LinkedIn URN and WordPress post ID; their stored payload and image rows are
  removed, and signed download URLs are cleared. A failed job keeps its
  attempt count and a readable error, and is not picked up again until it is
  retried. `requests` holds the posts an operator asked for with
  `sudo linkedin-wordpress-mirror fetch`, until a Make fetch scenario answers.
- `worker.lock` — an exclusive Linux `flock` that stops two workers importing
  at the same time.
- Temporary directories for image downloads. They are removed after an
  import finishes and can remain after a killed process.

The queue creates the directory with mode `700` and `queue.sqlite3` with
mode `600`, whatever umask it inherits. Keep the directory owned by the
service user. Use `UMask=0077` in the receiver unit so other files stay
private. The worker uses `UMask=0027`, because the media files it creates
under `wp-content/uploads` must be readable by the web server; the state
directory's `700` mode keeps its files private in either case. Do not share
the directory between users or services.

The `status` command and the authenticated `/status` endpoint return the job
counts under `counts`; explain every waiting job under `pending`, with its
state, attempts, last error, next retry time in ISO 8601 UTC (or `null`) and
the image URNs it is waiting for; and list every failed or blocked job with
its URN, attempt count and error under `failed` and `blocked`. Posts LinkedIn
rejected are under `rejected`, with their URN, the reason and how many times
they were seen. Posts that stopped being eligible for the mirror — because
they changed author or are no longer public — are recorded in the same table
as `skipped`, with a reason, so a later report can account for them. Reshares
with under 200 characters of their own text are recorded there as skipped too;
longer reshares are imported. Open `fetch` requests are under `requests`, each
with its URN and the time it was requested in ISO 8601 UTC.
`sudo linkedin-wordpress-mirror report` counts every post the mirror has seen
by what became of it, groups the rejected and skipped reasons, and lists
skipped reshares; add `--json` for machine-readable output.

`report` only knows skipped posts seen since `skipped` was first recorded
(schema version 4). Posts skipped before that are missing from its total.

### Reshares

A reshare is imported when the organisation's own text has at least 200
characters, counting what a reader sees after resolving LinkedIn markup and
leaving out trailing paragraphs that only tag people (whatever
`OMIT_TRAILING_PERSON_TAGS` says). Shorter reshares are recorded as skipped
and do not create a WordPress post. An imported reshare is saved like any
other import, but its title starts with `Reshare: ` and its first block is a
note to remove that prefix before publishing. LinkedIn sends the
organisation's own text but not the shared post's text or images, so those
are not imported. `report` lists skipped reshares newest first, with the
command to import one; use `sudo linkedin-wordpress-mirror fetch <urn>` to
request a skipped reshare regardless of its length.

To put a failed or blocked job back in the queue:

```sh
sudo linkedin-wordpress-mirror retry urn:li:share:1234567890
sudo linkedin-wordpress-mirror retry --all
```

Retrying resets the attempt and image-unavailable counters and clears the error.

To fetch one post again, including a post LinkedIn rejected earlier or an
imported post that was deleted or moved to the trash, use `fetch`. In the
example deployment the command reads the worker settings and adopts the
worker's groups:

```sh
sudo linkedin-wordpress-mirror fetch urn:li:share:1234567890
```

`fetch` only records the request. The next run of the Make fetch scenario
asks LinkedIn for it and supplies its image URLs. The command accepts the
same `urn:li:share:` and `urn:li:ugcPost:` URNs as the queue. It refuses a
post that is already queued or imported and visible in WordPress, and names
`retry` for a failed or blocked job. If WordPress cannot be asked whether an
imported post still exists, it refuses rather than guessing.

To compare the queue with WordPress without changing either side:

```sh
sudo linkedin-wordpress-mirror reconcile
sudo linkedin-wordpress-mirror reconcile --json
```

It lists imported posts that are missing from WordPress or in its trash,
imported posts whose WordPress ID now belongs to another `_linkedin_mirror_source`,
and finished imports in WordPress that the queue does not know. Each group
names the URNs, their WordPress IDs and what to do next. `fetch` brings a
missing or trashed import back as a new Pending Review post. Reconcile never
applies a change: an editor may have deleted an imported post on purpose.

Back up `queue.sqlite3` if you want to keep the record of imported posts.
Deleting the state directory makes the importer forget which posts and
attachments it has already created; it can then find existing posts again by
their source metadata or slug, but the queue history is lost.

## Upgrading the queue

The queue applies schema changes as ordered migrations when it is first
opened after an upgrade. Each migration runs in its own transaction. If one
fails, the queue stays at the previous version and its jobs and images are
unchanged. A database that is already at the current version is opened
without any schema change.

Stop the receiver and the worker timer before upgrading. Copy the state
directory, or at least `queue.sqlite3`, to a safe place so you can roll back.
The first process to open the queue after the upgrade applies the migrations;
the other process then finds the new version and does nothing.

Version 5 adds the `requests` table and changes nothing else. Copy the queue
before upgrading. Older code refuses a version 5 queue, so going back to an
older version needs the backed-up queue as well as the older program.
