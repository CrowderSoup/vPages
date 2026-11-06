"""Pocket ID is the only way in.

People are matched on Pocket ID's `sub`, not on email. The subdomain handle
comes from `preferred_username` on the first sign-in.
"""

from allauth.account.adapter import DefaultAccountAdapter
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter

from apps.accounts.redirects import safe_redirect
from apps.pages.names import handle_for_new_user


class AccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request):
        return False

    def is_safe_url(self, url: str) -> bool:
        return safe_redirect(url)


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    def is_open_for_signup(self, request, sociallogin):
        return True

    def populate_user(self, request, sociallogin, data):
        user = super().populate_user(request, sociallogin, data)
        _apply_profile(user, sociallogin.account.extra_data, sociallogin.account.uid, new=True)
        return user

    def pre_social_login(self, request, sociallogin):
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
