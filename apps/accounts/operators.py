"""Who may open the operator pages. Everyone else gets a 404."""

from django.conf import settings


def is_operator(user) -> bool:
    if not getattr(user, "is_authenticated", False):
        return False
    handle = (getattr(user, "handle", "") or "").lower()
    return handle in settings.ADMIN_HANDLES
