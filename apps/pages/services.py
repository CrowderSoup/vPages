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

from . import previews
from .content import content_type_for, is_text_content_type, suffix_rejected
from .models import Project, ProjectAlias, ProjectFile, ProjectGrant, Upload, UploadStage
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
    if upload is None or upload.stage() is not UploadStage.STAGED:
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
    store = get_store()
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
        staged.upload.consume(now)
    project.preview_due_at = now + timedelta(seconds=settings.PREVIEW_DEBOUNCE_SECONDS)
    project.save(update_fields=["updated_at", "preview_due_at"])

    def _drop_old():
        for key in old_keys:
            if key:
                store.delete(key)

    transaction.on_commit(_drop_old)
    transaction.on_commit(previews.notify_worker)
    return project


def create_upload(user) -> dict:
    """A short-lived URL. The caller PUTs raw bytes, then publish names the file."""
    _purge_expired()
    open_count = Upload.objects.filter(owner=user).open().count()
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
    if upload is None or upload.stage() not in (UploadStage.WAITING, UploadStage.STAGED):
        raise Http404()
    digest = _sha256(data)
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
    expired = list(Upload.objects.expired(now))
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
    projects = Project.objects.filter(owner=user).select_related("owner").prefetch_related("files", "grants", "aliases")
    return [_summary(project) for project in projects]


def list_shared_projects(user) -> list[dict]:
    """Private projects owned by someone else and shared with this user's email."""
    email = (user.email or "").strip().lower()
    if not email:
        return []
    projects = (
        Project.objects.filter(visibility=Project.PRIVATE, grants__email=email, owner__is_active=True)
        .exclude(owner=user)
        .select_related("owner")
        .prefetch_related("files", "aliases")
        .distinct()
        .order_by("owner__handle", "slug")
    )
    return [_summary(project, include_allowlist=False) for project in projects]


def is_profile_project(project: Project, owner=None) -> bool:
    """True when `project` is what its owner's root address serves.

    Pass `owner` when it is already loaded (the signed-in user, say) to skip a query.
    """
    owner = owner if owner is not None else project.owner
    return (
        project.visibility == Project.PUBLIC
        and owner.is_active
        and owner.pk == project.owner_id
        and owner.profile_project_id == project.pk
    )


def profile_conflicts(user, project: Project) -> list[str]:
    """Warnings for paths of the profile page that another project's address hides.

    The profile project is served at `/`, but `/<slug>/` belongs to a project
    (or a former slug) when one exists, so a folder of the same name in the
    profile page can't be reached.
    """
    if not user.profile_project_id:
        return []
    active = Project.objects.filter(pk=user.profile_project_id).first()
    if active is None or not is_profile_project(active, user):
        return []
    # First segment of every file: a folder, or a bare file named like a slug.
    tops = {path.split("/", 1)[0] for path in active.files.values_list("path", flat=True)}
    if project.pk == active.pk:
        taken = set(Project.objects.filter(owner=user).exclude(pk=active.pk).values_list("slug", flat=True))
        taken |= set(ProjectAlias.objects.filter(owner=user).exclude(project=active).values_list("slug", flat=True))
        hidden = sorted(tops & taken)
    else:
        names = {project.slug, *(alias.slug for alias in project.aliases.all())}
        hidden = sorted(tops & names)
    return [
        f"/{name}/ on your profile page is hidden by the project at /{name}/. Rename one of them to reach both."
        for name in hidden
    ]


def _root_url(handle: str) -> str:
    scheme = urlparse(settings.PUBLIC_URL).scheme or "https"
    return f"{scheme}://{handle}.{settings.PARENT_HOST}/"


