# Configuration

The settings are in `/etc/linkedin-mirror/environment`, one `NAME=value` per
line. After a change, restart the receiver:

```sh
sudo systemctl restart linkedin-mirror-receiver.service
```

The worker reads them each time it runs.

| Setting | Default | What it is |
|---|---|---|
| `LINKEDIN_ORGANIZATION_URN` | Required | The organisation to import from: `urn:li:organization:<number>` |
| `MIRROR_TOKEN` | Required | The secret that Make sends with every request, at least 32 characters |
| `MIRROR_STATE_DIR` | Required | The folder for the queue |
| `WORDPRESS_PATH` | Required | The folder WordPress is installed in |
| `WORDPRESS_AUTHOR_ID` | Required | The ID of the WordPress user who becomes the author |
| `WORDPRESS_CATEGORY_ID` | `0` | The category for imported posts. `0` sets none |
| `WORDPRESS_TAG_ID` | `0` | The tag for imported posts. `0` sets none |
| `OMIT_TRAILING_PERSON_TAGS` | `true` | Leave out tagged people listed at the end of a post. `false` keeps them |
| `MIRROR_USER` | `linkedin-mirror` | The user that commands started with `sudo` run as |
| `MIRROR_GROUPS` | None | Extra groups for those commands, separated by commas. Use the group that can read `wp-config.php` |
| `WP_CLI` | `wp` | The path to WP-CLI |
| `WP_CLI_CACHE_DIR` | WP-CLI's own | Where WP-CLI keeps its cache. The service user must be able to write there |

Put quotes around a value that starts or ends with a space. Lines that start
with `#` are comments. Nothing in the file is run or expanded.

A setting that is already in the environment wins over the file. To use another
file, add `--config <path>` to a command.

The file must be owned by root and writable only by root. Otherwise commands
started with `sudo` refuse to read it.

## The queue

`queue.sqlite3` in `MIRROR_STATE_DIR` records which posts have been imported, so
include it in your backups. If it is lost, the importer still recognises posts
that are in WordPress, but not posts you have deleted.
