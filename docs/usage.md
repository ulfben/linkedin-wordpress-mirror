# Daily use

Imported posts wait under **Posts → Pending** in WordPress. Look them over and
publish them. They keep their original dates, also when you publish many at
once.

Don't change them to **Draft** first: WordPress gives a draft today's date when
you publish it with bulk edit.

The importer never changes a post it has finished. Edits made later on LinkedIn
are not copied.

## Commands

Run these on the server:

| Command | What it does |
|---|---|
| `sudo linkedin-wordpress-mirror report` | Counts every post seen: imported, waiting, failed, rejected or skipped, and why |
| `sudo linkedin-wordpress-mirror status` | Shows what each waiting, failed or blocked post is waiting for |
| `sudo linkedin-wordpress-mirror retry <urn>` | Tries a failed or blocked post again. `retry --all` tries all of them |
| `sudo linkedin-wordpress-mirror fetch <urn>` | Asks for one post from LinkedIn, again or for the first time |
| `sudo linkedin-wordpress-mirror reconcile` | Lists differences between the queue and WordPress, without changing anything |
| `sudo linkedin-wordpress-mirror doctor` | Checks the settings, permissions and WordPress |

`report` and `reconcile` also take `--json`. `status` always prints JSON.

A `<urn>` is LinkedIn's name for a post, such as `urn:li:share:1234567890` or
`urn:li:ugcPost:1234567890`. The commands above print it, and it is in the
"Originally posted on LinkedIn" link at the end of each import. The `activity`
number in LinkedIn's own addresses is a different one and doesn't work here.

## Get one post again

Use `fetch` for a post that was skipped or rejected, or whose import you have
deleted:

1. Run `sudo linkedin-wordpress-mirror fetch <urn>`.
2. Click **Run once** in Make's fetch scenario.

The post comes back under **Posts → Pending** and reuses images that are still
in the Media Library. `fetch` refuses a post that is still in WordPress.

## Reshares

LinkedIn only sends your organisation's own text for a reshare, not the shared
post or its images.

- **200 characters or more of your own text:** imported. The title starts with
  `Reshare:` and the first line is a note to the editor. Remove both before you
  publish.
- **Less than that:** skipped. `report` lists them, and `fetch` imports one
  anyway.

Tagged people at the end of the text don't count towards the 200.

## When an import fails

The importer tries again after 1, 2, 4 and 8 minutes, then marks the post
`failed`. If LinkedIn says three times that an image is unavailable, the post
becomes `blocked`. Neither stops other posts.

`status` shows the reason. Fix the cause and run `retry`.
[Troubleshooting](troubleshooting.md) covers the common ones.
