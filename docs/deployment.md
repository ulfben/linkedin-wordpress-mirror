# Deployment

The following configuration is a starting point for integration testing. Use a dedicated test installation or keep imports in Pending Review.

## 1. Prepare the host

Install Python 3.11 or later, the `python3-venv` package, a production WSGI
server such as Gunicorn, and WP-CLI. The service account must be able to run
WP-CLI against the target WordPress site and write its media directory. The
site must have a valid TLS endpoint.

The examples use `linkedin-mirror` as the service user and these paths:

- `/opt/linkedin-mirror` — the checkout and virtual environment, owned by
  root. The service user can read and execute it but cannot change it.
- `/var/lib/linkedin-mirror` — the state directory, owned by the service
  user.
- `/etc/linkedin-mirror/environment` — the environment file, owned by root
  and readable by the service user's group.

Replace them if you use different names.

### Create the service user and directories

Run these commands as root. They create a system user with no login shell,
the checkout directory and the private state directory:

```sh
sudo useradd --system --user-group --home-dir /opt/linkedin-mirror \
  --shell /usr/sbin/nologin linkedin-mirror
sudo install -d -m 755 -o root -g root /opt/linkedin-mirror
sudo install -d -m 700 -o linkedin-mirror -g linkedin-mirror \
  /var/lib/linkedin-mirror
sudo install -d -m 750 -o root -g linkedin-mirror /etc/linkedin-mirror
```

The application directory is root-owned so a compromised worker cannot
rewrite the code it runs. The service user still needs to read it and
execute the virtual environment. Its home directory is
`/opt/linkedin-mirror`, which is also read-only; use
`WP_CLI_CACHE_DIR` below so WP-CLI does not try to write a cache there.

Give the service user access to the WordPress installation. It must be able
to read the site, run WP-CLI against it and write `wp-content/uploads`. The
exact group and permissions depend on the site. For a dedicated test
installation owned by `www-data`:

```sh
sudo chgrp -R www-data /var/www/example/public_html/wp-content/uploads
sudo chmod -R g+rwX /var/www/example/public_html/wp-content/uploads
sudo find /var/www/example/public_html/wp-content/uploads \
  -type d -exec chmod g+s {} +
```

Adjust the path and group to match the site. The worker unit below adds that
group with `SupplementaryGroups=`, and `MIRROR_GROUPS` gives a command run by
hand the same group, so the service user does not need to be a member of the
group in `/etc/group`. The receiver unit has no such group and must not be
able to read `wp-config.php`. Do not run WordPress as root.

### Install the application

Run these commands as root. They clone the repository and install it, with
Gunicorn, into a virtual environment owned by root. The service user only
reads and executes it:

```sh
sudo -H git clone \
  https://github.com/ulfben/linkedin-wordpress-mirror.git \
  /opt/linkedin-mirror
sudo -H python3 -m venv /opt/linkedin-mirror/.venv
sudo -H /opt/linkedin-mirror/.venv/bin/pip install \
  --editable /opt/linkedin-mirror gunicorn
sudo ln -s /opt/linkedin-mirror/.venv/bin/linkedin-wordpress-mirror \
  /usr/local/bin/linkedin-wordpress-mirror
```

An editable install means that a later `git pull` in the checkout takes
effect when the services restart. Keep the checkout and virtual environment
root-owned and writable only by root; do not run `pip` or `git pull` as the
service user.

### Create the environment file

Create the file as root, owned by root and readable by the service user's
group, then edit it as root:

```sh
sudo install -m 640 -o root -g linkedin-mirror /dev/null \
  /etc/linkedin-mirror/environment
sudo ${EDITOR:-vi} /etc/linkedin-mirror/environment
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
WP_CLI_CACHE_DIR=/var/lib/linkedin-mirror/wp-cli-cache
OMIT_TRAILING_PERSON_TAGS=true
MIRROR_USER=linkedin-mirror
MIRROR_GROUPS=www-data
```

Replace every site-specific value. A category or tag ID of zero leaves the corresponding taxonomy to the site's defaults. The author ID must be an existing WordPress user. `OMIT_TRAILING_PERSON_TAGS=false` preserves standalone person tag lists.

