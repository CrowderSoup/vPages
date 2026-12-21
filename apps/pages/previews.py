"""Debounced server-side hero preview screenshots for published projects.

Each publish pushes `project.preview_due_at` forward by PREVIEW_DEBOUNCE_SECONDS
instead of queueing a screenshot immediately, so rapid edits coalesce into one
capture. A lightweight background thread (or `manage.py capture_previews`)
claims due projects atomically via `select_for_update(skip_locked=True)` and
renders the project's own stored files directly in headless Chromium without
inflating stats or needing auth cookies for private pages.
"""

from __future__ import annotations

import fcntl
import ipaddress
import json
import logging
import os
import socket
import tempfile
import threading
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from datetime import timedelta
from urllib.parse import urlparse

from django.conf import settings
from django.db import connection, connections, transaction
from django.utils import timezone

from .models import Project
from .storage import get_store

log = logging.getLogger(__name__)

PREVIEW_CONTENT_TYPE = "image/jpeg"
_IDLE_POLL_SECONDS = 60.0
_LOCK_PATH = os.path.join(tempfile.gettempdir(), "vpages-preview-capture.lock")


@contextmanager
def _capture_lock():
    """Serialize Chromium launches across uvicorn workers in the same container."""
    with open(_LOCK_PATH, "w") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

_worker_lock = threading.Lock()
_worker_thread: threading.Thread | None = None
_worker_wake = threading.Event()


def schedule_preview(
    project: Project,
    *,
    delay_seconds: int | None = None,
    now=None,
) -> None:
    """Schedule (or push back) a preview capture for `project`."""
    current = now or timezone.now()
    delay = settings.PREVIEW_DEBOUNCE_SECONDS if delay_seconds is None else max(0, int(delay_seconds))
    due = current + timedelta(seconds=delay)
    Project.objects.filter(pk=project.pk).update(preview_due_at=due)
    project.preview_due_at = due
    transaction.on_commit(notify_worker)


def notify_worker() -> None:
    """Wake the in-process preview worker if previews are enabled."""
    if not getattr(settings, "PREVIEW_ENABLED", False):
        return
    ensure_worker_started()
    _worker_wake.set()


def ensure_worker_started() -> None:
    """Start the background preview worker thread once per process."""
    global _worker_thread
    if not getattr(settings, "PREVIEW_ENABLED", False):
        return
    with _worker_lock:
        if _worker_thread is not None and _worker_thread.is_alive():
            return
        _worker_thread = threading.Thread(
            target=_worker_loop,
            name="vpages-preview-worker",
            daemon=True,
        )
        _worker_thread.start()


def _worker_loop() -> None:
    while True:
        try:
            wait = _run_worker_step()
        except Exception:
            log.exception("Preview worker step failed")
            wait = 15.0
        finally:
            connections.close_all()
        _worker_wake.wait(timeout=max(0.5, min(wait, _IDLE_POLL_SECONDS)))
        _worker_wake.clear()


def _run_worker_step() -> float:
    """Claim and capture due projects; return seconds until the next due one."""
    while True:
        claimed = claim_next_due()
        if claimed is None:
            break
        try:
            capture_project_preview(claimed)
        except Exception:
            log.exception("Preview capture failed for project %s", claimed.pk)
    next_due = (
        Project.objects.filter(preview_due_at__isnull=False)
        .order_by("preview_due_at")
        .values_list("preview_due_at", flat=True)
        .first()
    )
    if next_due is None:
        return _IDLE_POLL_SECONDS
    return max(0.5, (next_due - timezone.now()).total_seconds())


def claim_next_due(*, now=None) -> Project | None:
    """Atomically claim the earliest project whose debounce window has elapsed."""
    current = now or timezone.now()
    with transaction.atomic():
        qs = Project.objects.filter(preview_due_at__isnull=False, preview_due_at__lte=current).order_by(
            "preview_due_at"
        )
        if connection.features.has_select_for_update_skip_locked:
            qs = qs.select_for_update(skip_locked=True)
        elif connection.features.has_select_for_update:
            qs = qs.select_for_update()
        project = qs.first()
        if project is None:
            return None
        project.preview_due_at = None
        project.save(update_fields=["preview_due_at"])
        return (
            Project.objects.select_related("owner")
            .prefetch_related("files")
            .get(pk=project.pk)
        )


def _is_public_host(hostname: str | None) -> bool:
    """Block loopback, private, link-local, and metadata addresses against SSRF."""
    if not hostname:
        return False
    lower = hostname.strip().lower()
    if lower in ("localhost", "127.0.0.1", "::1") or lower.endswith(".local") or lower.endswith(".internal"):
        return False
    try:
        infos = socket.getaddrinfo(lower, None)
    except OSError:
        return False
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            return False
        if not ip.is_global:
            return False
    return True


def _resolve_bundle_file(files_by_path: dict, slug: str, url_path: str, *, at_root: bool = False):
    """Map a request path to a ProjectFile.

    Normally the bundle lives under `/<slug>/...`. A profile project is served
    at `/` on the live site, so with `at_root` both `/...` and `/<slug>/...`
    resolve from the bundle, the way the live redirects do.
    """
    if at_root:
        prefix = f"/{slug}/"
        if url_path == f"/{slug}" or url_path.startswith(prefix):
            url_path = "/" + url_path[len(prefix) :]
        rel = url_path.strip("/")
        if not rel:
            return files_by_path.get("index.html")
        if rel in files_by_path:
            return files_by_path[rel]
        return files_by_path.get(f"{rel}/index.html")
    prefix = f"/{slug}/"
    if url_path == f"/{slug}" or url_path == prefix:
        return files_by_path.get("index.html")
    if not url_path.startswith(prefix):
        return None
    rel = url_path[len(prefix) :].strip("/")
    if not rel:
        return files_by_path.get("index.html")
    if rel in files_by_path:
        return files_by_path[rel]
    return files_by_path.get(f"{rel}/index.html")


