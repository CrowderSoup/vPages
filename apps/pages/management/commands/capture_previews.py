from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.pages import previews
from apps.pages.models import Project


class Command(BaseCommand):
    help = "Capture debounced hero preview screenshots for published vPages projects."

    def add_arguments(self, parser):
        parser.add_argument("--all", action="store_true", help="Capture all projects missing a preview.")
        parser.add_argument("--force", action="store_true", help="Recapture all projects even if they have a preview.")
        parser.add_argument("--slug", default="", help="Capture one project by slug (or owner/slug).")
        parser.add_argument("--limit", type=int, default=50, help="Maximum projects to capture in one run.")

    def handle(self, *args, **options):
        now = timezone.now()
        slug = (options["slug"] or "").strip()
        if slug:
            qs = Project.objects.select_related("owner").prefetch_related("files")
            if "/" in slug:
                handle, proj_slug = slug.split("/", 1)
                qs = qs.filter(owner__handle=handle, slug=proj_slug)
            else:
                qs = qs.filter(slug=slug)
            count = 0
            for project in qs:
                previews.capture_project_preview(project)
                Project.objects.filter(pk=project.pk).update(preview_due_at=None)
                self.stdout.write(f"Captured {project}")
                count += 1
            if not count:
                self.stderr.write(f"No project matching {slug!r}")
            return

        if options["force"]:
            Project.objects.all().update(preview_due_at=now)
        elif options["all"]:
            Project.objects.filter(preview_key="").update(preview_due_at=now)

        captured = previews.process_due_previews(limit=options["limit"])
        self.stdout.write(f"Captured {captured} preview(s).")
