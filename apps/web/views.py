from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from oauth2_provider.models import AccessToken, RefreshToken
from django.contrib.auth.decorators import login_required
from django.core.exceptions import RequestDataTooBig, ValidationError
from django.core.handlers.asgi import ASGIRequest
from django.db import connections
from django.db.models import Prefetch
from django.http import Http404, HttpResponse, HttpResponseNotModified, JsonResponse, StreamingHttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from apps.pages import previews, services
from apps.pages.access import (
    accept_url,
    can_view,
    make_handoff,
    parent_view_url,
    read_handoff,
    read_viewer_cookie,
    safe_next,
    set_viewer_cookie,
)
from apps.pages.models import Project, ProjectFile
from apps.pages.names import is_label
from apps.accounts.operators import is_operator
from apps.accounts.redirects import safe_redirect
from apps.pages.storage import get_store
from apps.stats import charts as stats_charts
from apps.stats import counting as stats
from apps.stats import queries as stats_queries
from apps.users.models import User
from apps.users.profile import (
    PICTURE_MAX_BYTES,
    active_profile_project,
    picture_version,
    profile_payload,
    profile_url,
    public_projects,
    share_text,
    update_profile,
)
from apps.waitlist import services as waitlist
from apps.waitlist.models import WaitlistEntry
from apps.web.hosts import parent_only, user_only


@require_safe
def home(request):
    if request.vpages_kind == "user":
        return profile(request)
    if request.vpages_kind != "parent":
        raise Http404()
    if request.user.is_authenticated:
        return _dashboard(request)
    return render(request, "web/landing.html")


def _preview_url(project: Project) -> str:
    if not project.preview_key:
        return ""
    base = reverse("project-preview", args=[project.slug])
    version = project.preview_version
    return f"{base}?v={version}" if version else base


def _dashboard(request):
    projects = []
    month = stats_queries.parse_range("30d")
    stats_queries.catch_up(month.today)
    numbers = {row["project"].id: row for row in stats_queries.projects(request.user, month)}
    public_count = 0
    private_count = 0
    total_views_30d = 0
    total_visits_30d = 0
    for project in (
        Project.objects.filter(owner=request.user)
        .prefetch_related("files", "grants", "aliases")
        .order_by("-updated_at", "slug")
    ):
        found = numbers.get(project.id)
        if project.visibility == Project.PRIVATE:
            private_count += 1
        else:
            public_count += 1
        views_count = found["views"] if found else 0
        visits_count = found["visits"] if found else 0
        total_views_30d += views_count
        total_visits_30d += visits_count
        files = list(project.files.all())
        is_profile = services.is_profile_project(project, request.user)
        projects.append(
            {
                "project": project,
                "is_profile": is_profile,
                "url": profile_url(request.user.handle) if is_profile else services.project_url(request.user.handle, project.slug),
                "detail_url": reverse("project-detail", args=[project.slug]),
                "preview_url": _preview_url(project),
                "preview_pending": bool(project.preview_due_at),
                "bytes": sum(f.size for f in files),
                "file_count": len(files),
                "allowlist": [g.email for g in project.grants.all()],
                "stats": found,
                "views": views_count,
                "spark": stats_charts.spark(found["daily"]) if found and found["views"] else None,
            }
        )
    shared_projects = services.list_shared_projects(request.user)
    return render(
        request,
        "web/dashboard.html",
        {
            "projects": projects,
            "shared_projects": shared_projects,
            "summary": {
                "total": len(projects),
                "public": public_count,
                "private": private_count,
                "views_30d": total_views_30d,
                "visits_30d": total_visits_30d,
                "shared_count": len(shared_projects),
            },
            "profile_url": profile_url(request.user.handle),
            "picture_version": picture_version(request.user),
            "mcp_url": settings.MCP_RESOURCE_URL,
            "mcp_connected": RefreshToken.objects.filter(
                user=request.user, revoked__isnull=True
            ).exists(),
        },
    )


DETAIL_TABS = ("overview", "access", "files", "settings")


