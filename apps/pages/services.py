"""Publish, list, share, and delete. The dashboard and the MCP both call this."""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlparse

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core import signing
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.http import Http404
from django.utils import timezone

from . import moderation
from .content import content_type_for, suffix_rejected
from .models import Project, ProjectAlias, ProjectFile, ProjectGrant, Upload
from .names import RESERVED, is_label, normalize_label
from .storage import get_store

# One path segment. Spaces, quotes, and encoded separators are not file names.
PATH_SEGMENT = re.compile(r"^[A-Za-z0-9._~-]+$")
DELETE_SALT = "vpages.delete"
DELETE_MAX_AGE = 600
MAX_GRANTS = 50
UPLOAD_TTL = 20 * 60
MAX_OPEN_UPLOADS = 40
TITLE_MAX = 80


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
        if part == ".." or not PATH_SEGMENT.fullmatch(part):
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


@dataclass
class _Incoming:
    path: str
    data: bytes | None
    sha256: str
    size: int
    storage_key: str
    upload: Upload | None


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _decode(user, item: dict) -> _Incoming:
    if not isinstance(item, dict):
        raise ValidationError("Each file must be an object with path and text, content_base64, or upload_id.")
    path = normalize_project_path(str(item.get("path") or ""))
    text = item.get("text")
    encoded = item.get("content_base64")
    upload_id = item.get("upload_id")
    sources = [text is not None, bool(encoded), bool(upload_id)]
    if sum(sources) != 1:
        raise ValidationError(f"{path}: send text, content_base64, or upload_id, and only one of them.")
    if text is not None:
        if not isinstance(text, str):
            raise ValidationError(f"{path}: text must be a string. Use content_base64 or upload_id for binary files.")
        data = text.encode("utf-8")
    elif encoded:
        if not isinstance(encoded, str):
            raise ValidationError(f"{path}: content_base64 must be a string.")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValidationError(f"{path}: content_base64 is not valid base64.") from exc
    else:
        return _incoming_upload(user, path, upload_id)
    if len(data) > settings.MAX_FILE_BYTES:
        raise ValidationError(f"{path} is over the per-file size cap.")
    return _Incoming(path, data, _sha256(data), len(data), "", None)


def _incoming_upload(user, path: str, upload_id) -> _Incoming:
    try:
        parsed = uuid.UUID(str(upload_id))
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{path}: upload_id is not an upload.") from exc
    upload = Upload.objects.select_for_update().filter(pk=parsed, owner=user).first()
    if upload is None or upload.consumed_at or upload.expires_at <= timezone.now() or not upload.storage_key:
        raise ValidationError(f"{path}: that upload is missing, expired, or has not been uploaded yet.")
    if upload.size is None or upload.size > settings.MAX_FILE_BYTES:
        raise ValidationError(f"{path} is over the per-file size cap.")
    return _Incoming(path, None, upload.sha256, upload.size, upload.storage_key, upload)


def _as_uuid(raw: str) -> uuid.UUID | None:
    text = (raw or "").strip()
    try:
        parsed = uuid.UUID(text)
    except (ValueError, AttributeError, TypeError):
        return None
    if str(parsed) != text.lower():
        return None
    return parsed


def _check_slug(slug: str) -> str:
    slug = normalize_label(slug)
    if _as_uuid(slug) is not None or not is_label(slug) or slug in RESERVED:
        raise ValidationError(
            "Project names are one DNS label: lowercase letters, digits, and hyphens, "
            "not a reserved name or a project id."
        )
    return slug


def _check_title(title: str) -> str:
    if not isinstance(title, str):
        raise ValidationError("A title has to be text.")
    cleaned = " ".join(title.split())
    if any(ord(ch) < 32 for ch in cleaned):
        raise ValidationError("A title has to be one line.")
    if len(cleaned) > TITLE_MAX:
        raise ValidationError(f"A title has to be {TITLE_MAX} characters or fewer.")
    return cleaned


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
        try:
            validate_email(email)
        except ValidationError:
            raise ValidationError(f"{raw!r} is not an email address.") from None
        if email == owner:
            continue
        if email not in seen:
            seen.add(email)
            cleaned.append(email)
    return cleaned


def _check_mode(mode: str) -> str:
    if mode not in ("replace", "patch"):
        raise ValidationError("mode must be 'replace' or 'patch'.")
    return mode


