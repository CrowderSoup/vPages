"""Pocket ID and invited Google sign-ins.

Pocket ID people are matched on `sub`, not on email. The subdomain handle
comes from `preferred_username` on the first sign-in. Google is only for an
invited mailbox, and that sign-in uses the username the waitlist is holding.
"""

from django.contrib import messages
from django.http import HttpResponseRedirect

from allauth.account.adapter import DefaultAccountAdapter
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter

from apps.accounts.gate import Refusal, google_identity, prepare_google, refusal_for
from apps.accounts.redirects import safe_redirect
from apps.pages.names import handle_for_new_user
from apps.waitlist.services import accounts_for_email, invited_entry


class AccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request):
        return False

    def is_safe_url(self, url: str) -> bool:
        return safe_redirect(url)

    def respond_user_inactive(self, request, user):
        messages.error(request, "This account is locked.")
        return HttpResponseRedirect("/")


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    def is_open_for_signup(self, request, sociallogin):
        if sociallogin.account.provider != "google":
            return True
        email, verified = google_identity(sociallogin)
        if verified and invited_entry(email) is not None and not accounts_for_email(email):
            return True
        refused = refusal_for(sociallogin)
        if refused is None:
            return False
        messages.error(request, refused.message)
        raise ImmediateHttpResponse(HttpResponseRedirect(refused.location))

    def populate_user(self, request, sociallogin, data):
        user = super().populate_user(request, sociallogin, data)
        if sociallogin.account.provider == "google":
            email, verified = google_identity(sociallogin)
            entry = invited_entry(email) if verified else None
            if entry is not None and not accounts_for_email(email):
                user.email = entry.email
                user.handle = handle_for_new_user(
                    {"preferred_username": entry.preferred_username, "email": entry.email},
                    sociallogin.account.uid or email,
                )
                user.username = user.handle
            return user
        _apply_profile(user, sociallogin.account.extra_data, sociallogin.account.uid, new=True)
        return user

    def pre_social_login(self, request, sociallogin):
        if sociallogin.account.provider == "google":
            try:
                prepare_google(request, sociallogin)
            except Refusal as exc:
                messages.error(request, exc.message)
                raise ImmediateHttpResponse(HttpResponseRedirect(exc.location)) from exc
            return
        if sociallogin.is_existing:
            user = sociallogin.user
            if _apply_profile(user, sociallogin.account.extra_data, sociallogin.account.uid, new=False):
                user.save(update_fields=["email", "first_name", "last_name"])


def _claims(extra_data: dict) -> dict:
    extra = extra_data or {}
    return extra.get("userinfo") or extra


def _apply_profile(user, extra_data, sub: str, *, new: bool) -> bool:
    claims = _claims(extra_data)
    changed = False
    email = (claims.get("email") or "").strip()
    if email and user.email != email:
        user.email = email
        changed = True
    for field, key in (("first_name", "given_name"), ("last_name", "family_name")):
        value = (claims.get(key) or "").strip()[:150]
        if value and getattr(user, field) != value:
            setattr(user, field, value)
            changed = True
    if new:
        handle = handle_for_new_user(claims, sub)
        user.handle = handle
        user.username = handle
    return changed