@parent_only
@login_required
@require_safe
def project_detail(request, slug):
    try:
        project = services.get_owned(request.user, slug)
    except ValidationError:
        raise Http404() from None
    tab = request.GET.get("tab", "overview")
    if tab not in DETAIL_TABS:
        tab = "overview"
    if project.slug != slug:
        dest = reverse("project-detail", args=[project.slug])
        return redirect(f"{dest}?tab={tab}" if tab != "overview" else dest)

    month = stats_queries.parse_range("30d")
    stats_queries.catch_up(month.today)
    numbers = {row["project"].id: row for row in stats_queries.projects(request.user, month)}
    found = numbers.get(project.id)
    files = sorted(project.files.all(), key=lambda item: item.path)
    allowlist = sorted(g.email for g in project.grants.all())
    aliases = sorted(a.slug for a in project.aliases.all())
    temp_view_link = request.session.pop(f"temp_view_link:{project.id}", None)
    is_profile = services.is_profile_project(project, request.user)
    return render(
        request,
        "web/project_detail.html",
        {
            "project": project,
            "is_profile": is_profile,
            "tab": tab,
            "url": profile_url(request.user.handle) if is_profile else services.project_url(request.user.handle, project.slug),
            "preview_url": _preview_url(project),
            "preview_pending": bool(project.preview_due_at),
            "files": files,
            "total_bytes": sum(f.size for f in files),
            "allowlist": allowlist,
            "aliases": aliases,
            "stats": found,
            "spark": stats_charts.spark(found["daily"]) if found and found["views"] else None,
            "temp_view_link": temp_view_link,
        },
    )


@parent_only
@login_required
@require_http_methods(["GET", "HEAD"])
def project_preview(request, slug):
    try:
        project = services.get_owned(request.user, slug)
    except ValidationError:
        raise Http404() from None
    if not project.preview_key:
        raise Http404()
    try:
        body = get_store().get(project.preview_key)
    except FileNotFoundError:
        raise Http404() from None
    response = HttpResponse(
        b"" if request.method == "HEAD" else body,
        content_type=project.preview_content_type or "image/jpeg",
    )
    response["Content-Length"] = str(len(body))
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'"
    response["Cache-Control"] = "private, max-age=3600"
    response["Referrer-Policy"] = "no-referrer"
    return response


@parent_only
@login_required
@require_POST
def project_preview_refresh(request, slug):
    try:
        project = services.get_owned(request.user, slug)
    except ValidationError:
        raise Http404() from None
    previews.schedule_preview(project, delay_seconds=0)
    messages.success(request, "Preview refresh queued.")
    return redirect("project-detail", slug=project.slug)


@parent_only
@login_required
@require_POST
def project_view_link(request, slug):
    wants_json = "application/json" in request.headers.get("Accept", "")
    try:
        project = services.get_owned(request.user, slug)
        link = services.create_view_link(request.user, str(project.id))
    except ValidationError as exc:
        if wants_json:
            return JsonResponse({"error": exc.messages[0]}, status=400)
        messages.error(request, exc.messages[0])
        return redirect("home")
    if wants_json:
        return JsonResponse(link)
    request.session[f"temp_view_link:{project.id}"] = link
    messages.success(request, "Temporary view link created (valid for 2 minutes).")
    return redirect(f"{reverse('project-detail', args=[project.slug])}?tab=access")


def _detail_next(request, slug: str, default_tab: str = "") -> str:
    nxt = (request.POST.get("next") or "").strip()
    if nxt and safe_redirect(nxt):
        return nxt
    base = reverse("project-detail", args=[slug])
    return f"{base}?tab={default_tab}" if default_tab else base


@require_safe
def profile(request):
    """Public page for one handle. The parent session is a different host, so ignore it."""
    handle = request.vpages_handle or ""
    if not is_label(handle):
        raise Http404()
    owner = User.objects.select_related("profile_project").filter(handle=handle, is_active=True).first()
    if owner is None:
        raise Http404()
    custom = active_profile_project(owner)
    if custom is not None:
        stored = custom.files.filter(path="index.html").first()
        if stored is not None:
            return _serve_file(
                request,
                custom,
                stored,
                handle=handle,
                relative="",
                ended_slash=True,
                private=False,
            )
    response = render(
        request,
        "web/profile.html",
        {
            "profile": owner,
            "projects": public_projects(owner),
            "profile_url": profile_url(handle),
            "profile_host": f"{handle}.{settings.PARENT_HOST}",
            "share_text": share_text(owner),
            "picture_version": picture_version(owner),
        },
    )
    response["Cache-Control"] = "public, max-age=0, must-revalidate"
    response["Vary"] = "Host"
    response["X-Content-Type-Options"] = "nosniff"
    response["Referrer-Policy"] = "same-origin"
    return response


