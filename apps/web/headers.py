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


def _form_action(request=None) -> str:
    """Where a form on the parent site may send the browser.

    Login and Connect both post to this site. The response then redirects to
    Pocket ID, Google, or the MCP client. Chrome applies form-action to that
    redirect, so the OAuth consent page adds the validated client redirect
    target (origin for http/https, scheme-source like `cursor:` for custom
    desktop schemes). Other parent pages stay locked to `'self'` and the IdPs.
    """
    from apps.accounts.oauth import csp_form_action_target

    targets = ["'self'"]
    origin = _idp_origin()
    if origin:
        targets.append(origin)
    if google_configured():
        targets.append("https://accounts.google.com")
    if request is not None and request.path.startswith("/o/authorize"):
        redirect_uri = request.POST.get("redirect_uri") or request.GET.get("redirect_uri") or ""
        extra = csp_form_action_target(redirect_uri)
        if extra and extra not in targets:
            targets.append(extra)
    return "form-action " + " ".join(targets)


def _parent_csp(request=None) -> str:
    scheme = urlparse(settings.PUBLIC_URL).scheme or "https"
    host = settings.PARENT_HOST
    return (
        "default-src 'self'; "
        f"img-src 'self' {scheme}://*.{host}; "
        "script-src 'self'; style-src 'self'; font-src 'self'; connect-src 'self'; "
        f"base-uri 'self'; {_form_action(request)}; frame-ancestors 'none'; object-src 'none'"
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
            response["Content-Security-Policy"] = _parent_csp(request)
            response["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
            response["Cross-Origin-Opener-Policy"] = "same-origin"
        elif kind == "user" and request.path == "/":
            response["Content-Security-Policy"] = PROFILE_CSP
            response["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
            response["Cross-Origin-Opener-Policy"] = "same-origin"
        return response
