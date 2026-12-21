"""MCP tools. The signed-in person is the Pocket ID user on the token.

Callers never pass a username. Large files go up with create_upload, then
publish names them. delete asks for a confirm token first.
"""

from __future__ import annotations

import builtins
from functools import wraps

import sentry_sdk
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import close_old_connections, transaction
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

import observability
from apps.pages import services
from apps.stats import queries as stats_queries
from apps.users import profile as profile_services
from observability import profiling

from .auth import SCOPE, DjangoTokenVerifier
from .threads import to_async

INSTRUCTIONS = """\
vPages publishes and serves static sites for the signed-in person. Their \
address is https://<their-handle>.vpages.site/<project>/. You do not choose \
or pass the username; it comes from their login.

Do not paste a file into a tool call when it is already on disk. Call \
create_upload once per file, PUT the raw bytes to the returned url \
(curl -sS -T ./data.json "<url>"), then publish with {path, upload_id}. \
text and content_base64 are only for short files you are writing in the call. \
Each file object is one of {path, text}, {path, content_base64}, or \
{path, upload_id}.

publish writes a project. mode "replace" (the default) sends every file and \
drops the rest. mode "patch" writes only the files you send and keeps the \
others. To refresh one file, patch that file. The result must include \
index.html at the project root. Pass visibility ("public" or "private") only \
when creating a project. An update leaves the current visibility alone. Call \
set_visibility to change it. publish and list return bytes and sha256 for \
every file so you can compare them with sha256sum.

list returns both `projects` (yours) and `shared` (private projects other \
people shared with you). Use `read_file` to inspect or query a file directly \
(such as data.json or index.html) from any project you own or have shared \
access to. Use `create_view_link` when you need to open a private (or public) \
page in a browser without logging in: it returns a short-lived signed URL \
(default 120 seconds) that sets a project-scoped viewer cookie and opens the \
page directly. For someone else's project, pass its `id`, `owner/slug`, or \
`owner`.

set_visibility replaces the allowlist. The allowlist is email addresses of \
users who may view a private project. It does nothing for a public project \
until the project is private.

Every project has a stable id, a title, and a slug. The slug is the path in \
the URL. The id never changes, including when the slug is renamed in vPages \
or with set_project. Pass that id as `project` once you know it. A current \
or previous slug also refers to the same project and does not create a \
second one. list and publish return id, title, slug, and former_slugs.

set_project changes the title, the slug, or both. It does not change files. \
Pass slug only to change the address. The old address redirects to the new \
one. Pass title for the name people see. An empty title clears it. Omit a \
field to leave it. publish can set a title on the way by. Leave title and \
slug off a file update unless you mean to change them.

stats returns views and visits for your own projects, counted on the \
server as pages are served (no script, no cookies). A view is one HTML page \
served. A visit is one browser on one UTC day. Pass a project for its daily \
numbers, top pages and referrers, or leave it out for every project you own.

get_profile and set_profile manage the signed-in person's public profile at \
https://<their-handle>.vpages.site/. You can build a custom homepage as a \
normal public project and assign it with set_profile(profile_project=...) so \
it is served directly at `/` (its `/<slug>/` URL redirects to `/`, and root \
asset paths like `/style.css` resolve from it unless shadowed by another \
project slug). Pass `profile_project=""` to revert to the default profile \
card. Custom profile pages can fetch `/_profile.json` at runtime for live \
`display_name`, `bio`, `picture_url`, and public `projects` (each flagged \
with `is_profile`).

delete is two steps. Call it with the project id or slug and no confirm_token. \
Read the summary, then call it again with the confirm_token you were given \
to actually delete it."""

server = MCPServer(
    "vpages",
    instructions=INSTRUCTIONS,
    token_verifier=DjangoTokenVerifier(),
    auth=AuthSettings(
        issuer_url=f"{settings.PUBLIC_URL}/o",
        resource_server_url=settings.MCP_RESOURCE_URL,
        required_scopes=[SCOPE],
        validate_token_resource=False,
    ),
)

READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
EDIT = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False)


def current_user():
    token = get_access_token()
    if token is None or not token.subject:
        raise ToolError("not signed in")
    try:
        return get_user_model().objects.get(pk=token.subject, is_active=True)
    except get_user_model().DoesNotExist:
        raise ToolError("not signed in") from None


def tool(annotations: ToolAnnotations, name: str | None = None):
    def decorate(fn):
        @wraps(fn)
        async def run(*args, **kwargs):
            # A span per tool call (observability/), around the thread hop,
            # so the tool's SQL and S3 calls nest under it in the trace.
            with sentry_sdk.start_span(op="mcp.tool", name=fn.__name__):
                try:
                    return await to_async(_call)(fn, args, kwargs)
                except ToolError:
                    raise
                except Exception:
                    # A bug. The MCP server wraps it in UnexpectedToolError,
                    # which observability drops, so report the real one here.
                    sentry_sdk.capture_exception()
                    raise

        import inspect

        sig = inspect.signature(fn)
        run.__signature__ = sig.replace(parameters=builtins.list(sig.parameters.values())[1:])
        return server.tool(name=name, annotations=annotations)(run)

    return decorate


def _call(fn, args, kwargs):
    close_old_connections()
    try:
        # Profile samples labelled with the tool (observability/profiling.py),
        # and wall-clock samples of the tool's thread under POST /mcp.
        with profiling.endpoint(f"tool {fn.__name__}"), profiling.wall_clock("POST /mcp"):
            return _run(fn, args, kwargs)
    finally:
        close_old_connections()


def _run(fn, args, kwargs):
    user = current_user()
    observability.set_user(user)
    try:
        with transaction.atomic():
            return fn(user, *args, **kwargs)
    except ValidationError as exc:
        raise ToolError("; ".join(exc.messages)) from None


@tool(EDIT)
def create_upload(user) -> dict:
    """Reserve a one-file upload URL.

    PUT the raw file bytes to `url` from disk. Do not paste the file into a
    tool argument. Then pass `id` to publish as upload_id.

    curl -sS -T ./data.json "<url>"
    """
    return services.create_upload(user)


@tool(EDIT)
def publish(
    user,
    project: str,
    files: list[dict],
    visibility: str = "",
    mode: str = "replace",
    title: str | None = None,
    slug: str | None = None,
) -> dict:
    """Create or update one of your projects.

    `project` is the stable id, the current slug, or a slug this project used
    before. On create, `project` is the address, such as training-log. Each
    file is {path, text}, {path, content_base64}, or {path, upload_id}. For a
    file already on disk, create_upload and curl it, then pass upload_id. Do
    not paste large files.

    mode "replace" (default) drops files you do not send. mode "patch" keeps
    them, so a refresh can send only the file that changed. The result must
    include index.html. Pass `visibility` (public or private) only when
    creating the project. Leave it empty on an update: this tool does not
    change who can see a project that already exists. Use set_visibility for that.

    Pass `title` to set the name people see. An empty title clears it. Pass
    `slug` only when an existing project's address should change. Leave both
    off a file update. The result includes the stable id and every file with
    bytes and sha256.
    """
    saved = services.publish(user, project, files, visibility or None, mode, title=title, slug_to=slug)
    return _with_profile_warnings(user, saved, _one(user, saved))


def _with_profile_warnings(user, project, summary: dict) -> dict:
    warnings = services.profile_conflicts(user, project)
    if warnings:
        summary["warnings"] = warnings
    return summary


def _one(user, project) -> dict:
    wanted = str(project.id)
    for item in services.list_projects(user):
        if item["id"] == wanted:
            return item
    return {"id": wanted, "project": project.slug}


