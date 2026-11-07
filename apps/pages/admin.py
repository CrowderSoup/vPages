from django.contrib import admin

from .models import ModerationEvent, PageReport, Project, ProjectFile, ProjectGrant


class ProjectFileInline(admin.TabularInline):
    model = ProjectFile
    extra = 0
    readonly_fields = ("path", "size", "content_type", "storage_key")


class ProjectGrantInline(admin.TabularInline):
    model = ProjectGrant
    extra = 0


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ("title", "slug", "owner", "visibility", "updated_at")
    list_filter = ("visibility",)
    inlines = [ProjectGrantInline, ProjectFileInline]


@admin.register(ModerationEvent)
class ModerationEventAdmin(admin.ModelAdmin):
    list_display = ("created_at", "user", "kind", "action", "path", "sha256")
    readonly_fields = ("user", "sha256", "path", "kind", "action", "created_at")

    def has_add_permission(self, request):
        return False


@admin.register(PageReport)
class PageReportAdmin(admin.ModelAdmin):
    list_display = ("created_at", "url")
    readonly_fields = ("url", "note", "created_at")

    def has_add_permission(self, request):
        return False
