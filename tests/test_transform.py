from datetime import datetime, timezone
import unittest

from linkedin_mirror.model import ImageRef, Post, parse_post
from linkedin_mirror.transform import Attachment, image_extension, parse_little, render_post, resolve_url


ORG = "urn:li:organization:12345"
URN = "urn:li:share:1000000000000000000"
IMAGE = "urn:li:image:ExampleA"


def raw_post(urn=URN, commentary="A post", images=()):
    raw = {"id": urn, "author": ORG, "visibility": "PUBLIC", "lifecycleState": "PUBLISHED",
           "publishedAt": 1669550430000, "commentary": commentary}
    if len(images) == 1:
        raw["content"] = {"media": {"id": images[0], "altText": "First image"}}
    elif images:
        raw["content"] = {"multiImage": {"images": [{"id": urn} for urn in images]}}
    return raw


class TransformTests(unittest.TestCase):
    def test_extracts_supported_media_and_skips_reshares(self):
        self.assertEqual(parse_post(raw_post(images=(IMAGE,)), ORG).images, (ImageRef(IMAGE, "First image"),))
        multi = parse_post(raw_post(images=(IMAGE, "urn:li:image:ExampleB", "urn:li:video:3")), ORG)
        self.assertEqual([image.urn for image in multi.images], [IMAGE, "urn:li:image:ExampleB"])
        self.assertEqual(parse_post(raw_post(images=("urn:li:video:3",)), ORG).images, ())
        self.assertIsNone(parse_post({**raw_post(), "reshareContext": {"parent": "urn:li:share:5"}}, ORG))
        self.assertEqual(parse_post(raw_post(), ORG).published_at, datetime.fromtimestamp(1669550430, timezone.utc))

    def test_little_and_blank_lines(self):
        self.assertEqual(parse_little(r"@[Example](urn:li:person:123) {hashtag|\#|dev} \(one\) dPJ\_u4ki"),
                         "Example #dev (one) dPJ_u4ki")
        self.assertEqual(parse_little(r"\@[Name](urn:li:person:1) @[A\] B](urn:li:person:2)"),
                         "@[Name](urn:li:person:1) A] B")
        post = parse_post(raw_post(commentary="Svenska & <text>\nNext line\n\u00a0\n   \nNästa stycke"), ORG)
        title, html, featured = render_post(post, [], resolver=lambda url: url)
        self.assertEqual(title, "Svenska & <text>")
        self.assertIn("Svenska &amp; &lt;text&gt;<br />Next line", html)
        self.assertIn("<!-- /wp:paragraph -->\n\n<!-- wp:paragraph -->\n<p>Nästa stycke", html)
        self.assertIsNone(featured)
        self.assertNotIn("\\n", html)

    def test_organization_links_and_person_tag_omission(self):
        commentary = ("Organized by @[Science & Games](urn:li:organization:123) and @[Alex Example](urn:li:person:friend).\n\n"
                      "Welcome!\n\n@[One Person](urn:li:person:one) @[Another Person](urn:li:person:two)")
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
        for paragraph in ["Thanks @[Alex](urn:li:person:a)", "@[Alex](urn:li:person:a) @[Org](urn:li:organization:123)",
                          r"\@[Alex](urn:li:person:a)"]:
            post = parse_post(raw_post(commentary="Body\n\n" + paragraph), ORG)
            _, html, _ = render_post(post, [])
            self.assertIn("Alex", html)

    def test_escaped_person_identifiers_in_trailing_tag_lists(self):
        commentary = ("Body with @[Someone](urn:li:person:inside\\_text).\n\n"
                      r"@[First Tag](urn:li:person:opaque\_identifier) @[Second Tag](urn:li:person:another-\_) ")
        post = parse_post(raw_post(commentary=commentary), ORG)
        _, html, _ = render_post(post, [])
        self.assertIn("Body with Someone.", html)
        self.assertNotIn("First Tag", html)
        self.assertNotIn("Second Tag", html)

    def test_short_heading_includes_descriptive_next_line(self):
        post = parse_post(raw_post(commentary="Join us!\nSUBSTITUTE LECTURER IN GAME DESIGN\nhttps://example.test/job"), ORG)
        title, html, _ = render_post(post, [])
        self.assertEqual(title, "Join us! – SUBSTITUTE LECTURER IN GAME DESIGN")
        self.assertIn("Join us!<br />SUBSTITUTE LECTURER IN GAME DESIGN", html)
        link_post = parse_post(raw_post(commentary="Read more\nhttps://example.test/long-news-address"), ORG)
        self.assertEqual(render_post(link_post, [])[0], "Read more")

    def test_url_resolution_and_tracking(self):
        calls = []

        def fetch(url, timeout):
            calls.append(url)
            return None, ('<link rel="canonical" href="https://www.linkedin.com">'
                          '<a href="https://example.test/registration?utm_source=li&amp;event=42" '
                          'data-tracking-control-name="external_url_click">Continue</a>')

        result = resolve_url("https://lnkd.in/test", fetch=fetch)
        self.assertEqual(result, "https://example.test/registration?event=42")
        self.assertEqual(calls, ["https://lnkd.in/test"])
        self.assertEqual(resolve_url("https://lnkd.in/failed", fetch=lambda *_: (None, "")), "https://lnkd.in/failed")
        post = parse_post(raw_post(commentary="(<https://example.test/page?a=1&utm_source=li&b=2>) https://example.test/wiki/Topic_(game)."), ORG)
        _, html, _ = render_post(post, [])
        self.assertIn('href="https://example.test/page?a=1&amp;b=2">https://example.test/page?a=1&amp;utm_source=li&amp;b=2</a>', html)
        self.assertIn('href="https://example.test/wiki/Topic_(game)">https://example.test/wiki/Topic_(game)</a>.', html)

    def test_full_size_linked_image_blocks_and_order(self):
        post = parse_post(raw_post(images=(IMAGE, "urn:li:image:ExampleB")), ORG)
        first = Attachment(IMAGE, 42, "https://example.test/a.jpg?x=1&y=2")
        second = Attachment("urn:li:image:ExampleB", 43, "https://example.test/b.png")
        _, html, featured = render_post(post, [first, second])
        self.assertEqual(featured, 42)
        self.assertIn('"id":42,"sizeSlug":"full","linkDestination":"media"', html)
        self.assertIn('<a href="https://example.test/a.jpg?x=1&amp;y=2"><img src="https://example.test/a.jpg?x=1&amp;y=2"', html)
        self.assertLess(html.index("wp-image-42"), html.index("wp-image-43"))
        self.assertTrue(html.endswith("Originally posted on LinkedIn</a></em></p>\n<!-- /wp:paragraph -->"))
        with self.assertRaises(ValueError):
            render_post(post, [second, first])
        with self.assertRaises(ValueError):
            render_post(post, [first])

    def test_file_signatures(self):
        for sample, expected in [(b"\xff\xd8\xff", "jpg"), (b"\x89PNG\r\n\x1a\n", "png"),
                                 (b"GIF89a", "gif"), (b"RIFF0000WEBP", "webp"), (b"0000ftypavif", "avif")]:
            self.assertEqual(image_extension(sample), expected)
        with self.assertRaises(ValueError):
            image_extension(b"<html>")
