import uuid

from django.conf import settings
from django.db import models


class Project(models.Model):
    PUBLIC = "public"
    PRIVATE = "private"
    VISIBILITY = [(PUBLIC, "Public"), (PRIVATE, "Private")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="projects")
    slug = models.CharField(max_length=63)
    title = models.CharField(max_length=80, blank=True, default="")
    visibility = models.CharField(max_length=16, choices=VISIBILITY, default=PUBLIC)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["owner", "slug"], name="unique_project_slug"),
        ]
        ordering = ["slug"]

    def __str__(self):
        return f"{self.owner.handle}/{self.slug}"


class ProjectAlias(models.Model):
    """A slug this project used before. It still resolves, and the URL redirects."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="aliases")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="project_aliases")
    slug = models.CharField(max_length=63)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["owner", "slug"], name="unique_former_slug"),
        ]

    def __str__(self):
        return self.slug


class ProjectFile(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="files")
    path = models.CharField(max_length=240)
    storage_key = models.CharField(max_length=255)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64, blank=True)
    content_type = models.CharField(max_length=128)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "path"], name="unique_file_path"),
        ]

    def __str__(self):
        return self.path


class ProjectGrant(models.Model):
    """A Pocket ID person, by email, who may view one private project."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="grants")
    email = models.EmailField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "email"], name="unique_grant_email"),
        ]

    def __str__(self):
        return self.email


class Upload(models.Model):
    """One file staged by PUT, then named by publish. The URL token is the secret."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="uploads")
    token_hash = models.CharField(max_length=64, unique=True)
    storage_key = models.CharField(max_length=255, blank=True)
    size = models.PositiveIntegerField(null=True, blank=True)
    sha256 = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return str(self.id)


class ModerationEvent(models.Model):
    """A refused file. The bytes are not stored here and are not shown."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="moderation_events")
    sha256 = models.CharField(max_length=64)
    path = models.CharField(max_length=240)
    kind = models.CharField(max_length=16)
    action = models.CharField(max_length=16)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.kind} {self.action}"


class PageReport(models.Model):
    """A visitor's report of a page. The note is text. No file is attached."""

    url = models.CharField(max_length=500)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.url


class ReportAttempt(models.Model):
    """One public report post, counted for the rate limit."""

    ip = models.GenericIPAddressField()
    created_at = models.DateTimeField(auto_now_add=True)
