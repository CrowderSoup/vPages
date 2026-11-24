"""Headers on pages we render, and parent routes on a user host."""

import pytest
from django.test import Client

from apps.pages import services
from apps.users.models import User
from apps.web.headers import PROFILE_CSP


@pytest.fixture
def alice(db):
    return User.objects.create_user("alice", email="alice@example.com", handle="alice")


def test_parent_pages_lock_scripts_to_this_host():
    page = Client().get("/")
    policy = page["Content-Security-Policy"]
    assert "default-src 'self'" in policy
    assert "frame-ancestors 'none'" in policy
    assert "object-src 'none'" in policy
    assert "form-action 'self' https://id.example.test;" in policy
    assert page["Permissions-Policy"].startswith("camera=()")
    assert page["Cross-Origin-Opener-Policy"] == "same-origin"
    assert page["X-Content-Type-Options"] == "nosniff"


def test_oauth_consent_adds_validated_client_redirect_to_form_action(alice):
    client = Client()
    client.force_login(alice)
    https_page = client.get("/o/authorize/", {"redirect_uri": "https://chatgpt.com/connector_platform_oauth_redirect"})
    assert "form-action 'self' https://id.example.test https://chatgpt.com;" in https_page["Content-Security-Policy"]

    desktop_page = client.get("/o/authorize/", {"redirect_uri": "cursor://anysphere.cursor-mcp/oauth/callback"})
    assert "form-action 'self' https://id.example.test cursor:;" in desktop_page["Content-Security-Policy"]

    loopback_page = client.get("/o/authorize/", {"redirect_uri": "http://127.0.0.1:9999/oauth/callback"})
    assert "form-action 'self' https://id.example.test http://127.0.0.1:9999;" in loopback_page["Content-Security-Policy"]

    bad_page = client.get("/o/authorize/", {"redirect_uri": "http://evil.example/callback"})
    assert "evil.example" not in bad_page["Content-Security-Policy"]


def test_profile_policy_is_stricter_than_a_published_page(alice):
    services.publish(alice, "hello", [{"path": "index.html", "text": "<h1>Hi</h1>"}], "public")
    profile = Client().get("/", HTTP_HOST="alice.testserver")
    assert profile.status_code == 200
    assert profile["Content-Security-Policy"] == PROFILE_CSP
    assert profile["Cross-Origin-Opener-Policy"] == "same-origin"
    assert "Host" in profile["Vary"]

    page = Client().get("/hello/", HTTP_HOST="alice.testserver")
    policy = page["Content-Security-Policy"]
    assert "base-uri 'none'" in policy
    assert "frame-ancestors 'none'" in policy
    assert "default-src" not in policy
    assert page["Vary"] == "Host"


def test_private_files_are_not_stored_or_framed_from_another_site(alice):
    services.publish(alice, "hello", [{"path": "index.html", "text": "<h1>Hi</h1>"}], "private")
    client = Client()
    client.force_login(alice)
    gate = client.get("/hello/", HTTP_HOST="alice.testserver")
    handed = client.get(gate["Location"])
    accepted = client.get(handed["Location"], HTTP_HOST="alice.testserver")
    assert accepted.status_code == 302
    page = client.get("/hello/", HTTP_HOST="alice.testserver")
    assert page.status_code == 200
    assert page["Referrer-Policy"] == "no-referrer"
    assert page["Cross-Origin-Resource-Policy"] == "same-origin"
    assert "no-store" in page["Cache-Control"]


def test_parent_routes_do_not_run_on_a_user_host(alice):
    client = Client()
    for path in ("/login/", "/logout/", "/accounts/login/", "/o/authorize/", "/admin/", "/_profile", "/waitlist/"):
        assert client.get(path, HTTP_HOST="alice.testserver").status_code == 404
    assert client.get("/login/").status_code == 200
    assert client.get("/_auth/accept", HTTP_HOST="alice.testserver").status_code == 404
