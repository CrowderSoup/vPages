import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from apps.pages import services
from apps.users.models import User
from apps.users.profile import PICTURE_MAX_BYTES

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16


@pytest.fixture
def alice(db):
    return User.objects.create_user("alice", email="alice@example.com", handle="alice")


def _publish(owner, slug, visibility="public"):
    return services.publish(
        owner,
        slug,
        [{"path": "index.html", "text": slug}],
        visibility,
    )


def test_bare_user_host_is_a_public_profile(alice):
    _publish(alice, "hello")
    _publish(alice, "secret", "private")
    alice.display_name = "Alice <script>"
    alice.bio = "Writes pages.\nHello."
    alice.save()
    page = Client().get("/", HTTP_HOST="alice.testserver")
    body = page.content.decode()
    assert page.status_code == 200
    assert page["Cache-Control"] == "public, max-age=0, must-revalidate"
    assert "Alice &lt;script&gt;" in body
    assert "<script>" not in body
    assert "Writes pages." in body
    assert 'href="/hello/"' in body
    assert "secret" not in body
    assert "og:url" in body
    assert "http://alice.testserver/" in body


def test_profile_ignores_the_parent_session(alice):
    _publish(alice, "secret", "private")
    _publish(alice, "open")
    client = Client()
    client.force_login(alice)
    body = client.get("/", HTTP_HOST="alice.testserver").content.decode()
    assert 'href="/open/"' in body
    assert "secret" not in body


def test_profile_shows_a_public_title_and_hides_a_private_one(alice):
    services.publish(alice, "hello", [{"path": "index.html", "text": "hi"}], "public", title="Field notes")
    services.publish(alice, "plan", [{"path": "index.html", "text": "no"}], "private")
    services.set_project(alice, "plan", title="Hidden plan")
    body = Client().get("/", HTTP_HOST="alice.testserver").content.decode()
    assert "Field notes" in body
    assert 'href="/hello/"' in body
    assert "Hidden plan" not in body


def test_unknown_handle_is_404(db):
    assert Client().get("/", HTTP_HOST="nosuch.testserver").status_code == 404


def test_parent_host_stays_the_dashboard(alice):
    client = Client()
    client.force_login(alice)
    assert "Your pages" in client.get("/").content.decode()
    assert client.get("/", HTTP_HOST="alice.testserver").status_code == 200


def test_owner_sets_bio_and_picture_and_can_remove_the_picture(alice):
    client = Client()
    client.force_login(alice)
    saved = client.post(
        "/_profile",
        {
            "display_name": "Alice Example",
            "bio": "Public work.",
            "picture": SimpleUploadedFile("me.png", JPEG, content_type="image/png"),
        },
    )
    assert saved.status_code == 302
    alice.refresh_from_db()
    assert alice.display_name == "Alice Example"
    assert alice.bio == "Public work."
    assert alice.picture_type == "image/jpeg"
    picture = client.get("/_picture", HTTP_HOST="alice.testserver")
    assert picture.status_code == 200
    assert picture["Content-Type"] == "image/jpeg"
    assert picture.content == JPEG
    assert "default-src 'none'" in picture["Content-Security-Policy"]
    page = client.get("/", HTTP_HOST="alice.testserver")
    assert b"src=\"/_picture" in page.content
    assert client.get("/_picture").status_code == 404

    client.post("/_profile", {"display_name": "Alice Example", "bio": "Public work.", "remove_picture": "on"})
    alice.refresh_from_db()
    assert alice.picture_key == ""
    assert client.get("/_picture", HTTP_HOST="alice.testserver").status_code == 404


def test_profile_rejects_svg_and_a_long_bio(alice):
    client = Client()
    client.force_login(alice)
    svg = client.post(
        "/_profile",
        {
            "display_name": "Alice",
            "bio": "ok",
            "picture": SimpleUploadedFile("me.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>", content_type="image/svg+xml"),
        },
    )
    assert svg.status_code == 302
    alice.refresh_from_db()
    assert alice.picture_key == ""
    assert alice.bio == ""
    huge = client.post("/_profile", {"display_name": "Alice", "bio": "x" * 501})
    assert huge.status_code == 302
    alice.refresh_from_db()
    assert alice.bio == ""
    over = b"\x89PNG\r\n\x1a\n" + b"\x00" * (PICTURE_MAX_BYTES + 1)
    too_big = client.post(
        "/_profile",
        {"display_name": "Alice", "bio": "ok", "picture": SimpleUploadedFile("big.png", over, content_type="image/png")},
    )
    assert too_big.status_code == 302
    alice.refresh_from_db()
    assert alice.bio == ""
    assert alice.picture_key == ""


