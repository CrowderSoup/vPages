from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from oauth2_provider.models import RefreshToken
from django.contrib.auth.decorators import login_required
from django.core.exceptions import RequestDataTooBig, ValidationError
from django.http import Http404, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from apps.pages import services
from apps.pages.moderation import ModerationBlock, apply_block
from apps.pages.reports import clean_report_url, report_form_url, submit_report, with_report_link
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
from apps.pages.models import Project
from apps.pages.names import is_label
from apps.accounts.operators import is_operator
from apps.pages.storage import get_store
from apps.users.models import User
from apps.users.profile import (
    PICTURE_MAX_BYTES,
    picture_version,
    profile_url,
    public_projects,
    share_text,
    update_profile,
)
from apps.waitlist import services as waitlist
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


def _dashboard(request):
    projects = []
    for project in Project.objects.filter(owner=request.user).prefetch_related("files", "grants", "aliases"):
        projects.append(
            {
                "project": project,
                "url": services.project_url(request.user.handle, project.slug),
                "bytes": sum(f.size for f in project.files.all()),
                "allowlist": [g.email for g in project.grants.all()],
            }
        )
    return render(
        request,
        "web/dashboard.html",
        {
            "projects": projects,
            "profile_url": profile_url(request.user.handle),
            "picture_version": picture_version(request.user),
            "mcp_url": settings.MCP_RESOURCE_URL,
            "claude_connected": RefreshToken.objects.filter(
                user=request.user, revoked__isnull=True
            ).exists(),
        },
    )


@require_safe
def profile(request):
    """Public page for one handle. The parent session is a different host, so ignore it."""
    handle = request.vpages_handle or ""
    if not is_label(handle):
        raise Http404()
    owner = User.objects.filter(handle=handle, is_active=True).first()
    if owner is None:
        raise Http404()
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
            "report_url": report_form_url(profile_url(handle)),
        },
    )
    response["Cache-Control"] = "public, max-age=0, must-revalidate"
    response["Vary"] = "Host"
    response["X-Content-Type-Options"] = "nosniff"
    response["Referrer-Policy"] = "same-origin"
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
    except ModerationBlock as exc:
        apply_block(exc)
        return HttpResponse(exc.public_message, status=400, content_type="text/plain")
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
    if request.method == "POST":
        upload = request.FILES.get("picture")
        if upload is not None and upload.size > PICTURE_MAX_BYTES:
            messages.error(request, "That picture is over 2 MB.")
            return redirect("profile-edit")
        try:
            update_profile(
                request.user,
                display_name=request.POST.get("display_name", ""),
                bio=request.POST.get("bio", ""),
                picture=upload.read() if upload is not None and upload.size else None,
                remove_picture=request.POST.get("remove_picture") == "on",
            )
        except ModerationBlock as exc:
            apply_block(exc)
            messages.error(request, exc.public_message)
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
        else:
            messages.success(request, "Profile saved.")
        return redirect("profile-edit")
    return render(
        request,
        "web/profile_edit.html",
        {
            "profile_url": profile_url(request.user.handle),
            "picture_version": picture_version(request.user),
        },
    )


@parent_only
@login_required
@require_safe
def admin_home(request):
    if not is_operator(request.user):
        raise Http404()
    confirmed, pending = waitlist.review_rows()
    return render(
        request,
        "web/admin.html",
        {"confirmed": confirmed, "pending": pending},
    )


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
    next_path = safe_next(data["s"], data.get("n") or "")
    response = redirect(next_path)
    set_viewer_cookie(response, user, data["h"], data["s"])
    return response


@parent_only
@login_required
@require_POST
def project_details(request, slug):
    try:
        services.set_project(
            request.user,
            slug,
            title=request.POST.get("title", ""),
            slug=request.POST.get("slug", ""),
        )
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    else:
        messages.success(request, "Name saved.")
    return redirect("home")


@parent_only
@login_required
@require_POST
def visibility(request, slug):
    try:
        services.set_visibility(
            request.user,
            slug,
            request.POST.get("visibility", ""),
            None if "allowlist" in request.POST else _current_allowlist(request.user, slug),
        )
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    else:
        messages.success(request, "Visibility updated.")
    return redirect("home")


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
    return redirect("home")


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
    return redirect("home")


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