@tool(READ_ONLY, name="list")
def list_projects(user) -> dict:
    """Projects you own and private projects shared with you.

    `projects` lists your own projects (with allowlists). `shared` lists
    private projects shared with your email by other owners. Each item has a
    stable id, owner, title, current slug, former slugs, URL, visibility,
    size, and files (path, bytes, sha256). Use the id as `project` on later
    calls. A former slug still refers to that project.
    """
    return {
        "projects": services.list_projects(user),
        "shared": services.list_shared_projects(user),
    }


@tool(READ_ONLY)
def create_view_link(
    user,
    project: str,
    path: str = "",
    expires_in: int = 120,
    owner: str | None = None,
) -> dict:
    """Get a browser-ready URL to open a private (or public) page without logging in.

    Works for any project you own, private projects shared with you, or public
    projects referenced by `owner/slug`. For private projects, returns a
    short-lived signed handoff URL (default 120 seconds, 10–600s allowed) that
    sets a viewer cookie scoped strictly to that project's path and redirects
    to `path` (default the project root). Open the returned `url` in a browser
    to view or interact with the rendered page.
    """
    return services.create_view_link(user, project, path=path, expires_in=expires_in, owner=owner)


@tool(READ_ONLY)
def read_file(
    user,
    project: str,
    path: str = "index.html",
    owner: str | None = None,
    max_bytes: int = 200_000,
    include_base64: bool = False,
) -> dict:
    """Read a file directly from any project you own or have shared access to.

    `project` is the stable id, a slug or former slug, or `owner/slug`. `path`
    defaults to `index.html` (for example `data.json`, `reports/today.html`).
    Text, JSON, HTML, CSS, JS, Markdown, and CSV files up to `max_bytes`
    (default 200 KB, cap 512 KB) are returned inline in `text`. Larger or
    binary files also include a short-lived signed `download_url` (120s TTL)
    you can fetch directly.
    """
    return services.read_project_file(
        user,
        project,
        path=path,
        owner=owner,
        max_bytes=max_bytes,
        include_base64=include_base64,
    )


@tool(READ_ONLY)
def stats(
    user,
    project: str | None = None,
    range: str = "30d",
    from_date: str | None = None,
    to_date: str | None = None,
    daily: bool = True,
) -> dict:
    """Views and visits for one of your projects, or for all of them.

    Counted on the server as pages are served, by UTC day: a view is one HTML
    page served (bots, link previews and prefetches left out), and a visit is
    one browser on one day. Someone who comes back tomorrow is a second visit.

    `project` is the stable id, the current slug, or a former slug. Only your
    own projects have stats. Leave it out for every project you own, busiest
    first. `range` is "7d", "30d" (default) or "90d", ending today, which is
    still going (`today_partial`). Or pass `from_date` and `to_date`
    (YYYY-MM-DD) within the last 400 days instead. `previous` and `change` compare
    with the same number of days just before. `daily` false leaves out the
    per-day rows.
    """
    r = stats_queries.parse_range(range, from_date, to_date)
    stats_queries.catch_up(r.today)
    if project:
        owned = services.get_owned(user, project)
        found = stats_queries.summary(user, owned, r)
        top_pages, _ = stats_queries.pages(user, owned, r, limit=10)
        top_refs, _ = stats_queries.referrers(user, owned, r, limit=10)
        result = {
            "project": {"id": str(owned.id), "slug": owned.slug, "title": owned.title, "visibility": owned.visibility},
            "range": r.as_dict(),
            "totals": found["totals"],
            "previous": found["previous"],
            "change": found["change"],
            "busiest_day": _day(found["busiest"]),
            "top_pages": [{"path": p["path"], "views": p["views"], "visits": p["visits"]} for p in top_pages],
            "top_referrers": [{"host": h["host"] or None, "visits": h["visits"], "views": h["views"]} for h in top_refs],
            "stats_url": f"{settings.PUBLIC_URL}/projects/{owned.slug}/stats/",
        }
    else:
        found = stats_queries.summary(user, None, r)
        result = {
            "range": r.as_dict(),
            "totals": found["totals"],
            "previous": found["previous"],
            "change": found["change"],
            "busiest_day": _day(found["busiest"]),
            "projects": [
                {
                    "id": str(row["project"].id),
                    "slug": row["project"].slug,
                    "title": row["project"].title,
                    "visibility": row["project"].visibility,
                    "views": row["views"],
                    "visits": row["visits"],
                    "change": row["change"],
                }
                for row in stats_queries.projects(user, r)
            ],
        }
    if daily:
        result["daily"] = [_day(d) for d in found["daily"]]
    return result


