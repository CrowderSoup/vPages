import pytest
from django.core.exceptions import ValidationError

from apps.pages import services
from apps.pages.models import ProjectFile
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


def test_republish_replaces_files(alice):
    services.publish(alice, "hello", [_page(), {"path": "old.css", "text": "a"}], "public")
    services.publish(alice, "hello", [_page("updated")], "private")
    paths = set(ProjectFile.objects.filter(project__slug="hello").values_list("path", flat=True))
    assert paths == {"index.html"}
    assert ProjectFile.objects.get(path="index.html").project.visibility == "private"


def test_rejects_traversal_and_server_files(alice):
    with pytest.raises(ValidationError, match="safe path"):
        services.publish(alice, "hello", [_page(), {"path": "../etc/passwd", "text": "x"}], "public")
    with pytest.raises(ValidationError, match="static"):
        services.publish(alice, "hello", [_page(), {"path": "shell.php", "text": "<?php"}], "public")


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


def test_delete_needs_a_matching_token(alice):
    services.publish(alice, "hello", [_page()], "public")
    token = services.make_delete_token(alice, "hello")
    with pytest.raises(ValidationError, match="confirm_token"):
        services.delete_project(alice, "hello", "nope")
    services.delete_project(alice, "hello", token)
    assert not alice.projects.exists()


def test_allowlist_replaces_and_skips_the_owner(alice):
    services.publish(alice, "hello", [_page()], "private")
    summary = services.set_visibility(alice, "hello", "private", ["Avery@Example.com", "alice@example.com", "pal@example.com"])
    assert summary["allowlist"] == ["avery@example.com", "pal@example.com"]
    summary = services.set_visibility(alice, "hello", "public", [])
    assert summary["visibility"] == "public"
    assert summary["allowlist"] == []
