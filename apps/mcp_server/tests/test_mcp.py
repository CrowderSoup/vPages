import base64
import hashlib
from urllib.parse import urlparse

import pytest
from django.test import Client, override_settings

from apps.pages import moderation
from apps.pages.models import Project
from apps.users.models import User

from .conftest import McpClient, McpError, get


@pytest.fixture
def alice(transactional_db):
    return User.objects.create_user("alice", email="alice@example.com", handle="alice")


@pytest.fixture
def avery(transactional_db):
    return User.objects.create_user("avery", email="avery@example.com", handle="avery")


def test_metadata(transactional_db):
    resource = get("/.well-known/oauth-protected-resource/mcp").json()
    assert resource["resource"] == "http://testserver/mcp"
    assert resource["authorization_servers"] == ["http://testserver/o"]


def test_publish_uses_the_token_user_not_a_passed_name(alice, avery, connect):
    client = connect(alice)
    saved = client.call(
        "publish",
        project="plan",
        files=[{"path": "index.html", "text": "<p>plan</p>"}],
        visibility="public",
    )
    assert saved["url"] == "http://alice.testserver/plan/"
    assert saved["project"] == "plan"
    assert client.call("list")["projects"][0]["project"] == "plan"
    assert avery.projects.count() == 0


def test_create_upload_then_patch_from_the_tool(alice, connect):
    client = connect(alice)
    slot = client.call("create_upload")
    body = b'{"laps":[1,2,3]}'
    put = Client().put(urlparse(slot["url"]).path, data=body, content_type="application/octet-stream")
    assert put.status_code == 200
    saved = client.call(
        "publish",
        project="plan",
        files=[{"path": "index.html", "upload_id": slot["id"]}],
        visibility="public",
    )
    assert saved["files"] == [
        {"path": "index.html", "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
    ]
    css = client.call("create_upload")
    Client().put(urlparse(css["url"]).path, data=b"body{}", content_type="application/octet-stream")
    patched = client.call(
        "publish",
        project="plan",
        files=[{"path": "app.css", "upload_id": css["id"]}],
        visibility="public",
        mode="patch",
    )
    assert [item["path"] for item in patched["files"]] == ["app.css", "index.html"]


@override_settings(MODERATION_REQUIRED=True, MODERATION_EMAIL="ops@example.com")
def test_an_illegal_image_suspends_and_the_tool_error_stays_plain(alice, connect, monkeypatch):
    monkeypatch.setattr(moderation, "decide", lambda media: "illegal")
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    with pytest.raises(McpError, match="sexual images") as caught:
        connect(alice).call(
            "publish",
            project="pics",
            files=[
                {"path": "index.html", "text": "<h1>Hi</h1>"},
                {"path": "a.png", "content_base64": base64.b64encode(png).decode()},
            ],
            visibility="public",
        )
    text = str(caught.value).lower()
    assert "hash" not in text
    assert "ncmec" not in text
    alice.refresh_from_db()
    assert not alice.is_active
    assert Project.objects.filter(owner=alice).count() == 0


def test_delete_is_two_steps(alice, connect):
    client = connect(alice)
    client.call("publish", project="plan", files=[{"path": "index.html", "text": "x"}], visibility="private")
    plan = client.call("delete", project="plan")
    assert plan["deleted"] is False
    assert plan["confirm_token"]
    assert alice.projects.exists()
    with pytest.raises(McpError, match="confirm_token"):
        client.call("delete", project="plan", confirm_token="nope")
    done = client.call("delete", project="plan", confirm_token=plan["confirm_token"])
    assert done["deleted"] is True
    assert not alice.projects.exists()


def test_an_update_does_not_change_visibility(alice, connect):
    client = connect(alice)
    client.call(
        "publish",
        project="plan",
        files=[{"path": "index.html", "text": "first"}],
        visibility="public",
    )
    updated = client.call(
        "publish",
        project="plan",
        files=[{"path": "index.html", "text": "second"}],
        visibility="private",
        mode="replace",
    )
    assert updated["visibility"] == "public"
    patched = client.call(
        "publish",
        project="plan",
        files=[{"path": "app.css", "text": "body{}"}],
        mode="patch",
    )
    assert patched["visibility"] == "public"


def test_set_project_keeps_the_id_when_the_slug_changes(alice, connect):
    client = connect(alice)
    saved = client.call(
        "publish",
        project="plan",
        files=[{"path": "index.html", "text": "first"}],
        visibility="public",
        title="The plan",
    )
    project_id = saved["id"]
    renamed = client.call("set_project", project=project_id, slug="notes", title="Notes")
    assert renamed["id"] == project_id
    assert renamed["slug"] == "notes"
    assert renamed["title"] == "Notes"
    assert renamed["url"] == "http://alice.testserver/notes/"
    assert renamed["former_slugs"] == ["plan"]
    updated = client.call(
        "publish",
        project="plan",
        files=[{"path": "index.html", "text": "second"}],
        visibility="private",
    )
    assert updated["id"] == project_id
    assert updated["slug"] == "notes"
    assert updated["visibility"] == "public"
    assert updated["title"] == "Notes"
    assert alice.projects.count() == 1
    cleared = client.call("set_project", project=project_id, title="")
    assert cleared["title"] == ""
    assert cleared["slug"] == "notes"
    with pytest.raises(McpError, match="Pass a title"):
        client.call("set_project", project=project_id)
    with pytest.raises(McpError, match="No project with that id"):
        client.call(
            "publish",
            project="12345678-1234-5678-1234-567812345678",
            files=[{"path": "index.html", "text": "nope"}],
            visibility="public",
        )
    assert alice.projects.count() == 1


def test_set_visibility(alice, connect):
    client = connect(alice)
    client.call("publish", project="plan", files=[{"path": "index.html", "text": "x"}], visibility="public")
    updated = client.call("set_visibility", project="plan", visibility="private", allowlist=["Avery@Example.com"])
    assert updated["visibility"] == "private"
    assert updated["allowlist"] == ["avery@example.com"]


def test_no_token_is_rejected(transactional_db):
    assert McpClient(None).raw("tools/list").status_code == 401
