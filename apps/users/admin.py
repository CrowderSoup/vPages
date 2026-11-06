from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User


@admin.register(User)
class VPagesUserAdmin(UserAdmin):
    fieldsets = UserAdmin.fieldsets + (("vPages", {"fields": ("handle",)}),)
    list_display = ("username", "handle", "email", "is_active")
