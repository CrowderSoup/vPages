"""Counting a view while serve() has the page in hand.

serve() calls record() for every file it is about to answer with a 200 or a
304, after the access check. record() decides whether it's a countable view
(a GET for an HTML page, from a browser, not a prefetch) and writes one Hit.
It never raises: a stats failure must not cost anyone their page.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from datetime import UTC, date, datetime
from urllib.parse import urlsplit

import sentry_sdk
from django.conf import settings
from django.db import IntegrityError, transaction

from apps.waitlist.services import client_ip

from . import rollup
from .bots import is_bot, is_prefetch
from .models import DIRECT, Hit, StatsSalt

log = logging.getLogger(__name__)

# Per process: today's salt, so a view doesn't read it from the database.
_salt_cache: dict[date, bytes] = {}
# The last day this process asked for a rollup. Once a day is plenty.
_rollup_checked: date | None = None


def today() -> date:
    return datetime.now(UTC).date()


def salt_for(day: date) -> bytes:
    cached = _salt_cache.get(day)
    if cached is not None:
        return cached
    try:
        with transaction.atomic():
            row, _ = StatsSalt.objects.get_or_create(day=day, defaults={"secret": secrets.token_bytes(32)})
    except IntegrityError:
        # The other worker created it between our read and our insert.
        row = StatsSalt.objects.get(day=day)
    secret = bytes(row.secret)
    _salt_cache.clear()  # only one day is ever live
    _salt_cache[day] = secret
    return secret


def visitor_hash(day: date, handle: str, ip: str, user_agent: str) -> str:
    message = f"{handle}\n{ip}\n{user_agent}".encode()
    return hmac.new(salt_for(day), message, hashlib.sha256).hexdigest()[:16]


def page_path(relative: str, ended_slash: bool) -> str:
    """The page as its URL names it, under the project: "/", "/gear.html", "/docs/"."""
    if not relative:
        return "/"
    return (f"/{relative}/" if ended_slash else f"/{relative}")[:240]


def referrer_host(referer: str, own_host: str) -> str | None:
    """A host, DIRECT for none, or None for a link from the same site (not a referrer)."""
    if not referer:
        return DIRECT
    try:
        host = (urlsplit(referer).hostname or "").lower().rstrip(".")
    except ValueError:
        return DIRECT
    if not host:
        return DIRECT
    if host == own_host:
        return None
    if host == settings.PARENT_HOST:
        # The sign-in hop for a private page. Where they came from before it is lost.
        return DIRECT
    return host.removeprefix("www.")[:253]


def countable(request, content_type: str) -> bool:
    if request.method != "GET":
        return False
    if not content_type.startswith("text/html"):
        return False
    if is_prefetch(request.headers):
        return False
    return not is_bot(request.headers.get("User-Agent", ""))


def record(request, project, *, handle: str, relative: str, ended_slash: bool, content_type: str) -> None:
    """Count this response as a view if it is one. Never raises."""
    try:
        if not countable(request, content_type):
            return
        day = today()
        _maybe_rollup(day)
        own_host = (request.get_host() or "").split(":")[0].lower()
        with transaction.atomic():
            Hit.objects.create(
                owner_id=project.owner_id,
                project_id=project.pk,
                day=day,
                path=page_path(relative, ended_slash),
                visitor=visitor_hash(day, handle, client_ip(request), request.headers.get("User-Agent", "")),
                referrer=referrer_host(request.headers.get("Referer", ""), own_host),
            )
    except Exception as exc:  # noqa: BLE001 - the page matters more than the count
        log.warning("stats: could not record a view: %s", exc)
        sentry_sdk.capture_exception(exc)


def _maybe_rollup(day: date) -> None:
    """The first counted view of a day, per process, folds up the days before it."""
    global _rollup_checked
    if _rollup_checked == day:
        return
    _rollup_checked = day
    try:
        rollup.rollup(day)
    except Exception as exc:  # noqa: BLE001 - the next read tries again; this view still counts
        log.warning("stats: rollup failed: %s", exc)
        sentry_sdk.capture_exception(exc)
