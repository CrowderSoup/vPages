from functools import wraps

from django.conf import settings
from django.http import Http404


def split_host(host: str) -> tuple[str, str | None]:
    hostname = (host or "").split(":")[0].lower().rstrip(".")
    parent = settings.PARENT_HOST
    if hostname == parent:
        return "parent", None
    suffix = "." + parent
    if hostname.endswith(suffix):
        label = hostname[: -len(suffix)]
        if label and "." not in label:
            return "user", label
    return "unknown", None


class HostMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        kind, handle = split_host(request.get_host())
        request.vpages_kind = kind
        request.vpages_handle = handle
        return self.get_response(request)


def parent_only(view):
    @wraps(view)
    def wrap(request, *args, **kwargs):
        if getattr(request, "vpages_kind", None) != "parent":
            raise Http404()
        return view(request, *args, **kwargs)

    return wrap


def user_only(view):
    @wraps(view)
    def wrap(request, *args, **kwargs):
        if getattr(request, "vpages_kind", None) != "user":
            raise Http404()
        return view(request, *args, **kwargs)

    return wrap
