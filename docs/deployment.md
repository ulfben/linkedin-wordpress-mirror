# Deployment

The following configuration is a starting point for integration testing. Use a dedicated test installation or keep imports as drafts. The receiver and worker have completed an initial live batch test on Linux.

## 1. Prepare the host

Install Python 3.11 or later, a production WSGI server such as Gunicorn, and WP-CLI. Use a dedicated unprivileged service account that can run WP-CLI against the target WordPress site and write its media directory. Ensure the site has a valid TLS endpoint.

Clone this repository to a service directory and create a virtual environment:

```sh
python3 -m venv .venv
.venv/bin/pip install . gunicorn
```

Create a private state directory and a private environment file, outside the checkout. Use a randomly generated bridge token of at least 32 characters, for example `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`. Give the environment file mode 600 and the state directory mode 700 for the chosen service user.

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

## 2. Run the receiver and worker

Run the WSGI application bound only to localhost. With the above variables in its environment, the receiver command is:

```sh
.venv/bin/gunicorn --bind 127.0.0.1:8765 --workers 1 --threads 2 'linkedin_mirror.__main__:create_app()'
```

Use the existing site's TLS reverse proxy to expose only this authenticated bridge under a dedicated path. Example Nginx location:

```nginx
location /linkedin-mirror/ {
    client_max_body_size 4m;
    proxy_pass http://127.0.0.1:8765/;
    proxy_set_header Host $host;
    proxy_set_header Authorization $http_authorization;
}
```

Every request requires the bridge token. The receiver rejects non-JSON, oversized and unauthenticated requests. Images are downloaded separately from HTTPS LinkedIn CDN addresses, and redirects are checked before fetching. Downloads are limited to 25 MiB per image in this initial implementation. The worker performs the WordPress operations locally, using WP-CLI under the service account.

Run the worker with the same environment, for example from a systemd timer every minute:

```sh
.venv/bin/linkedin-wordpress-mirror work
```

It takes an exclusive Linux file lock to prevent overlapping runs, retries jobs whose metadata is still available, and leaves pending jobs available for the recovery scenario. If WP-CLI fails, inspect the service logs and the `jobs.error` field in the SQLite database. The worker records attachments before creating a draft and looks up existing WordPress objects on retry.

For a local development receiver without Gunicorn, use `python -m linkedin_mirror serve`. The built-in receiver binds to loopback and is intended for development. `python -m linkedin_mirror status` shows job counts. The authenticated `/status` endpoint returns the same counts.

When updating an installed service, pause the worker timer and let an active worker finish before stopping the receiver. Replace the application checkout with the tested version, preserve the environment and state directory, and restart both services. Check `/status` and the worker's next timer run before resuming imports.

### Preserve dates when publishing drafts

WordPress bulk publishing resets the publication dates of drafts. The optional [LinkedIn Mirror Dates plugin](../linkedin_mirror/linkedin-mirror-dates.php) preserves the saved historical date when a completed imported draft is first published, including through bulk edit. Install the PHP file in the site's plugins directory and activate it:

```sh
cp linkedin_mirror/linkedin-mirror-dates.php /var/www/example/public_html/wp-content/plugins/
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

The recovery scenario refreshes expired image download URLs and returns
interrupted jobs to the queue. It works with no new posts.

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
   contains `accepted`, `duplicates`, `skipped` and `image_batches`. For the
   first post, `accepted` should be `1` and `duplicates` should be `0`. A
   text-only post gives an empty `image_batches`; a post with images gives one
   or more batches.
4. Check the queue:

   ```sh
   curl --fail --silent --show-error \
     -H "Authorization: Bearer $MIRROR_TOKEN" \
     https://example.org/linkedin-mirror/status
   ```

   The response counts jobs by state. A post with images stays `pending`
   until `/images` has supplied URLs, then becomes `ready`. The worker changes
   it to `imported` after creating the draft. `python -m linkedin_mirror
   status` prints the same counts locally.
5. Open the draft in WordPress. Check its title, publication date, text,
   links, image order and featured image against the original post.

If the first run fails, see [Troubleshooting](troubleshooting.md) before
changing the scenario.

### Schedule both scenarios

When the first test passes, schedule the acquisition scenario to run nightly.
Each run asks for up to 20 posts, and successive nightly runs work further
back through the page's history, so an existing back catalogue fills in over
time. Posts already queued or imported are not created again.

Schedule the recovery scenario separately, for example once an hour, so
pending jobs get fresh download URLs before they expire. It also runs safely
when there are no new posts.

Make credit use depends on the number of posts and image batches. Measure a
real run before relying on a free-plan budget.

## 4. Validate before scheduling

- Confirm Make can perform batch post and image requests using its existing LinkedIn connection. Inspect its actual body mappings and check the receiver's response counts.
- Run one text-only post, one single-image post, one multi-image post, and one reshare. Repeat an already imported post and inspect the server queue and WordPress. Confirm actual creation date, category, tag, body, mention links, ordered full-size linked images and featured image. If earlier test drafts use the same source, the importer recognizes the existing source and avoids an extra draft; resolve test records deliberately before backfilling.
- Confirm WordPress can reopen and validate each block, and verify recovery from a WordPress or image download error without a duplicate attachment or post. A live test deliberately stopped after queuing a three-image post. The independent recovery run supplied all three image URLs, and the worker created one draft in the correct image order. Replaying the acquisition left the draft and attachments unchanged. The importer recognizes objects by deterministic source metadata, slug or a matching attribution at the end of the text, but a crash inside WordPress itself could still leave an unreferenced file on disk.
- Measure real Make credit consumption across a five- or twenty-post batch before assuming the free-plan budget.
- Resolve the LinkedIn data-retention requirements before enabling the permanent archive.
