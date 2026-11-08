"""Who may enter through Google. Pocket ID is decided in Pocket ID."""

from __future__ import annotations

from allauth.socialaccount.models import SocialLogin

from apps.pages.names import handle_for_new_user
from apps.users.models import User
from apps.waitlist.services import accounts_for_email, invited_entry

NOT_INVITED = "That Google account isn't invited. Hold your name and you'll be invited in."
UNVERIFIED = "Google did not confirm that email address."
LOCKED = "This account is locked."
AMBIGUOUS = "That email can't be used to sign in."
WAITLIST = "/#waitlist"


class Refusal(Exception):
    def __init__(self, message: str, location: str):
        self.message = message
        self.location = location


def _verified(value) -> bool:
    if value is True:
        return True
    return isinstance(value, str) and value.strip().lower() == "true"


def google_identity(sociallogin: SocialLogin) -> tuple[str, bool]:
    """The mailbox Google asserts, and whether Google says it is verified.

    A verified address from the provider wins, unless the raw flag for that same
    mailbox contradicts it. Only real True and the string "true" count. The
    string "false" does not, because bool("false") is true in Python.
    """
    data = sociallogin.account.extra_data or {}
    flag = data.get("email_verified")
    if flag is None:
        flag = data.get("verified_email")
    for item in sociallogin.email_addresses:
        address = (item.email or "").strip().lower()
        if not address or not item.verified:
            continue
        raw = (data.get("email") or "").strip().lower()
        if flag is not None and raw in ("", address) and not _verified(flag):
            return address, False
        return address, True
    email = (data.get("email") or "").strip().lower()
    return email, bool(email) and _verified(flag)


def refusal_for(sociallogin: SocialLogin) -> Refusal | None:
    """Why this Google sign-in cannot continue, or None when it can."""
    email, verified = google_identity(sociallogin)
    if sociallogin.is_existing:
        user = sociallogin.user
        if user is None or not user.is_active:
            return Refusal(LOCKED, "/")
        return None
    if not email or not verified:
        return Refusal(UNVERIFIED if email else NOT_INVITED, WAITLIST)
    users = accounts_for_email(email)
    if len(users) > 1:
        return Refusal(AMBIGUOUS, WAITLIST)
    if len(users) == 1 and not users[0].is_active:
        return Refusal(LOCKED, "/")
    if invited_entry(email) is None:
        return Refusal(NOT_INVITED, WAITLIST)
    return None


def prepare_google(request, sociallogin: SocialLogin) -> None:
    """Connect an invited existing account, or leave a new one ready to be saved.

    A linked Google account that is still active signs in as itself. Anything else
    needs a confirmed invite for that exact verified mailbox.
    """
    refused = refusal_for(sociallogin)
    if refused is not None:
        raise refused
    email, _verified = google_identity(sociallogin)
    users = accounts_for_email(email)
    if sociallogin.is_existing:
        return
    entry = invited_entry(email)
    if len(users) == 1:
        sociallogin.user = users[0]
        sociallogin.save(request, connect=True)
        return
    if entry is None:
        raise Refusal(NOT_INVITED, WAITLIST)
    user = sociallogin.user or User()
    sociallogin.user = user
    user.email = entry.email
    user.handle = handle_for_new_user(
        {"preferred_username": entry.preferred_username, "email": entry.email},
        sociallogin.account.uid or email,
    )
    user.username = user.handle
