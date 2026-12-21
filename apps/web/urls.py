from django.urls import path

from . import stats_views, views

urlpatterns = [
    path("", views.home, name="home"),
    # Underscore paths are not project slugs, so these don't shadow a published site.
    path("_picture", views.profile_picture, name="profile-picture"),
    path("_profile.json", views.profile_json, name="profile-json"),
    path("_upload/<str:token>", views.receive_upload, name="upload"),
    path("_download/<str:token>", views.download_file, name="download"),
    path("_profile", views.profile_edit, name="profile-edit"),
    path("_settings/", views.profile_edit, name="settings"),
    path("_settings/mcp/", views.settings_mcp, name="settings-mcp"),
    path("_settings/mcp/oauth/<int:app_id>/revoke/", views.revoke_oauth_app, name="revoke-oauth-app"),
    path("_admin", views.admin_home, name="admin-home"),
    path("_admin/waitlist/<int:pk>/invite/", views.admin_invite, name="admin-invite"),
    path("_admin/waitlist/<int:pk>/revoke/", views.admin_revoke, name="admin-revoke"),
    path("waitlist/", views.waitlist_join, name="waitlist-join"),
    path("waitlist/confirm/<str:token>/", views.waitlist_confirm, name="waitlist-confirm"),
    path("auth/view/", views.auth_view, name="auth-view"),
    path("_auth/accept", views.auth_accept, name="auth-accept"),
    path("projects/<slug:slug>/", views.project_detail, name="project-detail"),
    path("projects/<slug:slug>/preview/", views.project_preview, name="project-preview"),
    path("projects/<slug:slug>/preview/refresh/", views.project_preview_refresh, name="project-preview-refresh"),
    path("projects/<slug:slug>/view-link/", views.project_view_link, name="project-view-link"),
    path("projects/<slug:slug>/details/", views.project_details, name="project-details"),
    path("projects/<slug:slug>/visibility/", views.visibility, name="project-visibility"),
    path("projects/<slug:slug>/share/", views.share, name="project-share"),
    path("projects/<slug:slug>/unshare/", views.unshare, name="project-unshare"),
    path("projects/<slug:slug>/delete/", views.delete_project, name="project-delete"),
    path("projects/<slug:slug>/stats/", stats_views.project_stats, name="project-stats"),
    path("projects/<slug:slug>/stats/pages/", stats_views.project_pages, name="project-stats-pages"),
    path("projects/<slug:slug>/stats/referrers/", stats_views.project_referrers, name="project-stats-referrers"),
    path("_stats", stats_views.site_stats, name="stats-site"),
    path("_stats/pages", stats_views.site_pages, name="stats-pages"),
    path("_stats/referrers", stats_views.site_referrers, name="stats-referrers"),
]
