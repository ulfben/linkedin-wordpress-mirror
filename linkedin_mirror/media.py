from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit

from .http import request_without_redirects
from .images import image_extension


def valid_download_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        return (
            parts.scheme == "https"
            and parts.port in (None, 443)
            and not parts.username
            and not parts.password
            and (host.endswith(".licdn.com") or host.endswith(".licdn-ei.com"))
        )
    except (ValueError, TypeError):
        return False


IMAGE_TIMEOUT = 20.0
IMAGE_BUDGET = 60.0


def download_image(
    url: str, directory: Path, limit: int = 25 * 1024 * 1024, timeout: float = IMAGE_BUDGET
) -> tuple[Path, str]:
    """Download only LinkedIn CDN URLs; inspect bytes rather than guessing JPEG."""
    deadline = monotonic() + timeout
    for _ in range(4):
        if not valid_download_url(url):
            raise ValueError("Image URL is outside the permitted LinkedIn CDN hosts")
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("Image download timed out")
        try:
            response = request_without_redirects(url, min(IMAGE_TIMEOUT, remaining), "Image download timed out")
            break
        except HTTPError as exc:
            with exc:
                location = exc.headers.get("Location")
                if 300 <= exc.code < 400 and location:
                    url = urljoin(url, location)
                    continue
            raise
    else:
        raise ValueError("Too many image redirects")
    path = None
    try:
        with response, NamedTemporaryFile(dir=directory, delete=False) as output:
            path = Path(output.name)
            if deadline - monotonic() <= 0:
                raise TimeoutError("Image download timed out")
            header = response.read(32)
            extension = image_extension(header)
            output.write(header)
            size = len(header)
            while True:
                if deadline - monotonic() <= 0:
                    raise TimeoutError("Image download timed out")
                chunk = response.read(65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    raise ValueError("Image exceeds the configured download size limit")
                output.write(chunk)
        renamed = path.with_suffix("." + extension)
        path.rename(renamed)
        return renamed, extension
    except BaseException:
        if path is not None:
            path.unlink(missing_ok=True)
        raise