@user_only
@require_http_methods(["GET", "HEAD"])
def profile_json(request):
    """Public JSON feed of profile metadata and public projects for custom root sites."""
    handle = request.vpages_handle or ""
    if not is_label(handle):
        raise Http404()
    owner = User.objects.select_related("profile_project").filter(handle=handle, is_active=True).first()
    if owner is None:
        raise Http404()
    response = JsonResponse(profile_payload(owner))
    if request.method == "HEAD":
        response.content = b""
    response["Cache-Control"] = "public, max-age=0, must-revalidate"
    response["Vary"] = "Host"
    response["X-Content-Type-Options"] = "nosniff"
    response["Access-Control-Allow-Origin"] = "*"
    return response


@csrf_exempt
@parent_only
@require_http_methods(["PUT", "POST"])
def receive_upload(request, token):
    """Raw bytes for one create_upload URL. The token is the credential, not the session."""
    try:
        length = request.META.get("CONTENT_LENGTH") or ""
        if length.isdigit() and int(length) > settings.MAX_FILE_BYTES:
            raise ValidationError("That file is over the per-file size cap.")
        try:
            body = request.body
        except RequestDataTooBig as exc:
            raise ValidationError("That file is over the per-file size cap.") from exc
        result = services.write_upload(token, body)
    except ValidationError as exc:
        return HttpResponse(exc.messages[0], status=400, content_type="text/plain")
    return JsonResponse(result)


@user_only
@require_http_methods(["GET", "HEAD"])
def profile_picture(request):
    handle = request.vpages_handle or ""
    owner = User.objects.filter(handle=handle, is_active=True).exclude(picture_key="").first()
    if owner is None:
        raise Http404()
    body = get_store().get(owner.picture_key)
    response = HttpResponse(body, content_type=owner.picture_type or "application/octet-stream")
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'"
    response["Cache-Control"] = "public, max-age=60"
    response["Referrer-Policy"] = "no-referrer"
    return response


@parent_only
@login_required
@require_http_methods(["GET", "POST"])
def profile_edit(request):
    dest = "settings" if request.path.startswith("/_settings") else "profile-edit"
    if request.method == "POST":
        upload = request.FILES.get("picture")
        if upload is not None and upload.size > PICTURE_MAX_BYTES:
            messages.error(request, "That picture is over 2 MB.")
            return redirect(dest)
        kwargs = {
            "display_name": request.POST.get("display_name", ""),
            "bio": request.POST.get("bio", ""),
            "picture": upload.read() if upload is not None and upload.size else None,
            "remove_picture": request.POST.get("remove_picture") == "on",
        }
        if "profile_project" in request.POST:
            chosen = request.POST.get("profile_project", "")
            # Leave the profile page alone when the dropdown wasn't touched, so a
            # project deleted elsewhere since this form loaded can't block a name or bio edit.
            if chosen != request.POST.get("profile_project_initial"):
                kwargs["profile_project"] = chosen
        try:
            update_profile(request.user, **kwargs)
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
        else:
            messages.success(request, "Profile saved.")
        return redirect(dest)
    available_projects = list(
        Project.objects.filter(owner=request.user, visibility=Project.PUBLIC).order_by("slug")
    )
    active = active_profile_project(request.user)
    return render(
        request,
        "web/profile_edit.html",
        {
            "settings_tab": "profile",
            "profile_url": profile_url(request.user.handle),
            "picture_version": picture_version(request.user),
            "public_projects": available_projects,
            "profile_project": active,
            "profile_project_slug": active.slug if active is not None else "",
        },
    )


def _connected_oauth_apps(user):
    apps_by_id = {}
    refreshes = (
        RefreshToken.objects.filter(user=user, revoked__isnull=True)
        .select_related("application")
        .order_by("-updated")
    )
    for rt in refreshes:
        if rt.application_id is None:
            continue
        entry = apps_by_id.setdefault(
            rt.application_id,
            {
                "id": rt.application_id,
                "name": rt.application.name or rt.application.client_id,
                "created": rt.created,
                "updated": rt.updated,
            },
        )
        if rt.updated and (entry["updated"] is None or rt.updated > entry["updated"]):
            entry["updated"] = rt.updated
        if rt.created and (entry["created"] is None or rt.created < entry["created"]):
            entry["created"] = rt.created

    tokens = (
        AccessToken.objects.filter(user=user, application__isnull=False)
        .select_related("application")
        .order_by("-updated")
    )
    for tok in tokens:
        if tok.application_id in apps_by_id or tok.source_refresh_token_id:
            continue
        apps_by_id[tok.application_id] = {
            "id": tok.application_id,
            "name": tok.application.name or tok.application.client_id,
            "created": tok.created,
            "updated": tok.updated,
        }

    return sorted(apps_by_id.values(), key=lambda a: a["updated"] or a["created"], reverse=True)


