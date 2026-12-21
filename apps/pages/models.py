import uuid
from enum import StrEnum

from django.conf import settings
from django.db import models
from django.utils import timezone


class Project(models.Model):
    PUBLIC = "public"
    PRIVATE = "private"
    VISIBILITY = [(PUBLIC, "Public"), (PRIVATE, "Private")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="projects")
    slug = models.CharField(max_length=63)
    title = models.CharField(max_length=80, blank=True, default="")
    visibility = models.CharField(max_length=16, choices=VISIBILITY, default=PUBLIC)
    preview_key = models.CharField(max_length=255, blank=True, default="")
    preview_content_type = models.CharField(max_length=64, blank=True, default="")
    preview_updated_at = models.DateTimeField(null=True, blank=True)
    preview_due_at = models.DateTimeField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def preview_version(self) -> str:
        if not self.preview_updated_at:
            return ""
        return str(int(self.preview_updated_at.timestamp()))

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


class UploadStage(StrEnum):
    """Where an upload stands. Derived from the row, so the clock alone can expire it.

        create_upload    -> WAITING
        PUT (WAITING)    -> STAGED
        PUT (STAGED)     -> STAGED     (the bytes are replaced)
        publish (STAGED) -> CONSUMED   (the bytes now belong to a ProjectFile)
        WAITING, STAGED  -> EXPIRED    once expires_at passes

    EXPIRED and CONSUMED rows are purged. CONSUMED wins over EXPIRED.
    """

    WAITING = "waiting"
    STAGED = "staged"
    CONSUMED = "consumed"
    EXPIRED = "expired"


class UploadQuerySet(models.QuerySet):
    """The same stages as Upload.stage(), as filters."""

    def open(self, now=None):
        """WAITING or STAGED."""
        return self.filter(consumed_at__isnull=True, expires_at__gt=now or timezone.now())

    def expired(self, now=None):
        return self.filter(consumed_at__isnull=True, expires_at__lte=now or timezone.now())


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

    objects = UploadQuerySet.as_manager()

    def __str__(self):
        return str(self.id)

    def stage(self, now=None) -> UploadStage:
        if self.consumed_at is not None:
            return UploadStage.CONSUMED
        if self.expires_at <= (now or timezone.now()):
            return UploadStage.EXPIRED
        return UploadStage.STAGED if self.storage_key else UploadStage.WAITING

    def consume(self, now) -> None:
        """STAGED -> CONSUMED. The caller has moved the bytes to a ProjectFile."""
        if self.stage(now) is not UploadStage.STAGED:
            raise ValueError(f"Can't consume a {self.stage(now)} upload.")
        self.consumed_at = now
        self.storage_key = ""
        self.save(update_fields=["consumed_at", "storage_key"])
