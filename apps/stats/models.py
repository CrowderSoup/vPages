"""Views and visits, counted on the server as pages are served.

Hit holds today's (and any not-yet-rolled-up day's) views, one row each.
Once a UTC day is over, rollup() folds its hits into the Day* tables and
deletes them, along with that day's salt. Nothing here stores an IP address
or a user agent: a visitor is a hash keyed by a salt that only lives for a day.

A visit is one browser on one UTC day, counted separately for the whole site
(project is null), for each project and for each page.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.pages.models import Project

DIRECT = ""  # Hit.referrer and DayReferrer.host for a view with no Referer


class StatsSalt(models.Model):
    """The secret visitor hashes are keyed by, one per UTC day. Deleted with its day's hits."""

    day = models.DateField(primary_key=True)
    secret = models.BinaryField()


class Hit(models.Model):
    """One counted view. Only lives until its day is rolled up."""

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    day = models.DateField()
    path = models.CharField(max_length=240)
    visitor = models.CharField(max_length=16)
    # A host, DIRECT when there was no Referer, or null for a link from the same site.
    referrer = models.CharField(max_length=253, null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["owner", "day"], name="stats_hit_owner_day"),
            models.Index(fields=["project", "day"], name="stats_hit_project_day"),
            models.Index(fields=["day"], name="stats_hit_day"),
        ]


class DayTotal(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    project = models.ForeignKey(Project, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    day = models.DateField()
    views = models.PositiveIntegerField()
    visits = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["owner", "day"], condition=Q(project__isnull=True), name="stats_daytotal_site"),
            models.UniqueConstraint(fields=["project", "day"], condition=Q(project__isnull=False), name="stats_daytotal_project"),
        ]
        indexes = [models.Index(fields=["owner", "day"], name="stats_daytotal_owner_day")]


class DayPage(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    day = models.DateField()
    path = models.CharField(max_length=240)
    views = models.PositiveIntegerField()
    visits = models.PositiveIntegerField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "day", "path"], name="stats_daypage_unique")]


class DayReferrer(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    project = models.ForeignKey(Project, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    day = models.DateField()
    host = models.CharField(max_length=253, blank=True)
    views = models.PositiveIntegerField()
    visits = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["owner", "day", "host"], condition=Q(project__isnull=True), name="stats_dayreferrer_site"),
            models.UniqueConstraint(fields=["project", "day", "host"], condition=Q(project__isnull=False), name="stats_dayreferrer_project"),
        ]
        indexes = [models.Index(fields=["owner", "day"], name="stats_dayref_owner_day")]
