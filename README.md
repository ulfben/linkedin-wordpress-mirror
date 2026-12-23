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

- **Text:** keeps paragraphs, hashtags and mentions of organisations. Lists of tagged people at the end of a post are left out, unless you want them.
- **Links:** replaces LinkedIn's shortened links with the real address and the page's title. YouTube links become video players.
- **Images:** saves them in the WordPress Media Library, in order, with the first as the featured image.
- **Dates:** posts keep their original publication dates.
- **Review:** every post waits under **Posts → Pending** until you publish it, as an ordinary block post with a link back to LinkedIn.
- **Reshares:** imports those where your organisation wrote at least 200 characters of its own, and lists the rest.
- **Nothing lost, nothing twice:** failed imports are tried again, one bad post doesn't stop the others, and running it again creates no duplicates. A report shows what became of every post.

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

Make fetches post and image metadata and hands it to a small Python service on our server. The service downloads the images, formats the content, keeps the queue and creates the posts through WP-CLI.

This also makes it cheap: our nightly runs have cost between 10 and 30 Make credits each, depending on the number of images. There's no AI processing, and no image data passes through Make.

## Running it yourself

You'll need:

- A Linux server that runs your WordPress site over HTTPS, with Python 3.11 or later, WP-CLI and `sudo` access.
- A [Make](https://www.make.com/) account. The free plan is enough to start.
- A LinkedIn account that is an admin of your organisation's page.

Then:

1. [Install the importer](docs/deployment.md) on the server.
2. [Set up Make](docs/make.md) to send it your posts.
3. [Review and publish](docs/usage.md) what arrives.

Setting it up with an AI assistant? Point it to [AGENTS.md](AGENTS.md).

There are also pages on [settings](docs/configuration.md), [troubleshooting](docs/troubleshooting.md) and [security](SECURITY.md). The [roadmap](docs/roadmap.md) says where the project is going, and [CONTRIBUTING](CONTRIBUTING.md) how to work on it.

## Status

Early days, but already in production on our own server, working its way through several years of LinkedIn posts. It's working rather well.

## How this project uses AI

I use AI tools to build and maintain this project, and I want to be open about which ones and for what. I design it, review every change and decide what gets merged.

- **ChatGPT** helped me write the original implementation.
- **deepseek-v4.1-flash**, running through the Codex CLI, reviewed the repository and writes changes from the [roadmap](docs/roadmap.md).
- **Claude**, through Claude Code, writes the task briefs for those changes, checks each pull request before I review it, and writes documentation.

Commits and pull requests name the model that wrote them.

## Related projects

[wp-static-archive](https://github.com/ulfben/wp-static-archive) - a tool for turning WordPress sites into self-contained static websites. Another project born out of wanting to preserve our institutional history without depending on the software or platforms it was originally published on.