def test_a_real_png_is_accepted(alice):
    client = Client()
    client.force_login(alice)
    client.post(
        "/_profile",
        {"display_name": "", "bio": "", "picture": SimpleUploadedFile("me.png", PNG, content_type="application/octet-stream")},
    )
    alice.refresh_from_db()
    assert alice.picture_type == "image/png"
    page = Client().get("/", HTTP_HOST="alice.testserver")
    assert page.status_code == 200
    assert b"Nothing public yet." in page.content
    assert b"<h1>alice</h1>" in page.content


def test_custom_profile_project_serves_at_root_with_assets_and_subpages(alice):
    from apps.stats.models import Hit

    services.publish(
        alice,
        "home",
        [
            {"path": "index.html", "text": "<h1>Alice's MySpace</h1><link rel=stylesheet href=style.css>"},
            {"path": "style.css", "text": "body{background:hotpink}"},
            {"path": "_assets/app.js", "text": "console.log('hi')"},
            {"path": "about/index.html", "text": "<h2>About Alice</h2>"},
        ],
        "public",
        title="My Homepage",
    )
    alice.profile_project = alice.projects.get(slug="home")
    alice.save(update_fields=["profile_project"])

    client = Client()
    root = client.get("/", HTTP_HOST="alice.testserver", HTTP_USER_AGENT="Mozilla/5.0")
    assert root.status_code == 200
    assert b"Alice's MySpace" in root.getvalue()
    assert "default-src" not in root["Content-Security-Policy"]
    assert "base-uri 'none'" in root["Content-Security-Policy"]
    assert "ETag" in root
    assert Hit.objects.filter(project__slug="home", path="/").count() == 1

    # Conditional GET returns 304 without body.
    not_modified = client.get("/", HTTP_HOST="alice.testserver", HTTP_IF_NONE_MATCH=root["ETag"])
    assert not_modified.status_code == 304

    # HEAD works on root.
    head = client.head("/", HTTP_HOST="alice.testserver")
    assert head.status_code == 200
    assert head.content == b""

    # Root-relative assets (including underscore directories like _assets/) resolve from the profile project.
    css = client.get("/style.css", HTTP_HOST="alice.testserver")
    assert css.status_code == 200
    assert css["Content-Type"].startswith("text/css")
    assert b"hotpink" in css.getvalue()

    js = client.get("/_assets/app.js", HTTP_HOST="alice.testserver")
    assert js.status_code == 200
    assert b"console.log('hi')" in js.getvalue()

    # Subdirectory redirects to trailing slash and serves its index.html.
    about_bare = client.get("/about", HTTP_HOST="alice.testserver")
    assert about_bare.status_code == 302
    assert about_bare["Location"] == "/about/"
    about = client.get("/about/", HTTP_HOST="alice.testserver")
    assert about.status_code == 200
    assert b"About Alice" in about.getvalue()

    # Missing paths still 404, and parent routes stay blocked.
    assert client.get("/nope.txt", HTTP_HOST="alice.testserver").status_code == 404
    assert client.get("/login/", HTTP_HOST="alice.testserver").status_code == 404


def test_profile_project_direct_slug_and_former_slug_redirect_to_root(alice):
    services.publish(
        alice,
        "old-home",
        [
            {"path": "index.html", "text": "<h1>Home</h1>"},
            {"path": "style.css", "text": "body{}"},
            {"path": "about/index.html", "text": "<p>About</p>"},
        ],
        "public",
    )
    services.set_project(alice, "old-home", slug="home")
    alice.profile_project = alice.projects.get(slug="home")
    alice.save(update_fields=["profile_project"])

    client = Client()
    for src, dest in [
        ("/home", "/"),
        ("/home/", "/"),
        ("/home/style.css", "/style.css"),
        ("/home/about/", "/about/"),
        ("/home/about/?tab=1", "/about/?tab=1"),
        ("/old-home", "/"),
        ("/old-home/", "/"),
        ("/old-home/style.css", "/style.css"),
        ("/old-home/about/?q=2", "/about/?q=2"),
    ]:
        resp = client.get(src, HTTP_HOST="alice.testserver")
        assert resp.status_code == 302, f"{src} -> {resp.status_code}"
        assert resp["Location"] == dest, f"{src} -> {resp['Location']} != {dest}"


