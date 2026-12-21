import pytest
from django.test import Client

from django.utils.dateformat import DateFormat

from apps.pages import services
from apps.users.models import User


@pytest.fixture
def alice(db):
    return User.objects.create_user("alice", email="alice@example.com", handle="alice")


def test_logged_out_landing_has_login_and_waitlist(db):
    response = Client().get("/")
    body = response.content.decode()
    assert response.status_code == 200
    assert "Like Artifacts, without the vendor lock-in." in body
    assert body.count('href="/login/"') == 1
    assert "Log in" in body
    assert 'action="/accounts/oidc/pocketid/login/"' not in body
    assert 'action="/accounts/google/login/"' not in body
    assert 'action="/waitlist/"' in body
    assert "Hold my name" in body
    assert 'name="company"' in body


def test_dashboard_lists_only_your_projects_and_deletes_in_two_steps(alice):
    services.publish(alice, "hello", [{"path": "index.html", "text": "hi"}], "public")
    other = User.objects.create_user("sam", email="sam@example.com", handle="sam")
    services.publish(other, "secret", [{"path": "index.html", "text": "no"}], "private")
    client = Client()
    client.force_login(alice)
    page = client.get("/")
    body = page.content.decode()
    assert "http://alice.testserver/hello/" in body
    assert "secret" not in body
    assert client.get("/projects/hello/delete/").status_code == 200
    assert alice.projects.filter(slug="hello").exists()
    token = services.make_delete_token(alice, "hello")
    done = client.post("/projects/hello/delete/", {"confirm_token": token})
    assert done.status_code == 302
    assert not alice.projects.exists()


def test_dashboard_shows_when_each_project_was_last_updated(alice):
    project = services.publish(alice, "hello", [{"path": "index.html", "text": "hi"}], "public")
    client = Client()
    client.force_login(alice)
    body = client.get("/").content.decode()
    first = project.updated_at.isoformat()
    assert f'datetime="{first}"' in body
    assert f"Updated {DateFormat(project.updated_at).format('M j, Y, g:i A')} UTC" in body

    services.publish(alice, "hello", [{"path": "index.html", "text": "again"}])
    project.refresh_from_db()
    later = project.updated_at.isoformat()
    assert later != first
    refreshed = client.get("/").content.decode()
    assert f'datetime="{later}"' in refreshed
    assert first not in refreshed


def test_dashboard_saves_a_name_without_reloading(alice):
    services.publish(alice, "hello", [{"path": "index.html", "text": "hi"}], "public")
    client = Client()
    client.force_login(alice)
    saved = client.post(
        "/projects/hello/details/",
        {"title": "Field   notes", "slug": "Notes"},
        HTTP_ACCEPT="application/json",
    )
    assert saved.status_code == 200
    assert saved["Content-Type"].startswith("application/json")
    body = saved.json()
    project = alice.projects.get()
    assert body["title"] == "Field notes"
    assert body["slug"] == "notes"
    assert body["url"] == "http://alice.testserver/notes/"
    assert body["former_slugs"] == ["hello"]
    assert body["updated_at"] == project.updated_at.isoformat()
    page = client.get("/projects/notes/?tab=settings").content.decode()
    assert "Name saved." not in page
    assert 'class="save-note"' in page
    assert 'data-slug="notes"' in page

    conflict = client.post(
        "/projects/notes/details/",
        {"title": "Field notes", "slug": "nope!"},
        HTTP_ACCEPT="application/json",
    )
    assert conflict.status_code == 400
    assert "DNS label" in conflict.json()["error"]
    assert alice.projects.get().slug == "notes"
    assert "Name saved." not in client.get("/").content.decode()
    assert "DNS label" not in client.get("/").content.decode()


