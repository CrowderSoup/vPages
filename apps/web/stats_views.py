"""The stats pages: one project's, every project's, and the full lists behind "All pages" and "All referrers"."""

from __future__ import annotations

from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_safe

from apps.pages import services
from apps.stats import charts, queries
from apps.users.profile import active_profile_project, profile_url
from apps.web.hosts import parent_only

TOP = 6


def _live_url(user, slug: str) -> str:
    """Where a project opens live: the root address for the profile project."""
    active = active_profile_project(user)
    if active is not None and active.slug == slug:
        return profile_url(user.handle)
    return services.project_url(user.handle, slug)


def _range(request) -> queries.Range:
    try:
        return queries.parse_range(request.GET.get("range") or None)
    except ValidationError:
        return queries.parse_range()


def _ranges(r: queries.Range) -> list[dict]:
    return [{"key": key, "label": f"{days} days", "current": key == r.key} for key, days in queries.RANGES.items()]


def _with_bars(rows: list[dict], sort: str) -> list[dict]:
    peak = rows[0][sort] if rows else 0
    for row in rows:
        row["bar"] = charts.share_bar(row[sort], peak)
    return rows


def chart_context(found: dict, r: queries.Range, what: str) -> dict:
    top = charts.nice_top(max((d["views"] for d in found["daily"]), default=0))
    return {
        "chart": charts.daily_chart(found["daily"], r.today, f"Views and visits per day for {what}, the last {r.days} days"),
        "x_labels": charts.x_labels(found["daily"], r.today),
        "y_ticks": charts.ticks(top),
    }


def owned_or_404(request, slug):
    try:
        return services.get_owned(request.user, slug)
    except ValidationError:
        raise Http404() from None


def canonical(request, project, slug, name):
    """A former slug redirects to the current one, keeping the query string."""
    if project.slug == slug:
        return None
    url = reverse(name, args=[project.slug])
    query = request.META.get("QUERY_STRING", "")
    return redirect(f"{url}?{query}" if query else url)


@parent_only
@login_required
@require_safe
def project_stats(request, slug):
    project = owned_or_404(request, slug)
    if moved := canonical(request, project, slug, "project-stats"):
        return moved
    r = _range(request)
    queries.catch_up(r.today)
    found = queries.summary(request.user, project, r)
    top_pages, page_count = queries.pages(request.user, project, r, limit=TOP)
    top_refs, ref_count = queries.referrers(request.user, project, r, limit=TOP)
    return render(
        request,
        "web/stats/project.html",
        {
            "project": project,
            "url": _live_url(request.user, project.slug),
            "range": r,
            "ranges": _ranges(r),
            "found": found,
            "pages": _with_bars(top_pages, "views"),
            "page_count": page_count,
            "referrers": _with_bars(top_refs, "visits"),
            "referrer_count": ref_count,
            "shared_with": project.grants.count(),
            "pages_url": reverse("project-stats-pages", args=[project.slug]) + (f"?range={r.key}" if r.key != queries.DEFAULT_RANGE else ""),
            "referrers_url": reverse("project-stats-referrers", args=[project.slug]) + (f"?range={r.key}" if r.key != queries.DEFAULT_RANGE else ""),
            **chart_context(found, r, project.title or project.slug),
        },
    )


@parent_only
@login_required
@require_safe
def site_stats(request):
    r = _range(request)
    queries.catch_up(r.today)
    found = queries.summary(request.user, None, r)
    rows = queries.projects(request.user, r)
    for row in rows:
        row["spark"] = charts.spark(row["daily"]) if row["views"] else None
        row["shared_with"] = row["project"].grants.count() if row["project"].visibility == "private" else 0
    busiest_project = ""
    if found["busiest"]:
        day = found["busiest"]["date"]
        top = max(rows, key=lambda row: next(d["views"] for d in row["daily"] if d["date"] == day), default=None)
        if top is not None:
            busiest_project = top["project"].title or top["project"].slug
    top_pages, page_count = queries.pages(request.user, None, r, limit=TOP)
    top_refs, ref_count = queries.referrers(request.user, None, r, limit=TOP)
    query = f"?range={r.key}" if r.key != queries.DEFAULT_RANGE else ""
    return render(
        request,
        "web/stats/site.html",
        {
            "range": r,
            "ranges": _ranges(r),
            "found": found,
            "busiest_project": busiest_project,
            "rows": rows,
            "site_host": services.project_url(request.user.handle, "").rstrip("/").split("://", 1)[-1],
            "pages": _with_bars(top_pages, "views"),
            "page_count": page_count,
            "pages_url": reverse("stats-pages") + query,
            "referrers": _with_bars(top_refs, "visits"),
            "referrer_count": ref_count,
            "referrers_url": reverse("stats-referrers") + query,
            **chart_context(found, r, "every project"),
        },
    )


