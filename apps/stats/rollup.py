"""Fold finished days of Hit rows into the Day* tables, with no scheduler.

The app has no cron, so this runs lazily: on the first counted view of a day
in each process, and before every stats read. On Postgres an advisory lock
keeps two workers from folding the same day at once; whoever doesn't get it
skips, and reads still see that day live from Hit until it's done.

Folding a day is one transaction: add its hits to that day's rollup rows,
delete the hits, delete its salt. Running it twice changes nothing: the
second run finds no hits.
"""

from __future__ import annotations

from datetime import date, timedelta

from django.db import connection, transaction
from django.db.models import Count

from .models import DayPage, DayReferrer, DayTotal, Hit, StatsSalt

RETENTION_DAYS = 400
_LOCK_KEY = 0x76_70_73_74  # "vpst"


def _try_lock() -> bool:
    if connection.vendor != "postgresql":
        return True
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [_LOCK_KEY])
        return bool(cursor.fetchone()[0])


def rollup(today: date) -> list[date]:
    """Fold every day before `today` that still has hits. Returns the days folded."""
    folded = []
    pending = sorted(set(Hit.objects.filter(day__lt=today).values_list("day", flat=True)))
    for day in pending:
        with transaction.atomic():
            if not _try_lock():
                return folded
            fold_day(day)
            folded.append(day)
    with transaction.atomic():
        if _try_lock():
            # Salts outlive their hits only if a day had none, or a fold was interrupted.
            StatsSalt.objects.filter(day__lt=today).exclude(day__in=Hit.objects.values("day")).delete()
            cutoff = today - timedelta(days=RETENTION_DAYS)
            for model in (DayTotal, DayPage, DayReferrer):
                model.objects.filter(day__lt=cutoff).delete()
    return folded


def _counts(rows):
    return rows.annotate(views=Count("id"), visits=Count("visitor", distinct=True))


def _add_to_existing(model, day: date, rows: list, key) -> list:
    """Fold `rows` onto any rows `day` already has, so a late hit adds rather than replaces.

    A day is normally folded once. If a hit for it lands after that (two
    workers' clocks either side of midnight), its counts are added on. Its
    visits can then double-count that browser, which is the lesser harm.
    """
    existing = {key(row): row for row in model.objects.filter(day=day)}
    if not existing:
        return rows
    for row in rows:
        old = existing.pop(key(row), None)
        if old is not None:
            row.views += old.views
            row.visits += old.visits
    model.objects.filter(day=day).delete()
    for row in existing.values():
        row.pk = None
    return rows + list(existing.values())


def fold_day(day: date) -> None:
    """Add `day`'s hits to its rollup rows, then delete the hits and the salt."""
    hits = Hit.objects.filter(day=day)

    totals = [
        DayTotal(owner_id=r["owner_id"], project=None, day=day, views=r["views"], visits=r["visits"])
        for r in _counts(hits.values("owner_id").order_by())
    ]
    totals += [
        DayTotal(owner_id=r["owner_id"], project_id=r["project_id"], day=day, views=r["views"], visits=r["visits"])
        for r in _counts(hits.values("owner_id", "project_id").order_by())
    ]
    DayTotal.objects.bulk_create(_add_to_existing(DayTotal, day, totals, lambda r: (r.owner_id, r.project_id)), batch_size=500)

    pages = [
        DayPage(project_id=r["project_id"], day=day, path=r["path"], views=r["views"], visits=r["visits"])
        for r in _counts(hits.values("project_id", "path").order_by())
    ]
    DayPage.objects.bulk_create(_add_to_existing(DayPage, day, pages, lambda r: (r.project_id, r.path)), batch_size=500)

    referred = hits.exclude(referrer__isnull=True)
    refs = [
        DayReferrer(owner_id=r["owner_id"], project=None, day=day, host=r["referrer"], views=r["views"], visits=r["visits"])
        for r in _counts(referred.values("owner_id", "referrer").order_by())
    ]
    refs += [
        DayReferrer(
            owner_id=r["owner_id"], project_id=r["project_id"], day=day, host=r["referrer"], views=r["views"], visits=r["visits"]
        )
        for r in _counts(referred.values("owner_id", "project_id", "referrer").order_by())
    ]
    DayReferrer.objects.bulk_create(
        _add_to_existing(DayReferrer, day, refs, lambda r: (r.owner_id, r.project_id, r.host)), batch_size=500
    )

    hits.delete()
    StatsSalt.objects.filter(day=day).delete()
