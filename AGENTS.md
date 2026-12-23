# For AI assistants

If you are helping someone set up or use this tool, follow the pages in
[`docs/`](docs) in this order: [installation](docs/deployment.md),
[Make](docs/make.md), [daily use](docs/usage.md). If something fails, go to
[troubleshooting](docs/troubleshooting.md). If you are changing the code, read
[CONTRIBUTING.md](CONTRIBUTING.md) and the [roadmap](docs/roadmap.md).

## Before you start

Ask for the site's folder, the web server's group, the LinkedIn page's number,
and which WordPress user should be the author. Look on the server for what you
can find yourself, and confirm it. Don't guess.

## Rules

- **Never show the token.** Don't print `/etc/linkedin-mirror/environment` or
  `MIRROR_TOKEN`, and don't ask for the token in the chat. To change another
  setting, edit only that line. The person copies the token to Make themselves.
- **Leave these to the person:** signing in to LinkedIn and Make, choosing
  between **All** and **From now on**, and reviewing and publishing posts.
- **Ask before you** change the web server's configuration or any file
  permissions, run `fetch` or `retry --all`, or remove anything. A missing post
  may have been deleted on purpose.
- **Don't work around a permission error** by opening files to everyone or
  running the services as root. Troubleshooting has the right fix.
- **Don't edit the queue database.** Use the commands.

## Check each step

- After the settings: every line from `sudo linkedin-wordpress-mirror doctor`
  starts with `ok`.
- After the web server: `/linkedin-mirror/status` answers `401` from outside.
- Before any schedule is turned on: a test with five posts has worked, and the
  person has looked at the result in WordPress.

`doctor` only reads, so you can run it at any time. `status`, `report` and
`reconcile` change no posts, but they upgrade the queue if it is from an older
version. After an update, make sure there is a backup first.