@transaction.atomic
def publish(
    user,
    slug: str,
    files: list[dict],
    visibility: str | None = None,
    mode: str = "replace",
    *,
    title: str | None = None,
    slug_to: str | None = None,
) -> Project:
    """Write a project. replace drops files you do not send. patch keeps them.

    visibility is stored only when the project is created. A later publish
    leaves it alone, so a file refresh cannot flip a public project back.
    `slug` may be the stable id, the current slug, or a former slug. A former
    slug updates that same project. title and slug_to change the name and the
    address when they are passed. Omit them to leave both alone.
    """
    mode = _check_mode(mode)
    if visibility:
        visibility = _check_visibility(visibility)
    else:
        visibility = None
    if not isinstance(files, list) or not files:
        raise ValidationError("files must be a non-empty list.")
    if len(files) > settings.MAX_FILES_PER_PROJECT:
        raise ValidationError(f"A project can have at most {settings.MAX_FILES_PER_PROJECT} files.")

    get_user_model().objects.select_for_update().get(pk=user.pk)
    existing = _find(user, slug, lock=True)
    if existing is None:
        slug = _check_slug(slug)
        if slug_to is not None and _check_slug(slug_to) != slug:
            raise ValidationError("A new project takes its address from project. Use set_project to change it later.")
    else:
        slug = existing.slug
    incoming: dict[str, _Incoming] = {}
    for item in files:
        staged = _decode(user, item)
        if staged.path in incoming:
            raise ValidationError(f"{staged.path} is listed more than once.")
        reused = staged.upload is not None and any(
            other.upload is not None and other.upload.pk == staged.upload.pk for other in incoming.values()
        )
        if reused:
            raise ValidationError(f"{staged.path}: that upload is already used in this publish.")
        incoming[staged.path] = staged

    kept: list[ProjectFile] = []
    if mode == "patch" and existing is not None:
        kept = [item for item in existing.files.all() if item.path not in incoming]
    paths = set(incoming) | {item.path for item in kept}
    if "index.html" not in paths:
        raise ValidationError("A project needs an index.html at its root.")
    if len(paths) > settings.MAX_FILES_PER_PROJECT:
        raise ValidationError(f"A project can have at most {settings.MAX_FILES_PER_PROJECT} files.")

    total = sum(item.size for item in incoming.values()) + sum(item.size for item in kept)
    if total > settings.MAX_PROJECT_BYTES:
        raise ValidationError("This project is over the per-project size cap.")

    others = ProjectFile.objects.filter(project__owner=user)
    if existing is not None:
        others = others.exclude(project=existing)
    used = others.aggregate(n=Sum("size"))["n"] or 0
    if used + total > settings.MAX_USER_BYTES:
        raise ValidationError("This would put you over the per-user size cap.")

    # Before the project row or any new object. The caller records a block
    # after this transaction ends, so a suspension is not rolled back with it.
    store = get_store()
    for path, staged in incoming.items():
        payload = staged.data if staged.data is not None else store.get(staged.storage_key)
        moderation.review_bytes(user, path, payload, drop_key=staged.storage_key)

    if existing is None:
        if visibility is None:
            raise ValidationError("A new project needs visibility: public or private.")
        project = Project.objects.create(
            owner=user,
            slug=slug,
            visibility=visibility,
            title=_check_title(title) if title is not None else "",
        )
    else:
        project = existing
        if slug_to is not None:
            project = _rename(project, slug_to)
        if title is not None:
            project.title = _check_title(title)
            project.save(update_fields=["title", "updated_at"])
    if mode == "replace":
        old_keys = list(project.files.values_list("storage_key", flat=True))
    else:
        old_keys = list(project.files.filter(path__in=incoming).values_list("storage_key", flat=True))
    written: list[tuple[str, str, int, str, str]] = []
    try:
        for path, staged in incoming.items():
            if staged.storage_key:
                key = staged.storage_key
            else:
                key = f"pages/{project.id}/{uuid.uuid4().hex}"
                store.put(key, staged.data or b"", content_type_for(path))
            written.append((path, key, staged.size, staged.sha256, content_type_for(path)))
    except Exception:
        for path, key, _, _, _ in written:
            if not incoming[path].storage_key:
                store.delete(key)
        raise

    if mode == "replace":
        project.files.all().delete()
    else:
        project.files.filter(path__in=incoming).delete()
    ProjectFile.objects.bulk_create(
        [
            ProjectFile(project=project, path=path, storage_key=key, size=size, sha256=sha, content_type=ctype)
            for path, key, size, sha, ctype in written
        ]
    )
    now = timezone.now()
    for staged in incoming.values():
        if staged.upload is None:
            continue
        staged.upload.consumed_at = now
        staged.upload.storage_key = ""
        staged.upload.save(update_fields=["consumed_at", "storage_key"])
    project.save(update_fields=["updated_at"])

    def _drop_old():
        for key in old_keys:
            if key:
                store.delete(key)

    transaction.on_commit(_drop_old)
    return project