def test_other_projects_take_precedence_over_profile_project_subpaths(alice):
    services.publish(
        alice,
        "home",
        [
            {"path": "index.html", "text": "<h1>Home</h1>"},
            {"path": "blog/index.html", "text": "<h1>Profile Blog</h1>"},
        ],
        "public",
    )
    services.publish(alice, "blog", [{"path": "index.html", "text": "<h1>Real Blog Project</h1>"}], "public")
    alice.profile_project = alice.projects.get(slug="home")
    alice.save(update_fields=["profile_project"])

    page = Client().get("/blog/", HTTP_HOST="alice.testserver")
    assert page.status_code == 200
    assert b"Real Blog Project" in page.getvalue()


def test_profile_json_exposes_live_profile_and_flags_profile_project(alice):
    alice.display_name = "Alice"
    alice.bio = "Builder of tiny sites."
    alice.save()
    home = services.publish(alice, "home", [{"path": "index.html", "text": "<h1>Home</h1>"}], "public", title="Home")
    services.publish(alice, "notes", [{"path": "index.html", "text": "<h1>Notes</h1>"}], "public", title="Notes")
    services.publish(alice, "secret", [{"path": "index.html", "text": "<h1>Secret</h1>"}], "private", title="Secret")
    alice.profile_project = home
    alice.save(update_fields=["profile_project"])

    client = Client()
    resp = client.get("/_profile.json", HTTP_HOST="alice.testserver")
    assert resp.status_code == 200
    assert resp["Access-Control-Allow-Origin"] == "*"
    assert resp["Cache-Control"] == "public, max-age=0, must-revalidate"
    data = resp.json()
    assert data["handle"] == "alice"
    assert data["display_name"] == "Alice"
    assert data["bio"] == "Builder of tiny sites."
    assert data["profile_url"] == "http://alice.testserver/"
    assert data["profile_project"] == "home"
    by_slug = {p["slug"]: p for p in data["projects"]}
    assert set(by_slug) == {"home", "notes"}
    assert by_slug["home"]["is_profile"] is True
    assert by_slug["home"]["url"] == "http://alice.testserver/"
    assert by_slug["home"]["path"] == "/"
    assert by_slug["notes"]["is_profile"] is False
    assert by_slug["notes"]["url"] == "http://alice.testserver/notes/"
    assert by_slug["notes"]["path"] == "/notes/"

    # HEAD works, parent host is 404, unknown handle is 404.
    head = client.head("/_profile.json", HTTP_HOST="alice.testserver")
    assert head.status_code == 200
    assert head.content == b""
    assert client.get("/_profile.json").status_code == 404
    assert client.get("/_profile.json", HTTP_HOST="nobody.testserver").status_code == 404


def test_making_profile_project_private_or_deleting_it_reverts_to_default(alice):
    from apps.web.headers import PROFILE_CSP

    home = _publish(alice, "home", "public")
    alice.profile_project = home
    alice.save(update_fields=["profile_project"])

    # Switching to private clears profile_project and reverts / to default profile card.
    services.set_visibility(alice, "home", "private", [])
    alice.refresh_from_db()
    assert alice.profile_project is None
    page = Client().get("/", HTTP_HOST="alice.testserver")
    assert page.status_code == 200
    assert page["Content-Security-Policy"] == PROFILE_CSP
    assert b"Nothing public yet." in page.content

    # Re-publish public, set as profile, then delete -> reverts to default.
    services.set_visibility(alice, "home", "public", [])
    alice.profile_project = home
    alice.save(update_fields=["profile_project"])
    token = services.make_delete_token(alice, "home")
    services.delete_project(alice, "home", token)
    alice.refresh_from_db()
    assert alice.profile_project is None
    page = Client().get("/", HTTP_HOST="alice.testserver")
    assert page.status_code == 200
    assert page["Content-Security-Policy"] == PROFILE_CSP


def test_settings_form_sets_and_resets_profile_project_and_rejects_private(alice):
    _publish(alice, "home", "public")
    _publish(alice, "secret", "private")
    client = Client()
    client.force_login(alice)

    # Rejects private project.
    client.post("/_profile", {"display_name": "Alice", "bio": "", "profile_project": "secret"})
    alice.refresh_from_db()
    assert alice.profile_project is None

    # Sets public project.
    client.post("/_profile", {"display_name": "Alice", "bio": "", "profile_project": "home"})
    alice.refresh_from_db()
    assert alice.profile_project.slug == "home"
    assert b"home" in client.get("/", HTTP_HOST="alice.testserver").getvalue()

    # Dashboard shows Profile badge and root link.
    dash = client.get("/").content.decode()
    assert "Profile" in dash
    assert 'href="http://alice.testserver/"' in dash

    # Reset back to default profile card.
    client.post("/_profile", {"display_name": "Alice", "bio": "", "profile_project": ""})
    alice.refresh_from_db()
    assert alice.profile_project is None
    assert b"<h1>Alice</h1>" in client.get("/", HTTP_HOST="alice.testserver").content


