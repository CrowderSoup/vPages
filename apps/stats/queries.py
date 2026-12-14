"""Reading views and visits back: for the MCP tool and the stats pages.

A day's numbers live in exactly one place: in Hit while it's today (or not
folded yet), in the Day* tables after. Every read adds the two together, so
nothing waits on the rollup. Reads call rollup() first so a finished day
moves over as soon as anyone looks.

A visit is one browser on one UTC day, so the visits for a range are the
sum of each day's visits.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.db.models import Count, Sum

from apps.pages.models import Project

from . import rollup
from .counting import today as utc_today
from .models import DIRECT, DayPage, DayReferrer, DayTotal, Hit

RANGES = {"7d": 7, "30d": 30, "90d": 90}
DEFAULT_RANGE = "30d"


@dataclass(frozen=True)
class Range:
    start: date
    end: date  # inclusive
    today: date
    key: str = ""  # "7d", "30d", "90d", or "" for from/to

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    @property
    def previous(self) -> Range:
        end = self.start - timedelta(days=1)
        return Range(end - timedelta(days=self.days - 1), end, self.today)

    @property
    def today_partial(self) -> bool:
        return self.end == self.today

    def dates(self) -> list[date]:
        return [self.start + timedelta(days=i) for i in range(self.days)]

    def as_dict(self) -> dict:
        return {
            "from": self.start.isoformat(),
            "to": self.end.isoformat(),
            "days": self.days,
            "timezone": "UTC",
            "today_partial": self.today_partial,
        }


def parse_range(key: str | None = None, start: str | None = None, end: str | None = None, *, today: date | None = None) -> Range:
    today = today or utc_today()
    if start or end:
        try:
            first = date.fromisoformat(start) if start else None
            last = date.fromisoformat(end) if end else today
        except ValueError:
            raise ValidationError("from and to are dates: YYYY-MM-DD.") from None
        if first is None:
            raise ValidationError("Pass from with to, or use range.")
        if first > last:
            raise ValidationError("from is after to.")
        if last > today:
            raise ValidationError("to is in the future.")
        if first < today - timedelta(days=rollup.RETENTION_DAYS):
            raise ValidationError(f"Stats go back {rollup.RETENTION_DAYS} days.")
        return Range(first, last, today)
    key = key or DEFAULT_RANGE
    if key not in RANGES:
        raise ValidationError(f"range is one of {', '.join(RANGES)}.")
    return Range(today - timedelta(days=RANGES[key] - 1), today, today, key)


def catch_up(today: date | None = None) -> None:
    rollup.rollup(today or utc_today())


def change(current: int, previous: int) -> float | None:
    """The fraction up or down on the period before. None when there was nothing before."""
    if not previous:
        return None
    return round((current - previous) / previous, 3)


# --- the two sources, added together ------------------------------------------


def _live(hits, keys: list[str]):
    """Hit rows grouped by day and `keys`, as if they'd been folded."""
    return hits.values("day", *keys).order_by().annotate(views=Count("id"), visits=Count("visitor", distinct=True))


def _scope_totals(owner, project):
    if project is None:
        return DayTotal.objects.filter(owner=owner, project__isnull=True), Hit.objects.filter(owner=owner)
    return DayTotal.objects.filter(project=project), Hit.objects.filter(project=project)


def daily(owner, project: Project | None, r: Range) -> list[dict]:
    """Every day in the range, oldest first, zeros included."""
    rolled, hits = _scope_totals(owner, project)
    by_day: dict[date, list[int]] = defaultdict(lambda: [0, 0])
    for row in rolled.filter(day__range=(r.start, r.end)).values("day", "views", "visits"):
        by_day[row["day"]][0] += row["views"]
        by_day[row["day"]][1] += row["visits"]
    for row in _live(hits.filter(day__range=(r.start, r.end)), []):
        by_day[row["day"]][0] += row["views"]
        by_day[row["day"]][1] += row["visits"]
    return [{"date": d, "views": by_day[d][0], "visits": by_day[d][1]} for d in r.dates()]


def totals(days: list[dict]) -> dict:
    return {"views": sum(d["views"] for d in days), "visits": sum(d["visits"] for d in days)}


def summary(owner, project: Project | None, r: Range) -> dict:
    """Totals, the period before, change, every day and the busiest one."""
    days = daily(owner, project, r)
    before = totals(daily(owner, project, r.previous))
    now = totals(days)
    # The busiest finished day; today only if nothing before it had a view.
    closed = [d for d in days if d["date"] != r.today]
    busiest = max(closed, key=lambda d: (d["views"], d["date"]), default=None)
    if busiest is None or not busiest["views"]:
        busiest = max(days, key=lambda d: (d["views"], d["date"]))
    return {
        "totals": now,
        "previous": before,
        "change": change(now["views"], before["views"]),
        "visits_change": change(now["visits"], before["visits"]),
        "daily": days,
        "busiest": busiest if busiest["views"] else None,
    }


