from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.accounts"

    def ready(self):
        # Django admin stays available to an operator who is also staff.
        # A staff flag on any other account does not open it.
        from django.contrib import admin

        from apps.accounts.operators import is_operator

        if getattr(admin.site, "_vpages_operator_gate", False):
            return
        original = admin.site.has_permission

        def has_permission(request):
            return original(request) and is_operator(request.user)

        admin.site.has_permission = has_permission
        admin.site._vpages_operator_gate = True
