from django.urls import path

from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("waitlist/", views.waitlist_join, name="waitlist-join"),
    path("waitlist/confirm/<str:token>/", views.waitlist_confirm, name="waitlist-confirm"),
    path("auth/view/", views.auth_view, name="auth-view"),
    path("_auth/accept", views.auth_accept, name="auth-accept"),
    path("projects/<slug:slug>/visibility/", views.visibility, name="project-visibility"),
    path("projects/<slug:slug>/share/", views.share, name="project-share"),
    path("projects/<slug:slug>/unshare/", views.unshare, name="project-unshare"),
    path("projects/<slug:slug>/delete/", views.delete_project, name="project-delete"),
]
