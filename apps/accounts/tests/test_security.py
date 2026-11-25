"""OAuth registration, login redirects, refresh overlap, and the staff gate."""

import base64
import hashlib
import json
import secrets
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, get_application_model, set_token_value

from apps.accounts.oauth import redirect_uri_allowed
from apps.accounts.redirects import safe_redirect
from apps.mcp_server.auth import _lookup
from apps.users.models import User

CLAUDE = "https://claude.ai/api/mcp/auth_callback"
LOOPBACK = "http://127.0.0.1:4321/callback"


def _register(payload):
    return Client().post("/o/register/", data=json.dumps(payload), content_type="application/json")


def _public_client(**extra):
    body = {
        "client_name": "MCP Client",
        "redirect_uris": [CLAUDE],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    body.update(extra)
    return body


@pytest.fixture
def alice(db):
    return User.objects.create_user("alice", email="alice@example.com", handle="alice")


def test_redirect_validation_allows_hosted_https_loopback_and_desktop_clients():
    for uri in (
        CLAUDE,
        "https://claude.com/api/mcp/auth_callback",
        "https://www.cursor.com/agents/mcp/oauth/callback",
        "https://www.cursor.com/bot/mcp/oauth/callback",
        "cursor://anysphere.cursor-mcp/oauth/callback",
        "vscode://mcp/callback",
        "vscode-insiders://mcp/callback",
        "windsurf://oauth/callback",
        "antigravity://oauth/callback",
        "https://grok.com/connectors-oauth-exchange-code/",
        "https://chatgpt.com/connector_platform_oauth_redirect",
        "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-example",
        "https://vscode.dev/redirect",
        LOOPBACK,
        "http://localhost:4312/callback",
        "http://localhost:8787/oauth/callback",
        "http://127.0.0.1:8787/mcp/auth",
        "http://[::1]:4312/callback",
    ):
        assert redirect_uri_allowed(uri), uri


def test_redirect_validation_rejects_unsafe_uris():
    for uri in (
        "http://evil.example/callback",
        "http://grok.com/connectors-oauth-exchange-code/",
        "http://localhost.evil.com/callback",
        "http://user:pass@127.0.0.1/callback",
        "https://user:pass@claude.ai/api/mcp/auth_callback",
        "https://claude.ai/api/mcp/auth_callback#frag",
        "http://127.0.0.1:4321/callback#frag",
        "https://intranet/callback",
        "javascript:alert(1)",
        "data:text/html,hi",
        "file:///etc/passwd",
        "evilscheme://app/callback",
        "http://127.0.0.1:4321/callback\n",
        "https://claude.ai/api/mcp/auth_callback ",
    ):
        assert not redirect_uri_allowed(uri), uri


def test_registration_rejects_unsafe_redirect(db):
    before = get_application_model().objects.count()
    for bad in ("http://evil.example/callback", "javascript:alert(1)", "evilscheme://foo/bar"):
        response = _register(_public_client(redirect_uris=[bad]))
        assert response.status_code == 400
        assert response.json()["error"] == "invalid_client_metadata"
    assert get_application_model().objects.count() == before


@pytest.mark.parametrize(
    "redirect_uris",
    [
        [CLAUDE],
        [LOOPBACK],
        ["http://localhost:4312/callback"],
        ["http://localhost:9999/oauth/callback"],
        ["http://[::1]:4312/callback"],
        ["https://www.cursor.com/agents/mcp/oauth/callback", "https://www.cursor.com/bot/mcp/oauth/callback"],
        ["cursor://anysphere.cursor-mcp/oauth/callback"],
        ["vscode://mcp/callback"],
        ["https://grok.com/connectors-oauth-exchange-code/"],
        ["https://chatgpt.com/connector_platform_oauth_redirect"],
    ],
)
def test_registration_accepts_general_mcp_clients(db, redirect_uris):
    response = _register(_public_client(redirect_uris=redirect_uris))
    assert response.status_code == 201, response.content
    assert response.json()["redirect_uris"] == redirect_uris


def test_registration_rejects_other_grants_and_implicit(db):
    grants = _register(_public_client(grant_types=["client_credentials"]))
    assert grants.status_code == 400
    implicit = _register(_public_client(response_types=["token"]))
    assert implicit.status_code == 400
    assert get_application_model().objects.count() == 0


def test_a_hand_built_client_cannot_use_an_unsafe_redirect(alice):
    Application = get_application_model()
    app = Application.objects.create(
        name="bad",
        user=alice,
        client_type=Application.CLIENT_PUBLIC,
        authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
        redirect_uris="http://evil.example/callback",
        skip_authorization=True,
    )
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    params = {
        "response_type": "code",
        "client_id": app.client_id,
        "redirect_uri": "http://evil.example/callback",
        "scope": "vpages",
        "state": "st",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    client = Client()
    client.force_login(alice)
    started = client.get("/o/authorize/", params)
    approved = client.post("/o/authorize/", {**params, "allow": "Authorize"})
    for response in (started, approved):
        assert "evil.example" not in response.get("Location", "")


def test_refresh_token_does_not_rotate_and_overlaps_access_tokens(alice):
    browser = Client()
    reg = _register(_public_client(redirect_uris=[CLAUDE]))
    assert reg.status_code == 201
    client_id = reg.json()["client_id"]

    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": CLAUDE,
        "scope": "vpages",
        "state": "st-1",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": "http://testserver/mcp",
    }
    browser.force_login(alice)
    approved = browser.post("/o/authorize/", {**params, "allow": "Authorize"})
    assert approved.status_code == 302
    code = parse_qs(urlparse(approved["Location"]).query)["code"][0]

    first = Client().post(
        "/o/token/",
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": CLAUDE,
            "client_id": client_id,
            "code_verifier": verifier,
            "resource": "http://testserver/mcp",
        },
    ).json()
    refresh = first["refresh_token"]
    access_1 = first["access_token"]

    second = Client().post(
        "/o/token/",
        {"grant_type": "refresh_token", "refresh_token": refresh, "client_id": client_id},
    ).json()
    assert second["refresh_token"] == refresh
    access_2 = second["access_token"]
    assert access_2 != access_1
    # Both the newly minted access token and the freshly replaced one remain valid during OVERLAP.
    assert _lookup(access_1) is not None
    assert _lookup(access_2) is not None


