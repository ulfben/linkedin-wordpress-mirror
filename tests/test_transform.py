import unittest
from datetime import UTC, datetime
from unittest.mock import patch

from linkedin_mirror.images import image_extension
from linkedin_mirror.links import resolve_link, resolve_url
from linkedin_mirror.model import ImageRef, parse_post
from linkedin_mirror.page_titles import fetch_html, public_address
from linkedin_mirror.render import Attachment, embed_youtube_links, paragraph_block, render_post, youtube_video_url
from linkedin_mirror.text import parse_little

ORG = "urn:li:organization:12345"
OTHER_ORG = "urn:li:organization:54321"
URN = "urn:li:share:1000000000000000000"
IMAGE = "urn:li:image:ExampleA"


def raw_post(urn=URN, commentary="A post", images=(), **extra):
    raw = {
        "id": urn,
        "author": ORG,
        "visibility": "PUBLIC",
        "lifecycleState": "PUBLISHED",
        "publishedAt": 1669550430000,
        "commentary": commentary,
    }
    if len(images) == 1:
        raw["content"] = {"media": {"id": images[0], "altText": "First image"}}
    elif images:
        raw["content"] = {"multiImage": {"images": [{"id": urn} for urn in images]}}
    raw.update(extra)
    return raw


class TransformTests(unittest.TestCase):
    def test_extracts_supported_media_and_accepts_reshares(self):
        self.assertEqual(parse_post(raw_post(images=(IMAGE,)), ORG).images, (ImageRef(IMAGE, "First image"),))
        multi = parse_post(raw_post(images=(IMAGE, "urn:li:image:ExampleB", "urn:li:video:3")), ORG)
        self.assertEqual([image.urn for image in multi.images], [IMAGE, "urn:li:image:ExampleB"])
        self.assertEqual(parse_post(raw_post(images=("urn:li:video:3",)), ORG).images, ())
        self.assertFalse(parse_post(raw_post(), ORG).is_reshare)
        reshare = parse_post({**raw_post(), "reshareContext": {"parent": "urn:li:share:5"}}, ORG)
        self.assertTrue(reshare.is_reshare)
        self.assertEqual(reshare.commentary, "A post")
        self.assertIsNone(
            parse_post({**raw_post(author=OTHER_ORG), "reshareContext": {"parent": "urn:li:share:5"}}, ORG)
        )
        self.assertIsNone(
            parse_post({**raw_post(visibility="PRIVATE"), "reshareContext": {"parent": "urn:li:share:5"}}, ORG)
        )
        self.assertEqual(parse_post(raw_post(), ORG).published_at, datetime.fromtimestamp(1669550430, UTC))

    def test_null_optional_media_fields_mean_no_images(self):
        for content in (
            {"multiImage": None},
            {"multiImage": {"images": None}},
            {"multiImage": {"images": []}},
            {"media": None},
        ):
            with self.subTest(content=content):
                post = parse_post({**raw_post(), "content": content}, ORG)
                self.assertEqual(post.images, ())

    def test_little_and_blank_lines(self):
        self.assertEqual(
            parse_little(r"@[Example](urn:li:person:123) {hashtag|\#|dev} \(one\) dPJ\_u4ki"),
            "Example #dev (one) dPJ_u4ki",
        )
        self.assertEqual(
            parse_little(r"\@[Name](urn:li:person:1) @[A\] B](urn:li:person:2)"), "@[Name](urn:li:person:1) A] B"
        )
        post = parse_post(raw_post(commentary="Svenska & <text>\nNext line\n\u00a0\n   \nNästa stycke"), ORG)
        title, html, featured = render_post(post, [], resolver=lambda url: url)
        self.assertEqual(title, "Svenska & <text>")
        self.assertIn("Svenska &amp; &lt;text&gt;<br />Next line", html)
        self.assertIn("<!-- /wp:paragraph -->\n\n<!-- wp:paragraph -->\n<p>Nästa stycke", html)
        self.assertIsNone(featured)
        self.assertNotIn("\\n", html)

    def test_square_brackets_in_text_and_labels_are_not_shortcodes(self):
        commentary = r"Try [gallery] with @[\[Alice\]](urn:li:person:friend) at https://example.test/[x]"
        post = parse_post(raw_post(commentary=commentary), ORG)
        _, html, _ = render_post(post, [], resolver=lambda url: (url, "A [page]"))
        self.assertIn("Try &#91;gallery&#93;", html)
        self.assertIn("Alice", html)
        self.assertIn("&#91;Alice&#93;", html)
        self.assertIn("A &#91;page&#93;", html)
        self.assertIn('href="https://example.test/%5Bx%5D"', html)
        self.assertNotIn("Try [gallery]", html)

    def test_square_brackets_in_link_urls_are_percent_encoded(self):
        post = parse_post(
            raw_post(commentary="See https://example.test/[gallery] and https://example.test/a?x=1&y=2[b]"), ORG
        )
        _, html, _ = render_post(post, [], resolver=lambda url: (url, url))
        self.assertIn('href="https://example.test/%5Bgallery%5D"', html)
        self.assertNotIn('href="https://example.test/[gallery]"', html)
        self.assertIn('href="https://example.test/a?x=1&amp;y=2%5Bb%5D"', html)

    def test_square_brackets_in_image_alt_and_urls_are_not_shortcodes(self):
        post = parse_post(
            raw_post(images=(IMAGE,), content={"media": {"id": IMAGE, "altText": "A [gallery] caption"}}),
            ORG,
        )
        attachment = Attachment(IMAGE, 42, "https://example.test/a[gallery].jpg?x=1&y=2")
        _, html, _ = render_post(post, [attachment])
        self.assertIn('alt="A &#91;gallery&#93; caption"', html)
        self.assertIn('href="https://example.test/a%5Bgallery%5D.jpg?x=1&amp;y=2"', html)
        self.assertIn('src="https://example.test/a%5Bgallery%5D.jpg?x=1&amp;y=2"', html)
        self.assertNotIn("[gallery]", html)

    def test_organization_links_and_person_tag_omission(self):
        commentary = (
            "Organized by @[Science & Games](urn:li:organization:123) and @[Alex Example](urn:li:person:friend).\n\n"
            "Welcome!\n\n@[One Person](urn:li:person:one) @[Another Person](urn:li:person:two)"
        )
        post = parse_post(raw_post(commentary=commentary), ORG)
        _, html, _ = render_post(post, [])
        self.assertIn('<a href="https://www.linkedin.com/company/123/">Science &amp; Games</a>', html)
        self.assertIn("and Alex Example.", html)
        self.assertNotIn("One Person", html)
        self.assertNotIn("Another Person", html)
        self.assertNotIn("urn:li:person", html)
        _, retained, _ = render_post(post, [], omit_trailing_people=False)
        self.assertIn("One Person Another Person", retained)

    def test_person_mentions_in_substantive_paragraphs_and_mixed_lists(self):
        for paragraph in [
            "Thanks @[Alex](urn:li:person:a)",
            "@[Alex](urn:li:person:a) @[Org](urn:li:organization:123)",
            r"\@[Alex](urn:li:person:a)",
        ]:
            post = parse_post(raw_post(commentary="Body\n\n" + paragraph), ORG)
            _, html, _ = render_post(post, [])
            self.assertIn("Alex", html)

    def test_escaped_person_identifiers_in_trailing_tag_lists(self):
        commentary = (
            "Body with @[Someone](urn:li:person:inside\\_text).\n\n"
            r"@[First Tag](urn:li:person:opaque\_identifier) @[Second Tag](urn:li:person:another-\_) "
        )
        post = parse_post(raw_post(commentary=commentary), ORG)
        _, html, _ = render_post(post, [])
        self.assertIn("Body with Someone.", html)
        self.assertNotIn("First Tag", html)
        self.assertNotIn("Second Tag", html)

    def test_short_heading_includes_descriptive_next_line(self):
        post = parse_post(
            raw_post(commentary="Join us!\nSUBSTITUTE LECTURER IN GAME DESIGN\nhttps://example.test/job"), ORG
        )
        title, html, _ = render_post(post, [])
        self.assertEqual(title, "Join us! – SUBSTITUTE LECTURER IN GAME DESIGN")
        self.assertIn("Join us!<br />SUBSTITUTE LECTURER IN GAME DESIGN", html)
        link_post = parse_post(raw_post(commentary="Read more\nhttps://example.test/long-news-address"), ORG)
        self.assertEqual(render_post(link_post, [])[0], "Read more")

    def test_reshare_title_and_editor_note(self):
        post = parse_post(
            {**raw_post(commentary="Shared news with our own take."), "reshareContext": {"parent": "urn:li:share:5"}},
            ORG,
        )
        title, html, featured = render_post(post, [], resolver=lambda url: url)
        self.assertEqual(title, "Reshare: Shared news with our own take.")
        self.assertIsNone(featured)
        first_block, rest = html.split("\n\n", 1)
        self.assertEqual(
            first_block,
            "<!-- wp:paragraph -->\n<p>Reshare: see "
            f'<a href="https://www.linkedin.com/feed/update/{URN}/">the shared post on LinkedIn</a>. '
            'Remove this line and "Reshare:" in the title before publishing.</p>\n<!-- /wp:paragraph -->',
        )
        self.assertIn("Shared news with our own take.", rest)
        self.assertTrue(html.endswith("Originally posted on LinkedIn</a></em></p>\n<!-- /wp:paragraph -->"))
        plain_title, plain_html, _ = render_post(parse_post(raw_post(commentary="A plain post."), ORG), [])
        self.assertEqual(plain_title, "A plain post.")
        self.assertNotIn("Remove this line", plain_html)

    def test_reshare_title_keeps_the_whole_title_within_the_limit(self):
        long_text = " ".join(["heading"] * 30)
        post = parse_post({**raw_post(commentary=long_text), "reshareContext": {"parent": "urn:li:share:5"}}, ORG)
        title, _, _ = render_post(post, [])
        self.assertTrue(title.startswith("Reshare: "))
        self.assertTrue(title.endswith("…"))
        self.assertLessEqual(len(title.removesuffix("…")), 100)
        self.assertLessEqual(len(title), 101)
        single_word = parse_post(
            {**raw_post(commentary="a" * 200), "reshareContext": {"parent": "urn:li:share:5"}}, ORG
        )
        word_title, _, _ = render_post(single_word, [])
        self.assertTrue(word_title.startswith("Reshare: a"))
        self.assertLessEqual(len(word_title.removesuffix("…")), 100)

    def test_url_resolution_and_tracking(self):
        calls = []

        def fetch(url, timeout):
            calls.append(url)
            return None, (
                '<link rel="canonical" href="https://www.linkedin.com">'
                '<a href="https://example.test/registration?utm_source=li&amp;event=42" '
                'data-tracking-control-name="external_url_click">Continue</a>'
            )

        result = resolve_url("https://lnkd.in/test", fetch=fetch)
        self.assertEqual(result, "https://example.test/registration?event=42")
        self.assertEqual(calls, ["https://lnkd.in/test"])
        self.assertEqual(resolve_url("https://lnkd.in/failed", fetch=lambda *_: (None, "")), "https://lnkd.in/failed")
        post = parse_post(
            raw_post(
                commentary="(<https://example.test/page?a=1&utm_source=li&b=2>) https://example.test/wiki/Topic_(game)."
            ),
            ORG,
        )
        _, html, _ = render_post(post, [])
        self.assertIn(
            'href="https://example.test/page?a=1&amp;b=2">https://example.test/page?a=1&amp;utm_source=li&amp;b=2</a>',
            html,
        )
        self.assertIn('href="https://example.test/wiki/Topic_(game)">https://example.test/wiki/Topic_(game)</a>.', html)

    def test_expanded_link_uses_page_headline_and_clean_final_url(self):
        short = "https://lnkd.in/test"
        initial = "https://example.test/old?utm_source=linkedin"
        final = "https://example.test/article?item=2"
        calls = []

        def page_fetch(url, timeout):
            calls.append(url)
            if len(calls) == 1:
                return "/article?item=2&utm_source=redirect", ""
            return None, (
                '<title>Site title</title><meta property="og:title" content="Social title">'
                "<h1>Games &amp; Innovation <span>2026</span></h1>"
            )

        def resolver(url):
            return resolve_link(url, fetch=lambda *_: (initial, ""), page_fetch=page_fetch)

        post = parse_post(raw_post(commentary=f"Read more: {short}. https://example.test/direct"), ORG)
        _, html, _ = render_post(post, [], resolver=resolver)
        self.assertIn(f'<a href="{final}">Games &amp; Innovation 2026</a>.', html)
        self.assertIn('<a href="https://example.test/direct">https://example.test/direct</a>', html)
        self.assertEqual(calls, ["https://example.test/old", final + "&utm_source=redirect"])

    def test_expanded_link_fallbacks(self):
        short = "https://lnkd.in/test"
        target = "https://example.test/article"

        def fetch(*_):
            return target, ""

        for html, label in [
            ("<meta property='og:title' content='Shared &amp; useful'>", "Shared & useful"),
            ("<title>Document title</title>", "Document title"),
            ("", target),
        ]:
            self.assertEqual(
                resolve_link(short, fetch=fetch, page_fetch=lambda *_, body=html: (None, body)), (target, label)
            )
        self.assertEqual(
            resolve_link(short, fetch=fetch, page_fetch=lambda *_: ("file:///etc/passwd", "")), (target, target)
        )
        self.assertEqual(resolve_link(short, fetch=lambda *_: (None, "")), (short, short))

    def test_error_page_titles_use_the_destination_as_the_link_label(self):
        short = "https://lnkd.in/test"
        target = "https://example.test/article"

        for title in ("An error has occurred - Uppsala University", "Page not found | Example", "Just a moment..."):
            with self.subTest(title=title):
                html = f"<title>{title}</title>"
                self.assertEqual(
                    resolve_link(short, fetch=lambda *_: (target, ""), page_fetch=lambda *_, body=html: (None, body)),
                    (target, target),
                )

    def test_article_titles_that_mention_errors_keep_their_title(self):
        short = "https://lnkd.in/test"
        target = "https://example.test/article"
        html = "<title>Error Handling in Unity</title>"

        self.assertEqual(
            resolve_link(short, fetch=lambda *_: (target, ""), page_fetch=lambda *_: (None, html)),
            (target, "Error Handling in Unity"),
        )

    def test_ordinary_page_titles_still_become_link_labels(self):
        short = "https://lnkd.in/test"
        target = "https://example.test/article"
        html = "<title>Game Development at Uppsala University</title>"

        self.assertEqual(
            resolve_link(short, fetch=lambda *_: (target, ""), page_fetch=lambda *_: (None, html)),
            (target, "Game Development at Uppsala University"),
        )

    def test_link_resolution_has_a_per_link_limit_and_a_post_budget(self):
        clock = [0.0]
        deadlines = []

        def fake_resolve(value, deadline=None):
            deadlines.append(deadline)
            clock[0] += 5
            return value, value

        commentary = " ".join(f"https://lnkd.in/x{index}" for index in range(8))
        post = parse_post(raw_post(commentary=commentary), ORG)
        with (
            patch("linkedin_mirror.links.monotonic", side_effect=lambda: clock[0]),
            patch("linkedin_mirror.links.resolve_link", side_effect=fake_resolve),
            self.assertLogs("linkedin_mirror.links", level="WARNING") as logs,
        ):
            _, html, _ = render_post(post, [])
        self.assertEqual(deadlines, [5.0, 10.0, 15.0, 20.0, 25.0, 30.0])
        self.assertEqual(len(logs.output), 1)
        self.assertIn("30 second budget", logs.output[0])
        self.assertIn("https://lnkd.in/x7", html)

    def test_page_fetch_refuses_non_public_addresses(self):
        for address in (
            "127.0.0.1",
            "192.168.1.1",
            "169.254.169.254",
            "::1",
            "::ffff:10.0.0.1",
            "224.0.0.1",
            "2002:808:808::1",
            "2001:0:4136:e378:8000:63bf:3fff:fdd2",
            "64:ff9b::808:808",
            "64:ff9b:1::808:808",
        ):
            self.assertFalse(public_address(address))
        self.assertTrue(public_address("8.8.8.8"))
        self.assertTrue(public_address("2606:4700:4700::1111"))
        with (
            patch("linkedin_mirror.page_titles.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 443))]),
            patch("linkedin_mirror.page_titles.socket.socket") as connect,
        ):
            with self.assertRaises(OSError):
                fetch_html("https://example.test/", 1)
            connect.assert_not_called()

    def test_youtube_links_render_as_native_embed_blocks(self):
        post = parse_post(
            raw_post(
                commentary=(
                    "Watch the talk: https://youtu.be/Example0123?t=42\n\n"
                    "https://www.youtube.com/watch?v=Example0456&feature=youtu.be"
                )
            ),
            ORG,
        )
        _, html, _ = render_post(post, [], resolver=lambda url: url)
        self.assertIn(paragraph_block("Watch the talk:"), html)
        self.assertEqual(html.count("<!-- wp:embed "), 2)
        self.assertIn('"url":"https://www.youtube.com/watch?v=Example0123\\u0026t=42"', html)
        self.assertIn('"type":"video","providerNameSlug":"youtube","responsive":true', html)
        self.assertIn(
            'class="wp-block-embed is-type-video is-provider-youtube wp-block-embed-youtube '
            'wp-embed-aspect-16-9 wp-has-aspect-ratio"',
            html,
        )
        self.assertIn(
            '<div class="wp-block-embed__wrapper">\nhttps://www.youtube.com/watch?v=Example0123&amp;t=42\n</div>', html
        )
        self.assertNotIn("feature=youtu.be", html)

    def test_resolved_youtube_links_and_inline_text(self):
        short = "https://lnkd.in/test"
        video = "https://www.youtube.com/watch?v=Example0123"

        def resolver(url):
            return (video, "Video title") if url == short else (url, url)

        post = parse_post(raw_post(commentary=f"Watch here:\n{short}\n\nSee {short} to learn more."), ORG)
        _, html, _ = render_post(post, [], resolver=resolver)
        self.assertIn(paragraph_block("Watch here:"), html)
        self.assertIn(paragraph_block(f'See <a href="{video}">Video title</a> to learn more.'), html)
        self.assertEqual(html.count("<!-- wp:embed "), 2)
        self.assertEqual(embed_youtube_links(html), html)

    def test_existing_youtube_link_migration_preserves_other_blocks(self):
        original = (
            paragraph_block(
                'Watch now: <a href="https://www.youtube.com/watch?v=Example0123&amp;feature=youtu.be">Video</a>  '
            )
            + "\n\n"
            + paragraph_block('<a href="https://example.test/">Other link</a>')
        )
        converted = embed_youtube_links(original)
        self.assertIn(paragraph_block("Watch now:"), converted)
        self.assertIn(paragraph_block('<a href="https://example.test/">Other link</a>'), converted)
        self.assertEqual(converted.count("<!-- wp:embed "), 1)
        self.assertEqual(embed_youtube_links(converted), converted)

    def test_only_real_youtube_video_urls_become_embeds(self):
        for url in (
            "https://youtube.com.evil.example/watch?v=Example0123",
            "https://youtube.com/@example",
            "https://www.youtube.com/watch?v=invalid",
            "https://person@youtube.com/watch?v=Example0123",
        ):
            self.assertIsNone(youtube_video_url(url))
        self.assertEqual(
            youtube_video_url("https://www.youtube.com/shorts/Example0123"),
            "https://www.youtube.com/watch?v=Example0123",
        )

    def test_full_size_linked_image_blocks_and_order(self):
        post = parse_post(raw_post(images=(IMAGE, "urn:li:image:ExampleB")), ORG)
        first = Attachment(IMAGE, 42, "https://example.test/a.jpg?x=1&y=2")
        second = Attachment("urn:li:image:ExampleB", 43, "https://example.test/b.png")
        _, html, featured = render_post(post, [first, second])
        self.assertEqual(featured, 42)
        self.assertIn('"id":42,"sizeSlug":"full","linkDestination":"media"', html)
        self.assertIn(
            '<a href="https://example.test/a.jpg?x=1&amp;y=2"><img src="https://example.test/a.jpg?x=1&amp;y=2"', html
        )
        self.assertLess(html.index("wp-image-42"), html.index("wp-image-43"))
        self.assertTrue(html.endswith("Originally posted on LinkedIn</a></em></p>\n<!-- /wp:paragraph -->"))
        with self.assertRaises(ValueError):
            render_post(post, [second, first])
        with self.assertRaises(ValueError):
            render_post(post, [first])

    def test_file_signatures(self):
        for sample, expected in [
            (b"\xff\xd8\xff", "jpg"),
            (b"\x89PNG\r\n\x1a\n", "png"),
            (b"GIF89a", "gif"),
            (b"RIFF0000WEBP", "webp"),
            (b"0000ftypavif", "avif"),
        ]:
            self.assertEqual(image_extension(sample), expected)
        with self.assertRaises(ValueError):
            image_extension(b"<html>")