@parent_only
@login_required
@require_safe
def settings_mcp(request):
    oauth_apps = _connected_oauth_apps(request.user)
    return render(
        request,
        "web/settings/mcp.html",
        {
            "settings_tab": "mcp",
            "mcp_url": settings.MCP_RESOURCE_URL,
            "mcp_connected": bool(oauth_apps),
            "oauth_apps": oauth_apps,
        },
    )


@parent_only
@login_required
@require_POST
def revoke_oauth_app(request, app_id: int):
    refreshes = list(
        RefreshToken.objects.filter(
            user=request.user, application_id=app_id, revoked__isnull=True
        ).select_related("application")
    )
    app_name = refreshes[0].application.name if refreshes and refreshes[0].application else "Connected agent"
    for rt in refreshes:
        rt.revoke()
    deleted_access, _ = AccessToken.objects.filter(
        user=request.user, application_id=app_id
    ).delete()
    if refreshes or deleted_access:
        messages.success(request, f"Disconnected {app_name}.")
    return redirect("settings-mcp")


def _queue_next(request) -> str:
    """Stay on the filtered queue. Anything else goes back to the plain list."""
    nxt = request.POST.get("next", "")
    if isinstance(nxt, str) and nxt.startswith("/_admin") and safe_redirect(nxt):
        return nxt
    return reverse("admin-home")


@parent_only
@login_required
@require_safe
def admin_home(request):
    if not is_operator(request.user):
        raise Http404()
    query = request.GET.get("q", "")
    status = request.GET.get("status", "")
    if status not in waitlist.REVIEW_FILTERS:
        status = ""
    confirmed, pending = waitlist.review(query, status)
    here = request.get_full_path()
    if not (here.startswith("/_admin") and safe_redirect(here)):
        here = reverse("admin-home")
    return render(
        request,
        "web/admin.html",
        {
            "settings_tab": "admin",
            "confirmed": confirmed,
            "pending": pending,
            "query": (query or "").strip()[:80],
            "status": status,
            "queue_next": here,
        },
    )


@parent_only
@login_required
@require_POST
def admin_invite(request, pk):
    if not is_operator(request.user):
        raise Http404()
    entry = WaitlistEntry.objects.filter(pk=pk).first()
    if entry is None:
        raise Http404()
    try:
        result = waitlist.invite(pk)
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    else:
        if result == "reopened":
            messages.success(request, f"Invited {entry.email} again.")
        else:
            messages.success(request, f"Invited {entry.email}.")
    return redirect(_queue_next(request))


@parent_only
@login_required
@require_POST
def admin_revoke(request, pk):
    if not is_operator(request.user):
        raise Http404()
    entry = WaitlistEntry.objects.filter(pk=pk).first()
    if entry is None:
        raise Http404()
    try:
        result = waitlist.revoke(pk)
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    else:
        if result == "locked":
            user = User.objects.filter(email__iexact=entry.email).order_by("id").first()
            handle = user.handle if user else entry.preferred_username
            messages.success(request, f"Locked {handle}.")
        else:
            messages.success(request, f"Took back the invite for {entry.email}.")
    return redirect(_queue_next(request))


@parent_only
@require_http_methods(["POST"])
def waitlist_join(request):
    if request.POST.get("company"):
        waitlist.rate_limited(waitlist.client_ip(request), "")
        return render(request, "web/waitlist_done.html", {"status": "joined"})
    try:
        status = waitlist.join(
            waitlist.client_ip(request),
            request.POST.get("username", ""),
            request.POST.get("email", ""),
        )
    except ValidationError as exc:
        return render(
            request,
            "web/landing.html",
            {"error": exc.messages[0], "username": request.POST.get("username", ""), "email": request.POST.get("email", "")},
            status=400,
        )
    return render(request, "web/waitlist_done.html", {"status": status})


