from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    """A person on vPages. `handle` is their subdomain on vpages.site.

    It is set once, from the first sign-in, and not rewritten later.
    Published URLs would otherwise move out from under them.
    """

    handle = models.CharField(max_length=63, unique=True)
    # Shown on https://<handle>.vpages.site/ . Empty display_name falls back to the handle.
    display_name = models.CharField(max_length=80, blank=True)
    bio = models.TextField(blank=True)
    # Private-bucket key. The picture is public, but the bucket is not: the app serves it.
    picture_key = models.CharField(max_length=80, blank=True)
    picture_type = models.CharField(max_length=64, blank=True)
    # Optional public project served at https://<handle>.vpages.site/ instead of the default profile card.
    profile_project = models.ForeignKey(
        "pages.Project",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
