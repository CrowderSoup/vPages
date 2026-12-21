"""The public page at https://<handle>.vpages.site/ ."""

from __future__ import annotations

import hashlib
import uuid
from urllib.parse import urlparse

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction

from apps.pages import services as page_services
from apps.pages.models import Project
from apps.pages.services import project_url
from apps.pages.storage import get_store

BIO_MAX = 500
NAME_MAX = 80
PICTURE_MAX_BYTES = 2 * 1024 * 1024
_UNSET = object()


def profile_url(handle: str) -> str:
    scheme = urlparse(settings.PUBLIC_URL).scheme or "https"
    return f"{scheme}://{handle}.{settings.PARENT_HOST}/"


def picture_version(user) -> str:
    if not user.picture_key:
        return ""
    return hashlib.sha256(user.picture_key.encode()).hexdigest()[:12]


def picture_path(user) -> str | None:
    if not user.picture_key:
        return None
    return f"/_picture?v={picture_version(user)}"


def active_profile_project(user) -> Project | None:
    """The user's custom root profile project, or None if unset or not public."""
    if not user.profile_project_id:
        return None
    project = user.profile_project
    if project is None or not page_services.is_profile_project(project, user):
        return None
    return project


def share_text(user) -> str:
    text = " ".join(user.bio.split())
    if text:
        return text[:200]
    name = user.display_name or user.handle
    return f"Public pages by {name}."


def public_projects(user) -> list[dict]:
    active = active_profile_project(user)
    active_id = active.pk if active is not None else None
    root = profile_url(user.handle)
    items = []
    for project in Project.objects.filter(owner=user, visibility=Project.PUBLIC):
        is_profile = project.pk == active_id
        items.append(
            {
                "slug": project.slug,
                "title": project.title,
                "url": root if is_profile else project_url(user.handle, project.slug),
                "path": "/" if is_profile else f"/{project.slug}/",
                "is_profile": is_profile,
                "updated_at": project.updated_at.isoformat(),
            }
        )
    return items


def profile_payload(user) -> dict:
    """Public JSON data served at https://<handle>.vpages.site/_profile.json."""
    active = active_profile_project(user)
    return {
        "handle": user.handle,
        "display_name": user.display_name,
        "bio": user.bio,
        "picture_url": picture_path(user),
        "profile_url": profile_url(user.handle),
        "profile_project": active.slug if active is not None else None,
        "projects": public_projects(user),
    }


def mcp_profile_payload(user) -> dict:
    """Owner-facing profile summary returned by MCP get_profile and set_profile."""
    active = active_profile_project(user)
    root = profile_url(user.handle)
    pic = picture_path(user)
    return {
        "handle": user.handle,
        "display_name": user.display_name,
        "bio": user.bio,
        "picture_url": f"{root.rstrip('/')}{pic}" if pic else None,
        "profile_url": root,
        "profile_json_url": f"{root}_profile.json",
        "profile_project": (
            {"id": str(active.id), "slug": active.slug, "title": active.title}
            if active is not None
            else None
        ),
        "projects": public_projects(user),
    }


def resolve_profile_project(user, ref: str | None) -> Project | None:
    """Resolve a project id/slug to set as profile_project, or None to clear."""
    if ref is None:
        return None
    cleaned = str(ref).strip()
    if not cleaned:
        return None
    project = page_services.get_owned(user, cleaned)
    if project.visibility != Project.PUBLIC:
        raise ValidationError(
            f"{project.slug} is private. Make it public before setting it as your profile page."
        )
    return project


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
def update_profile(
    user,
    *,
    display_name: str | object = _UNSET,
    bio: str | object = _UNSET,
    picture: bytes | None = None,
    remove_picture: bool = False,
    profile_project: str | None | object = _UNSET,
):
    fields: list[str] = []
    old_profile_id = user.profile_project_id
    if display_name is not _UNSET:
        user.display_name = clean_display_name(display_name)
        fields.append("display_name")
    if bio is not _UNSET:
        user.bio = clean_bio(bio)
        fields.append("bio")
    if profile_project is not _UNSET:
        user.profile_project = resolve_profile_project(user, profile_project)
        fields.append("profile_project")
    old_key = user.picture_key
    new_key = ""
    if picture:
        ctype = sniff_picture(picture)
        new_key = f"profiles/{user.pk}/{uuid.uuid4().hex}"
        get_store().put(new_key, picture, ctype)
        user.picture_key = new_key
        user.picture_type = ctype
        fields += ["picture_key", "picture_type"]
    elif remove_picture and old_key:
        user.picture_key = ""
        user.picture_type = ""
        fields += ["picture_key", "picture_type"]
    if not fields:
        return user
    try:
        user.save(update_fields=fields)
    except Exception:
        if new_key:
            get_store().delete(new_key)
        raise
    drop = old_key if old_key and old_key != user.picture_key else ""
    if drop:
        transaction.on_commit(lambda key=drop: get_store().delete(key))
    _refresh_profile_previews(user, old_profile_id, fields)
    return user


def _refresh_profile_previews(user, old_profile_id, fields: list[str]) -> None:
    """Re-capture thumbnails whose rendering depends on what just changed.

    A profile project renders at `/` and usually reads `/_profile.json`, so a
    new or dropped profile project, or new profile data, changes its picture.
    """
    from apps.pages.previews import schedule_preview

    ids = set()
    if user.profile_project_id != old_profile_id:
        ids.update(pk for pk in (old_profile_id, user.profile_project_id) if pk)
    elif user.profile_project_id and set(fields) - {"profile_project"}:
        ids.add(user.profile_project_id)
    for project in Project.objects.filter(pk__in=ids, owner=user):
        schedule_preview(project)
