from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    """A Pocket ID person. `handle` is their subdomain on vpages.site.

    It is set once, from the first sign-in, and not rewritten when Pocket ID
    renames them. Published URLs would otherwise move out from under them.
    """

    handle = models.CharField(max_length=63, unique=True)