class PreviewBundle:
    """Answers the preview browser's requests for one project, like its live subdomain would.

    A profile project renders at `/`. Every page can read `/_profile.json` and
    `/_picture`, which the live subdomain serves next to the files.
    """

    def __init__(self, project: Project, files_by_path: dict, store):
        from apps.pages.services import is_profile_project
        from apps.users.profile import profile_payload

        self.project = project
        self.files_by_path = files_by_path
        self.store = store
        self.owner = project.owner
        self.at_root = is_profile_project(project)
        self.entry_path = "/" if self.at_root else f"/{project.slug}/"
        self.profile_json = json.dumps(profile_payload(self.owner)).encode()

    def respond(self, path: str) -> tuple[int, bytes, str]:
        if path == "/_profile.json":
            return 200, self.profile_json, "application/json"
        if path == "/_picture":
            if not self.owner.picture_key:
                return 404, b"Not Found", "text/plain"
            return 200, self.store.get(self.owner.picture_key), self.owner.picture_type or "application/octet-stream"
        stored = _resolve_bundle_file(self.files_by_path, self.project.slug, path, at_root=self.at_root)
        if stored is None:
            return 404, b"Not Found", "text/plain"
        return 200, self.store.get(stored.storage_key), stored.content_type or "application/octet-stream"


def render_with_playwright(project: Project) -> bytes:
    """Render `project` in headless Chromium and return JPEG screenshot bytes."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed. Install playwright and Chromium to capture hero previews."
        ) from exc

    store = get_store()
    files_by_path = {f.path: f for f in project.files.all()}
    if "index.html" not in files_by_path:
        raise RuntimeError(f"Project {project.slug} has no index.html")

    # Use a fixed virtual hostname so Chromium never rejects numeric/IP PARENT_HOST
    # values (e.g. 127.0.0.1) before page.route() can intercept and serve ProjectFiles.
    origin_host = "preview.vpages.local"
    bundle = PreviewBundle(project, files_by_path, store)
    entry_url = f"https://{origin_host}{bundle.entry_path}"
    width = getattr(settings, "PREVIEW_VIEWPORT_WIDTH", 1200)
    height = getattr(settings, "PREVIEW_VIEWPORT_HEIGHT", 750)
    timeout_ms = getattr(settings, "PREVIEW_CAPTURE_TIMEOUT_MS", 15_000)
    settle_ms = getattr(settings, "PREVIEW_SETTLE_MS", 600)

    with _capture_lock(), sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--disable-extensions",
                "--disable-background-networking",
                "--disable-default-apps",
                "--disable-sync",
                "--metrics-recording-only",
                "--mute-audio",
                "--no-first-run",
                "--js-flags=--max-old-space-size=128",
            ],
        )
        try:
            context = browser.new_context(
                viewport={"width": width, "height": height},
                device_scale_factor=1,
                java_script_enabled=True,
                ignore_https_errors=True,
            )
            page = context.new_page()

            def _handle_route(route):
                parsed = urlparse(route.request.url)
                if parsed.scheme in ("data", "blob"):
                    route.continue_()
                    return
                if parsed.hostname == origin_host:
                    status, body, ctype = bundle.respond(parsed.path)
                    route.fulfill(status=status, body=body, content_type=ctype)
                    return
                if parsed.scheme in ("http", "https") and _is_public_host(parsed.hostname):
                    route.continue_()
                    return
                route.abort("blockedbyclient")

            page.route("**/*", _handle_route)
            try:
                page.goto(entry_url, wait_until="networkidle", timeout=timeout_ms)
            except Exception:
                # Some pages keep a canvas loop or slow font open; still capture what rendered.
                pass
            if settle_ms > 0:
                page.wait_for_timeout(settle_ms)
            return page.screenshot(type="jpeg", quality=82, full_page=False)
        finally:
            browser.close()


def capture_project_preview(
    project: Project,
    *,
    renderer: Callable[[Project], bytes] | None = None,
) -> str:
    """Capture and store a hero preview image for `project`. Returns the new storage key."""
    render = renderer or render_with_playwright
    image_bytes = render(project)
    if not image_bytes:
        raise RuntimeError(f"Empty preview capture for project {project.slug}")

    store = get_store()
    new_key = f"previews/{project.id}/{uuid.uuid4().hex}.jpg"
    store.put(new_key, image_bytes, PREVIEW_CONTENT_TYPE)
    now = timezone.now()

    old_key = ""
    try:
        with transaction.atomic():
            fresh = Project.objects.select_for_update().filter(pk=project.pk).first()
            if fresh is None:
                store.delete(new_key)
                return ""
            old_key = fresh.preview_key
            fresh.preview_key = new_key
            fresh.preview_content_type = PREVIEW_CONTENT_TYPE
            fresh.preview_updated_at = now
            fresh.save(update_fields=["preview_key", "preview_content_type", "preview_updated_at"])
            if old_key and old_key != new_key:
                transaction.on_commit(lambda key=old_key: store.delete(key))
    except Exception:
        store.delete(new_key)
        raise

    project.preview_key = new_key
    project.preview_content_type = PREVIEW_CONTENT_TYPE
    project.preview_updated_at = now
    return new_key


def process_due_previews(*, limit: int = 50, renderer: Callable[[Project], bytes] | None = None) -> int:
    """Capture up to `limit` projects whose debounce timer has elapsed."""
    captured = 0
    for _ in range(limit):
        project = claim_next_due()
        if project is None:
            break
        capture_project_preview(project, renderer=renderer)
        captured += 1
    return captured
