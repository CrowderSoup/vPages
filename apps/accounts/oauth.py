"""Who may complete an OAuth login.

Dynamic registration is on so Claude can sign itself up. Without a redirect
allowlist, anyone could register a client and send the approval code to
their own site. Hosted Claude uses one callback. Claude Code uses a
loopback port that changes every launch.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

from django.http import JsonResponse
from oauth2_provider.oauth2_validators import OAuth2Validator
from oauth2_provider.views.dynamic_client_registration import (
    DynamicClientRegistrationManagementView,
    DynamicClientRegistrationView,
)

# claude.com is the address Anthropic said the hosted callback may move to.
HOSTED_REDIRECTS = frozenset(
    {
        "https://claude.ai/api/mcp/auth_callback",
        "https://claude.com/api/mcp/auth_callback",
    }
)
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
ALLOWED_GRANTS = frozenset({"authorization_code", "refresh_token"})


def redirect_uri_allowed(uri: str) -> bool:
    if not isinstance(uri, str) or not uri or any(ord(ch) < 32 or ch in " \\" for ch in uri):
        return False
    if uri in HOSTED_REDIRECTS:
        return True
    try:
        parts = urlsplit(uri)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "http" or parts.username or parts.password or parts.query or parts.fragment:
        return False
    if parts.hostname not in LOOPBACK_HOSTS or parts.path != "/callback":
        return False
    return port is None or 1 <= port <= 65535


class VPagesOAuthValidator(OAuth2Validator):
    def validate_redirect_uri(self, client_id, redirect_uri, request, *args, **kwargs):
        if not redirect_uri_allowed(redirect_uri):
            return False
        return super().validate_redirect_uri(client_id, redirect_uri, request, *args, **kwargs)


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
