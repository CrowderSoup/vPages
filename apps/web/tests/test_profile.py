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
