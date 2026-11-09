import hashlib

import pytest
from django.core.exceptions import ValidationError
from django.test import Client

from apps.pages import services
from apps.pages.models import ProjectFile, Upload, UploadStage
from apps.pages.storage import get_store
from apps.users.models import User


@pytest.fixture
def alice(db):
    return User.objects.create_user("alice", email="alice@example.com", handle="alice")


def _page(text="<h1>Hi</h1>", **extra):
    return {"path": "index.html", "text": text, **extra}


def test_publish_requires_index_and_stores_bytes(alice):
    with pytest.raises(ValidationError, match="index.html"):
        services.publish(alice, "hello", [{"path": "app.css", "text": "body{}"}], "public")
    project = services.publish(
        alice,
        "Hello",
        [_page(), {"path": "app.css", "text": "body{}"}],
        "public",
    )
    assert project.slug == "hello"
    assert set(project.files.values_list("path", flat=True)) == {"index.html", "app.css"}


def test_republish_replaces_files_and_keeps_visibility(alice):
    services.publish(alice, "hello", [_page(), {"path": "old.css", "text": "a"}], "public")
    services.publish(alice, "hello", [_page("updated")], "private")
    paths = set(ProjectFile.objects.filter(project__slug="hello").values_list("path", flat=True))
    assert paths == {"index.html"}
    assert ProjectFile.objects.get(path="index.html").project.visibility == "public"
    services.publish(alice, "hello", [_page("again")])
    assert ProjectFile.objects.get(path="index.html").project.visibility == "public"


def test_a_new_project_uses_the_visibility_it_was_given(alice):
    assert services.publish(alice, "hello", [_page()], "private").visibility == "private"
    with pytest.raises(ValidationError, match="visibility"):
        services.publish(alice, "notes", [_page()])


def test_rejects_traversal_and_server_files(alice):
    with pytest.raises(ValidationError, match="safe path"):
        services.publish(alice, "hello", [_page(), {"path": "../etc/passwd", "text": "x"}], "public")
    with pytest.raises(ValidationError, match="safe path"):
        services.publish(alice, "hello", [_page(), {"path": "a<script>.html", "text": "x"}], "public")
    with pytest.raises(ValidationError, match="safe path"):
        services.publish(alice, "hello", [_page(), {"path": "my file.html", "text": "x"}], "public")
    with pytest.raises(ValidationError, match="static"):
        services.publish(alice, "hello", [_page(), {"path": "shell.php", "text": "<?php"}], "public")


def test_safe_next_stays_inside_the_project():
    from apps.pages.access import safe_next

    assert safe_next("hello", "/hello/index.html") == "/hello/index.html"
    assert safe_next("hello", "/hello/") == "/hello/"
    for bad in (
        "https://evil.example",
        "//evil.example",
        "/other/",
        "/hello/a b",
        "/hello/a\nb",
        "/hello/%2e%2e/x",
        "/hello/../../etc/passwd",
    ):
        assert safe_next("hello", bad) == "/hello/"


def test_allowlist_rejects_a_header_break(alice):
    services.publish(alice, "hello", [_page()], "private")
    with pytest.raises(ValidationError, match="not an email"):
        services.add_grant(alice, "hello", "a@b.com\nBcc:x@y.com")


def test_size_cap(alice, settings):
    settings.MAX_FILE_BYTES = 8
    with pytest.raises(ValidationError, match="per-file"):
        services.publish(alice, "hello", [_page("too many bytes")], "public")


def test_user_cap_counts_other_projects(alice, settings):
    settings.MAX_PROJECT_BYTES = 1000
    settings.MAX_USER_BYTES = 20
    services.publish(alice, "one", [_page("12345")], "public")
    with pytest.raises(ValidationError, match="per-user"):
        services.publish(alice, "two", [_page("1234567890123456")], "public")


def test_binary_round_trip(alice):
    import base64

    raw = b"\x89PNG\r\n\x1a\n"
    services.publish(
        alice,
        "hello",
        [_page(), {"path": "dot.png", "content_base64": base64.b64encode(raw).decode()}],
        "public",
    )
    from apps.pages.storage import get_store

    key = ProjectFile.objects.get(path="dot.png").storage_key
    assert get_store().get(key) == raw


def test_a_former_slug_keeps_the_same_project(alice):
    project = services.publish(alice, "hello", [_page("first")], "public", title="Hello")
    services.set_project(alice, str(project.id), slug="notes")
    updated = services.publish(alice, "hello", [_page("second")], "private")
    assert alice.projects.count() == 1
    assert updated.id == project.id
    assert updated.slug == "notes"
    assert updated.visibility == "public"
    assert updated.title == "Hello"
    summary = services.list_projects(alice)[0]
    assert summary["id"] == str(project.id)
    assert summary["slug"] == "notes"
    assert summary["former_slugs"] == ["hello"]
    by_id = services.publish(alice, str(project.id), [_page("third")])
    assert by_id.slug == "notes"
    assert by_id.files.get().size == len(b"third")


def test_an_unknown_id_does_not_create_a_project(alice):
    with pytest.raises(ValidationError, match="No project with that id"):
        services.publish(alice, "12345678-1234-5678-1234-567812345678", [_page()], "public")
    assert not alice.projects.exists()