def test_access_token_rejects_other_audience_and_accepts_this_server(alice, settings):
    Application = get_application_model()
    app = Application.objects.create(
        name="claude",
        user=alice,
        client_type=Application.CLIENT_PUBLIC,
        authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
        redirect_uris=CLAUDE,
    )
    AccessToken = get_access_token_model()

    def issue(raw, resource):
        token = AccessToken(
            user=alice,
            application=app,
            scope="vpages",
            expires=timezone.now() + timedelta(hours=1),
            resource=resource,
        )
        set_token_value(token, raw)
        token.save()

    issue("empty-audience", [])
    issue("other-audience", ["https://evil.example/mcp"])
    issue("this-server", [settings.MCP_RESOURCE_URL])
    assert _lookup("other-audience") is None
    assert _lookup("empty-audience") is not None
    found = _lookup("this-server")
    assert found is not None
    assert found.subject == str(alice.pk)


def test_discovery_advertises_the_code_grant_only(db):
    response = Client().get("/.well-known/oauth-authorization-server")
    assert response.status_code == 200
    data = response.json()
    assert data["response_types_supported"] == ["code"]
    assert "authorization_code" in data["grant_types_supported"]
    assert "refresh_token" in data["grant_types_supported"]
    assert "implicit" not in data["grant_types_supported"]
    assert "password" not in data["grant_types_supported"]
    assert "client_credentials" not in data["grant_types_supported"]
    assert "none" in data["token_endpoint_auth_methods_supported"]


class _Discovery:
    def raise_for_status(self):
        return None

    def json(self):
        return {
            "authorization_endpoint": "https://id.example.test/authorize",
            "token_endpoint": "https://id.example.test/token",
            "userinfo_endpoint": "https://id.example.test/userinfo",
            "jwks_uri": "https://id.example.test/jwks",
            "issuer": "https://id.example.test",
        }


def test_login_post_redirects_to_pocket_id(db, monkeypatch):
    def fake_get(self, url, *args, **kwargs):
        assert url == "https://id.example.test/.well-known/openid-configuration"
        return _Discovery()

    monkeypatch.setattr("requests.Session.get", fake_get)
    client = Client()
    landing = client.get("/")
    assert b'method="post"' in landing.content
    started = client.post("/accounts/oidc/pocketid/login/")
    assert started.status_code == 302
    location = started["Location"]
    assert location.startswith("https://id.example.test/authorize?")
    assert "redirect_uri=" in location
    assert "code_challenge=" in location

    page = client.get("/accounts/oidc/pocketid/login/")
    body = page.content.decode()
    assert "web/app.css" in body
    assert "Continue" in body
    assert "Menu:" not in body
    assert "form-action 'self' https://id.example.test" in page["Content-Security-Policy"]


def test_login_next_stays_on_the_parent_host():
    assert safe_redirect("/o/authorize/?redirect_uri=https://claude.ai/api/mcp/auth_callback")
    assert safe_redirect("/_profile")
    assert not safe_redirect("https://alice.testserver/phish")
    assert not safe_redirect("https://evil.example/phish")
    assert not safe_redirect("//evil.example")
    assert not safe_redirect("/\\evil.example")
    assert not safe_redirect("javascript:alert(1)")

    client = Client()
    stolen = client.get("/login/", {"next": "https://alice.testserver/phish"})
    assert stolen.status_code == 200
    assert b"alice.testserver" not in stolen.content
    home = client.get("/login/", {"next": "/_profile"})
    assert b'action="/accounts/oidc/pocketid/login/?next=%2F_profile"' in home.content
    assert b"next=%2F_profile" in home.content


def test_logged_in_people_cannot_mint_oauth_clients_by_hand(alice):
    client = Client()
    client.force_login(alice)
    assert client.get("/o/applications/register/").status_code == 404
    assert client.get("/o/applications/").status_code == 404


def test_django_admin_requires_staff_and_the_operator_handle(db):
    staff = User.objects.create_user("bob", email="bob@example.com", handle="bob", is_staff=True)
    operator = User.objects.create_user(
        "crowdersoup",
        email="aaron@example.com",
        handle="crowdersoup",
        is_staff=True,
    )
    outsider = Client()
    outsider.force_login(staff)
    denied = outsider.get("/admin/", follow=True)
    assert b"not authorized" in denied.content
    assert b"Recent actions" not in denied.content
    allowed = Client()
    allowed.force_login(operator)
    page = allowed.get("/admin/")
    assert page.status_code == 200
    assert b"Recent actions" in page.content
