import json

# The WP-CLI command is the operator's configured local binary; arguments are passed as a list.
import subprocess  # nosec B404
from pathlib import Path

from .model import ImageRef, Post
from .transform import Attachment


class WordPressError(RuntimeError):
    pass


class WordPress:
    def __init__(self, path: str, author: int, category: int, tag: int, wp: str = "wp"):
        self.path = path
        self.author = author
        self.category = category
        self.tag = tag
        self.wp = wp

    def call(self, action: str, **fields):
        command = [self.wp, f"--path={self.path}", "eval-file", str(Path(__file__).with_name("wordpress.php"))]
        try:
            # Argument list, never a shell.
            result = subprocess.run(  # nosec B603
                command,
                input=json.dumps({"action": action, **fields}, ensure_ascii=False),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=120,
                check=True,
            )
            return json.loads(result.stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise WordPressError(f"WordPress operation {action} failed") from exc

    def find_post(self, post: Post) -> int | None:
        response = self.call("find_post", urn=post.urn, slug=post.slug)
        return int(response["id"]) if response.get("complete") else None

    def find_image(self, post: Post, image: ImageRef, position: int) -> Attachment | None:
        response = self.call("find_image", post_urn=post.urn, image_urn=image.urn, position=position)
        return self.attachment(image, response) if response.get("id") else None

    @staticmethod
    def attachment(image: ImageRef, response: dict) -> Attachment:
        return Attachment(image.urn, int(response["id"]), response["url"])

    def import_image(self, post: Post, image: ImageRef, position: int, path: Path, extension: str) -> Attachment:
        response = self.call(
            "import_image",
            post_urn=post.urn,
            image_urn=image.urn,
            position=position,
            file=str(path.resolve()),
            extension=extension,
            alt=image.alt,
        )
        return self.attachment(image, response)

    def create_draft(self, post: Post, title: str, content: str, featured_id: int | None) -> int:
        response = self.call(
            "create_draft",
            urn=post.urn,
            slug=post.slug,
            title=title,
            content=content,
            date_gmt=post.published_at.strftime("%Y-%m-%d %H:%M:%S"),
            featured_id=featured_id,
            author=self.author,
            category=self.category,
            tag=self.tag,
        )
        return int(response["id"])