def test_dashboard_saves_a_title_and_a_new_slug(alice):
    services.publish(alice, "hello", [{"path": "index.html", "text": "hi"}], "public")
    client = Client()
    client.force_login(alice)
    saved = client.post("/projects/hello/details/", {"title": "Field notes", "slug": "Notes"})
    assert saved.status_code == 302
    project = alice.projects.get()
    assert project.title == "Field notes"
    assert project.slug == "notes"
    body = client.get("/projects/notes/?tab=settings").content.decode()
    assert "Name saved." in body
    assert "Field notes" in body
    assert "http://alice.testserver/notes/" in body
    assert 'value="notes"' in body
    assert "Old addresses: hello" in body
    assert 'aria-label="Title"' in body
    assert 'aria-label="Slug"' in body
    assert 'aria-label="Delete notes"' in body
    access_body = client.get("/projects/notes/?tab=access").content.decode()
    assert 'name="visibility" value="private"' in access_body
    services.publish(alice, "other", [{"path": "index.html", "text": "x"}], "public")
    client.post("/projects/notes/details/", {"title": "Field notes", "slug": "other"})
    assert alice.projects.get(pk=project.pk).slug == "notes"
    assert "already a project" in client.get("/projects/notes/?tab=settings").content.decode()


def test_visibility_toggle_keeps_the_allowlist(alice):
    services.publish(alice, "hello", [{"path": "index.html", "text": "hi"}], "private")
    services.add_grant(alice, "hello", "avery@example.com")
    client = Client()
    client.force_login(alice)
    opened = client.post("/projects/hello/visibility/", {"visibility": "public"})
    assert opened.status_code == 302
    project = alice.projects.get(slug="hello")
    assert project.visibility == "public"
    assert list(project.grants.values_list("email", flat=True)) == ["avery@example.com"]
    body = client.get("/projects/hello/?tab=access").content.decode()
    assert 'name="visibility" value="private"' in body
    assert 'aria-label="Make private"' in body
    client.post("/projects/hello/visibility/", {"visibility": "private"})
    project.refresh_from_db()
    assert project.visibility == "private"
    assert list(project.grants.values_list("email", flat=True)) == ["avery@example.com"]


def test_dashboard_shows_how_to_connect_mcp_and_vsuite_shell(alice):
    other = User.objects.create_user("sam", email="sam@example.com", handle="sam")
    services.publish(other, "finance", [{"path": "index.html", "text": "<h1>Budget</h1>"}], "private", title="Budget")
    services.add_grant(other, "finance", "alice@example.com")

    client = Client()
    client.force_login(alice)
    body = client.get("/").content.decode()
    assert 'href="/_settings/mcp/"' in body
    # vSuite frame, anchored popover, theme switch, app switcher, and shared-with-you list
    assert 'class="frame-sidebar"' in body
    assert 'class="frame-popover"' in body
    assert "vTodo" in body
    assert "vJournal" in body
    assert 'data-theme-choice="dark"' in body
    assert "Shared with you" in body
    assert "sam/finance" in body

    # MCP setup and OAuth revocation live in Settings -> MCP & Agents
    mcp_body = client.get("/_settings/mcp/").content.decode()
    assert "http://testserver/mcp" in mcp_body
    assert "dynamic registration" in mcp_body
    assert "https://claude.ai/customize/connectors" in mcp_body
    assert 'class="mcp-steps" open>' in mcp_body

    from oauth2_provider.models import RefreshToken, get_application_model

    app = get_application_model().objects.create(
        name="Claude",
        client_type="public",
        authorization_grant_type="authorization-code",
        redirect_uris="https://claude.ai/api/mcp/auth_callback",
    )
    rt = RefreshToken.objects.create(user=alice, token="refresh-token", application=app)
    connected = client.get("/_settings/mcp/").content.decode()
    assert "Connected agents can publish pages" in connected
    assert 'class="mcp-steps" open>' not in connected
    assert "Claude" in connected
    assert "http://testserver/mcp" in connected

    # Revoking an OAuth client disconnects it immediately
    revoke = client.post(f"/_settings/mcp/oauth/{app.id}/revoke/")
    assert revoke.status_code == 302
    rt.refresh_from_db()
    assert rt.revoked is not None


