# Installation

This guide sets up the importer on the server that runs your WordPress site.
[Setting up Make](make.md) comes after it.

You need:

- a Linux server with systemd, Python 3.11 or later with `venv`, and Git
- [WP-CLI](https://wp-cli.org/)
- a WordPress site served over HTTPS
- `sudo` access

The examples assume that the site is in `/var/www/example/public_html` and that
the web server's group is `www-data`. Change both to match your server.

## 1. Install the importer

Create a user for the importer to run as. It can't log in:

```sh
sudo useradd --system --user-group --home-dir /opt/linkedin-mirror \
  --shell /usr/sbin/nologin linkedin-mirror
```

Download the importer to `/opt/linkedin-mirror` and install it:

```sh
sudo -H git clone https://github.com/ulfben/linkedin-wordpress-mirror.git \
  /opt/linkedin-mirror
sudo -H python3 -m venv /opt/linkedin-mirror/.venv
sudo -H /opt/linkedin-mirror/.venv/bin/pip install \
  --editable /opt/linkedin-mirror gunicorn
sudo ln -s /opt/linkedin-mirror/.venv/bin/linkedin-wordpress-mirror \
  /usr/local/bin/linkedin-wordpress-mirror
```

Create a folder for the queue, and one for the settings:

```sh
sudo install -d -m 700 -o linkedin-mirror -g linkedin-mirror /var/lib/linkedin-mirror
sudo install -d -m 750 -o root -g linkedin-mirror /etc/linkedin-mirror
```

## 2. Let it write to the uploads folder

The importer saves images in WordPress's uploads folder, through the web
server's group:

```sh
sudo chgrp -R www-data /var/www/example/public_html/wp-content/uploads
sudo chmod -R g+rwX /var/www/example/public_html/wp-content/uploads
sudo find /var/www/example/public_html/wp-content/uploads -type d -exec chmod g+s {} +
```

## 3. Fill in the settings

Create the settings file, and put a random token in it:

```sh
sudo install -m 640 -o root -g linkedin-mirror \
  /opt/linkedin-mirror/deploy/environment.example /etc/linkedin-mirror/environment
sudo sed -i "s/REPLACE_WITH_RANDOM_SECRET/$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')/" \
  /etc/linkedin-mirror/environment
```

Open the file with `sudo nano /etc/linkedin-mirror/environment` and set:

- `LINKEDIN_ORGANIZATION_URN`: `urn:li:organization:` and your page's number.
  Open the page on LinkedIn as an admin: the number is in the address,
  `linkedin.com/company/12345678/admin/`.
- `WORDPRESS_PATH`: the site's folder.
- `WORDPRESS_AUTHOR_ID`: the WordPress user who becomes the author.
  `wp user list --path=/var/www/example/public_html` shows the IDs.
- `MIRROR_GROUPS`: the web server's group.
- `WP_CLI`: the path that `which wp` prints.

Leave `MIRROR_TOKEN` as it is. You will copy it to Make later.

[Configuration](configuration.md) describes every setting. Then check them:

```sh
sudo linkedin-wordpress-mirror doctor
```

Every line should start with `ok`. A `FAIL` line says what to fix.

## 4. Start the services

```sh
sudo cp /opt/linkedin-mirror/deploy/linkedin-mirror-* /etc/systemd/system/
```

In `/etc/systemd/system/linkedin-mirror-worker.service`, change the group in
`SupplementaryGroups` and the uploads folder in `ReadWritePaths` to match your
site. If the site is under `/home`, also change `ProtectHome` to `read-only`.

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now linkedin-mirror-receiver.service linkedin-mirror-worker.timer
```

The receiver takes requests from Make. The worker runs every minute and
imports whatever is waiting.

## 5. Open it to Make

The receiver only listens on the server itself. Let your web server pass
requests on to it over HTTPS. For Nginx, add this to the site's `server` block
and reload Nginx:

```nginx
location /linkedin-mirror/ {
    client_max_body_size 4m;
    proxy_pass http://127.0.0.1:8765/;
    proxy_set_header Host $host;
    proxy_set_header Authorization $http_authorization;
}
```

Open `https://example.org/linkedin-mirror/status` in a browser, with your own
address. `{"error": "Unauthorized"}` means that it works: only requests with
the token get further.

Next: [set up Make](make.md).

## Update

Stop the services and back up the queue:

```sh
sudo systemctl stop linkedin-mirror-worker.timer linkedin-mirror-receiver.service
systemctl is-active linkedin-mirror-worker.service
```

If the second command prints `activating`, an import is running. Wait until it
prints `inactive`.

```sh
sudo cp -a /var/lib/linkedin-mirror "/var/lib/linkedin-mirror.$(date +%F)"
sudo -H git -C /opt/linkedin-mirror pull --ff-only
sudo -H /opt/linkedin-mirror/.venv/bin/pip install --editable /opt/linkedin-mirror gunicorn
sudo linkedin-wordpress-mirror doctor
sudo systemctl start linkedin-mirror-receiver.service linkedin-mirror-worker.timer
```

The queue is upgraded when the services start. An older version can't read an
upgraded queue, so to go back you need the backup as well as the old code.

An update doesn't change your scenarios in Make.

## Uninstall

Imported posts and images stay in WordPress. The rest is removed with:

```sh
sudo systemctl disable --now linkedin-mirror-worker.timer linkedin-mirror-receiver.service
sudo rm /etc/systemd/system/linkedin-mirror-* /usr/local/bin/linkedin-wordpress-mirror
sudo systemctl daemon-reload
sudo rm -r /opt/linkedin-mirror /var/lib/linkedin-mirror /etc/linkedin-mirror
sudo userdel linkedin-mirror
```

Without `/var/lib/linkedin-mirror`, a later installation doesn't know what has
been imported. Keep that folder if you may come back.

Remove the `location` block from your web server, and delete the scenarios and
their connections in Make.
