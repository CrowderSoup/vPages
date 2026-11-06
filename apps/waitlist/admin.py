from django.contrib import admin

from .models import WaitlistEntry


@admin.register(WaitlistEntry)
class WaitlistEntryAdmin(admin.ModelAdmin):
    list_display = ("email", "preferred_username", "provider", "confirmed_at", "created_at")
    search_fields = ("email", "preferred_username")
