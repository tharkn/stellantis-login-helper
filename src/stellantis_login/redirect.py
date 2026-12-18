"""Pure helpers: validate the authorize URL and pull the code out of a redirect."""
from urllib.parse import parse_qs, urlparse


class BadRequest(ValueError):
    pass


def expected_redirect(authorize_url: str, allowed_host_suffixes: list[str]) -> str:
    """Return the redirect_uri the login should end on, or raise BadRequest."""
    u = urlparse(authorize_url)
    if u.scheme != "https" or not u.hostname:
        raise BadRequest("authorize_url must be https")
    host = u.hostname.lower()
    if not any(host == s or host.endswith("." + s) for s in allowed_host_suffixes):
        raise BadRequest(f"host not allowed: {host}")

    redirect = (parse_qs(u.query).get("redirect_uri") or [None])[0]
    if not redirect:
        raise BadRequest("authorize_url has no redirect_uri")
    if urlparse(redirect).scheme.lower() in ("http", "https", ""):
        # The mobile-app flow always ends on a custom scheme (e.g. mymacsdk://).
        raise BadRequest("redirect_uri must use a custom app scheme")
    return redirect


def code_from(url: str | None, redirect_uri: str) -> str | None:
    """If url is the app redirect, return its code (query or fragment)."""
    if not url or not url.lower().startswith(redirect_uri.lower()):
        return None
    u = urlparse(url)
    for part in (u.query, u.fragment):
        code = (parse_qs(part).get("code") or [None])[0]
        if code:
            return code
    return None
