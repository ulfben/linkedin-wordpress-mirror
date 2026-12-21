from urllib.request import HTTPRedirectHandler, Request, build_opener

USER_AGENT = "LinkedInWordPressMirror/0.1"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_without_redirects(url: str, timeout: float):
    """Open a URL without following redirects, so the caller can inspect Location."""
    request = Request(url, headers={"User-Agent": USER_AGENT})
    return build_opener(NoRedirect()).open(request, timeout=timeout)
