"""Headers for pages we render. Published project files set their own."""

from urllib.parse import urlparse, urlsplit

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

    Login and Connect both post to this site. The response then redirects to
    Pocket ID, Google, or the MCP client (Claude, Cursor, Grok). Chrome applies form-action to that redirect,
    so a missing origin drops the hop and the page just stays. Custom schemes
    are listed as scheme-sources (`cursor:`). A host-source does not match them.
    """
    from apps.accounts.oauth import HOSTED_REDIRECTS, LOOPBACK_HOSTS

    targets = ["'self'"]
    origin = _idp_origin()
    if origin:
        targets.append(origin)
    if google_configured():
        targets.append("https://accounts.google.com")
    hosted = set()
    schemes = set()
    for uri in HOSTED_REDIRECTS:
        parts = urlsplit(uri)
        if parts.scheme in {"http", "https"}:
            if parts.hostname:
                hosted.add(f"{parts.scheme}://{parts.hostname}")
        elif parts.scheme:
            # Chrome and Safari match a custom scheme only as a scheme-source
            # (`cursor:`). A host-source (`cursor://anysphere.cursor-mcp`) does
            # not match the callback, so the consent redirect is dropped and
            # the page stays. The server still only redirects to the one exact
            # URI in HOSTED_REDIRECTS.
            schemes.add(f"{parts.scheme}:")
    targets.extend(sorted(schemes))
    targets.extend(sorted(hosted))
    loopback = []
    for host in LOOPBACK_HOSTS:
        if ":" in host:
            host = f"[{host}]"
        # A bare host covers the default port. The wildcard covers Claude
        # Code, which picks a new loopback port every launch.
        loopback.append(f"http://{host}")
        loopback.append(f"http://{host}:*")
    targets.extend(sorted(loopback))
    return "form-action " + " ".join(targets)


def _parent_csp() -> str:
    scheme = urlparse(settings.PUBLIC_URL).scheme or "https"
    host = settings.PARENT_HOST
    return (
        "default-src 'self'; "
        f"img-src 'self' {scheme}://*.{host}; "
        "script-src 'self'; style-src 'self'; font-src 'self'; connect-src 'self'; "
        f"base-uri 'self'; {_form_action()}; frame-ancestors 'none'; object-src 'none'"
    )


PROFILE_CSP = (
    "default-src 'self'; img-src 'self'; script-src 'self'; style-src 'self'; "
    "font-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"
)


class SecurityHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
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
            response["Content-Security-Policy"] = _parent_csp()
            response["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
            response["Cross-Origin-Opener-Policy"] = "same-origin"
        elif kind == "user" and request.path == "/":
            response["Content-Security-Policy"] = PROFILE_CSP
            response["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
            response["Cross-Origin-Opener-Policy"] = "same-origin"
        return response
