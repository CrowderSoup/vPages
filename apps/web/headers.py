"""Headers for pages we render. Published project files set their own."""

from urllib.parse import urlparse

from django.conf import settings

from apps.accounts.context_processors import google_configured


def _idp_origin() -> str:
    """Origin of Pocket ID, or empty when it is not configured."""
    parts = urlparse(getattr(settings, "POCKET_ID_URL", "") or "")
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return ""
    host = parts.hostname
    if ":" in host:
        host = f"[{host}]"
    if parts.port:
        host = f"{host}:{parts.port}"
    return f"{parts.scheme}://{host}"


def _form_action() -> str:
    """Where a form on the parent site may send the browser.

    Login posts to this site, then redirects to Pocket ID or Google. Chrome
    applies form-action to that redirect, so parent pages allow `'self'` and
    the configured IdPs.
    """
    targets = ["'self'"]
    origin = _idp_origin()
    if origin:
        targets.append(origin)
    if google_configured():
        targets.append("https://accounts.google.com")
    return "form-action " + " ".join(targets)


def _is_oauth_authorize(request) -> bool:
    if request is None:
        return False
    return request.path == "/o/authorize" or request.path.startswith("/o/authorize/")


def _parent_csp(request=None) -> str:
    scheme = urlparse(settings.PUBLIC_URL).scheme or "https"
    host = settings.PARENT_HOST
    directives = [
        "default-src 'self'",
        f"img-src 'self' {scheme}://*.{host}",
        "script-src 'self'",
        "style-src 'self'",
        "font-src 'self'",
        "connect-src 'self'",
        "base-uri 'self'",
    ]
    # Chrome and Safari enforce form-action across the entire redirect chain of
    # a form POST. OAuth callbacks frequently relay to a second origin (such as
    # Google's oauth-redirect.googleusercontent.com -> gemini.google.com) that
    # the authorization server cannot predict, causing the browser to drop the
    # redirect and stay on /o/authorize/. form-action does not fall back to
    # default-src, so omitting it here lets any registered client's redirect
    # chain finish while the server still strictly validates redirect_uri.
    if not _is_oauth_authorize(request):
        directives.append(_form_action())
    directives.extend(["frame-ancestors 'none'", "object-src 'none'"])
    return "; ".join(directives)


PROFILE_CSP = (
    "default-src 'self'; img-src 'self'; script-src 'self'; style-src 'self'; "
    "font-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"
)


class SecurityHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if response.status_code == 304:
            # CommonMiddleware stamps Content-Length: 0 onto empty responses;
            # RFC 9110 §8.6 forbids a 304 Content-Length that disagrees with
            # the 200 representation.
            response.headers.pop("Content-Length", None)
        response.setdefault("X-Content-Type-Options", "nosniff")
        response.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        content_type = response.get("Content-Type", "")
        if "text/html" not in content_type or "Content-Security-Policy" in response:
            return response
        # Django admin ships inline scripts. Its own login gate is enough.
        if request.path == "/admin" or request.path.startswith("/admin/"):
            return response
        kind = getattr(request, "vpages_kind", None)
        if kind == "parent":
            response["Content-Security-Policy"] = _parent_csp(request)
            response["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
            response["Cross-Origin-Opener-Policy"] = "same-origin"
        elif kind == "user" and request.path == "/":
            response["Content-Security-Policy"] = PROFILE_CSP
            response["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
            response["Cross-Origin-Opener-Policy"] = "same-origin"
        return response
