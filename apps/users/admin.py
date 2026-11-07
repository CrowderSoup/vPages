from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User


@admin.register(User)
class VPagesUserAdmin(UserAdmin):
    fieldsets = UserAdmin.fieldsets + (
        ("vPages", {"fields": ("handle", "display_name", "bio", "picture_type", "picture_key")}),
    )
    readonly_fields = tuple(UserAdmin.readonly_fields) + ("picture_key",)
    list_display = ("username", "handle", "email", "is_active")
    actions = [*UserAdmin.actions, "suspend_accounts"]

    @admin.action(description="Suspend selected accounts")
    def suspend_accounts(self, request, queryset):
        queryset.update(is_active=False)
