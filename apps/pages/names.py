"""DNS labels for subdomains and project slugs, and mailbox-provider inference."""

from __future__ import annotations

import hashlib
import re

from django.contrib.auth import get_user_model

# A single DNS label. Project slugs use the same shape so URLs stay boring.
LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")

# Names that would collide with the apex, with mail, or with this app's own routes.
RESERVED = frozenset(
    {
        "www",
        "api",
        "mail",
        "ftp",
        "localhost",
        "ns",
        "ns1",
        "ns2",
        "dns",
        "cdn",
        "static",
        "assets",
        "app",
        "dashboard",
        "login",
        "logout",
        "auth",
        "oauth",
        "mcp",
        "admin",
        "status",
        "health",
        "healthz",
        "vpages",
        "root",
        "null",
        "test",
        "staging",
        "dev",
        "prod",
        "smtp",
        "imap",
        "pop",
        "autoconfig",
        "autodiscover",
        "webmail",
        "email",
        "noreply",
        "bounce",
        "waitlist",
        "accounts",
        "o",
        "projects",
    }
)

# Mailbox host → the sign-in provider a waitlist row is evidence for.
# A custom domain stays "other": the host does not name an identity provider.
PROVIDERS = {
    "gmail.com": "google",
    "googlemail.com": "google",
    "outlook.com": "microsoft",
    "hotmail.com": "microsoft",
    "live.com": "microsoft",
    "msn.com": "microsoft",
    "icloud.com": "apple",
    "me.com": "apple",
    "mac.com": "apple",
}


def is_label(value: str) -> bool:
    return bool(LABEL.fullmatch(value or ""))


def normalize_label(raw: str) -> str:
    return (raw or "").strip().lower()


def provider_for_email(email: str) -> str:
    host = email.rsplit("@", 1)[-1].strip().lower()
    return PROVIDERS.get(host, "other")


def handle_for_new_user(claims: dict, sub: str) -> str:
    """Pick a free subdomain for a first Pocket ID sign-in.

    preferred_username wins. If it is missing, reserved, already a person's
    handle, or held by someone else's confirmed waitlist row, derive a
    stable label from the Pocket ID `sub` so two people never share an origin.
    The person who confirmed that username still receives it.
    """
    from apps.waitlist.models import username_held_by_someone_else

    User = get_user_model()
    email = (claims.get("email") or "").strip().lower()
    raw = (claims.get("preferred_username") or "").strip()
    if not raw and email:
        raw = email.split("@", 1)[0]
    label = normalize_label(raw)

    def free(candidate: str) -> bool:
        return (
            is_label(candidate)
            and candidate not in RESERVED
            and not User.objects.filter(handle=candidate).exists()
            and not username_held_by_someone_else(candidate, email)
        )

    if free(label):
        return label
    digest = hashlib.sha256((sub or label or "user").encode()).hexdigest()[:6]
    base = label if is_label(label) and label not in RESERVED else "user"
    base = base[:56].rstrip("-") or "user"
    candidate = f"{base}-{digest}"
    if free(candidate):
        return candidate
    extra = hashlib.sha256(f"{sub}:{candidate}".encode()).hexdigest()[:4]
    return f"{base[:51].rstrip('-')}-{digest}-{extra}"
