"""The stats pages: one project's, and (in stats_site) every project's."""

from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_safe

from apps.pages import services
from apps.stats import charts, queries
from apps.web.hosts import parent_only

TOP = 6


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
            "url": services.project_url(request.user.handle, project.slug),
            "range": r,
            "ranges": _ranges(r),
            "found": found,
            "pages": _with_bars(top_pages, "views"),
            "page_count": page_count,
            "referrers": _with_bars(top_refs, "visits"),
            "referrer_count": ref_count,
            "shared_with": project.grants.count(),
            **chart_context(found, r, project.title or project.slug),
        },
    )
