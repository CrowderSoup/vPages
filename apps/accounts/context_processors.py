from django.conf import settings

from apps.accounts.operators import is_operator


def google_configured() -> bool:
    """True when a Google client id and secret are configured."""
    google = settings.SOCIALACCOUNT_PROVIDERS.get("google") or {}
    return bool(google.get("APPS"))


def sign_in(request):
    return {
        "pocket_id_configured": bool(settings.SOCIALACCOUNT_PROVIDERS["openid_connect"]["APPS"]),
        "google_configured": google_configured(),
        "public_url": settings.PUBLIC_URL,
        "vtodo_url": settings.VTODO_URL,
        "vjournal_url": settings.VJOURNAL_URL,
        "is_operator": is_operator(getattr(request, "user", None)),
    }
