"""Who may complete an OAuth login, and how refresh tokens behave.

Dynamic registration (RFC 7591) is open so any MCP client — Claude, Claude Code,
Cursor, Grok, ChatGPT, VS Code, Windsurf, Antigravity, local agents — can
register itself with authorization_code + PKCE (S256). Redirect URIs must be
safe: HTTPS with a real host, loopback HTTP (localhost, 127.0.0.1, [::1]) on
any port/path, or an allowed desktop app scheme. Non-loopback HTTP, fragments,
userinfo, and script/data schemes are rejected.

Refresh tokens do not rotate, matching vJournal and vTodo: concurrent agents or
retried refreshes keep working instead of revoking the whole grant. When a
refresh replaces an access token within OVERLAP, the outgoing access token
stays valid briefly so an in-flight request on another worker still succeeds.
"""

from __future__ import annotations

import json
from datetime import timedelta
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth.hashers import get_hasher, identify_hasher, make_password
from django.http import JsonResponse
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, get_refresh_token_model
from oauth2_provider.oauth2_validators import OAuth2Validator
from oauth2_provider.settings import oauth2_settings
from oauth2_provider.views.dynamic_client_registration import (
    DynamicClientRegistrationManagementView,
    DynamicClientRegistrationView,
)

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
ALLOWED_GRANTS = frozenset({"authorization_code", "refresh_token"})
CUSTOM_APP_SCHEMES = frozenset(
    {
        "cursor",
        "vscode",
        "vscode-insiders",
        "windsurf",
        "claude",
        "antigravity",
        "zed",
        "raycast",
    }
)
OVERLAP = timedelta(seconds=120)


def _allowed_custom_schemes() -> frozenset[str]:
    configured = getattr(settings, "OAUTH2_PROVIDER", {}).get("ALLOWED_REDIRECT_URI_SCHEMES")
    if not configured:
        return CUSTOM_APP_SCHEMES
    return frozenset(s.lower() for s in configured if s.lower() not in {"http", "https"})


def redirect_uri_allowed(uri: str) -> bool:
    if not isinstance(uri, str) or not uri or any(ord(ch) < 32 or ch in " \t\r\n\\" for ch in uri):
        return False
    if "#" in uri:
        return False
    try:
        parts = urlsplit(uri)
        port = parts.port
    except ValueError:
        return False
    scheme = (parts.scheme or "").lower()
    if parts.username or parts.password or parts.fragment:
        return False
    if scheme == "https":
        host = parts.hostname or ""
        if not host or "." not in host and host not in LOOPBACK_HOSTS:
            return False
        return port is None or 1 <= port <= 65535
    if scheme == "http":
        if parts.hostname not in LOOPBACK_HOSTS:
            return False
        return port is None or 1 <= port <= 65535
    if scheme in _allowed_custom_schemes():
        # Desktop app callbacks like cursor://anysphere.cursor-mcp/oauth/callback
        # or authority-less RFC 8252 schemes like app:/callback.
        return bool(parts.netloc or (parts.path.startswith("/") and not parts.path.startswith("//")))
    return False


class FastClientSecrets:
    """Re-hashes a client secret stored with an older, slower hasher
    (apps/accounts/hashers.py) once its client has signed in with it: the only
    time we have the secret itself. A validator handles one request."""

    _proven_secret = None

    def _check_secret(self, provided_secret, stored_secret):
        ok = super()._check_secret(provided_secret, stored_secret)
        if ok:
            self._proven_secret = provided_secret
        return ok

    def authenticate_client(self, request, *args, **kwargs):
        self._proven_secret = None
        ok = super().authenticate_client(request, *args, **kwargs)
        if ok and self._proven_secret is not None:
            rehash_client_secret(request.client, self._proven_secret)
        return ok


def rehash_client_secret(client, secret):
    stored = client.client_secret
    try:
        current = identify_hasher(stored)
    except ValueError:
        return  # Kept in plain text (hash_client_secret=False).
    wanted = get_hasher(oauth2_settings.CLIENT_SECRET_HASHER)
    if current.algorithm == wanted.algorithm and not current.must_update(stored):
        return
    rehashed = make_password(secret, hasher=wanted)
    # Only if no one changed it meanwhile; update() skips the field's hashing.
    type(client).objects.filter(pk=client.pk, client_secret=stored).update(client_secret=rehashed)
    client.client_secret = rehashed


class VPagesOAuthValidator(FastClientSecrets, OAuth2Validator):
    def validate_redirect_uri(self, client_id, redirect_uri, request, *args, **kwargs):
        if not redirect_uri_allowed(redirect_uri):
            return False
        return super().validate_redirect_uri(client_id, redirect_uri, request, *args, **kwargs)

    def _save_bearer_token(self, token, request, *args, **kwargs):
        outgoing = self._outgoing_access_token(request)
        super()._save_bearer_token(token, request, *args, **kwargs)
        if outgoing is not None:
            outgoing.save()

    def _outgoing_access_token(self, request):
        """Keep a freshly replaced access token valid for OVERLAP across concurrent refreshes."""
        if request.grant_type != "refresh_token" or self.rotate_refresh_token(request):
            return None
        RefreshToken = get_refresh_token_model()
        refresh = getattr(request, "refresh_token_instance", None)
        if not isinstance(refresh, RefreshToken) or refresh.access_token_id is None:
            return None
        AccessToken = get_access_token_model()
        current = AccessToken.objects.select_for_update().filter(pk=refresh.access_token_id).first()
        now = timezone.now()
        if current is None or current.is_expired() or current.updated < now - OVERLAP:
            return None
        return AccessToken(
            user_id=current.user_id,
            application_id=current.application_id,
            scope=current.scope,
            resource=current.resource,
            expires=min(current.expires, now + OVERLAP),
            token=current.token,
            token_checksum=current.token_checksum,
        )


def _registration_block(body: bytes) -> JsonResponse | None:
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    grants = data.get("grant_types", ["authorization_code"])
    if not isinstance(grants, list) or any(grant not in ALLOWED_GRANTS for grant in grants):
        return _reject("Only the authorization code grant is allowed.")
    if "authorization_code" not in grants:
        return _reject("Only the authorization code grant is allowed.")
    responses = data.get("response_types", ["code"])
    if not isinstance(responses, list) or not responses or any(item != "code" for item in responses):
        return _reject("Only the authorization code response is allowed.")
    uris = data.get("redirect_uris", [])
    if not isinstance(uris, list) or not uris:
        return _reject("A redirect URI is required.")
    if any(not isinstance(uri, str) or not redirect_uri_allowed(uri) for uri in uris):
        return _reject("That redirect URI is not allowed.")
    return None


def _reject(description: str) -> JsonResponse:
    return JsonResponse(
        {"error": "invalid_client_metadata", "error_description": description},
        status=400,
    )


class RestrictedClientRegistrationView(DynamicClientRegistrationView):
    def post(self, request, *args, **kwargs):
        blocked = _registration_block(request.body)
        if blocked is not None:
            return blocked
        return super().post(request, *args, **kwargs)


class RestrictedClientRegistrationManagementView(DynamicClientRegistrationManagementView):
    def put(self, request, client_id, *args, **kwargs):
        blocked = _registration_block(request.body)
        if blocked is not None:
            return blocked
        return super().put(request, client_id, *args, **kwargs)
