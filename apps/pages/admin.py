from django.contrib import admin

from .models import Project, ProjectFile, ProjectGrant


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