def create_upload(user) -> dict:
    """A short-lived URL. The caller PUTs raw bytes, then publish names the file."""
    _purge_expired()
    open_count = Upload.objects.filter(owner=user, consumed_at__isnull=True, expires_at__gt=timezone.now()).count()
    if open_count >= MAX_OPEN_UPLOADS:
        raise ValidationError("Too many unfinished uploads. Publish them or wait for them to expire.")
    token = secrets.token_urlsafe(32)
    upload = Upload.objects.create(
        owner=user,
        token_hash=_sha256(token.encode()),
        expires_at=timezone.now() + timedelta(seconds=UPLOAD_TTL),
    )
    return {
        "id": str(upload.id),
        "url": f"{settings.PUBLIC_URL}/_upload/{token}",
        "method": "PUT",
        "expires_in": UPLOAD_TTL,
        "max_bytes": settings.MAX_FILE_BYTES,
    }


@transaction.atomic
def write_upload(token: str, data: bytes) -> dict:
    if len(data) > settings.MAX_FILE_BYTES:
        raise ValidationError("That file is over the per-file size cap.")
    upload = Upload.objects.select_for_update().filter(token_hash=_sha256(token.encode())).first()
    if upload is None or upload.consumed_at or upload.expires_at <= timezone.now():
        raise Http404()
    digest = _sha256(data)
    moderation.review_bytes(upload.owner, "upload", data)
    key = f"uploads/{upload.id}/{uuid.uuid4().hex}"
    store = get_store()
    store.put(key, data, "application/octet-stream")
    old = upload.storage_key
    try:
        upload.storage_key = key
        upload.size = len(data)
        upload.sha256 = digest
        upload.save(update_fields=["storage_key", "size", "sha256"])
    except Exception:
        store.delete(key)
        raise
    if old:
        transaction.on_commit(lambda old_key=old: get_store().delete(old_key))
    return {"id": str(upload.id), "bytes": len(data), "sha256": digest}


def _purge_expired() -> None:
    now = timezone.now()
    expired = list(Upload.objects.filter(expires_at__lte=now, consumed_at__isnull=True))
    keys = [item.storage_key for item in expired if item.storage_key]
    if expired:
        Upload.objects.filter(pk__in=[item.pk for item in expired]).delete()
    stale = now - timedelta(seconds=UPLOAD_TTL)
    Upload.objects.filter(consumed_at__isnull=False, consumed_at__lte=stale).delete()
    if keys:
        transaction.on_commit(lambda keys=list(keys): _delete_keys(keys))


def _delete_keys(keys: list[str]) -> None:
    store = get_store()
    for key in keys:
        store.delete(key)


def list_projects(user) -> list[dict]:
    projects = Project.objects.filter(owner=user).prefetch_related("files", "grants", "aliases")
    return [_summary(project) for project in projects]


def _summary(project: Project) -> dict:
    return {
        "id": str(project.id),
        "project": project.slug,
        "title": project.title,
        "slug": project.slug,
        "former_slugs": sorted(alias.slug for alias in project.aliases.all()),
        "url": project_url(project.owner.handle, project.slug),
        "visibility": project.visibility,
        "bytes": sum(f.size for f in project.files.all()),
        "files": [
            {"path": item.path, "bytes": item.size, "sha256": item.sha256}
            for item in sorted(project.files.all(), key=lambda item: item.path)
        ],
        "allowlist": sorted(g.email for g in project.grants.all()),
        "updated_at": project.updated_at.isoformat(),
    }


