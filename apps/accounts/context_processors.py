from django.conf import settings

from apps.accounts.operators import is_operator


def sign_in(request):
    return {
        "pocket_id_configured": bool(settings.SOCIALACCOUNT_PROVIDERS["openid_connect"]["APPS"]),
        "public_url": settings.PUBLIC_URL,
        "is_operator": is_operator(getattr(request, "user", None)),
    }
