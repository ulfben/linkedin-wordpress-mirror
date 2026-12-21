# Deployment

The following configuration is a starting point for integration testing. Use a dedicated test installation or keep imports as drafts.

## 1. Prepare the host

Install Python 3.11 or later, the `python3-venv` package, a production WSGI
server such as Gunicorn, and WP-CLI. The service account must be able to run
WP-CLI against the target WordPress site and write its media directory. The
site must have a valid TLS endpoint.

The examples use `linkedin-mirror` as the service user and these paths:

- `/opt/linkedin-mirror` — the checkout and virtual environment.
- `/var/lib/linkedin-mirror` — the state directory.
- `/etc/linkedin-mirror/environment` — the environment file.

Replace them if you use different names.

### Create the service user and directories

Run these commands as root. They create a system user with no login shell,
the checkout directory and the private state directory:

```sh
sudo useradd --system --user-group --home-dir /opt/linkedin-mirror \
  --shell /usr/sbin/nologin linkedin-mirror
sudo install -d -m 750 -o linkedin-mirror -g linkedin-mirror \
  /opt/linkedin-mirror
sudo install -d -m 700 -o linkedin-mirror -g linkedin-mirror \
  /var/lib/linkedin-mirror
sudo install -d -m 750 -o root -g linkedin-mirror /etc/linkedin-mirror
```

Give the service user access to the WordPress installation. It must be able
to read the site, run WP-CLI against it and write `wp-content/uploads`. The
exact group and permissions depend on the site. For a dedicated test
installation owned by `www-data`:

```sh
sudo usermod -aG www-data linkedin-mirror
sudo chgrp -R www-data /var/www/example/public_html/wp-content/uploads
sudo chmod -R g+rwX /var/www/example/public_html/wp-content/uploads
sudo find /var/www/example/public_html/wp-content/uploads \
  -type d -exec chmod g+s {} +
sudo -u linkedin-mirror -H test -w \
  /var/www/example/public_html/wp-content/uploads
```

Adjust the path and group to match the site. Do not run WordPress as root.

### Install the application

Run these commands as root. They clone the repository and install it, with
Gunicorn, into a virtual environment owned by the service user:

```sh
sudo -u linkedin-mirror -H git clone \
  https://github.com/ulfben/linkedin-wordpress-mirror.git \
  /opt/linkedin-mirror
sudo -u linkedin-mirror -H python3 -m venv /opt/linkedin-mirror/.venv
sudo -u linkedin-mirror -H /opt/linkedin-mirror/.venv/bin/pip install \
  --editable /opt/linkedin-mirror gunicorn
```

An editable install means that a later `git pull` in the checkout takes
effect when the services restart.

### Create the environment file

Create the file as root, then edit it as the service user:

```sh
sudo install -m 600 -o linkedin-mirror -g linkedin-mirror /dev/null \
  /etc/linkedin-mirror/environment
sudo -u linkedin-mirror -H sh -c \
  '${EDITOR:-vi} /etc/linkedin-mirror/environment'
```

Use a randomly generated bridge token of at least 32 characters:

```sh
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

```ini
LINKEDIN_ORGANIZATION_URN=urn:li:organization:123456
MIRROR_TOKEN=REPLACE_WITH_RANDOM_SECRET
MIRROR_STATE_DIR=/var/lib/linkedin-mirror
WORDPRESS_PATH=/var/www/example/public_html
WORDPRESS_AUTHOR_ID=1
WORDPRESS_CATEGORY_ID=0
WORDPRESS_TAG_ID=0
WP_CLI=/usr/local/bin/wp
OMIT_TRAILING_PERSON_TAGS=true
```

Replace every site-specific value. A category or tag ID of zero leaves the corresponding taxonomy to the site's defaults. The author ID must be an existing WordPress user. `OMIT_TRAILING_PERSON_TAGS=false` preserves standalone person tag lists.

See [Configuration](configuration.md) for every environment variable and for
what lives in the state directory.

Check that the service user can reach WordPress before starting the
services. Replace the path to WP-CLI if `WP_CLI` points somewhere else:

```sh
sudo -u linkedin-mirror -H /usr/local/bin/wp \
  --path=/var/www/example/public_html core is-installed