PAGE_SIZE = 50


def _full_list(request, kind: str, project=None):
    r = _range(request)
    queries.catch_up(r.today)
    sort = request.GET.get("sort")
    if sort not in ("views", "visits"):
        sort = "views" if kind == "pages" else "visits"
    q = (request.GET.get("q") or "").strip()[:100]
    try:
        limit = max(PAGE_SIZE, min(int(request.GET.get("limit", PAGE_SIZE)), 100_000))
    except ValueError:
        limit = PAGE_SIZE
    fetch = queries.pages if kind == "pages" else queries.referrers
    every, total_rows = fetch(request.user, project, r, sort=sort, limit=None)
    total = sum(row[sort] for row in every)
    peak = every[0][sort] if every else 0
    rows = [row for row in every if q.lower() in queries.k_text(row).lower()] if q else every
    matching = len(rows)
    shown = rows[:limit]
    for row in shown:
        row["bar"] = charts.share_bar(row[sort], peak)
        if kind == "pages":
            row["href"] = _live_url(request.user, row["slug"]).rstrip("/") + row["path"]

    def link(**changes):
        params = {"range": r.key, "sort": sort, "q": q, "limit": limit}
        params.update(changes)
        defaults = {"range": queries.DEFAULT_RANGE, "sort": "views" if kind == "pages" else "visits", "q": "", "limit": PAGE_SIZE}
        kept = {k: v for k, v in params.items() if v != defaults[k]}
        return "?" + urlencode(kept) if kept else "?"

    ranges = [{**item, "url": link(range=item["key"], limit=PAGE_SIZE)} for item in _ranges(r)]
    if project is None:
        back_url, back_label = reverse("stats-site") + (f"?range={r.key}" if r.key != queries.DEFAULT_RANGE else ""), "Stats"
    else:
        back_url = reverse("project-stats", args=[project.slug]) + (f"?range={r.key}" if r.key != queries.DEFAULT_RANGE else "")
        back_label = project.title or project.slug
    return render(
        request,
        "web/stats/list.html",
        {
            "kind": kind,
            "project": project,
            "url": _live_url(request.user, project.slug) if project else "",
            "site_host": services.project_url(request.user.handle, "").rstrip("/").split("://", 1)[-1],
            "range": r,
            "ranges": ranges,
            "sort": sort,
            "sort_views": link(sort="views", limit=PAGE_SIZE),
            "sort_visits": link(sort="visits", limit=PAGE_SIZE),
            "q": q,
            "rows": shown,
            "matching": matching,
            "total_rows": total_rows,
            "total": total,
            "more": min(PAGE_SIZE, matching - len(shown)),
            "more_url": link(limit=limit + PAGE_SIZE),
            "back_url": back_url,
            "back_label": back_label,
        },
    )


@parent_only
@login_required
@require_safe
def site_pages(request):
    return _full_list(request, "pages")


@parent_only
@login_required
@require_safe
def site_referrers(request):
    return _full_list(request, "referrers")


@parent_only
@login_required
@require_safe
def project_pages(request, slug):
    project = owned_or_404(request, slug)
    if moved := canonical(request, project, slug, "project-stats-pages"):
        return moved
    return _full_list(request, "pages", project)


@parent_only
@login_required
@require_safe
def project_referrers(request, slug):
    project = owned_or_404(request, slug)
    if moved := canonical(request, project, slug, "project-stats-referrers"):
        return moved
    return _full_list(request, "referrers", project)