def _ranked(rows, key, sort: str, q: str, limit: int | None) -> tuple[list[dict], int]:
    merged: dict = {}
    for row in rows:
        k = key(row)
        if k not in merged:
            merged[k] = {**{f: row[f] for f in row if f not in ("views", "visits", "day")}, "views": 0, "visits": 0}
        merged[k]["views"] += row["views"]
        merged[k]["visits"] += row["visits"]
    items = list(merged.values())
    other = "visits" if sort == "views" else "views"
    items.sort(key=lambda i: (-i[sort], -i[other], str(k_text(i))))
    for rank, item in enumerate(items, 1):
        item["rank"] = rank
    if q:
        needle = q.lower()
        items = [i for i in items if needle in k_text(i).lower()]
    count = len(items)
    return (items if limit is None else items[:limit]), count


def k_text(item: dict) -> str:
    if "path" in item:
        return f"{item.get('slug', '')}{item['path']}"
    return item["host"] or "direct"


def pages(owner, project: Project | None, r: Range, *, sort: str = "views", q: str = "", limit: int | None = 10):
    """Pages by views or visits. Site-wide rows carry the project's slug. Returns (rows, how many match)."""
    if project is None:
        rolled = DayPage.objects.filter(project__owner=owner)
        hits = Hit.objects.filter(owner=owner)
    else:
        rolled = DayPage.objects.filter(project=project)
        hits = Hit.objects.filter(project=project)
    rows = list(rolled.filter(day__range=(r.start, r.end)).values("project_id", "path").annotate(views=Sum("views"), visits=Sum("visits")))
    rows += list(_live(hits.filter(day__range=(r.start, r.end)), ["project_id", "path"]))
    slugs = dict(Project.objects.filter(owner=owner).values_list("id", "slug"))
    for row in rows:
        row["slug"] = slugs.get(row["project_id"], "")
    return _ranked(rows, lambda row: (row["project_id"], row["path"]), sort, q, limit)


def referrers(owner, project: Project | None, r: Range, *, sort: str = "visits", q: str = "", limit: int | None = 10):
    """Referrer hosts by visits or views. host "" is direct or unknown. Returns (rows, how many match)."""
    if project is None:
        rolled = DayReferrer.objects.filter(owner=owner, project__isnull=True)
        hits = Hit.objects.filter(owner=owner)
    else:
        rolled = DayReferrer.objects.filter(project=project)
        hits = Hit.objects.filter(project=project)
    rows = list(rolled.filter(day__range=(r.start, r.end)).values("host").annotate(views=Sum("views"), visits=Sum("visits")))
    live = _live(hits.filter(day__range=(r.start, r.end)).exclude(referrer__isnull=True), ["referrer"])
    rows += [{"host": row["referrer"], "views": row["views"], "visits": row["visits"]} for row in live]
    return _ranked(rows, lambda row: row["host"], sort, q, limit)


def projects(owner, r: Range) -> list[dict]:
    """Every project the owner has, busiest first, with its days for a sparkline."""
    owned = list(Project.objects.filter(owner=owner).only("id", "slug", "title", "visibility", "created_at"))
    span = (r.previous.start, r.end)
    by: dict = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    for row in DayTotal.objects.filter(owner=owner, project__isnull=False, day__range=span).values("project_id", "day", "views", "visits"):
        by[row["project_id"]][row["day"]][0] += row["views"]
        by[row["project_id"]][row["day"]][1] += row["visits"]
    for row in _live(Hit.objects.filter(owner=owner, day__range=span), ["project_id"]):
        by[row["project_id"]][row["day"]][0] += row["views"]
        by[row["project_id"]][row["day"]][1] += row["visits"]
    out = []
    for project in owned:
        days = by[project.id]
        series = [{"date": d, "views": days[d][0], "visits": days[d][1]} for d in r.dates()]
        now = totals(series)
        before = sum(days[d][0] for d in r.previous.dates())
        out.append(
            {
                "project": project,
                "views": now["views"],
                "visits": now["visits"],
                "previous_views": before,
                "change": change(now["views"], before),
                "daily": series,
            }
        )
    out.sort(key=lambda p: (-p["views"], -p["visits"], p["project"].slug))
    return out
