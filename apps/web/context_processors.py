"""vSuite frame shell context for signed-in parent-host pages."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

from django.conf import settings
from django.urls import reverse

from apps.accounts.operators import is_operator
from apps.pages import services
from apps.pages.models import Project
from apps.users.profile import picture_version, profile_url

SIDEBAR_CAP = 12


@dataclass
class NavItem:
    name: str
    url: str
    icon: str = ""
    current: bool = False
    meta: str = ""
    private: bool = False
    external: bool = False
    external_url: str = ""


class Shell:
    def __init__(self, request):
        self.request = request
        self.user = request.user

    @property
    def apps(self) -> list[dict]:
        """The app switcher by the logo: vPages and its vSuite siblings."""
        items = [{"name": "vPages", "url": "/", "current": True}]
        if settings.VTODO_URL.strip("/"):
            items.append({"name": "vTodo", "url": settings.VTODO_URL, "current": False})
        if settings.VJOURNAL_URL.strip("/"):
            items.append({"name": "vJournal", "url": settings.VJOURNAL_URL, "current": False})
        return items

    @property
    def places(self) -> list[NavItem]:
        path = self.request.path
        return [
            NavItem("Pages", reverse("home"), icon="globe", current=path == "/"),
            NavItem("Stats", reverse("stats-site"), icon="chart", current=path == "/_stats" or path.startswith("/_stats/") or "/stats/" in path),
        ]

    def _project_items(self, visibility: str) -> list[NavItem]:
        path = self.request.path
        rows = (
            Project.objects.filter(owner=self.user, visibility=visibility)
            .only("slug", "title", "visibility", "updated_at")
            .order_by("-updated_at", "slug")[:SIDEBAR_CAP]
        )
        root = f"{services.project_url(self.user.handle, '').rstrip('/')}/"
        return [
            NavItem(
                name=p.title or p.slug,
                url=reverse("project-detail", args=[p.slug]),
                # The profile page opens at the root address, not at its slug.
                external_url=root
                if p.visibility == Project.PUBLIC and self.user.profile_project_id == p.pk
                else services.project_url(self.user.handle, p.slug),
                icon="lock" if p.visibility == Project.PRIVATE else "globe",
                current=path == f"/projects/{p.slug}/" or path.startswith(f"/projects/{p.slug}/"),
                private=p.visibility == Project.PRIVATE,
                external=False,
            )
            for p in rows
        ]

    @cached_property
    def public_projects(self) -> list[NavItem]:
        return self._project_items(Project.PUBLIC)

    @cached_property
    def private_projects(self) -> list[NavItem]:
        return self._project_items(Project.PRIVATE)

    @cached_property
    def shared(self) -> list[NavItem]:
        rows = services.list_shared_projects(self.user)[:SIDEBAR_CAP]
        return [
            NavItem(
                name=row["title"] or row["slug"],
                url=row["url"],
                meta=row["owner"],
                icon="lock",
                private=True,
                external=True,
            )
            for row in rows
        ]

    @property
    def profile_url(self) -> str:
        return profile_url(self.user.handle)

    @property
    def picture_version(self) -> str:
        return picture_version(self.user)


def vsuite_shell(request):
    if (
        getattr(request, "vpages_kind", None) != "parent"
        or not getattr(request, "user", None)
        or not request.user.is_authenticated
    ):
        return {}
    return {"shell": Shell(request)}