@parent_only
@require_http_methods(["GET"])
def waitlist_confirm(request, token):
    try:
        entry = waitlist.confirm(token)
    except ValidationError as exc:
        return render(request, "web/waitlist_done.html", {"status": "error", "error": exc.messages[0]}, status=400)
    return render(request, "web/waitlist_done.html", {"status": "confirmed", "entry": entry})


@parent_only
@login_required
@require_http_methods(["GET"])
def auth_view(request):
    handle = request.GET.get("handle", "")
    slug = request.GET.get("slug", "")
    next_path = safe_next(slug, request.GET.get("next", ""))
    if not is_label(handle):
        raise Http404()
    try:
        project = Project.objects.prefetch_related("grants").get(owner__handle=handle, slug=slug)
    except Project.DoesNotExist:
        raise Http404() from None
    if project.visibility != Project.PRIVATE or not can_view(request.user, project):
        raise Http404()
    token = make_handoff(request.user, handle, slug, next_path)
    return redirect(accept_url(handle, token, next_path))


@parent_only
@require_http_methods(["GET", "HEAD"])
def download_file(request, token):
    """Raw bytes for one signed read_file download URL. Always forced to attachment on parent host."""
    body, filename = services.read_download(token)
    safe_name = filename.replace('"', "").replace("\r", "").replace("\n", "")
    response = HttpResponse(body, content_type="application/octet-stream")
    response["Content-Disposition"] = f'attachment; filename="{safe_name}"'
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    response["Cache-Control"] = "private, no-store"
    response["Referrer-Policy"] = "no-referrer"
    return response


@user_only
@require_http_methods(["GET"])
def auth_accept(request):
    data = read_handoff(request.GET.get("token", ""), request.vpages_handle)
    if data is None:
        raise Http404()
    from django.contrib.auth import get_user_model

    user = get_user_model().objects.filter(pk=data.get("u"), is_active=True).first()
    if user is None:
        raise Http404()
    project = (
        Project.objects.prefetch_related("grants")
        .filter(owner__handle=data["h"], slug=data["s"], owner__is_active=True)
        .first()
    )
    if project is None or not can_view(user, project):
        raise Http404()
    next_path = safe_next(data["s"], data.get("n") or "")
    response = redirect(next_path)
    cookie_max_age = data.get("cm")
    if isinstance(cookie_max_age, int):
        set_viewer_cookie(response, user, data["h"], data["s"], max_age=cookie_max_age)
    else:
        set_viewer_cookie(response, user, data["h"], data["s"])
    response["Cache-Control"] = "private, no-store"
    response["Referrer-Policy"] = "no-referrer"
    return response


@parent_only
@login_required
@require_POST
def project_details(request, slug):
    """Save a title and address. A JSON accept header stays on the page."""
    wants_json = "application/json" in request.headers.get("Accept", "")
    try:
        summary = services.set_project(
            request.user,
            slug,
            title=request.POST.get("title", ""),
            slug=request.POST.get("slug", ""),
        )
    except ValidationError as exc:
        if wants_json:
            return JsonResponse({"error": exc.messages[0]}, status=400)
        messages.error(request, exc.messages[0])
        return redirect(_detail_next(request, slug, "settings"))
    warnings = services.profile_conflicts(request.user, services.get_owned(request.user, summary["id"]))
    if wants_json:
        return JsonResponse(
            {
                "title": summary["title"],
                "slug": summary["slug"],
                "url": summary["url"],
                "former_slugs": summary["former_slugs"],
                "updated_at": summary["updated_at"],
                "warnings": warnings,
            }
        )
    messages.success(request, "Name saved.")
    for warning in warnings:
        messages.warning(request, warning)
    return redirect(f"{reverse('project-detail', args=[summary['slug']])}?tab=settings")


@parent_only
@login_required
@require_POST
def visibility(request, slug):
    try:
        result = services.set_visibility(
            request.user,
            slug,
            request.POST.get("visibility", ""),
            None if "allowlist" in request.POST else _current_allowlist(request.user, slug),
        )
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    else:
        if result.get("profile_page_cleared"):
            messages.success(request, "Visibility updated. Your address shows the default profile card again.")
        else:
            messages.success(request, "Visibility updated.")
    return redirect(_detail_next(request, slug, "access"))


def _current_allowlist(user, slug: str) -> list[str]:
    try:
        project = services.get_owned(user, slug)
    except ValidationError:
        return []
    return [g.email for g in project.grants.all()]