def _day(row: dict | None) -> dict | None:
    if row is None:
        return None
    return {"date": row["date"].isoformat(), "views": row["views"], "visits": row["visits"]}


@tool(EDIT)
def set_project(user, project: str, title: str | None = None, slug: str | None = None) -> dict:
    """Change a project's title, its URL slug, or both.

    `project` is the stable id, the current slug, or a former slug. The id
    does not change. Pass `slug` only to change the address. The previous
    address redirects to the new one and still refers to this project. Pass
    `title` for the name people see on the profile and dashboard. An empty
    title clears it. Omit either field to leave it alone.
    """
    summary = services.set_project(user, project, title=title, slug=slug)
    return _with_profile_warnings(user, services.get_owned(user, summary["id"]), summary)


@tool(EDIT)
def set_visibility(user, project: str, visibility: str, allowlist: list[str]) -> dict:
    """Set a project public or private, and replace who else can view it.

    `project` is the stable id, the current slug, or a former slug. `allowlist`
    is a list of email addresses. Sharing applies when the project is private.
    Pass an empty list to keep it visible only to you.
    """
    return services.set_visibility(user, project, visibility, allowlist)


@tool(READ_ONLY)
def get_profile(user) -> dict:
    """Get your public profile details, active custom profile project, and public projects.

    Includes `profile_url`, `profile_json_url` (`/_profile.json`, which custom
    profile sites can fetch for live profile data and public projects),
    `profile_project` (or null when using the default profile card), and
    `projects` (each with an `is_profile` flag).
    """
    return profile_services.mcp_profile_payload(user)


@tool(EDIT)
def set_profile(
    user,
    display_name: str | None = None,
    bio: str | None = None,
    profile_project: str | None = None,
) -> dict:
    """Update your public profile display name, bio, or custom root profile project.

    Omit any field to leave it unchanged. Pass an empty string (`""`) to clear
    `display_name`, `bio`, or `profile_project`. Setting `profile_project` to
    one of your public projects (by id, current slug, or former slug) serves
    that project at `https://<your-handle>.vpages.site/` and redirects its
    `/<slug>/` address to `/`. Pass `profile_project=""` to revert to the
    default profile card.
    """
    if display_name is None and bio is None and profile_project is None:
        raise ValidationError("Pass display_name, bio, or profile_project to update.")
    kwargs: dict = {}
    if display_name is not None:
        kwargs["display_name"] = display_name
    if bio is not None:
        kwargs["bio"] = bio
    if profile_project is not None:
        kwargs["profile_project"] = profile_project
    updated = profile_services.update_profile(user, **kwargs)
    return profile_services.mcp_profile_payload(updated)


@tool(DESTRUCTIVE)
def delete(user, project: str, confirm_token: str = "") -> dict:
    """Delete one of your projects.

    `project` is the stable id, the current slug, or a former slug. Call once
    without confirm_token to get a summary and a token. Call again with that
    confirm_token to delete the project and its files. The token stays valid
    if the slug changes before you confirm.
    """
    owned = services.get_owned(user, project)
    if not confirm_token:
        summary = _one(user, owned)
        summary["confirm_token"] = services.make_delete_token(user, owned.slug)
        summary["deleted"] = False
        return summary
    return services.delete_project(user, project, confirm_token)
