from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path, re_path
from django.views.generic import RedirectView
from oauth2_provider.urls import metadata_urlpatterns as oauth2_metadata_urlpatterns

from apps.web import views as web


def healthz(request):
    return HttpResponse("ok", content_type="text/plain")


urlpatterns = [
    path("healthz", healthz),
    path("", include("apps.accounts.urls")),
    path("accounts/login/", RedirectView.as_view(url="/login/", query_string=True)),
    path("accounts/", include("allauth.urls")),
    path("", include("apps.web.urls")),
    path("", include((oauth2_metadata_urlpatterns, "oauth2_provider"), namespace="oauth2_metadata")),
    path("o/", include("oauth2_provider.urls", namespace="oauth2_provider")),
    path("admin/", admin.site.urls),
    # User subdomains serve published files from whatever path is left.
    # Parent-host requests that miss the routes above 404 in the view.
    re_path(r"^(?P<path>.*)$", web.serve, name="serve"),
]
