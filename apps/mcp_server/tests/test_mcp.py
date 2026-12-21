import hashlib
import json
from urllib.parse import urlparse

import pytest
from django.test import Client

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


def test_create_view_link_opens_private_page_without_logging_in(alice, connect):
    client = connect(alice)
    client.call(
        "publish",
        project="finance",
        files=[
            {"path": "index.html", "text": "<h1>Personal Finance</h1>"},
            {"path": "data.json", "text": '{"balance": 4200}'},
        ],
        visibility="private",
        title="Personal Finance",
    )
    client.call(
        "publish",
        project="other-secret",
        files=[{"path": "index.html", "text": "<h1>Other</h1>"}],
        visibility="private",
    )

    link = client.call("create_view_link", project="finance")
    assert link["owner"] == "alice"
    assert link["slug"] == "finance"
    assert link["requires_auth"] is True
    assert link["expires_in"] == 120
    assert link["target_url"] == "http://alice.testserver/finance/"
    assert "alice.testserver/_auth/accept?" in link["url"]

    # An unauthenticated browser opens the minted URL directly without logging in.
    browser = Client()
    parsed = urlparse(link["url"])
    accepted = browser.get(f"{parsed.path}?{parsed.query}", HTTP_HOST=parsed.netloc)
    assert accepted.status_code == 302
    assert accepted["Location"] == "/finance/"
    assert "no-store" in accepted["Cache-Control"]
    assert accepted["Referrer-Policy"] == "no-referrer"
    cookie = accepted.cookies["vpages_view"]
    assert cookie["path"] == "/finance/"
    assert cookie["httponly"]
    assert int(cookie["max-age"]) == 3600

    page = browser.get("/finance/", HTTP_HOST="alice.testserver")
    assert page.status_code == 200
    assert b"Personal Finance" in page.getvalue()
    data = browser.get("/finance/data.json", HTTP_HOST="alice.testserver")
    assert data.status_code == 200
    assert json.loads(data.getvalue()) == {"balance": 4200}

    # Sibling private projects on the same subdomain stay gated.
    sibling = browser.get("/other-secret/", HTTP_HOST="alice.testserver")
    assert sibling.status_code == 302
    assert sibling["Location"].startswith("http://testserver/auth/view/")


def test_create_view_link_supports_subpaths_public_pages_and_ttl_validation(alice, connect, monkeypatch):
    client = connect(alice)
    client.call(
        "publish",
        project="report",
        files=[
            {"path": "index.html", "text": "<h1>Root</h1>"},
            {"path": "daily/today.html", "text": "<h1>Today</h1>"},
        ],
        visibility="private",
    )
    client.call("publish", project="blog", files=[{"path": "index.html", "text": "<h1>Blog</h1>"}], visibility="public")

    sub = client.call("create_view_link", project="report", path="daily/today.html", expires_in=30)
    assert sub["target_url"] == "http://alice.testserver/report/daily/today.html"
    assert sub["expires_in"] == 30
    parsed = urlparse(sub["url"])
    accepted = Client().get(f"{parsed.path}?{parsed.query}", HTTP_HOST=parsed.netloc)
    assert accepted.status_code == 302
    assert accepted["Location"] == "/report/daily/today.html"

    # Expired handoff tokens are rejected.
    import time

    future = time.time() + 40
    monkeypatch.setattr("apps.pages.access.time.time", lambda: future)
    expired = Client().get(f"{parsed.path}?{parsed.query}", HTTP_HOST=parsed.netloc)
    assert expired.status_code == 404

    # Public projects return their direct URL without auth handoff.
    pub = client.call("create_view_link", project="blog")
    assert pub["requires_auth"] is False
    assert pub["url"] == "http://alice.testserver/blog/"
    assert pub["expires_in"] is None

    with pytest.raises(McpError, match="expires_in"):
        client.call("create_view_link", project="report", expires_in=9999)
    with pytest.raises(McpError, match="safe path"):
        client.call("create_view_link", project="report", path="../other/")


