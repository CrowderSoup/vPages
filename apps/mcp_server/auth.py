"""OAuth access tokens issued by this app, checked locally."""

from __future__ import annotations

import hashlib

from django.conf import settings
from django.db import close_old_connections
from mcp.server.auth.provider import AccessToken
from oauth2_provider.models import get_access_token_model

from observability import profiling

from .threads import to_async

SCOPE = "vpages"


class DjangoTokenVerifier:
    async def verify_token(self, token: str) -> AccessToken | None:
        return await to_async(_verify)(token)


def _verify(token: str) -> AccessToken | None:
    close_old_connections()
    try:
        # Part of every MCP request, before any tool (observability/profiling.py).
        with profiling.endpoint("POST /mcp"), profiling.wall_clock("POST /mcp"):
            return _lookup(token)
    finally:
        close_old_connections()


def _lookup(token: str) -> AccessToken | None:
    model = get_access_token_model()
    checksum = hashlib.sha256(token.encode()).hexdigest()
    found = model.objects.select_related("user", "application").filter(token_checksum=checksum).first()
    if found is None or found.user is None or not found.user.is_active:
        return None
    if not found.is_valid([SCOPE]):
        return None
    if not found.allows_audience(settings.MCP_RESOURCE_URL):
        return None
    return AccessToken(
        token=token,
        client_id=found.application.client_id if found.application else "",
        scopes=found.scope.split(),
        expires_at=int(found.expires.timestamp()) if found.expires else None,
        subject=str(found.user.pk),
    )
