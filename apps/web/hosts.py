from functools import wraps

from django.conf import settings
from django.http import Http404, HttpResponseNotFound

# These routes belong to the parent host. On a user host they would share an
# origin with that person's published pages, and a project slug cannot use them
# anyway because the same paths are registered first.
_USER_HOST_BLOCKED = (
    "/admin",
    "/accounts",
    "/login",
    "/logout",
    "/o",
    "/_profile",
    "/_admin",
    "/_stats",
    "/_upload",
    "/_download",
    "/auth",
    "/projects",
    "/waitlist",
)


def _blocked_on_user_host(path: str) -> bool:
    return any(path == prefix or path.startswith(prefix + "/") for prefix in _USER_HOST_BLOCKED)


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
        if kind == "user" and _blocked_on_user_host(request.path):
            return HttpResponseNotFound()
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