@parent_only
@login_required
@require_POST
def share(request, slug):
    try:
        project = services.get_owned(request.user, slug)
        if project.visibility != Project.PRIVATE:
            raise ValidationError("Sharing is for private projects. Make it private first.")
        services.add_grant(request.user, slug, request.POST.get("email", ""))
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    else:
        messages.success(request, "Shared.")
    return redirect(_detail_next(request, slug, "access"))


@parent_only
@login_required
@require_POST
def unshare(request, slug):
    try:
        services.remove_grant(request.user, slug, request.POST.get("email", ""))
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    else:
        messages.success(request, "Removed.")
    return redirect(_detail_next(request, slug, "access"))


@parent_only
@login_required
@require_http_methods(["GET", "POST"])
def delete_project(request, slug):
    try:
        project = services.get_owned(request.user, slug)
    except ValidationError:
        raise Http404() from None
    if request.method == "GET":
        return render(
            request,
            "web/delete.html",
            {"project": project, "token": services.make_delete_token(request.user, project.slug)},
        )
    try:
        services.delete_project(request.user, slug, request.POST.get("confirm_token", ""))
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
        return redirect("project-delete", slug=slug)
    messages.success(request, f"Deleted {project.slug}.")
    return redirect("home")


def _profile_redirect_location(relative: str, ended_slash: bool, query_string: str) -> str:
    if not relative:
        target = "/"
    else:
        target = f"/{relative}/" if ended_slash else f"/{relative}"
    if query_string:
        return f"{target}?{query_string}"
    return target


def _serve_file(
    request,
    project: Project,
    stored: ProjectFile,
    *,
    handle: str,
    relative: str,
    ended_slash: bool,
    private: bool,
):
    # A view of an HTML page, a 304 included. Before the DB connection is released below.
    stats.record(
        request, project, handle=handle, relative=relative, ended_slash=ended_slash, content_type=stored.content_type
    )

    etag = f'"{stored.sha256}"' if stored.sha256 else None
    if etag and _etag_matches(request.headers.get("If-None-Match", ""), etag):
        # Nothing read from the store: the browser already has these bytes.
        return _file_headers(HttpResponseNotModified(), private, etag)
    if request.method == "HEAD":
        response = HttpResponse(content_type=stored.content_type)
    else:
        # Release any DB connection before S3 I/O and before returning a
        # streaming response: under ASGI, Django otherwise holds it until
        # response.close() runs after the last chunk is sent to the client.
        _release_db_connections()
        body = get_store().open(stored.storage_key)
        # Under ASGI a sync iterator is read whole before the first byte goes out.
        response = _BodyStreamingResponse(
            body.as_async() if isinstance(request, ASGIRequest) else body,
            content_type=stored.content_type,
        )
    response["Content-Length"] = str(stored.size)
    response = _file_headers(response, private, etag)
    if stored.content_type == "application/octet-stream":
        response["Content-Disposition"] = "attachment"
    return response


@require_http_methods(["GET", "HEAD"])
def serve(request, path):
    """Published files. The parent host never reaches here with a real page."""
    if request.vpages_kind != "user":
        raise Http404()
    handle = request.vpages_handle
    if not is_label(handle):
        raise Http404()
    parts, ended_slash = _split_parts(path)
    if parts is None:
        raise Http404()
    first = parts[0]
    rest = "/".join(parts[1:])
    query_string = request.META.get("QUERY_STRING", "")

    if is_label(first):
        # Only the rows this URL could resolve to, not every file in the project.
        candidates = [rest, f"{rest}/index.html"] if rest else ["index.html"]
        files = Prefetch("files", queryset=ProjectFile.objects.filter(path__in=candidates))
        project = (
            Project.objects.select_related("owner")
            .prefetch_related(files)
            .filter(owner__handle=handle, slug=first)
            .first()
        )
        if project is not None:
            if services.is_profile_project(project):
                return redirect(_profile_redirect_location(rest, ended_slash, query_string))
            stored, redirect_to = _locate(project, first, rest, ended_slash)
            if redirect_to:
                return redirect(redirect_to)
            private = project.visibility == Project.PRIVATE
            if private:
                # The access check runs before anything about the file, a 304 included.
                viewer = read_viewer_cookie(request, handle, first)
                # The parent session is a different origin. Ignore request.user here
                # even if a confused client sends that cookie along.
                if viewer is None:
                    return redirect(parent_view_url(handle, first, f"/{first}/{rest}" if rest else f"/{first}/"))
                if not can_view(viewer, project):
                    raise Http404()
            return _serve_file(
                request,
                project,
                stored,
                handle=handle,
                relative=rest,
                ended_slash=ended_slash,
                private=private,
            )

        location = services.former_location(handle, first, rest, ended_slash)
        if location is not None:
            if query_string:
                location = f"{location}?{query_string}"
            return redirect(location)

    # No project or alias matched: fall back to files in the owner's custom profile project.
    owner = User.objects.select_related("profile_project").filter(handle=handle, is_active=True).first()
    custom = active_profile_project(owner) if owner is not None else None
    if custom is None:
        raise Http404()
    relative = "/".join(parts)
    candidates = [relative, f"{relative}/index.html"]
    files_by_path = {item.path: item for item in custom.files.filter(path__in=candidates)}
    stored, redirect_to = _locate_root(files_by_path, relative, ended_slash)
    if redirect_to:
        if query_string:
            redirect_to = f"{redirect_to}?{query_string}"
        return redirect(redirect_to)
    return _serve_file(
        request,
        custom,
        stored,
        handle=handle,
        relative=relative,
        ended_slash=ended_slash,
        private=False,
    )


