"""The public page at https://<handle>.vpages.site/ ."""

from __future__ import annotations

import hashlib
import uuid
from urllib.parse import urlparse

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction

from apps.pages.models import Project
from apps.pages.moderation import PICTURE_REFUSAL, review_bytes
from apps.pages.services import project_url
from apps.pages.storage import get_store

BIO_MAX = 500
NAME_MAX = 80
PICTURE_MAX_BYTES = 2 * 1024 * 1024


def profile_url(handle: str) -> str:
    scheme = urlparse(settings.PUBLIC_URL).scheme or "https"
    return f"{scheme}://{handle}.{settings.PARENT_HOST}/"


def picture_version(user) -> str:
    if not user.picture_key:
        return ""
    return hashlib.sha256(user.picture_key.encode()).hexdigest()[:12]


def share_text(user) -> str:
    text = " ".join(user.bio.split())
    if text:
        return text[:200]
    name = user.display_name or user.handle
    return f"Public pages by {name}."


def public_projects(user) -> list[dict]:
    return [
        {"slug": project.slug, "title": project.title, "url": project_url(user.handle, project.slug)}
        for project in Project.objects.filter(owner=user, visibility=Project.PUBLIC)
    ]


def clean_display_name(raw: str) -> str:
    name = " ".join((raw or "").split())
    if any(ord(ch) < 32 for ch in name):
        raise ValidationError("Display name can't include control characters.")
    if len(name) > NAME_MAX:
        raise ValidationError(f"Display name must be {NAME_MAX} characters or fewer.")
    return name


def clean_bio(raw: str) -> str:
    bio = (raw or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if "\x00" in bio:
        raise ValidationError("Bio can't include a null character.")
    if len(bio) > BIO_MAX:
        raise ValidationError(f"Bio must be {BIO_MAX} characters or fewer.")
    return bio


def sniff_picture(data: bytes) -> str:
    """Raster only. SVG is a document and would run on the same origin as their pages."""
    if not data:
        raise ValidationError("That picture is empty.")
    if len(data) > PICTURE_MAX_BYTES:
        raise ValidationError("That picture is over 2 MB.")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    raise ValidationError("Use a PNG, JPEG, GIF, or WebP picture.")


@transaction.atomic
def update_profile(user, *, display_name: str, bio: str, picture: bytes | None, remove_picture: bool):
    user.display_name = clean_display_name(display_name)
    user.bio = clean_bio(bio)
    fields = ["display_name", "bio"]
    old_key = user.picture_key
    new_key = ""
    if picture:
        ctype = sniff_picture(picture)
        review_bytes(user, "picture", picture, refusal=PICTURE_REFUSAL)
        new_key = f"profiles/{user.pk}/{uuid.uuid4().hex}"
        get_store().put(new_key, picture, ctype)
        user.picture_key = new_key
        user.picture_type = ctype
        fields += ["picture_key", "picture_type"]
    elif remove_picture and old_key:
        user.picture_key = ""
        user.picture_type = ""
        fields += ["picture_key", "picture_type"]
    try:
        user.save(update_fields=fields)
    except Exception:
        if new_key:
            get_store().delete(new_key)
        raise
    drop = old_key if old_key and old_key != user.picture_key else ""
    if drop:
        transaction.on_commit(lambda key=drop: get_store().delete(key))
    return user
