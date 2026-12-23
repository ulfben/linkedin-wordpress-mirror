# LinkedIn WordPress Mirror

[![Tests](https://github.com/ulfben/linkedin-wordpress-mirror/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/ulfben/linkedin-wordpress-mirror/actions/workflows/test.yml)
[![CodeQL](https://github.com/ulfben/linkedin-wordpress-mirror/actions/workflows/github-code-scanning/codeql/badge.svg?branch=main)](https://github.com/ulfben/linkedin-wordpress-mirror/actions/workflows/github-code-scanning/codeql)

Our department has accumulated years of news, student achievements, event announcements and other material on LinkedIn. Social media is great for reaching people, but I'd rather not entrust our institutional memory to somebody else's platform.

So I built a tool to bring it home.

LinkedIn WordPress Mirror imports an organisation's LinkedIn posts into WordPress, complete with locally stored images, formatted text, video embeds and original publication dates. It can both keep up with new posts and work through years of existing content.

It only imports posts from LinkedIn pages you administer, through LinkedIn's official API. No scraping.

It's currently running at the Department of Game Design at Uppsala University, where we're using it to recover our LinkedIn back catalogue.

**[See the results on our website!](https://game.speldesign.uu.se/tag/linkedin/)**

## What it does

- Imports original public posts from your organisation, and reshares with 200 characters or more of their own text, marked for review. Shorter reshares are skipped and listed by `report` so you can fetch one.
- Preserves text, paragraphs, line breaks, hashtags and organisation mentions, with square brackets escaped so imported text can't become a WordPress shortcode.
- Resolves shortened links, retrieves descriptive page titles and strips tracking parameters.
- Turns YouTube links into native, responsive WordPress embeds.
- Downloads images into the WordPress Media Library, preserving their order and using the first as the featured image.
- Creates editable Gutenberg posts with their original publication dates and a link back to LinkedIn.
- Saves everything as Pending Review posts, under **Posts → Pending**, so you get to look it over before publishing.
- Queues the valid posts in a batch even when LinkedIn cannot return another one, and records each rejected post with a reason and how often it was seen.
- Retries a failed import with growing gaps, stops after five attempts, and lets you retry a failed job by its LinkedIn URN.
- Blocks a post whose image LinkedIn keeps reporting unavailable, with the image and status as the reason, until you retry it.
- Reports what became of every post it has seen — imported, waiting, failed, blocked, rejected or skipped — and groups the rejection and skip reasons, so you can tell how complete the archive is.
- Fetches one chosen post by its LinkedIn URN, including a post LinkedIn rejected or an imported post that was later deleted or trashed.
- Compares the queue with WordPress read-only, listing imports that are missing, in the trash, reassigned to another source, or present in WordPress but absent from the queue.

You can safely run the importer repeatedly. It keeps track of what it has imported, recovers from interrupted imports and avoids creating duplicate posts or attachments. It also recognises posts from previous imports that contain a link to the original LinkedIn post.

## How it works

LinkedIn API access is awkward, so we let [Make](https://www.make.com/) deal with that. Everything else happens on our own server.

```mermaid
flowchart LR
    L[LinkedIn] -->|Post and image metadata| M[Make]
    M -->|Metadata| P[Python + SQLite]
    P -->|Missing image references| M
    L -->|Image downloads| P
    P -->|WP-CLI| WP[WordPress]
```

Make is essentially an authenticated API bridge. It fetches post and image metadata and hands it over to a small Python service on our server. The service downloads the images, formats the content, manages the import queue and talks to WordPress locally through WP-CLI.

This also makes the whole operation rather cheap. A live batch of 20 posts consumed just 10 Make credits. There's no CustomJS, no AI processing and no need to push megabytes of image data through Make.

The aim is to run comfortably within Make's free plan, even when importing a substantial back catalogue. Actual credit consumption depends on the number of image batches and the behaviour of the LinkedIn connector.

## A few details

Getting content out of LinkedIn is one thing. Turning it into halfway decent WordPress posts is another.

- **Mentions:** Organisation mentions link back to their LinkedIn pages. Personal mentions are rendered as plain names, and the long lists of tagged people often found at the end of LinkedIn posts are omitted by default. You can disable this behaviour.
- **Links:** LinkedIn's shortened URLs are expanded, and the destination page's title is used where available.
- **Images:** Images are stored locally, not hotlinked to LinkedIn. Each image links to its full-size version.
- **Titles:** Post titles are derived from the opening lines of the original text.
- **Dates:** Posts retain their original publication dates, rather than the date they were imported.
- **Recovery:** An independent Make scenario can renew expired image download URLs and recover unfinished imports, even when there are no new LinkedIn posts.
- **Fetching one post:** A Make scenario collects posts requested with `sudo linkedin-wordpress-mirror fetch`. Run it by hand when you need one post back.

Once a post has been successfully imported, the importer retains its LinkedIn identifier and WordPress post ID, but discards the temporary content and download URLs.

## Running it yourself

You'll need:

- A Linux server with Python 3.11 or later, WP-CLI and your WordPress site, behind HTTPS.
- A Make account. The free plan is enough.
- A LinkedIn account that is an admin of your organisation's page.

The importer itself uses only the Python standard library.

The repository includes:

- Make blueprints for routine imports, recovery of interrupted jobs, and fetching requested posts.
- A Python service for receiving, queuing and processing imports.

See the [deployment instructions](docs/deployment.md) for the full setup,
[configuration](docs/configuration.md) for every environment variable,
[troubleshooting](docs/troubleshooting.md) for common failures, and
[security](SECURITY.md) for the bridge token and network setup.

The [roadmap](docs/roadmap.md) says what the project is meant to be, how it is developed and what comes next.

## Tests

Run the test suite:

```sh
python -m unittest discover -s tests -v
```

The tests use synthetic LinkedIn data and a fake WordPress adapter, so you don't need any external services or credentials. They cover text formatting, mentions, redirects, media formats, multi-image ordering, authentication, queue recovery and retrying failed imports without creating duplicates.
The separate WordPress integration job also re-imports a requested post without duplicating its image and checks that `reconcile` reports differences without changing either side.

See [CONTRIBUTING.md](CONTRIBUTING.md) for setting up the development tools, running all the checks and what a pull request needs.

The Make blueprints are checked into the repository. If you need to regenerate them:

```sh
python make/build_blueprints.py
```

## Status

Early days, but already in production on our own server, working its way through several years of LinkedIn posts. It's working rather well.

## How this project uses AI

I use AI tools to build and maintain this project, and I want to be open about which ones and for what. I design it, review every change and decide what gets merged.

- **ChatGPT** helped me write the original implementation.
- **deepseek-v4.1-flash**, running through the Codex CLI, reviewed the repository and writes changes from the [roadmap](docs/roadmap.md).
- **Claude**, through Claude Code, writes the task briefs for those changes and checks each pull request before I review it.

Commits and pull requests name the model that wrote them.

## Related projects

[wp-static-archive](https://github.com/ulfben/wp-static-archive) - a tool for turning WordPress sites into self-contained static websites. Another project born out of wanting to preserve our institutional history without depending on the software or platforms it was originally published on.