def _find(user, ref: str, *, lock: bool) -> Project | None:
    """The project for an id, a current slug, or a former slug.

    None means the ref is a free slug, so publish may create it. An unknown
    id is an error rather than a new project whose address is that id.
    """
    parsed = _as_uuid(ref or "")
    rows = Project.objects.select_for_update() if lock else Project.objects
    if parsed is not None:
        project = rows.filter(owner=user, pk=parsed).first()
        if project is None:
            raise ValidationError("No project with that id.")
        return project
    slug = _check_slug(ref)
    project = rows.filter(owner=user, slug=slug).first()
    if project is not None:
        return project
    alias = ProjectAlias.objects.filter(owner=user, slug=slug).only("project_id").first()
    if alias is None:
        return None
    return rows.get(pk=alias.project_id)


def get_owned(user, ref: str) -> Project:
    project = _find(user, ref, lock=False)
    if project is None:
        raise ValidationError(f"No project named {_check_slug(ref)!r}.")
    return Project.objects.prefetch_related("files", "grants", "aliases").get(pk=project.pk)


def _rename(project: Project, new_slug: str) -> Project:
    new_slug = _check_slug(new_slug)
    if new_slug == project.slug:
        return project
    owner_id = project.owner_id
    if Project.objects.filter(owner_id=owner_id, slug=new_slug).exclude(pk=project.pk).exists():
        raise ValidationError(f"{new_slug} is already a project.")
    taken = ProjectAlias.objects.filter(owner_id=owner_id, slug=new_slug).first()
    if taken is not None and taken.project_id != project.pk:
        raise ValidationError(f"{new_slug} still opens another project.")
    try:
        with transaction.atomic():
            if taken is not None:
                taken.delete()
            ProjectAlias.objects.create(owner_id=owner_id, project=project, slug=project.slug)
            project.slug = new_slug
            project.save(update_fields=["slug", "updated_at"])
    except IntegrityError as exc:
        raise ValidationError(f"{new_slug} is already a project.") from exc
    return project


@transaction.atomic
def set_project(user, ref: str, title: str | None = None, slug: str | None = None) -> dict:
    """Change the title, the address, or both. The id stays."""
    if title is None and slug is None:
        raise ValidationError("Pass a title, a slug, or both.")
    get_user_model().objects.select_for_update().get(pk=user.pk)
    project = _find(user, ref, lock=True)
    if project is None:
        raise ValidationError(f"No project named {_check_slug(ref)!r}.")
    if slug is not None:
        project = _rename(project, slug)
    if title is not None:
        project.title = _check_title(title)
        project.save(update_fields=["title", "updated_at"])
    return _summary(Project.objects.prefetch_related("files", "grants", "aliases").get(pk=project.pk))


def former_location(handle: str, slug: str, relative: str, ended_slash: bool) -> str | None:
    """Where a former slug should send the visitor, or None when it is unknown."""
    if not is_label(handle) or not is_label(slug):
        return None
    alias = (
        ProjectAlias.objects.filter(owner__handle=handle, owner__is_active=True, slug=slug)
        .select_related("project")
        .first()
    )
    if alias is None:
        return None
    current = alias.project.slug
    if not relative:
        return f"/{current}/"
    path = f"/{current}/{relative}"
    if ended_slash:
        return f"{path}/"
    return path


@transaction.atomic
def set_visibility(user, slug: str, visibility: str, allowlist: list[str] | None) -> dict:
    project = get_owned(user, slug)
    project.visibility = _check_visibility(visibility)
    emails = _normalize_allowlist(allowlist, user.email)
    project.save(update_fields=["visibility", "updated_at"])
    project.grants.all().delete()
    ProjectGrant.objects.bulk_create([ProjectGrant(project=project, email=email) for email in emails])
    project.refresh_from_db()
    return _summary(Project.objects.prefetch_related("files", "grants", "aliases").get(pk=project.pk))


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
    project = get_owned(user, slug)
    return signing.dumps({"u": user.pk, "p": str(project.pk)}, salt=DELETE_SALT)


def delete_project(user, slug: str, token: str) -> dict:
    project = get_owned(user, slug)
    try:
        data = signing.loads(token, salt=DELETE_SALT, max_age=DELETE_MAX_AGE)
    except signing.BadSignature as exc:
        raise ValidationError(
            "confirm_token is expired or doesn't match this project. Ask again to get a fresh one."
        ) from exc
    if data.get("u") != user.pk or data.get("p") != str(project.pk):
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