def test_shared_private_projects_are_listed_readable_and_openable_by_recipient(alice, avery, connect):
    alice_mcp = connect(alice)
    avery_mcp = connect(avery)
    stranger = User.objects.create_user("sam", email="sam@example.com", handle="sam")
    sam_mcp = connect(stranger)

    saved = alice_mcp.call(
        "publish",
        project="finance",
        files=[
            {"path": "index.html", "text": "<h1>Budget</h1>"},
            {"path": "data.json", "text": '{"net_worth": 100000}'},
        ],
        visibility="private",
        title="Household Budget",
    )
    alice_mcp.call(
        "set_visibility",
        project="finance",
        visibility="private",
        allowlist=["avery@example.com", "other@example.com"],
    )

    # list shows shared projects for avery, without leaking other allowlist emails.
    listing = avery_mcp.call("list")
    assert listing["projects"] == []
    assert len(listing["shared"]) == 1
    shared = listing["shared"][0]
    assert shared["id"] == saved["id"]
    assert shared["owner"] == "alice"
    assert shared["slug"] == "finance"
    assert "allowlist" not in shared

    # avery can read files by slug, owner/slug, or id.
    for ref in ("finance", "alice/finance", saved["id"]):
        doc = avery_mcp.call("read_file", project=ref, path="data.json")
        assert doc["owner"] == "alice"
        assert doc["text"] == '{"net_worth": 100000}'
        assert doc["truncated"] is False

    # avery can mint a browser view link and open alice's private page without logging in.
    link = avery_mcp.call("create_view_link", project="alice/finance")
    browser = Client()
    parsed = urlparse(link["url"])
    accepted = browser.get(f"{parsed.path}?{parsed.query}", HTTP_HOST=parsed.netloc)
    assert accepted.status_code == 302
    page = browser.get("/finance/", HTTP_HOST="alice.testserver")
    assert page.status_code == 200
    assert b"Budget" in page.getvalue()

    # Stranger cannot list, read, or mint a view link.
    assert sam_mcp.call("list")["shared"] == []
    with pytest.raises(McpError, match="No project"):
        sam_mcp.call("read_file", project="alice/finance", path="data.json")
    with pytest.raises(McpError, match="No project"):
        sam_mcp.call("create_view_link", project=saved["id"])

    # Revoking the grant immediately blocks previously minted handoff links and viewer cookies.
    alice_mcp.call("set_visibility", project="finance", visibility="private", allowlist=[])
    revoked_accept = Client().get(f"{parsed.path}?{parsed.query}", HTTP_HOST=parsed.netloc)
    assert revoked_accept.status_code == 404
    revoked_page = browser.get("/finance/", HTTP_HOST="alice.testserver")
    assert revoked_page.status_code == 404


def test_read_file_handles_truncation_binary_and_signed_downloads(alice, connect):
    import base64

    client = connect(alice)
    big_text = "line\n" * 100
    png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    client.call(
        "publish",
        project="report",
        files=[
            {"path": "index.html", "text": "<h1>Daily X Report</h1>"},
            {"path": "big.txt", "text": big_text},
            {"path": "chart.png", "content_base64": base64.b64encode(png).decode()},
        ],
        visibility="private",
    )

    # Default path is index.html.
    home = client.call("read_file", project="report")
    assert home["path"] == "index.html"
    assert home["text"] == "<h1>Daily X Report</h1>"

    # Large text file truncates and returns a signed 120s download URL.
    partial = client.call("read_file", project="report", path="big.txt", max_bytes=20)
    assert partial["truncated"] is True
    assert len(partial["text"].encode()) <= 20
    assert partial["download_expires_in"] == 120
    dl_path = urlparse(partial["download_url"]).path
    dl = Client().get(dl_path)
    assert dl.status_code == 200
    assert dl.content == big_text.encode()
    assert "attachment" in dl["Content-Disposition"]
    assert dl["Content-Security-Policy"] == "default-src 'none'; sandbox"
    assert "no-store" in dl["Cache-Control"]
    # Download URL never runs on a user subdomain.
    assert Client().get(dl_path, HTTP_HOST="alice.testserver").status_code == 404

    # Binary file gives a download URL by default, or base64 when asked.
    binary = client.call("read_file", project="report", path="chart.png")
    assert binary["encoding"] == "binary"
    assert binary["text"] is None
    assert Client().get(urlparse(binary["download_url"]).path).content == png

    as_b64 = client.call("read_file", project="report", path="chart.png", include_base64=True)
    assert as_b64["encoding"] == "base64"
    assert base64.b64decode(as_b64["content_base64"]) == png


