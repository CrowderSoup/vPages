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
    # Set when an operator invites this confirmed email. Cleared if the invite is taken back
    # before a sign-in. A later lock keeps the timestamp so the row still knows it was invited.
    invited_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-confirmed_at", "-created_at"]
        constraints = [
            # One confirmed row owns a username. Unconfirmed requests do not.
            models.UniqueConstraint(
                fields=["preferred_username"],
                condition=models.Q(confirmed_at__isnull=False),
                name="waitlist_confirmed_username_held",
            )
        ]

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


def username_held_by_someone_else(label: str, email: str = "") -> bool:
    """A confirmed waitlist row owns this name, and it is not this email's row."""
    held = WaitlistEntry.objects.filter(preferred_username=label, confirmed_at__isnull=False)
    owner = (email or "").strip().lower()
    if owner:
        held = held.exclude(email=owner)
    return held.exists()
