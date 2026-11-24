"""Private-project viewing.

The dashboard session stays on the parent host. A published page must not
be able to call it. Viewing a private project sets a separate HttpOnly
cookie on the user host, scoped to that project's path, so a sibling
project on the same origin does not receive it.
"""

from __future__ import annotations

import re
import time

from django.conf import settings
from django.core import signing
from django.urls import reverse

from .services import project_url

# The handoff only ever sends the browser back to a file in that project.
_NEXT_PATH = re.compile(r"^/[A-Za-z0-9._~/-]+$")

VIEWER_COOKIE = "vpages_view"
VIEWER_SALT = "vpages.view"
VIEWER_MAX_AGE = 12 * 60 * 60
AGENT_VIEWER_MAX_AGE = 60 * 60
HANDOFF_SALT = "vpages.handoff"
HANDOFF_MAX_AGE = 60
AGENT_VIEW_TTL = 120
AGENT_VIEW_MIN_TTL = 10
AGENT_VIEW_MAX_TTL = 600
DOWNLOAD_SALT = "vpages.download"
DOWNLOAD_TTL = 120


def safe_next(slug: str, next_path: str) -> str:
    prefix = f"/{slug}/"
    if not isinstance(next_path, str) or not next_path.startswith(prefix):
        return prefix
    if not _NEXT_PATH.fullmatch(next_path) or "//" in next_path:
        return prefix
    if any(part in (".", "..") for part in next_path.split("/")):
        return prefix
    return next_path


def normalize_view_path(slug: str, raw_path: str = "") -> str:
    """Turn an optional project-relative path into a validated /{slug}/... path."""
    prefix = f"/{slug}/"
    if not isinstance(raw_path, str) or not raw_path.strip():
        return prefix
    cleaned = raw_path.strip()
    if cleaned.startswith(prefix):
        candidate = cleaned
    elif cleaned == f"/{slug}":
        candidate = prefix
    else:
        candidate = prefix + cleaned.lstrip("/")
    if safe_next(slug, candidate) != candidate:
        from django.core.exceptions import ValidationError

        raise ValidationError(f"{raw_path!r} is not a safe path inside {slug}.")
    return candidate


def make_handoff(
    user,
    handle: str,
    slug: str,
    next_path: str,
    *,
    ttl: int = HANDOFF_MAX_AGE,
    cookie_max_age: int = VIEWER_MAX_AGE,
) -> str:
    ttl = max(1, min(int(ttl), AGENT_VIEW_MAX_TTL))
    cookie_max_age = max(60, min(int(cookie_max_age), VIEWER_MAX_AGE))
    return signing.dumps(
        {
            "u": user.pk,
            "h": handle,
            "s": slug,
            "n": safe_next(slug, next_path),
            "exp": int(time.time()) + ttl,
            "cm": cookie_max_age,
        },
        salt=HANDOFF_SALT,
    )


def read_handoff(token: str, handle: str) -> dict | None:
    try:
        data = signing.loads(token, salt=HANDOFF_SALT, max_age=AGENT_VIEW_MAX_TTL)
    except signing.BadSignature:
        return None
    if data.get("h") != handle:
        return None
    exp = data.get("exp")
    if exp is not None:
        if not isinstance(exp, (int, float)) or time.time() > exp:
            return None
    else:
        # Legacy handoff tokens without explicit exp stay capped at HANDOFF_MAX_AGE.
        try:
            signing.loads(token, salt=HANDOFF_SALT, max_age=HANDOFF_MAX_AGE)
        except signing.BadSignature:
            return None
    return data


def make_download_token(user, project_id: str, path: str, *, ttl: int = DOWNLOAD_TTL) -> str:
    ttl = max(1, min(int(ttl), AGENT_VIEW_MAX_TTL))
    return signing.dumps(
        {"u": user.pk, "p": str(project_id), "f": path, "exp": int(time.time()) + ttl},
        salt=DOWNLOAD_SALT,
    )


def read_download_token(token: str) -> dict | None:
    try:
        data = signing.loads(token, salt=DOWNLOAD_SALT, max_age=AGENT_VIEW_MAX_TTL)
    except signing.BadSignature:
        return None
    exp = data.get("exp")
    if not isinstance(exp, (int, float)) or time.time() > exp:
        return None
    return data


def viewer_cookie_value(user, handle: str, slug: str) -> str:
    return signing.dumps({"u": user.pk, "h": handle, "s": slug}, salt=VIEWER_SALT)


def read_viewer_cookie(request, handle: str, slug: str):
    raw = request.COOKIES.get(VIEWER_COOKIE)
    if not raw:
        return None
    try:
        data = signing.loads(raw, salt=VIEWER_SALT, max_age=VIEWER_MAX_AGE)
    except signing.BadSignature:
        return None
    if data.get("h") != handle or data.get("s") != slug:
        return None
    from django.contrib.auth import get_user_model

    return get_user_model().objects.filter(pk=data.get("u"), is_active=True).first()


def set_viewer_cookie(response, user, handle: str, slug: str, *, max_age: int = VIEWER_MAX_AGE) -> None:
    max_age = max(60, min(int(max_age), VIEWER_MAX_AGE))
    response.set_cookie(
        VIEWER_COOKIE,
        viewer_cookie_value(user, handle, slug),
        max_age=max_age,
        httponly=True,
        secure=not settings.DEBUG,
        samesite="Lax",
        path=f"/{slug}/",
    )


def parent_view_url(handle: str, slug: str, next_path: str) -> str:
    from urllib.parse import urlencode

    query = urlencode({"handle": handle, "slug": slug, "next": safe_next(slug, next_path)})
    return f"{settings.PUBLIC_URL}{reverse('auth-view')}?{query}"


def accept_url(handle: str, token: str, next_path: str) -> str:
    from urllib.parse import urlencode, urlparse

    scheme = urlparse(settings.PUBLIC_URL).scheme or "https"
    query = urlencode({"token": token, "next": next_path})
    return f"{scheme}://{handle}.{settings.PARENT_HOST}{reverse('auth-accept')}?{query}"


def can_view(user, project) -> bool:
    if user is None or not user.is_active:
        return False
    if user.pk == project.owner_id:
        return True
    if project.visibility != "private":
        return True
    email = (user.email or "").strip().lower()
    if not email:
        return False
    return project.grants.filter(email=email).exists()


def project_link(project) -> str:
    return project_url(project.owner.handle, project.slug)
