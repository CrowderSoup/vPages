from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone

from apps.pages import previews, services
from apps.pages.storage import get_store
from apps.users.models import User


@pytest.fixture
def alice(db):
    return User.objects.create_user("alice", email="alice@example.com", handle="alice")


def test_publish_debounces_preview_capture_on_rapid_updates(alice, settings, django_capture_on_commit_callbacks):
    settings.PREVIEW_DEBOUNCE_SECONDS = 30
    project = services.publish(alice, "demo", [{"path": "index.html", "text": "<h1>v1</h1>"}], "public")
    first_due = project.preview_due_at
    assert first_due is not None
    assert first_due > timezone.now() + timedelta(seconds=20)

    # Not yet due, so claim_next_due does not fire prematurely.
    assert previews.claim_next_due() is None

    # A second publish pushes preview_due_at further out instead of queueing a second job.
    project2 = services.publish(alice, "demo", [{"path": "index.html", "text": "<h1>v2</h1>"}])
    project2.refresh_from_db()
    assert project2.preview_due_at >= first_due

    # Once the debounce window elapses, exactly one capture runs.
    calls = []

    def fake_render(proj):
        calls.append(proj.slug)
        return b"\xff\xd8\xff\xe0fake-jpeg-bytes"

    claimed = previews.claim_next_due(now=project2.preview_due_at + timedelta(seconds=1))
    assert claimed is not None
    assert claimed.pk == project.pk
    assert previews.claim_next_due(now=project2.preview_due_at + timedelta(seconds=2)) is None

    key = previews.capture_project_preview(claimed, renderer=fake_render)
    assert calls == ["demo"]
    assert key.startswith(f"previews/{project.id}/")
    assert get_store().get(key) == b"\xff\xd8\xff\xe0fake-jpeg-bytes"

    # A second capture replaces the stored image and deletes the old key.
    with django_capture_on_commit_callbacks(execute=True):
        key2 = previews.capture_project_preview(claimed, renderer=lambda _p: b"\xff\xd8\xff\xe0v2-jpeg")
    assert key2 != key
    assert get_store().get(key2) == b"\xff\xd8\xff\xe0v2-jpeg"
    with pytest.raises(FileNotFoundError):
        get_store().get(key)


def test_delete_project_removes_stored_preview(alice, django_capture_on_commit_callbacks):
    project = services.publish(alice, "demo", [{"path": "index.html", "text": "hi"}], "public")
    key = previews.capture_project_preview(project, renderer=lambda _p: b"\xff\xd8\xff\xe0img")
    assert get_store().get(key) == b"\xff\xd8\xff\xe0img"

    token = services.make_delete_token(alice, "demo")
    with django_capture_on_commit_callbacks(execute=True):
        services.delete_project(alice, "demo", token)
    with pytest.raises(FileNotFoundError):
        get_store().get(key)


def test_project_detail_tabs_preview_and_view_link(alice):
    project = services.publish(
        alice,
        "notes",
        [
            {"path": "index.html", "text": "<h1>Notes</h1>"},
            {"path": "app.js", "text": "console.log(1)"},
        ],
        "private",
        title="Field Notes",
    )
    other = User.objects.create_user("sam", email="sam@example.com", handle="sam")

    client = Client()
    client.force_login(alice)

    # Preview returns 404 before capture
    assert client.get("/projects/notes/preview/").status_code == 404

    # Capture preview and verify owner can fetch it while other users cannot
    previews.capture_project_preview(project, renderer=lambda _p: b"\xff\xd8\xff\xe0preview")
    resp = client.get("/projects/notes/preview/")
    assert resp.status_code == 200
    assert resp["Content-Type"] == "image/jpeg"
    assert resp.content == b"\xff\xd8\xff\xe0preview"

    other_client = Client()
    other_client.force_login(other)
    assert other_client.get("/projects/notes/preview/").status_code == 404
    assert other_client.get("/projects/notes/").status_code == 404

    # Detail page tabs render cleanly
    overview = client.get("/projects/notes/").content.decode()
    assert "Field Notes" in overview
    assert "/projects/notes/preview/" in overview

    files_tab = client.get("/projects/notes/?tab=files").content.decode()
    assert "index.html" in files_tab
    assert "app.js" in files_tab

    # Manual refresh queues immediate capture (preview_due_at <= now + 1s)
    refresh = client.post("/projects/notes/preview/refresh/")
    assert refresh.status_code == 302
    project.refresh_from_db()
    assert project.preview_due_at is not None
    assert project.preview_due_at <= timezone.now() + timedelta(seconds=2)

    # Temporary view link works for private projects
    link_resp = client.post("/projects/notes/view-link/", HTTP_ACCEPT="application/json")
    assert link_resp.status_code == 200
    assert link_resp.json()["requires_auth"] is True
    assert "/_auth/accept?token=" in link_resp.json()["url"]