def test_profile_editor_is_its_own_page(alice):
    client = Client()
    client.force_login(alice)
    home = client.get("/").content.decode()
    assert "Your pages" in home
    assert "Save profile" not in home
    assert 'href="/_settings/"' in home
    assert "/_admin" not in home
    for path in ("/_settings/", "/_profile"):
        page = client.get(path)
        assert page.status_code == 200
        body = page.content.decode()
        assert 'class="frame-settings-rail"' in body
        assert "Save profile" in body
        assert 'name="bio"' in body
        assert 'name="display_name"' in body
    assert client.get("/_profile", HTTP_HOST="alice.testserver").status_code == 404
    assert client.get("/_settings/", HTTP_HOST="alice.testserver").status_code == 404


def test_waitlist_review_is_operator_only(db):
    from django.utils import timezone

    from apps.waitlist.models import WaitlistEntry

    WaitlistEntry.objects.create(
        email="ada@gmail.com",
        preferred_username="ada",
        provider="google",
        confirmed_at=timezone.now(),
    )
    alice = User.objects.create_user("alice", email="alice@example.com", handle="alice")
    aaron = User.objects.create_user("crowdersoup", email="aaron@example.com", handle="crowdersoup")

    guest = Client()
    guest.force_login(alice)
    home = guest.get("/").content.decode()
    assert "ada@gmail.com" not in home
    assert "Waitlist" not in home
    assert guest.get("/_admin").status_code == 404

    owner = Client()
    owner.force_login(aaron)
    assert 'href="/_admin"' in owner.get("/").content.decode()
    page = owner.get("/_admin")
    assert page.status_code == 200
    body = page.content.decode()
    assert "ada@gmail.com" in body
    assert "<span class=\"error\">collision</span>" not in body
    assert owner.get("/_admin", HTTP_HOST="crowdersoup.testserver").status_code == 404
    assert Client().get("/_admin").status_code == 302


def test_share_requires_private(alice):
    services.publish(alice, "hello", [{"path": "index.html", "text": "hi"}], "public")
    client = Client()
    client.force_login(alice)
    client.post("/projects/hello/share/", {"email": "avery@example.com"})
    assert not alice.projects.get(slug="hello").grants.exists()
    client.post("/projects/hello/visibility/", {"visibility": "private"})
    client.post("/projects/hello/share/", {"email": "avery@example.com"})
    assert list(alice.projects.get(slug="hello").grants.values_list("email", flat=True)) == ["avery@example.com"]


def test_sidebar_splits_public_private_and_shared_sections(alice):
    client = Client()
    client.force_login(alice)

    # Empty account shows a Public section with the empty state and no Private/Shared sections
    # (not tied to saved collapse state, so the hint can't be hidden).
    empty_body = client.get("/").content.decode()
    assert "<summary>Public</summary>" in empty_body
    assert 'data-sidebar-section="public"' not in empty_body
    assert "Nothing published yet." in empty_body
    assert 'data-sidebar-section="private"' not in empty_body
    assert 'data-sidebar-section="shared"' not in empty_body

    # Publish one public, one private, and receive one shared project
    services.publish(alice, "blog", [{"path": "index.html", "text": "hi"}], "public", title="My Blog")
    services.publish(alice, "notes", [{"path": "index.html", "text": "shh"}], "private", title="Secret Notes")
    other = User.objects.create_user("sam", email="sam@example.com", handle="sam")
    services.publish(other, "roadmap", [{"path": "index.html", "text": "plan"}], "private", title="Roadmap")
    services.add_grant(other, "roadmap", "alice@example.com")

    for path in ("/", "/_stats"):
        response = client.get(path)
        assert response.status_code == 200
        body = response.content.decode()
        pub_idx = body.index('data-sidebar-section="public"')
        priv_idx = body.index('data-sidebar-section="private"')
        shared_idx = body.index('data-sidebar-section="shared"')
        assert pub_idx < priv_idx < shared_idx
        assert "My Blog" in body[pub_idx:priv_idx]
        assert "Secret Notes" not in body[pub_idx:priv_idx]
        assert "Secret Notes" in body[priv_idx:shared_idx]
        assert "My Blog" not in body[priv_idx:shared_idx]
        assert "Roadmap" in body[shared_idx:]
        assert "<summary>Your pages</summary>" not in body
