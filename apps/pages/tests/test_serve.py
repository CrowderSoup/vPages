import pytest
from django.test import Client

from apps.pages import services
from apps.pages.access import VIEWER_COOKIE
from apps.users.models import User


@pytest.fixture
def alice(db):
    return User.objects.create_user("alice", email="alice@example.com", handle="alice")


@pytest.fixture
def avery(db):
    return User.objects.create_user("avery", email="avery@example.com", handle="avery")


def _publish(owner, slug="hello", visibility="public", extra=None):
    files = [{"path": "index.html", "text": "<h1>Hi</h1><link rel=stylesheet href=app.css>"}, {"path": "app.css", "text": "body{}"}]
    if extra:
        files.extend(extra)
    return services.publish(owner, slug, files, visibility)


def test_public_site_is_served_on_the_user_host_and_redirects_to_a_slash(alice):
    _publish(alice)
    client = Client()
    bare = client.get("/hello", HTTP_HOST="alice.testserver")
    assert bare.status_code == 302
    assert bare["Location"] == "/hello/"
    page = client.get("/hello/", HTTP_HOST="alice.testserver")
    assert page.status_code == 200
    assert b"<h1>Hi</h1>" in page.content
    assert page["X-Content-Type-Options"] == "nosniff"
    css = client.get("/hello/app.css", HTTP_HOST="alice.testserver")
    assert css["Content-Type"].startswith("text/css")
    assert b"body{}" in css.content


def test_a_former_slug_redirects_and_does_not_serve_the_file(alice):
    _publish(alice)
    services.set_project(alice, "hello", slug="notes", title="Notes")
    client = Client()
    bare = client.get("/hello", HTTP_HOST="alice.testserver")
    assert bare.status_code == 302
    assert bare["Location"] == "/notes/"
    assert b"<h1>Hi</h1>" not in bare.content
    slashed = client.get("/hello/", HTTP_HOST="alice.testserver")
    assert slashed.status_code == 302
    assert slashed["Location"] == "/notes/"
    css = client.get("/hello/app.css", HTTP_HOST="alice.testserver")
    assert css.status_code == 302
    assert css["Location"] == "/notes/app.css"
    page = client.get(slashed["Location"], HTTP_HOST="alice.testserver")
    assert page.status_code == 200
    assert b"<h1>Hi</h1>" in page.content
    assert Client().get("/hello/").status_code == 404


def test_a_former_private_slug_redirects_without_the_file(alice):
    _publish(alice, visibility="private")
    services.set_project(alice, "hello", slug="notes")
    response = Client().get("/hello/", HTTP_HOST="alice.testserver")
    assert response.status_code == 302
    assert response["Location"] == "/notes/"
    assert b"<h1>Hi</h1>" not in response.content


def test_html_links_to_the_report_form_and_a_suspended_owner_is_not_served(alice):
    _publish(alice)
    services.set_project(alice, "hello", slug="notes")
    client = Client()
    page = client.get("/notes/", HTTP_HOST="alice.testserver")
    assert b"<h1>Hi</h1>" in page.content
    assert b"Report this page" in page.content
    assert b"http://testserver/_report?url=" in page.content
    css = client.get("/notes/app.css", HTTP_HOST="alice.testserver")
    assert b"body{}" in css.content
    assert b"Report this page" not in css.content
    alice.is_active = False
    alice.save(update_fields=["is_active"])
    gone = client.get("/notes/", HTTP_HOST="alice.testserver")
    former = client.get("/hello/", HTTP_HOST="alice.testserver")
    assert gone.status_code == 404
    assert former.status_code == 404
    assert b"<h1>Hi</h1>" not in gone.content
    assert b"<h1>Hi</h1>" not in former.content
    assert client.get("/", HTTP_HOST="alice.testserver").status_code == 404


def test_parent_host_does_not_serve_project_files(alice):
    _publish(alice)
    assert Client().get("/hello/").status_code == 404


def test_private_page_ignores_the_parent_session(alice):
    _publish(alice, visibility="private")
    client = Client()
    client.force_login(alice)
    response = client.get("/hello/", HTTP_HOST="alice.testserver")
    assert response.status_code == 302
    assert response["Location"].startswith("http://testserver/auth/view/")
    assert VIEWER_COOKIE not in response.cookies


def test_owner_can_enter_through_the_parent_and_gets_a_path_scoped_cookie(alice):
    _publish(alice, visibility="private")
    client = Client()
    client.force_login(alice)
    gate = client.get("/hello/", HTTP_HOST="alice.testserver")
    handed = client.get(gate["Location"])
    assert handed.status_code == 302
    assert "alice.testserver/_auth/accept" in handed["Location"]
    accepted = client.get(handed["Location"], HTTP_HOST="alice.testserver")
    cookie = accepted.cookies[VIEWER_COOKIE]
    assert cookie["domain"] == ""
    assert cookie["path"] == "/hello/"
    assert cookie["httponly"]
    page = client.get("/hello/", HTTP_HOST="alice.testserver")
    assert page.status_code == 200
    assert b"<h1>Hi</h1>" in page.content
    assert "no-store" in page["Cache-Control"]


def test_a_listed_person_can_view_and_a_stranger_cannot(alice, avery):
    _publish(alice, visibility="private")
    services.add_grant(alice, "hello", "avery@example.com")
    stranger = User.objects.create_user("sam", email="sam@example.com", handle="sam")

    def view_as(user):
        client = Client()
        client.force_login(user)
        gate = client.get("/hello/", HTTP_HOST="alice.testserver")
        if gate.status_code == 404:
            return gate
        handed = client.get(gate["Location"])
        if handed.status_code != 302:
            return handed
        client.get(handed["Location"], HTTP_HOST="alice.testserver")
        return client.get("/hello/", HTTP_HOST="alice.testserver")

    assert view_as(avery).status_code == 200
    assert view_as(stranger).status_code == 404


def test_session_cookie_is_not_scoped_to_the_parent_domain(settings):
    assert settings.SESSION_COOKIE_DOMAIN is None
    assert settings.CSRF_COOKIE_DOMAIN is None
