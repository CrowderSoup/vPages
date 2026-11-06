"""Where a browser may be sent after login.

ALLOWED_HOSTS includes every user subdomain, because those hosts are this
app. A redirect after sign-in has to stay on the parent host. A subdomain
is someone else's pages.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from django.conf import settings


def safe_redirect(url: str) -> bool:
    if not isinstance(url, str) or not url:
        return False
    if any(ord(ch) < 32 or ch in " \\" for ch in url):
        return False
    parts = urlsplit(url)
    if parts.username or parts.password:
        return False
    if parts.scheme or parts.netloc:
        host = (parts.hostname or "").lower().rstrip(".")
        scheme = urlsplit(settings.PUBLIC_URL).scheme or "https"
        return host == settings.PARENT_HOST and parts.scheme == scheme
    return url.startswith("/") and not url.startswith("//")
