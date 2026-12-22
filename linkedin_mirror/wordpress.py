import json

# The command is the operator's binary and arguments are a list.
import subprocess  # nosec B404
from pathlib import Path

from .model import ImageRef, Post
from .render import Attachment

JSON_MARKER = "--LINKEDIN-MIRROR-JSON--"


class WordPressError(RuntimeError):
    pass


def _stderr_detail(stderr: str) -> str:
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    return lines[0] if lines else ""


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
        except subprocess.CalledProcessError as exc:
            message = f"WordPress operation {action} failed"
            detail = _stderr_detail(exc.stderr or "")
            raise WordPressError(f"{message}: {detail}" if detail else message) from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise WordPressError(f"WordPress operation {action} failed: {exc}") from exc
        parts = result.stdout.rsplit(JSON_MARKER, 1)
        if len(parts) != 2:
            raise WordPressError(f"WordPress operation {action} failed: WP-CLI returned no JSON result")
        try:
            return json.loads(parts[1])
        except ValueError as exc:
            raise WordPressError(f"WordPress operation {action} failed: WP-CLI returned invalid JSON") from exc

    def find_post(self, post: Post) -> int | None:
        response = self.call("find_post", urn=post.urn, slug=post.slug)
        return int(response["id"]) if response.get("complete") else None

    def doctor(self) -> dict:
        """Read the configured author, category, tag and uploads directory."""
        return self.call("doctor", author=self.author, category=self.category, tag=self.tag)

    def post_states(self, ids: list[int]) -> dict[int, dict]:
        """Return status and source metadata for existing posts, by ID."""
        response = self.call("reconcile", ids=[int(identifier) for identifier in ids])
        return {int(post["id"]): post for post in response.get("posts", [])}

    def posts_for_sources(self, urns: list[str]) -> list[dict]:
        """Return WordPress posts whose source metadata names one of these URNs."""
        response = self.call("reconcile", urns=urns)
        return response.get("sources", [])

    def completed_imports(self, after_id: int = 0, limit: int = 100) -> tuple[list[dict], int | None]:
        """Return a bounded page of finished mirror imports, by WordPress ID."""
        response = self.call("reconcile", after_id=after_id, limit=limit)
        return response.get("imports", []), response.get("next_id")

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