def _summary(project: Project, *, include_allowlist: bool = True) -> dict:
    is_profile = is_profile_project(project)
    data = {
        "id": str(project.id),
        "owner": project.owner.handle,
        "project": project.slug,
        "title": project.title,
        "slug": project.slug,
        "former_slugs": sorted(alias.slug for alias in project.aliases.all()),
        "url": _root_url(project.owner.handle) if is_profile else project_url(project.owner.handle, project.slug),
        "visibility": project.visibility,
        "is_profile": is_profile,
        "bytes": sum(f.size for f in project.files.all()),
        "files": [
            {"path": item.path, "bytes": item.size, "sha256": item.sha256}
            for item in sorted(project.files.all(), key=lambda item: item.path)
        ],
        "updated_at": project.updated_at.isoformat(),
    }
    if include_allowlist:
        data["allowlist"] = sorted(g.email for g in project.grants.all())
    return data


def _find_by_owner_handle(handle: str, slug_ref: str) -> Project | None:
    handle = normalize_label(handle)
    if not is_label(handle):
        return None
    slug = normalize_label(slug_ref)
    if not is_label(slug):
        return None
    project = (
        Project.objects.select_related("owner")
        .prefetch_related("files", "grants", "aliases")
        .filter(owner__handle=handle, owner__is_active=True, slug=slug)
        .first()
    )
    if project is not None:
        return project
    alias = (
        ProjectAlias.objects.filter(owner__handle=handle, owner__is_active=True, slug=slug)
        .only("project_id")
        .first()
    )
    if alias is None:
        return None
    return (
        Project.objects.select_related("owner")
        .prefetch_related("files", "grants", "aliases")
        .filter(pk=alias.project_id)
        .first()
    )


def get_viewable(user, ref: str, *, owner: str | None = None) -> Project:
    """Resolve any project this user may view: owned, shared with them, or public by owner/slug."""
    from .access import can_view

    raw = (ref or "").strip()
    if not raw:
        raise ValidationError("Pass a project id, slug, or owner/slug.")

    parsed = _as_uuid(raw)
    if parsed is not None:
        project = (
            Project.objects.select_related("owner")
            .prefetch_related("files", "grants", "aliases")
            .filter(pk=parsed, owner__is_active=True)
            .first()
        )
        if project is None or not can_view(user, project):
            raise ValidationError("No project with that id.")
        return project

    if "/" in raw:
        parts = [part for part in raw.strip("/").split("/") if part]
        if len(parts) != 2:
            raise ValidationError("Use owner/slug to refer to someone else's project.")
        target_owner, slug_ref = parts
        if owner and normalize_label(owner) != normalize_label(target_owner):
            raise ValidationError("owner does not match the handle in project.")
        project = _find_by_owner_handle(target_owner, slug_ref)
        if project is None or not can_view(user, project):
            raise ValidationError(f"No project named {raw!r}.")
        return project

    if owner:
        project = _find_by_owner_handle(owner, raw)
        if project is None or not can_view(user, project):
            raise ValidationError(f"No project named {owner}/{raw}.")
        return project

    owned = _find(user, raw, lock=False)
    if owned is not None:
        return Project.objects.select_related("owner").prefetch_related("files", "grants", "aliases").get(pk=owned.pk)

    email = (user.email or "").strip().lower()
    slug = _check_slug(raw)
    if email:
        shared_qs = (
            Project.objects.filter(visibility=Project.PRIVATE, grants__email=email, owner__is_active=True)
            .exclude(owner=user)
            .select_related("owner")
            .prefetch_related("files", "grants", "aliases")
            .distinct()
        )
        matches = list(shared_qs.filter(slug=slug))
        if not matches:
            alias_ids = list(
                ProjectAlias.objects.filter(
                    slug=slug,
                    project__visibility=Project.PRIVATE,
                    project__grants__email=email,
                    owner__is_active=True,
                )
                .exclude(owner=user)
                .values_list("project_id", flat=True)
                .distinct()
            )
            if alias_ids:
                matches = list(
                    Project.objects.filter(pk__in=alias_ids)
                    .select_related("owner")
                    .prefetch_related("files", "grants", "aliases")
                )
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            names = ", ".join(sorted(f"{m.owner.handle}/{m.slug}" for m in matches))
            raise ValidationError(f"More than one shared project uses {slug!r}: {names}. Pass id or owner/slug.")
    raise ValidationError(f"No project named {slug!r}.")