def test_untouched_profile_page_choice_does_not_block_a_name_change(alice):
    _publish(alice, "home", "public")
    alice.profile_project = alice.projects.get(slug="home")
    alice.save(update_fields=["profile_project"])
    client = Client()
    client.force_login(alice)
    # The project goes away (another tab, an agent) while this form is open.
    services.delete_project(alice, "home", services.make_delete_token(alice, "home"))

    client.post(
        "/_profile",
        {"display_name": "New Name", "bio": "", "profile_project": "home", "profile_project_initial": "home"},
    )
    alice.refresh_from_db()
    assert alice.display_name == "New Name"
    assert alice.profile_project is None

    # A real change to a missing project is still an error and saves nothing.
    response = client.post(
        "/_profile",
        {"display_name": "Other", "bio": "", "profile_project": "gone", "profile_project_initial": ""},
        follow=True,
    )
    alice.refresh_from_db()
    assert alice.display_name == "New Name"
    assert "No project named 'gone'." in [m.message for m in response.context["messages"]]


def test_inactive_owner_profile_project_serves_at_its_slug(alice):
    services.publish(alice, "home", [{"path": "index.html", "text": "<h1>Home</h1>"}], "public")
    alice.profile_project = alice.projects.get(slug="home")
    alice.is_active = False
    alice.save()
    client = Client()
    assert client.get("/", HTTP_HOST="alice.testserver").status_code == 404
    page = client.get("/home/", HTTP_HOST="alice.testserver")
    assert page.status_code == 200


def test_settings_and_project_pages_explain_the_profile_page(alice):
    _publish(alice, "home", "public")
    client = Client()
    client.force_login(alice)

    before = client.get("/_profile").content.decode()
    assert "This is what people see at your public address." in before

    alice.profile_project = alice.projects.get(slug="home")
    alice.save(update_fields=["profile_project"])
    settings_page = client.get("/_profile").content.decode()
    assert "Your address is serving" in settings_page
    assert 'name="profile_project_initial" value="home"' in settings_page

    overview = client.get("/projects/home/").content.decode()
    assert "Profile page" in overview
    assert "Listed on your public profile" not in overview
    access = client.get("/projects/home/?tab=access").content.decode()
    assert "This is your profile page." in access

    dash = client.get("/").content.decode()
    assert 'class="shelf-from"' in dash

    response = client.post("/projects/home/visibility/", {"visibility": "private"}, follow=True)
    assert any("default profile card" in m.message for m in response.context["messages"])


def test_stats_links_for_the_profile_project_open_the_root(alice):
    _publish(alice, "home", "public")
    alice.profile_project = alice.projects.get(slug="home")
    alice.save(update_fields=["profile_project"])
    client = Client()
    client.force_login(alice)
    page = client.get("/projects/home/stats/").content.decode()
    assert "alice.testserver/home/" not in page


def test_conflicting_slugs_warn_on_rename(alice):
    services.publish(
        alice,
        "home",
        [{"path": "index.html", "text": "h"}, {"path": "blog/index.html", "text": "b"}],
        "public",
    )
    services.publish(alice, "draft", [{"path": "index.html", "text": "d"}], "public")
    alice.profile_project = alice.projects.get(slug="home")
    alice.save(update_fields=["profile_project"])

    assert services.profile_conflicts(alice, alice.projects.get(slug="draft")) == []
    services.set_project(alice, "draft", slug="blog")
    warnings = services.profile_conflicts(alice, alice.projects.get(slug="blog"))
    assert warnings and "/blog/" in warnings[0]
    # The same conflict shows up from the profile project's side.
    assert services.profile_conflicts(alice, alice.projects.get(slug="home")) == warnings

    client = Client()
    client.force_login(alice)
    response = client.post(
        "/projects/blog/details/", {"title": "", "slug": "blog"}, HTTP_ACCEPT="application/json"
    )
    assert response.json()["warnings"] == warnings
