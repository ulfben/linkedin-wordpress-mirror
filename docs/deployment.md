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

## 3. Configure the Make bridge

Import `make/acquisition.blueprint.json` into a separate scenario. Select the same LinkedIn connection on the watch module and both batch API modules. Choose your organization, and set the poll limit, initially one for a single-post test. The built-in API version in the template must be supported by your LinkedIn connection; review it periodically.

In both HTTP modules, replace `https://example.invalid/linkedin-mirror` with your actual TLS endpoint and replace the `REPLACE_WITH_MIRROR_TOKEN` placeholder with the private token. Do not share or commit your configured blueprint. Verify the HTTP mappings in Make and keep both scenarios unscheduled during testing.

The acquisition scenario performs the following operations:

1. Watches up to 20 posts and aggregates their URNs.
2. Uses `GET /rest/posts?ids=List(...)` through the LinkedIn connection. It supplies the requested URNs and batch result to `/prepare` so missing or partially failed lookups will be reported instead of silently dropped.
3. `/prepare` validates organization, visibility, content and source IDs, queues original posts and returns batches of missing image URNs. Text-only jobs immediately become ready.
4. Make retrieves signed URLs through the LinkedIn Images API in batches and supplies results to `/images`. Jobs become ready when all images have valid URLs. The Python worker downloads the actual media and creates the draft.

Import `make/recovery.blueprint.json` for an independent recovery run. It calls `/prepare` with an empty post result and fetches fresh download URLs for every pending job that needs them, including jobs from an earlier failed execution. Set its linked account, endpoint, API version and token in the same way. It can run independently even if there are no new LinkedIn posts.

## 4. Validate before scheduling

- Confirm Make can perform batch post and image requests using its existing LinkedIn connection. Inspect its actual body mappings and check the receiver's response counts.
- Run one text-only post, one single-image post, one multi-image post, and one reshare. Repeat an already imported post and inspect the server queue and WordPress. Confirm actual creation date, category, tag, body, mention links, ordered full-size linked images and featured image. If earlier test drafts use the same source, the importer recognizes the existing source and avoids an extra draft; resolve test records deliberately before backfilling.
- Confirm WordPress can reopen and validate each block, and verify recovery from a WordPress or image download error without a duplicate attachment or post. A live test deliberately stopped after queuing a three-image post. The independent recovery run supplied all three image URLs, and the worker created one draft in the correct image order. Replaying the acquisition left the draft and attachments unchanged. The importer recognizes objects by deterministic source metadata, slug or a matching attribution at the end of the text, but a crash inside WordPress itself could still leave an unreferenced file on disk.
- Measure real Make credit consumption across a five- or twenty-post batch before assuming the free-plan budget.
- Resolve the LinkedIn data-retention requirements before enabling the permanent archive.