def create_view_link(
    user,
    ref: str,
    *,
    path: str = "",
    expires_in: int | None = None,
    owner: str | None = None,
) -> dict:
    """Return a browser URL for a project this user can view (minting a short-lived auth handoff if private)."""
    from .access import (
        AGENT_VIEW_MAX_TTL,
        AGENT_VIEW_MIN_TTL,
        AGENT_VIEW_TTL,
        AGENT_VIEWER_MAX_AGE,
        accept_url,
        make_handoff,
        normalize_view_path,
    )

    project = get_viewable(user, ref, owner=owner)
    ttl = AGENT_VIEW_TTL if expires_in is None else int(expires_in)
    if ttl < AGENT_VIEW_MIN_TTL or ttl > AGENT_VIEW_MAX_TTL:
        raise ValidationError(f"expires_in must be between {AGENT_VIEW_MIN_TTL} and {AGENT_VIEW_MAX_TTL} seconds.")
    next_path = normalize_view_path(project.slug, path)
    scheme = urlparse(settings.PUBLIC_URL).scheme or "https"
    if is_profile_project(project):
        cleaned = (path or "").strip()
        if not cleaned or cleaned == "/":
            root_path = "/"
        else:
            root_path = f"/{normalize_project_path(cleaned.strip('/'))}"
            if cleaned.endswith("/"):
                root_path += "/"
        target_url = f"{scheme}://{project.owner.handle}.{settings.PARENT_HOST}{root_path}"
    else:
        target_url = f"{scheme}://{project.owner.handle}.{settings.PARENT_HOST}{next_path}"

    if project.visibility == Project.PRIVATE:
        token = make_handoff(
            user,
            project.owner.handle,
            project.slug,
            next_path,
            ttl=ttl,
            cookie_max_age=AGENT_VIEWER_MAX_AGE,
        )
        return {
            "id": str(project.id),
            "owner": project.owner.handle,
            "slug": project.slug,
            "title": project.title,
            "visibility": project.visibility,
            "url": accept_url(project.owner.handle, token, next_path),
            "target_url": target_url,
            "requires_auth": True,
            "expires_in": ttl,
            "session_seconds": AGENT_VIEWER_MAX_AGE,
        }
    return {
        "id": str(project.id),
        "owner": project.owner.handle,
        "slug": project.slug,
        "title": project.title,
        "visibility": project.visibility,
        "url": target_url,
        "target_url": target_url,
        "requires_auth": False,
        "expires_in": None,
        "session_seconds": None,
    }


READ_FILE_DEFAULT_MAX_BYTES = 200_000
READ_FILE_HARD_MAX_BYTES = 512_000