def test_rename_keeps_other_projects_and_can_move_back(alice):
    first = services.publish(alice, "hello", [_page()], "public", title="Hello")
    services.publish(alice, "other", [_page()], "private")
    with pytest.raises(ValidationError, match="already a project"):
        services.set_project(alice, str(first.id), slug="other")
    services.set_project(alice, "hello", slug="notes", title="Notes")
    project = alice.projects.get(pk=first.id)
    assert project.slug == "notes"
    assert project.title == "Notes"
    with pytest.raises(ValidationError, match="still opens"):
        services.set_project(alice, "other", slug="hello")
    services.set_project(alice, str(first.id), slug="hello", title="")
    project.refresh_from_db()
    assert project.slug == "hello"
    assert project.title == ""
    assert list(project.aliases.values_list("slug", flat=True)) == ["notes"]
    with pytest.raises(ValidationError, match="80"):
        services.set_project(alice, "hello", title="x" * 81)
    token = services.make_delete_token(alice, "notes")
    services.delete_project(alice, str(first.id), token)
    assert not alice.projects.filter(pk=first.id).exists()
    assert not alice.project_aliases.filter(project_id=first.id).exists()


def test_delete_needs_a_matching_token(alice):
    services.publish(alice, "hello", [_page()], "public")
    token = services.make_delete_token(alice, "hello")
    with pytest.raises(ValidationError, match="confirm_token"):
        services.delete_project(alice, "hello", "nope")
    services.delete_project(alice, "hello", token)
    assert not alice.projects.exists()


def test_publish_reports_size_and_sha256(alice):
    project = services.publish(alice, "hello", [_page("hi")], "public")
    summary = services.list_projects(alice)[0]
    digest = hashlib.sha256(b"hi").hexdigest()
    assert summary["files"] == [{"path": "index.html", "bytes": 2, "sha256": digest}]
    assert project.files.get().sha256 == digest


def _put(slot, body, host=None):
    token = slot["url"].rsplit("/", 1)[-1]
    kwargs = {"content_type": "application/octet-stream"}
    if host:
        kwargs["HTTP_HOST"] = host
    return Client().put(f"/_upload/{token}", data=body, **kwargs)


def test_upload_is_published_by_id_and_patch_keeps_the_rest(alice):
    slot = services.create_upload(alice)
    body = b'{"route":"long"}'
    put = _put(slot, body)
    assert put.status_code == 200
    assert put.json()["sha256"] == hashlib.sha256(body).hexdigest()
    assert _put(slot, body, host="alice.testserver").status_code == 404
    services.publish(
        alice,
        "hello",
        [_page("home"), {"path": "data.json", "upload_id": slot["id"]}],
        "public",
    )
    css = services.create_upload(alice)
    assert _put(css, b"body{}").status_code == 200
    services.publish(alice, "hello", [{"path": "app.css", "upload_id": css["id"]}], "public", mode="patch")
    files = {item.path: item for item in ProjectFile.objects.filter(project__slug="hello")}
    assert set(files) == {"index.html", "data.json", "app.css"}
    assert get_store().get(files["data.json"].storage_key) == body
    assert get_store().get(files["index.html"].storage_key) == b"home"
    assert _put(slot, b"again").status_code == 404


def test_upload_must_belong_to_you_and_be_filled(alice):
    other = User.objects.create_user("sam", email="sam@example.com", handle="sam")
    slot = services.create_upload(alice)
    with pytest.raises(ValidationError, match="uploaded"):
        services.publish(other, "hello", [_page(), {"path": "data.json", "upload_id": slot["id"]}], "public")
    with pytest.raises(ValidationError, match="uploaded"):
        services.publish(alice, "hello", [_page(), {"path": "data.json", "upload_id": slot["id"]}], "public")



def test_upload_moves_waiting_staged_consumed(alice):
    slot = services.create_upload(alice)
    upload = Upload.objects.get(pk=slot["id"])
    assert upload.stage() is UploadStage.WAITING
    assert _put(slot, b"{}").status_code == 200
    upload.refresh_from_db()
    assert upload.stage() is UploadStage.STAGED
    assert Upload.objects.open().filter(pk=upload.pk).exists()
    services.publish(alice, "hello", [_page(), {"path": "data.json", "upload_id": slot["id"]}], "public")
    upload.refresh_from_db()
    assert upload.stage() is UploadStage.CONSUMED
    assert not Upload.objects.open().filter(pk=upload.pk).exists()
    with pytest.raises(ValueError):
        upload.consume(upload.consumed_at)


def test_an_unpublished_upload_expires(alice):
    slot = services.create_upload(alice)
    upload = Upload.objects.get(pk=slot["id"])
    later = upload.expires_at
    assert upload.stage(later) is UploadStage.EXPIRED
    assert Upload.objects.expired(later).filter(pk=upload.pk).exists()
    assert not Upload.objects.open(later).filter(pk=upload.pk).exists()

def test_patch_requires_an_index_somewhere(alice):
    with pytest.raises(ValidationError, match="index.html"):
        services.publish(alice, "hello", [{"path": "app.css", "text": "body{}"}], "public", mode="patch")
    services.publish(alice, "hello", [_page("stay")], "public")
    services.publish(alice, "hello", [{"path": "app.css", "text": "body{}"}], "public", mode="patch")
    stored = {item.path: item for item in ProjectFile.objects.filter(project__owner=alice)}
    assert get_store().get(stored["index.html"].storage_key) == b"stay"


def test_allowlist_replaces_and_skips_the_owner(alice):
    services.publish(alice, "hello", [_page()], "private")
    summary = services.set_visibility(alice, "hello", "private", ["Avery@Example.com", "alice@example.com", "pal@example.com"])
    assert summary["allowlist"] == ["avery@example.com", "pal@example.com"]
    summary = services.set_visibility(alice, "hello", "public", [])
    assert summary["visibility"] == "public"
    assert summary["allowlist"] == []