def test_get_profile_and_set_profile_manage_fields_and_custom_root_project(alice, connect):
    client = connect(alice)
    home = client.call(
        "publish",
        project="home",
        files=[{"path": "index.html", "text": "<h1>Alice's Space</h1>"}],
        visibility="public",
        title="Alice's Space",
    )
    client.call(
        "publish",
        project="notes",
        files=[{"path": "index.html", "text": "<h1>Notes</h1>"}],
        visibility="public",
    )
    client.call(
        "publish",
        project="secret",
        files=[{"path": "index.html", "text": "<h1>Secret</h1>"}],
        visibility="private",
    )

    initial = client.call("get_profile")
    assert initial["handle"] == "alice"
    assert initial["display_name"] == ""
    assert initial["bio"] == ""
    assert initial["profile_project"] is None
    assert initial["profile_url"] == "http://alice.testserver/"
    assert initial["profile_json_url"] == "http://alice.testserver/_profile.json"
    assert {p["slug"]: p["is_profile"] for p in initial["projects"]} == {"home": False, "notes": False}

    # Omitting all fields is rejected.
    with pytest.raises(McpError, match="Pass display_name"):
        client.call("set_profile")

    # Partial updates preserve omitted fields.
    named = client.call("set_profile", display_name="Alice Example")
    assert named["display_name"] == "Alice Example"
    assert named["bio"] == ""
    assert named["profile_project"] is None

    # Private projects cannot be set as profile_project.
    with pytest.raises(McpError, match="private"):
        client.call("set_profile", profile_project="secret")

    # Setting a public project (by id or slug) activates it at / and flags is_profile.
    updated = client.call("set_profile", bio="Welcome to my page!", profile_project=home["id"])
    assert updated["display_name"] == "Alice Example"
    assert updated["bio"] == "Welcome to my page!"
    assert updated["profile_project"] == {"id": home["id"], "slug": "home", "title": "Alice's Space"}
    by_slug = {p["slug"]: p for p in updated["projects"]}
    assert by_slug["home"]["is_profile"] is True
    assert by_slug["home"]["url"] == "http://alice.testserver/"
    assert by_slug["notes"]["is_profile"] is False

    # list and create_view_link reflect the root URL and is_profile flag.
    listed = {p["slug"]: p for p in client.call("list")["projects"]}
    assert listed["home"]["is_profile"] is True
    assert listed["home"]["url"] == "http://alice.testserver/"
    assert listed["notes"]["is_profile"] is False
    link = client.call("create_view_link", project="home")
    assert link["url"] == "http://alice.testserver/"

    # Root serves the custom page and /home/ redirects to /.
    root = Client().get("/", HTTP_HOST="alice.testserver")
    assert root.status_code == 200
    assert b"Alice's Space" in root.getvalue()
    redir = Client().get("/home/", HTTP_HOST="alice.testserver")
    assert redir.status_code == 302
    assert redir["Location"] == "/"

    # Passing "" clears profile_project and reverts to the default profile card.
    cleared = client.call("set_profile", profile_project="")
    assert cleared["profile_project"] is None
    assert cleared["display_name"] == "Alice Example"
    assert cleared["bio"] == "Welcome to my page!"
    default_root = Client().get("/", HTTP_HOST="alice.testserver")
    assert default_root.status_code == 200
    assert b"Alice Example" in default_root.content


def test_publish_and_set_visibility_report_profile_page_effects(alice, connect):
    client = connect(alice)
    client.call(
        "publish",
        project="home",
        files=[{"path": "index.html", "text": "h"}, {"path": "blog/index.html", "text": "b"}],
        visibility="public",
    )
    client.call("set_profile", profile_project="home")

    blog = client.call("publish", project="blog", files=[{"path": "index.html", "text": "x"}], visibility="public")
    assert blog["warnings"] and "/blog/" in blog["warnings"][0]
    plain = client.call("publish", project="notes", files=[{"path": "index.html", "text": "x"}], visibility="public")
    assert "warnings" not in plain

    hidden = client.call("set_visibility", project="home", visibility="private", allowlist=[])
    assert hidden["profile_page_cleared"] is True
    assert client.call("get_profile")["profile_project"] is None