def read_project_file(
    user,
    ref: str,
    path: str = "index.html",
    *,
    owner: str | None = None,
    max_bytes: int = READ_FILE_DEFAULT_MAX_BYTES,
    include_base64: bool = False,
) -> dict:
    """Read a file from any project the user can view.

    Returns inline UTF-8 text for text/JSON/HTML files up to max_bytes. For larger
    or binary files, returns a short-lived signed download_url (120s TTL) so agents
    can fetch the raw bytes without bloating tool context.
    """
    from .access import DOWNLOAD_TTL, make_download_token

    project = get_viewable(user, ref, owner=owner)
    raw_path = (path or "").strip()
    if not raw_path or raw_path == "/":
        wanted = "index.html"
    else:
        cleaned = raw_path.strip("/")
        wanted = normalize_project_path(cleaned)

    by_path = {item.path: item for item in project.files.all()}
    stored = by_path.get(wanted)
    if stored is None and f"{wanted}/index.html" in by_path:
        stored = by_path[f"{wanted}/index.html"]
    if stored is None:
        sample = sorted(by_path)[:12]
        hint = f" Available: {', '.join(sample)}." if sample else ""
        raise ValidationError(f"No file {wanted!r} in {project.owner.handle}/{project.slug}.{hint}")

    limit = max(1, min(int(max_bytes or READ_FILE_DEFAULT_MAX_BYTES), READ_FILE_HARD_MAX_BYTES))
    raw = get_store().get(stored.storage_key)
    result = {
        "id": str(project.id),
        "owner": project.owner.handle,
        "slug": project.slug,
        "path": stored.path,
        "content_type": stored.content_type,
        "bytes": stored.size,
        "sha256": stored.sha256,
    }

    text_body: str | None = None
    if is_text_content_type(stored.content_type):
        try:
            text_body = raw.decode("utf-8")
        except UnicodeDecodeError:
            text_body = None

    if text_body is not None:
        if len(raw) <= limit:
            result.update({"encoding": "utf-8", "text": text_body, "truncated": False})
            return result
        preview = raw[:limit].decode("utf-8", errors="ignore")
        token = make_download_token(user, str(project.id), stored.path, ttl=DOWNLOAD_TTL)
        result.update(
            {
                "encoding": "utf-8",
                "text": preview,
                "truncated": True,
                "download_url": f"{settings.PUBLIC_URL}/_download/{token}",
                "download_expires_in": DOWNLOAD_TTL,
            }
        )
        return result

    if include_base64 and len(raw) <= limit:
        result.update(
            {
                "encoding": "base64",
                "content_base64": base64.b64encode(raw).decode("ascii"),
                "truncated": False,
            }
        )
        return result

    token = make_download_token(user, str(project.id), stored.path, ttl=DOWNLOAD_TTL)
    result.update(
        {
            "encoding": "binary",
            "text": None,
            "truncated": len(raw) > limit,
            "download_url": f"{settings.PUBLIC_URL}/_download/{token}",
            "download_expires_in": DOWNLOAD_TTL,
        }
    )
    return result


def read_download(token: str) -> tuple[bytes, str]:
    """Verify a short-lived signed download token and return (bytes, filename)."""
    from .access import can_view, read_download_token

    data = read_download_token(token)
    if data is None:
        raise Http404()
    user = get_user_model().objects.filter(pk=data.get("u"), is_active=True).first()
    if user is None:
        raise Http404()
    project = (
        Project.objects.select_related("owner")
        .prefetch_related("grants")
        .filter(pk=data.get("p"), owner__is_active=True)
        .first()
    )
    if project is None or not can_view(user, project):
        raise Http404()
    stored = project.files.filter(path=data.get("f", "")).first()
    if stored is None:
        raise Http404()
    filename = stored.path.rsplit("/", 1)[-1] or "file"
    return get_store().get(stored.storage_key), filename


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
        ProjectAlias.objects.filter(owner__handle=handle, slug=slug)
        .select_related("project", "owner")
        .first()
    )
    if alias is None:
        return None
    if is_profile_project(alias.project, alias.owner):
        if not relative:
            return "/"
        return f"/{relative}/" if ended_slash else f"/{relative}"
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
    cleared_profile = project.visibility == Project.PRIVATE and user.profile_project_id == project.pk
    if cleared_profile:
        # A private page can't be the root address. Making it public again
        # does not restore it; set_profile does.
        user.profile_project = None
        user.save(update_fields=["profile_project"])
        from .previews import schedule_preview

        schedule_preview(project)
    project.grants.all().delete()
    ProjectGrant.objects.bulk_create([ProjectGrant(project=project, email=email) for email in emails])
    project.refresh_from_db()
    summary = _summary(
        Project.objects.select_related("owner").prefetch_related("files", "grants", "aliases").get(pk=project.pk)
    )
    if cleared_profile:
        summary["profile_page_cleared"] = True
    return summary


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
    if project.preview_key:
        keys.append(project.preview_key)
    project.delete()
    store = get_store()

    def _drop():
        for key in keys:
            store.delete(key)

    transaction.on_commit(_drop)
    summary["deleted"] = True
    return summary
