"""Publish, list, share, and delete. The dashboard and the MCP both call this."""

from __future__ import annotations

import base64
import binascii
import uuid
from urllib.parse import urlparse

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core import signing
from django.db import transaction
from django.db.models import Sum

from .content import content_type_for, suffix_rejected
from .models import Project, ProjectFile, ProjectGrant
from .names import RESERVED, is_label, normalize_label
from .storage import get_store

DELETE_SALT = "vpages.delete"
DELETE_MAX_AGE = 600
MAX_GRANTS = 50


def project_url(handle: str, slug: str) -> str:
    scheme = urlparse(settings.PUBLIC_URL).scheme or "https"
    return f"{scheme}://{handle}.{settings.PARENT_HOST}/{slug}/"


def normalize_project_path(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValidationError("Every file needs a path.")
    if "\\" in raw or "\x00" in raw:
        raise ValidationError(f"{raw!r} is not a safe path.")
    parts = []
    for part in raw.replace("\\", "/").split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ValidationError(f"{raw!r} is not a safe path.")
        parts.append(part)
    if not parts:
        raise ValidationError("Every file needs a path.")
    path = "/".join(parts)
    if len(path) > 240:
        raise ValidationError(f"{path} is too long.")
    if suffix_rejected(path):
        raise ValidationError(f"{path} is not a static file.")
    return path


def _decode(item: dict) -> tuple[str, bytes]:
    if not isinstance(item, dict):
        raise ValidationError("Each file must be an object with path and text or content_base64.")
    path = normalize_project_path(str(item.get("path") or ""))
    text = item.get("text")
    encoded = item.get("content_base64")
    if text is not None and encoded:
        raise ValidationError(f"{path}: send text or content_base64, not both.")
    if text is None and not encoded:
        raise ValidationError(f"{path}: missing text or content_base64.")
    if text is not None:
        if not isinstance(text, str):
            raise ValidationError(f"{path}: text must be a string. Use content_base64 for binary files.")
        data = text.encode("utf-8")
    else:
        if not isinstance(encoded, str):
            raise ValidationError(f"{path}: content_base64 must be a string.")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValidationError(f"{path}: content_base64 is not valid base64.") from exc
    if len(data) > settings.MAX_FILE_BYTES:
        raise ValidationError(f"{path} is over the per-file size cap.")
    return path, data


def _check_slug(slug: str) -> str:
    slug = normalize_label(slug)
    if not is_label(slug) or slug in RESERVED:
        raise ValidationError(
            "Project names are one DNS label: lowercase letters, digits, and hyphens, "
            "not a reserved name."
        )
    return slug


def _check_visibility(visibility: str) -> str:
    if visibility not in (Project.PUBLIC, Project.PRIVATE):
        raise ValidationError("visibility must be 'public' or 'private'.")
    return visibility


def _normalize_allowlist(emails: list[str] | None, owner_email: str) -> list[str]:
    if emails is None:
        return []
    if not isinstance(emails, list):
        raise ValidationError("allowlist must be a list of email addresses.")
    if len(emails) > MAX_GRANTS:
        raise ValidationError(f"A project can be shared with at most {MAX_GRANTS} people.")
    cleaned = []
    seen = set()
    owner = (owner_email or "").strip().lower()
    for raw in emails:
        if not isinstance(raw, str):
            raise ValidationError("allowlist entries must be email addresses.")
        email = raw.strip().lower()
        if "@" not in email or email.startswith("@") or email.endswith("@") or " " in email:
            raise ValidationError(f"{raw!r} is not an email address.")
        if email == owner:
            continue
        if email not in seen:
            seen.add(email)
            cleaned.append(email)
    return cleaned


@transaction.atomic
def publish(user, slug: str, files: list[dict], visibility: str) -> Project:
    """Replace a project's files. There is no partial update."""
    slug = _check_slug(slug)
    visibility = _check_visibility(visibility)
    if not isinstance(files, list) or not files:
        raise ValidationError("files must be a non-empty list.")
    if len(files) > settings.MAX_FILES_PER_PROJECT:
        raise ValidationError(f"A project can have at most {settings.MAX_FILES_PER_PROJECT} files.")

    decoded: dict[str, bytes] = {}
    for item in files:
        path, data = _decode(item)
        if path in decoded:
            raise ValidationError(f"{path} is listed more than once.")
        decoded[path] = data
    if "index.html" not in decoded:
        raise ValidationError("A project needs an index.html at its root.")

    total = sum(len(data) for data in decoded.values())
    if total > settings.MAX_PROJECT_BYTES:
        raise ValidationError("This project is over the per-project size cap.")

    type(user).objects.select_for_update().get(pk=user.pk)
    existing = Project.objects.select_for_update().filter(owner=user, slug=slug).first()
    others = ProjectFile.objects.filter(project__owner=user)
    if existing is not None:
        others = others.exclude(project=existing)
    used = others.aggregate(n=Sum("size"))["n"] or 0
    if used + total > settings.MAX_USER_BYTES:
        raise ValidationError("This would put you over the per-user size cap.")

    project = existing or Project.objects.create(owner=user, slug=slug, visibility=visibility)
    old_keys = list(project.files.values_list("storage_key", flat=True))
    store = get_store()
    written: list[tuple[str, str, int, str]] = []
    try:
        for path, data in decoded.items():
            key = f"pages/{project.id}/{uuid.uuid4().hex}"
            ctype = content_type_for(path)
            store.put(key, data, ctype)
            written.append((path, key, len(data), ctype))
    except Exception:
        for _, key, _, _ in written:
            store.delete(key)
        raise

    project.files.all().delete()
    ProjectFile.objects.bulk_create(
        [
            ProjectFile(project=project, path=path, storage_key=key, size=size, content_type=ctype)
            for path, key, size, ctype in written
        ]
    )
    project.visibility = visibility
    project.save(update_fields=["visibility", "updated_at"])

    def _drop_old():
        for key in old_keys:
            store.delete(key)

    transaction.on_commit(_drop_old)
    return project


def list_projects(user) -> list[dict]:
    projects = Project.objects.filter(owner=user).prefetch_related("files", "grants")
    return [_summary(project) for project in projects]


def _summary(project: Project) -> dict:
    return {
        "project": project.slug,
        "url": project_url(project.owner.handle, project.slug),
        "visibility": project.visibility,
        "bytes": sum(f.size for f in project.files.all()),
        "files": sorted(f.path for f in project.files.all()),
        "allowlist": sorted(g.email for g in project.grants.all()),
        "updated_at": project.updated_at.isoformat(),
    }


def get_owned(user, slug: str) -> Project:
    slug = normalize_label(slug)
    try:
        return Project.objects.prefetch_related("files", "grants").get(owner=user, slug=slug)
    except Project.DoesNotExist:
        raise ValidationError(f"No project named {slug!r}.") from None


@transaction.atomic
def set_visibility(user, slug: str, visibility: str, allowlist: list[str] | None) -> dict:
    project = get_owned(user, slug)
    project.visibility = _check_visibility(visibility)
    emails = _normalize_allowlist(allowlist, user.email)
    project.save(update_fields=["visibility", "updated_at"])
    project.grants.all().delete()
    ProjectGrant.objects.bulk_create([ProjectGrant(project=project, email=email) for email in emails])
    project.refresh_from_db()
    return _summary(Project.objects.prefetch_related("files", "grants").get(pk=project.pk))


def add_grant(user, slug: str, email: str) -> Project:
    project = get_owned(user, slug)
    submitted = (email or "").strip().lower()
    emails = _normalize_allowlist([*(g.email for g in project.grants.all()), email], user.email)
    if submitted not in emails:
        raise ValidationError("Enter the email address of the person you want to share with.")
    project.grants.all().delete()
    ProjectGrant.objects.bulk_create([ProjectGrant(project=project, email=item) for item in emails])
    return project


def remove_grant(user, slug: str, email: str) -> Project:
    project = get_owned(user, slug)
    project.grants.filter(email=(email or "").strip().lower()).delete()
    return project


def make_delete_token(user, slug: str) -> str:
    return signing.dumps({"u": user.pk, "s": slug}, salt=DELETE_SALT)


def delete_project(user, slug: str, token: str) -> dict:
    project = get_owned(user, slug)
    try:
        data = signing.loads(token, salt=DELETE_SALT, max_age=DELETE_MAX_AGE)
    except signing.BadSignature as exc:
        raise ValidationError(
            "confirm_token is expired or doesn't match this project. Ask again to get a fresh one."
        ) from exc
    if data.get("u") != user.pk or data.get("s") != project.slug:
        raise ValidationError(
            "confirm_token is expired or doesn't match this project. Ask again to get a fresh one."
        )
    summary = _summary(project)
    keys = list(project.files.values_list("storage_key", flat=True))
    project.delete()
    store = get_store()

    def _drop():
        for key in keys:
            store.delete(key)

    transaction.on_commit(_drop)
    summary["deleted"] = True
    return summary
