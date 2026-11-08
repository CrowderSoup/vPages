from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import logout as auth_logout
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.accounts.redirects import safe_redirect
from apps.web.hosts import parent_only


@parent_only
def login(request):
    if request.user.is_authenticated:
        return redirect(settings.LOGIN_REDIRECT_URL)
    next_url = request.GET.get("next", "")
    if not safe_redirect(next_url):
        next_url = ""
    start = reverse("openid_connect_login", kwargs={"provider_id": settings.POCKET_ID_PROVIDER_ID})
    google_start = reverse("google_login")
    if next_url:
        query = urlencode({"next": next_url})
        start = f"{start}?{query}"
        google_start = f"{google_start}?{query}"
    return render(
        request,
        "accounts/login.html",
        {"start_url": start, "google_start_url": google_start, "next": next_url},
    )


@parent_only
@require_POST
def logout(request):
    auth_logout(request)
    return redirect(settings.LOGOUT_REDIRECT_URL)
