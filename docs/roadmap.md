# Roadmap

What LinkedIn WordPress Mirror is meant to be, the steps that got it here,
and what comes next. Only steps that change what the tool does, or how far
you can trust it, are listed. Smaller fixes are in the
[pull requests](https://github.com/ulfben/linkedin-wordpress-mirror/pulls?q=is%3Apr+is%3Amerged).

## What it is meant to be

An organisation's own copy of what it has posted on LinkedIn, on a website it
controls. These decisions follow from that, and new work is measured against
them:

- **A person publishes.** Everything waits for review.
- **An editor's work is never overwritten.** The importer only finishes a
  draft it can prove it started.
- **Nothing goes missing in silence.** A post that can't be imported is
  recorded with the reason, and one bad post can't stop the others.
- **Content from LinkedIn is untrusted.** It must not be able to run
  anything in WordPress, or make the server fetch internal addresses.
- **Our own server does the work.** Make only fetches from LinkedIn, which
  keeps the cost low and that dependency small.
- **Few moving parts.** The importer runs on Python's standard library,
  SQLite and WP-CLI.

## How it is developed

AI models write most of the code
([which ones, and for what](../README.md#how-this-project-uses-ai)). That
makes these rules matter more:

- A person decides what gets built and merges every change.
- A fix comes with a test that fails without it.
- CI must pass before a merge, including an import into a real WordPress.
- The code is read before it is merged, not only tested, and by a different
  model than the one that wrote it.
- Every commit names the model that wrote it.

## Done

- [x] **Others can set it up.** Guides for Make, deployment, configuration,
      troubleshooting and security.
      [#1](https://github.com/ulfben/linkedin-wordpress-mirror/pull/1),
      [#24](https://github.com/ulfben/linkedin-wordpress-mirror/pull/24)
- [x] **Every change is checked automatically.** Linting, types, security
      checks and tests on each supported Python version
      ([#3](https://github.com/ulfben/linkedin-wordpress-mirror/pull/3)),
      then against a real WordPress and database
      ([#34](https://github.com/ulfben/linkedin-wordpress-mirror/pull/34)).
- [x] **One bad post can't stop the rest.** Posts are queued independently
      ([#6](https://github.com/ulfben/linkedin-wordpress-mirror/pull/6)),
      failing jobs stop after five attempts
      ([#7](https://github.com/ulfben/linkedin-wordpress-mirror/pull/7)),
      and a temporary LinkedIn outage doesn't block a post
      ([#51](https://github.com/ulfben/linkedin-wordpress-mirror/pull/51)).
- [x] **Imported text can't act on the site or the server.** Shortcodes are
      escaped in text, links and images
      ([#9](https://github.com/ulfben/linkedin-wordpress-mirror/pull/9),
      [#30](https://github.com/ulfben/linkedin-wordpress-mirror/pull/30),
      [#55](https://github.com/ulfben/linkedin-wordpress-mirror/pull/55)),
      and page titles are never fetched from internal addresses
      ([#14](https://github.com/ulfben/linkedin-wordpress-mirror/pull/14)).
- [x] **Interrupted imports recover without duplicates or overwrites.**
      Posts and images are recognised by their LinkedIn identity
      ([#37](https://github.com/ulfben/linkedin-wordpress-mirror/pull/37)),
      and drafts the importer didn't start are left alone
      ([#49](https://github.com/ulfben/linkedin-wordpress-mirror/pull/49)).
- [x] **Upgrades keep the queue.** Database changes are versioned migrations,
      tested from every earlier version.
      [#40](https://github.com/ulfben/linkedin-wordpress-mirror/pull/40),
      [#50](https://github.com/ulfben/linkedin-wordpress-mirror/pull/50)
- [x] **The deployment is locked down.** The service can't change its own
      code, and can write only where it needs to.
      [#42](https://github.com/ulfben/linkedin-wordpress-mirror/pull/42)
- [x] **You can see what happened.** `doctor` checks the setup
      ([#45](https://github.com/ulfben/linkedin-wordpress-mirror/pull/45)),
      `status` explains why a post is waiting
      ([#46](https://github.com/ulfben/linkedin-wordpress-mirror/pull/46)),
      and `report` accounts for every post seen
      ([#47](https://github.com/ulfben/linkedin-wordpress-mirror/pull/47)).

## Before 1.0

- [x] **Fetch a chosen post.** Ask for one post by its LinkedIn URN, to
      recover a rejected or deleted one without starting the import over.
      [#62](https://github.com/ulfben/linkedin-wordpress-mirror/pull/62)
- [x] **Compare the queue with WordPress.** List what differs after a restore
      or a deletion. It only reports: an editor may have deleted a draft on
      purpose, so nothing is imported again unless someone asks for it.
      [#62](https://github.com/ulfben/linkedin-wordpress-mirror/pull/62)
- [x] **Run it like any other command.** `sudo linkedin-wordpress-mirror`
      reads the service settings, adopts the worker's user and groups, and
      gives up root before doing any work.
      [#63](https://github.com/ulfben/linkedin-wordpress-mirror/pull/63)
- [x] **Imports wait for review.** Finished imports become Pending Review
      posts, so bulk publishing keeps their original dates.
      [#65](https://github.com/ulfben/linkedin-wordpress-mirror/pull/65)
- [x] **Import reshares that say something.** Accept reshares with 200
      characters or more of their own text, marked for review, and list the
      rest so one can be fetched.
      [#68](https://github.com/ulfben/linkedin-wordpress-mirror/pull/68)
- [ ] **A trial on our own site.** The version to be released first imports
      real posts there for several nights.
- [ ] **A tagged release.** A changelog, and install and upgrade instructions
      that use the tag.

## Under consideration

Each of these needs a decision first.

- **Follow edits made on LinkedIn.** Today the first import is kept. Updating
  it must not overwrite an editor's work.
- **Import a post whose image is gone for good,** with a visible note in the
  draft. Today the post is blocked until someone looks at it.
- **Report content that is left out,** such as native videos and documents.