@require_http_methods(["GET", "HEAD"])
def serve(request, path):
    """Published files. The parent host never reaches here with a real page."""
    if request.vpages_kind != "user":
        raise Http404()
    handle = request.vpages_handle
    if not is_label(handle):
        raise Http404()
    slug, relative, ended_slash = _split(path)
    if slug is None:
        raise Http404()
    try:
        project = Project.objects.prefetch_related("files", "grants").get(
            owner__handle=handle, owner__is_active=True, slug=slug
        )
    except Project.DoesNotExist:
        location = services.former_location(handle, slug, relative, ended_slash)
        if location is None:
            raise Http404() from None
        return redirect(location)

    file_path, redirect_to = _locate(project, slug, relative, ended_slash)
    if redirect_to:
        return redirect(redirect_to)
    if project.visibility == Project.PRIVATE:
        viewer = read_viewer_cookie(request, handle, slug)
        # The parent session is a different origin. Ignore request.user here
        # even if a confused client sends that cookie along.
        if viewer is None:
            return redirect(parent_view_url(handle, slug, f"/{slug}/{relative}" if relative else f"/{slug}/"))
        if not can_view(viewer, project):
            raise Http404()
    stored = project.files.get(path=file_path)
    body = get_store().get(stored.storage_key)
    if stored.content_type.startswith("text/html"):
        body = with_report_link(body, _page_url(handle, slug, relative, ended_slash))
    response = HttpResponse(body, content_type=stored.content_type)
    response["X-Content-Type-Options"] = "nosniff"
    response["Referrer-Policy"] = "same-origin"
    # No default-src here: these are the user's pages and their scripts have to run.
    # base-uri and frame-ancestors still stop a page from retargeting itself or being framed.
    response["Content-Security-Policy"] = "base-uri 'none'; object-src 'none'; frame-ancestors 'none'"
    if project.visibility == Project.PRIVATE:
        response["Cache-Control"] = "private, no-store"
        response["Referrer-Policy"] = "no-referrer"
        response["Cross-Origin-Resource-Policy"] = "same-origin"
    else:
        response["Cache-Control"] = "public, max-age=60"
        response["Vary"] = "Host"
    if stored.content_type == "application/octet-stream":
        response["Content-Disposition"] = "attachment"
    return response


def _page_url(handle: str, slug: str, relative: str, ended_slash: bool) -> str:
    base = services.project_url(handle, slug)
    if not relative:
        return base
    extra = relative + ("/" if ended_slash else "")
    return base + extra


@parent_only
@require_http_methods(["GET", "POST"])
def report(request):
    if request.method == "GET":
        try:
            preset = clean_report_url(request.GET.get("url", ""))
        except ValidationError:
            preset = ""
        return render(request, "web/report.html", {"url": preset})
    url = request.POST.get("url", "")
    note = request.POST.get("note", "")
    try:
        submit_report(waitlist.client_ip(request), url, note, request.POST.get("company", ""))
    except ValidationError as exc:
        return render(
            request,
            "web/report.html",
            {"error": exc.messages[0], "url": url, "note": note},
            status=400,
        )
    return render(request, "web/report.html", {"done": True})


def _split(raw: str) -> tuple[str | None, str, bool]:
    if not raw or "\\" in raw or "\x00" in raw:
        return None, "", False
    ended = raw.endswith("/")
    parts = [part for part in raw.split("/") if part != ""]
    if not parts or any(part in (".", "..") for part in parts):
        return None, "", False
    slug, rest = parts[0], parts[1:]
    if not is_label(slug):
        return None, "", False
    return slug, "/".join(rest), ended


def _locate(project, slug: str, relative: str, ended_slash: bool) -> tuple[str | None, str | None]:
    files = {item.path for item in project.files.all()}
    if not relative:
        if not ended_slash:
            return None, f"/{slug}/"
        if "index.html" not in files:
            raise Http404()
        return "index.html", None
    if relative in files and not ended_slash:
        return relative, None
    index = f"{relative}/index.html"
    if index in files:
        if not ended_slash:
            return None, f"/{slug}/{relative}/"
        return index, None
    raise Http404()