See [Configuration](configuration.md) for every environment variable and for
what lives in the state directory.

### Run commands with sudo

The worker gets the web server's group from `SupplementaryGroups=www-data` in
its own unit. The receiver unit has no `SupplementaryGroups=`, so the
internet-facing process cannot read a `wp-config.php` that only that group can
read.

For a command run by hand, use `sudo linkedin-wordpress-mirror`. It reads the
root-owned settings file, becomes `MIRROR_USER` with its own groups plus
`MIRROR_GROUPS`, cleans the environment and then does the work. The settings
file in this guide therefore has `MIRROR_GROUPS=www-data`; replace that with
the group in the worker unit's `SupplementaryGroups=`. Do not loosen
`wp-config.php` or any other file permission to make a command without that
group work.

Check that the service user can reach WordPress before starting the services:

```sh
sudo linkedin-wordpress-mirror doctor
```

### Run the checks before the first import

Run `doctor` with `sudo` before the first import and after every upgrade. It
reads the settings, the state directory and WordPress as the service user; it
does not create the queue, migrate a schema or write anything.

```sh
sudo linkedin-wordpress-mirror doctor
```

Every line starts with `ok` when that check passes. A line starting with
`FAIL` says what to fix, and the command exits non-zero. Fix every failing
check before the first import or a service restart. See
[Troubleshooting](troubleshooting.md#doctor-reports-fail) for each check.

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
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
LockPersonality=true
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
SystemCallArchitectures=native
ReadWritePaths=/var/lib/linkedin-mirror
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
SupplementaryGroups=www-data
WorkingDirectory=/opt/linkedin-mirror
EnvironmentFile=/etc/linkedin-mirror/environment
UMask=0027
Environment=WP_CLI_CACHE_DIR=/var/lib/linkedin-mirror/wp-cli-cache
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
LockPersonality=true
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
SystemCallArchitectures=native
ReadWritePaths=/var/lib/linkedin-mirror /var/www/example/public_html/wp-content/uploads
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

The worker's `SupplementaryGroups=www-data` gives it the web server's group,
which is what lets it read a `wp-config.php` that is group-readable but not
world-readable. Replace `www-data` if your site's group has another name.

Both units also run with a read-only filesystem. The receiver may write only
the state directory; it needs nothing else besides its loopback socket. The
worker may write the state directory and the WordPress uploads directory
because `media_handle_sideload` creates the imported media there. WordPress
core and the application checkout stay read-only. Change the uploads path in
`ReadWritePaths` if your WordPress installation lives somewhere else. The
worker also sets `WP_CLI_CACHE_DIR`, because its home directory is
root-owned and WP-CLI must not try to write a cache there.

`ProtectHome=true` hides `/home`, `/root` and `/run/user`; the service user's
home is `/opt/linkedin-mirror`, so it does not remove anything the importer
needs. If WordPress itself lives under `/home`, move it or change this to
`ProtectHome=read-only`. `PrivateTmp=true` gives each service its own
temporary directory.
`NoNewPrivileges=true` and `RestrictSUIDSGID=true` prevent privilege gains,
and the remaining `Protect*` and `RestrictAddressFamilies` settings remove
access the importer never uses.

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
attachments before creating the post and looks up existing WordPress objects
on retry.

Check the services with:

```sh
sudo systemctl status linkedin-mirror-receiver.service
sudo systemctl status linkedin-mirror-worker.timer
sudo journalctl -u linkedin-mirror-receiver.service
sudo journalctl -u linkedin-mirror-worker.service
```

For a local development receiver without Gunicorn, use `python -m linkedin_mirror serve`. The built-in receiver binds to loopback and is intended for development. `sudo linkedin-wordpress-mirror status` shows job counts. The authenticated `/status` endpoint returns the same counts.

### Optional: a separate receiver account

The receiver and worker can share the `linkedin-mirror` account, which is what
the examples use. A second account, `linkedin-mirror-receiver`, limits what an
attacker can reach if the receiver is ever exposed beyond loopback (for
example through a reverse proxy that many people can use). It is not worth the
extra moving parts for the loopback setup above.

Running the receiver separately costs two accounts, a shared group on the
state directory, and an environment file the group can read because both
processes need the bridge token. Only the worker account needs access to
WordPress and `wp-content/uploads`. The queue creates its directory with mode
`700` and `queue.sqlite3` with mode `600` whatever the umask, so two accounts
cannot share it without relaxing those modes or changing the code. Keep the
single account unless you are prepared to make that change as well.

`MIRROR_GROUPS` is for commands run with `sudo`; it does not add the group to
the receiver service. Keep `SupplementaryGroups=www-data` out of the receiver
unit so a compromised receiver cannot read `wp-config.php`.

### Update the application

Pause the worker timer and let an active worker finish before stopping the
receiver. Replace the application checkout with the tested version, preserve
the environment and state directory, and restart both services. Check
`/status` and the worker's next timer run before resuming imports.

```sh
sudo systemctl stop linkedin-mirror-worker.timer
sudo systemctl status linkedin-mirror-worker.service
sudo systemctl stop linkedin-mirror-receiver.service
sudo -H git -C /opt/linkedin-mirror pull --ff-only
sudo -H /opt/linkedin-mirror/.venv/bin/pip install \
  --editable /opt/linkedin-mirror gunicorn
sudo ln -sf /opt/linkedin-mirror/.venv/bin/linkedin-wordpress-mirror \
  /usr/local/bin/linkedin-wordpress-mirror
sudo systemctl start linkedin-mirror-receiver.service
sudo systemctl start linkedin-mirror-worker.timer
```

Check `/status` after the restart, then let the timer run the worker again.

An upgrade doesn't change the scenarios you've already imported into Make. If
Make marks their HTTP modules as legacy, they keep working. To replace them,
import the current blueprints as new scenarios, set them up as in section 3,
test each with **Run once**, and only then switch off the old ones.

The queue applies ordered schema migrations when it is first opened after an
upgrade. Back up `queue.sqlite3` before starting the new version; if a
migration fails, the previous schema and its rows remain. A queue already at
the current version opens without any schema change. See
[Configuration](configuration.md#upgrading-the-queue) for the upgrade and
rollback procedure.

### Upgrade existing imports

Earlier versions saved finished imports as WordPress drafts and shipped a
companion date-preservation plugin. New imports are saved in Pending Review
and no longer need the plugin. Existing drafts are not changed automatically,
because an editor may be working on them.

Before deactivating and deleting the plugin, publish the finished drafts, or
bulk-edit them to **Pending Review** from **Posts → Drafts**. WordPress resets a
Draft's date when it is bulk-published, so publish or convert finished drafts
before removing the plugin.

Then deactivate and delete the `linkedin-mirror-dates` plugin, from the
**Plugins** screen or with WP-CLI in the WordPress installation:

```sh
wp plugin deactivate linkedin-mirror-dates
wp plugin delete linkedin-mirror-dates
```

## 3. Set up Make

Make fetches the posts from LinkedIn through its built-in LinkedIn
connection. The receiver and worker never call LinkedIn themselves.

### What you need

- A Make account. The free plan is enough to start.
- A LinkedIn account that is an admin of the organisation page you want to
  mirror.
- The receiver from section 2, reachable over HTTPS, and the bridge token
  from its environment file.

### Find your organisation ID

Open your organisation page on LinkedIn as an admin. The address looks like
`https://www.linkedin.com/company/12345678/admin/`, and the number is your
organisation ID. Set `LINKEDIN_ORGANIZATION_URN=urn:li:organization:12345678`
in `/etc/linkedin-mirror/environment`, with your own number, and restart the
receiver.

### Import the acquisition scenario

1. In Make, create a new scenario, open the `…` menu at the bottom of the
   editor and choose **Import Blueprint**. Pick
   `make/acquisition.blueprint.json`.
2. Open **Watch organization posts**. Under **Connection**, click **Add** and
   sign in with the LinkedIn account that administers the page. Under
   **Company**, pick your organisation. Set **Limit** to `1` for the first
   test; you'll set it back to `20` later.
3. Open **Get full posts** and **Get image download URLs** and choose the same
   connection.
4. Open **Queue posts and find missing images** and **Supply image download
   URLs**. In each, replace `https://example.invalid/linkedin-mirror` with
   your receiver's public address, for example
   `https://example.org/linkedin-mirror`.
5. In the first of those two modules, add a connection for the receiver under
   **Connection**, with these values. Then choose the same connection in the
   second module.
   - **API key:** `Bearer`, a space, and your bridge token
   - **API key placement:** in the header
   - **API key parameter name:** `Authorization`
   - **Restrict requests to service URLs:** yes
   - **Allowed service origins:** your receiver's address without a path, for
     example `https://example.org`
6. Save the scenario, and leave it unscheduled for now.

Leave everything else as it is. The token is stored in the connection, not in
the scenario, and Make sends it only to the address you allowed. Don't put it
in the modules' headers or addresses: anyone who can open or export the
scenario could read it there.

Each run watches for up to 20 posts, fetches them from LinkedIn, sends them
to the receiver, and then sends download addresses for any images. The
worker downloads the images and creates the posts in Pending Review.

### Import the recovery scenario

The recovery scenario fetches fresh image addresses for posts that are still
waiting for them, for example after a failed run. It doesn't need new posts.

1. Create another scenario and import `make/recovery.blueprint.json`.
2. Open **Get image download URLs** and choose the same LinkedIn connection.
3. In **Find pending image downloads** and **Supply image download URLs**,
   replace the address and choose the receiver connection you made above.
4. Save it, unscheduled.

### Import the fetch scenario

The fetch scenario answers requests made with
`sudo linkedin-wordpress-mirror fetch`. It asks the receiver for requested posts,
gets them from LinkedIn, queues them, and supplies their image URLs.

1. Create another scenario and import `make/fetch.blueprint.json`.
2. Open **Get requested posts** and **Get image download URLs** and choose the
   same LinkedIn connection.
3. In **Find requested posts**, **Queue requested posts and find missing
   images** and **Supply image download URLs**, replace the address and
   choose the receiver connection you made above.
4. Save it, unscheduled. Run it by hand with **Run once** after each
   `fetch`. It doesn't need to be switched on for that, so it doesn't count
   towards your Make plan's limit on active scenarios.

### Keep the execution history private

All three blueprints set `"confidential": false`, so Make may keep the input and
output of every run in its execution history. For these scenarios that
includes LinkedIn post text and signed image download URLs.

Once the scenarios work, open each scenario's settings and turn on
**Confidential data**. If your Make plan shows a separate **Store execution
data** option, turn that off too. Confidential runs are also hidden from
Make's logs, so do this after debugging; use the receiver's `/status` endpoint
and `journalctl` for day-to-day checks. Changing the generator's default is a
separate code change.

### Run the first test

1. Make sure the receiver is running and the worker timer is enabled (section
   2).
2. Click **Run once** in the acquisition scenario.
3. Open the output of `Queue posts and find missing images`. The response
   contains `accepted`, `duplicates`, `skipped`, `rejected`, `not_found`,
   `image_batches` and `post_batches`. For the first post, `accepted` should be `1` and
   `duplicates` should be `0`. A text-only post gives an empty
   `image_batches`; a post with images gives one or more batches. Make logs
   the whole response. The acquisition and recovery blueprints read only
   `image_batches`; the fetch blueprint reads `post_batches` and
   `image_batches`, so the other fields need no mapping. A post LinkedIn cannot return or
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
   worker changes it to `imported` after creating the post in Pending Review.
   A job that keeps failing becomes `failed` and appears with its error under
   `failed`; a job whose image LinkedIn keeps reporting unavailable becomes
   `blocked` and appears under `blocked`. Retry either one with
   `sudo linkedin-wordpress-mirror retry <urn>` after fixing the cause.
   `sudo linkedin-wordpress-mirror status` prints the same counts locally.
   `sudo linkedin-wordpress-mirror report` counts every post the mirror has
   seen, grouped by what became of it, and lists why posts were rejected or
   skipped, plus skipped reshares and how to fetch one; add `--json` for
   machine-readable output. Use it to see how much of the back catalogue is
   still missing before you schedule the scenarios.
5. Open the new post under **Posts → Pending** in WordPress. Check its title,
   publication date, text, links, image order and featured image against the
   original post.

Imports are saved in **Pending Review**, not **Draft**, so their original dates
survive bulk publishing. WordPress resets a Draft's date to the current time
when an editor bulk-publishes it, but keeps a Pending Review post's date.
Changing an import back to Draft and then bulk-publishing it resets its date.
Some sites and plugins send an email for every post that enters Pending Review.

If the first run fails, see [Troubleshooting](troubleshooting.md) before
changing the scenario.

## 4. Check a few posts before scheduling

With **Limit** still at `1` or a few posts, run the acquisition scenario a
few times and check:

- **Different kinds of posts:** a text-only post, a post with one image and a
  post with several images each become one post under **Posts → Pending**, with
  the right title, date, text, links, image order and featured image. A reshare
  with 200 characters or more of its own text is imported too, starting with
  `Reshare: ` and a note to the editor; shorter reshares are skipped and appear
  in `report`. See [Reshares](configuration.md#reshares).
- **Running again is safe:** running the scenario again creates no new
  posts and no duplicate images.
- **Recovery:** running the recovery scenario when nothing is waiting does
  nothing; its first module's response has an empty `image_batches`.
- **Fetch:** running the fetch scenario when nothing was requested does
  nothing; its first module's response has an empty `post_batches`.
- **Make credits:** note how many credits a run used, so you know what a
  nightly run of 20 posts will cost.

## 5. Schedule the routine scenarios

When those checks pass, set **Limit** in **Watch organization
posts** back to `20` and schedule the acquisition scenario to run nightly.
Each run asks for up to 20 posts, and successive nightly runs work further
back through the page's history, so an existing back catalogue fills in over
time. Posts already queued or imported are not created again.

Schedule the recovery scenario separately, for example once an hour, so
pending jobs get fresh download URLs before they expire. It also runs safely
when there are no new posts.

Leave the fetch scenario unscheduled; run it by hand only after `fetch`.

Make credit use depends on the number of posts and image batches. Measure a
real run before relying on a free-plan budget.

## 6. Fetch one post or compare with WordPress

Use `sudo` so the command reads the worker's settings, user and groups:

```sh
sudo linkedin-wordpress-mirror fetch urn:li:share:1234567890
```

The command records the request and exits. Run the fetch scenario once in
Make. If the post was imported and its WordPress post is gone or in the trash,
the scenario queues a fresh post in Pending Review and reuses any images
already in the Media Library. If WordPress cannot be asked about an existing
import, the command refuses and records nothing.

To compare the queue with WordPress without changing either side:

```sh
sudo linkedin-wordpress-mirror reconcile
sudo linkedin-wordpress-mirror reconcile --json
```

It lists missing imports, imports in the trash, WordPress IDs now carrying
another source URN, and finished imports the queue does not know. `reconcile`
only reads; run `fetch` for a post you want back.

## 7. Uninstall

1. Stop and disable the receiver and the timer:

   ```sh
   sudo systemctl disable --now linkedin-mirror-worker.timer
   sudo systemctl stop linkedin-mirror-receiver.service
   sudo rm /etc/systemd/system/linkedin-mirror-receiver.service \
     /etc/systemd/system/linkedin-mirror-worker.service \
     /etc/systemd/system/linkedin-mirror-worker.timer
   sudo rm /usr/local/bin/linkedin-wordpress-mirror
   sudo systemctl daemon-reload
   ```

2. Decide what to keep. The imported posts and media are ordinary WordPress
   content and are not removed by the importer. The state directory holds the
   queue history; deleting it makes the importer forget which posts and
   attachments it has already created. The environment file holds the bridge
   token.

3. Remove the files and the service user when you no longer need them:

   ```sh
   sudo rm -r /opt/linkedin-mirror /var/lib/linkedin-mirror \
     /etc/linkedin-mirror
   sudo userdel linkedin-mirror
   ```

4. Delete the three Make scenarios and their LinkedIn connection.
