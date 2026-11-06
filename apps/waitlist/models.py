import hashlib

from django.db import models
from django.utils import timezone


class WaitlistEntry(models.Model):
    email = models.EmailField(unique=True)
    preferred_username = models.CharField(max_length=63)
    provider = models.CharField(max_length=32)
    token_hash = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    confirm_expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-confirmed_at", "-created_at"]

    @property
    def confirmed(self) -> bool:
        return self.confirmed_at is not None

    def confirmation_open(self) -> bool:
        return self.confirm_expires_at is not None and self.confirm_expires_at >= timezone.now()


class WaitlistAttempt(models.Model):
    """One public form post. Shared across workers, unlike a process-local cache."""

    ip = models.GenericIPAddressField()
    email = models.EmailField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