```

## 2. Run the receiver and worker as services

Create three systemd units. Run these commands as root.

`/etc/systemd/system/linkedin-mirror-receiver.service`:

```ini
[Unit]
Description=LinkedIn WordPress Mirror receiver
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=linkedin-mirror
Group=linkedin-mirror
WorkingDirectory=/opt/linkedin-mirror
EnvironmentFile=/etc/linkedin-mirror/environment
UMask=0077
ExecStart=/opt/linkedin-mirror/.venv/bin/gunicorn --bind 127.0.0.1:8765 --workers 1 --threads 2 'linkedin_mirror.__main__:create_app()'
Restart=on-failure
RestartSec=5s

[Install]
WantedBy=multi-user.target
```

`/etc/systemd/system/linkedin-mirror-worker.service`:

```ini
[Unit]
Description=LinkedIn WordPress Mirror worker
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=linkedin-mirror
Group=linkedin-mirror
WorkingDirectory=/opt/linkedin-mirror
EnvironmentFile=/etc/linkedin-mirror/environment
UMask=0027
ExecStart=/opt/linkedin-mirror/.venv/bin/linkedin-wordpress-mirror work
```

`/etc/systemd/system/linkedin-mirror-worker.timer`:

```ini
[Unit]
Description=Run the LinkedIn WordPress Mirror worker every minute

[Timer]
OnBootSec=1min
OnUnitActiveSec=1min
AccuracySec=5s
Unit=linkedin-mirror-worker.service

[Install]
WantedBy=timers.target
```

The receiver unit sets `UMask=0077`. The worker sets `UMask=0027` so the
files it creates under `wp-content/uploads` are readable by the web server;
the state directory's `700` mode keeps the queue private.

Enable and start the receiver and the timer:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now linkedin-mirror-receiver.service
sudo systemctl enable --now linkedin-mirror-worker.timer
```

The receiver binds the WSGI application to localhost only. Use the existing
site's TLS reverse proxy to expose only this authenticated bridge under a
dedicated path. Example Nginx location:

```nginx
location /linkedin-mirror/ {
    client_max_body_size 4m;
    proxy_pass http://127.0.0.1:8765/;
    proxy_set_header Host $host;
    proxy_set_header Authorization $http_authorization;
}
```

Every request requires the bridge token. The receiver rejects non-JSON,
oversized and unauthenticated requests. Images are downloaded separately from
HTTPS LinkedIn CDN addresses, and redirects are checked before fetching.
Downloads are limited to 25 MiB per image. The worker performs the WordPress
operations locally, using WP-CLI under the service account.

The worker takes an exclusive Linux file lock to prevent overlapping runs,
retries jobs whose metadata is still available, and leaves pending jobs
available for the recovery scenario. If WP-CLI fails, inspect the service
logs and the `jobs.error` field in the SQLite database. The worker records
attachments before creating a draft and looks up existing WordPress objects
on retry.

Check the services with:

```sh
sudo systemctl status linkedin-mirror-receiver.service
sudo systemctl status linkedin-mirror-worker.timer
sudo journalctl -u linkedin-mirror-receiver.service
sudo journalctl -u linkedin-mirror-worker.service
```

For a local development receiver without Gunicorn, use `python -m linkedin_mirror serve`. The built-in receiver binds to loopback and is intended for development. `python -m linkedin_mirror status` shows job counts. The authenticated `/status` endpoint returns the same counts.

### Update the application

Pause the worker timer and let an active worker finish before stopping the
receiver. Replace the application checkout with the tested version, preserve
the environment and state directory, and restart both services. Check
`/status` and the worker's next timer run before resuming imports.

```sh
sudo systemctl stop linkedin-mirror-worker.timer
sudo systemctl status linkedin-mirror-worker.service
sudo systemctl stop linkedin-mirror-receiver.service
sudo -u linkedin-mirror -H git -C /opt/linkedin-mirror pull --ff-only
sudo -u linkedin-mirror -H /opt/linkedin-mirror/.venv/bin/pip install \
  --editable /opt/linkedin-mirror gunicorn
sudo systemctl start linkedin-mirror-receiver.service
sudo systemctl start linkedin-mirror-worker.timer
```

Check `/status` after the restart, then let the timer run the worker again.

### Preserve dates when publishing drafts

WordPress bulk publishing resets the publication dates of drafts. The recommended [LinkedIn Mirror Dates plugin](../wordpress-plugin/linkedin-mirror-dates.php) preserves the saved historical date when a completed imported draft is first published, including through bulk edit. Install the PHP file in the site's plugins directory and activate it:

```sh
cp wordpress-plugin/linkedin-mirror-dates.php /var/www/example/public_html/wp-content/plugins/
wp --path=/var/www/example/public_html plugin activate linkedin-mirror-dates
```

The plugin preserves dates on imports pending review too. If you want to use a different historical date, save that date on the draft before publishing. Other posts and subsequent edits to published imports retain normal WordPress behavior.

## 3. Configure Make and LinkedIn

Make performs the authenticated LinkedIn API calls. The receiver and worker
never call LinkedIn themselves. This section takes you from a Make account to
a first imported draft.

### What you need

- A Make account.
- A LinkedIn account that administers the organisation page whose posts you
  want to mirror.
- LinkedIn API access for that page. LinkedIn documents the products,
  permissions and approval process under the [Community Management
  API](https://developers.linkedin.com/products/community-management-api).
  You need a connection that can read the page's posts and images. Make asks
  for the permissions when you create the connection.
- The receiver from section 2, reachable over HTTPS, and the bridge token
  from its environment file.
- The organisation URN, in the form `urn:li:organization:<number>`.

Make's own documentation covers the connection and the blueprint import:
[the LinkedIn app in Make](https://www.make.com/en/help/apps/marketing/linkedin)
and [importing
blueprints](https://www.make.com/en/help/scenarios/blueprints). The screens
and permission prompts belong to Make and LinkedIn and can change, so follow
their pages for the exact clicks. The steps below say what each part must end
up with.

### Create the connection and find the URN

1. In Make, create a LinkedIn connection for the LinkedIn account and
   organisation page. Authorise the page when Make asks. The connection must
   be able to read the page's posts and images through the blueprint's
   LinkedIn modules.
2. Find the organisation URN. When you configure the `Watch organization
   posts` module in the next step, select your organisation and copy the
   `urn:li:organization:<number>` value the module uses. If you obtain the
   URN from LinkedIn's organisation API instead, the value is the same. Put
   it in `LINKEDIN_ORGANIZATION_URN` in `/etc/linkedin-mirror/environment`
   and keep the same value in the watch module.

### Import and configure the acquisition scenario

1. In Make, create a scenario and import `make/acquisition.blueprint.json`
   using Make's blueprint import. Leave it unscheduled.
2. Reconnect every LinkedIn module in the scenario to the connection from the
   previous step:
   - `Watch organization posts`
   - `Get full posts`
   - `Get image download URLs`
3. In `Watch organization posts`, select your organisation and set the limit
   to `1` for the first test. The blueprint ships with a limit of 20.
4. Leave the LinkedIn API version `202605` in `Get full posts` and `Get image
   download URLs` unless your connection does not support it. If it does not,
   choose a version it does support, and review the version periodically.
5. In the two HTTP modules, replace the placeholders:
   - `Queue posts and find missing images` and `Supply image download URLs`
     both contain `https://example.invalid/linkedin-mirror`. Replace it with
     your public base URL, for example
     `https://example.org/linkedin-mirror`.
   - Both modules contain `REPLACE_WITH_MIRROR_TOKEN` in the `Authorization`
     header. Replace it with the token from the environment file.

   The modules add `/prepare` and `/images` themselves. Enter the base path
   only.
6. Keep the JSON bodies and response mappings as they are. The image feeder
   reads `image_batches` from the `/prepare` response, which Make exposes as
   `data`.
7. Do not commit, screenshot or share the configured blueprint. It contains
   the bridge token.

The scenario watches up to 20 posts, collects their URNs, asks LinkedIn for
the full posts, sends them to `/prepare`, and then supplies download URLs for
any missing images to `/images`. The Python worker downloads the media and
creates the draft.

### Import and configure the recovery scenario

The recovery scenario refreshes expired image download URLs and asks for new
ones. It works with no new posts.

1. Create another scenario and import `make/recovery.blueprint.json`. Leave it
   unscheduled.
2. Reconnect its `Get image download URLs` module to the same LinkedIn
   connection.
3. In `Find pending image downloads` and `Supply image download URLs`, replace
   the same URL and token placeholders as in the acquisition scenario.
4. Leave the LinkedIn API version as it is, or change it to a version your
   connection supports.

### Run the first test

1. Make sure the receiver is running and the worker timer is enabled (section
   2). Keep both Make scenarios unscheduled.
2. Run the acquisition scenario once with the watch limit set to `1`.
3. Open the output of `Queue posts and find missing images`. The response
   contains `accepted`, `duplicates`, `skipped`, `rejected`, `not_found` and
   `image_batches`. For the first post, `accepted` should be `1` and
   `duplicates` should be `0`. A text-only post gives an empty
   `image_batches`; a post with images gives one or more batches. Make logs
   the whole response, but both shipped blueprints read only `image_batches`,
   so the other fields need no mapping. A post LinkedIn cannot return or
   whose metadata cannot be read appears in `rejected` with its URN and a
   short reason, and a `404` also appears in `not_found`; the other posts in
   the batch still queue.
4. Check the queue:

   ```sh
   curl --fail --silent --show-error \
     -H "Authorization: Bearer $MIRROR_TOKEN" \
     https://example.org/linkedin-mirror/status
   ```

   The response counts jobs by state under `counts`. A post with images stays
   `pending` until `/images` has supplied URLs, then becomes `ready`. The
   worker changes it to `imported` after creating the draft. A job that keeps
   failing becomes `failed` and appears with its error under `failed`; a job
   whose image LinkedIn keeps reporting unavailable becomes `blocked` and
   appears under `blocked`. Retry either one with
   `linkedin-wordpress-mirror retry <urn>` after fixing the cause.
   `python -m linkedin_mirror status` prints the same counts locally when the
   environment variables are set.
5. Open the draft in WordPress. Check its title, publication date, text,
   links, image order and featured image against the original post.

If the first run fails, see [Troubleshooting](troubleshooting.md) before
changing the scenario.

## 4. Validate before scheduling

- Confirm Make can perform batch post and image requests using its existing LinkedIn connection. Inspect its actual body mappings and check the receiver's response counts.
- Run one text-only post, one single-image post, one multi-image post, and one reshare. Repeat an already imported post and inspect the server queue and WordPress. Confirm actual creation date, category, tag, body, mention links, ordered full-size linked images and featured image. If earlier test drafts use the same source, the importer recognizes the existing source and avoids an extra draft; resolve test records deliberately before backfilling.
- Confirm WordPress can reopen and validate each block, and verify recovery from a WordPress or image download error without a duplicate attachment or post. Queue a multi-image post, stop before the worker imports it, supply the image URLs with the recovery scenario, and check that the worker creates one draft in the correct image order. Replaying the acquisition should leave the draft and attachments unchanged. The importer recognizes objects by deterministic source metadata, slug or a matching attribution at the end of the text, but a crash inside WordPress itself could still leave an unreferenced file on disk.
- Measure real Make credit consumption across a five- or twenty-post batch before assuming the free-plan budget.
- Resolve the LinkedIn data-retention requirements before enabling the permanent archive.

## 5. Schedule both scenarios

When the checks in section 4 pass, schedule the acquisition scenario to run nightly.
Each run asks for up to 20 posts, and successive nightly runs work further
back through the page's history, so an existing back catalogue fills in over
time. Posts already queued or imported are not created again.

Schedule the recovery scenario separately, for example once an hour, so
pending jobs get fresh download URLs before they expire. It also runs safely
when there are no new posts.

Make credit use depends on the number of posts and image batches. Measure a
real run before relying on a free-plan budget.

## 6. Uninstall

1. Stop and disable the receiver and the timer:

   ```sh
   sudo systemctl disable --now linkedin-mirror-worker.timer
   sudo systemctl stop linkedin-mirror-receiver.service
   sudo rm /etc/systemd/system/linkedin-mirror-receiver.service \
     /etc/systemd/system/linkedin-mirror-worker.service \
     /etc/systemd/system/linkedin-mirror-worker.timer
   sudo systemctl daemon-reload
   ```

2. Deactivate the dates plugin if it is installed:

   ```sh
   wp --path=/var/www/example/public_html plugin deactivate linkedin-mirror-dates
   ```

3. Decide what to keep. The imported drafts and media are ordinary WordPress
   content and are not removed by the importer. The state directory holds the
   queue history; deleting it makes the importer forget which posts and
   attachments it has already created. The environment file holds the bridge
   token.

4. Remove the files and the service user when you no longer need them:

   ```sh
   sudo rm -r /opt/linkedin-mirror /var/lib/linkedin-mirror \
     /etc/linkedin-mirror
   sudo userdel linkedin-mirror
   ```

5. Delete or disable the Make scenarios and the LinkedIn app or connection if
   they are no longer used.
