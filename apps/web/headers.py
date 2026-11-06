"""Headers for pages we render. Published project files set their own."""

from urllib.parse import urlparse

from django.conf import settings


def _parent_csp() -> str:
    scheme = urlparse(settings.PUBLIC_URL).scheme or "https"
    host = settings.PARENT_HOST
    return (
        "default-src 'self'; "
        f"img-src 'self' {scheme}://*.{host}; "
        "script-src 'self'; style-src 'self'; font-src 'self'; connect-src 'self'; "
        "base-uri 'self'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"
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