class _BodyStreamingResponse(StreamingHttpResponse):
    """StreamingHttpResponse that closes its body when ASGI exits send_response
    early (a send error or CancelledError skips Django's response.close(), but
    send_response still acloses aiter(response))."""

    def __init__(self, body, *args, **kwargs):
        self._body = body
        super().__init__(body, *args, **kwargs)

    async def __aiter__(self):
        try:
            async for part in super().__aiter__():
                yield part
        finally:
            self._body.close()


def _release_db_connections() -> None:
    """Close initialized DB connections outside atomic blocks so test
    transactions stay intact while production requests return pooled slots."""
    for conn in connections.all(initialized_only=True):
        if not conn.in_atomic_block:
            conn.close()


def _file_headers(response, private: bool, etag: str | None):
    if etag:
        response["ETag"] = etag
    response["X-Content-Type-Options"] = "nosniff"
    response["Referrer-Policy"] = "same-origin"
    # No default-src here: these are the user's pages and their scripts have to run.
    # base-uri and frame-ancestors still stop a page from retargeting itself or being framed.
    response["Content-Security-Policy"] = "base-uri 'none'; object-src 'none'; frame-ancestors 'none'"
    if private:
        # The browser may keep a copy but asks every time, so the viewer cookie is
        # checked on each view. Shared caches never store it.
        response["Cache-Control"] = "private, no-cache"
        response["Referrer-Policy"] = "no-referrer"
        response["Cross-Origin-Resource-Policy"] = "same-origin"
    else:
        response["Cache-Control"] = "public, max-age=60"
        response["Vary"] = "Host"
    return response


def _etag_matches(header: str, etag: str) -> bool:
    """If-None-Match uses the weak comparison: W/"x" matches "x"."""
    if not header:
        return False
    if header.strip() == "*":
        return True
    bare = etag.removeprefix("W/")
    return any(tag.strip().removeprefix("W/") == bare for tag in header.split(","))


def _split_parts(raw: str) -> tuple[list[str] | None, bool]:
    if not raw or "\\" in raw or "\x00" in raw:
        return None, False
    ended = raw.endswith("/")
    parts = [part for part in raw.split("/") if part != ""]
    if not parts or any(part in (".", "..") for part in parts):
        return None, False
    return parts, ended


def _locate_root(files: dict[str, ProjectFile], relative: str, ended_slash: bool) -> tuple[ProjectFile | None, str | None]:
    if relative in files and not ended_slash:
        return files[relative], None
    index = f"{relative}/index.html"
    if index in files:
        if not ended_slash:
            return None, f"/{relative}/"
        return files[index], None
    raise Http404()


def _locate(project, slug: str, relative: str, ended_slash: bool) -> tuple[ProjectFile | None, str | None]:
    """The file to serve, or where to redirect. Reads the prefetched files only."""
    files = {item.path: item for item in project.files.all()}
    if not relative:
        if not ended_slash:
            return None, f"/{slug}/"
        if "index.html" not in files:
            raise Http404()
        return files["index.html"], None
    if relative in files and not ended_slash:
        return files[relative], None
    index = f"{relative}/index.html"
    if index in files:
        if not ended_slash:
            return None, f"/{slug}/{relative}/"
        return files[index], None
    raise Http404()
